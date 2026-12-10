#!/usr/bin/env python3
"""Exercise the SFTP integration against the OpenSSH server over local pipes."""
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

resources = Path(os.environ.get('DIRSCHL_BACKUP_RESOURCES', Path(__file__).resolve().parents[1] / 'Resources'))
sys.path.insert(0, str(resources))
import backup
from sftp_client import SFTPClient, password_channel

server = next((p for p in (Path('/usr/libexec/sftp-server'), Path('/usr/lib/openssh/sftp-server')) if p.is_file()), None)
if server is None:
    raise SystemExit('OpenSSH sftp-server is required for this test.')

dummy_password = 'Example with $ & space \\ and "quotes"'
with password_channel(dummy_password) as environment:
    assert dummy_password not in environment.values()
    helper = environment['SSH_ASKPASS']
    assert subprocess.check_output([helper], env=environment).decode() == dummy_password + '\n'
assert not Path(helper).exists()

with tempfile.TemporaryDirectory(prefix='dirschl-sftp-test-') as name:
    root = Path(name).resolve()
    site, mac, snapshots, restore = (root / part for part in ('site', 'mac', 'snapshots', 'restore'))
    for folder in (site, mac, snapshots, restore):
        folder.mkdir()
    folder = site / 'Ordner mit Leerzeichen'
    folder.mkdir()
    content = b'0000\x00' * 262145
    (folder / 'größer.php').write_bytes(content)
    small = {f'klein-{index}.txt': bytes([index]) * index for index in range(1, 69)}
    for filename, data in small.items():
        (folder / filename).write_bytes(data)
    for index in range(20):
        (folder / f'Unterordner-{index}').mkdir()
    (site / 'leer.txt').touch()
    (site / 'ausschluss').mkdir()
    (site / 'ausschluss' / 'Datei.txt').write_text('ausgeschlossen')
    (site / 'Verweis').symlink_to(mac, target_is_directory=True)
    (site / ('dirschl-backup-' + '1' * 32 + '.php')).touch()

    profile = {'id':str(uuid.uuid4()), 'name':'SFTP-Test', 'transport':'ssh', 'sftpEnabled':True, 'host':'test.invalid',
               'user':'test', 'root':str(site), 'databaseMode':'none', 'encryptArchive':False,
               'excludedFolders':['ausschluss'], 'excludes':''}
    payload = {'profile':profile, 'destination':str(snapshots), 'repositoryPassword':'', 'sftpPassword':dummy_password}

    def operation(action, **options):
        return backup.operation({**payload,'action':action, **options})

    def file_action(command, side, directory='', **options):
        return operation('manageFiles', fileAction={
            'command':command,'side':side,'directory':directory,'localRoot':str(mac),**options
        })

    def local_sftp(profile, password):
        assert password == dummy_password
        return SFTPClient([str(server)])

    with patch.object(backup, 'open_sftp', side_effect=local_sftp), \
         patch.object(backup, 'progress'), patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR': str(root / 'work')}):
        assert operation('probe')['estimatedBytes'] == len(content) + sum(map(len, small.values()))
        assert [x['name'] for x in operation('folders')['folders']] == ['ausschluss', 'Ordner mit Leerzeichen']
        assert {x['name'] for x in file_action('list', 'remote')['entries']} == {
            'ausschluss', 'Ordner mit Leerzeichen', 'leer.txt'
        }
        assert file_action('folderHints', 'remote', paths=['ausschluss', 'Ordner mit Leerzeichen'])['subfolderPaths'] == [
            'Ordner mit Leerzeichen'
        ]
        assert file_action('open', 'remote', 'Ordner mit Leerzeichen',
                           paths=['Ordner mit Leerzeichen/größer.php'], previewLimit=1) == {'previewNeedsDownload':True}
        try:
            file_action('list', 'remote', 'Verweis')
        except backup.BackupError:
            pass
        else:
            raise AssertionError('The SFTP browser followed a symbolic directory link.')

        file_action('copy', 'remote', paths=['Ordner mit Leerzeichen'])
        assert (mac / 'Ordner mit Leerzeichen' / 'größer.php').read_bytes() == content
        external = root / 'externe Datei.txt'
        external.write_text('Finder-Drop')
        file_action('importLocal', 'local', localTargetRoot=str(mac), importSources=[str(external)])
        assert (mac / external.name).read_text() == 'Finder-Drop'
        exported = root / 'exportiert'
        exported.mkdir()
        file_action('export', 'remote', 'Ordner mit Leerzeichen', localRoot=str(exported),
                    paths=['Ordner mit Leerzeichen/größer.php'])
        assert (exported / 'größer.php').read_bytes() == content
        file_action('mkdir', 'remote', name='Ziel')
        assert 'angelegt' in file_action('createFile', 'remote', 'Ziel', name='Notiz.txt')['message']
        note = site/'Ziel'/'Notiz.txt'
        assert note.is_file() and note.stat().st_size == 0
        note.write_text('Original')
        try:
            file_action('createFile', 'remote', 'Ziel', name='Notiz.txt')
        except backup.BackupError as error:
            assert 'existiert bereits' in str(error)
        else:
            raise AssertionError('SFTP file creation must preserve an existing file.')
        assert note.read_text() == 'Original'
        note.unlink()
        file_action('copy', 'local', paths=['Ordner mit Leerzeichen'], targetDirectory='Ziel')
        file_action('rename', 'remote', 'Ziel/Ordner mit Leerzeichen',
                    paths=['Ziel/Ordner mit Leerzeichen/größer.php'], name='umbenannt.php')
        file_action('rename', 'remote', paths=['Ziel'], name='Neues Ziel')
        assert not (site / 'Ziel').exists()
        assert (site / 'Neues Ziel' / 'Ordner mit Leerzeichen' / 'umbenannt.php').read_bytes() == content
        edited = 'Neues Ziel/Ordner mit Leerzeichen/umbenannt.php'
        assert file_action('permissions', 'remote', 'Neues Ziel/Ordner mit Leerzeichen', paths=[edited], permissions=0o600)['permissions'] == 0o600
        assert file_action('permissions', 'remote', 'Neues Ziel/Ordner mit Leerzeichen', paths=[edited])['permissions'] == 0o600
        edit = file_action('editOpen', 'remote', 'Neues Ziel/Ordner mit Leerzeichen', paths=[edited])
        Path(edit['editFile']).write_text('Änderung im Editor')
        saved = file_action('editSave', 'remote', 'Neues Ziel/Ordner mit Leerzeichen', paths=[edited],
                            editFile=edit['editFile'], editDigest=edit['editDigest'])
        assert (site / edited).read_text() == 'Änderung im Editor'
        assert (site / edited).stat().st_mode & 0o777 == 0o600
        (site / edited).write_text('Änderung auf Server')
        Path(edit['editFile']).write_text('Lokale Änderung')
        conflict = file_action('editSave', 'remote', 'Neues Ziel/Ordner mit Leerzeichen', paths=[edited],
                               editFile=edit['editFile'], editDigest=saved['editDigest'])
        assert conflict['editConflict'] and (site / edited).read_text() == 'Änderung auf Server'
        assert Path(edit['editFile']).read_text() == 'Lokale Änderung'
        file_action('mkdir', 'remote', name='Verschoben')
        moved = file_action('relocate', 'remote', paths=['Neues Ziel'], targetDirectory='Verschoben')
        assert moved['movedEntries'] == [{'source':'Neues Ziel','target':'Verschoben/Neues Ziel'}]
        assert (site / 'Verschoben' / 'Neues Ziel' / 'Ordner mit Leerzeichen' / 'umbenannt.php').read_text() == 'Änderung auf Server'
        file_action('delete', 'remote', paths=['Verschoben'])
        assert not (site / 'Neues Ziel').exists()

        first = operation('backup', backupScope={'files':True, 'database':False})
        archive_export = root / 'archivexport'
        archive_export.mkdir()
        operation('manageFiles', snapshot=first['snapshot'], fileAction={
            'command': 'export', 'side': 'archive', 'directory': 'Ordner mit Leerzeichen', 'localRoot': str(archive_export),
            'paths': ['Ordner mit Leerzeichen/größer.php'],
        })
        assert (archive_export / 'größer.php').read_bytes() == content
        assert operation('verify')['message'] == 'Gesicherte Daten erfolgreich geprüft.'
        first_restore = Path(operation('restore', snapshot=first['snapshot'], restoreDestination=str(restore))['folder'])
        assert not (first_restore / 'site' / 'ausschluss').exists()
        assert not (first_restore / 'site' / 'Verweis').exists()
        assert (first_restore / 'site' / 'leer.txt').stat().st_size == 0
        assert (first_restore / 'site' / 'Ordner mit Leerzeichen' / 'größer.php').read_bytes() == content
        for filename, data in small.items():
            assert (first_restore / 'site' / 'Ordner mit Leerzeichen' / filename).read_bytes() == data

        (folder / 'größer.php').unlink()
        (folder / 'neu.txt').write_text('Änderung')
        second = operation('backup', backupScope={'files':True, 'database':False})
        second_restore = Path(operation('restore', snapshot=second['snapshot'], restoreDestination=str(restore))['folder'])
        assert not (second_restore / 'site' / 'Ordner mit Leerzeichen' / 'größer.php').exists()
        assert (second_restore / 'site' / 'Ordner mit Leerzeichen' / 'neu.txt').read_text() == 'Änderung'

        selection = ['Ordner mit Leerzeichen/neu.txt']
        proposed = file_action('serverTrashPlan', 'remote', 'Ordner mit Leerzeichen', paths=selection)['trashPlan']
        assert proposed['permanentOnly'] and proposed['permanent'] == 1
        assert (site / selection[0]).exists()
        reply = file_action('serverTrashApply', 'remote', 'Ordner mit Leerzeichen',
                            paths=selection, trashToken=proposed['token'])
        assert reply['trashReceipts'] == []
        assert not (site / selection[0]).exists()

print('SFTP-Verbindungsprüfung, Dateitransfer, Dateiaktionen und inkrementelle Wiederherstellung geprüft.')
