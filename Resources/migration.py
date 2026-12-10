"""Export a verified snapshot for the one-time PHP migration installer."""
import base64
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import struct
import tempfile
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from backup import (HERE, BackupError, ProgressMeter, active_backup_paths, executable,
                    progress, relative_path, require_outside_backups, restore_or_list, run, work_directory)


MAX_STATEMENT = 8 * 1024 * 1024
SQL_TOKEN = re.compile(rb"""\\.|['"\x60;#]|--(?=[\x00-\x20])|/\*|\*/""")
SQL_LINE_LIMIT = MAX_STATEMENT + 1
SQL_BODY = rb'(?:SET|CREATE\s+TABLE|DROP\s+TABLE\s+IF\s+EXISTS|ALTER\s+TABLE|INSERT\s+INTO|REPLACE\s+INTO|LOCK\s+TABLES|UNLOCK\s+TABLES|START\s+TRANSACTION|COMMIT|BEGIN)\b'
SQL_DIRECT = re.compile(rb'^' + SQL_BODY, re.I)
SQL_VERSIONED = re.compile(rb'^/\*(?:!|M!)\d{5,6}\s+' + SQL_BODY + rb'.*\*/$', re.I | re.S)
SQL_DUMP_DROP = re.compile(rb'^(?:/\*(?:!|M!)\d{5,6}\s+)?DROP\s+TABLE\s+IF\s+EXISTS\b', re.I)


def dump_statements(source):
    """Split the SQL emitted by the supported exporters, preserving quoted data."""
    statement = bytearray()
    quote = None
    comment = False
    while line := source.readline(SQL_LINE_LIMIT):
        if len(line) > MAX_STATEMENT:
            raise BackupError('Eine Zeile im SQL-Export überschreitet 8 MiB.')
        if not statement.strip() and quote is None and not comment:
            if line.startswith(b'/*M!999999\\- enable the sandbox mode */'):
                continue
            if line.lstrip().upper().startswith(b'DELIMITER '):
                raise BackupError('Dieser SQL-Export enthält Routinen oder Trigger mit einem eigenen Trennzeichen.')
        position = 0
        for match in SQL_TOKEN.finditer(line):
            token = match.group()
            statement.extend(line[position:match.start()])
            position = match.end()
            if quote is not None:
                if token == quote:
                    quote = None
            elif comment:
                if token == b'*/':
                    comment = False
            elif token in (b'--', b'#'):
                statement.extend(b'\n')
                position = len(line)
                break
            elif token == b'/*':
                comment = True
            elif token in (b"'", b'"', b'\x60'):
                quote = token
            elif token == b';':
                sql = bytes(statement).strip()
                if sql:
                    if not (SQL_DIRECT.match(sql) or SQL_VERSIONED.match(sql)):
                        raise BackupError('Der SQL-Export enthält eine Anweisung außerhalb des unterstützten Tabellenimports.')
                    if len(sql) > MAX_STATEMENT:
                        raise BackupError('Eine Anweisung im SQL-Export überschreitet 8 MiB.')
                    # The target is a fresh database. Dump-generated drops are unnecessary there.
                    if not SQL_DUMP_DROP.match(sql):
                        yield sql
                statement.clear()
                continue
            statement.extend(token)
        statement.extend(line[position:])
        if len(statement) > MAX_STATEMENT:
            raise BackupError('Eine Anweisung im SQL-Export überschreitet 8 MiB.')
    if quote is not None or comment or statement.strip():
        raise BackupError('Der SQL-Export endet mit einer unvollständigen Anweisung.')


def https_target(value):
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.port is not None or parts.path not in ('', '/') or parts.query or parts.fragment):
            raise ValueError()
        host = parts.hostname.encode('idna').decode('ascii')
        if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host, re.I | re.ASCII):
            raise ValueError()
        return f'https://{host.lower()}'
    except (AttributeError, UnicodeError, ValueError) as error:
        raise BackupError('Eine HTTPS-Zieldomain ohne Unterordner angeben.') from error


