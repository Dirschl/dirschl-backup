#!/usr/bin/env python3
"""Verify that a local preview rejects blank pages and late PHP errors with HTTP 200."""
import http.client
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project / 'Resources'))
from backup import BackupError, executable
from wordpress_preview import (EmptyPreviewPage, MUSIC_PREVIEW_HOOKS, ROUTER, YOUTUBE_PREVIEW_HOOKS,
                               check_site, php_command)


with tempfile.TemporaryDirectory(prefix='dirschl-preview-health-') as name:
    folder = Path(name).resolve()
    site = folder / 'site'
    site.mkdir()
    runtime = folder / 'runtime'
    runtime.mkdir()
    router = folder / 'router.php'
    router.write_text(ROUTER)
    prepend = runtime / 'music-preview-hooks.php'
    prepend.write_text(YOUTUBE_PREVIEW_HOOKS + MUSIC_PREVIEW_HOOKS.removeprefix('<?php\n'))
    cookies = site / 'wp-content/plugins/cookie-law-info/lite/frontend/js'
    cookies.mkdir(parents=True)
    for script in ('script.min.js', 'gcm.js', 'other.js'):
        (cookies / script).write_text('const consent = "cookieyes-consent";')
    log_path = folder / 'php.log'
    fail = site / 'fail'
    warn = site / 'warn'
    blank = site / 'blank'
    (site / 'index.php').write_text("""<?php
if (file_exists(__DIR__ . '/blank')) {
    echo "  \n";
    return;
}
if (isset($_GET['video'])) {
    $callback = $GLOBALS['wp_filter']['pre_oembed_result'][20][0]['function'];
    echo $callback(null, $_GET['video']) ?? 'untouched';
    return;
}
if (isset($_GET['music'])) {
    foreach (['option_dal_library_settings', 'default_option_dal_library_settings'] as $name) {
        $filter = $GLOBALS['wp_filter'][$name][10][0]['function'];
        $saved = $filter(['zip_downloads_enabled' => '1']);
        echo $saved['zip_auto_generate'] . $saved['zip_downloads_enabled'];
    }
    return;
}
echo '<html><body>WordPress preview';
flush();
if (file_exists(__DIR__ . '/warn')) {
    trigger_error('Intentional preview warning', E_USER_WARNING);
}
if (file_exists(__DIR__ . '/fail')) {
    trigger_error('Intentional failure after sending the HTTP headers', E_USER_ERROR);
}
echo '</body></html>';
""")
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    with log_path.open('w') as log:
        process = subprocess.Popen([*php_command(executable('php'), folder, runtime, prepend=prepend),
                                    '-d', 'output_buffering=0',
                                    '-S', f'127.0.0.1:{port}', '-t', str(site), str(router)],
                                   cwd=site, stdout=log, stderr=log,
                                   env={**os.environ, 'DIRSCHL_PREVIEW_KIND': 'wordpress',
                                        'DIRSCHL_PREVIEW_PROFILE': 'a' * 32,
                                        'DIRSCHL_PREVIEW_HOOKS': str(prepend)})
        try:
            for attempt in range(50):
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=0.25):
                        break
                except OSError:
                    if process.poll() is not None:
                        raise RuntimeError(log_path.read_text())
                    time.sleep(0.1)
            else:
                raise RuntimeError('The PHP test server did not start.')
            assert check_site(port, log_path)

            blank.touch()
            try:
                check_site(port, log_path)
            except EmptyPreviewPage:
                pass
            else:
                raise AssertionError('The probe accepted a blank page with HTTP 200.')
            blank.unlink()

            for url in ('/index.php?music=1', '/musik/?music=1'):
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                try:
                    connection.request('GET', url)
                    with connection.getresponse() as response:
                        assert response.status == 200 and response.read() == b'0101', url
                finally:
                    connection.close()

            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            try:
                for url in ('https://www.youtube.com/watch?v=AbC123-xY_z&t=32',
                            'https://youtu.be/AbC123-xY_z?start=32',
                            'https://www.youtube.com/shorts/AbC123-xY_z?t=32s'):
                    connection.request('GET', '/?' + urlencode({'video': url}))
                    with connection.getresponse() as response:
                        body = response.read()
                        assert response.status == 200 and b'iframe' in body and b'srcdoc=' in body
                        assert b'https://www.youtube-nocookie.com/embed/AbC123-xY_z?autoplay=1' in body
                        assert b'start=32' in body and b' src=' not in body
                for url in ('https://youtube.com.invalid/watch?v=AbC123-xY_z',
                            'https://youtube.com/watch?v%5B%5D=AbC123-xY_z',
                            'https://youtube.com/watch?v=not-a-valid-id'):
                    connection.request('GET', '/?' + urlencode({'video': url}))
                    with connection.getresponse() as response:
                        assert response.status == 200 and response.read() == b'untouched'
                public_path = '/' + cookies.relative_to(site).as_posix()
                for script in ('script.min.js', 'gcm.js', 'other.js'):
                    connection.request('GET', public_path + '/' + script)
                    with connection.getresponse() as response:
                        expected = b'cookieyes-consent' if script == 'other.js' else b'cookieyes-consent-' + b'a' * 32
                        assert response.status == 200 and response.read() == b'const consent = "' + expected + b'";'
            finally:
                connection.close()

            warn.touch()
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            try:
                connection.request('GET', '/')
                with connection.getresponse() as response:
                    body = response.read()
                    assert response.status == 200 and body == b'<html><body>WordPress preview</body></html>'
            finally:
                connection.close()
            assert 'PHP Warning:  Intentional preview warning' in log_path.read_text()
            warn.unlink()

            fail.touch()
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            try:
                connection.request('GET', '/')
                with connection.getresponse() as response:
                    assert response.status == 200 and not response.read().endswith(b'</html>')
            finally:
                connection.close()

            try:
                check_site(port, log_path)
            except BackupError as error:
                assert str(error) == 'Die lokale WordPress-Seite konnte nicht geladen werden.'
            else:
                raise AssertionError('The probe accepted a fatal PHP error with HTTP 200.')

            fail.unlink()
            assert check_site(port, log_path), 'Fatal errors from previous requests must be ignored.'
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)

print('Vorschau, YouTube, profilbezogene CookieYes-Skripte, PHP-Warnungen und leere Seite geprüft.')
