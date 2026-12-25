<?php
// Database layer. The same SQL runs on SQLite and on MySQL / MariaDB: table names are written {like_this} and get the
// company's prefix (MySQL) or nothing (SQLite, one file per company, same format as the Windows app).
defined('EZ_ROOT') || exit;

final class Store
{
    private int $depth = 0;

    public function __construct(public PDO $pdo, public string $driver, public string $prefix = '')
    {
    }

    public static function sqlite(string $file): self
    {
        $pdo = new PDO('sqlite:' . $file, null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC, PDO::ATTR_TIMEOUT => 10]);
        $pdo->exec('PRAGMA foreign_keys=ON');
        return new self($pdo, 'sqlite');
    }

    public static function mysql(array $c): PDO
    {
        $host = trim((string)$c['host']);
        $dsn = str_starts_with($host, '/') ? "mysql:unix_socket=$host" : 'mysql:host=' . strtok($host, ':') . (($p = strtok(':')) ? ";port=$p" : '');
        $pdo = new PDO("$dsn;dbname={$c['name']};charset=utf8mb4", $c['user'], $c['pass'], [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC, PDO::ATTR_EMULATE_PREPARES => false, PDO::ATTR_TIMEOUT => 10]);
        $pdo->exec("SET SESSION sql_mode='STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION', NAMES utf8mb4 COLLATE utf8mb4_bin");
        return $pdo;
    }

    public function sql(string $sql): string
    {
        $sql = preg_replace('/\{(\w+)\}/', '`' . $this->prefix . '$1`', $sql);
        // MySQL text columns compare exactly, like SQLite (INV-1 is not inv-1); only NOCASE sorting and grouping ignores case
        return $this->driver === 'mysql' ? str_replace(' COLLATE NOCASE', ' COLLATE utf8mb4_unicode_520_ci', $sql) : $sql;
    }

    public function q(string $sql, array $args = []): PDOStatement
    {
        $st = $this->pdo->prepare($this->sql($sql));
        foreach (array_values($args) as $i => $v) {
            $st->bindValue($i + 1, is_float($v) ? json_encode($v) : $v,
                is_int($v) ? PDO::PARAM_INT : (is_null($v) ? PDO::PARAM_NULL : PDO::PARAM_STR));
        }
        $st->execute();
        return $st;
    }

    public function all(string $sql, array $args = []): array
    {
        return $this->q($sql, $args)->fetchAll();
    }

    public function row(string $sql, array $args = []): ?array
    {
        $st = $this->q($sql, $args);
        $r = $st->fetch();
        $st->closeCursor();
        return $r === false ? null : $r;
    }

    public function val(string $sql, array $args = []): mixed
    {
        $r = $this->row($sql, $args);
        return $r === null ? null : reset($r);
    }

    /** Insert a row. Columns that are not given get their default here, because MySQL text columns cannot have one. */
    public function insert(string $table, array $vals): int
    {
        foreach (EZ['tables'][$table]['columns'] as $col => $def) {
            if (!array_key_exists($col, $vals) && !$def['pk']) {
                $vals[$col] = $def['default'] === 'CURRENT_TIMESTAMP' ? now_utc() : $def['default'];
            }
        }
        $cols = implode(',', array_map(fn($c) => "`$c`", array_keys($vals)));
        $this->q("INSERT INTO {{$table}}($cols) VALUES(" . implode(',', array_fill(0, count($vals), '?')) . ')', $vals);
        return (int)$this->pdo->lastInsertId();
    }

    public function update(string $table, int $id, array $vals): void
    {
        $set = implode(',', array_map(fn($c) => "`$c`=?", array_keys($vals)));
        $this->q("UPDATE {{$table}} SET $set WHERE id=?", [...array_values($vals), $id]);
    }

    /** Run $fn in a transaction. Only one writer at a time, so two people can never get the same invoice number. */
    public function tx(callable $fn): mixed
    {
        if ($this->depth++ > 0) {
            try {
                return $fn();
            } finally {
                $this->depth--;
            }
        }
        $lock = 'ez_' . substr(md5($this->prefix . EZ_ROOT), 0, 20);
        try {
            if ($this->driver === 'mysql') {
                if ((int)$this->val('SELECT GET_LOCK(?, 15)', [$lock]) !== 1) {
                    throw new ApiError('The database is busy. Please try again.', 503);
                }
                $this->pdo->exec('START TRANSACTION');
            } else {
                $this->pdo->exec('BEGIN IMMEDIATE');
            }
            try {
                $r = $fn();
                $this->pdo->exec('COMMIT');
                return $r;
            } catch (Throwable $e) {
                $this->pdo->exec('ROLLBACK');
                throw $e;
            } finally {
                if ($this->driver === 'mysql') {
                    $this->val('SELECT RELEASE_LOCK(?)', [$lock]);
                }
            }
        } finally {
            $this->depth--;
        }
    }

    // ---------------------------------------------------------------- tables

    private const LONG = ['value', 'customer_snapshot', 'data'];
    private const TEXT = ['address', 'notes', 'details', 'description', 'terms', 'payment_info', 'note'];

    private function mysqlColumn(string $name, array $def): string
    {
        if ($def['pk'] && $def['type'] === 'INTEGER') {
            return "`$name` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY";
        }
        $type = match (true) {
            $def['type'] === 'INTEGER' => 'BIGINT',
            $def['type'] === 'REAL' => 'DOUBLE',
            in_array($name, self::LONG, true) => 'MEDIUMTEXT',
            in_array($name, self::TEXT, true) => 'TEXT',
            default => 'VARCHAR(191)',
        };
        return "`$name` $type" . ($def['notnull'] || $def['pk'] ? ' NOT NULL' : ' NULL') . ($def['unique'] ? ' UNIQUE' : '') . ($def['pk'] ? ' PRIMARY KEY' : '');
    }

    public function columns(string $table): array
    {
        if ($this->driver === 'sqlite') {
            return array_column($this->pdo->query("PRAGMA table_info(`$table`)")->fetchAll(), 'name');
        }
        try {
            return array_column($this->all("SHOW COLUMNS FROM {{$table}}"), 'Field');
        } catch (PDOException) {
            return [];
        }
    }

    /** Create missing tables and columns (new install, older backup, or after an update). */
    public function init(): void
    {
        if ($this->driver === 'sqlite') {
            $this->pdo->exec(EZ['schema']);
        }
        foreach (EZ['tables'] as $t => $info) {
            $have = $this->columns($t);
            if (!$have) {
                $lines = [];
                foreach ($info['columns'] as $c => $def) {
                    $lines[] = $this->mysqlColumn($c, $def);
                }
                foreach ($info['fks'] as $fk) {
                    $lines[] = "FOREIGN KEY (`{$fk['col']}`) REFERENCES {{$fk['table']}}(`id`)" . ($fk['cascade'] ? ' ON DELETE CASCADE' : '');
                }
                $this->pdo->exec($this->sql("CREATE TABLE {{$t}} (" . implode(', ', $lines) . ') ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'));
                continue;
            }
            foreach ($info['columns'] as $c => $def) {
                if (!in_array($c, $have, true)) {
                    $ddl = $this->driver === 'mysql' ? $this->mysqlColumn($c, $def)
                        : "`$c` {$def['type']}" . ($def['default'] === null || $def['default'] === 'CURRENT_TIMESTAMP' ? '' : ' DEFAULT ' . $this->pdo->quote((string)$def['default']));
                    $this->pdo->exec($this->sql("ALTER TABLE {{$t}} ADD COLUMN $ddl"));
                }
            }
        }
        $this->tx(function () {
            foreach ($this->all("SELECT id FROM {payments} WHERE COALESCE(receipt_no,'')='' ORDER BY date, id") as $r) {
                $this->update('payments', (int)$r['id'], ['receipt_no' => take_number($this, 'receipt')]);
            }
            $this->set(['web_schema' => EZ['version']]);
        });
    }

    public function get(): array
    {
        return array_column($this->all('SELECT `key`,`value` FROM {settings}'), 'value', 'key');
    }

    public function set(array $vals): void
    {
        foreach ($vals as $k => $v) {
            $this->q('REPLACE INTO {settings}(`key`,`value`) VALUES(?,?)', [(string)$k, is_bool($v) ? ($v ? '1' : '0') : (is_scalar($v) ? (string)$v : '')]);
        }
    }

    // ---------------------------------------------------------------- whole-company copy (backup, restore, delete)

    /** Write everything to $file as a normal Eazy Invoice data file (.db); the Windows app can open it too. */
    public function export(string $file, ?string $source = null): void
    {
        @unlink($file);
        if ($this->driver === 'sqlite') {
            $this->pdo->exec('BEGIN IMMEDIATE');  // nobody writes while the file is copied
            try {
                if (!copy($source, $file)) {
                    throw new ApiError('Could not write the backup. The hosting space may be full.', 500);
                }
            } finally {
                $this->pdo->exec('ROLLBACK');
            }
            return;
        }
        if (!extension_loaded('pdo_sqlite')) {
            throw new ApiError('Backups need the PHP extension "pdo_sqlite". Turn it on in your hosting control panel.', 500);
        }
        $out = self::sqlite($file);
        $out->pdo->exec('PRAGMA foreign_keys=OFF');
        $out->pdo->exec(EZ['schema']);
        $this->tx(fn() => $out->tx(function () use ($out) {
            foreach (array_keys(EZ['tables']) as $t) {
                self::copyRows($this, $out, $t);
            }
        }));
    }

    /** Fill this (empty) MySQL company from a data file. */
    public function import(string $file): void
    {
        $in = self::sqlite($file);
        $in->init();  // bring an older file up to the current table layout first
        $this->pdo->exec('SET FOREIGN_KEY_CHECKS=0');
        try {
            $this->tx(function () use ($in) {
                foreach (array_keys(EZ['tables']) as $t) {
                    $this->q("DELETE FROM {{$t}}");
                    self::copyRows($in, $this, $t);
                }
            });
        } finally {
            $this->pdo->exec('SET FOREIGN_KEY_CHECKS=1');
        }
    }

    private static function copyRows(Store $from, Store $to, string $t): void
    {
        $defs = EZ['tables'][$t]['columns'];
        $cols = array_keys($defs);
        $list = implode(',', array_map(fn($c) => "`$c`", $cols));
        $ins = $to->pdo->prepare($to->sql("INSERT INTO {{$t}}($list) VALUES(" . implode(',', array_fill(0, count($cols), '?')) . ')'));
        foreach ($from->q("SELECT $list FROM {{$t}}") as $r) {
            $row = [];
            foreach ($cols as $c) {
                $v = $r[$c];
                if ($v !== null && $defs[$c]['type'] === 'INTEGER') {
                    $v = (int)$v;
                } elseif ($v !== null && $defs[$c]['type'] === 'REAL') {
                    $v = (float)$v;
                } elseif ($v !== null && $to->driver === 'mysql' && !in_array($c, self::LONG, true) && !in_array($c, self::TEXT, true)) {
                    $v = mb_substr((string)$v, 0, 191);
                }
                $row[] = $v;
            }
            $ins->execute($row);
        }
    }

    public function drop(): void
    {
        $this->pdo->exec('SET FOREIGN_KEY_CHECKS=0');
        foreach (array_keys(EZ['tables']) as $t) {
            $this->pdo->exec($this->sql("DROP TABLE IF EXISTS {{$t}}"));
        }
        $this->pdo->exec('SET FOREIGN_KEY_CHECKS=1');
    }
}
