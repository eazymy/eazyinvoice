<?php
// Documents: invoice, quotation, receipt, delivery order, statement. A "spec" describes one page; the PDF and the on-screen
// preview are drawn from it. Mirrors the document part of eazy_invoice.py.
defined('EZ_ROOT') || exit;

define('FPDF_FONTPATH', __DIR__ . '/fonts/');
define('_SYSTEM_TTFONTS', __DIR__ . '/fonts/');

function doc_lang(array $s): string
{
    return in_array($s['doc_lang'], ['en', 'ms', 'zh'], true) ? $s['doc_lang'] : 'en';
}

/** Fill {name} placeholders. */
function fill(string $txt, array $v): string
{
    return strtr($txt, array_combine(array_map(fn($k) => '{' . $k . '}', array_keys($v)), array_map('strval', $v)));
}

function T(array $s, string $key, array $v = []): string
{
    return fill(EZ['doc_text'][doc_lang($s)][$key] ?? EZ['doc_defaults'][$key] ?? $key, $v);
}

function doc_date(array $s, ?string $iso): string
{
    if (!valid_date($iso)) {
        return '—';
    }
    [$y, $m, $d] = array_map('intval', explode('-', $iso));
    return match (doc_lang($s)) {
        'zh' => "{$y}年{$m}月{$d}日",
        'ms' => "$d " . EZ['months_ms'][$m - 1] . " $y",
        default => "$d " . date('M', mktime(12, 0, 0, $m, 1, 2000)) . " $y",
    };
}

function join_lines(array $lines, string $sep = "\n"): string
{
    return implode($sep, array_filter($lines, fn($x) => (string)$x !== ''));
}

function company_meta_text(array $s): string
{
    $id = fn($label, $k) => $s[$k] ? "$label {$s[$k]}" : '';
    $ids = [$id(T($s, 'Reg. No.'), 'company_reg'), $id(T($s, 'Tax ID'), 'company_tax_id')];
    if ($s['einvoice_enabled'] === '1') {
        array_push($ids, $id(T($s, 'SST No.'), 'company_sst_no'), $id('MSIC', 'company_msic'));
    }
    return join_lines([$s['company_address'], join_lines([$s['company_phone'], $s['company_email']], ' · '), $s['company_website'], join_lines($ids, ' · ')]);
}

function customer_meta_text(array $c, array $s): string
{
    $c += array_fill_keys(SNAPSHOT_FIELDS, '');
    $type = EZ['id_types'][$c['id_type']] ?? ($c['id_type'] ?: 'ID');
    $ids = [$c['tax_id'] ? T($s, 'Tax ID') . " {$c['tax_id']}" : '', $c['id_no'] ? T($s, $type) . " {$c['id_no']}" : '',
        $c['sst_no'] ? T($s, 'SST No.') . " {$c['sst_no']}" : ''];
    return join_lines([$c['company'] !== $c['name'] ? $c['company'] : '', $c['address'], join_lines([$c['phone'], $c['email']], ' · '), join_lines($ids, ' · ')]);
}

/** File name = the number, only removing characters Windows does not allow. */
function pdf_name(?string $number): string
{
    return (trim(preg_replace('#[\\\\/:*?"<>|\x00-\x1f]+#u', '-', (string)$number), ' .') ?: 'invoice') . '.pdf';
}

function payment_info(array $inv, array $s): string
{
    return (string)($inv['payment_info'] ?? $s['payment_info']);
}

// ------------------------------------------------------------------ specs

function money_rows(array $items, string $sym): array
{
    $out = [];
    foreach ($items as $i => $it) {
        $out[] = ['no' => (string)($i + 1), 'description' => $it['description'], 'details' => (string)$it['details'], 'qty' => fmt_g((float)$it['qty']),
            'price' => money($it['unit_price'], $sym), 'amount' => money($it['amount'], $sym)];
    }
    return $out;
}

function money_columns(array $s): array
{
    return [['#', 8.0, 'L', 'no'], [T($s, 'Description'), null, 'L', 'description'], [T($s, 'Qty'), 18.0, 'R', 'qty'],
        [T($s, 'Price'), 32.0, 'R', 'price'], [T($s, 'Amount'), 34.0, 'R', 'amount']];
}

