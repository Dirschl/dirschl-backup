#!/usr/bin/env python3
"""Exercise the bound app resources, restic, exclusion rules and local restore."""
import json
import contextlib
import gzip
import hashlib
import importlib.util
import io
from itertools import count
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import uuid
from unittest.mock import patch

bundle = Path(os.environ.get('DIRSCHL_BACKUP_BUNDLE', Path(__file__).resolve().parents[1] / 'App' / 'DIRSCHL Backup.app'))
resources = bundle / 'Contents' / 'Resources'

# The preflight may have a deadline. An active transfer uses rsync's I/O timeout instead.
spec = importlib.util.spec_from_file_location('backup_engine', resources/'backup.py')
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)
calls = []

assert engine.snapshot_time({'time':'2026-12-06T16:35:14.33865+01:00'}).isoformat() == '2026-12-06T16:35:14.338650+01:00'

ssh_options, ssh_destination = engine.ssh_settings({'host':'site-alias','user':'','port':None})
assert ssh_destination == 'site-alias'
assert ('UseKeychain=yes' in ssh_options) == (engine.sys.platform == 'darwin')
ssh_options, ssh_destination = engine.ssh_settings({
    'host':'server.example.com','user':'backup-user','port':2222,'sshAlias':'site-alias'
})
assert ssh_destination == 'backup-user@site-alias'
assert 'HostName=server.example.com' in ssh_options and ssh_options[-2:] == ['-p','2222']
for bad_alias in ('-oProxyCommand=fake', 'other host'):
    try:
        engine.ssh_settings({'host':'server.example.com','user':'backup-user','sshAlias':bad_alias})
    except engine.BackupError:
        pass
    else:
        raise AssertionError('Ungültiger SSH-Alias wurde angenommen.')

try:
    engine.open_ftps({'host':'server.example.com','user':'backup-user'}, '')
except engine.BackupError as error:
    assert 'FTPS-Kennwort' in str(error) and 'macOS-Schlüsselbund' in str(error)
else:
    raise AssertionError('FTPS ohne Kennwort wurde angenommen.')


def record_rsync(args, **options):
    calls.append((args, options))
    return b'Total file size: 12\nTotal transferred file size: 12\n'


with tempfile.TemporaryDirectory() as test_root:
    original = engine.run
    engine.run = record_rsync
    try:
        assert engine.rsync_website({'transport':'local', 'root':test_root}, Path(test_root).with_name('timeout-test-target'), [], False) == 12
    finally:
        engine.run = original
    assert '--dry-run' in calls[0][0] and calls[0][1]['timeout'] == 600
    assert '--timeout=600' in calls[1][0] and calls[1][1]['timeout'] is None

with tempfile.TemporaryDirectory() as test_root:
    for items, expected in ((b'DIRSCHL:>f+++++++:2048\nDIRSCHL:cd+++++++:96\n', 2048), (b'', None)):
        def zero_reported_rsync(args, *, observe=None, **options):
            if '--dry-run' in args:
                return items + b'Total transferred file size: 0\n'
            observe('1024 33% 1.00MB/s')
            observe('3072 100% (xfer#1, to-check=0/1)')
            return b'Total file size: 3072\nTotal transferred file size: 0\n'

        with patch.object(engine,'run',zero_reported_rsync), patch.object(engine,'progress') as report, \
             patch.object(engine.time,'monotonic',side_effect=count()):
            engine.rsync_website({'transport':'local', 'root':test_root}, Path(test_root).with_name('progress-target'), [], False)
        transfers = [call.args[:3] for call in report.call_args_list if call.args[0]=='Dateien übertragen']
        assert transfers == [('Dateien übertragen',0,expected),('Dateien übertragen',1024,expected),
                             ('Dateien übertragen',3072,None),('Dateien übertragen',3072,3072)], transfers

class ProbeFTP:
    def __init__(self):
        self.checked = []
        self.closed = False

    def mlsd(self, directory, facts):
        self.checked.append((directory, facts))
        yield 'wp-content', {'type':'dir'}

    def close(self):
        self.closed = True


probe_connection = ProbeFTP()


def open_probe(profile, secret, *, timeout):
    assert profile['root'] == '/httpdocs' and secret == 'test-only' and timeout == 10
    return probe_connection


open_original = engine.open_ftps
engine.open_ftps = open_probe
try:
    reply = engine.operation({
        'action':'probe', 'profile':{'transport':'ftps', 'root':'/httpdocs', 'databaseMode':'none'},
        'ftpPassword':'test-only',
    })
finally:
    engine.open_ftps = open_original
assert reply['database'] == 'Keine Datenbank ausgewählt' and 'estimatedBytes' not in reply
assert probe_connection.checked == [('/httpdocs',['type'])] and probe_connection.closed

