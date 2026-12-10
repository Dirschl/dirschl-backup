<?php

namespace DirschlBackupDirect;

const INSTALLATION = '__INSTALLATION__';
const KEY_HASH = '__KEY_HASH__';
const ALLOW_UPLOADS = '__ALLOW_UPLOADS__' === 'yes';
const SERVER_TRASH_BASE = '__SERVER_TRASH_B64__';
const PROTOCOL = 'dirschl-backup-direct/1';
const CONNECTOR_VERSION = '__CONNECTOR_VERSION__';
const UPLOAD_TYPE = 'application/vnd.dirschl-backup.direct-upload';
const UPLOAD_BATCH_TYPE = 'application/vnd.dirschl-backup.direct-upload-batch';
const EDIT_TYPE = 'application/vnd.dirschl-backup.direct-edit';
const FRAME_BYTES = 4194304;
const MAX_FILES = 1024;
const MAX_REQUEST = 2097152;
const UPLOAD_BATCH_FILES = 64;
const UPLOAD_BATCH_FILE_BYTES = 262144;
const UPLOAD_BATCH_BYTES = 4194304;

function fail(int $status): void {
    http_response_code($status);
    header('Content-Type: application/json');
    echo '{}';
    exit;
}

// __DIRSCHL_DIRECT_STREAM__

function jsonLine(array $record): string {
    return json_encode($record, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE) . "\n";
}

function inventory(string $root, array $excluded): void {
    $excluded = array_fill_keys($excluded, true);
    $prefix = strlen($root) + 1;
    $files = new \RecursiveCallbackFilterIterator(
        new \RecursiveDirectoryIterator($root, \FilesystemIterator::SKIP_DOTS),
        static function (\SplFileInfo $file) use ($excluded, $prefix): bool {
            return !$file->isLink() && !connectorFile($file->getFilename())
                && (!$file->isDir() || !isset($excluded[substr($file->getPathname(), $prefix)]));
        }
    );
    $output = new Output('application/x-ndjson');
    $output->write(jsonLine(['protocol' => 1]));
    $hash = hash_init('sha256');
    $count = 0;
    foreach (new \RecursiveIteratorIterator($files, \RecursiveIteratorIterator::SELF_FIRST) as $file) {
        $path = substr($file->getPathname(), $prefix);
        if (!relativePath($path)) {
            throw new \RuntimeException();
        }
        if ($file->isDir()) {
            $record = ['dir', $path];
        } elseif ($file->isFile()) {
            $record = ['file', $path, $file->getSize(), $file->getMTime()];
        } else {
            continue;
        }
        $line = jsonLine($record);
        hash_update($hash, $line);
        $output->write($line);
        $count++;
        if ($count % 128 === 0) {
            flush();
            if (connection_aborted()) {
                return;
            }
        }
    }
    $output->write(jsonLine(['entries' => $count, 'sha256' => hash_final($hash)]));
    $output->finish();
}

function uploadPath(string $root, $relative): string {
    if (!relativePath($relative)) {
        fail(400);
    }
    foreach (explode('/', $relative) as $component) {
        if (connectorFile($component)) {
            fail(400);
        }
    }
    $parent = dirname($relative);
    return ($parent === '.' ? $root : checkedPath($root, $parent)) . '/' . basename($relative);
}

function uploadBytes($input, int $length): string {
    $data = '';
    while (strlen($data) < $length) {
        $block = fread($input, $length - strlen($data));
        if ($block === false || $block === '') {
            throw new \RuntimeException();
        }
        $data .= $block;
    }
    return $data;
}

// __DIRSCHL_SERVER_EDIT__

function uploadJob($input, int $length): array {
    if ($length === 0 || $length > 8192) {
        fail(400);
    }
    $job = json_decode(uploadBytes($input, $length), true, 8);
    if (!is_array($job) || !is_int($job['size'] ?? null) || $job['size'] < 0
        || !is_int($job['modified'] ?? null)) {
        fail(400);
    }
    return $job;
}

