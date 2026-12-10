<?php

function checkedPath(string $root, string $relative): string {
    foreach (explode('/', $relative) as $component) {
        if (connectorFile($component)) {
            throw new \RuntimeException();
        }
    }
    $path = $root . '/' . $relative;
    clearstatcache(true);
    if (realpath($path) !== $path) {
        throw new \RuntimeException();
    }
    return $path;
}

function fileVersion(array $stat): string {
    return hash('sha256', implode(':', [
        $stat['dev'], $stat['ino'], $stat['size'], $stat['mtime'], $stat['ctime'],
    ]));
}

final class Output {
    private $encoder = null;

    public function __construct(string $type) {
        header('Content-Type: ' . $type);
        header('X-Accel-Buffering: no');
        if (strtolower(trim($_SERVER['HTTP_ACCEPT_ENCODING'] ?? '')) === 'gzip' && function_exists('deflate_init')) {
            $this->encoder = deflate_init(ZLIB_ENCODING_GZIP, ['level' => 3]);
            if ($this->encoder === false) {
                throw new \RuntimeException();
            }
            header('Content-Encoding: gzip');
            header('Vary: Accept-Encoding');
        }
    }

    public function write(string $value): void {
        if ($this->encoder !== null) {
            $value = deflate_add($this->encoder, $value, ZLIB_NO_FLUSH);
            if ($value === false) {
                throw new \RuntimeException();
            }
        }
        echo $value;
    }

    public function finish(): void {
        if ($this->encoder !== null) {
            $bytes = deflate_add($this->encoder, '', ZLIB_FINISH);
            if ($bytes === false) {
                throw new \RuntimeException();
            }
            echo $bytes;
        }
    }
}

function streamFiles(string $root, array $entries, int $offset, ?string $version): void {
    $output = new Output('application/vnd.dirschl-backup.direct-files');
    $pending = 0;
    foreach ($entries as $index => [$relative, $size, $modified]) {
        $path = checkedPath($root, $relative);
        clearstatcache(true, $path);
        $before = lstat($path);
        if (!$before || ($before['mode'] & 0170000) !== 0100000
            || $before['size'] !== $size || $before['mtime'] !== $modified) {
            throw new \RuntimeException();
        }
        $file = fopen($path, 'rb');
        if ($file === false) {
            throw new \RuntimeException();
        }
        try {
            $actual = fstat($file);
            $stamp = fileVersion($before);
            $position = $index === 0 ? $offset : 0;
            $onDisk = lstat(checkedPath($root, $relative));
            if ($actual === false || $onDisk === false
                || $stamp !== fileVersion($actual) || $stamp !== fileVersion($onDisk)
                || ($index === 0 && $version !== null && !hash_equals($stamp, $version))
                || fseek($file, $position) !== 0) {
                throw new \RuntimeException();
            }
            $output->write(pack('NJN', $index, $position, 0) . hex2bin($stamp));
            while ($position < $size) {
                $length = min(FRAME_BYTES, $size - $position);
                $output->write(pack('NJN', $index, $position, $length));
                $remaining = $length;
                $hash = hash_init('sha256');
                while ($remaining > 0) {
                    $block = fread($file, min(65536, $remaining));
                    if ($block === false || $block === '') {
                        throw new \RuntimeException();
                    }
                    $read = strlen($block);
                    $remaining -= $read;
                    $pending += $read;
                    hash_update($hash, $block);
                    $output->write($block);
                    if ($pending >= 262144) {
                        flush();
                        $pending = 0;
                        if (connection_aborted()) {
                            return;
                        }
                    }
                }
                clearstatcache(true, $path);
                $actual = fstat($file);
                $onDisk = lstat(checkedPath($root, $relative));
                if (!$actual || !$onDisk || $stamp !== fileVersion($actual) || $stamp !== fileVersion($onDisk)) {
                    throw new \RuntimeException();
                }
                $output->write(hash_final($hash, true));
                $position += $length;
            }
        } finally {
            fclose($file);
        }
    }
    $output->write(pack('NJN', 0xffffffff, 0, 0));
    $output->finish();
}

function relativePath($path): bool {
    if (!is_string($path) || $path === '' || strlen($path) > 1024
        || preg_match('/[\x00-\x1f\\\\]/', $path)) {
        return false;
    }
    foreach (explode('/', $path) as $part) {
        if ($part === '' || $part === '.' || $part === '..') {
            return false;
        }
    }
    return true;
}

function streamArguments(array $job): array {
    $files = $job['files'] ?? null;
    $offset = $job['offset'] ?? 0;
    $version = $job['version'] ?? null;
    if (!is_array($files) || $files !== array_values($files) || !$files || count($files) > MAX_FILES
        || !is_int($offset) || $offset < 0
        || ($version !== null && (!is_string($version) || !preg_match('/\A[a-f0-9]{64}\z/', $version)))
        || ($offset > 0 && $version === null)) {
        throw new \InvalidArgumentException();
    }
    foreach ($files as $entry) {
        if (!is_array($entry) || $entry !== array_values($entry) || count($entry) !== 3
            || !relativePath($entry[0]) || connectorFile(basename($entry[0]))
            || !is_int($entry[1]) || $entry[1] < 0 || !is_int($entry[2])) {
            throw new \InvalidArgumentException();
        }
    }
    if ($offset > $files[0][1] || ($offset !== $files[0][1] && $offset % FRAME_BYTES !== 0)) {
        throw new \InvalidArgumentException();
    }
    return [$files, $offset, $version];
}
