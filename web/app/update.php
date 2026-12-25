<?php
// Updates: reads latest.json of the newest GitHub release and replaces the program files. data/ is never part of an update.
defined('EZ_ROOT') || exit;

/** Download a URL into $file and return its SHA-256. */
function download(string $url, string $file, int $timeout, int $max): string
{
    $out = fopen($file, 'wb');
    $hash = hash_init('sha256');
    $size = 0;
    $take = function (string $chunk) use ($out, $hash, &$size, $max) {
        $size += strlen($chunk);
        hash_update($hash, $chunk);
        return $size > $max ? -1 : fwrite($out, $chunk);
    };
    $agent = 'EazyInvoice-Web/' . EZ['version'];
    $err = 'no internet access from this hosting';
    if (function_exists('curl_init')) {
        $c = curl_init($url);
        curl_setopt_array($c, [CURLOPT_FOLLOWLOCATION => true, CURLOPT_MAXREDIRS => 5, CURLOPT_CONNECTTIMEOUT => 10, CURLOPT_TIMEOUT => $timeout,
            CURLOPT_USERAGENT => $agent, CURLOPT_FAILONERROR => true, CURLOPT_WRITEFUNCTION => fn($c, $chunk) => $take($chunk)]);
        $ok = curl_exec($c) !== false;
        $err = curl_error($c);
    } else {
        $in = @fopen($url, 'rb', false, stream_context_create(['http' => ['timeout' => $timeout, 'user_agent' => $agent]]));
        $ok = (bool)$in;
        while ($ok && !feof($in)) {
            $chunk = fread($in, 65536);
            $ok = $chunk !== false && $take($chunk) !== -1;
        }
    }
    fclose($out);
    return $ok ? hash_final($hash) : throw new RuntimeException($err ?: 'unexpected answer');
}

function manifest(bool $force): array
{
    $file = store_dir('update.json');
    if ($force || !is_file($file) || time() - filemtime($file) > 6 * 3600) {
        try {
            download(EZ['update_url'], "$file.new", 15, 200000);
        } catch (RuntimeException $e) {
            @unlink("$file.new");
            throw new ApiError("Could not check for updates ({$e->getMessage()}). Check your internet connection.");
        }
        rename("$file.new", $file);
    }
    $m = json_decode(file_get_contents($file), true);
    if (!is_array($m) || !is_string($m['version'] ?? null)) {
        @unlink($file);
        throw new ApiError('The update information on the server is not valid.');
    }
    return $m;
}

function api_update_check(): array
{
    $auto = ($_GET['auto'] ?? '') === '1';
    $none = ['current' => EZ['version'], 'available' => false];
    if ($auto && settings()['update_check'] === '0') {
        return $none + ['disabled' => true];
    }
    try {
        $m = manifest(($_GET['force'] ?? '') === '1');
    } catch (ApiError $e) {
        return $auto ? $none + ['error' => $e->getMessage()] : throw $e;
    }
    $notes = $m['notes_i18n'][settings()['lang']] ?? $m['notes'] ?? '';
    return ['current' => EZ['version'], 'latest' => $m['version'], 'notes' => mb_substr((string)$notes, 0, 4000),
        'available' => isset($m['web']['url']) && version_compare($m['version'], EZ['version'], '>'),  // a release without a web package is not for us
        'can_install' => class_exists('ZipArchive') && is_writable(EZ_ROOT) && is_writable(EZ_ROOT . '/index.php') && is_writable(EZ_ROOT . '/app'),
        'releases_page' => EZ['releases_page']];
}

function api_update_install(): array
{
    $info = api_update_check();
    if (!$info['can_install']) {
        throw new ApiError('This hosting does not let Eazy Invoice replace its own files. Download the new version from GitHub and upload it over the old one. Your data stays.');
    }
    $m = manifest(true);
    if (!version_compare($m['version'], EZ['version'], '>') || !isset($m['web']['url'])) {
        throw new ApiError('You already have the latest version.');
    }
    $url = (string)$m['web']['url'];
    if (!str_starts_with($url, 'https://') && !str_starts_with($url, dirname(EZ['update_url']) . '/')) {
        throw new ApiError('The update information on the server is not valid.');
    }
    function_exists('set_time_limit') && @set_time_limit(300);  // some hosts switch it off
    ignore_user_abort(true);
    $zipFile = store_dir('update.zip');
    $work = store_dir('update');
    try {
        try {
            $sha = download($url, $zipFile, 240, 60 * 1024 * 1024);
        } catch (RuntimeException $e) {
            throw new ApiError("Download failed ({$e->getMessage()}). Please try again.");
        }
        if (!hash_equals(strtolower((string)($m['web']['sha256'] ?? '')), $sha)) {
            throw new ApiError('The downloaded file failed the safety check (checksum mismatch). Update cancelled.');
        }
        foreach (load_registry()['order'] as $cid) {  // safety copy of every company first
            backup_company($cid, 'before-update-' . EZ['version'] . '-' . date('Ymd-His'));
        }
        remove_tree($work);
        $zip = new ZipArchive();
        if ($zip->open($zipFile) !== true || !$zip->extractTo(make_dir($work))) {
            throw new ApiError('Could not unpack the update. The hosting space may be full. Nothing was changed.');
        }
        $zip->close();
        $files = update_files("$work/eazy-invoice");
        if (!in_array('index.php', $files, true)) {
            throw new ApiError('The update information on the server is not valid.');
        }
        foreach ($files as $f) {
            $to = EZ_ROOT . "/$f";
            make_dir(dirname($to));
            if (!copy("$work/eazy-invoice/$f", "$to.new")) {
                throw new ApiError('Could not replace the app files. Update cancelled; nothing was changed.');
            }
        }
        foreach ($files as $f) {
            rename(EZ_ROOT . "/$f.new", EZ_ROOT . "/$f");
            function_exists('opcache_invalidate') && @opcache_invalidate(EZ_ROOT . "/$f", true);
        }
        touch(store_dir('just-updated'));
    } finally {
        foreach ($files ?? [] as $f) {
            @unlink(EZ_ROOT . "/$f.new");
        }
        @unlink($zipFile);
        remove_tree($work);
    }
    return ['ok' => true, 'version' => $m['version']];
}

/** Files of the unpacked update, index.php last. Nothing for data/ is ever accepted. */
function update_files(string $dir): array
{
    $out = [];
    if (is_dir($dir)) {
        foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator($dir, FilesystemIterator::SKIP_DOTS)) as $f) {
            $rel = str_replace('\\', '/', substr($f->getPathname(), strlen($dir) + 1));
            if ($f->isFile() && !str_starts_with($rel, 'data/')) {
                $out[] = $rel;
            }
        }
    }
    usort($out, fn($a, $b) => ($a === 'index.php') <=> ($b === 'index.php'));
    return $out;
}
