<?php
// Sending by e-mail with the SMTP account from Settings.
defined('EZ_ROOT') || exit;

function smtp_ready(array $s): bool
{
    return $s['smtp_host'] !== '' && $s['smtp_user'] !== '' && $s['smtp_pass'] !== '';
}

/** $attachment = [file name, bytes] */
function send_email(array $s, string $to, string $subject, string $body, ?array $attachment = null): void
{
    if (!smtp_ready($s)) {
        throw new ApiError('Set up e-mail sending in Settings first.');
    }
    $to = array_values(array_filter(array_map('trim', preg_split('/[,;]/', $to))));
    if (!$to || array_filter($to, fn($x) => !preg_match('/^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/D', $x))) {
        throw new ApiError('Enter a valid e-mail address.');
    }
    foreach (['Exception', 'PHPMailer', 'SMTP'] as $f) {
        require_once __DIR__ . "/lib/phpmailer/$f.php";
    }
    $m = new PHPMailer\PHPMailer\PHPMailer(true);
    try {
        $m->CharSet = 'UTF-8';
        $m->isSMTP();
        $m->Host = $s['smtp_host'];
        $m->Port = to_int($s['smtp_port'], 587);
        $m->SMTPSecure = $m->Port === 465 ? 'ssl' : 'tls';
        $m->SMTPAuth = true;
        $m->Username = $s['smtp_user'];
        $m->Password = $s['smtp_pass'];
        $m->Timeout = 25;
        $m->XMailer = ' ';
        $m->setFrom(str_contains($s['smtp_user'], '@') ? $s['smtp_user'] : ($s['company_email'] ?: $s['smtp_user']), $s['smtp_from_name'] ?: $s['company_name'] ?: 'Eazy Invoice');
        foreach ($to as $x) {
            $m->addAddress($x);
        }
        if ($s['company_email'] !== '' && $s['company_email'] !== $s['smtp_user']) {
            $m->addReplyTo($s['company_email']);
        }
        $m->Subject = $subject ?: 'Eazy Invoice';
        $m->Body = $body === '' ? ' ' : $body;
        if ($attachment) {
            $m->addStringAttachment($attachment[1], $attachment[0], 'base64', 'application/pdf');
        }
        $m->send();
    } catch (PHPMailer\PHPMailer\Exception $e) {
        if (str_contains($m->ErrorInfo, 'authenticate')) {
            throw new ApiError('E-mail login failed. Check the e-mail address and password in Settings '
                . '(Gmail and Outlook need an App Password, not your normal password).');
        }
        throw new ApiError('Could not send the e-mail: ' . trim(strip_tags($m->ErrorInfo ?: $e->getMessage())));
    }
}

function api_email_test(): array
{
    $s = settings();
    send_email($s, str(body(), 'to') ?: $s['smtp_user'], 'Eazy Invoice test e-mail', 'It works! Eazy Invoice can now send invoices and receipts by e-mail.');
    return ['ok' => true];
}
