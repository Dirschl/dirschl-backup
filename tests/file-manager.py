#!/usr/bin/env python3
"""Exercise the file manager with isolated local, FTPS and SSH filesystems."""
import errno
import ftplib
import importlib.util
import os
from pathlib import Path
import shutil
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch
import uuid

project=Path(__file__).resolve().parents[1]
resources=Path(os.environ.get('DIRSCHL_BACKUP_RESOURCES',project/'Resources'))
spec=importlib.util.spec_from_file_location('backup_engine',resources/'backup.py')
engine=importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class FTPSFixture:
    def __init__(self,root):
        self.root=root
        self.corrupt=False

    def path(self,name):
        if not (name=='/site' or name.startswith('/site/')):
            raise AssertionError('The test must remain in the configured FTP root.')
        return self.root / name.removeprefix('/site').lstrip('/')

    def mlsd(self,folder,facts):
        assert facts==['type','size','modify']
        for target in self.path(folder).iterdir():
            kind='OS.unix=slink' if target.is_symlink() else 'dir' if target.is_dir() else 'file'
            stat=target.lstat()
            yield target.name,{'type':kind,'size':str(stat.st_size),
                               'modify':datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime('%Y%m%d%H%M%S')}

    def mkd(self,path):
        self.path(path).mkdir()

    def rmd(self,path):
        self.path(path).rmdir()

    def delete(self,path):
        self.path(path).unlink()

    def rename(self,source,destination):
        self.path(source).rename(self.path(destination))

    def storbinary(self,command,source,blocksize,callback):
        assert command.startswith('STOR ')
        with self.path(command[5:]).open('wb') as target:
            for data in iter(lambda:source.read(blocksize),b''):
                target.write(data)
                callback(data)
            if self.corrupt:
                target.seek(0)
                target.write(b'X')

    def retrbinary(self,command,callback,blocksize):
        assert command.startswith('RETR ')
        with self.path(command[5:]).open('rb') as file:
            for data in iter(lambda:file.read(blocksize),b''):
                callback(data)

    def close(self):
        pass