function uploadFile(string $root, $input, bool $editing): array {
    $job = uploadJob($input, unpack('Nlength', uploadBytes($input, 4))['length']);
    return saveUpload($root, $input, $job, $editing);
}

function saveUpload(string $root, $input, array $job, bool $editing): array {
    $target = uploadPath($root, $job['path'] ?? null);
    $expected = $job['expected'] ?? null;
    if ($editing && (!is_string($expected) || !preg_match('/\A[a-f0-9]{64}\z/', $expected))) {
        fail(400);
    }
    if (!$editing && @lstat($target) !== false) {
        return ['status' => 'exists'];
    }
    $temporary = dirname($target) . '/.dirschl-transfer-' . bin2hex(random_bytes(16)) . '.part';
    $previousMask = umask(0077);
    try {
        $file = fopen($temporary, 'xb');
    } finally {
        umask($previousMask);
    }
    if ($file === false) {
        throw new \RuntimeException();
    }
    register_shutdown_function(static function () use (&$temporary): void {
        if ($temporary !== null) {
            @unlink($temporary);
        }
    });
    try {
        $hash = hash_init('sha256');
        $remaining = $job['size'];
        while ($remaining > 0) {
            $data = uploadBytes($input, min(65536, $remaining));
            if (fwrite($file, $data) !== strlen($data)) {
                throw new \RuntimeException();
            }
            hash_update($hash, $data);
            $remaining -= strlen($data);
        }
        $digest = hash_final($hash, true);
        if (!hash_equals($digest, uploadBytes($input, 32)) || fread($input, 1) !== '' || !fflush($file)
            || !touch($temporary, $job['modified']) || uploadPath($root, $job['path']) !== $target) {
            throw new \RuntimeException();
        }
        if ($editing) {
            return publishServerEdit($target, $temporary, $expected, bin2hex($digest));
        }
        if (!chmod($temporary, 0666 & ~$previousMask)) {
            throw new \RuntimeException();
        }
        // A hard link publishes the complete file without replacing an existing name.
        if (!@link($temporary, $target)) {
            clearstatcache(true, $target);
            if (@lstat($target) !== false) {
                return ['status' => 'exists'];
            }
            throw new \RuntimeException();
        }
        return ['status' => 'created', 'sha256' => bin2hex($digest)];
    } finally {
        fclose($file);
        if (!is_file($temporary) || @unlink($temporary)) {
            $temporary = null;
        }
    }
}

function uploadBatch(string $root, $input): array {
    $results = [];
    $total = 0;
    while (($length = unpack('Nlength', uploadBytes($input, 4))['length']) !== 0) {
        $job = uploadJob($input, $length);
        $wire = $job['wire'] ?? null;
        $gzip = $job['gzip'] ?? null;
        $size = $job['size'];
        $total += $size;
        if (count($results) >= UPLOAD_BATCH_FILES || $size > UPLOAD_BATCH_FILE_BYTES || $total > UPLOAD_BATCH_BYTES
            || !is_int($wire) || $wire < 0 || $wire > $size || !is_bool($gzip)
            || ($gzip ? ($wire === 0 || $wire === $size) : $wire !== $size)) {
            fail(400);
        }
        $bytes = uploadBytes($input, $wire);
        if ($gzip) {
            $bytes = @gzdecode($bytes, max(1, $size));
        }
        $digest = uploadBytes($input, 32);
        if ($bytes === false || strlen($bytes) !== $size || !hash_equals(hash('sha256', $bytes, true), $digest)) {
            fail(409);
        }
        // The per-file receiver publishes only a verified file and never overwrites an existing entry.
        $file = fopen('php://temp/maxmemory:524288', 'w+b');
        if ($file === false) {
            throw new \RuntimeException();
        }
        try {
            if (fwrite($file, $bytes . $digest) !== $size + 32 || !rewind($file)) {
                throw new \RuntimeException();
            }
            try {
                $results[] = saveUpload($root, $file, $job, false);
            } catch (\RuntimeException $error) {
                $results[] = ['status' => 'failed'];
            }
        } finally {
            fclose($file);
        }
    }
    if (!$results || fread($input, 1) !== '') {
        fail(400);
    }
    return ['files' => $results];
}