with tempfile.TemporaryDirectory() as working, \
    patch.object(engine, 'open_ftps') as open_ftps, \
    patch.object(engine, 'progress') as report, \
    patch.object(engine.time, 'monotonic', side_effect=count(0, 0.5)):
    target = Path(working) / 'snapshot' / 'site'
    target.mkdir(parents=True)
    ftp = open_ftps.return_value
    ftp.mlsd.side_effect = [
        [('uploads', {'type':'dir'}), ('cache', {'type':'dir'}), ('index.php', {'type':'file', 'size':'4'})],
        [('photo.jpg', {'type':'file', 'size':'4'})],
    ]
    ftp.retrbinary.side_effect = lambda command, receive: receive(b'test')
    assert engine.ftps_website({'root':'/httpdocs', 'excludedFolders':['cache']}, 'test-only', target, []) == 8
    ftp.sendcmd.assert_called_once_with('OPTS MLST type;size;modify;')
    assert [call.args[0] for call in ftp.mlsd.call_args_list] == ['/httpdocs', '/httpdocs/uploads']
    assert all(not call.kwargs for call in ftp.mlsd.call_args_list)
    states = [call.kwargs['file_listing'] for call in report.call_args_list if 'file_listing' in call.kwargs]
    assert states[0] == {'foldersScanned':0, 'filesFound':0, 'directory':None}
    assert {'foldersScanned':1, 'filesFound':2, 'directory':'/uploads'} in states
    assert states[-1] == {'foldersScanned':2, 'filesFound':2, 'directory':None}
    assert report.call_args.args[:3] == ('Dateien übertragen', 8, 8)
    assert (target / 'uploads/photo.jpg').read_bytes() == b'test'

with tempfile.TemporaryDirectory() as working, \
    patch.object(engine, 'open_ftps') as open_ftps, \
    patch.object(engine, 'backup_name_key', return_value=str.casefold):
    target = Path(working) / 'snapshot' / 'site'
    target.mkdir(parents=True)
    ftp = open_ftps.return_value
    ftp.mlsd.return_value = [('Bild.jpg', {'type':'file', 'size':'4'}), ('bild.jpg', {'type':'file', 'size':'5'})]
    try:
        engine.ftps_website({'root':'/httpdocs'}, 'test-only', target, [])
    except engine.BackupError as error:
        assert '„Bild.jpg“ und „bild.jpg“' in str(error), error
    else:
        raise AssertionError('Namenskollision blieb unbemerkt')
    ftp.retrbinary.assert_not_called()

inventory_entries = [
    ['file', 'wp-config.php', 140, 1800000000],
    ['dir', 'uploads'],
    ['file', 'uploads/Bild.jpg', 7, 1800000000],
    ['file', 'uploads/bild.jpg', 8, 1800000001],
]


def inventory_stream(entries):
    rows = b''.join(json.dumps(row).encode() + b'\n' for row in entries)
    end = json.dumps({'entries':len(entries), 'sha256':hashlib.sha256(rows).hexdigest()}).encode()
    return b'{"protocol":1}\n' + rows + end + b'\n'


inventory_bytes = inventory_stream(inventory_entries)
assert engine.read_inventory(io.BytesIO(inventory_bytes)) == inventory_entries
bad_inventories = [
    inventory_bytes[:-20],
    inventory_bytes + b'\n',
    inventory_bytes.replace(b'Bild.jpg', b'bild.jpg'),
    inventory_stream(inventory_entries + [['file', '../secret', 1, 1800000000]]),
    inventory_stream(inventory_entries + [['file', 'missing/name', 1, 1800000000]]),
]
for data in bad_inventories:
    try:
        engine.read_inventory(io.BytesIO(data))
    except engine.BackupError:
        pass
    else:
        raise AssertionError('Ungültiger HTTPS-Dateilisten-Stream wurde akzeptiert.')

with tempfile.TemporaryDirectory() as working:
    root = Path(working)
    target = root / 'site'
    target.mkdir()
    files = [
        ('/httpdocs/a.jpg', target / 'a.jpg', 4, 1800000000),
        ('/httpdocs/b.jpg', target / 'b.jpg', 4, 1800000001),
    ]
    valid_file = b'test' + hashlib.sha256(b'test').digest()
    progress_bytes = []
    try:
        engine.save_wordpress_file_batch(io.BytesIO(valid_file + b'half'), files, root, progress_bytes.append)
    except engine.BackupError:
        pass
    else:
        raise AssertionError('Abgebrochenes HTTPS-Dateipaket wurde akzeptiert.')
    assert (target / 'a.jpg').read_bytes() == b'test'
    assert (target / 'a.jpg').stat().st_mtime == 1800000000
    assert not (target / 'b.jpg').exists() and list(root.iterdir()) == [target]
    engine.save_wordpress_file_batch(
        io.BytesIO(valid_file + b'DIRSCHL FILES END\n'), files[1:], root, progress_bytes.append
    )
    assert (target / 'b.jpg').read_bytes() == b'test'

