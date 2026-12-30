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
 *
 * The phone app (all of it encrypted by OpenBooks or the phone):
 *   POST phone_devices                 -> which phones may connect, and on/off
 *   POST phone_snapshot                -> the phones' encrypted copy
 *   POST phone_off                     -> remove the copy and pairings
 *   POST pair_offer&pair=ID            -> a one-time pairing offer
 *   GET  pair_answer&pair=ID           -> the phone's answer, once it comes
 *   POST pair_delete&pair=ID
 *   GET  phone_outbox                  -> what phones sent, waiting
 *   GET  phone_item&device=D&item=I    -> one of them
 *   POST phone_item_delete&device=D&item=I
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

if (!request_is_https() && !cfg('allow_http', false)) {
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
        'phone' => true,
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

// ---------------------------------------------------------------- phone app

$pair = isset($_GET['pair']) ? (string) $_GET['pair'] : '';
$device = isset($_GET['device']) ? (string) $_GET['device'] : '';
$item = isset($_GET['item']) ? (string) $_GET['item'] : '';
if (($pair !== '' && !is_hex($pair, 16)) || ($device !== '' && !is_hex($device, 16)) || ($item !== '' && !is_hex($item, 32))) {
    reply(400, ['error' => 'Bad reference.']);
}

if ($action === 'phone_devices' && $method === 'POST') {
    $body = json_body(1048576);
    if ($body === null || !isset($body['devices']) || !is_array($body['devices'])) {
        reply(400, ['error' => 'Bad device list.']);
    }
    $devices = [];
    foreach (array_slice($body['devices'], 0, 50) as $d) {
        if (is_array($d) && isset($d['id'], $d['token_hash']) && is_hex($d['id'], 16) && is_hex($d['token_hash'], 64)) {
            $devices[$d['id']] = ['token_hash' => $d['token_hash']];
        }
    }
    foreach (glob(phone_dir('outbox') . '/*', GLOB_ONLYDIR) ?: [] as $dir) {
        if (!isset($devices[basename($dir)])) {
            remove_tree($dir); // a phone that was cut off
        }
    }
    if (!write_json(phone_dir() . '/devices.json', ['enabled' => !empty($body['enabled']), 'devices' => $devices])) {
        reply(500, ['error' => 'Could not save.']);
    }
    reply(200, ['devices' => count($devices)]);
}

if ($action === 'phone_snapshot' && $method === 'POST') {
    $body = json_body(MAX_SNAPSHOT_BYTES);
    if ($body === null || !isset($body['id'], $body['data'], $body['keys']) || !is_hex($body['id'], 32)
        || !is_b64($body['data'], MAX_SNAPSHOT_BYTES) || !is_array($body['keys'])) {
        reply(400, ['error' => 'Bad copy.']);
    }
    $keys = [];
    foreach ($body['keys'] as $id => $key) {
        if (is_hex((string) $id, 16) && is_b64($key, 1048576)) {
            $keys[$id] = $key;
        }
    }
    $snapshot = ['id' => $body['id'], 'created' => one_line(isset($body['created']) ? $body['created'] : '', 40),
        'data' => $body['data'], 'keys' => $keys];
    if (!write_json(phone_dir() . '/snapshot.json', $snapshot)) {
        reply(500, ['error' => 'Could not save the copy. Is the hosting space full?']);
    }
    reply(200, ['saved' => $body['id']]);
}

if ($action === 'phone_off' && $method === 'POST') {
    @unlink(phone_dir() . '/snapshot.json');
    remove_tree(phone_dir('pair'));
    $state = phone_state();
    write_json(phone_dir() . '/devices.json', ['enabled' => false, 'devices' => $state['devices']]);
    reply(200, ['off' => true]);
}

if ($action === 'pair_offer' && $method === 'POST' && $pair !== '') {
    $body = json_body(65536);
    if ($body === null || !is_b64(isset($body['offer']) ? $body['offer'] : null, 32768)) {
        reply(400, ['error' => 'Bad offer.']);
    }
    clean_pairings();
    $minutes = max(1, min(60, isset($body['minutes']) ? (int) $body['minutes'] : 15));
    write_json(phone_dir('pair') . '/' . $pair . '.json', ['offer' => $body['offer'], 'answer' => null, 'expires' => time() + $minutes * 60]);
    reply(200, ['saved' => $pair]);
}

if ($action === 'pair_answer' && $method === 'GET' && $pair !== '') {
    $found = read_json(phone_dir('pair') . '/' . $pair . '.json', null);
    reply(200, ['answer' => ($found && isset($found['answer'])) ? $found['answer'] : null]);
}

if ($action === 'pair_delete' && $method === 'POST' && $pair !== '') {
    @unlink(phone_dir('pair') . '/' . $pair . '.json');
    reply(200, ['deleted' => $pair]);
}

if ($action === 'phone_outbox' && $method === 'GET') {
    $items = [];
    foreach (glob(phone_dir('outbox') . '/*/*.box') ?: [] as $file) {
        $items[] = ['device' => basename(dirname($file)), 'id' => basename($file, '.box'), 'size' => filesize($file)];
    }
    reply(200, ['items' => $items]);
}

if ($action === 'phone_item' && $method === 'GET' && $device !== '' && $item !== '') {
    $file = phone_dir('outbox') . '/' . $device . '/' . $item . '.box';
    if (!is_file($file)) {
        reply(404, ['error' => 'Not found.']);
    }
    reply(200, ['box' => (string) file_get_contents($file)]);
}

if ($action === 'phone_item_delete' && $method === 'POST' && $device !== '' && $item !== '') {
    @unlink(phone_dir('outbox') . '/' . $device . '/' . $item . '.box');
    reply(200, ['deleted' => $item]);
}

reply(400, ['error' => 'Unknown action.']);
