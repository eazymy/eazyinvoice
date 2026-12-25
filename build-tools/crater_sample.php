<?php
// Fills a MySQL / MariaDB database with sample Crater 6 data for test_web.py and prints the totals it must end up with.
// Usage: php crater_sample.php "mysql:host=…;port=…;dbname=…" user password [keep]     keep = the real Crater tables are already there
[, $dsn, $user, $pass] = $argv;
$db = new PDO("$dsn;charset=utf8mb4", $user, $pass, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]);
$db->exec("SET FOREIGN_KEY_CHECKS=0, sql_mode=''");
const TABLES = [  // only the columns that are used; types as in Crater 6
    'companies' => 'name', 'company_settings' => 'option value:t company_id:i', 'currencies' => 'name code symbol precision:i thousand_separator decimal_separator',
    'countries' => 'name code phonecode:i', 'payment_methods' => 'name company_id:i', 'units' => 'name company_id:i',
    'customers' => 'name email phone contact_name company_name website currency_id:i company_id:i',
    'addresses' => 'name address_street_1 address_street_2 city state country_id:i zip phone type user_id:i company_id:i customer_id:i',
    'items' => 'name description:t price:i company_id:i unit_id:i currency_id:i',
    'invoices' => 'invoice_date:d due_date:d invoice_number reference_number status paid_status tax_per_item discount_per_item notes:t discount_type discount:n discount_val:i sub_total:i total:i tax:i due_amount:i company_id:i customer_id:i currency_id:i exchange_rate:n',
    'estimates' => 'estimate_date:d expiry_date:d estimate_number reference_number status tax_per_item discount_per_item notes:t discount_type discount:n discount_val:i sub_total:i total:i tax:i company_id:i customer_id:i currency_id:i exchange_rate:n',
    'invoice_items' => 'name description:t discount_type price:i quantity:n unit_name discount:n discount_val:i tax:i total:i invoice_id:i company_id:i',
    'estimate_items' => 'name description:t discount_type price:i quantity:n unit_name discount:n discount_val:i tax:i total:i estimate_id:i company_id:i',
    'taxes' => 'tax_type_id:i invoice_id:i estimate_id:i invoice_item_id:i estimate_item_id:i company_id:i name amount:i percent:n compound_tax:i',
    'payments' => 'payment_number payment_date:d notes:t amount:i invoice_id:i company_id:i payment_method_id:i customer_id:i currency_id:i',
    'custom_fields' => 'name slug label model_type type order:i company_id:i',
    'custom_field_values' => 'custom_field_valuable_type custom_field_valuable_id:i type boolean_answer:i date_answer:d time_answer string_answer:t number_answer:i date_time_answer custom_field_id:i company_id:i',
    'expenses' => 'amount:i company_id:i expense_date:d', 'recurring_invoices' => 'company_id:i',
];
foreach (TABLES as $t => $cols) {
    if (($argv[4] ?? '') === 'keep') {
        $db->exec("DELETE FROM `$t`");
        continue;
    }
    $db->exec("DROP TABLE IF EXISTS `$t`");
    $db->exec("CREATE TABLE `$t` (id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, created_at TIMESTAMP NULL, updated_at TIMESTAMP NULL, " . implode(', ', array_map(function ($c) {
        [$n, $k] = explode(':', "$c:");
        return "`$n` " . ['' => 'VARCHAR(255)', 't' => 'TEXT', 'i' => 'BIGINT UNSIGNED', 'd' => 'DATE', 'n' => 'DECIMAL(19,2)'][$k] . ' NULL';
    }, explode(' ', $cols))) . ') DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci');
}
function add(string $t, array $v): int
{
    global $db;
    $v += in_array($t, ['countries'], true) ? [] : ['created_at' => '2024-01-02 03:04:05', 'updated_at' => '2024-01-02 03:04:05'];
    $db->prepare("INSERT INTO `$t`(`" . implode('`,`', array_keys($v)) . '`) VALUES(' . implode(',', array_fill(0, count($v), '?')) . ')')->execute(array_values($v));
    return (int)$db->lastInsertId();
}
$js = fn(float $x) => floor($x + 0.5);  // Math.round
mt_srand(5);
$myr = add('currencies', ['name' => 'Malaysian Ringgit', 'code' => 'MYR', 'symbol' => 'RM', 'precision' => 2, 'thousand_separator' => ',', 'decimal_separator' => '.']);
$usd = add('currencies', ['name' => 'US Dollar', 'code' => 'USD', 'symbol' => '$', 'precision' => 2, 'thousand_separator' => ',', 'decimal_separator' => '.']);
$my = add('countries', ['name' => 'Malaysia', 'code' => 'MY', 'phonecode' => 60]);
$sg = add('countries', ['name' => 'Singapore', 'code' => 'SG', 'phonecode' => 65]);
$co = add('companies', ['name' => 'Movus Test']);
add('companies', ['name' => 'Empty one']);
$co2 = add('companies', ['name' => 'Second Biz']);
foreach ([[$co, 'currency', $myr], [$co2, 'currency', $myr], [$co, 'invoice_set_due_date_automatically', 'YES'], [$co, 'invoice_due_date_days', '21']] as [$c, $k, $v]) {
    add('company_settings', ['option' => $k, 'value' => $v, 'company_id' => $c]);
}
add('addresses', ['address_street_1' => '1, Jalan Ujian', 'city' => 'Kuala Lumpur', 'zip' => '50000', 'state' => 'WP', 'country_id' => $my, 'phone' => '03-1234', 'company_id' => $co]);
$cash = add('payment_methods', ['name' => 'Bank Transfer', 'company_id' => $co]);
$pcs = add('units', ['name' => 'pcs', 'company_id' => $co]);
$cust = fn($n, $x = []) => add('customers', $x + ['name' => $n, 'email' => 'a@example.com', 'phone' => '012-3', 'contact_name' => 'Ms Lee', 'currency_id' => $myr, 'company_id' => $co]);
$cs = [$cust('陈记茶室'), $cust("O'Brien & Sons <b>"), $cust('Ali', ['contact_name' => 'Ali', 'website' => 'https://example.com']), $cust(str_repeat('Long name ', 25))];
$us = $cust('US Client', ['currency_id' => $usd]);
$cust('Never bought');
$other = $cust('Other', ['company_id' => $co2]);
foreach ([['billing', 'Shop 5', $my], ['shipping', '9 Orchard Road', $sg]] as [$ty, $st, $c]) {
    add('addresses', ['name' => 'Tan', 'address_street_1' => $st, 'city' => 'Town', 'zip' => '123', 'country_id' => $c, 'phone' => '', 'type' => $ty, 'customer_id' => $cs[0]]);
}
add('items', ['name' => 'Tea', 'description' => 'Hot', 'price' => 250, 'unit_id' => $pcs, 'company_id' => $co, 'currency_id' => $myr]);
$po = add('custom_fields', ['name' => 'PO', 'slug' => 'CUSTOM_INVOICE_PO', 'label' => 'PO number', 'model_type' => 'Invoice', 'type' => 'Input', 'order' => 1, 'company_id' => $co]);
add('expenses', ['amount' => 100, 'company_id' => $co, 'expense_date' => '2024-01-01']);

