<?php

namespace DirschlBackup;

use mysqli;
use RuntimeException;

final class Export {
    private const NOTICE = "-- DIRSCHL Backup SQL v1\n";

    public function __construct(private mysqli $db, private string $prefix) {
        if ($prefix === '') {
            throw new RuntimeException('WordPress-Tabellenpräfix fehlt.');
        }
    }

    private static function identifier(string $name): string {
        return '`' . str_replace('`', '``', $name) . '`';
    }

    private function query(string $sql, int $mode = MYSQLI_STORE_RESULT) {
        $result = $this->db->query($sql, $mode);
        if ($result === false) {
            throw new RuntimeException('Datenbankabfrage fehlgeschlagen.');
        }
        return $result;
    }

    private function tables(): array {
        $tables = [];
        $result = $this->query('SHOW FULL TABLES');
        while ($row = $result->fetch_row()) {
            if (!str_starts_with($row[0], $this->prefix)) {
                continue;
            }
            if ($row[1] !== 'BASE TABLE') {
                throw new RuntimeException('Der gewählte WordPress-Bestand enthält Datenbank-Views. Dafür ist ein nativer SQL-Export erforderlich.');
            }
            $tables[$row[0]] = '';
        }
        $result->free();

        $result = $this->query('SHOW TABLE STATUS');
        while ($row = $result->fetch_assoc()) {
            if (array_key_exists($row['Name'], $tables)) {
                $tables[$row['Name']] = (string) $row['Engine'];
            }
        }
        $result->free();
        if (!$tables || in_array('', $tables, true)) {
            throw new RuntimeException('Die WordPress-Tabellen konnten nicht eindeutig ermittelt werden.');
        }
        return $tables;
    }

    private function requiresReadLock(array $tables): bool {
        return (bool) array_filter($tables, static fn($engine) => strcasecmp($engine, 'InnoDB') !== 0);
    }

    public function probe(): array {
        $tables = $this->tables();
        return ['protocol' => 1, 'tables' => count($tables), 'readLock' => $this->requiresReadLock($tables)];
    }

    private static function literal(?string $value, string $kind): string {
        if ($value === null) {
            return 'NULL';
        }
        if ($kind === 'bit') {
            if (!ctype_digit($value)) {
                throw new RuntimeException('Ein BIT-Wert konnte nicht eindeutig gespeichert werden.');
            }
            return $value;
        }
        return ($kind === 'binary' ? '' : '_utf8mb4 ') . "X'" . bin2hex($value) . "'";
    }

    private function writeTable(callable $write, string $name): void {
        $table = self::identifier($name);
        $schema = $this->query("SHOW CREATE TABLE $table");
        $create = $schema->fetch_row()[1] ?? '';
        $schema->free();
        if ($create === '') {
            throw new RuntimeException('Ein Tabellenschema konnte nicht gelesen werden.');
        }
        $write("DROP TABLE IF EXISTS $table;\n$create;\n");

        $columns = [];
        $select = [];
        $kinds = [];
        $definitions = $this->query("SHOW FULL COLUMNS FROM $table");
        while ($column = $definitions->fetch_assoc()) {
            if (preg_match('/\b(?:VIRTUAL|STORED|PERSISTENT)\b/i', (string) $column['Extra'])) {
                continue;
            }
            $type = (string) $column['Type'];
            if (preg_match('/^(?:geometry|geography|point|multipoint|linestring|multilinestring|polygon|multipolygon|geometrycollection)\b/i', $type)) {
                throw new RuntimeException('Eine WordPress-Tabelle enthält räumliche Datentypen. Dafür ist ein nativer SQL-Export erforderlich.');
            }
            $columnName = self::identifier($column['Field']);
            $isBit = (bool) preg_match('/^bit\b/i', $type);
            $columns[] = $columnName;
            $select[] = $isBit ? "CAST($columnName AS UNSIGNED)" : $columnName;
            $kinds[] = $isBit ? 'bit' : (preg_match('/^(?:binary|varbinary|(?:tiny|medium|long)?blob)\b/i', $type) ? 'binary' : 'text');
        }
        $definitions->free();
        if (!$columns) {
            throw new RuntimeException('Eine WordPress-Tabelle hat keine exportierbaren Spalten.');
        }

        $names = implode(', ', $columns);
        $selection = implode(', ', $select);
        $values = $this->query("SELECT $selection FROM $table", MYSQLI_USE_RESULT);
        try {
            $insert = "INSERT INTO $table ($names) VALUES\n";
            $batch = [];
            $batchBytes = 0;
            while ($row = $values->fetch_row()) {
                $encoded = [];
                foreach ($row as $index => $value) {
                    $encoded[] = self::literal($value, $kinds[$index]);
                }
                $tuple = '(' . implode(',', $encoded) . ')';
                if ($batch && ($batchBytes + strlen($tuple) > 262144 || count($batch) >= 500)) {
                    $write($insert . implode(",\n", $batch) . ";\n");
                    $batch = [];
                    $batchBytes = 0;
                }
                $batch[] = $tuple;
                $batchBytes += strlen($tuple);
            }
            if ($this->db->errno) {
                throw new RuntimeException('Der Datenbankserver hat die Tabellenübertragung unterbrochen.');
            }
            if ($batch) {
                $write($insert . implode(",\n", $batch) . ";\n");
            }
        } finally {
            $values->free();
        }
    }

