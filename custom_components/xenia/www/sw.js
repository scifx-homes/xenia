/* Xenia notifications: the service worker of one share page.
 * Registered by push.js with the scope of that page (/scifx-share/<id>), so each
 * share has its own subscription. It shows what the home sent (already plain,
 * short text) and, on a tap, opens or focuses that share's page. A doorbell
 * notification asks the page to start live view of that door's camera.
 * It holds no secret: the page reads the share's key from its own storage. */
'use strict';

const MAX_TITLE = 60;
const MAX_BODY = 140;

const line = (v, n) => String(v == null ? '' : v).replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, n);

function scopePath() {
  try { return new URL(self.registration.scope).pathname.replace(/\/$/, ''); } catch { return ''; }
}

// Only addresses of this share's own page, never anywhere else.
function safeUrl(u) {
  const base = scopePath();
  try {
    const x = new URL(u || base, self.location.origin);
    if (x.origin === self.location.origin && x.pathname === base) return x.pathname + x.search;
  } catch { /* not a URL */ }
  return base;
}

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (ev) => ev.waitUntil(self.clients.claim()));

self.addEventListener('push', (ev) => {
  let d = {};
  try { d = ev.data ? ev.data.json() : {}; } catch { d = {}; }
  if (!d || typeof d !== 'object') d = {};
  const kind = ['ring', 'alert', 'ends', 'test'].includes(d.kind) ? d.kind : 'alert';
  const title = line(d.title, MAX_TITLE) || 'Xenia';
  const opts = {
    body: line(d.body, MAX_BODY),
    tag: line(d.tag, 64) || kind,
    renotify: kind === 'ring',
    requireInteraction: kind === 'ring',
    data: { url: safeUrl(d.url), kind },
  };
  if (kind === 'ring') opts.vibrate = [200, 100, 200, 100, 200];
  // Every push shows a notification: browsers drop subscriptions that stay silent.
  ev.waitUntil(self.registration.showNotification(title, opts));
});

// A page opened from a notification says so (?xn=<kind>): it then shows the home it is
// the phone that turned notifications on (push.js `resume`), so a share that counts
// opens does not count this one. A page already open is focused instead.
function openUrl(url, kind) {
  const x = new URL(url, self.location.origin);
  if (!x.searchParams.get('xn')) x.searchParams.set('xn', kind || 'alert');
  return x.pathname + x.search;
}

self.addEventListener('notificationclick', (ev) => {
  ev.notification.close();
  const data = ev.notification.data || {};
  const url = openUrl(safeUrl(data.url), ['ring', 'alert', 'ends', 'test'].includes(data.kind) ? data.kind : 'alert');
  const q = new URL(url, self.location.origin).searchParams;
  const msg = { xenia: 'push-open', kind: data.kind || '', xn: q.get('xn') || '', c: q.get('c') || '' };
  ev.waitUntil((async () => {
    const base = scopePath();
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const c of all) {
      let path = '';
      try { path = new URL(c.url).pathname; } catch { continue; }
      if (path === base) {
        try { if ('focus' in c) await c.focus(); } catch { /* not allowed to focus: the message still goes */ }
        c.postMessage(msg);
        return;
      }
    }
    if (self.clients.openWindow) await self.clients.openWindow(url);
  })());
});
