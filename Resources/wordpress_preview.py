#!/usr/bin/env python3
"""Open a verified website snapshot as a private and editable local site."""
import contextlib
import fcntl
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote, urljoin, urlsplit
import uuid

sys.dont_write_bytecode = True
from backup import (HERE, BackupError, BackupPaused, RestoreNameCollision, case_sensitive_image,
                    case_sensitive_workspace, executable, pause_job, progress, restore_or_list, run,
                    stop_process, work_directory)

CONFIG = """<?php
define('DB_NAME', 'wordpress');
define('DB_USER', 'wordpress');
define('DB_PASSWORD', getenv('DIRSCHL_PREVIEW_PASSWORD'));
define('DB_HOST', 'localhost:' . getenv('DIRSCHL_PREVIEW_SOCKET'));
define('DB_CHARSET', 'utf8mb4');
define('DB_COLLATE', '');
define('WP_HOME', getenv('DIRSCHL_PREVIEW_URL'));
define('WP_SITEURL', WP_HOME);
define('WP_ENVIRONMENT_TYPE', 'local');
define('WP_DEBUG_DISPLAY', false);
define('WP_HTTP_BLOCK_EXTERNAL', true);
define('DISABLE_WP_CRON', true);
define('AUTOMATIC_UPDATER_DISABLED', true);
%SALTS%
$table_prefix = '%PREFIX%';
if (!defined('ABSPATH')) { define('ABSPATH', __DIR__ . '/'); }
require_once ABSPATH . 'wp-settings.php';
"""

MUSIC_PREVIEW_HOOKS = """<?php
// Keep optional album downloads from being rebuilt during a preview request.
$disableZipGeneration = static function ($settings) {
    $settings = is_array($settings) ? $settings : [];
    $settings['zip_auto_generate'] = '0';
    return $settings;
};
foreach (['option_dal_library_settings', 'default_option_dal_library_settings'] as $hook) {
    $GLOBALS['wp_filter'][$hook][10][] = ['function' => $disableZipGeneration, 'accepted_args' => 1];
}
unset($disableZipGeneration, $hook);
"""

YOUTUBE_PREVIEW_HOOKS = r"""<?php
if (defined('DIRSCHL_WORDPRESS_PREVIEW_HOOKS')) {
    return;
}
define('DIRSCHL_WORDPRESS_PREVIEW_HOOKS', true);
$dirschlPreviewYouTube = static function (string $url): string|false {
    $parts = parse_url($url);
    if ($parts === false || !in_array(strtolower($parts['scheme'] ?? ''), ['http', 'https'], true) ||
        isset($parts['user']) || isset($parts['pass']) || isset($parts['port'])) {
        return false;
    }
    $host = strtolower($parts['host'] ?? '');
    $path = $parts['path'] ?? '';
    parse_str($parts['query'] ?? '', $query);
    if ($host === 'youtu.be') {
        $id = substr($path, 1);
    } elseif (in_array($host, ['youtube.com', 'www.youtube.com', 'm.youtube.com',
                              'youtube-nocookie.com', 'www.youtube-nocookie.com'], true)) {
        $id = $path === '/watch' ? ($query['v'] ?? '') :
            (preg_match('~^/(?:embed|shorts|live|v)/([^/]+)$~D', $path, $match) ? $match[1] : '');
    } else {
        return false;
    }
    if (!is_string($id) || !preg_match('~^[A-Za-z0-9_-]{11}$~D', $id)) {
        return false;
    }
    $player = 'https://www.youtube-nocookie.com/embed/' . $id . '?autoplay=1';
    $start = $query['start'] ?? $query['t'] ?? '';
    if (is_string($start) && preg_match('~^([0-9]{1,7})s?$~iD', $start, $match)) {
        $player .= '&start=' . (int) $match[1];
    }
    // Keep the frame local until someone explicitly chooses to load this video.
    $placeholder = '<!doctype html><meta charset="utf-8">' .
        '<meta name="referrer" content="strict-origin-when-cross-origin">' .
        '<style>html,body{height:100%;margin:0}body{display:grid;place-items:center;background:#171717}' .
        'a{font:600 16px system-ui;color:#fff;padding:12px 20px;border-radius:8px;background:#a51818}</style>' .
        '<a href="' . htmlspecialchars($player, ENT_QUOTES, 'UTF-8') . '" target="_self">' .
        '&#9654; YouTube</a>';
    return '<iframe title="YouTube" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" ' .
        'style="display:block;width:100%;height:auto;aspect-ratio:16/9;border:0" ' .
        'allow="autoplay; encrypted-media; picture-in-picture; fullscreen" allowfullscreen srcdoc="' .
        htmlspecialchars($placeholder, ENT_QUOTES, 'UTF-8') . '"></iframe>';
};

$GLOBALS['wp_filter']['pre_oembed_result'][20][] = [
    'function' => static function ($result, $url) use ($dirschlPreviewYouTube) {
        return $result ?? ($dirschlPreviewYouTube($url) ?: null);
    },
    'accepted_args' => 2,
];
$GLOBALS['wp_filter']['init'][20][] = [
    'function' => static function () use ($dirschlPreviewYouTube) {
        // WordPress consults registered handlers before its saved oEmbed cache.
        wp_embed_register_handler(
            'dirschl-preview-youtube',
            '~^https?://(?:(?:www[.]|m[.])?youtube(?:-nocookie)?[.]com|youtu[.]be)/~i',
            static function ($matches, $attributes, $url) use ($dirschlPreviewYouTube) {
                return $dirschlPreviewYouTube($url);
            },
            99
        );
    },
    'accepted_args' => 0,
];
unset($dirschlPreviewYouTube);
"""

