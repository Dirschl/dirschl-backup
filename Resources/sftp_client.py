"""Small SFTP v3 client over the OpenSSH client supplied by macOS.

OpenSSH handles authentication and host-key verification. This module only
speaks the file subsystem over its stdin and stdout.
"""

import contextlib
import io
import os
import select
import stat
import struct
import subprocess
import tempfile
import time
from enum import IntEnum
from pathlib import Path


class Packet(IntEnum):
    INIT = 1
    VERSION = 2
    OPEN = 3
    CLOSE = 4
    READ = 5
    WRITE = 6
    LSTAT = 7
    FSTAT = 8
    FSETSTAT = 10
    OPENDIR = 11
    READDIR = 12
    REMOVE = 13
    MKDIR = 14
    RMDIR = 15
    REALPATH = 16
    RENAME = 18
    STATUS = 101
    HANDLE = 102
    DATA = 103
    NAME = 104
    ATTRS = 105
    EXTENDED = 200


class SFTPError(OSError):
    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


@contextlib.contextmanager
def password_channel(password):
    secret = password.encode('utf-8')
    if len(secret) > 1022 or any(character in secret for character in (b'\0', b'\r', b'\n')):
        raise SFTPError('Das SFTP-Kennwort enthält ungültige Zeichen oder ist zu lang.')
    with tempfile.TemporaryDirectory(prefix='dirschl-sftp-auth-') as directory, contextlib.ExitStack() as pipes:
        helper = Path(directory) / 'askpass'
        helper.write_text('''#!/bin/sh
[ -z "${SSH_ASKPASS_PROMPT-}" ] || exit 1
IFS= read -r secret < "$DIRSCHL_SFTP_PASSWORD_PIPE" || exit 1
printf '%s\\n' "$secret"
''', encoding='utf-8')
        helper.chmod(0o700)
        channel = Path(directory) / 'password'
        # A FIFO keeps the password out of files, subprocess arguments and the environment.
        os.mkfifo(channel, 0o600)
        reader = os.open(channel, os.O_RDONLY | os.O_NONBLOCK)
        pipes.callback(os.close, reader)
        writer = os.open(channel, os.O_WRONLY | os.O_NONBLOCK)
        pipes.callback(os.close, writer)
        os.write(writer, secret + b'\n')
        env = os.environ.copy()
        env.pop('SSH_ASKPASS_PROMPT', None)
        env.update(SSH_ASKPASS=str(helper), SSH_ASKPASS_REQUIRE='force', DIRSCHL_SFTP_PASSWORD_PIPE=str(channel))
        yield env


def uint32(value):
    return struct.pack('>I', value)


