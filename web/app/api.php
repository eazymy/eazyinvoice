<?php
// The app's functions: customers, items, invoices, quotations, payments, reports, export. Same rules and same answers as the
// Windows app (eazy_invoice.py); build-tools/test_web.py compares the two.
defined('EZ_ROOT') || exit;

const CUSTOMER_FIELDS = ['name', 'company', 'email', 'phone', 'address', 'tax_id', 'notes', 'id_type', 'id_no', 'sst_no'];
const SNAPSHOT_FIELDS = ['name', 'company', 'email', 'phone', 'address', 'tax_id', 'id_type', 'id_no', 'sst_no'];
const COPY_FIELDS = ['customer_id', 'customer_snapshot', 'discount_type', 'discount_value', 'tax_label', 'tax_rate',
    'notes', 'terms', 'subtotal', 'discount_total', 'tax_total', 'total'];
const NUMBER_SERIES = [  // kind: prefix setting, next setting, table, column
    'invoice' => ['invoice_prefix', 'next_number', 'invoices', 'number'],
    'receipt' => ['receipt_prefix', 'next_receipt', 'payments', 'receipt_no'],
    'do' => ['do_prefix', 'next_do', 'invoices', 'do_number'],
    'quote' => ['quote_prefix', 'next_quote', 'quotes', 'number'],
];

// ------------------------------------------------------------------ helpers

function str(array $b, string $k): string
{
    $v = $b[$k] ?? '';
    return is_scalar($v) ? trim((string)$v) : '';
}

function to_float(mixed $v, float $default = 0.0): float
{
    return is_int($v) || is_float($v) || (is_string($v) && is_numeric(trim($v))) ? (float)$v : $default;
}

/** Round half to even, exactly like Python, so both versions give the same cents. */
function round_even(float $x): int
{
    $f = floor($x);
    $d = $x - $f;
    return (int)($d > 0.5 || ($d === 0.5 && fmod($f, 2.0) !== 0.0) ? $f + 1 : $f);
}

function to_int(mixed $v, int $default = 0): int
{
    $f = to_float($v, NAN);
    return is_nan($f) || abs($f) > 9e15 ? $default : round_even($f);
}

function valid_date(mixed $s): ?string
{
    return is_string($s) && preg_match('/^(\d{4})-(\d\d)-(\d\d)$/D', $s, $m) && checkdate((int)$m[2], (int)$m[3], (int)$m[1]) ? $s : null;
}

function today(): string
{
    return date('Y-m-d');
}

function now_utc(): string
{
    return gmdate('Y-m-d H:i:s');
}

function add_days(string $iso, int $n): string
{
    return (new DateTimeImmutable($iso))->modify(sprintf('%+d days', $n))->format('Y-m-d');
}

/** Days from today to a date (negative = past), or null. */
function days_until(?string $iso): ?int
{
    return valid_date($iso) ? (int)(new DateTimeImmutable(today()))->diff(new DateTimeImmutable($iso))->format('%r%a') : null;
}

function due_after(array $s, string $key, int $default): string
{
    return add_days(today(), to_int($s[$key] ?? null, $default));
}

function sum(array $rows, string $key): int
{
    return (int)array_sum(array_column($rows, $key));
}

function money(int $cents, string $sym): string
{
    return ($cents < 0 ? '-' : '') . $sym . ' ' . number_format(abs($cents) / 100, 2, '.', ',');
}

/** A plain number with at most 6 significant digits (Python's %g). */
function fmt_g(float $q): string
{
    if (abs($q - round($q)) < 1e-9) {
        return (string)(int)round($q);
    }
    $dec = max(0, 5 - (int)floor(log10(abs($q))));
    return rtrim(rtrim(number_format($q, $dec, '.', ''), '0'), '.');
}

function symbol(array $s): string
{
    return $s['currency_symbol'] ?: $s['currency'];
}

// ------------------------------------------------------------------ numbers

function peek_number(Store $db, string $kind, ?int &$n = null): string
{
    [$pkey, $nkey, $table, $col] = NUMBER_SERIES[$kind];
    $s = $db->get() + EZ['settings'];
    $pad = max(min(to_int($s['number_padding'], 4), 10), 1);
    $n = max(to_int($s[$nkey], 1), 1);
    while (true) {
        $num = $s[$pkey] . str_pad((string)$n, $pad, '0', STR_PAD_LEFT);
        if (!$db->row("SELECT id FROM {{$table}} WHERE $col COLLATE NOCASE=?", [$num])) {
            return $num;
        }
        $n++;
    }
}

function take_number(Store $db, string $kind): string
{
    $num = peek_number($db, $kind, $n);
    $db->set([NUMBER_SERIES[$kind][1] => $n + 1]);
    return $num;
}

