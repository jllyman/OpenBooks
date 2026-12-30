/*
 * OpenBooks phone app.
 *
 * Privacy, in short:
 * - All data is opened here, on the phone. The website only stores encrypted
 *   copies it can't read (AES-256-GCM, built into the browser).
 * - Pairing: the QR code's link carries a one-time secret after "#", which
 *   browsers never send to the website. The phone makes its own key and,
 *   with the PC's key, a shared key only these two know (ECDH P-256 + HKDF).
 * - On the phone, that key is locked with your PIN (PBKDF2, 310,000 rounds).
 *   After 10 wrong PINs the phone forgets everything. It locks itself after
 *   5 minutes away.
 * - Everything shown is built with textContent, never as HTML.
 */
'use strict';
(() => {
  const API = 'api.php';
  const SALT = new TextEncoder().encode('OpenBooks phone v1');
  const enc = new TextEncoder();
  const dec = new TextDecoder();
  const ROUNDS = 310000;
  const LOCK_AFTER = 5 * 60 * 1000;
  const MAX_TRIES = 10;
  const KEEP_DONE_DAYS = 14;
  const app = document.getElementById('app');

  const state = {
    vault: null,   // {device_id, token, kdev, company}
    key: null,     // AES key shared with the PC
    data: null,    // OpenBooks' copy
    extra: null,   // this phone's numbers and what OpenBooks did with what it sent
    local: { items: [] },
    snapshotAt: null,
    online: null,
    message: '',
    draft: null,
    lastActive: Date.now(),
  };

  // ------------------------------------------------------------ bytes and crypto

  function b64e(bytes) {
    const b = new Uint8Array(bytes);
    let s = '';
    for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
    return btoa(s);
  }
  function b64d(text) {
    const s = atob(text);
    const b = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) b[i] = s.charCodeAt(i);
    return b;
  }
  function b64url(text) {
    let s = text.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    return b64d(s);
  }
  function randomHex(n) {
    return Array.from(crypto.getRandomValues(new Uint8Array(n)), (x) => x.toString(16).padStart(2, '0')).join('');
  }
  async function hkdfBits(material, info) {
    const base = await crypto.subtle.importKey('raw', material, 'HKDF', false, ['deriveBits']);
    return new Uint8Array(await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt: SALT, info: enc.encode(info) }, base, 256));
  }
  function aesKey(raw) {
    return crypto.subtle.importKey('raw', raw, { name: 'AES-GCM' }, false, ['encrypt', 'decrypt']);
  }
  async function seal(key, plain, aad) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: enc.encode(aad) }, key, plain));
    const out = new Uint8Array(12 + ct.length);
    out.set(iv);
    out.set(ct, 12);
    return out;
  }
  async function unseal(key, bytes, aad) {
    return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.subarray(0, 12), additionalData: enc.encode(aad) }, key, bytes.subarray(12)));
  }
  async function sealJson(key, value, aad) { return b64e(await seal(key, enc.encode(JSON.stringify(value)), aad)); }
  async function unsealJson(key, text, aad) { return JSON.parse(dec.decode(await unseal(key, b64d(text), aad))); }
  async function pinKey(pin, salt) {
    const base = await crypto.subtle.importKey('raw', enc.encode(pin), 'PBKDF2', false, ['deriveKey']);
    return crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: ROUNDS }, base,
      { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  }

  // ------------------------------------------------------------ storage on the phone (all encrypted)

  let dbPromise = null;
  function db() {
    if (!dbPromise) {
      dbPromise = new Promise((resolve, reject) => {
        const open = indexedDB.open('openbooks-phone', 1);
        open.onupgradeneeded = () => open.result.createObjectStore('kv');
        open.onsuccess = () => resolve(open.result);
        open.onerror = () => reject(open.error);
      });
    }
    return dbPromise;
  }
  async function kvGet(key) {
    const d = await db();
    return new Promise((resolve, reject) => {
      const r = d.transaction('kv').objectStore('kv').get(key);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  }
  async function kvSet(key, value) {
    const d = await db();
    return new Promise((resolve, reject) => {
      const t = d.transaction('kv', 'readwrite');
      t.objectStore('kv').put(value, key);
      t.oncomplete = () => resolve();
      t.onerror = () => reject(t.error);
    });
  }
  async function kvClear() {
    const d = await db();
    return new Promise((resolve, reject) => {
      const t = d.transaction('kv', 'readwrite');
      t.objectStore('kv').clear();
      t.oncomplete = () => resolve();
      t.onerror = () => reject(t.error);
    });
  }
  async function saveLocal() {
    await kvSet('local', await sealJson(state.key, state.local, 'local'));
  }

  // ------------------------------------------------------------ talking to the website

  async function call(action, { method = 'GET', body = null, params = {}, auth = true } = {}) {
    const query = new URLSearchParams(Object.assign({ action }, params));
    const headers = { Accept: 'application/json' };
    if (body) headers['Content-Type'] = 'application/json';
    if (auth && state.vault) headers['X-OpenBooks-Device'] = state.vault.device_id + '.' + state.vault.token;
    let response;
    try {
      response = await fetch(API + '?' + query.toString(), { method, headers, body: body ? JSON.stringify(body) : null, cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer' });
    } catch (e) {
      const err = new Error('No connection to the website.');
      err.offline = true;
      throw err;
    }
    let data = {};
    try { data = await response.json(); } catch (e) { /* not JSON */ }
    if (!response.ok) {
      const err = new Error(data.error || ('The website answered with an error (' + response.status + ').'));
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async function refresh() {
    try {
      const env = await call('snapshot');
      const extra = await unsealJson(state.key, env.key, 'snapkey:' + env.id);
      const dk = await aesKey(b64d(extra.dk));
      const data = JSON.parse(dec.decode(await unseal(dk, b64d(env.data), 'snapshot:' + env.id)));
      delete extra.dk;
      state.data = data;
      state.extra = extra;
      state.snapshotAt = data.generated_at;
      state.online = true;
      state.message = '';
      await kvSet('snapshot', env);
      applyReceived();
      await sendWaiting();
      return true;
    } catch (e) {
      state.online = false;
      state.message = e.offline ? 'No connection. Showing the copy saved on this phone.' : e.message;
      await sendWaiting().catch(() => {});
      return false;
    }
  }

  async function loadCachedSnapshot() {
    const env = await kvGet('snapshot');
    if (!env) return;
    try {
      const extra = await unsealJson(state.key, env.key, 'snapkey:' + env.id);
      const dk = await aesKey(b64d(extra.dk));
      state.data = JSON.parse(dec.decode(await unseal(dk, b64d(env.data), 'snapshot:' + env.id)));
      delete extra.dk;
      state.extra = extra;
      state.snapshotAt = state.data.generated_at;
    } catch (e) { /* an old copy for another key */ }
  }

  function applyReceived() {
    const got = {};
    for (const r of (state.extra && state.extra.received) || []) got[r.id] = r;
    const cutoff = Date.now() - KEEP_DONE_DAYS * 86400000;
    let changed = false;
    for (const item of state.local.items) {
      const r = got[item.id];
      if (r && item.status !== r.status) {
        item.status = r.status;
        item.message = r.message;
        if (r.number) item.number = r.number;
        item.done_at = new Date().toISOString();
        item.sent = true;
        changed = true;
      }
    }
    const before = state.local.items.length;
    state.local.items = state.local.items.filter((i) => !(i.status === 'Imported' && i.done_at && Date.parse(i.done_at) < cutoff));
    if (changed || before !== state.local.items.length) saveLocal();
  }

  async function sendWaiting() {
    let sent = 0;
    for (const item of state.local.items) {
      if (item.sent) continue;
      const payload = { v: 1, id: item.id, kind: item.kind, made_at: item.made_at, client_ref: item.client_ref || null, data: item.data };
      const box = await sealJson(state.key, payload, 'item:' + item.id);
      await call('send', { method: 'POST', body: { id: item.id, box } });
      item.sent = true;
      sent++;
      await saveLocal();
    }
    return sent;
  }

  // ------------------------------------------------------------ building the page safely

  function el(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (k === 'value') node.value = v;
      else node.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return node;
  }
  function show(...nodes) {
    app.replaceChildren(...nodes.flat());
    window.scrollTo(0, 0);
  }
  function go(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }
  function money(value) {
    return (Number(value) || 0).toLocaleString('en-US', { style: 'currency', currency: 'USD' });
  }
  function nice(dateText) {
    if (!dateText) return '';
    const d = new Date(dateText.length === 10 ? dateText + 'T12:00:00' : dateText);
    return isNaN(d) ? dateText : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  }
  function ago(text) {
    if (!text) return 'never';
    const minutes = Math.round((Date.now() - Date.parse(text)) / 60000);
    if (isNaN(minutes)) return text;
    if (minutes < 1) return 'just now';
    if (minutes < 60) return minutes + ' min ago';
    if (minutes < 1440) return Math.round(minutes / 60) + ' h ago';
    return nice(text);
  }
  function today() {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function addDays(dateText, days) {
    const d = new Date(dateText + 'T12:00:00');
    d.setDate(d.getDate() + days);
    return d.toISOString().slice(0, 10);
  }
  function badge(text) {
    const kind = /overdue|failed/i.test(text) ? 'warn' : /paid|imported|in openbooks|accepted|done/i.test(text) ? 'ok' : '';
    return el('span', { class: 'badge ' + kind, text });
  }
  function field(label, input, hint) {
    return el('label', { class: 'field' }, el('span', { text: label }), input, hint ? el('small', { text: hint }) : null);
  }
  function bar(title, back) {
    return el('header', { class: 'bar' },
      back ? el('button', { class: 'icon-btn', 'aria-label': 'Back', onclick: () => history.length > 1 ? history.back() : go('#/home'), text: '‹' }) : null,
      el('h1', { text: title }),
      el('button', { class: 'icon-btn', 'aria-label': 'Lock', onclick: lock, text: '🔒' }));
  }
  function row(href, title, sub, right) {
    return el('a', { class: 'row', href }, el('div', {}, el('strong', { text: title }), sub ? el('small', { text: sub }) : null), right || null);
  }
  function section(title, rows, empty) {
    return el('section', { class: 'card' }, el('h2', { text: title }), rows.length ? el('div', { class: 'list' }, rows) : el('p', { class: 'muted', text: empty || 'Nothing here.' }));
  }

  // ------------------------------------------------------------ data helpers

  function customers() {
    const list = ((state.data && state.data.customers) || []).map((c) => Object.assign({ key: String(c.id) }, c));
    for (const item of state.local.items) {
      if (item.kind === 'customer' && item.status !== 'Imported' && item.status !== 'Failed') {
        list.push(Object.assign({ key: 'L:' + item.client_ref, local: true }, item.data));
      }
    }
    return list.sort((a, b) => a.name.localeCompare(b.name));
  }
  function customerByKey(key) { return customers().find((c) => c.key === String(key)); }
  function customerName(id) {
    const c = customerByKey(id);
    return c ? c.name : 'Customer';
  }
  function byId(list, id) { return ((state.data && state.data[list]) || []).find((x) => String(x.id) === String(id)); }
  function nextNumber(kind) {
    const free = (state.extra && state.extra.numbers && state.extra.numbers[kind]) || [];
    const used = new Set(state.local.items.filter((i) => i.status !== 'Failed' && i.data && i.data.number).map((i) => i.data.number));
    return free.find((n) => !used.has(n)) || null;
  }
  // Rounds half to even, like OpenBooks does (Python Decimal), so the phone shows the same cents.
  function halfEven(v) {
    const f = Math.floor(v);
    const d = v - f;
    if (Math.abs(d - 0.5) < 1e-7) return f % 2 === 0 ? f : f + 1;
    return Math.round(v);
  }
  function totals(lines, rate) {
    let hundredths = 0; // of a cent: qty (2 places) x price (2 places), summed exactly
    for (const l of lines) hundredths += halfEven((Number(l.quantity) || 0) * 100) * halfEven((Number(l.unit_price) || 0) * 100);
    const cents = halfEven(hundredths / 100);
    const tax = halfEven(cents * (Number(rate) || 0) / 100);
    return { subtotal: cents / 100, tax: tax / 100, total: (cents + tax) / 100 };
  }

  // ------------------------------------------------------------ screens: setup, lock

  function notPaired() {
    show(el('div', { class: 'center' },
      el('h1', { text: 'Not paired yet' }),
      el('p', { text: 'On the PC, open OpenBooks and go to Settings > Phone app > Add a phone. Then scan the code with this phone\'s camera.' })));
  }

  async function pairScreen(pairId, secret) {
    show(el('p', { class: 'loading', text: 'Checking the pairing code…' }));
    let offer;
    let pairKey;
    try {
      pairKey = await aesKey(await hkdfBits(secret, 'pair:' + pairId));
      const data = await call('pair_offer', { params: { pair: pairId }, auth: false });
      offer = await unsealJson(pairKey, data.offer, 'offer:' + pairId);
    } catch (e) {
      show(el('div', { class: 'center' }, el('h1', { text: 'Can\'t pair' }),
        el('p', { text: e.message && !/operation/i.test(e.message) ? e.message : 'This code didn\'t work. Make a new one in OpenBooks and scan it again.' })));
      return;
    }
    const already = await kvGet('vault');
    const name = el('input', { value: 'My phone', maxlength: 60, autocomplete: 'off' });
    const pin = el('input', { type: 'password', inputmode: 'numeric', autocomplete: 'new-password', minlength: 6, maxlength: 32 });
    const pin2 = el('input', { type: 'password', inputmode: 'numeric', autocomplete: 'new-password', minlength: 6, maxlength: 32 });
    const note = el('p', { class: 'error' });
    const pairButton = el('button', { class: 'primary', text: 'Pair this phone' });
    pairButton.addEventListener('click', async () => {
      note.textContent = '';
      if (pin.value.length < 6) { note.textContent = 'Use a PIN of at least 6 digits.'; return; }
      if (pin.value !== pin2.value) { note.textContent = 'The two PINs don\'t match.'; return; }
      pairButton.disabled = true;
      pairButton.textContent = 'Pairing…';
      try {
        const keys = await crypto.subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveBits']);
        const mine = new Uint8Array(await crypto.subtle.exportKey('raw', keys.publicKey));
        const pc = await crypto.subtle.importKey('raw', b64d(offer.pc_key), { name: 'ECDH', namedCurve: 'P-256' }, false, []);
        const shared = new Uint8Array(await crypto.subtle.deriveBits({ name: 'ECDH', public: pc }, keys.privateKey, 256));
        const kdev = await hkdfBits(shared, 'device:' + offer.device_id);
        const answer = await sealJson(pairKey, { public_key: b64e(mine), name: name.value.trim() || 'Phone' }, 'answer:' + pairId);
        await call('pair_answer', { method: 'POST', params: { pair: pairId }, body: { answer }, auth: false });
        await kvClear();
        const vault = { device_id: offer.device_id, token: offer.token, kdev: b64e(kdev), company: offer.company };
        const salt = crypto.getRandomValues(new Uint8Array(16));
        const locked = await seal(await pinKey(pin.value, salt), enc.encode(JSON.stringify(vault)), 'vault');
        await kvSet('vault', { v: 1, salt: b64e(salt), data: b64e(locked) });
        await kvSet('tries', 0);
        state.vault = vault;
        state.key = await aesKey(kdev);
        state.local = { items: [] };
        await saveLocal();
        waitForPc(pairId);
      } catch (e) {
        pairButton.disabled = false;
        pairButton.textContent = 'Pair this phone';
        note.textContent = e.message || 'Pairing failed. Make a new code in OpenBooks and try again.';
      }
    });
    show(el('div', { class: 'center' },
      el('h1', { text: 'Pair with ' + offer.company }),
      already ? el('p', { class: 'callout', text: 'This phone is already paired. Pairing again replaces it, and anything not yet sent from it is lost.' }) : null,
      field('Name for this phone', name, 'Shown in OpenBooks, so you can tell phones apart.'),
      field('Choose a PIN', pin, 'At least 6 digits. You type it each time you open the app.'),
      field('Type the PIN again', pin2),
      note, pairButton,
      el('p', { class: 'muted small', text: 'Your data is encrypted on the website and only opened on this phone. Don\'t forget the PIN: if you do, pair the phone again.' })));
  }

  async function waitForPc(pairId) {
    show(el('div', { class: 'center' }, el('h1', { text: 'Almost there' }),
      el('p', { text: 'Waiting for OpenBooks on the PC to confirm. Keep the Add a phone page open there.' }),
      el('div', { class: 'spinner' })));
    for (let i = 0; i < 100; i++) {
      await new Promise((r) => setTimeout(r, 3000));
      let ready = false;
      try {
        ready = (await call('pair_status', { params: { device: state.vault.device_id }, auth: false })).ready;
      } catch (e) { /* keep waiting */ }
      if (ready && await refresh()) {
        location.replace('#/home');
        route();
        return;
      }
    }
    show(el('div', { class: 'center' }, el('h1', { text: 'Not confirmed' }),
      el('p', { text: 'OpenBooks didn\'t confirm in time. Open the app again later; if it still says this, make a new code in OpenBooks.' }),
      el('button', { class: 'primary', text: 'Try again', onclick: () => go('#/home') })));
  }

  async function lockScreen() {
    const vault = await kvGet('vault');
    if (!vault) return notPaired();
    const pin = el('input', { type: 'password', inputmode: 'numeric', autocomplete: 'current-password', 'aria-label': 'PIN', maxlength: 32 });
    const note = el('p', { class: 'error' });
    const button = el('button', { class: 'primary', text: 'Unlock' });
    const unlock = async () => {
      note.textContent = '';
      button.disabled = true;
      button.textContent = 'Unlocking…';
      try {
        const key = await pinKey(pin.value, b64d(vault.salt));
        const opened = JSON.parse(dec.decode(await unseal(key, b64d(vault.data), 'vault')));
        await kvSet('tries', 0);
        state.vault = opened;
        state.key = await aesKey(b64d(opened.kdev));
        const local = await kvGet('local');
        state.local = local ? await unsealJson(state.key, local, 'local') : { items: [] };
        await loadCachedSnapshot();
        state.lastActive = Date.now();
        route();
        refresh().then(redraw);
      } catch (e) {
        const tries = ((await kvGet('tries')) || 0) + 1;
        if (tries >= MAX_TRIES) {
          await kvClear();
          show(el('div', { class: 'center' }, el('h1', { text: 'Phone forgotten' }),
            el('p', { text: 'Too many wrong PINs, so this phone forgot its key and data. Pair it again from OpenBooks.' })));
          return;
        }
        await kvSet('tries', tries);
        note.textContent = 'Wrong PIN. ' + (MAX_TRIES - tries) + ' tries left before this phone forgets everything.';
        button.disabled = false;
        button.textContent = 'Unlock';
        pin.value = '';
        pin.focus();
      }
    };
    button.addEventListener('click', unlock);
    pin.addEventListener('keydown', (e) => { if (e.key === 'Enter') unlock(); });
    show(el('div', { class: 'center' }, el('h1', { text: 'OpenBooks' }), el('p', { class: 'muted', text: 'Type your PIN to open.' }), pin, note, button));
    pin.focus();
  }

  function lock() {
    state.vault = state.key = state.data = state.extra = state.draft = null;
    state.local = { items: [] };
    lockScreen();
  }

  // ------------------------------------------------------------ screens: looking things up

  function home() {
    const waiting = state.local.items.filter((i) => i.status !== 'Imported' && i.status !== 'Failed').length;
    const failed = state.local.items.filter((i) => i.status === 'Failed').length;
    const search = el('input', { type: 'search', placeholder: 'Search customers, invoices, tickets…', 'aria-label': 'Search' });
    const results = el('div', { class: 'list' });
    const body = el('div', {});
    const data = state.data || { tickets: [], invoices: [], quotes: [], jobs: [] };

    const render = () => {
      const q = search.value.trim().toLowerCase();
      results.replaceChildren();
      if (!q) { body.hidden = false; return; }
      body.hidden = true;
      const hits = [];
      for (const c of customers()) {
        if ([c.name, c.phone, c.email].join(' ').toLowerCase().includes(q)) hits.push(row('#/customer/' + encodeURIComponent(c.key), c.name, [c.phone, c.email].filter(Boolean).join(' · ') || (c.local ? 'New, not in OpenBooks yet' : '')));
      }
      for (const t of data.tickets) {
        if ([t.number, t.subject, t.vehicle, t.vin, t.device].join(' ').toLowerCase().includes(q)) hits.push(row('#/ticket/' + t.id, t.number + ' · ' + t.subject, customerName(t.customer_id), badge(t.status)));
      }
      for (const i of data.invoices) {
        if (i.number.toLowerCase().includes(q)) hits.push(row('#/invoice/' + i.id, i.number, customerName(i.customer_id) + ' · ' + money(i.total), badge(i.status)));
      }
      for (const x of data.quotes) {
        if (x.number.toLowerCase().includes(q)) hits.push(row('#/quote/' + x.id, x.number, customerName(x.customer_id) + ' · ' + money(x.total), badge(x.status)));
      }
      results.replaceChildren(...(hits.length ? hits.slice(0, 60) : [el('p', { class: 'muted', text: 'Nothing matches.' })]));
    };
    search.addEventListener('input', render);

    const owed = data.invoices.filter((i) => Number(i.balance) > 0).slice(0, 8);
    body.append(...[
      el('div', { class: 'actions' },
        el('a', { class: 'action', href: '#/new/customer' }, el('b', { text: '+' }), 'Customer'),
        el('a', { class: 'action', href: '#/new/quote' }, el('b', { text: '+' }), 'Quote'),
        el('a', { class: 'action', href: '#/new/invoice' }, el('b', { text: '+' }), 'Invoice')),
      (waiting || failed) ? el('a', { class: 'notice' + (failed ? ' warn' : ''), href: '#/sent' },
        failed ? failed + ' couldn\'t be added to OpenBooks. Tap to see why.' : waiting + ' waiting to reach OpenBooks') : null,
      section('Open tickets', data.tickets.slice(0, 12).map((t) => row('#/ticket/' + t.id, t.number + ' · ' + t.subject, [customerName(t.customer_id), t.vehicle || t.device].filter(Boolean).join(' · '), badge(t.status))), 'No open tickets.'),
      section('Open jobs', data.jobs.slice(0, 10).map((j) => row('#/job/' + j.id, j.name, customerName(j.customer_id), badge(j.status))), 'No open jobs.'),
      section('Owed to you', owed.map((i) => row('#/invoice/' + i.id, i.number + ' · ' + customerName(i.customer_id), 'Due ' + nice(i.due), el('span', { class: 'amount', text: money(i.balance) }))), 'Nothing owed.'),
      el('p', { class: 'foot' },
        el('a', { href: '#/sent', text: 'Sent from this phone' }), ' · ',
        el('a', { href: '#/customers', text: 'All customers' }), ' · ',
        el('a', { href: '#/phone', text: 'This phone' }))].filter(Boolean));

    const status = el('p', { class: 'status' + (state.online === false ? ' warn' : '') },
      state.data ? 'Updated ' + ago(state.snapshotAt) : 'No copy from OpenBooks yet.',
      state.message ? el('span', { text: ' · ' + state.message }) : null,
      ' ', el('button', { class: 'link', text: 'Refresh', onclick: async (e) => { e.target.textContent = 'Refreshing…'; await refresh(); route(); } }));
    show(bar((state.data && state.data.company.name) || (state.vault && state.vault.company) || 'OpenBooks'), el('div', { class: 'page' }, status, search, results, body));
  }

  function allCustomers() {
    show(bar('Customers', true), el('div', { class: 'page' },
      section(customers().length + ' customers', customers().map((c) => row('#/customer/' + encodeURIComponent(c.key), c.name, [c.phone, c.email].filter(Boolean).join(' · ') || (c.local ? 'New, not in OpenBooks yet' : ''))))));
  }

  function customerScreen(key) {
    const c = customerByKey(key);
    if (!c) return missing();
    const data = state.data || { tickets: [], invoices: [], quotes: [], jobs: [] };
    const mine = (list) => c.local ? [] : data[list].filter((x) => String(x.customer_id) === String(c.id));
    const address = [c.address_line_1, c.address_line_2, [c.city, c.state, c.postal_code].filter(Boolean).join(' ')].filter(Boolean);
    show(bar(c.name, true), el('div', { class: 'page' },
      el('section', { class: 'card' },
        c.local ? el('p', { class: 'callout', text: 'New on this phone. It will be added to OpenBooks with the next sync.' }) : null,
        c.phone ? el('p', {}, el('a', { class: 'big-link', href: 'tel:' + c.phone.replace(/[^0-9+]/g, ''), text: '📞 ' + c.phone })) : null,
        c.email ? el('p', {}, el('a', { class: 'big-link', href: 'mailto:' + c.email, text: '✉ ' + c.email })) : null,
        address.length ? el('p', {}, address.map((l, i) => [i ? el('br') : null, l])) : null,
        c.notes ? el('p', { class: 'muted pre', text: c.notes }) : null,
        el('div', { class: 'actions two' },
          el('a', { class: 'action', href: '#/new/quote?customer=' + encodeURIComponent(c.key) }, el('b', { text: '+' }), 'Quote'),
          el('a', { class: 'action', href: '#/new/invoice?customer=' + encodeURIComponent(c.key) }, el('b', { text: '+' }), 'Invoice'))),
      section('Open tickets', mine('tickets').map((t) => row('#/ticket/' + t.id, t.number + ' · ' + t.subject, t.vehicle || t.device, badge(t.status))), 'None open.'),
      section('Open jobs', mine('jobs').map((j) => row('#/job/' + j.id, j.name, j.due ? 'Due ' + nice(j.due) : '', badge(j.status))), 'None open.'),
      section('Invoices', mine('invoices').map((i) => row('#/invoice/' + i.id, i.number, nice(i.date) + ' · ' + money(i.total) + (Number(i.balance) > 0 ? ' · owes ' + money(i.balance) : ''), badge(i.status))), 'None in the last year.'),
      section('Quotes', mine('quotes').map((q) => row('#/quote/' + q.id, q.number, nice(q.date) + ' · ' + money(q.total), badge(q.status))), 'None in the last year.')));
  }

  function ticketScreen(id) {
    const t = byId('tickets', id);
    if (!t) return missing();
    const job = t.job_id ? byId('jobs', t.job_id) : null;
    const params = 'customer=' + encodeURIComponent(t.customer_id || '') + '&ticket=' + t.id + (t.job_id ? '&job=' + t.job_id : '');
    show(bar(t.number, true), el('div', { class: 'page' },
      el('section', { class: 'card' },
        el('h2', { text: t.subject }),
        el('p', {}, badge(t.status), ' ', el('span', { class: 'muted', text: t.priority + ' priority · ' + t.type })),
        t.customer_id ? el('p', {}, el('a', { href: '#/customer/' + t.customer_id, text: customerName(t.customer_id) })) : null,
        job ? el('p', { class: 'muted' }, 'Job: ', el('a', { href: '#/job/' + job.id, text: job.name })) : null,
        t.vehicle ? el('p', { text: '🚗 ' + t.vehicle + (t.vin ? ' · VIN ' + t.vin : '') }) : null,
        t.device ? el('p', { text: '💻 ' + t.device }) : null,
        t.assigned_to ? el('p', { class: 'muted', text: 'Assigned to ' + t.assigned_to }) : null,
        el('p', { class: 'muted', text: 'Opened ' + nice(t.opened) + (t.due ? ' · due ' + nice(t.due) : '') }),
        t.description ? el('p', { class: 'pre', text: t.description }) : null,
        t.customer_id ? el('a', { class: 'primary button', href: '#/new/invoice?' + params, text: 'Invoice this ticket' }) : null)));
  }

  function jobScreen(id) {
    const j = byId('jobs', id);
    if (!j) return missing();
    const data = state.data;
    const tickets = data.tickets.filter((t) => t.job_id === j.id);
    const quotes = data.quotes.filter((q) => q.job_id === j.id);
    const invoices = data.invoices.filter((i) => i.job_id === j.id);
    const params = 'customer=' + j.customer_id + '&job=' + j.id;
    show(bar(j.name, true), el('div', { class: 'page' },
      el('section', { class: 'card' },
        el('p', {}, badge(j.status), j.due ? el('span', { class: 'muted', text: ' Due ' + nice(j.due) }) : null),
        el('p', {}, el('a', { href: '#/customer/' + j.customer_id, text: customerName(j.customer_id) })),
        el('div', { class: 'actions two' },
          el('a', { class: 'action', href: '#/new/quote?' + params }, el('b', { text: '+' }), 'Quote'),
          el('a', { class: 'action', href: '#/new/invoice?' + params }, el('b', { text: '+' }), 'Invoice'))),
      section('Tickets', tickets.map((t) => row('#/ticket/' + t.id, t.number + ' · ' + t.subject, '', badge(t.status))), 'None open.'),
      section('Quotes', quotes.map((q) => row('#/quote/' + q.id, q.number, money(q.total), badge(q.status))), 'None.'),
      section('Invoices', invoices.map((i) => row('#/invoice/' + i.id, i.number, money(i.total), badge(i.status))), 'None.')));
  }

  function linesTable(lines, doc) {
    return el('section', { class: 'card' },
      el('table', { class: 'lines' },
        el('thead', {}, el('tr', {}, el('th', { text: 'Item' }), el('th', { text: 'Qty' }), el('th', { text: 'Amount' }))),
        el('tbody', {}, lines.map(([d, q, p]) => el('tr', {}, el('td', { text: d }), el('td', { text: String(Number(q)) }), el('td', { text: money(Number(q) * Number(p)) }))))),
      el('dl', { class: 'sums' },
        el('dt', { text: 'Subtotal' }), el('dd', { text: money(doc.subtotal) }),
        el('dt', { text: 'Tax (' + Number(doc.tax_rate) + '%)' }), el('dd', { text: money(doc.tax) }),
        el('dt', { class: 'total', text: 'Total' }), el('dd', { class: 'total', text: money(doc.total) }),
        doc.balance !== undefined ? [el('dt', { text: 'Owed' }), el('dd', { text: money(doc.balance) })] : null));
  }

  function documentScreen(kind, id) {
    const doc = byId(kind === 'quote' ? 'quotes' : 'invoices', id);
    if (!doc) return missing();
    show(bar(doc.number, true), el('div', { class: 'page' },
      el('section', { class: 'card' },
        el('p', {}, badge(doc.status), ' ', el('a', { href: '#/customer/' + doc.customer_id, text: customerName(doc.customer_id) })),
        el('p', { class: 'muted', text: nice(doc.date) + (kind === 'quote' ? (doc.valid_until ? ' · valid until ' + nice(doc.valid_until) : '') : ' · due ' + nice(doc.due)) })),
      linesTable(doc.lines, doc),
      doc.notes ? el('section', { class: 'card' }, el('p', { class: 'pre', text: doc.notes })) : null,
      kind === 'quote' ? el('a', { class: 'primary button', href: '#/new/invoice?from_quote=' + doc.id, text: 'Make an invoice from this quote' }) : null));
  }

  function missing() {
    show(bar('Not found', true), el('div', { class: 'page' }, el('p', { class: 'muted', text: 'This isn\'t in the copy on this phone. It may be closed, or older than a year.' })));
  }

  // ------------------------------------------------------------ screens: making things

  function newCustomer(params) {
    const inputs = {};
    const make = (key, label, attrs) => { inputs[key] = el(key === 'notes' ? 'textarea' : 'input', Object.assign({ maxlength: 160 }, attrs || {})); return field(label, inputs[key]); };
    const note = el('p', { class: 'error' });
    const save = el('button', { class: 'primary', text: 'Save customer' });
    save.addEventListener('click', async () => {
      const data = {};
      for (const [k, input] of Object.entries(inputs)) data[k] = input.value.trim();
      if (!data.name) { note.textContent = 'Enter the customer\'s name.'; return; }
      const taken = customers().find((c) => c.name.toLowerCase() === data.name.toLowerCase());
      if (taken && !confirm(taken.name + ' is already a customer. Add the details to them instead?')) return;
      save.disabled = true;
      const ref = randomHex(8);
      state.local.items.push({ id: randomHex(16), kind: 'customer', client_ref: ref, made_at: new Date().toISOString(), data, sent: false, status: 'Waiting' });
      await saveLocal();
      sendWaiting().catch(() => {});
      const key = taken && !taken.local ? taken.key : 'L:' + ref;
      if (params.get('then') && state.draft) {
        state.draft.customer = key;
        location.replace('#/edit/' + params.get('then'));
      } else {
        go('#/customer/' + encodeURIComponent(key));
      }
    });
    show(bar('New customer', true), el('div', { class: 'page' }, el('section', { class: 'card form' },
      make('name', 'Name *', { autocomplete: 'off' }),
      make('phone', 'Phone', { type: 'tel', inputmode: 'tel' }),
      make('email', 'Email', { type: 'email', inputmode: 'email' }),
      make('address_line_1', 'Address'),
      make('city', 'City'),
      el('div', { class: 'two-col' }, make('state', 'State', { maxlength: 40 }), make('postal_code', 'ZIP', { maxlength: 20, inputmode: 'numeric' })),
      make('notes', 'Notes', { rows: 3, maxlength: 2000 }),
      note, save)));
    inputs.name.focus();
  }

  function startDraft(kind, params) {
    const company = (state.data && state.data.company) || { tax_rate: '0', payment_days: 30 };
    const draft = { kind, customer: params.get('customer') || '', job_id: params.get('job') || '', ticket_id: params.get('ticket') || '',
      issue_date: today(), tax_rate: String(Number(company.tax_rate) || 0), notes: '', sent: false, quote_id: '',
      lines: [{ description: '', quantity: '1', unit_price: '' }] };
    draft.second_date = kind === 'quote' ? addDays(draft.issue_date, 30) : addDays(draft.issue_date, Number(company.payment_days) || 30);
    const from = params.get('from_quote') ? byId('quotes', params.get('from_quote')) : null;
    if (from) {
      draft.customer = String(from.customer_id);
      draft.job_id = from.job_id ? String(from.job_id) : '';
      draft.quote_id = String(from.id);
      draft.tax_rate = String(Number(from.tax_rate));
      draft.lines = from.lines.map(([d, q, p]) => ({ description: d, quantity: String(Number(q)), unit_price: String(Number(p)) }));
      draft.notes = 'From quote ' + from.number + '.';
    }
    state.draft = draft;
    location.replace('#/edit/' + kind); // so Back skips this step
  }

  function editor(kind) {
    const draft = state.draft;
    if (!draft || draft.kind !== kind) return go('#/new/' + kind);
    const data = state.data || { jobs: [], tickets: [] };
    const number = nextNumber(kind);
    const label = kind === 'quote' ? 'quote' : 'invoice';

    const customerSelect = el('select', {},
      el('option', { value: '', text: 'Choose a customer…' }),
      customers().map((c) => el('option', { value: c.key, text: c.name + (c.local ? ' (new)' : ''), selected: c.key === draft.customer })),
      el('option', { value: '__new', text: '+ New customer…' }));
    const jobSelect = el('select', {});
    const ticketSelect = el('select', {});
    const fillLinks = () => {
      const cid = draft.customer;
      jobSelect.replaceChildren(el('option', { value: '', text: 'No job' }),
        data.jobs.filter((j) => String(j.customer_id) === cid).map((j) => el('option', { value: String(j.id), text: j.name, selected: String(j.id) === draft.job_id })));
      ticketSelect.replaceChildren(el('option', { value: '', text: 'No ticket' }),
        data.tickets.filter((t) => String(t.customer_id) === cid).map((t) => el('option', { value: String(t.id), text: t.number + ' · ' + t.subject, selected: String(t.id) === draft.ticket_id })));
    };
    customerSelect.addEventListener('change', () => {
      if (customerSelect.value === '__new') { go('#/new/customer?then=' + kind); return; }
      draft.customer = customerSelect.value;
      draft.job_id = draft.ticket_id = '';
      fillLinks();
    });
    jobSelect.addEventListener('change', () => { draft.job_id = jobSelect.value; });
    ticketSelect.addEventListener('change', () => {
      draft.ticket_id = ticketSelect.value;
      const t = byId('tickets', draft.ticket_id);
      if (t && t.job_id && !draft.job_id) { draft.job_id = String(t.job_id); fillLinks(); }
    });
    fillLinks();

    const sums = el('dl', { class: 'sums' });
    const updateSums = () => {
      const t = totals(draft.lines, draft.tax_rate);
      sums.replaceChildren(el('dt', { text: 'Subtotal' }), el('dd', { text: money(t.subtotal) }),
        el('dt', { text: 'Tax' }), el('dd', { text: money(t.tax) }),
        el('dt', { class: 'total', text: 'Total' }), el('dd', { class: 'total', text: money(t.total) }));
    };
    const linesBox = el('div', { class: 'line-edit' });
    const drawLines = () => {
      linesBox.replaceChildren(...draft.lines.map((line, index) => {
        const d = el('textarea', { rows: 2, maxlength: 200, placeholder: 'What was done or supplied', value: line.description });
        const q = el('input', { type: 'number', inputmode: 'decimal', step: '0.01', min: '0', value: line.quantity });
        const p = el('input', { type: 'number', inputmode: 'decimal', step: '0.01', min: '0', placeholder: '0.00', value: line.unit_price });
        d.addEventListener('input', () => { line.description = d.value; });
        q.addEventListener('input', () => { line.quantity = q.value; updateSums(); });
        p.addEventListener('input', () => { line.unit_price = p.value; updateSums(); });
        return el('div', { class: 'line' }, d,
          el('div', { class: 'two-col' }, field('Qty', q), field('Price', p)),
          draft.lines.length > 1 ? el('button', { class: 'link danger', text: 'Remove line', onclick: () => { draft.lines.splice(index, 1); drawLines(); updateSums(); } }) : null);
      }));
    };
    drawLines();
    updateSums();

    const issue = el('input', { type: 'date', value: draft.issue_date });
    const second = el('input', { type: 'date', value: draft.second_date });
    const rate = el('input', { type: 'number', inputmode: 'decimal', step: '0.001', min: '0', max: '100', value: draft.tax_rate });
    const notes = el('textarea', { rows: 3, maxlength: 2000, value: draft.notes });
    const sent = el('input', { type: 'checkbox', checked: draft.sent });
    issue.addEventListener('change', () => { draft.issue_date = issue.value; });
    second.addEventListener('change', () => { draft.second_date = second.value; });
    rate.addEventListener('input', () => { draft.tax_rate = rate.value; updateSums(); });
    notes.addEventListener('input', () => { draft.notes = notes.value; });
    sent.addEventListener('change', () => { draft.sent = sent.checked; });

    const note = el('p', { class: 'error' });
    const save = el('button', { class: 'primary', text: 'Save ' + label });
    save.addEventListener('click', async () => {
      note.textContent = '';
      if (!draft.customer) { note.textContent = 'Choose a customer.'; return; }
      const lines = draft.lines.filter((l) => l.description.trim()).map((l) => ({ description: l.description.trim(), quantity: l.quantity || '1', unit_price: l.unit_price || '0' }));
      if (!lines.length) { note.textContent = 'Add at least one line.'; return; }
      save.disabled = true;
      const customer = draft.customer.startsWith('L:') ? { ref: draft.customer.slice(2) } : { id: Number(draft.customer) };
      const payload = { customer, number: nextNumber(kind), issue_date: draft.issue_date, tax_rate: draft.tax_rate, notes: draft.notes.trim(), sent: draft.sent, lines,
        job_id: draft.job_id ? Number(draft.job_id) : null };
      if (kind === 'quote') payload.valid_until = draft.second_date;
      else { payload.due_date = draft.second_date; payload.ticket_id = draft.ticket_id ? Number(draft.ticket_id) : null; payload.quote_id = draft.quote_id ? Number(draft.quote_id) : null; }
      const item = { id: randomHex(16), kind, made_at: new Date().toISOString(), data: payload, sent: false, status: 'Waiting',
        label: customerName(draft.customer), total: totals(lines, draft.tax_rate).total };
      state.local.items.push(item);
      await saveLocal();
      state.draft = null;
      try { await sendWaiting(); } catch (e) { /* stays on the phone; sent later */ }
      location.replace('#/sent/' + item.id);
    });

    show(bar('New ' + label, true), el('div', { class: 'page' }, el('section', { class: 'card form' },
      el('p', { class: 'number' }, number ? [label[0].toUpperCase() + label.slice(1) + ' number ', el('strong', { text: number })]
        : 'Gets its number when it reaches OpenBooks (this phone has none set aside right now).'),
      field('Customer', customerSelect),
      field('Job', jobSelect),
      kind === 'invoice' ? field('Ticket', ticketSelect) : null,
      el('div', { class: 'two-col' }, field('Date', issue), field(kind === 'quote' ? 'Valid until' : 'Due', second))),
    el('section', { class: 'card form' }, el('h2', { text: 'Lines' }), linesBox,
      el('button', { class: 'secondary', text: '+ Add a line', onclick: () => { draft.lines.push({ description: '', quantity: '1', unit_price: '' }); drawLines(); } }),
      field('Sales tax %', rate), sums),
    el('section', { class: 'card form' }, field('Notes for the customer', notes),
      el('label', { class: 'check' }, sent, kind === 'quote' ? ' Already given to the customer' : ' Already given to the customer (marked Sent)')),
    note, save,
    el('p', { class: 'muted small', text: 'Saved on this phone, encrypted, then sent to OpenBooks. Check and email it from OpenBooks on the PC.' })));
  }

  function sentList() {
    const items = state.local.items.slice().reverse();
    show(bar('Sent from this phone', true), el('div', { class: 'page' },
      section('Last ' + KEEP_DONE_DAYS + ' days', items.map((i) => row('#/sent/' + i.id,
        (i.kind === 'customer' ? 'Customer ' + i.data.name : (i.number || i.data.number || 'New ' + i.kind) + ' · ' + (i.label || '')),
        nice(i.made_at) + (i.total !== undefined ? ' · ' + money(i.total) : ''), badge(statusText(i)))), 'Nothing sent from this phone yet.')));
  }

  function statusText(item) {
    if (item.status === 'Imported') return 'In OpenBooks';
    if (item.status === 'Failed') return 'Failed';
    return item.sent ? 'Waiting for PC' : 'On this phone';
  }

  function sentItem(id) {
    const item = state.local.items.find((i) => i.id === id);
    if (!item) return missing();
    const explain = {
      'In OpenBooks': 'Added to OpenBooks' + (item.number ? ' as ' + item.number : '') + '.',
      'Failed': 'OpenBooks couldn\'t add this.',
      'Waiting for PC': 'Safely on your website, encrypted. OpenBooks adds it next time it syncs (every few minutes while it is open on the PC).',
      'On this phone': 'Saved on this phone. It will be sent when there is a connection.',
    }[statusText(item)];
    const d = item.data;
    const parts = [el('section', { class: 'card' }, el('p', {}, badge(statusText(item))), el('p', { text: explain }), item.message ? el('p', { class: 'callout', text: item.message }) : null)];
    if (item.kind === 'customer') {
      parts.push(el('section', { class: 'card' }, el('h2', { text: d.name }), [d.phone, d.email, d.address_line_1, [d.city, d.state, d.postal_code].filter(Boolean).join(' ')].filter(Boolean).map((t) => el('p', { text: t }))));
    } else {
      const t = totals(d.lines, d.tax_rate);
      parts.push(el('section', { class: 'card' }, el('p', { text: item.label || '' }), el('p', { class: 'muted', text: nice(d.issue_date) + ' · ' + (item.kind === 'quote' ? 'valid until ' + nice(d.valid_until) : 'due ' + nice(d.due_date)) })),
        linesTable(d.lines.map((l) => [l.description, l.quantity, l.unit_price]), { subtotal: t.subtotal, tax: t.tax, total: t.total, tax_rate: d.tax_rate }));
    }
    if (item.status === 'Failed') {
      parts.push(el('button', { class: 'secondary', text: 'Remove from this list', onclick: async () => { state.local.items = state.local.items.filter((i) => i.id !== id); await saveLocal(); go('#/sent'); } }));
    }
    const title = item.kind === 'customer' ? 'Customer' : (item.number || d.number || 'New ' + item.kind);
    show(bar(title, true), el('div', { class: 'page' }, parts));
  }

  function phoneScreen() {
    show(bar('This phone', true), el('div', { class: 'page' },
      el('section', { class: 'card' },
        el('p', {}, 'Paired as ', el('strong', { text: (state.extra && state.extra.name) || 'this phone' }), ' with ', el('strong', { text: state.vault.company })),
        el('p', { class: 'muted', text: 'Locks by itself after 5 minutes away. Your data is kept on this phone only in encrypted form.' }),
        el('button', { class: 'secondary', text: 'Lock now', onclick: lock })),
      el('section', { class: 'card' },
        el('h2', { text: 'Forget this phone' }),
        el('p', { class: 'muted', text: 'Removes the key and all data from this phone. Anything not yet sent is lost. Also remove the phone in OpenBooks (Settings > Phone app).' }),
        el('button', { class: 'danger', text: 'Forget this phone', onclick: async () => {
          if (!confirm('Forget this phone? Anything not yet sent is lost.')) return;
          await kvClear();
          state.vault = state.key = state.data = null;
          notPaired();
        } }))));
  }

  // ------------------------------------------------------------ routing and auto-lock

  function route() {
    if (!state.key) return lockScreen();
    const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
    const params = new URLSearchParams(query || '');
    const [a, b] = path.split('/').map(decodeURIComponent);
    if (a === 'customer' && b) return customerScreen(b);
    if (a === 'customers') return allCustomers();
    if (a === 'ticket' && b) return ticketScreen(b);
    if (a === 'job' && b) return jobScreen(b);
    if ((a === 'quote' || a === 'invoice') && b) return documentScreen(a, b);
    if (a === 'new' && b === 'customer') return newCustomer(params);
    if (a === 'new' && (b === 'quote' || b === 'invoice')) return startDraft(b, params);
    if (a === 'edit' && (b === 'quote' || b === 'invoice')) return editor(b);
    if (a === 'sent' && b) return sentItem(b);
    if (a === 'sent') return sentList();
    if (a === 'phone') return phoneScreen();
    return home();
  }

  function redraw() {
    // After fresh data arrives, redraw only pages with nothing typed into them.
    if (state.key && !/^#\/?(new|edit)\//.test(location.hash)) route();
  }

  function touch() { state.lastActive = Date.now(); }
  ['click', 'keydown', 'touchstart', 'input'].forEach((e) => document.addEventListener(e, touch, { passive: true }));
  setInterval(() => { if (state.key && Date.now() - state.lastActive > LOCK_AFTER) lock(); }, 15000);
  setInterval(() => { if (state.key && document.visibilityState === 'visible') refresh().then(redraw); }, 120000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.key) {
      if (Date.now() - state.lastActive > LOCK_AFTER) lock();
      else refresh().then(redraw);
    }
  });
  window.addEventListener('online', () => { if (state.key) sendWaiting().catch(() => {}); });
  window.addEventListener('hashchange', () => {
    if (/^#pair=/.test(location.hash)) start(); // a pairing link opened in a tab that was already open
    else if (state.key) route();
  });

  async function start() {
    if (!window.crypto || !crypto.subtle || !window.indexedDB) {
      show(el('div', { class: 'center' }, el('h1', { text: 'Browser not supported' }), el('p', { text: 'Open this page in Safari or Chrome over https.' })));
      return;
    }
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
    const match = location.hash.match(/^#pair=([0-9a-f]{16})\.([A-Za-z0-9_-]{43})$/);
    if (match) {
      history.replaceState(null, '', location.pathname); // the one-time secret leaves the address bar
      return pairScreen(match[1], b64url(match[2]));
    }
    lockScreen();
  }
  start();
})();
