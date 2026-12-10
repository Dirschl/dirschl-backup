<?php

const TRASH_FILE_LIMIT = 100000000;
const TRASH_CAPACITY = 1000000000;
const TRASH_RETENTION = 7 * 86400;
const TRASH_DIRECTORY = '.dirschl-backup-trash';
const TRASH_HTTP_GUARD = "<If \"true\">\n    Require all denied\n</If>\n";

function automaticTrashStore(string $root): string {
    $store = $root . '/' . TRASH_DIRECTORY;
    clearstatcache(true);
    $info = @lstat($store);
    $guard = $store . '/.htaccess';
    if (!$info || ($info['mode'] & 0170077) !== 0040000 || realpath($store) !== $store
        || realpath($guard) !== $guard || !is_file($guard)
        || @file_get_contents($guard, false, null, 0, 256) !== TRASH_HTTP_GUARD) {
        throw new \RuntimeException('Der automatische Papierkorb ist nicht geschützt. Connector prüfen oder einen privaten Pfad angeben.');
    }
    return $store;
}

function configureAutomaticTrash(string $root, array $job): array {
    $store = $root . '/' . TRASH_DIRECTORY;
    if (($job['command'] ?? '') === 'prepare') {
        if (@mkdir($store, 0700)) {
            if (@file_put_contents($store . '/.htaccess', TRASH_HTTP_GUARD) !== strlen(TRASH_HTTP_GUARD)) {
                throw new \RuntimeException('Die Zugriffssperre für den Papierkorb konnte nicht gespeichert werden.');
            }
        }
        automaticTrashStore($root);
        $id = bin2hex(random_bytes(16));
        $folder = $store . '/' . $id;
        if (!@mkdir($folder, 0700) || !@mkdir($folder . '/data', 0700)
            || @file_put_contents($folder . '/data/probe.txt', $id) !== strlen($id)
            || @file_put_contents($folder . '/data/probe.php', $id) !== strlen($id)) {
            throw new \RuntimeException('Die Zugriffssperre für den Papierkorb konnte nicht geprüft werden.');
        }
        return ['probe' => $id, 'path' => $store];
    }
    $id = $job['probe'] ?? '';
    if (($job['command'] ?? '') !== 'finish' || !is_string($id) || !preg_match('/\A[a-f0-9]{32}\z/', $id)) {
        throw new \RuntimeException('Ungültige Prüfung für den Serverpapierkorb.');
    }
    automaticTrashStore($root);
    $folder = $store . '/' . $id;
    $probe = $folder . '/data/probe.txt';
    if (realpath($probe) !== $probe || !is_file($probe) || @file_get_contents($probe, false, null, 0, 64) !== $id) {
        throw new \RuntimeException('Die Papierkorbprüfung ist nicht mehr verfügbar.');
    }
    @unlink($probe);
    @unlink($folder . '/data/probe.php');
    @rmdir($folder . '/data');
    @rmdir($folder);
    if (($job['blocked'] ?? false) !== true) {
        @unlink($store . '/.verified');
        return ['verified' => false];
    }
    $marker = $store . '/.verified';
    if (is_link($marker) || @file_put_contents($marker, 'https-403', LOCK_EX) !== 9) {
        throw new \RuntimeException('Die Papierkorbprüfung konnte nicht gespeichert werden.');
    }
    return ['verified' => true, 'path' => $store];
}

function trashPolicy(array $job): array {
    $values = $job['policy'] ?? [];
    if (!is_array($values)) {
        throw new \RuntimeException('Ungültige Einstellungen für den Serverpapierkorb.');
    }
    $policy = [];
    foreach (['capacity' => TRASH_CAPACITY, 'fileLimit' => TRASH_FILE_LIMIT, 'retention' => TRASH_RETENTION] as $name => $default) {
        $value = $values[$name] ?? $default;
        if (!is_int($value) || $value < 1 || $value > ($name === 'retention' ? 36500 * 86400 : PHP_INT_MAX)) {
            throw new \RuntimeException('Ungültige Einstellungen für den Serverpapierkorb.');
        }
        $policy[$name] = $value;
    }
    return $policy;
}

