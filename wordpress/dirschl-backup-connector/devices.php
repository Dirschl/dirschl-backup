<?php

namespace DirschlBackup;

defined('ABSPATH') || exit;

final class Devices {
    private const PAGE = 'dirschl-backup-devices';
    private const KEY_PREFIX = 'dirschl_db_device_';
    private const NONCE_PREFIX = 'dirschl_db_nonce_';
    private const WINDOW = 120;
    private const ROUTES = [
        '/dirschl-backup/v1/database/probe',
        '/dirschl-backup/v1/database/export',
        '/dirschl-backup/v1/database/stream',
    ];
    private static ?\WP_REST_Request $verifiedRequest = null;
    private static string $verifiedSignature = '';

    public static function register(): void {
        add_options_page('DIRSCHL Backup', 'DIRSCHL Backup', 'manage_options', self::PAGE, [self::class, 'screen']);
    }

    private static function audience(): string {
        $url = wp_parse_url(home_url('/'));
        if (!is_array($url) || empty($url['host'])) {
            return '';
        }
        return strtolower($url['host']) . ':' . ($url['port'] ?? 443) . rtrim($url['path'] ?? '', '/');
    }

    private static function publicKey(string $encoded): string {
        return "-----BEGIN PUBLIC KEY-----\n" . chunk_split($encoded, 64, "\n") . "-----END PUBLIC KEY-----\n";
    }

    private static function identifier(string $value): bool {
        return preg_match('/\A[a-f0-9]{64}\z/', $value) === 1;
    }

    private static function posted(string $field): string {
        $value = $_POST[$field] ?? '';
        return is_string($value) ? wp_unslash($value) : '';
    }

    private static function deny(): \WP_Error {
        return new \WP_Error('dirschl_backup_device_denied', __('The paired Mac could not be verified.', 'dirschl-backup-connector'), ['status' => 401]);
    }

    public static function permission(\WP_REST_Request $request) {
        $route = $request->get_route();
        $key = $request->get_header('x-dirschl-db-key');
        $sent = $request->get_header('x-dirschl-db-time');
        $nonce = $request->get_header('x-dirschl-db-nonce');
        $encoded = $request->get_header('x-dirschl-db-signature');
        $now = time();
        if (!is_ssl() || is_multisite() || !function_exists('openssl_verify') || !in_array($route, self::ROUTES, true)
            || $request->get_method() !== 'POST' || $request->get_body() !== '{}'
            || !self::identifier($key ?? '') || !preg_match('/\A[0-9]{10}\z/', $sent ?? '')
            || abs($now - (int) $sent) > self::WINDOW || !preg_match('/\A[a-f0-9]{48}\z/', $nonce ?? '')
            || !preg_match('/\A[A-Za-z0-9+\/]{80,105}={0,2}\z/', $encoded ?? '')) {
            return self::deny();
        }
        $device = get_option(self::KEY_PREFIX . $key);
        $audience = self::audience();
        if (!is_array($device) || $audience === '' || $device['site'] !== $audience
            || !Connector::backupAccount(get_user_by('id', $device['user']))) {
            return self::deny();
        }
        $signature = base64_decode($encoded, true);
        $message = implode("\n", ['DIRSCHL Backup DB v1', $key, $audience, 'POST', $route,
            $sent, $nonce, hash('sha256', $request->get_body())]);
        if ($signature === false || openssl_verify($message, $signature, self::publicKey($device['key']), OPENSSL_ALGO_SHA256) !== 1) {
            return self::deny();
        }
        // WordPress checks the same request again while calculating its Allow header.
        if (self::$verifiedRequest === $request && self::$verifiedSignature === $encoded) {
            return true;
        }

        global $wpdb;
        // The unique options index consumes the nonce atomically across PHP workers.
        // These short-lived rows are used directly so object caches cannot admit a replay.
        $name = self::NONCE_PREFIX . hash('sha256', $key . $nonce);
        $prefix = $wpdb->esc_like(self::NONCE_PREFIX) . '%';
        $wpdb->query($wpdb->prepare("DELETE FROM $wpdb->options WHERE option_name LIKE %s AND CAST(option_value AS UNSIGNED) < UNIX_TIMESTAMP()",
            $prefix));
        $inserted = $wpdb->query($wpdb->prepare(
            "INSERT IGNORE INTO $wpdb->options (option_name, option_value, autoload)
             SELECT %s, %s, 'no' WHERE ABS(CAST(UNIX_TIMESTAMP() AS SIGNED) - %d) <= %d",
            $name, (string) ((int) $sent + self::WINDOW), (int) $sent, self::WINDOW
        ));
        if ($inserted !== 1) {
            return self::deny();
        }
        self::$verifiedRequest = $request;
        self::$verifiedSignature = $encoded;
        return true;
    }

