/* Xenia notifications on the share page: "Notify me" and "Stop notifications".
 * Plain ES2020, no build step. Loaded before share.js; share.js calls in through
 * one hook (marked push-seam there):
 *   XeniaPush.page(app, info, helpers)   after it draws the page
 * The browser makes the push subscription; the home keeps it under this share
 * (and the signed-in person) and sends only what this share allows. A tapped
 * doorbell notification opens this page and starts live view of that door.
 * Server text reaches the screen through textContent only. */
'use strict';

(() => {
  const tr = window.XeniaI18n.t;   // the words, in the reader's language (i18n.js)
  // Read now: share.js may rewrite the address (it puts the #k= secret back).
  const START = new URLSearchParams(location.search);
  let pendingRing = START.get('xn') === 'ring' ? (START.get('c') || '') : null;
  // Opened from a tapped notification (sw.js adds ?xn=): `resume` below, once.
  let fromPush = /^(ring|alert|ends|test)$/.test(START.get('xn') || '');

  const CSS = `
.push-box { padding: 16px; }
.push-box h3 { font-size: 16px; font-weight: 650; margin: 0 0 6px; }
.push-say { color: var(--muted, #6b665d); font-size: 14px; margin: 0 0 10px; line-height: 1.4; }
.push-list { margin: 0 0 12px; padding-left: 18px; color: var(--muted, #6b665d); font-size: 14px; }
.push-steps { margin: 0 0 4px; padding-left: 20px; font-size: 15px; line-height: 1.5; }
.push-err { color: var(--alert, #c2443a); font-size: 14px; margin: 8px 0 0; }
.push-box .btn { width: 100%; }
.push-box [hidden] { display: none !important; }
`;

  const S = { helpers: null, info: null, box: null, busy: false, state: '', err: '', label: '', loading: null };

  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'text') n.textContent = v;
      else if (k === 'class') n.className = v;
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of kids.flat()) if (c) n.append(c);
    return n;
  }

  function addStyle() {
    if (document.getElementById('push-style')) return;
    const s = document.createElement('style');
    s.id = 'push-style';
    s.textContent = CSS;
    document.head.append(s);
  }

  // ------------------------------------------------------------ what this browser can do
  const isIOS = () => /iP(hone|od|ad)/.test(navigator.userAgent || '') ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const installed = () => navigator.standalone === true ||
    (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
  const canPush = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

  function b64u(s) {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  function sameKey(a, b) {
    if (!a) return false;
    const x = new Uint8Array(a);
    return x.length === b.length && x.every((v, i) => v === b[i]);
  }

  async function post(body) {
    const hp = S.helpers;
    let res;
    try { res = await fetch(hp.url('/push'), hp.init('POST', body)); } catch { return { net: true, status: 0, body: {} }; }
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    return { net: false, status: res.status, body: data && typeof data === 'object' ? data : {} };
  }

  async function registration() {
    try { return await navigator.serviceWorker.getRegistration(location.href); } catch { return null; }
  }

  async function currentSub() {
    const reg = await registration();
    if (!reg || !reg.pushManager) return null;
    try { return await reg.pushManager.getSubscription(); } catch { return null; }
  }

  function activeOf(reg) {
    if (reg.active) return Promise.resolve(reg);
    const w = reg.installing || reg.waiting;
    return new Promise((resolve, reject) => {
      if (!w) { reject(new Error('no worker')); return; }
      const t = setTimeout(() => reject(new Error('worker timeout')), 15000);
      w.addEventListener('statechange', () => {
        if (w.state === 'activated') { clearTimeout(t); resolve(reg); }
        if (w.state === 'redundant') { clearTimeout(t); reject(new Error('worker failed')); }
      });
    });
  }

  // ------------------------------------------------------------ the home-screen app
  function addAppLinks(info) {
    if (info.manifest && !document.querySelector('link[rel="manifest"]')) {
      document.head.append(h('link', { rel: 'manifest', href: info.manifest }));
    }
    if (!document.querySelector('link[rel="apple-touch-icon"]')) {
      document.head.append(h('link', { rel: 'apple-touch-icon', href: '/xenia-push/icon-256.png' }));
    }
    const t = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (t && S.label) t.setAttribute('content', S.label.slice(0, 30));
  }

  // ------------------------------------------------------------ the box
  function paint() {
    if (!S.box) return;
    const kids = [h('h3', { text: tr("page_push.notifications") })];
    const info = S.info || {};
    const list = Array.isArray(info.kinds) && info.kinds.length
      ? h('ul', { class: 'push-list' }, info.kinds.slice(0, 12).map((k) => h('li', { text: String(k) }))) : null;
    switch (S.state) {
      case 'insecure':
        kids.push(h('p', { class: 'push-say', text: tr("page_push.notifications_need_a_secure_https_address") }));
        break;
      case 'ios':
        kids.push(h('p', { class: 'push-say', text: tr("page_push.on_iphone_notifications_work_from_the") }),
          h('ol', { class: 'push-steps' },
            h('li', { text: tr("page_push.tap_share_then_add_to_home") }),
            h('li', { text: tr("page_push.open_it_from_your_home_screen") })));
        break;
      case 'unsupported':
        kids.push(h('p', { class: 'push-say', text: tr("page_push.this_browser_can_t_show_notifications") }));
        break;
      case 'denied':
        kids.push(h('p', { class: 'push-say', text: tr("page_push.notifications_are_blocked_for_this_page") }));
        break;
      case 'on':
        kids.push(h('p', { class: 'push-say', text: tr("page_push.on_for_this_device_you_ll") }), list,
          h('button', { type: 'button', class: 'btn' + (S.busy ? ' busy' : ''), text: tr("page_push.stop_notifications"), onclick: turnOff, disabled: S.busy }));
        break;
      case 'off':
        kids.push(h('p', { class: 'push-say', text: list ? tr("page_push.get_a_notification_on_this_device") : tr("page_push.get_a_notification_on_this_device_2") }), list,
          h('button', { type: 'button', class: 'btn primary' + (S.busy ? ' busy' : ''), text: tr("page_push.notify_me"), onclick: turnOn, disabled: S.busy }));
        break;
      default:
        kids.push(h('p', { class: 'push-say', text: tr("page_push.checking") }));
    }
    if (S.err) kids.push(h('p', { class: 'push-err', role: 'alert', text: S.err }));
    S.box.replaceChildren(...kids);
  }

  async function check() {
    if (!window.isSecureContext) { S.state = 'insecure'; paint(); return; }
    const sub = canPush() ? await currentSub() : null;
    const r = await post({ op: 'info', endpoint: sub ? sub.endpoint : undefined });
    if (r.status !== 200 || !r.body.ok || !r.body.allowed) { S.state = 'hidden'; S.box.hidden = true; return; }
    S.info = r.body;
    S.box.hidden = false;
    addAppLinks(r.body);          // before "Add to Home Screen", so the app is this share
    if (isIOS() && !installed()) { S.state = 'ios'; paint(); return; }
    if (!canPush()) { S.state = 'unsupported'; paint(); return; }
    if (Notification.permission === 'denied') S.state = 'denied';
    else S.state = r.body.on && sub && Notification.permission === 'granted' ? 'on' : 'off';
    paint();
  }

  async function turnOn() {
    if (S.busy || !S.info) return;
    S.err = '';
    // Asked straight from the tap: Safari only asks inside a tap.
    let perm = Notification.permission;
    try {
      if (perm === 'default') perm = await Notification.requestPermission();
    } catch { perm = Notification.permission; }
    if (perm !== 'granted') { S.state = perm === 'denied' ? 'denied' : 'off'; paint(); return; }
    S.busy = true;
    paint();
    try {
      const reg = await navigator.serviceWorker.register(S.info.sw, { scope: S.info.scope });
      await activeOf(reg);
      const key = b64u(S.info.key);
      let sub = await reg.pushManager.getSubscription();
      if (sub && !sameKey(sub.options && sub.options.applicationServerKey, key)) { await sub.unsubscribe(); sub = null; }
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      const r = await post({ op: 'on', subscription: sub.toJSON() });
      if (r.status === 200 && r.body.ok) {
        S.state = 'on';
        if (Array.isArray(r.body.kinds)) S.info.kinds = r.body.kinds;
      } else {
        S.err = r.net ? tr("page_push.no_connection_try_again") : (typeof r.body.say === 'string' && r.body.say) || tr("page_push.notifications_could_not_be_turned_on");
        if (r.status === 400) { try { await sub.unsubscribe(); } catch { /* ignore */ } }
      }
    } catch {
      S.err = tr("page_push.this_browser_did_not_allow_notifications");
    } finally {
      S.busy = false;
      paint();
    }
  }

  async function turnOff() {
    if (S.busy) return;
    S.err = '';
    S.busy = true;
    paint();
    try {
      const sub = await currentSub();
      if (sub) {
        const r = await post({ op: 'off', endpoint: sub.endpoint });
        if (r.net) { S.err = tr("page_push.no_connection_try_again"); return; }
        try { await sub.unsubscribe(); } catch { /* the home has stopped anyway */ }
      }
      S.state = 'off';
    } finally {
      S.busy = false;
      paint();
    }
  }

  // ------------------------------------------------------------ a tapped doorbell notification
  async function refOf(id, eid) {
    const data = new TextEncoder().encode('scifx/push-cam/1\u0000' + id + '\u0000' + eid);
    const d = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
    return [...d].map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
  }

  async function openRing(ref, tries) {
    const ic = window.XeniaIntercom;
    if (!S.helpers || !ic || !ic.cameras || !window.crypto || !crypto.subtle) return;
    for (const eid of ic.cameras()) {
      if (ref === '' || (await refOf(S.helpers.id, eid)) === ref) {
        if (ic.watch(eid)) return;
      }
    }
    if ((tries || 0) < 20) setTimeout(() => openRing(ref, (tries || 0) + 1), 300);
  }

  function cleanAddress() {
    if (!location.search) return;
    try { history.replaceState(null, '', location.pathname + location.hash); } catch { /* ignore */ }
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', (ev) => {
      const d = ev.data || {};
      if (d.xenia === 'push-open' && d.xn === 'ring') openRing(typeof d.c === 'string' ? d.c : '', 0);
    });
    try { navigator.serviceWorker.startMessages(); } catch { /* older browser: delivered after load */ }
  }

  // ------------------------------------------------------------ a page opened by a notification
  // A new window has none of this tab's marks, so share.js would count a new open.
  // This phone holds the subscription the home keeps for this share: its `auth`
  // secret shows it is the holder that opened the share before. The home answers
  // with a pass (on a share that counts opens) and counts nothing. Any failure:
  // null, and share.js opens the usual way.
  async function resume(hp) {
    if (!fromPush) return null;
    fromPush = false;
    if (!canPush() || !hp) return null;
    const sub = await currentSub();
    let j = null;
    try { j = sub ? sub.toJSON() : null; } catch { j = null; }
    if (!j || !j.endpoint || !j.keys || !j.keys.auth) return null;
    let res;
    try { res = await fetch(hp.url('/push'), hp.init('POST', { op: 'resume', endpoint: j.endpoint, auth: j.keys.auth })); } catch { return null; }
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    if (res.status !== 200 || !data || data.ok !== true) return null;
    return { pass: typeof data.pass === 'string' ? data.pass : null };
  }

  // ------------------------------------------------------------ the hook
  window.XeniaPush = {
    resume,
    page(app, info, helpers) {
      S.helpers = helpers;
      S.label = info && typeof info.label === 'string' ? info.label : '';
      addStyle();
      if (!S.box) S.box = h('section', { class: 'tile push-box', 'aria-label': tr("page_push.notifications") });
      const cards = app.querySelector('.cards') || app;
      cards.append(S.box);
      paint();
      if (!S.loading) S.loading = check().finally(() => { S.loading = null; });
      if (pendingRing !== null) {
        const ref = pendingRing;
        pendingRing = null;
        cleanAddress();
        openRing(ref, 0);
      }
    },
  };
})();