with tempfile.TemporaryDirectory() as working, patch.object(engine, 'wordpress_response') as request:
    root = Path(working)
    target = root / 'site'
    target.mkdir()
    files = [(f'/httpdocs/{name}', target / name, 4, 1800000000) for name in ('a.json', 'cache.json', 'b.json')]
    frame = b'test' + hashlib.sha256(b'test').digest()
    requested = []

    @contextlib.contextmanager
    def fake_response(profile, password, route, *, body, connection, compressed):
        assert compressed
        names = [entry[0] for entry in json.loads(body)['files']]
        requested.append(names)
        wire = frame + b'x' if 'cache.json' in names else frame + b'DIRSCHL FILES END\n'
        response = io.BytesIO(wire)
        response.status = 200
        response.getheader = {
            'Content-Type': 'application/vnd.dirschl-backup.files',
            'X-DIRSCHL-Backup-Protocol': 'file-batch/1',
        }.get
        with response:
            yield response

    request.side_effect = fake_response
    repairs = []

    def repair(item):
        repairs.append(item[1].name)
        return item[1].write_bytes(b'changed')

    test_profile = {'wordpressURL':'https://example.test'}
    pending, received = engine.wordpress_file_batches(test_profile, 'test', {}, target, files, 12, repair=repair)
    assert pending == [] and received == 15
    assert repairs == ['cache.json'] and requested == [['a.json','cache.json','b.json'], ['b.json']]
    assert (target / 'cache.json').read_bytes() == b'changed'
    assert (target / 'a.json').read_bytes() == (target / 'b.json').read_bytes() == b'test'

with tempfile.TemporaryDirectory() as working, patch.object(engine, 'open_ftps') as open_ftps:
    root = Path(working)
    with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')}):
        destination = root/'destination'
        destination.mkdir()
        ftp = open_ftps.return_value
        files = {'index.html':(b'first', '20261204103500'), 'image.jpg':(b'unchanged', '20261204103500')}
        ftp.mlsd.side_effect = lambda remote: (
            (name, {'type':'file', 'size':str(len(content)), 'modify':modified})
            for name, (content, modified) in files.items()
        )
        ftp.retrbinary.side_effect = lambda command, receive: receive(files[command.rsplit('/',1)[1]][0])
        profile = {'id':str(uuid.uuid4()), 'name':'FTPS inkrementell', 'root':'/root', 'transport':'ftps',
                   'databaseMode':'none', 'encryptArchive':False}
        request = {'action':'backup', 'destination':str(destination), 'profile':profile, 'ftpPassword':'test'}
        first = engine.operation(request)
        ftp.retrbinary.reset_mock()
        files['index.html'] = (b'again', '20261204103501')
        second = engine.operation(request)
        assert [call.args[0] for call in ftp.retrbinary.call_args_list] == ['RETR /root/index.html']
        copies = engine.operation({**request,'action':'snapshots'})['snapshots']
        snapshots = {row['id']:Path(row['folder']) for row in copies}
        assert (snapshots[first['snapshot']] / 'site/index.html').read_bytes() == b'first'
        assert (snapshots[second['snapshot']] / 'site/index.html').read_bytes() == b'again'
        assert (snapshots[second['snapshot']] / 'site/image.jpg').read_bytes() == b'unchanged'

with tempfile.TemporaryDirectory() as working, patch.object(engine, 'open_ftps') as open_ftps:
    root = Path(working)
    ftp = open_ftps.return_value
    before = [('cache.json', {'type':'file', 'size':'4', 'modify':'20261204100100'})]
    after = [('cache.json', {'type':'file', 'size':'5', 'modify':'20261204100101'})]
    ftp.mlsd.side_effect = [before, after, after, after]
    contents = iter([b'old!', b'fresh'])
    ftp.retrbinary.side_effect = lambda command, receive: receive(next(contents))
    file = root / 'cache.json'
    assert engine.repair_ftps_file(ftp, ('/httpdocs/cache.json', file, 4, 1800000000), root) == 5
    assert file.read_bytes() == b'fresh' and list(root.iterdir()) == [file]