    public static function change(): void {
        if (!current_user_can('manage_options') || !is_ssl()) {
            wp_die(esc_html__('Managing devices requires an administrator signed in over HTTPS.', 'dirschl-backup-connector'), '', ['response' => 403]);
        }
        check_admin_referer(self::PAGE);
        $result = 'invalid';
        if (self::posted('operation') === 'remove') {
            $id = self::posted('device');
            if (self::identifier($id) && delete_option(self::KEY_PREFIX . $id)) {
                $result = 'removed';
            }
        } elseif (self::posted('operation') === 'add') {
            $result = self::enroll();
        }
        wp_safe_redirect(add_query_arg(['page' => self::PAGE, 'device_result' => $result], admin_url('options-general.php')));
        exit;
    }

    private static function enroll(): string {
        $audience = self::audience();
        if ($audience === '' || is_multisite() || !function_exists('openssl_pkey_get_public')) {
            return 'invalid';
        }
        $user = get_user_by('id', (int) self::posted('account'));
        if (!Connector::backupAccount($user)) {
            return 'invalid_account';
        }
        if (!preg_match('/\ADBK1 ([A-Za-z0-9+\/]{122}==)\z/', trim(self::posted('pairing')), $parts)) {
            return 'invalid_key';
        }
        $encoded = $parts[1];
        $bytes = base64_decode($encoded, true);
        $public = openssl_pkey_get_public(self::publicKey($encoded));
        $details = $public ? openssl_pkey_get_details($public) : false;
        if ($bytes === false || $encoded !== base64_encode($bytes)
            || ($details['type'] ?? null) !== OPENSSL_KEYTYPE_EC
            || ($details['ec']['curve_name'] ?? null) !== 'prime256v1') {
            return 'invalid_key';
        }
        $option = self::KEY_PREFIX . hash('sha256', $bytes);
        $device = ['site' => $audience, 'user' => $user->ID, 'key' => $encoded,
            'label' => sanitize_text_field(substr(self::posted('label'), 0, 100))];
        global $wpdb;
        // Never overwrite an existing pairing, including concurrent submissions.
        $inserted = $wpdb->query($wpdb->prepare(
            "INSERT IGNORE INTO $wpdb->options (option_name, option_value, autoload) VALUES (%s, %s, 'no')",
            $option, maybe_serialize($device)
        ));
        if ($inserted === 1) {
            wp_cache_delete($option, 'options');
            wp_cache_delete('notoptions', 'options');
            return 'added';
        }
        $existing = maybe_unserialize($wpdb->get_var($wpdb->prepare(
            "SELECT option_value FROM $wpdb->options WHERE option_name = %s", $option
        )));
        if (!is_array($existing)) {
            return 'invalid';
        }
        return $existing['site'] === $audience && (int) $existing['user'] === $user->ID && $existing['key'] === $encoded
            ? 'already_paired' : 'different_account';
    }

