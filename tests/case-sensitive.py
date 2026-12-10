#!/usr/bin/env python3
"""Back up and restore case-distinct files from a regular macOS backup target."""
import importlib.util
import os
from pathlib import Path
import tempfile
import uuid
from unittest.mock import patch


bundle = Path(os.environ.get(
    'DIRSCHL_BACKUP_BUNDLE', Path(__file__).resolve().parents[1] / 'App' / 'DIRSCHL Backup.app'
))
spec = importlib.util.spec_from_file_location('backup_engine', bundle / 'Contents' / 'Resources' / 'backup.py')
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

with tempfile.TemporaryDirectory(prefix='dirschl-backup-case-test-') as scratch:
    scratch = Path(scratch).resolve()
    work = scratch / 'work'
    destination = scratch / 'backups'
    destination.mkdir()
    assert engine.backup_name_key(scratch)('Services') == engine.backup_name_key(scratch)('services')
    where = 'wp-content/plugins/seo-by-rank-math-pro/includes/modules/link-genius'
    contents = {where + '/Services/sample.php':b'uppercase',where + '/services/sample.php':b'lowercase'}
    inventory = [['dir','/'.join(where.split('/')[:index+1])] for index in range(len(where.split('/')))]
    for path, body in contents.items():
        inventory.extend([['dir',str(Path(path).parent)],['file',path,len(body),1700000000]])
    profile = {'id':str(uuid.uuid4()),'name':'Case Backup','transport':'ftps','root':'/test','host':'test.invalid',
               'user':'test-only','databaseMode':'none','encryptArchive':True,'directConnectorEnabled':True,
               'directConnectorURL':'https://test.invalid/'}
    request = {'profile':profile,'action':'backup','destination':str(destination),'repositoryPassword':'test-only'}

    received = []

    def transfer(profile, key, target, downloads):
        for _,path,_,modified in downloads:
            path.write_bytes(contents[path.relative_to(target).as_posix()])
            os.utime(path,(modified,modified))
            received.append(path.relative_to(target).as_posix())

    with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(work)}), \
         patch.object(engine,'direct_key',return_value='test-only'), \
         patch.object(engine,'direct_inventory',return_value=inventory) as list_files, \
         patch.object(engine,'direct_download',side_effect=transfer), \
         patch.object(engine,'progress'):
        result = engine.operation(request)
        assert result['estimatedBytes'] == sum(map(len,contents.values()))
        assert list_files.call_count == 2, 'The first try must detect the collision and retry on APFS.'
        assert not list(work.glob('*.sparsebundle'))
        assert engine.operation({**request,'action':'verify'})['message']

        ordinary = scratch / 'ordinary-restore'
        ordinary.mkdir()
        try:
            engine.operation({**request, 'action':'restore', 'snapshot':result['snapshot'],
                              'restoreDestination':str(ordinary)})
        except engine.RestoreNameCollision:
            assert not list(ordinary.iterdir())
        else:
            raise AssertionError('The case-insensitive restore must report the collision.')

        with engine.case_sensitive_workspace(work,'test-restore',keep_image=True) as restore:
            report = engine.operation({**request, 'action':'restore', 'snapshot':result['snapshot'],
                                       'restoreDestination':str(restore)})
            restored_folder = Path(report['folder']).name
            for path,body in contents.items():
                assert (Path(report['folder'])/'site'/path).read_bytes() == body

        retained = engine.case_sensitive_image(work,'test-restore')
        assert retained.is_dir() and not restore.exists()
        with engine.case_sensitive_workspace(work,'test-restore') as reopened:
            for path,body in contents.items():
                assert (reopened/restored_folder/'site'/path).read_bytes() == body
        assert not retained.exists() and not reopened.exists()

        engine.operation(request)
        assert list_files.call_count == 3, 'Subsequent backups should go straight to case-sensitive APFS.'
        assert not list(work.glob('*.sparsebundle'))

    plain_profile = {**profile,'id':str(uuid.uuid4()),'name':'Plain Case Backup',
                     'transport':'https','encryptArchive':False}
    plain_request = {**request,'profile':plain_profile,'repositoryPassword':''}
    mount = destination/'Plain-Case-Backup'/engine.PLAIN_CASE_MOUNT
    available = [entry for entry in inventory if not entry[1].startswith(where+'/services')]
    try:
        with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(work)}), \
             patch.object(engine,'direct_key',return_value='test-only'), \
             patch.object(engine,'direct_inventory',side_effect=lambda *_:available.copy()) as list_files, \
             patch.object(engine,'direct_download',side_effect=transfer), \
             patch.object(engine,'progress'):
            initial = engine.operation(plain_request)
            assert not mount.exists()
            available[:] = inventory
            received.clear()
            result = engine.operation(plain_request)
            assert mount.is_mount() and (mount.parent/engine.PLAIN_CASE_IMAGE).is_dir()
            assert received == [where+'/services/sample.php'], 'Reuse the verified capitalized file from the earlier backup.'
            assert list_files.call_count == 3
            result_id = result['snapshot']
            engine.run(['/usr/bin/hdiutil','detach','-quiet',str(mount)],timeout=60)
            snapshots = engine.operation({**plain_request,'action':'snapshots'})['snapshots']
            assert {item['id'] for item in snapshots} == {initial['snapshot'],result_id}
            paths = {item['id']:Path(item['folder']) for item in snapshots}
            assert mount in paths[result_id].parents and mount not in paths[initial['snapshot']].parents
            for path, body in contents.items():
                assert (paths[result_id]/'site'/path).read_bytes() == body
            listing = engine.operation({**plain_request,'action':'browseArchive','snapshot':result_id,'directory':where})
            assert {entry['name'] for entry in listing['entries']} == {'Services','services'}
            assert engine.operation({**plain_request,'action':'verify'})['message']
            try:
                engine.operation({**plain_request,'action':'restore','snapshot':result_id,'restoreDestination':str(ordinary)})
            except engine.RestoreNameCollision:
                assert not list(ordinary.iterdir())
            else:
                raise AssertionError('The case-insensitive destination must reject the colliding paths.')
            with engine.case_sensitive_workspace(work,'test-plain-restore') as restore:
                reply = engine.operation({**plain_request,'action':'restore','snapshot':result_id,
                                          'restoreDestination':str(restore)})
                for path, body in contents.items():
                    assert (Path(reply['folder'])/'site'/path).read_bytes() == body
            received.clear()
            engine.operation(plain_request)
            assert not received and list_files.call_count == 4
            assert not list(mount.parent.glob('.in-arbeit-*'))
    finally:
        if mount.is_mount():
            engine.run(['/usr/bin/hdiutil','detach','-quiet',str(mount)],timeout=60)

print('Verschlüsselte und lesbare Backups: Services und services getrennt gesichert, geprüft und wiederhergestellt.')
