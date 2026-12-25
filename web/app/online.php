<?php
// The page a customer opens from the link in a message: ?i=<company>-<token>. Nothing else of the business can be reached from it.
defined('EZ_ROOT') || exit;

/** The address of this site, remembered for e-mails that are sent when nobody is logged in. */
function site_url(): string
{
    $host = $_SERVER['HTTP_HOST'] ?? '';
    if ($host !== '' && preg_match('/^[A-Za-z0-9.\-:\[\]]+$/D', $host)) {
        return (is_https() ? 'https' : 'http') . "://$host" . rtrim(str_replace('\\', '/', dirname($_SERVER['SCRIPT_NAME'])), '/') . '/';
    }
    return '';
}

/** Only called for the logged-in owner: what a stranger sends as host name must not end up in e-mails. */
function remember_site(): void
{
    $u = site_url();
    if ($u !== '' && $u !== (string)@file_get_contents(store_dir('site-url'))) {
        write_file(store_dir('site-url'), $u);
    }
}

function online_url(string $token): string
{
    $base = (string)@file_get_contents(store_dir('site-url'));
    $cid = current_company();
    return $base === '' || $token === '' ? '' : $base . '?i=' . ($cid === 'main' ? '' : "$cid-") . $token;
}

/** The link of an invoice; made the first time it is needed. */
function invoice_link(int $id, array $s): string
{
    if ($s['online_link'] !== '1') {
        return '';
    }
    $t = (string)db()->val('SELECT token FROM {invoices} WHERE id=?', [$id]);
    if ($t === '') {
        $t = db()->tx(function () use ($id) {
            $t = (string)db()->val('SELECT token FROM {invoices} WHERE id=?', [$id]) ?: bin2hex(random_bytes(14));
            db()->update('invoices', $id, ['token' => $t]);
            return $t;
        });
    }
    return online_url($t);
}

/** New link: the old one stops working. */
function api_invoice_link(int $id): array
{
    load_invoice($id);
    remember_site();
    if (!empty(body()['new'])) {
        db()->update('invoices', $id, ['token' => '', 'viewed_at' => null]);
    }
    return ['url' => invoice_link($id, settings())];
}

/** Opens the right company and returns the invoice, or null. */
function online_invoice(string $link): ?array
{
    if (!preg_match('/^(?:(c[0-9a-f]{8})-)?([0-9a-f]{28})$/D', $link, $m) || !in_array($cid = $m[1] ?: 'main', load_registry()['order'], true)) {
        return null;
    }
    current_company($cid, false);
    if (settings()['online_link'] !== '1') {
        return null;
    }
    $id = db()->val("SELECT id FROM {invoices} WHERE token=? AND status<>'draft'", [$m[2]]);
    return $id === null ? null : load_invoice((int)$id);
}

function online_request(string $link): void
{
    $inv = online_invoice($link);
    $s = $inv ? settings() : ['doc_lang' => $GLOBALS['cfg']['lang']] + EZ['settings'];
    if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST') {  // the page tells that it is really open (chat apps only fetch it for a preview)
        if ($inv && !logged_in() && empty($inv['viewed_at'])) {
            db()->update('invoices', $inv['id'], ['viewed_at' => now_utc()]);
        }
        send_json(['ok' => true]);
        return;
    }
    if ($inv && isset($_GET['pdf'])) {
        $spec = invoice_spec($inv, $s);
        send_bytes(render_pdf($spec, $s), 'application/pdf', $spec['file_title'] . '.pdf');
        return;
    }
    send_headers('text/html; charset=utf-8', $inv ? 200 : 404);
    echo online_page($inv, $s);
}

