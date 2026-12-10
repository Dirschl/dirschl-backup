#!/usr/bin/env python3
"""Exercise the migration export and installer against a private MariaDB."""
import contextlib
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import uuid
from unittest.mock import patch

resources = Path(os.environ.get('DIRSCHL_BACKUP_RESOURCES', Path(__file__).resolve().parents[1] / 'Resources'))
sys.path.insert(0, str(resources))
import backup
import migration
import wordpress_preview

TARGET = 'migration.example.test'


def fixture(scratch, label, files, sql=None):
    backups = scratch / 'backups'
    backups.mkdir(exist_ok=True)
    profile = {'id': str(uuid.uuid4()), 'name': label, 'transport': 'local',
               'databaseMode': 'manual' if sql else 'none', 'encryptArchive': False}
    identifier = 'plain-' + uuid.uuid4().hex
    request = {'profile': profile, 'destination': str(backups), 'snapshot': identifier, 'action': 'exportMigration'}
    root, _ = backup.profile_storage(request, create=True)
    folder = root / 'Sicherungsstände' / identifier
    folder.mkdir(parents=True)
    for name, value in files.items():
        path = folder / 'site' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    if sql is not None:
        (folder / 'database.sql').write_bytes(sql)
    (folder / 'integrity.json').write_text(json.dumps(backup.integrity(folder, 'Fixture')))
    return request


@contextlib.contextmanager
def web_server(scratch, document_root, db_socket):
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    router = scratch / 'router.php'
    router.write_text("<?php $_SERVER['HTTPS'] = 'on'; return false;\n")
    php = backup.executable('php')
    with wordpress_preview.local_process(
            [php, '-d', f'mysqli.default_socket={db_socket}', '-S', f'127.0.0.1:{port}',
             '-t', str(document_root), str(router)], scratch / 'php.log') as server:
        def ready():
            with contextlib.suppress(OSError):
                with socket.create_connection(('127.0.0.1', port), 1):
                    return True
            return False

        wordpress_preview.wait_until(server, ready, 'Test-PHP konnte nicht gestartet werden.')

        def request(command='', payload=None, *, key='', offset=None):
            path = '/dirschl-migration.php'
            if command:
                path += '?command=' + command
            if offset is not None:
                path += f'&offset={offset}'
            headers = {'Host': TARGET, 'X-Dirschl-Migration-Key': key}
            if isinstance(payload, dict):
                headers['Content-Type'] = 'application/json'
                payload = json.dumps(payload).encode()
            with contextlib.closing(HTTPConnection('127.0.0.1', port, timeout=60)) as client:
                client.request('GET' if payload is None else 'POST', path, payload, headers)
                with client.getresponse() as response:
                    body = response.read()
                    return response.status, json.loads(body) if response.getheader('Content-Type', '').startswith('application/json') else body

        yield request, port


def transfer(request, key, archive):
    status, state = request('status', {}, key=key)
    assert status == 200 and state['offset'] == 0, (status, state)
    chunk = state['chunk']
    for start in range(0, len(archive), chunk):
        if start:
            assert request('status', {}, key=key)[1]['offset'] == start
        status, answer = request('upload', archive[start:start+chunk], key=key, offset=start)
        assert status == 200 and answer['offset'] == min(start+chunk, len(archive)), (status, answer)


def installer(scratch, source, kind, *, move=False):
    scratch.mkdir()
    root = scratch / 'web'
    root.mkdir()
    result = backup.operation({**source, 'restoreDestination': str(scratch),
                               'migration': {'url': f'https://{TARGET}', 'kind': kind, 'moveWordPress': move}})
    folder = Path(result['folder'])
    script = folder / 'dirschl-migration.php'
    key = re.search(r'Einmalschlüssel: ([a-f0-9]{64})', (folder / 'Installation.txt').read_text())[1]
    shutil.copy(script, root)
    return root, key, (folder / 'Wiederherstellung.zip').read_bytes()


