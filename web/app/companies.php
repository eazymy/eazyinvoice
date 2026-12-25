<?php
// Companies, settings and backups. Everything lives in data/<random name>/: the name cannot be guessed, so the files stay
// private even on hosting that ignores .htaccess (nginx).
defined('EZ_ROOT') || exit;

const APP_WIDE_KEYS = ['lang', 'update_check'];

function store_dir(string $sub = ''): string
{
    return EZ_ROOT . '/data/' . $GLOBALS['cfg']['store'] . ($sub === '' ? '' : "/$sub");
}

function make_dir(string $d): string
{
    if (!is_dir($d) && !@mkdir($d, 0755, true) && !is_dir($d)) {
        throw new ApiError('The "data" folder is not writable. Check its permissions in your hosting file manager.', 500);
    }
    return $d;
}

function valid_cid(mixed $cid): bool
{
    return is_string($cid) && ($cid === 'main' || preg_match('/^c[0-9a-f]{8}$/D', $cid));
}

function company_file(string $cid): string
{
    return store_dir("companies/$cid/eazy_invoice.db");
}

/** The database of one company. */
function open_company(string $cid, bool $create = false): Store
{
    static $open = [], $pdo = null;
    global $cfg;
    if ($cid === '') {  // forget open connections (before files are moved)
        $open = [];
        return Store::sqlite(':memory:');
    }
    if (isset($open[$cid])) {
        return $open[$cid];
    }
    make_dir(store_dir("companies/$cid/backups"));
    if ($cfg['driver'] === 'mysql') {
        $pdo ??= Store::mysql($cfg['mysql']);
        $st = new Store($pdo, 'mysql', $cfg['mysql']['prefix'] . $cid . '_');
    } else {
        $st = Store::sqlite(company_file($cid));
    }
    try {
        $v = $create ? null : $st->val('SELECT `value` FROM {settings} WHERE `key`=?', ['web_schema']);
    } catch (PDOException) {
        $v = null;
    }
    if ($v !== EZ['version']) {
        $st->init();
    }
    return $open[$cid] = $st;
}

function load_registry(): array
{
    $r = json_decode((string)@file_get_contents(store_dir('companies.json')), true) ?: [];
    $order = array_values(array_unique(array_filter($r['order'] ?? [], 'valid_cid'))) ?: ['main'];
    return ['order' => $order, 'active' => in_array($r['active'] ?? '', $order, true) ? $r['active'] : $order[0]];
}

function save_registry(array $reg): void
{
    write_file(store_dir('companies.json'), json_encode($reg));
}

/** Company open in this browser (each browser can have another one open). */
function current_company(?string $set = null, bool $remember = true): string
{
    static $cid = null;
    if ($set !== null) {
        $cid = $set;
        $remember && send_cookie('ez_company', $set, time() + 86400 * 365);
    }
    if ($cid === null) {
        $reg = load_registry();
        $want = $_COOKIE['ez_company'] ?? '';
        $cid = in_array($want, $reg['order'], true) ? $want : $reg['active'];
    }
    return $cid;
}

function db(): Store
{
    return open_company(current_company());
}

function settings(): array
{
    return db()->get() + EZ['settings'];
}

function put_settings(array $vals): void
{
    db()->tx(fn() => db()->set($vals));
    $shared = array_intersect_key($vals, array_flip(APP_WIDE_KEYS));
    if ($shared) {
        foreach (load_registry()['order'] as $cid) {
            if ($cid !== current_company()) {
                open_company($cid)->set($shared);
            }
        }
    }
}

function company_info(string $cid): array
{
    $db = open_company($cid);
    $s = $db->get();
    $out = ['id' => $cid, 'name' => $s['company_name'] ?? '', 'logo' => $s['logo'] ?? '', 'currency' => $s['currency'] ?? 'MYR',
        'onboarded' => ($s['onboarded'] ?? '') === '1', 'has_password' => false, 'active' => $cid === current_company()];
    if ($out['active'] || !$out['onboarded']) {
        $out['empty'] = !$db->row('SELECT id FROM {invoices} LIMIT 1') && !$db->row('SELECT id FROM {customers} LIMIT 1');
    }
    return $out;
}

function remove_tree(string $d): void
{
    if (!is_dir($d) || !str_starts_with($d, store_dir() . '/')) {
        return;
    }
    foreach (array_diff(scandir($d), ['.', '..']) as $f) {
        is_dir("$d/$f") && !is_link("$d/$f") ? remove_tree("$d/$f") : @unlink("$d/$f");
    }
    @rmdir($d);
}

/** Remove a company's own files / tables (its data was exported before, or it is empty). */
function erase_company(string $cid): void
{
    if ($GLOBALS['cfg']['driver'] === 'mysql') {
        open_company($cid)->drop();
    }
    open_company('');
    remove_tree(store_dir("companies/$cid"));
}