/** After saving a number typed by hand, move the series on past it. */
function bump_series(Store $db, string $kind, string $number): void
{
    [$pkey, $nkey] = NUMBER_SERIES[$kind];
    $s = $db->get() + EZ['settings'];
    $rest = str_starts_with($number, $s[$pkey]) ? substr($number, strlen($s[$pkey])) : '';
    if (ctype_digit($rest) && strlen($rest) < 16 && (int)$rest + 1 > to_int($s[$nkey], 1)) {
        $db->set([$nkey => (int)$rest + 1]);
    }
}

function api_next_number(): array
{
    return ['number' => peek_number(db(), ($_GET['kind'] ?? '') === 'quote' ? 'quote' : 'invoice')];
}

// ------------------------------------------------------------------ totals and rows

function compute_totals(array $items, string $type, float $value, float $rate): array
{
    $sub = sum($items, 'amount');
    $disc = $type === 'fixed' ? min(max(to_int($value), 0), $sub) : round_even($sub * min(max($value, 0), 100) / 100);
    $tax = round_even(($sub - $disc) * max($rate, 0) / 100);
    return ['subtotal' => $sub, 'discount_total' => $disc, 'tax_total' => $tax, 'total' => $sub - $disc + $tax];
}

function display_status(array $d): string
{
    return match (true) {
        in_array($d['status'], ['void', 'draft'], true) => $d['status'],
        $d['paid_total'] >= $d['total'] => 'paid',
        $d['paid_total'] > 0 => 'partial',
        $d['due_date'] && $d['due_date'] < today() => 'overdue',
        default => 'sent',
    };
}

function with_customer(array $d): array
{
    $d['customer'] = json_decode($d['customer_snapshot'] ?: '{}', true) ?: [];
    $d['customer_name'] = ($d['customer']['name'] ?? '') ?: '—';
    unset($d['customer_snapshot']);
    return $d;
}

function inv_dict(array $r): array
{
    $d = with_customer($r);
    $d['display_status'] = display_status($d);
    $d['balance'] = $d['status'] === 'void' ? 0 : max($d['total'] - $d['paid_total'], 0);
    return $d;
}

function quote_dict(array $r): array
{
    $d = with_customer($r);
    $d['display_status'] = $d['invoice_id'] ? 'invoiced'
        : ($d['status'] === 'sent' && $d['valid_until'] && $d['valid_until'] < today() ? 'expired' : $d['status']);
    return $d;
}

/** Phone and e-mail as they are now (they may have been added after the document was made). */
function contact_of(array $d): array
{
    $cu = $d['customer_id'] ? db()->row('SELECT phone, email FROM {customers} WHERE id=?', [$d['customer_id']]) : null;
    return ['phone' => ($cu['phone'] ?? '') ?: ($d['customer']['phone'] ?? ''), 'email' => ($cu['email'] ?? '') ?: ($d['customer']['email'] ?? '')];
}

function load_invoice(int $id): array
{
    $r = db()->row('SELECT * FROM {invoices} WHERE id=?', [$id]) ?? throw new ApiError('Invoice not found.', 404);
    $d = inv_dict($r);
    $d['contact'] = contact_of($d);
    $d['items'] = db()->all('SELECT * FROM {invoice_items} WHERE invoice_id=? ORDER BY position,id', [$id]);
    $d['payments'] = db()->all('SELECT * FROM {payments} WHERE invoice_id=? ORDER BY date DESC,id DESC', [$id]);
    $d['quote'] = db()->row('SELECT id, number FROM {quotes} WHERE invoice_id=? ORDER BY id LIMIT 1', [$id]);
    $d['mails'] = db()->all('SELECT * FROM {mails} WHERE invoice_id=? ORDER BY id', [$id]);
    return $d;
}

function load_quote(int $id): array
{
    $r = db()->row('SELECT * FROM {quotes} WHERE id=?', [$id]) ?? throw new ApiError('Quotation not found.', 404);
    $d = quote_dict($r);
    $d['contact'] = contact_of($d);
    $d['items'] = db()->all('SELECT * FROM {quote_items} WHERE quote_id=? ORDER BY position,id', [$id]);
    $d['invoice_number'] = $d['invoice_id'] ? db()->val('SELECT number FROM {invoices} WHERE id=?', [$d['invoice_id']]) : null;
    return $d;
}

// ------------------------------------------------------------------ dashboard

function all_invoices(): array
{
    return array_map('inv_dict', db()->all('SELECT * FROM {invoices} ORDER BY issue_date DESC, id DESC'));
}

function starting(array $rows, string $col, string $prefix): array
{
    return array_filter($rows, fn($r) => str_starts_with((string)$r[$col], $prefix));
}

