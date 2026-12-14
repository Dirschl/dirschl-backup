#!/usr/bin/env python3
"""Local backup operations. Configuration and secrets arrive as JSON on stdin."""
import base64
import codecs
import contextlib
import errno
import fcntl
import fnmatch
import ftplib
import gzip
import hashlib
import hmac
import http.client
import io
import json
import math
import os
import plistlib
import re
import selectors
import secrets
import shlex
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
CLOUD_TRANSPORTS = ('webdav', 's3')
SERVER_TRASH_NAME = '.dirschl-backup-trash'
UNICODE_BACKUP_PREFIX = 'DIRSCHL-Unicode-'
UNICODE_PATHS_FILE = 'file-names.json'
LEGACY_TRASH_CONFIGURATION_ERROR = ('Diese Auswahl enthält eine Serverkonfiguration oder einen symbolischen Link. '
                                    'Dafür einen privaten Papierkorbpfad außerhalb der Website einrichten.')
FIXED_EXCLUDES = [
    '/wp-content/cache/', '/wp-content/et-cache/', '/wp-content/uploads-webpc/',
    '/wp-content/upgrade/', '/wp-content/upgrade-temp-backup/', '/wp-content/debug.log',
    '/wp-content/duplicator-backups/', '/wp-content/dirschl-deploy-backups/', '/wp-content/aiowps_backups/',
    '/wp-content/uploads/dirschl-maintenance-backups/', '/.codex-staging/',
]


class BackupError(Exception):
    pass


class DirectUploadLimit(BackupError):
    pass


class BackupCaseCollision(BackupError):
    pass


class RestoreNameCollision(BackupError):
    def __init__(self):
        super().__init__('Das Wiederherstellungsziel kann gleich geschriebene Dateinamen mit unterschiedlicher Großschreibung oder Unicode-Form nicht getrennt speichern.')


class DirectSourceConflict(BackupError):
    pass


class BackupPaused(Exception):
    pass


class FileBatchInterrupted(BackupError):
    def __init__(self, index, message):
        super().__init__(message)
        self.index = index


def pause_job(signum, frame):
    raise BackupPaused()


def stop_process(process):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def progress(phase, done=None, total=None, speed=None, *, file_listing=None, unit=None):
    status = {'phase': phase, 'done': done, 'total': total, 'speed': speed}
    if file_listing is not None:
        status['fileListing'] = file_listing
    if unit is not None:
        status['unit'] = unit
    print(json.dumps({'progress': status}, ensure_ascii=False), flush=True)


class ProgressMeter:
    def __init__(self, phase, total=None):
        self.phase, self.total = phase, total
        self.start = time.monotonic()
        self.last = self.start
        progress(phase, 0, total)

    def update(self, done, *, total=None, speed=None, force=False):
        now = time.monotonic()
        if force or now - self.last >= 0.3:
            elapsed = now - self.start
            progress(self.phase, done, self.total if total is None else total, speed if speed is not None else (done / elapsed if elapsed > 0 else None))
            self.last = now


def server_upload_changed(*directories):
    if directories:
        print(json.dumps({'serverUploadDirectories':sorted(set(directories))},ensure_ascii=False),flush=True)


class RsyncProgress:
    def __init__(self, meter):
        self.meter = meter
        self.completed = 0
        self.transferred = 0

    def observe(self, line):
        match = re.match(r'^\s*([0-9,]+)\s+\d+%\s+', line)
        if not match:
            return
        size = int(match.group(1).replace(',', ''))
        self.transferred = max(self.transferred, self.completed + size)
        if self.meter.total is not None and self.transferred > self.meter.total:
            self.meter.total = None
        self.meter.update(self.transferred)
        if re.search(r'\(xfer#\d+', line):
            self.completed += size


@contextlib.contextmanager
def watch_size(path, phase):
    meter = ProgressMeter(phase)
    finished = threading.Event()

    def watch():
        while not finished.wait(0.5):
            if path.exists():
                meter.update(path.stat().st_size)

    observer = threading.Thread(target=watch, daemon=True)
    observer.start()
    try:
        yield
    finally:
        finished.set()
        observer.join()
    if path.exists():
        meter.update(path.stat().st_size, force=True)


class ProtectedFTP(ftplib.FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):
        connection, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            try:
                connection = self.context.wrap_socket(connection, server_hostname=self.host, session=self.sock.session)
            except BaseException:
                connection.close()
                raise
        return connection, size

    def connect_implicit(self, host, port):
        self.host = host
        self.port = port
        raw = socket.create_connection((host, port), self.timeout)
        try:
            self.sock = self.context.wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise
        self.af = self.sock.family
        self.file = self.sock.makefile('r', encoding=self.encoding)
        self.welcome = self.getresp()


def run(args, *, payload=None, source=None, output=subprocess.PIPE, cwd=None, env=None, timeout=None,
        observe=None, capture_observed_output=True, accepted_exit_codes=(0,)):
    if observe is None:
        stdin = source if source is not None else subprocess.PIPE if payload is not None else subprocess.DEVNULL
        with subprocess.Popen(args, stdin=stdin,
                              stdout=output, stderr=subprocess.PIPE, cwd=cwd, env=env, start_new_session=True) as process:
            try:
                stdout, stderr = process.communicate(payload, timeout=timeout)
            except BaseException:
                stop_process(process)
                raise
            result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    else:
        deadline = None if timeout is None else time.monotonic() + timeout
        with tempfile.TemporaryFile() as errors, subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, cwd=cwd, env=env, start_new_session=True) as process:
            chunks, pending = [], b''
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = None if deadline is None else deadline - time.monotonic()
                        if (remaining is not None and remaining <= 0) or not selector.select(remaining):
                            raise subprocess.TimeoutExpired(Path(args[0]).name, timeout)
                        chunk = os.read(process.stdout.fileno(), 64 * 1024)
                        if not chunk:
                            break
                        if capture_observed_output:
                            chunks.append(chunk)
                        *records, pending = re.split(rb'[\r\n]', pending + chunk)
                        for record in records:
                            if record:
                                observe(record.decode('utf-8', 'replace'))
                if pending:
                    observe(pending.decode('utf-8', 'replace'))
                process.wait(timeout=None if deadline is None else max(0.1, deadline - time.monotonic()))
            except BaseException:
                stop_process(process)
                raise
            errors.seek(0)
            result = subprocess.CompletedProcess(args, process.returncode, b''.join(chunks), errors.read())
    if result.returncode not in accepted_exit_codes:
        command = Path(args[0]).name
        if command == 'rsync' and result.returncode == 30:
            raise BackupError('rsync hat zehn Minuten lang keine Daten übertragen. Der Zwischenstand kann fortgesetzt werden.')
        error = result.stderr.decode('utf-8', 'replace').strip()
        # Restic can append a machine-readable stack trace. Display its regular error line.
        error = '\n'.join(line for line in error.splitlines() if not line.startswith('{"message_type":'))
        raise BackupError(error[-1000:] or f'{command} meldet Fehler {result.returncode}.')
    return result.stdout or b''


def executable(name, *, directories=('/usr/bin', '/usr/local/bin', '/opt/homebrew/bin')):
    for directory in directories:
        path = Path(directory) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise BackupError(f'{name} ist auf diesem Rechner nicht verfügbar.')


def filters(profile):
    patterns = [SERVER_TRASH_NAME + '/']
    if profile.get('excludedFolders') is None and 'includePlugins' in profile:
        # Version 0.1.1 profiles had implicit rules. Keep their saved scope during migration.
        patterns.extend(FIXED_EXCLUDES)
        if not profile['includePlugins']:
            patterns.append('/wp-content/plugins/')
        if profile.get('excludeDownloads'):
            patterns.extend(['/download/', '/downloads/', '/wp-content/uploads/dirschl-downloads/'])
        if profile.get('excludeWAV'):
            patterns.append('/wp-content/uploads/dirschl-music/**/*.wav')
        if profile.get('excludeAlbumZIPs'):
            patterns.extend(['*-album-wav.zip', '*-album-mp3.zip'])
    patterns.extend(line.strip() for line in profile.get('excludes','').splitlines() if line.strip())
    return list(dict.fromkeys(patterns))


def relative_path(value):
    if not isinstance(value, str) or any(c in value for c in ('\x00','\n','\r','\\')) or any(
        part in ('','.','..') for part in value.split('/')
    ):
        raise BackupError('Ungültiger relativer Ordnerpfad.')
    return value


def folder_exclusions(profile):
    return {SERVER_TRASH_NAME} | {relative_path(folder) for folder in profile.get('excludedFolders') or []}


def file_exclusions(profile):
    return {relative_path(path) for path in profile.get('excludedFiles') or []}


def endpoint(profile):
    host, user = profile['host'].strip(), profile['user'].strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host):
        raise BackupError('Bitte einen gültigen Servernamen oder SSH-Alias angeben.')
    if user and not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', user):
        raise BackupError('Der SSH-Benutzername enthält ungültige Zeichen.')
    port = profile.get('port')
    if port is not None and not 1 <= port <= 65535:
        raise BackupError('Der Serverport muss zwischen 1 und 65535 liegen.')
    return host, user, port


def site_root(profile, *, ssh=False):
    root = profile['root'].strip()
    if not root.startswith('/') or '..' in PurePosixPath(root).parts or '\x00' in root or '\r' in root or '\n' in root:
        raise BackupError('Bitte den absoluten Pfad der Website angeben.')
    if ssh and (root == '/' or not re.fullmatch(r'/[A-Za-z0-9_/.-]+', root)):
        raise BackupError('Für SSH einen konkreten Website-Pfad ohne Leerzeichen angeben.')
    return root.rstrip('/') or '/'


def ssh_settings(profile, *, password_auth=False):
    host, user, port = endpoint(profile)
    alias = (profile.get('sshAlias') or '').strip()
    options = ['/usr/bin/ssh', '-o', 'ConnectTimeout=12', '-o', 'StrictHostKeyChecking=accept-new']
    if password_auth:
        options.extend(['-o', 'BatchMode=no', '-o', 'PreferredAuthentications=password',
                        '-o', 'PasswordAuthentication=yes', '-o', 'NumberOfPasswordPrompts=1'])
    else:
        options.extend(['-o', 'BatchMode=yes'])
    if sys.platform == 'darwin':
        options.extend(['-o', 'UseKeychain=yes'])
    if alias:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', alias):
            raise BackupError('Der SSH-Alias enthält ungültige Zeichen.')
        options.extend(['-o', f'HostName={host}'])
    if port:
        options.extend(['-p', str(port)])
    target = alias or host
    return options, f'{user}@{target}' if user else target


def rsync_website(profile, target, patterns, dry_run):
    args = ['/usr/bin/rsync', '-a', '--no-owner', '--no-group', '--delete', '--delete-excluded', '--stats', '--timeout=600']
    if dry_run:
        args.append('--dry-run')
    for pattern in patterns:
        args.extend(['--exclude', pattern])
    for folder in sorted(folder_exclusions(profile)):
        escaped = ''.join('\\' + char if char in '*?[]' else char for char in folder)
        args.extend(['--exclude', '/' + escaped + '/'])
    for path in sorted(file_exclusions(profile)):
        escaped = ''.join('\\' + char if char in '*?[]' else char for char in path)
        args.extend(['--exclude', '/' + escaped])
    if profile['transport'] == 'local':
        root = Path(site_root(profile)).resolve(strict=True)
        if not root.is_dir() or root in target.resolve().parents:
            raise BackupError('Der Testordner muss vom Arbeitsordner der Sicherung getrennt sein.')
        origin = str(root)
    else:
        options, destination = ssh_settings(profile)
        args.extend(['-e', shlex.join(options), '--exclude=.dirschl-transfer-*'])
        origin = destination + ':' + site_root(profile, ssh=True)
    endpoints = ['--', origin.rstrip('/')+'/', str(target)+'/']
    environment = {**os.environ, 'LC_ALL':'C'}
    observe = None
    if not dry_run:
        progress('Dateiänderungen ermitteln')
        plan = run(args + ['--dry-run', '--out-format=DIRSCHL:%i:%l'] + endpoints,
                   env=environment, timeout=600).decode('utf-8','replace')
        match = re.search(r'Total transferred file size:\s*([0-9,]+)', plan, re.I)
        expected = int(match.group(1).replace(',', '')) if match else 0
        if not expected:
            expected = sum(int(size) for size in re.findall(r'^DIRSCHL:[<>]f\S*:(\d+)$', plan, re.M))
        meter = ProgressMeter('Dateien übertragen', expected or None)
        transfer = RsyncProgress(meter)
        observe = transfer.observe
        args.extend(['--progress', '--out-format=DIRSCHL:%l'])
    output = run(args + endpoints, env=environment, timeout=600 if dry_run else None, observe=observe).decode('utf-8','replace')
    if not dry_run:
        transferred = transfer.transferred
        match = re.search(r'Total transferred file size:\s*([0-9,]+)', output, re.I)
        if match or transferred:
            actual = max(transferred, int(match.group(1).replace(',', '')) if match else 0)
            meter.update(actual, total=actual, force=True)
    match = re.search(r'(?:Total file size:\s*|total size is\s*)([0-9,]+)', output, re.I)
    if not match:
        raise BackupError('Die Dateiliste des Servers konnte nicht geprüft werden.')
    return int(match.group(1).replace(',', ''))


def excluded(path, directory, patterns):
    for pattern in patterns:
        if pattern.endswith('/') and not directory:
            continue
        candidate = path if pattern.startswith('/') or '/' in pattern.rstrip('/') else path.rsplit('/',1)[-1]
        if fnmatch.fnmatchcase(candidate, pattern.strip('/')):
            return True
    return False


def open_ftps(profile, secret, *, timeout=25):
    host = profile['host'].strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host):
        raise BackupError('Bitte den FTPS-Server im Profil eintragen.')
    if not (profile.get('user') or '').strip():
        raise BackupError('Bitte den FTPS-Benutzernamen im Profil eintragen.')
    if not secret:
        raise BackupError('Bitte das FTPS-Kennwort im Profil für den macOS-Schlüsselbund speichern.')
    implicit = profile.get('implicitTLS', False)
    port = profile.get('port') or (990 if implicit else 21)
    if not 1 <= port <= 65535:
        raise BackupError('Ungültiger FTPS-Port.')
    ftp = ProtectedFTP(context=ssl.create_default_context(), timeout=timeout, encoding='utf-8')
    try:
        if implicit:
            ftp.connect_implicit(host, port)
        else:
            ftp.connect(host, port)
        ftp.login(profile['user'], secret)
        ftp.prot_p()
        return ftp
    except BaseException:
        ftp.close()
        raise


def directory_listing(payload):
    profile = payload['profile']
    subfolder = payload.get('directory', '')
    if subfolder:
        manager_path(subfolder)
    transport = profile['transport']
    if transport in CLOUD_TRANSPORTS:
        with contextlib.closing(open_cloud_tree(payload)) as tree:
            names = [entry['name'] for entry in tree.listing(subfolder) if entry['directory']]
    elif uses_direct_connector(profile):
        names = direct_folder_names(profile, direct_key(payload), subfolder)
    else:
        root = site_root(profile, ssh=transport == 'ssh')
        directory = root.rstrip('/') + '/' + subfolder if subfolder else root
        names = filesystem_folder_names(payload, transport, directory)
    out = []
    for name in sorted(set(names), key=str.casefold):
        if name == SERVER_TRASH_NAME:
            continue
        if '/' in name:
            raise BackupError('Der Server liefert einen ungültigen Ordnernamen.')
        path = relative_path(f'{subfolder}/{name}' if subfolder else name)
        out.append({'name':name, 'path':path})
    return {'folders':out}


def direct_folder_names(profile, key, path, *, connection=None):
    with direct_response(profile, key, {'action':'folders', 'path':path}, connection=connection) as response:
        listing = response.read(2 * 1024 * 1024 + 1)
    if len(listing) > 2 * 1024 * 1024:
        raise BackupError('Die Ordnerliste des Connectors ist zu groß.')
    names = json.loads(listing)
    if not isinstance(names,list) or any(not isinstance(name,str) for name in names):
        raise BackupError('Der Connector hat keine gültige Ordnerliste geliefert.')
    return names


def filesystem_folder_names(payload, transport, directory):
    profile = payload['profile']
    if transport == 'ssh':
        ssh, destination = ssh_settings(profile)
        command = 'find ' + shlex.quote(directory) + ' -mindepth 1 -maxdepth 1 -type d -print0'
        return [entry.rsplit('/',1)[-1] for entry in run(ssh+[destination,command],timeout=30).decode('utf-8').split('\x00') if entry]
    if transport == 'sftp':
        root = site_root(profile)
        relative = directory[len(root.rstrip('/')):].lstrip('/')
        with sftp_tree(profile, payload.get('sftpPassword') or '') as tree:
            return [entry['name'] for entry in tree.listing(relative) if entry['directory']]
    if transport == 'ftps':
        with contextlib.closing(open_ftps(profile, payload.get('ftpPassword',''))) as ftp:
            return [name for name, facts in ftp.mlsd(directory, facts=['type']) if facts.get('type','').lower() == 'dir']
    if transport == 'local':
        with os.scandir(directory) as entries:
            return [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
    raise BackupError('Unbekannter Dateizugang.')


def probe_ftps(profile, secret):
    root = site_root(profile)
    progress('FTPS-Anmeldung prüfen')
    try:
        ftp = open_ftps(profile, secret, timeout=10)
    except TimeoutError as error:
        raise BackupError('Der FTPS-Server antwortet bei der Anmeldung nicht.') from error
    except ftplib.error_perm as error:
        raise BackupError(f'FTPS-Anmeldung abgelehnt ({str(error)[:3]}). Zugangsdaten prüfen.') from error

    try:
        progress('FTPS-Website-Ordner prüfen')
        next(ftp.mlsd(root, facts=['type']), None)
    except TimeoutError as error:
        raise BackupError('FTPS-Anmeldung erfolgreich. Der Datenkanal für die Ordnerliste antwortet nicht.') from error
    except ftplib.error_perm as error:
        raise BackupError(f'FTPS-Anmeldung erfolgreich. Der Website-Ordner kann nicht gelesen werden ({str(error)[:3]}). Pfad und MLSD-Unterstützung prüfen.') from error
    finally:
        ftp.close()
    return {'message':'FTPS-Dateizugang geprüft. Der Dateiumfang wird beim Sichern ermittelt.'}


def backup_name_key(folder):
    with tempfile.TemporaryDirectory(prefix='.dirschl-namen-', dir=folder) as scratch:
        probe = Path(scratch)
        (probe / 'test-a').touch()
        (probe / 'é').touch()
        folds_case = (probe / 'test-A').exists()
        folds_unicode = (probe / 'e\u0301').exists()

    def key(path):
        if folds_unicode:
            path = unicodedata.normalize('NFC', path)
        return path.casefold() if folds_case else path

    return key


def unicode_backup_name(path):
    original = path.rsplit('/',1)[-1]
    digest = hashlib.sha256(path.encode('utf-8')).hexdigest()[:24]
    stem, suffix = os.path.splitext(original)
    short_stem = stem.encode('utf-8')[:172].decode('utf-8','ignore')
    short_suffix = suffix.encode('utf-8')[:24].decode('utf-8','ignore')
    return f'{UNICODE_BACKUP_PREFIX}{digest}-{short_stem}{short_suffix}'


def ftps_modified(facts):
    stamp = facts.get('modify', '')[:14]
    return datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc).timestamp() if re.fullmatch(r'\d{14}', stamp) else None


def store_ftps_file(ftp, remote, path, size, modified, scratch_folder, report, *, confirm=None):
    scratch = tempfile.NamedTemporaryFile(prefix='.transfer-', dir=scratch_folder, delete=False)
    try:
        with scratch as stream:
            def receive(block):
                report(stream.write(block))
            ftp.retrbinary('RETR ' + remote, receive)
            if stream.tell() != size or (confirm is not None and not confirm()):
                return False
        if modified is not None:
            os.utime(scratch.name, (modified, modified))
        os.replace(scratch.name, path)
        return True
    finally:
        Path(scratch.name).unlink(missing_ok=True)


def repair_ftps_file(ftp, item, scratch_folder):
    remote, path, _, _ = item
    folder, name = remote.rsplit('/', 1)
    ftp.sendcmd('OPTS MLST type;size;modify;')

    def current():
        for entry, facts in ftp.mlsd(folder or '/'):
            if entry != name:
                continue
            modified = ftps_modified(facts)
            if facts.get('type', '').lower() != 'file' or 'size' not in facts or modified is None:
                raise BackupError(f'„{path.name}“ ist auf dem FTPS-Server keine eindeutig lesbare Datei mehr.')
            return int(facts['size']), modified
        return None

    for _ in range(3):
        metadata = current()
        if metadata is None:
            return None
        size, modified = metadata
        try:
            if store_ftps_file(ftp, remote, path, size, modified, scratch_folder, lambda _: None,
                               confirm=lambda: current() == metadata):
                return size
        except ftplib.error_perm:
            if current() == metadata:
                raise
    raise BackupError(f'„{path.name}“ verändert sich weiterhin und konnte nicht zuverlässig gesichert werden.')


def ftps_website(profile, secret, target, patterns, *, wordpress_password='', connector_key='', sftp=None, dry_run=False,
                 connector_metadata=None):
    root = '' if connector_key or sftp else site_root(profile)
    ignored_folders = folder_exclusions(profile)
    ignored_files = file_exclusions(profile)
    total = 0
    seen = {}
    original_paths = set()
    translated_paths = {}
    existing_names = {}
    name_key = backup_name_key(target.parent)
    downloads = []
    folders_scanned = 0
    files_found = 0
    last_report = None

    def report_listing(relative, *, force=False):
        nonlocal last_report
        now = time.monotonic()
        if force or last_report is None or now - last_report >= 0.4:
            progress('Dateiliste abrufen', file_listing={
                'foldersScanned': folders_scanned,
                'filesFound': files_found,
                'directory': '/' + relative if relative is not None else None,
            })
            last_report = now

    def select_entry(path, kind, size=None, modified=None):
        nonlocal total, files_found
        is_directory = kind == 'dir'
        if path in (ignored_folders if is_directory else ignored_files) or excluded(path, directory=is_directory, patterns=patterns):
            return False
        if path in original_paths:
            raise BackupError(f'Die Dateiliste meldet „{path}“ mehrfach.')
        original_paths.add(path)
        parent, _, name = path.rpartition('/')
        stored_parent = translated_paths.get(parent,parent)
        stored = joined_path(stored_parent,name)
        previous = seen.get(name_key(stored))
        if previous is not None:
            first = previous.rsplit('/',1)[-1]
            if unicodedata.normalize('NFC',first) != unicodedata.normalize('NFC',name):
                raise BackupCaseCollision(f'Das Sicherungsziel kann „{previous}“ und „{path}“ nicht getrennt speichern.')
        if previous is not None or name.casefold().startswith(UNICODE_BACKUP_PREFIX.casefold()):
            stored = joined_path(stored_parent,unicode_backup_name(path))
        key = name_key(stored)
        if key in seen:
            raise BackupError(f'Für „{path}“ konnte kein eindeutiger Sicherungsname vergeben werden.')
        seen[key] = path
        if stored != path:
            translated_paths[path] = stored
        if dry_run:
            if not is_directory:
                total += size
                files_found += 1
            return True
        target_path = target / stored
        if not target_path.name.isascii() and target_path.exists():
            # APFS can open an older file through a canonically equivalent name. Its contents
            # belong to the older source spelling, even if size and timestamp happen to match.
            names = existing_names.get(target_path.parent)
            if names is None:
                names = existing_names[target_path.parent] = set(os.listdir(target_path.parent))
            if target_path.name not in names:
                if target_path.is_dir() and not target_path.is_symlink():
                    shutil.rmtree(target_path)
                else:
                    target_path.unlink()
        if is_directory:
            if target_path.is_symlink():
                raise BackupError('Ein Zielordner der Sicherung ist ein symbolischer Link.')
            if target_path.is_file():
                target_path.unlink()
            target_path.mkdir(exist_ok=True)
            return True
        if kind != 'file' or size is None or size < 0:
            raise BackupError('Die Dateiliste enthält einen Dateityp oder eine Größe, die nicht eindeutig übernommen werden kann.')
        if target_path.is_dir() and not target_path.is_symlink():
            shutil.rmtree(target_path)
        total += size
        files_found += 1
        if modified is not None and target_path.is_file() and not target_path.is_symlink():
            current = target_path.stat()
            if current.st_size == size and current.st_mtime == modified:
                return True
        downloads.append((root.rstrip('/') + '/' + path, target_path, size, modified))
        return True

    ftp = None if connector_key or sftp else open_ftps(profile, secret)
    try:
        inventory = None
        root_proof = None
        capabilities = {}
        if connector_key:
            progress('Dateiliste über den direkten Connector abrufen')
            inventory = direct_inventory(profile,connector_key,ignored_folders,metadata=connector_metadata)
        elif wordpress_password and profile.get('databaseMode') == 'wordpressHTTPS':
            try:
                progress('Dateiliste über HTTPS abrufen')
                root_proof = wordpress_root_proof(profile, ftp)
                inventory = wordpress_inventory(profile, wordpress_password, ftp, ignored_folders, root_proof=root_proof,
                                                capabilities=capabilities)
            except (BackupError, OSError, ValueError, EOFError, zlib.error, http.client.HTTPException, ftplib.Error):
                progress('HTTPS-Dateiliste nicht verfügbar · FTPS-Ordnerprüfung')
                root_proof = None
                # A failed FTPS proof transfer may have left its control connection out of sync.
                ftp.close()
                ftp = open_ftps(profile, secret)
        if inventory is not None:
            skipped_directories = set()
            for kind, path, *metadata in inventory:
                parent = path.rpartition('/')[0]
                selected = parent not in skipped_directories and select_entry(path, kind, *metadata)
                if kind == 'dir' and not selected:
                    skipped_directories.add(path)
            progress('HTTPS-Dateiliste geprüft')
        elif sftp:
            pending = ['']
            while pending:
                group = pending[-sftp.client.directory_batch:]
                del pending[-sftp.client.directory_batch:]
                report_listing(group[-1])
                for relative, entries in sftp.backup_listings(group):
                    for entry in entries:
                        path, is_directory = entry['path'], entry['directory']
                        if select_entry(path, 'dir' if is_directory else 'file', entry['size'], entry.get('modified')) and is_directory:
                            pending.append(path)
                    folders_scanned += 1
                    report_listing(relative)
            report_listing(None, force=True)
            if dry_run:
                return total
            sftp_downloads(profile, sftp.root, downloads, target.parent.parent, password=secret)
            downloads = []
        else:
            report_listing(None)
            # OPTS MLST applies to subsequent MLSD calls on this connection.
            ftp.sendcmd('OPTS MLST type;size;modify;')
            entries = ['']
            while entries:
                relative = entries.pop()
                remote = root.rstrip('/') + '/' + relative if relative else root
                report_listing(relative)
                for name, facts in ftp.mlsd(remote):
                    kind = facts.get('type', '').lower()
                    if kind in ('cdir','pdir'):
                        continue
                    if not name or name in ('.','..') or any(character in name for character in ('/', '\\', '\x00', '\r', '\n')):
                        raise BackupError('Der FTPS-Server meldet einen ungültigen Dateinamen.')
                    path = f'{relative}/{name}'.lstrip('/')
                    if (kind == 'dir' and path in ignored_folders) or excluded(path, directory=kind == 'dir', patterns=patterns):
                        continue
                    size = int(facts['size']) if kind == 'file' and 'size' in facts else None
                    modified = ftps_modified(facts)
                    if select_entry(path, kind, size, modified) and kind == 'dir':
                        entries.append(path)
                    report_listing(relative)
                folders_scanned += 1
                report_listing(relative)
            report_listing(None, force=True)
        total_download = sum(item[2] for item in downloads)
        received = 0

        def repair(item):
            nonlocal total
            with contextlib.closing(open_ftps(profile, secret)) as repair_ftp:
                size = repair_ftps_file(repair_ftp, item, target.parent.parent)
            if size is None:
                seen.pop(name_key(item[1].relative_to(target).as_posix()), None)
            total += (size or 0) - item[2]
            return size or 0

        original_names = {stored: path for path, stored in translated_paths.items()}
        if connector_key:
            name_options = {'original_names':original_names} if original_names else {}
            direct_download(profile,connector_key,target,downloads,**name_options)
            downloads = []
            received = total_download
        elif root_proof and downloads:
            ftp.close()
            downloads, received = wordpress_file_batches(profile, wordpress_password, root_proof, target, downloads,
                                                        total_download, repair=repair,
                                                        limits=capabilities.get('limits', (256, 32 * 1024 * 1024)),
                                                        original_names=original_names)
            total_download = received + sum(item[2] for item in downloads)
            if downloads:
                ftp = open_ftps(profile, secret)
        meter = ProgressMeter('Dateien übertragen', total_download) if not (connector_key or sftp) and (downloads or not received) else None
        if meter and received:
            meter.update(received, force=True)
        def report(length):
            nonlocal received
            received += length
            meter.update(received)

        for remote, path, size, modified in downloads:
            if not store_ftps_file(ftp, remote, path, size, modified, target.parent.parent, report):
                raise BackupError('Eine FTPS-Datei hat sich während des Downloads geändert.')
        for directory, dirs, files in os.walk(target, topdown=False):
            for name in dirs + files:
                path = Path(directory) / name
                if name_key(path.relative_to(target).as_posix()) not in seen:
                    path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()
        if meter:
            meter.update(received, force=True)
        if not dry_run:
            mapping = target.parent / UNICODE_PATHS_FILE
            if translated_paths:
                progress('Originalnamen der Sicherung zuordnen')
                # Only record entries that still exist after the server reconciliation.
                paths = {path: stored for path, stored in translated_paths.items() if name_key(stored) in seen}
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent, delete=False) as pending:
                    try:
                        json.dump(paths, pending, indent=2, ensure_ascii=False)
                        pending.flush()
                        Path(pending.name).replace(mapping)
                    finally:
                        Path(pending.name).unlink(missing_ok=True)
            else:
                mapping.unlink(missing_ok=True)
        return total
    except ftplib.error_perm as error:
        raise BackupError(f'FTPS-Zugriff fehlgeschlagen ({str(error)[:3]}). Zugang, Ordner und MLSD-Unterstützung prüfen.') from error
    finally:
        if ftp is not None:
            ftp.close()


def wordpress_site(profile):
    try:
        site = urlsplit((profile.get('wordpressURL') or '').strip())
        port = site.port or 443
    except ValueError as error:
        raise BackupError('Die WordPress-Adresse ist ungültig.') from error
    if site.scheme != 'https' or not site.hostname or site.username or site.password or site.query or site.fragment:
        raise BackupError('Die kanonische HTTPS-Adresse der WordPress-Website angeben.')
    return site, port