    public static function screen(): void {
        if (!current_user_can('manage_options')) {
            return;
        }
        global $wpdb;
        $prefix = $wpdb->esc_like(self::KEY_PREFIX) . '%';
        $names = $wpdb->get_col($wpdb->prepare("SELECT option_name FROM $wpdb->options WHERE option_name LIKE %s ORDER BY option_id DESC", $prefix));
        $accounts = get_users(['role' => Connector::ROLE]);
        $result = filter_input(INPUT_GET, 'device_result', FILTER_UNSAFE_RAW);
        $messages = [
            'invalid' => __('Could not save or remove the device.', 'dirschl-backup-connector'),
            'invalid_key' => __('The public key is invalid. Copy it again from the Database section in the Mac app.', 'dirschl-backup-connector'),
            'invalid_account' => __('Choose an account with the DIRSCHL Backup role.', 'dirschl-backup-connector'),
            'different_account' => __('This key is already registered for another account or website.', 'dirschl-backup-connector'),
            'added' => __('The Mac is paired. Check the connection in the Mac app.', 'dirschl-backup-connector'),
            'already_paired' => __('This Mac is already paired. Check the connection in the Mac app.', 'dirschl-backup-connector'),
            'removed' => __('Access for this Mac has been revoked.', 'dirschl-backup-connector'),
        ];
        ?>
        <div class="wrap">
            <h1>DIRSCHL Backup</h1>
            <p><?php esc_html_e('Pair a Mac to export your database over HTTPS without WordPress Application Passwords.', 'dirschl-backup-connector'); ?></p>
            <?php if (is_string($result) && isset($messages[$result])): ?>
                <div class="notice <?php echo in_array($result, ['added', 'already_paired', 'removed'], true) ? 'notice-success' : 'notice-error'; ?>"><p><?php echo esc_html($messages[$result]); ?></p></div>
            <?php endif; ?>
            <?php if (is_multisite()): ?>
                <p><?php esc_html_e('Mac pairing is available for single-site WordPress installations.', 'dirschl-backup-connector'); ?></p>
            <?php elseif (!is_ssl() || !function_exists('openssl_verify')): ?>
                <p><?php esc_html_e('Pairing requires HTTPS and the OpenSSL PHP extension.', 'dirschl-backup-connector'); ?></p>
            <?php elseif (!$accounts): ?>
                <p><?php esc_html_e('In Users, first create an account with the DIRSCHL Backup role.', 'dirschl-backup-connector'); ?></p>
            <?php else: ?>
                <h2><?php esc_html_e('Pair Mac', 'dirschl-backup-connector'); ?></h2>
                <p><?php esc_html_e('Use this form for new devices. Paired Macs are listed below.', 'dirschl-backup-connector'); ?></p>
                <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
                    <input type="hidden" name="action" value="dirschl_backup_device">
                    <input type="hidden" name="operation" value="add">
                    <?php wp_nonce_field(self::PAGE); ?>
                    <p><label><?php esc_html_e('Backup account', 'dirschl-backup-connector'); ?> <select name="account" required>
                        <?php foreach ($accounts as $account): ?>
                            <option value="<?php echo esc_attr((string) $account->ID); ?>"><?php echo esc_html($account->user_login); ?></option>
                        <?php endforeach; ?>
                    </select></label></p>
                    <p><label><?php esc_html_e('Device name', 'dirschl-backup-connector'); ?> <input type="text" name="label" maxlength="100" placeholder="MacBook"></label></p>
                    <p><label><?php esc_html_e('Public key', 'dirschl-backup-connector'); ?> <input type="text" name="pairing" class="regular-text" maxlength="129" autocomplete="off" required></label></p>
                    <?php submit_button(__('Pair Mac', 'dirschl-backup-connector')); ?>
                </form>
            <?php endif; ?>
            <h2><?php esc_html_e('Paired Macs', 'dirschl-backup-connector'); ?></h2>
            <?php if (!$names): ?>
                <p><?php esc_html_e('No Macs are paired yet.', 'dirschl-backup-connector'); ?></p>
            <?php else: ?>
                <ul>
                    <?php foreach ($names as $name):
                        $device = get_option($name);
                        if (!is_array($device)) { continue; }
                        $id = substr($name, strlen(self::KEY_PREFIX));
                        $user = get_user_by('id', $device['user']); ?>
                        <li>
                            <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
                                <span><?php echo esc_html(($device['label'] ?: 'Mac') . ' · ' . substr($id, 0, 12)
                                    . ' · ' . ($user ? $user->user_login : __('Account removed', 'dirschl-backup-connector'))); ?></span>
                                <input type="hidden" name="action" value="dirschl_backup_device">
                                <input type="hidden" name="operation" value="remove">
                                <input type="hidden" name="device" value="<?php echo esc_attr($id); ?>">
                                <?php wp_nonce_field(self::PAGE); ?>
                                <?php submit_button(__('Revoke access', 'dirschl-backup-connector'), 'secondary small', 'submit', false); ?>
                            </form>
                        </li>
                    <?php endforeach; ?>
                </ul>
            <?php endif; ?>
        </div>
        <?php
    }
}

add_action('admin_menu', [Devices::class, 'register']);
add_action('admin_post_dirschl_backup_device', [Devices::class, 'change']);
