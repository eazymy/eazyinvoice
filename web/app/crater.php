<?php
// Move everything over from Crater (version 5 or 6): customers, items, invoices, payments and estimates.
// Crater's database is only read, never changed. Every document keeps the totals it has in Crater, to the cent.
defined('EZ_ROOT') || exit;

/** Connect with the DB_ lines of Crater's .env file. */
function crater_connect(string $env): Store
{
    $v = [];
    foreach (preg_split('/\R/', $env) as $line) {
        if (preg_match('/^\s*(?:export\s+)?(DB_\w+)\s*=\s*(.*?)\s*$/u', $line, $m)) {
            $x = $m[2];
            if (preg_match('/^"((?:[^"\\\\]|\\\\.)*)"/', $x, $q)) {
                $x = preg_replace('/\\\\(["\\\\$])/', '$1', $q[1]);
            } elseif (preg_match("/^'([^']*)'/", $x, $q)) {
                $x = $q[1];
            } else {
                $x = preg_replace('/\s+#.*$/', '', $x);
            }
            $v[$m[1]] = $x;
        }
    }
    if (empty($v['DB_DATABASE']) || empty($v['DB_USERNAME'])) {
        throw new ApiError('DB_DATABASE and DB_USERNAME were not found. Copy the whole .env file of Crater.');
    }
    if (!in_array($v['DB_CONNECTION'] ?? 'mysql', ['mysql', 'mariadb'], true)) {
        throw new ApiError('Only Crater with a MySQL or MariaDB database can be imported.');
    }
    if (!extension_loaded('pdo_mysql')) {
        throw new ApiError('This needs the PHP extension "pdo_mysql". Turn it on in your hosting control panel.');
    }
    $host = ($v['DB_HOST'] ?? '') ?: 'localhost';
    $c = ['host' => $host . (str_starts_with($host, '/') || empty($v['DB_PORT']) ? '' : ":{$v['DB_PORT']}"), 'name' => $v['DB_DATABASE'],
        'user' => $v['DB_USERNAME'], 'pass' => $v['DB_PASSWORD'] ?? ''];
    $error = null;
    foreach (array_unique([$c['host'], $host === 'localhost' ? '127.0.0.1:' . (($v['DB_PORT'] ?? '') ?: 3306) : 'localhost']) as $i => $h) {
        if ($i && !in_array($host, ['localhost', '127.0.0.1'], true)) {
            break;
        }
        try {
            $db = new Store(Store::mysql(['host' => $h] + $c), 'mysql');
            $db->pdo->exec('START TRANSACTION READ ONLY');  // one fixed moment, and nothing can be written
            break;
        } catch (PDOException $e) {
            $db = null;
            $error ??= $e->getMessage();
        }
    }
    if (!$db) {
        throw new ApiError("Cannot open Crater's database." . ' (' . mb_substr(preg_replace('/^SQLSTATE\S* /', '', $error), 0, 200) . ')');
    }
    if (!$db->columns('customers') || !$db->columns('invoices') || !$db->columns('company_settings')) {
        throw new ApiError($db->columns('invoices') ? 'This Crater is too old. Update it to version 6 first, then try again.' : 'This is not a Crater database.');
    }
    return $db;
}

/** Crater keeps notes as HTML from its text editor. */
function crater_text(?string $html, array $fields = []): string
{
    $x = strtr((string)$html, array_map(fn($f) => esc((string)$f), $fields));
    $x = preg_replace('/\{[A-Z0-9_]+\}/', '', $x);
    if (preg_match('/<\w[^>]*>/', $x)) {
        $x = preg_replace('/\s*\R\s*/', ' ', $x);
        $x = preg_replace(['#</p>\s*</li>#i', '/<li\b[^>]*>/i', '#<br\s*/?>|</(p|div|li|h\d|tr|blockquote|pre)>#i'], ['</li>', '- ', "\n"], $x);
        $x = strip_tags($x);
    }
    $x = str_replace("\u{a0}", ' ', html_entity_decode($x, ENT_QUOTES | ENT_HTML5, 'UTF-8'));
    return trim(preg_replace(["/[ \t]+\n/", "/\n{3,}/"], ["\n", "\n\n"], str_replace("\r", '', $x)));
}