function trashPath(string $root, string $relative): string {
    foreach (explode('/', $relative) as $name) {
        if ($name === '' || $name === '.' || $name === '..' || connectorFile($name)
            || preg_match('/[\x00-\x1f\\\\]/', $name)) {
            throw new \RuntimeException('Ungültiger Pfad für den Serverpapierkorb.');
        }
    }
    $path = $root . '/' . $relative;
    clearstatcache(true);
    if (realpath(dirname($path)) !== dirname($path)) {
        throw new \RuntimeException('Der Serverordner ist nicht verfügbar oder symbolisch verlinkt.');
    }
    return $path;
}

function trashStore(string $root, string $base, bool $create): ?string {
    if ($base === '') {
        return null;
    }
    clearstatcache(true);
    $base = rtrim($base, '/');
    $store = $base . '/' . TRASH_DIRECTORY;
    if ($base === '' || realpath($base) !== $base || !is_dir($base) || str_starts_with($store . '/', $root . '/')
        || str_starts_with($root . '/', $store . '/')) {
        throw new \RuntimeException('Für den Serverpapierkorb einen privaten Ordner außerhalb der Webverzeichnisse angeben.');
    }
    $info = @lstat($store);
    if ($info === false && $create) {
        @mkdir($store, 0700);
        clearstatcache(true, $store);
        $info = @lstat($store);
    }
    if (($info !== false && (($info['mode'] & 0170077) !== 0040000 || realpath($store) !== $store))
        || ($create && $info === false)) {
        throw new \RuntimeException('Der private Serverpapierkorb ist nicht verfügbar.');
    }
    return $store;
}

function trashRecord(string $store, string $id): ?array {
    if (!preg_match('/\A[a-f0-9]{32}\z/', $id)) {
        return null;
    }
    $folder = $store . '/' . $id;
    $manifest = $folder . '/record.json';
    if (realpath($folder) !== $folder || !is_dir($folder) || realpath($manifest) !== $manifest || !is_file($manifest)) {
        return null;
    }
    $record = json_decode((string) @file_get_contents($manifest, false, null, 0, 16384), true);
    if (!is_array($record) || ($record['id'] ?? null) !== $id || !is_string($record['scope'] ?? null)
        || !is_string($record['path'] ?? null) || !is_int($record['expires'] ?? null)
        || !is_int($record['bytes'] ?? null) || $record['bytes'] < 0) {
        return null;
    }
    return $record;
}

function trashUsage(?string $store, string $scope, bool $purge): int {
    if ($store === null || !is_dir($store)) {
        return 0;
    }
    $used = 0;
    foreach (new \FilesystemIterator($store) as $entry) {
        $id = $entry->getFilename();
        $record = trashRecord($store, $id);
        if ($record === null) {
            continue;
        }
        if ($record['expires'] <= time()) {
            if ($purge && deleteServerEntries($store, [$id])['status'] !== 'deleted' && $record['scope'] === $scope) {
                $used += $record['bytes'];
            }
        } elseif ($record['scope'] === $scope) {
            $used += $record['bytes'];
        }
    }
    return $used;
}

