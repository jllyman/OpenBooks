<?php
/*
 * OpenBooks website add-on: the endpoint only OpenBooks uses.
 *
 * Every call needs the X-OpenBooks-Token header; this server keeps only its
 * SHA-256. Requests are handed over still sealed: this server can't read them.
 *
 *   GET  api.php?action=ping           -> add-on health
 *   GET  api.php?action=list           -> waiting requests
 *   GET  api.php?action=get&ref=REF    -> one sealed request (base64)
 *   POST api.php?action=delete&ref=REF -> remove it once imported
 *   POST api.php?action=prices         -> publish the price list (JSON body)
 */
define('OPENBOOKS_ADDON', true);
require __DIR__ . '/lib.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');

function reply($status, $data)
{
    http_response_code($status);
    echo json_encode($data, JSON_UNESCAPED_SLASHES);
    exit;
}

$https = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off')
    || (isset($_SERVER['HTTP_X_FORWARDED_PROTO']) && strtolower($_SERVER['HTTP_X_FORWARDED_PROTO']) === 'https');
if (!$https && !cfg('allow_http', false)) {
    reply(403, ['error' => 'Use https.']);
}

protect_data_dir();
$token = isset($_SERVER['HTTP_X_OPENBOOKS_TOKEN']) ? (string) $_SERVER['HTTP_X_OPENBOOKS_TOKEN'] : '';
if ($token === '' || !hash_equals((string) cfg('token_hash'), hash('sha256', $token))) {
    if (!rate_ok('api-fail', 20, 3600)) {
        reply(429, ['error' => 'Too many tries.']);
    }
    reply(401, ['error' => 'Not allowed.']);
}

$action = isset($_GET['action']) ? (string) $_GET['action'] : '';
$method = $_SERVER['REQUEST_METHOD'];
$ref = isset($_GET['ref']) ? (string) $_GET['ref'] : '';
if ($ref !== '' && !preg_match('/^\d{6}-[0-9A-F]{6}$/', $ref)) {
    reply(400, ['error' => 'Bad reference.']);
}
$folder = data_dir('requests');

if ($action === 'ping') {
    $probe = $folder . '/.probe';
    $writable = @file_put_contents($probe, 'ok') !== false;
    @unlink($probe);
    reply(200, [
        'ok' => true,
        'addon_version' => ADDON_VERSION,
        'php' => PHP_VERSION,
        'sodium' => function_exists('sodium_crypto_box_seal'),
        'writable' => $writable,
        'public_key' => cfg('public_key'),
        'waiting' => count(glob($folder . '/*.box') ?: []),
    ]);
}

if ($action === 'list' && $method === 'GET') {
    $items = [];
    foreach (glob($folder . '/*.box') ?: [] as $file) {
        $items[] = ['ref' => basename($file, '.box'), 'size' => filesize($file), 'received' => gmdate('c', filemtime($file))];
    }
    reply(200, ['requests' => $items]);
}

if ($action === 'get' && $method === 'GET' && $ref !== '') {
    $file = $folder . '/' . $ref . '.box';
    if (!is_file($file)) {
        reply(404, ['error' => 'Not found.']);
    }
    reply(200, ['ref' => $ref, 'sealed' => base64_encode((string) file_get_contents($file))]);
}

if ($action === 'delete' && $method === 'POST' && $ref !== '') {
    $file = $folder . '/' . $ref . '.box';
    if (is_file($file)) {
        @unlink($file);
    }
    reply(200, ['deleted' => $ref]);
}

if ($action === 'prices' && $method === 'POST') {
    $body = json_decode((string) file_get_contents('php://input'), true);
    if (!is_array($body) || !isset($body['services']) || !is_array($body['services'])) {
        reply(400, ['error' => 'Bad price list.']);
    }
    $clean = ['types' => [], 'services' => [], 'note' => one_line(isset($body['note']) ? $body['note'] : '', 300), 'updated' => gmdate('c')];
    foreach ((isset($body['types']) && is_array($body['types'])) ? $body['types'] : [] as $t) {
        $t = one_line($t, 60);
        if ($t !== '') {
            $clean['types'][] = $t;
        }
    }
    foreach (array_slice($body['services'], 0, 200) as $s) {
        if (!is_array($s) || !isset($s['id'], $s['name'], $s['price']) || !is_numeric($s['price'])) {
            continue;
        }
        $clean['services'][] = [
            'id' => one_line($s['id'], 40),
            'name' => one_line($s['name'], 120),
            'price' => number_format(max(0, (float) $s['price']), 2, '.', ''),
            'type' => one_line(isset($s['type']) ? $s['type'] : '', 60),
            'note' => one_line(isset($s['note']) ? $s['note'] : '', 200),
        ];
    }
    if (!$clean['types']) {
        $clean['types'] = ['Automotive', 'General', 'IT'];
    }
    if (file_put_contents(data_dir() . '/prices.json', json_encode($clean, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), LOCK_EX) === false) {
        reply(500, ['error' => 'Could not save the price list.']);
    }
    reply(200, ['saved' => count($clean['services'])]);
}

reply(400, ['error' => 'Unknown action.']);