def prepare_wordpress(restored, workspace, target):
    from wordpress_preview import configure_site, configure_urls, installed_database, local_database, wordpress_prefix

    site = restored / 'site'
    if not all((site / name).is_file() for name in ('wp-load.php', 'wp-settings.php', 'wp-admin/admin.php')):
        raise BackupError('Der Sicherungsstand enthält keine vollständige WordPress-Installation.')
    homebrew = Path('/opt/homebrew')
    php = executable('php', directories=(homebrew / 'bin', *sorted(homebrew.glob('opt/php@*/bin'), reverse=True)))
    database = installed_database(php, 'wordpress')
    dump = database / 'mariadb-dump'
    if not os.access(dump, os.X_OK):
        raise BackupError('Für den WordPress-Umzug wird zusätzlich mariadb-dump auf dem Mac benötigt.')
    working = workspace / 'wordpress'
    working.mkdir(mode=0o700)
    shutil.copytree(site, working / 'site', symlinks=True)
    (working / 'import.sql').hardlink_to(restored / 'database.sql')
    password = secrets.token_hex(24)
    migrated = workspace / 'wordpress.sql'
    with tempfile.TemporaryDirectory(prefix='dirschl-move-', dir='/private/tmp') as directory:
        runtime = Path(directory)
        socket = runtime / 'db.sock'
        env = {'HOME': directory, 'TMPDIR': directory, 'PATH': '/usr/bin:/bin',
               'WP_CLI_CONFIG_PATH': '/dev/null', 'WP_CLI_GLOBAL_CONFIG_PATH': '/dev/null',
               'DIRSCHL_PREVIEW_URL': target, 'DIRSCHL_PREVIEW_SOCKET': str(socket),
               'DIRSCHL_PREVIEW_PASSWORD': password}
        with local_database(working, runtime, database, 'wordpress', {'password': password}, True) as (_, query):
            prefix = wordpress_prefix(query('SHOW TABLES;', database=True).decode('utf-8'))
            configure_site(working, prefix)
            progress('WordPress-Adressen in der Umzugskopie anpassen')
            sources = configure_urls(query, working, php, runtime, env, prefix, target)
            with migrated.open('xb') as output:
                run([str(dump), '--no-defaults', '--protocol=SOCKET', f'--socket={socket}',
                     '--default-character-set=utf8mb4', '--quick', '--skip-lock-tables', '--no-tablespaces',
                     '--hex-blob', '--user=wordpress', 'wordpress'],
                    output=output, env={**env, 'MYSQL_PWD': password}, timeout=3600)
    return migrated, prefix, sorted(sources)


def archive_entries(site, *, wordpress=False):
    yield site, 'site/'
    for root, dirs, files in os.walk(site, followlinks=False):
        if Path(root) == site and '.well-known' in dirs:
            dirs.remove('.well-known')
        for name in sorted(dirs + files):
            path = Path(root) / name
            relative = relative_path(path.relative_to(site).as_posix())
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise BackupError(f'Der Wiederherstellungsstand enthält einen nicht unterstützten Dateityp: {relative}.')
            if relative == 'dirschl-migration.php':
                raise BackupError('Der Wiederherstellungsstand enthält bereits eine DIRSCHL-Migrationsdatei.')
            if re.fullmatch(r'dirschl-backup-[a-f0-9]{32}\.php', name) or (wordpress and relative == 'wp-config.php'):
                continue
            yield path, 'site/' + relative


def migration_options(payload):
    options = payload.get('migration') or {}
    target = https_target(options.get('url', ''))
    kind = options.get('kind')
    if kind not in ('wordpress', 'matomo', 'storage', 'application', 'applicationWithDatabase', 'database'):
        raise BackupError('Der Anwendungstyp für den Wiederherstellungsstand ist ungültig.')
    return target, kind, options.get('moveWordPress') is True


def managed_package(payload, target, kind, move_wordpress):
    root = work_directory().parent / 'Wiederherstellungspakete'
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise BackupError('Der lokale Ordner für Wiederherstellungspakete ist nicht privat.')
    identity = [payload['profile']['id'], str(Path(payload['destination']).resolve()), payload['snapshot'],
                target, kind, move_wordpress]
    return root / hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def refresh_installer(folder):
    installer = folder / 'dirschl-migration.php'
    source = installer.read_text(encoding='utf-8')
    manifest = re.search(r"^const MANIFEST = '([A-Za-z0-9+/=]+)';$", source, re.MULTILINE)
    if not manifest:
        raise BackupError('Die lokale Installer-Datei gehört nicht zum vorbereiteten Wiederherstellungspaket.')
    template = (HERE / 'migration-installer.php').read_text(encoding='utf-8')
    updated = template.replace('__DIRSCHL_MIGRATION_MANIFEST__', manifest[1])
    if updated != source:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as pending:
            path = Path(pending.name)
            try:
                pending.write(updated)
                pending.close()
                path.replace(installer)
            finally:
                path.unlink(missing_ok=True)