    public function toStream($stream): void {
        $this->writeExport(static function (string $text) use ($stream): void {
            if (fwrite($stream, $text) !== strlen($text)) {
                throw new RuntimeException('Die temporäre SQL-Datei konnte nicht vollständig geschrieben werden.');
            }
        });
    }

    public function writeExport(callable $write, bool $allowReadLock = true): void {
        $tables = $this->tables();
        $triggers = $this->query('SHOW TRIGGERS');
        try {
            while ($trigger = $triggers->fetch_assoc()) {
                if (isset($tables[$trigger['Table']])) {
                    throw new RuntimeException('Der WordPress-Bestand enthält Datenbank-Trigger. Dafür ist ein nativer SQL-Export erforderlich.');
                }
            }
        } finally {
            $triggers->free();
        }

        $mixed = $this->requiresReadLock($tables);
        if ($mixed && !$allowReadLock) {
            throw new RuntimeException('Der gestreamte SQL-Export setzt InnoDB-Tabellen voraus.');
        }
        $this->query('SET SESSION lock_wait_timeout = 12');
        if (!$this->db->set_charset('utf8mb4')) {
            throw new RuntimeException('Die Datenbank unterstützt die erforderliche UTF-8-Verbindung nicht.');
        }
        $timeZone = $this->query('SELECT @@SESSION.time_zone');
        $previousTimeZone = $timeZone->fetch_row()[0];
        $timeZone->free();
        $this->query("SET SESSION TIME_ZONE = '+00:00'");
        try {
            if ($mixed) {
                $locks = array_map(static fn($name) => self::identifier($name) . ' READ', array_keys($tables));
                $this->query('LOCK TABLES ' . implode(', ', $locks));
            } else {
                $this->query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ');
                $this->query('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY');
            }
            try {
                $write(self::NOTICE . "SET NAMES utf8mb4;\n"
                    . "SET @dirschl_old_mode = @@SQL_MODE, @dirschl_old_fk = @@FOREIGN_KEY_CHECKS, @dirschl_old_tz = @@TIME_ZONE;\n"
                    . "SET SQL_MODE = 'NO_AUTO_VALUE_ON_ZERO', FOREIGN_KEY_CHECKS = 0, TIME_ZONE = '+00:00';\n");
                foreach (array_keys($tables) as $table) {
                    $this->writeTable($write, $table);
                }
                if ($tables !== $this->tables()) {
                    throw new RuntimeException('Die WordPress-Tabellen haben sich während des Exports geändert.');
                }
                $write("SET SQL_MODE = @dirschl_old_mode, FOREIGN_KEY_CHECKS = @dirschl_old_fk, TIME_ZONE = @dirschl_old_tz;\n"
                    . "-- DIRSCHL Backup SQL Ende\n");
            } finally {
                $this->query($mixed ? 'UNLOCK TABLES' : 'ROLLBACK');
            }
        } finally {
            $this->query("SET SESSION TIME_ZONE = '" . $this->db->real_escape_string($previousTimeZone) . "'");
        }
    }
}