ROUTER = r"""<?php
function previewFontStylesheet(string $site, string $file): ?string {
    $css = file_get_contents($file, false, null, 0, 4 * 1024 * 1024 + 1);
    if ($css === false || strlen($css) > 4 * 1024 * 1024 || stripos($css, 'url(') === false) {
        return null;
    }
    $origins = json_decode(getenv('DIRSCHL_PREVIEW_FONT_ORIGINS') ?: '{}', true);
    $rewritten = preg_replace_callback('~\burl\(\s*(?:(["\'])(.*?)\1|([^\s"\')]+))\s*\)~is',
        static function (array $match) use ($site, $origins): string {
            $source = parse_url(($match[3] ?? '') !== '' ? $match[3] : $match[2]);
            if ($source === false || !isset($source['host'], $source['path']) ||
                isset($source['user']) || isset($source['pass']) ||
                !in_array(strtolower($source['scheme'] ?? 'https'), ['http', 'https'], true)) {
                return $match[0];
            }
            $host = preg_replace('~^www\.~', '', strtolower(rtrim($source['host'], '.')));
            if (!isset($origins[$host]) && !in_array($host, ['127.0.0.1', 'localhost', '[::1]'], true)) {
                return $match[0];
            }
            $path = rawurldecode($source['path']);
            if (!preg_match('~\.(?:woff2?|ttf|otf|eot)$~i', $path) ||
                preg_match('~(?:^|/)[.]~', $path) || str_contains($path, "\\") || str_contains($path, "\0")) {
                return $match[0];
            }
            foreach ([...($origins[$host] ?? []), ''] as $prefix) {
                if (!str_starts_with($path, $prefix . '/')) {
                    continue;
                }
                $relative = substr($path, strlen($prefix));
                $font = realpath($site . $relative);
                if ($font === false || !str_starts_with($font, $site . '/') || !is_file($font) ||
                    !preg_match('~\.(?:woff2?|ttf|otf|eot)$~i', $font)) {
                    continue;
                }
                $href = implode('/', array_map('rawurlencode', explode('/', $relative)));
                $suffix = (isset($source['query']) ? '?' . $source['query'] : '') .
                    (isset($source['fragment']) ? '#' . $source['fragment'] : '');
                return 'url("' . $href . strtr($suffix, ['"' => '%22', "\\" => '%5C', "\r" => '%0D', "\n" => '%0A']) . '")';
            }
            return $match[0];
        }, $css);
    return $rewritten !== null && $rewritten !== $css ? $rewritten : null;
}

function previewFileRoute(string $site, string $relative, bool $missing): string|false|null {
    $directory = $site;
    $parts = explode('/', $relative);
    $controller = null;
    // Interpret the common index.php fallback and unconditional RewriteRule denials.
    while (is_dir($directory)) {
        $configuration = $directory . '/.htaccess';
        if (is_file($configuration) && is_readable($configuration) && filesize($configuration) <= 65536) {
            $conditions = [];
            $relativeToDirectory = implode('/', $parts);
            foreach (file($configuration, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) ?: [] as $line) {
                if (preg_match('~^\h*RewriteCond\h+(.+)$~i', $line, $condition)) {
                    $conditions[] = preg_replace('~\h+~', ' ', trim($condition[1]));
                    continue;
                }
                if (!preg_match('~^\h*RewriteRule\h+(\S+)\h+(\S+)(?:\h+\[([^\]]+)\])?\h*$~i', $line, $rule)) {
                    continue;
                }
                sort($conditions);
                $guardedFallback = $conditions === ['%{REQUEST_FILENAME} !-d', '%{REQUEST_FILENAME} !-f'];
                $unconditional = !$conditions;
                $conditions = [];
                $flags = array_map('trim', explode(',', strtoupper($rule[3] ?? '')));
                $pattern = '~' . str_replace('~', '\~', $rule[1]) . '~';
                $ignoreCase = in_array('NC', $flags, true) || $rule[2] === '-';
                if (@preg_match($pattern . ($ignoreCase ? 'i' : ''), $relativeToDirectory) !== 1) {
                    continue;
                }
                if ($unconditional && $rule[2] === '-') {
                    if (in_array('F', $flags, true)) {
                        return false;
                    }
                    if (in_array('L', $flags, true) || in_array('END', $flags, true)) {
                        break;
                    }
                }
                if ($missing && $guardedFallback && $rule[2] === 'index.php' &&
                    !array_diff($flags, ['L', 'END', 'QSA', 'NC'])) {
                    $script = realpath($directory . '/index.php');
                    if ($script !== false && str_starts_with($script, $site . '/') && is_file($script)) {
                        $controller = $directory . '/index.php';
                    }
                    break;
                }
            }
        }
        if (count($parts) < 2) {
            break;
        }
        $directory .= '/' . array_shift($parts);
    }
    return $controller;
}

function previewConsentScript(string $relative, string $target): ?string {
    $scope = getenv('DIRSCHL_PREVIEW_PROFILE') ?: '';
    if (!preg_match('~^[a-f0-9]{32}$~D', $scope) ||
        !preg_match('~^wp-content/plugins/cookie-law-info/lite/frontend/js/(?:script|gcm)(?:[.]min)?[.]js$~D', $relative)) {
        return null;
    }
    $script = file_get_contents($target, false, null, 0, 1024 * 1024 + 1);
    if ($script === false || strlen($script) > 1024 * 1024 || !str_contains($script, 'cookieyes-consent')) {
        return null;
    }
    // A browser shares cookies across all ports on 127.0.0.1.
    return str_replace('cookieyes-consent', 'cookieyes-consent-' . $scope, $script);
}

$host = '127.0.0.1:' . $_SERVER['SERVER_PORT'];
if (($_SERVER['HTTP_HOST'] ?? '') !== $host || ($_SERVER['HTTP_SEC_FETCH_SITE'] ?? '') === 'cross-site') {
    http_response_code(403);
    return true;
}
$uri = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if (!is_string($uri)) {
    http_response_code(400);
    return true;
}
$kind = getenv('DIRSCHL_PREVIEW_KIND');
$relative = ltrim(preg_replace('~/+~', '/', rawurldecode($uri)), '/');
if (str_contains($relative, "\\") || str_contains($relative, "\0") ||
    preg_match('~(?:^|/)(?:[.]|(?:wp-config|config(?:[.](?:ini|example))?)[.]php(?:[./]|$))|[.](?:ini|sql|log)(?:[./]|$)|[.]php[.]bak(?:[-./]|$)~i', $relative) ||
    ($kind === 'matomo' && preg_match('~^(?:config|tmp/(?:cache|logs|sessions|templates_c))(?:/|$)~i', $relative))) {
    http_response_code(404);
    return true;
}
$site = __DIR__ . '/site';
$target = $site . '/' . $relative;
$resolved = realpath($target);
if ($resolved !== false && $resolved !== $site && !str_starts_with($resolved, $site . '/')) {
    http_response_code(404);
    return true;
}
if ($kind === 'wordpress' && ($hooks = getenv('DIRSCHL_PREVIEW_HOOKS'))) {
    // Virtual routes are executed by this router without PHP's automatic prepend.
    require_once $hooks;
}
if ($kind === 'wordpress' && str_starts_with($uri, '/wp-json/')) {
    $_GET['rest_route'] = substr($uri, strlen('/wp-json'));
    require $site . '/index.php';
    return true;
}
if ($kind === 'files') {
    $script = previewFileRoute($site, $relative, $resolved === false);
    if ($script === false) {
        http_response_code(403);
        return true;
    }
    if ($script !== null) {
        $_SERVER['SCRIPT_FILENAME'] = $script;
        $_SERVER['SCRIPT_NAME'] = $_SERVER['PHP_SELF'] = substr($script, strlen($site));
        unset($_SERVER['PATH_INFO']);
        chdir(dirname($script));
        require $script;
        return true;
    }
}
if ($kind === 'wordpress' && $resolved !== false && is_file($resolved) &&
    in_array($_SERVER['REQUEST_METHOD'], ['GET', 'HEAD'], true)) {
    $script = previewConsentScript($relative, $resolved);
    if ($script !== null) {
        header('Content-Type: application/javascript; charset=utf-8');
        header('Cache-Control: no-store');
        if ($_SERVER['REQUEST_METHOD'] !== 'HEAD') {
            echo $script;
        }
        return true;
    }
}
if ($resolved !== false && is_file($resolved) && str_ends_with(strtolower($relative), '.css') &&
    str_ends_with(strtolower($resolved), '.css') && in_array($_SERVER['REQUEST_METHOD'], ['GET', 'HEAD'], true)) {
    $css = previewFontStylesheet($site, $resolved);
    if ($css !== null) {
        header('Content-Type: text/css');
        header('Cache-Control: no-store');
        if ($_SERVER['REQUEST_METHOD'] !== 'HEAD') {
            echo $css;
        }
        return true;
    }
}
$directory = rtrim($target, '/');
if (is_file($target) || is_file($directory . '/index.php') || is_file($directory . '/index.html')) {
    return false;
}
if (is_dir($target) && is_file($directory . '/index.htm')) {
    header('Content-Type: text/html; charset=UTF-8');
    readfile($directory . '/index.htm');
    return true;
}
if ($kind === 'wordpress') {
    require $site . '/index.php';
    return true;
}
http_response_code(404);
return true;
"""


