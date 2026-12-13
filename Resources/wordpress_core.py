"""Verify saved WordPress core files against the public release checksums."""
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
from urllib.parse import urlencode
from zipfile import BadZipFile, ZipFile


OPTIONAL_ROOT_FILES = frozenset({'license.txt', 'readme.html', 'wp-config-sample.php'})
CORE_DIRECTORIES = ('wp-admin/', 'wp-includes/')
REPAIR_FILE_LIMIT = 32 * 1024 * 1024
VERSION_FILE = 'wp-includes/version.php'


def read_release(path):
    with path.open('rb') as stream:
        source = stream.read(65537)
    if len(source) > 65536:
        raise ValueError('Die WordPress-Version kann nicht sicher gelesen werden.')
    source = source.decode('utf-8', errors='replace')
    version = re.search(r'''(?m)^\s*\$wp_version\s*=\s*['"]([0-9]+(?:\.[0-9]+){1,2})['"]\s*;''', source)
    locale = re.search(r'''(?m)^\s*\$wp_local_package\s*=\s*['"]([a-zA-Z0-9_]{2,30})['"]\s*;''', source)
    if not version:
        raise ValueError('Die WordPress-Version wurde nicht erkannt.')
    return version[1], locale[1] if locale else 'en_US'


def file_checksum(path):
    digest = hashlib.md5(usedforsecurity=False)
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def reference_file(version, locale, relative, checksum, directory, release_directory=None):
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,2}', version) or not re.fullmatch(r'[a-zA-Z0-9_]{2,30}', locale):
        raise ValueError('Ungültige WordPress-Version oder Sprache.')
    language = locale.lower().split('_')
    hosts = dict.fromkeys(('-'.join(language), language[0], language[-1])) if locale != 'en_US' else ()
    packages = [(f'{host}.wordpress.org', f'/wordpress-{version}-{locale}.zip') for host in hosts]
    packages.append(('downloads.wordpress.org', f'/release/wordpress-{version}.zip'))
    original = directory / relative.rsplit('/', 1)[-1]
    for host, url_path in packages:
        package = (release_directory or directory) / ('.release-' + host + '.zip')
        try:
            if not package.exists():
                with closing(http.client.HTTPSConnection(host, timeout=60)) as connection:
                    connection.request('GET', url_path)
                    with connection.getresponse() as response:
                        if response.status != 200:
                            continue
                        pending = package.with_suffix('.pending')
                        with pending.open('wb') as stream:
                            for block in iter(lambda: response.read(1024 * 1024), b''):
                                if stream.tell() + len(block) > 128 * 1024 * 1024:
                                    raise ValueError('Das offizielle WordPress-Paket ist zu groß.')
                                stream.write(block)
                        pending.replace(package)
            with ZipFile(package) as archive:
                member = archive.getinfo('wordpress/' + relative)
                if member.is_dir() or member.file_size > REPAIR_FILE_LIMIT:
                    raise ValueError('Die Referenzdatei ist keine unterstützte WordPress-Kerndatei.')
                with archive.open(member) as source, original.open('wb') as target:
                    shutil.copyfileobj(source, target)
            if file_checksum(original) == checksum:
                return original
        except (BadZipFile, KeyError):
            continue
        finally:
            if release_directory is None:
                package.unlink(missing_ok=True)
    raise ValueError('Die Originaldatei konnte aus dem offiziellen WordPress-Paket nicht mit passender Prüfsumme geladen werden.')