def wordpress_device_headers(credential, site, port, route, body):
    key_id, _, key = credential.partition('.')
    if not re.fullmatch(r'[a-f0-9]{64}', key_id) or not re.fullmatch(r'[A-Za-z0-9+/]{120,280}={0,2}', key):
        raise BackupError('Diesen Mac zuerst mit dem WordPress-Connector koppeln.')
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(24)
    audience = site.hostname.encode('idna').decode('ascii') + ':' + str(port) + site.path.rstrip('/')
    message = '\n'.join(('DIRSCHL Backup DB v1', key_id, audience, 'POST', route, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    # Pass the private key through a pipe, never through argv or a temporary file.
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(write_fd, 'wb') as key_input:
            pem = '\n'.join(key[i:i + 64] for i in range(0, len(key), 64))
            key_input.write(f'-----BEGIN PRIVATE KEY-----\n{pem}\n-----END PRIVATE KEY-----\n'.encode('ascii'))
        signed = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-sign', f'/dev/fd/{read_fd}'],
                                input=message.encode('ascii'), capture_output=True, pass_fds=(read_fd,), timeout=5)
        if signed.returncode != 0 or not signed.stdout:
            raise BackupError('Der WordPress-Connector-Schlüssel konnte nicht zum Signieren verwendet werden.')
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BackupError('Die Anfrage an den WordPress-Connector konnte nicht signiert werden.') from error
    finally:
        os.close(read_fd)
    return {
        'X-Dirschl-DB-Key': key_id,
        'X-Dirschl-DB-Time': timestamp,
        'X-Dirschl-DB-Nonce': nonce,
        'X-Dirschl-DB-Signature': base64.b64encode(signed.stdout).decode('ascii'),
    }


@contextlib.contextmanager
def wordpress_response(profile, password, route, *, body=b'{}', timeout=120, connection=None, compressed=False):
    site, port = wordpress_site(profile)
    use_device = profile.get('wordpressAuthentication') == 'connectorKey'
    root = site.path.rstrip('/')
    route = '/dirschl-backup/v1' + route
    if use_device and route not in ('/dirschl-backup/v1/database/probe', '/dirschl-backup/v1/database/export', '/dirschl-backup/v1/database/stream'):
        raise BackupError('Der WordPress-Connector-Schlüssel ist nur für den Datenbankexport gültig.')
    with contextlib.ExitStack() as cleanup:
        if connection is None:
            connection = cleanup.enter_context(contextlib.closing(http.client.HTTPSConnection(site.hostname, port, timeout=timeout)))
        headers = {
            'Content-Type': 'application/json',
            'Accept-Encoding': 'gzip' if compressed else 'identity',
            'Cache-Control': 'no-store',
        }
        if use_device:
            headers.update(wordpress_device_headers(password, site, port, route, body))
        else:
            user = (profile.get('wordpressUser') or '').strip()
            password = ''.join(password.split())
            if not user or ':' in user or not password:
                raise BackupError('WordPress-Benutzer und Anwendungskennwort werden benötigt.')
            headers['Authorization'] = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode('ascii')
        try:
            connection.request('POST', root + '/wp-json' + route, body=body, headers=headers)
            response = connection.getresponse()
            if response.status in (404, 405):
                response.close()
                connection.close()
                if use_device:
                    headers.update(wordpress_device_headers(password, site, port, route, body))
                connection.request('POST', root + '/index.php?rest_route=' + route, body=body, headers=headers)
                response = connection.getresponse()
            with response:
                if 300 <= response.status < 400:
                    raise BackupError('WordPress leitet die Anfrage um. Bitte die endgültige HTTPS-Adresse eintragen.')
                yield response
                if not response.isclosed():
                    connection.close()
        except BaseException:
            connection.close()
            raise


def wordpress_body(response):
    encoding = response.getheader('Content-Encoding', '').strip().lower()
    if encoding in ('', 'identity'):
        return contextlib.nullcontext(response)
    if encoding == 'gzip':
        return gzip.GzipFile(fileobj=response)
    raise BackupError('Die HTTPS-Antwort verwendet eine unbekannte Kompression.')


def wordpress_root_proof(profile, ftp):
    config = site_root(profile).rstrip('/') + '/wp-config.php'
    ftp.voidcmd('TYPE I')
    expected_size = ftp.size(config)
    if not expected_size or expected_size > 262144:
        raise BackupError('Das FTPS-Verzeichnis kann nicht bestätigt werden.')
    nonce = secrets.token_bytes(32)
    proof = hmac.new(nonce, digestmod=hashlib.sha256)
    received = 0

    def verify_root(block):
        nonlocal received
        received += len(block)
        if received > expected_size:
            raise BackupError('Der Verzeichnisnachweis hat sich geändert.')
        proof.update(block)

    ftp.retrbinary('RETR ' + config, verify_root)
    if received != expected_size:
        raise BackupError('Der Verzeichnisnachweis ist unvollständig.')
    return {
        'nonce': nonce.hex(),
        'proof': proof.hexdigest(),
    }


def wordpress_inventory(profile, password, ftp, excluded_folders, *, root_proof=None, capabilities=None):
    params = json.dumps({
        **(root_proof if root_proof is not None else wordpress_root_proof(profile, ftp)),
        'excludedFolders': sorted(excluded_folders),
    }).encode()
    with wordpress_response(profile, password, '/files/inventory', body=params, timeout=30, compressed=True) as response:
        if response.status != 200 or response.getheader('Content-Type', '').split(';', 1)[0].strip() != 'application/x-ndjson':
            raise BackupError('Der WordPress-Connector hat keine Dateiliste geliefert.')
        with wordpress_body(response) as stream:
            entries = read_inventory(stream)
        if capabilities is not None:
            with contextlib.suppress(TypeError, ValueError):
                count = int(response.getheader('X-DIRSCHL-Backup-Batch-Files'))
                size = int(response.getheader('X-DIRSCHL-Backup-Batch-Bytes'))
                if count > 0 and size > 0:
                    capabilities['limits'] = (min(count, 512), min(size, 64 * 1024 * 1024))
        return entries


def read_inventory(stream, *, require_wp_config=True):
    return list(iter_inventory(stream, require_wp_config=require_wp_config))


def iter_inventory(stream, *, require_wp_config=True):
    max_line = 65536
    opening = stream.readline(max_line)
    if not opening.endswith(b'\n') or json.loads(opening) != {'protocol': 1}:
        raise BackupError('Unbekanntes Format der HTTPS-Dateiliste.')

    known = {}
    digest = hashlib.sha256()
    while raw := stream.readline(max_line):
        if not raw.endswith(b'\n'):
            raise BackupError('Die HTTPS-Dateiliste enthält eine unvollständige Zeile.')
        record = json.loads(raw)
        if isinstance(record, dict):
            if (require_wp_config and known.get('wp-config.php') != 'file') or record != {'entries': len(known), 'sha256': digest.hexdigest()} or stream.read(1):
                raise BackupError('Die HTTPS-Dateiliste ist unvollständig oder ihre Prüfsumme stimmt nicht.')
            return
        if not isinstance(record, list) or len(record) not in (2, 4):
            raise BackupError('Die HTTPS-Dateiliste enthält einen ungültigen Eintrag.')
        kind, path, *metadata = record
        path = relative_path(path)
        parent = path.rpartition('/')[0]
        if path in known or (parent and known.get(parent) != 'dir') or len(known) >= 500000:
            raise BackupError('Die HTTPS-Dateiliste enthält eine ungültige Ordnerstruktur.')
        if kind == 'dir' and not metadata:
            pass
        elif kind == 'file' and len(metadata) == 2 and all(type(value) is int for value in metadata) and metadata[0] >= 0:
            pass
        else:
            raise BackupError('Die HTTPS-Dateiliste enthält ungültige Dateidaten.')
        known[path] = kind
        digest.update(raw)
        yield record
    raise BackupError('Die HTTPS-Dateiliste enthält keinen Abschlussdatensatz.')


def save_wordpress_file_batch(response, entries, scratch_folder, report):
    def read(length, index):
        try:
            return response.read(length)
        except (OSError, EOFError, zlib.error, http.client.HTTPException) as error:
            raise FileBatchInterrupted(index, 'Die HTTPS-Dateiübertragung wurde unterbrochen.') from error

    for index, (_, path, size, modified) in enumerate(entries):
        scratch = tempfile.NamedTemporaryFile(prefix='.transfer-', dir=scratch_folder, delete=False)
        digest = hashlib.sha256()
        try:
            with scratch as stream:
                remaining = size
                while remaining:
                    block = read(min(65536, remaining), index)
                    if not block:
                        raise FileBatchInterrupted(index, f'Die HTTPS-Dateiübertragung für „{path.name}“ ist unvollständig.')
                    stream.write(block)
                    digest.update(block)
                    remaining -= len(block)
                    report(len(block))
                if read(32, index) != digest.digest():
                    raise FileBatchInterrupted(index, f'Die HTTPS-Dateiübertragung für „{path.name}“ konnte nicht bestätigt werden.')
            os.utime(scratch.name, (modified, modified))
            os.replace(scratch.name, path)
        finally:
            Path(scratch.name).unlink(missing_ok=True)
    marker = b'DIRSCHL FILES END\n'
    if read(len(marker), len(entries) - 1) != marker or read(1, len(entries) - 1):
        raise FileBatchInterrupted(len(entries) - 1, 'Der HTTPS-Dateitransfer enthält keinen gültigen Paketabschluss.')


def wordpress_file_batches(profile, password, root_proof, target, downloads, total, *, repair=None,
                           limits=(256, 32 * 1024 * 1024), original_names=None):
    max_files, max_bytes = limits
    text_extensions = {'.css', '.csv', '.html', '.htm', '.js', '.json', '.md', '.mjs', '.php', '.po', '.svg', '.txt', '.xml'}
    groups = {True: [], False: []}
    batches = []
    ftp_downloads = []
    for item in downloads:
        _, path, size, modified = item
        if size > max_bytes or modified is None:
            ftp_downloads.append(item)
            continue
        groups[path.suffix.lower() in text_extensions].append(item)
    for compress, group in groups.items():
        batch = []
        batch_bytes = 0
        for item in group:
            if batch and (len(batch) == max_files or batch_bytes + item[2] > max_bytes):
                batches.append((compress, batch))
                batch = []
                batch_bytes = 0
            batch.append(item)
            batch_bytes += item[2]
        if batch:
            batches.append((compress, batch))
    if not batches:
        return ftp_downloads, 0

    meter = ProgressMeter('Website-Dateien über HTTPS laden', total)
    received = 0

    def report(length):
        nonlocal received
        received += length
        meter.update(received)

    site, port = wordpress_site(profile)
    with contextlib.closing(http.client.HTTPSConnection(site.hostname, port, timeout=120)) as connection:
        for index, (compress, batch) in enumerate(batches):
            remaining = batch
            while remaining:
                files = []
                for _, path, size, modified in remaining:
                    stored = path.relative_to(target).as_posix()
                    files.append([(original_names or {}).get(stored, stored), size, modified])
                body = json.dumps({**root_proof, 'files': files}, ensure_ascii=False).encode()
                before = received
                try:
                    with wordpress_response(profile, password, '/files/batch', body=body, connection=connection,
                                            compressed=compress) as response:
                        if index == 0 and remaining is batch and response.status in (404, 405):
                            return downloads, 0
                        if response.status != 200:
                            raise BackupError(f'Das HTTPS-Dateipaket konnte nicht geladen werden (HTTP {response.status}).')
                        if response.getheader('Content-Type', '').split(';', 1)[0].strip() != 'application/vnd.dirschl-backup.files' \
                                or response.getheader('X-DIRSCHL-Backup-Protocol') != 'file-batch/1':
                            raise BackupError('Der WordPress-Connector hat kein unterstütztes Dateipaket geliefert.')
                        with wordpress_body(response) as source:
                            save_wordpress_file_batch(source, remaining, target.parent.parent, report)
                    break
                except FileBatchInterrupted as error:
                    if repair is None:
                        raise
                    received = before + sum(item[2] for item in remaining[:error.index])
                    affected = remaining[error.index]
                    progress(f'Datei nach HTTPS-Unterbrechung über FTPS prüfen · {affected[1].name}')
                    actual = repair(affected)
                    received += actual
                    meter.total += actual - affected[2]
                    meter.update(received, force=True)
                    remaining = remaining[error.index + 1:]
                except (OSError, ValueError, http.client.HTTPException) as error:
                    raise BackupError('Die HTTPS-Dateiübertragung konnte nicht vollständig abgeschlossen werden.') from error
    meter.update(received, force=True)
    return ftp_downloads, received


DIRECT_PROTOCOL = 'dirschl-backup-direct/1'
DIRECT_UPLOAD_TYPE = 'application/vnd.dirschl-backup.direct-upload'
DIRECT_UPLOAD_BATCH_TYPE = 'application/vnd.dirschl-backup.direct-upload-batch'
DIRECT_EDIT_TYPE = 'application/vnd.dirschl-backup.direct-edit'
DIRECT_FRAME = 4 * 1024 * 1024
UPLOAD_BATCH_FILES = 64
UPLOAD_BATCH_FILE_BYTES = 256 * 1024
UPLOAD_BATCH_BYTES = 4 * 1024 * 1024
UPLOAD_IO_ERRORS = (BackupError, OSError, ValueError, http.client.HTTPException)
DIRECT_HEADER = struct.Struct('!IQI')
DIRECT_END = (0xffffffff, 0, 0)


def direct_endpoint(profile):
    try:
        site = urlsplit((profile.get('directConnectorURL') or '').strip())
        port = site.port or 443
        installation = uuid.UUID(profile['id']).hex
    except (ValueError, KeyError) as error:
        raise BackupError('Die HTTPS-Adresse oder das Profil für den Connector ist ungültig.') from error
    if site.scheme != 'https' or not site.hostname or site.username or site.password or site.query or site.fragment:
        raise BackupError('Die endgültige HTTPS-Adresse des Website-Ordners angeben.')
    if site.path and (not site.path.startswith('/') or any(p in ('.','..') for p in unquote(site.path).split('/'))):
        raise BackupError('Die HTTPS-Adresse enthält einen ungültigen Ordnerpfad.')
    if not site.path.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in site.path):
        raise BackupError('Sonderzeichen in der HTTPS-Adresse müssen URL-kodiert sein.')
    name = f'dirschl-backup-{installation}.php'
    return site.hostname, port, site.path.rstrip('/') + '/' + name, name


def direct_identity(profile):
    data = [direct_endpoint(profile)]
    if profile['transport'] == 'ftps':
        data.append(site_root(profile))
        data.extend(profile.get(key) for key in ('host','port','user','implicitTLS'))
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def uses_direct_connector(profile):
    transport = profile['transport']
    return transport == 'https' or (transport == 'ftps' and profile.get('directConnectorEnabled'))


def direct_key(payload):
    profile = payload['profile']
    if profile.get('directConnectorIdentity') != direct_identity(profile):
        raise BackupError('Bitte zuerst die Connector-Installation im Profil prüfen.')
    key = payload.get('directConnectorKey') or ''
    if not re.fullmatch(r'[a-f0-9]{64}', key):
        raise BackupError('Der Schlüssel für den HTTPS-Stream-Dateizugang fehlt im macOS-Schlüsselbund.')
    return key


@contextlib.contextmanager
def direct_response(profile, key, job, *, route=None, compressed=False, allow_unknown_action=False, connection=None):
    data = json.dumps(job, ensure_ascii=False, separators=(',',':')).encode()
    if len(data) > 2 * 1024 * 1024:
        raise BackupError('Die Anfrage an den Connector enthält zu viele Dateipfade.')
    with direct_request(profile,key,data,{'Content-Type':'application/json','Accept-Encoding':'gzip' if compressed else 'identity'},
                        route=route,allow_unknown_action=allow_unknown_action,connection=connection,
                        writing=job['action'] == 'uploadDirectory') as response:
        yield response


@contextlib.contextmanager
def direct_request(profile, key, data, headers, *, route=None, allow_unknown_action=False, connection=None, writing=False):
    host, port, path, _ = direct_endpoint(profile)
    if not re.fullmatch(r'[a-f0-9]{64}', key):
        raise BackupError('Der Connector-Schlüssel ist ungültig.')
    headers = {**headers, 'Authorization':'Bearer ' + key, 'Cache-Control':'no-store'}
    with contextlib.ExitStack() as context:
        conn = connection if connection is not None else context.enter_context(
            contextlib.closing(http.client.HTTPSConnection(host, port, timeout=120)))
        conn.request('POST', route or path, body=data, headers=headers)
        with conn.getresponse() as response:
            if allow_unknown_action and response.status == 400 and response.getheader('X-DIRSCHL-Backup-Protocol') == DIRECT_PROTOCOL:
                yield response
                return
            if 300 <= response.status < 400:
                raise BackupError('Die Connector-Adresse wird umgeleitet. Die endgültige HTTPS-Adresse eintragen.')
            if response.status in (401,403):
                raise BackupError('Der Connector lehnt die Anmeldung ab. HTTPS-Adresse und App-Schlüssel prüfen.')
            if writing and response.status == 413:
                raise DirectUploadLimit('Die Datei überschreitet das HTTPS-Uploadlimit des Hosters.')
            if response.status == 409:
                if writing:
                    raise BackupError('Der Connector konnte den Upload nicht sicher speichern. Zielpfad und Schreibrechte prüfen.')
                if response.getheader('X-DIRSCHL-Backup-Protocol') == DIRECT_PROTOCOL:
                    raise DirectSourceConflict('Der HTTPS-Connector meldet einen Lesekonflikt (HTTP 409).')
            if response.status != 200 or response.getheader('X-DIRSCHL-Backup-Protocol') != DIRECT_PROTOCOL:
                raise BackupError(f'Der direkte Connector antwortet mit einem unerwarteten Ergebnis (HTTP {response.status}).')
            yield response


def direct_probe(profile, key, *, route=None, connection=None):
    with direct_response(profile,key,{'action':'probe'},route=route,connection=connection) as response:
        result = json.loads(response.read(4096))
    if result != {'installation':uuid.UUID(profile['id']).hex, 'version':1}:
        raise BackupError('Die HTTPS-Adresse gehört zu einer anderen Connector-Installation.')
    return {'message':'Direkter Connector geprüft. Der Projektordner ist über HTTPS lesbar.'}


def direct_capabilities(profile, key, *, connection=None):
    with direct_response(profile,key,{'action':'capabilities'},allow_unknown_action=True,connection=connection) as response:
        result = json.loads(response.read(4096)) if response.status == 200 else None
    return result if isinstance(result,dict) else {}


def connector_release(value):
    return value if isinstance(value,str) and re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}',value) else None


def direct_connector_status(capabilities):
    return {'version':connector_release(capabilities.get('connectorVersion')),
            'uploads':capabilities.get('uploads') is True,
            'coreRemoval':capabilities.get('coreRemoval') is True}


def inspect_direct_connector(profile, key):
    if not key:
        raise BackupError('Für diese Connector-Installation ist kein App-Schlüssel gespeichert.')
    host, port, _, _ = direct_endpoint(profile)
    with contextlib.closing(http.client.HTTPSConnection(host,port,timeout=15)) as connection:
        result = direct_probe(profile,key,connection=connection)
        capabilities = direct_capabilities(profile,key,connection=connection)
    return {**result, 'directConnectorStatus':direct_connector_status(capabilities)}, capabilities


def server_edit_code():
    return (HERE/'server-edit.php').read_text(encoding='utf-8').removeprefix('<?php')


def server_trash_code():
    return (HERE/'server-trash.php').read_text(encoding='utf-8').removeprefix('<?php')


def server_trash_base(profile):
    return (profile.get('serverTrashDirectory') or '').strip()


def direct_stream_code():
    return (HERE/'direct-stream.php').read_text(encoding='utf-8').removeprefix('<?php')


def connector_source(profile, key, *, uploads=False):
    if not re.fullmatch(r'[a-f0-9]{64}', key):
        raise BackupError('Der Connector-Schlüssel ist ungültig.')
    template = (HERE / 'direct-connector.php').read_text(encoding='utf-8')
    version = connector_release((HERE / 'ConnectorVersion.txt').read_text(encoding='utf-8').strip())
    if version is None:
        raise BackupError('Die Versionsangabe des mitgelieferten Connectors ist ungültig.')
    installation = uuid.UUID(profile['id']).hex
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    return (template.replace('__INSTALLATION__',installation).replace('__KEY_HASH__',key_hash)
            .replace('__CONNECTOR_VERSION__',version)
            .replace('__ALLOW_UPLOADS__','yes' if uploads else 'no')
            .replace('__SERVER_TRASH_B64__',base64.b64encode(server_trash_base(profile).encode()).decode())
            .replace('// __DIRSCHL_DIRECT_STREAM__',direct_stream_code())
            .replace('// __DIRSCHL_SERVER_EDIT__',server_edit_code() + server_trash_code()))


def configure_automatic_trash(profile, key, connection):
    def request(command, **options):
        with direct_response(profile,key,{'action':'trashAutoSetup','command':command,**options},
                             connection=connection) as response:
            result = json.load(response)
        if result.get('error'):
            raise BackupError(result['error'])
        return result

    host, port, endpoint, _ = direct_endpoint(profile)
    challenge = request('prepare')
    probe = challenge.get('probe','')
    if not isinstance(probe,str) or not re.fullmatch(r'[a-f0-9]{32}',probe):
        raise BackupError('Der Connector hat die Papierkorbprüfung nicht bestätigt.')
    uri = endpoint.rsplit('/',1)[0] + f'/{SERVER_TRASH_NAME}/{probe}/data/probe'
    blocked = False
    try:
        denied = []
        for extension in ('.txt','.php'):
            with contextlib.closing(http.client.HTTPSConnection(host,port,timeout=12)) as check:
                check.request('GET',uri+extension,headers={'Cache-Control':'no-store'})
                with check.getresponse() as response:
                    denied.append(response.status == 403)
        blocked = all(denied)
    finally:
        result = request('finish',probe=probe,blocked=blocked)
    path = result.get('path')
    if result.get('verified') is not True or not isinstance(path,str) or not path.startswith('/'):
        raise BackupError('Der Webserver hat die Testdatei im Papierkorb nicht mit HTTP 403 gesperrt. Bitte einen privaten Pfad angeben.')
    return path


def verify_installed_connector(profile, key):
    result, capabilities = inspect_direct_connector(profile,key)
    uploads = capabilities.get('uploads') is True
    if uploads:
        result['message'] = 'Direkter Connector geprüft. HTTPS-Uploads sind freigegeben.'
    if uploads and capabilities.get('automaticTrash') is True and not server_trash_base(profile):
        try:
            host, port, _, _ = direct_endpoint(profile)
            with contextlib.closing(http.client.HTTPSConnection(host,port,timeout=20)) as connection:
                result['serverTrashResolvedDirectory'] = configure_automatic_trash(profile,key,connection)
        except (BackupError,OSError,ValueError,http.client.HTTPException) as error:
            result['serverTrashSetupError'] = str(error)
    return {**result, 'directConnectorIdentity':direct_identity(profile), 'directConnectorUploads':uploads,
            'directConnectorEdits':uploads and capabilities.get('edits') is True}


def prepare_direct_connector(payload):
    profile = payload['profile']
    if profile['transport'] != 'https':
        raise BackupError('Für diese Einrichtung ein HTTPS-Profil wählen.')
    _, _, _, name = direct_endpoint(profile)
    key = payload.get('directConnectorKey') or ''
    if payload['action'] == 'verifyDirectConnector':
        return verify_installed_connector(profile,key)
    folder = Path(payload['connectorExportDirectory']).resolve(strict=True)
    target = folder / name
    source = connector_source(profile,key,uploads=profile.get('directConnectorWriteRequested') is True)
    try:
        file = target.open('x',encoding='utf-8')
    except FileExistsError as error:
        raise BackupError('Die Connector-Datei existiert bereits. Bitte einen anderen Exportordner wählen.') from error
    try:
        with file:
            file.write(source)
    except BaseException:
        with contextlib.suppress(OSError):
            target.unlink()
        raise
    return {'folder':str(target), 'message':'Connector-Datei exportiert. Im Website-Ordner hochladen und danach die Installation prüfen.'}


def install_direct_connector(payload):
    profile = payload['profile']
    if profile['transport'] == 'https' and payload.get('connectorFTPSAccess') is None:
        return install_direct_connector_by_ssh(payload)
    if profile['transport'] == 'ftps':
        return install_direct_connector_by_ftps(payload, profile)
    if profile['transport'] == 'https' and isinstance(payload.get('connectorFTPSAccess'),dict):
        access = payload['connectorFTPSAccess']
        ftp_profile = {**profile,'transport':'ftps','host':access['host'],'user':access['user'],
                       'port':access.get('port'),'implicitTLS':access.get('implicitTLS'),'root':access['root']}
        return install_direct_connector_by_ftps(payload, ftp_profile)
    raise BackupError('Für die Übertragung einen SSH- oder FTPS-Zugang im Profil einrichten.')


def ftps_connector_contents(ftp, name):
    received = bytearray()

    def collect(block):
        if len(received) + len(block) > 1024 * 1024:
            raise BackupError('Die bestehende Connector-Datei ist größer als erwartet.')
        received.extend(block)

    ftp.retrbinary('RETR ' + name,collect)
    return bytes(received)


def install_direct_connector_by_ftps(payload, ftp_profile):
    profile = payload['profile']
    _, _, path, name = direct_endpoint(profile)
    key = payload.get('directConnectorKey') or ''
    https_profile = profile['transport'] == 'https'
    uploads = https_profile and profile.get('directConnectorWriteRequested') is True
    source = connector_source(profile,key,uploads=uploads).encode()
    root = site_root(ftp_profile)
    prefix = root.rstrip('/') + '/'
    install_id = uuid.UUID(profile['id']).hex
    temporary_name = f'dirschl-backup-{install_id}-{secrets.token_hex(12)}.php'
    temporary_url = path.rsplit('/',1)[0] + '/' + temporary_name
    staged = prefix + temporary_name
    previous = prefix + f'dirschl-backup-{install_id}-{secrets.token_hex(12)}.php'
    final = prefix + name
    progress('FTPS-Zugang für Connector-Einrichtung öffnen')
    with contextlib.closing(open_ftps(ftp_profile,payload.get('ftpPassword',''))) as ftp:
        def listing():
            return dict(ftp.mlsd(root, facts=['type']))

        entries = listing()
        original = None
        if name in entries:
            if not https_profile:
                return verify_installed_connector(profile,key)
            if entries[name].get('type','').lower() != 'file':
                raise BackupError('Die vorhandene Connector-Datei ist keine reguläre Datei.')
            result = verify_installed_connector(profile,key)
            original = ftps_connector_contents(ftp,final)
            if original == source and result['directConnectorUploads'] == uploads:
                return result

        previous_saved = published = False
        try:
            progress('Connector per FTPS übertragen')
            ftp.storbinary('STOR ' + staged, io.BytesIO(source))
            progress('Übertragene Connector-Datei über HTTPS prüfen')
            direct_probe(profile,key,route=temporary_url)
            if original is not None:
                if ftps_connector_contents(ftp,final) != original:
                    raise BackupError('Der Connector wurde zwischenzeitlich geändert. Bitte erneut prüfen.')
                ftp.rename(final,previous)
                previous_saved = True
            if name in listing():
                raise BackupError('Parallel wurde bereits ein Connector eingerichtet. Bitte erneut prüfen.')
            ftp.rename(staged,final)
            published = True
            result = verify_installed_connector(profile,key)
            if result['directConnectorUploads'] != uploads:
                raise BackupError('Der Connector hat die gewünschte Upload-Freigabe nicht bestätigt.')
        except BaseException as error:
            try:
                if published and name in listing() and ftps_connector_contents(ftp,final) == source:
                    ftp.delete(final)
                if previous_saved:
                    if name in listing():
                        raise BackupError('Eine inzwischen angelegte Datei blockiert die Rücknahme.')
                    ftp.rename(previous,final)
            except (BackupError,ftplib.Error,OSError) as rollback_error:
                raise BackupError(f'{error} Die automatische Rücknahme ist fehlgeschlagen. {rollback_error}') from error
            raise
        finally:
            with contextlib.suppress(ftplib.Error,OSError):
                ftp.delete(staged)
        if previous_saved:
            with contextlib.suppress(ftplib.Error,OSError):
                ftp.delete(previous)
    result['message'] = 'Direkter Connector per FTPS übertragen und über HTTPS geprüft.'
    if uploads:
        result['message'] += ' HTTPS-Uploads sind freigegeben.'
    return result


def install_direct_connector_by_ssh(payload):
    profile = payload['profile']
    access = payload.get('connectorSSHAccess')
    if not isinstance(access,dict):
        raise BackupError('Für die Übertragung zuerst den SSH-Zugang im Profil einrichten.')
    target = SSHFileTree({**profile,'transport':'ssh','host':access['host'],
                          'user':access['user'],'port':access.get('port'),'root':access['root']})
    _, _, path, name = direct_endpoint(profile)
    key = payload.get('directConnectorKey') or ''
    uploads = profile.get('directConnectorWriteRequested') is True
    source = connector_source(profile,key,uploads=uploads).encode()
    digest = hashlib.sha256(source).hexdigest()
    prefix = name.removesuffix('.php')
    staged = f'{prefix}-{secrets.token_hex(12)}.php'
    previous = f'{prefix}-{secrets.token_hex(12)}.php'
    code = server_edit_code() + (HERE/'connector-install.php').read_text(encoding='utf-8').removeprefix('<?php')

    def remote(action, expected='', *, content=None):
        command = target.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2" "$3" "$4" "$5" "$6" "$7"',
                                 '',code,action,name,staged,previous,expected,digest)
        return json.loads(run(target.options+[target.destination,command],payload=content,timeout=30))

    progress('SSH-Zugang für Connector-Übertragung prüfen')
    expected = remote('inspect')['digest'] or ''
    if expected == digest:
        return verify_installed_connector(profile,key)
    if expected:
        direct_probe(profile,key)

    progress('Connector per SSH übertragen')
    remote('stage',content=source)
    discard_previous = False
    try:
        progress('Übertragene Connector-Datei über HTTPS prüfen')
        direct_probe(profile,key,route=path.rsplit('/',1)[0] + '/' + staged)
        remote('publish',expected)
        try:
            result = verify_installed_connector(profile,key)
            if result['directConnectorUploads'] != uploads:
                raise BackupError('Der Connector hat die gewünschte Upload-Freigabe nicht bestätigt.')
        except BaseException as error:
            try:
                remote('rollback',expected)
            except (BackupError,OSError,ValueError,subprocess.TimeoutExpired) as rollback_error:
                raise BackupError(f'{error} Die automatische Rücknahme ist fehlgeschlagen. {rollback_error}') from error
            discard_previous = True
            raise
        discard_previous = True
        result['message'] = 'Direkter Connector per SSH übertragen und über HTTPS geprüft.'
        if uploads:
            result['message'] += ' HTTPS-Uploads sind freigegeben.'
        return result
    finally:
        with contextlib.suppress(BackupError,OSError,ValueError,subprocess.TimeoutExpired):
            remote('cleanup','discard' if discard_previous else '')


def direct_inventory(profile, key, excluded_folders, *, metadata=None):
    return list(iter_direct_inventory(profile, key, excluded_folders, metadata=metadata))


def iter_direct_inventory(profile, key, excluded_folders, *, metadata=None):
    with direct_response(profile,key,{'action':'inventory','excluded':sorted(excluded_folders)},compressed=True) as response:
        if response.getheader('Content-Type','').split(';',1)[0].strip() != 'application/x-ndjson':
            raise BackupError('Der Connector hat keine gültige Dateiliste geliefert.')
        with wordpress_body(response) as source:
            yield from iter_inventory(source, require_wp_config=False)
        if metadata is not None:
            metadata['directConnectorVersion'] = connector_release(response.getheader('X-DIRSCHL-Backup-Connector-Version'))


def browser_entry(name, directory, kind, size=None, modified=None):
    if not isinstance(name,str) or '/' in name or kind not in ('dir','file'):
        raise BackupError('Die Dateiansicht enthält einen ungültigen Eintrag.')
    path = relative_path(f'{directory}/{name}' if directory else name)
    if kind == 'file' and (type(size) is not int or size < 0):
        raise BackupError('Die Dateiansicht enthält eine ungültige Dateigröße.')
    entry = {'path':path,'name':name,'directory':kind == 'dir','size':size if kind == 'file' else None}
    if modified is not None:
        entry['modified'] = modified
    return entry


def sorted_entries(entries):
    return {'entries':sorted(entries,key=lambda item:(not item['directory'],item['name'].casefold(),item['name']))}


def server_entries(payload, directory):
    profile = payload['profile']
    if profile['transport'] in CLOUD_TRANSPORTS:
        with contextlib.closing(open_cloud_tree(payload)) as tree:
            return sorted_entries(tree.listing(directory))
    if profile['transport'] == 'sftp':
        with sftp_tree(profile, payload.get('sftpPassword') or '') as tree:
            return sorted_entries(tree.listing(directory))
    source = SSHFileTree(profile) if profile['transport'] == 'ssh' else DirectFileTree(payload)
    return sorted_entries(source.listing(directory))


SSH_BROWSER_DIRECTORY = r'''
CDPATH=
cd -P "$1" && base=$(pwd -P) || exit 1
[ "$base" != / ] || exit 1
if [ -n "$2" ]; then
    if ! cd -P "./$2" || [ "$(pwd -P)" != "${base%/}/$2" ]; then
        printf '%s\n' 'Serverordner nicht verfügbar oder symbolisch verlinkt.' >&2
        exit 1
    fi
fi
shift 2
'''

SSH_BROWSER_LIST = SSH_BROWSER_DIRECTORY + r'''
export LC_ALL=C
if [ "$#" -eq 0 ]; then
    set -- . ! -name . -prune
fi
if find . -maxdepth 0 -printf '' >/dev/null 2>&1; then
    exec find "$@" \( -type f -o -type d \) -printf '%y\0%p\0%s\0%T@\0'
fi
exec find "$@" \( -type f -o -type d \) -exec sh -c '
    for path do
        if [ -d "$path" ]; then kind=d; else kind=f; fi
        fields=$(stat -f "%z %m" "$path") || exit 1
        printf "%s\0%s\0%s\0%s\0" "$kind" "$path" "${fields% *}" "${fields#* }"
    done
' sh {} +
'''

SSH_UPLOAD_PUBLISH = SSH_BROWSER_DIRECTORY + r'''
stage=$1
[ -d "./$stage" ] && [ ! -L "./$stage" ] || exit 1
while IFS= read -r name; do
    entry="./$stage/$name"
    if [ -L "$entry" ] || { [ ! -f "$entry" ] && [ ! -d "$entry" ]; }; then exit 1; fi
    if [ ! -e "./$name" ] && [ ! -L "./$name" ]; then
        # Passing the parent directory keeps the original basename, even if a directory appears at the destination.
        mv -n "$entry" . || exit 1
    fi
    if [ -e "$entry" ] || [ -L "$entry" ]; then printf '%s\0' "$name"; fi
done
'''