def string(value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return uint32(len(value)) + value


class Fields:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def take(self, count):
        stop = self.offset + count
        if stop > len(self.data):
            raise SFTPError('Unvollständige SFTP-Antwort.')
        result = self.data[self.offset:stop]
        self.offset = stop
        return result

    def u32(self):
        return struct.unpack('>I', self.take(4))[0]

    def u64(self):
        return struct.unpack('>Q', self.take(8))[0]

    def string(self):
        return bytes(self.take(self.u32()))

    def attributes(self):
        flags = self.u32()
        if flags & ~0x8000000f:
            raise SFTPError('Nicht unterstützte SFTP-Dateiattribute.')
        size = self.u64() if flags & 1 else None
        if flags & 2:
            self.take(8)
        mode = self.u32() if flags & 4 else None
        modified = None
        if flags & 8:
            self.take(4)
            modified = self.u32()
        if flags & 0x80000000:
            for _ in range(self.u32()):
                self.string()
                self.string()
        return size, mode, modified

    def names(self):
        for _ in range(self.u32()):
            name = self.string().decode('utf-8', 'surrogateescape')
            self.string()  # The human-readable listing is locale-dependent.
            yield name, self.attributes()


class SFTPClient:
    block_size = 32 * 1024
    read_ahead = 16
    small_file_batch = 16
    directory_batch = 16
    timeout = 30

    def __init__(self, command, *, password=''):
        self.error_log = tempfile.TemporaryFile()
        self.process = None
        self.request_id = 0
        self.healthy = False
        self.extensions = set()
        try:
            authentication = password_channel(password) if password else contextlib.nullcontext()
            with authentication as env:
                self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=self.error_log, bufsize=0, env=env)
                self.input = self.process.stdin.fileno()
                self.output = self.process.stdout.fileno()
                os.set_blocking(self.input, False)
                self.send(Packet.INIT, uint32(3))
                packet, fields = self.receive()
                if packet != Packet.VERSION or fields.u32() != 3:
                    raise SFTPError('Der Server unterstützt SFTP Version 3 nicht.')
                while fields.offset < len(fields.data):
                    self.extensions.add(fields.string())
                    fields.string()
            self.healthy = True
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process is not None:
            self.process.stdin.close()
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
        self.error_log.close()

    def send(self, packet, payload):
        data = memoryview(uint32(len(payload) + 1) + bytes([packet]) + payload)
        deadline = time.monotonic() + self.timeout
        try:
            while data:
                if not select.select([], [self.input], [], max(0, deadline - time.monotonic()))[1]:
                    raise SFTPError('Zeitüberschreitung beim SFTP-Zugriff.')
                data = data[os.write(self.input, data):]
        except OSError:
            self.healthy = False
            raise

    def read_exact(self, size, deadline):
        result = bytearray()
        while len(result) < size:
            if not select.select([self.output], [], [], max(0, deadline - time.monotonic()))[0]:
                raise SFTPError('Der SFTP-Server antwortet nicht rechtzeitig.')
            block = os.read(self.output, size - len(result))
            if not block:
                self.error_log.seek(0)
                detail = self.error_log.read(2000).decode('utf-8', 'replace').strip()
                raise SFTPError(detail or 'Die SFTP-Verbindung wurde geschlossen.')
            result.extend(block)
        return result

    def receive(self):
        deadline = time.monotonic() + self.timeout
        try:
            size = struct.unpack('>I', self.read_exact(4, deadline))[0]
            if not 1 <= size <= 1024 * 1024:
                raise SFTPError('Ungültige SFTP-Paketgröße.')
            body = self.read_exact(size, deadline)
            return body[0], Fields(body[1:])
        except OSError:
            self.healthy = False
            raise

    def begin(self, packet, payload):
        self.request_id = (self.request_id + 1) & 0xffffffff
        self.send(packet, uint32(self.request_id) + payload)
        return self.request_id

    @staticmethod
    def result(packet, fields, expected, *, eof=False):
        if packet == Packet.STATUS:
            status = fields.u32()
            if status == 0 and expected == Packet.STATUS:
                return None
            if status == 1 and eof:
                return None
            raise SFTPError(f'SFTP-Zugriff fehlgeschlagen (Status {status}).', status=status)
        if packet != expected:
            raise SFTPError('Unerwartete SFTP-Antwort.')
        return fields

    def request(self, packet, payload, expected=Packet.STATUS, *, eof=False):
        identifier = self.begin(packet, payload)
        response, fields = self.receive()
        if fields.u32() != identifier:
            self.healthy = False
            raise SFTPError('Die SFTP-Antwort gehört nicht zur Anfrage.')
        return self.result(response, fields, expected, eof=eof)

    def batch(self, packet, payloads, expected=Packet.STATUS, *, eof=False):
        replies = [None] * len(payloads)
        try:
            waiting = {self.begin(packet, payload): index for index, payload in enumerate(payloads)}
            while waiting:
                response, fields = self.receive()
                identifier = fields.u32()
                if identifier not in waiting:
                    raise SFTPError('Die SFTP-Antwort gehört nicht zur Anfrage.')
                replies[waiting.pop(identifier)] = (response, fields)
        except BaseException:
            self.healthy = False
            raise
        return [self.result(response, fields, expected, eof=eof) for response, fields in replies]

    @contextlib.contextmanager
    def handle(self, packet, payload):
        handle = self.request(packet, payload, Packet.HANDLE).string()
        try:
            yield string(handle)
        finally:
            if self.healthy:
                self.request(Packet.CLOSE, string(handle))

    @staticmethod
    def canonical_path(fields):
        paths = list(fields.names())
        if len(paths) != 1 or not paths[0][0].startswith('/'):
            raise SFTPError('Der SFTP-Ordner konnte nicht eindeutig aufgelöst werden.')
        return paths[0][0]

    def realpath(self, path):
        return self.canonical_path(self.request(Packet.REALPATH, string(path), Packet.NAME))

    def realpaths(self, paths):
        return [self.canonical_path(reply) for reply in self.batch(Packet.REALPATH, [string(path) for path in paths], Packet.NAME)]

    def listing(self, path):
        with self.handle(Packet.OPENDIR, string(path)) as handle:
            while True:
                fields = self.request(Packet.READDIR, handle, Packet.NAME, eof=True)
                if fields is None:
                    return
                yield from fields.names()

    def listings(self, paths):
        if len(paths) > self.directory_batch:
            raise ValueError('Zu viele SFTP-Ordner in einer Abfrage.')
        opened = self.batch(Packet.OPENDIR, [string(path) for path in paths], Packet.HANDLE)
        handles = [string(reply.string()) for reply in opened]
        result = [[] for _ in handles]
        active = dict(enumerate(handles))
        try:
            while active:
                replies = self.batch(Packet.READDIR, list(active.values()), Packet.NAME, eof=True)
                for index, reply in zip(list(active), replies):
                    if reply is None:
                        del active[index]
                    else:
                        result[index].extend(reply.names())
        finally:
            if self.healthy:
                self.batch(Packet.CLOSE, handles)
        return result

    def attributes(self, path):
        try:
            return self.request(Packet.LSTAT, string(path), Packet.ATTRS).attributes()
        except SFTPError as error:
            if error.status == 2:
                return None
            raise

    def download(self, path, output, size, modified, report):
        with self.handle(Packet.OPEN, string(path) + uint32(1) + uint32(0)) as handle:
            before = self.request(Packet.FSTAT, handle, Packet.ATTRS).attributes()
            if not self.matches(before, size, modified):
                raise SFTPError('Die Serverdatei hat sich vor dem Download geändert.')
            pending = {}
            offset = 0

            def read(position, length):
                key = self.begin(Packet.READ, handle + struct.pack('>QI', position, length))
                pending[key] = (position, length)

            try:
                while offset < size or pending:
                    while offset < size and len(pending) < self.read_ahead:
                        count = min(self.block_size, size - offset)
                        read(offset, count)
                        offset += count
                    packet, fields = self.receive()
                    request = fields.u32()
                    if request not in pending:
                        raise SFTPError('Die SFTP-Daten gehören nicht zur Anfrage.')
                    position, count = pending.pop(request)
                    block = self.result(packet, fields, Packet.DATA).string()
                    if not block or len(block) > count:
                        raise SFTPError('Ungültiger SFTP-Datenblock.')
                    output.seek(position)
                    output.write(block)
                    report(len(block))
                    if len(block) < count:
                        read(position + len(block), count - len(block))
            except BaseException:
                # A partially consumed pipeline cannot be reused or closed with
                # another request until all outstanding replies have been read.
                self.healthy = False
                raise
            after = self.request(Packet.FSTAT, handle, Packet.ATTRS).attributes()
            if before != after:
                raise SFTPError('Die Serverdatei hat sich während des Downloads geändert.')

    def download_small(self, files):
        # Bound both the number of handles and the amount of outstanding data.
        if len(files) > self.small_file_batch or any(not 0 <= size <= self.block_size for _, size, _ in files):
            raise ValueError('Ungültige SFTP-Dateigruppe.')
        paths = [string(path) for path, _, _ in files]
        opened = self.batch(Packet.OPEN, [path + uint32(1) + uint32(0) for path in paths], Packet.HANDLE)
        handles = [string(reply.string()) for reply in opened]
        try:
            before = [reply.attributes() for reply in self.batch(Packet.FSTAT, handles, Packet.ATTRS)]
            if any(not self.matches(attributes, size, modified) for attributes, (_, size, modified) in zip(before, files)):
                raise SFTPError('Eine Serverdatei hat sich vor dem Download geändert.')
            reads = [handle + struct.pack('>QI', 0, size) for handle, (_, size, _) in zip(handles, files) if size]
            blocks = iter(reply.string() for reply in self.batch(Packet.READ, reads, Packet.DATA))
            data = [next(blocks) if size else b'' for _, size, _ in files]
            after = [reply.attributes() for reply in self.batch(Packet.FSTAT, handles, Packet.ATTRS)]
            if before != after:
                raise SFTPError('Eine Serverdatei hat sich während des Downloads geändert.')
        finally:
            if self.healthy:
                self.batch(Packet.CLOSE, handles)
        for index, (path, size, modified) in enumerate(files):
            if len(data[index]) != size:
                if not 0 < len(data[index]) < size:
                    raise SFTPError('Ungültiger SFTP-Datenblock.')
                recovered = io.BytesIO()
                self.download(path, recovered, size, modified, lambda _: None)
                data[index] = recovered.getvalue()
        attributes = self.batch(Packet.LSTAT, paths, Packet.ATTRS)
        if any(not self.matches(reply.attributes(), size, modified) for reply, (_, size, modified) in zip(attributes, files)):
            raise SFTPError('Eine Serverdatei hat sich während des Downloads geändert.')
        return data

    @staticmethod
    def matches(attributes, size, modified):
        if attributes is None:
            return False
        length, mode, stamp = attributes
        return length == size and mode is not None and stat.S_ISREG(mode) and (modified is None or stamp == modified)

    def upload(self, path, source, times, report):
        flags = 2 | 8 | 32  # WRITE | CREAT | EXCL
        with self.handle(Packet.OPEN, string(path) + uint32(flags) + struct.pack('>II', 4, 0o644)) as handle:
            position = 0
            while block := source.read(self.block_size):
                self.request(Packet.WRITE, handle + struct.pack('>Q', position) + string(block))
                position += len(block)
                report(len(block))
            if times is not None:
                self.request(Packet.FSETSTAT, handle + struct.pack('>III', 8, *times))

    def mkdir(self, path):
        self.request(Packet.MKDIR, string(path) + uint32(0))

    def rename(self, old, new):
        self.request(Packet.RENAME, string(old) + string(new))

    def replace(self, old, new):
        self.request(Packet.EXTENDED, string('posix-rename@openssh.com') + string(old) + string(new))

    def set_permissions(self, path, mode):
        self.request(Packet.EXTENDED, string('lsetstat@openssh.com') + string(path) + struct.pack('>II', 4, mode))

    def remove(self, path, directory):
        self.request(Packet.RMDIR if directory else Packet.REMOVE, string(path))
