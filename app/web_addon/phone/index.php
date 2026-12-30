<?php
/*
 * OpenBooks phone app. The page holds no data: once unlocked with the PIN,
 * app.js reads OpenBooks' encrypted copy and opens it on the phone itself.
 */
define('OPENBOOKS_ADDON', true);
require dirname(__DIR__) . '/lib.php';

if (!request_is_https() && !cfg('allow_http', false)) {
    header('Location: https://' . $_SERVER['HTTP_HOST'] . $_SERVER['REQUEST_URI'], true, 301);
    exit;
}

header('Content-Type: text/html; charset=utf-8');
header('Cache-Control: no-cache');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: no-referrer');
header('X-Frame-Options: DENY');
header('Permissions-Policy: camera=(), microphone=(), geolocation=()');
header("Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    . "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
if (request_is_https()) {
    header('Strict-Transport-Security: max-age=31536000');
}
$v = ADDON_VERSION . '-' . substr(md5((string) @filemtime(__DIR__ . '/app.js') . @filemtime(__DIR__ . '/app.css')), 0, 8);
$name = h(cfg('business_name', 'OpenBooks'));
?><!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#1e3a8a">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="<?= $name ?>">
<title><?= $name ?></title>
<link rel="manifest" href="manifest.json">
<link rel="stylesheet" href="app.css?v=<?= h($v) ?>">
</head>
<body>
<main id="app" aria-live="polite"><p class="loading">Loading…</p></main>
<noscript><p class="loading">The phone app needs JavaScript turned on.</p></noscript>
<script src="app.js?v=<?= h($v) ?>"></script>
</body>
</html>
