<?php
// Sending by e-mail with the SMTP account from Settings.
defined('EZ_ROOT') || exit;

const APP_PASSWORD = ['zoho', 'gmail', 'yahoo', 'icloud'];  // these need an app password

function smtp_ready(array $s): bool
{
    return $s['smtp_host'] !== '' && $s['smtp_user'] !== '' && $s['smtp_pass'] !== '';
}

function mailer(string $host, int $port, string $user, string $pass, int $timeout): PHPMailer\PHPMailer\PHPMailer
{
    foreach (['Exception', 'PHPMailer', 'SMTP'] as $f) {
        require_once __DIR__ . "/lib/phpmailer/$f.php";
    }
    $m = new PHPMailer\PHPMailer\PHPMailer(true);
    $m->CharSet = 'UTF-8';
    $m->isSMTP();
    $m->Host = $host;
    $m->Port = $port;
    $m->SMTPSecure = $port === 465 ? 'ssl' : 'tls';
    $m->SMTPAuth = true;
    $m->Username = $user;
    $m->Password = $pass;
    $m->Timeout = $timeout;
    $m->XMailer = ' ';
    return $m;
}

/** Log in at the provider's servers one after the other. Returns [host, port] of the first that accepts the password. */
function find_mail_server(string $provider, string $email, string $pass): array
{
    $p = EZ['mail_servers'][$provider];
    $ports = $p['ports'];
    $refused = $cert = '';
    $reached = false;
    $stop = time() + 40;  // the browser is waiting
    @set_time_limit(120);
    foreach ($p['hosts'] as $host) {
        $host = str_replace('{domain}', strtolower(explode('@', $email)[1]), $host);
        foreach ($ports as $port) {
            if (time() > $stop) {
                break;
            }
            $m = mailer($host, $port, $email, $pass, 8);
            $said = '';
            $m->SMTPDebug = 3;  // what the server answers, to tell a wrong password from a closed port; never shown or stored
            $m->Debugoutput = function ($line) use (&$said) {
                $said .= str_contains($line, 'CLIENT -> SERVER') ? '' : $line . "\n";
            };
            try {
                if ($m->smtpConnect()) {
                    $m->smtpClose();
                    return [$host, $port];
                }
            } catch (PHPMailer\PHPMailer\Exception $e) {
                if (preg_match('/^SERVER -> CLIENT: *5\d\d.*$/m', $said, $x) && str_contains($e->getMessage(), 'authenticate')) {
                    $refused = $refused ?: $said;
                }
            }
            if (str_contains($said, 'SERVER -> CLIENT')) {
                $reached = true;
                $ports = [$port];  // this port is not blocked: no need to try the other one again
                if ($refused !== '') {
                    break;
                }
            }
            if ($cert === '' && preg_match('/certificate verify failed|did not match expected|Peer certificate/i', $said)) {
                $cert = $host;
            }
        }
        if ($refused !== '' && $provider !== 'zoho') {
            break;  // one server per account: more wrong logins could get this address blocked
        }
        if (!$reached && $provider !== 'own') {
            break;  // nothing gets through to the first server: the others would not answer either
        }
    }
    if (preg_match('/5\.7\.139|SmtpClientAuthentication/', $refused)) {
        throw new ApiError('Microsoft has sending by password switched off for this mailbox. Ask your Microsoft 365 admin to turn on Authenticated SMTP for it.');
    }
    if ($refused !== '' && !in_array($provider, APP_PASSWORD, true)) {
        throw new ApiError('The password was not accepted. Check the e-mail address and the password.');
    }
    if ($refused !== '') {
        throw new ApiError('The password was not accepted. Use an app password made for Eazy Invoice, not the password you sign in with.');
    }
    if ($cert !== '') {
        throw new ApiError("The security certificate of $cert does not match its name. Ask your hosting company for the right mail server name and fill it in under Manual settings.");
    }
    if ($provider === 'own') {
        throw new ApiError('No mail server found for this address. Ask your hosting company for the mail server name and fill it in under Manual settings.');
    }
    throw new ApiError('The mail server could not be reached. Sending ports 465 and 587 may be blocked here: ask your hosting or internet company to open them.');
}

/** One step: find the server, send a test e-mail to the address itself, then save. Nothing is saved unless it works. */
function api_email_connect(): array
{
    $b = body();
    $s = settings();
    $provider = str($b, 'provider');
    $email = trim(str($b, 'email'));
    if (!isset(EZ['mail_servers'][$provider])) {
        throw new ApiError('Choose your e-mail provider.');
    }
    if (!preg_match('/^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/D', $email)) {
        throw new ApiError('Enter a valid e-mail address.');
    }
    if ($provider === 'microsoft' && preg_match('/@(outlook|hotmail|live|msn)\./i', $email)) {
        throw new ApiError('Microsoft no longer lets apps send from personal Outlook and Hotmail addresses with a password. Use another address, such as Gmail or Zoho.');
    }
    $pass = (string) ($b['password'] ?? '');
    if (in_array($provider, APP_PASSWORD, true)) {
        $pass = preg_replace('/\s+/', '', $pass);  // app passwords are shown in groups with spaces
    }
    if ($pass === '' && strcasecmp($email, $s['smtp_user']) === 0) {
        $pass = $s['smtp_pass'];
    }
    if ($pass === '') {
        throw new ApiError('Enter the password.');
    }
    [$host, $port] = find_mail_server($provider, $email, $pass);
    $new = ['smtp_host' => $host, 'smtp_port' => (string) $port, 'smtp_user' => $email, 'smtp_pass' => $pass, 'smtp_from_name' => trim(str($b, 'from_name'))];
    send_email($new + $s, $email, 'Eazy Invoice test e-mail', 'It works! Eazy Invoice can now send invoices and receipts by e-mail.');
    put_settings($new);
    return api_settings_get();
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
    $m = mailer($s['smtp_host'], to_int($s['smtp_port'], 587), $s['smtp_user'], $s['smtp_pass'], 25);
    try {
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