function crater_address(?array $a, array $countries, mixed $home = null): string
{
    return $a ? join_lines([$a['address_street_1'], $a['address_street_2'], trim("{$a['zip']} {$a['city']}"), $a['state'],
        $a['country_id'] && $a['country_id'] != $home ? $countries[$a['country_id']] ?? '' : '']) : '';
}

/** The tax rate to show: Crater's own percent when it gives the same tax, otherwise (mixed taxes) the rate that does. */
function crater_rate(int $taxable, int $tax, float $percent): float
{
    if ($tax <= 0 || $taxable <= 0) {
        return 0.0;
    }
    if (abs(round_even($taxable * $percent / 100) - $tax) <= 1) {
        return $percent;
    }
    for ($d = 2; $d < 10; $d++) {
        $r = round($tax / $taxable * 100, $d);
        if (round_even($taxable * $r / 100) === $tax) {
            break;
        }
    }
    return $r;
}

/** One Crater invoice or estimate as [fields, lines, does editing it give the same total]. */
function crater_document(array $d, array $rows, array $taxes, array $extra, array $s): array
{
    $items = [];
    $itemTaxes = [];
    foreach ($rows as $r) {
        $qty = (float)$r['quantity'];
        $price = (int)$r['price'];
        $total = (int)$r['total'];
        $unit = trim((string)$r['unit_name']);
        $lines = [crater_text($r['description']), ...($extra['items'][$r['id']] ?? [])];
        $full = fmt_g($qty) . ($unit === '' ? '' : " $unit") . ' × ' . number_format($price / 100, 2);
        if ((int)$r['discount_val'] > 0) {
            $lines[] = "$full, " . T($s, 'Discount') . ' ' . ($r['discount_type'] === 'percentage' ? fmt_g((float)$r['discount']) . '%'
                : number_format($r['discount_val'] / 100, 2));
        } elseif ($unit !== '') {
            $lines[] = fmt_g($qty) . " $unit";
        }
        if (abs(round_even($qty * $price) - $total) > 1) {  // a discount on this line: the price after discount, or one lump sum
            $p = $qty > 0 ? (int)round($total / $qty) : 0;
            if (round_even($qty * $p) === $total) {
                $price = $p;
            } else {
                if ((int)$r['discount_val'] <= 0) {
                    $lines[] = $full;
                }
                [$qty, $price] = [1.0, $total];
            }
        }
        $items[] = ['description' => crater_text($r['name']) ?: '—', 'details' => mb_substr(join_lines($lines), 0, 15000), 'qty' => $qty,
            'unit_price' => $price, 'amount' => $total, 'class_code' => ''];
        array_push($itemTaxes, ...($taxes['item'][$r['id']] ?? []));
    }
    $sub = (int)$d['sub_total'];
    $disc = min((int)$d['discount_val'], $sub);
    $tax = (int)$d['tax'];
    $total = (int)$d['total'];
    $pct = (float)$d['discount'];
    $type = $disc > 0 && ($d['discount_type'] !== 'percentage' || abs(round_even($sub * $pct / 100) - $disc) > 1) ? 'fixed' : 'percent';
    $value = $type === 'fixed' ? (float)$disc : ($disc > 0 ? $pct : 0.0);
    $names = [];
    foreach ([...($taxes['doc'][$d['id']] ?? []), ...$itemTaxes] as $t) {
        $k = trim($t['name']) . ' ' . fmt_g((float)$t['percent']) . '%';
        $names[$k] ??= ['name' => trim($t['name']), 'percent' => (float)$t['percent'], 'amount' => 0];
        $names[$k]['amount'] += (int)$t['amount'];
    }
    $names = array_filter($names, fn($t) => $t['amount'] > 0);
    $rate = crater_rate($sub - $disc, $tax, array_sum(array_column($names, 'percent')));
    $notes = [crater_text($d['notes'], $extra['fields'])];
    if (count($names) > 1) {
        $notes[] = implode("\n", array_map(fn($k, $t) => "$k: " . number_format($t['amount'] / 100, 2), array_keys($names), $names));
    }
    if (trim((string)$d['reference_number']) !== '') {
        $notes[] = 'Ref: ' . trim($d['reference_number']);
    }
    array_push($notes, ...$extra['doc']);
    $f = ['issue_date' => $d['issue_date'], 'discount_type' => $type, 'discount_value' => $value,
        'tax_label' => mb_substr(implode(' + ', array_unique(array_column($names, 'name'))), 0, 60) ?: ($rate > 0 ? 'Tax' : $s['tax_label']),
        'tax_rate' => $rate, 'notes' => mb_substr(join_lines($notes, "\n\n"), 0, 15000), 'terms' => '', 'subtotal' => $sub, 'discount_total' => $disc,
        'tax_total' => $tax, 'total' => $total, 'created_at' => $d['created_at'] ?: now_utc(), 'updated_at' => $d['updated_at'] ?: now_utc()];
    return [$f, $items, abs(compute_totals($items, $type, $value, $rate)['total'] - $total) <= max(1, count($items))];
}

