<?php

namespace DirschlBackup;

final class Inventory {
    public const MEDIA_TYPE = 'application/x-ndjson';
    private static $response = null;
    private static $root = '';
    private static $excluded = [];

    public static function register(): void {
        register_rest_route('dirschl-backup/v1', '/files/inventory', [
            'methods' => \WP_REST_Server::CREATABLE,
            'permission_callback' => [Connector::class, 'permission'],
            'callback' => [self::class, 'prepare'],
        ]);
    }

    public static function confirmedRoot(\WP_REST_Request $request) {
        $root = realpath(ABSPATH);
        $documentRoot = !empty($_SERVER['DOCUMENT_ROOT']) ? realpath($_SERVER['DOCUMENT_ROOT']) : false;
        if ($root === false || $documentRoot === false
            || ($root !== $documentRoot && !str_starts_with($root, rtrim($documentRoot, DIRECTORY_SEPARATOR) . DIRECTORY_SEPARATOR))) {
            return self::error('Das WordPress-Verzeichnis liegt außerhalb des Webroots.');
        }

        $nonce = $request->get_param('nonce');
        $proof = $request->get_param('proof');
        $config = $root . '/wp-config.php';
        if (!is_string($nonce) || !preg_match('/\A[0-9a-f]{64}\z/', $nonce)
            || !is_string($proof) || !preg_match('/\A[0-9a-f]{64}\z/', $proof)
            || is_link($config) || !is_file($config) || !is_readable($config)) {
            return self::error('Das FTPS-Verzeichnis konnte nicht bestätigt werden.');
        }
        $size = filesize($config);
        if ($size === false || $size < 1 || $size > 262144) {
            return self::error('Das FTPS-Verzeichnis konnte nicht bestätigt werden.');
        }
        $actual = hash_hmac_file('sha256', $config, hex2bin($nonce));
        if (!is_string($actual) || !hash_equals($actual, $proof)) {
            return self::error('Das FTPS-Verzeichnis stimmt nicht mit diesem WordPress-Verzeichnis überein.');
        }
        return $root;
    }

    public static function validPath($path): bool {
        return is_string($path) && strlen($path) <= 4096 && !preg_match('/[\x00\r\n\\\\]/', $path)
            && !array_intersect(['', '.', '..'], explode('/', $path));
    }

    public static function prepare(\WP_REST_Request $request) {
        $root = self::confirmedRoot($request);
        if (is_wp_error($root)) {
            return $root;
        }
        $excluded = $request->get_param('excludedFolders');
        if (!is_array($excluded) || $excluded !== array_values($excluded) || count($excluded) > 4096) {
            return self::error('Die Ordnerausschlüsse konnten nicht eingelesen werden.');
        }
        foreach ($excluded as $path) {
            if (!self::validPath($path)) {
                return self::error('Ein Ordnerausschluss ist ungültig.');
            }
        }

        self::$root = $root;
        self::$excluded = array_fill_keys($excluded, true);
        self::$response = new \WP_REST_Response(null, 200, ResponseStream::headers($request) + [
            'Content-Type' => self::MEDIA_TYPE,
            'Cache-Control' => 'private, no-store, max-age=0',
            'X-Content-Type-Options' => 'nosniff',
            'X-Accel-Buffering' => 'no',
            'X-DIRSCHL-Backup-Batch-Files' => (string) FileTransfer::MAX_FILES,
            'X-DIRSCHL-Backup-Batch-Bytes' => (string) FileTransfer::MAX_BYTES,
        ]);
        return self::$response;
    }

    private static function error(string $message): \WP_Error {
        return new \WP_Error('dirschl_backup_inventory_unavailable', $message, ['status' => 409]);
    }

    private static function line(array $record): string {
        return json_encode($record, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE) . "\n";
    }

    public static function serve($served, $result, $request) {
        if (self::$response === null || $result !== self::$response || $request->get_method() !== 'POST') {
            return $served;
        }
        self::$response = null;
        if ($served) {
            return true;
        }

        $prefix = self::$root . DIRECTORY_SEPARATOR;
        $hash = hash_init('sha256');
        $count = 0;
        try {
            $output = new ResponseStream($result);
            $output->write(self::line(['protocol' => 1]));
            $entries = new \RecursiveCallbackFilterIterator(
                new \RecursiveDirectoryIterator(self::$root, \FilesystemIterator::SKIP_DOTS),
                static function (\SplFileInfo $entry) use ($prefix): bool {
                    if ($entry->isLink()) {
                        throw new \RuntimeException();
                    }
                    return !$entry->isDir() || !isset(self::$excluded[substr($entry->getPathname(), strlen($prefix))]);
                }
            );
            foreach (new \RecursiveIteratorIterator($entries, \RecursiveIteratorIterator::SELF_FIRST) as $entry) {
                $relative = substr($entry->getPathname(), strlen($prefix));
                if ($entry->isDir()) {
                    $record = ['dir', $relative];
                } elseif ($entry->isFile()) {
                    $record = ['file', $relative, $entry->getSize(), $entry->getMTime()];
                } else {
                    throw new \RuntimeException();
                }
                $line = self::line($record);
                hash_update($hash, $line);
                $output->write($line);
                if (++$count % 256 === 0) {
                    flush();
                    if (connection_aborted()) {
                        return true;
                    }
                }
            }
            $output->write(self::line(['entries' => $count, 'sha256' => hash_final($hash)]));
            $output->finish();
        } catch (\Throwable $error) {
            if (!isset($output)) {
                return true;
            }
            try {
                $output->write(self::line(['error' => 'inventory_incomplete']));
                $output->finish();
            } catch (\Throwable $ignored) {
                // A partial inventory is invalid unless the expected final record was sent.
            }
        }
        return true;
    }
}