function trashScan(string $root, array $paths, bool $permanent, int $device, array $policy, bool $automatic): array {
    if (!$paths || $paths !== array_values($paths)) {
        throw new \RuntimeException('Bitte Dateien oder Ordner auswählen.');
    }
    $hash = hash_init('sha256');
    hash_update($hash, $permanent ? 'permanent' : 'trash');
    hash_update($hash, json_encode($policy, JSON_THROW_ON_ERROR));
    $limit = $policy['fileLimit'];
    $rows = [];
    $retainedBytes = $retained = $deleted = $deletedBytes = 0;
    $examples = [];
    $seen = [];
    $parent = null;
    foreach ($paths as $relative) {
        if (!is_string($relative) || isset($seen[$relative])) {
            throw new \RuntimeException('Bitte Dateien oder Ordner auswählen.');
        }
        $seen[$relative] = true;
        $path = trashPath($root, $relative);
        $parent ??= dirname($path);
        if (dirname($path) !== $parent) {
            throw new \RuntimeException('Die Auswahl gehört nicht zum geöffneten Ordner.');
        }
        $bytes = 0;
        $removePermanently = [];
        $visit = static function (string $file) use (
            &$visit, &$hash, &$bytes, &$removePermanently, &$retained, &$deleted, &$deletedBytes, &$examples,
            $permanent, $root, $device, $limit, $automatic
        ): void {
            clearstatcache(true);
            $info = @lstat($file);
            $type = $info ? $info['mode'] & 0170000 : 0;
            if (!$info || $info['dev'] !== $device || connectorFile(basename($file))
                || realpath(dirname($file)) !== dirname($file) || !in_array($type, [0040000, 0100000, 0120000], true)) {
                throw new \RuntimeException('Der Server kann den ausgewählten Ordner nicht sicher prüfen.');
            }
            $relative = substr($file, strlen($root) + 1);
            $guardedEntry = $automatic && ($type === 0120000 || ($type === 0100000
                && in_array(strtolower(basename($file)), ['.htaccess', '.user.ini', 'web.config'], true)));
            $willDelete = $permanent || $guardedEntry || ($type === 0100000 && $info['size'] > $limit);
            hash_update($hash, json_encode([$relative, editFileIdentity($info), $willDelete], JSON_THROW_ON_ERROR));
            if ($willDelete) {
                if ($type !== 0040000) {
                    $deleted++;
                    $deletedBytes += $type === 0100000 ? $info['size'] : 0;
                    if (count($examples) < 16) {
                        $examples[] = $relative;
                    }
                    if (!$permanent) {
                        $removePermanently[] = [$file, editFileIdentity($info)];
                    }
                }
            } else {
                $retained++;
                $bytes += $type === 0100000 ? $info['size'] : 0;
            }
            if ($type === 0040000) {
                $children = @scandir($file);
                if ($children === false || realpath($file) !== $file) {
                    throw new \RuntimeException('Der Server kann den ausgewählten Ordner nicht sicher prüfen.');
                }
                foreach ($children as $child) {
                    if ($child !== '.' && $child !== '..') {
                        $visit($file . '/' . $child);
                    }
                }
            }
        };
        $visit($path);
        $info = @lstat($path);
        if (!$info) {
            throw new \RuntimeException('Die Quelle ist nicht mehr verfügbar.');
        }
        $retainedBytes += $bytes;
        $rows[] = ['path' => $path, 'relative' => $relative, 'bytes' => $bytes,
                   'removePermanently' => $removePermanently, 'identity' => editFileIdentity($info),
                   'removeRoot' => count($removePermanently) === 1 && $removePermanently[0][0] === $path];
    }
    return [['token' => hash_final($hash), 'retained' => $retained, 'retainedBytes' => $retainedBytes,
             'permanent' => $deleted, 'permanentBytes' => $deletedBytes, 'examples' => $examples,
             'permanentOnly' => $permanent || ($retained === 0 && $deleted > 0)], $rows];
}

function trashReceiptIdentity(string $path): array {
    clearstatcache(true, $path);
    $info = @lstat($path);
    return $info ? [(string) $info['dev'], (string) $info['ino']] : [];
}

function trashScope(string $root, string $installation): string {
    return hash('sha256', $installation . "\n" . $root);
}

function scopedTrashRecord(?string $store, string $scope, $id): array {
    $record = $store !== null && is_string($id) ? trashRecord($store, $id) : null;
    if (!$record || $record['scope'] !== $scope || $record['expires'] <= time()) {
        throw new \RuntimeException('Der Eintrag ist im Serverpapierkorb nicht mehr verfügbar.');
    }
    return $record;
}

