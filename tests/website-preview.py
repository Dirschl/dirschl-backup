#!/usr/bin/env python3
"""Verify file-only and Matomo previews from independently verified snapshots."""
import contextlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import uuid

resources = Path(__file__).resolve().parents[1] / 'Resources'
sys.path.insert(0, str(resources))
from backup import integrity, profile_storage


def snapshot(scratch, name, mode, files, sql=None):
    profile = {'id': str(uuid.uuid4()), 'name': name, 'transport': 'local',
               'databaseMode': mode, 'encryptArchive': False}
    request = {'profile': profile, 'destination': str(scratch), 'snapshot': 'plain-' + uuid.uuid4().hex}
    root, _ = profile_storage(request, create=True)
    folder = root / 'Sicherungsstände' / request['snapshot']
    for relative, content in files.items():
        file = folder / 'site' / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
    if sql is not None:
        (folder / 'database.sql').write_text(sql)
    (folder / 'backup.json').write_text(json.dumps({'databaseIncluded': sql is not None, 'date': '2026-01-01'}))
    (folder / 'integrity.json').write_text(json.dumps(integrity(folder, 'Fixture')))
    return request, folder


@contextlib.contextmanager
def preview(request, work):
    child = subprocess.Popen([sys.executable, '-B', str(resources / 'wordpress_preview.py')],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             env={**os.environ, 'DIRSCHL_BACKUP_WORK_DIR': str(work)})
    try:
        child.stdin.write(json.dumps(request))
        child.stdin.close()
        for line in child.stdout:
            response = json.loads(line)
            assert 'error' not in response, response
            if 'previewURL' in response:
                yield urlsplit(response['previewURL']).port, Path(response['folder'])
                return
        raise AssertionError('The preview engine stopped without a URL.')
    finally:
        if child.poll() is None:
            child.terminate()
        assert child.wait(timeout=20) == 0


def get(port, path, headers=None):
    with contextlib.closing(HTTPConnection('127.0.0.1', port, timeout=10)) as client:
        client.request('GET', path, headers=headers or {})
        with client.getresponse() as response:
            return response.status, response.read()


def test_files(scratch, backups):
    styles = """@font-face { font-family: Fixture; src: url('https://www.live.invalid/blog/fonts/Local%20Font.woff2?v=1#font'); }
@font-face { font-family: Loopback; src: url(http://127.0.0.1:12345/fonts/Local%20Font.woff2); }
@font-face { font-family: External; src: url(https://cdn.invalid/fonts/Local%20Font.woff2); }
@font-face { font-family: Missing; src: url(//live.invalid/blog/fonts/missing.woff2); }
"""
    files = {
        'index.html': '<h1>Local files</h1>',
        '.env': 'private',
        'private.sql': 'private',
        '.htaccess': "RewriteRule ^data/public\\.json$ - [L]\nRewriteRule ^data/ - [F,L]\n",
        'data/public.json': 'public',
        'data/private.json': 'private',
        'data/private.css': styles,
        'fonts/site.css': styles,
        'fonts/Local Font.woff2': 'font fixture',
        'api/.htaccess': ("RewriteEngine On\nRewriteRule ^storage(?:/|$) - [F,L]\n"
                          "RewriteCond %{REQUEST_FILENAME} !-f\nRewriteCond %{REQUEST_FILENAME} !-d\n"
                          "RewriteRule ^ index.php [QSA,L]\n"),
        'api/check.php': '<?php echo "local API";',
        'api/storage/users.json': 'private',
        'api/index.php': """<?php
echo $_SERVER['SCRIPT_NAME'] . ' ' . $_SERVER['REQUEST_URI'] . ' ' . $_GET['dataset'];
""",
    }
    request, original = snapshot(backups, 'Files', 'none', files)
    request['profile']['websiteURL'] = 'https://live.invalid/blog/'
    with preview(request, scratch / 'work') as (port, site):
        assert get(port, '/') == (200, b'<h1>Local files</h1>')
        assert get(port, '/api/check.php') == (200, b'local API')
        assert get(port, '/api/v1/auth/me?dataset=test') == (200, b'/api/index.php /api/v1/auth/me?dataset=test test')
        assert get(port, '/missing')[0] == 404
        assert get(port, '/data/public.json') == (200, b'public')
        assert get(port, '/data/private.json')[0] == 403
        assert get(port, '/data/private.css')[0] == 403
        status, css = get(port, '/fonts/site.css')
        assert status == 200 and b'url("/fonts/Local%20Font.woff2?v=1#font")' in css
        assert b'url("/fonts/Local%20Font.woff2")' in css
        assert b'https://cdn.invalid/fonts/Local%20Font.woff2' in css
        assert b'//live.invalid/blog/fonts/missing.woff2' in css
        assert get(port, '/fonts/Local%20Font.woff2?v=1') == (200, b'font fixture')
        assert (site / 'fonts/site.css').read_text() == styles
        assert get(port, '/api/storage/users.json')[0] == 403
        assert get(port, '/.env')[0] == 404 and get(port, '/private.sql')[0] == 404
        assert get(port, '/', {'Host': 'other.invalid'})[0] == 403
        assert not (site.parent / 'mariadb').exists()
        (site / 'index.html').write_text('<h1>Edited locally</h1>')
    assert (original / 'site/index.html').read_text() == files['index.html']
    assert (original / 'site/fonts/site.css').read_text() == styles
    with preview(request, scratch / 'work') as (port, reopened):
        assert reopened == site and get(port, '/') == (200, b'<h1>Edited locally</h1>')
    request, _ = snapshot(backups, 'Files with older SQL', 'none', files, 'SELECT 1;')
    with preview(request, scratch / 'work') as (port, site):
        assert get(port, '/') == (200, b'<h1>Local files</h1>')
        assert not (site.parent / 'mariadb').exists()


