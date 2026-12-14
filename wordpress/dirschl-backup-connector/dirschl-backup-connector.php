<?php
/**
 * Plugin Name: DIRSCHL Backup Connector
 * Description: Transfers authenticated database exports, file lists and file batches over HTTPS to DIRSCHL Backup.
 * Version: 0.1.9
 * Requires at least: 6.4
 * Requires PHP: 8.0
 * Author: DIRSCHL.com GmbH
 * License: GPL-3.0-only
 * Text Domain: dirschl-backup-connector
 * Domain Path: /languages
 */

namespace DirschlBackup;

defined('ABSPATH') || exit;

require_once __DIR__ . '/export.php';
require_once __DIR__ . '/response-stream.php';
require_once __DIR__ . '/inventory.php';
require_once __DIR__ . '/file-transfer.php';
require_once __DIR__ . '/devices.php';

final class Connector {
    private const API = 'dirschl-backup/v1';
    public const ROLE = 'dirschl_backup_reader';
    private const CAPABILITY = 'dirschl_backup_export';
    private const SQL_PACKET_BYTES = 65536;

    private static $authenticatedUser = 0;
    private static $download = null;
    private static $exportResponse = null;
    private static $sqlStreamResponse = null;

    public static function activate(): void {
        add_role(self::ROLE, 'DIRSCHL Backup', ['read' => true, self::CAPABILITY => true]);
    }

    public static function recordApplicationPassword($user): void {
        self::$authenticatedUser = (int) $user->ID;
    }

    public static function registerRoutes(): void {
        foreach (['probe', 'export'] as $action) {
            register_rest_route(self::API, '/database/' . $action, [
                'methods' => \WP_REST_Server::CREATABLE,
                'permission_callback' => [self::class, 'permission'],
                'callback' => [self::class, $action],
            ]);
        }
        register_rest_route(self::API, '/database/stream', [
            'methods' => \WP_REST_Server::CREATABLE,
            'permission_callback' => [self::class, 'permission'],
            'callback' => [self::class, 'prepareSqlStream'],
        ]);
        Inventory::register();
        FileTransfer::register();
    }

    public static function backupAccount($user): bool {
        return $user instanceof \WP_User && in_array(self::ROLE, $user->roles, true) && user_can($user, self::CAPABILITY);
    }

    public static function permission(\WP_REST_Request $request) {
        if (!is_ssl()) {
            return new \WP_Error('dirschl_backup_requires_https', 'Der Backup Connector benötigt HTTPS.', ['status' => 403]);
        }
        if ($request->get_header('x-dirschl-db-key') !== null) {
            return Devices::permission($request);
        }
        $user = wp_get_current_user();
        if (!self::$authenticatedUser || self::$authenticatedUser !== (int) $user->ID) {
            return new \WP_Error('dirschl_backup_application_password', 'Ein WordPress-Anwendungskennwort ist erforderlich.', ['status' => 401]);
        }
        if (!self::backupAccount($user)) {
            return new \WP_Error('dirschl_backup_forbidden', 'Der Benutzer benötigt die Rolle DIRSCHL Backup.', ['status' => 403]);
        }
        return true;
    }

    private static function database(): Export {
        global $wpdb;
        return new Export($wpdb->dbh, $wpdb->base_prefix);
    }

    private static function error(\Throwable $error): \WP_Error {
        $message = $error instanceof \mysqli_sql_exception
            ? 'Der Datenbankzugang oder die Exportrechte erlauben den SQL-Export nicht.'
            : ($error instanceof \RuntimeException ? $error->getMessage() : 'Der WordPress-Export konnte nicht erstellt werden.');
        return new \WP_Error('dirschl_backup_export_failed', $message, ['status' => 500]);
    }

    public static function probe() {
        try {
            return new \WP_REST_Response(self::database()->probe(), 200, ['Cache-Control' => 'private, no-store']);
        } catch (\Throwable $error) {
            return self::error($error);
        }
    }

    public static function export() {
        $stream = tmpfile();
        if ($stream === false) {
            return new \WP_Error('dirschl_backup_temporary_file', 'Der Server konnte den privaten SQL-Zwischenstand nicht öffnen.', ['status' => 500]);
        }
        try {
            self::database()->toStream($stream);
            $size = ftell($stream);
            $hash = hash_init('sha256');
            rewind($stream);
            if (!$size || hash_update_stream($hash, $stream) !== $size || !rewind($stream)) {
                throw new \RuntimeException('Der SQL-Export konnte nicht verifiziert werden.');
            }
            self::$download = $stream;
            self::$exportResponse = new \WP_REST_Response(null, 200, [
                'Content-Type' => 'application/sql',
                'Content-Disposition' => 'attachment; filename="database.sql"',
                'X-DIRSCHL-Backup-Bytes' => (string) $size,
                'X-DIRSCHL-Backup-SHA256' => hash_final($hash),
                'Cache-Control' => 'private, no-cache, no-store, max-age=0, must-revalidate',
                'X-Content-Type-Options' => 'nosniff',
            ]);
            return self::$exportResponse;
        } catch (\Throwable $error) {
            fclose($stream);
            return self::error($error);
        }
    }