with tempfile.TemporaryDirectory() as test_root, patch.object(engine.http.client, 'HTTPSConnection') as connect:
    site = {'wordpressURL':'https://example.test/wordpress', 'wordpressUser':'backup-fixture'}
    target = Path(test_root) / 'database.sql'
    connection = connect.return_value
    sql = b'CREATE TABLE wp_test (id INT);\n'
    headers = {
        'Content-Type': 'application/sql',
        'Content-Length': str(len(sql)),
        'X-DIRSCHL-Backup-SHA256': hashlib.sha256(sql).hexdigest(),
    }

    def respond(status, body, response_headers, *, legacy=False):
        response = io.BytesIO(body)
        response.status = status
        response.getheader = response_headers.get
        response.isclosed = lambda: response.tell() == len(body)
        if legacy:
            missing = []
            for _ in range(2):
                reply = io.BytesIO()
                reply.status = 404
                reply.isclosed = lambda: False
                missing.append(reply)
            connection.getresponse.side_effect = [*missing, response]
        else:
            connection.getresponse.side_effect = None
        connection.getresponse.return_value = response
        return response

    respond(200, b'{"protocol":1,"tables":12,"readLock":false}', {})
    assert '12 WordPress-Tabellen' in engine.wordpress_database(site, 'test only', probe=True, target=None)['database']
    connect.assert_called_with('example.test', 443, timeout=15)
    assert connection.request.call_args.args[:2] == ('POST', '/wordpress/wp-json/dirschl-backup/v1/database/probe')

    respond(200, sql, headers, legacy=True)
    engine.wordpress_database(site, 'test only', probe=False, target=target)
    assert target.read_bytes() == sql
    target.unlink()

    connect.reset_mock()
    fallback_responses = [
        respond(404, b'', {}),
        respond(200, b'{"protocol":1,"tables":12,"readLock":false}', {}),
    ]
    connection.getresponse.side_effect = fallback_responses
    assert '12 WordPress-Tabellen' in engine.wordpress_database(site, 'test only', probe=True, target=None)['database']
    assert [call.args[1] for call in connection.request.call_args_list] == [
        '/wordpress/wp-json/dirschl-backup/v1/database/probe',
        '/wordpress/index.php?rest_route=/dirschl-backup/v1/database/probe',
    ]
    connection.getresponse.side_effect = None

    proxy_headers = dict(headers)
    proxy_headers['X-DIRSCHL-Backup-Bytes'] = proxy_headers.pop('Content-Length')
    respond(200, sql, proxy_headers, legacy=True)
    engine.wordpress_database(site, 'test only', probe=False, target=target)
    assert target.read_bytes() == sql
    target.unlink()

    for status, body, message in (
        (200, sql[:-1], 'unvollständig'),
        (200, sql.replace(b'INT', b'BIT'), 'Prüfsumme'),
        (302, b'', 'leitet die Anfrage um'),
        (401, b'', 'lehnt den Zugriff ab'),
    ):
        connect.reset_mock()
        respond(status, body, headers, legacy=status == 200)
        try:
            engine.wordpress_database(site, 'test only', probe=False, target=target)
        except engine.BackupError as error:
            assert message in str(error), error
        else:
            raise AssertionError(f'HTTPS-Export hat fehlerhafte Antwort angenommen (HTTP {status})')
        assert not target.exists() and connection.request.call_count == (3 if status == 200 else 1)

    web_error = {'Content-Type': 'application/json; charset=UTF-8', 'Content-Encoding': 'gzip'}
    for body, headers_from_server, message in (
        (gzip.compress(b'{"code":"dirschl_backup_export_failed","message":"Test: SQL-Lesesperre fehlgeschlagen."}'),
         web_error, 'SQL-Lesesperre fehlgeschlagen'),
        (b'<html>Internal server error</html>', {'Content-Type': 'text/html'},
         'WordPress-SQL-Stream fehlgeschlagen (HTTP 500). Bitte das PHP-Fehlerprotokoll'),
    ):
        connect.reset_mock()
        respond(500, body, headers_from_server)
        try:
            engine.wordpress_database(site, 'test only', probe=False, target=target)
        except engine.BackupError as error:
            assert message in str(error), error
        else:
            raise AssertionError('Ein HTTP-500-Fehler muss den Export abbrechen.')
        assert not target.exists() and connection.request.call_count == 1

    connect.reset_mock()
    connection.getresponse.side_effect = [
        respond(409, gzip.compress(b'{"code":"dirschl_backup_stream_requires_innodb"}'), web_error),
        respond(200, sql, headers),
    ]
    engine.wordpress_database(site, 'test only', probe=False, target=target)
    assert target.read_bytes() == sql
    assert [call.args[1] for call in connection.request.call_args_list] == [
        '/wordpress/wp-json/dirschl-backup/v1/database/stream',
        '/wordpress/wp-json/dirschl-backup/v1/database/export',
    ]
    target.unlink()

    packet_headers = {
        'Content-Type': 'application/vnd.dirschl-backup.sql-stream',
        'X-DIRSCHL-Backup-Protocol': 'sql-stream/1',
    }
    parts = [sql[:9], sql[9:]]
    framed = b''.join(len(part).to_bytes(4, 'big') + part for part in parts)
    framed += b'\x00' * 4 + f'{len(sql):020d}'.encode() + hashlib.sha256(sql).digest()
    connect.reset_mock()
    respond(200, framed, packet_headers)
    assert engine.wordpress_database(site, 'test only', probe=False, target=target)['database'] == 'WordPress-SQL-Stream abgeschlossen'
    assert target.read_bytes() == sql and connection.request.call_count == 1
    target.unlink()
    respond(200, gzip.compress(framed), {**packet_headers,'Content-Encoding':'gzip'})
    assert engine.wordpress_database(site, 'test only', probe=False, target=target)['database'] == 'WordPress-SQL-Stream abgeschlossen'
    assert target.read_bytes() == sql
    target.unlink()
    for data in (framed[:-4], framed + b'x', framed.replace(b'INT', b'BIT'), b'\x00\x01\x00\x01'):
        connect.reset_mock()
        respond(200, data, packet_headers)
        try:
            engine.wordpress_database(site, 'test only', probe=False, target=target)
        except engine.BackupError:
            pass
        else:
            raise AssertionError('Beschädigter SQL-Stream wurde akzeptiert.')
        assert not target.exists() and connection.request.call_count == 1
    print('WordPress-HTTPS-Export, Authentifizierungsfehler, Weiterleitung und Integritätsprüfung erfolgreich.')

