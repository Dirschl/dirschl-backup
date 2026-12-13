#!/usr/bin/env python3
"""Exercise the shipped PHP connector and backup engine with synthetic files."""
import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch


bundle = Path(os.environ.get('DIRSCHL_BACKUP_BUNDLE', Path(__file__).resolve().parents[1] / 'App' / 'DIRSCHL Backup.app'))
resources = Path(os.environ.get('DIRSCHL_BACKUP_RESOURCES', bundle / 'Contents' / 'Resources'))
sys.path.insert(0, str(resources))
spec = importlib.util.spec_from_file_location('backup_engine', resources / 'backup.py')
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


def test_large_browser_listing():
    class Response(io.BytesIO):
        status = 200

        def getheader(self, _name, default=None):
            return default

    records = [{'name':f'Bild_{i:05d}_Straße_hochaufgelöst.jpg','kind':'file',
                'size':8388608,'modified':1700000000} for i in range(50000)]
    data = json.dumps(records, ensure_ascii=False).encode()
    assert len(data) > 4 * 1024 * 1024
    with patch.object(engine,'direct_key',return_value='test-only'), \
         patch.object(engine,'direct_response',return_value=contextlib.nullcontext(Response(data))):
        tree = engine.DirectFileTree({'profile':{'transport':'https'}})
        entries = tree.listing('uploads')
    assert len(entries) == len(records)
    assert entries[-1]['path'] == 'uploads/' + records[-1]['name']
    assert entries[-1]['modified'] == 1700000000

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        engine.write_reply({'entries':entries})
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[-1] == {'entries':[], 'entryCount':len(entries)}
    assert [entry for batch in messages[:-1] for entry in batch['entryBatch']] == entries

    for malformed in (b'[{}', b'[{},]', b'[{}] false'):
        try:
            list(engine.read_browser_listing(io.BytesIO(malformed)))
        except engine.BackupError:
            pass
        else:
            raise AssertionError('Ungültige Ordnerliste angenommen.')


test_large_browser_listing()


def test_wordpress_core_repair(payload, site):
    import wordpress_core

    version = b"<?php\n$wp_version = '6.8.3';\n"
    release = {'wp-includes/version.php': version, 'wp-admin/index.php': b'official index',
               'wp-admin/admin.php': b'official admin', 'readme.html': b'optional readme'}
    official = {path: hashlib.md5(data, usedforsecurity=False).hexdigest() for path, data in release.items()}
    (site / 'wp-admin').mkdir()
    (site / 'wp-includes').mkdir()
    (site / 'wp-includes/version.php').write_bytes(version)
    (site / 'wp-admin/index.php').write_bytes(b'changed index')
    additional = site / 'wp-admin/extra.php'
    additional.write_bytes(b'additional file')
    additional.chmod(0o640)
    profile = {**payload['profile'], 'encryptArchive': False}
    request = {**payload, 'profile': profile}

    def reference(release_version, locale, path, checksum, directory, release_directory=None):
        assert (release_version, locale, checksum) == ('6.8.3', 'en_US', official[path])
        result = directory / Path(path).name
        result.write_bytes(release[path])
        return result

    compare = wordpress_core.compare
    with patch.object(wordpress_core, 'release_checksums', return_value=official), \
         patch.object(wordpress_core, 'compare', side_effect=lambda folder, progress: compare(folder, progress, lambda *_: official)), \
         patch.object(wordpress_core, 'reference_file', side_effect=reference):
        saved = engine.operation({**request, 'action': 'backup', 'wordpressCoreCheckEnabled': True})
        identifier = saved['snapshot']
        assert saved['wordpressCoreReport']['optionalMissingCount'] == 1
        kinds = {item['path']: item['kind'] for item in saved['wordpressCoreReport']['issues']}
        assert kinds == {'wp-admin/admin.php': 'missing', 'wp-admin/index.php': 'modified',
                         'wp-admin/extra.php': 'additional', 'readme.html': 'optionalMissing'}

        def repair(path, kind):
            return engine.operation({**request, 'action': 'repairWordPressCore', 'snapshot': identifier,
                                     'wordpressRepair': {'path': path, 'kind': kind}})

        # The SHA-256 guard must reject a stale deletion even after the initial download.
        original_remove = engine.DirectUploadTree.remove_compared_core_file

        def replace_before_remove(tree, path, digest):
            (site / path).write_bytes(b'new live file')
            return original_remove(tree, path, digest)

        with patch.object(engine.DirectUploadTree, 'remove_compared_core_file', replace_before_remove):
            try:
                repair('wp-admin/extra.php', 'additional')
            except engine.BackupError as error:
                assert 'konnte nicht bestätigt werden' in str(error)
            else:
                raise AssertionError('A changed server file must survive a stale deletion.')
        assert additional.read_bytes() == b'new live file'
        additional.write_bytes(b'additional file')
        (site / 'wp-includes/version.php').write_bytes(version.replace(b'6.8.3', b'6.8.4'))
        try:
            repair('wp-admin/admin.php', 'missing')
        except engine.BackupError as error:
            assert 'weicht vom geprüften Sicherungsstand ab' in str(error)
        else:
            raise AssertionError('A newer WordPress installation must never get files from the older release.')
        assert not (site / 'wp-admin/admin.php').exists()
        (site / 'wp-includes/version.php').write_bytes(version)

        batch = engine.operation({**request, 'action': 'repairWordPressCore', 'snapshot': identifier,
                                  'wordpressRepair': {'kind': 'missing', 'paths': ['wp-admin/admin.php', 'readme.html']}})
        assert not batch['wordpressRepairErrors']
        assert {receipt['path'] for receipt in batch['wordpressCoreReport']['liveRepairs']} == {'wp-admin/admin.php', 'readme.html'}
        repair('wp-admin/extra.php', 'additional')
        report = repair('wp-admin/index.php', 'modified')['wordpressCoreReport']
        assert len(report['liveRepairs']) == 4
        assert not additional.exists()
        assert all((site / path).read_bytes() == data for path, data in release.items())
        assert {receipt['path'] for receipt in report['liveRepairs']} == set(kinds)
        check = engine.operation({**request, 'action': 'compareWordPressCore', 'snapshot': identifier})
        assert check['wordpressCoreReport']['issueCount'] == 4
        assert check['wordpressCoreReport']['liveRepairs'] == report['liveRepairs']
        entries = engine.list_security_quarantine(request)['quarantineEntries']
        assert {item['path'] for item in entries} >= {'wp-admin/index.php', 'wp-admin/extra.php'}
        latest = engine.operation({**request, 'action': 'backup', 'wordpressCoreCheckEnabled': True})
        assert latest['wordpressCoreReport']['state'] == 'matches'