function drop_unfinished_company(string $cid): void
{
    $reg = load_registry();
    if (count($reg['order']) < 2 || !in_array($cid, $reg['order'], true)) {
        return;
    }
    $info = company_info($cid);
    if ($info['onboarded'] || !($info['empty'] ?? false)) {
        return;
    }
    $reg['order'] = array_values(array_diff($reg['order'], [$cid]));
    save_registry($reg);
    erase_company($cid);
}

function api_companies_list(): array
{
    return ['active' => current_company(), 'companies' => array_map('company_info', load_registry()['order'])];
}

function api_company_switch(): array
{
    $cid = (string)(body()['id'] ?? '');
    $reg = load_registry();
    if (!in_array($cid, $reg['order'], true)) {
        throw new ApiError('That company was not found.', 404);
    }
    $prev = current_company();
    $reg['active'] = $cid;
    save_registry($reg);
    current_company($cid);
    if ($prev !== $cid) {
        drop_unfinished_company($prev);
    }
    return ['ok' => true, 'active' => $cid];
}

function new_company(): string
{
    $shared = array_intersect_key(settings(), array_flip(APP_WIDE_KEYS));
    $cid = 'c' . bin2hex(random_bytes(4));
    open_company($cid, true)->set($shared);
    return $cid;
}

function api_company_create(): array
{
    $prev = current_company();
    $cid = new_company();
    $reg = load_registry();
    $reg['order'][] = $cid;
    $reg['active'] = $cid;
    save_registry($reg);
    current_company($cid);
    drop_unfinished_company($prev);
    return ['ok' => true, 'id' => $cid, 'previous' => $prev];
}

/** Keep a copy of the company in deleted-companies/ (nothing is erased for good), then remove it from the list. */
function archive_company(string $cid): void
{
    $name = company_info($cid)['name'];
    $safe = mb_substr(trim(preg_replace('#[<>:"/\\\\|?*\x00-\x1f]+#u', '', $name), ' .'), 0, 60) ?: $cid;
    $base = store_dir('deleted-companies') . "/$safe " . date('Y-m-d His');
    $dest = $base;
    for ($n = 2; file_exists($dest); $n++) {
        $dest = "$base ($n)";
    }
    make_dir($dest);
    open_company($cid)->export("$dest/eazy_invoice.db", company_file($cid));
    if (!is_file("$dest/eazy_invoice.db") || !is_ours("$dest/eazy_invoice.db")[0]) {
        throw new ApiError('Could not keep a copy of this company, so nothing was deleted.', 500);
    }
    @rename(store_dir("companies/$cid/backups"), "$dest/backups");
    erase_company($cid);
}

function api_company_delete(string $cid): array
{
    $reg = load_registry();
    if (!in_array($cid, $reg['order'], true)) {
        throw new ApiError('That company was not found.', 404);
    }
    $info = company_info($cid);
    if ($info['onboarded'] && str($body = body(), 'name') !== trim($info['name'])) {
        throw new ApiError('The company name does not match. Type it exactly as shown.');
    }
    $open = $cid === current_company();
    if ($open) {
        $next = null;
        foreach ($reg['order'] as $o) {
            if ($o !== $cid && company_info($o)['onboarded']) {
                $next = $o;
                break;
            }
        }
        if ($next === null) {
            $reg['order'][] = $next = new_company();
        }
        current_company($next);
    }
    archive_company($cid);
    $reg['order'] = array_values(array_diff($reg['order'], [$cid]));
    $reg['active'] = current_company();
    save_registry($reg);
    return ['ok' => true, 'was_open' => $open, 'active' => current_company()];
}

function api_reset(): array
{
    if (strtoupper(str(body(), 'confirm')) !== 'RESET') {
        throw new ApiError('Type RESET to confirm.');
    }
    $lang = settings()['lang'];
    $order = load_registry()['order'];
    foreach ($order as $cid) {
        archive_company($cid);
    }
    save_registry(['order' => ['main'], 'active' => 'main']);
    current_company('main');
    open_company('main', true)->set(['lang' => $lang]);
    return ['ok' => true, 'moved' => count($order)];
}

/** [is an Eazy Invoice data file, set up] */
function is_ours(string $file): array
{
    if (@file_get_contents($file, false, null, 0, 16) !== "SQLite format 3\0" || !extension_loaded('pdo_sqlite')) {
        return [false, false];
    }
    try {
        $db = Store::sqlite($file);
        $t = array_column($db->all("SELECT name FROM sqlite_master WHERE type='table'"), 'name');
        if (array_diff(['settings', 'invoices', 'customers', 'invoice_items'], $t)) {
            return [false, false];
        }
        return [true, ($db->get()['onboarded'] ?? '') === '1'];
    } catch (PDOException) {
        return [false, false];
    }
}

