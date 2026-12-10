<?php
/** Read-only MariaDB export for DIRSCHL Backup. JSON parameters arrive on stdin. */
mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);

function findTool(string $name): string {
    foreach (['/usr/bin', '/usr/local/bin', '/opt/homebrew/bin'] as $directory) {
        $tool = "$directory/$name";
        if (is_executable($tool)) return $tool;
    }
    throw new RuntimeException("$name wurde nicht gefunden.");
}

function wordpressSettings(string $root): array {
    $settings = [];
    foreach (['DB_HOST'=>'host','DB_NAME'=>'name','DB_USER'=>'user','DB_PASSWORD'=>'password'] as $constant => $key) {
        $process = proc_open([findTool('wp'), '--path='.$root, 'config', 'get', $constant, '--type=constant', '--format=json'], [0=>['file','/dev/null','r'],1=>['pipe','w'],2=>['file','/dev/null','w']], $pipes);
        if (!is_resource($process)) throw new RuntimeException('WordPress-Konfiguration konnte nicht gelesen werden.');
        $output = stream_get_contents($pipes[1]);
        fclose($pipes[1]);
        if (proc_close($process) !== 0 || !is_string($output)) throw new RuntimeException('WordPress-Konfiguration konnte nicht gelesen werden.');
        // Some managed hosts send PHP startup notices to stdout before WP-CLI's JSON.
        $lines = preg_split('/\R/', trim($output));
        $value = json_decode(end($lines), true);
        if (!is_string($value)) throw new RuntimeException('WordPress-Datenbankwert konnte nicht gelesen werden.');
        $settings[$key] = $value;
    }
    return $settings;
}

function matomoSettings(string $root): array {
    $file = $root.'/config/config.ini.php';
    $config = is_readable($file) ? parse_ini_file($file, true, INI_SCANNER_RAW) : null;
    $database = is_array($config) ? ($config['database'] ?? []) : [];
    return ['host'=>$database['host'] ?? '', 'port'=>$database['port'] ?? 3306, 'user'=>$database['username'] ?? '', 'name'=>$database['dbname'] ?? '', 'password'=>$database['password'] ?? ''];
}

function secureTransferSettings(string $root): array {
    $file = $root.'/config/config.php';
    $config = is_readable($file) ? require $file : null;
    if (!is_array($config)) throw new RuntimeException('Secure-Transfer-Konfiguration konnte nicht gelesen werden.');
    return ['host'=>$config['DB_HOST'] ?? '', 'port'=>$config['DB_PORT'] ?? 3306, 'user'=>$config['DB_USER'] ?? '', 'name'=>$config['DB_NAME'] ?? '', 'password'=>$config['DB_PASS'] ?? ''];
}

function optionString(string $text): string {
    return '"'.strtr($text, ["\\"=>"\\\\",'"'=>'\\"',"\n"=>'\\n',"\r"=>'\\r',"\t"=>'\\t']).'"';
}

