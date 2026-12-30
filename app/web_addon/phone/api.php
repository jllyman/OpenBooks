<?php
/*
 * OpenBooks phone app: the endpoint the phones use.
 *
 * A phone proves who it is with the X-OpenBooks-Device header (device id and
 * its secret token; this server keeps only the token's SHA-256). Everything a
 * phone reads or sends here is encrypted by OpenBooks or by the phone itself.
 *
 *   GET  api.php?action=pair_offer&pair=ID   -> the one-time pairing offer (no sign-in yet)
 *   POST api.php?action=pair_answer&pair=ID  -> the phone's answer, once
 *   GET  api.php?action=snapshot             -> OpenBooks' copy, with this phone's key only
 *   POST api.php?action=send                 -> something the phone made {id, box}
 *   GET  api.php?action=pair_status&device=D -> has OpenBooks let this phone in yet?
 *   GET  api.php?action=waiting              -> what this phone sent that OpenBooks hasn't collected
 */
define('OPENBOOKS_ADDON', true);
require dirname(__DIR__) . '/lib.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: no-referrer');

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

$action = isset($_GET['action']) ? (string) $_GET['action'] : '';
$method = $_SERVER['REQUEST_METHOD'];

// ---------------------------------------------------------------- pairing (before the phone has a token)

if ($action === 'pair_offer' || $action === 'pair_answer') {
    if (!rate_ok('pair', 30, 3600)) {
        reply(429, ['error' => 'Too many tries. Wait an hour.']);
    }
    $pair = isset($_GET['pair']) ? (string) $_GET['pair'] : '';
    $file = phone_dir('pair') . '/' . $pair . '.json';
    $found = is_hex($pair, 16) ? read_json($file, null) : null;
    if (!$found || (int) $found['expires'] < time() || !empty($found['answer'])) {
        reply(404, ['error' => 'This pairing code has expired or was used. Make a new one in OpenBooks.']);
    }
    if ($action === 'pair_offer' && $method === 'GET') {
        reply(200, ['offer' => $found['offer']]);
    }
    if ($action === 'pair_answer' && $method === 'POST') {
        $body = json_body(16384);
        if ($body === null || !is_b64(isset($body['answer']) ? $body['answer'] : null, 8192)) {
            reply(400, ['error' => 'Bad answer.']);
        }
        $found['answer'] = $body['answer'];
        write_json($file, $found);
        reply(200, ['saved' => true]);
    }
    reply(400, ['error' => 'Unknown action.']);
}

// While pairing, the phone asks whether OpenBooks has let it in yet (yes or no, nothing else).
if ($action === 'pair_status' && $method === 'GET') {
    if (!rate_ok('pair-wait', 200, 3600)) {
        reply(429, ['error' => 'Too many tries. Wait an hour.']);
    }
    $id = isset($_GET['device']) ? (string) $_GET['device'] : '';
    $state = phone_state();
    reply(200, ['ready' => is_hex($id, 16) && isset($state['devices'][$id]) && !empty($state['enabled'])]);
}

// ---------------------------------------------------------------- everything else needs a paired phone

$header = isset($_SERVER['HTTP_X_OPENBOOKS_DEVICE']) ? (string) $_SERVER['HTTP_X_OPENBOOKS_DEVICE'] : '';
$parts = explode('.', $header, 2);
$state = phone_state();
$device = count($parts) === 2 ? $parts[0] : '';
$known = is_hex($device, 16) && isset($state['devices'][$device]);
if (!$known || !hash_equals((string) $state['devices'][$device]['token_hash'], hash('sha256', $parts[1]))) {
    if (!rate_ok('phone-fail', 20, 3600)) {
        reply(429, ['error' => 'Too many tries. Wait an hour.']);
    }
    reply(401, ['error' => 'This phone is not paired, or was removed in OpenBooks.']);
}
if (empty($state['enabled'])) {
    reply(403, ['error' => 'The phone app is turned off in OpenBooks.']);
}
if (!rate_ok('phone-' . $device, 600, 3600)) {
    reply(429, ['error' => 'Too many tries. Wait a while.']);
}
$outbox = phone_dir('outbox/' . $device);

if ($action === 'snapshot' && $method === 'GET') {
    $snapshot = read_json(phone_dir() . '/snapshot.json', null);
    if (!$snapshot || !isset($snapshot['keys'][$device])) {
        reply(404, ['error' => 'OpenBooks has not made a copy for this phone yet. Is it running on the PC?']);
    }
    reply(200, ['id' => $snapshot['id'], 'created' => $snapshot['created'], 'data' => $snapshot['data'],
        'key' => $snapshot['keys'][$device]]);
}

if ($action === 'send' && $method === 'POST') {
    $body = json_body(MAX_ITEM_BYTES + 1024);
    if ($body === null || !is_hex(isset($body['id']) ? $body['id'] : null, 32) || !is_b64(isset($body['box']) ? $body['box'] : null, MAX_ITEM_BYTES)) {
        reply(400, ['error' => 'Bad item.']);
    }
    $file = $outbox . '/' . $body['id'] . '.box';
    if (!is_file($file)) {
        if (count(glob($outbox . '/*.box') ?: []) >= MAX_WAITING) {
            reply(507, ['error' => 'Too much is waiting for OpenBooks. Open OpenBooks on the PC to collect it.']);
        }
        $tmp = $file . '.tmp';
        if (file_put_contents($tmp, $body['box'], LOCK_EX) === false || !rename($tmp, $file)) {
            @unlink($tmp);
            reply(500, ['error' => 'Could not save it on the website.']);
        }
    }
    reply(200, ['saved' => $body['id']]);
}

if ($action === 'waiting' && $method === 'GET') {
    $ids = [];
    foreach (glob($outbox . '/*.box') ?: [] as $file) {
        $ids[] = basename($file, '.box');
    }
    reply(200, ['waiting' => $ids]);
}

reply(400, ['error' => 'Unknown action.']);