function discount_and_tax(array $d, array $s): array
{
    $sym = symbol($s);
    $t = [[T($s, 'Subtotal'), money($d['subtotal'], $sym), 'n']];
    if ($d['discount_total']) {
        $t[] = [T($s, 'Discount') . ($d['discount_type'] === 'percent' ? ' (' . fmt_g((float)$d['discount_value']) . '%)' : ''), '-' . money($d['discount_total'], $sym), 'n'];
    }
    if ($d['tax_rate']) {
        $t[] = [$d['tax_label'] . ' (' . fmt_g((float)$d['tax_rate']) . '%)', money($d['tax_total'], $sym), 'n'];
    }
    return $t;
}

function blocks(array $s, array $list): array
{
    $out = [];
    foreach ($list as $title => $text) {
        if ((string)$text !== '') {
            $out[] = [T($s, $title), $text];
        }
    }
    return $out;
}

function make_spec(array $spec): array
{
    return $spec + ['file_title' => substr(pdf_name($spec['number']), 0, -4), 'badge' => null, 'stamp' => null, 'stamp_kind' => null, 'big' => null, 'signatures' => null];
}

function invoice_spec(array $inv, array $s): array
{
    $sym = symbol($s);
    $st = $inv['display_status'];
    $totals = discount_and_tax($inv, $s);
    $totals[] = [T($s, 'Total'), money($inv['total'], $sym), 't'];
    if ($inv['paid_total']) {
        $totals[] = [T($s, 'Paid'), '-' . money($inv['paid_total'], $sym), 'n'];
    }
    $totals[] = [T($s, 'Balance due'), money($inv['balance'], $sym), 'b'];
    return make_spec(['title' => T($s, 'INVOICE'), 'number' => $inv['number'], 'badge' => $st === 'draft' ? T($s, 'DRAFT') : null,
        'stamp' => in_array($st, ['paid', 'void'], true) ? T($s, strtoupper($st)) : null, 'stamp_kind' => $st,
        'party_label' => T($s, 'Bill to'), 'party' => $inv['customer'],
        'facts' => [[T($s, 'Issue date'), doc_date($s, $inv['issue_date'])], [T($s, 'Due date'), doc_date($s, $inv['due_date'])]],
        'big' => [T($s, 'Amount due'), money($inv['balance'], $sym)], 'columns' => money_columns($s), 'rows' => money_rows($inv['items'], $sym), 'totals' => $totals,
        'blocks' => blocks($s, ['Payment details' => payment_info($inv, $s), 'Notes' => $inv['notes'], 'Terms & conditions' => $inv['terms']])]);
}

function quote_spec(array $q, array $s): array
{
    $sym = symbol($s);
    return make_spec(['title' => T($s, 'QUOTATION'), 'number' => $q['number'], 'badge' => $q['status'] === 'draft' ? T($s, 'DRAFT') : null,
        'party_label' => T($s, 'Quote to'), 'party' => $q['customer'],
        'facts' => [[T($s, 'Date'), doc_date($s, $q['issue_date'])], [T($s, 'Valid until'), doc_date($s, $q['valid_until'])]],
        'big' => [T($s, 'Total'), money($q['total'], $sym)], 'columns' => money_columns($s), 'rows' => money_rows($q['items'], $sym),
        'totals' => [...discount_and_tax($q, $s), [T($s, 'Total'), money($q['total'], $sym), 'b']],
        'blocks' => blocks($s, ['Notes' => $q['notes'], 'Terms & conditions' => $q['terms']])]);
}

function receipt_spec(array $inv, array $pay, array $s): array
{
    $sym = symbol($s);
    $upto = sum(array_filter($inv['payments'], fn($p) => [$p['date'], $p['id']] <= [$pay['date'], $pay['id']]), 'amount');
    $amount = money($pay['amount'], $sym);
    return make_spec(['title' => T($s, 'RECEIPT'), 'number' => $pay['receipt_no'] ?: 'R' . $pay['id'],
        'party_label' => T($s, 'Received from'), 'party' => $inv['customer'],
        'facts' => [[T($s, 'Payment date'), doc_date($s, $pay['date'])], [T($s, 'Invoice'), $inv['number']]],
        'big' => [T($s, 'Amount received'), $amount],
        'columns' => [['#', 8.0, 'L', 'no'], [T($s, 'Description'), null, 'L', 'description'], [T($s, 'Amount'), 40.0, 'R', 'amount']],
        'rows' => [['no' => '1', 'description' => T($s, 'pay_for', ['n' => $inv['number']]), 'details' => join_lines([$pay['method'], $pay['note']], ' · '), 'amount' => $amount]],
        'totals' => [[T($s, 'Invoice total'), money($inv['total'], $sym), 'n'], [T($s, 'Paid to date'), money($upto, $sym), 'n'],
            [T($s, 'Balance remaining'), money(max($inv['total'] - $upto, 0), $sym), 'n'], [T($s, 'Amount received'), $amount, 'b']],
        'blocks' => [[T($s, 'Thank you'), T($s, 'receipt_thanks')]]]);
}