def release_checksums(version, locale):
    query = urlencode({'version': version, 'locale': locale})
    connection = http.client.HTTPSConnection('api.wordpress.org', timeout=20)
    try:
        connection.request('GET', '/core/checksums/1.0/?' + query)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'WordPress.org meldet HTTP {response.status}.')
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError('Die WordPress-Prüfsummenliste ist zu groß.')
        document = json.loads(data)
        checksums = document.get('checksums') if isinstance(document, dict) else None
        if not isinstance(checksums, dict) or not {'wp-includes/version.php', 'wp-admin/index.php'} <= checksums.keys():
            return None
        selected = {}
        for path, digest in checksums.items():
            if (not path or '\\' in path or '\0' in path or any(part in ('', '.', '..') for part in path.split('/'))
                    or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{32}', digest)):
                raise ValueError('WordPress.org hat eine ungültige Prüfsummenliste geliefert.')
            if path != 'wp-config.php' and not path.startswith('wp-content/'):
                selected[path] = digest
        return selected
    finally:
        connection.close()


def php_loader_indicators(path):
    # This heuristic applies only to PHP files which already differ from the official release.
    if path.suffix.casefold() != '.php':
        return []
    try:
        if path.resolve(strict=True) != path:
            return []
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return []
            data = source.read(1024 * 1024)
    except (OSError, RuntimeError):
        return []
    if not data.lstrip().startswith(b'<?php'):
        return []
    token = rb'''(?s:/\*.*?\*/)|//[^\n]*|\#[^\n]*|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z_0-9]*(?=\s*\()'''
    calls = set()
    long_encoded_string = False
    for match in re.finditer(token, data):
        value = match[0]
        if value[0] in (34, 39):
            long_encoded_string = long_encoded_string or bool(re.search(rb'[A-Za-z0-9+/]{256,}={0,2}', value))
        elif value[0] not in (35, 47):
            calls.add(value.lower())
    decoders = (b'base64_decode', b'gzinflate', b'gzuncompress', b'openssl_decrypt')
    return ['obfuscatedPHP'] if b'eval' in calls and long_encoded_string and calls.intersection(decoders) else []


def compare(folder, progress, fetch=release_checksums):
    report = {'state': 'unavailable', 'checked': 0, 'issueCount': 0, 'modifiedCount': 0, 'unreadableCount': 0, 'optionalMissingCount': 0,
              'suspiciousCount': 0, 'issues': []}
    site = folder / 'site'
    version_file = site / VERSION_FILE
    if site.is_symlink() or not site.is_dir():
        return report
    if not version_file.exists():
        if (site / 'wp-admin').is_dir() or (site / 'wp-includes').is_dir():
            return {**report, 'state': 'error', 'error': 'Die WordPress-Version fehlt im Sicherungsstand.'}
        return {**report, 'state': 'notWordPress'}
    if version_file.resolve() != version_file or not version_file.is_file() or version_file.stat().st_size > 65536:
        return {**report, 'state': 'error', 'error': 'Die WordPress-Version kann nicht sicher gelesen werden.'}
    try:
        report['version'], report['locale'] = read_release(version_file)
    except ValueError as error:
        return {**report, 'state': 'error', 'error': str(error)}
    progress('Offizielle WordPress-Prüfsummen laden')
    checksums = fetch(report['version'], report['locale'])
    if not checksums:
        return {**report, 'state': 'noChecksums'}
    progress('WordPress-Kerndateien vergleichen')
    missing = []

    def issue(path, kind):
        report['issueCount'] += 1
        if kind == 'modified':
            report['modifiedCount'] += 1
        if kind == 'unreadable':
            report['unreadableCount'] += 1
        if kind == 'optionalMissing':
            report['optionalMissingCount'] += 1
        entry = {'path': path, 'kind': kind}
        if kind in ('missing', 'optionalMissing'):
            missing.append(entry)
            return
        indicators = php_loader_indicators(site / path) if kind in ('modified', 'additional') else []
        if indicators:
            report['suspiciousCount'] += 1
            entry['indicators'] = indicators
        issues = report['issues']
        if len(issues) < 100:
            issues.append(entry)
        elif indicators:
            replace = next((index for index in range(len(issues) - 1, -1, -1) if not issues[index].get('indicators')), None)
            if replace is not None:
                issues[replace] = entry

    for relative, expected in checksums.items():
        path = site / relative
        try:
            if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
                issue(relative, 'unreadable')
                continue
            digest = file_checksum(path)
            report['checked'] += 1
            if digest != expected:
                issue(relative, 'modified')
        except FileNotFoundError:
            issue(relative, 'optionalMissing' if relative in OPTIONAL_ROOT_FILES else 'missing')
        except (OSError, RuntimeError):
            issue(relative, 'unreadable')
    for directory in (site / 'wp-admin', site / 'wp-includes'):
        if directory.is_symlink():
            continue
        for parent, directories, files in os.walk(directory, followlinks=False):
            for name in files + [name for name in directories if (Path(parent) / name).is_symlink()]:
                relative = (Path(parent) / name).relative_to(site).as_posix()
                if relative not in checksums:
                    issue(relative, 'additional')
    report['issues'].extend(missing)
    report['missingCount'] = len(missing)
    report['state'] = 'differences' if report['issueCount'] else 'matches'
    return report
