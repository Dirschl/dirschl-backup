<?php
declare(strict_types=1);

namespace DirschlMigration;

const MANIFEST = '__DIRSCHL_MIGRATION_MANIFEST__';
const CHUNK = 1048576;
const MAX_STATEMENT = 8388608;

final class MigrationError extends \RuntimeException {}

function respond(array $value, int $status = 200): never {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($value, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
    exit;
}

function removeTree(string $directory): void {
    foreach (new \FilesystemIterator($directory) as $entry) {
        $path = $entry->getPathname();
        if ($entry->isDir() && !$entry->isLink()) {
            removeTree($path);
        } else {
            unlink($path);
        }
    }
    rmdir($directory);
}

function checkDocumentRoot(string $root): void {
    foreach (new \FilesystemIterator($root) as $entry) {
        if ($entry->getPathname() === __FILE__) {
            continue;
        }
        // The provider may maintain a directory for automatic certificate renewal.
        if ($entry->getFilename() === '.well-known' && $entry->isDir() && !$entry->isLink()) {
            continue;
        }
        throw new MigrationError('Das Zielverzeichnis ist belegt. Für die Wiederherstellung ein leeres Webverzeichnis verwenden.');
    }
}

function database(array $settings): \mysqli {
    $name = $settings['name'] ?? '';
    $user = $settings['user'] ?? '';
    $password = $settings['password'] ?? '';
    if (!is_string($name) || !preg_match('/\A[A-Za-z0-9_]{1,64}\z/', $name) ||
        !is_string($user) || !preg_match('/\A[A-Za-z0-9_$.-]{1,128}\z/', $user) ||
        !is_string($password) || $password === '' || strlen($password) > 1024) {
        throw new MigrationError('Name, Benutzer und Passwort der lokalen Zieldatenbank angeben.');
    }
    if (!extension_loaded('mysqli')) {
        throw new MigrationError('Auf dem Zielserver fehlt die PHP-Erweiterung mysqli.');
    }
    \mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);
    $db = mysqli_init();
    $db->options(MYSQLI_OPT_CONNECT_TIMEOUT, 8);
    $db->options(MYSQLI_OPT_LOCAL_INFILE, false);
    $db->real_connect('localhost', $user, $password, $name);
    $db->set_charset('utf8mb4');
    $grants = $db->query('SHOW GRANTS')->fetch_all(MYSQLI_NUM);
    $scoped = false;
    foreach ($grants as [$grant]) {
        if (str_starts_with($grant, 'GRANT USAGE ON *.* TO ') && !str_contains($grant, 'WITH GRANT OPTION')) {
            continue;
        }
        if (!preg_match('/\AGRANT [A-Z ,]+ ON \x60([A-Za-z0-9_\\\\]+)\x60\.\* TO /', $grant, $match) ||
            preg_match('/(?<!\\\\)_/', $match[1]) ||
            str_replace('\\_', '_', $match[1]) !== $name || str_contains($grant, 'WITH GRANT OPTION')) {
            throw new MigrationError('Für den Import einen Datenbankbenutzer mit Rechten ausschließlich auf die Zieldatenbank verwenden.');
        }
        $scoped = true;
    }
    if (!$scoped) {
        throw new MigrationError('Der Benutzer besitzt keine Rechte auf die Zieldatenbank.');
    }
    if ($db->query('SHOW FULL TABLES')->num_rows !== 0 ||
        $db->query('SHOW TRIGGERS')->num_rows !== 0 ||
        $db->query('SHOW EVENTS')->num_rows !== 0 ||
        $db->query("SELECT ROUTINE_NAME FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = DATABASE()")->num_rows !== 0) {
        throw new MigrationError('Die Zieldatenbank ist belegt. Für den Import eine leere Datenbank verwenden.');
    }
    return $db;
}

