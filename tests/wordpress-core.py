#!/usr/bin/env python3
"""Verify that the core comparison reads saved files and classifies differences."""
import hashlib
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
    assert all(issue['kind'] != 'modified' for issue in truncated['issues'])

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

print('WordPress-Referenz, PHP-Indikatoren, kombinierte Prüfungen und lokale Quarantäne geprüft.')
