#!/usr/bin/env python3
"""Check overview totals against ordinary and locked archive fixtures."""
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Resources'))
import backup


with tempfile.TemporaryDirectory(prefix='dirschl-overview-tests-') as name:
    base = Path(name).resolve()
    target = base / 'target'
    target.mkdir()
    profile = {'id': str(uuid.uuid4()), 'name': 'Overview', 'transport': 'local', 'encryptArchive': False}
    request = {'action': 'profileOverview', 'profile': profile, 'destination': str(target), 'repositoryPassword': ''}

    def summary(**changes):
        return backup.operation({**request, **changes})['profileArchiveOverview']

    assert summary(destination='') == {'status': 'noDestination'}
    assert summary(destination=str(base / 'offline')) == {'status': 'offline'}
    empty = summary()
    assert (empty['status'], empty['count'], empty['bytes'], empty['historyComplete']) == ('available', 0, 0, True), empty
    assert empty['encryptedCount'] == empty['unencryptedCount'] == 0

    root, _ = backup.profile_storage(request, create=True)
    total = 0
    snapshots = root / 'Sicherungsstände'
    for index in range(2):
        folder = snapshots / ('plain-' + str(index) * 32)
        folder.mkdir(parents=True)
        meta = folder / 'backup.json'
        meta.write_text(json.dumps({'date': f'2026-12-0{index + 1}T10:35:10+00:00', 'databaseIncluded': index == 1,
                                    'fileBytes': 32768}))
        total += meta.stat().st_blocks * 512
        if index == 1:
            sql = folder / 'database.sql'
            sql.write_bytes(b'-- export\n')
            total += sql.stat().st_blocks * 512

    shared = snapshots / ('plain-' + '0' * 32) / 'shared'
    shared.write_bytes(bytes(range(256)) * 128)
    total += shared.stat().st_blocks * 512
    os.link(shared, snapshots / ('plain-' + '1' * 32) / 'same-content')
    outside = base / 'outside'
    outside.write_bytes(bytes(range(256)) * 512)
    (snapshots / 'outside').symlink_to(outside)
    stage = root / '.in-arbeit-demo'
    stage.mkdir()
    (stage / 'stale').write_bytes(bytes(range(256)) * 512)

    result = summary()
    assert result['status'] == 'available' and result['count'] == 2, result
    assert result['unencryptedCount'] == 2 and result['encryptedCount'] == 0, result
    assert result['latest'] == '2026-12-02T10:35:10+00:00' and result['bytes'] == total, result
    assert result['snapshotBytes'] == 32778 and not result['backingImage'], result
    linked_profile = {**profile, 'id': str(uuid.uuid4()),
                      'linkedBackupFolder': {'owner': profile['id'], 'name': root.name}}
    assert summary(profile=linked_profile)['storageID'] == result['storageID']
    independent_profile = {**profile, 'id': str(uuid.uuid4()), 'name': 'Independent'}
    assert summary(profile=independent_profile)['storageID'] != result['storageID']
    assert summary(profile={**profile, 'linkedBackupFolder': {'owner': str(uuid.uuid4()), 'name': root.name}})['status'] == 'unavailable'

    image = base / 'mounted.sparsebundle'
    bands = image / 'bands'
    bands.mkdir(parents=True)
    band = bands / '0'
    band.write_bytes(bytes(range(256)) * 512)
    with patch.object(backup, 'archive_backing_image', return_value=image):
        measured = summary()
        assert measured['backingImage'] and measured['bytes'] == band.stat().st_blocks * 512, measured
        assert measured['snapshotBytes'] == result['snapshotBytes'], measured
        assert measured['storageID'] != result['storageID']
        assert summary(profile=independent_profile)['storageID'] == measured['storageID']

    repo = root / 'Verschlüsselt'
    repo.mkdir()
    config = repo / 'config'
    config.write_text('fixture')
    total += config.stat().st_blocks * 512
    locked = summary()
    assert locked['count'] == 2 and locked['needsPassword'] and not locked['historyComplete'], locked
    assert locked['unencryptedCount'] == 2 and 'encryptedCount' not in locked, locked
    assert locked['bytes'] == total, locked
    encrypted_snapshots = [{'id': 'a' * 64, 'time': '2026-12-06T08:13:00+00:00', 'tags': ['nur-dateien']}]
    with patch.object(backup, 'restic', return_value=([], {})), \
         patch.object(backup, 'snapshot_list', return_value=encrypted_snapshots):
        unlocked = summary(repositoryPassword='local test')
        assert unlocked['count'] == 3 and not unlocked['needsPassword'] and unlocked['historyComplete'], unlocked
        assert unlocked['unencryptedCount'] == 2 and unlocked['encryptedCount'] == 1, unlocked
        assert unlocked['latest'] == '2026-12-06T08:13:00+00:00'

print('Profilübersicht: Zielstatus, Sicherungsanzahl, Archivbelegung und verschlüsselte Stände geprüft.')
