<?php
// Eazy Invoice, web version. Upload this folder to any PHP hosting and open it in the browser.
if (PHP_VERSION_ID < 80100) {
    header('Content-Type: text/html; charset=utf-8');
    echo '<p style="font:16px sans-serif;max-width:560px;margin:60px auto;line-height:1.6">Eazy Invoice needs <b>PHP 8.1 or newer</b>. This hosting uses PHP '
        . PHP_VERSION . '. Change the PHP version in your hosting control panel (cPanel: "Select PHP Version" / "MultiPHP Manager"), then reload this page.<br><br>'
        . 'Eazy Invoice perlukan <b>PHP 8.1 atau lebih baharu</b>. Tukar versi PHP dalam panel hosting anda.<br><br>'
        . 'Eazy Invoice 需要 <b>PHP 8.1 或更新版本</b>。请在主机后台更换 PHP 版本，然后刷新此页。</p>';
    exit;
}
define('EZ_ROOT', __DIR__);
require __DIR__ . '/app/main.php';