def test_matomo(scratch, backups):
    config = ('; <?php exit; ?>\n[database]\nhost = "live.invalid"\npassword = "original"\n'
              'tables_prefix = "stats_"\n\n[General]\ntrusted_hosts[0] = "live.invalid"\n'
              'force_ssl = 1\nsalt = "existing-value"\n\n[Plugins]\nPlugins[] = "CoreHome"\n')
    index = """<?php
$config = parse_ini_file(__DIR__ . '/config/config.ini.php', true, INI_SCANNER_RAW);
if ($config['General']['enable_trusted_host_check'] !== '1' ||
    $config['General']['trusted_hosts'] !== [$_SERVER['HTTP_HOST']]) {
    echo 'Untrusted host';
    return;
}
$db = $config['database'];
$connection = new PDO('mysql:unix_socket=' . $db['unix_socket'] . ';dbname=' . $db['dbname'],
    $db['username'], $db['password']);
echo $connection->query('SELECT name FROM ' . $db['tables_prefix'] . 'site')->fetchColumn();
"""
    files = {'index.php': index, 'core/Version.php': '<?php', 'config/config.ini.php': config}
    request, original = snapshot(backups, 'Matomo', 'matomo', files,
                                 "CREATE TABLE stats_site (name VARCHAR(60)); INSERT INTO stats_site VALUES ('Imported');")
    with preview(request, scratch / 'work') as (port, site):
        assert get(port, '/') == (200, b'Imported')
        assert get(port, '/config/config.ini.php')[0] == 404
        local = (site / 'config/config.ini.php').read_text()
        for value in (f'trusted_hosts[] = "127.0.0.1:{port}"', 'force_ssl = 0',
                      'salt = "existing-value"', 'Plugins[] = "CoreHome"'):
            assert value in local
        assert 'live.invalid' not in local
    with socket.socket() as busy:
        busy.bind(('127.0.0.1', 0))
        busy_port = busy.getsockname()[1]
        marker = site.parent / 'preview.json'
        marker.write_text(json.dumps({**json.loads(marker.read_text()), 'port': busy_port}))
        with preview(request, scratch / 'work') as (new_port, reopened):
            assert new_port != busy_port and reopened == site and get(new_port, '/') == (200, b'Imported')
            assert f'trusted_hosts[] = "127.0.0.1:{new_port}"' in (site / 'config/config.ini.php').read_text()
    assert (original / 'site/config/config.ini.php').read_text() == config


with tempfile.TemporaryDirectory(prefix='dirschl-web-test-') as name:
    scratch = Path(name).resolve()
    backups = scratch / 'backups'
    backups.mkdir()
    test_files(scratch, backups)
    test_matomo(scratch, backups)

print('Dateivorschau und Matomo mit SQL-Import, Loopback und Wiederöffnen geprüft.')