def generic_test(scratch, database_dir):
    sql = b"SET NAMES utf8mb4;\nCREATE TABLE message (content TEXT);\nINSERT INTO message VALUES ('Bild; O\\'Brian');\n"
    body = secrets.token_bytes(1400000)
    source = fixture(scratch, 'Generic', {'config.php': b'<?php return "original";', 'data.bin': body}, sql)
    target = scratch / 'generic'
    root, key, archive = installer(target, source, 'applicationWithDatabase')
    runtime = scratch / 'socket'
    runtime.mkdir()
    local = scratch / 'server-db'
    local.mkdir()
    with (local / 'import.sql').open('wb'):
        pass
    with wordpress_preview.local_database(local, runtime, database_dir, 'unused', {'password': secrets.token_hex(24)}, True) as (_, query):
        query("CREATE DATABASE destination; CREATE USER 'restoreuser'@'localhost' IDENTIFIED BY 'Test-key_a1';"
              "GRANT ALL ON destination.* TO 'restoreuser'@'localhost';"
              "CREATE USER 'globaluser'@'localhost' IDENTIFIED BY 'Test-key_a1';"
              "GRANT ALL ON *.* TO 'globaluser'@'localhost';")
        settings = {'name': 'destination', 'user': 'restoreuser', 'password': 'Test-key_a1'}
        with web_server(target, root, runtime / 'db.sock') as (request, _):
            assert request()[0] == 200
            assert request('status', {}, key='0' * 64)[0] == 401
            assert request('apply', settings, key=key)[0] == 409
            assert request('preflight', settings, key=key)[0] == 200
            transfer(request, key, archive)
            rejected = request('prepare', {**settings, 'user': 'globaluser'}, key=key)
            assert rejected[0] == 409 and 'ausschließlich' in rejected[1]['error'], rejected
            query('CREATE TABLE destination.preexisting (id INT);')
            assert request('preflight', settings, key=key)[0] == 409
            rejected = request('prepare', settings, key=key)
            assert rejected[0] == 409 and 'belegt' in rejected[1]['error'], rejected
            query('DROP TABLE destination.preexisting;')
            result = request('prepare', settings, key=key)
            assert result[0] == 200 and '2 Dateien' in result[1]['message'], result
            assert not (root / 'config.php').exists()
            result = request('apply', settings, key=key)
            assert result[0] == 200, result
            assert result[1]['sitePublished'] is False
            assert 'vom Server entfernt' in result[1]['cleanup']
            assert not (root / 'dirschl-migration.php').exists()
            restored = next(target.glob('.dirschl-migration-*/Wiederhergestellte-Dateien'))
            assert (restored / 'data.bin').read_bytes() == body
            assert (restored / 'config.php').read_bytes() == b'<?php return "original";'
            assert query('SELECT content FROM destination.message;') == b"Bild; O'Brian\n"


def files_test(scratch):
    source = fixture(scratch, 'Files', {'.htaccess': b'Options -Indexes', 'index.html': b'Test'})
    target = scratch / 'files'
    root, key, archive = installer(target, source, 'application')
    with web_server(target, root, scratch / 'unused.sock') as (request, _):
        assert b'<p id="website" hidden><a href="/">' in request()[1]
        # A wrong package of the same size must be detected and permit a clean restart.
        transfer(request, key, b'\0' + archive[1:])
        assert request('prepare', {}, key=key)[0] == 409
        transfer(request, key, archive)
        assert request('prepare', {}, key=key)[0] == 200
        code, result = request('apply', {}, key=key)
        assert code == 200 and result['sitePublished'] is True, result
        assert 'vom Server entfernt' in result['cleanup']
        assert (root / 'index.html').read_bytes() == b'Test'
        assert (root / '.htaccess').read_bytes() == b'Options -Indexes'
        assert not list(target.glob('.dirschl-migration-*'))


def migration_cli_error_test(scratch):
    source = fixture(scratch, 'Missing package', {'index.html': b'Backup fixture'})
    request = {**source, 'action': 'uploadMigration',
               'migration': {'url': f'https://{TARGET}', 'kind': 'application', 'moveWordPress': False}}
    result = subprocess.run([sys.executable, '-B', str(resources / 'backup.py')],
                            input=json.dumps(request), text=True, capture_output=True, timeout=15,
                            env={**os.environ, 'DIRSCHL_BACKUP_WORK_DIR': str(scratch / 'cli' / 'Work')})
    assert result.returncode == 1 and not result.stderr, result
    assert json.loads(result.stdout)['error'] == 'Das lokale Wiederherstellungspaket fehlt oder ist unvollständig.'


