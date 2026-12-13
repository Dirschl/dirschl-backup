#!/usr/bin/env python3
"""Verify that the core comparison reads saved files and classifies differences."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Resources'))
from wordpress_core import compare
import backup
import wordpress_core


with tempfile.TemporaryDirectory() as name:
    folder = Path(name).resolve()
    site = folder / 'site'
    (site / 'wp-admin').mkdir(parents=True)
    (site / 'wp-includes').mkdir()
    (site / 'wp-content').mkdir()
    content = {'wp-admin/index.php': b'index', 'wp-admin/admin.php': b'admin',
               'wp-includes/version.php': b"<?php\n$wp_version = '6.8.3';\n$wp_local_package = 'de_DE';\n",
               'wp-includes/option.php': b'option'}
    for path, data in content.items():
        (site / path).write_bytes(data)
    expected = {path: hashlib.md5(data, usedforsecurity=False).hexdigest() for path, data in content.items()}

    def fetch(version, locale):
        assert (version, locale) == ('6.8.3', 'de_DE')
        return expected

    (site / 'wp-content/added.php').touch()
    clean = compare(folder, print, fetch)
    assert clean['state'] == 'matches' and clean['checked'] == len(content)

    (site / 'wp-admin/index.php').write_bytes(b'changed')
    (site / 'wp-admin/admin.php').unlink()
    (site / 'wp-admin/added.php').touch()
    (site / 'wp-includes/option.php').unlink()
    (folder / 'outside').write_bytes(content['wp-includes/option.php'])
    (site / 'wp-includes/option.php').symlink_to(folder / 'outside')
    differences = compare(folder, print, fetch)
    assert differences['state'] == 'differences'
    assert differences['modifiedCount'] == 1
    assert differences['unreadableCount'] == 1
    assert {issue['path']: issue['kind'] for issue in differences['issues']} == {
        'wp-admin/index.php': 'modified', 'wp-admin/admin.php': 'missing',
        'wp-admin/added.php': 'additional', 'wp-includes/option.php': 'unreadable',
    }
    truncated = compare(folder, print, lambda version, locale: {
        **{f'wp-admin/missing-{index}.php': '0'*32 for index in range(101)}, **expected,
    })
    assert truncated['modifiedCount'] == 1
    assert truncated['missingCount'] == 102
    assert sum(issue['kind'] == 'missing' for issue in truncated['issues']) == 102
    assert any(issue['kind'] == 'modified' for issue in truncated['issues'])

    # This file is a static parser fixture. It is never executed.
    test_php = b"<?php\n$data = '" + (b'A' * 300) + b"';\nif (false) { eval(base64_decode($data)); }\n"
    suspicious = site / 'wp-admin/unexpected.php'
    suspicious.write_bytes(test_php)
    (site / 'wp-admin/comment-only.php').write_bytes(b'<?php\n/* eval(base64_decode(\'' + b'A' * 300 + b'\')) */')
    checked = compare(folder, print, fetch)
    assert checked['suspiciousCount'] == 1
    assert next(item for item in checked['issues'] if item['path'] == 'wp-admin/unexpected.php')['indicators'] == ['obfuscatedPHP']

    (site / 'wp-includes/version.php').unlink()
    assert compare(folder, print, fetch)['state'] == 'error'

with tempfile.TemporaryDirectory() as name:
    root = Path(name).resolve()
    site = root / 'source'
    for path, data in content.items():
        (site / path).parent.mkdir(parents=True, exist_ok=True)
        (site / path).write_bytes(data)
    (site / 'wp-admin/unexpected.php').write_bytes(test_php)
    profile = {'id': str(uuid.uuid4()), 'name': 'Sicherheitstest', 'transport': 'local', 'root': str(site),
               'encryptArchive': False, 'databaseMode': 'none'}
    destination = root / 'backups'
    destination.mkdir()
    payload = {'profile': profile, 'destination': str(destination), 'repositoryPassword': '', 'malwareScanEnabled': True,
               'wordpressCoreCheckEnabled': True}
    clean_malware = {'state': 'clean', 'checked': 5, 'findingCount': 0, 'findings': [], 'skipped': 0}

    with patch.dict(os.environ, {'DIRSCHL_BACKUP_WORK_DIR': str(root / 'Work')}), patch.object(backup, 'progress'), \
         patch.object(backup, 'scan_backup_files', side_effect=lambda *_: clean_malware.copy()), \
         patch.object(wordpress_core, 'compare', side_effect=lambda folder, progress: compare(folder, progress, fetch)):
        reply = backup.operation({**payload, 'action': 'backup', 'backupScope': {'files': True, 'database': False}})
        identifier = reply['snapshot']
        assert reply['malwareReport']['snapshot'] == identifier and reply['wordpressCoreReport']['snapshot'] == identifier
        assert reply['wordpressCoreReport']['suspiciousCount'] == 1
        snapshot_payload = {**payload, 'snapshot': identifier}
        checked = backup.operation({**snapshot_payload, 'action': 'checkBackupSecurity'})
        assert checked['malwareReport']['state'] == 'clean' and checked['wordpressCoreReport']['suspiciousCount'] == 1
        request = {**snapshot_payload, 'action': 'quarantineBackupFile',
                   'quarantineSelection': {'path': 'wp-admin/unexpected.php', 'kind': 'core'}}
        records = backup.operation(request)['quarantineEntries']
        assert len(records) == 1 and len(backup.operation(request)['quarantineEntries']) == 1
        assert records[0]['sha256'] == hashlib.sha256(test_php).hexdigest()
        sample = backup.quarantine_folder(payload) / records[0]['id'] / 'probe.bin'
        assert sample.read_bytes() == test_php and sample.stat().st_mode & 0o777 == 0o600
        assert (site / 'wp-admin/unexpected.php').read_bytes() == test_php
        try:
            backup.operation({**request, 'quarantineSelection': {'path': 'wp-admin/admin.php', 'kind': 'core'}})
        except backup.BackupError:
            pass
        else:
            raise AssertionError('Ein Pfad ohne Befund wurde für die Quarantäne zugelassen.')

with tempfile.TemporaryDirectory() as name:
    root = Path(name)
    server, quarantine = root / 'server', root / 'quarantine'
    quarantine.mkdir()
    version_path = 'wp-includes/version.php'
    version_file = server / version_path
    version_file.parent.mkdir(parents=True)
    version_file.write_bytes(content[version_path])
    first, changed, last = 'wp-admin/first.php', 'wp-admin/changed.php', 'wp-admin/last.php'
    paths = [first, changed, last]
    changed_file = server / changed
    changed_file.parent.mkdir()
    changed_file.write_bytes(b'changed after backup')
    official = b'verified original'
    checksums = {path: hashlib.md5(official, usedforsecurity=False).hexdigest() for path in paths}
    report = {'version': '6.8.3', 'locale': 'de_DE', 'issues': [{'path': path, 'kind': 'missing'} for path in paths]}
    report_path = root / 'report.json'
    payload = {'profile': {'transport': 'https'}, 'snapshot': 'plain-test',
               'wordpressRepair': {'kind': 'missing', 'paths': paths}}

    def file_on_server(tree, path, workspace, *, limit):
        file = tree / path
        return file if file.is_file() else None

    release_directories = set()

    def reference(version, locale, path, checksum, scratch, releases):
        assert (version, locale, checksum) == ('6.8.3', 'de_DE', checksums[path])
        assert releases is not None
        release_directories.add(releases)
        file = scratch / Path(path).name
        file.write_bytes(official)
        return file

    def publish(tree, path, file):
        with (tree / path).open('xb') as destination:
            destination.write(file.read_bytes())

    with patch.multiple(backup, backup_locks=lambda _: contextlib.nullcontext(),
                        load_saved_security_report=lambda *_: (report_path, report), profile_storage=lambda _: (root, False),
                        snapshot_source=lambda *_: None, quarantine_folder=lambda _: quarantine,
                        open_core_repair_tree=lambda *_: server, read_core_repair_file=file_on_server,
                        add_compared_core_file=publish, list_security_quarantine=lambda _: {}), \
         patch.object(backup, 'progress'), patch.object(wordpress_core, 'release_checksums', return_value=checksums), \
         patch.object(wordpress_core, 'reference_file', side_effect=reference):
        try:
            backup.repair_wordpress_core({**payload, 'wordpressRepair': {'kind': 'missing', 'paths': paths + ['wp-admin/unknown.php']}})
        except backup.BackupError:
            assert not (server / first).exists()
        else:
            raise AssertionError('Die Sammelreparatur hat eine Datei ohne Prüfbefund zugelassen.')
        reply = backup.repair_wordpress_core(payload)
        assert len(reply['wordpressRepairErrors']) == 1 and changed in reply['wordpressRepairErrors'][0]
        assert changed_file.read_bytes() == b'changed after backup'
        assert (server / first).read_bytes() == (server / last).read_bytes() == official
        assert len(release_directories) == 1
        receipts = json.loads(report_path.read_text())['liveRepairs']
        assert [receipt['path'] for receipt in receipts] == [first, last]

print('WordPress-Referenz, PHP-Indikatoren, kombinierte Prüfungen, Quarantäne und Sammelreparatur geprüft.')
