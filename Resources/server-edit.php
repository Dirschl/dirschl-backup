<?php

function connectorFile(string $name): bool {
    return $name === '.dirschl-backup-trash' || str_starts_with($name, '.dirschl-transfer-')
        || (bool) preg_match('/\Adirschl-backup-[a-f0-9]{32}(?:-[a-f0-9]{24})?\.php\z/', $name);
}

function renameServerEntry(string $source, string $target): array {
    $parent = dirname($source);
    if ($parent !== dirname($target) || realpath($parent) !== $parent) {
        return ['status' => 'failed'];
    }
    $directory = @fopen($parent, 'rb');
    if ($directory === false) {
        return ['status' => 'failed'];
    }
    try {
        if (!flock($directory, LOCK_EX)) {
            return ['status' => 'failed'];
        }
        clearstatcache(true);
        $before = @lstat($source);
        if (!$before || !in_array($before['mode'] & 0170000, [0100000, 0040000], true)) {
            return ['status' => 'missing'];
        }
        if ($source === $target) {
            return ['status' => 'renamed'];
        }
        $existing = @lstat($target);
        if ($existing) {
            // A differently cased alias may resolve to the source entry on this filesystem.
            $names = @scandir($parent, SCANDIR_SORT_NONE);
            if ($existing['ino'] !== $before['ino'] || $existing['dev'] !== $before['dev']
                || $names === false || in_array(basename($target), $names, true)) {
                return ['status' => 'exists'];
            }
        }
        return ['status' => @rename($source, $target) ? 'renamed' : 'failed'];
    } finally {
        fclose($directory);
    }
}

function serverEntryPermissions(string $path, ?int $permissions): array {
    clearstatcache(true, $path);
    $current = @lstat($path);
    if (!$current || realpath($path) !== $path || !in_array($current['mode'] & 0170000, [0100000, 0040000], true)) {
        return ['status' => 'missing'];
    }
    if ($permissions !== null) {
        if ($permissions < 0 || $permissions > 0777 || !@chmod($path, ($current['mode'] & 07000) | $permissions)) {
            return ['status' => 'failed'];
        }
        clearstatcache(true, $path);
        $updated = @lstat($path);
        if (!$updated || $current['ino'] !== $updated['ino'] || $current['dev'] !== $updated['dev']
            || ($updated['mode'] & 0777) !== $permissions) {
            return ['status' => 'failed'];
        }
        $current = $updated;
    }
    return ['status' => 'ok', 'permissions' => $current['mode'] & 0777];
}

function relocateServerEntries(array $sources, string $destination): array {
    if (!$sources || count(array_unique($sources, SORT_STRING)) !== count($sources)) {
        return ['status' => 'failed', 'moved' => 0];
    }
    $parent = dirname($sources[0]);
    $directories = [$parent, $destination];
    sort($directories, SORT_STRING);
    if ($parent === $destination || !is_dir($destination)) {
        return ['status' => 'failed', 'moved' => 0];
    }
    $locks = [];
    $moved = 0;
    try {
        foreach ($directories as $directory) {
            clearstatcache(true);
            if ($directory === '/' || realpath($directory) !== $directory) {
                return ['status' => 'failed', 'moved' => 0];
            }
            $lock = @fopen($directory, 'rb');
            if ($lock === false) {
                return ['status' => 'failed', 'moved' => 0];
            }
            $locks[] = $lock;
            if (!flock($lock, LOCK_EX)) {
                return ['status' => 'failed', 'moved' => 0];
            }
        }
        clearstatcache(true);
        $targetInfo = @stat($destination);
        if ($targetInfo === false || realpath($destination) !== $destination || realpath($parent) !== $parent) {
            return ['status' => 'failed', 'moved' => 0];
        }
        $entries = [];
        foreach ($sources as $source) {
            $name = basename($source);
            $target = $destination . '/' . $name;
            if (dirname($source) !== $parent || str_starts_with($destination . '/', $source . '/')) {
                return ['status' => 'invalid', 'moved' => 0, 'name' => $name];
            }
            $entry = @lstat($source);
            if (!$entry || !in_array($entry['mode'] & 0170000, [0100000, 0040000], true)) {
                return ['status' => 'missing', 'moved' => 0, 'name' => $name];
            }
            if ($entry['dev'] !== $targetInfo['dev']) {
                return ['status' => 'failed', 'moved' => 0, 'name' => $name];
            }
            if (@lstat($target) !== false) {
                return ['status' => 'exists', 'moved' => 0, 'name' => $name];
            }
            $entries[] = [$source, $target, $name, $entry];
        }
        foreach ($entries as [$source, $target, $name, $entry]) {
            clearstatcache(true);
            if (@lstat($target) !== false) {
                return ['status' => 'exists', 'moved' => $moved, 'name' => $name];
            }
            $current = @lstat($source);
            if (!$current || $current['ino'] !== $entry['ino'] || $current['dev'] !== $entry['dev']
                || realpath($parent) !== $parent || realpath($destination) !== $destination
                || !@rename($source, $target)) {
                return ['status' => 'failed', 'moved' => $moved, 'name' => $name];
            }
            $moved++;
        }
        return ['status' => 'moved', 'moved' => $moved];
    } finally {
        foreach ($locks as $lock) {
            fclose($lock);
        }
    }
}

