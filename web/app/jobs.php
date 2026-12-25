<?php
// Automatic tasks: recurring invoices and reminders. Same rules as the Windows app ("automatic tasks" in eazy_invoice.py).
// They run when the hosting opens ?cron=<key> (see Settings), and also when somebody uses the site.
defined('EZ_ROOT') || exit;

const EVERY = ['w1', 'w2', 'm1', 'm2', 'm3', 'm6', 'm12'];
const LATE_DAYS = 2;  // a task that was missed is still done this many days later; after that it is skipped
const MAX_TRIES = 5;
const RETRY_AFTER = 3600;  // seconds

/** The n-th date of a schedule, counted from the start so that the 31st stays the last day of the month. */
function occurrence(string $start, string $every, int $n): string
{
    $k = (int)substr($every, 1) * $n;
    if ($every[0] === 'w') {
        return add_days($start, 7 * $k);
    }
    [$y, $m, $d] = array_map('intval', explode('-', $start));
    $m0 = $y * 12 + $m - 1 + $k;
    [$y, $m] = [intdiv($m0, 12), $m0 % 12 + 1];
    return sprintf('%04d-%02d-%02d', $y, $m, min($d, (int)date('t', mktime(12, 0, 0, $m, 1, $y))));
}

/** This installation and company. */
function home_id(): string
{
    return substr(hash('sha256', $GLOBALS['cfg']['secret'] . '|' . current_company()), 0, 24);
}

function is_home(array $s): bool
{
    return $s['auto_home'] === '' || $s['auto_home'] === home_id();
}

// ------------------------------------------------------------------ recurring invoices

function recurring_dict(array $r): array
{
    $d = (json_decode($r['data'] ?: '{}', true) ?: []) + array_diff_key($r, ['data' => 1]);
    $cu = db()->row('SELECT name, email FROM {customers} WHERE id=?', [$d['customer_id']]);
    return ['customer_name' => $cu['name'] ?? '—', 'email' => $cu['email'] ?? '', 'ended' => $d['end_date'] && $d['next_date'] > $d['end_date'],
        'invoices' => (int)db()->val('SELECT COUNT(*) FROM {invoices} WHERE recurring_id=?', [$d['id']])] + $d;
}

function load_recurring(int $id): array
{
    return recurring_dict(db()->row('SELECT * FROM {recurring} WHERE id=?', [$id]) ?? throw new ApiError('Recurring invoice not found.', 404));
}

function api_recurring_list(): array
{
    $s = settings();
    return ['here' => is_home($s), 'smtp_ready' => smtp_ready($s), 'rows' => array_map('recurring_dict', db()->all('SELECT * FROM {recurring} ORDER BY active DESC, next_date, id'))];
}