def test_server_trash(payload, site, private_base):
    def request(command, paths=(), **options):
        return engine.operation({**payload,'action':'manageFiles','fileAction':{
            'command':'serverTrash'+command,'side':'remote','directory':'','paths':list(paths),**options}})

    def plan(name, **options):
        return request('Plan',[name],**options)['trashPlan']

    def sparse(path, size):
        with path.open('wb') as file:
            file.truncate(size)

    folder = site/'trash-mix'
    folder.mkdir()
    (folder/'small.txt').write_text('recoverable')
    sparse(folder/'limit.dat',100_000_000)
    sparse(folder/'over-limit.dat',100_000_001)
    sparse(folder/'video.dat',8_000_000_000)
    proposed = plan(folder.name)
    assert proposed['permanent'] == 2 and proposed['permanentBytes'] == 8_100_000_001
    assert proposed['retained'] == 3 and proposed['retainedBytes'] == 100_000_011
    store = private_base/'.dirschl-backup-trash'
    assert not store.exists(), 'A proposal must leave the filesystem untouched.'
    (folder/'small.txt').write_text('different length after applying the plan')
    try:
        request('Apply',[folder.name],trashToken=proposed['token'])
    except engine.BackupError as error:
        assert 'geändert' in str(error)
    else:
        raise AssertionError('A stale deletion proposal must not be used.')
    assert (folder/'video.dat').exists()
    receipt, = request('Apply',[folder.name],trashToken=plan(folder.name)['token'])['trashReceipts']
    assert not folder.exists()
    stored = store/receipt['id']/'data'
    assert sorted(path.name for path in stored.iterdir()) == ['limit.dat','small.txt']
    records = request('List')['trashRecords']
    assert len(records) == 1, (records,receipt,json.loads((stored.parent/'record.json').read_text()))
    listed, = records
    assert listed['id'] == receipt['id'] and listed['path'] == folder.name and listed['directory']
    contents = request('Contents',trashReceipt=receipt['id'])['entries']
    assert {item['path'] for item in contents} == {'data/small.txt','data/limit.dat'}
    destination = private_base/'downloaded'
    destination.mkdir()
    request('Download',trashReceipt=receipt['id'],trashPath='data/small.txt',trashOriginalPath=folder.name,
            localRoot=str(destination))
    assert (destination/'small.txt').read_bytes() == (stored/'small.txt').read_bytes()
    assert (stored/'small.txt').is_file(), 'Downloading must leave the original in the trash.'
    preview = request('Preview',trashReceipt=receipt['id'],trashPath='data/small.txt',trashOriginalPath=folder.name)
    assert Path(preview['previewFile']).read_bytes() == (stored/'small.txt').read_bytes()
    Path(preview['previewFile']).unlink()
    Path(preview['previewFolder']).rmdir()
    folder.mkdir()
    try:
        request('Restore',trashReceipts=[receipt['id']])
    except engine.BackupError as error:
        assert 'existiert bereits' in str(error)
    else:
        raise AssertionError('Restore must not overwrite an existing folder.')
    folder.rmdir()
    restored, = request('Restore',trashReceipts=[receipt['id']])['trashReceipts']
    assert (folder/'small.txt').read_text() == 'different length after applying the plan'
    assert (folder/'limit.dat').stat().st_size == 100_000_000
    sparse(folder/'new-large.dat',100_000_001)
    try:
        request('Redo',[folder.name],trashIdentities=[restored['identity']])
    except engine.BackupError as error:
        assert 'geändert' in str(error)
    else:
        raise AssertionError('Redo must never permanently delete newly added files.')
    (folder/'new-large.dat').unlink()
    receipt, = request('Redo',[folder.name],trashIdentities=[restored['identity']])['trashReceipts']

    full = site/'trash-full'
    full.mkdir()
    for index in range(10):
        sparse(full/f'{index}.dat',100_000_000)
    proposed = plan(full.name)
    assert proposed['full'] and proposed['retainedBytes'] == 1_000_000_000
    try:
        request('Apply',[full.name],trashToken=proposed['token'])
    except engine.BackupError as error:
        assert 'voll' in str(error)
    else:
        raise AssertionError('The capacity limit must be checked before applying.')
    assert len(list(full.iterdir())) == 10
    permanent = plan(full.name,trashPermanent=True)
    assert permanent['permanentOnly'] and permanent['permanent'] == 10
    assert request('Apply',[full.name],trashToken=permanent['token'],trashPermanent=True)['trashReceipts'] == []
    assert not full.exists()

    record = store/receipt['id']/'record.json'
    saved = json.loads(record.read_text())
    record.write_text(json.dumps({**saved,'expires':0}))
    request('Maintenance')
    assert not record.parent.exists()
    profile = payload['profile']
    profile.update(serverTrashFileLimitMB=125,serverTrashCapacityMB=125,serverTrashRetentionDays=30)
    custom = site/'larger.dat'
    sparse(custom,125_000_000)
    proposed = plan(custom.name)
    assert proposed['retainedBytes'] == 125_000_000 and proposed['permanent'] == 0
    assert proposed['retentionDays'] == 30 and not proposed['full']
    now = int(time.time())
    receipt, = request('Apply',[custom.name],trashToken=proposed['token'])['trashReceipts']
    assert now + 30*86400 <= receipt['expires'] <= int(time.time()) + 30*86400
    spare = site/'spare.txt'
    spare.write_text('busy')
    assert plan(spare.name)['full']
    assert request('Purge',trashReceipt=receipt['id'])['trashRemoved'] == [receipt['id']]
    assert request('List')['trashRecords'] == [] and not plan(spare.name)['full']
    assert not (store/receipt['id']).exists()
    spare.unlink()

    names = ['group-a.txt','group-b.txt']
    for name in names:
        (site/name).write_text(name)

    def trash_group():
        proposal = request('Plan',names)['trashPlan']
        return request('Apply',names,trashToken=proposal['token'])['trashReceipts']

    selection = trash_group()
    downloads = [{'receipt':item['id'],'path':'data','originalPath':item['path']} for item in selection]
    (destination/names[0]).write_text('existing download')
    batch = request('Download',trashDownloads=downloads,localRoot=str(destination))
    assert 'existiert bereits' in batch['moveError']
    assert (destination/names[0]).read_text() == 'existing download'
    assert (destination/names[1]).read_text() == names[1]
    assert {item['id'] for item in request('List')['trashRecords']} == {item['id'] for item in selection}
    restored = request('Restore',trashReceipts=[item['id'] for item in selection])['trashReceipts']
    assert [item['path'] for item in restored] == names
    selection = trash_group()
    ids = [item['id'] for item in selection]
    assert request('Purge',trashReceipts=ids)['trashRemoved'] == ids
    assert request('List')['trashRecords'] == []