function do_spec(array $inv, array $s): array
{
    return make_spec(['title' => T($s, 'DELIVERY ORDER'), 'number' => $inv['do_number'], 'party_label' => T($s, 'Deliver to'), 'party' => $inv['customer'],
        'facts' => [[T($s, 'Date'), doc_date($s, today())], [T($s, 'Invoice'), $inv['number']]],
        'columns' => [['#', 8.0, 'L', 'no'], [T($s, 'Description'), null, 'L', 'description'], [T($s, 'Quantity'), 30.0, 'R', 'qty']],
        'rows' => money_rows($inv['items'], ''), 'totals' => [], 'blocks' => [[T($s, 'Notes'), T($s, 'do_note')]],
        'signatures' => [T($s, 'Issued by'), T($s, 'Received in good order by')]]);
}

function load_statement(int $cid): array
{
    $cu = db()->row('SELECT * FROM {customers} WHERE id=?', [$cid]) ?? throw new ApiError('Customer not found.', 404);
    $rows = array_map('inv_dict', db()->all("SELECT * FROM {invoices} WHERE customer_id=? AND status NOT IN ('draft','void') ORDER BY issue_date, id", [$cid]));
    $rows = array_values(array_filter($rows, fn($r) => $r['balance'] > 0));
    return [$cu, $rows ?: throw new ApiError('This customer has no unpaid invoices.')];
}

function statement_spec(array $cu, array $rows, array $s): array
{
    $sym = symbol($s);
    $total = money(sum($rows, 'balance'), $sym);
    $overdue = sum(array_filter($rows, fn($r) => $r['display_status'] === 'overdue'), 'balance');
    $name = trim(preg_replace('#[\\\\/:*?"<>|\x00-\x1f]+#u', '-', $cu['name']), ' .') ?: $cu['id'];
    $out = [];
    foreach ($rows as $i => $r) {
        $out[] = ['no' => (string)($i + 1), 'description' => $r['number'],
            'details' => T($s, 'Issue date') . ' ' . doc_date($s, $r['issue_date']) . ($r['display_status'] === 'overdue' ? ' · ' . T($s, 'Overdue') : ''),
            'due' => doc_date($s, $r['due_date']), 'total' => money($r['total'], $sym), 'paid' => money($r['paid_total'], $sym), 'bal' => money($r['balance'], $sym)];
    }
    $totals = $overdue ? [[T($s, 'Overdue'), money($overdue, $sym), 'n']] : [];
    $totals[] = [T($s, 'Total outstanding'), $total, 'b'];
    return make_spec(['title' => T($s, 'STATEMENT'), 'number' => 'SOA-' . date('Ymd') . "-{$cu['id']}", 'file_title' => T($s, 'Statement') . " - $name - " . today(),
        'party_label' => T($s, 'Statement for'), 'party' => array_intersect_key($cu, array_flip(SNAPSHOT_FIELDS)),
        'facts' => [[T($s, 'Date'), doc_date($s, today())], [T($s, 'Unpaid invoices'), (string)count($rows)]], 'big' => [T($s, 'Total outstanding'), $total],
        'columns' => [['#', 8.0, 'L', 'no'], [T($s, 'Invoice'), null, 'L', 'description'], [T($s, 'Due date'), 28.0, 'R', 'due'],
            [T($s, 'Total'), 29.0, 'R', 'total'], [T($s, 'Paid'), 27.0, 'R', 'paid'], [T($s, 'Balance'), 30.0, 'R', 'bal']],
        'rows' => $out, 'totals' => $totals, 'blocks' => blocks($s, ['Payment details' => trim($s['payment_info']), 'Notes' => T($s, 'soa_note')])]);
}