def guided_test(scratch):
    contents = secrets.token_bytes(1400000)
    source = fixture(scratch, 'Guided', {'index.html': b'Guided restore', 'payload.bin': contents})
    options = {'url': f'https://{TARGET}', 'kind': 'application', 'moveWordPress': False}
    request = {**source, 'migration': options}
    with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR': str(scratch / 'guide' / 'Work')}):
        prepared = Path(backup.operation(request)['folder'])
        assert prepared.parent == scratch / 'guide' / 'Wiederherstellungspakete'
        assert prepared.stat().st_mode & 0o077 == 0
        installer = prepared / 'dirschl-migration.php'
        current = installer.read_bytes()
        installer.write_bytes(current + b'\n// An older installer version\n')
        assert Path(backup.operation(request)['folder']) == prepared
        assert installer.read_bytes() == current
        metadata = json.loads((prepared / 'Paket.json').read_text())
        key = metadata['key']
        target = scratch / 'guided'
        document = target / 'web'
        document.mkdir(parents=True)
        with web_server(target, document, scratch / 'unused.sock') as (browser, port):
            class FixtureConnection(HTTPConnection):
                def connect(self):
                    self.sock = socket.create_connection(('127.0.0.1', port), self.timeout)

            with patch.object(migration.http.client, 'HTTPSConnection', FixtureConnection):
                try:
                    backup.operation({**request, 'action': 'uploadMigration'})
                except backup.BackupError as error:
                    assert f'https://{TARGET}/dirschl-migration.php' in str(error), error
                else:
                    raise AssertionError('The desktop upload accepted a missing installer.')
                shutil.copy(prepared / 'dirschl-migration.php', document)
                page = browser()[1]
                assert b'<details id="manual" hidden>' in page
                package = (prepared / 'Wiederherstellung.zip').read_bytes()
                state = browser('status', {}, key=key)[1]
                chunk = state['chunk']
                assert browser('upload', package[:chunk], key=key, offset=0)[1]['offset'] == chunk
                status = backup.operation({**request, 'action': 'uploadMigration'})
            assert 'vollständig übertragen und geprüft' in status['message']
            assert browser('verifyPackage', b'', key=key)[1]['sha256'] == metadata['sha256']
            assert browser('prepare', {}, key=key)[0] == 200
            assert browser('apply', {}, key=key)[0] == 200
            assert (document / 'payload.bin').read_bytes() == contents