function online_page(?array $inv, array $s): string
{
    $t = fn(string $k) => esc(T($s, $k));
    $accent = accent($s);
    if (!$inv) {
        return online_shell($s, $accent, $t('online_gone'), '<main class="gone"><h1>' . $t('online_gone') . '</h1><p>' . $t('online_gone2') . '</p></main>');
    }
    $sym = symbol($s);
    $spec = invoice_spec($inv, $s);
    $st = $inv['display_status'];
    $label = ['sent' => 'Unpaid', 'partial' => 'Partially paid', 'overdue' => 'Overdue', 'paid' => 'PAID', 'void' => 'VOID'][$st];
    $logo = str_starts_with($s['logo'], 'data:image/') ? '<img src="' . esc($s['logo']) . '" alt="">' : '';
    $open = $inv['balance'] > 0;
    $rows = $sums = $foot = '';
    foreach ($spec['rows'] as $r) {
        $rows .= '<li><div><b>' . esc($r['description']) . '</b>' . ($r['details'] !== '' ? '<p>' . esc($r['details']) . '</p>' : '')
            . '<small>' . esc($r['qty']) . ' × ' . esc($r['price']) . '</small></div><span>' . esc($r['amount']) . '</span></li>';
    }
    foreach ($spec['totals'] as [$lab, $val, $k]) {
        $sums .= '<div class="' . $k . '"><span>' . esc($lab) . '</span><b>' . esc($val) . '</b></div>';
    }
    foreach (['Notes' => $inv['notes'], 'Terms & conditions' => $inv['terms']] as $k => $v) {
        $foot .= trim((string)$v) === '' ? '' : '<section><h2>' . $t($k) . '</h2><p class="pre">' . esc(trim($v)) . '</p></section>';
    }
    $pay = trim(payment_info($inv, $s));
    $how = $open && $pay !== '' ? '<section class="pay"><div class="h"><h2>' . $t('Payment details') . '</h2><button type="button" id="copy" data-done="' . $t('Copied') . '">' . $t('Copy')
        . '</button></div><p class="pre" id="pay">' . esc($pay) . '</p><p class="muted">' . $t('online_paid_already') . '</p></section>' : '';
    $say = $st === 'void' ? $t('online_void') : ($open ? $t('Due') . ' ' . esc(doc_date($s, $inv['due_date'])) : $t('online_thanks'));
    $contact = join_lines([$s['company_phone'], $s['company_email']], ' · ');
    $body = '<header>' . $logo . '<div><b>' . esc($s['company_name']) . '</b>' . ($contact !== '' ? '<small>' . esc($contact) . '</small>' : '') . '</div></header><main>'
        . '<section class="top"><div class="h"><h1>' . esc($inv['number']) . '</h1><span class="st ' . $st . '">' . $t($label) . '</span></div>'
        . '<div class="to">' . $t('Bill to') . ' <b>' . esc($inv['customer']['name'] ?? '') . '</b></div>'
        . '<div class="big">' . esc(money($open ? $inv['balance'] : $inv['total'], $sym)) . '</div><div class="say ' . $st . '">' . $say . '</div>'
        . '<a class="btn" href="?i=' . esc((string)$_GET['i']) . '&amp;pdf=1">' . $t('Download PDF') . '</a></section>' . $how
        . '<section><ul>' . $rows . '</ul><div class="sums">' . $sums . '</div></section>' . $foot . '</main>'
        . '<script>fetch(location.href,{method:"POST"}).catch(function(){});var c=document.getElementById("copy");if(c)c.onclick=function(){var p=document.getElementById("pay"),r=document.createRange(),g=getSelection();'
        . 'r.selectNodeContents(p);g.removeAllRanges();g.addRange(r);var ok=function(){c.textContent=c.dataset.done},old=function(){if(document.execCommand("copy"))ok()};if(navigator.clipboard)navigator.clipboard.writeText(p.textContent).then(ok,old);else old()}</script>';
    return online_shell($s, $accent, esc($inv['number'] . ' · ' . $s['company_name']), $body);
}

function online_shell(array $s, string $accent, string $title, string $body): string
{
    $lang = ['zh' => 'zh-Hans', 'ms' => 'ms', 'en' => 'en'][doc_lang($s)];
    return <<<HTML
        <!doctype html><html lang="$lang"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
        <title>$title</title><meta property="og:title" content="$title"><meta name="theme-color" content="$accent"><style>
        *{box-sizing:border-box}body{margin:0;background:#f5f6fa;color:#0f172a;font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Noto Sans","PingFang SC","Microsoft YaHei",sans-serif;overflow-wrap:anywhere;border-top:4px solid $accent}
        header,main{max-width:640px;margin:0 auto;padding:0 16px}header{display:flex;align-items:center;gap:12px;padding-top:20px;padding-bottom:16px}header img{max-width:72px;max-height:48px;object-fit:contain}
        header b{display:block;font-size:16px;line-height:1.35}small{color:#64748b;font-size:13px}main{display:grid;gap:12px;padding-bottom:40px}
        section{background:#fff;border:1px solid #e8eaf1;border-radius:14px;padding:18px}h1{font-size:16px;margin:0}h2{font-size:14px;margin:0 0 8px;color:#334155}.h{display:flex;justify-content:space-between;align-items:center;gap:12px}
        .st{font-size:12.5px;font-weight:600;padding:3px 11px;border-radius:99px;background:#e8f0fe;color:#1d4ed8;white-space:nowrap}.st.partial{background:#fef3c7;color:#92400e}.st.overdue{background:#fee2e2;color:#b91c1c}.st.paid{background:#dcfce7;color:#15803d}.st.void{background:#eef0f4;color:#475569}
        .to{color:#64748b;font-size:14px;margin-top:4px}.to b{color:#334155;font-weight:600}.big{font-size:34px;font-weight:700;line-height:1.2;margin-top:16px;font-variant-numeric:tabular-nums}.say{color:#64748b;margin-bottom:16px}.say.overdue{color:#b91c1c;font-weight:600}
        .btn{display:block;text-align:center;background:$accent;color:#fff;text-decoration:none;font-weight:600;padding:13px;border-radius:11px}
        .pre{white-space:pre-wrap;margin:0}.muted{color:#64748b;font-size:13px;margin:12px 0 0}.pay .pre{font-size:16px}#copy{border:1px solid #d5d9e4;background:#fff;border-radius:9px;padding:9px 16px;font:inherit;font-weight:600;font-size:14px;line-height:1.2;color:#0f172a;margin:-6px 0 4px}
        ul{list-style:none;margin:0;padding:0}li{display:flex;justify-content:space-between;gap:16px;padding:12px 0;border-bottom:1px solid #eef0f5}li:first-child{padding-top:0}li div{min-width:0}li p{margin:2px 0;color:#475569;font-size:14px;white-space:pre-line}li>span{white-space:nowrap;font-variant-numeric:tabular-nums}
        .sums{padding-top:8px;font-variant-numeric:tabular-nums}.sums div{display:flex;justify-content:space-between;gap:16px;padding:4px 0}.sums span{color:#64748b}.sums b{font-weight:500}.sums .b b,.sums .t b,.sums .b span{font-weight:700;color:#0f172a}
        .gone{min-height:70vh;align-content:center;text-align:center}.gone h1{font-size:20px}.gone p{color:#64748b;margin:0}
        </style></head><body>$body</body></html>
        HTML;
}
