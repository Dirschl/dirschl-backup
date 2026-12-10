"""HTTPS file access for WebDAV collections and S3-compatible buckets."""
import base64
import contextlib
import hashlib
import hmac
from http.client import HTTPSConnection
import os
import re
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

DAV = '{DAV:}'
XML_LIMIT = 32 * 1024 * 1024
BLOCK_SIZE = 256 * 1024
S3_SINGLE_UPLOAD_LIMIT = 5_000_000_000


class CloudError(OSError):
    pass


def uri(text, safe=''):
    return quote(text, safe=safe)


def xml_response(response):
    body = response.read(XML_LIMIT + 1)
    if len(body) > XML_LIMIT or b'\0' in body or re.search(br'<!\s*(?:DOCTYPE|ENTITY)', body, re.I):
        raise CloudError('Die XML-Antwort des Speichers ist zu groß oder ungültig.')
    try:
        # Explicit UTF-8 also prevents hiding DOCTYPE in an alternate encoding.
        return ElementTree.fromstring(body.decode('utf-8-sig'))
    except (ElementTree.ParseError, UnicodeError) as error:
        raise CloudError('Der Speicher hat keine gültige XML-Antwort geliefert.') from error


def utc_timestamp(value):
    if not value:
        return None
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00')) if 'T' in value else parsedate_to_datetime(value)
        return date.timestamp() if date.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def canonical_etag(value):
    if not value:
        return None
    value = value.strip()
    weak = value.startswith('W/')
    body = value[2:] if weak else value
    if body.startswith('"') and body.endswith('"'):
        body = body[1:-1]
    if not re.fullmatch(r'[!#-~]*', body):
        return None
    return ('W/' if weak else '') + '"' + body + '"'


