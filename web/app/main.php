<?php
// Start-up, login and routing. All requests come through index.php as ?r=/api/… so no rewrite rules are needed.
defined('EZ_ROOT') || exit;

if (!is_file(__DIR__ . '/data.php')) {
    header('Content-Type: text/html; charset=utf-8');
    exit('This is the source code. Download <b>eazy-invoice-web.zip</b> from <a href="https://github.com/eazymy/eazyinvoice/releases/latest">the latest release</a> and upload that instead.');
}
define('EZ', require __DIR__ . '/data.php');
foreach (['db', 'companies', 'api', 'docs', 'pdf', 'mail', 'update', 'setup', 'crater', 'jobs', 'online'] as $f) {
    require __DIR__ . "/$f.php";
}

const LOGIN_DAYS = 30;
const MIN_PASSWORD = 8;

/** An error whose message is shown to the user. */
final class ApiError extends Exception
{
    public function __construct(string $msg, public int $status = 400)
    {
        parent::__construct($msg);
    }
}

// ------------------------------------------------------------------ files

function write_file(string $file, string $data): void
{
    $tmp = $file . '.' . bin2hex(random_bytes(4)) . '.new';
    if (@file_put_contents($tmp, $data) !== strlen($data) || !@rename($tmp, $file)) {
        @unlink($tmp);
        throw new ApiError('The "data" folder is not writable. Check its permissions in your hosting file manager.', 500);
    }
}

function save_config(array $c): void
{
    $f = EZ_ROOT . '/data/config.php';
    write_file($f, "<?php\n// Eazy Invoice settings of this installation. Keep this file private and do not delete it.\nreturn " . var_export($c, true) . ";\n");
    function_exists('opcache_invalidate') && @opcache_invalidate($f, true);
    $GLOBALS['cfg'] = $c;
}

// ------------------------------------------------------------------ answers

function send_headers(string $type, int $code = 200): void
{
    http_response_code($code);
    header("Content-Type: $type");
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    header('X-Frame-Options: SAMEORIGIN');
    header('Referrer-Policy: no-referrer');
    header('X-Robots-Tag: noindex, nofollow');
    header("Content-Security-Policy: default-src 'self' 'unsafe-inline' data: blob:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'");
}

