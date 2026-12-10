#!/usr/bin/env python3
"""Verify S3 signing and pagination, plus WebDAV version handling."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Resources'))
import backup
from cloud_files import CloudError, canonical_etag, sign_s3, xml_response

headers = {'Host': 'examplebucket.s3.amazonaws.com', 'Range': 'bytes=0-9'}
sign_s3('AKIAIOSFODNN7EXAMPLE', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
        'us-east-1', 'GET', '/test.txt', '', headers, None, datetime(2013, 5, 24, tzinfo=timezone.utc))
assert headers['Authorization'].endswith('f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41')
assert canonical_etag('version-1') == canonical_etag('"version-1"') == '"version-1"'
assert canonical_etag('W/"version-1"') == 'W/"version-1"'
assert canonical_etag('"injected\r\nheader"') is None
for xml in (b'<!DOCTYPE root [<!ENTITY x "x">]><root/>', '<root/>'.encode('utf-16')):
    try:
        xml_response(BytesIO(xml))
    except CloudError:
        pass
    else:
        raise AssertionError('Unsichere XML-Antwort wurde akzeptiert.')

profile = {'transport': 's3', 'host': 'https://bucket.fsn1.your-objectstorage.com',
           'user': 'example', 'root': 'Bilder', 's3Region': 'fsn1'}
tree = backup.open_cloud_tree({'profile': profile, 'cloudSecret': 'test-only'})
calls = []

@contextmanager
def list_page(method, path, *, query):
    assert (method, path) == ('GET', '/')
    params = dict(query)
    assert params['prefix'] == 'Bilder/' and params['delimiter'] == '/'
    calls.append(params)
    if len(calls) == 1:
        assert 'continuation-token' not in params
        yield BytesIO(b'''<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
            <EncodingType>url</EncodingType><IsTruncated>true</IsTruncated><NextContinuationToken>x+=</NextContinuationToken>
            <Contents><Key>Bilder/Gr%C3%BC%C3%9Fe%20%231.jpg</Key><Size>4</Size><ETag>"tag"</ETag></Contents>
            </ListBucketResult>''')
    else:
        assert params['continuation-token'] == 'x+='
        yield BytesIO(b'''<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
            <EncodingType>url</EncodingType><IsTruncated>false</IsTruncated>
            <CommonPrefixes><Prefix>Bilder/Unterordner/</Prefix></CommonPrefixes></ListBucketResult>''')

with patch.object(tree, 'request', side_effect=list_page):
    photo, folder = tree.listing('')
    assert photo['name'] == 'Grüße #1.jpg' and photo['size'] == 4 and photo['identity'] == '"tag"'
    assert folder['name'] == 'Unterordner' and folder['directory']
    assert len(calls) == 2

for address, region, path in (
    ('https://bucket.hel1.your-objectstorage.com', 'hel1', '/Bilder/photo.jpg'),
    ('https://nbg1.your-objectstorage.com/bucket', 'nbg1', '/bucket/Bilder/photo.jpg'),
    ('https://bucket.s3.amazonaws.com', 'us-east-1', '/Bilder/photo.jpg'),
):
    with closing(backup.open_cloud_tree({
        'profile': {**profile, 'host': address, 's3Region': ' '}, 'cloudSecret': 'test-only',
    })) as configured:
        assert configured.region == region and configured.path('photo.jpg') == path
        signed = {'Host': configured.authority}
        configured.authorize('GET', path, '', signed, None)
        assert f'/{region}/s3/aws4_request' in signed['Authorization']

for address, secret, expected in (
    ('', '', 'Access Key ID'),
    (profile['host'], '', 'Secret Access Key'),
    ('https://u12345.your-storagebox.de', 'test-only', 'Storage Box'),
    ('https://fsn1.your-objectstorage.com', 'test-only', 'Namen des Buckets'),
):
    try:
        backup.open_cloud_tree({'profile': {**profile, 'host': address}, 'cloudSecret': secret})
    except CloudError as error:
        assert expected in str(error)
    else:
        raise AssertionError('Ungültiger S3-Zugang wurde akzeptiert.')

record = {'path': 'original.txt', 'size': 4, 'identity': '"test-etag"'}
operations = []

@contextmanager
def read_for_rename(item, scratch, report):
    assert item is record
    operations.append('download')
    yield Path(scratch) / 'source'

def write_for_rename(destination, local, report, *, sign_payload, object_headers):
    assert destination == '/Bilder/neu.txt' and sign_payload
    assert object_headers == {'content-type': 'text/plain'}
    operations.append('upload')

with (patch.object(tree, 'object_headers', return_value={'content-type': 'text/plain'}),
      patch.object(tree, 'read', side_effect=read_for_rename),
      patch.object(tree, 'remove_file', side_effect=lambda item: operations.append('delete'))):
    with patch.object(tree, 'put', side_effect=CloudError('Ziel existiert.')):
        try:
            tree.rename_file(record, 'neu.txt', lambda _: None)
        except CloudError:
            assert operations == ['download']
        else:
            raise AssertionError('Fehlgeschlagener Upload wurde als Umbenennung gemeldet.')
    operations.clear()
    with patch.object(tree, 'put', side_effect=write_for_rename):
        tree.rename_file(record, 'neu.txt', lambda _: None)
    assert operations == ['download', 'upload', 'delete']

print('S3-Signatur, Bucket-Adressen, Umbenennung ohne Überschreiben und WebDAV-ETags geprüft.')