/** Read Crater into a list of companies, ready for crater_write(). Eazy Invoice has one currency per company, so each currency becomes its own. */
function crater_read(Store $c): array
{
    function_exists('set_time_limit') && @set_time_limit(600);
    $group = function (array $rows, string $k): array {
        $out = [];
        foreach ($rows as $r) {
            $out[$r[$k]][] = $r;
        }
        return $out;
    };
    $currencies = array_column($c->all('SELECT id, code, symbol FROM {currencies}'), null, 'id');
    $countries = array_column($c->all('SELECT id, name FROM {countries}'), 'name', 'id');
    $methods = array_column($c->all('SELECT id, name FROM {payment_methods}'), 'name', 'id');
    $units = array_column($c->all('SELECT id, name FROM {units}'), 'name', 'id');
    $custom = [];
    foreach ($c->all('SELECT v.*, f.label, f.slug FROM {custom_field_values} v JOIN {custom_fields} f ON f.id=v.custom_field_id ORDER BY f.`order`, v.id') as $v) {
        $a = match ($v['type']) {
            'Phone', 'Number' => $v['number_answer'],
            'Switch' => $v['boolean_answer'] === null ? null : ($v['boolean_answer'] ? '✓' : '✗'),
            'Date' => $v['date_answer'], 'Time' => $v['time_answer'], 'DateTime' => $v['date_time_answer'],
            default => $v['string_answer'],
        };
        if (trim((string)$a) !== '') {
            $custom[preg_replace('/^.*\\\\/', '', $v['custom_field_valuable_type'])][$v['custom_field_valuable_id']][] = [$v['label'], trim((string)$a), $v['slug']];
        }
    }
    $answers = fn(string $type, mixed $id) => array_map(fn($x) => "$x[0]: $x[1]", $custom[$type][$id] ?? []);
    $lineExtra = fn(string $type) => array_map(fn($l) => array_map(fn($x) => "$x[0]: $x[1]", $l), $custom[$type] ?? []);
    $lineExtras = ['invoice' => $lineExtra('InvoiceItem'), 'estimate' => $lineExtra('EstimateItem')];
    $lines = $taxes = [];
    foreach (['invoice', 'estimate'] as $k) {
        $lines[$k] = $group($c->all("SELECT * FROM {{$k}_items} WHERE {$k}_id IS NOT NULL ORDER BY id"), "{$k}_id");
        $taxes[$k] = ['doc' => $group($c->all("SELECT * FROM {taxes} WHERE {$k}_id IS NOT NULL AND {$k}_item_id IS NULL ORDER BY id"), "{$k}_id"),
            'item' => $group($c->all("SELECT * FROM {taxes} WHERE {$k}_item_id IS NOT NULL ORDER BY id"), "{$k}_item_id")];
    }
    $out = [];
    foreach ($c->all('SELECT * FROM {companies} ORDER BY id') as $co) {
        $cid = (int)$co['id'];
        $set = array_column($c->all('SELECT `option`, `value` FROM {company_settings} WHERE company_id=?', [$cid]), 'value', 'option');
        $base = (int)($set['currency'] ?? 0);
        $home = $c->row('SELECT * FROM {addresses} WHERE company_id=? AND customer_id IS NULL AND user_id IS NULL ORDER BY id DESC', [$cid]);
        $customers = array_column($c->all('SELECT * FROM {customers} WHERE company_id=? ORDER BY id', [$cid]), null, 'id');
        $addresses = [];
        foreach ($c->all('SELECT a.* FROM {addresses} a JOIN {customers} cu ON cu.id=a.customer_id WHERE cu.company_id=? ORDER BY a.id', [$cid]) as $a) {
            $addresses[$a['customer_id']][$a['type']] = $a;
        }
        $docs = ['invoice' => $c->all('SELECT *, invoice_date AS issue_date, invoice_number AS number FROM {invoices} WHERE company_id=? ORDER BY invoice_date, id', [$cid]),
            'estimate' => $c->all('SELECT *, estimate_date AS issue_date, estimate_number AS number FROM {estimates} WHERE company_id=? ORDER BY estimate_date, id', [$cid])];
        if (!$docs['invoice'] && !$docs['estimate'] && !$customers) {
            continue;
        }
        $payments = $group($c->all('SELECT * FROM {payments} WHERE company_id=? ORDER BY payment_date, id', [$cid]), 'invoice_id');
        $cur = fn(array $d) => (int)($d['currency_id'] ?: ($customers[$d['customer_id']]['currency_id'] ?? 0) ?: $base);
        $used = [];  // customer => currencies
        $all = [$base => true];
        foreach ([...$docs['invoice'], ...$docs['estimate']] as $d) {
            $all[$cur($d)] = true;
            $used[$d['customer_id']][$cur($d)] = true;
        }
        foreach (array_keys($all) as $money) {
            $code = $currencies[$money]['code'] ?? 'MYR';
            $s = ['company_name' => $co['name'] . ($money === $base ? '' : " ($code)"), 'company_address' => crater_address($home, $countries),
                'company_phone' => (string)($home['phone'] ?? ''), 'currency' => $code, 'currency_symbol' => ($currencies[$money]['symbol'] ?? '') ?: $code];
            if (($set['invoice_set_due_date_automatically'] ?? '') === 'YES' && ctype_digit((string)($set['invoice_due_date_days'] ?? ''))) {
                $s['default_due_days'] = $set['invoice_due_date_days'];
            }
            $x = ['settings' => $s, 'customers' => [], 'products' => [], 'invoices' => [], 'quotes' => [], 'check' => [], 'renamed' => [],
                'unlinked' => 0, 'due' => 0, 'skipped' => []];
            foreach ($customers as $id => $cu) {
                if (!isset($used[$id][$money]) && ($money !== $base || isset($used[$id]))) {
                    continue;
                }
                $bill = $addresses[$id]['billing'] ?? null;
                $ship = $addresses[$id]['shipping'] ?? null;
                [$at, $to] = [crater_address($bill, $countries, $home['country_id'] ?? null), crater_address($ship, $countries, $home['country_id'] ?? null)];
                $notes = [(string)$cu['website'], $to !== '' && $to !== $at ? "Shipping address:\n" . join_lines([$ship['name'], $to, $ship['phone']]) : '', ...$answers('Customer', $id)];
                foreach ($payments[''] ?? [] as $p) {  // money received that Crater did not link to an invoice
                    if ($p['customer_id'] == $id && ($p['currency_id'] ?: $money) == $money) {
                        $notes[] = "Payment {$p['payment_number']}, {$p['payment_date']}, {$s['currency_symbol']} " . number_format($p['amount'] / 100, 2) . ' (not linked to an invoice)';
                        $x['unlinked']++;
                    }
                }
                $contact = trim((string)$cu['contact_name']);
                $x['customers'][$id] = ['name' => clip($cu['name']) ?: '—', 'company' => clip($cu['company_name'] ?: ($contact === $cu['name'] ? '' : $contact)),
                    'email' => clip($cu['email']), 'phone' => clip($cu['phone'] ?: ($bill['phone'] ?? '')), 'address' => $at,
                    'notes' => mb_substr(join_lines($notes), 0, 15000), 'created_at' => $cu['created_at'] ?: now_utc()];
            }
            if ($money === $base) {
                foreach ($c->all('SELECT * FROM {items} WHERE company_id=? ORDER BY id', [$cid]) as $r) {
                    $x['products'][] = ['name' => clip($r['name']), 'description' => crater_text($r['description']), 'unit' => clip($units[$r['unit_id']] ?? ''),
                        'price' => (int)$r['price'], 'created_at' => $r['created_at'] ?: now_utc()];
                }
                foreach (['expenses', 'recurring_invoices'] as $t) {
                    $x['skipped'][$t] = $c->columns($t) ? (int)$c->val("SELECT COUNT(*) FROM {{$t}} WHERE company_id=?", [$cid]) : 0;
                }
            }
            foreach (['invoice' => 'invoices', 'estimate' => 'quotes'] as $k => $table) {
                $seen = [];
                foreach ($docs[$k] as $d) {
                    if ($cur($d) !== $money) {
                        continue;
                    }
                    $cu = $customers[$d['customer_id']] ?? null;
                    $fields = ['{COMPANY_NAME}' => $co['name'], '{COMPANY_PHONE}' => $home['phone'] ?? '', '{CONTACT_DISPLAY_NAME}' => $cu['name'] ?? '',
                        '{PRIMARY_CONTACT_NAME}' => $cu['contact_name'] ?? '', '{CONTACT_EMAIL}' => $cu['email'] ?? '', '{CONTACT_PHONE}' => $cu['phone'] ?? '',
                        '{CONTACT_WEBSITE}' => $cu['website'] ?? '', '{' . strtoupper($k) . '_NUMBER}' => $d['number'], '{' . strtoupper($k) . '_REF_NUMBER}' => $d['reference_number'],
                        '{' . strtoupper($k) . '_DATE}' => $d['issue_date'], '{INVOICE_DUE_DATE}' => $d['due_date'] ?? '', '{ESTIMATE_EXPIRY_DATE}' => $d['expiry_date'] ?? ''];
                    foreach ($custom[ucfirst($k)][$d['id']] ?? [] as $f) {
                        $fields['{' . $f[2] . '}'] = $f[1];
                    }
                    [$f, $items, $same] = crater_document($d, $lines[$k][$d['id']] ?? [], $taxes[$k],
                        ['items' => $lineExtras[$k], 'fields' => $fields, 'doc' => $answers(ucfirst($k), $d['id'])], $s + settings());
                    $number = $want = clip($d['number']) ?: "#{$d['id']}";
                    for ($n = 2; isset($seen[$number]); $n++) {
                        $number = "$want-$n";
                    }
                    if ($number !== $want) {
                        $x['renamed'][] = $number;
                    }
                    $seen[$number] = true;
                    if (!$same) {
                        $x['check'][] = $number;
                    }
                    $doc = ['customer' => $d['customer_id'], 'items' => $items, 'payments' => []];
                    if ($k === 'estimate') {
                        $st = match ($d['status']) {
                            'DRAFT' => 'draft', 'ACCEPTED' => 'accepted', 'REJECTED' => 'declined', default => 'sent',
                        };
                        $f += ['valid_until' => $d['expiry_date']];
                    } else {
                        $paid = 0;
                        foreach ($payments[$d['id']] ?? [] as $p) {
                            $paid += (int)$p['amount'];
                            $doc['payments'][] = ['date' => $p['payment_date'], 'amount' => (int)$p['amount'], 'method' => clip($methods[$p['payment_method_id']] ?? ''),
                                'note' => crater_text($p['notes']), 'receipt_no' => clip($p['payment_number']), 'created_at' => $p['created_at'] ?: now_utc()];
                        }
                        $gap = (int)$d['total'] - (int)$d['due_amount'] - $paid;
                        if ($gap > 0) {  // "Mark as paid" in Crater records no payment
                            $doc['payments'][] = ['date' => $d['issue_date'], 'amount' => $gap, 'method' => '', 'note' => 'Marked as paid in Crater', 'receipt_no' => ''];
                            $paid += $gap;
                        } elseif ($gap < 0) {
                            $x['check'][] = $number;
                        }
                        $x['due'] += (int)$d['due_amount'];
                        $st = $d['status'] === 'DRAFT' && !$paid ? 'draft' : 'sent';
                        $f += ['due_date' => $d['due_date'], 'paid_total' => $paid];
                    }
                    $x[$table][] = $doc + ['fields' => ['number' => $number, 'status' => $st, 'sent_at' => $st === 'draft' ? null : $d['issue_date'] . ' 00:00:00'] + $f];
                }
            }
            $x['settings'] += crater_numbering($x);
            $x['check'] = array_values(array_unique($x['check']));
            if ($money !== $base || $x['invoices'] || $x['quotes'] || $x['customers']) {
                $out[] = $x;
            }
        }
    }
    return $out ?: throw new ApiError('There is nothing to bring over: this Crater has no customers and no invoices.');
}