function deleteServerEntries(string $parent, array $names): array {
    clearstatcache(true);
    if ($parent === '/' || realpath($parent) !== $parent || !$names) {
        return ['status' => 'failed'];
    }
    $directory = @fopen($parent, 'rb');
    if ($directory === false) {
        return ['status' => 'failed'];
    }
    try {
        if (!flock($directory, LOCK_EX)) {
            return ['status' => 'failed'];
        }
        $device = fstat($directory)['dev'];
        $remove = static function (string $path, bool $apply) use (&$remove, $device): bool {
            clearstatcache(true);
            if (connectorFile(basename($path)) || realpath(dirname($path)) !== dirname($path)) {
                return false;
            }
            $info = @lstat($path);
            if (!$info || $info['dev'] !== $device) {
                return false;
            }
            $type = $info['mode'] & 0170000;
            if ($type === 0100000 || $type === 0120000) {
                // Remove a link itself, never visit its target.
                return !$apply || @unlink($path);
            }
            if ($type !== 0040000 || realpath($path) !== $path) {
                return false;
            }
            $children = @scandir($path, SCANDIR_SORT_NONE);
            if ($children === false) {
                return false;
            }
            foreach ($children as $name) {
                if ($name !== '.' && $name !== '..' && !$remove($path . '/' . $name, $apply)) {
                    return false;
                }
            }
            return !$apply || @rmdir($path);
        };
        foreach ($names as $name) {
            if (!is_string($name) || $name === '' || $name === '.' || $name === '..' || str_contains($name, '/')) {
                return ['status' => 'failed'];
            }
            $path = $parent . '/' . $name;
            $info = @lstat($path);
            if (!$info || ($info['mode'] & 0170000) === 0120000) {
                return ['status' => 'missing'];
            }
            if (!$remove($path, false)) {
                return ['status' => 'failed'];
            }
        }
        foreach ($names as $name) {
            if (!$remove($parent . '/' . $name, true)) {
                return ['status' => 'failed'];
            }
        }
        return ['status' => 'deleted', 'count' => count($names)];
    } finally {
        fclose($directory);
    }
}

function editFileIdentity(array $info): array {
    return [$info['dev'], $info['ino'], $info['mode'], $info['uid'], $info['gid'],
            $info['size'], $info['mtime'], $info['ctime']];
}

function removeComparedCoreFile(string $root, string $target, string $expected): array {
    if ((!str_starts_with($target, $root . '/wp-admin/') && !str_starts_with($target, $root . '/wp-includes/'))
        || in_array(strtolower(basename($target)), ['.htaccess', '.user.ini', 'web.config', 'wp-config.php', 'php.ini'], true)
        || !preg_match('/\A[a-f0-9]{64}\z/', $expected) || realpath(dirname($target)) !== dirname($target)) {
        return ['status' => 'conflict'];
    }
    clearstatcache(true, $target);
    $before = @lstat($target);
    if ($before === false) {
        return is_readable(dirname($target)) ? ['status' => 'absent'] : ['status' => 'conflict'];
    }
    if (($before['mode'] & 0170000) !== 0100000 || realpath($target) !== $target) {
        return ['status' => 'conflict'];
    }
    $file = @fopen($target, 'rb');
    if ($file === false) {
        return ['status' => 'conflict'];
    }
    try {
        if (!flock($file, LOCK_EX)) {
            return ['status' => 'conflict'];
        }
        $locked = fstat($file);
        if (!$locked || editFileIdentity($locked) !== editFileIdentity($before) || $locked['size'] > 32 * 1024 * 1024) {
            return ['status' => 'conflict'];
        }
        $hash = hash_init('sha256');
        if (hash_update_stream($hash, $file, $locked['size'] + 1) !== $locked['size'] || !hash_equals($expected, hash_final($hash))) {
            return ['status' => 'conflict'];
        }
        clearstatcache(true, $target);
        $path = @lstat($target);
        $handle = fstat($file);
        if (!$path || !$handle || realpath($target) !== $target || editFileIdentity($path) !== editFileIdentity($locked)
            || editFileIdentity($handle) !== editFileIdentity($locked)) {
            return ['status' => 'conflict'];
        }
        return ['status' => @unlink($target) ? 'removed' : 'failed'];
    } finally {
        fclose($file);
    }
}

