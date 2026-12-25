<?php
// First page after uploading: choose a password (and optionally a MySQL database). Then the normal set-up screen of the app follows.
defined('EZ_ROOT') || exit;

const SETUP_TEXT = [
    'en' => ['title' => 'Set up Eazy Invoice', 'lead' => 'Choose how you log in. Your business details come next.', 'un' => 'Username', 'un_hint' => 'Keep admin or choose your own. You can change it later.', 'e_un' => 'The username can only have letters, numbers and . _ @ + - (no spaces).', 'pw' => 'Choose a password',
        'pw_hint' => 'At least 8 characters. You need it every time you log in, so write it down.', 'show' => 'Show', 'hide' => 'Hide', 'go' => 'Continue', 'wait' => 'Setting up…',
        'adv' => 'Database', 'sqlite' => 'Simple', 'sqlite_d' => 'Nothing to fill in. Right for almost everyone.', 'mysql' => 'MySQL / MariaDB', 'mysql_d' => 'For people who already have a database ready.',
        'rec' => 'Recommended', 'host' => 'Database host', 'name' => 'Database name', 'user' => 'Database user', 'pass' => 'Database password', 'prefix' => 'Table prefix',
        'db_hint' => 'Create an empty database and user in your hosting control panel first, then copy the details here.',
        'fix' => 'Your hosting needs a small change first', 'again' => 'Check again', 'http' => 'This page is not using https. Turn on SSL in your hosting control panel first, so your password cannot be read on the way.',
        'e_pw' => 'Use at least 8 characters.', 'e_db' => 'Could not connect to the database. Check the details.', 'e_db_name' => 'Database name and user are required.',
        'e_prefix' => 'The table prefix can only have letters, numbers and _ (at most 20).', 'e_used' => 'This database already has Eazy Invoice tables with this prefix. Use another prefix.',
        'c_write' => 'The Eazy Invoice folder cannot be written to. In the file manager, set its permission to 755 and the owner to the website user (aaPanel: www).',
        'c_ext' => 'Turn on the PHP extension "%s" in your hosting control panel.'],
    'ms' => ['title' => 'Sediakan Eazy Invoice', 'lead' => 'Pilih cara anda log masuk. Butiran perniagaan selepas ini.', 'un' => 'Nama pengguna', 'un_hint' => 'Kekalkan admin atau pilih sendiri. Boleh ditukar kemudian.', 'e_un' => 'Nama pengguna hanya boleh ada huruf, nombor dan . _ @ + - (tanpa ruang).', 'pw' => 'Pilih kata laluan',
        'pw_hint' => 'Sekurang-kurangnya 8 aksara. Anda memerlukannya setiap kali log masuk, jadi catatkannya.', 'show' => 'Papar', 'hide' => 'Sembunyi', 'go' => 'Teruskan', 'wait' => 'Sedang disediakan…',
        'adv' => 'Pangkalan data', 'sqlite' => 'Mudah', 'sqlite_d' => 'Tiada apa perlu diisi. Sesuai untuk hampir semua orang.', 'mysql' => 'MySQL / MariaDB', 'mysql_d' => 'Untuk yang sudah ada pangkalan data.',
        'rec' => 'Disyorkan', 'host' => 'Hos pangkalan data', 'name' => 'Nama pangkalan data', 'user' => 'Pengguna pangkalan data', 'pass' => 'Kata laluan pangkalan data', 'prefix' => 'Awalan jadual',
        'db_hint' => 'Cipta pangkalan data kosong dan pengguna dalam panel hosting dahulu, kemudian salin butirannya di sini.',
        'fix' => 'Hosting anda perlukan sedikit perubahan dahulu', 'again' => 'Semak semula', 'http' => 'Halaman ini tidak menggunakan https. Hidupkan SSL dalam panel hosting dahulu supaya kata laluan anda tidak boleh dibaca orang.',
        'e_pw' => 'Gunakan sekurang-kurangnya 8 aksara.', 'e_db' => 'Tidak dapat menyambung ke pangkalan data. Semak butirannya.', 'e_db_name' => 'Nama dan pengguna pangkalan data diperlukan.',
        'e_prefix' => 'Awalan jadual hanya boleh ada huruf, nombor dan _ (maksimum 20).', 'e_used' => 'Pangkalan data ini sudah ada jadual Eazy Invoice dengan awalan ini. Guna awalan lain.',
        'c_write' => 'Folder Eazy Invoice tidak boleh ditulis. Dalam pengurus fail, tetapkan kebenaran 755 dan pemilik kepada pengguna laman web (aaPanel: www).',
        'c_ext' => 'Hidupkan sambungan PHP "%s" dalam panel hosting anda.'],
    'zh' => ['title' => '安装 Eazy Invoice', 'lead' => '设好登录用的用户名和密码，下一步再填公司资料。', 'un' => '用户名', 'un_hint' => '可以保留 admin，也可以改成自己的，之后还能再改。', 'e_un' => '用户名只能用字母、文字、数字和 . _ @ + -，不能有空格。', 'pw' => '设置密码',
        'pw_hint' => '至少 8 个字符。每次登录都要用，记得抄下来。', 'show' => '显示', 'hide' => '隐藏', 'go' => '继续', 'wait' => '正在安装…',
        'adv' => '数据库', 'sqlite' => '简单', 'sqlite_d' => '什么都不用填，适合绝大多数人。', 'mysql' => 'MySQL / MariaDB', 'mysql_d' => '给已经准备好数据库的人。',
        'rec' => '推荐', 'host' => '数据库主机', 'name' => '数据库名', 'user' => '数据库用户名', 'pass' => '数据库密码', 'prefix' => '表前缀',
        'db_hint' => '先在主机后台新建一个空的数据库和用户，再把资料抄到这里。',
        'fix' => '主机要先改一个小设置', 'again' => '重新检查', 'http' => '这个页面还没用 https。请先在主机后台打开 SSL，密码才不会在传送途中被看到。',
        'e_pw' => '密码至少要 8 个字符。', 'e_db' => '连不上数据库，请检查资料。', 'e_db_name' => '请填写数据库名和用户名。',
        'e_prefix' => '表前缀只能用字母、数字和 _（最多 20 个）。', 'e_used' => '这个数据库里已经有同样前缀的 Eazy Invoice 资料表，请换一个前缀。',
        'c_write' => 'Eazy Invoice 的文件夹不能写入。请在文件管理器把权限设为 755，所有者设为网站用户（aaPanel 是 www）。',
        'c_ext' => '请在主机后台打开 PHP 扩展“%s”。'],
];