function clip(mixed $s): string
{
    return mb_substr(trim((string)$s), 0, 190);
}

/** Go on numbering where Crater stopped, and offer the tax of the last invoice as the usual one. */
function crater_numbering(array $x): array
{
    $receipts = [];
    foreach ($x['invoices'] as $d) {
        array_push($receipts, ...array_filter(array_column($d['payments'], 'receipt_no')));
    }
    sort($receipts, SORT_NATURAL);
    $numbers = fn(string $t) => array_column(array_column($x[$t], 'fields'), 'number');
    $s = [];
    foreach (['invoice' => $numbers('invoices'), 'quote' => $numbers('quotes'), 'receipt' => $receipts] as $kind => $list) {
        [$pkey, $nkey] = NUMBER_SERIES[$kind];
        foreach (array_reverse($list) as $last) {
            if (in_array($last, $x['renamed'], true) || !preg_match('/^(.*?)(\d{1,10})$/Du', $last, $m)) {
                continue;
            }
            $next = 1;
            foreach ($list as $n) {
                $rest = str_starts_with($n, $m[1]) ? substr($n, strlen($m[1])) : '';
                if (ctype_digit($rest) && strlen($rest) <= 10) {
                    $next = max($next, (int)$rest + 1);
                }
            }
            $s += [$pkey => $m[1], $nkey => (string)$next, 'number_padding' => (string)strlen($m[2])];
            break;
        }
    }
    foreach (array_reverse($x['invoices']) as $d) {
        if ($d['fields']['tax_rate'] > 0) {
            return $s + ['tax_label' => $d['fields']['tax_label'], 'default_tax_rate' => fmt_g($d['fields']['tax_rate'])];
        }
    }
    return $s;
}