with tempfile.TemporaryDirectory() as ssh_test:
    root = Path(ssh_test)
    for binary, script in {
        'php': 'exit 1',
        'php84': '''if [ "$1" = -r ]; then exit 0; fi
read -r request || :
case "$request" in
  *'"root": "/srv/wordpress"'*) ;;
  *) exit 2 ;;
esac
case "$request" in
  *'"probe": true'*) printf '{"tables": 1, "readLock": false}' ;;
  *) printf 'CREATE TABLE wp_test (id INT);\\n' ;;
esac''',
    }.items():
        executable = root / binary
        executable.write_text('#!/bin/sh\n' + script + '\n')
        executable.chmod(0o700)

    profile = {'transport':'https', 'databaseMode':'wordpress', 'host':'files.example.test', 'root':'/',
               'dbHost':'localhost', 'dbName':'', 'dbUser':'',
               'databaseSSHAccess':{'host':'sql.example.test', 'user':'shell-user', 'port':2222, 'root':'/srv/wordpress'}}
    target = root/'database.sql'
    original_run = engine.run

    def run_over_test_shell(args, **options):
        assert args[-2] == 'shell-user@sql.example.test' and args[-4:-2] == ['-p', '2222']
        return original_run(['/bin/sh', '-c', args[-1]], env={**os.environ, 'PATH':str(root)}, **options)

    with patch.object(engine, 'run', side_effect=run_over_test_shell) as ssh:
        assert engine.database(profile, {}, probe=True, target=None)['database'].startswith('1 Tabellen')
        sql, _, _ = engine.backup_database(profile, {}, root)
        assert sql == target and sql.read_bytes() == b'CREATE TABLE wp_test (id INT);\n'
        profile['host'] = 'another-file-server.example.test'
        assert engine.backup_database(profile, {}, root)[0] == target and ssh.call_count == 2
        profile['databaseSSHAccess']['root'] = '/srv/another-website'
        try:
            engine.backup_database(profile, {}, root)
        except engine.BackupError:
            assert ssh.call_count == 3 and not target.exists()
        else:
            raise AssertionError('SQL-Export einer anderen Website wurde weiterverwendet.')

with tempfile.TemporaryDirectory() as checkpoint_dir:
    workspace = Path(checkpoint_dir)
    profile = {'databaseMode':'wordpressHTTPS', 'wordpressURL':'https://example.test/'}

    def interrupted_export(profile, payload, *, probe, target):
        target.write_bytes(b'partial')
        raise engine.BackupError('Testunterbrechung')

    with patch.object(engine,'database',side_effect=interrupted_export):
        try:
            engine.backup_database(profile,{},workspace)
        except engine.BackupError:
            assert not list(workspace.iterdir())
        else:
            raise AssertionError('Ein unterbrochener SQL-Export darf nicht wiederverwendet werden.')

    def finished_export(profile, payload, *, probe, target):
        target.write_bytes(b'complete')
        return {'database':'Testexport'}

    with patch.object(engine,'database',side_effect=finished_export) as export:
        file, _, _ = engine.backup_database(profile,{},workspace)
        file.write_bytes(b'corrupt!')
        file, _, _ = engine.backup_database(profile,{},workspace)
        assert export.call_count == 2 and file.read_bytes() == b'complete'