def test_automatic_server_trash(engine, site, scratch, url, key):
    root = site/'automatic-trash'
    root.mkdir()
    profile = {'id':str(uuid.uuid4()),'name':'Automatischer Papierkorb','transport':'https',
               'directConnectorURL':url+'automatic-trash/','databaseMode':'none'}
    _, _, _, name = engine.direct_endpoint(profile)
    (root/name).write_text(engine.connector_source(profile,key,uploads=True))
    payload = {'profile':profile,'directConnectorKey':key}
    verify = lambda: engine.operation({**payload,'action':'verifyDirectConnector'})
    failed = verify()
    assert 'serverTrashResolvedDirectory' not in failed and 'HTTP 403' in failed['serverTrashSetupError']
    profile['directConnectorIdentity'] = failed['directConnectorIdentity']
    guarded = scratch/'deny-trash'
    guarded.touch()
    try:
        verified = verify()
        store = (root/engine.SERVER_TRASH_NAME).resolve()
        assert Path(verified['serverTrashResolvedDirectory']) == store
        assert sorted(path.name for path in store.iterdir()) == ['.htaccess','.verified']
        assert 'Require all denied' in (store/'.htaccess').read_text()

        def trash(command, **options):
            return engine.operation({**payload,'action':'manageFiles','fileAction':{
                'command':'serverTrash'+command,'side':'remote','directory':'',**options}})

        folder = root/'download'
        folder.mkdir()
        (folder/'sample.php').write_text('only a test')
        (folder/'.htaccess').write_text('Require all granted\n')
        plan = trash('Plan',paths=['download'])['trashPlan']
        assert plan['retained'] == 2 and plan['permanent'] == 1 and not plan['permanentOnly']
        assert plan['examples'] == ['download/.htaccess'] and (folder/'.htaccess').exists()
        guarded.unlink()
        try:
            trash('Apply',paths=['download'],trashToken=plan['token'])
        except engine.BackupError as error:
            assert 'HTTP 403' in str(error)
        else:
            raise AssertionError('Removing the HTTP protection must prevent adding any data.')
        assert (folder/'sample.php').exists() and (folder/'.htaccess').exists()
        guarded.touch()
        verify()
        receipt, = trash('Apply',paths=['download'],trashToken=plan['token'])['trashReceipts']
        assert (store/receipt['id']/'data'/'sample.php').read_text() == 'only a test'
        assert not (store/receipt['id']/'data'/'.htaccess').exists()
        assert engine.operation({**payload,'action':'browseServer'})['entries'] == []
        assert engine.direct_inventory(profile,key,set()) == []
        trash('Restore',trashReceipts=[receipt['id']])
        assert (folder/'sample.php').read_text() == 'only a test'

        akismet = root/'wp-content'/'plugins'/'akismet'
        akismet.mkdir(parents=True)
        settings = {'paths':['wp-content/plugins/akismet/.htaccess'],'directory':'wp-content/plugins/akismet'}
        source = (root/name).read_text()
        older = source.replace("                           'trashConfigurationFiles' => ALLOW_UPLOADS,\n","").replace(
            '            if ($willDelete) {',
            "            if (!$permanent && $guardedEntry) { throw new \\RuntimeException('Diese Auswahl enthält eine Serverkonfiguration oder einen symbolischen Link. Dafür einen privaten Papierkorbpfad außerhalb der Website einrichten.'); }\n"
            '            if ($willDelete) {')
        for connector in (source,older):
            (root/name).write_text(connector)
            (akismet/'.htaccess').write_text('Require all denied\n')
            proposal = trash('Plan',**settings)['trashPlan']
            assert proposal['permanentOnly'] and proposal['retained'] == 0
            fallback = proposal.get('permanentFallback') is True
            assert fallback == (connector == older)
            assert proposal['examples'] == settings['paths'] and (akismet/'.htaccess').exists()
            try:
                trash('Apply',**settings,trashPermanent=fallback)
            except engine.BackupError as error:
                assert 'neu bestätigen' in str(error)
            else:
                raise AssertionError('A configuration file must never be deleted without a confirmed proposal.')
            assert (akismet/'.htaccess').exists()
            assert trash('Apply',**settings,trashToken=proposal['token'],trashPermanent=fallback)['trashReceipts'] == []
            assert not (akismet/'.htaccess').exists()
            assert (store/'.htaccess').is_file(), 'The guard of the automatic trash must remain in place.'

        website_content = root/'wp-content'
        (akismet/'.htaccess').write_text('Require all denied\n')
        (akismet/'keep.php').write_text('another file inside the selection')
        outside = root/'outside.txt'
        outside.write_text('leave this intact')
        (akismet/'link').symlink_to(outside)
        proposal = trash('Plan',paths=['wp-content'])['trashPlan']
        assert proposal['permanentFallback'] and proposal['permanentOnly'] and proposal['retained'] == 0
        assert set(proposal['examples']) == {'wp-content/plugins/akismet/'+name for name in ('.htaccess','keep.php','link')}
        for options in ({'trashToken':proposal['token']}, {'trashPermanent':True}):
            try:
                trash('Apply',paths=['wp-content'],**options)
            except engine.BackupError:
                pass
            else:
                raise AssertionError('The older connector requires both the permanent mode and the confirmed proposal.')
            assert (akismet/'keep.php').exists() and (akismet/'.htaccess').exists()
        result = trash('Apply',paths=['wp-content'],trashPermanent=True,trashToken=proposal['token'])
        assert result['trashReceipts'] == [] and not website_content.exists()
        assert outside.read_text() == 'leave this intact' and (store/'.htaccess').is_file()
    finally:
        guarded.unlink(missing_ok=True)


class TestFTPS:
    def __init__(self, root):
        self.root = root
        self.uploads = 0

    def mlsd(self, directory, facts):
        assert directory == '/httpdocs' and facts == ['type']
        for path in self.root.iterdir():
            yield path.name, {'type':'dir' if path.is_dir() else 'file'}

    def remote(self, path):
        directory, name = path.rsplit('/',1)
        assert directory == '/httpdocs' and name.startswith('dirschl-backup-') and name.endswith('.php')
        return self.root / name

    def storbinary(self, command, source):
        action, path = command.split(' ',1)
        assert action == 'STOR'
        with self.remote(path).open('xb') as target:
            target.write(source.read())
        self.uploads += 1

    def retrbinary(self, command, receive):
        action, path = command.split(' ',1)
        assert action == 'RETR'
        receive(self.remote(path).read_bytes())

    def rename(self, old, new):
        assert not self.remote(new).exists()
        self.remote(old).rename(self.remote(new))

    def delete(self, path):
        self.remote(path).unlink()

    def close(self):
        pass


class InterruptedReader:
    def __init__(self, source, limit):
        self.source = source
        self.limit = limit

    def read(self, length):
        data = self.source.read(min(length,self.limit))
        self.limit -= len(data)
        return data


