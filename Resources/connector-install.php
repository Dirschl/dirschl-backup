<?php

function connectorInstallDigest(string $path): ?string {
    clearstatcache(true, $path);
    $info = @lstat($path);
    if ($info === false) {
        return null;
    }
    if (($info['mode'] & 0170000) !== 0100000 || ($digest = @hash_file('sha256', $path)) === false) {
        throw new \RuntimeException('Die Connector-Datei ist keine lesbare reguläre Datei.');
    }
    return $digest;
}

function connectorInstall(string $action, string $final, string $staged, string $previous, string $expected, string $digest): array {
    switch ($action) {
        case 'inspect':
            return ['digest' => connectorInstallDigest($final)];
        case 'stage':
            $file = @fopen($staged, 'xb');
            if ($file === false) {
                throw new \RuntimeException('Die temporäre Connector-Datei konnte nicht angelegt werden.');
            }
            $complete = false;
            try {
                $copied = stream_copy_to_stream(STDIN, $file);
                $flushed = fflush($file);
                $complete = $copied !== false && $flushed && connectorInstallDigest($staged) === $digest
                    && chmod($staged, 0644);
            } finally {
                fclose($file);
                if (!$complete) {
                    @unlink($staged);
                }
            }
            if (!$complete) {
                throw new \RuntimeException('Die Connector-Datei wurde unvollständig übertragen.');
            }
            return [];
        case 'publish':
            if (connectorInstallDigest($staged) !== $digest || connectorInstallDigest($final) !== ($expected ?: null)) {
                throw new \RuntimeException('Der Connector wurde zwischenzeitlich geändert. Bitte erneut prüfen.');
            }
            if ($expected === '') {
                if (!@link($staged, $final)) {
                    throw new \RuntimeException('Der Connector konnte nicht ohne Überschreiben abgelegt werden.');
                }
                return [];
            }
            if (!@link($final, $previous)) {
                throw new \RuntimeException('Die bisherige Connector-Datei konnte nicht für die Rücknahme gesichert werden.');
            }
            try {
                if (connectorInstallDigest($previous) !== $expected
                    || publishServerEdit($final, $staged, $expected, $digest)['status'] !== 'saved') {
                    throw new \RuntimeException('Der Connector wurde zwischenzeitlich geändert. Bitte erneut prüfen.');
                }
            } catch (\Throwable $error) {
                @unlink($previous);
                throw $error;
            }
            return [];
        case 'rollback':
            if ($expected !== '') {
                if (connectorInstallDigest($previous) !== $expected
                    || publishServerEdit($final, $previous, $digest, $expected)['status'] !== 'saved') {
                    throw new \RuntimeException('Die bisherige Connector-Datei konnte nicht automatisch zurückgelegt werden.');
                }
                return [];
            }
            $source = @lstat($staged);
            $target = @lstat($final);
            if ($source && $target && $source['ino'] === $target['ino'] && $source['dev'] === $target['dev']
                && connectorInstallDigest($final) === $digest) {
                if (!@unlink($final)) {
                    throw new \RuntimeException('Die neue Connector-Datei konnte nicht zurückgenommen werden.');
                }
            }
            return [];
        case 'cleanup':
            @unlink($staged);
            if ($expected === 'discard') {
                @unlink($previous);
            }
            return [];
    }
    throw new \RuntimeException('Unbekannter Installationsschritt.');
}

try {
    $directory = getcwd();
    if ($directory === false || $directory === '/') {
        throw new \RuntimeException('Der Website-Ordner ist nicht verfügbar.');
    }
    foreach (array_slice($argv, 2, 3) as $name) {
        if (!preg_match('/\Adirschl-backup-[a-f0-9]{32}(?:-[a-f0-9]{24})?\.php\z/', $name)) {
            throw new \RuntimeException('Ungültiger Connector-Dateiname.');
        }
    }
    echo json_encode(connectorInstall($argv[1], $directory . '/' . $argv[2], $directory . '/' . $argv[3],
        $directory . '/' . $argv[4], $argv[5], $argv[6]));
} catch (\Throwable $error) {
    fwrite(STDERR, $error->getMessage() . PHP_EOL);
    exit(1);
}