function extractPackage(array $manifest, string $archive, string $destination): int {
    if (!class_exists(\ZipArchive::class)) {
        throw new MigrationError('Auf dem Zielserver fehlt die PHP-Erweiterung ZipArchive.');
    }
    if (!mkdir($destination, 0700)) {
        throw new MigrationError('Das Paket kann im privaten Arbeitsbereich nicht vorbereitet werden.');
    }
    $zip = new \ZipArchive();
    if ($zip->open($archive, \ZipArchive::RDONLY | \ZipArchive::CHECKCONS) !== true) {
        throw new MigrationError('Das ZIP-Paket lässt sich nicht öffnen.');
    }
    $files = 0;
    $hasDatabase = false;
    $seen = [];
    try {
        for ($i = 0; $i < $zip->numFiles; $i++) {
            $entry = $zip->statIndex($i);
            $name = $entry['name'];
            $directory = str_ends_with($name, '/');
            $path = $directory ? substr($name, 0, -1) : $name;
            $safe = !preg_match('/[\x00-\x1f\\\\]/', $path)
                && !array_intersect(explode('/', $path), ['', '.', '..'])
                && !isset($seen[$path]);
            if (!$safe || ($path !== 'database.bin' && !($path === 'site' && $directory) && !str_starts_with($path, 'site/')) ||
                str_starts_with($path, 'site/.well-known/') ||
                in_array($path, ['site/.well-known', 'site/dirschl-migration.php'], true)) {
                throw new MigrationError('Das Paket enthält einen reservierten oder ungültigen Dateipfad.');
            }
            $seen[$path] = true;
            $zip->getExternalAttributesIndex($i, $system, $attributes);
            if ($system === \ZipArchive::OPSYS_UNIX) {
                $mode = ($attributes >> 16) & 0170000;
                if ($mode !== 0 && $mode !== ($directory ? 0040000 : 0100000)) {
                    throw new MigrationError('Das Paket enthält einen nicht unterstützten Dateityp.');
                }
            }
            $outputPath = $destination . '/' . $path;
            $parent = $directory ? $outputPath : dirname($outputPath);
            if (!is_dir($parent) && !mkdir($parent, 0755, true)) {
                throw new MigrationError('Ein Verzeichnis kann nicht vorbereitet werden. Dateinamen und Rechte prüfen.');
            }
            if ($directory) {
                continue;
            }
            $input = $zip->getStream($name);
            $output = fopen($outputPath, 'xb');
            if (!$input || !$output) {
                throw new MigrationError('Eine Datei kann nicht exklusiv entpackt werden. Speicherplatz und Dateinamen prüfen.');
            }
            try {
                if (stream_copy_to_stream($input, $output) !== $entry['size']) {
                    throw new MigrationError('Eine Datei konnte nicht vollständig entpackt werden. Speicherplatz prüfen.');
                }
            } finally {
                fclose($input);
                fclose($output);
            }
            if ($path === 'database.bin') {
                $hasDatabase = true;
                chmod($outputPath, 0600);
            } else {
                ++$files;
                touch($outputPath, $entry['mtime']);
            }
        }
        if ($manifest['database'] !== $hasDatabase || $manifest['files'] !== is_dir($destination . '/site')) {
            throw new MigrationError('Der Inhalt des Pakets passt nicht zum Wiederherstellungsplan.');
        }
    } finally {
        $zip->close();
    }
    return $files;
}

function importStatements(\mysqli $db, string $archive): int {
    $source = fopen($archive, 'rb');
    if (!$source) {
        throw new MigrationError('Der vorbereitete SQL-Datenstrom fehlt.');
    }
    $count = 0;
    try {
        while (($header = fread($source, 4)) !== '') {
            if ($header === false || strlen($header) !== 4) {
                throw new MigrationError('Der vorbereitete SQL-Datenstrom ist unvollständig.');
            }
            $size = unpack('Nsize', $header)['size'];
            if ($size < 1 || $size > MAX_STATEMENT) {
                throw new MigrationError('Der vorbereitete SQL-Datenstrom enthält eine ungültige Anweisung.');
            }
            $sql = stream_get_contents($source, $size);
            if ($sql === false || strlen($sql) !== $size) {
                throw new MigrationError('Der vorbereitete SQL-Datenstrom ist unvollständig.');
            }
            try {
                $db->query($sql);
            } catch (\mysqli_sql_exception $error) {
                throw new MigrationError('SQL-Import bei Anweisung ' . ($count + 1) . ' abgebrochen (Datenbankfehler ' .
                    $error->getCode() . '). Die Zieldatenbank kann teilweise befüllt sein.');
            }
            ++$count;
        }
    } finally {
        fclose($source);
    }
    return $count;
}