def installed_database(php, kind):
    extension = 'pdo_mysql' if kind == 'matomo' else 'mysqli'
    message = f'Für die lokale Vorschau werden PHP mit {extension} und MariaDB benötigt.'
    try:
        mariadb = Path(executable('mariadbd')).resolve().parent
    except BackupError as error:
        raise BackupError(message) from error
    if not all(os.access(mariadb / command, os.X_OK) for command in ('mariadb-install-db', 'mariadb')):
        raise BackupError(message)
    try:
        run([php, '-r', f'exit(PHP_VERSION_ID >= 80000 && extension_loaded("{extension}") ? 0 : 1);'], timeout=10)
    except BackupError as error:
        raise BackupError(message) from error
    if kind == 'wordpress' and not (HERE / 'wp-cli.phar').is_file():
        raise BackupError('WP-CLI fehlt im App-Paket.')
    return mariadb


@contextlib.contextmanager
def local_process(command, log, *, env=None, cwd=None):
    with log.open('wb') as output:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                   env=env, cwd=cwd, start_new_session=True)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    stop_process(process)


def wait_until(process, check, message):
    until = time.monotonic() + 15
    while time.monotonic() < until and process.poll() is None:
        try:
            if check():
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.15)
    raise BackupError(message)


def restore(payload, folder):
    result = restore_or_list({**payload, 'action': 'restore', 'restoreDestination': str(folder)})
    restored = Path(result['folder'])
    site = restored / 'site'
    sql = restored / 'database.sql'
    if site.is_symlink() or not site.is_dir() or sql.is_symlink():
        raise BackupError('Dieser Sicherungsstand enthält keine Website-Dateien.')
    for entry in site.rglob('*'):
        if entry.is_symlink() and not entry.resolve().is_relative_to(site):
            raise BackupError('Die Arbeitskopie enthält einen Dateilink außerhalb der Website.')
    mode = payload['profile'].get('databaseMode')
    if all((site / name).is_file() for name in ('index.php', 'wp-load.php', 'wp-settings.php', 'wp-admin/admin.php')):
        kind = 'wordpress'
    elif all((site / name).is_file() for name in ('index.php', 'config/config.ini.php', 'core/Version.php')):
        kind = 'matomo'
    elif mode == 'none':
        if not any((site / name).is_file() for name in ('index.php', 'index.html', 'index.htm')):
            raise BackupError('Der Sicherungsstand enthält keine Startdatei (index.php, index.html oder index.htm).')
        kind = 'files'
    else:
        raise BackupError('Die lokale Vorschau benötigt einen vollständigen WordPress- oder Matomo-Sicherungsstand.')
    if kind != 'files' and (not sql.is_file() or sql.stat().st_size == 0):
        raise BackupError('Bitte für die lokale Vorschau einen Sicherungsstand mit Dateien und Datenbank wählen.')
    site.rename(folder / 'site')
    if kind != 'files':
        sql.rename(folder / 'import.sql')
    shutil.rmtree(restored)
    return kind