def wordpress_test(scratch, database_dir, tarball):
    source = fixture(scratch, 'WordPress', {'index.php': b'placeholder'})
    root, _ = backup.profile_storage(source)
    snapshot = root / 'Sicherungsstände' / source['snapshot']
    working = scratch / 'wp-source'
    working.mkdir()
    with tarfile.open(tarball) as archive:
        archive.extractall(working, filter='data')
    (working / 'wordpress').rename(working / 'site')
    site = working / 'site'
    (working / 'import.sql').touch()
    runtime = scratch / 'wpsocket'
    runtime.mkdir()
    url = 'https://before-migration.example.test'
    password = secrets.token_hex(24)
    cli = resources / 'wp-cli.phar'
    php = backup.executable('php')
    env = {**os.environ, 'DIRSCHL_PREVIEW_URL': url, 'DIRSCHL_PREVIEW_PASSWORD': password,
           'DIRSCHL_PREVIEW_SOCKET': str(runtime / 'db.sock'), 'WP_CLI_CONFIG_PATH': '/dev/null',
           'WP_CLI_GLOBAL_CONFIG_PATH': '/dev/null'}
    wordpress_preview.configure_site(working, 'wp_')
    with wordpress_preview.local_database(working, runtime, database_dir, 'wordpress', {'password': password}, True) as (_, query):
        backup.run([php, str(cli), f'--path={site}', 'core', 'install', f'--url={url}',
                    '--title=Migration test', '--admin_user=fixtureuser', '--admin_email=fixture@example.test',
                    f'--admin_password={secrets.token_hex(24)}', '--skip-email'], env=env, timeout=60)
        serial = f'a:1:{{s:3:"url";s:{len(url)}:"{url}";}}'
        query("INSERT INTO wp_options (option_name, option_value, autoload) VALUES "
              f"('migration_fixture', '{serial}', 'no');", database=True)
        with (snapshot / 'database.sql').open('wb') as output:
            backup.run([str(database_dir / 'mariadb-dump'), '--no-defaults', '--protocol=SOCKET',
                        f'--socket={runtime / "db.sock"}', '--skip-lock-tables', '--user=wordpress', 'wordpress'],
                       env={**env, 'MYSQL_PWD': password}, output=output, timeout=60)
        shutil.rmtree(snapshot / 'site')
        shutil.copytree(site, snapshot / 'site')
        (snapshot / 'integrity.json').unlink()
        (snapshot / 'integrity.json').write_text(json.dumps(backup.integrity(snapshot, 'WordPress fixture')))
        target = scratch / 'wordpress-target'
        document, key, package = installer(target, source, 'wordpress', move=True)
        query("CREATE DATABASE destinationwp; CREATE USER 'restorewp'@'localhost' IDENTIFIED BY 'Test-key_b2';"
              "GRANT ALL ON destinationwp.* TO 'restorewp'@'localhost';")
        settings = {'name': 'destinationwp', 'user': 'restorewp', 'password': 'Test-key_b2'}
        with web_server(target, document, runtime / 'db.sock') as (request, _):
            transfer(request, key, package)
            plan = request('prepare', settings, key=key)
            assert plan[0] == 200 and 'WordPress' in plan[1]['message'], plan
            result = request('apply', settings, key=key)
            assert result[0] == 200, result
            assert result[1]['sitePublished'] is True
            assert 'vom Server entfernt' in result[1]['cleanup']
            config = (document / 'wp-config.php').read_text()
            assert settings['name'] in config and password not in config
            target_url = f'https://{TARGET}'
            result = query("SELECT option_value FROM destinationwp.wp_options WHERE option_name='migration_fixture';")
            assert result.decode().strip() == f'a:1:{{s:3:"url";s:{len(target_url)}:"{target_url}";}}', result
            assert query("SELECT option_value FROM destinationwp.wp_options WHERE option_name='home';").strip() == target_url.encode()
            assert (document / 'wp-login.php').is_file()
            assert not (document / 'dirschl-migration.php').exists()


def statements_test():
    sample = b"""-- comment
/*M!999999\\- enable the sandbox mode */
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE */;
DROP TABLE IF EXISTS data;
CREATE TABLE data (value TEXT);
INSERT INTO data VALUES ('semi;colon'),('quotes '' and \\' combined');
"""
    statements = list(migration.dump_statements(io.BytesIO(sample)))
    assert len(statements) == 3 and b'semi;colon' in statements[-1]
    for unsupported in (b'USE existing;', b'CREATE DATABASE xyz;', b'DELIMITER ;;\n', b"INSERT INTO data VALUES ('oops"):
        with contextlib.suppress(backup.BackupError):
            list(migration.dump_statements(io.BytesIO(unsupported)))
            raise AssertionError('The exporter accepted an unsupported or incomplete statement.')


def main():
    statements_test()
    with tempfile.TemporaryDirectory(prefix='dirschl-test-migration-', dir='/private/tmp') as directory:
        scratch = Path(directory)
        migration_cli_error_test(scratch)
        files_test(scratch)
        print('Files-only migration, corrupt archive rejection, and one-time cleanup passed.')
        guided_test(scratch)
        print('Guided package preparation without a destination picker, resumed app upload and verified restore passed.')
        database_dir = Path(backup.executable('mariadbd')).resolve().parent
        generic_test(scratch, database_dir)
        print('Generic files + MariaDB migration, upload resume, and restricted empty-database preflight passed.')
        if tarball := os.environ.get('DIRSCHL_TEST_WORDPRESS_TARBALL'):
            wordpress_test(scratch, database_dir, tarball)
            print('WordPress migration, target configuration and serialized URL rewrite passed.')


if __name__ == '__main__':
    main()