function found_data(): array
{
    $out = [];
    foreach (glob(store_dir('deleted-companies') . '/*/eazy_invoice.db') ?: [] as $f) {
        if (!is_ours($f)[1]) {
            continue;
        }
        $db = Store::sqlite($f);
        $s = $db->get();
        $d = dirname($f);
        $out[] = ['folder' => basename($d), 'name' => ($s['company_name'] ?? '') ?: basename($d), 'currency' => $s['currency'] ?? '',
            'invoices' => (int)$db->val('SELECT COUNT(*) FROM {invoices}'), 'customers' => (int)$db->val('SELECT COUNT(*) FROM {customers}'),
            'has_password' => false, 'date' => date('Y-m-d', filemtime($d)), 't' => filemtime($d)];
    }
    usort($out, fn($a, $b) => $b['t'] <=> $a['t']);
    return $out;
}

/** Replace the open company's data with a checked data file. */
function load_data_file(string $file): void
{
    $cid = current_company();
    if ($GLOBALS['cfg']['driver'] === 'mysql') {
        db()->import($file);
    } else {
        open_company('');
        $to = company_file($cid);
        if (!copy($file, "$to.new") || !rename("$to.new", $to)) {
            throw new ApiError('Could not write the data file. The hosting space may be full.', 500);
        }
    }
    open_company('');
    // the web version has one password for the whole site, so a company's own lock is taken off
    open_company($cid, true)->set(['password_hash' => '', 'password_salt' => '']);
}

function api_found_import(): array
{
    $folder = (string)(body()['folder'] ?? '');
    if (!in_array($folder, array_column(found_data(), 'folder'), true)) {
        throw new ApiError('That data was not found.', 404);
    }
    $info = company_info(current_company());
    if ($info['onboarded'] || !($info['empty'] ?? true)) {
        throw new ApiError('Data can only be brought back into a new, empty company.');
    }
    $src = store_dir('deleted-companies') . "/$folder";
    load_data_file("$src/eazy_invoice.db");
    $to = store_dir('companies/' . current_company() . '/backups');
    foreach (glob("$src/backups/*.db") ?: [] as $f) {
        file_exists("$to/" . basename($f)) || @rename($f, "$to/" . basename($f));
    }
    remove_tree($src);
    return ['ok' => true, 'company_name' => settings()['company_name'], 'locked' => false];
}

function backup_company(string $cid, string $label): string
{
    $file = make_dir(store_dir("companies/$cid/backups")) . "/$label.db";
    open_company($cid)->export("$file.tmp", company_file($cid));
    rename("$file.tmp", $file);
    return $file;
}

/** One dated copy per day of use, last 14 kept. */
function auto_backup(): void
{
    $cid = current_company();
    $dir = store_dir("companies/$cid/backups");
    if (is_file("$dir/auto-" . date('Y-m-d') . '.db') || (settings()['onboarded'] ?? '') !== '1') {
        return;
    }
    backup_company($cid, 'auto-' . date('Y-m-d'));
    foreach (array_slice(glob("$dir/auto-*.db") ?: [], 0, -14) as $old) {
        @unlink($old);
    }
}

function api_backup(): void
{
    $tmp = tempnam(store_dir(), 'bak');
    try {
        db()->export($tmp, company_file(current_company()));
        send_bytes(file_get_contents($tmp), 'application/octet-stream', 'eazy-invoice-backup-' . date('Ymd-Hi') . '.db');
    } finally {
        @unlink($tmp);
    }
}

function api_restore(): array
{
    $len = (int)($_SERVER['CONTENT_LENGTH'] ?? 0);
    if ($len <= 0) {
        throw new ApiError('Choose a backup file.');
    }
    $tmp = tempnam(store_dir(), 'up');
    try {
        $in = fopen('php://input', 'rb');
        $out = fopen($tmp, 'wb');
        $got = stream_copy_to_stream($in, $out);
        fclose($out);
        if ($got !== $len) {
            throw new ApiError('The upload did not arrive completely. Your hosting may limit the file size (upload limit / post_max_size).');
        }
        if (!is_ours($tmp)[0]) {
            throw new ApiError('This is not an Eazy Invoice data file. Choose a backup (.db) made by Eazy Invoice (or Tommy Invoice).');
        }
        if (settings()['onboarded'] === '1') {
            backup_company(current_company(), 'before-restore-' . date('Ymd-His'));
        }
        load_data_file($tmp);
    } finally {
        @unlink($tmp);
    }
    return ['ok' => true, 'company_name' => settings()['company_name']];
}
