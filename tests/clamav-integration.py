#!/usr/bin/env python3
"""Exercise the bundled backup engine with an optional, separately installed ClamAV."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid


def run_test(bundle, signature_source, refresh_signatures):
    engine = bundle / 'Contents' / 'Resources' / 'backup.py'
    with tempfile.TemporaryDirectory(prefix='dirschl-clamav-test-') as name:
        root = Path(name)
        source, destination, restore_target = (root / folder for folder in ('source', 'archives', 'restore'))
        for folder in (source, destination, restore_target):
            folder.mkdir()
        index_php = source / 'index.php'
        index_php.write_text('<?php echo "DIRSCHL Backup Test";\n', encoding='utf-8')
        dump = root / 'source.sql'
        sql = b'CREATE TABLE wp_test (id INT);\nINSERT INTO wp_test VALUES (1);\n'
        dump.write_bytes(sql)
        profile = {'id': str(uuid.uuid4()), 'name': 'ClamAV integration', 'transport': 'local',
                   'root': str(source), 'databaseMode': 'manual', 'manualDump': str(dump),
                   'encryptArchive': True, 'excludes': ''}
        env = {**os.environ, 'DIRSCHL_BACKUP_WORK_DIR': str(root / 'Work'),
               'RESTIC_CACHE_DIR': str(root / 'restic-cache')}
        base = {'profile': profile, 'destination': str(destination), 'repositoryPassword': 'fixture only',
                'backupScope': {'files': True, 'database': True}, 'malwareScanEnabled': False}

        def action(name, **options):
            request = json.dumps({**base, **options, 'action': name})
            process = subprocess.run([sys.executable, '-B', str(engine)], input=request, env=env,
                                     capture_output=True, text=True, timeout=900)
            records = [json.loads(line) for line in process.stdout.splitlines() if line.startswith('{')]
            assert process.returncode == 0 and records and not records[-1].get('error'), (name, records[-1:], process.stderr)
            return records[-1], [record['progress'] for record in records if 'progress' in record]

        def restore(snapshot):
            reply, _ = action('restore', snapshot=snapshot, restoreDestination=str(restore_target))
            restored = Path(reply['folder'])
            assert (restored / 'site' / index_php.name).read_bytes() == index_php.read_bytes()
            assert (restored / 'database.sql').read_bytes() == dump.read_bytes()
            return restored

        snapshot, progress = action('backup')
        assert not snapshot.get('malwareReport') and all('ClamAV' not in step['phase'] for step in progress)
        scanner_root = root / 'Malware-Prüfung'
        assert not scanner_root.exists()
        action('verify')
        restore(snapshot['snapshot'])
        print('Scanner aus: verschlüsselte Dateien und SQL gesichert, geprüft und wiederhergestellt.')
        if signature_source is None:
            return

        database = scanner_root / 'Signaturen'
        database.mkdir(parents=True, mode=0o700)
        for signature in signature_source.iterdir():
            if signature.is_file() and not signature.is_symlink() and signature.suffix in ('.cvd', '.cld', '.sign'):
                shutil.copyfile(signature, database / signature.name)
        if refresh_signatures:
            status, _ = action('malwareSetup')
        else:
            (scanner_root / 'signatures-checked').touch()
            status, _ = action('malwareStatus')
        assert status['malwareStatus']['ready'], status
        print('Scanner bereit:', status['malwareStatus']['version'])

        clean, _ = action('backup', malwareScanEnabled=True)
        assert clean['malwareReport']['state'] == 'clean' and clean['malwareReport']['checked'] == 2, clean

        marker_file = source / 'eicar-fixture.txt'
        marker_file.write_bytes(b'X5O!P%@AP[4' + b'\\PZX54(P^)7CC)7}$' + b'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*')
        # EICAR is a harmless standalone fixture. Use a separate signature to test a valid SQL dump.
        sql_marker = b'DIRSCHL-SQL-INTEGRATION-FIXTURE-74c3f1'
        dump.write_bytes(sql + b'-- ' + sql_marker + b'\n')
        (database / 'dirschl-integration.ndb').write_text(f'DIRSCHL.Test.SQL:0:*:{sql_marker.hex()}\n', encoding='ascii')
        infected, progress = action('backup', malwareScanEnabled=True)
        report = infected['malwareReport']
        assert report['state'] == 'found', report
        assert {item['path'] for item in report['findings']} == {f'site/{marker_file.name}', 'database.sql'}, report
        assert any(step.get('done') == step.get('total') == 3 and step.get('unit') == 'files' for step in progress)
        again, _ = action('scanSavedBackup', snapshot=infected['snapshot'])
        assert again['malwareReport']['findingCount'] == 2, again
        action('verify')
        restored = restore(infected['snapshot'])
        assert (restored / 'site' / marker_file.name).read_bytes() == marker_file.read_bytes()
        print('Scanner an: EICAR-Datei und SQL-Testmarker erkannt. Fortschritt, erneuter Scan und Restore bestätigt.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='path to the DIRSCHL Backup app bundle')
    parser.add_argument('--signatures', type=Path, help='copy official CVD/CLD files for the real scanner test')
    parser.add_argument('--refresh-signatures', action='store_true', help='contact the official servers with FreshClam')
    args = parser.parse_args()
    if args.refresh_signatures and args.signatures is None:
        parser.error('--refresh-signatures requires --signatures')
    run_test(args.bundle.resolve(), args.signatures, args.refresh_signatures)