    public static function prepareSqlStream(\WP_REST_Request $request) {
        try {
            if (self::database()->probe()['readLock']) {
                return new \WP_Error('dirschl_backup_stream_requires_innodb', 'Dieser Export benötigt eine Lesesperre.', ['status' => 409]);
            }
        } catch (\Throwable $error) {
            return self::error($error);
        }
        self::$sqlStreamResponse = new \WP_REST_Response(null, 200, ResponseStream::headers($request) + [
            'Content-Type' => 'application/vnd.dirschl-backup.sql-stream',
            'X-DIRSCHL-Backup-Protocol' => 'sql-stream/1',
            'Cache-Control' => 'private, no-store, max-age=0',
            'X-Content-Type-Options' => 'nosniff',
            'X-Accel-Buffering' => 'no',
        ]);
        return self::$sqlStreamResponse;
    }

    public static function serveSqlStream($served, $result, $request) {
        if (self::$sqlStreamResponse === null || $result !== self::$sqlStreamResponse || $request->get_method() !== 'POST') {
            return $served;
        }
        self::$sqlStreamResponse = null;
        if ($served) {
            return true;
        }

        $hash = hash_init('sha256');
        $bytes = 0;
        $pending = 0;
        try {
            $output = new ResponseStream($result);
            self::database()->writeExport(static function (string $sql) use ($output, $hash, &$bytes, &$pending): void {
                $length = strlen($sql);
                for ($offset = 0; $offset < $length; $offset += self::SQL_PACKET_BYTES) {
                    $packet = substr($sql, $offset, self::SQL_PACKET_BYTES);
                    $size = strlen($packet);
                    hash_update($hash, $packet);
                    $bytes += $size;
                    $pending += $size;
                    $output->write(pack('N', $size) . $packet);
                    if ($pending >= 262144) {
                        flush();
                        $pending = 0;
                        if (connection_aborted()) {
                            throw new \RuntimeException('Die Verbindung wurde geschlossen.');
                        }
                    }
                }
            }, false);
            $output->write(pack('N', 0) . sprintf('%020d', $bytes) . hash_final($hash, true));
            $output->finish();
        } catch (\Throwable $error) {
            // The client rejects any transfer without a valid final packet.
            if (!connection_aborted()) {
                $diagnostic = $error instanceof \mysqli_sql_exception ? 'Datenbankabfrage fehlgeschlagen.' : $error->getMessage();
                error_log('DIRSCHL Backup SQL-Stream: ' . $diagnostic);
            }
        }
        return true;
    }

    public static function serve($served, $result, $request) {
        if ($result !== self::$exportResponse || !is_resource(self::$download) || $request->get_method() !== 'POST') {
            return $served;
        }
        try {
            if (!$served) {
                // WordPress and PHP can buffer output even when the file is read in blocks.
                while (ob_get_level() > 0) {
                    $buffer = ob_get_status();
                    if (!($buffer['flags'] & PHP_OUTPUT_HANDLER_REMOVABLE) || !ob_end_clean()) {
                        throw new \RuntimeException('Der PHP-Ausgabepuffer konnte für den SQL-Download nicht beendet werden.');
                    }
                }
                while (!feof(self::$download)) {
                    $block = fread(self::$download, 256 * 1024);
                    if ($block === false || ($block === '' && !feof(self::$download))) {
                        throw new \RuntimeException('Der SQL-Zwischenstand konnte nicht vollständig gelesen werden.');
                    }
                    if ($block !== '') {
                        echo $block;
                        flush();
                        if (connection_aborted()) {
                            break;
                        }
                    }
                }
            }
        } finally {
            fclose(self::$download);
            self::$download = null;
            self::$exportResponse = null;
        }
        return true;
    }
}

register_activation_hook(__FILE__, [Connector::class, 'activate']);
add_action('init', static function (): void {
    load_plugin_textdomain('dirschl-backup-connector', false, dirname(plugin_basename(__FILE__)) . '/languages');
});
add_action('application_password_did_authenticate', [Connector::class, 'recordApplicationPassword']);
add_action('rest_api_init', [Connector::class, 'registerRoutes']);
add_filter('rest_pre_serve_request', [Connector::class, 'serve'], 10, 3);
add_filter('rest_pre_serve_request', [Connector::class, 'serveSqlStream'], 10, 3);
add_filter('rest_pre_serve_request', [Inventory::class, 'serve'], 10, 3);
add_filter('rest_pre_serve_request', [FileTransfer::class, 'serve'], 10, 3);
