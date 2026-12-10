#!/usr/bin/env python3
"""Preserve canonically equivalent remote names without changing either source."""
from contextlib import contextmanager
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
import uuid

bundle = Path(os.environ.get(
    'DIRSCHL_BACKUP_BUNDLE', Path(__file__).resolve().parents[1] / 'App' / 'DIRSCHL Backup.app'
))
spec = importlib.util.spec_from_file_location('backup_engine', bundle / 'Contents' / 'Resources' / 'backup.py')
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

folder = 'images/Deutschland/Alto\u0308tting/Erlbach/thumbnail'
first = folder + '/D_AÖ_Erlbach_Baum nähe Haizing (Dirschl Johann)_IT6A5219.jpg'
second = folder + '/D_AO\u0308_Erlbach_Baum na\u0308he Haizing (Dirschl Johann)_IT6A5219.jpg'
cafe = 'Café'
cafe_alternative = 'Cafe\u0301'
payloads = {first:b'first!',second:b'second',cafe+'/Foto.jpg':b'cafe-A',cafe_alternative+'/Foto.jpg':b'cafe-B'}
stamp = 1700000000
parents = [['dir','/'.join(folder.split('/')[:index+1])] for index in range(len(folder.split('/')))]
variants = [['dir',cafe],['file',cafe+'/Foto.jpg',6,stamp],
            ['dir',cafe_alternative],['file',cafe_alternative+'/Foto.jpg',6,stamp]]
selected = parents + [['file',first,6,stamp],['file',second,6,stamp]] + variants

with tempfile.TemporaryDirectory(prefix='dirschl-unicode-test-') as name:
    root = Path(name).resolve()
    assert engine.backup_name_key(root)(first) == engine.backup_name_key(root)(second)
    dest = root/'backups'
    dest.mkdir()
    restore = root/'restore'
    restore.mkdir()
    downloads = []

    @contextmanager
    def connector(profile, key, job, **_):
        stream = io.BytesIO()
        for index, (path, size, modified) in enumerate(job['files']):
            content = payloads[path]
            assert size == len(content) and modified == stamp
            downloads.append(path)
            digest = hashlib.sha256(content).digest()
            stream.write(engine.DIRECT_HEADER.pack(index, 0, 0) + digest)
            stream.write(engine.DIRECT_HEADER.pack(index, 0, size) + content + digest)
        stream.write(engine.DIRECT_HEADER.pack(*engine.DIRECT_END))
        stream.seek(0)
        yield stream

    with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(root/'work'),'RESTIC_CACHE_DIR':str(root/'cache')}), \
         patch.object(engine,'direct_key',return_value='test-only'), \
         patch.object(engine,'direct_inventory',side_effect=lambda *_, **__: selected.copy()), \
         patch.object(engine,'direct_response',side_effect=connector), \
         patch.object(engine,'progress'):
        for encrypted in (False, True):
            profile = {'id':str(uuid.uuid4()),'name':f'Unicode-{encrypted}','transport':'https',
                       'directConnectorURL':'https://example.test/','databaseMode':'none','encryptArchive':encrypted}
            request = {'profile':profile,'destination':str(dest),'repositoryPassword':'test-only','action':'backup'}
            selected[:] = parents + [['file',first,6,stamp],['file',second,6,stamp]] + variants
            downloads.clear()
            first_run = engine.operation(request)
            assert set(downloads) == payloads.keys()
            assert 'Kollidierende Dateinamen' in first_run['message']
            assert 'geprüft' in engine.operation({**request,'action':'verify'})['message']

            def check(snapshot):
                info = engine.operation({**request,'action':'restore','snapshot':snapshot,'restoreDestination':str(restore)})
                restored = Path(info['folder'])
                names = json.loads((restored/engine.UNICODE_PATHS_FILE).read_text())
                assert len(set(names.values())) == len(names)
                for path, content in payloads.items():
                    assert (restored/'site'/names.get(path,path)).read_bytes() == content
                assert names and all(path != names[path] for path in names)
                reply = engine.operation({**request,'action':'browseArchive','snapshot':snapshot,'directory':folder})
                assert len(reply['entries']) == 2

            check(first_run['snapshot'])
            downloads.clear()
            assert engine.operation(request)['estimatedBytes'] == 24
            assert not downloads
            # Even with identical lengths and mtimes, a changed enumeration order may
            # never attribute one spelling's previously stored bytes to the other.
            selected[:] = parents + [['file',second,6,stamp],['file',first,6,stamp]] + variants[2:] + variants[:2]
            check(engine.operation(request)['snapshot'])
            downloads.clear()
            engine.operation(request)
            assert not downloads

print('Kanonisch gleiche Datei- und Ordnernamen bleiben lesbar und verschlüsselt vollständig erhalten.')