function document(string $k, string $no, int $co, int $customer, int $cur, array $opt = []): array
{
    global $js, $cash;
    $r = fn(array $a) => $a[mt_rand(0, count($a) - 1)];
    $perTax = $opt['pertax'] ?? mt_rand(0, 4) === 0;
    $perDisc = $opt['perdisc'] ?? mt_rand(0, 3) === 0;
    $types = [1 => ['SST', 6.0, 0], 2 => ['Service', 10.0, 0], 3 => ['SST', 8.0, 0], 4 => ['Levy', 2.5, 1]];
    $rows = [];
    $sub = $lineTax = 0;
    for ($i = mt_rand(1, 5); $i > 0; $i--) {
        [$q, $p, $dt] = [$r([1, 2, 3, 2.5, 0.33, 12.75, 100]), mt_rand(1, 90000), $r(['fixed', 'percentage'])];
        $d = $perDisc ? $r([0, 5, 10, 33.33]) : 0;
        $dv = $dt === 'percentage' ? $q * $p * $d / 100 : min($js($d * 100), floor($q * $p));
        $row = ['name' => $r(['Tea', '清洁服务', 'Design']), 'description' => $r([null, "line 1\nline 2 <x>"]), 'discount_type' => $dt, 'price' => $p, 'quantity' => $q,
            'unit_name' => $r([null, 'pcs']), 'discount' => $d, 'discount_val' => $dv, 'total' => $q * $p - $dv, 'tax' => 0, 'company_id' => $co];
        $tx = [];
        foreach ($perTax ? $r([[], [1], [2], [1, 2]]) : [] as $ty) {
            $tx[] = [$ty, $js($row['total'] * $types[$ty][1] / 100)];
            $row['tax'] += end($tx)[1];
        }
        $rows[] = [$row, $tx];
        $sub += $row['total'];
        $lineTax += $row['tax'];
    }
    [$dt, $d] = [$r(['fixed', 'percentage']), $perDisc ? 0 : $r([0, 0, 5, 12.5])];
    $dv = $dt === 'percentage' ? $js($sub * $d / 100) : min($js($d * 100), floor($sub));
    $tax = $lineTax;
    $tx = [];
    foreach ($perTax ? [] : $opt['taxes'] ?? $r([[], [1], [3], [1], [1, 2], [1, 4]]) as $ty) {
        $tx[] = [$ty, $js(($sub - $dv + ($types[$ty][2] ? $tax : 0)) * $types[$ty][1] / 100)];
        $tax += end($tx)[1];
    }
    $total = (int)round($sub - $dv + $tax);
    $date = date('Y-m-d', strtotime('2023-01-01') + 86400 * mt_rand(0, 900));
    $st = $opt['state'] ?? $r(['draft', 'sent', 'part', 'paid', 'paid', 'marked']);
    $due = ['draft' => $total, 'sent' => $total, 'part' => $total - intdiv($total, 3), 'paid' => 0, 'marked' => 0][$st];
    $v = ["{$k}_date" => $date, "{$k}_number" => $no, 'reference_number' => $r([null, 'PO 77']), 'tax_per_item' => $perTax ? 'YES' : 'NO', 'discount_per_item' => $perDisc ? 'YES' : 'NO',
        'notes' => $opt['notes'] ?? null, 'discount_type' => $dt, 'discount' => $d, 'discount_val' => $dv, 'sub_total' => $sub, 'total' => $total, 'tax' => $tax,
        'company_id' => $co, 'customer_id' => $customer, 'currency_id' => $cur, 'exchange_rate' => 1];
    $v += $k === 'invoice' ? ['due_date' => array_key_exists('due', $opt) ? $opt['due'] : date('Y-m-d', strtotime($date) + 86400 * 14), 'due_amount' => $due,
        'status' => $due === 0 ? 'COMPLETED' : ($st === 'draft' ? 'DRAFT' : 'SENT'), 'paid_status' => $due === 0 ? 'PAID' : ($due === $total ? 'UNPAID' : 'PARTIALLY_PAID')]
        : ['expiry_date' => null, 'status' => $r(['DRAFT', 'SENT', 'VIEWED', 'ACCEPTED', 'REJECTED', 'EXPIRED'])];
    $id = add("{$k}s", $v);
    $tax = fn($col, $of, $t) => add('taxes', [$col => $of, 'tax_type_id' => $t[0], 'name' => $types[$t[0]][0], 'percent' => $types[$t[0]][1], 'compound_tax' => $types[$t[0]][2], 'amount' => $t[1], 'company_id' => $co]);
    foreach ($rows as [$row, $itemTaxes]) {
        $item = add("{$k}_items", $row + ["{$k}_id" => $id]);
        foreach ($itemTaxes as $t) {
            $tax("{$k}_item_id", $item, $t);
        }
    }
    foreach ($tx as $t) {
        $tax("{$k}_id", $id, $t);
    }
    static $pay = 0;
    if ($k === 'invoice' && in_array($st, ['part', 'paid'], true) && $total > 0) {
        $half = $st === 'paid' ? intdiv($total, 2) : 0;
        foreach (array_filter([$total - $due - $half, $half]) as $a) {
            add('payments', ['payment_number' => sprintf('PAY-%06d', ++$pay), 'payment_date' => $date, 'amount' => $a, 'invoice_id' => $id, 'company_id' => $co,
                'payment_method_id' => $cash, 'customer_id' => $customer, 'currency_id' => $cur, 'notes' => '<p>Thanks</p>']);
        }
    }
    return ['id' => $id, 'number' => $no, 'total' => $total, 'due' => $due, 'state' => $st];
}
$n = 0;
$no = function () use (&$n) {
    return sprintf('INV-%06d', ++$n);
};
$html = '<p>Hi {CONTACT_DISPLAY_NAME},&nbsp;pay &amp; enjoy {CUSTOM_INVOICE_PO}{UNKNOWN}</p><ul><li><p>one</p></li><li>two</li></ul><p><strong>Bye</strong></p>';
$first = document('invoice', $no(), $co, $cs[0], $myr, ['notes' => $html, 'state' => 'part', 'taxes' => [1], 'pertax' => false, 'due' => null]);
add('custom_field_values', ['custom_field_valuable_type' => 'Crater\Models\Invoice', 'custom_field_valuable_id' => $first['id'], 'type' => 'Input', 'string_answer' => 'A-1', 'custom_field_id' => $po, 'company_id' => $co]);
$list = [$first];
for ($i = 0; $i < 250; $i++) {
    $list[] = document('invoice', $no(), $co, $cs[mt_rand(0, 3)], $myr);
}
$list[] = document('invoice', 'INV-000002', $co, $cs[1], $myr);  // the same number twice
$usdList = [document('invoice', $no(), $co, $us, $usd, ['state' => 'part']), document('invoice', $no(), $co, $us, $usd, ['state' => 'sent'])];
$second = [document('invoice', 'INV-000001', $co2, $other, $myr)];
for ($i = 1; $i <= 30; $i++) {
    document('estimate', sprintf('EST-%06d', $i), $co, $cs[mt_rand(0, 3)], $myr);
}
add('payments', ['payment_number' => 'PAY-000999', 'payment_date' => '2024-02-02', 'amount' => 5000, 'company_id' => $co, 'customer_id' => $cs[1], 'currency_id' => $myr]);
$sum = fn(array $l) => ['invoices' => count($l), 'total' => array_sum(array_column($l, 'total')), 'due' => array_sum(array_column($l, 'due')), 'docs' => $l];
echo json_encode(['main' => $sum($list), 'usd' => $sum($usdList), 'second' => $sum($second), 'next' => $n + 1]);
