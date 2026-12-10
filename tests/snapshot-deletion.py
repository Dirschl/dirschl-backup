#!/usr/bin/env python3
"""Verify protected deletions and the independence of remaining snapshots."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid


project = Path(__file__).resolve().parents[1]
bundle = Path(os.environ.get('DIRSCHL_BACKUP_BUNDLE', project / 'App/DIRSCHL Backup.app'))
engine = bundle / 'Contents/Resources/backup.py'

with tempfile.TemporaryDirectory() as name:
    root = Path(name)
    site, destination, restore = (root / path for path in ('site', 'archives', 'restore'))
    for folder in (site, destination, restore):
        folder.mkdir()
    profile = {'id': str(uuid.uuid4()).upper(), 'name': 'Test', 'transport': 'local',
               'root': str(site), 'databaseMode': 'none', 'encryptArchive': False}
    environment = {**os.environ, 'DIRSCHL_BACKUP_WORK_DIR': str(root/'work'), 'RESTIC_CACHE_DIR': str(root/'cache')}

    def call(action, **options):
        payload = {'profile': profile, 'destination': str(destination), 'action': action,
                   'repositoryPassword': 'fixture-only', **options}
        result = subprocess.run(['/usr/bin/python3', '-B', str(engine)], input=json.dumps(payload),
                                capture_output=True, text=True, env=environment)
        records = [json.loads(line) for line in result.stdout.splitlines()]
        assert result.returncode == 0, (records, result.stderr)
        return records[-1]

    def backup(content, encrypted=False):
        profile['encryptArchive'] = encrypted
        (site/'index.txt').write_text(content)
        return call('backup')['snapshot']

    def remove(ids, *, confirmed=False, all=False, include_encrypted=True):
        return call('deleteSnapshots', includeEncryptedSnapshots=include_encrypted,
                    snapshotDeletion={'ids': ids, 'confirmed': confirmed, 'all': all})

    plain_old = backup('older plain')
    encrypted_old = backup('older encrypted', encrypted=True)
    encrypted_keep = backup('remaining encrypted', encrypted=True)
    plain_newest = backup('remaining plain')
    listed = call('snapshots')['snapshots']
    assert {snapshot['id'] for snapshot in listed} == {plain_old, encrypted_old, plain_newest, encrypted_keep}
    assert listed[0]['id'] == plain_newest, listed
    assert 'snapshotDeletionError' in remove([plain_newest])
    assert 'snapshotDeletionError' in remove([plain_old, encrypted_old, encrypted_keep, plain_newest], all=True)
    assert 'snapshotDeletionError' in remove([plain_old], all=True, confirmed=True)
    assert 'snapshotDeletionError' in remove([plain_old, 'plain-' + '0'*32], confirmed=True)
    assert call('snapshots')['snapshots'] == listed

    deleted = remove([plain_old, encrypted_old])
    assert set(deleted['removedSnapshotIDs']) == {plain_old, encrypted_old}, deleted
    assert 'snapshotDeletionError' not in deleted and deleted['snapshotHistoryComplete']
    assert {item['id'] for item in deleted['snapshots']} == {plain_newest, encrypted_keep}
    assert not list((destination/'Test'/'Sicherungsstände').glob('.dirschl-delete-*'))
    for identifier, expected in ((plain_newest, 'remaining plain'), (encrypted_keep, 'remaining encrypted')):
        restored = Path(call('restore', snapshot=identifier, restoreDestination=str(restore))['folder'])
        assert (restored/'site/index.txt').read_text() == expected

    scoped = remove([plain_newest], all=True, confirmed=True, include_encrypted=False)
    assert scoped['removedSnapshotIDs'] == [plain_newest] and not scoped['snapshotHistoryComplete']
    assert call('snapshots')['snapshots'][0]['id'] == encrypted_keep
    assert 'snapshotDeletionError' in remove([encrypted_keep])
    last = remove([encrypted_keep], confirmed=True, all=True)
    assert last['removedSnapshotIDs'] == [encrypted_keep] and last['snapshotHistoryComplete'] and last['snapshots'] == []
    assert call('snapshots')['snapshots'] == []

print('Einzeln löschen, neuesten und alle schützen, Ordnerscope und Wiederherstellung nach restic prune geprüft.')