function save_recurring(int $id = 0): array
{
    $b = body();
    $s = settings();
    return db()->tx(function () use ($id, $b, $s) {
        $cust = db()->val('SELECT id FROM {customers} WHERE id=?', [to_int($b['customer_id'] ?? 0)]) ?? throw new ApiError('Please choose a customer.');
        $every = $b['every'] ?? null;
        if (!in_array($every, EVERY, true)) {
            throw new ApiError('Choose how often the invoice repeats.');
        }
        $next = valid_date($b['next_date'] ?? null) ?? throw new ApiError('Choose the date of the next invoice.');
        $end = valid_date($b['end_date'] ?? null);
        $old = $id ? load_recurring($id) : null;
        if ($next < today() && ($old['next_date'] ?? '') !== $next) {
            throw new ApiError('The next invoice date cannot be in the past.');
        }
        if ($end && $end < $next) {
            throw new ApiError('The last date must be after the next invoice date.');
        }
        $items = parse_items($b);
        $data = ['discount_type' => ($b['discount_type'] ?? '') === 'fixed' ? 'fixed' : 'percent', 'discount_value' => to_float($b['discount_value'] ?? 0),
            'tax_label' => str($b, 'tax_label') ?: 'Tax', 'tax_rate' => to_float($b['tax_rate'] ?? 0),
            'notes' => (string)($b['notes'] ?? ''), 'terms' => (string)($b['terms'] ?? ''), 'payment_info' => (string)($b['payment_info'] ?? ''), 'items' => $items];
        if (trim($data['payment_info']) === trim($s['payment_info'])) {
            $data['payment_info'] = null;  // follow the payment details in Settings
        }
        $f = ['customer_id' => $cust, 'data' => json_encode($data, JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE),
            'total' => compute_totals($items, $data['discount_type'], $data['discount_value'], $data['tax_rate'])['total'],
            'every' => $every, 'next_date' => $next, 'end_date' => $end, 'due_days' => min(max(to_int($b['due_days'] ?? null, 14), 0), 365), 'auto_send' => empty($b['auto_send']) ? 0 : 1];
        if ($old) {
            if ($old['next_date'] !== $next || $old['every'] !== $every) {
                $f += ['start_date' => $next, 'made' => 0];
            }
            db()->update('recurring', $id, $f + ['updated_at' => now_utc()]);
        } else {
            $id = db()->insert('recurring', $f + ['start_date' => $next]);
        }
        if ($s['auto_home'] === '') {
            db()->set(['auto_home' => home_id()]);
        }
        return load_recurring($id);
    });
}

function api_recurring_delete(int $id): array
{
    return db()->tx(function () use ($id) {
        db()->q('DELETE FROM {recurring} WHERE id=?', [$id]);
        db()->q('UPDATE {invoices} SET recurring_id=NULL WHERE recurring_id=?', [$id]);
        return ['ok' => true];
    });
}

/** Pause or go on. Dates that passed during the pause are skipped. */
function api_recurring_active(int $id): array
{
    $on = !empty(body()['active']);
    return db()->tx(function () use ($id, $on) {
        $r = load_recurring($id);
        [$n, $next] = [$r['made'], $r['next_date']];
        while ($on && !$r['active'] && $next < today()) {
            $next = occurrence($r['start_date'], $r['every'], ++$n);
        }
        db()->update('recurring', $id, ['active' => (int)$on, 'made' => $n, 'next_date' => $next, 'updated_at' => now_utc()]);
        return load_recurring($id);
    });
}

/** {month} and {year} in the lines of a recurring invoice. */
function fill_period(?string $txt, array $s, string $iso): string
{
    [$y, $m] = array_map('intval', explode('-', $iso));
    $lang = doc_lang($s);
    return strtr((string)$txt, ['{month}' => $lang === 'zh' ? "{$y}年{$m}月" : EZ['month_names'][$lang][$m - 1] . " $y", '{year}' => (string)$y]);
}

/** The next invoice of one schedule. */
function make_recurring(array $r): void
{
    $s = settings();
    $d = json_decode($r['data'], true);
    $iso = $r['next_date'];
    $cust = db()->row('SELECT * FROM {customers} WHERE id=?', [$r['customer_id']]);
    $num = peek_number(db(), 'invoice');
    $id = db()->insert('invoices', ['number' => $num, 'customer_id' => $cust['id'], 'customer_snapshot' => json_encode(array_intersect_key($cust, array_flip(SNAPSHOT_FIELDS))),
        'issue_date' => $iso, 'due_date' => add_days($iso, (int)$r['due_days']), 'status' => 'draft', 'payment_info' => $d['payment_info'], 'recurring_id' => $r['id'],
        'discount_type' => $d['discount_type'], 'discount_value' => (float)$d['discount_value'], 'tax_label' => $d['tax_label'], 'tax_rate' => (float)$d['tax_rate'],
        'notes' => fill_period($d['notes'], $s, $iso), 'terms' => fill_period($d['terms'], $s, $iso)]
        + compute_totals($d['items'], $d['discount_type'], (float)$d['discount_value'], (float)$d['tax_rate']));
    save_items('invoice_items', 'invoice_id', $id, array_map(fn($it) => ['description' => fill_period($it['description'], $s, $iso),
        'details' => fill_period($it['details'], $s, $iso), 'qty' => (float)$it['qty']] + $it, $d['items']));
    db()->update('recurring', (int)$r['id'], ['made' => $r['made'] + 1, 'next_date' => occurrence($r['start_date'], $r['every'], $r['made'] + 1)]);
    // an old one (nobody opened the site for weeks) stays a draft, so that the customer does not get a pile of late invoices
    if ($r['auto_send'] && $iso >= add_days(today(), -LATE_DAYS)) {
        db()->insert('mails', ['invoice_id' => $id, 'stage' => 'invoice']);
    }
    bump_series(db(), 'invoice', $num);
}