function setup_lang(): string
{
    $want = $_POST['lang'] ?? $_GET['lang'] ?? strtolower(substr($_SERVER['HTTP_ACCEPT_LANGUAGE'] ?? 'en', 0, 2));
    return isset(SETUP_TEXT[$want]) ? $want : 'en';
}

/** What this hosting is missing (empty = ready). */
function setup_problems(array $t): array
{
    $out = [];
    $data = EZ_ROOT . '/data';
    if (!is_dir($data)) {
        @mkdir($data, 0755);
    }
    if (!is_dir($data) || @file_put_contents("$data/index.html", '') === false) {
        $out[] = $t['c_write'];
    }
    foreach (['mbstring', 'zlib', 'json'] as $e) {
        extension_loaded($e) || $out[] = sprintf($t['c_ext'], $e);
    }
    if (!extension_loaded('pdo_sqlite') && !extension_loaded('pdo_mysql')) {
        $out[] = sprintf($t['c_ext'], 'pdo_sqlite');
    }
    return $out;
}

function setup_run(array $t, string $lang): ?string
{
    $in = fn($k) => is_string($_POST[$k] ?? null) ? trim($_POST[$k]) : '';
    $pw = is_string($_POST['password'] ?? null) ? $_POST['password'] : '';
    if (mb_strlen($pw) < MIN_PASSWORD) {
        return $t['e_pw'];
    }
    $username = $in('username') ?: 'admin';
    if (!valid_username($username)) {
        return $t['e_un'];
    }
    $mysql = $in('driver') === 'mysql' ? ['host' => $in('host') ?: 'localhost', 'name' => $in('name'), 'user' => $in('user'),
        'pass' => (string)($_POST['pass'] ?? ''), 'prefix' => $in('prefix')] : null;
    if ($mysql) {
        if ($mysql['name'] === '' || $mysql['user'] === '') {
            return $t['e_db_name'];
        }
        if (!preg_match('/^\w{0,20}$/D', $mysql['prefix'])) {
            return $t['e_prefix'];
        }
        try {
            $pdo = Store::mysql($mysql);
            if ((new Store($pdo, 'mysql', $mysql['prefix'] . 'main_'))->columns('settings')) {
                return $t['e_used'];
            }
        } catch (PDOException $e) {
            return $t['e_db'] . ' (' . mb_substr(preg_replace('/^SQLSTATE\S* /', '', $e->getMessage()), 0, 200) . ')';
        }
    }
    $data = EZ_ROOT . '/data';
    write_file("$data/.htaccess", file_get_contents(__DIR__ . '/.htaccess'));
    $tz = $in('tz');
    $cfg = ['store' => 'x' . bin2hex(random_bytes(16)), 'secret' => bin2hex(random_bytes(32)), 'username' => $username, 'password_hash' => new_password_hash($pw), 'lang' => $lang,
        'timezone' => in_array($tz, timezone_identifiers_list(), true) ? $tz : 'Asia/Kuala_Lumpur', 'driver' => $mysql ? 'mysql' : 'sqlite', 'mysql' => $mysql];
    $GLOBALS['cfg'] = $cfg;
    date_default_timezone_set($cfg['timezone']);
    make_dir(store_dir());
    write_file(store_dir('index.html'), '');
    open_company('main', true)->set(['lang' => $lang]);
    save_registry(['order' => ['main'], 'active' => 'main']);
    save_config($cfg);  // last: from here on the site counts as set up
    log_in();
    return null;
}

function setup_page(): void
{
    if (isset($_GET['r'])) {
        throw new ApiError('Locked', 401);
    }
    $lang = setup_lang();
    $t = SETUP_TEXT[$lang];
    $problems = setup_problems($t);
    $error = null;
    if (!$problems && $_SERVER['REQUEST_METHOD'] === 'POST') {
        try {
            $error = setup_run($t, $lang);
        } catch (ApiError | PDOException $e) {
            $error = $e->getMessage();
        }
        if ($error === null) {
            header('Location: ' . rtrim(str_replace('\\', '/', dirname($_SERVER['SCRIPT_NAME'])), '/') . '/', true, 303);
            return;
        }
    }
    $noSqlite = !extension_loaded('pdo_sqlite');
    $noMysql = !extension_loaded('pdo_mysql');
    $isMysql = $noSqlite || ($_POST['driver'] ?? '') === 'mysql';
    $v = fn($k, $d = '') => esc(is_string($_POST[$k] ?? null) ? $_POST[$k] : $d);
    send_headers('text/html; charset=utf-8');
    require __DIR__ . '/setup-page.php';
}