def wordpress_prefix(tables):
    names = set(tables.splitlines())
    suffixes = ('options', 'posts', 'postmeta', 'users', 'usermeta')
    prefixes = [name[:-len('options')] for name in names if name.endswith('options')]
    matches = [prefix for prefix in prefixes if all(prefix + suffix in names for suffix in suffixes)]
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9_]{0,48}', matches[0]):
        raise BackupError('In der Sicherung wurde keine eindeutige WordPress-Datenbank gefunden.')
    prefix = matches[0]
    if {prefix + 'blogs', prefix + 'sitemeta'} <= names:
        raise BackupError('Die lokale Vorschau unterstützt einzelne WordPress-Websites.')
    return prefix


def configure_site(folder, prefix):
    site = folder / 'site'
    (site / 'wp-config.php').unlink(missing_ok=True)
    for name in ('db.php', 'object-cache.php', 'advanced-cache.php', 'sunrise.php', 'maintenance.php'):
        drop_in = site / 'wp-content' / name
        if drop_in.is_file() or drop_in.is_symlink():
            inactive = folder / 'deaktivierte-drop-ins'
            inactive.mkdir(exist_ok=True)
            drop_in.rename(inactive / name)
    salts = '\n'.join(f"define('{key}_{suffix}', '{secrets.token_hex(32)}');"
                      for key in ('AUTH', 'SECURE_AUTH', 'LOGGED_IN', 'NONCE') for suffix in ('KEY', 'SALT'))
    (site / 'wp-config.php').write_text(CONFIG.replace('%PREFIX%', prefix).replace('%SALTS%', salts), encoding='utf-8')