function wordpressPrefix(\mysqli $db): string {
    $tables = array_column($db->query('SHOW FULL TABLES')->fetch_all(MYSQLI_NUM), 0);
    $matches = [];
    foreach ($tables as $table) {
        if (!str_ends_with($table, 'options')) {
            continue;
        }
        $prefix = substr($table, 0, -strlen('options'));
        $required = array_map(static fn($suffix) => $prefix . $suffix, ['posts', 'postmeta', 'users', 'usermeta']);
        if (!array_diff($required, $tables) && preg_match('/\A[A-Za-z0-9_]{0,48}\z/', $prefix)) {
            $matches[] = $prefix;
        }
    }
    if (count($matches) !== 1 || in_array($matches[0] . 'blogs', $tables, true)) {
        throw new MigrationError('Der Import enthält keine eindeutig erkennbare einzelne WordPress-Website. Die Dateien stehen noch im Arbeitsbereich.');
    }
    return $matches[0];
}

function wordpressConfig(string $site, string $prefix, array $settings, ?string $target): void {
    if (!preg_match('/\A[A-Za-z0-9_]{0,48}\z/', $prefix) || !is_file($site . '/wp-settings.php')) {
        throw new MigrationError('Die vorbereitete WordPress-Konfiguration ist ungültig.');
    }
    $constants = [
        'DB_NAME' => $settings['name'], 'DB_USER' => $settings['user'], 'DB_PASSWORD' => $settings['password'],
        'DB_HOST' => 'localhost', 'DB_CHARSET' => 'utf8mb4', 'DB_COLLATE' => '',
    ];
    if ($target !== null) {
        $constants += ['WP_HOME' => 'https://' . $target, 'WP_SITEURL' => 'https://' . $target];
    }
    foreach (['AUTH', 'SECURE_AUTH', 'LOGGED_IN', 'NONCE'] as $name) {
        foreach (['KEY', 'SALT'] as $suffix) {
            $constants[$name . '_' . $suffix] = bin2hex(random_bytes(32));
        }
    }
    $config = "<?php\n";
    foreach ($constants as $name => $value) {
        $config .= 'define(' . var_export($name, true) . ', ' . var_export($value, true) . ");\n";
    }
    $config .= '$table_prefix = ' . var_export($prefix, true) . ";\n";
    $config .= "if (!defined('ABSPATH')) { define('ABSPATH', __DIR__ . '/'); }\n";
    $config .= "require_once ABSPATH . 'wp-settings.php';\n";
    $stream = fopen($site . '/wp-config.php', 'xb');
    if (!$stream) {
        throw new MigrationError('Die Zielkonfiguration für WordPress konnte nicht angelegt werden.');
    }
    try {
        if (fwrite($stream, $config) !== strlen($config)) {
            throw new MigrationError('Die Zielkonfiguration für WordPress konnte nicht vollständig geschrieben werden.');
        }
    } finally {
        fclose($stream);
    }
    chmod($site . '/wp-config.php', 0600);
}

function publishFiles(string $site, string $root): void {
    $moved = [];
    try {
        foreach (new \FilesystemIterator($site) as $entry) {
            $source = $entry->getPathname();
            $target = $root . '/' . $entry->getFilename();
            clearstatcache(true, $target);
            if (file_exists($target) || is_link($target) || !rename($source, $target)) {
                throw new MigrationError('Die Dateien konnten nicht in das Zielverzeichnis übernommen werden.');
            }
            $moved[$target] = $source;
        }
    } catch (\Throwable $error) {
        foreach (array_reverse($moved, true) as $target => $source) {
            if (!rename($target, $source)) {
                throw new MigrationError('Die Übernahme wurde unterbrochen. Das Zielverzeichnis kann teilweise befüllt sein.');
            }
        }
        throw $error;
    }
}