with tempfile.TemporaryDirectory(prefix='dirschl-manager-test-') as name:
    root=Path(name).resolve()
    local=root/'mac'
    remote=root/'remote'
    local.mkdir()
    remote.mkdir()
    fixture=FTPSFixture(remote)
    profile={'id':str(uuid.uuid4()),'name':'Test','transport':'ftps','root':'/site','host':'test.invalid'}
    base={'profile':profile,'action':'manageFiles','ftpPassword':'test-only'}
    def action(command,side,directory='',*,active_backups=(),background_backups=(),**options):
        request={'command':command,'side':side,'directory':directory,'localRoot':str(local),**options}
        return engine.operation({**base,'fileAction':request,'activeBackupTargets':active_backups,
                                 'possibleBackgroundTargets':background_backups})

    with patch.object(engine,'open_ftps',return_value=fixture), patch.object(engine,'progress'), \
         patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')}):
        source_folder = local/'Konfliktprojekt'
        published = remote/source_folder.name
        source_folder.mkdir()
        published.mkdir()
        (source_folder/'gleich.txt').write_text('Mac')
        (source_folder/'neu.txt').write_text('neu')
        (published/'gleich.txt').write_text('Web')
        (published/'bleibt.txt').write_text('bleibt')
        folder_job = dict(paths=[source_folder.name], reportFileConflicts=True)
        folder_conflict, = action('copy','local',**folder_job)['fileConflicts']
        assert folder_conflict['source']['directory'] and folder_conflict['target']['directory']
        assert not (published/'neu.txt').exists()
        report = action('copy','local',**folder_job,fileConflictDecision={**folder_conflict,'merge':True})
        file_conflict, = report['fileConflicts']
        assert file_conflict['source']['path'] == source_folder.name + '/gleich.txt'
        assert (published/'gleich.txt').read_text() == 'Web'
        assert (published/'neu.txt').read_text() == 'neu' and (published/'bleibt.txt').read_text() == 'bleibt'
        (published/'gleich.txt').write_text('neuere Serverfassung')
        again, = action('copy','local',**folder_job,fileConflictDecision=file_conflict)['fileConflicts']
        assert (published/'gleich.txt').read_text() == 'neuere Serverfassung'
        action('copy','local',**folder_job,fileConflictDecision={**again,'name':'Kopie.txt'})
        assert (published/'Kopie.txt').read_text() == 'Mac'
        action('copy','local',**folder_job,fileConflictDecision=again)
        assert (published/'gleich.txt').read_text() == 'Mac'
        action('copy','local',**folder_job,fileConflictDecision={**folder_conflict,'name':'Projektkopie'})
        assert (remote/'Projektkopie'/'gleich.txt').read_text() == 'Mac'
        shutil.rmtree(source_folder)
        shutil.rmtree(published)
        shutil.rmtree(remote/'Projektkopie')

        destination=local/'Backups'
        destination.mkdir()
        backup={'profile':profile,'destination':str(destination)}
        storage,_=engine.profile_storage(backup,create=True)
        with engine.backup_locks(backup):
            protected=[backup]
            assert action('list','local',active_backups=protected)['entries']
            action('mkdir','local',name='Parallel',active_backups=protected)
            action('mkdir','remote',name='Parallel',active_backups=protected)
            (remote/'Parallel'/'test.txt').write_text('Parallel gelesen')
            assert action('list','remote','Parallel',active_backups=protected)['entries']
            action('copy','remote','Parallel',paths=['Parallel/test.txt'],targetDirectory='Parallel',active_backups=protected)
            assert (local/'Parallel'/'test.txt').read_text() == 'Parallel gelesen'
            try:
                action('delete','local',paths=['Backups'],active_backups=protected)
            except engine.BackupError as error:
                assert 'laufenden Sicherungsziel' in str(error)
            else:
                raise AssertionError('The running backup target must not be deleted.')
            try:
                action('delete','local',paths=['Backups'],background_backups=protected)
            except engine.BackupError as error:
                assert 'laufenden Sicherungsziel' in str(error)
            else:
                raise AssertionError('The background backup target must not be deleted.')
            assert storage.is_dir()
        shutil.rmtree(local/'Parallel')
        shutil.rmtree(remote/'Parallel')
        action('delete','local',paths=['Backups'],background_backups=[backup])
        (local/'Sea of Lights').mkdir()
        (local/'Taglöhner').mkdir()
        (local/'Taglöhner'/'Datei.txt').write_text('Probe')
        (local/'Taglöhner'/'Verweis').symlink_to(root)
        if (local/'Sea Of Lights').is_dir():
            assert action('list','local','Sea Of Lights')['entries'] == []
        moved = action('relocate','local',paths=['Taglöhner'],targetDirectory='Sea of Lights')
        assert action('list','local','Sea of Lights/Taglöhner')['entries'][0]['name'] == 'Datei.txt'
        history = action('replayLocal','local',historyChanges=moved['localChanges'])
        assert (local/'Taglöhner'/'Datei.txt').exists()
        assert not (local/'Sea of Lights'/'Taglöhner').exists()
        action('replayLocal','local',historyChanges=history['localChanges'])
        assert (local/'Sea of Lights'/'Taglöhner'/'Datei.txt').exists()
        trash = root/'test-trash'
        trash.mkdir()

        def trash_fixture(paths):
            moved = []
            for path in paths:
                target = trash/path.name
                path.rename(target)
                moved.append({'source':str(path),'target':str(target)})
            return {'moved':moved}

        with patch.object(engine,'local_trash',trash_fixture):
            removed = action('trash','local','Sea of Lights',paths=['Sea of Lights/Taglöhner'])
        assert not (local/'Sea of Lights'/'Taglöhner').exists()
        assert (trash/'Taglöhner'/'Verweis').is_symlink()
        restored = action('replayLocal','local',historyChanges=removed['localChanges'])
        assert (local/'Sea of Lights'/'Taglöhner'/'Datei.txt').read_text() == 'Probe'
        action('replayLocal','local',historyChanges=restored['localChanges'])
        (local/'Sea of Lights'/'Taglöhner').mkdir()
        (local/'Sea of Lights'/'Taglöhner'/'Bestehend').touch()
        try:
            action('replayLocal','local',historyChanges=removed['localChanges'])
        except engine.BackupError as error:
            assert 'existiert bereits' in str(error)
        else:
            raise AssertionError('Undo must preserve a replacement at the original path.')
        assert (trash/'Taglöhner'/'Datei.txt').exists()
        shutil.rmtree(local/'Sea of Lights')
        action('mkdir','local',name='Entwurf')
        action('mkdir','remote',name='Archiv')
        for side, parent in (('local', local/'Entwurf'), ('remote', remote/'Archiv')):
            assert 'angelegt' in action('createFile',side,parent.name,name='Notiz.txt')['message']
            file = parent/'Notiz.txt'
            assert file.is_file() and file.stat().st_size == 0
            file.write_text('Bestehender Inhalt')
            try:
                action('createFile',side,parent.name,name=file.name)
            except engine.BackupError as error:
                assert 'existiert bereits' in str(error)
            else:
                raise AssertionError('Creating a file must preserve an existing name.')
            assert file.read_text() == 'Bestehender Inhalt'
            file.unlink()
        (local/'Entwurf'/'Vorlage.txt').write_text('Inhalt')
        action('rename','local','Entwurf',paths=['Entwurf/Vorlage.txt'],name='vorlage.txt')
        assert [item.name for item in (local/'Entwurf').iterdir()] == ['vorlage.txt']
        action('rename','local',paths=['Entwurf'],name='Neuer Entwurf')
        assert (local/'Neuer Entwurf'/'vorlage.txt').read_text() == 'Inhalt'
        (local/'Neuer Entwurf'/'vorlage.txt').unlink()
        action('rename','local',paths=['Neuer Entwurf'],name='Entwurf')
        (local/'Entwurf'/'seite.html').write_bytes(b'<h1>Test</h1>')
        (local/'Entwurf'/'leer').mkdir()
        favorites=root/'Favorit außerhalb der Mac-Ansicht'
        favorites.mkdir()
        (local/'ablegen.txt').write_bytes(b'local drag')
        action('relocate','local',paths=['ablegen.txt'],localTargetRoot=str(favorites))
        assert (favorites/'ablegen.txt').read_bytes()==b'local drag' and not (local/'ablegen.txt').exists()
        (local/'ablegen.txt').write_bytes(b'keep both versions on conflict')
        try:
            action('relocate','local',paths=['ablegen.txt'],localTargetRoot=str(favorites))
        except engine.BackupError:
            pass
        else:
            raise AssertionError('A favorite must not overwrite an existing file.')
        assert (local/'ablegen.txt').read_bytes()==b'keep both versions on conflict'
        assert (favorites/'ablegen.txt').read_bytes()==b'local drag'
        (local/'ablegen.txt').unlink()
        across=local/'externes-volume.txt'
        across.write_bytes(b'copy before removing source')
        real_rename=Path.rename
        def cross_volume(path, target):
            if path==across and target==favorites/across.name:
                raise OSError(errno.EXDEV,'different test volumes')
            return real_rename(path,target)
        with patch.object(Path,'rename',cross_volume):
            action('relocate','local',paths=[across.name],localTargetRoot=str(favorites))
        assert not across.exists() and (favorites/across.name).read_bytes()==b'copy before removing source'
        try:
            action('relocate','local',paths=['Entwurf'],localTargetRoot=str(local/'Entwurf'/'leer'))
        except engine.BackupError:
            pass
        else:
            raise AssertionError('A favorite cannot move a folder into itself.')
        visible=action('list','local')['entries']
        assert [(item['name'],item['directory']) for item in visible]==[('Entwurf',True)]
        action('copy','local',paths=['Entwurf'])
        assert (local/'Entwurf'/'seite.html').read_bytes()==(remote/'Entwurf'/'seite.html').read_bytes()
        assert (remote/'Entwurf'/'leer').is_dir()
        relocated = action('relocate','remote',paths=['Entwurf'],targetDirectory='Archiv')
        assert relocated['movedEntries'] == [{'source':'Entwurf','target':'Archiv/Entwurf'}]
        assert not (remote/'Entwurf').exists()
        action('rename','remote','Archiv',paths=['Archiv/Entwurf'],name='Umbenannter Entwurf')
        assert (remote/'Archiv'/'Umbenannter Entwurf'/'seite.html').is_file()
        action('rename','remote','Archiv',paths=['Archiv/Umbenannter Entwurf'],name='Entwurf')
        action('rename','remote','Archiv/Entwurf',paths=['Archiv/Entwurf/seite.html'],name='start.html')
        assert (remote/'Archiv'/'Entwurf'/'start.html').is_file()
        result=action('open','remote','Archiv/Entwurf',paths=['Archiv/Entwurf/start.html'])
        preview=Path(result['previewFile'])
        assert preview.read_bytes()==b'<h1>Test</h1>'
        shutil.rmtree(preview.parent)
        result=action('open','local','Entwurf',paths=['Entwurf/seite.html'])
        assert Path(result['previewFile'])==local/'Entwurf'/'seite.html'

        action('mkdir','local',name='Ruecklauf')
        action('move','remote','Archiv',paths=['Archiv/Entwurf'],targetDirectory='Ruecklauf')
        assert not (remote/'Archiv'/'Entwurf').exists()
        assert (local/'Ruecklauf'/'Entwurf'/'start.html').read_bytes()==b'<h1>Test</h1>'
        assert (local/'Ruecklauf'/'Entwurf'/'leer').is_dir()
        action('move','local','Ruecklauf',paths=['Ruecklauf/Entwurf'],targetDirectory='Archiv')
        assert not (local/'Ruecklauf'/'Entwurf').exists()
        assert (remote/'Archiv'/'Entwurf'/'start.html').read_bytes()==b'<h1>Test</h1>'
        action('delete','remote','Archiv',paths=['Archiv/Entwurf'])
        assert not (remote/'Archiv'/'Entwurf').exists()

        action('mkdir','remote',name='uploads')
        (remote/'uploads'/'einzeln.jpg').write_bytes(b'selected upload')
        (remote/'uploads'/'bleibt.jpg').write_bytes(b'other upload')
        action('mkdir','local',name='Aus Uploads')
        action('move','remote','uploads',paths=['uploads/einzeln.jpg'],targetDirectory='Aus Uploads')
        assert (local/'Aus Uploads'/'einzeln.jpg').read_bytes()==b'selected upload'
        assert not (remote/'uploads'/'einzeln.jpg').exists()
        assert (remote/'uploads'/'bleibt.jpg').read_bytes()==b'other upload'
        action('copy','remote','uploads',paths=['uploads/bleibt.jpg'],targetDirectory='Aus Uploads')
        (remote/'uploads'/'zweite.jpg').write_bytes(b'second selection')
        (remote/'uploads'/'dritte.jpg').write_bytes(b'third selection')
        reply=action('move','remote','uploads',paths=['uploads/bleibt.jpg','uploads/zweite.jpg','uploads/dritte.jpg'],
                     targetDirectory='Aus Uploads')
        assert '2 Einträge verschoben.' in reply['message'] and '„bleibt.jpg“' in reply['message']
        assert (local/'Aus Uploads'/'zweite.jpg').read_bytes()==b'second selection'
        assert (local/'Aus Uploads'/'dritte.jpg').read_bytes()==b'third selection'
        assert (remote/'uploads'/'bleibt.jpg').read_bytes()==b'other upload'
        assert not (remote/'uploads'/'zweite.jpg').exists() and not (remote/'uploads'/'dritte.jpg').exists()

        (local/'konflikt.txt').write_bytes(b'local new')
        (remote/'konflikt.txt').write_bytes(b'remote original')
        reply=action('move','local',paths=['konflikt.txt'])
        assert '0 Einträge verschoben.' in reply['message'] and '„konflikt.txt“' in reply['message']
        assert (local/'konflikt.txt').read_bytes()==b'local new'
        assert (remote/'konflikt.txt').read_bytes()==b'remote original'

        fixture.corrupt=True
        (local/'checksum.txt').write_bytes(b'verify before deleting')
        try:
            action('move','local',paths=['checksum.txt'])
        except engine.BackupError:
            pass
        else:
            raise AssertionError('A corrupted upload must not be published.')
        assert (local/'checksum.txt').is_file() and not (remote/'checksum.txt').exists()
        assert not list(remote.glob('.dirschl-transfer-*'))
        fixture.corrupt=False

        protected=root/'outside.txt'
        protected.write_bytes(b'outside')
        (remote/'Archiv'/'link').symlink_to(protected)
        (remote/'Archiv'/'sibling.txt').write_bytes(b'must remain')
        try:
            action('delete','remote',paths=['Archiv'])
        except engine.BackupError:
            pass
        else:
            raise AssertionError('Recursive deletion must reject unsupported entries before removing any files.')
        assert protected.read_bytes()==b'outside' and (remote/'Archiv'/'sibling.txt').is_file()
        try:
            action('mkdir','remote',name='../escape')
        except engine.BackupError:
            pass
        else:
            raise AssertionError('Paths outside the configured root must be rejected.')
        assert not (root/'escape').exists()

        backup_root=root/'backup'
        backup_root.mkdir()
        with patch.dict(os.environ, {'RESTIC_CACHE_DIR':str(root/'cache')}):
            backup=engine.operation({
                'profile':{**profile,'transport':'local','root':str(local),'databaseMode':'none','encryptArchive':True},
                'destination':str(backup_root),'repositoryPassword':'test-only','action':'backup',
            })
            archived={**base,'destination':str(backup_root),'repositoryPassword':'test-only','snapshot':backup['snapshot']}
            result=engine.operation({**archived,'fileAction':{'command':'open','side':'archive','directory':'Entwurf',
                                                             'paths':['Entwurf/seite.html']}})
            preview=Path(result['previewFile'])
            assert preview.read_bytes()==b'<h1>Test</h1>'
            for parent in preview.parents:
                if parent.name.startswith('dirschl-vorschau-'):
                    shutil.rmtree(parent)
                    break
            result=engine.operation({**archived,'fileAction':{'command':'copy','side':'archive','directory':'',
                                                             'paths':['Entwurf'],'targetDirectory':''}})
            assert (remote/'Entwurf'/'seite.html').read_bytes()==b'<h1>Test</h1>'
            assert 'aus der Sicherung' in result['message']

    ssh_site = root/'ssh-web'
    folder = ssh_site/"Projekte ' 2026"
    (folder/'Leer').mkdir(parents=True)
    page = folder/'Über uns.html'
    page.write_bytes(b'website')
    (folder/'extern').symlink_to(local, target_is_directory=True)
    (ssh_site/'dirschl-backup-0123456789abcdef0123456789abcdef.php').touch()
    fake_ssh = root/'ssh-fixture'
    fake_ssh.write_text('#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
    fake_ssh.chmod(0o700)
    ssh_profile = {**profile,'transport':'ssh','root':str(ssh_site),'user':''}

    def ssh_action(command, directory='', **options):
        request = {'command':command,'side':'remote','directory':directory,'localRoot':str(local),**options}
        return engine.operation({'action':'manageFiles','profile':ssh_profile,'fileAction':request})

    with patch.object(engine,'ssh_settings',return_value=([str(fake_ssh)],'test.invalid')), \
         patch.object(engine,'open_ftps',side_effect=AssertionError('SSH must not open FTPS.')), \
         patch.object(engine,'progress'), patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')}):
        assert [entry['name'] for entry in ssh_action('list')['entries']] == [folder.name]
        children = ssh_action('list',folder.name)['entries']
        assert [entry['name'] for entry in children] == ['Leer',page.name]
        assert children[1]['size'] == len(b'website') and children[1]['modified'] > 0
        preview = Path(ssh_action('open',folder.name,paths=[children[1]['path']])['previewFile'])
        try:
            assert preview.read_bytes() == page.read_bytes()
        finally:
            shutil.rmtree(preview.parents[1])
        assert '1 Eintrag kopiert' in ssh_action('copy',paths=[folder.name])['message']
        assert (local/folder.name/page.name).read_bytes() == page.read_bytes()
        assert (local/folder.name/'Leer').is_dir()
        assert not (local/folder.name/'extern').exists()
        assert '0 Einträge kopiert' in ssh_action('copy',paths=[folder.name])['message']
        assert 'angelegt' in ssh_action('mkdir',folder.name,name='Neuer Ordner')['message']
        assert (folder/'Neuer Ordner').is_dir()
        nested = folder/'Neuer Ordner'
        assert 'angelegt' in ssh_action('createFile',f'{folder.name}/{nested.name}',name="Notiz '2026.txt")['message']
        note = nested/"Notiz '2026.txt"
        assert note.is_file() and note.stat().st_size == 0
        note.write_text('Original')
        try:
            ssh_action('createFile',f'{folder.name}/{nested.name}',name=note.name)
        except engine.BackupError as error:
            assert 'existiert bereits' in str(error)
        else:
            raise AssertionError('SSH file creation must preserve an existing file.')
        assert note.read_text() == 'Original'
        note.unlink()

        upload_source = local/'Entwurf'
        upload_folder = upload_source/"Mediendaten ' 2026"
        (upload_folder/'Leerer Ordner').mkdir(parents=True)
        (upload_folder/'Grüße.txt').write_bytes(b'transfer')
        (upload_source/'Leer.txt').touch()
        (upload_source/'Vorhanden.txt').write_bytes(b'local copy')
        (folder/'Vorhanden.txt').write_bytes(b'server copy')
        (upload_source/'Verweis.txt').write_bytes(b'must not follow a link')
        (folder/'Verweis.txt').symlink_to(page)
        sample = [f'Entwurf/{name}' for name in (upload_folder.name,'Leer.txt','Vorhanden.txt','Verweis.txt')]
        result = ssh_action('copy','Entwurf',side='local',paths=sample,targetDirectory=folder.name)
        assert '2 Einträge kopiert' in result['message'] and 'Verweis.txt' in result['message'], result
        assert (folder/upload_folder.name/'Grüße.txt').read_bytes() == b'transfer'
        assert (folder/upload_folder.name/'Leerer Ordner').is_dir()
        assert (folder/'Leer.txt').stat().st_size == 0
        assert (folder/'Vorhanden.txt').read_bytes() == b'server copy' and page.read_bytes() == b'website'
        assert (folder/'Verweis.txt').is_symlink()
        assert not list(folder.glob('.dirschl-transfer-*'))

        incoming = upload_source/'Konflikt'
        incoming.mkdir()
        (incoming/'nicht-einfügen.txt').touch()
        real_run = engine.run
        def create_destination_before_publish(args, **options):
            if any('mv -n "$entry"' in argument for argument in args):
                (folder/'Konflikt').mkdir()
            return real_run(args, **options)
        with patch.object(engine,'run',side_effect=create_destination_before_publish):
            result = ssh_action('copy','Entwurf',side='local',paths=['Entwurf/Konflikt'],targetDirectory=folder.name)
        assert '0 Einträge kopiert' in result['message'] and not list((folder/'Konflikt').iterdir())
        assert not list(folder.glob('.dirschl-transfer-*'))

        with patch.dict(os.environ, {'RESTIC_CACHE_DIR':str(root/'cache')}):
            result = engine.operation({**archived,'profile':ssh_profile,
                                       'fileAction':{'command':'copy','side':'archive','directory':'Entwurf',
                                                     'paths':['Entwurf/seite.html'],'targetDirectory':folder.name}})
        assert 'aus der Sicherung' in result['message'] and (folder/'seite.html').read_bytes() == b'<h1>Test</h1>'
        assert not list(folder.glob('.dirschl-transfer-*'))

        in_flight = folder/'.dirschl-transfer-in-progress'
        in_flight.mkdir()
        (in_flight/'partial.txt').touch()
        backup_copy = root/'ssh-backup-copy'
        engine.rsync_website(ssh_profile,backup_copy,[],False)
        assert not (backup_copy/folder.name/in_flight.name).exists()
        assert (backup_copy/folder.name/'seite.html').read_bytes() == b'<h1>Test</h1>'

        opened = ssh_action('editOpen',folder.name,paths=[children[1]['path']])
        working = Path(opened['editFile'])
        assert working.read_bytes() == page.read_bytes()
        page.chmod(0o640)
        old_path = children[1]['path']
        assert 'umbenannt' in ssh_action('rename',folder.name,paths=[old_path],name='Start.html')['message']
        page = folder/'Start.html'
        assert page.read_bytes() == b'website'
        assert 'umbenannt' in ssh_action('rename',paths=[folder.name],name='Projektordner')['message']
        folder = ssh_site/'Projektordner'
        page = folder/page.name
        edited_path = f'{folder.name}/{page.name}'
        try:
            ssh_action('rename',folder.name,paths=[edited_path],name='Leer')
        except engine.BackupError as error:
            assert 'existiert bereits' in str(error)
        else:
            raise AssertionError('Rename must not overwrite an existing folder.')
        assert (folder/'Leer').is_dir() and page.read_bytes() == b'website'
        working.write_bytes(b'local edit')
        saved = ssh_action('editSave',folder.name,paths=[edited_path],
                           editFile=str(working),editDigest=opened['editDigest'])
        assert saved['editDigest'] == engine.file_digest(page).hex()
        assert page.read_bytes() == b'local edit' and page.stat().st_mode & 0o777 == 0o640
        working.write_bytes(b'another local change')
        page.write_bytes(b'another server change')
        conflict = ssh_action('editSave',folder.name,paths=[edited_path],
                              editFile=str(working),editDigest=saved['editDigest'])
        assert conflict['editConflict'] is True
        assert working.read_bytes() == b'another local change' and page.read_bytes() == b'another server change'
        try:
            ssh_action('list',f'{folder.name}/extern')
        except engine.BackupError as error:
            assert 'symbolisch verlinkt' in str(error)
        else:
            raise AssertionError('The SSH browser must not follow symlinks out of the website.')

        temporary = folder/'Alter Entwurf'
        (temporary/'Unterordner').mkdir(parents=True)
        (temporary/'Unterordner'/'Datei.txt').touch()
        (temporary/'Verweis').symlink_to(page)
        assert 'umbenannt' in ssh_action('rename',folder.name,paths=[f'{folder.name}/Alter Entwurf'],
                                        name='Neuer Entwurf')['message']
        temporary = folder/'Neuer Entwurf'
        assert '1 Einträge gelöscht' in ssh_action('delete',folder.name,paths=[f'{folder.name}/{temporary.name}'])['message']
        assert not temporary.exists() and page.read_bytes() == b'another server change'
        (folder/'Quelle').mkdir()
        (folder/'Quelle'/'Verschieben.txt').write_bytes(b'moved')
        (folder/'Ordner').mkdir()
        (folder/'Ordner'/'Datei.txt').touch()
        (folder/'Eigenständige Datei.txt').write_bytes(b'second')
        (folder/'Zielordner').mkdir()
        (folder/'Zielordner'/'Eigenständige Datei.txt').write_bytes(b'collision')
        items = [f'{folder.name}/Ordner',f'{folder.name}/Eigenständige Datei.txt']
        try:
            ssh_action('relocate',folder.name,paths=items,targetDirectory=f'{folder.name}/Zielordner')
        except engine.BackupError as error:
            assert 'existiert bereits' in str(error)
        else:
            raise AssertionError('The destination collision must prevent the whole move.')
        assert (folder/'Ordner'/'Datei.txt').exists()
        assert (folder/'Zielordner'/'Eigenständige Datei.txt').read_bytes() == b'collision'
        moved = ssh_action('relocate',folder.name,paths=items,targetDirectory=f'{folder.name}/Quelle')
        assert moved['movedEntries'] == [{'source':item,'target':f'{folder.name}/Quelle/{item.rpartition("/")[2]}'}
                                         for item in items]
        assert (folder/'Quelle'/'Ordner'/'Datei.txt').exists() and not (folder/'Ordner').exists()
        assert (folder/'Quelle'/'Eigenständige Datei.txt').read_bytes() == b'second'

        private_base = root/'trash-private'
        private_base.mkdir(mode=0o700)
        ssh_profile['serverTrashDirectory'] = str(private_base.resolve())
        path = f'{folder.name}/Vorhanden.txt'
        plan = ssh_action('serverTrashPlan',folder.name,paths=[path])['trashPlan']
        assert plan['retained'] == 1 and not plan['permanent']
        receipt, = ssh_action('serverTrashApply',folder.name,paths=[path],trashToken=plan['token'])['trashReceipts']
        assert not (ssh_site/path).exists()
        assert (private_base/'.dirschl-backup-trash'/receipt['id']/'data').read_bytes() == b'server copy'
        listed, = ssh_action('serverTrashList')['trashRecords']
        assert listed['id'] == receipt['id'] and listed['path'] == path
        unrelated = {**ssh_profile,'id':str(uuid.uuid4())}
        request = {'action':'manageFiles','profile':unrelated,'fileAction':{
            'command':'serverTrashList','side':'remote','directory':''}}
        assert engine.operation(request)['trashRecords'] == []
        request['fileAction'].update(command='serverTrashPurge',trashReceipt=receipt['id'])
        try:
            engine.operation(request)
        except engine.BackupError as error:
            assert 'nicht mehr verfügbar' in str(error)
        else:
            raise AssertionError('A profile must not be able to purge another profile’s receipt.')
        mac_download = root/'mac-download'
        mac_download.mkdir()
        ssh_action('serverTrashDownload',localRoot=str(mac_download),trashReceipt=receipt['id'],trashOriginalPath=path)
        assert (mac_download/'Vorhanden.txt').read_bytes() == b'server copy'
        ssh_action('serverTrashRestore',folder.name,trashReceipts=[receipt['id']])
        assert (ssh_site/path).read_bytes() == b'server copy'

print('Mac-, FTPS- und SSH-Dateiverwaltung einschließlich Verschieben mit Konfliktschutz geprüft.')