function api_dashboard(): array
{
    $rows = all_invoices();
    $pays = db()->all('SELECT date, amount FROM {payments}');
    $customers = (int)db()->val('SELECT COUNT(*) FROM {customers}');
    $quotes = array_map('quote_dict', db()->all("SELECT * FROM {quotes} WHERE status='sent' AND invoice_id IS NULL"));
    $active = array_values(array_filter($rows, fn($r) => !in_array($r['status'], ['draft', 'void'], true)));
    $overdue = array_values(array_filter($active, fn($r) => $r['display_status'] === 'overdue'));
    $monthly = [];
    for ($i = 5; $i >= 0; $i--) {
        $m = (new DateTimeImmutable(date('Y-m-01')))->modify("-$i months");
        $k = $m->format('Y-m');
        $monthly[] = ['label' => $m->format('M'), 'received' => sum(starting($pays, 'date', $k), 'amount'),
            'invoiced' => sum(starting($active, 'issue_date', $k), 'total')];
    }
    $attention = $overdue;
    usort($attention, fn($a, $b) => (string)$a['due_date'] <=> (string)$b['due_date']);
    return [
        'stats' => ['outstanding' => sum($active, 'balance'), 'overdue' => sum($overdue, 'balance'), 'overdue_count' => count($overdue),
            'received_month' => sum(starting($pays, 'date', date('Y-m')), 'amount'),
            'invoiced_year' => sum(starting($active, 'issue_date', date('Y')), 'total'),
            'invoice_count' => count($rows), 'customer_count' => $customers,
            'unpaid_count' => count(array_filter($active, fn($r) => $r['balance'] > 0))],
        'monthly' => $monthly, 'recent' => array_slice($rows, 0, 6), 'attention' => array_slice($attention, 0, 5),
        'mail_failed' => db()->all("SELECT i.id, i.number, m.note FROM {mails} m JOIN {invoices} i ON i.id=m.invoice_id WHERE m.status='failed' AND m.updated_at>=? ORDER BY m.id DESC",
            [add_days(today(), -7)]),
        'todo' => todo_list($rows, $quotes), 'guide' => guide_state($rows, $customers, count($pays)),
    ];
}

function todo_list(array $rows, array $quotes): array
{
    $out = [];
    $add = function (string $kind, array $r, int $amount, string $reason, int $days, array $order) use (&$out) {
        $out[] = ['kind' => $kind, 'id' => $r['id'], 'number' => $r['number'], 'customer_name' => $r['customer_name'],
            'amount' => $amount, 'reason' => $reason, 'days' => $days, 'order' => $order];
    };
    foreach ($rows as $r) {
        $d = days_until($r['due_date']);
        if (!in_array($r['status'], ['draft', 'void'], true) && $r['balance'] > 0 && $d !== null && $d <= 3) {
            $add('invoice', $r, $r['balance'], $d < 0 ? 'overdue' : 'due', abs($d), [$d < 0 ? 0 : 1, $d]);
        }
    }
    foreach ($quotes as $q) {
        $d = days_until($q['valid_until']);
        if ($d !== null && $d >= 0 && $d <= 3) {
            $add('quote', $q, $q['total'], 'quote', $d, [2, $d]);
        }
    }
    foreach ($rows as $r) {
        if ($r['status'] === 'draft') {
            $add('invoice', $r, $r['total'], 'draft', 0, [3, 0]);
        }
    }
    usort($out, fn($a, $b) => $a['order'] <=> $b['order']);
    return ['items' => array_map(fn($x) => array_diff_key($x, ['order' => 1]), array_slice($out, 0, 8)), 'count' => count($out)];
}

function guide_state(array $rows, int $customers, int $payments): array
{
    $s = settings();
    $first = function (callable $f) use ($rows) {
        foreach ($rows as $r) {
            if ($f($r)) {
                return $r['id'];
            }
        }
        return null;
    };
    return [
        'dismissed' => $s['guide_dismissed'] === '1',
        'profile' => trim($s['company_address']) !== '' && ($s['company_phone'] || $s['company_email']),
        'payment' => trim($s['payment_info']) !== '', 'customer' => $customers > 0, 'invoice' => (bool)$rows,
        'sent' => $first(fn($r) => $r['status'] !== 'draft') !== null, 'paid' => $payments > 0,
        'draft_id' => $first(fn($r) => $r['status'] === 'draft'),
        'unpaid_id' => $first(fn($r) => !in_array($r['status'], ['draft', 'void'], true) && $r['balance'] > 0),
    ];
}

function api_guide(): array
{
    put_settings(['guide_dismissed' => !empty(body()['dismissed']) ? '1' : '0']);
    return ['ok' => true];
}

// ------------------------------------------------------------------ customers and items