def export_migration(payload):
    target, kind, move_wordpress = migration_options(payload)
    if destination := payload.get('restoreDestination'):
        folder = build_package(payload, Path(destination).resolve(strict=True), target, kind, move_wordpress)
    else:
        folder = managed_package(payload, target, kind, move_wordpress)
        with folder.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if folder.exists():
                package_metadata(folder, target)
                refresh_installer(folder)
            else:
                prepared = build_package(payload, folder.parent, target, kind, move_wordpress)
                try:
                    prepared.rename(folder)
                except BaseException:
                    shutil.rmtree(prepared)
                    raise
    return {'folder': str(folder), 'message': 'Wiederherstellungspaket und einmaligen Installer exportiert.'}


def build_package(payload, destination, target, kind, move_wordpress):
    require_outside_backups(destination, active_backup_paths(payload), include_ancestors=False)
    template = (HERE / 'migration-installer.php').read_text(encoding='utf-8')
    folder = Path(tempfile.mkdtemp(prefix='DIRSCHL-Migration-', dir=destination))
    try:
        with tempfile.TemporaryDirectory(prefix='dirschl-migration-', dir='/private/tmp') as directory:
            workspace = Path(directory)
            restored = Path(restore_or_list({**payload, 'action': 'restore', 'restoreDestination': directory})['folder'])
            site = restored / 'site'
            sql = restored / 'database.sql'
            has_files = site.is_dir()
            has_database = sql.is_file() and sql.stat().st_size > 0
            if not (has_files or has_database):
                raise BackupError('Der gewählte Sicherungsstand enthält keine wiederherstellbaren Dateien oder SQL-Daten.')
            if (restored / 'file-names.json').exists():
                raise BackupError('Dieser Stand enthält abweichend gespeicherte Unicode-Dateinamen. Die Übertragung ist dafür noch nicht freigegeben.')
            wordpress = kind == 'wordpress'
            prefix = None
            sources = []
            if move_wordpress:
                if not wordpress or not (has_files and has_database):
                    raise BackupError('Ein WordPress-Umzug erfordert einen Stand mit Dateien und Datenbank.')
                sql, prefix, sources = prepare_wordpress(restored, workspace, target)
            archive = folder / 'Wiederherstellung.zip'
            progress('Wiederherstellungspaket schreiben')
            with ZipFile(archive, 'x', compression=ZIP_DEFLATED, compresslevel=3) as package:
                if has_files:
                    for path, name in archive_entries(site, wordpress=wordpress):
                        package.write(path, name)
                if has_database:
                    with sql.open('rb') as dump, package.open('database.bin', 'w', force_zip64=True) as statements:
                        count = 0
                        for statement in dump_statements(dump):
                            statements.write(struct.pack('>I', len(statement)))
                            statements.write(statement)
                            count += 1
                        if count == 0:
                            raise BackupError('Der SQL-Export enthält keine Anweisungen.')
            with archive.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            key = secrets.token_hex(32)
            host = urlsplit(target).hostname
            manifest = {
                'id': secrets.token_hex(16), 'target': host, 'kind': kind,
                'files': has_files, 'database': has_database, 'wordpressPrefix': prefix,
                'configureWordPress': wordpress and has_files and has_database,
                'publishFiles': has_files and (wordpress and has_database or not has_database and
                                               kind in ('application', 'storage')),
                'size': archive.stat().st_size, 'sha256': digest,
                'keyHash': hashlib.sha256(key.encode()).hexdigest(),
            }
            installer = folder / 'dirschl-migration.php'
            encoded = base64.b64encode(json.dumps(manifest).encode()).decode()
            installer.write_text(template.replace('__DIRSCHL_MIGRATION_MANIFEST__', encoded), encoding='utf-8')
            (folder / 'Paket.json').write_text(json.dumps({
                'url': target, 'key': key, 'size': manifest['size'], 'sha256': digest,
            }), encoding='utf-8')
            instructions = (
                f'Ziel: {target}/dirschl-migration.php\n'
                f'Einmalschlüssel: {key}\n\n'
                '1. Nur dirschl-migration.php per SFTP oder Dateimanager in den leeren Webordner dieses Ziels laden.\n'
                '2. Das Paket in DIRSCHL Backup übertragen. Alternativ lässt sich das ZIP im Installer hochladen.\n'
                '3. Bei einem Stand mit Datenbank die Zugangsdaten einer leeren, separaten MySQL- oder MariaDB-Datenbank am Ziel angeben.\n'
                '4. Vorbereiten und den geprüften Plan im Browser zur Wiederherstellung freigeben.\n\n'
                'Archiv und dieser Text enthalten vertrauliche Daten. Beide lokal aufbewahren. '
                'Bei allgemeinen Anwendungen die mitgesicherten Konfigurationsdateien und Zugänge vor Inbetriebnahme prüfen.\n'
            )
            if move_wordpress:
                instructions += '\nAngepasste Quelladressen: ' + ', '.join(sources) + '\n'
            (folder / 'Installation.txt').write_text(instructions, encoding='utf-8')
    except BaseException:
        shutil.rmtree(folder)
        raise
    return folder