function trashBrowserEntry(string $folder, string $path): ?array {
    $file = trashPath($folder, $path);
    $info = @lstat($file);
    $type = $info ? $info['mode'] & 0170000 : 0;
    if (!in_array($type, [0040000, 0100000], true) || realpath($file) !== $file) {
        return null;
    }
    return ['path' => $path, 'name' => basename($path), 'directory' => $type === 0040000,
            'size' => $type === 0100000 ? $info['size'] : null, 'modified' => $info['mtime']];
}

function trashContents(string $folder, string $path, bool $recursive): array {
    $entry = trashBrowserEntry($folder, $path);
    if ($entry === null) {
        throw new \RuntimeException('Der Eintrag kann nur am ursprünglichen Speicherort wiederhergestellt werden.');
    }
    $entries = $recursive ? [$entry] : [];
    $visit = static function (array $parent) use ($folder, $recursive, &$entries, &$visit): void {
        if (!$parent['directory']) {
            return;
        }
        foreach (new \FilesystemIterator(trashPath($folder, $parent['path'])) as $child) {
            if ($child->isLink() || connectorFile($child->getFilename())) {
                continue;
            }
            $entry = trashBrowserEntry($folder, $parent['path'] . '/' . $child->getFilename());
            if ($entry !== null) {
                $entries[] = $entry;
                if ($recursive) {
                    $visit($entry);
                }
            }
        }
    };
    $visit($entry);
    return ['entries' => $entries];
}

function trashDataPath($value): string {
    if (!is_string($value) || ($value !== 'data' && !str_starts_with($value, 'data/'))) {
        throw new \InvalidArgumentException('Ungültiger Papierkorbpfad.');
    }
    return $value;
}

function trashStream(string $root, string $base, string $installation, array $job, bool $automatic = false): void {
    [$files, $offset, $version] = streamArguments($job);
    $store = $automatic ? automaticTrashStore($root) : trashStore($root, $base, false);
    $record = scopedTrashRecord($store, trashScope($root, $installation), $job['receipt'] ?? null);
    $folder = $store . '/' . $record['id'];
    foreach ($files as [$path]) {
        trashPath($folder, trashDataPath($path));
    }
    streamFiles($folder, $files, $offset, $version);
}

function serverTrashReply(string $root, string $base, string $installation, array $job, bool $automatic = false): array {
    try {
        return serverTrash($root, $base, trashScope($root, $installation), $job, $automatic);
    } catch (\RuntimeException $error) {
        return ['error' => $error->getMessage()];
    } catch (\Throwable $error) {
        return ['error' => 'Der Server konnte den Papierkorb-Vorgang nicht abschließen.'];
    }
}

