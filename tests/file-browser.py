#!/usr/bin/env python3
"""Browse and selectively restore real directory and Restic snapshots."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch
import uuid

bundle=Path(os.environ.get('DIRSCHL_BACKUP_BUNDLE',
    Path(__file__).resolve().parents[1]/'App'/'DIRSCHL Backup.app'))
spec=importlib.util.spec_from_file_location('backup_engine',bundle/'Contents'/'Resources'/'backup.py')
engine=importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

https_profile={'id':str(uuid.uuid4()),'transport':'https','directConnectorURL':'https://example.test/'}
https_profile['directConnectorIdentity']=engine.direct_identity(https_profile)
with patch.object(engine, 'iter_direct_inventory', return_value=iter([
    ('dir', 'uploads'), ('dir', 'uploads/deep'), ('file', 'uploads/deep/example.txt', 12, 1700000000),
    ('dir', 'uploads-old'), ('file', 'uploads-old/example.txt', 15, 1700000001),
])) as inventory, contextlib.redirect_stdout(io.StringIO()) as stream:
    reply=engine.operation({
        'action':'manageFiles', 'profile':https_profile,
        'directConnectorKey':'a'*64, 'fileAction':{'command':'compareTree','side':'remote','directory':'uploads'},
    })
    inventory.assert_called_once()
    paths={item['path'] for line in stream.getvalue().splitlines() for item in json.loads(line)['entryBatch']}
    assert paths=={'uploads/deep','uploads/deep/example.txt'} and reply['entryCount']==2

with tempfile.TemporaryDirectory(prefix='dirschl-browser-test-') as name:
    root=Path(name).resolve()
    site=root/'source'
    site.mkdir()
    contents={'uploads/nested/record.txt':b'archived version',
              'uploads/other.txt':b'other content',
              'literal[?]*.txt':b'literal pattern chars',
              'literalx.txt':b'sibling',
              'index.html':b'homepage'}
    for name,value in contents.items():
        path=site/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(value)
        os.utime(path, (1700000000,1700000000))
    (site/'uploads'/'empty').mkdir()
    destination=root/'backup'
    restore=root/'restore'
    destination.mkdir()
    restore.mkdir()
    with patch.object(engine,'progress'), patch.dict(os.environ, {
        'DIRSCHL_BACKUP_WORK_DIR':str(root/'work'),'RESTIC_CACHE_DIR':str(root/'restic-cache'),
    }):
        for encrypted in (True,False):
            profile={'id':str(uuid.uuid4()),'name':f'Browser Test {encrypted}','transport':'local','root':str(site),
                     'encryptArchive':encrypted,'databaseMode':'none'}
            base={'profile':profile,'destination':str(destination),'repositoryPassword':'test-only'}
            backup=engine.operation({**base,'action':'backup'})
            snapshot=backup['snapshot']
            archive={**base,'snapshot':snapshot}
            before=set(restore.iterdir())
            entries=engine.operation({**archive,'action':'browseArchive','directory':''})['entries']
            assert {row['path'] for row in entries}=={'uploads','literal[?]*.txt','literalx.txt','index.html'}
            assert entries[0]['path']=='uploads' and entries[0]['directory'] and entries[0]['size'] is None
            assert entries[0]['modified'] > 0
            assert entries[-1]['size']==len(contents[entries[-1]['path']])
            assert entries[-1]['modified'] == 1700000000
            nested=engine.operation({**archive,'action':'browseArchive','directory':'uploads'})['entries']
            assert {row['path'] for row in nested}=={'uploads/nested','uploads/other.txt','uploads/empty'}
            assert engine.operation({**archive,'action':'compareArchiveFolder','directory':'uploads'})['entries']==nested
            assert engine.operation({**archive,'action':'compareArchiveFolder','directory':'absent'})['entries']==[]
            for folder, expected in (
                ('uploads', {'uploads/nested','uploads/nested/record.txt','uploads/other.txt','uploads/empty'}),
                ('uploads/empty', set()),
                ('absent', set()),
            ):
                stream=io.StringIO()
                with contextlib.redirect_stdout(stream):
                    comparison=engine.operation({**archive,'action':'compareArchiveTree','directory':folder})
                paths={item['path'] for line in stream.getvalue().splitlines() for item in json.loads(line)['entryBatch']}
                assert paths==expected and comparison['entryCount']==len(expected)
            hints={'command':'folderHints','side':'archive','directory':'','paths':['uploads']}
            assert engine.operation({**archive,'action':'manageFiles','fileAction':hints})['subfolderPaths']==['uploads']
            hints.update(directory='uploads',paths=['uploads/nested','uploads/empty'])
            assert engine.operation({**archive,'action':'manageFiles','fileAction':hints})['subfolderPaths']==[]
            preview_entry = 'uploads/nested/record.txt'
            preview_action = {'command':'open','side':'remote','directory':'uploads/nested','paths':[preview_entry],
                              'previewSize':len(contents[preview_entry]),'previewModified':1700000000}
            preview_request = {**base,'action':'previewSavedFile','previewSnapshots':[snapshot],'fileAction':preview_action}
            cached = engine.operation(preview_request)
            assert cached['previewSource'] == 'backup' and Path(cached['previewFile']).read_bytes() == contents[preview_entry]
            if encrypted:
                shutil.rmtree(cached['previewFolder'])
            else:
                assert 'previewFolder' not in cached
            for change in ({'previewModified':1700000001}, {'previewSize':0}, {'paths':['uploads/nested/absent.txt']}):
                result = engine.operation({**preview_request,'fileAction':{**preview_action,**change}})
                assert result == {'previewFile':None,'previewSource':'missing'}
            stream=io.StringIO()
            with contextlib.redirect_stdout(stream):
                reply=engine.operation({**archive,'action':'searchArchive'})
            indexed=[entry for line in stream.getvalue().splitlines() for entry in json.loads(line)['entryBatch']]
            assert reply['entryCount']==len(indexed)
            assert {entry['path'] for entry in indexed}==set(contents)|{'uploads','uploads/nested','uploads/empty'}
            assert set(restore.iterdir())==before, 'Browsing must not extract files.'
            for entry in ('literal[?]*.txt','uploads/nested','uploads/empty'):
                result=engine.operation({**archive,'action':'restoreEntry','directory':entry,'restoreDestination':str(restore)})
                selected=Path(result['folder'])
                exported=selected
                for item in Path('site',entry).parts:
                    exported=exported.parent
                if selected.is_file():
                    assert selected.read_bytes()==contents[entry]
                    assert [p for p in exported.rglob('*') if p.is_file()]==[selected]
                elif entry=='uploads/empty':
                    assert selected.is_dir() and not list(selected.iterdir())
                else:
                    assert (selected/'record.txt').read_bytes()==contents['uploads/nested/record.txt']
                    assert not (selected.parent/'other.txt').exists()
            try:
                engine.operation({**archive,'action':'browseArchive','directory':'../'})
            except engine.BackupError:
                pass
            else:
                raise AssertionError('The archive browser must reject parent traversal.')

print('Archivordner in beiden Formaten angezeigt und durchsucht. Datei, Unterordner und leerer Ordner gezielt wiederhergestellt.')