// ------------------------------------------------------------------ reminders

/** [[stage, date], …] for one invoice, in order of date. */
function reminder_stages(array $inv, array $s): array
{
    [$due, $before, $every] = [$inv['due_date'], to_int($s['remind_before']), to_int($s['remind_every'])];
    $out = $before > 0 ? [['before', add_days($due, -$before)]] : [];
    if ($s['remind_due'] === '1') {
        $out[] = ['due', $due];
    }
    for ($k = 1; $every > 0 && $k <= min(max(to_int($s['remind_max']), 0), 10); $k++) {
        $out[] = ["late$k", add_days($due, $every * $k)];
    }
    return array_values(array_filter($out, fn($x) => $x[1] > (string)$inv['issue_date'] && $x[1] >= ($s['remind_since'] ?: '9999')));
}

/** Open invoices that can still get a reminder. */
function reminder_rows(array $s): array
{
    if ($s['remind_on'] !== '1' || $s['remind_since'] === '') {
        return [];
    }
    $span = max(to_int($s['remind_every']), 0) * min(max(to_int($s['remind_max']), 0), 10) + LATE_DAYS;
    $rows = db()->all("SELECT * FROM {invoices} WHERE status='sent' AND paid_total<total AND COALESCE(no_reminders,0)=0 AND due_date>=? ORDER BY due_date, id", [add_days(today(), -$span)]);
    return array_map('inv_dict', array_values(array_filter($rows, fn($r) => valid_date($r['due_date']))));
}

/** The stage to send today, or null. When two fall together only the last one counts. */
function due_reminder(array $inv, array $s): ?string
{
    $t = today();
    $now = array_filter(reminder_stages($inv, $s), fn($x) => $x[1] <= $t && $t <= add_days($x[1], LATE_DAYS) && !($x[0] === 'before' && $t >= $inv['due_date']));
    return $now ? end($now)[0] : null;
}

function may_retry(array $m): bool
{
    return $m['status'] === 'failed' && $m['tries'] < MAX_TRIES && $m['updated_at'] <= gmdate('Y-m-d H:i:s', time() - RETRY_AFTER);
}

/** Take one e-mail that has to go out now. It is marked first, so that it can never be sent twice. */
function next_mail(array $skip): ?array
{
    return db()->tx(function () use ($skip) {
        $s = settings();
        $take = fn(array $m) => db()->update('mails', $m['id'], ['status' => 'sending', 'tries' => $m['tries'] + 1, 'updated_at' => now_utc()]);
        foreach (db()->all("SELECT m.*, i.status AS inv_status FROM {mails} m JOIN {invoices} i ON i.id=m.invoice_id WHERE m.stage='invoice' AND m.status IN ('queued','failed') ORDER BY m.id") as $m) {
            if ($m['inv_status'] !== 'draft') {  // sent by hand, or void
                db()->q('DELETE FROM {mails} WHERE id=?', [$m['id']]);
            } elseif (!isset($skip[$m['id']]) && ($m['status'] === 'queued' || may_retry($m))) {
                $take($m);
                return [$m['id'], $m['invoice_id'], 'invoice'];
            }
        }
        foreach (reminder_rows($s) as $inv) {
            $stage = due_reminder($inv, $s);
            if (!$stage || contact_of($inv)['email'] === '') {
                continue;
            }
            $m = db()->row('SELECT * FROM {mails} WHERE invoice_id=? AND stage=?', [$inv['id'], $stage]);
            if (!$m) {
                $m = ['id' => db()->insert('mails', ['invoice_id' => $inv['id'], 'stage' => $stage]), 'tries' => 0];
            } elseif (isset($skip[$m['id']]) || !may_retry($m)) {
                continue;
            }
            $take($m);
            return [$m['id'], $inv['id'], $stage];
        }
        return null;
    });
}