function send_json(mixed $x, int $code = 200): void
{
    send_headers('application/json; charset=utf-8', $code);
    echo json_encode($x, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
}

function send_bytes(string $data, string $type, string $name, bool $inline = false): void
{
    send_headers($type);
    $ascii = preg_replace('/[^A-Za-z0-9._ -]+/', '_', $name);
    header('Content-Disposition: ' . ($inline ? 'inline' : 'attachment') . "; filename=\"$ascii\"; filename*=UTF-8''" . rawurlencode($name));
    header('Content-Length: ' . strlen($data));
    echo $data;
}

/** The JSON sent with the request. */
function body(): array
{
    static $b = null;
    if ($b === null) {
        $raw = file_get_contents('php://input');
        if ($raw === '' && (int)($_SERVER['CONTENT_LENGTH'] ?? 0) > 0) {
            throw new ApiError('Request too large.', 413);
        }
        $b = $raw === '' ? [] : json_decode($raw, true);
        if (!is_array($b)) {
            $b = null;
            throw new ApiError('Invalid request.');
        }
    }
    return $b;
}

// ------------------------------------------------------------------ login

function is_https(): bool
{
    return ($_SERVER['HTTPS'] ?? '') !== '' && strtolower($_SERVER['HTTPS']) !== 'off' || strtolower($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '') === 'https';
}

function send_cookie(string $name, string $value, int $expires): void
{
    setcookie($name, $value, ['expires' => $expires, 'path' => rtrim(str_replace('\\', '/', dirname($_SERVER['SCRIPT_NAME'])), '/') . '/',
        'secure' => is_https(), 'httponly' => true, 'samesite' => 'Strict']);
}

/** Changing the password changes the signature, so every other browser is logged out. */
function sign(string $x): string
{
    global $cfg;
    return hash_hmac('sha256', $x, $cfg['secret'] . $cfg['password_hash']);
}

function log_in(): void
{
    $exp = time() + 86400 * LOGIN_DAYS;
    send_cookie('ez_login', "$exp." . sign("login $exp"), $exp);
}

function logged_in(): bool
{
    [$exp, $sig] = explode('.', ($_COOKIE['ez_login'] ?? '') . '.') + ['', ''];
    return ctype_digit($exp) && (int)$exp > time() && hash_equals(sign("login $exp"), $sig);
}

/** Before 2.5 there was only a password: those sites log in as admin until the owner picks a name. */
function username(): string
{
    return ($GLOBALS['cfg']['username'] ?? '') ?: 'admin';
}

function right_username(string $u): bool
{
    $u = mb_strtolower(trim($u));  // eazy-invoice: the name that browsers saved with the password before 2.5
    return $u === mb_strtolower(username()) || ($u === 'eazy-invoice' && empty($GLOBALS['cfg']['username']));
}

function valid_username(string $u): bool
{
    return (bool)preg_match('/^[\p{L}\p{N}._@+-]{1,60}$/Du', $u);
}

/** Count wrong passwords: 10 per visitor (50 per network address, which can be a proxy) in 15 minutes. */
function login_attempt(string $password, ?string $username = null): bool
{
    global $cfg;
    $ip = $_SERVER['REMOTE_ADDR'] ?? '';
    $keys = [hash('sha256', $cfg['secret'] . $ip) => 50, hash('sha256', $cfg['secret'] . $ip . '|' . ($_SERVER['HTTP_CF_CONNECTING_IP'] ?? '')) => 10];
    $f = fopen(store_dir('login-attempts.json'), 'c+b');
    flock($f, LOCK_EX);
    try {
        $log = array_filter(array_map(fn($l) => array_values(array_filter((array)$l, fn($t) => $t > time() - 900)),
            json_decode((string)stream_get_contents($f), true) ?: []));
        foreach ($keys as $k => $max) {
            if (count($log[$k] ?? []) >= $max) {
                throw new ApiError('Too many wrong passwords. Please wait 15 minutes and try again.', 429);
            }
        }
        $ok = password_verify($password, $cfg['password_hash']) && ($username === null || right_username($username));
        foreach (array_keys($keys) as $k) {
            if ($ok) {
                unset($log[$k]);
            } else {
                $log[$k][] = time();
            }
        }
        rewind($f);
        ftruncate($f, 0);
        fwrite($f, json_encode($log));
    } finally {
        fclose($f);
    }
    return $ok;
}

function new_password_hash(string $p): string
{
    if (mb_strlen($p) < MIN_PASSWORD) {
        throw new ApiError('Use at least 8 characters.');
    }
    return password_hash($p, PASSWORD_DEFAULT);
}

/** data/reset-password.txt, created by the owner in the hosting file manager, allows a new password for one hour. */
function can_reset(): bool
{
    $f = EZ_ROOT . '/data/reset-password.txt';
    return is_file($f) && filemtime($f) > time() - 3600;
}

function public_api(string $path, string $method): bool
{
    global $cfg;
    if ($path === '/api/status') {
        $in = logged_in();
        $out = ['onboarded' => true, 'locked' => !$in, 'lang' => $cfg['lang'], 'accent' => '#035e57', 'can_reset' => !$in && can_reset()];
        if (!$in && ($out['can_reset'] || empty($cfg['username']))) {
            $out['username'] = username();
        }
        if ($in) {
            $s = settings();
            try {
                auto_backup();
                remember_site();
            } catch (Throwable $e) {
                error_log("Eazy Invoice daily backup: $e");
            }
            $upd = is_file(store_dir('just-updated')) && @unlink(store_dir('just-updated'));
            $out = ['onboarded' => $s['onboarded'] === '1', 'company' => current_company(), 'companies' => count(load_registry()['order']),
                'can_shortcut' => false, 'company_name' => $s['company_name'], 'logo' => $s['logo'], 'accent' => $s['accent'],
                'version' => EZ['version'], 'lang' => $s['lang'] ?: 'en', 'migrated' => false, 'updated' => $upd] + $out;
        }
        send_json($out);
    } elseif ($path === '/api/login' && $method === 'POST') {
        if (!login_attempt((string)(body()['password'] ?? ''), str(body(), 'username'))) {
            throw new ApiError('Wrong username or password. Please try again.', 401);
        }
        log_in();
        send_json(['ok' => true]);
    } elseif ($path === '/api/password-reset' && $method === 'POST') {
        if (!can_reset()) {
            throw new ApiError('Forbidden', 403);
        }
        save_config(['password_hash' => new_password_hash((string)(body()['password'] ?? ''))] + $cfg);
        @unlink(EZ_ROOT . '/data/reset-password.txt');
        log_in();
        send_json(['ok' => true]);
    } elseif ($path === '/api/logout' && $method === 'POST') {
        send_cookie('ez_login', '', 1);
        send_json(['ok' => true]);
    } else {
        return false;
    }
    return true;
}

// ------------------------------------------------------------------ settings

function api_settings_get(): array
{
    global $cfg;
    $s = settings();
    return array_map('strval', array_intersect_key($s, array_flip(EZ['public_keys'])))
        + ['has_password' => true, 'username' => username(), 'has_smtp_pass' => $s['smtp_pass'] !== '', 'db_path' => '', 'storage' => $cfg['driver'] === 'mysql' ? 'MySQL / MariaDB' : 'SQLite',
            'version' => EZ['version'], 'can_self_update' => true, 'can_shortcut' => false, 'releases_page' => EZ['releases_page'], 'native' => false, 'tray' => false];
}

function api_settings_put(): array
{
    global $cfg;
    $b = body();
    $s = settings();
    $v = array_intersect_key($b, array_flip(EZ['public_keys']));
    if (!empty($b['smtp_pass'])) {  // empty = keep the saved one
        $v['smtp_pass'] = $b['smtp_pass'];
    }
    if (!empty($b['clear_smtp_pass'])) {
        $v['smtp_pass'] = '';
    }
    if (($v['remind_on'] ?? '') === '1' && $s['remind_on'] !== '1') {  // from now on: nothing is sent for days that have passed
        $v += ['remind_since' => today(), 'auto_home' => home_id()];
    }
    put_settings($v);
    if (in_array($v['lang'] ?? null, ['en', 'ms', 'zh'], true) && $v['lang'] !== $cfg['lang']) {
        save_config(['lang' => $v['lang']] + $cfg);  // language of the login page
    }
    return api_settings_get();
}

function api_onboard(): array
{
    $b = body();
    if (settings()['onboarded'] === '1') {
        throw new ApiError('Already set up.');
    }
    if (str($b, 'company_name') === '') {
        throw new ApiError('Business name is required.');
    }
    put_settings(array_intersect_key($b, array_flip(EZ['public_keys'])) + ['onboarded' => '1']);
    return ['ok' => true];
}

function api_password(): array
{
    global $cfg;
    if (!login_attempt((string)(body()['current'] ?? ''))) {
        throw new ApiError('Current password is incorrect.');
    }
    save_config(['password_hash' => new_password_hash((string)(body()['new'] ?? ''))] + $cfg);
    log_in();
    return ['ok' => true, 'has_password' => true];
}

function api_username(): array
{
    global $cfg;
    $u = str(body(), 'username');
    if (!valid_username($u)) {
        throw new ApiError('The username can only have letters, numbers and . _ @ + - (no spaces).');
    }
    if (!login_attempt((string)(body()['current'] ?? ''))) {
        throw new ApiError('Current password is incorrect.');
    }
    save_config(['username' => $u] + $cfg);
    return ['ok' => true, 'username' => $u];
}

function api_feedback(): array
{
    global $cfg;
    return ['github' => 'https://github.com/' . EZ['repo'] . '/issues/new', 'email' => EZ['feedback_email'], 'version' => EZ['version'],
        'os' => 'Web, PHP ' . PHP_MAJOR_VERSION . '.' . PHP_MINOR_VERSION . ', ' . ($cfg['driver'] === 'mysql' ? 'MySQL' : 'SQLite')];
}

// ------------------------------------------------------------------ routes

function routes(): array
{
    $id = fn(callable $f) => fn(string $x) => $f((int)$x);
    $r = [
        'GET /api/ping' => fn() => ['app' => 'eazy-invoice-web', 'version' => EZ['version']],
        'GET /api/dashboard' => 'api_dashboard', 'GET /api/reports' => 'api_reports', 'POST /api/guide' => 'api_guide',
        'GET /api/customers' => 'api_customers_list', 'POST /api/customers' => 'api_customer_create',
        'PUT /api/customers/(\d+)' => $id('api_customer_update'), 'DELETE /api/customers/(\d+)' => $id('api_customer_delete'),
        'GET /api/products' => 'api_products_list', 'POST /api/products' => 'api_product_create',
        'PUT /api/products/(\d+)' => $id('api_product_update'), 'DELETE /api/products/(\d+)' => $id('api_product_delete'),
        'GET /api/invoices' => 'api_invoices_list', 'POST /api/invoices' => fn() => save_invoice(),
        'GET /api/invoices/(\d+)' => $id('api_invoice_get'), 'PUT /api/invoices/(\d+)' => $id('save_invoice'),
        'DELETE /api/invoices/(\d+)' => $id('api_invoice_delete'), 'POST /api/invoices/(\d+)/status' => $id('api_invoice_status'),
        'POST /api/invoices/(\d+)/duplicate' => $id('api_invoice_duplicate'), 'POST /api/invoices/(\d+)/payments' => $id('api_payment_create'),
        'POST /api/invoices/(\d+)/shared' => $id('api_invoice_mark_shared'), 'DELETE /api/payments/(\d+)' => $id('api_payment_delete'),
        'GET /api/quotes' => 'api_quotes_list', 'POST /api/quotes' => fn() => save_quote(),
        'GET /api/quotes/(\d+)' => $id('load_quote'), 'PUT /api/quotes/(\d+)' => $id('save_quote'),
        'DELETE /api/quotes/(\d+)' => $id('api_quote_delete'), 'POST /api/quotes/(\d+)/status' => $id('api_quote_status'),
        'POST /api/quotes/(\d+)/duplicate' => $id('api_quote_duplicate'), 'POST /api/quotes/(\d+)/convert' => $id('api_quote_convert'),
        'POST /api/quotes/(\d+)/shared' => $id(function (int $q) {
            mark_sent('quotes', $q);
            return load_quote($q);
        }),
        'GET /api/recurring' => 'api_recurring_list', 'POST /api/recurring' => fn() => save_recurring(),
        'GET /api/recurring/(\d+)' => $id('load_recurring'), 'PUT /api/recurring/(\d+)' => $id('save_recurring'),
        'DELETE /api/recurring/(\d+)' => $id('api_recurring_delete'), 'POST /api/recurring/(\d+)/active' => $id('api_recurring_active'),
        'POST /api/invoices/(\d+)/reminders' => $id('api_invoice_reminders'), 'POST /api/invoices/(\d+)/link' => $id('api_invoice_link'),
        'GET /api/automation' => 'api_automation', 'POST /api/automation/here' => 'api_automation_here', 'POST /api/jobs/run' => 'api_jobs_run',
        'GET /api/settings' => 'api_settings_get', 'PUT /api/settings' => 'api_settings_put', 'POST /api/onboard' => 'api_onboard',
        'POST /api/password' => 'api_password', 'POST /api/username' => 'api_username', 'GET /api/next-number' => 'api_next_number', 'GET /api/feedback' => 'api_feedback',
        'GET /api/backup' => 'api_backup', 'POST /api/restore' => 'api_restore', 'POST /api/email/test' => 'api_email_test', 'POST /api/email/connect' => 'api_email_connect',
        'GET /api/export/(invoices|items|payments|customers)' => 'api_export',
        'GET /api/update/check' => 'api_update_check', 'POST /api/update/install' => 'api_update_install',
        'GET /api/companies' => 'api_companies_list', 'POST /api/companies' => 'api_company_create', 'POST /api/companies/switch' => 'api_company_switch',
        'POST /api/companies/(main|c[0-9a-f]{8})/delete' => 'api_company_delete', 'POST /api/reset' => 'api_reset',
        'GET /api/found-data' => fn() => ['found' => array_map(fn($x) => array_diff_key($x, ['t' => 1]), found_data())],
        'POST /api/found-data/import' => 'api_found_import',
        'POST /api/crater/check' => 'api_crater_check', 'POST /api/crater/import' => 'api_crater_import',
    ];
    foreach (['invoice' => 'invoices/(\d+)|pdf', 'do' => 'invoices/(\d+)|do', 'receipt' => 'payments/(\d+)|receipt', 'quote' => 'quotes/(\d+)|pdf',
        'statement' => 'customers/(\d+)|statement'] as $kind => $p) {
        [$base, $pdf] = explode('|', $p);
        $r["GET /api/$base/$pdf"] = $id(fn(int $x) => send_document($kind, $x));
        if ($kind !== 'do') {
            $sub = $kind === 'statement' ? "$base/statement" : $base;
            $r["GET /api/$sub/share"] = $id(fn(int $x) => share_document($kind, $x));
            $r["POST /api/$sub/email"] = $id(fn(int $x) => email_document($kind, $x));
        }
    }
    return $r;
}

function dispatch(string $path, string $method): void
{
    if ($method !== 'GET' && ($_SERVER['HTTP_X_EAZY'] ?? '') !== '1') {  // other websites cannot send this header
        throw new ApiError('Forbidden', 403);
    }
    if (public_api($path, $method)) {
        return;
    }
    if (!logged_in()) {
        throw new ApiError('Locked', 401);
    }
    if ($method === 'GET' && preg_match('#^/doc/(invoice|quote)/(\d+)$#D', $path, $m)) {
        $html = render_html(document($m[1], (int)$m[2])[0], settings());
        send_headers('text/html; charset=utf-8');
        echo $html;
        return;
    }
    foreach (routes() as $k => $fn) {
        if (preg_match("#^$k$#D", "$method $path", $m)) {
            $res = $fn(...array_slice($m, 1));
            if ($res !== null) {
                send_json($res);
            }
            return;
        }
    }
    throw new ApiError('Not found', 404);
}

(function () {
    ini_set('display_errors', '0');
    global $cfg;
    $path = $_GET['r'] ?? null;
    try {
        $cfg = is_file(EZ_ROOT . '/data/config.php') ? require EZ_ROOT . '/data/config.php' : null;
        if (!is_array($cfg)) {
            setup_page();
            return;
        }
        date_default_timezone_set($cfg['timezone']);
        if (is_string($_GET['cron'] ?? null)) {
            cron_request($_GET['cron']);
            return;
        }
        if (is_string($_GET['i'] ?? null)) {
            online_request($_GET['i']);
            return;
        }
        if (!is_string($path)) {
            send_headers('text/html; charset=utf-8');
            readfile(__DIR__ . '/app.html');
            return;
        }
        $method = $_SERVER['REQUEST_METHOD'];
        if ($method === 'POST' && in_array($o = $_SERVER['HTTP_X_EAZY_METHOD'] ?? '', ['PUT', 'DELETE'], true)) {
            $method = $o;  // many shared hosts block PUT and DELETE
        }
        dispatch($path, $method);
    } catch (Throwable $e) {
        if ($e instanceof ApiError) {
            send_json(['error' => $e->getMessage()], $e->status);
            return;
        }
        error_log("Eazy Invoice: $e");
        $msg = $e instanceof PDOException && !isset($e->errorInfo[0]) || str_contains($e->getMessage(), '[2002]') || str_contains($e->getMessage(), '[1045]')
            ? 'Cannot connect to the database. Please try again in a moment.' : 'Something went wrong on the server. The details are in the error log of your hosting.';
        send_json(['error' => $msg], 500);
    }
})();