// ------------------------------------------------------------------ which document (used by PDF, share text and e-mail)

/** [spec, record] for invoice / quote / receipt / do / statement */
function document(string $kind, int $id): array
{
    $s = settings();
    switch ($kind) {
        case 'invoice':
            $d = load_invoice($id);
            return [invoice_spec($d, $s), $d];
        case 'quote':
            $d = load_quote($id);
            return [quote_spec($d, $s), $d];
        case 'do':
            $d = db()->tx(function () use ($id) {
                if (!load_invoice($id)['do_number']) {
                    db()->update('invoices', $id, ['do_number' => take_number(db(), 'do')]);
                }
                return load_invoice($id);
            });
            return [do_spec($d, $s), $d];
        case 'receipt':
            $p = db()->row('SELECT * FROM {payments} WHERE id=?', [$id]) ?? throw new ApiError('Payment not found.', 404);
            $inv = load_invoice($p['invoice_id']);
            return [receipt_spec($inv, $p, $s), ['pay' => $p, 'inv' => $inv]];
        default:
            [$cu, $rows] = load_statement($id);
            return [statement_spec($cu, $rows, $s), ['customer' => $cu, 'rows' => $rows]];
    }
}

function send_document(string $kind, int $id): void
{
    [$spec] = document($kind, $id);
    send_bytes(render_pdf($spec, settings()), 'application/pdf', $spec['file_title'] . '.pdf', ($_GET['inline'] ?? '') === '1');
}

function share_document(string $kind, int $id, ?bool $remind = null): array
{
    $s = settings();
    [$spec, $d] = document($kind, $id);
    $L = EZ['share_text'][doc_lang($s)];
    $sym = symbol($s);
    $remind ??= ($_GET['remind'] ?? '') === '1';
    $v = ['company' => $s['company_name']];
    $info = trim($s['payment_info']);
    $out = $kind;
    if ($kind === 'quote') {
        $name = $d['customer']['name'] ?? '';
        $email = $d['contact']['email'];
        $key = $remind && $d['status'] !== 'draft' ? 'quote_follow' : 'quote';
        $v += ['no' => $d['number'], 'total' => money($d['total'], $sym), 'valid' => doc_date($s, $d['valid_until'])];
    } elseif ($kind === 'statement') {
        $name = $d['customer']['name'];
        $email = $d['customer']['email'];
        $key = 'statement';
        $v += ['date' => doc_date($s, today()), 'n' => count($d['rows']), 'bal' => money(sum($d['rows'], 'balance'), $sym)];
    } else {
        $inv = $kind === 'receipt' ? $d['inv'] : $d;
        $name = $inv['customer']['name'] ?? '';
        $email = $inv['contact']['email'];
        $v += ['no' => $inv['number'], 'total' => money($inv['total'], $sym), 'bal' => money($inv['balance'], $sym), 'due' => doc_date($s, $inv['due_date'])];
        if ($kind === 'receipt') {
            $key = 'receipt';
            $v += ['rno' => $d['pay']['receipt_no'], 'amt' => money($d['pay']['amount'], $sym), 'date' => doc_date($s, $d['pay']['date'])];
        } else {
            $st = $inv['display_status'];
            $key = in_array($st, ['overdue', 'partial'], true) ? $st : ($remind && $st === 'sent' ? 'due_soon' : 'invoice');
            $out = $key === 'invoice' ? 'invoice' : 'reminder';
            $info = trim(payment_info($inv, $s));
            $link = invoice_link($inv['id'], $s);
        }
    }
    $v += ['hi' => trim((string)$name) !== '' ? fill($L['hi'], ['name' => trim($name)]) : $L['hi0'], 'bye' => fill($L['bye'], ['company' => $s['company_name']]),
        'link' => empty($link) ? '' : fill($L['link'], ['url' => $link]), 'how' => $info !== '' ? fill($L['how'], ['info' => $info]) : ''];
    return ['kind' => $out, 'subject' => fill($L[$key][0], $v), 'message' => fill($L[$key][1], $v), 'email' => (string)$email,
        'smtp_ready' => smtp_ready($s), 'pdf_name' => $spec['file_title'] . '.pdf'];
}