/** Returns the error text, or an empty string. */
function send_mail_job(int $mid, int $id, string $stage): string
{
    [$to, $note] = ['', ''];
    try {
        $s = settings();
        $to = contact_of(load_invoice($id))['email'];
        $sh = share_document('invoice', $id, $stage !== 'invoice');
        [$spec] = document('invoice', $id);
        send_email($s, $to, $sh['subject'], $sh['message'], [$spec['file_title'] . '.pdf', render_pdf($spec, $s)]);
    } catch (Throwable $e) {  // shown on the invoice
        $e instanceof ApiError || error_log("Eazy Invoice automatic e-mail: $e");
        $note = $e instanceof ApiError ? $e->getMessage() : 'Something went wrong.';
    }
    db()->update('mails', $mid, ['status' => $note === '' ? 'sent' : 'failed', 'email' => mb_substr($to, 0, 190), 'note' => $note, 'updated_at' => now_utc()]);
    if ($note === '' && $stage === 'invoice') {
        mark_sent('invoices', $id);
    }
    return $note;
}

// ------------------------------------------------------------------ running them

/** Everything that is due in the open company. */
function run_company_jobs(int $stop): array
{
    $out = ['made' => 0, 'sent' => 0, 'failed' => 0];
    $s = settings();
    if ($s['onboarded'] !== '1' || $s['auto_home'] !== home_id()) {
        return $out;
    }
    while ($out['made'] < 200 && db()->tx(function () {
        $r = db()->row('SELECT * FROM {recurring} WHERE active=1 AND next_date<=? AND (end_date IS NULL OR next_date<=end_date) ORDER BY next_date, id LIMIT 1', [today()]);
        $r && make_recurring($r);
        return $r;
    })) {
        $out['made']++;
    }
    if (!smtp_ready($s) || (int)date('G') < to_int($s['remind_hour'], 9)) {
        return $out;
    }
    // stopped in the middle of sending: say so, but do not risk sending it twice
    db()->q("UPDATE {mails} SET status='failed', tries=?, note='Sending was interrupted. Ask the customer whether it arrived.' WHERE status='sending' AND updated_at<?", [MAX_TRIES, gmdate('Y-m-d H:i:s', time() - 3600)]);
    for ($skip = [], $bad = 0; time() < $stop && $bad < 2;) {  // two failures in a row: the mail server has a problem, try again later
        if (!$job = next_mail($skip)) {
            break;
        }
        $skip[$job[0]] = true;
        $ok = send_mail_job(...$job) === '';
        $bad = $ok ? 0 : $bad + 1;
        $out[$ok ? 'sent' : 'failed']++;
    }
    return $out;
}

/** The tasks of all companies; one at a time, however many visitors there are. */
function run_jobs(bool $cron, int $seconds = 45): array
{
    $out = ['made' => 0, 'sent' => 0, 'failed' => 0];
    $f = fopen(store_dir('jobs.json'), 'c+b');
    if (!$f || !flock($f, LOCK_EX | LOCK_NB)) {
        return $out;
    }
    ignore_user_abort(true);
    @set_time_limit($seconds + 90);
    try {
        $log = json_decode((string)stream_get_contents($f), true) ?: [];
        $log[$cron ? 'cron' : 'visit'] = time();
        rewind($f);
        ftruncate($f, 0);
        fwrite($f, json_encode($log));
        fflush($f);
        $was = current_company();
        $stop = time() + $seconds;
        foreach (load_registry()['order'] as $cid) {
            current_company($cid, false);
            try {
                foreach (run_company_jobs($stop) as $k => $n) {
                    $out[$k] += $n;
                }
            } catch (Throwable $e) {
                error_log("Eazy Invoice automatic tasks: $e");
            }
        }
        current_company($was, false);
    } finally {
        fclose($f);
    }
    return $out;
}