/** Put one company from crater_read() into an empty company here. */
function crater_write(Store $db, array $x, array $keep): void
{
    $db->tx(function () use ($db, $x, $keep) {
        $s = $x['settings'];
        foreach (['company_name', 'company_address', 'company_phone', 'default_due_days', 'tax_label', 'default_tax_rate'] as $k) {
            if (isset($s[$k], $keep[$k]) && $keep[$k] !== '' && $keep[$k] !== EZ['settings'][$k]) {
                unset($s[$k]);  // already filled in here
            }
        }
        $db->set(['onboarded' => '1'] + $s);
        $ids = $snap = [];
        foreach ($x['customers'] as $id => $cu) {
            $ids[$id] = $db->insert('customers', $cu);
            $snap[$id] = json_encode(array_intersect_key($cu + array_fill_keys(SNAPSHOT_FIELDS, ''), array_flip(SNAPSHOT_FIELDS)));
        }
        foreach ($x['products'] as $p) {
            $db->insert('products', $p);
        }
        foreach (['invoices' => ['invoice_items', 'invoice_id'], 'quotes' => ['quote_items', 'quote_id']] as $table => [$lines, $fk]) {
            foreach ($x[$table] as $d) {
                $id = $db->insert($table, ['customer_id' => $ids[$d['customer']] ?? null, 'customer_snapshot' => $snap[$d['customer']] ?? '{}'] + $d['fields']);
                foreach ($d['items'] as $i => $it) {
                    $db->insert($lines, [$fk => $id, 'position' => $i] + $it);
                }
                foreach ($d['payments'] as $p) {
                    $db->insert('payments', ['invoice_id' => $id] + ($p['receipt_no'] === '' ? ['receipt_no' => take_number($db, 'receipt')] : []) + $p);
                }
            }
        }
    });
}