class HTTPFileTree:
    def __init__(self, profile, secret, entry, valid_name):
        self.entry_factory, self.valid_name = entry, valid_name
        url = urlsplit(profile.get('host', '').strip())
        self.root = profile.get('root', '').strip('/')
        if (url.scheme != 'https' or not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or not profile.get('user') or not secret):
            raise CloudError('Bitte HTTPS-Adresse, Benutzerkennung und Kennwort des Speichers eintragen.')
        path = unquote(url.path, errors='strict')
        for component in (path.strip('/') + '/' + self.root).strip('/').split('/'):
            if component:
                valid_name(component)
        self.origin = 'https://' + url.netloc
        self.base_path = path.rstrip('/')
        self.authority = url.netloc.lower()
        self.user, self.secret = profile['user'], secret
        self.connection = HTTPSConnection(url.hostname, url.port, timeout=30)

    def close(self):
        self.connection.close()

    def authorize(self, method, path, query, headers, payload_hash):
        raise NotImplementedError

    @contextlib.contextmanager
    def request(self, method, path, *, query=(), headers=None, body=None, payload_hash=None, expected=(200,)):
        target = uri(path, safe='/')
        query_string = '&'.join(key + '=' + value for key, value in sorted((uri(k), uri(v)) for k, v in query))
        request_headers = {**(headers or {}), 'Host': self.authority, 'Accept-Encoding': 'identity'}
        self.authorize(method, target, query_string, request_headers, payload_hash)
        try:
            self.connection.request(method, target + ('?' + query_string if query_string else ''), body=body, headers=request_headers)
            with self.connection.getresponse() as response:
                if response.status not in expected:
                    if response.status in (409, 412):
                        raise CloudError('Der Eintrag wurde geändert, ist bereits vorhanden oder sein Zielordner fehlt.')
                    raise CloudError(f'{method} beim Speicher fehlgeschlagen (HTTP {response.status}).')
                yield response
        except BaseException:
            self.connection.close()
            raise

    def browser_item(self, name, directory, kind, size=None, modified=None, etag=None, *, strict=False):
        if not strict and not self.valid_name(name, False):
            return None
        self.valid_name(name)
        entry = self.entry_factory(name, directory, kind, size, modified)
        version = canonical_etag(etag)
        if version and kind == 'file':
            entry['identity'] = version
        return entry

    @contextlib.contextmanager
    def read(self, record, scratch, report):
        version = record.get('identity')
        headers = {'If-Match': version} if version and not version.startswith('W/') else {}
        with tempfile.NamedTemporaryFile(prefix='cloud-', dir=scratch, delete=False) as pending:
            path = Path(pending.name)
            try:
                with self.request('GET', self.path(record['path']), headers=headers) as response:
                    received_version = canonical_etag(response.getheader('ETag'))
                    if received_version and version and received_version.removeprefix('W/') != version.removeprefix('W/'):
                        raise CloudError('Die Datei hat sich seit der Auswahl geändert.')
                    received = 0
                    while block := response.read(BLOCK_SIZE):
                        received += len(block)
                        if received > record['size']:
                            raise CloudError('Die Dateigröße hat sich beim Laden geändert.')
                        pending.write(block)
                        report(len(block))
                if received != record['size']:
                    raise CloudError('Die Datei wurde nicht vollständig geladen.')
                pending.close()
                if record.get('modified') is not None:
                    os.utime(path, (record['modified'], record['modified']))
                yield path
            finally:
                path.unlink(missing_ok=True)

    def put(self, path, source, report, *, sign_payload=False, object_headers=None, expected_version=None):
        with source.open('rb') as stream:
            stat = os.fstat(stream.fileno())
            if sign_payload and stat.st_size > S3_SINGLE_UPLOAD_LIMIT:
                raise CloudError('S3-Dateien über 5 GB benötigen einen Multipart-Upload.')
            digest = None
            if sign_payload:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(BLOCK_SIZE), b''):
                    digest.update(block)
                stream.seek(0)
            def blocks():
                remaining = stat.st_size
                while remaining:
                    block = stream.read(min(BLOCK_SIZE, remaining))
                    if not block:
                        raise CloudError('Die Quelldatei wurde beim Upload verkürzt.')
                    remaining -= len(block)
                    yield block
                    report(len(block))
                now = os.fstat(stream.fileno())
                if (now.st_size, now.st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
                    raise CloudError('Die Quelldatei wurde während des Uploads geändert.')
            condition = {'If-Match': expected_version} if expected_version else {'If-None-Match': '*'}
            headers = {'content-type': 'application/octet-stream', **(object_headers or {}),
                       'Content-Length': str(stat.st_size), **condition}
            with self.request('PUT', path, body=blocks(), payload_hash=digest.hexdigest() if digest else None,
                              headers=headers, expected=(200, 201, 204)) as response:
                response.read(4096)

    def replace_file(self, record, source, report):
        version = record.get('identity')
        if not version or version.startswith('W/'):
            raise CloudError('Das Ziel meldet keine eindeutige Dateiversion für sicheres Überschreiben.')
        is_s3 = self.protocol == 's3'
        metadata = self.object_headers(record) if is_s3 else None
        self.put(self.path(record['path']), source, report, sign_payload=is_s3,
                 object_headers=metadata, expected_version=version)


class WebDAVTree(HTTPFileTree):
    protocol = 'webdav'

    def authorize(self, method, path, query, headers, payload_hash):
        if ':' in self.user:
            raise CloudError('Der WebDAV-Benutzername darf keinen Doppelpunkt enthalten.')
        token = base64.b64encode(f'{self.user}:{self.secret}'.encode()).decode('ascii')
        headers['Authorization'] = 'Basic ' + token

    def path(self, relative):
        return '/' + '/'.join(filter(None, (self.base_path.strip('/'), self.root, relative)))

    def listing(self, directory, *, strict=False):
        path = '/' + self.path(directory).strip('/') + '/'
        path = '/' if path == '//' else path
        body = (b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getcontentlength/>'
                b'<d:getlastmodified/><d:getetag/></d:prop></d:propfind>')
        with self.request('PROPFIND', path, headers={'Depth': '1', 'Content-Type': 'application/xml'},
                          body=body, expected=(207,)) as response:
            xml = xml_response(response)
        if xml.tag != DAV + 'multistatus':
            raise CloudError('Der Server hat keine gültige WebDAV-Ordnerliste geliefert.')
        entries = {}
        for node in xml.findall(DAV + 'response'):
            href = urlsplit(node.findtext(DAV + 'href', ''))
            if href.netloc and (href.netloc.lower() != self.authority or href.scheme not in ('', 'https')):
                continue
            remote_path = unquote(href.path, errors='strict')
            if not remote_path.startswith(path) or remote_path.rstrip('/') == path.rstrip('/'):
                continue
            name = remote_path[len(path):].removesuffix('/')
            values = {}
            for propstat in node.findall(DAV + 'propstat'):
                if re.search(r'\s200(?:\s|$)', propstat.findtext(DAV + 'status', '')):
                    values.update((prop.tag, prop) for prop in propstat.findall(DAV + 'prop/*'))
            if not values:
                if strict:
                    raise CloudError('Die Eigenschaften eines WebDAV-Eintrags sind nicht lesbar.')
                continue
            resource = values.get(DAV + 'resourcetype')
            kind = 'dir' if resource is not None and resource.find(DAV + 'collection') is not None else 'file'
            length = values.get(DAV + 'getcontentlength')
            size = int(length.text) if length is not None and (length.text or '').isdigit() else None
            if kind == 'file' and size is None:
                if strict:
                    raise CloudError('Die Größe eines WebDAV-Eintrags fehlt.')
                continue
            date, etag = (values.get(DAV + key) for key in ('getlastmodified', 'getetag'))
            entry = self.browser_item(name, directory, kind, size, utc_timestamp(date.text if date is not None else None),
                                      etag.text if etag is not None else None, strict=strict)
            if entry is not None:
                if name in entries:
                    raise CloudError('Der WebDAV-Server hat einen Eintrag doppelt gemeldet.')
                entries[name] = entry
        return list(entries.values())

    def write(self, dest, source, report):
        self.put(self.path(dest), source, report)

    def mkdir(self, path):
        with self.request('MKCOL', self.path(path), expected=(201,)) as response:
            response.read(4096)

    def move(self, old, new):
        dst = self.origin + uri(self.path(new), safe='/')
        with self.request('MOVE', self.path(old), headers={'Destination': dst, 'Overwrite': 'F'}, expected=(201, 204)) as response:
            response.read(4096)

    def remove(self, path, directory):
        if directory and self.listing(path, strict=True):
            raise CloudError('Der WebDAV-Ordner ist noch befüllt.')
        target = self.path(path) + ('/' if directory else '')
        with self.request('DELETE', target, expected=(200, 204)) as response:
            response.read(4096)


def sign_s3(user, secret, region, method, path, query, headers, payload_hash, now):
    stamp = now.strftime('%Y%m%dT%H%M%SZ')
    day = stamp[:8]
    headers['x-amz-date'] = stamp
    headers['x-amz-content-sha256'] = payload_hash or hashlib.sha256(b'').hexdigest()
    signed = {name.lower(): ' '.join(value.split()) for name, value in headers.items()}
    keys = ';'.join(sorted(signed))
    canonical_headers = ''.join(f'{key}:{signed[key]}\n' for key in sorted(signed))
    request = '\n'.join((method, path, query, canonical_headers, keys, headers['x-amz-content-sha256']))
    scope = f'{day}/{region}/s3/aws4_request'
    algorithm = 'AWS4-HMAC-SHA256'
    signing_text = '\n'.join((algorithm, stamp, scope, hashlib.sha256(request.encode()).hexdigest()))
    signing_key = ('AWS4' + secret).encode()
    for part in (day, region, 's3', 'aws4_request'):
        signing_key = hmac.digest(signing_key, part.encode(), 'sha256')
    signature = hmac.new(signing_key, signing_text.encode(), 'sha256').hexdigest()
    headers['Authorization'] = f'{algorithm} Credential={user}/{scope}, SignedHeaders={keys}, Signature={signature}'


class S3Tree(HTTPFileTree):
    protocol = 's3'

    def __init__(self, profile, secret, entry, valid_name):
        url = urlsplit(profile.get('host', '').strip())
        host = url.hostname or ''
        if host.endswith('.your-storagebox.de'):
            raise CloudError('Diese Hetzner-Adresse gehört zu einer Storage Box. Dafür WebDAV oder SFTP auswählen.')
        if not host or not profile.get('user', '').strip() or not secret:
            raise CloudError('Für S3 die HTTPS-Adresse des Buckets, Access Key ID und Secret Access Key eintragen.')
        hetzner = re.fullmatch(r'(?:(.+)\.)?([a-z0-9-]+)\.your-objectstorage\.com', host)
        if hetzner and not hetzner[1] and not url.path.strip('/'):
            raise CloudError('Die S3-Adresse muss den Namen des Buckets enthalten.')
        super().__init__(profile, secret, entry, valid_name)
        self.region = (profile.get('s3Region') or '').strip() or (hetzner[2] if hetzner else 'us-east-1')
        if not re.fullmatch(r'[A-Za-z0-9-]+', self.region) or not re.fullmatch(r'[A-Za-z0-9_-]+', self.user):
            raise CloudError('Die S3-Region oder Access Key ID ist ungültig.')

    def authorize(self, method, path, query, headers, payload_hash):
        sign_s3(self.user, self.secret, self.region, method, path, query, headers, payload_hash, datetime.now(timezone.utc))

    def key(self, relative):
        return '/'.join(filter(None, (self.root, relative)))

    def path(self, relative):
        return self.base_path + '/' + self.key(relative)

    def listing(self, directory, *, strict=False):
        prefix = self.key(directory)
        if prefix:
            prefix += '/'
        params = [('list-type', '2'), ('prefix', prefix), ('delimiter', '/'), ('encoding-type', 'url')]
        tokens, entries = set(), {}
        token = None
        while True:
            query = params + ([('continuation-token', token)] if token else [])
            with self.request('GET', self.base_path + '/', query=query) as response:
                xml = xml_response(response)
            if xml.tag.rpartition('}')[-1] != 'ListBucketResult':
                raise CloudError('Der S3-Endpunkt hat keine Bucket-Liste geliefert.')
            encoded = xml.findtext('{*}EncodingType') == 'url'
            for node in xml:
                kind = {'CommonPrefixes': 'dir', 'Contents': 'file'}.get(node.tag.rpartition('}')[-1])
                if kind is None:
                    continue
                key = node.findtext('{*}Prefix' if kind == 'dir' else '{*}Key', '')
                key = unquote(key, errors='strict') if encoded else key
                if key == prefix:
                    continue
                if not key.startswith(prefix):
                    raise CloudError('Die S3-Liste enthält einen Eintrag außerhalb des gewählten Präfixes.')
                name = key[len(prefix):].removesuffix('/') if kind == 'dir' else key[len(prefix):]
                length = node.findtext('{*}Size', '')
                size = int(length) if length.isdigit() else None
                entry = self.browser_item(name, directory, kind, size, utc_timestamp(node.findtext('{*}LastModified')),
                                          node.findtext('{*}ETag'), strict=strict)
                if entry is not None:
                    if name in entries:
                        raise CloudError('Ein S3-Objekt und ein Ordner verwenden denselben Namen.')
                    entries[name] = entry
            if xml.findtext('{*}IsTruncated') != 'true':
                return list(entries.values())
            token = xml.findtext('{*}NextContinuationToken')
            if not token or token in tokens:
                raise CloudError('Die S3-Liste kann nicht vollständig geladen werden.')
            tokens.add(token)

    def mkdir(self, path):
        with self.request('PUT', self.path(path) + '/', headers={'If-None-Match': '*', 'Content-Length': '0'}) as response:
            response.read(4096)

    def write(self, dest, source, report):
        self.put(self.path(dest), source, report, sign_payload=True)

    def object_headers(self, record):
        version = record.get('identity')
        if not version or version.startswith('W/'):
            raise CloudError('Die S3-Dateiversion konnte nicht eindeutig geprüft werden.')
        with self.request('HEAD', self.path(record['path'])) as response:
            if canonical_etag(response.getheader('ETag')) != version:
                raise CloudError('Die Datei hat sich seit der Auswahl geändert.')
            return {key.lower(): value for key, value in response.getheaders()
                    if key.lower() in ('cache-control', 'content-disposition', 'content-encoding',
                                       'content-language', 'content-type', 'expires')
                    or key.lower().startswith('x-amz-meta-')}

    def remove_file(self, record):
        # Some S3-compatible servers ignore If-Match on DELETE. Verify the current ETag immediately before sending it.
        self.object_headers(record)
        with self.request('DELETE', self.path(record['path']), headers={'If-Match': record['identity']},
                          expected=(200, 204)) as response:
            response.read(4096)

    def rename_file(self, record, target, report):
        if record['size'] > S3_SINGLE_UPLOAD_LIMIT:
            raise CloudError('S3-Dateien über 5 GB benötigen einen Multipart-Upload.')
        metadata = self.object_headers(record)
        # CopyObject ignores the destination's If-None-Match on some providers. PutObject protects the target key.
        with tempfile.TemporaryDirectory(prefix='dirschl-s3-rename-') as scratch:
            with self.read(record, scratch, report) as local:
                self.put(self.path(target), local, report, sign_payload=True, object_headers=metadata)
        try:
            self.remove_file(record)
        except OSError as error:
            raise CloudError(f'Die Kopie wurde gespeichert. Die S3-Quelle konnte nicht gelöscht werden. {error}') from error