$connection = null;
$locked = false;
$credentials = null;
try {
    umask(0077);
    $input = json_decode(stream_get_contents(STDIN), true, 512, JSON_THROW_ON_ERROR);
    $settings = match($input['mode']) {
        'wordpress' => wordpressSettings($input['root']),
        'matomo' => matomoSettings($input['root']),
        'secureTransfer' => secureTransferSettings($input['root']),
        default => $input['settings'],
    };
    $host = (string)($settings['host'] ?? '');
    $port = (int)($settings['port'] ?? 3306);
    $socket = null;
    if (preg_match('~^([^:]+):(/.+)$~', $host, $parts)) {
        [, $host, $socket] = $parts;
    } elseif (preg_match('~^([^:]+):(\d+)$~', $host, $parts)) {
        $host = $parts[1];
        $port = (int)$parts[2];
    }
    if ($host === '' || $port < 1 || $port > 65535 || empty($settings['name']) || empty($settings['user']) || str_starts_with($settings['name'], '-')) {
        throw new RuntimeException('Die Datenbankverbindung ist unvollständig.');
    }
    $tls = !empty($input['tls']);
    $ca = '/etc/ssl/cert.pem';
    $connection = mysqli_init();
    $connection->options(MYSQLI_OPT_CONNECT_TIMEOUT, 10);
    if ($tls) {
        $connection->options(MYSQLI_OPT_SSL_VERIFY_SERVER_CERT, true);
        $connection->ssl_set(null, null, $ca, null, null);
    }
    $connection->real_connect($host, $settings['user'], $settings['password'] ?? '', $settings['name'], $port, $socket, $tls ? MYSQLI_CLIENT_SSL : 0);
    if ($tls && !$connection->query("SHOW SESSION STATUS LIKE 'Ssl_cipher'")->fetch_row()[1]) {
        throw new RuntimeException('Die Datenbankverbindung ist nicht verschlüsselt.');
    }
    $tables = $connection->query("SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'")->fetch_all(MYSQLI_ASSOC);
    if (!$tables) throw new RuntimeException('Die gewählte Datenbank enthält keine zugänglichen Tabellen.');
    $mixed = (bool)array_filter($tables, static fn($table) => $table['ENGINE'] !== 'InnoDB');
    if (!empty($input['probe'])) {
        echo json_encode(['tables'=>count($tables), 'readLock'=>$mixed], JSON_THROW_ON_ERROR);
        exit;
    }
    $command = findTool('mariadb-dump');
    $credentials = tempnam(sys_get_temp_dir(), 'dirschl-db-');
    if (!$credentials) throw new RuntimeException('Temporäre Datenbankdatei konnte nicht erstellt werden.');
    $ini = "[client]\n";
    foreach (['host'=>$host,'port'=>(string)$port,'user'=>$settings['user'],'password'=>$settings['password'] ?? ''] as $key=>$value) $ini .= "$key=".optionString($value)."\n";
    if ($socket !== null) $ini .= 'socket='.optionString($socket)."\n";
    if (!chmod($credentials, 0600) || file_put_contents($credentials, $ini) !== strlen($ini)) throw new RuntimeException('Temporäre Datenbankdatei konnte nicht geschrieben werden.');
    if ($mixed) {
        $identifiers = array_map(static fn($table) => '`'.str_replace('`', '``', $table['TABLE_NAME']).'` READ', $tables);
        $connection->query('SET SESSION lock_wait_timeout = 15');
        $connection->query('LOCK TABLES '.implode(', ', $identifiers));
        $locked = true;
    }
    $args = [$command, '--defaults-file='.$credentials, '--quick', '--no-tablespaces', '--default-character-set=utf8mb4', '--skip-lock-tables'];
    if (!$mixed) $args[] = '--single-transaction';
    if ($tls) array_push($args, '--ssl', '--ssl-verify-server-cert', '--ssl-ca='.$ca);
    $args[] = $settings['name'];
    $process = proc_open($args, [0=>['file','/dev/null','r'],1=>STDOUT,2=>STDERR], $pipes);
    if (!is_resource($process) || proc_close($process) !== 0) throw new RuntimeException('Der Datenbankexport wurde abgebrochen.');
} catch (Throwable $error) {
    // Driver errors can contain account names and connection information.
    if ($error instanceof mysqli_sql_exception) {
        $code = (int)$error->getCode();
        $message = !empty($tls) && in_array($code, [2002, 2003, 2005], true)
            ? 'Der Datenbankserver ist auf dem eingestellten Port nicht erreichbar ('.$code.').'
            : 'Datenbankfehler ('.$code.'). Zugang und Exportrechte prüfen.';
    } else {
        $message = $error->getMessage();
    }
    fwrite(STDERR, $message."\n");
    $status = 1;
} finally {
    if ($credentials && is_file($credentials)) unlink($credentials);
    if ($locked) $connection->query('UNLOCK TABLES');
}
exit($status ?? 0);