function serverTrash(string $root, string $base, string $scope, array $job, bool $automatic): array {
    $action = $job['command'] ?? '';
    $permanent = ($job['permanent'] ?? false) === true || ($base === '' && !$automatic);
    $policy = trashPolicy($job);
    $rootInfo = @stat($root);
    if (!$rootInfo || $root === '/') {
        throw new \RuntimeException('Der Serverordner ist nicht verfügbar.');
    }
    $store = null;
    if (!$permanent || $action === 'maintenance') {
        $store = $automatic ? automaticTrashStore($root) : trashStore($root, $base, $action === 'apply' || $action === 'redo');
    }
    if ($automatic && !$permanent && in_array($action, ['plan', 'apply', 'redo'], true)
        && (realpath($store . '/.verified') !== $store . '/.verified'
            || @file_get_contents($store . '/.verified', false, null, 0, 32) !== 'https-403')) {
        throw new \RuntimeException('Der HTTP-Schutz des Papierkorbs wurde nicht bestätigt. Connector prüfen oder einen privaten Pfad angeben.');
    }
    if ($action === 'maintenance' && ($store === null || !is_dir($store))) {
        return ['maintained' => true];
    }
    if ($store !== null && is_dir($store) && @stat($store)['dev'] !== $rootInfo['dev']) {
        throw new \RuntimeException('Der Serverpapierkorb muss auf demselben Dateisystem liegen.');
    }
    if ($action === 'plan') {
        [$summary] = trashScan($root, $job['paths'] ?? [], $permanent, $rootInfo['dev'], $policy, $automatic);
        $summary['full'] = $store !== null && $summary['retainedBytes'] > 0
            && $summary['retainedBytes'] > $policy['capacity'] - trashUsage($store, $scope, false);
        $summary['retentionDays'] = intdiv($policy['retention'], 86400);
        return ['plan' => $summary];
    }
    if ($action === 'list') {
        $records = [];
        if ($store !== null && is_dir($store)) {
            foreach (new \FilesystemIterator($store) as $entry) {
                $record = trashRecord($store, $entry->getFilename());
                if ($record === null || $record['scope'] !== $scope || $record['expires'] <= time()) {
                    continue;
                }
                $info = @lstat($entry->getPathname() . '/data');
                if (!$info) {
                    continue;
                }
                unset($record['scope']);
                $record['directory'] = ($info['mode'] & 0170000) === 0040000;
                $record['link'] = ($info['mode'] & 0170000) === 0120000;
                $records[] = $record;
            }
        }
        return ['records' => $records];
    }
    if ($action === 'contents' || $action === 'manifest') {
        $record = scopedTrashRecord($store, $scope, $job['receipt'] ?? null);
        return trashContents($store . '/' . $record['id'], trashDataPath($job['path'] ?? 'data'), $action === 'manifest');
    }
    if (in_array($action, ['restore', 'purge'], true) && ($store === null || !is_dir($store))) {
        throw new \RuntimeException('Der Serverpapierkorb ist nicht verfügbar.');
    }
    $lock = $store === null || is_link($store . '/.lock') ? null : @fopen($store . '/.lock', 'c');
    if ($store !== null && (!$lock || !flock($lock, LOCK_EX))) {
        throw new \RuntimeException('Der Serverpapierkorb kann nicht gesperrt werden.');
    }
    $receipts = [];
    $error = null;
    try {
        $used = trashUsage($store, $scope, true);
        if ($action === 'maintenance') {
            return ['maintained' => true];
        }
        if ($action === 'purge') {
            $record = scopedTrashRecord($store, $scope, $job['receipt'] ?? null);
            if (deleteServerEntries($store, [$record['id']])['status'] !== 'deleted') {
                throw new \RuntimeException('Der Eintrag konnte nicht endgültig gelöscht werden.');
            }
            return ['removed' => [$record['id']]];
        }
        if ($action === 'restore') {
            if (!is_array($job['receipts'] ?? null) || !$job['receipts']) {
                throw new \RuntimeException('Bitte Einträge aus dem Papierkorb auswählen.');
            }
            $pending = [];
            foreach (array_unique($job['receipts'], SORT_STRING) as $id) {
                $record = scopedTrashRecord($store, $scope, $id);
                $target = trashPath($root, $record['path']);
                if (@lstat($target) !== false) {
                    throw new \RuntimeException('Am ursprünglichen Pfad existiert bereits ein Eintrag.');
                }
                $pending[] = [$record, $target];
            }
            foreach ($pending as [$record, $target]) {
                $folder = $store . '/' . $record['id'];
                clearstatcache(true);
                if (@lstat($target) !== false || realpath(dirname($target)) !== dirname($target)
                    || !@rename($folder . '/data', $target)) {
                    $error = 'Der Eintrag konnte nicht aus dem Serverpapierkorb wiederhergestellt werden.';
                    break;
                }
                @unlink($folder . '/record.json');
                @rmdir($folder);
                $receipts[] = ['id' => $record['id'], 'path' => $record['path'], 'identity' => trashReceiptIdentity($target)];
            }
        } elseif ($action === 'apply' || $action === 'redo') {
            [$summary, $rows] = trashScan($root, $job['paths'] ?? [], $permanent, $rootInfo['dev'], $policy, $automatic);
            if ($action === 'redo') {
                $identities = $job['identities'] ?? [];
                if ($store === null || $summary['permanent'] > 0) {
                    throw new \RuntimeException('Die Auswahl hat sich geändert. Bitte den Löschvorgang neu bestätigen.');
                }
                foreach ($rows as $index => $row) {
                    if (($identities[$index] ?? null) !== trashReceiptIdentity($row['path'])) {
                        throw new \RuntimeException('Die Auswahl hat sich geändert. Bitte den Löschvorgang neu bestätigen.');
                    }
                }
            } elseif (($job['token'] ?? null) !== $summary['token']) {
                throw new \RuntimeException('Die Auswahl hat sich geändert. Bitte den Löschvorgang neu bestätigen.');
            }
            if ($store !== null && $summary['retainedBytes'] > 0 && $summary['retainedBytes'] > $policy['capacity'] - $used) {
                throw new \RuntimeException('Der Serverpapierkorb ist voll.');
            }
            if ($permanent) {
                $parent = dirname($rows[0]['path']);
                $result = deleteServerEntries($parent, array_map(static fn ($row) => basename($row['path']), $rows));
                if ($result['status'] !== 'deleted') {
                    throw new \RuntimeException('Der Server konnte die Auswahl nicht vollständig löschen. Schreibrechte prüfen.');
                }
            } else {
                foreach ($rows as $row) {
                    clearstatcache(true);
                    $info = @lstat($row['path']);
                    if (!$info || editFileIdentity($info) !== $row['identity']) {
                        $error = 'Die Auswahl hat sich geändert. Bitte den Löschvorgang neu bestätigen.';
                        break;
                    }
                    $beforeMove = trashReceiptIdentity($row['path']);
                    foreach ($row['removePermanently'] as [$file, $identity]) {
                        clearstatcache(true);
                        $current = @lstat($file);
                        if (!$current || realpath(dirname($file)) !== dirname($file)
                            || editFileIdentity($current) !== $identity || !@unlink($file)) {
                            $error = 'Der Server konnte die Auswahl nicht vollständig löschen. Schreibrechte prüfen.';
                            break 2;
                        }
                    }
                    if ($row['removeRoot']) {
                        continue;
                    }
                    $id = bin2hex(random_bytes(16));
                    $folder = $store . '/' . $id;
                    $record = ['id' => $id, 'scope' => $scope, 'path' => $row['relative'],
                               'bytes' => $row['bytes'], 'expires' => time() + $policy['retention']];
                    if (!@mkdir($folder, 0700)) {
                        $error = 'Der Server konnte den Eintrag nicht in den Papierkorb legen.';
                        break;
                    }
                    if (@file_put_contents($folder . '/record.json', json_encode($record, JSON_THROW_ON_ERROR)) === false
                        || realpath(dirname($row['path'])) !== dirname($row['path'])
                        || trashReceiptIdentity($row['path']) !== $beforeMove || !@rename($row['path'], $folder . '/data')) {
                        @unlink($folder . '/record.json');
                        @rmdir($folder);
                        $error = 'Der Server konnte den Eintrag nicht in den Papierkorb legen.';
                        break;
                    }
                    $receipts[] = ['id' => $id, 'path' => $row['relative'], 'identity' => trashReceiptIdentity($folder . '/data'),
                                   'expires' => $record['expires']];
                }
            }
        } else {
            throw new \RuntimeException('Unbekannte Aktion für den Serverpapierkorb.');
        }
        return ['receipts' => $receipts, 'error' => $error];
    } finally {
        if ($lock) {
            fclose($lock);
        }
    }
}