function api_customers_list(): array
{
    $rows = db()->all("SELECT cu.*, COUNT(i.id) AS invoice_count,
        COALESCE(SUM(CASE WHEN i.status NOT IN ('draft','void') AND i.total > i.paid_total THEN i.total - i.paid_total ELSE 0 END),0) AS outstanding
        FROM {customers} cu LEFT JOIN {invoices} i ON i.customer_id = cu.id GROUP BY cu.id ORDER BY cu.name COLLATE NOCASE");
    return array_map(fn($r) => ['invoice_count' => (int)$r['invoice_count'], 'outstanding' => (int)$r['outstanding']] + $r, $rows);
}

function customer_values(): array
{
    $v = [];
    foreach (CUSTOMER_FIELDS as $k) {
        $v[$k] = str(body(), $k);
    }
    if ($v['name'] === '') {
        throw new ApiError('Customer name is required.');
    }
    return $v;
}

function api_customer_create(): array
{
    return db()->row('SELECT * FROM {customers} WHERE id=?', [db()->insert('customers', customer_values())]);
}

function api_customer_update(int $id): array
{
    db()->update('customers', $id, customer_values());
    return db()->row('SELECT * FROM {customers} WHERE id=?', [$id]) ?? throw new ApiError('Customer not found.', 404);
}

function api_customer_delete(int $id): array
{
    return db()->tx(function () use ($id) {
        if ($n = (int)db()->val('SELECT COUNT(*) FROM {invoices} WHERE customer_id=?', [$id])) {
            throw new ApiError("This customer has $n invoice(s). Delete those invoices first.");
        }
        if ($n = (int)db()->val('SELECT COUNT(*) FROM {quotes} WHERE customer_id=?', [$id])) {
            throw new ApiError("This customer has $n quotation(s). Delete those quotations first.");
        }
        if (db()->row('SELECT id FROM {recurring} WHERE customer_id=?', [$id])) {
            throw new ApiError('This customer has a recurring invoice. Delete that first.');
        }
        db()->q('DELETE FROM {customers} WHERE id=?', [$id]);
        return ['ok' => true];
    });
}

function api_products_list(): array
{
    return db()->all('SELECT * FROM {products} ORDER BY name COLLATE NOCASE');
}

function product_values(): array
{
    $b = body();
    if (str($b, 'name') === '') {
        throw new ApiError('Item name is required.');
    }
    return ['name' => str($b, 'name'), 'description' => str($b, 'description'), 'unit' => str($b, 'unit'),
        'price' => max(to_int($b['price'] ?? 0), 0), 'class_code' => mb_substr(str($b, 'class_code'), 0, 10)];
}

function api_product_create(): array
{
    return db()->row('SELECT * FROM {products} WHERE id=?', [db()->insert('products', product_values())]);
}

function api_product_update(int $id): array
{
    db()->update('products', $id, product_values());
    return ['ok' => true];
}

function api_product_delete(int $id): array
{
    db()->q('DELETE FROM {products} WHERE id=?', [$id]);
    return ['ok' => true];
}

// ------------------------------------------------------------------ invoices and quotations (same editor, same lines and totals)

function parse_items(array $b): array
{
    $items = [];
    foreach (is_array($b['items'] ?? null) ? $b['items'] : [] as $it) {
        $desc = str($it, 'description');
        $details = str($it, 'details');
        $qty = to_float($it['qty'] ?? 0);
        $price = to_int($it['unit_price'] ?? 0);
        if ($desc === '' && $details === '' && !$price) {
            continue;
        }
        if ($desc === '') {
            throw new ApiError('Every line item needs a description.');
        }
        $items[] = ['description' => $desc, 'details' => $details, 'qty' => $qty, 'unit_price' => $price,
            'amount' => round_even($qty * $price), 'class_code' => mb_substr(str($it, 'class_code'), 0, 10)];
    }
    return $items ?: throw new ApiError('Add at least one line item.');
}

function document_fields(string $table, string $word, string $endCol, int $id): array
{
    $b = body();
    $cust = db()->row('SELECT * FROM {customers} WHERE id=?', [to_int($b['customer_id'] ?? 0)]) ?? throw new ApiError('Please choose a customer.');
    $number = str($b, 'number');
    if ($number === '') {
        throw new ApiError("$word number is required.");
    }
    if (mb_strlen($number) > 100) {
        throw new ApiError('That number is too long.');
    }
    // INV-1 and inv-1 count as the same number; a document that keeps its own number can always be saved (older data may hold both)
    if (db()->row("SELECT id FROM {{$table}} WHERE number COLLATE NOCASE=? AND id<>?
        AND NOT EXISTS (SELECT 1 FROM {{$table}} me WHERE me.id=? AND me.number=?)", [$number, $id, $id, $number])) {
        throw new ApiError("$word number $number is already used.");
    }
    $issue = valid_date($b['issue_date'] ?? null) ?? today();
    $items = parse_items($b);
    $type = ($b['discount_type'] ?? '') === 'fixed' ? 'fixed' : 'percent';
    $value = to_float($b['discount_value'] ?? 0);
    $rate = to_float($b['tax_rate'] ?? 0);
    $f = ['number' => $number, 'customer_id' => $cust['id'],
        'customer_snapshot' => json_encode(array_intersect_key($cust, array_flip(SNAPSHOT_FIELDS))),
        'issue_date' => $issue, $endCol => valid_date($b[$endCol] ?? null) ?? $issue, 'discount_type' => $type, 'discount_value' => $value,
        'tax_label' => str($b, 'tax_label') ?: 'Tax', 'tax_rate' => $rate, 'notes' => (string)($b['notes'] ?? ''), 'terms' => (string)($b['terms'] ?? '')]
        + compute_totals($items, $type, $value, $rate);
    if (in_array($b['status'] ?? null, ['draft', 'sent'], true)) {
        $f['status'] = $b['status'];
    }
    return [$f, $items];
}

function save_items(string $table, string $fk, int $id, array $items): void
{
    db()->q("DELETE FROM {{$table}} WHERE $fk=?", [$id]);
    foreach ($items as $i => $it) {
        db()->insert($table, [$fk => $id, 'position' => $i] + $it);
    }
}

function copy_items(string $from, string $fromFk, int $src, string $to, string $toFk, int $id): void
{
    db()->q("INSERT INTO {{$to}}($toFk,position,description,details,qty,unit_price,amount,class_code)
        SELECT ?,position,description,details,qty,unit_price,amount,class_code FROM {{$from}} WHERE $fromFk=?", [$id, $src]);
}

function save_invoice(int $id = 0): array
{
    return db()->tx(function () use ($id) {
        [$f, $items] = document_fields('invoices', 'Invoice', 'due_date', $id);
        if (array_key_exists('payment_info', body())) {
            $f['payment_info'] = (string)body()['payment_info'];
        }
        if ($id) {
            db()->row('SELECT id FROM {invoices} WHERE id=?', [$id]) ?? throw new ApiError('Invoice not found.', 404);
            db()->update('invoices', $id, $f + ['updated_at' => now_utc()]);
        } else {
            $id = db()->insert('invoices', $f);
        }
        save_items('invoice_items', 'invoice_id', $id, $items);
        bump_series(db(), 'invoice', $f['number']);
        return load_invoice($id);
    });
}

function api_invoices_list(): array
{
    $cid = (string)($_GET['customer'] ?? '');
    return array_values(array_filter(all_invoices(), fn($r) => $cid === '' || (string)$r['customer_id'] === $cid));
}

function api_invoice_get(int $id): array
{
    $inv = load_invoice($id);
    $s = settings();
    if ($s['einvoice_enabled'] === '1') {
        $inv['einvoice_issues'] = einvoice_issues($inv, $s);
    }
    return $inv;
}

function api_invoice_delete(int $id): array
{
    return db()->tx(function () use ($id) {
        db()->q('DELETE FROM {invoices} WHERE id=?', [$id]);
        db()->q('UPDATE {quotes} SET invoice_id=NULL WHERE invoice_id=?', [$id]);  // the quotation can be converted again
        return ['ok' => true];
    });
}

function api_invoice_status(int $id): array
{
    $st = body()['status'] ?? null;
    if (!in_array($st, ['draft', 'sent', 'void'], true)) {
        throw new ApiError('Unknown status.');
    }
    db()->update('invoices', $id, ['status' => $st, 'updated_at' => now_utc()]);
    return load_invoice($id);
}

function api_invoice_duplicate(int $id): array
{
    return db()->tx(function () use ($id) {
        $src = db()->row('SELECT * FROM {invoices} WHERE id=?', [$id]) ?? throw new ApiError('Invoice not found.', 404);
        $num = peek_number(db(), 'invoice');
        $new = db()->insert('invoices', ['number' => $num, 'issue_date' => today(), 'due_date' => due_after(settings(), 'default_due_days', 14),
            'status' => 'draft', 'payment_info' => $src['payment_info']] + array_intersect_key($src, array_flip(COPY_FIELDS)));
        copy_items('invoice_items', 'invoice_id', $id, 'invoice_items', 'invoice_id', $new);
        bump_series(db(), 'invoice', $num);
        return ['id' => $new];
    });
}

function mark_sent(string $table, int $id): void
{
    db()->q("UPDATE {{$table}} SET status=CASE WHEN status='draft' THEN 'sent' ELSE status END, sent_at=COALESCE(sent_at, ?), updated_at=? WHERE id=?",
        [now_utc(), now_utc(), $id]);
}

function api_invoice_mark_shared(int $id): array
{
    mark_sent('invoices', $id);
    return load_invoice($id);
}

function save_quote(int $id = 0): array
{
    return db()->tx(function () use ($id) {
        [$f, $items] = document_fields('quotes', 'Quotation', 'valid_until', $id);
        $old = $id ? (db()->row('SELECT sent_at FROM {quotes} WHERE id=?', [$id]) ?? throw new ApiError('Quotation not found.', 404)) : null;
        if (($f['status'] ?? '') === 'sent' && empty($old['sent_at'])) {
            $f['sent_at'] = now_utc();
        }
        if ($id) {
            db()->update('quotes', $id, $f + ['updated_at' => now_utc()]);
        } else {
            $id = db()->insert('quotes', $f);
        }
        save_items('quote_items', 'quote_id', $id, $items);
        bump_series(db(), 'quote', $f['number']);
        return load_quote($id);
    });
}

function api_quotes_list(): array
{
    $cid = (string)($_GET['customer'] ?? '');
    $rows = array_map('quote_dict', db()->all('SELECT * FROM {quotes} ORDER BY issue_date DESC, id DESC'));
    return array_values(array_filter($rows, fn($r) => $cid === '' || (string)$r['customer_id'] === $cid));
}

function api_quote_delete(int $id): array
{
    db()->q('DELETE FROM {quotes} WHERE id=?', [$id]);
    return ['ok' => true];
}

function api_quote_status(int $id): array
{
    $st = body()['status'] ?? null;
    if (!in_array($st, ['draft', 'sent', 'accepted', 'declined'], true)) {
        throw new ApiError('Unknown status.');
    }
    $q = load_quote($id);
    db()->update('quotes', $id, ['status' => $st, 'sent_at' => $st === 'draft' ? $q['sent_at'] : ($q['sent_at'] ?: now_utc()), 'updated_at' => now_utc()]);
    return load_quote($id);
}

function api_quote_duplicate(int $id): array
{
    return db()->tx(function () use ($id) {
        $src = db()->row('SELECT * FROM {quotes} WHERE id=?', [$id]) ?? throw new ApiError('Quotation not found.', 404);
        $new = db()->insert('quotes', ['number' => take_number(db(), 'quote'), 'issue_date' => today(),
            'valid_until' => due_after(settings(), 'quote_valid_days', 30), 'status' => 'draft'] + array_intersect_key($src, array_flip(COPY_FIELDS)));
        copy_items('quote_items', 'quote_id', $id, 'quote_items', 'quote_id', $new);
        return ['id' => $new];
    });
}

/** Copy the quotation into a new draft invoice and mark the quotation accepted. */
function api_quote_convert(int $id): array
{
    return db()->tx(function () use ($id) {
        $src = db()->row('SELECT * FROM {quotes} WHERE id=?', [$id]) ?? throw new ApiError('Quotation not found.', 404);
        if ($src['invoice_id'] && db()->row('SELECT id FROM {invoices} WHERE id=?', [$src['invoice_id']])) {
            return ['id' => $src['invoice_id'], 'existing' => true];
        }
        $num = peek_number(db(), 'invoice');
        $new = db()->insert('invoices', ['number' => $num, 'issue_date' => today(), 'due_date' => due_after(settings(), 'default_due_days', 14),
            'status' => 'draft'] + array_intersect_key($src, array_flip(COPY_FIELDS)));
        copy_items('quote_items', 'quote_id', $id, 'invoice_items', 'invoice_id', $new);
        db()->update('quotes', $id, ['invoice_id' => $new, 'status' => 'accepted', 'updated_at' => now_utc()]);
        bump_series(db(), 'invoice', $num);
        return ['id' => $new, 'existing' => false];
    });
}

// ------------------------------------------------------------------ payments

function recalc_paid(int $id): void
{
    $paid = (int)db()->val('SELECT COALESCE(SUM(amount),0) FROM {payments} WHERE invoice_id=?', [$id]);
    db()->update('invoices', $id, ['paid_total' => $paid, 'updated_at' => now_utc()]);
}

function api_payment_create(int $id): array
{
    $b = body();
    $amount = to_int($b['amount'] ?? 0);
    if ($amount <= 0) {
        throw new ApiError('Payment amount must be more than zero.');
    }
    return db()->tx(function () use ($id, $b, $amount) {
        $inv = db()->row('SELECT * FROM {invoices} WHERE id=?', [$id]) ?? throw new ApiError('Invoice not found.', 404);
        if ($inv['status'] === 'void') {
            throw new ApiError('This invoice is void.');
        }
        db()->insert('payments', ['invoice_id' => $id, 'date' => valid_date($b['date'] ?? null) ?? today(), 'amount' => $amount,
            'method' => (string)($b['method'] ?? ''), 'note' => (string)($b['note'] ?? ''), 'receipt_no' => take_number(db(), 'receipt')]);
        if ($inv['status'] === 'draft') {
            db()->update('invoices', $id, ['status' => 'sent']);
        }
        recalc_paid($id);
        return load_invoice($id);
    });
}

function api_payment_delete(int $id): array
{
    return db()->tx(function () use ($id) {
        $inv = db()->val('SELECT invoice_id FROM {payments} WHERE id=?', [$id]) ?? throw new ApiError('Payment not found.', 404);
        db()->q('DELETE FROM {payments} WHERE id=?', [$id]);
        recalc_paid($inv);
        return load_invoice($inv);
    });
}

// ------------------------------------------------------------------ reports

function api_reports(): array
{
    $f = valid_date($_GET['from'] ?? null);
    $t = valid_date($_GET['to'] ?? null);
    if (!$f || !$t) {
        throw new ApiError('Choose a date range.');
    }
    if ($f > $t) {
        [$f, $t] = [$t, $f];
    }
    $d0 = new DateTimeImmutable($f);
    $d1 = new DateTimeImmutable($t);
    $days = (int)$d0->diff($d1)->days + 1;
    $byDay = $days <= 62;
    $pf = add_days($f, -$days);
    $pt = add_days($f, -1);
    $live = "status NOT IN ('draft','void')";
    $rows = array_map('inv_dict', db()->all("SELECT * FROM {invoices} WHERE $live AND issue_date BETWEEN ? AND ? ORDER BY issue_date, id", [$f, $t]));
    $pays = db()->all('SELECT date, amount, method FROM {payments} WHERE date BETWEEN ? AND ?', [$f, $t]);
    $items = array_map(fn($r) => ['qty' => (float)$r['qty'], 'amount' => (int)$r['amount'], 'invoices' => (int)$r['invoices']] + $r,
        db()->all("SELECT MIN(it.description) AS description, SUM(it.qty) AS qty, SUM(it.amount) AS amount, COUNT(DISTINCT it.invoice_id) AS invoices
            FROM {invoice_items} it JOIN {invoices} i ON i.id=it.invoice_id WHERE i.$live AND i.issue_date BETWEEN ? AND ?
            GROUP BY it.description COLLATE NOCASE ORDER BY SUM(it.amount) DESC LIMIT 8", [$f, $t]));

    $series = [];
    for ($d = $byDay ? $d0 : $d0->modify('first day of this month'); $d <= $d1; $d = $d->modify($byDay ? '+1 day' : '+1 month')) {
        $k = $d->format($byDay ? 'Y-m-d' : 'Y-m');
        $series[$k] = ['key' => $k, 'label' => $d->format($byDay ? 'j' : ($d0->format('Y') !== $d1->format('Y') ? 'M y' : 'M')),
            'title' => $d->format($byDay ? 'j M Y' : 'F Y'), 'invoiced' => 0, 'received' => 0];
    }
    $status = $customers = $methods = [];
    foreach ($rows as $r) {
        $series[substr($r['issue_date'], 0, $byDay ? 10 : 7)]['invoiced'] += $r['total'];
        $x = &$status[$r['display_status']];
        $x ??= ['status' => $r['display_status'], 'amount' => 0, 'count' => 0];
        $x['amount'] += $r['total'];
        $x['count']++;
        unset($x);
        $x = &$customers['c' . $r['customer_name']];
        $x ??= ['name' => $r['customer_name'], 'invoiced' => 0, 'balance' => 0, 'count' => 0];
        $x['invoiced'] += $r['total'];
        $x['balance'] += $r['balance'];
        $x['count']++;
        unset($x);
    }
    foreach ($pays as $p) {
        $series[substr($p['date'], 0, $byDay ? 10 : 7)]['received'] += $p['amount'];
        $k = $p['method'] ?: 'Other';
        $x = &$methods["m$k"];
        $x ??= ['method' => $k, 'amount' => 0, 'count' => 0];
        $x['amount'] += $p['amount'];
        $x['count']++;
        unset($x);
    }
    $top = function (array $list, string $key) {
        usort($list, fn($a, $b) => $b[$key] <=> $a[$key]);
        return $list;
    };
    $invoiced = sum($rows, 'total');
    return [
        'range' => ['from' => $f, 'to' => $t, 'days' => $days, 'granularity' => $byDay ? 'day' : 'month', 'prev_from' => $pf, 'prev_to' => $pt],
        'totals' => ['invoiced' => $invoiced, 'received' => sum($pays, 'amount'), 'outstanding' => sum($rows, 'balance'),
            'tax' => sum($rows, 'tax_total'), 'discount' => sum($rows, 'discount_total'), 'count' => count($rows),
            'avg' => $rows ? round_even($invoiced / count($rows)) : 0, 'customers' => count($customers),
            'prev_invoiced' => (int)db()->val("SELECT COALESCE(SUM(total),0) FROM {invoices} WHERE $live AND issue_date BETWEEN ? AND ?", [$pf, $pt]),
            'prev_received' => (int)db()->val('SELECT COALESCE(SUM(amount),0) FROM {payments} WHERE date BETWEEN ? AND ?', [$pf, $pt])],
        'series' => array_values($series), 'status' => $top($status, 'amount'), 'customers' => array_slice($top($customers, 'invoiced'), 0, 8),
        'items' => $items, 'methods' => $top($methods, 'amount'), 'invoices' => $rows,
    ];
}

// ------------------------------------------------------------------ LHDN check and export

function einvoice_issues(array $inv, array $s): array
{
    $out = [];
    foreach (['company_tax_id' => 'your TIN (Settings → Business profile)', 'company_reg' => 'your registration no. (BRN)',
        'company_msic' => 'your MSIC code', 'company_activity' => 'your business activity description',
        'company_address' => 'your business address', 'company_phone' => 'your phone number'] as $k => $label) {
        if (trim($s[$k]) === '') {
            $out[] = "Add $label";
        }
    }
    $cu = $inv['customer'];
    $nm = ($cu['name'] ?? '') ?: 'the customer';
    foreach (['tax_id' => 'TIN', 'id_no' => 'BRN / NRIC / passport no.', 'address' => 'address', 'phone' => 'phone number'] as $k => $label) {
        if (empty($cu[$k]) && !($k === 'phone' && $inv['contact']['phone'])) {
            $out[] = "Add the $label of $nm";
        }
    }
    return $out;
}

function api_export(string $kind): void
{
    $s = settings();
    $rows = [];
    $name = fn($r) => json_decode($r['customer_snapshot'] ?: '{}', true)['name'] ?? '';
    if ($kind === 'invoices') {
        $rows[] = ['Invoice no.', 'Status', 'Issue date', 'Due date', 'Customer', 'Company', 'Customer TIN', 'Customer ID no.',
            'Subtotal', 'Discount', 'Tax', 'Total', 'Paid', 'Balance', 'Currency', 'Delivery order'];
        foreach (db()->all('SELECT * FROM {invoices} ORDER BY issue_date, id') as $r) {
            $d = inv_dict($r);
            $cu = $d['customer'];
            $rows[] = [$d['number'], $d['display_status'], $d['issue_date'], $d['due_date'], $cu['name'] ?? '', $cu['company'] ?? '', $cu['tax_id'] ?? '',
                $cu['id_no'] ?? '', $d['subtotal'] / 100, $d['discount_total'] / 100, $d['tax_total'] / 100, $d['total'] / 100,
                $d['paid_total'] / 100, $d['balance'] / 100, $s['currency'], $d['do_number']];
        }
    } elseif ($kind === 'items') {
        $rows[] = ['Invoice no.', 'Issue date', 'Customer', 'Line', 'Description', 'Details', 'Qty', 'Unit price', 'Amount', 'Classification'];
        foreach (db()->all('SELECT i.number, i.issue_date, i.customer_snapshot, it.* FROM {invoice_items} it JOIN {invoices} i ON i.id = it.invoice_id
            ORDER BY i.issue_date, i.id, it.position') as $r) {
            $rows[] = [$r['number'], $r['issue_date'], $name($r), $r['position'] + 1, $r['description'], $r['details'], $r['qty'],
                $r['unit_price'] / 100, $r['amount'] / 100, $r['class_code'] ?: $s['default_class_code']];
        }
    } elseif ($kind === 'payments') {
        $rows[] = ['Receipt no.', 'Date', 'Invoice no.', 'Customer', 'Method', 'Reference', 'Amount'];
        foreach (db()->all('SELECT p.*, i.number, i.customer_snapshot FROM {payments} p JOIN {invoices} i ON i.id = p.invoice_id ORDER BY p.date, p.id') as $r) {
            $rows[] = [$r['receipt_no'], $r['date'], $r['number'], $name($r), $r['method'], $r['note'], $r['amount'] / 100];
        }
    } else {
        $rows[] = ['Name', 'Company', 'Email', 'Phone', 'Address', 'TIN', 'ID type', 'ID no.', 'SST no.', 'Notes'];
        foreach (db()->all('SELECT * FROM {customers} ORDER BY name COLLATE NOCASE') as $r) {
            $rows[] = [$r['name'], $r['company'], $r['email'], $r['phone'], $r['address'], $r['tax_id'], $r['id_type'], $r['id_no'], $r['sst_no'], $r['notes']];
        }
    }
    $f = fopen('php://temp', 'w+b');
    foreach ($rows as $r) {
        fputcsv($f, $r, ',', '"', '', "\r\n");
    }
    rewind($f);
    send_bytes("\u{FEFF}" . stream_get_contents($f), 'text/csv; charset=utf-8', "eazy-invoice-$kind-" . date('Ymd') . '.csv');  // BOM: Excel reads Chinese correctly
}