function publishServerEdit(string $target, string $staged, string $expected, string $digest): array {
    clearstatcache(true, $target);
    $before = @lstat($target);
    if (!$before || ($before['mode'] & 0170000) !== 0100000 || realpath($target) !== $target) {
        return ['status' => 'conflict'];
    }
    $original = @fopen($target, 'rb');
    if ($original === false) {
        throw new \RuntimeException('Die Serverdatei kann nicht gelesen werden.');
    }
    try {
        if (!flock($original, LOCK_EX)) {
            throw new \RuntimeException('Die Serverdatei kann nicht zum Speichern gesperrt werden.');
        }
        $locked = fstat($original);
        $stillCurrent = static function () use ($original, $locked, $target): bool {
            clearstatcache(true, $target);
            $path = @lstat($target);
            $handle = fstat($original);
            return $locked && $path && $handle && realpath($target) === $target
                && editFileIdentity($locked) === editFileIdentity($path)
                && editFileIdentity($locked) === editFileIdentity($handle);
        };
        if (!$stillCurrent()) {
            return ['status' => 'conflict'];
        }
        $hash = hash_init('sha256');
        if (hash_update_stream($hash, $original) !== $locked['size'] || !$stillCurrent()) {
            return ['status' => 'conflict'];
        }
        $current = hash_final($hash);
        if (hash_equals($current, $digest)) {
            return ['status' => 'saved', 'sha256' => $digest];
        }
        if (!hash_equals($current, $expected)) {
            return ['status' => 'conflict'];
        }
        $copy = stat($staged);
        if (!$copy || ($copy['uid'] !== $locked['uid'] && !@chown($staged, $locked['uid']))
            || ($copy['gid'] !== $locked['gid'] && !@chgrp($staged, $locked['gid']))
            || !chmod($staged, $locked['mode'] & 0777)) {
            throw new \RuntimeException('Die Rechte der Serverdatei können nicht übernommen werden.');
        }
        if (!$stillCurrent()) {
            return ['status' => 'conflict'];
        }
        if (!rename($staged, $target)) {
            throw new \RuntimeException('Die Serverdatei kann nicht ersetzt werden.');
        }
        return ['status' => 'saved', 'sha256' => $digest];
    } finally {
        fclose($original);
    }
}

function editFromStdin(string $name, string $expected, string $digest): array {
    $directory = getcwd();
    if (!$directory || $name === '' || $name === '.' || $name === '..' || basename($name) !== $name) {
        throw new \RuntimeException('Ungültiger Zielpfad.');
    }
    $temporary = tempnam($directory, '.dirschl-transfer-');
    if ($temporary === false) {
        throw new \RuntimeException('Temporäre Serverdatei konnte nicht angelegt werden.');
    }
    try {
        if (dirname($temporary) !== $directory) {
            throw new \RuntimeException('Der Website-Ordner ist nicht beschreibbar.');
        }
        $file = fopen($temporary, 'wb');
        if ($file === false) {
            throw new \RuntimeException('Temporäre Serverdatei konnte nicht geöffnet werden.');
        }
        try {
            if (stream_copy_to_stream(STDIN, $file) === false || !fflush($file)) {
                throw new \RuntimeException('Die Übertragung ist unvollständig.');
            }
        } finally {
            fclose($file);
        }
        if (!hash_equals($digest, (string) hash_file('sha256', $temporary))) {
            throw new \RuntimeException('Die Prüfsumme der übertragenen Datei stimmt nicht.');
        }
        return publishServerEdit($directory . '/' . $name, $temporary, $expected, $digest);
    } finally {
        if (is_file($temporary)) {
            @unlink($temporary);
        }
    }
}