function crater_counts(array $x): array
{
    return ['name' => $x['settings']['company_name'], 'currency' => $x['settings']['currency'], 'symbol' => $x['settings']['currency_symbol'],
        'invoices' => count($x['invoices']), 'quotes' => count($x['quotes']), 'customers' => count($x['customers']), 'products' => count($x['products']),
        'payments' => array_sum(array_map(fn($d) => count($d['payments']), $x['invoices'])),
        'total' => sum(array_column($x['invoices'], 'fields'), 'total'), 'due' => $x['due'],
        'next' => ($x['settings']['invoice_prefix'] ?? '') === '' && !isset($x['settings']['next_number']) ? ''
            : $x['settings']['invoice_prefix'] . str_pad($x['settings']['next_number'], (int)$x['settings']['number_padding'], '0', STR_PAD_LEFT)];
}

/** Nothing to lose here yet, so the first company can go straight into the open one. */
function crater_target_is_open(): bool
{
    foreach (['invoices', 'quotes', 'customers', 'products'] as $t) {
        if (db()->row("SELECT id FROM {{$t}} LIMIT 1")) {
            return false;
        }
    }
    return true;
}

function api_crater_check(): array
{
    $list = crater_read(crater_connect(str(body(), 'env')));
    return ['companies' => array_map('crater_counts', $list), 'into_open' => crater_target_is_open()];
}