function email_document(string $kind, int $id): array
{
    $b = body();
    [$spec] = document($kind, $id);
    send_email(settings(), str($b, 'to'), str($b, 'subject'), (string)($b['body'] ?? ''), [$spec['file_title'] . '.pdf', render_pdf($spec, settings())]);
    if ($kind === 'invoice' || $kind === 'quote') {
        mark_sent($kind . 's', $id);
    }
    return ['ok' => true];
}

// ------------------------------------------------------------------ preview page

function accent(array $s): string
{
    return preg_match('/^#[0-9a-fA-F]{6}$/D', $s['accent']) ? $s['accent'] : '#035e57';
}

function rgb(string $hex): array
{
    return array_map('hexdec', str_split(ltrim($hex, '#'), 2));
}

function soft(array $rgb): array
{
    return array_map(fn($c) => (int)round(255 - (255 - $c) * 0.07), $rgb);
}

function doc_style(array $s): string
{
    return in_array($s['doc_style'], ['classic', 'minimal', 'bold'], true) ? $s['doc_style'] : 'classic';
}

function esc(mixed $x): string
{
    return htmlspecialchars((string)$x, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function render_html(array $sp, array $s): string
{
    $rows = $sums = $foot = '';
    foreach ($sp['rows'] as $r) {
        $rows .= '<tr><td class="num">' . esc($r['no']) . '</td><td><div class="desc">' . esc($r['description']) . '</div>'
            . ($r['details'] !== '' ? '<div class="det">' . esc($r['details']) . '</div>' : '') . '</td><td class="r">' . esc($r['qty'])
            . '</td><td class="r">' . esc($r['price']) . '</td><td class="r">' . esc($r['amount']) . '</td></tr>';
    }
    foreach ($sp['totals'] as [$lab, $val, $k]) {
        $sums .= '<tr' . ['t' => ' class="tot"', 'b' => ' class="bal"', 'n' => ''][$k] . '><td>' . esc($lab) . '</td><td>' . esc($val) . '</td></tr>';
    }
    foreach ($sp['blocks'] as [$t, $v]) {
        $foot .= '<div><div class="lbl">' . esc($t) . '</div><div class="txt">' . esc($v) . '</div></div>';
    }
    $accent = accent($s);
    $v = [
        'title' => esc($sp['file_title']), 'accent' => $accent, 'soft' => vsprintf('#%02x%02x%02x', soft(rgb($accent))), 'style' => doc_style($s),
        'stampc' => $sp['stamp_kind'] === 'paid' ? '#16a34a' : '#dc2626', 'stamp' => $sp['stamp'] ? '<div class="stamp">' . esc($sp['stamp']) . '</div>' : '',
        'logo' => str_starts_with($s['logo'], 'data:image/') ? '<img src="' . esc($s['logo']) . '" alt="">' : '', 'company' => esc($s['company_name']),
        'company_meta' => esc(company_meta_text($s)), 'doc_title' => esc($sp['title']), 'number' => esc($sp['number']),
        'draft' => $sp['badge'] ? '<div class="draft">' . esc($sp['badge']) . '</div>' : '', 'l_party' => esc($sp['party_label']),
        'cust_name' => esc($sp['party']['name'] ?? ''), 'cust_meta' => esc(customer_meta_text($sp['party'], $s)),
        'l_issue' => esc($sp['facts'][0][0]), 'issue' => esc($sp['facts'][0][1]), 'l_due' => esc($sp['facts'][1][0]), 'due' => esc($sp['facts'][1][1]),
        'l_amount_due' => esc($sp['big'][0]), 'amount_due' => esc($sp['big'][1]),
        'l_desc' => esc($sp['columns'][1][0]), 'l_qty' => esc($sp['columns'][2][0]), 'l_price' => esc($sp['columns'][3][0]), 'l_amount' => esc($sp['columns'][4][0]),
        'rows' => $rows, 'sum_rows' => $sums, 'foot' => $foot ? "<div class=\"foot\">$foot</div>" : '',
        'footer' => esc(join_lines([$s['company_name'], $s['company_email'], $s['company_phone']], ' · ')),
    ];
    return preg_replace_callback('/\$([a-z_]+)/', fn($m) => $v[$m[1]] ?? $m[0], file_get_contents(__DIR__ . '/doc.html'));
}