function jobs_last(string $by): int
{
    return (int)((json_decode((string)@file_get_contents(store_dir('jobs.json')), true) ?: [])[$by] ?? 0);
}

/** Asked by the open app now and then; real work is done at most every ten minutes. */
function api_jobs_run(): array
{
    return empty(body()['now']) && jobs_last('visit') > time() - 600 ? ['made' => 0, 'sent' => 0, 'failed' => 0] : run_jobs(false);
}

function cron_key(): string
{
    return substr(hash_hmac('sha256', 'cron', $GLOBALS['cfg']['secret']), 0, 32);
}

function cron_request(string $key): void
{
    send_headers('text/plain; charset=utf-8', hash_equals(cron_key(), $key) ? 200 : 403);
    if (http_response_code() === 403) {
        echo 'Forbidden';
        return;
    }
    $r = run_jobs(true);
    echo "OK. New invoices: {$r['made']}, e-mails sent: {$r['sent']}, failed: {$r['failed']}\n";
}

// ------------------------------------------------------------------ settings

function api_invoice_reminders(int $id): array
{
    db()->update('invoices', $id, ['no_reminders' => empty(body()['on']) ? 1 : 0]);
    return load_invoice($id);
}

/** This copy of the data takes over. Reminders start again from today. */
function api_automation_here(): array
{
    put_settings(['auto_home' => home_id(), 'remind_since' => today()]);
    return api_automation();
}

/** What was sent and what comes next, for Settings. */
function api_automation(): array
{
    $s = settings();
    $t = today();
    $log = array_map(function ($m) {
        $m['customer_name'] = (json_decode($m['customer_snapshot'] ?: '{}', true) ?: [])['name'] ?? '' ?: '—';
        unset($m['customer_snapshot']);
        return $m;
    }, db()->all('SELECT m.id, m.invoice_id, m.stage, m.status, m.email, m.note, m.updated_at, i.number, i.customer_snapshot FROM {mails} m
        JOIN {invoices} i ON i.id=m.invoice_id ORDER BY m.updated_at DESC, m.id DESC LIMIT 10'));
    [$next, $noEmail] = [[], 0];
    foreach (reminder_rows($s) as $inv) {
        $coming = array_values(array_filter(reminder_stages($inv, $s), fn($x) => $x[1] > $t && $x[1] <= add_days($t, 14)));
        $now = due_reminder($inv, $s);
        if ($now && !db()->row('SELECT id FROM {mails} WHERE invoice_id=? AND stage=?', [$inv['id'], $now])) {
            array_unshift($coming, [$now, $t]);
        }
        if (!$coming) {
            continue;
        }
        if (contact_of($inv)['email'] === '') {
            $noEmail++;
            continue;
        }
        foreach ($coming as [$stage, $date]) {
            $next[] = ['date' => $date, 'stage' => $stage, 'invoice_id' => $inv['id'], 'number' => $inv['number'], 'customer_name' => $inv['customer_name']];
        }
    }
    usort($next, fn($a, $b) => [$a['date'], $a['invoice_id']] <=> [$b['date'], $b['invoice_id']]);
    return ['here' => is_home($s), 'smtp_ready' => smtp_ready($s), 'log' => $log, 'next' => array_slice($next, 0, 8), 'next_count' => count($next), 'no_email' => $noEmail,
        'cron' => ['url' => site_url() . '?cron=' . cron_key(), 'last' => jobs_last('cron')]];
}