class SSHFileTree:
    def __init__(self, profile):
        self.options, self.destination = ssh_settings(profile)
        self.root = site_root(profile,ssh=True)

    def command(self, script, directory, *arguments):
        return shlex.join(['sh','-c',script,'sh',self.root,directory,*arguments])

    def rsync_path(self, directory):
        remote = self.command(SSH_BROWSER_DIRECTORY+'exec rsync "$@"',directory)
        # openrsync splits rsync-path into arguments before OpenSSH joins them again.
        return shlex.quote(remote) if run(['/usr/bin/rsync','--version'],timeout=5).startswith(b'openrsync:') else remote

    def mkdir(self, directory, name):
        command = self.command(SSH_BROWSER_DIRECTORY+'exec mkdir "./$1"',directory,name)
        run(self.options+[self.destination,command],timeout=30)

    def create_file(self, directory, name):
        script = SSH_BROWSER_DIRECTORY + '''
if [ -e "./$1" ] || [ -L "./$1" ]; then
    printf 'exists'
else
    set -C
    : > "./$1"
fi
'''
        command = self.command(script, directory, name)
        return run(self.options+[self.destination,command],timeout=30) != b'exists'

    def file_permissions(self, path, mode=None):
        directory, _, name = path.rpartition('/')
        code = server_edit_code() + '''
echo json_encode(serverEntryPermissions(getcwd() . '/' . $argv[1], $argv[2] === '' ? null : (int) $argv[2]));
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2" "$3"', directory, code, name,
                               '' if mode is None else str(mode))
        return server_permissions_result(json.loads(run(self.options+[self.destination,command],timeout=30)))

    def rename(self, source, target):
        directory, _, old_name = source.rpartition('/')
        new_name = target.rpartition('/')[2]
        code = server_edit_code() + '''
$directory = getcwd();
echo json_encode(renameServerEntry($directory . '/' . $argv[1], $directory . '/' . $argv[2]));
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2" "$3"',directory,code,old_name,new_name)
        return json.loads(run(self.options+[self.destination,command],timeout=30))

    def relocate(self, paths, destination):
        code = server_edit_code() + '''
$root = getcwd();
$paths = json_decode($argv[1], true, 16, JSON_THROW_ON_ERROR);
$sources = array_map(static fn ($path) => $root . '/' . $path, $paths);
$target = $argv[2] === '' ? $root : $root . '/' . $argv[2];
echo json_encode(relocateServerEntries($sources, $target), JSON_THROW_ON_ERROR);
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2" "$3"','',code,
                               json.dumps(paths),destination)
        return json.loads(run(self.options+[self.destination,command],timeout=120))

    def delete(self, paths):
        directory = paths[0].rpartition('/')[0]
        names = [path.rpartition('/')[2] for path in paths]
        code = server_edit_code() + '''
echo json_encode(deleteServerEntries(getcwd(), json_decode($argv[1], true, 16, JSON_THROW_ON_ERROR)));
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2"',directory,code,json.dumps(names))
        return json.loads(run(self.options+[self.destination,command],timeout=120))

    def server_trash(self, profile, job):
        code = server_edit_code() + server_trash_code() + '''
$input = json_decode(stream_get_contents(STDIN), true, 16, JSON_THROW_ON_ERROR);
echo json_encode(serverTrashReply(getcwd(), $input['base'], $input['installation'], $input['job']), JSON_THROW_ON_ERROR);
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1"','',code)
        payload = {'base':server_trash_base(profile),'installation':uuid.UUID(profile['id']).hex,'job':job}
        return json.loads(run(self.options+[self.destination,command],payload=json.dumps(payload).encode(),timeout=120))

    @contextlib.contextmanager
    def trash_file_stream(self, profile, receipt, job, **_):
        code = server_edit_code() + server_trash_code() + direct_stream_code() + r'''
const FRAME_BYTES = 4194304;
const MAX_FILES = 1024;
try {
    $input = json_decode(stream_get_contents(STDIN), true, 16, JSON_THROW_ON_ERROR);
    trashStream(getcwd(), $input['base'], $input['installation'], $input['job']);
} catch (\Throwable $error) {
    exit(1);
}
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1"','',code)
        payload = {'base':server_trash_base(profile),'installation':uuid.UUID(profile['id']).hex,
                   'job':{**job,'receipt':receipt}}
        options = self.options.copy()
        if options[0] == '/usr/bin/ssh':
            options.extend(['-o','ServerAliveInterval=30','-o','ServerAliveCountMax=4'])
        with tempfile.TemporaryFile() as request:
            request.write(json.dumps(payload).encode())
            request.seek(0)
            with subprocess.Popen(options+[self.destination,command],stdin=request,stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,start_new_session=True) as process:
                try:
                    yield process.stdout
                    if process.wait(timeout=10):
                        raise BackupError('Die Datei aus dem Serverpapierkorb konnte nicht vollständig geladen werden.')
                except BaseException:
                    stop_process(process)
                    raise

    def replace_edit(self, path, source, expected, digest):
        directory, _, name = path.rpartition('/')
        code = server_edit_code() + r'''
try {
    echo json_encode(editFromStdin($argv[1], $argv[2], $argv[3]), JSON_THROW_ON_ERROR);
} catch (\Throwable $error) {
    fwrite(STDERR, $error->getMessage() . PHP_EOL);
    exit(1);
}
'''
        command = self.command(SSH_BROWSER_DIRECTORY+'exec php -r "$1" -- "$2" "$3" "$4"',directory,code,name,expected,digest)
        with source.open('rb') as file:
            reply = json.loads(run(self.options+[self.destination,command],source=file,timeout=600))
        return check_edit_result(reply,digest)

    def remove_compared_core_file(self, path, expected):
        code = server_edit_code() + '''
$root = getcwd();
echo json_encode(removeComparedCoreFile($root, $root . '/' . $argv[1], $argv[2]), JSON_THROW_ON_ERROR);
'''
        command = self.command(SSH_BROWSER_DIRECTORY + 'exec php -r "$1" -- "$2" "$3"', '', code, path, expected)
        return json.loads(run(self.options + [self.destination, command], timeout=120))

    def listing(self, directory, *, selected=(), recursive=False):
        paths = ('.', '!', '-name', '.') if recursive else tuple('./' + entry['name'] for entry in selected)
        command = self.command(SSH_BROWSER_LIST,directory,*paths)
        raw = run(self.options+[self.destination,command],timeout=120)
        fields = raw.split(b'\0')
        if fields.pop() or len(fields) % 4:
            raise BackupError('Die SSH-Dateiliste hat ein ungültiges Format.')
        entries = []
        records = iter(fields)
        for kind, path, size, modified in zip(records,records,records,records):
            if kind not in (b'd',b'f') or not path.startswith(b'./'):
                raise BackupError('Die SSH-Dateiliste hat einen ungültigen Eintrag geliefert.')
            parts = path[2:].decode('utf-8','surrogateescape').split('/')
            if any(part == SERVER_TRASH_NAME or part.startswith('.dirschl-transfer-') or DIRECT_CONNECTOR_NAME.fullmatch(part) for part in parts):
                continue
            try:
                for part in parts:
                    part.encode('utf-8')
                    manager_name(part)
            except (BackupError,UnicodeError) as error:
                if selected:
                    raise BackupError('Der ausgewählte Serverordner enthält einen Dateinamen, der nicht kopiert werden kann.') from error
                continue
            parent = '/'.join(filter(None,[directory,*parts[:-1]]))
            entries.append(browser_entry(parts[-1],parent,'dir' if kind == b'd' else 'file',int(size),float(modified)))
        return entries

    def download(self, _scratch_folder, entries, staging):
        directory = entries[0]['path'].rpartition('/')[0]
        # Inventory selected directories before publishing anything on a case-insensitive Mac.
        selected = self.listing(directory,selected=entries) if any(entry['directory'] for entry in entries) else entries
        by_path = {entry['path']:entry for entry in selected}
        if any(by_path.get(entry['path']) != entry for entry in entries):
            raise BackupError('Die Serverauswahl hat sich vor dem Download geändert. Bitte erneut laden.')
        name_key = backup_name_key(staging)
        if len({name_key(entry['path']) for entry in selected}) != len(selected):
            raise BackupError('Der Mac kann zwei der ausgewählten Servernamen nicht getrennt speichern.')
        local = staging / directory
        prefix_length = len(directory) + 1 if directory else 0
        manifest = b''.join(entry['path'][prefix_length:].encode('utf-8')+b'\0' for entry in selected)
        progress('Dateien über rsync laden')
        run(['/usr/bin/rsync','-td','--from0','--files-from=-','--timeout=600',
             '-e',shlex.join(self.options),'--rsync-path='+self.rsync_path(directory),'--',self.destination+':./',str(local)+'/'],
            payload=manifest)
        for entry in selected:
            path = staging / entry['path']
            if path.is_symlink() or (not path.is_dir() if entry['directory'] else
                                     not path.is_file() or path.stat().st_size != entry['size']):
                raise BackupError(f'„{entry["path"]}“ hat sich während des Downloads geändert.')

    def copy(self, source, manifests, destination, *, archive=False, options=None, report_count=False):
        names = {entry['name'] for entry in self.listing(destination)}
        pending = [entries for entries in manifests if entries[0]['name'] not in names]
        skipped = [entries[0]['name'] for entries in manifests if entries[0]['name'] in names]
        if not pending:
            result = {**copy_reply(0, skipped, manifests, self, destination, options, archive=archive), 'transferredBytes': 0}
            return {**result, 'copiedCount': 0} if report_count else result

        directory = pending[0][0]['path'].rpartition('/')[0]
        prefix = len(directory) + 1 if directory else 0
        expected = {item['path'][prefix:]:(item['directory'],item['size']) for entries in pending for item in entries}
        total = sum(size or 0 for _,size in expected.values())
        meter = ProgressMeter('Dateien über rsync hochladen', total)
        transfer = RsyncProgress(meter)
        stage = '.dirschl-transfer-' + secrets.token_hex(16)
        staging = joined_path(destination,stage)
        command = self.command(SSH_BROWSER_DIRECTORY+'exec mkdir -m 700 "./$1"',destination,stage)
        run(self.options+[self.destination,command],timeout=30)
        try:
            with tempfile.NamedTemporaryFile() as manifest:
                for path in expected:
                    manifest.write(path.encode('utf-8') + b'\0')
                manifest.flush()
                run(['/usr/bin/rsync','-td','--from0','--files-from='+manifest.name,'--progress','--timeout=600',
                     '-e',shlex.join(self.options),'--rsync-path='+self.rsync_path(staging),'--',
                     str(source.path(directory)).rstrip('/')+'/',self.destination+':./'],
                    env={**os.environ,'LC_ALL':'C'},observe=transfer.observe)
            actual = {entry['path'][len(staging)+1:]:(entry['directory'],entry['size'])
                      for entry in self.listing(staging,recursive=True)}
            if actual != expected:
                raise BackupError('Die kopierten Dateien stimmen nicht mit der Quelle überein.')
            selected = ''.join(entries[0]['name']+'\n' for entries in pending).encode('utf-8')
            command = self.command(SSH_UPLOAD_PUBLISH,destination,stage)
            response = run(self.options+[self.destination,command],payload=selected,timeout=120)
            late_skipped = response.decode('utf-8').split('\0')
            if late_skipped.pop():
                raise BackupError('Der Server hat den Datei-Upload nicht vollständig bestätigt.')
            if len(late_skipped) < len(pending):
                server_upload_changed(destination)
        finally:
            command = self.command(SSH_BROWSER_DIRECTORY+'exec rm -rf "./$1"',destination,stage)
            with contextlib.suppress(BackupError,OSError,subprocess.TimeoutExpired):
                run(self.options+[self.destination,command],timeout=30)
        meter.update(total,force=True)
        count = len(pending) - len(late_skipped)
        result = {**copy_reply(count, skipped+late_skipped, manifests, self, destination, options, archive=archive),
                  'transferredBytes': total}
        return {**result, 'copiedCount': count} if report_count else result


def read_browser_listing(source):
    # Installed connectors return a JSON array. Decode one record at a time
    # so the size of the whole response does not limit the file browser.
    json_decoder = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder('utf-8')()
    buffered = ''
    offset = 0
    eof = False
    invalid = 'Der Connector hat keine gültige Ordnerliste geliefert.'

    def refill():
        nonlocal buffered, offset, eof
        if eof:
            return False
        block = source.read(32 * 1024)
        eof = not block
        buffered = buffered[offset:] + utf8.decode(block, final=eof)
        offset = 0
        return bool(block)

    def token():
        nonlocal offset
        while True:
            while offset < len(buffered):
                char = buffered[offset]
                if char not in ' \t\r\n':
                    return char
                offset += 1
            if not refill():
                return ''

    if token() != '[':
        raise BackupError(invalid)
    offset += 1
    if token() != ']':
        count = 0
        while True:
            if token() != '{':
                raise BackupError(invalid)
            while True:
                try:
                    record, end = json_decoder.raw_decode(buffered, offset)
                except json.JSONDecodeError as error:
                    if len(buffered) - offset >= 65536 or not refill():
                        raise BackupError(invalid) from error
                else:
                    if end - offset > 65536:
                        raise BackupError(invalid)
                    break
            count += 1
            if count > 500000:
                raise BackupError('Die Dateiliste enthält mehr als 500.000 Einträge.')
            offset = end
            yield record
            separator = token()
            if separator == ']':
                break
            if separator != ',':
                raise BackupError(invalid)
            offset += 1
    offset += 1
    if token():
        raise BackupError(invalid)


class DirectFileTree:
    def __init__(self, payload, *, need_modified=False):
        self.profile = payload['profile']
        if self.profile['transport'] not in ('https','ftps'):
            raise BackupError('Für diese Aktion wird ein direkter HTTPS-Connector benötigt.')
        self.key = direct_key(payload)
        self.need_modified = need_modified
        self.inventory = None

    def listing(self, directory):
        if self.inventory is None:
            with direct_response(self.profile,self.key,{'action':'listing','path':directory},
                                 compressed=True,allow_unknown_action=True) as response:
                if response.status == 200:
                    entries = []
                    paths = set()
                    with wordpress_body(response) as source:
                        for item in read_browser_listing(source):
                            entry = browser_entry(item.get('name'),directory,item.get('kind'),item.get('size'),item.get('modified'))
                            if entry['path'] in paths:
                                raise BackupError('Der Connector hat einen Eintrag in der Ordnerliste mehrfach geliefert.')
                            paths.add(entry['path'])
                            entries.append(entry)
                    if not self.need_modified or all(entry['directory'] or type(entry.get('modified')) is int for entry in entries):
                        return entries
            # Older Connectors include file timestamps only in the recursive inventory.
            self.inventory = {'': []}
            for kind,path,*metadata in direct_inventory(self.profile,self.key,set()):
                parent,_,name = path.rpartition('/')
                self.inventory[parent].append(browser_entry(name,parent,kind,*metadata))
                if kind == 'dir':
                    self.inventory[path] = []
        if directory not in self.inventory:
            raise BackupError(f'„{directory}“ ist kein verfügbarer Serverordner.')
        return self.inventory[directory]

    def download(self, scratch_folder, entries, staging):
        names = backup_name_key(staging)
        known = set()
        files = []
        queued = list(reversed(entries))
        while queued:
            entry = queued.pop()
            relative = manager_path(entry['path'])
            if entry['name'].startswith('.dirschl-transfer-'):
                raise BackupError(f'„{relative}“ ist ein temporärer Übertragungsordner.')
            key = names(relative)
            if key in known:
                raise BackupError(f'Das Ziel kann „{relative}“ und einen anderen ausgewählten Pfad nicht getrennt speichern.')
            known.add(key)
            output = staging / relative
            if entry['directory']:
                output.mkdir(exist_ok=True)
                queued.extend(reversed(self.listing(relative)))
            else:
                if type(entry.get('modified')) is not int:
                    raise BackupError('Der Server hat keinen gültigen Änderungszeitpunkt geliefert.')
                files.append((None,output,entry['size'],entry['modified']))
        direct_download(self.profile,self.key,staging,files,phase='Dateien über HTTPS laden',scratch_folder=scratch_folder)