def configure_matomo(folder, socket_path, password, port, first_start):
    config = folder / 'site/config/config.ini.php'
    replacements = {
        'database': {
            'host': '"localhost"', 'port': '3306', 'unix_socket': f'"{socket_path}"',
            'username': '"matomo"', 'password': f'"{password}"', 'dbname': '"matomo"',
            'adapter': r'"PDO\MYSQL"', 'enable_ssl': '0',
        },
        'database_reader': {'host': '""', 'username': '""', 'password': '""', 'dbname': '""'},
        'general': {
            'trusted_hosts[]': f'"127.0.0.1:{port}"', 'enable_trusted_host_check': '1',
            'force_ssl': '0', 'assume_secure_protocol': '0', 'enable_internet_features': '0',
            'enable_auto_update': '0', 'enable_update_communication': '0',
            'login_allowlist_ip[]': '"127.0.0.1"', 'login_logout_url': '""',
        },
        'cache': {'backend': '"file"'},
    }
    # Keep the table prefix, installed plugins and settings from the restored installation.
    content = config.read_text(encoding='utf-8-sig')
    sections = re.split(r'(?m)^([ \t]*\[([^\]\r\n]+)\][ \t]*(?:;[^\n]*)?\n)', content)
    seen = set()
    for index in range(1, len(sections), 3):
        name = sections[index + 1].strip().lower()
        updates = replacements.get(name)
        if updates is None:
            continue
        seen.add(name)
        keys = {key.removesuffix('[]') for key in updates}
        body = sections[index + 2].splitlines(keepends=True)
        kept = []
        for line in body:
            key = re.match(r'^\s*([\w]+)\s*(?:\[[^\]]*\])?\s*=', line)
            if key and (key[1].lower() in keys or (name == 'general' and key[1].lower().startswith('proxy_'))):
                continue
            kept.append(line)
        sections[index + 2] = ''.join(f'{key} = {value}\n' for key, value in updates.items()) + ''.join(kept)
    content = sections[0] + ''.join(sections[index] + sections[index + 2] for index in range(1, len(sections), 3))
    for name in (name for name in replacements if name not in seen):
        section = name.capitalize() if name in ('general', 'cache') else name
        content += f'\n[{section}]\n' + ''.join(f'{key} = {value}\n' for key, value in replacements[name].items())
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=config.parent, prefix='.preview-', delete=False) as pending:
        pending.write(content)
    try:
        Path(pending.name).replace(config)
    finally:
        Path(pending.name).unlink(missing_ok=True)
    if first_start:
        for name in ('cache', 'templates_c', 'assets'):
            cache = folder / 'site/tmp' / name
            if cache.is_symlink():
                cache.unlink()
            elif cache.is_dir():
                shutil.rmtree(cache)


def php_command(php, folder, runtime, *, for_cli=False, prepend=None):
    php_access = [str(folder / 'site'), str(runtime)]
    if for_cli:
        php_access.append(str(HERE))
    else:
        php_access.append(str(folder / 'router.php'))
    # The PHP process can listen locally and reach only its own database socket.
    # Limit writes by extensions and child processes as well as by PHP itself.
    profile = f"""(version 1)
    (allow default)
    (deny network*)
    (allow network-bind (local ip "localhost:*"))
    (allow network-inbound (local ip "localhost:*"))
    (allow network-outbound (remote unix-socket (path {json.dumps(str(runtime / 'db.sock'), ensure_ascii=False)})))
    (deny file-write*)
    (allow file-write* (subpath {json.dumps(str(folder / 'site'), ensure_ascii=False)})
                       (subpath {json.dumps(str(runtime), ensure_ascii=False)}) (literal "/dev/null"))
    """
    return ['/usr/bin/sandbox-exec', '-p', profile, php,
            '-d', f'open_basedir={":".join(php_access)}', '-d', 'sendmail_path=/usr/bin/true',
            '-d', 'opcache.enable=0', '-d', 'opcache.enable_cli=0',
            '-d', 'memory_limit=512M', '-d', 'log_errors=1',
            '-d', 'display_errors=0', '-d', f'upload_tmp_dir={runtime}',
            '-d', f'session.save_path={runtime}'] + (['-d', f'auto_prepend_file={prepend}'] if prepend else [])


def configure_urls(query, folder, php, runtime, env, prefix, url):
    rows = query(f"SELECT option_value FROM `{prefix}options` WHERE option_name IN ('siteurl','home');",
                 database=True).decode('utf-8').splitlines()
    sources = set()
    for row in rows:
        try:
            source = urlsplit(row)
        except ValueError:
            continue
        if (source.scheme in ('http', 'https') and source.hostname and source.username is None and source.password is None
                and not (source.fragment or source.query)):
            sources.add(row.rstrip('/'))
            if source.hostname != '127.0.0.1':
                sources.add(source._replace(scheme='http' if source.scheme == 'https' else 'https').geturl().rstrip('/'))
    for source in sorted(sources - {url}, key=len, reverse=True):
        if not source or len(source) > 2048:
            continue
        run([*php_command(php, folder, runtime, for_cli=True), str(HERE / 'wp-cli.phar'),
             f'--path={folder / "site"}', '--skip-plugins', '--skip-themes', '--skip-packages',
             'search-replace', '--all-tables-with-prefix', '--skip-columns=guid',
             source, url], cwd=runtime, env=env, timeout=3600)
    query(f"UPDATE `{prefix}options` SET option_value='{url}' WHERE option_name IN ('siteurl','home');",
          database=True)
    return sources