function uploadStatus(string $root, array $files): array {
    $statuses = [];
    $total = 0;
    if (!$files || $files !== array_values($files) || count($files) > UPLOAD_BATCH_FILES) {
        fail(400);
    }
    foreach ($files as $file) {
        if (!is_array($file) || !is_int($file['size'] ?? null) || $file['size'] < 0
            || $file['size'] > UPLOAD_BATCH_FILE_BYTES || !is_string($file['sha256'] ?? null)
            || !preg_match('/\A[a-f0-9]{64}\z/', $file['sha256'])) {
            fail(400);
        }
        $total += $file['size'];
        if ($total > UPLOAD_BATCH_BYTES) {
            fail(400);
        }
        $path = uploadPath($root, $file['path'] ?? null);
        clearstatcache(true, $path);
        $before = @lstat($path);
        if ($before === false) {
            $statuses[] = 'missing';
            continue;
        }
        $matches = false;
        if (($before['mode'] & 0170000) === 0100000 && $before['size'] === $file['size']) {
            $handle = @fopen(checkedPath($root, $file['path']), 'rb');
            if ($handle !== false) {
                try {
                    $actual = fstat($handle);
                    if ($actual && fileVersion($before) === fileVersion($actual)) {
                        $bytes = uploadBytes($handle, $file['size']);
                        clearstatcache(true, $path);
                        $after = @lstat($path);
                        $matches = $after && fileVersion($actual) === fileVersion($after)
                            && hash_equals($file['sha256'], hash('sha256', $bytes));
                    }
                } finally {
                    fclose($handle);
                }
            }
        }
        $statuses[] = $matches ? 'matched' : 'exists';
    }
    return ['files' => $statuses];
}