with tempfile.TemporaryDirectory(prefix='dirschl-direct-test-') as scratch:
    scratch = Path(scratch)
    site = scratch / 'httpdocs'
    site.mkdir()
    (site / 'leer').mkdir()
    (site / 'exclude').mkdir()
    (site / 'exclude' / 'ignore.txt').write_text('nicht im Sicherungsumfang')
    (site / 'datei-leer').touch()
    outside = scratch / 'outside.txt'
    outside.write_text('außerhalb des Projektordners')
    (site / 'link.txt').symlink_to(outside)
    size = 72 * 1024 * 1024 + 17
    digest = hashlib.sha256()
    with (site / 'video.dat').open('wb') as file:
        for index in range(size // 65536 + 1):
            block = hashlib.shake_256(str(index).encode()).digest(min(65536,size - index * 65536))
            digest.update(block)
            file.write(block)

    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1',0))
        port = reservation.getsockname()[1]
    router = scratch / 'router.php'
    router.write_text("""<?php
$_SERVER['HTTPS'] = 'on';
if (is_file(__DIR__ . '/deny-trash') && str_contains($_SERVER['REQUEST_URI'], '/.dirschl-backup-trash/')) {
    http_response_code(403);
    return true;
}
return false;
""")
    with (scratch / 'php.log').open('wb') as log:
        process = subprocess.Popen(['php','-d','memory_limit=64M','-d','opcache.enable=0','-S',f'127.0.0.1:{port}',
                                    '-t',str(site),str(router)],stdout=log,stderr=log)
        try:
            for _ in range(50):
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.1):
                        break
                except OSError:
                    if process.poll() is not None:
                        raise RuntimeError((scratch/'php.log').read_text())
                    time.sleep(.04)
            else:
                raise RuntimeError('Der lokale PHP-Testserver startet nicht.')

            profile = {'id':str(uuid.uuid4()),'name':'Direkter Test','root':'/httpdocs','transport':'ftps',
                       'host':'test.invalid','user':'test-only','databaseMode':'none','encryptArchive':False,
                       'directConnectorURL':f'https://127.0.0.1:{port}/','excludedFolders':['exclude']}
            key = hashlib.sha256(b'local deterministic test credential').hexdigest()
            payload = {'profile':profile,'action':'installDirectConnector','destination':str(scratch / 'backup'),
                       'ftpPassword':'test-only','directConnectorKey':key}
            Path(payload['destination']).mkdir()
            ftps = TestFTPS(site)

            def loopback(host, port, timeout):
                return http.client.HTTPConnection(host,port,timeout=timeout)

            with patch.object(engine.http.client,'HTTPSConnection',loopback), \
                 patch.object(engine,'open_ftps',return_value=ftps), \
                 patch.object(engine,'progress'), \
                 patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(scratch / 'work')}):
                installation = engine.operation(payload)
                profile.update(directConnectorIdentity=installation['directConnectorIdentity'],directConnectorEnabled=True)
                assert engine.operation(payload)['directConnectorIdentity'] == profile['directConnectorIdentity']
                assert ftps.uploads == 1
                _, _, endpoint, name = engine.direct_endpoint(profile)
                assert key not in (site/name).read_text()
                assert not list(site.glob('dirschl-backup-*-*.php'))

                def request(job, auth=None):
                    headers = {'Content-Type':'application/json'}
                    if auth:
                        headers['Authorization'] = 'Bearer ' + auth
                    with contextlib.closing(loopback('127.0.0.1',port,5)) as connection:
                        connection.request('POST',endpoint,body=json.dumps(job),headers=headers)
                        with connection.getresponse() as response:
                            response.read()
                            return response.status

                assert request({'action':'probe'}) == 401
                assert request({'action':'probe'},'0'*64) == 401
                assert request({'action':'folders','path':'../'},key) == 400
                assert request({'action':'files','files':[['link.txt',outside.stat().st_size,int(outside.stat().st_mtime)]]},key) == 409
                assert request({'action':'files','files':[[name,1,1]]},key) == 400
                assert 'Connector geprüft' in engine.operation({**payload,'action':'probe'})['message']
                assert {'name':'leer','path':'leer'} in engine.operation({**payload,'action':'folders','directory':''})['folders']
                browse={**payload,'action':'browseServer','directory':''}
                listing=engine.operation(browse)['entries']
                assert {item['path'] for item in listing}=={'leer','exclude','video.dat','datei-leer'}
                assert engine.operation({**browse,'directory':'leer'})['entries']==[]
                installed=(site/name).read_text()
                before,after=installed.split("        case 'listing':",1)
                previous_connector=before+"        case 'inventory':"+after.split("        case 'inventory':",1)[1]
                leaf = site / 'exclude' / 'nested'
                leaf.mkdir()
                hints = {**payload, 'action':'manageFiles', 'fileAction':{
                    'command':'folderHints', 'side':'remote', 'directory':'', 'paths':['leer','exclude'],
                }}
                assert engine.operation(hints)['subfolderPaths'] == ['exclude']
                assert request({'action':'folderHints','paths':['../']},key) == 400
                before, after = installed.split("        case 'folderHints':", 1)
                try:
                    (site/name).write_text(before + "        case 'listing':" + after.split("        case 'listing':", 1)[1])
                    assert engine.operation(hints)['subfolderPaths'] == ['exclude']
                finally:
                    (site/name).write_text(installed)
                    leaf.rmdir()
                target = scratch / 'file-manager-target'
                target.mkdir()
                (target/'datei-leer').write_bytes(b'vorhanden')
                transfer = {**payload,'action':'manageFiles','ftpPassword':'','fileAction':{
                    'command':'copy','side':'remote','directory':'','localRoot':str(target),
                    'paths':['datei-leer','leer','exclude'],
                }}
                limited_preview = {**transfer,'fileAction':{**transfer['fileAction'],'command':'open',
                                   'paths':['video.dat'],'previewLimit':32*1024*1024}}
                with patch.object(engine.DirectFileTree,'download',side_effect=AssertionError('Große Vorschau wurde übertragen.')):
                    assert engine.operation(limited_preview) == {'previewNeedsDownload':True}
                with patch.object(engine,'open_ftps',side_effect=AssertionError('Ein eingerichtetes HTTPS-Profil darf kein FTPS öffnen.')):
                    assert engine.operation({**transfer,'fileAction':{**transfer['fileAction'],'command':'list'}})['entries']==listing
                    assert '2 Einträge kopiert' in engine.operation(transfer)['message']
                    assert (target/'leer').is_dir()
                    assert (target/'exclude'/'ignore.txt').read_bytes() == (site/'exclude'/'ignore.txt').read_bytes()
                    assert (target/'datei-leer').read_bytes() == b'vorhanden'
                    assert not list(target.glob('.dirschl-transfer-*'))
                    try:
                        engine.operation({**transfer,'directConnectorKey':'0'*64})
                    except engine.BackupError as error:
                        assert 'Anmeldung' in str(error)
                    else:
                        raise AssertionError('Ein falscher Connector-Schlüssel darf keinen Download auslösen.')
                try:
                    # The normal update path retains Connectors whose listing omitted timestamps.
                    older_listing = installed.replace(", 'modified' => $entry->getMTime()", '')
                    assert older_listing != installed
                    (site/name).write_text(older_listing)
                    calls = []
                    direct_response = engine.direct_response

                    @contextlib.contextmanager
                    def observe_job(profile,key,job,**options):
                        calls.append(job['action'])
                        with direct_response(profile,key,job,**options) as response:
                            yield response

                    with patch.object(engine,'open_ftps',side_effect=AssertionError('Kein FTPS für ältere HTTPS-Connectoren.')), \
                         patch.object(engine,'direct_response',observe_job):
                        result = engine.operation({**transfer,'fileAction':{**transfer['fileAction'],
                                                   'command':'open','paths':['datei-leer']}})
                        preview = Path(result['previewFile'])
                        try:
                            assert preview.is_file() and preview.stat().st_size == 0
                            assert calls == ['listing','inventory','files'], calls
                        finally:
                            preview.unlink()
                            preview.parent.rmdir()
                    (site/name).write_text(previous_connector)
                    assert engine.operation(browse)['entries']==listing
                finally:
                    (site/name).write_text(installed)

                original_body = engine.wordpress_body
                original_response = engine.direct_response
                offsets = []

                @contextlib.contextmanager
                def observe_response(profile, key, job, **options):
                    if job['action'] == 'files':
                        offsets.append(job['offset'])
                    with original_response(profile,key,job,**options) as response:
                        yield response

                @contextlib.contextmanager
                def interrupt_once(response):
                    with original_body(response) as stream:
                        if offsets == [0] and response.getheader('Content-Type') == 'application/vnd.dirschl-backup.direct-files':
                            yield InterruptedReader(stream,2 * engine.DIRECT_FRAME + 1024 * 1024)
                        else:
                            yield stream

                with patch.object(engine,'direct_response',observe_response), patch.object(engine,'wordpress_body',interrupt_once):
                    result = engine.operation({**payload,'action':'backup'})
                assert offsets == [0,2 * engine.DIRECT_FRAME], offsets
                assert result['estimatedBytes'] == size
                snap = next(Path(payload['destination']).rglob(result['snapshot']))
                assert (snap/'site'/'leer').is_dir() and (snap/'site'/'datei-leer').stat().st_size == 0
                assert not (snap/'site'/name).exists() and not (snap/'site'/'link.txt').exists()
                assert not (snap/'site'/'exclude').exists()
                actual = hashlib.sha256()
                with (snap/'site'/'video.dat').open('rb') as file:
                    for block in iter(lambda: file.read(65536),b''):
                        actual.update(block)
                assert actual.hexdigest() == digest.hexdigest()

                retry_target = scratch / 'stream-retry'
                retry_target.mkdir()
                attempts = []

                @contextlib.contextmanager
                def unstable_group(profile, key, job, **options):
                    count = len(job['files'])
                    offset = job['offset']
                    attempts.append((count, offset, options['compressed']))
                    if count > 1 and offset:
                        raise EOFError('Gruppenstream ohne weitere Daten abgebrochen.')
                    with original_response(profile,key,job,**options) as response:
                        yield response

                @contextlib.contextmanager
                def interrupt_group_start(response):
                    with original_body(response) as stream:
                        if len(attempts) == 1:
                            yield InterruptedReader(stream,2 * engine.DIRECT_FRAME + 1024 * 1024)
                        else:
                            yield stream

                downloads = [(None,retry_target/path,(site/path).stat().st_size,int((site/path).stat().st_mtime))
                             for path in ('video.dat','datei-leer')]
                with patch.object(engine,'direct_response',unstable_group), \
                     patch.object(engine,'wordpress_body',interrupt_group_start):
                    engine.direct_download(profile,key,retry_target,downloads,scratch_folder=scratch)
                resume = 2 * engine.DIRECT_FRAME
                expected_attempts = [(2,0,True)] + [(2,resume,True)] * 3 + [(1,resume,False), (1,0,True)]
                assert attempts == expected_attempts, attempts
                assert hashlib.sha256((retry_target/'video.dat').read_bytes()).digest() == digest.digest()
                assert (retry_target/'datei-leer').stat().st_size == 0
                assert not list(scratch.glob('.connector-*'))

                second_site = site / 'zweite'
                second_site.mkdir()
                (second_site/'unchanged.txt').write_text('bleibt')
                (second_site/'removed.txt').write_text('verschwindet')
                (second_site/'changed.txt').write_text('alt')
                https_profile = {'id':str(uuid.uuid4()), 'name':'HTTPS Test', 'transport':'https',
                                 'directConnectorURL':f'https://127.0.0.1:{port}/zweite/', 'databaseMode':'none'}
                https = {'profile':https_profile, 'destination':payload['destination'], 'directConnectorKey':key,
                         'repositoryPassword':'test-only', 'connectorExportDirectory':str(scratch)}
                streamed = []

                @contextlib.contextmanager
                def record_stream(profile, key, job, **options):
                    if job['action'] == 'files':
                        streamed.extend(entry[0] for entry in job['files'])
                    with original_response(profile,key,job,**options) as response:
                        yield response

                with patch.object(engine,'open_ftps',side_effect=AssertionError('Ein HTTPS-Profil darf kein FTPS öffnen.')), \
                     patch.object(engine,'rsync_website',side_effect=AssertionError('Ein HTTPS-Profil darf kein rsync verwenden.')), \
                     patch.object(engine,'direct_response',record_stream):
                    exported = Path(engine.operation({**https,'action':'exportDirectConnector'})['folder'])
                    assert key not in exported.read_text()
                    try:
                        engine.operation({**https,'action':'exportDirectConnector'})
                    except engine.BackupError as error:
                        assert 'existiert bereits' in str(error)
                    else:
                        raise AssertionError('Ein erneuter Export darf keine Datei überschreiben.')
                    exported.rename(second_site/exported.name)
                    connector_file = second_site / exported.name
                    connector_source = connector_file.read_text()
                    version_check = {**https,'action':'inspectDirectConnector'}
                    expected_status = {'version':'1.0.0','uploads':False,'coreRemoval':False}
                    assert engine.operation(version_check)['directConnectorStatus'] == expected_status
                    for unusable_key, detail in (('', 'kein App-Schlüssel'), ('0' * 64, 'lehnt die Anmeldung ab')):
                        try:
                            engine.operation({**version_check,'directConnectorKey':unusable_key})
                        except engine.BackupError as error:
                            assert detail in str(error)
                        else:
                            raise AssertionError('The connector check must require authentication.')
                    legacy_source = (connector_source
                                     .replace("header('X-DIRSCHL-Backup-Connector-Version: ' . CONNECTOR_VERSION);", '')
                                     .replace("'connectorVersion' => CONNECTOR_VERSION,", '')
                                     .replace("'coreRemoval' => ALLOW_UPLOADS,", '')
                                     .replace("const ALLOW_UPLOADS = 'no' === 'yes';", "const ALLOW_UPLOADS = true;"))
                    connector_file.write_text(legacy_source)
                    assert engine.operation(version_check)['directConnectorStatus'] == {
                        'version':None, 'uploads':True, 'coreRemoval':False}
                    assert not (second_site/engine.SERVER_TRASH_NAME).exists()
                    connector_file.write_text(connector_source)
                    proof = engine.operation({**https,'action':'verifyDirectConnector'})
                    assert proof['directConnectorUploads'] is False
                    assert proof['directConnectorStatus'] == expected_status
                    https_profile['directConnectorIdentity'] = proof['directConnectorIdentity']
                    assert 'Connector geprüft' in engine.operation({**https,'action':'probe'})['message']
                    listing = engine.operation({**https,'action':'browseServer'})['entries']
                    assert {entry['path'] for entry in listing} == {'changed.txt','removed.txt','unchanged.txt'}
                    assert engine.operation({**https,'action':'folders'})['folders'] == []
                    first = engine.operation({**https,'action':'backup'})
                    assert sorted(streamed) == ['changed.txt','removed.txt','unchanged.txt']
                    history = engine.operation({**https,'action':'snapshots'})['snapshots']
                    assert history[0]['directConnectorVersion'] == '1.0.0'
                    (second_site/'changed.txt').write_text('neuer Inhalt')
                    (second_site/'removed.txt').unlink()
                    streamed.clear()
                    second = engine.operation({**https,'action':'backup'})
                    assert streamed == ['changed.txt'], streamed
                    assert second['snapshot'] != first['snapshot']
                    result = engine.operation({**https,'action':'restore','snapshot':second['snapshot'],'restoreDestination':str(scratch)})
                    restored = Path(result['folder']) / 'site'
                    assert json.loads((restored.parent/'backup.json').read_text())['directConnectorVersion'] == '1.0.0'
                    assert not (restored/connector_file.name).exists()
                    assert (restored/'unchanged.txt').read_text() == 'bleibt'
                    assert (restored/'changed.txt').read_text() == 'neuer Inhalt'
                    assert not (restored/'removed.txt').exists()

                    plain_destination = scratch/'plain-backup'
                    plain_destination.mkdir()
                    plain = {**https,'profile':{**https_profile,'encryptArchive':False},'destination':str(plain_destination)}
                    engine.operation({**plain,'action':'backup'})
                    plain_snapshot = engine.operation({**plain,'action':'snapshots'})['snapshots'][0]
                    assert plain_snapshot['directConnectorVersion'] == '1.0.0'
                    snapshot_folder = Path(plain_snapshot['folder'])
                    assert json.loads((snapshot_folder/'backup.json').read_text())['directConnectorVersion'] == '1.0.0'
                    assert not (snapshot_folder/'site'/connector_file.name).exists()

                    (second_site/'changed.txt').write_text('Größe beim Inventar')
                    retried = []
                    conflicts = []

                    @contextlib.contextmanager
                    def change_after_inventory(profile, key, job, **options):
                        if job['action'] == 'files':
                            retried.append([entry[0] for entry in job['files']])
                            if len(retried) == 1:
                                (second_site/'changed.txt').write_text('Neue, längere Fassung nach der Dateiliste')
                                (second_site/'unchanged.txt').unlink()
                        try:
                            with original_response(profile,key,job,**options) as response:
                                yield response
                        except engine.DirectSourceConflict:
                            conflicts.append(job['action'])
                            raise

                    with patch.object(engine,'direct_response',change_after_inventory):
                        recovered = engine.operation({**https,'action':'backup'})
                    assert retried == [['changed.txt'], ['changed.txt']] and conflicts == ['files']
                    result = engine.operation({**https,'action':'restore','snapshot':recovered['snapshot'],
                                               'restoreDestination':str(scratch)})
                    restored = Path(result['folder']) / 'site'
                    assert (restored/'changed.txt').read_text() == 'Neue, längere Fassung nach der Dateiliste'
                    assert not (restored/'unchanged.txt').exists()
                    (second_site/'changed.txt').write_text('neuer Inhalt')
                    (second_site/'unchanged.txt').write_text('bleibt')

                    _, _, upload_endpoint, upload_name = engine.direct_endpoint(https_profile)

                    def send_upload(path,data,*,digest=None,auth=key):
                        metadata = json.dumps({'path':path,'size':len(data),'modified':1700000000}).encode()
                        body = struct.pack('!I',len(metadata)) + metadata + data
                        body += hashlib.sha256(data).digest() if digest is None else digest
                        headers = {'Authorization':'Bearer ' + auth,'Content-Type':engine.DIRECT_UPLOAD_TYPE}
                        with contextlib.closing(loopback('127.0.0.1',port,5)) as connection:
                            connection.request('POST',upload_endpoint,body=body,headers=headers)
                            with connection.getresponse() as response:
                                return response.status, json.loads(response.read())

                    def rename_request(path, name):
                        return {**https, 'action':'manageFiles', 'fileAction':{'command':'rename','side':'remote',
                                'directory':path.rpartition('/')[0],'paths':[path],'name':name}}

                    def relocate_request(directory, destination, *paths):
                        return {**https,'action':'manageFiles','fileAction':{'command':'relocate','side':'remote',
                                'directory':directory,'targetDirectory':destination,'paths':list(paths)}}

                    def delete_request(*paths):
                        return {**https, 'action':'manageFiles', 'fileAction':{'command':'delete','side':'remote',
                                'directory':paths[0].rpartition('/')[0],'paths':list(paths)}}

                    assert send_upload('denied.txt',b'denied')[0] == 403
                    assert not (second_site/'denied.txt').exists()
                    try:
                        engine.operation(rename_request('changed.txt','Umbenannt.txt'))
                    except engine.BackupError as error:
                        assert 'nicht freigegeben' in str(error)
                    else:
                        raise AssertionError('A read-only connector must reject rename requests.')
                    headers = {'Authorization':'Bearer ' + key,'Content-Type':'application/json'}
                    with contextlib.closing(loopback('127.0.0.1',port,5)) as connection:
                        connection.request('POST',upload_endpoint,
                                           body=json.dumps({'action':'delete','paths':['changed.txt']}),headers=headers)
                        with connection.getresponse() as response:
                            assert response.status == 403
                    assert (second_site/'changed.txt').is_file()
                    https_profile['directConnectorWriteRequested'] = True
                    private_base = scratch/'private-trash'
                    private_base.mkdir(mode=0o700)
                    https_profile['serverTrashDirectory'] = str(private_base.resolve())
                    new_connector = Path(engine.operation({**https,'action':'exportDirectConnector'})['folder'])
                    assert "ALLOW_UPLOADS = 'yes' === 'yes'" in new_connector.read_text()
                    new_connector.replace(second_site/upload_name)
                    writable = engine.operation({**https,'action':'verifyDirectConnector'})
                    assert writable['directConnectorUploads'] is True, writable
                    assert writable['directConnectorEdits'] is True, writable
                    test_server_trash(https,second_site,private_base)
                    create_folder = {**https,'action':'manageFiles','fileAction':{'command':'mkdir','side':'remote',
                                                                               'directory':'','name':'Neuer Ordner'}}
                    assert 'angelegt' in engine.operation(create_folder)['message']
                    assert (second_site/'Neuer Ordner').is_dir()
                    create_file = {**create_folder,'fileAction':{'command':'createFile','side':'remote',
                                                                 'directory':'Neuer Ordner','name':'Notiz.txt'}}
                    assert 'angelegt' in engine.operation(create_file)['message']
                    note = second_site/'Neuer Ordner'/'Notiz.txt'
                    assert note.is_file() and note.stat().st_size == 0
                    note.write_text('Original')
                    try:
                        engine.operation(create_file)
                    except engine.BackupError as error:
                        assert 'existiert bereits' in str(error)
                    else:
                        raise AssertionError('HTTPS file creation must preserve an existing file.')
                    assert note.read_text() == 'Original'
                    note.unlink()
                    (second_site/'Neuer Ordner'/'Datei.txt').write_text('Inhalt')
                    assert 'umbenannt' in engine.operation(rename_request('Neuer Ordner','Material'))['message']
                    assert not (second_site/'Neuer Ordner').exists()
                    assert 'umbenannt' in engine.operation(rename_request('Material/Datei.txt','Neu.txt'))['message']
                    assert (second_site/'Material'/'Neu.txt').read_text() == 'Inhalt'
                    (second_site/'Material'/'Ziel.txt').write_text('Vorhanden')
                    try:
                        engine.operation(rename_request('Material/Neu.txt','Ziel.txt'))
                    except engine.BackupError as error:
                        assert 'existiert bereits' in str(error)
                    else:
                        raise AssertionError('Rename must not overwrite an existing file.')
                    assert (second_site/'Material'/'Ziel.txt').read_text() == 'Vorhanden'
                    assert (second_site/'Material'/'Neu.txt').read_text() == 'Inhalt'

                    (second_site/'Zielordner').mkdir()
                    (second_site/'Zielordner'/'Ziel.txt').write_text('Bestehend')
                    try:
                        engine.operation(relocate_request('Material','Zielordner','Material/Neu.txt','Material/Ziel.txt'))
                    except engine.BackupError as error:
                        assert 'existiert bereits' in str(error)
                    else:
                        raise AssertionError('Relocation must check existing targets before any move.')
                    assert not (second_site/'Zielordner'/'Neu.txt').exists()
                    assert (second_site/'Material'/'Neu.txt').read_text() == 'Inhalt'
                    result = engine.operation(relocate_request('', 'Zielordner', 'Material', 'unchanged.txt'))
                    assert result['movedEntries'] == [{'source':'Material','target':'Zielordner/Material'},
                                                      {'source':'unchanged.txt','target':'Zielordner/unchanged.txt'}]
                    assert (second_site/'Zielordner'/'Material'/'Neu.txt').read_text() == 'Inhalt'
                    assert not (second_site/'Material').exists()
                    engine.operation(relocate_request('Zielordner','','Zielordner/Material','Zielordner/unchanged.txt'))

                    (second_site/'Material'/'Unterordner').mkdir()
                    (second_site/'Material'/'Unterordner'/'Datei.txt').touch()
                    (second_site/'Material'/'Verweis').symlink_to(scratch,target_is_directory=True)
                    installed = second_site/upload_name
                    current_source = installed.read_text()
                    installed.write_text(current_source.replace("'deletes' => ALLOW_UPLOADS", "'deletes' => false"))
                    try:
                        engine.operation(delete_request('Material'))
                    except engine.BackupError as error:
                        assert 'aktuelle Connector-Datei' in str(error)
                    else:
                        raise AssertionError('A legacy connector must ask for an update before deleting.')
                    assert (second_site/'Material'/'Unterordner'/'Datei.txt').exists()
                    installed.write_text(current_source)
                    (second_site/'Weitere Datei.txt').touch()
                    assert '2 Einträge gelöscht' in engine.operation(delete_request('Material','Weitere Datei.txt'))['message']
                    assert not (second_site/'Material').exists()
                    assert not (second_site/'Weitere Datei.txt').exists()
                    assert scratch.is_dir() and installed.is_file()

                    assert send_upload('bad-key.txt',b'no',auth='0'*64)[0] == 401
                    assert send_upload('../outside.txt',b'no')[0] == 400
                    assert send_upload(upload_name,b'no')[0] == 400
                    assert send_upload('broken.txt',b'no',digest=b'x'*32)[0] == 409
                    assert not (second_site/'broken.txt').exists()
                    (second_site/'out').symlink_to(scratch,target_is_directory=True)
                    assert send_upload('out/bad.txt',b'no')[0] == 409
                    assert not (scratch/'bad.txt').exists()
                    status, reply = send_upload('changed.txt',b'do not replace')
                    assert status == 200 and reply == {'status':'exists'}
                    assert (second_site/'changed.txt').read_text() == 'neuer Inhalt'

                    local_upload = scratch/'upload-source'
                    local_upload.mkdir()
                    (local_upload/'assets').mkdir()
                    (local_upload/'assets'/'blank.txt').touch()
                    (local_upload/'assets'/'wide.bin').write_bytes(digest.digest()*10000)
                    (local_upload/'assets'/'existing.txt').write_text('Mac-Inhalt')
                    (second_site/'assets').mkdir()
                    (second_site/'assets'/'existing.txt').write_text('Server-Inhalt')
                    upload = {**https,'action':'manageFiles','fileAction':{'command':'copy','side':'local',
                              'directory':'','localRoot':str(local_upload),'paths':['assets']}}
                    report = engine.operation(upload)
                    assert '2 Einträge kopiert' in report['message'] and 'existing.txt' in report['message']
                    assert (second_site/'assets'/'wide.bin').read_bytes() == (local_upload/'assets'/'wide.bin').read_bytes()
                    assert (second_site/'assets'/'blank.txt').stat().st_size == 0
                    assert (second_site/'assets'/'existing.txt').read_text() == 'Server-Inhalt'
                    assert '0 Einträge kopiert' in engine.operation(upload)['message']

                    # The queued HTTPS upload leaves an existing folder untouched until a decision.
                    reports = {**upload['fileAction'], 'reportFileConflicts': True}
                    folder_reply = engine.operation({**upload, 'queuedUploads': [{'id': 'folder', 'action': reports}]})
                    folder_conflict, = folder_reply['uploadResults']['folder']['fileConflicts']
                    assert folder_conflict['target']['directory'] is True
                    assert (second_site/'assets'/'existing.txt').read_text() == 'Server-Inhalt'
                    merge = {**reports, 'fileConflictDecision': {**folder_conflict, 'merge': True}}
                    file_reply = engine.operation({**upload, 'fileAction': merge})
                    conflicts = {collision['source']['name']: collision for collision in file_reply['fileConflicts']}
                    assert {'existing.txt', 'blank.txt'} <= conflicts.keys()
                    assert (second_site/'assets'/'existing.txt').read_text() == 'Server-Inhalt'
                    chosen = {**reports, 'fileConflictDecision': conflicts['existing.txt']}
                    engine.operation({**upload, 'fileAction': chosen})
                    assert (second_site/'assets'/'existing.txt').read_text() == 'Mac-Inhalt'

                    # Several drops share the same bounded request and retain individual results.
                    (local_upload/'text.css').write_bytes(b'body { color: blue }\n'*3000)
                    (local_upload/'random.png').write_bytes(os.urandom(16384))
                    (second_site/'separates Ziel').mkdir()
                    queued = {**upload,'queuedUploads':[
                        {'id':'first','action':{**upload['fileAction'],'paths':['text.css']}},
                        {'id':'second','action':{**upload['fileAction'],'paths':['random.png'],'targetDirectory':'separates Ziel'}},
                        {'id':'missing','action':{**upload['fileAction'],'paths':['nicht-da.txt']}},
                    ]}
                    original_request = engine.direct_request
                    batch_requests = []
                    acknowledged_paths = []
                    notifications = []

                    @contextlib.contextmanager
                    def lose_batch_reply(profile, key, data, headers, **options):
                        if headers.get('Content-Type') == engine.DIRECT_UPLOAD_BATCH_TYPE:
                            body = b''.join(data)
                            assert len(body) == int(headers['Content-Length'])
                            batch_requests.append(body)
                            with original_request(profile,key,body,headers,**options) as response:
                                response.read()
                            raise ConnectionResetError('Test: Antwort nach dem Speichern verloren')
                        if headers.get('Content-Type') == 'application/json' and isinstance(data,bytes):
                            job = json.loads(data)
                            if job['action'] == 'uploadStatus':
                                acknowledged_paths.extend(file['path'] for file in job['files'])
                        with original_request(profile,key,data,headers,**options) as response:
                            yield response

                    def observe_upload(*directories):
                        notifications.append(set(directories))
                        assert (second_site/'text.css').is_file()
                        assert (second_site/'separates Ziel'/'random.png').is_file()

                    with patch.object(engine,'direct_request',lose_batch_reply), \
                         patch.object(engine,'server_upload_changed',observe_upload):
                        result = engine.operation(queued)
                    assert len(batch_requests) == 1
                    assert acknowledged_paths == ['text.css','separates Ziel/random.png']
                    assert notifications == [{'', 'separates Ziel'}]
                    assert result['uploadResults']['first']['message'] == '1 Eintrag kopiert.'
                    assert result['uploadResults']['second']['message'] == '1 Eintrag kopiert.'
                    assert 'nicht verfügbar' in result['uploadResults']['missing']['error']
                    size = sum((local_upload/path).stat().st_size for path in ('text.css','random.png'))
                    assert result['transferredBytes'] == size and len(batch_requests[0]) < size//2
                    for target, filename in ((second_site,'text.css'),(second_site/'separates Ziel','random.png')):
                        assert (target/filename).read_bytes() == (local_upload/filename).read_bytes()
                    assert engine.operation(queued)['transferredBytes'] == 0
                    (local_upload/'legacy.txt').write_text('Einzeltransfer zur älteren Connector-Version')
                    original_capabilities = engine.direct_capabilities

                    def legacy_capabilities(*args, **kwargs):
                        result = original_capabilities(*args,**kwargs)
                        result.pop('uploadBatches',None)
                        result.pop('relocates',None)
                        return result

                    with patch.object(engine,'direct_capabilities',legacy_capabilities), \
                         patch.object(engine.DirectUploadTree,'send_batch',side_effect=AssertionError('Legacy upload used the batch endpoint.')):
                        legacy = {'id':'old','action':{**upload['fileAction'],'paths':['legacy.txt']}}
                        assert engine.operation({**upload,'queuedUploads':[legacy]})['uploadResults']['old']['message'] == '1 Eintrag kopiert.'
                        try:
                            engine.operation(relocate_request('','Zielordner','legacy.txt'))
                        except engine.BackupError as error:
                            assert 'aktuelle Connector-Datei' in str(error)
                        else:
                            raise AssertionError('The older connector must prompt for an update before moving.')
                    assert (second_site/'legacy.txt').read_bytes() == (local_upload/'legacy.txt').read_bytes()


                    archived = {**https,'action':'manageFiles','snapshot':first['snapshot'],
                                'fileAction':{'command':'copy','side':'archive','directory':'',
                                              'paths':['removed.txt'],'targetDirectory':'assets'}}
                    assert '1 Eintrag aus der Sicherung' in engine.operation(archived)['message']
                    assert (second_site/'assets'/'removed.txt').read_text() == 'verschwindet'
                    assert not list(second_site.rglob('.dirschl-transfer-*'))

                    edited = second_site/'changed.txt'
                    edited.chmod(0o640)
                    selection = {'side':'remote','directory':'','paths':['changed.txt']}
                    permissions = {**https, 'action': 'manageFiles', 'fileAction': {**selection, 'command': 'permissions'}}
                    assert engine.operation(permissions)['permissions'] == 0o640
                    assert engine.operation({**permissions, 'fileAction': {**permissions['fileAction'], 'permissions': 0o600}})['permissions'] == 0o600
                    assert edited.stat().st_mode & 0o777 == 0o600
                    engine.operation({**permissions, 'fileAction': {**permissions['fileAction'], 'permissions': 0o640}})
                    opened = engine.operation({**https,'action':'manageFiles','fileAction':{**selection,'command':'editOpen'}})
                    working = Path(opened['editFile'])
                    assert working.read_bytes() == edited.read_bytes()
                    working.write_text('vom Editor gespeichert')
                    save = {**selection,'command':'editSave','editFile':str(working),'editDigest':opened['editDigest']}
                    saved = engine.operation({**https,'action':'manageFiles','fileAction':save})
                    assert saved['editSaved'] is True and saved['editDigest'] == engine.file_digest(edited).hex()
                    assert 'message' not in saved
                    assert edited.read_text() == 'vom Editor gespeichert' and edited.stat().st_mode & 0o777 == 0o640
                    again = engine.operation({**https,'action':'manageFiles','fileAction':save})
                    assert again['editDigest'] == saved['editDigest']
                    edited.write_text('andere Serverfassung')
                    working.write_text('lokale Arbeitsfassung')
                    save['editDigest'] = saved['editDigest']
                    conflict = engine.operation({**https,'action':'manageFiles','fileAction':save})
                    assert conflict['editConflict'] is True
                    assert edited.read_text() == 'andere Serverfassung' and working.read_text() == 'lokale Arbeitsfassung'
                    target_digest = conflict['editableConflict']['targetDigest']
                    accepted = engine.operation({**https, 'action': 'manageFiles', 'fileAction': {**save, 'editDigest': target_digest}})
                    assert accepted['editSaved'] is True and edited.read_text() == 'lokale Arbeitsfassung'
                    edited.unlink()
                    missing = engine.operation({**https,'action':'manageFiles','fileAction':save})
                    assert missing['editConflict'] is True and not edited.exists()
                    test_wordpress_core_repair(https, second_site)

                ssh_site = site/'ssh-installation'
                ssh_site.mkdir()
                ssh_fixture = scratch/'ssh-fixture'
                ssh_fixture.write_text('#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
                ssh_fixture.chmod(0o700)
                ssh_profile = {**https_profile, 'id':str(uuid.uuid4()),
                               'directConnectorURL':f'https://127.0.0.1:{port}/ssh-installation/',
                               'directConnectorWriteRequested':False}
                ssh_install = {**https,'action':'installDirectConnector','profile':ssh_profile,
                               'connectorSSHAccess':{'host':'test.invalid','user':'shell-user','root':str(ssh_site)}}
                with patch.object(engine,'ssh_settings',return_value=([str(ssh_fixture)],'test.invalid')), \
                     patch.object(engine,'open_ftps',side_effect=AssertionError('SSH installation must not use FTPS.')):
                    first_setup = engine.operation(ssh_install)
                    assert 'per SSH übertragen' in first_setup['message']
                    assert first_setup['directConnectorUploads'] is False
                    installed = ssh_site/engine.direct_endpoint(ssh_profile)[3]
                    original = installed.read_bytes()
                    assert key.encode() not in original
                    assert engine.operation(ssh_install)['directConnectorIdentity'] == first_setup['directConnectorIdentity']
                    ssh_profile['directConnectorWriteRequested'] = True
                    with patch.object(engine,'verify_installed_connector',side_effect=engine.BackupError('Test: HTTPS-Prüfung gescheitert.')):
                        try:
                            engine.operation(ssh_install)
                        except engine.BackupError as error:
                            assert 'HTTPS-Prüfung gescheitert' in str(error)
                        else:
                            raise AssertionError('A failed HTTPS verification must reject the installation.')
                    assert installed.read_bytes() == original
                    updated = engine.operation(ssh_install)
                    assert updated['directConnectorUploads'] is True and updated['directConnectorEdits'] is True
                    assert installed.read_bytes() != original and list(ssh_site.iterdir()) == [installed]
                    installed.write_text('Eine andere Datei')
                    try:
                        engine.operation(ssh_install)
                    except engine.BackupError:
                        pass
                    else:
                        raise AssertionError('An unknown server file must never be replaced.')
                    assert installed.read_text() == 'Eine andere Datei' and list(ssh_site.iterdir()) == [installed]

                ftp_site = site/'ftps-installation'
                ftp_site.mkdir()
                ftp_profile = {**https_profile,'id':str(uuid.uuid4()),
                               'directConnectorURL':f'https://127.0.0.1:{port}/ftps-installation/',
                               'directConnectorWriteRequested':False}
                ftp_install = {**https,'action':'installDirectConnector','profile':ftp_profile,
                               'connectorFTPSAccess':{'host':'ftps.test.invalid','user':'ftp-user','root':'/httpdocs'},
                               'ftpPassword':'test-only'}
                ftp_setup = TestFTPS(ftp_site)
                with patch.object(engine,'open_ftps',return_value=ftp_setup) as open_setup, \
                     patch.object(engine,'ssh_settings',side_effect=AssertionError('FTPS setup must work without SSH.')):
                    first_setup = engine.operation(ftp_install)
                    assert 'per FTPS übertragen' in first_setup['message'] and not first_setup['directConnectorUploads']
                    assert open_setup.call_args.args[0]['user'] == 'ftp-user'
                    assert first_setup['directConnectorIdentity'] == engine.direct_identity(ftp_profile)
                    installed = ftp_site/engine.direct_endpoint(ftp_profile)[3]
                    original = installed.read_bytes()
                    assert engine.operation(ftp_install)['directConnectorIdentity'] == first_setup['directConnectorIdentity']
                    assert ftp_setup.uploads == 1
                    ftp_profile['directConnectorWriteRequested'] = True
                    real_verify = engine.verify_installed_connector
                    with patch.object(engine,'verify_installed_connector',
                                      side_effect=[real_verify(ftp_profile,key), engine.BackupError('Test: HTTPS-Prüfung gescheitert.')]):
                        try:
                            engine.operation(ftp_install)
                        except engine.BackupError as error:
                            assert 'HTTPS-Prüfung gescheitert' in str(error)
                        else:
                            raise AssertionError('The unverified FTP update must not be published.')
                    assert installed.read_bytes() == original and list(ftp_site.iterdir()) == [installed]
                    updated = engine.operation(ftp_install)
                    assert updated['directConnectorUploads'] is True and list(ftp_site.iterdir()) == [installed]
                test_automatic_server_trash(engine,site,scratch,f'https://127.0.0.1:{port}/',key)
        finally:
            process.terminate()
            process.wait(timeout=5)

print('Direkter Connector: Installation, Wiederaufnahme nach HTTP 409, Folgesicherung, Upload und Serverbearbeitung geprüft.')