def preview_font_origins(profile, wordpress_urls):
    candidates = [profile.get(key) for key in ('websiteURL', 'wordpressURL', 'directConnectorURL')]
    name = (profile.get('name') or '').strip()
    if re.fullmatch(r'[\w-]+(?:\.[\w-]+)+', name):
        candidates.append('https://' + name)
    origins = {}
    for candidate in [*candidates, *wordpress_urls]:
        if not isinstance(candidate, str) or len(candidate) > 2048:
            continue
        try:
            url = urlsplit(candidate)
            host = (url.hostname or '').rstrip('.').removeprefix('www.')
            prefix = unquote(url.path, errors='strict').rstrip('/')
        except (ValueError, UnicodeError):
            continue
        if url.scheme not in ('http', 'https') or not host or url.username or url.password:
            continue
        origins.setdefault(host, set()).add(prefix)
    return {host: sorted(prefixes, key=lambda prefix: (-len(prefix), prefix)) for host, prefixes in origins.items()}


def prepare_divi_styles(query, folder, php, runtime, env, prefix):
    template = query(f"SELECT option_value FROM `{prefix}options` WHERE option_name='template';",
                     database=True).strip().lower()
    if template not in (b'divi', b'extra'):
        return False
    progress('Divi-Styles lokal neu aufbauen')
    # Divi's reset clears generated files and the derived rendering metadata kept in WordPress.
    code = """
        if (is_callable(['ET_Core_PageResource', 'startup']) &&
            is_callable(['ET_Core_PageResource', 'do_remove_static_resources'])) {
            ET_Core_PageResource::startup();
            ET_Core_PageResource::do_remove_static_resources('all', 'all', true);
            echo 'DIRSCHL_DIVI_CACHE_RESET';
        }
    """
    result = run([*php_command(php, folder, runtime, for_cli=True), str(HERE / 'wp-cli.phar'),
                  f'--path={folder / "site"}', '--skip-plugins', '--skip-packages', 'eval', code],
                 cwd=runtime, env=env, timeout=90)
    return b'DIRSCHL_DIVI_CACHE_RESET' in result


class EmptyPreviewPage(BackupError):
    pass


def repair_preview_theme(folder, php, runtime, env):
    # Keep a valid child theme. If it is missing, prefer its saved parent or the only usable theme.
    code = """
        $stylesheet = (string) get_option('stylesheet');
        $template = (string) get_option('template');
        $themes = wp_get_themes();
        $theme = $themes[$stylesheet] ?? $themes[$template] ?? null;
        if ($theme === null && count($themes) === 1) {
            $theme = reset($themes);
        }
        if ($theme === null) {
            return;
        }
        $new_template = $theme->get_template();
        $new_stylesheet = $theme->get_stylesheet();
        if ($new_template === $template && $new_stylesheet === $stylesheet) {
            return;
        }
        update_option('template', $new_template);
        update_option('stylesheet', $new_stylesheet);
        if (get_option('template') === $new_template && get_option('stylesheet') === $new_stylesheet) {
            echo 'DIRSCHL_PREVIEW_THEME_CHANGED';
        }
    """
    result = run([*php_command(php, folder, runtime, for_cli=True), str(HERE / 'wp-cli.phar'),
                  f'--path={folder / "site"}', '--skip-plugins', '--skip-themes', '--skip-packages',
                  'eval', code], cwd=runtime, env=env, timeout=90)
    return b'DIRSCHL_PREVIEW_THEME_CHANGED' in result


def check_site(port, php_log, message='Die lokale WordPress-Seite konnte nicht geladen werden.'):
    origin = f'http://127.0.0.1:{port}'
    path = '/'
    with php_log.open('rb') as errors:
        errors.seek(0, os.SEEK_END)
        for _ in range(5):
            with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=10)) as conn:
                conn.request('GET', path)
                with conn.getresponse() as response:
                    # A fatal PHP error after headers have been sent can still leave HTTP 200.
                    has_content = False
                    while chunk := response.read(64 * 1024):
                        if not has_content and chunk.strip():
                            has_content = True
                    if any(re.search(rb'PHP (?:Fatal|Parse) error:', line) for line in errors):
                        raise BackupError(message)
                    if 200 <= response.status < 300:
                        if not has_content:
                            raise EmptyPreviewPage('Die lokale Website liefert eine leere Seite.')
                        return True
                    location = response.getheader('Location')
                    if not 300 <= response.status < 400 or not location:
                        return False
                    target = urlsplit(urljoin(origin + path, location))
                    if f'{target.scheme}://{target.netloc}' != origin:
                        return False
                    path = target.path + (f'?{target.query}' if target.query else '')
    return False