def upload_source_stamp(info):
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def upload_batch_record(path, source, expected_size):
    with os.fdopen(os.open(source,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
            raise BackupError('Die Quelldatei hat sich seit der Auswahl geändert.')
        stamp = upload_source_stamp(info)
        data = file.read(expected_size + 1)
        if (len(data) != expected_size or stamp != upload_source_stamp(os.fstat(file.fileno()))
                or stamp != upload_source_stamp(source.lstat())):
            raise BackupError('Die Quelldatei hat sich während des Uploads geändert.')
    suffix = source.suffix.lower()
    compress = len(data) >= 1024 and suffix not in {
        '.jpg','.jpeg','.png','.webp','.avif','.gif','.mp4','.mov','.mp3','.woff2','.zip','.gz','.bz2','.xz','.7z','.rar',
    }
    packed = gzip.compress(data,compresslevel=3,mtime=0) if compress else data
    compressed = len(packed) < len(data)
    if not compressed:
        packed = data
    digest = hashlib.sha256(data).digest()
    metadata = {'path':path,'size':expected_size,'modified':int(info.st_mtime),'wire':len(packed),'gzip':compressed}
    header = json.dumps(metadata,ensure_ascii=False,separators=(',',':')).encode()
    return {'path':path,'size':expected_size,'sha256':digest.hex()}, (struct.pack('!I',len(header)) + header,packed,digest)


class DirectUploadTree(DirectFileTree):
    def __init__(self, payload, context, *, editing=False):
        super().__init__(payload,need_modified=editing)
        host, port, _, _ = direct_endpoint(self.profile)
        self.connection = context.enter_context(contextlib.closing(http.client.HTTPSConnection(host,port,timeout=120)))
        self.capabilities = direct_capabilities(self.profile,self.key,connection=self.connection)
        if self.capabilities.get('uploads') is not True:
            raise BackupError('HTTPS-Uploads sind für diesen Connector noch nicht freigegeben. Die Connector-Datei mit Upload-Freigabe exportieren und die Installation prüfen.')
        if editing and self.capabilities.get('edits') is not True:
            raise BackupError('Die Serverbearbeitung benötigt die aktuelle Connector-Datei mit Upload-Freigabe. Danach die Installation erneut prüfen.')

    def rename(self, source, target):
        if self.capabilities.get('renames') is not True:
            raise BackupError('Zum Umbenennen die aktuelle Connector-Datei mit Upload-Freigabe installieren.')
        with direct_response(self.profile,self.key,{'action':'rename','from':source,'to':target},connection=self.connection) as response:
            return json.loads(response.read(4096))

    def file_permissions(self, path, mode=None):
        if self.capabilities.get('permissions') is not True:
            raise BackupError('Für Berechtigungen ist die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe erforderlich.')
        job = {'action': 'permissions', 'path': path, 'permissions': mode}
        with direct_response(self.profile, self.key, job, connection=self.connection) as response:
            return server_permissions_result(json.loads(response.read(4096)))

    def relocate(self, paths, destination):
        if self.capabilities.get('relocates') is not True:
            raise BackupError('Zum Verschieben die aktuelle Connector-Datei mit Upload-Freigabe installieren.')
        with direct_response(self.profile,self.key,{'action':'relocate','paths':paths,'destination':destination},
                             connection=self.connection) as response:
            return json.loads(response.read(4096))

    def delete(self, paths):
        if self.capabilities.get('deletes') is not True:
            raise BackupError('Zum Löschen die aktuelle Connector-Datei mit Upload-Freigabe installieren.')
        with direct_response(self.profile,self.key,{'action':'delete','paths':paths},connection=self.connection) as response:
            return json.loads(response.read(4096))

    def remove_compared_core_file(self, path, expected):
        if self.capabilities.get('coreRemoval') is not True:
            raise BackupError('Zum geprüften Entfernen die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe installieren.')
        job = {'action': 'removeComparedCoreFile', 'path': path, 'sha256': expected}
        with direct_response(self.profile, self.key, job, connection=self.connection) as response:
            return json.loads(response.read(4096))

    def server_trash(self, profile, job):
        expected = hashlib.sha256(server_trash_base(profile).encode()).hexdigest()
        if self.capabilities.get('trashConfiguration') != expected:
            raise BackupError('Für diese Serverpapierkorb-Einstellung die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe installieren.')
        if (job['command'] in ('list','contents','manifest','purge') or job.get('policy')) and self.capabilities.get('trashBrowser') is not True:
            raise BackupError('Für die Papierkorbverwaltung die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe installieren.')
        automatic = self.capabilities.get('automaticTrash') is True
        if automatic and job['command'] in ('apply','redo') and not job.get('permanent'):
            configure_automatic_trash(profile,self.key,self.connection)

        def request(options):
            with direct_response(self.profile,self.key,{'action':'serverTrash',**options},connection=self.connection) as response:
                return json.load(response)

        result = request(job)
        if (automatic and self.capabilities.get('trashConfigurationFiles') is not True
            and job['command'] == 'plan' and not job.get('permanent')
            and result.get('error') == LEGACY_TRASH_CONFIGURATION_ERROR):
            result = request({**job,'permanent':True})
            if 'plan' in result:
                result['plan']['permanentFallback'] = True
        return result

    def trash_file_stream(self, profile, receipt, job, *, compressed):
        return direct_response(profile,self.key,{**job,'action':'trashFiles','receipt':receipt},compressed=compressed,
                               connection=self.connection)

    def create_directory(self, path):
        with direct_response(self.profile,self.key,{'action':'uploadDirectory','path':path},connection=self.connection) as response:
            reply = json.loads(response.read(4096))
        if not isinstance(reply,dict) or reply.get('status') not in ('created','exists'):
            raise BackupError('Der Connector hat den Zielordner nicht bestätigt.')
        return reply['status'] == 'created'

    def send_file(self, path, source, expected_size, report, *, expected=None):
        digest = hashlib.sha256()
        with os.fdopen(os.open(source,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
                raise BackupError('Die Quelldatei hat sich seit der Auswahl geändert.')
            stamp = upload_source_stamp(info)
            metadata = {'path':path,'size':info.st_size,'modified':int(info.st_mtime)}
            if expected is not None:
                metadata['expected'] = expected
            header = json.dumps(metadata,ensure_ascii=False).encode()

            def body():
                yield struct.pack('!I',len(header)) + header
                remaining = info.st_size
                while remaining:
                    block = file.read(min(65536,remaining))
                    if not block:
                        raise BackupError('Die Quelldatei wurde während des Uploads verkürzt.')
                    digest.update(block)
                    remaining -= len(block)
                    yield block
                    report(len(block))
                if upload_source_stamp(os.fstat(file.fileno())) != stamp or upload_source_stamp(source.lstat()) != stamp:
                    raise BackupError('Die Quelldatei hat sich während des Uploads geändert.')
                yield digest.digest()

            headers = {'Content-Type':DIRECT_EDIT_TYPE if expected is not None else DIRECT_UPLOAD_TYPE,
                       'Content-Length':str(4+len(header)+info.st_size+32)}
            with direct_request(self.profile,self.key,body(),headers,connection=self.connection,writing=True) as response:
                reply = json.loads(response.read(4096))
        return reply, digest.hexdigest()

    def upload(self, path, source, expected_size, report):
        reply, digest = self.send_file(path,source,expected_size,report)
        if reply == {'status':'exists'}:
            return False
        if reply != {'status':'created','sha256':digest}:
            raise BackupError('Der Connector hat die Prüfsumme der gespeicherten Datei nicht bestätigt.')
        return True

    def replace_edit(self, path, source, expected, digest):
        meter = ProgressMeter('Änderung über HTTPS speichern',source.stat().st_size)
        sent = 0

        def report(length):
            nonlocal sent
            sent += length
            meter.update(sent)

        reply, written = self.send_file(path,source,source.stat().st_size,report,expected=expected)
        if written != digest:
            raise BackupError('Die lokale Arbeitskopie hat sich während des Uploads geändert.')
        return check_edit_result(reply,digest)

    def send_batch(self, records):
        def body():
            for _, frames in records:
                yield from (frame for frame in frames if frame)
            yield struct.pack('!I',0)

        headers = {'Content-Type':DIRECT_UPLOAD_BATCH_TYPE,
                   'Content-Length':str(4+sum(len(frame) for _, frames in records for frame in frames))}
        with direct_request(self.profile,self.key,body(),headers,connection=self.connection,writing=True) as response:
            reply = json.loads(response.read(16384))
        statuses = reply.get('files') if isinstance(reply,dict) else None
        if not isinstance(statuses,list) or len(statuses) != len(records):
            raise BackupError('Der Connector hat den Datei-Upload nicht vollständig bestätigt.')
        results = []
        for result, (record, _) in zip(statuses,records):
            if result == {'status':'created','sha256':record['sha256']}:
                results.append('created')
            elif result in ({'status':'exists'},{'status':'failed'}):
                results.append(result['status'])
            else:
                raise BackupError('Der Connector hat die Prüfsumme der gespeicherten Datei nicht bestätigt.')
        return results

    def upload_batch(self, records):
        try:
            return self.send_batch(records)
        except DirectUploadLimit:
            if len(records) == 1:
                raise
            middle = len(records)//2
            return self.upload_batch(records[:middle]) + self.upload_batch(records[middle:])
        except (OSError,ValueError,http.client.HTTPException):
            # A lost reply can follow a successful publish. Check the stored bytes before retrying.
            self.connection.close()
            with direct_response(self.profile,self.key,{'action':'uploadStatus','files':[record for record, _ in records]},
                                 connection=self.connection) as response:
                reply = json.loads(response.read(4096))
            statuses = reply.get('files') if isinstance(reply,dict) else None
            if not isinstance(statuses,list) or len(statuses) != len(records) or any(
                    status not in ('missing','matched','exists') for status in statuses):
                raise BackupError('Der Connector hat den Stand der Übertragung nicht bestätigt.')
            missing = [record for record,status in zip(records,statuses) if status == 'missing']
            retry = iter(self.send_batch(missing) if missing else [])
            return ['created' if status == 'matched' else next(retry) if status == 'missing' else 'exists'
                    for status in statuses]

    def copy_jobs(self, jobs, *, options_by_job=None):
        total = sum(item['size'] or 0 for _,_,manifests,_,_ in jobs for entries in manifests for item in entries)
        meter = ProgressMeter('Dateien über HTTPS hochladen', total)
        sent = pending_bytes = 0
        existing = {}
        checked_directories = set()
        pending = []
        outcomes = {}
        batching = self.capabilities.get('uploadBatches') is True

        def report(length):
            nonlocal sent
            sent += length
            meter.update(sent,total=total)

        def finish_batch():
            nonlocal pending_bytes, total
            if not pending:
                return
            try:
                results = self.upload_batch([record for _,record in pending])
            except UPLOAD_IO_ERRORS as error:
                for outcome,(record,_) in pending:
                    outcome.setdefault('failed',(record['path'],str(error)))
            else:
                changed = set()
                for result,(outcome,(record,_)) in zip(results,pending):
                    path = record['path']
                    if result == 'failed':
                        outcome.setdefault('failed',(path,'Schreibrechte prüfen.'))
                        continue
                    if result == 'created':
                        report(record['size'])
                        outcome['count'] += 1
                        parent = path.rpartition('/')[0]
                        changed.add(parent)
                        if parent in existing:
                            existing[parent].add(path)
                    else:
                        outcome['skipped'].append(path)
                        total -= record['size']
                server_upload_changed(*changed)
            finally:
                pending.clear()
                pending_bytes = 0

        for job_id, source, manifests, destination, archive in jobs:
            outcome = {'count':0,'skipped':[]}
            outcomes[job_id] = outcome
            if destination not in checked_directories:
                try:
                    require_directory(self,destination)
                    checked_directories.add(destination)
                except UPLOAD_IO_ERRORS as error:
                    outcome['failed'] = (destination,str(error))
                    continue
            for entries in manifests:
                first = entries[0]
                prefix = joined_path(destination,first['name'])
                path = prefix
                try:
                    for item in entries:
                        path = manager_path(prefix + item['path'][len(first['path']):])
                        small = batching and not item['directory'] and item['size'] <= UPLOAD_BATCH_FILE_BYTES
                        if small:
                            if len(pending) >= UPLOAD_BATCH_FILES or pending_bytes + item['size'] > UPLOAD_BATCH_BYTES:
                                finish_batch()
                            if 'failed' in outcome:
                                break
                            pending.append((outcome,upload_batch_record(path,source.path(item['path']),item['size'])))
                            pending_bytes += item['size']
                            continue
                        finish_batch()
                        if 'failed' in outcome:
                            break
                        if item['directory']:
                            ask_on_existing = item is first and (options_by_job or {}).get(job_id) \
                                and options_by_job[job_id].get('reportFileConflicts')
                            if ask_on_existing and tree_occupied(self, path):
                                outcome['skipped'].append(path)
                                break
                            created = self.create_directory(path)
                            if created:
                                outcome['count'] += 1
                                server_upload_changed(path.rpartition('/')[0])
                            elif ask_on_existing:
                                outcome['skipped'].append(path)
                                break
                            continue
                        parent = path.rpartition('/')[0]
                        if parent not in existing:
                            existing[parent] = {entry['path'] for entry in self.listing(parent)}
                        if path in existing[parent]:
                            outcome['skipped'].append(path)
                            total -= item['size']
                        elif not self.upload(path,source.path(item['path']),item['size'],report):
                            outcome['skipped'].append(path)
                        else:
                            outcome['count'] += 1
                            existing[parent].add(path)
                            server_upload_changed(parent)
                except UPLOAD_IO_ERRORS as error:
                    outcome.setdefault('failed',(path,str(error)))
                if 'failed' in outcome:
                    break
        finish_batch()
        meter.update(sent,total=sent,force=True)
        replies = {}
        for job_id, _, manifests, destination, archive in jobs:
            outcome = outcomes[job_id]
            count = outcome['count']
            if 'failed' in outcome:
                path, error = outcome['failed']
                replies[job_id] = {'error':f'HTTPS-Upload bei „{path}“ unterbrochen. {count} Einträge erstellt. {error}'}
            else:
                replies[job_id] = copy_reply(count, outcome['skipped'], manifests, self, destination,
                                             (options_by_job or {}).get(job_id), archive=archive, full_paths=True)
        return replies,sent

    def copy(self, source, manifests, destination, *, archive=False, options=None):
        replies, sent = self.copy_jobs([(None,source,manifests,destination,archive)], options_by_job={None: options})
        reply = replies[None]
        if 'error' in reply:
            raise BackupError(reply['error'])
        return {**reply,'transferredBytes':sent}


DIRECT_CONNECTOR_NAME = re.compile(r'dirschl-backup-[a-f0-9]{32}(?:-[a-f0-9]{24})?\.php')


def manager_name(name):
    if (not isinstance(name,str) or not name or '/' in name or name in ('.','..')
        or '\\' in name or name.startswith('.dirschl-transfer-') or any(ord(char)<32 or ord(char)==127 for char in name)
        or name == SERVER_TRASH_NAME or DIRECT_CONNECTOR_NAME.fullmatch(name)):
        raise BackupError('Ungültiger oder geschützter Datei- oder Ordnername.')
    return name


def open_cloud_tree(payload):
    from cloud_files import S3Tree, WebDAVTree

    def valid_name(name, strict=True):
        try:
            manager_name(name).encode('utf-8')
            return True
        except (BackupError, UnicodeError):
            if strict:
                raise
            return False

    profile = payload['profile']
    tree = WebDAVTree if profile['transport'] == 'webdav' else S3Tree
    return tree(profile, payload.get('cloudSecret') or '', browser_entry, valid_name)


def manager_path(path, *, allow_root=False):
    if path == '' and allow_root:
        return path
    relative_path(path)
    for name in path.split('/'):
        manager_name(name)
    return path


def joined_path(parent, name):
    return f'{parent}/{name}' if parent else name


def browsable_folder_name(name):
    try:
        name.encode('utf-8')
        manager_name(name)
    except (BackupError, UnicodeError):
        return False
    return True


def local_folder_hints(tree, paths):
    found = set()
    for path in paths:
        try:
            with os.scandir(tree.path(path)) as entries:
                if any(entry.is_dir(follow_symlinks=False) and browsable_folder_name(entry.name) for entry in entries):
                    found.add(path)
        except (OSError, BackupError):
            continue
    return found


def direct_folder_hints(payload, paths):
    profile, key = payload['profile'], direct_key(payload)
    found = set()
    batch_supported = True
    host, port, _, _ = direct_endpoint(profile)
    with contextlib.closing(http.client.HTTPSConnection(host, port, timeout=10)) as connection:
        for offset in range(0, len(paths), 128):
            batch = paths[offset:offset + 128]
            if batch_supported:
                with direct_response(profile, key, {'action':'folderHints', 'paths':batch},
                                     allow_unknown_action=True, connection=connection) as response:
                    batch_supported = response.status == 200
                    body = response.read(256 * 1024)
                    result = json.loads(body) if batch_supported else None
                if batch_supported:
                    folders = result.get('folders') if isinstance(result, dict) else None
                    if not isinstance(folders, list) or any(not isinstance(path, str) or path not in batch for path in folders):
                        raise BackupError('Der Connector hat keine gültige Ordnerliste geliefert.')
                    found.update(folders)
                    continue
            for path in batch:
                try:
                    names = direct_folder_names(profile, key, path, connection=connection)
                except DirectSourceConflict:
                    continue
                if any(browsable_folder_name(name) for name in names):
                    found.add(path)
    return found


def folder_hints(payload, options, directory):
    paths = list(dict.fromkeys(manager_path(path) for path in options.get('paths', [])))
    if any(path.rpartition('/')[0] != directory for path in paths):
        raise BackupError('Die Ordnerliste enthält einen ungültigen Ordnernamen.')
    if not paths:
        return {'subfolderPaths': []}

    profile = payload['profile']
    side, transport = options['side'], profile['transport']
    if side == 'local':
        found = local_folder_hints(LocalFileTree(options.get('localRoot')), paths)
    elif side == 'archive':
        root, legacy = profile_storage(payload)
        source, command = snapshot_source(payload, root, legacy, payload.get('snapshot') or '')
        if source is not None:
            site = source / 'site'
            found = local_folder_hints(LocalFileTree(site), paths) if site.resolve(strict=True) == site else set()
        else:
            args, env = command
            wanted = set(paths)
            found = set()

            def observe(line):
                item = json.loads(line)
                path = item.get('path', '')
                if item.get('type') == 'dir' and path.startswith('/site/'):
                    parent, _, name = path[6:].rpartition('/')
                    if parent in wanted and browsable_folder_name(name):
                        found.add(parent)

            for offset in range(0, len(paths), 128):
                selectors = ['/site/' + path for path in paths[offset:offset + 128]]
                run(args + ['ls', '--json', payload['snapshot'], *selectors], env=env, timeout=20, observe=observe)
    elif transport == 'ssh':
        tree = SSHFileTree(profile)
        script = SSH_BROWSER_DIRECTORY + 'exec find . -mindepth 2 -maxdepth 2 -type d -print0'
        output = run(tree.options + [tree.destination, tree.command(script, directory)], timeout=20)
        wanted = set(paths)
        found = set()
        for raw in output.split(b'\0'):
            if raw.startswith(b'./'):
                parent, _, name = raw[2:].decode('utf-8', 'surrogateescape').rpartition('/')
                relative = joined_path(directory, parent)
                if relative in wanted and browsable_folder_name(name):
                    found.add(relative)
    elif transport == 'sftp':
        from sftp_client import SFTPError

        found = set()
        with sftp_tree(profile, payload.get('sftpPassword') or '') as tree:
            for path in paths:
                try:
                    with contextlib.closing(tree.client.listing(tree.directory(path))) as entries:
                        if any(mode is not None and stat.S_ISDIR(mode) and browsable_folder_name(name)
                               for name, (_, mode, _) in entries):
                            found.add(path)
                except SFTPError as error:
                    if error.status not in (2, 3):
                        raise
    elif transport in CLOUD_TRANSPORTS:
        with contextlib.closing(open_cloud_tree(payload)) as tree:
            found = {path for path in paths if any(entry['directory'] for entry in tree.listing(path))}
    elif transport == 'https' or (transport == 'ftps' and profile.get('directConnectorIdentity')):
        found = direct_folder_hints(payload, paths)
    elif transport == 'ftps':
        found = set()
        with contextlib.closing(open_ftps(profile, payload.get('ftpPassword', ''), timeout=10)) as ftp:
            tree = FTPSFileTree(ftp, site_root(profile))
            for path in paths:
                try:
                    if any(facts.get('type', '').lower() == 'dir' and not facts.get('unix.slink') and browsable_folder_name(name)
                           for name, facts in ftp.mlsd(tree.path(path), facts=['type'])):
                        found.add(path)
                except ftplib.error_perm:
                    continue
    else:
        found = set()
    return {'subfolderPaths': sorted(found)}


def file_digest(path):
    digest=hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(65536), b''):
            digest.update(block)
    return digest.digest()


class LocalFileTree:
    def __init__(self, root, protected=()):
        if not root:
            raise BackupError('Bitte zuerst einen Ordner auf dem Mac auswählen.')
        self.root=Path(root).expanduser().resolve(strict=True)
        self.protected=protected
        if not self.root.is_dir():
            raise BackupError('Der lokale Ordner ist nicht verfügbar.')

    def path(self, relative):
        target=self.root/relative
        if target.resolve()!=target and any(
                item.is_symlink() for item in (target,*target.parents) if item != self.root and self.root in item.parents):
            raise BackupError('Symbolische Links können hier nicht bearbeitet werden.')
        return target

    def entry(self, relative):
        target = self.path(relative)
        try:
            info = target.lstat()
        except (FileNotFoundError,NotADirectoryError):
            return None
        directory, _, name = relative.rpartition('/')
        if stat.S_ISDIR(info.st_mode):
            return browser_entry(name,directory,'dir',modified=info.st_mtime)
        if stat.S_ISREG(info.st_mode):
            return browser_entry(name,directory,'file',info.st_size,info.st_mtime)
        return None

    def mutable_path(self, relative):
        target = self.path(relative)
        require_outside_backups(target, self.protected)
        return target

    def listing(self, directory, *, strict=False):
        with os.scandir(self.path(directory)) as files:
            entries=[]
            for item in files:
                if item.is_symlink() or item.name.startswith('.dirschl-transfer-'):
                    if strict:
                        raise BackupError(f'„{item.name}“ im gewählten Ordner kann nicht übertragen oder gelöscht werden.')
                    continue
                try:
                    manager_name(item.name)
                except BackupError:
                    if strict:
                        raise
                    continue
                kind='dir' if item.is_dir(follow_symlinks=False) else 'file' if item.is_file(follow_symlinks=False) else None
                if kind:
                    info=item.stat(follow_symlinks=False)
                    entries.append(browser_entry(item.name,directory,kind,info.st_size,info.st_mtime))
                elif strict:
                    raise BackupError(f'„{item.name}“ ist keine reguläre Datei.')
            return entries

    def mkdir(self, path):
        self.mutable_path(path).mkdir()

    def move(self, old, new):
        self.mutable_path(old).rename(self.mutable_path(new))

    def remove(self, path, directory):
        target=self.mutable_path(path)
        if directory:
            target.rmdir()
        else:
            target.unlink()

    @contextlib.contextmanager
    def read(self, record, scratch, report):
        path=self.path(record['path'])
        report(0)
        yield path

    def write(self, dest, source, report):
        target=self.mutable_path(dest)
        with source.open('rb') as file, target.open('xb') as saved:
            for block in iter(lambda: file.read(65536),b''):
                saved.write(block)
                report(len(block))
        if file_digest(source)!=file_digest(target):
            raise BackupError('Die kopierte Datei stimmt nicht mit der Quelle überein.')
        source_stat=source.stat()
        os.utime(target,(source_stat.st_atime,source_stat.st_mtime))


class FTPSFileTree:
    def __init__(self, ftp, root):
        self.ftp=ftp
        self.root=root.rstrip('/')

    def path(self, relative):
        return f'{self.root}/{relative}' if relative else self.root or '/'

    def listing(self, directory, *, strict=False):
        entries=[]
        for name,facts in self.ftp.mlsd(self.path(directory), facts=['type','size','modify']):
            kind=facts.get('type','').lower()
            if kind in ('cdir','pdir'):
                continue
            if name == SERVER_TRASH_NAME and not strict:
                continue
            if kind not in ('dir','file') or facts.get('unix.slink') or name.startswith('.dirschl-transfer-'):
                if strict:
                    raise BackupError(f'„{name}“ im gewählten Serverordner kann nicht übertragen oder gelöscht werden.')
                continue
            try:
                manager_name(name)
            except BackupError:
                if strict:
                    raise
                continue
            size=int(facts['size']) if kind=='file' and facts.get('size','').isdigit() else None
            if kind=='file' and size is None:
                if strict:
                    raise BackupError(f'Die Größe von „{name}“ ist auf dem Server nicht verfügbar.')
                continue
            entry=browser_entry(name,directory,kind,size,ftps_modified(facts))
            if facts.get('unique'):
                entry['identity']=facts['unique']
            entries.append(entry)
        return entries

    def mkdir(self, path):
        self.ftp.mkd(self.path(path))

    def create_file(self, directory, name, empty):
        target = self.path(joined_path(directory, name))
        def occupied():
            listing = self.ftp.mlsd(self.path(directory), facts=['type','size','modify'])
            return any(existing == name for existing, _ in listing)

        if occupied():
            return False
        staging = joined_path(directory, '.dirschl-transfer-' + secrets.token_hex(16))
        published = False
        try:
            self.write(staging, empty, lambda _: None)
            if occupied():
                return False
            self.ftp.rename(self.path(staging), target)
            published = True
            return True
        finally:
            if not published:
                with contextlib.suppress(ftplib.Error, OSError):
                    self.ftp.delete(self.path(staging))

    def move(self, old, new):
        self.ftp.rename(self.path(old),self.path(new))

    def remove(self, path, directory):
        command=self.ftp.rmd if directory else self.ftp.delete
        command(self.path(path))

    @contextlib.contextmanager
    def read(self, record, scratch, report):
        temporary=tempfile.NamedTemporaryFile(prefix='download-',dir=scratch,delete=False)
        path=Path(temporary.name)
        try:
            with temporary:
                digest=hashlib.sha256()
                def receive(data):
                    temporary.write(data)
                    digest.update(data)
                    report(len(data))
                self.ftp.retrbinary('RETR '+self.path(record['path']),receive,blocksize=65536)
                if temporary.tell()!=record['size']:
                    raise BackupError('Die Größe der heruntergeladenen Datei hat sich geändert.')
            if file_digest(path)!=digest.digest() or tree_entry(self,record['path'])!=record:
                raise BackupError(f'„{record["name"]}“ hat sich während des Downloads geändert.')
            if record.get('modified') is not None:
                os.utime(path,(record['modified'],record['modified']))
            yield path
        finally:
            path.unlink(missing_ok=True)

    def write(self, dest, source, report):
        with source.open('rb') as file:
            digest=hashlib.sha256()
            def sent(data):
                digest.update(data)
                report(len(data))
            self.ftp.storbinary('STOR '+self.path(dest),file,blocksize=65536,callback=sent)
        remote=hashlib.sha256()
        self.ftp.retrbinary('RETR '+self.path(dest),remote.update,blocksize=65536)
        if remote.digest()!=digest.digest() or file_digest(source)!=digest.digest():
            raise BackupError('Die hochgeladene Datei stimmt nicht mit der Quelle überein.')


def open_sftp(profile, password=''):
    from sftp_client import SFTPClient

    ssh, destination = ssh_settings(profile, password_auth=bool(password))
    return SFTPClient(ssh + ['-T', '-s', destination, 'sftp'], password=password)


@contextlib.contextmanager
def sftp_tree(profile, password=''):
    with contextlib.closing(open_sftp(profile, password)) as client:
        yield SFTPFileTree(client, client.realpath(site_root(profile)))


class SFTPFileTree:
    def __init__(self, client, root):
        self.client = client
        self.root = root.rstrip('/')

    def path(self, relative):
        return f'{self.root}/{relative}' if relative else self.root or '/'

    def directory(self, relative):
        path = self.path(relative)
        if self.client.realpath(path) != path:
            raise BackupError('Symbolische Serverordner können über SFTP nicht geöffnet werden.')
        return path

    def entry(self, path):
        parent, _, name = path.rpartition('/')
        self.directory(parent)
        attributes = self.client.attributes(self.path(path))
        return self.browser_item(name, parent, attributes) if attributes is not None else None

    def file_permissions(self, path, mode=None):
        self.directory(path.rpartition('/')[0])
        target = self.path(path)
        current = self.client.attributes(target)
        if not current or current[1] is None or not (stat.S_ISDIR(current[1]) or stat.S_ISREG(current[1])):
            raise BackupError('Die Quelle ist nicht mehr verfügbar.')
        if mode is not None:
            if b'lsetstat@openssh.com' not in self.client.extensions:
                raise BackupError('Der SFTP-Server unterstützt das Ändern der Berechtigungen für diesen Zugang nicht.')
            self.client.set_permissions(target, (current[1] & 0o7000) | mode)
            current = self.client.attributes(target)
            if not current or current[1] is None or current[1] & 0o777 != mode:
                raise BackupError('Der Server hat die Berechtigungen nicht bestätigt.')
        return current[1] & 0o777

    def replace_edit(self, path, source, expected, digest):
        if b'posix-rename@openssh.com' not in self.client.extensions:
            raise BackupError('Der SFTP-Server unterstützt keinen sicheren Austausch bearbeiteter Dateien.')
        folder = path.rpartition('/')[0]
        target = self.path(path)
        pending = joined_path(folder, '.dirschl-transfer-' + uuid.uuid4().hex)
        remote_pending = self.path(pending)
        try:
            self.write(pending, source, lambda _: None)
            current = self.entry(path)
            if current is None or current['directory']:
                return False
            with self.read(current, source.parent, lambda _: None) as original:
                if file_digest(original).hex() != expected:
                    return False
            mode = self.client.attributes(target)
            if mode is None or not self.client.matches(mode, current['size'], current.get('modified')):
                return False
            if b'lsetstat@openssh.com' not in self.client.extensions:
                raise BackupError('Der SFTP-Server unterstützt das Ändern der Berechtigungen für diesen Zugang nicht.')
            self.client.set_permissions(remote_pending, mode[1] & 0o777)
            self.client.replace(remote_pending, target)
            return True
        finally:
            with contextlib.suppress(OSError):
                self.client.remove(remote_pending, False)

    @staticmethod
    def browser_item(name, directory, attributes):
        size, mode, modified = attributes
        if mode is None or name == SERVER_TRASH_NAME or name.startswith('.dirschl-transfer-') or DIRECT_CONNECTOR_NAME.fullmatch(name):
            return None
        if stat.S_ISDIR(mode):
            return browser_entry(name, directory, 'dir', None, modified)
        if stat.S_ISREG(mode) and size is not None:
            return browser_entry(name, directory, 'file', size, modified)
        return None

    def listing(self, directory, *, strict=False):
        return self.decode_listing(directory, self.client.listing(self.directory(directory)), strict=strict)

    def backup_listings(self, directories):
        paths = [self.path(directory) for directory in directories]
        if self.client.realpaths(paths) != paths:
            raise BackupError('Ein Serverordner hat sich während der SFTP-Dateilistenprüfung geändert.')
        for directory, rows in zip(directories, self.client.listings(paths)):
            yield directory, self.decode_listing(directory, rows, backup=True)

    def decode_listing(self, directory, rows, *, strict=False, backup=False):
        entries = []
        for name, attributes in rows:
            if name in ('.', '..'):
                continue
            if name == SERVER_TRASH_NAME or name.startswith('.dirschl-transfer-') or DIRECT_CONNECTOR_NAME.fullmatch(name):
                if strict:
                    raise BackupError(f'„{name}“ im SFTP-Ordner ist für die App reserviert.')
                continue
            try:
                name.encode('utf-8')
                manager_name(name)
                entry = self.browser_item(name, directory, attributes)
            except (BackupError, UnicodeError) as error:
                if strict or backup:
                    raise BackupError('Der SFTP-Ordner enthält einen Dateinamen, der nicht übernommen werden kann.') from error
                continue
            if entry is not None:
                entries.append(entry)
            elif strict:
                raise BackupError(f'„{name}“ im SFTP-Ordner kann nicht übertragen oder gelöscht werden.')
            elif backup and (attributes[1] is None or (stat.S_ISREG(attributes[1]) and attributes[0] is None)):
                raise BackupError(f'Für „{name}“ fehlen SFTP-Dateiattribute.')
        return entries

    def mkdir(self, path):
        self.directory(path.rpartition('/')[0])
        self.client.mkdir(self.path(path))

    def move(self, old, new):
        self.directory(old.rpartition('/')[0])
        self.directory(new.rpartition('/')[0])
        self.client.rename(self.path(old), self.path(new))

    def remove(self, path, directory):
        self.directory(path.rpartition('/')[0])
        self.client.remove(self.path(path), directory)

    @contextlib.contextmanager
    def read(self, record, scratch, report):
        relative = record['path']
        self.directory(relative.rpartition('/')[0])
        temporary = tempfile.NamedTemporaryFile(prefix='sftp-', dir=scratch, delete=False)
        output = Path(temporary.name)
        try:
            with temporary:
                self.client.download(self.path(relative), temporary, record['size'], record.get('modified'), report)
            if not self.client.matches(self.client.attributes(self.path(relative)), record['size'], record.get('modified')):
                raise BackupError('Die SFTP-Datei hat sich während des Downloads geändert.')
            if record.get('modified') is not None:
                os.utime(output, (record['modified'], record['modified']))
            yield output
        finally:
            output.unlink(missing_ok=True)

    def write(self, dest, source, report):
        self.directory(dest.rpartition('/')[0])
        remote = self.path(dest)
        info = source.stat()
        times = tuple(int(value) for value in (info.st_atime, info.st_mtime))
        valid_times = times if all(0 <= value <= 0xffffffff for value in times) else None
        with source.open('rb') as file:
            self.client.upload(remote, file, valid_times, report)
        with tempfile.TemporaryFile() as verified:
            self.client.download(remote, verified, info.st_size, None, lambda _: None)
            verified.seek(0)
            digest = hashlib.sha256()
            for block in iter(lambda: verified.read(1024 * 1024), b''):
                digest.update(block)
            if digest.digest() != file_digest(source):
                raise BackupError('Die hochgeladene Datei stimmt nicht mit der Quelle überein.')


def sftp_downloads(profile, root, downloads, scratch, *, password=''):
    if not downloads:
        return
    total = sum(size for _, _, size, _ in downloads)
    meter = ProgressMeter('Dateien über SFTP laden', total)
    workers = min(4, len(downloads))
    stopped = threading.Event()
    lock = threading.Lock()
    received = 0

    def report(count):
        nonlocal received
        if stopped.is_set():
            raise BackupPaused()
        with lock:
            received += count
            meter.update(received)

    def publish(target, modified, write):
        temporary = tempfile.NamedTemporaryFile(prefix='sftp-', dir=scratch, delete=False)
        pending = Path(temporary.name)
        try:
            with temporary:
                write(temporary)
            if modified is not None:
                os.utime(pending, (modified, modified))
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)

    def transfer(items):
        with contextlib.closing(open_sftp(profile, password)) as client:
            small = [item for item in items if item[2] <= client.block_size]
            for start in range(0, len(small), client.small_file_batch):
                if stopped.is_set():
                    return
                group = small[start:start+client.small_file_batch]
                blocks = client.download_small([(root + relative, size, modified) for relative, _, size, modified in group])
                for (_, target, _, modified), data in zip(group, blocks):
                    report(len(data))
                    publish(target, modified, lambda stream: stream.write(data))

            def download(stream):
                client.download(remote, stream, size, modified, report)
                if not client.matches(client.attributes(remote), size, modified):
                    raise BackupError(f'„{target.name}“ hat sich während des SFTP-Downloads geändert.')

            for relative, target, size, modified in items:
                if stopped.is_set():
                    return
                if size > client.block_size:
                    remote = root + relative
                    publish(target, modified, download)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(transfer, downloads[index::workers]) for index in range(workers)]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            stopped.set()
            raise
    meter.update(received, force=True)


def tree_entry(tree, path):
    if isinstance(tree,(LocalFileTree,SFTPFileTree)):
        return tree.entry(path)
    return next((item for item in tree.listing(path.rpartition('/')[0]) if item['path']==path),None)


def tree_occupied(tree, path):
    return tree.path(path).exists() if isinstance(tree,LocalFileTree) else tree_entry(tree,path) is not None


def require_directory(tree, directory):
    if isinstance(tree,LocalFileTree):
        if not tree.path(directory).is_dir():
            raise BackupError(f'„{directory}“ ist kein verfügbarer Ordner.')
        return
    base=''
    for name in directory.split('/') if directory else ():
        base=joined_path(base,name)
        item=tree_entry(tree,base)
        if item is None or not item['directory']:
            raise BackupError(f'„{base}“ ist kein verfügbarer Ordner.')


def scan_tree(tree, emit, root=''):
    pending = [root]
    unavailable = False
    while pending:
        directory = pending.pop()
        try:
            entries = tree.listing(directory)
        except (PermissionError, FileNotFoundError, ftplib.error_perm):
            if directory == root:
                raise
            unavailable = True
            continue
        for entry in entries:
            emit(entry)
            if entry['directory']:
                pending.append(entry['path'])
    if unavailable:
        raise BackupError('Einige Ordner konnten nicht durchsucht werden.')


def stream_search(scan):
    batch = []
    count = 0
    last_flush = time.monotonic()

    def flush():
        nonlocal last_flush
        if batch:
            print(json.dumps({'entryBatch': batch}, ensure_ascii=False), flush=True)
            batch.clear()
            last_flush = time.monotonic()

    def emit(entry):
        nonlocal count
        batch.append(entry)
        count += 1
        if len(batch) >= 1024 or time.monotonic() - last_flush >= 0.15:
            flush()

    try:
        scan(emit)
    finally:
        flush()
    return {'entries': [], 'entryCount': count}


def search_server(payload, emit, directory=''):
    profile = payload['profile']
    transport = profile['transport']
    if transport == 'ssh':
        for entry in SSHFileTree(profile).listing(directory, recursive=True):
            emit(entry)
    elif transport == 'sftp':
        with sftp_tree(profile, payload.get('sftpPassword') or '') as tree:
            scan_tree(tree, emit, directory)
    elif transport in CLOUD_TRANSPORTS:
        with contextlib.closing(open_cloud_tree(payload)) as tree:
            scan_tree(tree, emit, directory)
    elif transport == 'https' or (transport == 'ftps' and profile.get('directConnectorIdentity')):
        prefix = directory + '/' if directory else ''
        for kind, path, *metadata in iter_direct_inventory(profile, direct_key(payload), ()):
            if not path.startswith(prefix):
                continue
            parent, _, name = path.rpartition('/')
            if not any(part == SERVER_TRASH_NAME or part.startswith('.dirschl-transfer-') for part in path.split('/')):
                emit(browser_entry(name, parent, kind, *metadata))
    elif transport == 'ftps':
        with contextlib.closing(open_ftps(profile, payload.get('ftpPassword', ''))) as ftp:
            scan_tree(FTPSFileTree(ftp, site_root(profile)), emit, directory)
    else:
        raise BackupError('Unbekannte Dateiseite.')


def tree_manifest(tree, path):
    item=tree_entry(tree,path)
    if item is None:
        raise BackupError(f'„{path}“ ist nicht verfügbar.')
    entries=[item]
    queued=[item] if item['directory'] else []
    while queued:
        folder=queued.pop()
        children=tree.listing(folder['path'],strict=True)
        entries.extend(children)
        queued.extend(item for item in children if item['directory'])
    return entries


def remove_tree(tree, entries):
    for item in reversed(entries):
        tree.remove(item['path'],item['directory'])


def manager_copy(source, target, manifests, destination, move, receipts=None, *, report_conflicts=False):
    if getattr(target, 'protocol', None) == 's3':
        if move:
            raise BackupError('S3 unterstützt hier nur das Kopieren.')
        return copy_to_s3(source, target, manifests, destination, report_conflicts=report_conflicts)
    completed=[]
    skipped=[]
    pending_groups=[]
    for entries in manifests:
        final=joined_path(destination,entries[0]['name'])
        if tree_occupied(target,final):
            skipped.append(entries[0]['name'])
        else:
            if isinstance(target,LocalFileTree):
                target.mutable_path(final)
            if move and isinstance(source,LocalFileTree):
                source.mutable_path(entries[0]['path'])
            pending_groups.append((entries,final))
    total=sum(item['size'] or 0 for entries,_ in pending_groups for item in entries)
    meter=ProgressMeter('Dateien verschieben' if move else 'Dateien übertragen',total)
    sent=0
    def report(count):
        nonlocal sent
        sent+=count
        meter.update(sent)
    with tempfile.TemporaryDirectory(prefix='dirschl-transfer-') as scratch:
        for entries,final in pending_groups:
            first=entries[0]
            staging=joined_path(destination,'.dirschl-transfer-'+secrets.token_hex(16))
            if tree_occupied(target,final):
                skipped.append(first['name'])
                continue
            pending=[]
            published=False
            try:
                for item in entries:
                    output=staging+item['path'][len(first['path']):]
                    pending.append((output,item['directory']))
                    if item['directory']:
                        target.mkdir(output)
                    else:
                        is_remote_source = isinstance(source,(FTPSFileTree,SFTPFileTree)) or getattr(source, 'protocol', None) in CLOUD_TRANSPORTS
                        with source.read(item,scratch,report if is_remote_source else lambda _:None) as file:
                            target.write(output,file,report if not is_remote_source else lambda _:None)
                if tree_occupied(target,final):
                    skipped.append(first['name'])
                    continue
                target.move(staging,final)
                published=True
                if isinstance(target,(FTPSFileTree,SFTPFileTree)) or getattr(target, 'protocol', None) in CLOUD_TRANSPORTS:
                    server_upload_changed(destination)
            finally:
                if not published:
                    for path,directory in reversed(pending):
                        with contextlib.suppress(OSError,ftplib.Error,BackupError):
                            target.remove(path,directory)
            completed.append(entries)
    if move:
        for entries in completed:
            if sorted(tree_manifest(source,entries[0]['path']),key=lambda item:item['path']) != sorted(entries,key=lambda item:item['path']):
                raise BackupError('Die Kopien wurden erstellt. Eine Quelle hat sich geändert und wurde beibehalten.')
        for entries in completed:
            remove_tree(source,entries)
            if receipts is not None:
                first = entries[0]
                receipts.append((first['path'],joined_path(destination,first['name'])))
    meter.update(sent,total=sent,force=True)
    return len(completed), skipped


def copy_to_s3(source, target, manifests, destination, *, report_conflicts=False):
    total = sum(item['size'] or 0 for entries in manifests for item in entries)
    meter = ProgressMeter('Dateien übertragen', total)
    sent = 0
    children = {}
    skipped = []
    completed = 0

    def report(count):
        nonlocal sent
        sent += count
        meter.update(sent)

    with tempfile.TemporaryDirectory(prefix='dirschl-s3-upload-') as scratch:
        for entries in manifests:
            first = entries[0]
            origin = first['path'].rpartition('/')[0]
            offset = len(origin) + 1 if origin else 0
            changed = False
            for item in entries:
                path = joined_path(destination, item['path'][offset:])
                parent, _, name = path.rpartition('/')
                if parent not in children:
                    children[parent] = {child['name']: child['directory'] for child in target.listing(parent)}
                siblings = children[parent]
                if name in siblings:
                    if report_conflicts and (item is first or siblings[name] != item['directory']):
                        skipped.append(path)
                        if item is first:
                            break
                        continue
                    if siblings[name] != item['directory']:
                        raise BackupError(f'„{path}“ ist am Ziel ein anderer Eintragstyp.')
                    if not item['directory']:
                        skipped.append(path)
                    continue
                if item['directory']:
                    target.mkdir(path)
                else:
                    with source.read(item, scratch, lambda _: None) as local:
                        target.write(path, local, report)
                siblings[name] = item['directory']
                changed = True
                server_upload_changed(destination)
            completed += int(changed)
    meter.update(sent,total=sent,force=True)
    return completed, skipped


def manager_copy_reply(count, skipped, *, move=False, archive=False):
    amount = '1 Eintrag' if count == 1 else f'{count} Einträge'
    action = 'verschoben' if move else 'aus der Sicherung auf den Server kopiert' if archive else 'kopiert'
    message = f'{amount} {action}.'
    if skipped:
        names = ', '.join(f'„{name}“' for name in skipped[:3])
        more = f' und {len(skipped)-3} weitere' if len(skipped)>3 else ''
        message += f' Übersprungen, weil am Ziel vorhanden: {names}{more}.'
    return {'message':message}


def copy_reply(count, skipped, manifests, target, destination, options, *, archive=False, full_paths=False):
    reply = manager_copy_reply(count, skipped, archive=archive)
    if not skipped or not options or not options.get('reportFileConflicts'):
        return reply
    names = set(skipped) if full_paths else {joined_path(destination, name) for name in skipped}
    conflicts = []
    listings = {}
    for entries in manifests:
        first = entries[0]
        prefix = joined_path(destination, first['name'])
        for source in entries:
            path = prefix + source['path'][len(first['path']):]
            if path not in names:
                continue
            parent = path.rpartition('/')[0]
            if parent not in listings:
                listings[parent] = {entry['path']: entry for entry in target.listing(parent)}
            existing = listings[parent].get(path)
            if existing is None and isinstance(target, LocalFileTree):
                existing = target.entry(path)
            if existing is None:
                continue
            if archive:
                source = {**source, 'path': joined_path(options['directory'], source['path'])}
            conflicts.append({'source': source, 'target': existing})
    if conflicts:
        reply['fileConflicts'] = conflicts
    return reply


@contextlib.contextmanager
def read_transfer_file(tree, record, scratch):
    if isinstance(tree, (SSHFileTree, DirectFileTree)):
        with tempfile.TemporaryDirectory(dir=scratch) as root:
            staging = Path(root) / 'source'
            (staging / record['path']).parent.mkdir(parents=True, exist_ok=True)
            tree.download(Path(root), [record], staging)
            yield staging / record['path']
    elif record['directory'] and not isinstance(tree, LocalFileTree):
        with tempfile.TemporaryDirectory(dir=scratch) as root:
            staging = LocalFileTree(root)
            for entry in tree_manifest(tree, record['path']):
                path = entry['path']
                if entry['directory']:
                    staging.mutable_path(path).mkdir(parents=True, exist_ok=True)
                else:
                    with tree.read(entry, root, lambda _: None) as local:
                        staging.write(path, local, lambda _: None)
            yield staging.path(record['path'])
    else:
        with tree.read(record, scratch, lambda _: None) as local:
            yield local


def transfer_file_digest(tree, record, scratch):
    if isinstance(tree, DirectFileTree) and record.get('modified') is None:
        tree.need_modified = True
        current = tree_entry(tree, record['path'])
        if not matches_transfer_entry(current, record):
            raise BackupError('Die Serverdatei hat sich vor der Prüfung geändert.')
        record = current
    with read_transfer_file(tree, record, scratch) as local:
        return file_digest(local).hex()


def matches_transfer_entry(actual, expected):
    keys = ('path', 'identity') if expected.get('directory') else ('path', 'size', 'modified', 'identity')
    return actual is not None and actual['directory'] == expected.get('directory', False) and all(
        actual.get(key) == expected[key] for key in keys if expected.get(key) is not None)


def publish_conflict_copy(target, path, source, existing, scratch):
    size = source.stat().st_size
    meter = ProgressMeter('Datei übertragen', size)
    sent = 0

    def report(count):
        nonlocal sent
        sent += count
        meter.update(sent)

    if existing is not None and not matches_transfer_entry(tree_entry(target, path), existing):
        return False
    if existing is not None and hasattr(target, 'replace_edit'):
        original = transfer_file_digest(target, existing, scratch)
        result = target.replace_edit(path, source, original, file_digest(source).hex())
    elif isinstance(target, DirectUploadTree):
        result = target.upload(path, source, size, report)
    elif getattr(target, 'protocol', None) in CLOUD_TRANSPORTS:
        if existing is None:
            target.write(path, source, report)
        else:
            target.replace_file(existing, source, report)
        result = True
    elif isinstance(target, SSHFileTree):
        folder, _, name = path.rpartition('/')
        # Use the normal rsync publication path with the chosen file name.
        with tempfile.TemporaryDirectory(dir=scratch) as root:
            transfer = LocalFileTree(root)
            transfer.write(name, source, lambda _: None)
            return target.copy(transfer, [tree_manifest(transfer, name)], folder, report_count=True)['copiedCount'] == 1
    else:
        parent = path.rpartition('/')[0]
        staging = joined_path(parent, '.dirschl-transfer-' + secrets.token_hex(16))
        try:
            target.write(staging, source, report)
            if existing is None:
                if tree_occupied(target, path):
                    return False
                if isinstance(target, LocalFileTree):
                    os.link(target.path(staging), target.mutable_path(path), follow_symlinks=False)
                    return True
            else:
                if not matches_transfer_entry(tree_entry(target, path), existing):
                    return False
                if isinstance(target, LocalFileTree):
                    os.replace(target.path(staging), target.mutable_path(path))
                    return True
            target.move(staging, path)
            result = True
        finally:
            with contextlib.suppress(OSError, ftplib.Error, BackupError):
                target.remove(staging, False)
    meter.update(size, force=True)
    return result


def copy_folder_contents(target, destination, local, original):
    source = LocalFileTree(str(local))
    folders = [('', destination)]
    conflicts = []
    while folders:
        source_parent, target_parent = folders.pop()
        entries = source.listing(source_parent, strict=True)
        siblings = {entry['name']: entry for entry in target.listing(target_parent)}
        files = []
        for entry in entries:
            if not entry['directory']:
                files.append([entry])
                continue
            child_path = joined_path(target_parent, entry['name'])
            current = siblings.get(entry['name'])
            if current is None:
                make_copy_folder(target, child_path)
            elif not current['directory']:
                conflicts.append({'source': entry, 'target': current})
                continue
            folders.append((entry['path'], child_path))
        if not files:
            continue
        reporting = {'reportFileConflicts': True}
        if isinstance(target, (SSHFileTree, DirectUploadTree)):
            reply = target.copy(source, files, target_parent, options=reporting)
        else:
            count, skipped = manager_copy(source, target, files, target_parent, False, report_conflicts=True)
            reply = copy_reply(count, skipped, files, target, target_parent, reporting,
                               full_paths=getattr(target, 'protocol', None) == 's3')
        conflicts.extend(reply.get('fileConflicts', ()))
    for conflict in conflicts:
        entry = conflict['source']
        entry['path'] = joined_path(original['path'], entry['path'])
        if 'origin' in original:
            entry['origin'] = original['origin']
    reply = {'message': 'Ordner kopiert.'}
    if conflicts:
        reply['fileConflicts'] = conflicts
    return reply


def make_copy_folder(target, path):
    if isinstance(target, DirectUploadTree):
        return target.create_directory(path)
    if isinstance(target, SSHFileTree):
        folder, _, name = path.rpartition('/')
        target.mkdir(folder, name)
    else:
        target.mkdir(path)
    return True


def resolve_file_copy(options, target, source_entry, local, destination, scratch):
    decision = options['fileConflictDecision']
    expected_source = decision['source']
    expected = decision['target']
    if not matches_transfer_entry(source_entry, expected_source):
        raise BackupError('Die Quelldatei hat sich seit der Auswahl geändert. Den Transfer erneut starten.')
    old_target = manager_path(expected['path'])
    target_folder, _, _ = old_target.rpartition('/')
    if target_folder != destination and not target_folder.startswith(destination + '/') and destination:
        raise BackupError('Der Zielpfad gehört nicht zur ausgewählten Übertragung.')
    renamed = decision.get('name')
    path = joined_path(target_folder, manager_name(renamed)) if renamed is not None else old_target
    require_directory(target, target_folder)
    if source_entry['directory']:
        if isinstance(target, LocalFileTree) and target.path(path).is_relative_to(local):
            raise BackupError('Ein Ordner kann nicht auf sich selbst oder in einen eigenen Unterordner kopiert werden.')
        existing = tree_entry(target, path)
        if decision.get('merge') is True and existing is not None and existing['directory']:
            return copy_folder_contents(target, path, local, source_entry)
        if renamed is not None and existing is None and make_copy_folder(target, path):
            if not isinstance(target, LocalFileTree):
                server_upload_changed(target_folder)
            return copy_folder_contents(target, path, local, source_entry)
    else:
        if renamed is not None or not expected.get('directory'):
            if publish_conflict_copy(target, path, local, None if renamed is not None else expected, scratch):
                if not isinstance(target, LocalFileTree):
                    server_upload_changed(target_folder)
                return {**manager_copy_reply(1, []), 'transferredBytes': local.stat().st_size}
        existing = tree_entry(target, path)
    if existing is not None:
        return {'message': 'Das Ziel wurde inzwischen geändert.',
                    'fileConflicts': [{'source': source_entry, 'target': existing}]}
    raise BackupError('Das Ziel wurde inzwischen entfernt. Den Transfer erneut starten.')


def conflict_source_path(options, directory):
    selected = manager_selection(options, directory)
    path = manager_path(options['fileConflictDecision']['source']['path'])
    if not any(path == item or path.startswith(item + '/') for item in selected):
        raise BackupError('Die Quelldatei gehört nicht zur ausgewählten Übertragung.')
    return path


def manager_selection(options, directory):
    names=options.get('paths')
    if not isinstance(names,list) or not names or any(not isinstance(item,str) for item in names) or len(set(names))!=len(names):
        raise BackupError('Bitte Dateien oder Ordner auswählen.')
    selected=[manager_path(item) for item in names]
    if any(path.rpartition('/')[0]!=directory for path in selected):
        raise BackupError('Die Auswahl gehört nicht zum geöffneten Ordner.')
    return selected


def manager_rename(options, directory):
    sources = manager_selection(options,directory)
    if len(sources) != 1:
        raise BackupError('Bitte genau einen Eintrag auswählen.')
    name = manager_name(options.get('name'))
    return sources[0], joined_path(directory,name), name


def relocation_reply(moved, *, skipped=(), error=None):
    if error and not moved:
        raise BackupError(error)
    reply = manager_copy_reply(len(moved),skipped,move=True)
    if error:
        reply['moveError'] = error
    reply['movedEntries'] = [{'source':old,'target':new} for old,new in moved]
    return reply


def local_change_identity(path):
    info = path.lstat()
    return [str(info.st_dev),str(info.st_ino),str(getattr(info,'st_birthtime',0))]


def local_change(source, target):
    return {'source':str(source),'target':str(target),'identity':local_change_identity(target)}


def local_trash(paths):
    executable = HERE.parent/'MacOS'/'DIRSCHL Backup'
    return json.loads(run([str(executable),'--trash-local-files'],payload=json.dumps([str(path) for path in paths]).encode()))


def trash_local_entries(tree, sources):
    paths = [tree.mutable_path(source) for source in sources]
    for path in paths:
        if not path.exists():
            raise BackupError('Die Quelle ist nicht mehr verfügbar.')
    result = local_trash(paths)
    receipts = [local_change(Path(item['source']),Path(item['target'])) for item in result['moved']]
    if result.get('error') and not receipts:
        raise BackupError(result['error'])
    return {'message':f'{len(receipts)} Einträge in den Papierkorb gelegt.',
            'localChanges':receipts,'moveError':result.get('error')}


def replay_local_changes(options, protected):
    changes = options.get('historyChanges')
    if not isinstance(changes,list) or not changes:
        raise BackupError('Keine lokale Dateiaktion zum Rückgängigmachen verfügbar.')
    pending = []
    for change in reversed(changes):
        source = Path(change['target'])
        target = Path(change['source'])
        if not source.is_absolute() or not target.is_absolute() or source == target or source in target.parents:
            raise BackupError('Die ursprüngliche Dateiaktion kann nicht wiederhergestellt werden.')
        source_tree = LocalFileTree(str(source.parent),protected)
        target_tree = LocalFileTree(str(target.parent),protected)
        source = source_tree.mutable_path(manager_name(source.name))
        target = target_tree.mutable_path(manager_name(target.name))
        if not source.exists() or local_change_identity(source) != change['identity']:
            raise BackupError(f'„{source.name}“ ist nicht mehr am erwarteten Ort.')
        if target.exists() and not (source.parent == target.parent and source.samefile(target)
                                    and target.name not in os.listdir(target.parent)):
            raise BackupError(f'„{target.name}“ existiert bereits.')
        pending.append((source,target,source_tree,target_tree))
    receipts = []
    detail = None
    for source,target,source_tree,target_tree in pending:
        try:
            if target.exists() and not (source.parent == target.parent and source.samefile(target)
                                        and target.name not in os.listdir(target.parent)):
                raise BackupError(f'„{target.name}“ existiert bereits.')
            try:
                source.rename(target)
            except OSError as error:
                if error.errno != errno.EXDEV or source.name != target.name:
                    raise
                copied, _ = manager_copy(source_tree,target_tree,[tree_manifest(source_tree,source.name)],'',True)
                if copied != 1:
                    raise BackupError(f'„{target.name}“ kann nicht in diesen Zielordner verschoben werden.')
            receipts.append(local_change(source,target))
        except (BackupError,OSError) as error:
            detail = str(error)
            break
    if detail and not receipts:
        raise BackupError(detail)
    return {'message':f'{len(receipts)} Einträge verschoben.','localChanges':receipts,'moveError':detail}


def remote_server_relocation(tree, options, directory):
    paths = manager_selection(options,directory)
    destination = manager_path(options.get('targetDirectory',''),allow_root=True)
    for path in paths:
        if destination == directory or destination == path or destination.startswith(path + '/'):
            raise BackupError(f'„{path}“ kann nicht in diesen Zielordner verschoben werden.')
    result = tree.relocate(paths,destination)
    count = result.get('moved') if isinstance(result,dict) else None
    if type(count) is not int or not 0 <= count <= len(paths):
        raise BackupError('Der Server hat das Verschieben nicht bestätigt.')
    moved = [(path,joined_path(destination,path.rpartition('/')[2])) for path in paths[:count]]
    if result.get('status') == 'moved' and count == len(paths):
        return relocation_reply(moved)
    name = result.get('name') or (paths[count].rpartition('/')[2] if count < len(paths) else paths[-1])
    detail = {
        'exists':f'„{name}“ existiert bereits.',
        'missing':f'„{name}“ ist nicht verfügbar.',
        'invalid':f'„{name}“ kann nicht in diesen Zielordner verschoben werden.',
    }.get(result.get('status'),'Der Server konnte die Auswahl nicht vollständig verschieben. Schreibrechte prüfen.')
    return relocation_reply(moved,error=detail)


def check_edit_result(reply, digest):
    if reply == {'status':'conflict'}:
        return False
    if reply != {'status':'saved','sha256':digest}:
        raise BackupError('Der Server hat die Prüfsumme der gespeicherten Änderung nicht bestätigt.')
    return True


def server_permissions_result(reply):
    if reply.get('status') == 'missing':
        raise BackupError('Die Quelle ist nicht mehr verfügbar.')
    mode = reply.get('permissions')
    if reply.get('status') != 'ok' or type(mode) is not int or not 0 <= mode <= 0o777:
        raise BackupError('Der Server hat die Berechtigungen nicht bestätigt.')
    return mode


def server_edit(payload, options, directory, kind, context):
    paths = manager_selection(options,directory)
    if len(paths) != 1:
        raise BackupError('Bitte genau eine Serverdatei zum Bearbeiten auswählen.')
    path = paths[0]
    name = path.rsplit('/',1)[-1]
    profile = payload['profile']
    root = work_directory().resolve()/'Serverbearbeitung'
    root.mkdir(exist_ok=True,mode=0o700)
    if root.is_symlink():
        raise BackupError('Der Ordner für Serverbearbeitung darf kein symbolischer Link sein.')

    def server():
        if profile['transport'] == 'ssh':
            return SSHFileTree(profile)
        if profile['transport'] == 'https':
            return DirectUploadTree(payload,context,editing=True)
        if profile['transport'] == 'sftp':
            return context.enter_context(sftp_tree(profile, payload.get('sftpPassword') or ''))
        raise BackupError('Für die Serverbearbeitung sind SSH oder der direkte HTTPS-Connector erforderlich.')

    if kind == 'editOpen':
        source = server()
        item = tree_entry(source,path)
        if not item or item['directory']:
            raise BackupError('Die Serverdatei ist nicht mehr verfügbar.')
        workspace = Path(tempfile.mkdtemp(prefix='Datei-',dir=root)).resolve()
        tree = workspace/'Quelle'
        (tree/directory).mkdir(parents=True)
        try:
            work_file = workspace/name
            if isinstance(source, SFTPFileTree):
                if b'posix-rename@openssh.com' not in source.client.extensions or b'lsetstat@openssh.com' not in source.client.extensions:
                    raise BackupError('Der SFTP-Server unterstützt keinen sicheren Austausch bearbeiteter Dateien.')
                with source.read(item, workspace, lambda _: None) as downloaded:
                    downloaded.replace(work_file)
            else:
                source.download(workspace,[item],tree)
                (tree/path).replace(work_file)
            shutil.rmtree(tree)
            work_file.chmod(0o600)
            return {'message':'Arbeitskopie für die Serverbearbeitung geladen.', 'editFile':str(work_file),
                    'editDigest':file_digest(work_file).hex()}
        except BaseException:
            shutil.rmtree(workspace)
            raise

    expected = options.get('editDigest') or ''
    if not isinstance(expected,str) or not re.fullmatch(r'[a-f0-9]{64}',expected):
        raise BackupError('Die Prüfsumme der ursprünglichen Serverdatei fehlt.')
    work_file = Path(options.get('editFile') or '')
    if work_file.parent.parent != root or not work_file.parent.name.startswith('Datei-') \
       or work_file.resolve(strict=True) != work_file:
        raise BackupError('Die lokale Arbeitskopie ist nicht verfügbar.')
    with tempfile.TemporaryDirectory(prefix='.dirschl-transfer-',dir=work_file.parent) as scratch:
        staged = Path(scratch)/name
        with os.fdopen(os.open(work_file,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as current:
            info = os.fstat(current.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise BackupError('Die Arbeitskopie ist keine reguläre Datei.')
            with staged.open('xb') as copy:
                shutil.copyfileobj(current,copy)
            stamp = upload_source_stamp(info)
            if upload_source_stamp(os.fstat(current.fileno())) != stamp or upload_source_stamp(work_file.lstat()) != stamp:
                return {'message':'Die Arbeitskopie wird gerade gespeichert.', 'editRetry':True}
        digest = file_digest(staged).hex()
        if digest == expected:
            return {'message':'Datei unverändert.', 'editDigest':digest}
        target = server()
        if not target.replace_edit(path,staged,expected,digest):
            reply = {'message':'Die Serverdatei wurde inzwischen geändert oder entfernt. Deine Änderungen liegen in der lokalen Arbeitskopie.',
                     'editConflict':True}
            existing = tree_entry(target, path)
            if existing is not None and not existing['directory']:
                with contextlib.suppress(*UPLOAD_IO_ERRORS):
                    target_digest = transfer_file_digest(target, existing, scratch)
                    reply['editableConflict'] = {
                        'files': {'source': browser_entry(name, '', 'file', info.st_size, info.st_mtime), 'target': existing},
                        'targetDigest': target_digest
                    }
            return reply
    return {'editDigest': digest, 'editSaved': True}


def preview_needs_download(options, entry):
    limit = options.get('previewLimit')
    if limit is None:
        return False
    size = entry.get('size')
    return type(size) is not int or size > limit


def remote_manager_read(source, options, directory, kind, protected):
    paths = manager_selection(options,directory)
    if kind == 'open' and len(paths) != 1:
        raise BackupError('Bitte genau eine Datei zum Öffnen auswählen.')
    progress('Dateiauswahl vorbereiten')
    contents = {entry['path']: entry for entry in source.listing(directory)}
    if any(path not in contents for path in paths):
        raise BackupError('Eine ausgewählte Datei oder ein Ordner ist nicht mehr verfügbar.')
    selected = [contents[path] for path in paths]
    if kind == 'open':
        if selected[0]['directory']:
            raise BackupError('Bitte eine Datei zum Öffnen auswählen.')
        if preview_needs_download(options, selected[0]):
            return {'previewNeedsDownload':True}
        preview = Path(tempfile.mkdtemp(prefix='dirschl-vorschau-')).resolve()
        try:
            (preview / directory).mkdir(parents=True,exist_ok=True)
            source.download(preview,selected,preview)
            return {'message':'Datei für die Vorschau geladen.', 'previewFile':str(preview / paths[0]),
                    'previewFolder':str(preview), 'previewEntry':selected[0]}
        except BaseException:
            shutil.rmtree(preview)
            raise

    target = LocalFileTree(options.get('localRoot'),protected)
    destination = manager_path(options.get('targetDirectory',''),allow_root=True)
    require_directory(target,destination)
    if options.get('fileConflictDecision'):
        path = conflict_source_path(options, directory)
        record = tree_entry(source, path)
        if not record:
            raise BackupError('Die Quelldatei ist nicht mehr verfügbar.')
        with tempfile.TemporaryDirectory(prefix='dirschl-transfer-') as scratch:
            with read_transfer_file(source, record, scratch) as local:
                return resolve_file_copy(options, target, record, local, destination, scratch)
    missing, skipped = [], []
    for entry in selected:
        if tree_occupied(target,joined_path(destination,entry['name'])):
            skipped.append(entry['name'])
        else:
            missing.append(entry)
    if not missing:
        return copy_reply(0, skipped, ([entry] for entry in selected), target, destination, options)
    for entry in missing:
        target.mutable_path(joined_path(destination,entry['name']))
    with tempfile.TemporaryDirectory(prefix='.dirschl-transfer-',dir=target.path(destination)) as workspace:
        staging = Path(workspace) / 'files'
        (staging / directory).mkdir(parents=True)
        source.download(Path(workspace),missing,staging)
        downloaded = LocalFileTree(str(staging))
        manifests = [tree_manifest(downloaded,entry['path']) for entry in missing]
        count,late_skipped = manager_copy(downloaded,target,manifests,destination,False)
    return copy_reply(count, skipped+late_skipped, ([entry] for entry in selected), target, destination, options)


def archive_file_action(payload, options, directory, kind, make_tree):
    paths=manager_selection(options,directory)
    if kind == 'export':
        target = LocalFileTree(options.get('localRoot'))
        completed, skipped = 0, []
        with tempfile.TemporaryDirectory(prefix='dirschl-archivexport-') as name:
            for path in paths:
                result = restore_or_list({**payload, 'action': 'restoreEntry', 'directory': path, 'restoreDestination': name})
                restored = Path(result['folder'])
                source = LocalFileTree(str(restored.parent))
                count, blocked = manager_copy(source, target, [tree_manifest(source, restored.name)], '', False)
                completed += count
                skipped.extend(blocked)
        return manager_copy_reply(completed, skipped)
    if kind=='open':
        if len(paths)!=1:
            raise BackupError('Bitte genau eine Datei zum Öffnen auswählen.')
        folder=Path(tempfile.mkdtemp(prefix='dirschl-vorschau-'))
        try:
            result=restore_or_list({**payload,'action':'restoreEntry','directory':paths[0],'restoreDestination':str(folder)})
            output=Path(result['folder'])
            if not output.is_file():
                raise BackupError('Bitte zum Öffnen eine Datei auswählen.')
            return {'message':'Archivdatei für die Vorschau geladen.','previewFile':str(output),'previewFolder':str(folder)}
        except BaseException:
            shutil.rmtree(folder)
            raise
    if kind!='copy':
        raise BackupError('Sicherungsstände dienen als schreibgeschützte Quelle.')
    destination=manager_path(options.get('targetDirectory',''),allow_root=True)
    target=make_tree('remote')
    require_directory(target,destination)
    with tempfile.TemporaryDirectory(prefix='dirschl-archivkopie-') as name:
        folder=Path(name).resolve()
        if options.get('fileConflictDecision'):
            path = conflict_source_path(options, directory)
            result = restore_or_list({**payload, 'action': 'restoreEntry', 'directory': path, 'restoreDestination': str(folder)})
            local = Path(result['folder'])
            info = local.stat()
            kind = 'dir' if local.is_dir() else 'file'
            record = browser_entry(local.name, path.rpartition('/')[0], kind, info.st_size, info.st_mtime)
            return resolve_file_copy(options, target, record, local, destination, folder)
        collected=folder/'auswahl'
        collected.mkdir()
        skipped=[]
        selected=[]
        for path in paths:
            filename=path.rsplit('/',1)[-1]
            if (not options.get('reportFileConflicts') and not isinstance(target,(DirectUploadTree,SSHFileTree))
                    and getattr(target, 'protocol', None) != 's3'
                    and tree_occupied(target,joined_path(destination,filename))):
                skipped.append(filename)
            else:
                selected.append(path)
        for path in selected:
            result=restore_or_list({**payload,'action':'restoreEntry','directory':path,'restoreDestination':str(folder)})
            restored=Path(result['folder'])
            restored.rename(collected/restored.name)
        source=LocalFileTree(str(collected))
        manifests=[tree_manifest(source,path.rsplit('/',1)[-1]) for path in selected]
        if isinstance(target,(DirectUploadTree,SSHFileTree)):
            return target.copy(source,manifests,destination,archive=True,options=options)
        completed,late_skipped=manager_copy(source,target,manifests,destination,False,
                                          report_conflicts=options.get('reportFileConflicts', False))
    return copy_reply(completed, skipped+late_skipped, manifests, target, destination, options,
                      archive=True, full_paths=getattr(target, 'protocol', None) == 's3')


def direct_queued_uploads(payload, context, protected):
    queue = payload['queuedUploads']
    if not isinstance(queue,list) or not queue or len(queue) > 16:
        raise BackupError('Ungültige Upload-Gruppe.')
    target = DirectUploadTree(payload,context)
    jobs = []
    options_by_job = {}
    results = {}
    seen = set()
    for job in queue:
        if not isinstance(job,dict) or not isinstance(job.get('id'),str) or job['id'] in seen:
            raise BackupError('Ungültige Upload-Gruppe.')
        job_id = job['id']
        seen.add(job_id)
        options = job['action']
        try:
            if options.get('command') != 'copy' or options.get('side') not in ('local','archive'):
                raise BackupError('Ungültige Upload-Gruppe.')
            archive = options['side'] == 'archive'
            directory = manager_path(options.get('directory',''),allow_root=True)
            destination = manager_path(options.get('targetDirectory',''),allow_root=True)
            paths = manager_selection(options,directory)
            if archive:
                folder = Path(context.enter_context(tempfile.TemporaryDirectory(prefix='dirschl-archivkopie-'))).resolve()
                collected = folder/'auswahl'
                collected.mkdir()
                for path in paths:
                    result = restore_or_list({**payload,'action':'restoreEntry','snapshot':job['snapshot'],
                                              'directory':path,'restoreDestination':str(folder)})
                    restored = Path(result['folder'])
                    restored.rename(collected/restored.name)
                source = LocalFileTree(str(collected))
                paths = [path.rpartition('/')[2] for path in paths]
            else:
                source = LocalFileTree(options.get('localRoot'),protected)
                require_directory(source,directory)
            jobs.append((job_id,source,[tree_manifest(source,path) for path in paths],destination,archive))
            options_by_job[job_id] = options
        except UPLOAD_IO_ERRORS as error:
            results[job_id] = {'error':str(error)}
    replies, count = target.copy_jobs(jobs, options_by_job=options_by_job)
    return {'uploadResults':{**results,**replies},'transferredBytes':count}


SERVER_TRASH_COMMANDS = {
    'serverTrashPlan':'plan','serverTrashApply':'apply','serverTrashRestore':'restore',
    'serverTrashRedo':'redo','serverTrashMaintenance':'maintenance',
    'serverTrashList':'list','serverTrashContents':'contents','serverTrashPurge':'purge',
    'serverTrashDownload':'download','serverTrashPreview':'preview',
}


def configured_trash_policy(profile):
    policy = {}
    for field,name,factor,maximum in (
        ('serverTrashCapacityMB','capacity',1_000_000,9_000_000_000_000),
        ('serverTrashFileLimitMB','fileLimit',1_000_000,9_000_000_000_000),
        ('serverTrashRetentionDays','retention',86400,36500),
    ):
        value = profile.get(field)
        if value is not None:
            if type(value) is not int or not 1 <= value <= maximum:
                raise BackupError('Ungültige Einstellungen für den Serverpapierkorb.')
            policy[name] = value * factor
    return policy


def download_server_trash(tree, profile, options, job, protected, *, preview=False):
    def get_manifest():
        result = tree.server_trash(profile,{**job,'command':'manifest'})
        if result.get('error'):
            raise BackupError(result['error'])
        return result['entries']

    receipt = job['receipt']
    raw_path = manager_path(job['path'])
    if raw_path != 'data' and not raw_path.startswith('data/'):
        raise BackupError('Ungültiger Papierkorbpfad.')
    record_path = manager_path(options.get('trashOriginalPath'))
    name = manager_name(record_path.rpartition('/')[2] if raw_path == 'data' else raw_path.rpartition('/')[2])
    target = LocalFileTree(options.get('localRoot'),protected)
    if tree_occupied(target,name):
        raise BackupError(f'„{name}“ existiert bereits.')
    final = target.mutable_path(name)
    entries = get_manifest()
    if not entries or entries[0]['path'] != raw_path:
        raise BackupError('Der Server hat die Dateiauswahl nicht bestätigt.')
    if preview and entries[0]['directory']:
        raise BackupError('Bitte eine Datei zum Öffnen auswählen.')
    with tempfile.TemporaryDirectory(prefix='.dirschl-transfer-',dir=target.root) as scratch:
        staging = Path(scratch)
        name_key = backup_name_key(staging)
        known, downloads = set(), []
        for entry in entries:
            path = manager_path(entry['path'])
            if (path != raw_path and not path.startswith(raw_path+'/')) or name_key(path) in known:
                raise BackupError('Der Mac kann die Dateinamen der Auswahl nicht getrennt speichern.')
            known.add(name_key(path))
            output = staging/path
            if entry['directory']:
                output.mkdir(parents=True,exist_ok=True)
            else:
                output.parent.mkdir(parents=True,exist_ok=True)
                downloads.append((None,output,entry['size'],entry['modified']))
        def open_stream(request, *, compressed):
            return tree.trash_file_stream(profile,receipt,request,compressed=compressed)
        direct_download(profile,None,staging,downloads,phase='Aus dem Serverpapierkorb laden',
                        scratch_folder=staging,open_stream=open_stream)
        if get_manifest() != entries:
            raise BackupError('Der Eintrag im Serverpapierkorb hat sich während des Downloads geändert.')
        if tree_occupied(target,name):
            raise BackupError(f'„{name}“ existiert bereits.')
        if entries[0]['directory']:
            (staging/raw_path).rename(final)
        else:
            os.link(staging/raw_path,final)
    return {'message':'Aus dem Serverpapierkorb geladen.'}


def preview_server_trash(tree, profile, options, job):
    preview = Path(tempfile.mkdtemp(prefix='dirschl-vorschau-')).resolve()
    try:
        result = download_server_trash(tree,profile,{**options,'localRoot':str(preview)},job,(),preview=True)
        file, = preview.iterdir()
        return {**result,'previewFile':str(file),'previewFolder':str(preview)}
    except BaseException:
        shutil.rmtree(preview)
        raise


def trash_batch_result(count, errors, message):
    if errors and not count:
        raise BackupError(errors[0])
    return {'message':message, 'moveError':'\n'.join(errors[:5]) if errors else None}


def download_trash_selection(tree, profile, options, job, protected):
    selection = options.get('trashDownloads')
    if not isinstance(selection,list) or not selection or any(not isinstance(item,dict) for item in selection):
        raise BackupError('Bitte Einträge aus dem Papierkorb auswählen.')
    downloaded = 0
    errors = []
    for item in selection:
        try:
            download_server_trash(tree,profile,{**options,'trashOriginalPath':item.get('originalPath')},
                                  {**job,'receipt':item.get('receipt'),'path':item.get('path')},protected)
            downloaded += 1
        except UPLOAD_IO_ERRORS as error:
            errors.append(str(error))
    message = 'Aus dem Serverpapierkorb geladen.' if downloaded == 1 else f'{downloaded} Einträge aus dem Serverpapierkorb geladen.'
    return trash_batch_result(downloaded,errors,message)


def purge_trash_selection(tree, profile, job):
    receipts = job['receipts']
    if not isinstance(receipts,list) or not receipts or any(
        not isinstance(receipt,str) or not re.fullmatch(r'[a-f0-9]{32}',receipt) for receipt in receipts
    ):
        raise BackupError('Bitte Einträge aus dem Papierkorb auswählen.')
    removed = []
    errors = []
    for receipt in dict.fromkeys(receipts):
        try:
            result = tree.server_trash(profile,{**job,'receipts':None,'receipt':receipt})
            if result.get('removed') != [receipt]:
                raise BackupError(result.get('error') or 'Der Server hat die endgültige Löschung nicht bestätigt.')
            removed.append(receipt)
        except UPLOAD_IO_ERRORS as error:
            errors.append(str(error))
    message = 'Eintrag endgültig gelöscht.' if len(removed) == 1 else f'{len(removed)} Einträge endgültig gelöscht.'
    return {**trash_batch_result(len(removed),errors,message),'trashRemoved':removed}


def manage_server_trash(tree, profile, options, directory, command, protected):
    paths = manager_selection(options,directory) if command in ('plan','apply','redo') else []
    job = {'command':command,'paths':paths,'token':options.get('trashToken'),
           'permanent':options.get('trashPermanent') is True,'receipts':options.get('trashReceipts'),
           'identities':options.get('trashIdentities'),'policy':configured_trash_policy(profile),
           'receipt':options.get('trashReceipt'),'path':options.get('trashPath') or 'data'}
    if isinstance(tree,(SSHFileTree,DirectUploadTree)):
        if command == 'download':
            if options.get('trashDownloads') is not None:
                return download_trash_selection(tree,profile,options,job,protected)
            return download_server_trash(tree,profile,options,job,protected)
        if command == 'purge' and job['receipts'] is not None:
            return purge_trash_selection(tree,profile,job)
        if command == 'preview':
            return preview_server_trash(tree,profile,options,job)
        result = tree.server_trash(profile,job)
    elif command in ('plan','apply'):
        manifests = [tree_manifest(tree,path) for path in paths]
        entries = sorted((entry for manifest in manifests for entry in manifest), key=lambda entry:entry['path'])
        token = hashlib.sha256(json.dumps(entries,sort_keys=True).encode()).hexdigest()
        files = [entry for entry in entries if not entry['directory']]
        if command == 'plan':
            result = {'plan':{'token':token,'retained':0,'retainedBytes':0,'permanent':len(files),
                              'permanentBytes':sum(entry.get('size') or 0 for entry in files),
                              'examples':[entry['path'] for entry in files[:16]],'permanentOnly':True,'full':False}}
        else:
            if job['token'] != token:
                raise BackupError('Die Auswahl hat sich geändert. Bitte den Löschvorgang neu bestätigen.')
            for manifest in manifests:
                remove_tree(tree,manifest)
            result = {'receipts':[]}
    else:
        raise BackupError('Dieser Dateizugang unterstützt keinen privaten Serverpapierkorb.')
    if 'plan' in result:
        return {'trashPlan':result['plan']}
    if 'records' in result:
        return {'trashRecords':result['records']}
    if 'entries' in result:
        return sorted_entries(result['entries'])
    if 'removed' in result:
        return {'message':'Eintrag endgültig gelöscht.','trashRemoved':result['removed']}
    if result.get('maintained') is True:
        return {'message':'Serverpapierkorb geprüft.'}
    receipts = result.get('receipts') or []
    detail = result.get('error')
    if detail and not receipts:
        raise BackupError(detail)
    messages = {'restore':'Auswahl aus dem Serverpapierkorb wiederhergestellt.',
                'redo':'Auswahl wieder in den Serverpapierkorb gelegt.'}
    return {'message':messages.get(command,'Auswahl auf dem Server gelöscht.'),
            'trashReceipts':receipts,'moveError':detail}


def file_manager(payload):
    options=payload.get('fileAction') or {}
    kind=options.get('command')
    side=options.get('side')
    if side not in ('local','remote','archive'):
        raise BackupError('Unbekannte Dateiseite.')
    profile=payload['profile']
    cloud = profile['transport'] in CLOUD_TRANSPORTS
    if cloud and (kind == 'move' or (side == 'remote' and (kind in SERVER_TRASH_COMMANDS or kind in ('editOpen','editSave')))
                  or (profile['transport'] == 's3' and side == 'remote' and kind == 'relocate')):
        raise BackupError('Dieser Dateizugang unterstützt diese Server-Dateiaktion noch nicht.')
    if kind == 'search':
        if side == 'local':
            return stream_search(lambda emit: scan_tree(LocalFileTree(options.get('localRoot')), emit))
        if side == 'remote':
            return stream_search(lambda emit: search_server(payload, emit))
        raise BackupError('Unbekannte Dateiseite.')
    directory=manager_path(options.get('directory',''),allow_root=True)
    if kind == 'compareTree' and side == 'remote':
        return stream_search(lambda emit: search_server(payload, emit, directory))
    if kind == 'folderHints':
        return folder_hints(payload, options, directory)
    local_target = options.get('localTargetRoot')
    if local_target is not None and (side,kind) not in (('local','relocate'), ('local','importLocal')):
        raise BackupError('Ein Mac-Favorit ist ein lokales Ziel.')
    with contextlib.ExitStack() as context:
        protected = ()
        if kind not in ('list','open','export','editOpen','serverTrashPlan','serverTrashMaintenance','serverTrashList','serverTrashContents','serverTrashPreview'):
            lock=context.enter_context((work_directory()/'file-manager.lock').open('a'))
            try:
                fcntl.flock(lock.fileno(),fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise BackupError('Es läuft bereits eine Dateiaktion.') from error
            protected = active_backup_paths(payload)
        if payload.get('queuedUploads') is not None:
            if profile['transport'] != 'https' or kind != 'copy' or side not in ('local','archive'):
                raise BackupError('Ungültige Upload-Gruppe.')
            return direct_queued_uploads(payload,context,protected)
        if side=='local' and kind=='replayLocal':
            return replay_local_changes(options,protected)
        def make_tree(which):
            if which=='local':
                return LocalFileTree(options.get('localRoot'),protected)
            if cloud:
                return context.enter_context(contextlib.closing(open_cloud_tree(payload)))
            if profile['transport'] == 'sftp':
                return context.enter_context(sftp_tree(profile, payload.get('sftpPassword') or ''))
            if profile['transport'] == 'https' and side in ('local','archive') and kind == 'copy':
                return DirectUploadTree(payload,context)
            if profile['transport'] == 'ssh' and side in ('local','archive') and kind == 'copy':
                return SSHFileTree(profile)
            if profile['transport'] != 'ftps':
                raise BackupError('Dieser Dateizugang unterstützt diese Server-Dateiaktion noch nicht.')
            ftp=context.enter_context(contextlib.closing(open_ftps(profile,payload.get('ftpPassword',''))))
            return FTPSFileTree(ftp,site_root(profile))
        if side=='remote' and kind in ('editOpen','editSave'):
            return server_edit(payload,options,directory,kind,context)
        if side == 'remote' and kind == 'permissions':
            paths = manager_selection(options, directory)
            mode = options.get('permissions')
            if len(paths) != 1 or (mode is not None and (type(mode) is not int or not 0 <= mode <= 0o777)):
                raise BackupError('Bitte genau einen Eintrag und gültige Berechtigungen auswählen.')
            if profile['transport'] == 'ssh':
                tree = SSHFileTree(profile)
            elif profile['transport'] == 'https':
                tree = DirectUploadTree(payload, context)
            elif profile['transport'] == 'sftp':
                tree = make_tree(side)
            else:
                raise BackupError('Dieser Dateizugang unterstützt diese Server-Dateiaktion noch nicht.')
            return {'permissions': tree.file_permissions(paths[0], mode)}
        if side=='remote' and kind in SERVER_TRASH_COMMANDS:
            if profile['transport'] == 'ssh':
                tree = SSHFileTree(profile)
            elif profile['transport'] == 'https':
                tree = DirectUploadTree(payload,context)
            else:
                tree = make_tree(side)
            return manage_server_trash(tree,profile,options,directory,SERVER_TRASH_COMMANDS[kind],protected)
        if side=='archive':
            return archive_file_action(payload,options,directory,kind,make_tree)
        if kind == 'createFile':
            name = manager_name(options.get('name'))
            path = joined_path(directory, name)
            if side == 'remote' and profile['transport'] == 'ssh':
                created = SSHFileTree(profile).create_file(directory, name)
            else:
                target = DirectUploadTree(payload, context) if side == 'remote' and profile['transport'] == 'https' else make_tree(side)
                with tempfile.TemporaryDirectory(prefix='dirschl-create-') as scratch:
                    empty = Path(scratch) / 'file'
                    empty.touch()
                    if isinstance(target, DirectUploadTree):
                        created = target.upload(path, empty, 0, lambda _: None)
                    else:
                        require_directory(target, directory)
                        if isinstance(target, FTPSFileTree):
                            created = target.create_file(directory, name, empty)
                        else:
                            created = not tree_occupied(target, path)
                            if created:
                                try:
                                    target.write(path, empty, lambda _: None)
                                except FileExistsError:
                                    created = False
            if not created:
                raise BackupError(f'„{name}“ existiert bereits.')
            return {'message':f'Datei „{name}“ angelegt.'}
        if side == 'remote' and kind == 'export':
            kind = 'copy'
        if side == 'local' and kind == 'importLocal':
            target = LocalFileTree(options.get('localTargetRoot'), protected)
            paths = options.get('importSources')
            if not isinstance(paths, list) or not paths or any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
                raise BackupError('Bitte lokale Dateien oder Ordner auswählen.')
            completed, skipped, conflicts = 0, [], []
            decision = options.get('fileConflictDecision')
            for path in dict.fromkeys(paths):
                dropped = Path(path)
                source = LocalFileTree(str(dropped.parent), protected)
                filename = manager_name(dropped.name)
                if decision:
                    if decision['source'].get('origin') != path:
                        continue
                    relative = manager_path(decision['source']['path'])
                    if relative != filename and not relative.startswith(filename + '/'):
                        raise BackupError('Die Quelle gehört nicht zur ausgewählten Übertragung.')
                    record = tree_entry(source, relative)
                    if not record:
                        raise BackupError('Die Quelle ist nicht mehr verfügbar.')
                    record['origin'] = path
                    with tempfile.TemporaryDirectory(prefix='dirschl-transfer-') as scratch:
                        return resolve_file_copy(options, target, record, source.path(relative), '', scratch)
                manifest = tree_manifest(source, filename)
                if manifest[0]['directory'] and target.root.is_relative_to(source.path(filename)):
                    raise BackupError(f'„{filename}“ kann nicht in seinen eigenen Unterordner kopiert werden.')
                count, blocked = manager_copy(source, target, [manifest], '', False)
                completed += count
                skipped.extend(blocked)
                if blocked:
                    pending = copy_reply(count, blocked, [manifest], target, '', options).get('fileConflicts', [])
                    for conflict in pending:
                        conflict['source']['origin'] = path
                    conflicts.extend(pending)
            if decision:
                raise BackupError('Die Quelldatei gehört nicht zur ausgewählten Übertragung.')
            reply = manager_copy_reply(completed, skipped)
            if conflicts:
                reply['fileConflicts'] = conflicts
            return reply
        if side=='remote' and kind=='relocate' and profile['transport'] in ('ssh','https'):
            tree = SSHFileTree(profile) if profile['transport'] == 'ssh' else DirectUploadTree(payload,context)
            return remote_server_relocation(tree,options,directory)
        if side=='remote' and kind=='delete' and profile['transport'] in ('ssh','https'):
            paths = manager_selection(options,directory)
            tree = SSHFileTree(profile) if profile['transport'] == 'ssh' else DirectUploadTree(payload,context)
            result = tree.delete(paths)
            if result == {'status':'missing'}:
                raise BackupError('Die Quelle ist nicht mehr verfügbar.')
            if result != {'status':'deleted','count':len(paths)}:
                raise BackupError('Der Server konnte die Auswahl nicht vollständig löschen. Schreibrechte prüfen.')
            return {'message':f'{len(paths)} Einträge gelöscht.'}
        if side=='remote' and kind=='rename' and profile['transport'] in ('ssh','https'):
            source, target, name = manager_rename(options,directory)
            tree = SSHFileTree(profile) if profile['transport'] == 'ssh' else DirectUploadTree(payload,context)
            result = tree.rename(source,target)
            if result == {'status':'exists'}:
                raise BackupError(f'„{name}“ existiert bereits.')
            if result == {'status':'missing'}:
                raise BackupError('Die Quelle ist nicht mehr verfügbar.')
            if result != {'status':'renamed'}:
                raise BackupError('Der Server konnte den Eintrag nicht umbenennen. Schreibrechte prüfen.')
            return {'message':f'In „{name}“ umbenannt.'}
        if side=='remote' and profile['transport']=='ssh':
            if kind=='list':
                return server_entries(payload,directory)
            if kind in ('copy','open'):
                return remote_manager_read(SSHFileTree(profile),options,directory,kind,protected)
            if kind=='mkdir':
                name = manager_name(options.get('name'))
                SSHFileTree(profile).mkdir(directory,name)
                return {'message':f'Ordner „{name}“ angelegt.'}
            raise BackupError('Diese Server-Dateiaktion ist über SSH noch nicht verfügbar.')
        if side=='remote' and kind=='mkdir' and profile['transport']=='https':
            name = manager_name(options.get('name'))
            target = DirectUploadTree(payload,context)
            if not target.create_directory(joined_path(directory,name)):
                raise BackupError(f'„{name}“ existiert bereits.')
            return {'message':f'Ordner „{name}“ angelegt.'}
        if side=='remote' and (profile['transport'] == 'https'
                               or (profile['transport'] == 'ftps' and profile.get('directConnectorIdentity'))):
            if kind=='list':
                return server_entries(payload,directory)
            if kind in ('copy','open'):
                return remote_manager_read(DirectFileTree(payload,need_modified=True),options,directory,kind,protected)
        tree=make_tree(side)
        require_directory(tree,directory)
        if kind=='list':
            return sorted_entries(tree.listing(directory))
        if kind=='mkdir':
            name=manager_name(options.get('name'))
            path=joined_path(directory,name)
            if tree_occupied(tree,path):
                raise BackupError(f'„{name}“ existiert bereits.')
            tree.mkdir(path)
            return {'message':f'Ordner „{name}“ angelegt.'}
        if kind=='rename':
            source, target, name = manager_rename(options,directory)
            item = tree_entry(tree,source)
            if item is None:
                raise BackupError('Die Quelle ist nicht mehr verfügbar.')
            if source != target:
                occupied = tree_occupied(tree,target)
                if occupied and isinstance(tree,LocalFileTree) and tree.path(target).samefile(tree.path(source)):
                    occupied = name in os.listdir(tree.path(directory))
                if occupied:
                    raise BackupError(f'„{name}“ existiert bereits.')
                if side == 'remote' and profile['transport'] == 's3':
                    if item['directory']:
                        raise BackupError('Diese S3-Aktion ist nur für Dateien verfügbar.')
                    meter = ProgressMeter('Dateien übertragen', item['size'] * 2)
                    transferred = 0

                    def report(count):
                        nonlocal transferred
                        transferred += count
                        meter.update(transferred)

                    tree.rename_file(item, target, report)
                else:
                    tree.move(source,target)
            reply = {'message':f'In „{name}“ umbenannt.'}
            if isinstance(tree,LocalFileTree) and source != target:
                reply['localChanges'] = [local_change(tree.path(source),tree.path(target))]
            return reply
        sources=manager_selection(options,directory)
        if side=='local' and kind=='trash':
            return trash_local_entries(tree,sources)
        if kind=='open':
            if len(sources) != 1:
                raise BackupError('Bitte genau einen Eintrag auswählen.')
            item=tree_entry(tree,sources[0])
            if not item or item['directory']:
                raise BackupError('Bitte eine Datei zum Öffnen auswählen.')
            if side=='local':
                return {'message':'Datei geöffnet.','previewFile':str(tree.path(item['path']))}
            if preview_needs_download(options, item):
                return {'previewNeedsDownload':True}
            folder=Path(tempfile.mkdtemp(prefix='dirschl-vorschau-'))
            try:
                with tree.read(item,folder,lambda _:None) as path:
                    target=folder/item['name']
                    path.rename(target)
                return {'message':'Datei für die Vorschau geladen.','previewFile':str(target),'previewFolder':str(folder),
                        'previewEntry':item}
            except BaseException:
                shutil.rmtree(folder)
                raise
        if kind=='relocate':
            destination=manager_path(options.get('targetDirectory',''),allow_root=True)
            target_tree = LocalFileTree(local_target,protected) if local_target is not None else tree
            require_directory(target_tree,destination)
            moves=[]
            for source in sources:
                item = tree_entry(tree,source)
                if item is None:
                    raise BackupError(f'„{source}“ ist nicht verfügbar.')
                target=joined_path(destination,source.rsplit('/',1)[-1])
                invalid = target_tree is tree and (target == source or target.startswith(source+'/'))
                if target_tree is not tree and item['directory']:
                    source_folder = tree.path(source)
                    target_folder = target_tree.path(destination)
                    invalid = any(source_folder.samefile(folder) for folder in (target_folder,*target_folder.parents))
                if invalid or tree_occupied(target_tree,target):
                    raise BackupError(f'„{source}“ kann nicht in diesen Zielordner verschoben werden.')
                if isinstance(tree,LocalFileTree):
                    tree.mutable_path(source)
                    target_tree.mutable_path(target)
                moves.append((source,target))
            moved, across_volumes = [], []
            try:
                for source,target in moves:
                    if tree_occupied(target_tree,target):
                        raise BackupError(f'„{target}“ existiert bereits.')
                    try:
                        if target_tree is tree:
                            tree.move(source,target)
                        else:
                            tree.mutable_path(source).rename(target_tree.mutable_path(target))
                    except OSError as error:
                        if not isinstance(tree,LocalFileTree) or error.errno != errno.EXDEV:
                            raise
                        across_volumes.append(tree_manifest(tree,source))
                    else:
                        moved.append((source,target))
                _,skipped = manager_copy(tree,target_tree,across_volumes,destination,True,receipts=moved) if across_volumes else (0,[])
            except (BackupError,OSError,ftplib.Error) as error:
                reply = relocation_reply(moved,error=str(error))
            else:
                reply = relocation_reply(moved,skipped=skipped)
            if isinstance(tree,LocalFileTree):
                reply['localChanges'] = [local_change(tree.path(old),target_tree.path(new)) for old,new in moved]
            return reply
        if kind not in ('copy','move','delete'):
            raise BackupError('Unbekannte Dateiaktion.')
        if kind == 'delete' and side == 'remote' and profile['transport'] == 's3':
            available = {item['path']: item for item in tree.listing(directory)}
            records = [available.get(path) for path in sources]
            if any(item is None for item in records):
                raise BackupError('Die Quelle ist nicht mehr verfügbar.')
            if any(item['directory'] for item in records):
                raise BackupError('Diese S3-Aktion ist nur für Dateien verfügbar.')
            for item in records:
                tree.remove_file(item)
            return {'message':f'{len(sources)} Einträge gelöscht.'}
        if kind=='delete' and isinstance(tree,LocalFileTree):
            for path in sources:
                tree.mutable_path(path)
        manifests=[tree_manifest(tree,path) for path in sources]
        if kind=='delete':
            for entries in manifests:
                remove_tree(tree,entries)
            return {'message':f'{len(sources)} Einträge gelöscht.'}
        destination=manager_path(options.get('targetDirectory',''),allow_root=True)
        target=make_tree('remote' if side=='local' else 'local')
        require_directory(target,destination)
        if kind == 'copy' and options.get('fileConflictDecision'):
            path = conflict_source_path(options, directory)
            record = tree_entry(tree, path)
            if not record:
                raise BackupError('Die Quelldatei ist nicht mehr verfügbar.')
            with tempfile.TemporaryDirectory(prefix='dirschl-transfer-') as scratch:
                with read_transfer_file(tree, record, scratch) as local:
                    return resolve_file_copy(options, target, record, local, destination, scratch)
        if isinstance(target,(DirectUploadTree,SSHFileTree)):
            return target.copy(tree,manifests,destination,options=options)
        moved=kind=='move'
        completed,skipped=manager_copy(tree,target,manifests,destination,moved,
                                       report_conflicts=options.get('reportFileConflicts', False))
        if moved:
            return manager_copy_reply(completed,skipped,move=True)
        return copy_reply(completed, skipped, manifests, target, destination, options,
                          full_paths=getattr(target, 'protocol', None) == 's3')


def direct_read(source, length):
    data = source.read(length)
    if len(data) != length:
        raise EOFError('Der HTTPS-Dateistrom wurde vorzeitig beendet.')
    return data


def direct_file_group(profile, key, target, group, scratch_folder, report, open_stream=None, stored_names=None):
    index = offset = retries = 0
    version = scratch = None
    isolated = False
    try:
        while index < len(group):
            entries = group[index:index+1] if isolated else group[index:]
            job = {'action':'files','files':entries,'offset':offset,'version':version}
            previous = (index, offset)
            try:
                response_context = (open_stream(job,compressed=not isolated) if open_stream is not None
                                    else direct_response(profile,key,job,compressed=not isolated))
                with response_context as response:
                    is_http = hasattr(response,'getheader')
                    if is_http and response.getheader('Content-Type','').split(';',1)[0].strip() != 'application/vnd.dirschl-backup.direct-files':
                        raise BackupError('Der Connector hat einen unbekannten Dateistrom geliefert.')
                    with (wordpress_body(response) if is_http else contextlib.nullcontext(response)) as source:
                        for stream_index, (path,size,modified) in enumerate(entries):
                            if DIRECT_HEADER.unpack(direct_read(source,DIRECT_HEADER.size)) != (stream_index,offset,0):
                                raise BackupError('Ungültiger Dateianfang im Connector-Stream.')
                            received_version = direct_read(source,32).hex()
                            if version is not None and received_version != version:
                                raise DirectSourceConflict(f'„{path}“ wurde während der Übertragung geändert.')
                            version = received_version
                            if scratch is None:
                                with tempfile.NamedTemporaryFile(prefix='.connector-',dir=scratch_folder,delete=False) as fresh:
                                    scratch = Path(fresh.name)
                            with scratch.open('r+b') as out:
                                out.seek(offset)
                                out.truncate()
                                while offset < size:
                                    length = min(DIRECT_FRAME,size-offset)
                                    if DIRECT_HEADER.unpack(direct_read(source,DIRECT_HEADER.size)) != (stream_index,offset,length):
                                        raise BackupError('Ungültiger Dateiabschnitt im Connector-Stream.')
                                    digest = hashlib.sha256()
                                    remaining = length
                                    while remaining:
                                        block = direct_read(source,min(65536,remaining))
                                        out.write(block)
                                        digest.update(block)
                                        remaining -= len(block)
                                    if direct_read(source,32) != digest.digest():
                                        raise EOFError(f'Die Prüfsumme eines Abschnitts von „{path}“ stimmt nicht.')
                                    offset += length
                                    report(length)
                            if stream_index == len(entries)-1:
                                if DIRECT_HEADER.unpack(direct_read(source,DIRECT_HEADER.size)) != DIRECT_END or source.read(1):
                                    raise BackupError('Der Connector-Stream enthält keinen gültigen Abschluss.')
                            os.utime(scratch, (modified,modified))
                            os.replace(scratch, target / (stored_names or {}).get(path,path))
                            index += 1
                            offset = 0
                            version = scratch = None
                isolated = False
                retries = 0
            except DirectSourceConflict as error:
                scope = f'Datei „{entries[0][0]}“' if len(entries) == 1 else f'Dateigruppe ab „{entries[0][0]}“'
                raise DirectSourceConflict(f'{error} Betroffen ist die {scope}.') from error
            except (EOFError, http.client.HTTPException, TimeoutError, ConnectionError, zlib.error, ssl.SSLError) as error:
                retries = 0 if (index,offset) > previous else retries + 1
                if retries >= 3:
                    if isolated:
                        raise BackupError(f'Der HTTPS-Download konnte bei „{group[index][0]}“ selbst einzeln nicht fortgesetzt werden.') from error
                    # Preserve the last verified block while retrying the affected file on its own.
                    isolated = True
                    retries = 0
                    progress(f'Datei einzeln über HTTPS weiterladen · {group[index][0]}')
                    continue
                progress(f'HTTPS-Download ab geprüftem Abschnitt fortsetzen · {group[index][0]}')
    finally:
        if scratch is not None:
            scratch.unlink(missing_ok=True)


def direct_download(profile, key, target, downloads, *, phase='Dateien über den direkten Connector sichern', scratch_folder=None, open_stream=None,
                    original_names=None):
    meter = ProgressMeter(phase,sum(size for _,_,size,_ in downloads))
    scratch_folder = scratch_folder if scratch_folder is not None else target.parent.parent
    received = 0

    def report(length):
        nonlocal received
        received += length
        meter.update(received)

    group = []
    bytes_reserved = 0
    stored_names = {original: stored for stored, original in (original_names or {}).items()}
    for _,path,size,modified in downloads:
        stored = path.relative_to(target).as_posix()
        entry = [(original_names or {}).get(stored,stored),size,modified]
        entry_size = len(json.dumps(entry,ensure_ascii=False).encode()) + 1
        if group and (len(group) >= 1024 or bytes_reserved + entry_size > 1024 * 1024):
            direct_file_group(profile,key,target,group,scratch_folder,report,open_stream,stored_names)
            group, bytes_reserved = [], 0
        group.append(entry)
        bytes_reserved += entry_size
    if group:
        direct_file_group(profile,key,target,group,scratch_folder,report,open_stream,stored_names)
    meter.update(received,force=True)


def backup_website_over_https(profile, key, target, patterns, *, connector_metadata=None):
    for attempt in range(3):
        try:
            return ftps_website(profile,'',target,patterns,connector_key=key,connector_metadata=connector_metadata)
        except DirectSourceConflict:
            if attempt == 2:
                raise
            progress('Dateiliste nach HTTPS-Lesekonflikt neu laden')


def backup_website_over_sftp(profile, target, patterns, dry_run, *, password=''):
    with sftp_tree(profile, password) as tree:
        return ftps_website(profile, password, target, patterns, sftp=tree, dry_run=dry_run)


def wordpress_database_error(response):
    media_type = response.getheader('Content-Type', '').split(';', 1)[0].strip().lower()
    if media_type != 'application/json':
        return None
    with contextlib.suppress(BackupError, ValueError, EOFError, OSError, zlib.error, http.client.HTTPException):
        with wordpress_body(response) as source:
            data = source.read(4097)
        if len(data) <= 4096:
            error = json.loads(data)
            if isinstance(error, dict):
                return error
    return None


def check_wordpress_database(response, phase, error=None, *, use_device=False):
    if response.status == 200:
        return
    if response.status == 404:
        raise BackupError('Der DIRSCHL Backup Connector ist an dieser WordPress-Adresse nicht aktiv.')
    if response.status in (401, 403):
        if use_device:
            raise BackupError('WordPress lehnt den Connector-Schlüssel ab. Kopplung, Uhrzeit und Plugin-Version prüfen.')
        raise BackupError('WordPress lehnt den Zugriff ab. Benutzer, Anwendungskennwort und Rolle DIRSCHL Backup prüfen.')
    if error is None:
        error = wordpress_database_error(response)
    if error and error.get('code') in ('dirschl_backup_export_failed', 'dirschl_backup_temporary_file'):
        message = error.get('message')
        if isinstance(message, str) and message.strip():
            raise BackupError(message.strip()[:350])
    detail = ' Bitte das PHP-Fehlerprotokoll des Webservers prüfen.' if response.status >= 500 else ''
    raise BackupError(f'{phase} fehlgeschlagen (HTTP {response.status}).{detail}')


def wordpress_sql_packets(response, target):
    if response.getheader('Content-Type', '').split(';', 1)[0].strip() != 'application/vnd.dirschl-backup.sql-stream' \
            or response.getheader('X-DIRSCHL-Backup-Protocol') != 'sql-stream/1':
        raise BackupError('Der WordPress-Connector hat keinen unterstützten SQL-Stream geliefert.')
    meter = ProgressMeter('WordPress-Datenbank streamen')
    digest = hashlib.sha256()
    received = 0
    with target.open('xb') as stream:
        try:
            with wordpress_body(response) as source:
                while True:
                    header = source.read(4)
                    if len(header) != 4:
                        raise BackupError('Der WordPress-SQL-Stream endet ohne bestätigtes Abschlusspaket.')
                    size = int.from_bytes(header, 'big')
                    if size == 0:
                        break
                    if size > 65536:
                        raise BackupError('Der WordPress-SQL-Stream enthält ein ungültiges Paket.')
                    packet = source.read(size)
                    if len(packet) != size:
                        raise BackupError('Ein Paket des WordPress-SQL-Streams ist unvollständig.')
                    stream.write(packet)
                    digest.update(packet)
                    received += size
                    meter.update(received)
                final = source.read(52)
                expected = f'{received:020d}'.encode('ascii') + digest.digest()
                if not received or final != expected or source.read(1):
                    raise BackupError('Länge oder Prüfsumme des WordPress-SQL-Streams stimmt nicht.')
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    meter.update(received, total=received, force=True)
    return {'database':'WordPress-SQL-Stream abgeschlossen'}


def wordpress_database(profile, password, *, probe, target):
    use_device = profile.get('wordpressAuthentication') == 'connectorKey'
    try:
        if not probe:
            progress('WordPress-Datenbankexport vorbereiten')
            with wordpress_response(profile, password, '/database/stream', compressed=True) as response:
                if response.status == 409:
                    error = wordpress_database_error(response) or {}
                    if error.get('code') != 'dirschl_backup_stream_requires_innodb':
                        check_wordpress_database(response, 'WordPress-SQL-Stream', error, use_device=use_device)
                elif response.status not in (404, 405):
                    check_wordpress_database(response, 'WordPress-SQL-Stream', use_device=use_device)
                    return wordpress_sql_packets(response, target)
            progress('WordPress-Datenbankexport im Kompatibilitätsmodus vorbereiten')
        route = '/database/' + ('probe' if probe else 'export')
        with wordpress_response(profile, password, route, timeout=15 if probe else 120) as response:
            phase = 'WordPress-Datenbankprüfung' if probe else 'WordPress-SQL-Export im Kompatibilitätsmodus'
            check_wordpress_database(response, phase, use_device=use_device)
            if probe:
                details = json.loads(response.read(4096))
                if not isinstance(details, dict) or details.get('protocol') != 1 or type(details.get('tables')) is not int or details['tables'] < 1:
                    raise BackupError('Die Antwort des WordPress-Connectors ist ungültig.')
                consistency = 'Lesesperre beim Export' if details.get('readLock') else 'InnoDB, Export per Transaktion'
                return {'database':f"{details['tables']} WordPress-Tabellen ({consistency})"}
            content_type = response.getheader('Content-Type', '').split(';', 1)[0].strip()
            # Proxies may reframe the response and remove the HTTP Content-Length.
            declared_length = response.getheader('X-DIRSCHL-Backup-Bytes') or response.getheader('Content-Length', '')
            checksum = response.getheader('X-DIRSCHL-Backup-SHA256', '')
            if content_type != 'application/sql' or not re.fullmatch(r'[1-9][0-9]{0,15}', declared_length) or not re.fullmatch(r'[a-f0-9]{64}', checksum):
                raise BackupError('Der WordPress-Connector hat keinen prüfbaren SQL-Export geliefert.')
            total = int(declared_length)
            meter = ProgressMeter('WordPress-Datenbank laden', total)
            digest = hashlib.sha256()
            received = 0
            with target.open('xb') as stream:
                try:
                    while block := response.read(256 * 1024):
                        stream.write(block)
                        digest.update(block)
                        received += len(block)
                        meter.update(received)
                    if received != total or digest.hexdigest() != checksum:
                        raise BackupError('Der WordPress-Datenbankexport ist unvollständig oder seine Prüfsumme stimmt nicht.')
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise
            meter.update(received, force=True)
            return {'database':'WordPress-SQL-Export abgeschlossen'}
    except TimeoutError as error:
        raise BackupError('Der WordPress-Connector antwortet nicht rechtzeitig.') from error
    except ssl.SSLError as error:
        raise BackupError('Die HTTPS-Verbindung zum WordPress-Connector konnte nicht verifiziert werden.') from error
    except (OSError, ValueError, EOFError, zlib.error, http.client.HTTPException) as error:
        raise BackupError('Der WordPress-Datenbankexport konnte nicht vollständig abgerufen werden.') from error


def database_ssh_access(profile):
    access = profile.get('databaseSSHAccess')
    if access is not None:
        return access
    if profile['transport'] in ('ssh', 'sftp'):
        return profile
    raise BackupError('Bitte unter Profil → Datenbank den SSH-Zugang für die Datenbank eintragen.')


def database(profile, secrets, *, probe, target):
    mode = profile['databaseMode']
    if mode == 'none':
        return {'database':'Keine Datenbank ausgewählt'}
    if mode == 'wordpressHTTPS':
        return wordpress_database(profile, secrets.get('databasePassword',''), probe=probe, target=target)
    if mode == 'manual':
        source = Path(profile['manualDump'])
        if not profile['manualDump'] or not source.is_file() or source.stat().st_size == 0:
            raise BackupError('Bitte einen vorhandenen SQL-Export auswählen.')
        opener = gzip.open if source.suffix.lower() == '.gz' else open
        with opener(source, 'rb') as stream:
            prefix = stream.read(64 * 1024)
            if not re.search(rb'\b(?:CREATE\s+TABLE|INSERT\s+INTO|--\s+(?:MariaDB|MySQL|phpMyAdmin))\b', prefix, re.I):
                raise BackupError('Die gewählte Datei beginnt nicht mit einem erkennbaren SQL-Export.')
            if not probe:
                with watch_size(target, 'SQL-Datei übernehmen'), target.open('xb') as sql:
                    sql.write(prefix)
                    shutil.copyfileobj(stream, sql)
        return {'database':'Lokaler SQL-Export'}

    tls = mode == 'directTLS'
    data = {'mode':mode, 'probe':probe, 'tls':tls,
            'settings':{'host':profile['dbHost'], 'port':profile.get('dbPort') or 3306,
                        'name':profile['dbName'], 'user':profile['dbUser'], 'password':secrets.get('databasePassword','')}}
    helper = (HERE / 'database.php').read_text(encoding='utf-8')
    if tls:
        if profile['dbHost'] in ('localhost','127.0.0.1','::1') or not profile['dbHost']:
            raise BackupError('Für direkten TLS-Zugriff den Datenbankserver des Hosters angeben.')
        command = [executable('php'), str(HERE / 'database.php')]
    else:
        access = database_ssh_access(profile)
        if not (access.get('host') or '').strip():
            raise BackupError('Bitte unter Profil → Datenbank den SSH-Zugang für die Datenbank eintragen.')
        if mode != 'explicitSSH':
            data['root'] = site_root(access, ssh=True)
        ssh, destination = ssh_settings(access)
        php_candidates = ['php'] + [name for minor in range(5, -1, -1)
                                    for name in (f'php8{minor}', f'php8.{minor}')]
        check = "exit(PHP_VERSION_ID >= 80000 && extension_loaded('mysqli') && function_exists('proc_open') ? 0 : 1);"
        script = shlex.quote(helper.removeprefix('<?php'))
        missing = shlex.quote('Für den SQL-Export über SSH wird PHP 8 oder neuer mit mysqli und proc_open benötigt.')
        remote = (f'for php_cli in {shlex.join(php_candidates)}; do '
                  f'if "$php_cli" -r {shlex.quote(check)} </dev/null >/dev/null 2>&1; then '
                  f'exec "$php_cli" -d display_errors=stderr -r {script}; fi; done; '
                  f'printf "%s\\n" {missing} >&2; exit 1')
        command = ssh + [destination, remote]
    payload = json.dumps(data).encode()
    if probe:
        details = json.loads(run(command, payload=payload, timeout=35))
        note = 'gemischt, Lesesperre beim Export' if details['readLock'] else 'InnoDB, Export per Transaktion'
        return {'database':f"{details['tables']} Tabellen ({note})"}
    with watch_size(target, 'Datenbank exportieren'), target.open('xb') as stream:
        run(command, payload=payload, output=stream, timeout=2700)
    if target.stat().st_size == 0:
        raise BackupError('Der SQL-Export ist leer.')
    return {'database':'SQL-Export abgeschlossen'}


def backup_path(payload):
    destination = payload['destination']
    if not destination or not Path(destination).is_dir():
        raise BackupError('Bitte einen erreichbaren Sicherungsordner auswählen.')
    identifier = payload['profile']['id'].lower()
    if not re.fullmatch(r'[a-f0-9-]{36}', identifier):
        raise BackupError('Ungültige Profilkennung.')
    return Path(destination).resolve(), identifier


BACKUP_OWNER_MARKER = '.dirschl-backup-profile.json'
PLAIN_CASE_IMAGE = 'Sicherungsstände.apfs.sparsebundle'
PLAIN_CASE_MOUNT = '.case-sensitive-snapshots'


def backup_folder_owner(folder, *, profile_name=None):
    marker = folder / BACKUP_OWNER_MARKER
    if folder.is_symlink() or not folder.is_dir() or marker.is_symlink() or not marker.is_file():
        return None
    try:
        ownership = json.loads(marker.read_text(encoding='utf-8'))
        if profile_name is not None and ownership.get('name', '').casefold() != profile_name.casefold():
            return None
        return str(uuid.UUID(ownership['id']))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def profile_storage(payload, *, create=False):
    destination, identifier = backup_path(payload)
    linked = payload['profile'].get('linkedBackupFolder')
    if linked is not None:
        try:
            owner = str(uuid.UUID(linked['owner']))
            name = linked['name']
            if not isinstance(name,str) or not name or '/' in name or name in ('.','..'):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise BackupError('Die Zuordnung des Sicherungsordners ist ungültig.') from error
        root = destination / name
        if backup_folder_owner(root) != owner:
            raise BackupError('Der zugeordnete Sicherungsordner ist am Ziel nicht verfügbar oder gehört zu einer anderen Kennung.')
        return root, destination / 'DIRSCHL Backup' / owner
    profile_name = payload['profile']['name']
    name = re.sub(r'[^\w.-]+', '-', profile_name).strip('.-')[:80] or 'Website'
    root = destination / name
    if create:
        owner = backup_folder_owner(root, profile_name=profile_name)
        if owner and owner != identifier:
            raise BackupError(
                f'„{name}“ ist bereits ein Sicherungsordner mit einer früheren Profilkennung. '
                'Unter Profil → Sicherungsumfang → Vorhandenen Sicherungsordner zuordnen … den gewünschten Ordner wählen.'
            )
    for candidate in destination.iterdir():
        if backup_folder_owner(candidate) == identifier:
            return candidate, destination / 'DIRSCHL Backup' / identifier
    if create:
        for label in (name, f'{name}-{identifier[:8]}', f'{name}-{identifier}'):
            root = destination / label
            try:
                root.mkdir(mode=0o700)
            except FileExistsError:
                if backup_folder_owner(root) == identifier:
                    break
                continue
            (root / BACKUP_OWNER_MARKER).write_text(
                json.dumps({'id':identifier, 'name':profile_name}, ensure_ascii=False), encoding='utf-8')
            break
        else:
            raise BackupError('Für dieses Profil konnte kein eigener Sicherungsordner angelegt werden.')
    elif root.exists() or root.is_symlink():
        # A same-name folder may belong to another project and must not be used.
        root = destination / f'.profil-{identifier}-noch-nicht-angelegt'
    return root, destination / 'DIRSCHL Backup' / identifier


def active_backup_paths(payload):
    targets = list(payload.get('activeBackupTargets') or [])
    for candidate in payload.get('possibleBackgroundTargets') or []:
        try:
            with backup_locks(candidate, existing_only=True):
                pass
        except BackupInProgress:
            targets.append(candidate)
        except (BackupError, OSError):
            continue
    if not targets:
        return ()
    paths = {work_directory().resolve()}
    for target in targets:
        with contextlib.suppress(BackupError, OSError):
            paths.update(path.resolve() for path in profile_storage(target))
    return paths


def require_outside_backups(path, protected, *, include_ancestors=True):
    if not protected:
        return
    # Case- and normalization-insensitive Mac volumes can have multiple spellings for one path.
    target = Path(unicodedata.normalize('NFC',str(path)).casefold())
    for root in protected:
        normalized = Path(unicodedata.normalize('NFC',str(root)).casefold())
        if target.is_relative_to(normalized) or (include_ancestors and normalized.is_relative_to(target)):
            raise BackupError('Dieser Pfad gehört zu einem laufenden Sicherungsziel. Versuche es nach der Sicherung erneut.')


def restic(payload, repo, *, create=False):
    password = payload.get('repositoryPassword', '')
    if not password:
        raise BackupError('Bitte ein Kennwort für die verschlüsselte Sicherung speichern.')
    if create:
        repo.mkdir(parents=True, exist_ok=True, mode=0o700)
    binary = HERE.parent / 'Helpers' / 'restic'
    if not binary.is_file():
        binary = HERE / 'restic'
    args = [str(binary if binary.is_file() else Path(executable('restic'))), '--repo', str(repo)]
    env = {**os.environ, 'RESTIC_PASSWORD':password}
    if create and not (repo / 'config').exists():
        if any(repo.iterdir()):
            raise BackupError('Das Ziel enthält Dateien, aber kein geöffnetes Backup-Archiv.')
        run(args+['init'], env=env, timeout=60)
    return args, env


def snapshot_list(args, env):
    snapshots = json.loads(run(args+['snapshots','--json'], env=env, timeout=90)) or []
    return sorted(snapshots, key=lambda x:x['time'], reverse=True)


def run_restic_progress(args, env, phase, **options):
    progress(phase)

    def observe(line):
        try:
            record = json.loads(line)
        except ValueError:
            return
        if record.get('message_type') == 'status':
            done = record.get('bytes_done', record.get('bytes_restored'))
            elapsed = record.get('seconds_elapsed')
            speed = done / elapsed if done and elapsed else None
            progress(phase, done, record.get('total_bytes'), speed)

    return run(args, env={**env, 'RESTIC_PROGRESS_FPS':'2'}, observe=observe, timeout=7200, **options)


def plain_list(root):
    if not root.is_dir():
        return []
    snapshots = []
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch(r'plain-[0-9a-f]{32}', folder.name):
            continue
        metadata = json.loads((folder/'backup.json').read_text(encoding='utf-8'))
        has_database = metadata['databaseIncluded']
        has_files = metadata.get('filesIncluded', True)
        tag = 'dateien-und-datenbank' if has_database and has_files else 'nur-datenbank' if has_database else 'nur-dateien'
        snapshot = {'id':folder.name, 'time':metadata['date'], 'folder':str(folder), 'tag':tag,
                    'databaseDate':metadata.get('databaseDate', metadata['date']) if has_database else None,
                    'databaseIdentity':metadata.get('databaseIdentity')}
        if version := connector_release(metadata.get('directConnectorVersion')):
            snapshot['directConnectorVersion'] = version
        snapshots.append(snapshot)
    return sorted(snapshots, key=lambda x:x['time'], reverse=True)


def plain_snapshots(root, case_volume=None):
    snapshots = plain_list(root/'Sicherungsstände')
    if case_volume is None:
        case_volume = plain_case_volume(root)
    if case_volume is not None:
        snapshots.extend(plain_list(case_volume/'Sicherungsstände'))
    return sorted(snapshots, key=lambda x:x['time'], reverse=True)


def copy_directory(source, destination, *, contents=False):
    # APFS clones files when possible. cp falls back to copying on other volumes.
    origin = str(source) + '/.' if contents else str(source)
    run(['/bin/cp','-cRpP',origin,str(destination)], timeout=7200)


def is_finder_metadata(path):
    if path.name != '.DS_Store' or path.is_symlink() or not path.is_file():
        return False
    with path.open('rb') as stream:
        return stream.read(8) == b'\x00\x00\x00\x01Bud1'


def integrity(folder, phase, *, finder_metadata=None):
    entries = {}
    regular = []
    total = 0
    for directory, dirs, files in os.walk(folder, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            relative = path.relative_to(folder).as_posix()
            if relative == 'integrity.json':
                continue
            if path.is_symlink():
                entries[relative] = ['link', os.readlink(path)]
            elif path.is_dir():
                entries[relative] = ['directory']
            elif is_finder_metadata(path):
                if finder_metadata is not None:
                    finder_metadata.add(relative)
            elif path.is_file():
                regular.append((relative, path))
                total += path.stat().st_size
            else:
                raise BackupError('Der Sicherungsordner enthält einen Dateityp ohne Prüfsumme.')
    meter = ProgressMeter(phase, total)
    done = 0
    for relative, path in regular:
        checksum = hashlib.sha256()
        with path.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                checksum.update(block)
                done += len(block)
                meter.update(done)
        entries[relative] = ['sha256', checksum.hexdigest()]
    meter.update(done, force=True)
    return entries


def verify_plain(folder, phase, *, expected=None, discard_finder_metadata=False):
    if expected is None:
        expected = json.loads((folder/'integrity.json').read_text(encoding='utf-8'))
    finder_metadata = set()
    actual = integrity(folder, phase, finder_metadata=finder_metadata)
    if finder_metadata:
        # Older manifests included Finder metadata as ordinary files.
        expected = {path: value for path, value in expected.items()
                    if path not in finder_metadata or value[0] != 'sha256'}
    if actual != expected:
        missing = expected.keys() - actual.keys()
        extra = actual.keys() - expected.keys()
        changed = (path for path in actual.keys() & expected.keys() if actual[path] != expected[path])
        details = []
        for label, paths in (('Fehlend', missing), ('Zusätzlich', extra), ('Verändert', changed)):
            paths = sorted(paths)
            if paths:
                details.append(f'{label} ({len(paths)}): ' + ', '.join(repr(path) for path in paths[:3]))
        raise BackupError(f'Die Prüfsummen für {folder.name} stimmen nicht mit dem Sicherungsstand überein.\n\n'
                          + '\n'.join(details))
    if discard_finder_metadata:
        for path in finder_metadata:
            (folder/path).unlink()


def backup_database(profile, payload, workspace):
    sql = workspace/'database.sql'
    ready = workspace/'database-ready.json'
    writing = workspace/'database-ready.tmp'
    address = {key:profile.get(key) for key in ('databaseMode','dbHost','dbPort','dbName','dbUser',
               'wordpressURL','wordpressUser','manualDump','transport','host','port','user','sshAlias','root')}
    if profile['databaseMode'] == 'wordpressHTTPS' and profile.get('wordpressAuthentication') == 'connectorKey':
        address['wordpressAuthentication'] = 'connectorKey'
    if profile['databaseMode'] in ('wordpress', 'matomo', 'secureTransfer', 'explicitSSH') and profile.get('databaseSSHAccess') is not None:
        access = database_ssh_access(profile)
        address = {key:access.get(key) for key in ('host','port','user','sshAlias','root')}
        address['databaseMode'] = profile['databaseMode']
        if profile['databaseMode'] == 'explicitSSH':
            address.update({key:profile.get(key) for key in ('dbHost','dbPort','dbName','dbUser')})
    source = hashlib.sha256(json.dumps(address, sort_keys=True).encode()).hexdigest()

    def checksum():
        digest = hashlib.sha256()
        with sql.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        return digest.hexdigest()

    if not ready.is_symlink() and not sql.is_symlink():
        with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
            state = json.loads(ready.read_text(encoding='utf-8'))
            age = datetime.now(timezone.utc) - datetime.fromisoformat(state['date'])
            if (state['source'] == source and 0 <= age.total_seconds() < 5 * 86400
                    and sql.is_file() and sql.stat().st_size == state['size'] > 0):
                progress('Vorhandenen SQL-Export für die Fortsetzung prüfen')
                if checksum() == state['sha256']:
                    return sql, state['date'], {'database':'Geprüften SQL-Export weiterverwendet'}

    ready.unlink(missing_ok=True)
    writing.unlink(missing_ok=True)
    sql.unlink(missing_ok=True)
    date = datetime.now(timezone.utc).isoformat()
    try:
        result = database(profile, payload, probe=False, target=sql)
        size = sql.stat().st_size
        if not size:
            raise BackupError('Der SQL-Export ist leer.')
        state = {'source':source, 'date':date, 'size':size, 'sha256':checksum()}
        with writing.open('x', encoding='utf-8') as stream:
            json.dump(state,stream)
        writing.replace(ready)
    finally:
        if not ready.is_file():
            writing.unlink(missing_ok=True)
            sql.unlink(missing_ok=True)
    return sql, date, result


def work_directory():
    native = Path(os.environ.get('DIRSCHL_BACKUP_WORK_DIR', Path.home() / 'Library/Application Support/DIRSCHL Backup/Work'))
    native.mkdir(parents=True, mode=0o700, exist_ok=True)
    return native


def case_sensitive_image(native, key):
    return native / f'.case-{key}.sparsebundle'


def create_case_sensitive_image(image, capacity_mib):
    if image.is_symlink() or (image.exists() and not image.is_dir()):
        raise BackupError('Das Arbeitsabbild darf nur ein lokales, von DIRSCHL Backup erstelltes Sparsebundle sein.')
    if not image.exists():
        with tempfile.TemporaryDirectory(prefix='.case-create-',dir=image.parent) as folder:
            pending = Path(folder) / image.name
            run(['/usr/bin/hdiutil','create','-quiet','-type','SPARSEBUNDLE','-fs','Case-sensitive APFS',
                 '-size',f'{capacity_mib}m','-volname','DIRSCHL Backup Case Sensitive',str(pending)],timeout=120)
            pending.rename(image)


def attach_case_sensitive_image(image, mount):
    run(['/usr/bin/hdiutil','attach','-quiet','-nobrowse','-noautoopen','-mountpoint',str(mount),str(image)],timeout=120)
    if not mount.is_mount():
        raise BackupError('Das Arbeitsabbild konnte nicht eingehängt werden.')
    name_key = backup_name_key(mount)
    if name_key('Services') == name_key('services'):
        raise BackupError('Das Arbeitsvolume unterscheidet Groß- und Kleinschreibung nicht.')


@contextlib.contextmanager
def case_sensitive_workspace(native, key, *, keep_image=False):
    image = case_sensitive_image(native, key)
    create_case_sensitive_image(image, shutil.disk_usage(native).free // (1024 * 1024))
    mount = Path(tempfile.mkdtemp(prefix='.case-mount-',dir=native))
    completed = False
    try:
        attach_case_sensitive_image(image, mount)
        yield mount
        completed = True
    finally:
        try:
            if mount.is_mount():
                run(['/usr/bin/hdiutil','detach','-quiet',str(mount)],timeout=60)
        finally:
            with contextlib.suppress(OSError):
                mount.rmdir()
    if completed and not keep_image:
        shutil.rmtree(image)


def plain_case_volume(root, *, create=False):
    image = root/PLAIN_CASE_IMAGE
    if not create and not (image.exists() or image.is_symlink()):
        return None
    if sys.platform != 'darwin' or image.is_symlink():
        raise BackupError('Das case-sensitive Sicherungsabbild kann auf diesem Ziel nicht geöffnet werden.')
    mount = root/PLAIN_CASE_MOUNT
    lock_key = hashlib.sha256(os.fsencode(root)).hexdigest()
    with (work_directory()/f'case-volume-{lock_key}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if mount.is_symlink():
            raise BackupError('Der Einhängeordner des Sicherungsabbilds ist ein symbolischer Link.')
        if mount.is_mount():
            attached = plistlib.loads(run(['/usr/bin/hdiutil','info','-plist'],timeout=20))
            for record in attached.get('images', []):
                if Path(record.get('image-path','')).resolve() == image and any(
                    entity.get('mount-point') == str(mount) for entity in record.get('system-entities', [])
                ):
                    return mount
            raise BackupError('Am Einhängeordner ist ein anderes Volume eingehängt.')
        if not create and not image.is_dir():
            raise BackupError('Das case-sensitive Sicherungsabbild ist nicht verfügbar.')
        mount.mkdir(mode=0o700,exist_ok=True)
        if any(mount.iterdir()):
            raise BackupError('Der Einhängeordner des Sicherungsabbilds ist nicht leer.')
        if create:
            create_case_sensitive_image(image, shutil.disk_usage(root).total // (1024 * 1024))
        progress('Sicherungsvolume für Groß- und Kleinschreibung öffnen')
        try:
            attach_case_sensitive_image(image,mount)
        except BaseException:
            if mount.is_mount():
                run(['/usr/bin/hdiutil','detach','-quiet',str(mount)],timeout=60)
            raise
        return mount


class BackupInProgress(BackupError):
    pass


@contextlib.contextmanager
def backup_locks(payload, *, existing_only=False):
    _, identifier = backup_path(payload)
    linked = payload['profile'].get('linkedBackupFolder')
    try:
        owner = str(uuid.UUID(linked['owner'])) if linked is not None else identifier
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise BackupError('Die Zuordnung des Sicherungsordners ist ungültig.') from error
    native = work_directory()
    with contextlib.ExitStack() as context:
        for key in sorted({identifier, owner}):
            path = native / (key + '.lock')
            if existing_only and not path.is_file():
                continue
            lock = context.enter_context(path.open('a'))
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise BackupInProgress('Für dieses Profil oder den zugeordneten Ordner läuft bereits eine Sicherung.') from error
        yield


@contextlib.contextmanager
def backup_workspace(payload, root, encrypted, patterns, *, case_sensitive=False, include_files=True, plain_volume=None):
    profile = payload['profile']
    native = work_directory()
    connection = {key:profile.get(key) for key in ('id','transport','host','user','port','root','implicitTLS')}
    if profile['transport'] in ('ssh','sftp') and profile.get('sshAlias'):
        connection['sshAlias'] = profile['sshAlias']
    if include_files and profile['transport'] == 'https':
        connection['connector'] = direct_identity(profile)
    # File transports reconcile removed paths before publishing a snapshot.
    # An edited exclusion list can therefore reuse this source's completed files.
    scope = [] if include_files else ['database-only']
    key = hashlib.sha256(json.dumps([connection,str(root),encrypted,*scope],sort_keys=True).encode()).hexdigest()[:20]
    older_key = hashlib.sha256(json.dumps([connection,str(root),patterns,sorted(folder_exclusions(profile)),encrypted,*scope],sort_keys=True).encode()).hexdigest()[:20]
    identifier = uuid.UUID(profile['id']).hex
    with contextlib.ExitStack() as context:
        parent = native if encrypted else plain_volume or root
        marker = native / f'.case-sensitive-{identifier}'
        if include_files and encrypted and (case_sensitive or marker.is_file()) and sys.platform == 'darwin':
            progress('Arbeitsvolume für Groß- und Kleinschreibung öffnen')
            parent = context.enter_context(case_sensitive_workspace(native,key))
            if not marker.exists():
                marker.touch(exist_ok=False)
        workspace = parent / f'.in-arbeit-{key}'
        previous_workspace = parent / f'.in-arbeit-{older_key}'
        if workspace.is_symlink():
            raise BackupError('Der Zwischenordner darf kein symbolischer Link sein.')
        if not workspace.exists() and previous_workspace.is_dir() and not previous_workspace.is_symlink():
            previous_workspace.rename(workspace)
        regular_stage = None
        if plain_volume is not None:
            regular_stage = next((path for path in (root/f'.in-arbeit-{key}',root/f'.in-arbeit-{older_key}')
                                  if path.is_dir() and not path.is_symlink()),None)
            if regular_stage is not None and not workspace.exists():
                progress('Vorhandenen Zwischenstand auf das Sicherungsvolume übernehmen')
                with tempfile.TemporaryDirectory(prefix='.case-resume-',dir=parent) as temporary:
                    pending = Path(temporary)/'work'
                    copy_directory(regular_stage,pending)
                    pending.rename(workspace)
        workspace.mkdir(mode=0o700, exist_ok=True)
        stage = workspace / 'snapshot'
        if stage.is_symlink():
            raise BackupError('Der Zwischenstand darf kein symbolischer Link sein.')
        resumed = (stage/'site').is_dir() or (workspace/'database-ready.json').is_file()
        stage.mkdir(mode=0o700, exist_ok=True)
        sql = stage/'database.sql'
        sql.unlink(missing_ok=True)
        try:
            yield stage, resumed
        except BaseException:
            sql.unlink(missing_ok=True)
            raise
        else:
            shutil.rmtree(workspace)
            if regular_stage is not None:
                shutil.rmtree(regular_stage)


def snapshot_source(payload, root, legacy, identifier):
    if re.fullmatch(r'plain-[a-f0-9]{32}', identifier):
        source = root/'Sicherungsstände'/identifier
        if not source.is_symlink() and source.is_dir():
            return source, None
        case_volume = plain_case_volume(root)
        if case_volume is not None:
            source = case_volume/'Sicherungsstände'/identifier
            if not source.is_symlink() and source.is_dir():
                return source, None
        raise BackupError('Dieser Sicherungsordner ist nicht verfügbar.')
    if not re.fullmatch(r'[a-f0-9]{64}', identifier):
        raise BackupError('Bitte einen Sicherungsstand auswählen.')
    repos = [location for location in (root/'Verschlüsselt',legacy) if (location/'config').is_file()]
    for location in repos:
        args,env = restic(payload,location)
        if len(repos)==1 or any(snapshot['id']==identifier for snapshot in snapshot_list(args,env)):
            return None, (args,env)
    raise BackupError('Dieser verschlüsselte Sicherungsstand ist nicht verfügbar.')


def matching_preview_metadata(size, modified, expected_size, expected_modified):
    if size != expected_size or modified is None:
        return False
    if float(expected_modified).is_integer():
        return math.floor(modified) == expected_modified
    return abs(modified - expected_modified) <= 0.000001


def restic_modified(value):
    if not isinstance(value, str):
        return None
    timestamp = re.sub(r'\.(\d+)', lambda match: '.' + match[1][:6].ljust(6, '0'), value)
    with contextlib.suppress(ValueError, OverflowError, OSError):
        return datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp()
    return None


def preview_saved_file(payload):
    options = payload.get('fileAction') or {}
    directory = manager_path(options.get('directory', ''), allow_root=True)
    paths = manager_selection(options, directory)
    size, modified = options.get('previewSize'), options.get('previewModified')
    if len(paths) != 1 or type(size) is not int or size < 0 or type(modified) not in (int, float) or not math.isfinite(modified):
        return {'previewFile':None, 'previewSource':'missing'}
    relative = 'site/' + paths[0]
    root, legacy = profile_storage(payload)
    for snapshot in plain_snapshots(root):
        if snapshot['tag'] == 'nur-datenbank':
            continue
        path = Path(snapshot['folder']) / relative
        try:
            if path.resolve(strict=True) != path:
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and matching_preview_metadata(info.st_size, info.st_mtime, size, modified):
                return {'previewFile':str(path), 'previewSource':'backup'}
        except OSError:
            continue

    for identifier in payload.get('previewSnapshots') or []:
        try:
            _, command = snapshot_source(payload, root, legacy, identifier)
            if command is None:
                continue
            args, env = command
            selector = '/' + relative
            listing = run(args + ['ls', '--json', identifier, selector], env=env, timeout=10)
            for line in listing.splitlines():
                item = json.loads(line)
                if item.get('path') != selector or item.get('type') != 'file':
                    continue
                if not matching_preview_metadata(item.get('size'), restic_modified(item.get('mtime')), size, modified):
                    break
                folder = Path(tempfile.mkdtemp(prefix='dirschl-vorschau-'))
                try:
                    target = folder / Path(relative).name
                    run(args + ['dump', identifier, selector, '--target', str(target)], env=env, timeout=120)
                    if not target.is_file() or target.stat().st_size != size:
                        raise BackupError('Die Archivdatei konnte nicht vollständig gelesen werden.')
                    return {'previewFile':str(target), 'previewFolder':str(folder), 'previewSource':'backup'}
                except BaseException:
                    shutil.rmtree(folder)
                    raise
        except (BackupError, OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return {'previewFile':None, 'previewSource':'missing'}


def archive_entries(payload, directory, emit=None, *, missing_is_empty=False):
    root, legacy = profile_storage(payload)
    source, command = snapshot_source(payload,root,legacy,payload.get('snapshot') or '')
    if source is not None:
        site = source/'site'
        folder = site/directory
        if site.resolve(strict=True) != site:
            raise BackupError('Dieser Ordner ist im Sicherungsstand nicht verfügbar.')
        try:
            resolved = folder.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            if missing_is_empty:
                return {'entries':[]}
            raise
        if resolved != folder or not folder.is_dir():
            if missing_is_empty and resolved == folder:
                return {'entries':[]}
            raise BackupError('Dieser Ordner ist im Sicherungsstand nicht verfügbar.')
        if emit is not None:
            return scan_tree(LocalFileTree(site), emit, directory)
        with os.scandir(folder) as listing:
            entries = []
            for entry in listing:
                is_directory = entry.is_dir(follow_symlinks=False)
                if is_directory or entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    entries.append(browser_entry(entry.name,directory,'dir' if is_directory else 'file',
                                                 info.st_size,info.st_mtime))
    else:
        args, env = command
        parent = '/site' + ('/' + directory if directory else '')
        entries = []

        def append_entry(line):
            item = json.loads(line)
            path = item.get('path', '')
            folder, _, name = path.rpartition('/')
            in_scope = folder == parent if emit is None else path.startswith(parent + '/')
            if item.get('type') in ('dir','file') and in_scope:
                modified = restic_modified(item.get('mtime'))
                entry = browser_entry(name, folder.removeprefix('/site').lstrip('/'), item['type'], item.get('size'), modified)
                (entries.append if emit is None else emit)(entry)

        if emit is None:
            output = run(args+['ls','--json',payload['snapshot'],parent],env=env,timeout=120)
            for line in output.splitlines():
                append_entry(line)
        else:
            run(args+['ls','--json','--recursive',payload['snapshot'],parent],env=env,timeout=300,observe=append_entry)
            return
    return sorted_entries(entries)


def check_restic_restore_names(args, env, identifier, target, entry):
    name_key = backup_name_key(target)
    seen = set()

    def check(line):
        path = json.loads(line).get('path')
        if not isinstance(path, str):
            return
        key = name_key(path)
        if key in seen:
            raise RestoreNameCollision()
        seen.add(key)

    selector = ['--recursive', identifier, '/site/' + entry] if entry is not None else [identifier]
    run(args + ['ls', '--json', *selector], env=env, timeout=300, observe=check)


def snapshot_time(snapshot):
    timestamp = snapshot['time'].replace('Z', '+00:00')
    # Restic can emit any fractional width. macOS Python 3.9 expects three or six digits.
    timestamp = re.sub(r'\.(\d+)(?=$|[+-])', lambda match: '.' + match[1][:6].ljust(6, '0'), timestamp)
    value = datetime.fromisoformat(timestamp)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def snapshot_history(payload, root, encrypted_repos, *, strict=False):
    snapshots = plain_snapshots(root)
    repositories = {}
    include_encrypted = payload.get('includeEncryptedSnapshots') is not False
    report = {'snapshotHistoryComplete': not encrypted_repos or include_encrypted}
    for location in encrypted_repos if include_encrypted else ():
        try:
            if strict and location.resolve() != location:
                raise BackupError('Das verschlüsselte Archiv ist über einen symbolischen Link erreichbar.')
            args, env = restic(payload, location)
            for snapshot in snapshot_list(args, env):
                tags = snapshot.get('tags') or []
                tag = next((value for value in ('dateien-und-datenbank', 'nur-datenbank') if value in tags), 'nur-dateien')
                database_date = next((value.removeprefix('db-export-') for value in tags if value.startswith('db-export-')),
                                     snapshot['time'] if tag != 'nur-dateien' else None)
                database_identity = next((value.removeprefix('db-source-') for value in tags if value.startswith('db-source-')), None)
                identifier = snapshot['id']
                record = {'id':identifier, 'time':snapshot['time'], 'tag':tag,
                          'databaseDate':database_date, 'databaseIdentity':database_identity}
                prefix = 'direct-connector-version-'
                version = next((connector_release(value.removeprefix(prefix)) for value in tags if value.startswith(prefix)), None)
                if version:
                    record['directConnectorVersion'] = version
                snapshots.append(record)
                repositories.setdefault(identifier, []).append(location)
        except BackupError as error:
            if strict:
                raise
            report.update(message=f'Verschlüsselte Stände konnten nicht geladen werden. {error}', snapshotHistoryComplete=False)
    if 'message' in report and not snapshots:
        raise BackupError(report['message'])
    report['snapshots'] = sorted(snapshots, key=snapshot_time, reverse=True)
    return report, repositories


def archive_allocated_bytes(paths):
    total = 0
    shared_inodes = set()
    pending = list(paths)
    while pending:
        path = pending.pop()
        try:
            info = os.stat(path, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                with os.scandir(path) as entries:
                    pending.extend(entry.path for entry in entries)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if info.st_nlink > 1:
                identity = (info.st_dev, info.st_ino)
                if identity in shared_inodes:
                    continue
                shared_inodes.add(identity)
            total += info.st_blocks * 512
        except FileNotFoundError:
            # A concurrent backup or cleanup can replace an entry during measurement.
            continue
    return total


def archive_backing_image(destination):
    if sys.platform != 'darwin':
        return None
    system_data = Path('/System/Volumes/Data')
    if system_data.is_dir() and destination.stat().st_dev == system_data.stat().st_dev:
        return None
    # A profile can point inside a volume that the user mounted separately.
    mount = next((path for path in (destination, *destination.parents) if path.is_mount()), None)
    if mount is None or mount == Path('/'):
        return None
    try:
        attached = plistlib.loads(run(['/usr/bin/hdiutil', 'info', '-plist'], timeout=10))
    except (BackupError, OSError, ValueError, subprocess.TimeoutExpired):
        return None
    for image in attached.get('images', []):
        if not any(entity.get('mount-point') == str(mount) for entity in image.get('system-entities', [])):
            continue
        path = Path(image.get('image-path') or '')
        if path.is_absolute():
            try:
                return path.resolve(strict=True)
            except OSError:
                return None
    return None


def saved_snapshot_bytes(snapshot):
    folder_name = snapshot.get('folder')
    if not folder_name:
        return None
    folder = Path(folder_name)
    try:
        metadata = json.loads((folder / 'backup.json').read_text(encoding='utf-8'))
        file_bytes = metadata.get('fileBytes') if metadata.get('filesIncluded', True) else 0
        if type(file_bytes) is not int or file_bytes < 0:
            return None
        if metadata['databaseIncluded']:
            database = os.stat(folder / 'database.sql', follow_symlinks=False)
            if not stat.S_ISREG(database.st_mode):
                return None
            file_bytes += database.st_size
        return file_bytes
    except (OSError, ValueError, KeyError):
        return None


def profile_archive_overview(payload):
    destination = payload['destination']
    if not destination:
        return {'status': 'noDestination'}
    if not Path(destination).is_dir():
        return {'status': 'offline'}
    try:
        root, legacy = profile_storage(payload)
        repos = [path for path in (root / 'Verschlüsselt', legacy) if (path / 'config').is_file()]
        password_available = bool(payload.get('repositoryPassword'))
        options = {**payload, 'includeEncryptedSnapshots': password_available}
        result = {'status': 'available', 'needsPassword': bool(repos) and not password_available}
        try:
            report, _ = snapshot_history(options, root, repos)
            snapshots = report['snapshots']
            plain_ids = {item['id'] for item in snapshots if item.get('folder') is not None}
            encrypted_ids = {item['id'] for item in snapshots if item.get('folder') is None}
            result.update(count=len({item['id'] for item in snapshots}),
                          unencryptedCount=len(plain_ids),
                          latest=snapshots[0]['time'] if snapshots else None,
                          historyComplete=report['snapshotHistoryComplete'])
            if report['snapshotHistoryComplete']:
                result['encryptedCount'] = len(encrypted_ids)
            if snapshots and report['snapshotHistoryComplete']:
                result['snapshotBytes'] = saved_snapshot_bytes(snapshots[0])
            if report.get('message'):
                result['historyError'] = report['message']
        except (BackupError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            result['historyError'] = str(error)

        image = archive_backing_image(Path(destination).resolve())
        # A manually mounted image may contain more than this profile. Its blocks are measured as a whole.
        paths = [image] if image is not None else [root / 'Sicherungsstände', root / PLAIN_CASE_IMAGE, *repos]
        storage_id = hashlib.sha256(os.fsencode(image if image is not None else root.resolve())).hexdigest()
        result.update(bytes=archive_allocated_bytes(paths), measuredAt=time.time(), backingImage=image is not None,
                      storageID=storage_id)
        if not Path(destination).is_dir():
            return {'status': 'offline'}
        return result
    except (BackupError, OSError, ValueError) as error:
        return {'status': 'unavailable', 'detail': str(error)}


def delete_snapshots(payload, root, encrypted_repos):
    request = payload.get('snapshotDeletion') or {}
    ids = request.get('ids')
    if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids):
        raise BackupError('Bitte Sicherungsstände zum Löschen auswählen.')
    selected = set(ids)
    with backup_locks(payload):
        report, repositories = snapshot_history(payload, root, encrypted_repos, strict=True)
        snapshots = report['snapshots']
        available = {snapshot['id'] for snapshot in snapshots}
        if not selected <= available or (request.get('all') is True and selected != available):
            return {**report, 'snapshotDeletionError': 'Die Sicherungsstände haben sich geändert. Bitte die aktualisierte Auswahl prüfen.'}
        latest = snapshot_time(snapshots[0])
        chosen = [snapshot for snapshot in snapshots if snapshot['id'] in selected]
        if len(chosen) != len(selected):
            raise BackupError('Mindestens ein Sicherungsstand ist mehrfach vorhanden.')
        protected = selected == available or any(snapshot_time(snapshot) == latest for snapshot in chosen)
        if protected and request.get('confirmed') is not True:
            return {**report, 'snapshotDeletionError': 'Diese Auswahl enthält den neuesten sichtbaren Stand. Bitte das Löschen bestätigen.'}
        folders, by_repo = [], {}
        for snapshot in chosen:
            identifier = snapshot['id']
            if 'folder' in snapshot:
                folder = Path(snapshot['folder'])
                if folder.resolve(strict=True) != folder or folder.is_symlink() or not folder.is_dir():
                    raise BackupError('Der Sicherungsordner ist kein direkt zugänglicher Ordner.')
                folders.append((identifier, folder))
            else:
                locations = repositories[identifier]
                if len(locations) != 1 or not re.fullmatch(r'[a-f0-9]{64}', identifier):
                    raise BackupError('Der verschlüsselte Sicherungsstand kann keinem eindeutigen Archiv zugeordnet werden.')
                by_repo.setdefault(locations[0], []).append(identifier)

        errors, removed = [], set()
        progress('Sicherungsstände löschen')
        for identifier, folder in folders:
            scratch = None
            try:
                scratch = Path(tempfile.mkdtemp(prefix='.dirschl-delete-', dir=folder.parent))
                folder.rename(scratch/'stand')
                removed.add(identifier)
                shutil.rmtree(scratch)
            except OSError as error:
                if scratch is not None and identifier not in removed:
                    with contextlib.suppress(OSError):
                        scratch.rmdir()
                errors.append(f'{identifier}: {error}')

        for location, identifiers in by_repo.items():
            args, env = restic(payload, location)
            try:
                for start in range(0, len(identifiers), 128):
                    batch = identifiers[start:start+128]
                    run(args+['forget', *batch], env=env, timeout=600)
                    removed.update(batch)
                progress('Freien Speicher im verschlüsselten Archiv freigeben')
                run(args+['prune'], env=env, timeout=7200)
            except (BackupError, OSError, subprocess.TimeoutExpired) as error:
                errors.append(str(error))
                # A partially completed forget can have removed some IDs before it returned an error.
                with contextlib.suppress(BackupError, OSError, subprocess.TimeoutExpired):
                    current_ids = {snapshot['id'] for snapshot in snapshot_list(args, env)}
                    removed.update(set(identifiers) - current_ids)

        profile_id = str(uuid.UUID(payload['profile']['id'])).upper()
        for category in ('Berichte', 'WordPress-Berichte'):
            directory = malware_directory()/category/profile_id
            for identifier in removed:
                with contextlib.suppress(OSError):
                    (directory/f'{identifier}.json').unlink(missing_ok=True)
        report['snapshots'] = [snapshot for snapshot in snapshots if snapshot['id'] not in removed]
        report['removedSnapshotIDs'] = sorted(removed)
        if errors:
            report['snapshotDeletionError'] = '\n'.join(errors)
        return report


def restore_or_list(payload):
    action = payload['action']
    root, legacy = profile_storage(payload)
    repo = root / 'Verschlüsselt'
    plain = root / 'Sicherungsstände'
    encrypted_repos = [location for location in (repo, legacy) if (location/'config').is_file()]
    if action == 'snapshots':
        return snapshot_history(payload, root, encrypted_repos)[0]
    if action == 'deleteSnapshots':
        return delete_snapshots(payload, root, encrypted_repos)
    if action == 'verify':
        if payload['profile'].get('encryptArchive', True):
            if not encrypted_repos:
                raise BackupError('Für dieses Profil liegt noch kein verschlüsseltes Archiv vor.')
            for location in encrypted_repos:
                args, env = restic(payload, location)
                progress('Verschlüsseltes Archiv prüfen')
                run(args+['check','--read-data'], env=env, timeout=7200)
        else:
            snapshots = plain_snapshots(root)
            if not snapshots:
                raise BackupError('Für dieses Profil liegt noch kein Sicherungsordner vor.')
            for i, snapshot in enumerate(snapshots, 1):
                verify_plain(Path(snapshot['folder']), f'Sicherungsordner prüfen ({i}/{len(snapshots)})')
        return {'message':'Gesicherte Daten erfolgreich geprüft.'}
    identifier = payload.get('snapshot') or ''
    source, command = snapshot_source(payload,root,legacy,identifier)
    entry = relative_path(payload.get('directory')) if action == 'restoreEntry' else None
    destination = Path(payload['restoreDestination']).resolve(strict=True)
    archives = (repo, plain, legacy, root/PLAIN_CASE_IMAGE, root/PLAIN_CASE_MOUNT)
    if not destination.is_dir() or any(path == destination or path in destination.parents for path in archives):
        raise BackupError('Bitte einen separaten Wiederherstellungsordner wählen.')
    require_outside_backups(destination,active_backup_paths(payload),include_ancestors=False)
    target = Path(tempfile.mkdtemp(prefix='DIRSCHL-Wiederherstellung-', dir=destination))
    try:
        if source is not None:
            expected = json.loads((source/'integrity.json').read_text(encoding='utf-8'))
            if entry is not None:
                prefix = 'site/' + entry
                origin = source/prefix
                if prefix not in expected or origin.resolve(strict=True) != origin or not (origin.is_dir() or origin.is_file()):
                    raise BackupError('Der gewählte Eintrag ist im Sicherungsstand nicht verfügbar.')
                if is_finder_metadata(origin):
                    raise BackupError('Der gewählte Eintrag enthält nur lokale Finder-Metadaten.')
                expected = {path:value for path,value in expected.items()
                            if path==prefix or path.startswith(prefix+'/') or prefix.startswith(path+'/')}
            name_key = backup_name_key(target)
            if len({name_key(path) for path in expected}) != len(expected):
                raise RestoreNameCollision()
            progress('Sicherungsordner wiederherstellen')
            if entry is None:
                copy_directory(source, target, contents=True)
            else:
                selected = target/prefix
                selected.parent.mkdir(parents=True)
                copy_directory(origin,selected)
            verify_plain(target, 'Wiederhergestellte Dateien prüfen', expected=expected, discard_finder_metadata=True)
        else:
            args, env = command
            check_restic_restore_names(args, env, identifier, target, entry)
            selective = []
            if entry is not None:
                literal = re.sub(r'([*?\[\]])',r'\\\1','/site/'+entry)
                selective = ['--include',literal]
            run_restic_progress(args+['restore',identifier,'--target',str(target),'--verify','--json',*selective],
                                env,'Dateien wiederherstellen')
        restored = target/'site'/entry if entry is not None else target
        if entry is not None and not (restored.is_dir() or restored.is_file()):
            raise BackupError('Der gewählte Eintrag ist im Sicherungsstand nicht verfügbar.')
    except BaseException:
        shutil.rmtree(target)
        raise
    return {'message':f'Wiederhergestellt in {restored}', 'folder':str(restored)}


def operation(payload):
    profile = payload['profile']
    if profile['transport'] == 'ssh' and profile.get('sftpEnabled') is True:
        payload = {**payload, 'profile': {**profile, 'transport': 'sftp'}}
    try:
        return perform_operation(payload)
    except BackupCaseCollision:
        if payload['action'] != 'backup' or sys.platform != 'darwin':
            raise
        progress('Groß- und Kleinschreibung in den Dateinamen erkannt')
        return perform_operation(payload,case_sensitive=True)


def malware_directory():
    return work_directory().parent / 'Malware-Prüfung'


def scan_backup_files(folder, report_progress):
    import malware_scan
    failures = (BackupError, OSError, ValueError, subprocess.TimeoutExpired)
    refresh_problem = None
    try:
        malware_scan.refresh_signatures(malware_directory(), run, report_progress)
    except failures as error:
        refresh_problem = str(error)
    try:
        report = malware_scan.scan(malware_directory(), folder, run, report_progress)
        name_map = folder / UNICODE_PATHS_FILE
        if report['skipped'] and name_map.is_file() and not name_map.is_symlink():
            with contextlib.suppress(OSError, ValueError):
                stored_names = json.loads(name_map.read_text(encoding='utf-8'))
                if isinstance(stored_names, dict):
                    originals = {unicodedata.normalize('NFC', 'site/' + stored): 'site/' + original
                                 for original, stored in stored_names.items() if isinstance(stored, str)}
                    for gap in report['gaps']:
                        gap['paths'] = [originals.get(unicodedata.normalize('NFC', path), path) for path in gap['paths']]
        if refresh_problem:
            report['signatureUpdateError'] = refresh_problem
        return report
    except failures as error:
        return {'state': 'error', 'findingCount': 0, 'findings': [], 'skipped': 0, 'error': str(error)}


def compare_wordpress_files(folder, report_progress):
    import wordpress_core
    try:
        return wordpress_core.compare(folder, report_progress)
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as error:
        return {'state': 'error', 'checked': 0, 'issueCount': 0, 'issues': [], 'error': str(error)}


def record_security_report(payload, identifier, report, kind):
    import malware_scan
    try:
        return malware_scan.save_report(malware_directory(), payload, identifier, report, kind=kind)
    except (OSError, ValueError):
        if report['state'] not in ('found', 'differences'):
            report['state'] = 'error'
        report['error'] = 'Der Prüfbericht konnte nicht gespeichert werden.'
        return report


def check_saved_backup(payload, kind):
    import malware_scan

    identifier = payload.get('snapshot') or ''
    checks = {
        'malware': ('malwareReport', scan_backup_files),
        'core': ('wordpressCoreReport', compare_wordpress_files),
    }
    selected = ('malware', 'core') if kind == 'security' else (kind,)

    def inspect(folder, report_progress):
        reports = {}
        for check in selected:
            key, run_check = checks[check]
            reports[key] = record_security_report(payload, identifier, run_check(folder, report_progress), check)
        return reports

    with backup_locks(payload), malware_scan.activity(malware_directory(), payload, kind, progress) as report_progress:
        root, legacy = profile_storage(payload)
        source, _ = snapshot_source(payload, root, legacy, identifier)
        if source is not None:
            report = inspect(source, report_progress)
        else:
            report_progress('Sicherungsstand für die Sicherheitsprüfung öffnen')
            with tempfile.TemporaryDirectory(prefix='.security-restore-', dir=work_directory()) as name:
                temporary = Path(name)
                try:
                    restored = restore_or_list({**payload, 'action': 'restore', 'restoreDestination': name})
                    report = inspect(Path(restored['folder']), report_progress)
                except RestoreNameCollision:
                    if sys.platform != 'darwin':
                        raise
                    with case_sensitive_workspace(temporary, 'security') as volume:
                        restored = restore_or_list({**payload, 'action': 'restore', 'restoreDestination': str(volume)})
                        report = inspect(Path(restored['folder']), report_progress)
        return report


def quarantine_folder(payload):
    from malware_scan import private_directory
    root = private_directory(private_directory(malware_directory()) / 'Quarantäne')
    profile = private_directory(root / str(uuid.UUID(payload['profile']['id'])).upper())
    root.chmod(0o700)
    profile.chmod(0o700)
    return profile


def list_security_quarantine(payload):
    result = []
    for folder in quarantine_folder(payload).iterdir():
        if not re.fullmatch(r'[0-9a-f]{64}', folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        try:
            report = folder / 'fund.json'
            sample = folder / 'probe.bin'
            if report.is_symlink() or sample.is_symlink() or not sample.is_file():
                continue
            data = json.loads(report.read_text(encoding='utf-8'))
            if (data['id'] == folder.name and all(isinstance(data[field], str) for field in ('path', 'snapshot', 'kind', 'finding', 'sha256', 'date'))
                    and type(data['size']) is int and data['size'] == sample.stat().st_size):
                result.append(data)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {'quarantineEntries': sorted(result, key=lambda report: report['date'], reverse=True)}


def load_saved_security_report(payload, identifier, kind):
    import malware_scan
    if not re.fullmatch(r'(?:plain-)?[0-9a-f]{8,64}', identifier):
        raise BackupError('Bitte einen Fund aus einem Sicherungsstand auswählen.')
    target = malware_scan.report_path(malware_directory(), payload, identifier, kind)
    if target.is_symlink() or not target.is_file():
        raise BackupError('Der Prüfbericht ist nicht mehr verfügbar.')
    report = json.loads(target.read_text(encoding='utf-8'))
    if report.get('snapshot') != identifier or any(report.get(key) != value for key, value in malware_scan.archive_identity(payload).items()):
        raise BackupError('Der Prüfbericht ist nicht mehr verfügbar.')
    return target, report


def store_quarantine_copy(folder, scratch, source, identifier, path, kind, finding):
    import malware_scan
    digest = file_digest(source).hex()
    key = hashlib.sha256(json.dumps([identifier, 'site/' + path, digest]).encode()).hexdigest()
    target = folder / key
    if target.is_symlink():
        raise BackupError('Die lokale Quarantänekopie konnte nicht bestätigt werden.')
    if target.exists():
        sample = target / 'probe.bin'
        if sample.is_symlink() or not sample.is_file() or file_digest(sample).hex() != digest:
            raise BackupError('Die lokale Quarantänekopie konnte nicht bestätigt werden.')
        return
    evidence = scratch / 'evidence'
    evidence.mkdir(mode=0o700)
    sample = evidence / 'probe.bin'
    shutil.copyfile(source, sample)
    sample.chmod(0o600)
    malware_scan.write_json(evidence / 'fund.json', {
        'id': key, 'path': path, 'snapshot': identifier, 'kind': kind,
        'finding': finding, 'sha256': digest, 'size': sample.stat().st_size, 'date': datetime.now(timezone.utc).isoformat(),
    })
    evidence.rename(target)


def quarantine_backup_file(payload):
    selection = payload.get('quarantineSelection') or {}
    identifier = payload.get('snapshot') or ''
    kind = selection.get('kind')
    if kind not in ('malware', 'core'):
        raise BackupError('Bitte einen Fund aus einem Sicherungsstand auswählen.')
    path = relative_path(selection.get('path'))
    if kind == 'malware' and not path.startswith('site/'):
        raise BackupError('Die Quarantäne ist für Website-Dateien vorgesehen.')
    check_path = path if kind == 'malware' else 'site/' + path
    with backup_locks(payload):
        _, report = load_saved_security_report(payload, identifier, kind)
        results = report['findings' if kind == 'malware' else 'issues']
        item = next((entry for entry in results if entry.get('path') == path and (kind == 'malware'
                   or entry.get('kind') in ('modified', 'additional'))), None)
        if item is None:
            raise BackupError('Die Datei gehört nicht zu diesem Prüfbericht.')
        folder = quarantine_folder(payload)
        with tempfile.TemporaryDirectory(prefix='.quarantine-', dir=folder) as name:
            scratch = Path(name)
            # Use the verified single-file restore for plain and encrypted snapshots.
            restored = restore_or_list({**payload, 'action': 'restoreEntry', 'directory': check_path.removeprefix('site/'),
                                        'restoreDestination': str(scratch)})
            source = Path(restored['folder'])
            if source.is_symlink() or not source.is_file():
                raise BackupError('Die Quelle ist nicht mehr verfügbar.')
            store_quarantine_copy(folder, scratch, source, identifier, check_path.removeprefix('site/'), kind,
                                  item.get('signature') if kind == 'malware' else item['kind'])
    return {'message': 'Datei lokal in Quarantäne gesichert.', **list_security_quarantine(payload)}


def open_core_repair_tree(payload, context, kind):
    profile = payload['profile']
    transport = profile['transport']
    if transport == 'https':
        tree = DirectUploadTree(payload, context, editing=kind == 'modified')
        tree.need_modified = True
        if kind == 'additional' and tree.capabilities.get('coreRemoval') is not True:
            raise BackupError('Zum geprüften Entfernen die aktuelle HTTPS-Connector-Datei mit Upload-Freigabe installieren.')
        return tree
    if transport == 'ssh':
        return SSHFileTree(profile)
    if transport == 'sftp' and kind != 'additional':
        return context.enter_context(sftp_tree(profile, payload.get('sftpPassword') or ''))
    raise BackupError('Für diese Reparatur ist ein unterstützter Serverzugang mit Schreibrechten erforderlich.')


def read_core_repair_file(tree, path, workspace, *, limit):
    item = tree_entry(tree, path)
    if item is None:
        return None
    if item['directory'] or type(item.get('size')) is not int or not 0 <= item['size'] <= limit:
        raise BackupError('Die Serverdatei kann für die Reparatur nicht sicher gelesen werden.')
    workspace.mkdir()
    if isinstance(tree, SFTPFileTree):
        local = workspace / 'source.bin'
        with tree.read(item, workspace, lambda _: None) as downloaded:
            downloaded.replace(local)
    else:
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        tree.download(workspace, [item], workspace)
        local = workspace / path
    if local.is_symlink() or not local.is_file() or local.stat().st_size != item['size']:
        raise BackupError('Die Serverdatei hat sich während der Prüfung geändert.')
    return local


def add_compared_core_file(tree, path, source):
    if isinstance(tree, (SSHFileTree, SFTPFileTree)):
        local = LocalFileTree(str(source.parent))
        manifests = [tree_manifest(local, source.name)]
        directory = path.rpartition('/')[0]
        if isinstance(tree, SSHFileTree):
            tree.copy(local, manifests, directory)
        else:
            manager_copy(local, tree, manifests, directory, False)
    else:
        tree.upload(path, source, source.stat().st_size, lambda _: None)


def repair_wordpress_core(payload):
    import malware_scan
    import wordpress_core

    selection = payload.get('wordpressRepair') or {}
    kind = selection.get('kind')
    requested = selection.get('paths')
    batch = requested is not None
    if batch and (kind != 'missing' or not isinstance(requested, list) or not requested):
        raise BackupError('Nur fehlende WordPress-Dateien können gemeinsam ergänzt werden.')
    paths = list(dict.fromkeys(manager_path(path) for path in (requested if batch else [selection.get('path')])))
    identifier = payload.get('snapshot') or ''
    profile = payload['profile']
    limit = wordpress_core.REPAIR_FILE_LIMIT
    failed = []
    completed = 0

    with backup_locks(payload), contextlib.ExitStack() as context:
        target, report = load_saved_security_report(payload, identifier, 'core')
        eligible = {item['path'] for item in report['issues']
                    if item['kind'] == kind or (kind == 'missing' and item['kind'] == 'optionalMissing'
                                               and item['path'] in wordpress_core.OPTIONAL_ROOT_FILES)}
        for path in paths:
            if path == 'wp-config.php' or path == 'wp-content' or path.startswith('wp-content/') or kind not in ('missing', 'modified', 'additional'):
                raise BackupError('Diese Datei ist für die WordPress-Reparatur nicht vorgesehen.')
            if kind == 'additional' and (not path.startswith(wordpress_core.CORE_DIRECTORIES)
                    or path.rsplit('/', 1)[-1].casefold() in ('.htaccess', '.user.ini', 'web.config', 'wp-config.php', 'php.ini')):
                raise BackupError('Diese Datei kann nicht als zusätzliche WordPress-Datei entfernt werden.')
            if path not in eligible:
                raise BackupError('Die Datei gehört nicht zu diesem Prüfbericht.')

        root, legacy = profile_storage(payload)
        snapshot_source(payload, root, legacy, identifier)
        version, locale = report.get('version'), report.get('locale')
        if not version or not locale:
            raise BackupError('Der Prüfbericht enthält keine WordPress-Version.')
        progress('Offizielle WordPress-Prüfsummen laden')
        checksums = wordpress_core.release_checksums(version, locale)
        if not checksums or any((path in checksums) == (kind == 'additional') for path in paths):
            raise BackupError('Der Pfad passt nicht zu den offiziellen WordPress-Prüfsummen.')
        folder = quarantine_folder(payload)
        workspace = Path(context.enter_context(tempfile.TemporaryDirectory(prefix='.core-repair-', dir=folder)))
        releases = workspace if batch else None
        tree = open_core_repair_tree(payload, context, kind)

        def verify_release(workspace):
            live_version = read_core_repair_file(tree, wordpress_core.VERSION_FILE, workspace, limit=65536)
            if live_version is None or wordpress_core.read_release(live_version) != (version, locale):
                raise BackupError('WordPress-Version oder Sprache auf dem Server weicht vom geprüften Sicherungsstand ab.')

        def repair(path, scratch):
            checksum = checksums.get(path)
            live = read_core_repair_file(tree, path, scratch / 'before', limit=limit)
            matches = live is not None and checksum is not None and wordpress_core.file_checksum(live) == checksum
            if not matches:
                expected_digest = None
                if kind == 'missing':
                    if live is not None:
                        raise BackupError('Die Datei ist auf dem Server inzwischen vorhanden und weicht vom Original ab.')
                else:
                    if kind == 'modified' and live is None:
                        raise BackupError('Die veränderte Datei ist auf dem Server nicht mehr verfügbar.')
                    original_dir = scratch / 'snapshot'
                    original_dir.mkdir()
                    restored = restore_or_list({**payload, 'action': 'restoreEntry', 'directory': path,
                                                'restoreDestination': str(original_dir)})
                    original = Path(restored['folder'])
                    if original.is_symlink() or not original.is_file() or original.stat().st_size > limit:
                        raise BackupError('Die Belegdatei konnte aus dem Sicherungsstand nicht bestätigt werden.')
                    expected_digest = file_digest(original).hex()
                    if live is not None:
                        if file_digest(live).hex() != expected_digest:
                            raise BackupError('Die Datei auf dem Server hat sich seit der Sicherung geändert.')
                        store_quarantine_copy(folder, scratch, live, identifier, path, 'core', kind)

                if kind == 'additional':
                    verify_release(scratch / 'version-write')
                    progress('Zusätzliche WordPress-Datei auf dem Server entfernen')
                    reply = tree.remove_compared_core_file(path, expected_digest)
                    if reply not in ({'status': 'removed'}, {'status': 'absent'}):
                        raise BackupError('Das geprüfte Entfernen der Serverdatei konnte nicht bestätigt werden.')
                else:
                    progress('WordPress-Originaldatei herunterladen und prüfen')
                    reference = wordpress_core.reference_file(version, locale, path, checksum, scratch, releases)
                    verify_release(scratch / 'version-write')
                    progress('Geprüfte WordPress-Datei auf dem Server speichern')
                    if kind == 'missing':
                        add_compared_core_file(tree, path, reference)
                    elif not tree.replace_edit(path, reference, expected_digest, file_digest(reference).hex()):
                        raise BackupError('Die Datei auf dem Server hat sich seit der Prüfung geändert.')
                    if isinstance(tree, DirectUploadTree):
                        tree.inventory = None
                    verified = read_core_repair_file(tree, path, scratch / 'after', limit=limit)
                    if verified is None or wordpress_core.file_checksum(verified) != checksum:
                        raise BackupError('Die WordPress-Datei stimmt nach der Reparatur nicht mit dem Original überein.')

        progress('WordPress-Version und Datei auf dem Server prüfen')
        verify_release(workspace / 'version-before')
        address = [profile['transport']]
        if profile['transport'] == 'https':
            address += [profile.get('directConnectorURL') or '', profile.get('directConnectorIdentity') or '']
        else:
            address += [profile['host'], profile['user'], profile.get('sshAlias') or '', str(profile.get('port') or 22), profile['root']]

        for index, path in enumerate(paths):
            if batch:
                progress('Fehlende WordPress-Dateien ergänzen', index, len(paths), unit='files')
            with tempfile.TemporaryDirectory(prefix='file-', dir=workspace) as directory:
                try:
                    repair(path, Path(directory))
                except (BackupError, OSError, ValueError, RuntimeError, http.client.HTTPException) as error:
                    if not batch:
                        raise
                    failed.append(f'{path}: {error}')
                    continue
            receipt = {'path': path, 'kind': kind, 'address': address, 'date': datetime.now(timezone.utc).isoformat()}
            previous = report.get('liveRepairs') or []
            report['liveRepairs'] = [item for item in previous
                                     if (item['path'], item['kind'], item['address']) != (path, kind, address)] + [receipt]
            malware_scan.write_json(target, report)
            completed += 1
        if batch:
            progress('Fehlende WordPress-Dateien ergänzen', len(paths), len(paths), unit='files')
    message = 'WordPress-Datei auf dem Server geprüft.'
    if batch:
        message = f'WordPress-Dateien auf dem Server geprüft: {completed}/{len(paths)}.'
        if failed:
            message += '\n' + '\n'.join(failed)
    return {'message': message, 'wordpressRepairErrors': failed, 'wordpressCoreReport': report, **list_security_quarantine(payload)}


def perform_operation(payload, *, case_sensitive=False):
    profile = payload['profile']
    action = payload['action']
    if action == 'profileOverview':
        return {'profileArchiveOverview': profile_archive_overview(payload)}
    if action in ('malwareStatus', 'malwareSetup', 'malwareInstall'):
        import malware_scan
        return {'malwareStatus': malware_scan.configure(malware_directory(), run, progress,
                                                       install=action == 'malwareInstall',
                                                       refresh=action != 'malwareStatus')}
    if action == 'scanSavedBackup':
        return check_saved_backup(payload, 'malware')
    if action == 'compareWordPressCore':
        return check_saved_backup(payload, 'core')
    if action == 'checkBackupSecurity':
        return check_saved_backup(payload, 'security')
    if action == 'listSecurityQuarantine':
        return list_security_quarantine(payload)
    if action == 'quarantineBackupFile':
        return quarantine_backup_file(payload)
    if action == 'repairWordPressCore':
        return repair_wordpress_core(payload)
    if action == 'manageFiles':
        return file_manager(payload)
    if action == 'previewSavedFile':
        return preview_saved_file(payload)
    if action == 'installDirectConnector':
        return install_direct_connector(payload)
    if action == 'inspectDirectConnector':
        return inspect_direct_connector(profile,payload.get('directConnectorKey') or '')[0]
    if action in ('exportDirectConnector','verifyDirectConnector'):
        return prepare_direct_connector(payload)
    if action == 'folders':
        return directory_listing(payload)
    if action == 'searchArchive':
        return stream_search(lambda emit: archive_entries(payload, '', emit))
    if action in ('browseArchive','browseServer','compareArchiveFolder','compareArchiveTree'):
        directory = payload.get('directory') or ''
        if directory:
            relative_path(directory)
        if action == 'compareArchiveFolder':
            return archive_entries(payload, directory, missing_is_empty=True)
        if action == 'compareArchiveTree':
            return stream_search(lambda emit: archive_entries(payload, directory, emit, missing_is_empty=True))
        return (archive_entries if action == 'browseArchive' else server_entries)(payload,directory)
    if action in ('snapshots','restore','restoreEntry','verify','deleteSnapshots'):
        return restore_or_list(payload)
    if action == 'exportMigration':
        from migration import export_migration
        return export_migration(payload)
    if action == 'uploadMigration':
        from migration import upload_migration
        return upload_migration(payload)
    if profile['transport'] in CLOUD_TRANSPORTS:
        if action != 'probe':
            raise BackupError('WebDAV- und S3-Profile sind für den Dateizugang eingerichtet.')
        progress('Dateizugang prüfen')
        with contextlib.closing(open_cloud_tree(payload)) as tree:
            tree.listing('')
        return {'message':'Dateizugang geprüft.'}
    dry_run = action == 'probe'
    if not dry_run and action != 'backup':
        raise BackupError('Unbekannte Aktion.')
    scope = payload.get('backupScope') if not dry_run else None
    if scope is not None and (not isinstance(scope, dict) or type(scope.get('database')) is not bool
                              or type(scope.get('files')) is not bool):
        raise BackupError('Der Sicherungsumfang ist ungültig.')
    include_files = scope is None or scope['files']
    include_database = profile['databaseMode'] != 'none' and (scope is None or scope['database'])
    if not include_files and not include_database:
        raise BackupError('Mindestens Datenbank oder Dateien zur Sicherung auswählen.')
    encrypted = profile.get('encryptArchive', True)
    patterns = filters(profile)
    transport = profile['transport']
    if transport not in ('local','ssh','sftp','ftps','https'):
        raise BackupError('Unbekannter Dateizugang.')
    connector_key = direct_key(payload) if not dry_run and include_files and uses_direct_connector(profile) else ''
    direct_tag = None
    if connector_key:
        endpoint_hash = hashlib.sha256(json.dumps(direct_endpoint(profile)).encode()).hexdigest()
        direct_tag = 'direct-source-' + endpoint_hash
    elif transport == 'sftp':
        source = [profile.get(key) for key in ('host','user','port','root','sshAlias')]
        direct_tag = 'sftp-source-' + hashlib.sha256(json.dumps(source).encode()).hexdigest()
    with contextlib.ExitStack() as context:
        if dry_run:
            stage = Path(context.enter_context(tempfile.TemporaryDirectory(prefix='dirschl-backup-probe-')))
            resumed = False
        else:
            context.enter_context(backup_locks(payload))
            root, legacy = profile_storage(payload, create=True)
            plain_volume = None
            if encrypted:
                args, env = restic(payload, root / 'Verschlüsselt', create=True)
            else:
                if include_files:
                    plain_volume = plain_case_volume(root,create=case_sensitive)
                workspace = (plain_volume or root) / 'Sicherungsstände'
                workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
            stage, resumed = context.enter_context(backup_workspace(payload, root, encrypted, patterns,
                                    case_sensitive=case_sensitive, include_files=include_files, plain_volume=plain_volume))
        site = stage / 'site'
        sql = stage / 'database.sql'
        if include_files:
            site.mkdir(exist_ok=True)
        if dry_run:
            if uses_direct_connector(profile):
                progress('Direkten Connector über HTTPS prüfen')
                try:
                    files = direct_probe(profile,direct_key(payload))
                except (BackupError, subprocess.TimeoutExpired) as error:
                    files = {'message': f'Dateizugang konnte nicht geprüft werden. {error}'}
            elif transport == 'ftps':
                files = probe_ftps(profile, payload.get('ftpPassword',''))
            elif transport == 'sftp':
                files = {'estimatedBytes':backup_website_over_sftp(profile,site,patterns,True,
                                                                  password=payload.get('sftpPassword') or '')}
            else:
                progress('Dateiliste prüfen')
                files = {'estimatedBytes':rsync_website(profile,site,patterns,True)}
            progress('Datenbankverbindung prüfen')
            try:
                result = database(profile,payload,probe=True,target=sql)
            except (BackupError,subprocess.TimeoutExpired) as error:
                result = {'database':f'Prüfung fehlgeschlagen. {error}'}
            return {**files, **result}

        if resumed:
            progress('Zwischenstand für die Fortsetzung gefunden')
        database_date = None
        db_result = {}
        if include_database:
            db_export, database_date, db_result = backup_database(profile,payload,stage.parent)
        if include_files and not resumed and not encrypted:
            previous = [entry for entry in plain_snapshots(root,plain_volume) if entry['tag'] != 'nur-datenbank']
            if previous:
                source = Path(previous[0]['folder'])
                if transport in ('ftps','https','sftp'):
                    try:
                        if direct_tag and json.loads((source/'backup.json').read_text(encoding='utf-8')).get('directSource') != direct_tag:
                            source = None
                        else:
                            verify_plain(source, 'Vorherigen Sicherungsstand prüfen')
                    except (BackupError, OSError, ValueError):
                        source = None
                if source is not None:
                    progress('Vorherigen Sicherungsordner als Basis übernehmen')
                    with tempfile.TemporaryDirectory(dir=stage.parent,prefix='basis-') as base:
                        copied_site = Path(base) / 'site'
                        copy_directory(source/'site',copied_site)
                        copied_site.replace(site)
        if include_files and not resumed and encrypted and (transport != 'ftps' or direct_tag):
            previous = snapshot_list(args, env)
            previous_args, previous_env = args, env
            previous = [snapshot for snapshot in previous if 'nur-datenbank' not in (snapshot.get('tags') or [])]
            if direct_tag:
                previous = [snapshot for snapshot in previous if direct_tag in (snapshot.get('tags') or [])]
            elif not previous and (legacy/'config').is_file():
                with contextlib.suppress(BackupError):
                    previous_args, previous_env = restic(payload, legacy)
                    previous = [snapshot for snapshot in snapshot_list(previous_args, previous_env)
                                if 'nur-datenbank' not in (snapshot.get('tags') or [])]
            if previous:
                with tempfile.TemporaryDirectory(dir=stage.parent,prefix='basis-') as base:
                    run_restic_progress(previous_args+['restore',previous[0]['id'],'--target',base,'--include','/site','--json'],
                                        previous_env, 'Vorherigen Stand als Basis laden')
                    (Path(base) / 'site').replace(site)
        total = 0
        connector_metadata = {}
        if include_files:
            if connector_key:
                total = backup_website_over_https(profile,connector_key,site,patterns,connector_metadata=connector_metadata)
            elif transport == 'sftp':
                total = backup_website_over_sftp(profile,site,patterns,False,password=payload.get('sftpPassword') or '')
            elif transport == 'ftps':
                wp_password = '' if profile.get('wordpressAuthentication') == 'connectorKey' else payload.get('databasePassword', '')
                total = ftps_website(profile,payload.get('ftpPassword',''),site,patterns,
                                     wordpress_password=wp_password)
            else:
                total = rsync_website(profile,site,patterns,False)
        if include_database:
            try:
                os.link(db_export,sql)
            except OSError as error:
                if error.errno not in (errno.EXDEV, errno.ENOTSUP, errno.EPERM, errno.ENOSYS):
                    raise
                copy_directory(db_export,sql)
        database_identity = payload.get('databaseIdentity')
        if not isinstance(database_identity,str) or not re.fullmatch(r'[0-9a-f]{64}',database_identity):
            database_identity = None
        metadata = {'profile':profile['name'], 'date':datetime.now(timezone.utc).isoformat(),
                    'fileBytes':total, 'filesIncluded':include_files, 'databaseIncluded':include_database, 'excludes':patterns,
                    'excludedFolders':sorted(folder_exclusions(profile)), 'excludedFiles':sorted(file_exclusions(profile)),
                    'encrypted':encrypted}
        if include_database:
            metadata.update(databaseDate=database_date, databaseIdentity=database_identity)
        if direct_tag:
            metadata['directSource'] = direct_tag
        if connector_version := connector_metadata.get('directConnectorVersion'):
            metadata['directConnectorVersion'] = connector_version
        (stage/'backup.json').write_text(json.dumps(metadata,indent=2,ensure_ascii=False),encoding='utf-8')
        if include_database:
            tag = 'dateien-und-datenbank' if include_files else 'nur-datenbank'
            message = 'Dateien und Datenbank gesichert.' if include_files else 'Datenbanksicherung erstellt.'
        else:
            tag, message = 'nur-dateien', 'Dateisicherung erstellt.'
        if include_files and (stage/UNICODE_PATHS_FILE).is_file():
            message += ' Kollidierende Dateinamen mit Zuordnung zu den Originalpfaden gesichert.'
        malware_report = None
        if payload.get('malwareScanEnabled') is True:
            import malware_scan
            with malware_scan.activity(malware_directory(), payload, 'malware', progress) as report_progress:
                malware_report = scan_backup_files(stage, report_progress)
        core_report = None
        if payload.get('wordpressCoreCheckEnabled') is True:
            import malware_scan
            with malware_scan.activity(malware_directory(), payload, 'core', progress) as report_progress:
                core_report = compare_wordpress_files(stage, report_progress)
        if encrypted:
            files = ['backup.json']
            if include_files:
                files.append('site')
                if (stage/UNICODE_PATHS_FILE).is_file():
                    files.append(UNICODE_PATHS_FILE)
            tags = ['--tag',tag] + (['--tag',direct_tag] if direct_tag else [])
            if connector_version:
                tags += ['--tag','direct-connector-version-' + connector_version]
            if include_database:
                files.append('database.sql')
                tags += ['--tag','db-export-' + database_date]
                if database_identity:
                    tags += ['--tag','db-source-' + database_identity]
            output = run_restic_progress(args+['backup','--group-by','host','--host','dirschl-backup',*tags,'--json',*files],
                                         env, 'Daten verschlüsseln und archivieren', cwd=stage).decode()
            summary = next((json.loads(line) for line in reversed(output.splitlines()) if '"message_type":"summary"' in line),{})
            snapshot_id = summary.get('snapshot_id')
            if not snapshot_id:
                raise BackupError('restic hat keinen Sicherungsstand bestätigt.')
        else:
            checksums = integrity(stage, 'Prüfsummen erstellen')
            (stage/'integrity.json').write_text(json.dumps(checksums, ensure_ascii=False), encoding='utf-8')
            snapshot_id = 'plain-' + uuid.uuid4().hex
            stage.rename(workspace/snapshot_id)
        if malware_report is not None:
            db_result['malwareReport'] = record_security_report(payload, snapshot_id, malware_report, 'malware')
        if core_report is not None:
            db_result['wordpressCoreReport'] = record_security_report(payload, snapshot_id, core_report, 'core')
        return {'message':message,'estimatedBytes':total if include_files else None,'snapshot':snapshot_id,**db_result}


def write_reply(reply):
    entries = reply.get('entries')
    if entries is not None and len(entries) > 1024:
        for offset in range(0, len(entries), 1024):
            print(json.dumps({'entryBatch':entries[offset:offset+1024]}, ensure_ascii=False))
        reply = {**reply, 'entries':[], 'entryCount':len(entries)}
    print(json.dumps(reply, ensure_ascii=False))


if __name__ == '__main__':
    # Migration helpers import this module. Keep their exceptions identical to the CLI's.
    sys.modules['backup'] = sys.modules[__name__]
    os.umask(0o077)
    signal.signal(signal.SIGTERM, pause_job)
    try:
        write_reply(operation(json.load(sys.stdin)))
    except BackupPaused:
        print(json.dumps({'paused':True,'message':'Sicherung pausiert. Bereits übertragene Dateien bleiben für die Fortsetzung erhalten.'}, ensure_ascii=False))
    except (BackupError,OSError,ValueError,KeyError,EOFError,http.client.HTTPException,zlib.error,
            subprocess.TimeoutExpired,ftplib.Error) as exc:
        print(json.dumps({'error':str(exc)}, ensure_ascii=False))
        sys.exit(1)
