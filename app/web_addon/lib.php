<?php
/*
 * OpenBooks website add-on: shared helpers.
 *
 * Requests from the public form are sealed with the OpenBooks public key
 * (libsodium sealed box) before they touch the disk, so only the OpenBooks
 * computer holding the private key can read them. This folder never holds
 * that key. OpenBooks collects the sealed requests over HTTPS with a secret
 * token (only its SHA-256 is stored here) and deletes them once imported.
 */

if (!defined('OPENBOOKS_ADDON')) {
    http_response_code(403);
    exit;
}

const ADDON_VERSION = '1';
const MAX_PHOTOS = 3;
const MAX_PHOTO_BYTES = 8388608; // 8 MB each

function cfg($key, $default = null)
{
    static $config = null;
    if ($config === null) {
        $config = require __DIR__ . '/config.php';
    }
    return array_key_exists($key, $config) ? $config[$key] : $default;
}

function data_dir($sub = '')
{
    $dir = rtrim(cfg('data_dir', __DIR__ . '/data'), '/\\');
    if ($sub !== '') {
        $dir .= '/' . $sub;
    }
    if (!is_dir($dir)) {
        @mkdir($dir, 0700, true);
    }
    return $dir;
}

function protect_data_dir()
{
    $dir = data_dir();
    if (!file_exists($dir . '/.htaccess')) {
        @file_put_contents($dir . '/.htaccess', "Require all denied\nDeny from all\n");
    }
    if (!file_exists($dir . '/index.html')) {
        @file_put_contents($dir . '/index.html', '');
    }
}

function h($value)
{
    return htmlspecialchars((string) $value, ENT_QUOTES, 'UTF-8');
}

function one_line($value, $max = 200)
{
    $value = trim(preg_replace('/[\x00-\x1F\x7F]+/u', ' ', (string) $value));
    return function_exists('mb_substr') ? mb_substr($value, 0, $max, 'UTF-8') : substr($value, 0, $max);
}

function text_block($value, $max = 4000)
{
    $value = str_replace(["\r\n", "\r"], "\n", (string) $value);
    $value = trim(preg_replace('/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]+/u', '', $value));
    return function_exists('mb_substr') ? mb_substr($value, 0, $max, 'UTF-8') : substr($value, 0, $max);
}

function prices()
{
    $file = data_dir() . '/prices.json';
    $list = is_file($file) ? json_decode((string) file_get_contents($file), true) : null;
    if (!is_array($list)) {
        $list = [];
    }
    $list += ['types' => ['Automotive', 'General', 'IT'], 'services' => [], 'note' => ''];
    return $list;
}

function money_text($amount)
{
    return '$' . number_format((float) $amount, 2);
}

function client_key()
{
    $ip = isset($_SERVER['REMOTE_ADDR']) ? $_SERVER['REMOTE_ADDR'] : 'unknown';
    return hash_hmac('sha256', $ip, cfg('form_secret'));
}

/** True when this visitor is still under $max hits of $bucket in $window seconds. */
function rate_ok($bucket, $max, $window)
{
    $file = data_dir('rate') . '/' . $bucket . '-' . substr(client_key(), 0, 32);
    $now = time();
    $hits = [];
    if (is_file($file)) {
        foreach (explode(',', (string) file_get_contents($file)) as $t) {
            if ((int) $t > $now - $window) {
                $hits[] = (int) $t;
            }
        }
    }
    if (count($hits) >= $max) {
        return false;
    }
    $hits[] = $now;
    @file_put_contents($file, implode(',', $hits), LOCK_EX);
    if (mt_rand(1, 50) === 1) {
        foreach (glob(data_dir('rate') . '/*') ?: [] as $old) {
            if (filemtime($old) < $now - 86400) {
                @unlink($old);
            }
        }
    }
    return true;
}

/** A signed "form shown at" stamp: catches bots that post instantly or replay old forms. */
function form_stamp()
{
    $t = (string) time();
    return $t . '.' . hash_hmac('sha256', 'form' . $t, cfg('form_secret'));
}

function stamp_ok($stamp)
{
    $parts = explode('.', (string) $stamp, 2);
    if (count($parts) !== 2 || !ctype_digit($parts[0])) {
        return false;
    }
    if (!hash_equals(hash_hmac('sha256', 'form' . $parts[0], cfg('form_secret')), $parts[1])) {
        return false;
    }
    $age = time() - (int) $parts[0];
    return $age >= 3 && $age <= 86400;
}

function seal($plain)
{
    $public = base64_decode(cfg('public_key'), true);
    if ($public === false || strlen($public) !== SODIUM_CRYPTO_BOX_PUBLICKEYBYTES) {
        throw new RuntimeException('The OpenBooks key in config.php is not valid.');
    }
    return sodium_crypto_box_seal($plain, $public);
}

function new_reference()
{
    return date('ymd') . '-' . strtoupper(bin2hex(random_bytes(3)));
}

function save_request($ref, $payload)
{
    $sealed = seal(json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
    $dir = data_dir('requests');
    $tmp = $dir . '/' . $ref . '.tmp';
    if (file_put_contents($tmp, $sealed, LOCK_EX) === false || !rename($tmp, $dir . '/' . $ref . '.box')) {
        @unlink($tmp);
        throw new RuntimeException('Could not save the request.');
    }
}

function valid_email($value)
{
    return $value !== '' && filter_var($value, FILTER_VALIDATE_EMAIL) !== false;
}

function send_mail($to, $subject, $body)
{
    $from = cfg('from_email');
    if (!valid_email($to) || !valid_email((string) $from)) {
        return false;
    }
    $name = one_line(cfg('business_name', ''), 80);
    $headers = [
        'From: ' . ($name !== '' ? '"' . str_replace('"', '', $name) . '" ' : '') . '<' . $from . '>',
        'Reply-To: ' . $from,
        'MIME-Version: 1.0',
        'Content-Type: text/plain; charset=UTF-8',
    ];
    $subject = '=?UTF-8?B?' . base64_encode(one_line($subject, 150)) . '?=';
    return @mail($to, $subject, $body, implode("\r\n", $headers), '-f' . $from);
}