@contextlib.contextmanager
def local_database(folder, runtime, maria, kind, settings, first_start):
    password = settings['password']
    if not isinstance(password, str) or not re.fullmatch(r'[a-f0-9]{48}', password):
        raise BackupError('Die Einstellungen der lokalen Arbeitskopie sind ungültig.')
    basedir = maria.parent
    data = folder / 'mariadb'
    progress('Lokale Datenbank vorbereiten')
    if first_start:
        run([str(maria / 'mariadb-install-db'), '--no-defaults', f'--basedir={basedir}', f'--datadir={data}',
             '--skip-test-db', '--skip-name-resolve', '--auth-root-authentication-method=socket'],
            timeout=90)
    unix_socket = runtime / 'db.sock'
    admin = pwd.getpwuid(os.getuid()).pw_name
    mysql = [str(maria / 'mariadb'), '--no-defaults', '--protocol=SOCKET', f'--socket={unix_socket}',
             '--default-character-set=utf8mb4', '--batch', '--skip-column-names', '--local-infile=0']

    def query(sql, *, database=False):
        return run([*mysql, f'--user={admin}', *([kind] if database else [])], payload=sql.encode(), timeout=12)

    def database_ready():
        with contextlib.suppress(BackupError):
            return query('SELECT 1;') == b'1\n'
        return False

    with local_process([str(maria / 'mariadbd'), '--no-defaults', f'--basedir={basedir}', f'--datadir={data}',
                        f'--socket={unix_socket}', f'--pid-file={runtime / "db.pid"}',
                        '--skip-networking', '--skip-name-resolve', '--skip-symbolic-links', '--skip-log-bin',
                        f'--secure-file-priv={runtime}', '--event-scheduler=OFF', '--local-infile=0'],
                       folder / 'database.log') as db:
        wait_until(db, database_ready, 'Die lokale MariaDB konnte nicht gestartet werden.')
        if first_start:
            query(f"CREATE DATABASE {kind} CHARACTER SET utf8mb4;"
                  f"CREATE USER '{kind}'@'localhost' IDENTIFIED BY '{password}';"
                  f"GRANT ALL ON {kind}.* TO '{kind}'@'localhost';")
            progress('Datenbank lokal importieren')
            with (folder / 'import.sql').open('rb') as dump:
                run([*mysql, '--binary-mode', f'--user={kind}', kind],
                    source=dump, env={**os.environ, 'MYSQL_PWD': password}, timeout=3600)
        yield db, query


def launch_site(folder, php, owner, settings, profile, *, first_start):
    kind = settings.get('kind', 'wordpress')
    if kind not in ('wordpress', 'matomo', 'files'):
        raise BackupError('Die Einstellungen der lokalen Arbeitskopie sind ungültig.')
    site = folder / 'site'
    with tempfile.TemporaryDirectory(prefix='dirschl-web-', dir='/private/tmp') as path, contextlib.ExitStack() as services:
        runtime = Path(path)
        db = None
        if kind != 'files':
            address = installed_database(php, kind)
            db, query = services.enter_context(local_database(folder, runtime, address, kind, settings, first_start))
        with socket.socket() as reserve:
            previous = settings.get('port')
            preferred = previous if type(previous) is int and 1024 <= previous <= 65535 else 0
            try:
                reserve.bind(('127.0.0.1', preferred))
            except OSError:
                reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        unix_socket = runtime / 'db.sock'
        env = {'HOME': str(runtime), 'TMPDIR': str(runtime), 'PATH': '/usr/bin:/bin',
               'DIRSCHL_PREVIEW_KIND': kind, 'DIRSCHL_PREVIEW_URL': url}
        if kind == 'wordpress':
            env.update(WP_CLI_CONFIG_PATH='/dev/null', WP_CLI_GLOBAL_CONFIG_PATH='/dev/null',
                       DIRSCHL_PREVIEW_SOCKET=str(unix_socket), DIRSCHL_PREVIEW_PASSWORD=settings['password'])
            prefix = wordpress_prefix(query('SHOW TABLES;', database=True).decode('utf-8'))
            if first_start:
                configure_site(folder, prefix)
            progress('WordPress-Adressen lokal anpassen')
            sources = configure_urls(query, folder, php, runtime, env, prefix, url)
            known_sources = set(settings.get('fontSiteURLs', []))
            known_sources.update(source for source in sources if urlsplit(source).hostname not in ('localhost', '127.0.0.1', '::1'))
            settings['fontSiteURLs'] = sorted(known_sources)
            if settings.get('diviStylesPrepared') is not True:
                settings['diviStylesPrepared'] = prepare_divi_styles(query, folder, php, runtime, env, prefix)
        elif kind == 'matomo':
            progress('Matomo für die lokale Vorschau einrichten')
            configure_matomo(folder, unix_socket, settings['password'], port, first_start)
        env['DIRSCHL_PREVIEW_FONT_ORIGINS'] = json.dumps(preview_font_origins(profile, settings.get('fontSiteURLs', [])))
        prepend = None
        if kind == 'wordpress':
            hooks = YOUTUBE_PREVIEW_HOOKS
            if (site / 'wp-content/plugins/dirschl-music/dirschl-music.php').is_file():
                hooks += MUSIC_PREVIEW_HOOKS.removeprefix('<?php\n')
            prepend = runtime / 'wordpress-preview-hooks.php'
            prepend.write_text(hooks, encoding='utf-8')
            env['DIRSCHL_PREVIEW_HOOKS'] = str(prepend)
            env['DIRSCHL_PREVIEW_PROFILE'] = uuid.UUID(profile['id']).hex
        progress('Lokalen Webserver starten')
        (folder / 'router.php').write_text(ROUTER, encoding='utf-8')
        command = [*php_command(php, folder, runtime, prepend=prepend), '-S', f'127.0.0.1:{port}',
                   '-t', str(site), str(folder / 'router.php')]
        php_log = folder / 'php.log'
        server = services.enter_context(local_process(command, php_log, env=env, cwd=site))
        message = 'Die lokale Website konnte nicht geladen werden.'

        def verify_page():
            return check_site(port, php_log, message)

        try:
            try:
                wait_until(server, verify_page, message)
            except EmptyPreviewPage:
                if kind != 'wordpress' or not repair_preview_theme(folder, php, runtime, env):
                    raise
                settings['diviStylesPrepared'] = prepare_divi_styles(query, folder, php, runtime, env, prefix)
                wait_until(server, verify_page, message)
        except EmptyPreviewPage:
            raise
        except BackupError as error:
            with php_log.open('rb') as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - 1000))
                detail = log.read().decode('utf-8', 'replace').strip()
            raise BackupError(f'{error}\n{detail}' if detail else str(error)) from error
        marker = folder / 'preview.json'
        updated = {**settings, 'kind': kind, 'port': port}
        if first_start or updated != json.loads(marker.read_text()):
            temp_marker = folder / '.preview-partial.json'
            temp_marker.write_text(json.dumps(updated))
            temp_marker.replace(marker)
        if first_start:
            (folder / 'import.sql').unlink(missing_ok=True)
            (folder / '.dirschl-preparing').unlink()
        print(json.dumps({'previewURL': url + '/', 'folder': str(site)}), flush=True)
        while os.getppid() == owner:
            if server.poll() is not None or (db is not None and db.poll() is not None):
                raise BackupError('Die lokale Vorschau wurde unerwartet beendet.')
            time.sleep(0.3)