header('Cache-Control: private, no-store, max-age=0');
header('X-Content-Type-Options: nosniff');
$authorization = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '';
if (!in_array(strtolower($_SERVER['HTTPS'] ?? ''), ['1', 'on'], true)
    || ($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST'
    || !preg_match('/\ABearer ([a-f0-9]{64})\z/', $authorization, $parts)
    || !hash_equals(KEY_HASH, hash('sha256', $parts[1]))) {
    fail(401);
}

ini_set('display_errors', '0');
ini_set('zlib.output_compression', '0');
while (ob_get_level() > 0 && ob_end_clean()) {
    // Serve compressed bytes directly through the web server.
}
header('X-DIRSCHL-Backup-Protocol: ' . PROTOCOL);
header('X-DIRSCHL-Backup-Connector-Version: ' . CONNECTOR_VERSION);
$root = realpath(__DIR__);
if ($root === false || $root === '/' || PHP_INT_SIZE < 8 || !is_readable($root)) {
    fail(503);
}

try {
    $input = fopen('php://input', 'rb');
    $contentType = $_SERVER['CONTENT_TYPE'] ?? '';
    if ($contentType === UPLOAD_TYPE || $contentType === UPLOAD_BATCH_TYPE || $contentType === EDIT_TYPE) {
        if (!ALLOW_UPLOADS) {
            fail(403);
        }
        $result = $contentType === UPLOAD_BATCH_TYPE ? uploadBatch($root, $input) : uploadFile($root, $input, $contentType === EDIT_TYPE);
        header('Content-Type: application/json');
        echo jsonLine($result);
        return;
    }
    $body = $input ? stream_get_contents($input, MAX_REQUEST + 1) : false;
    $job = $body !== false && strlen($body) <= MAX_REQUEST ? json_decode($body, true, 16) : null;
    if (!is_array($job)) {
        fail(400);
    }
    switch ($job['action'] ?? '') {
        case 'probe':
            // Opening the directory also verifies search permission.
            new \DirectoryIterator($root);
            header('Content-Type: application/json');
            echo jsonLine(['installation' => INSTALLATION, 'version' => 1]);
            break;
        case 'capabilities':
            header('Content-Type: application/json');
            echo jsonLine(['connectorVersion' => CONNECTOR_VERSION,
                'uploads' => ALLOW_UPLOADS, 'edits' => ALLOW_UPLOADS, 'renames' => ALLOW_UPLOADS, 'relocates' => ALLOW_UPLOADS,
                'permissions' => ALLOW_UPLOADS, 'coreRemoval' => ALLOW_UPLOADS,
                           'deletes' => ALLOW_UPLOADS, 'uploadBatches' => ALLOW_UPLOADS && function_exists('gzdecode'),
                           'trashConfiguration' => ALLOW_UPLOADS ? hash('sha256', base64_decode(SERVER_TRASH_BASE)) : null,
                           'trashBrowser' => ALLOW_UPLOADS,
                           'trashConfigurationFiles' => ALLOW_UPLOADS,
                           'automaticTrash' => ALLOW_UPLOADS && SERVER_TRASH_BASE === '']);
            break;
        case 'trashAutoSetup':
            if (!ALLOW_UPLOADS || SERVER_TRASH_BASE !== '') {
                fail(403);
            }
            header('Content-Type: application/json');
            try {
                echo jsonLine(configureAutomaticTrash($root, $job));
            } catch (\RuntimeException $error) {
                echo jsonLine(['error' => $error->getMessage()]);
            }
            break;
        case 'serverTrash':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            header('Content-Type: application/json');
            echo jsonLine(serverTrashReply($root, base64_decode(SERVER_TRASH_BASE), INSTALLATION, $job, SERVER_TRASH_BASE === ''));
            break;
        case 'uploadStatus':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            if (!is_array($job['files'] ?? null)) {
                fail(400);
            }
            header('Content-Type: application/json');
            echo jsonLine(uploadStatus($root, $job['files']));
            break;
        case 'rename':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $source = uploadPath($root, $job['from'] ?? null);
            $target = uploadPath($root, $job['to'] ?? null);
            header('Content-Type: application/json');
            echo jsonLine(renameServerEntry($source, $target));
            break;
        case 'permissions':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $permissions = $job['permissions'] ?? null;
            if ($permissions !== null && (!is_int($permissions) || $permissions < 0 || $permissions > 0777)) {
                fail(400);
            }
            $path = uploadPath($root, $job['path'] ?? null);
            header('Content-Type: application/json');
            echo jsonLine(serverEntryPermissions($path, $permissions));
            break;
        case 'relocate':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $paths = $job['paths'] ?? null;
            if (!is_array($paths) || !$paths || $paths !== array_values($paths)) {
                fail(400);
            }
            $destination = $job['destination'] ?? null;
            $target = $destination === '' ? $root : uploadPath($root, $destination);
            $sources = array_map(static fn ($path) => uploadPath($root, $path), $paths);
            header('Content-Type: application/json');
            echo jsonLine(relocateServerEntries($sources, $target));
            break;
        case 'removeComparedCoreFile':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $expected = $job['sha256'] ?? null;
            if (!is_string($expected)) {
                fail(400);
            }
            $target = uploadPath($root, $job['path'] ?? null);
            header('Content-Type: application/json');
            echo jsonLine(removeComparedCoreFile($root, $target, $expected));
            break;
        case 'delete':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $paths = $job['paths'] ?? null;
            if (!is_array($paths) || !$paths || $paths !== array_values($paths)) {
                fail(400);
            }
            $parent = null;
            $names = [];
            foreach ($paths as $path) {
                $target = uploadPath($root, $path);
                $parent ??= dirname($target);
                if ($parent !== dirname($target)) {
                    fail(400);
                }
                $names[] = basename($target);
            }
            if (count($names) !== count(array_unique($names, SORT_STRING))) {
                fail(400);
            }
            header('Content-Type: application/json');
            echo jsonLine(deleteServerEntries($parent, $names));
            break;
        case 'uploadDirectory':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            $target = uploadPath($root, $job['path'] ?? null);
            $created = @mkdir($target, 0755);
            if (!$created && (realpath($target) !== $target || !is_dir($target))) {
                fail(409);
            }
            header('Content-Type: application/json');
            echo jsonLine(['status' => $created ? 'created' : 'exists']);
            break;
        case 'folders':
            $parent = $job['path'] ?? '';
            if ($parent !== '' && !relativePath($parent)) {
                fail(400);
            }
            $names = [];
            foreach (new \DirectoryIterator($parent === '' ? $root : checkedPath($root, $parent)) as $entry) {
                if (!$entry->isDot() && !$entry->isLink() && $entry->isDir()) {
                    $names[] = $entry->getFilename();
                }
            }
            header('Content-Type: application/json');
            echo jsonLine($names);
            break;
        case 'folderHints':
            $paths = $job['paths'] ?? null;
            if (!is_array($paths) || $paths !== array_values($paths) || count($paths) > 128) {
                fail(400);
            }
            $folders = [];
            foreach ($paths as $path) {
                if (!relativePath($path) || array_filter(explode('/', $path), static fn ($part) => connectorFile($part))) {
                    fail(400);
                }
                try {
                    foreach (new \FilesystemIterator(checkedPath($root, $path), \FilesystemIterator::SKIP_DOTS) as $entry) {
                        if (!$entry->isLink() && $entry->isDir() && !connectorFile($entry->getFilename())
                            && relativePath($path . '/' . $entry->getFilename())) {
                            $folders[] = $path;
                            break;
                        }
                    }
                } catch (\RuntimeException $error) {
                    // This folder is unavailable. The remaining folders can still be checked.
                }
            }
            header('Content-Type: application/json');
            echo jsonLine(['folders' => $folders]);
            break;
        case 'listing':
            $parent = $job['path'] ?? '';
            if ($parent !== '' && !relativePath($parent)) {
                fail(400);
            }
            $items = [];
            foreach (new \DirectoryIterator($parent === '' ? $root : checkedPath($root, $parent)) as $entry) {
                $name = $entry->getFilename();
                if ($entry->isDot() || $entry->isLink() || connectorFile($name)) {
                    continue;
                }
                if ($entry->isDir()) {
                    $items[] = ['name' => $name, 'kind' => 'dir'];
                } elseif ($entry->isFile()) {
                    $items[] = ['name' => $name, 'kind' => 'file', 'size' => $entry->getSize(), 'modified' => $entry->getMTime()];
                }
            }
            header('Content-Type: application/json');
            echo jsonLine($items);
            break;
        case 'inventory':
            $excluded = $job['excluded'] ?? [];
            if (!is_array($excluded) || $excluded !== array_values($excluded) || count($excluded) > 10000) {
                fail(400);
            }
            foreach ($excluded as $path) {
                if (!relativePath($path)) {
                    fail(400);
                }
            }
            inventory($root, $excluded);
            break;
        case 'trashFiles':
            if (!ALLOW_UPLOADS) {
                fail(403);
            }
            trashStream($root, base64_decode(SERVER_TRASH_BASE), INSTALLATION, $job, SERVER_TRASH_BASE === '');
            break;
        case 'files':
            try {
                [$files, $offset, $version] = streamArguments($job);
            } catch (\InvalidArgumentException $error) {
                fail(400);
            }
            streamFiles($root, $files, $offset, $version);
            break;
        default:
            fail(400);
    }
} catch (\Throwable $error) {
    if (!headers_sent()) {
        header_remove('Content-Encoding');
        fail(409);
    }
    // A stream that could not be completed has no final frame.
}