with tempfile.TemporaryDirectory() as working:
    root = Path(working)
    source = root / 'source'
    source.mkdir()
    destination = root / 'destination'
    destination.mkdir()
    restore = root / 'restore'
    restore.mkdir()
    for path in ('index.php', 'download/large.zip', 'wp-content/plugins/plugin.php',
                 'wp-content/mu-plugins/essential.php', 'wp-content/uploads/dirschl-music/album/wav/title.wav',
                 'wp-content/uploads/dirschl-music/album/mp3/title.mp3',
                 'wp-content/uploads/dirschl-music/album/test-album-wav.zip', 'obsolete.txt'):
        location = source / path
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_text(path)
    dump = root / 'fixture.sql'
    dump.write_text('CREATE TABLE wp_test (id INT);\nINSERT INTO wp_test VALUES (1);\n')
    p = {'id':str(uuid.uuid4()),'name':'Test', 'host':'', 'user':'', 'transport':'local', 'root':str(source),
         'includePlugins':False,'excludeDownloads':True,'excludeWAV':True,'excludeAlbumZIPs':True,
         'excludes':'','databaseMode':'manual','manualDump':str(dump)}

    def call(action, *, succeeds=True, **extra):
        request = {'action':action,'profile':p,'destination':str(destination),'repositoryPassword':'test-only',**extra}
        process = subprocess.run(['/usr/bin/python3',str(resources/'backup.py')],input=json.dumps(request),text=True,capture_output=True,check=False,
                                 env={**os.environ,'RESTIC_CACHE_DIR':str(root/'cache'), 'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')})
        assert (process.returncode == 0) == succeeds, (action,process.stdout,process.stderr)
        messages = [json.loads(line) for line in process.stdout.splitlines()]
        return messages[-1], [m['progress'] for m in messages[:-1] if 'progress' in m]

    result, _ = call('probe')
    assert result['database'] == 'Lokaler SQL-Export' and result['estimatedBytes'] < 160,result
    first, progress = call('backup')
    assert any(p['phase'] == 'Dateien übertragen' and p['done'] == p['total'] and p['done'] > 0 for p in progress), progress
    assert any(p['phase'] == 'Daten verschlüsseln und archivieren' for p in progress), progress
    (source/'index.php').write_text('index.php changed')
    (source/'obsolete.txt').unlink()
    second, _ = call('backup')
    assert first['snapshot'] != second['snapshot']
    snapshots = call('snapshots')[0]['snapshots']
    assert len(snapshots) == 2 and snapshots[0]['tag'] == 'dateien-und-datenbank',snapshots
    call('verify')
    target = Path(call('restore',snapshot=snapshots[0]['id'],restoreDestination=str(restore))[0]['folder'])
    assert (target/'database.sql').read_bytes() == dump.read_bytes()
    assert (target/'site/index.php').read_text() == 'index.php changed'
    assert (target/'site/wp-content/mu-plugins/essential.php').is_file()
    assert (target/'site/wp-content/uploads/dirschl-music/album/mp3/title.mp3').is_file()
    for path in ('obsolete.txt','download','wp-content/plugins','wp-content/uploads/dirschl-music/album/wav/title.wav','wp-content/uploads/dirschl-music/album/test-album-wav.zip'):
        assert not (target/'site'/path).exists(),path
    previous = Path(call('restore',snapshot=snapshots[1]['id'],restoreDestination=str(restore))[0]['folder'])
    assert (previous/'site/obsolete.txt').exists()
    print('Vorschau, zwei verschlüsselte Sicherungsstände, Archivprüfung und Wiederherstellung erfolgreich.')

    p['encryptArchive'] = False
    plain, progress = call('backup', repositoryPassword='')
    assert plain['message'] == 'Dateien und Datenbank gesichert.'
    assert any(p['phase'] == 'Prüfsummen erstellen' and p['done'] == p['total'] and p['done'] > 0 for p in progress), progress
    (source/'index.php').write_text('edition three, unencrypted')
    next_plain, _ = call('backup', repositoryPassword='')
    cases = call('snapshots')[0]['snapshots']
    assert len(cases) == 4 and len([item for item in cases if item.get('folder')]) == 2, cases
    assert (destination/'Test'/'Verschlüsselt'/'config').is_file()
    assert not (destination/'DIRSCHL Backup').exists()
    mixed_without_password = call('snapshots', repositoryPassword='')[0]
    assert len(mixed_without_password['snapshots']) == 2 and 'Verschlüsselte Stände' in mixed_without_password['message']
    folders_only = call('snapshots', repositoryPassword='', includeEncryptedSnapshots=False)[0]
    assert folders_only == {'snapshots': mixed_without_password['snapshots'], 'snapshotHistoryComplete': False}, folders_only
    first_folder = Path(next(item['folder'] for item in cases if item['id']==plain['snapshot']))
    assert (first_folder/'site/index.php').read_text() == 'index.php changed'
    newest = Path(call('restore', snapshot=next_plain['snapshot'], restoreDestination=str(restore), repositoryPassword='')[0]['folder'])
    assert (newest/'site/index.php').read_text() == 'edition three, unencrypted'
    assert (newest/'database.sql').read_bytes() == dump.read_bytes()
    finder_fixture = b'\x00\x00\x00\x01Bud1' + b'Finder test metadata'
    finder_file = first_folder/'site/.DS_Store'
    legacy_metadata = first_folder/'integrity.json'
    manifest = json.loads(legacy_metadata.read_text())
    manifest['site/.DS_Store'] = ['sha256', hashlib.sha256(finder_fixture).hexdigest()]
    legacy_metadata.write_text(json.dumps(manifest))
    finder_file.write_bytes(finder_fixture + b'changed')
    (first_folder/'.DS_Store').write_bytes(finder_fixture)
    call('verify', repositoryPassword='')
    restored_with_finder, _ = call('restore', snapshot=plain['snapshot'], restoreDestination=str(restore), repositoryPassword='')
    assert not list(Path(restored_with_finder['folder']).rglob('.DS_Store'))
    assert finder_file.read_bytes() == finder_fixture + b'changed'
    (first_folder/'.DS_Store').write_bytes(b'an unexpected file named .DS_Store')
    failed, _ = call('verify', succeeds=False, repositoryPassword='')
    assert 'Zusätzlich (1)' in failed['error'] and '.DS_Store' in failed['error']
    (first_folder/'.DS_Store').write_bytes(finder_fixture)
    call('verify', repositoryPassword='')
    (first_folder/'site/index.php').write_text('corruption')
    failed, _ = call('verify', succeeds=False, repositoryPassword='')
    assert 'Prüfsummen' in failed['error'] and 'site/index.php' in failed['error']
    (first_folder/'site/index.php').write_text('index.php changed')
    print('Ordnersicherungen ohne Kennwort, alte verschlüsselte Stände, Wiederherstellung und Fehlerprüfung erfolgreich.')

    # A previous installation stored the encrypted repository below an extra parent.
    legacy = destination/'DIRSCHL Backup'/p['id']
    legacy.parent.mkdir()
    (destination/'Test'/'Verschlüsselt').rename(legacy)
    assert len(call('snapshots')[0]['snapshots']) == 4
    old_target = Path(call('restore', snapshot=second['snapshot'], restoreDestination=str(restore))[0]['folder'])
    assert (old_target/'database.sql').read_bytes() == dump.read_bytes()

    # A recreated profile can continue in an explicitly selected archive, even after it started separately.
    recreated = {**p, 'id':str(uuid.uuid4())}
    separate_folder = destination/f"Test-{recreated['id'][:8]}"
    conflict, _ = call('backup', profile=recreated, succeeds=False, repositoryPassword='')
    assert 'Vorhandenen Sicherungsordner zuordnen' in conflict['error']
    assert not separate_folder.exists()
    separate_folder.mkdir()
    (separate_folder/'.dirschl-backup-profile.json').write_text(json.dumps({'id':recreated['id'], 'name':recreated['name']}))
    separate_profile = {**recreated, 'linkedBackupFolder':{'name':separate_folder.name,'owner':recreated['id']}}
    separate, _ = call('backup', profile=separate_profile, repositoryPassword='')
    assert (separate_folder/'Sicherungsstände'/separate['snapshot']).is_dir()
    conflict, _ = call('backup', profile=recreated, succeeds=False, repositoryPassword='')
    assert 'Vorhandenen Sicherungsordner zuordnen' in conflict['error']
    original_marker = destination/'Test'/'.dirschl-backup-profile.json'
    saved_marker = original_marker.read_bytes()
    linked = {**recreated,'linkedBackupFolder':{'name':'Test','owner':p['id']}}
    resumed, updates = call('backup', profile=linked, repositoryPassword='')
    assert (destination/'Test'/'Sicherungsstände'/resumed['snapshot']).is_dir()
    assert any(update['phase'] == 'Vorherigen Sicherungsordner als Basis übernehmen' for update in updates), updates
    assert original_marker.read_bytes() == saved_marker
    assert (separate_folder/'Sicherungsstände'/separate['snapshot']).is_dir()
    linked_history, _ = call('snapshots', profile=linked)
    assert {s['id'] for s in linked_history['snapshots']} == {first['snapshot'], second['snapshot'],
                                                           plain['snapshot'], next_plain['snapshot'], resumed['snapshot']}
    call('verify', profile=linked, repositoryPassword='')
    with patch.object(engine, 'work_directory', return_value=root/'work'):
        with engine.backup_locks({'profile':p, 'destination':str(destination)}):
            conflict, _ = call('backup', profile=linked, succeeds=False, repositoryPassword='')
            assert 'bereits eine Sicherung' in conflict['error']
            independent = {**p, 'id':str(uuid.uuid4()), 'name':'Unabhängiger Sicherungsordner'}
            result, _ = call('backup', profile=independent, repositoryPassword='')
            assert result['snapshot'].startswith('plain-')
    broken_link = {**linked, 'linkedBackupFolder':{'name':separate_folder.name,'owner':p['id']}}
    error, _ = call('backup', profile=broken_link, succeeds=False, repositoryPassword='')
    assert 'zugeordnete Sicherungsordner' in error['error']
    print('Vorhandener Ordner und altes Archiv einem neu angelegten Profil zugeordnet.')

    # Pause after transfer and resume using both the existing files and the verified SQL export.
    p['name'] = 'Pause'
    p['id'] = str(uuid.uuid4())
    p['excludedFolders'] = ['download', 'wp-content/plugins']
    p['excludes'] = '*-album-wav.zip\n/wp-content/uploads/dirschl-music/**/*.wav'
    unwanted = source/'später abgewählt'
    unwanted.mkdir()
    (unwanted/'entwurf.txt').write_text('Exclude this directory after pausing')
    with (source/'slow.bin').open('wb') as stream:
        stream.truncate(128 * 1024 * 1024)
    request = {'action':'backup','profile':p,'destination':str(destination),'repositoryPassword':''}
    with subprocess.Popen(['/usr/bin/python3',str(resources/'backup.py')],text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          env={**os.environ,'DIRSCHL_BACKUP_WORK_DIR':str(root/'work')}) as process:
        process.stdin.write(json.dumps(request))
        process.stdin.close()
        for line in process.stdout:
            message = json.loads(line)
            if message.get('progress',{}).get('phase') == 'Prüfsummen erstellen':
                process.send_signal(signal.SIGTERM)
                break
        remaining = [json.loads(line) for line in process.stdout]
        assert process.wait(timeout=20) == 0 and remaining[-1]['paused'], remaining
    assert list((destination/'Pause').glob('.in-arbeit-*/snapshot/site/slow.bin'))
    completed_sql = next((destination/'Pause').glob('.in-arbeit-*/database.sql'))
    expected_dump = completed_sql.read_bytes()
    assert expected_dump == dump.read_bytes() and completed_sql.with_name('database-ready.json').is_file()
    assert not call('snapshots', repositoryPassword='')[0]['snapshots']
    p['excludedFolders'].append('später abgewählt')
    dump.write_bytes(b'')
    resumed, updates = call('backup', repositoryPassword='')
    assert any('Zwischenstand' in update['phase'] for update in updates), updates
    assert resumed['database'] == 'Geprüften SQL-Export weiterverwendet'
    assert any(update['phase'] == 'Dateien übertragen' and update['total'] == 0 for update in updates), updates
    assert resumed['snapshot'].startswith('plain-')
    snapshot = Path(call('snapshots', repositoryPassword='')[0]['snapshots'][0]['folder'])
    assert not (snapshot/'site/später abgewählt').exists()
    assert (snapshot/'database.sql').read_bytes() == expected_dump
    assert not list((destination/'Pause').glob('.in-arbeit-*'))
    dump.write_bytes(expected_dump)
    print('Neue Website-Verzeichnisse, Zugriff auf das bisherige Archiv und Pause/Fortsetzung erfolgreich.')

    (source/'slow.bin').unlink()
    p = {'id':str(uuid.uuid4()), 'name':'Ordnerauswahl', 'transport':'local', 'root':str(source),
         'databaseMode':'none', 'encryptArchive':False, 'excludedFolders':[], 'excludes':''}
    for path in ('a[1]/eins.txt', 'a1/zwei.txt', 'wp-content/uploads/cache/deep/file.txt', 'wp-content/debug.log'):
        location = source/path
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_text(path)
    folders, _ = call('folders', directory='wp-content')
    assert {f['path'] for f in folders['folders']} == {'wp-content/plugins','wp-content/mu-plugins','wp-content/uploads'}
    assert call('folders', directory='../', succeeds=False)[0]['error']
    call('backup', repositoryPassword='')
    folder = Path(call('snapshots', repositoryPassword='')[0]['snapshots'][0]['folder'])
    assert (folder/'site/download/large.zip').is_file()
    assert (folder/'site/wp-content/plugins/plugin.php').is_file()
    assert (folder/'site/wp-content/debug.log').is_file()
    assert (folder/'site/wp-content/uploads/dirschl-music/album/wav/title.wav').is_file()
    p['excludedFolders'] = ['a[1]', 'wp-content/uploads/cache/deep']
    call('backup', repositoryPassword='')
    folder = Path(call('snapshots', repositoryPassword='')[0]['snapshots'][0]['folder'])
    assert not (folder/'site/a[1]').exists()
    assert (folder/'site/a1/zwei.txt').is_file()
    assert not (folder/'site/wp-content/uploads/cache/deep').exists()
    assert (folder/'site/wp-content/uploads/cache').is_dir()
    print('Neue Profile sichern standardmäßig alles. Ordnerbaum und exakte Ausschlüsse geprüft.')

    for encrypted in (False, True):
        p = {'id':str(uuid.uuid4()), 'name':f'Sicherungsumfang {encrypted}', 'transport':'https',
             'databaseMode':'manual', 'manualDump':str(dump), 'encryptArchive':encrypted, 'excludes':''}
        signature = 'a' * 64
        db_only, _ = call('backup', backupScope={'database':True,'files':False}, databaseIdentity=signature)
        wrong_scope, _ = call('backup', succeeds=False, backupScope={'database':False,'files':False})
        assert 'Mindestens' in wrong_scope['error']
        db_folder = Path(call('restore', snapshot=db_only['snapshot'], restoreDestination=str(restore))[0]['folder'])
        assert (db_folder/'database.sql').read_bytes() == expected_dump and not (db_folder/'site').exists()

        p.update(transport='local', root=str(source), manualDump=str(root/'missing.sql'))
        files_only, _ = call('backup', backupScope={'database':False,'files':True})
        file_folder = Path(call('restore', snapshot=files_only['snapshot'], restoreDestination=str(restore))[0]['folder'])
        assert (file_folder/'site/index.php').is_file() and not (file_folder/'database.sql').exists()
        snapshots = {s['id']:s for s in call('snapshots')[0]['snapshots']}
        assert snapshots[db_only['snapshot']]['tag'] == 'nur-datenbank'
        assert snapshots[db_only['snapshot']]['databaseDate'] and snapshots[db_only['snapshot']]['databaseIdentity'] == signature
        assert snapshots[files_only['snapshot']]['tag'] == 'nur-dateien'
        assert snapshots[files_only['snapshot']]['databaseDate'] is None
    print('Dateien und Datenbank getrennt gesichert, aufgelistet und wiederhergestellt.')
