<?php
/* OpenBooks website add-on: the public "Request a quote" form. */
define('OPENBOOKS_ADDON', true);
require __DIR__ . '/lib.php';

header('X-Frame-Options: SAMEORIGIN');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: same-origin');
header("Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; form-action 'self'; frame-ancestors 'self'");
header('Cache-Control: no-store');

protect_data_dir();
$list = prices();
$services = $list['services'];
$types = $list['types'];
$business = cfg('business_name', 'Our shop');
$errors = [];
$done = null;
$v = [];

function field($name, $max = 200)
{
    return isset($_POST[$name]) ? one_line($_POST[$name], $max) : '';
}

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $v = [
        'name' => field('name', 160),
        'phone' => field('phone', 40),
        'email' => field('email', 160),
        'address' => field('address', 160),
        'city' => field('city', 80),
        'state' => field('state', 40),
        'postal_code' => field('postal_code', 20),
        'type' => field('type', 60),
        'vehicle_year' => field('vehicle_year', 10),
        'vehicle_make' => field('vehicle_make', 60),
        'vehicle_model' => field('vehicle_model', 60),
        'vehicle_vin' => field('vehicle_vin', 40),
        'vehicle_mileage' => field('vehicle_mileage', 20),
        'device_type' => field('device_type', 80),
        'device_system' => field('device_system', 80),
        'contact_time' => field('contact_time', 120),
        'description' => isset($_POST['description']) ? text_block($_POST['description']) : '',
    ];
    $picked = isset($_POST['services']) && is_array($_POST['services']) ? array_map('strval', $_POST['services']) : [];

    if (field('website') !== '' || !stamp_ok(isset($_POST['stamp']) ? $_POST['stamp'] : '')) {
        $errors[] = 'Something went wrong with the form. Please reload the page and try again.';
    } elseif (!rate_ok('form', 5, 3600)) {
        $errors[] = 'We have received several requests from you already. Please call us, or try again later.';
    }
    if ($v['name'] === '') {
        $errors[] = 'Please enter your name.';
    }
    if ($v['phone'] === '' && $v['email'] === '') {
        $errors[] = 'Please give a phone number or an email address so we can reach you.';
    }
    if ($v['email'] !== '' && !valid_email($v['email'])) {
        $errors[] = 'That email address does not look right.';
    }
    if ($v['description'] === '' && !$picked) {
        $errors[] = 'Please tell us what you need.';
    }
    if (!in_array($v['type'], $types, true)) {
        $v['type'] = '';
    }

    // Prices come from the published list, never from the browser.
    $chosen = [];
    $estimate = 0.0;
    foreach ($services as $service) {
        if (in_array((string) $service['id'], $picked, true)) {
            $chosen[] = ['id' => (string) $service['id'], 'name' => (string) $service['name'], 'price' => (string) $service['price']];
            $estimate += (float) $service['price'];
        }
    }

    $photos = [];
    if (!$errors && isset($_FILES['photos']) && is_array($_FILES['photos']['name'])) {
        $allowed = [IMAGETYPE_JPEG => 'image/jpeg', IMAGETYPE_PNG => 'image/png', IMAGETYPE_GIF => 'image/gif', IMAGETYPE_WEBP => 'image/webp'];
        foreach ($_FILES['photos']['name'] as $i => $original) {
            $error = $_FILES['photos']['error'][$i];
            if ($error === UPLOAD_ERR_NO_FILE) {
                continue;
            }
            if (count($photos) >= MAX_PHOTOS) {
                $errors[] = 'Please send at most ' . MAX_PHOTOS . ' photos.';
                break;
            }
            $tmp = $_FILES['photos']['tmp_name'][$i];
            if ($error !== UPLOAD_ERR_OK || !is_uploaded_file($tmp) || filesize($tmp) > MAX_PHOTO_BYTES) {
                $errors[] = 'A photo could not be added (each must be under 8 MB).';
                break;
            }
            $info = @getimagesize($tmp);
            if (!$info || !isset($allowed[$info[2]])) {
                $errors[] = 'Photos must be JPEG, PNG, GIF or WebP pictures.';
                break;
            }
            $photos[] = ['name' => one_line(basename((string) $original), 120), 'type' => $allowed[$info[2]], 'data' => base64_encode((string) file_get_contents($tmp))];
        }
    }

    if (!$errors) {
        $ref = new_reference();
        $payload = $v + [
            'ref' => $ref,
            'received_at' => gmdate('c'),
            'services' => $chosen,
            'estimate' => number_format($estimate, 2, '.', ''),
            'photos' => $photos,
            'addon_version' => ADDON_VERSION,
        ];
        try {
            save_request($ref, $payload);
            $done = ['ref' => $ref, 'estimate' => $estimate, 'services' => $chosen];
            if ($v['email'] !== '') {
                $lines = ["Hi " . $v['name'] . ",", '', "Thanks for your request. We'll get back to you soon with a quote.", '', 'Your reference: ' . $ref];
                if ($chosen) {
                    $lines[] = '';
                    $lines[] = 'You asked about:';
                    foreach ($chosen as $c) {
                        $lines[] = '- ' . $c['name'] . ' (from ' . money_text($c['price']) . ')';
                    }
                    $lines[] = 'Estimate: from ' . money_text($estimate) . '. This is an estimate, not a final price.';
                }
                $lines[] = '';
                $lines[] = $business;
                if (cfg('phone')) {
                    $lines[] = cfg('phone');
                }
                send_mail($v['email'], 'We got your request (' . $ref . ')', implode("\n", $lines));
            }
            if (cfg('notify_email')) {
                // No customer details in the notice: they stay sealed until OpenBooks opens them.
                send_mail(cfg('notify_email'), 'New quote request ' . $ref, "A new quote request came in from the website.\n\nOpen OpenBooks and go to Website requests to see it.\n\nReference: " . $ref);
            }
        } catch (Exception $e) {
            $errors[] = 'Sorry, we could not save your request. Please call us instead.';
        }
    }
}
?><!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Request a quote - <?= h($business) ?></title>
<style>
:root { --ink:#1f2933; --muted:#64748b; --line:#d9e0e8; --accent:#2563eb; --bg:#f4f6f9; --bad:#b91c1c; }
* { box-sizing: border-box; }
body { margin:0; font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; color:var(--ink); background:var(--bg); }
main { max-width:760px; margin:0 auto; padding:24px 16px 48px; }
h1 { font-size:1.6rem; margin:0 0 4px; }
.lead { color:var(--muted); margin:0 0 20px; }
.card { background:#fff; border:1px solid var(--line); border-radius:10px; padding:18px; margin-bottom:16px; }
.card h2 { font-size:1.05rem; margin:0 0 12px; }
label { display:block; font-weight:600; font-size:.92rem; margin-bottom:10px; }
input, select, textarea { display:block; width:100%; margin-top:4px; padding:10px 12px; font:inherit; border:1px solid var(--line); border-radius:8px; background:#fff; }
textarea { min-height:110px; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:0 12px; }
.service { display:flex; align-items:flex-start; gap:10px; padding:10px; border:1px solid var(--line); border-radius:8px; margin-bottom:8px; font-weight:400; }
.service input { width:auto; margin-top:4px; }
.service .price { margin-left:auto; font-weight:600; white-space:nowrap; }
.service small { display:block; color:var(--muted); }
.estimate { display:flex; justify-content:space-between; font-weight:700; padding-top:8px; border-top:1px solid var(--line); }
.hint { color:var(--muted); font-size:.85rem; font-weight:400; }
.errors { background:#fef2f2; border:1px solid #fecaca; color:var(--bad); border-radius:8px; padding:12px 16px; margin-bottom:16px; }
button { background:var(--accent); color:#fff; border:0; border-radius:8px; padding:12px 22px; font:inherit; font-weight:600; cursor:pointer; width:100%; }
.trap { position:absolute; left:-9999px; width:1px; height:1px; overflow:hidden; }
.done { text-align:center; }
.ref { font-size:1.3rem; font-weight:700; letter-spacing:.04em; }
[hidden] { display:none !important; }
</style>
</head>
<body>
<main>
<?php if ($done): ?>
    <div class="card done">
        <h1>Thanks, we got your request</h1>
        <p class="lead">We'll get back to you soon with a quote.</p>
        <p>Your reference</p>
        <p class="ref"><?= h($done['ref']) ?></p>
        <?php if ($done['services']): ?>
            <p>Estimate: from <strong><?= h(money_text($done['estimate'])) ?></strong><br><span class="hint">This is an estimate, not a final price. We'll confirm after we take a look.</span></p>
        <?php endif; ?>
        <?php if (cfg('phone')): ?><p class="hint">Questions? Call <?= h(cfg('phone')) ?>.</p><?php endif; ?>
    </div>
<?php else: ?>
    <h1>Request a quote</h1>
    <p class="lead"><?= h($business) ?>. Tell us what you need and we'll send you a quote.</p>
    <?php if ($errors): ?><div class="errors"><?php foreach ($errors as $e): ?><div><?= h($e) ?></div><?php endforeach; ?></div><?php endif; ?>
    <form method="post" enctype="multipart/form-data" novalidate>
        <input type="hidden" name="stamp" value="<?= h(form_stamp()) ?>">
        <div class="trap" aria-hidden="true"><label>Leave this empty<input name="website" tabindex="-1" autocomplete="off"></label></div>

        <div class="card">
            <h2>About you</h2>
            <label>Your name<input name="name" value="<?= h(isset($v['name']) ? $v['name'] : '') ?>" autocomplete="name" required></label>
            <div class="grid">
                <label>Phone<input name="phone" type="tel" value="<?= h(isset($v['phone']) ? $v['phone'] : '') ?>" autocomplete="tel"></label>
                <label>Email<input name="email" type="email" value="<?= h(isset($v['email']) ? $v['email'] : '') ?>" autocomplete="email"></label>
            </div>
            <label>Street address <span class="hint">(optional)</span><input name="address" value="<?= h(isset($v['address']) ? $v['address'] : '') ?>" autocomplete="street-address"></label>
            <div class="grid">
                <label>City<input name="city" value="<?= h(isset($v['city']) ? $v['city'] : '') ?>" autocomplete="address-level2"></label>
                <label>State<input name="state" value="<?= h(isset($v['state']) ? $v['state'] : '') ?>" autocomplete="address-level1"></label>
                <label>ZIP<input name="postal_code" value="<?= h(isset($v['postal_code']) ? $v['postal_code'] : '') ?>" autocomplete="postal-code"></label>
            </div>
            <label>Best time to reach you <span class="hint">(optional)</span><input name="contact_time" value="<?= h(isset($v['contact_time']) ? $v['contact_time'] : '') ?>"></label>
        </div>

        <div class="card">
            <h2>What do you need?</h2>
            <label>Kind of work
                <select name="type" data-type>
                    <option value="">Choose one</option>
                    <?php foreach ($types as $t): ?><option value="<?= h($t) ?>" <?= (isset($v['type']) && $v['type'] === $t) ? 'selected' : '' ?>><?= h($t) ?></option><?php endforeach; ?>
                </select>
            </label>
            <?php if ($services): ?>
                <p class="hint">Pick any that apply to see an estimate.</p>
                <?php foreach ($services as $s): ?>
                    <label class="service" data-service-type="<?= h(isset($s['type']) ? $s['type'] : '') ?>">
                        <input type="checkbox" name="services[]" value="<?= h($s['id']) ?>" data-price="<?= h($s['price']) ?>" <?= (isset($picked) && in_array((string) $s['id'], $picked, true)) ? 'checked' : '' ?>>
                        <span><?= h($s['name']) ?><?php if (!empty($s['note'])): ?><small><?= h($s['note']) ?></small><?php endif; ?></span>
                        <span class="price">from <?= h(money_text($s['price'])) ?></span>
                    </label>
                <?php endforeach; ?>
                <div class="estimate"><span>Estimate</span><span data-estimate>from $0.00</span></div>
                <p class="hint"><?= h($list['note'] ?: 'Estimates are a starting point, not a final price. We confirm the price before any work.') ?></p>
            <?php endif; ?>
            <label>Tell us about it<textarea name="description" placeholder="What's happening, what you'd like done"><?= h(isset($v['description']) ? $v['description'] : '') ?></textarea></label>
        </div>

        <div class="card" data-section="vehicle">
            <h2>Vehicle <span class="hint">(if it's for a vehicle)</span></h2>
            <div class="grid">
                <label>Year<input name="vehicle_year" inputmode="numeric" value="<?= h(isset($v['vehicle_year']) ? $v['vehicle_year'] : '') ?>"></label>
                <label>Make<input name="vehicle_make" value="<?= h(isset($v['vehicle_make']) ? $v['vehicle_make'] : '') ?>"></label>
                <label>Model<input name="vehicle_model" value="<?= h(isset($v['vehicle_model']) ? $v['vehicle_model'] : '') ?>"></label>
                <label>Mileage<input name="vehicle_mileage" inputmode="numeric" value="<?= h(isset($v['vehicle_mileage']) ? $v['vehicle_mileage'] : '') ?>"></label>
            </div>
            <label>VIN <span class="hint">(optional)</span><input name="vehicle_vin" value="<?= h(isset($v['vehicle_vin']) ? $v['vehicle_vin'] : '') ?>"></label>
        </div>

        <div class="card" data-section="device">
            <h2>Computer or device <span class="hint">(if it's for one)</span></h2>
            <div class="grid">
                <label>Device<input name="device_type" placeholder="Laptop, desktop, printer..." value="<?= h(isset($v['device_type']) ? $v['device_type'] : '') ?>"></label>
                <label>System<input name="device_system" placeholder="Windows 11, macOS..." value="<?= h(isset($v['device_system']) ? $v['device_system'] : '') ?>"></label>
            </div>
        </div>

        <div class="card">
            <h2>Photos <span class="hint">(optional, up to <?= MAX_PHOTOS ?>)</span></h2>
            <input type="file" name="photos[]" accept="image/*" multiple>
        </div>

        <button type="submit">Send my request</button>
        <p class="hint">Your details are encrypted as soon as they reach us and are only used to answer your request.</p>
    </form>
    <script>
    (function () {
        var form = document.querySelector('form');
        var type = form.querySelector('[data-type]');
        var total = form.querySelector('[data-estimate]');
        function update() {
            var t = type.value;
            form.querySelectorAll('[data-section]').forEach(function (s) {
                var want = s.getAttribute('data-section') === 'vehicle' ? /auto|vehicle|car/i : /\bit\b|computer|device|tech/i;
                s.hidden = t !== '' && !want.test(t);
            });
            var sum = 0;
            form.querySelectorAll('[data-service-type]').forEach(function (row) {
                var st = row.getAttribute('data-service-type');
                var box = row.querySelector('input');
                row.hidden = t !== '' && st !== '' && st !== t && !box.checked;
                if (box.checked) { sum += parseFloat(box.getAttribute('data-price')) || 0; }
            });
            if (total) { total.textContent = 'from $' + sum.toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
        }
        form.addEventListener('change', update);
        update();
    })();
    </script>
<?php endif; ?>
</main>
</body>
</html>