def preview_copy(payload, folder, php, owner):
    if folder.is_symlink():
        raise BackupError('Der Ordner der lokalen Arbeitskopie ist ungültig.')
    first_start = not (folder / 'preview.json').is_file()
    if first_start and folder.exists():
        if not (folder / '.dirschl-preparing').is_file():
            raise BackupError('Der Ordner der lokalen Arbeitskopie ist ungültig.')
        shutil.rmtree(folder)
    try:
        if first_start:
            folder.mkdir()
            (folder / '.dirschl-preparing').touch()
            kind = restore(payload, folder)
            settings = {'kind': kind}
            if kind != 'files':
                settings['password'] = secrets.token_hex(24)
        else:
            settings = json.loads((folder / 'preview.json').read_text())
        launch_site(folder, php, owner, settings, payload['profile'], first_start=first_start)
    finally:
        if first_start and folder.exists() and not (folder / 'preview.json').is_file():
            shutil.rmtree(folder)


def preview(payload):
    owner = os.getppid()
    homebrew = Path('/opt/homebrew')
    versioned_php = sorted(homebrew.glob('opt/php@*/bin'), reverse=True)
    php = executable('php', directories=(homebrew / 'bin', homebrew / 'opt/php/bin',
                                         *versioned_php, '/usr/bin', '/usr/local/bin'))
    identifier = uuid.UUID(payload['profile']['id']).hex
    snapshot = payload.get('snapshot') or ''
    if not re.fullmatch(r'(?:plain-)?[a-f0-9]{8,64}', snapshot):
        raise BackupError('Bitte einen gültigen Sicherungsstand auswählen.')
    key = f'preview-{snapshot}'
    support = work_directory().parent
    legacy = support / 'WordPress-Vorschauen' / identifier
    use_legacy = (legacy / snapshot).exists() or case_sensitive_image(legacy, key).exists()
    root = legacy if use_legacy else support / 'Website-Vorschauen' / identifier
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder = root / snapshot
    with (root / f'{snapshot}.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BackupError('Dieser Sicherungsstand ist bereits als lokale Vorschau geöffnet.') from error
        image = case_sensitive_image(root, key)
        if not (image.exists() or image.is_symlink()):
            try:
                preview_copy(payload, folder, php, owner)
                return
            except RestoreNameCollision:
                if sys.platform != 'darwin':
                    raise
        progress('Arbeitsvolume für Groß- und Kleinschreibung öffnen')
        with case_sensitive_workspace(root, key, keep_image=True) as volume:
            preview_copy(payload, volume / ('WordPress' if use_legacy else 'Website'), php, owner)


if __name__ == '__main__':
    os.umask(0o077)
    signal.signal(signal.SIGTERM, pause_job)
    try:
        preview(json.load(sys.stdin))
    except BackupPaused:
        pass
    except (BackupError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps({'message': 'Lokale Vorschau beendet.'}, ensure_ascii=False))