function api_crater_import(): array
{
    $list = crater_read(crater_connect(str(body(), 'env')));
    $now = db()->get();
    $now += ['company_name' => ''];
    $open = crater_target_is_open();
    $made = $result = [];
    try {
        foreach ($list as $i => $x) {
            $keep = $now;
            if ($i || !$open) {
                $made[] = $cid = new_company();
                // the same business again (or "Name (USD)"): it keeps the logo, style and e-mail settings made here
                $same = str_starts_with(mb_strtolower($x['settings']['company_name']) . ' (', mb_strtolower(trim($now['company_name'])) . ' (');
                $keep = $same ? array_diff_key($now, ['web_schema' => 1, 'onboarded' => 1, 'company_name' => 1]) : [];
                open_company($cid)->set($keep);
            } else {
                $cid = current_company();
            }
            crater_write(open_company($cid), $x, $keep);
            $db = open_company($cid);
            $got = $db->row("SELECT COUNT(*) AS n, COALESCE(SUM(total),0) AS total, COALESCE(SUM(total-paid_total),0) AS due FROM {invoices}");
            $want = crater_counts($x);
            $result[] = ['id' => $cid, 'same' => (int)$got['n'] === $want['invoices'] && (int)$got['total'] === $want['total'] && (int)$got['due'] === $want['due'],
                'check' => $x['check'], 'renamed' => $x['renamed'], 'unlinked' => $x['unlinked'], 'skipped' => $x['skipped'],
                'got' => array_map('intval', $got), 'name' => $db->get()['company_name']] + $want;
        }
        $reg = load_registry();
        array_push($reg['order'], ...$made);
        $reg['active'] = $result[0]['id'];
        save_registry($reg);
    } catch (Throwable $e) {
        foreach ($made as $cid) {
            erase_company($cid);
        }
        throw $e;
    }
    current_company($result[0]['id']);
    return ['companies' => $result];
}