def package_metadata(folder, target):
    try:
        archive = folder / 'Wiederherstellung.zip'
        if (folder.is_symlink() or archive.is_symlink() or folder.stat().st_mode & 0o077
                or not (folder / 'dirschl-migration.php').is_file()):
            raise ValueError()
        metadata = json.loads((folder / 'Paket.json').read_text(encoding='utf-8'))
        if (metadata['url'] != target or metadata['size'] != archive.stat().st_size
                or not re.fullmatch(r'[a-f0-9]{64}', metadata['key'])
                or not re.fullmatch(r'[a-f0-9]{64}', metadata['sha256'])):
            raise ValueError()
        return metadata
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise BackupError('Das lokale Wiederherstellungspaket fehlt oder ist unvollständig.') from error


def migration_request(connection, metadata, command, *, data=b'', offset=None):
    endpoint = '/dirschl-migration.php?command=' + command
    if offset is not None:
        endpoint += f'&offset={offset}'
    connection.request('POST', endpoint, body=data, headers={'X-Dirschl-Migration-Key': metadata['key']})
    with connection.getresponse() as response:
        if response.status == 404:
            installer = metadata['url'] + '/dirschl-migration.php'
            raise BackupError(f'Der Installer fehlt unter {installer}. Lade die PHP-Datei aus dieser Tour in den Web-Stammordner und klicke erneut auf „Paket übertragen“.')
        if 300 <= response.status < 400:
            raise BackupError('Die Installer-Adresse wird umgeleitet. Gib in der Tour die endgültige HTTPS-Zieldomain an.')
        if response.status == 401:
            raise BackupError('Der Installer am Ziel gehört zu einem anderen Paket. Bitte die PHP-Datei aus dieser Tour hochladen.')
        body = response.read(8193)
        try:
            reply = json.loads(body)
        except ValueError:
            reply = {}
        if response.status != 200 or not isinstance(reply, dict):
            message = reply.get('error') if isinstance(reply, dict) else None
            raise BackupError(message if isinstance(message, str) and message else
                              f'Der Installer antwortet mit HTTP {response.status}.')
        return reply


def upload_migration(payload):
    target, kind, move_wordpress = migration_options(payload)
    folder = managed_package(payload, target, kind, move_wordpress)
    metadata = package_metadata(folder, target)
    size = metadata['size']
    meter = ProgressMeter('Wiederherstellungspaket übertragen', size)
    try:
        with contextlib.closing(http.client.HTTPSConnection(urlsplit(target).hostname, timeout=60)) as connection, \
                (folder / 'Wiederherstellung.zip').open('rb') as archive:
            state = migration_request(connection, metadata, 'status')
            offset, chunk = state.get('offset'), state.get('chunk')
            if (state.get('size') != size or type(offset) is not int or not 0 <= offset <= size
                    or type(chunk) is not int or not 0 < chunk <= 4 * 1024 * 1024):
                raise BackupError('Der Installer hat das Paket für dieses Ziel nicht erkannt.')
            archive.seek(offset)
            meter.update(offset, force=True)
            while offset < size:
                block = archive.read(min(chunk, size - offset))
                if not block:
                    raise BackupError('Das lokale Wiederherstellungspaket wurde während des Uploads verändert.')
                result = migration_request(connection, metadata, 'upload', data=block, offset=offset)
                offset += len(block)
                if result.get('offset') != offset:
                    raise BackupError('Der Installer hat einen Upload-Abschnitt nicht bestätigt.')
                meter.update(offset)
            progress('Übertragenes Wiederherstellungspaket prüfen')
            result = migration_request(connection, metadata, 'verifyPackage')
            if result.get('sha256') != metadata['sha256']:
                raise BackupError('Der Installer hat die Prüfsumme des Pakets nicht bestätigt.')
    except ssl.SSLCertVerificationError as error:
        raise BackupError('Das HTTPS-Zertifikat der Zieldomain konnte nicht geprüft werden.') from error
    except (OSError, http.client.HTTPException) as error:
        raise BackupError('Die Verbindung zur Zieldomain wurde unterbrochen. Der Upload lässt sich fortsetzen.') from error
    return {'message': 'Wiederherstellungspaket vollständig übertragen und geprüft.'}