function readSettings(): array {
    $body = file_get_contents('php://input', false, null, 0, 8193);
    $settings = is_string($body) && strlen($body) <= 8192 ? json_decode($body, true, 6, JSON_THROW_ON_ERROR) : null;
    if (!is_array($settings)) {
        respond(['error' => 'Die Einstellungen sind ungültig.'], 400);
    }
    return $settings;
}

function verifyPackage(array $manifest, string $archive, int $offset): string {
    if ($offset !== $manifest['size']) {
        throw new MigrationError('Das Wiederherstellungspaket ist noch unvollständig.');
    }
    $digest = hash_file('sha256', $archive);
    if ($digest === false || !hash_equals($manifest['sha256'], $digest)) {
        unlink($archive);
        throw new MigrationError('Die Prüfsumme stimmt nicht. Das Originalpaket erneut übertragen.');
    }
    return $digest;
}

function migrationPage(array $manifest): void {
    $target = htmlspecialchars($manifest['target'], ENT_QUOTES, 'UTF-8');
    $database = $manifest['database'];
    $hasFiles = $manifest['files'];
    $scope = $database && $hasFiles ? 'Dateien und Datenbank' : ($database ? 'Datenbank' : 'Dateien');
    header('Content-Type: text/html; charset=utf-8');
    $nonce = base64_encode(random_bytes(18));
    header("Content-Security-Policy: default-src 'none'; script-src 'nonce-$nonce'; style-src 'nonce-$nonce'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
    ?>
<!doctype html>
<html lang="de">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DIRSCHL Backup · Server-Wiederherstellung</title>
<style nonce="<?= $nonce ?>">
:root{color-scheme:light dark;font:16px system-ui}body{max-width:39rem;margin:10vh auto;padding:0 1.25rem}
h1{font-size:clamp(1.7rem,5vw,2.4rem);line-height:1.1}fieldset{border:1px solid GrayText;border-radius:.75rem;padding:1rem}
form,label{display:grid;gap:.45rem}form{gap:1rem}input,button{box-sizing:border-box;font:inherit;padding:.45rem .6rem}
button{cursor:pointer}progress{width:100%}output{display:block;min-height:1.5em;margin-block:1rem}[hidden]{display:none!important}
</style>
<main>
<h1>Server-Wiederherstellung</h1>
<p><?= $target ?> · <?= $scope ?></p>
<form>
<label>Einmalschlüssel aus DIRSCHL Backup<input id="key" type="password" maxlength="64" required autocomplete="off"></label>
<?php if ($database): ?>
<fieldset>
<legend>Leere Zieldatenbank auf localhost</legend>
<label>Datenbankname<input id="name" required autocomplete="off"></label>
<label>Datenbankbenutzer<input id="user" required autocomplete="off"></label>
<label>Datenbankpasswort<input id="password" type="password" required autocomplete="off"></label>
</fieldset>
<?php endif; ?>
<details id="manual" hidden>
<summary>Paket stattdessen im Browser übertragen</summary>
<label>Wiederherstellung.zip vom Mac<input id="archive" type="file" accept=".zip,application/zip"></label>
</details>
<button id="prepare">Wiederherstellung prüfen</button>
<button id="apply" type="button" hidden>Wiederherstellung starten</button>
</form>
<progress id="progress" value="0" max="1" hidden></progress>
<output role="status" aria-live="polite"></output>
<p id="cleanup" hidden></p>
<p id="website" hidden><a href="/">Wiederhergestellte Website öffnen</a></p>
</main>
<script nonce="<?= $nonce ?>">
const field = id => document.getElementById(id);
const form = document.querySelector('form');
const status = document.querySelector('output');
const meter = field('progress');
const prepare = field('prepare');
const apply = field('apply');
const credentials = () => Object.fromEntries(['name', 'user', 'password']
    .filter(id => field(id)).map(id => [id, field(id).value]));
const request = async (command, body, offset) => {
    const url = new URL(location.pathname, location.origin);
    url.searchParams.set('command', command);
    if (offset !== undefined) url.searchParams.set('offset', offset);
    const headers = { 'X-Dirschl-Migration-Key': field('key').value.trim() };
    if (body && !(body instanceof Blob)) {
        headers['Content-Type'] = 'application/json';
        body = JSON.stringify(body);
    }
    const response = await fetch(url, { method: 'POST', headers, body, redirect: 'error' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'Der Installer konnte die Anfrage nicht abschließen.');
    return data;
};
form.addEventListener('input', () => { apply.hidden = true; });
form.addEventListener('submit', async event => {
    event.preventDefault();
    prepare.disabled = true;
    apply.hidden = true;
    try {
        const archive = field('archive').files[0];
        status.textContent = 'Zielverzeichnis und Datenbank prüfen …';
        const state = await request('preflight', credentials());
        if (state.offset < state.size) {
            if (!archive) {
                field('manual').hidden = false;
                throw new Error('Übertrage das Paket zuerst in DIRSCHL Backup und prüfe danach erneut.');
            }
            if (archive.size !== state.size) throw new Error('Das ZIP passt in seiner Größe nicht zu diesem Installer.');
            meter.max = archive.size;
            meter.value = state.offset;
            meter.hidden = false;
            status.textContent = 'Wiederherstellungspaket übertragen …';
            for (let offset = state.offset; offset < archive.size;) {
                const response = await request('upload', archive.slice(offset, offset + state.chunk), offset);
                offset = response.offset;
                meter.value = offset;
            }
        }
        status.textContent = 'Dateien und Ziel prüfen …';
        const plan = await request('prepare', credentials());
        status.textContent = plan.message;
        apply.hidden = false;
    } catch (error) {
        status.textContent = error.message;
    } finally {
        prepare.disabled = false;
    }
});
apply.addEventListener('click', async () => {
    apply.hidden = true;
    prepare.disabled = true;
    status.textContent = 'Wiederherstellung läuft. Diese Seite geöffnet lassen …';
    try {
        const result = await request('apply', credentials());
        form.reset();
        form.hidden = true;
        meter.hidden = true;
        status.textContent = result.message;
        field('cleanup').textContent = result.cleanup;
        field('cleanup').hidden = false;
        field('website').hidden = !result.sitePublished;
    } catch (error) {
        status.textContent = error.message;
        prepare.disabled = false;
    }
});
</script>
</html>
    <?php
}

function main(): void {
    ini_set('display_errors', '0');
    header('Cache-Control: no-store');
    header('Referrer-Policy: no-referrer');
    header('X-Content-Type-Options: nosniff');
    $manifest = json_decode(base64_decode(MANIFEST, true) ?: '{}', true, 10, JSON_THROW_ON_ERROR);
    $root = realpath(__DIR__);
    if (!$root || !isset($manifest['target']) ||
        !in_array(strtolower($_SERVER['HTTPS'] ?? ''), ['1', 'on'], true) ||
        strtolower($_SERVER['HTTP_HOST'] ?? '') !== $manifest['target'] ||
        realpath($_SERVER['DOCUMENT_ROOT'] ?? '') !== $root ||
        basename(__FILE__) !== 'dirschl-migration.php') {
        respond(['error' => 'Der Installer ist nur auf der festgelegten HTTPS-Zieldomain im Web-Stammverzeichnis freigegeben.'], 404);
    }
    if ($_SERVER['REQUEST_METHOD'] === 'GET') {
        migrationPage($manifest);
        return;
    }
    $key = $_SERVER['HTTP_X_DIRSCHL_MIGRATION_KEY'] ?? '';
    if ($_SERVER['REQUEST_METHOD'] !== 'POST' || !preg_match('/\A[a-f0-9]{64}\z/', $key) ||
        !hash_equals($manifest['keyHash'], hash('sha256', $key))) {
        respond(['error' => 'Der Einmalschlüssel ist ungültig.'], 401);
    }
    set_time_limit(0);
    $workspace = dirname($root) . '/.dirschl-migration-' . $manifest['id'];
    umask(0077);
    if (is_link($workspace) || (!is_dir($workspace) && !mkdir($workspace, 0700) && !is_dir($workspace))) {
        throw new MigrationError('Oberhalb des Webverzeichnisses ist kein privater Arbeitsbereich verfügbar.');
    }
    $lock = fopen($workspace . '/lock', 'c');
    if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
        respond(['error' => 'Auf dem Ziel läuft bereits eine Wiederherstellungsaktion.'], 409);
    }
    checkDocumentRoot($root);
    $archive = $workspace . '/package.zip';
    $staging = $workspace . '/prepared';
    $receipt = $workspace . '/ready.json';
    $offset = is_file($archive) ? filesize($archive) : 0;
    $command = $_GET['command'] ?? '';
    if ($command === 'status' || $command === 'preflight') {
        if ($command === 'preflight' && $manifest['database']) {
            database(readSettings())->close();
        }
        respond(['offset' => $offset, 'size' => $manifest['size'], 'chunk' => CHUNK]);
    }
    if ($command === 'upload') {
        $start = filter_var($_GET['offset'] ?? '', FILTER_VALIDATE_INT);
        $length = filter_var($_SERVER['CONTENT_LENGTH'] ?? '', FILTER_VALIDATE_INT);
        if ($start !== $offset || $length < 1 || $length > CHUNK || $offset + $length > $manifest['size']) {
            respond(['error' => 'Ein Upload-Abschnitt hat eine ungültige Größe oder Position. Bitte den Upload fortsetzen.'], 409);
        }
        $chunk = file_get_contents('php://input', false, null, 0, CHUNK + 1);
        if ($chunk === false || strlen($chunk) !== $length) {
            throw new MigrationError('Ein Upload-Abschnitt ist unvollständig.');
        }
        $output = fopen($archive, 'ab');
        if (!$output || fwrite($output, $chunk) !== $length) {
            if ($output) {
                ftruncate($output, $offset);
                fclose($output);
            }
            throw new MigrationError('Das Paket konnte nicht gespeichert werden. Speicherplatz prüfen.');
        }
        fclose($output);
        respond(['offset' => $offset + $length]);
    }
    if ($command === 'verifyPackage') {
        respond(['sha256' => verifyPackage($manifest, $archive, $offset)]);
    }
    if (!in_array($command, ['prepare', 'apply'], true)) {
        respond(['error' => 'Unbekannte Wiederherstellungsaktion.'], 400);
    }
    $settings = readSettings();
    $db = $manifest['database'] ? database($settings) : null;
    if ($command === 'prepare') {
        verifyPackage($manifest, $archive, $offset);
        if (is_file($receipt)) {
            unlink($receipt);
        }
        if (is_dir($staging)) {
            removeTree($staging);
        }
        umask(0022);
        $files = extractPackage($manifest, $archive, $staging);
        $targetDatabase = $db ? [$settings['name'], $settings['user']] : null;
        if (file_put_contents($receipt, json_encode(['database' => $targetDatabase], JSON_THROW_ON_ERROR)) === false) {
            throw new MigrationError('Die Zielprüfung konnte nicht abgeschlossen werden.');
        }
        $summary = $manifest['database'] ? ' · leere Zieldatenbank geprüft' : '';
        if ($manifest['wordpressPrefix'] !== null) {
            $summary .= ' · WordPress wird für die neue Domain konfiguriert';
        } elseif ($manifest['files'] && !$manifest['publishFiles']) {
            $summary .= ' · Dateien bleiben im privaten Zielordner zur Konfiguration';
        }
        respond(['message' => $files . ' Dateien vorbereitet' . $summary . '.']);
    }
    if (!is_file($receipt)) {
        throw new MigrationError('Zuerst das Paket und das Ziel prüfen.');
    }
    $plan = json_decode(file_get_contents($receipt), true, 6, JSON_THROW_ON_ERROR);
    if ($plan['database'] !== ($db ? [$settings['name'], $settings['user']] : null)) {
        throw new MigrationError('Die gewählte Datenbank hat sich seit der Prüfung geändert. Bitte erneut prüfen.');
    }
    unlink($receipt);
    $site = $staging . '/site';
    $statements = $db ? importStatements($db, $staging . '/database.bin') : 0;
    if ($manifest['configureWordPress']) {
        $prefix = wordpressPrefix($db);
        $rewritten = $manifest['wordpressPrefix'];
        if ($rewritten !== null && $rewritten !== $prefix) {
            throw new MigrationError('Das Tabellenpräfix der Zieldatenbank weicht vom geprüften Umzugsplan ab.');
        }
        wordpressConfig($site, $prefix, $settings, $rewritten !== null ? $manifest['target'] : null);
    }
    checkDocumentRoot($root);
    $privateFolder = '';
    if ($manifest['publishFiles']) {
        publishFiles($site, $root);
    } elseif ($manifest['files']) {
        $private = $workspace . '/Wiederhergestellte-Dateien';
        if (!rename($site, $private)) {
            throw new MigrationError('Der Arbeitsordner der wiederhergestellten Dateien konnte nicht übernommen werden.');
        }
        $privateFolder = ' Dateien zur Konfiguration: ' . $private;
    }
    // A successful installation invalidates the key by removing its dedicated endpoint.
    $removedInstaller = unlink(__FILE__);
    try {
        removeTree($privateFolder === '' ? $workspace : $staging);
    } catch (\UnexpectedValueException) {
        // The restored site is already in place. Report any remaining files below.
    }
    if ($privateFolder !== '') {
        unlink($archive);
        unlink($workspace . '/lock');
    }
    clearstatcache();
    $removedUploads = $privateFolder === '' ? !file_exists($workspace)
        : !file_exists($staging) && !file_exists($archive) && !file_exists($workspace . '/lock');
    $cleanup = 'Die hochgeladenen Migrationsdateien und der Einmal-Installer wurden vom Server entfernt.';
    if (!$removedUploads || !$removedInstaller) {
        $cleanup = $removedUploads ? 'Die hochgeladenen Migrationsdateien wurden vom Server entfernt.'
            : 'Unter ' . $workspace . ' liegen noch temporäre Migrationsdateien.';
        if (!$removedInstaller) {
            $cleanup .= ' Entferne die Installer-Datei im Dateimanager.';
        }
    }
    $import = $db ? ' ' . $statements . ' SQL-Anweisungen importiert.' : '';
    respond([
        'message' => 'Wiederherstellung abgeschlossen.' . $import . $privateFolder,
        'cleanup' => $cleanup,
        'sitePublished' => $manifest['publishFiles'],
    ]);
}

try {
    main();
} catch (MigrationError $error) {
    respond(['error' => $error->getMessage()], 409);
} catch (\mysqli_sql_exception $error) {
    $code = $error->getCode();
    $message = match ($code) {
        1045 => 'Die Zieldatenbank hat die Anmeldung abgelehnt. Benutzer und Kennwort der Zieldatenbank prüfen (1045).',
        1044 => 'Der Benutzer hat keinen Zugriff auf die gewählte Zieldatenbank (1044).',
        1049 => 'Die angegebene Zieldatenbank wurde auf diesem Server nicht gefunden (1049).',
        default => 'Die lokale Zieldatenbank konnte nicht geprüft werden (Datenbankfehler ' . $code . ').',
    };
    respond(['error' => $message], 409);
} catch (\Throwable $error) {
    respond(['error' => 'Der Installer konnte die Wiederherstellung nicht abschließen.'], 500);
}
