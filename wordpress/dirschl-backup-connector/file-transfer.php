<?php

namespace DirschlBackup;

final class FileTransfer {
    private const MEDIA_TYPE = 'application/vnd.dirschl-backup.files';
    public const MAX_FILES = 512;
    public const MAX_BYTES = 67108864;
    private const END = "DIRSCHL FILES END\n";

    private static $response = null;
    private static $root = '';
    private static $files = [];

    public static function register(): void {
        register_rest_route('dirschl-backup/v1', '/files/batch', [
            'methods' => \WP_REST_Server::CREATABLE,
            'permission_callback' => [Connector::class, 'permission'],
            'callback' => [self::class, 'prepare'],
        ]);
    }

    public static function prepare(\WP_REST_Request $request) {
        $root = Inventory::confirmedRoot($request);
        if (is_wp_error($root)) {
            return $root;
        }
        $files = $request->get_param('files');
        if (!is_array($files) || $files !== array_values($files) || !$files || count($files) > self::MAX_FILES) {
            return self::invalidPackage();
        }
        $bytes = 0;
        $paths = [];
        foreach ($files as $item) {
            if (!is_array($item) || $item !== array_values($item) || count($item) !== 3) {
                return self::invalidPackage();
            }
            [$path, $size, $modified] = $item;
            if (!Inventory::validPath($path) || isset($paths[$path])
                || !is_int($size) || $size < 0 || $size > self::MAX_BYTES || !is_int($modified)) {
                return self::invalidPackage();
            }
            $paths[$path] = true;
            $bytes += $size;
            if ($bytes > self::MAX_BYTES) {
                return self::invalidPackage();
            }
        }

        self::$root = $root;
        self::$files = $files;
        self::$response = new \WP_REST_Response(null, 200, ResponseStream::headers($request) + [
            'Content-Type' => self::MEDIA_TYPE,
            'X-DIRSCHL-Backup-Protocol' => 'file-batch/1',
            'Cache-Control' => 'private, no-store, max-age=0',
            'X-Content-Type-Options' => 'nosniff',
            'X-Accel-Buffering' => 'no',
        ]);
        return self::$response;
    }

    private static function invalidPackage(): \WP_Error {
        return new \WP_Error('dirschl_backup_invalid_file_batch', 'Das Dateipaket ist ungültig.', ['status' => 400]);
    }

    private static function checkedStat(string $absolute, int $size, int $modified): array {
        clearstatcache(true);
        if (realpath($absolute) !== $absolute) {
            throw new \RuntimeException();
        }
        $stat = @lstat($absolute);
        if ($stat === false || ($stat['mode'] & 0170000) !== 0100000
            || $stat['size'] !== $size || $stat['mtime'] !== $modified) {
            throw new \RuntimeException();
        }
        return $stat;
    }

    private static function matchesOpenFile($stream, array $stat): bool {
        $current = fstat($stream);
        if ($current === false) {
            return false;
        }
        foreach (['dev', 'ino', 'size', 'mtime', 'ctime'] as $field) {
            if ($current[$field] !== $stat[$field]) {
                return false;
            }
        }
        return true;
    }

    public static function serve($served, $result, $request) {
        if (self::$response === null || $result !== self::$response || $request->get_method() !== 'POST') {
            return $served;
        }
        self::$response = null;
        if ($served) {
            return true;
        }

        $pending = 0;
        try {
            $output = new ResponseStream($result);
            foreach (self::$files as [$path, $size, $modified]) {
                $absolute = self::$root . DIRECTORY_SEPARATOR . $path;
                $stat = self::checkedStat($absolute, $size, $modified);
                $stream = @fopen($absolute, 'rb');
                if ($stream === false) {
                    throw new \RuntimeException();
                }
                try {
                    if (!self::matchesOpenFile($stream, $stat)
                        || !self::matchesOpenFile($stream, self::checkedStat($absolute, $size, $modified))) {
                        throw new \RuntimeException();
                    }
                    $remaining = $size;
                    $hash = hash_init('sha256');
                    while ($remaining > 0) {
                        $block = fread($stream, min(65536, $remaining));
                        if ($block === false || $block === '') {
                            throw new \RuntimeException();
                        }
                        $length = strlen($block);
                        $remaining -= $length;
                        $pending += $length;
                        hash_update($hash, $block);
                        $output->write($block);
                        if ($pending >= 262144) {
                            flush();
                            $pending = 0;
                            if (connection_aborted()) {
                                return true;
                            }
                        }
                    }
                    if (!self::matchesOpenFile($stream, $stat) || !self::matchesOpenFile($stream, self::checkedStat($absolute, $size, $modified))) {
                        throw new \RuntimeException();
                    }
                    $output->write(hash_final($hash, true));
                } finally {
                    fclose($stream);
                }
            }
            $output->write(self::END);
            $output->finish();
        } catch (\Throwable $error) {
            // An incomplete file lacks its digest, and an incomplete batch lacks its final marker.
        }
        return true;
    }
}
