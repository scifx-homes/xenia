"""Notifications on the real phone page and its service worker, in headless Edge (CDP),
on a TEST Home Assistant (haD).

    python tools/e2e_push_page.py http://127.0.0.1:18148 <haD dir> <out dir for screenshots>

The home must run with XENIA_PUSH_DEV_ENDPOINTS=http://127.0.0.1:18990/ (see e2e_push.py).
Headless Edge cannot reach a real push service, so the page's PushManager.subscribe is
stood in for by a subscription pointing at the fake push service run here, with keys
made here; everything else is the real page, the real service worker and the real home.
The push that arrives is decrypted and handed to the service worker with CDP
ServiceWorker.deliverPushMessage, as the browser would after its own decrypt.
127.0.0.1 is a secure context; the home's LAN address over http is not.
Fictional people only.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import struct
import subprocess
import sys
import tempfile
import time

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18148"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haD")
OUT = sys.argv[3] if len(sys.argv) > 3 else os.path.join(tempfile.gettempdir(), "xenia-push-shots")
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
PORT = 9349
FAKE_PORT = 18990
FAKE = f"http://127.0.0.1:{FAKE_PORT}"
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1")
results = []

HELP = r"""
window.vis = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
window.box = () => document.querySelector('.push-box');
window.btnIn = (root, text) => [...(root || document).querySelectorAll('button')].find((b) => vis(b) && b.textContent.trim() === text);
window.press = (root, text) => { const b = btnIn(root, text); if (!b) throw new Error('no button ' + text); b.click(); return true; };
window.tile = (name) => [...document.querySelectorAll('article')].find((a) => a.getAttribute('aria-label') === name);
"""


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {str(detail)[:300]}"))


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def hk(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


class Keys:
    def __init__(self):
        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.pub = self.priv.public_key().public_bytes(serialization.Encoding.X962,
                                                       serialization.PublicFormat.UncompressedPoint)
        self.auth = os.urandom(16)

    def decrypt(self, body):
        salt, idlen = body[:16], body[20]
        as_raw = body[21:21 + idlen]
        shared = self.priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_raw))
        prk = hk(salt, hk(hk(self.auth, shared), b"WebPush: info\x00" + self.pub + as_raw + b"\x01"))
        pt = AESGCM(hk(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]).decrypt(
            hk(prk, b"Content-Encoding: nonce\x00\x01")[:12], body[21 + idlen:], None).rstrip(b"\x00")
        return pt[:-1].decode()


def stub_js(endpoint, k: Keys):
    """PushManager as a phone's would answer, pointing at the fake push service."""
    return """
    (() => {
      const state = window.__push = window.__push || { sub: null, unsubscribed: 0, asked: null };
      const make = (opts) => ({
        endpoint: %s, options: opts,
        toJSON() { return { endpoint: this.endpoint, expirationTime: null, keys: { p256dh: %s, auth: %s } }; },
        unsubscribe() { state.sub = null; state.unsubscribed += 1; localStorage.removeItem('__stub_key'); return Promise.resolve(true); },
      });
      // Kept across page loads, as a browser keeps its subscription.
      const kept = localStorage.getItem('__stub_key');
      if (kept) state.sub = make({ userVisibleOnly: true, applicationServerKey: Uint8Array.from(JSON.parse(kept)).buffer });
      PushManager.prototype.subscribe = function (opts) {
        state.asked = opts; state.sub = make(opts);
        localStorage.setItem('__stub_key', JSON.stringify([...new Uint8Array(opts.applicationServerKey)]));
        return Promise.resolve(state.sub);
      };
      PushManager.prototype.getSubscription = function () { return Promise.resolve(state.sub); };
    })();
    """ % (json.dumps(endpoint), json.dumps(b64u(k.pub)), json.dumps(b64u(k.auth)))


class Edge:
    def __init__(self, s):
        self.s, self.n = s, 0

    async def __aenter__(self):
        os.makedirs(OUT, exist_ok=True)
        self.prof = tempfile.mkdtemp()
        self.p = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={self.prof}",
                                   "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
                                   "--window-size=420,1000", "--hide-scrollbars", "about:blank"])
        for _ in range(60):
            try:
                async with self.s.get(f"http://127.0.0.1:{PORT}/json") as r:
                    tab = next(t for t in await r.json() if t.get("type") == "page")
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.25)
        self.ws = await self.s.ws_connect(tab["webSocketDebuggerUrl"], max_msg_size=0)
        await self.cdp("Page.enable")
        await self.cdp("Emulation.setDeviceMetricsOverride", width=400, height=900, deviceScaleFactor=2, mobile=True)
        return self

    async def __aexit__(self, *exc):
        self.p.terminate()

    async def cdp(self, method, session=None, **params):
        self.n += 1
        msg = {"id": self.n, "method": method, "params": params}
        if session:
            msg["sessionId"] = session
        await self.ws.send_json(msg)
        while True:
            m = await self.ws.receive_json()
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})

    async def js(self, expr, session=None, helpers=True):
        r = await self.cdp("Runtime.evaluate", session=session,
                           expression=(HELP if helpers else "") + f"(async () => {{ {expr} }})()",
                           returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description") or str(r))
        return r.get("result", {}).get("value")

    async def until(self, expr, s=12.0):
        end = time.time() + s
        while time.time() < end:
            try:
                if await self.js(expr):
                    return True
            except RuntimeError:
                pass
            await asyncio.sleep(0.25)
        return False

    async def go(self, url, before=None):
        await self.cdp("Page.navigate", url="about:blank")
        await asyncio.sleep(0.3)
        if before:
            self._script = await self.cdp("Page.addScriptToEvaluateOnNewDocument", source=before)
        await self.cdp("Page.navigate", url=url)
        ok = await self.until("return !!document.querySelector('article, .signin-form, .screen');", 15)
        if before:
            await self.cdp("Page.removeScriptToEvaluateOnNewDocument", identifier=self._script["identifier"])
        return ok

    async def shot(self, name):
        await asyncio.sleep(0.4)
        img = await self.cdp("Page.captureScreenshot", format="png")
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(base64.b64decode(img["data"]))
        print("  shot", os.path.join(OUT, name))

    async def sw_session(self):
        """Attach to this page's service worker; returns a CDP session id."""
        for _ in range(40):
            tg = (await self.cdp("Target.getTargets"))["targetInfos"]
            w = next((t for t in tg if t.get("type") == "service_worker" and "/xenia-push/sw.js" in t.get("url", "")), None)
            if w:
                return (await self.cdp("Target.attachToTarget", targetId=w["targetId"], flatten=True))["sessionId"]
            await asyncio.sleep(0.25)
        return None


async def owner(s, msg):
    async with s.ws_connect(BASE + "/api/websocket") as w:
        await w.receive_json()
        await w.send_json({"type": "auth", "access_token": TOK})
        await w.receive_json()
        await w.send_json({"id": 1, **msg})
        while True:
            r = await w.receive_json(timeout=30)
            if r.get("id") == 1 and r.get("type") == "result":
                return r


async def main() -> int:
    got = []

    async def handle(request):
        got.append((request.match_info["name"], await request.read()))
        return web.Response(status=201)
    app = web.Application()
    app.router.add_post("/p/{name}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", FAKE_PORT).start()

    async with aiohttp.ClientSession() as s:
        r = await owner(s, {"type": "xenia/create", "label": "Visit from Riley", "no_end": True, "entities": [
            {"entity_id": "camera.front_door", "access": "watch"}, {"entity_id": "camera.garden", "access": "watch"}]})
        row = r["result"]
        r = await owner(s, {"type": "xenia/create", "label": "Garden for all", "no_end": True, "public": True,
                            "entities": [{"entity_id": "camera.garden", "access": "view"}]})
        pub_row = r["result"]
        host = row["link"].split("/scifx-share/")[0]
        local, lan, local_pub = row["link"].replace(host, BASE), row["link"], pub_row["link"].replace(host, BASE)
        sid = row["id"]
        k = Keys()

        async with Edge(s) as e:
            await e.cdp("Browser.grantPermissions", origin=BASE, permissions=["notifications"])
            print("\n1. Notify me (127.0.0.1, a secure context)")
            ck("page: opens", await e.go(local, before=stub_js(f"{FAKE}/p/edge", k)))
            ck("page: the Notifications box offers Notify me", await e.until("return !!btnIn(box(), 'Notify me');", 8))
            ck("page: says what will come (the doorbell)", await e.js("return box().textContent.includes('Someone at the door');"))
            ck("page: the share's home-screen manifest is linked",
               await e.js("const l = document.querySelector('link[rel=manifest]'); return !!l && l.href.includes('/app.webmanifest?m=');"))
            mf_url = await e.js("return document.querySelector('link[rel=manifest]').href;")
            async with s.get(mf_url) as rr:
                mf = await rr.json(content_type=None)
            ck("page: that manifest is this share's app, without start_url",
               mf.get("name") == "Visit from Riley" and "start_url" not in mf and mf.get("id") == f"/scifx-share/{sid}")
            ck("page: the Home Screen title is the share's label",
               await e.js("return document.querySelector('meta[name=apple-mobile-web-app-title]').content === 'Visit from Riley';"))
            await e.js("box() && box().scrollIntoView({block: 'center'}); return 1;")
            await e.shot("1-notify-me.png")
            await e.js("return press(box(), 'Notify me');")
            ck("on: the box says it is on for this device", await e.until("return !!btnIn(box(), 'Stop notifications') && box().textContent.includes('On for this device');", 10),
               await e.js("return box().textContent;"))
            ck("on: the service worker is registered for this share's page only", await e.js(
                f"const r = await navigator.serviceWorker.getRegistration(location.href); return !!r && new URL(r.scope).pathname === '/scifx-share/{sid}' && r.active && r.active.scriptURL.endsWith('/xenia-push/sw.js');"))
            ck("on: subscribed with the home's key, user-visible only", await e.js(
                "const a = window.__push.asked; return a.userVisibleOnly === true && new Uint8Array(a.applicationServerKey).length === 65;"))
            r = await owner(s, {"type": "xenia/push_info", "share_id": sid})
            ck("on: the home has the device", r["result"]["devices"] == [{"who": None, "devices": 1}], r)
            await e.js("box() && box().scrollIntoView({block: 'center'}); return 1;")
            await e.shot("2-on.png")

            print("\n2. A ring, through the real service worker")
            got.clear()
            async with s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"}):
                pass
            end = time.time() + 6
            while not got and time.time() < end:
                await asyncio.sleep(0.2)
            ck("ring: one encrypted push reached the push service", len(got) == 1, len(got))
            payload = k.decrypt(got[0][1]) if got else "{}"
            data = json.loads(payload)
            ck("ring: the page's banner shows too (open page)", await e.until(
                "const r = document.querySelector('.ic-ring'); return vis(r);", 5))
            await e.js("document.querySelector('.ic-ring') && press(document.querySelector('.ic-ring'), 'Close'); return 1;")
            reg = None
            for _ in range(20):
                regs = await e.js("const r = await navigator.serviceWorker.getRegistration(location.href); return r ? r.scope : null;")
                if regs:
                    reg = regs
                    break
                await asyncio.sleep(0.25)
            sw = await e.sw_session()
            ck("worker: CDP can reach the page's service worker", bool(sw))
            # the registration id CDP wants
            reg_id = None
            e.n += 1
            await e.ws.send_json({"id": e.n, "method": "ServiceWorker.enable", "params": {}})
            end = time.time() + 5
            while time.time() < end and reg_id is None:
                m = await e.ws.receive_json()
                if m.get("method") == "ServiceWorker.workerRegistrationUpdated":
                    for x in m["params"]["registrations"]:
                        if x["scopeURL"] == reg and not x.get("isDeleted"):
                            reg_id = x["registrationId"]
            await e.cdp("ServiceWorker.deliverPushMessage", origin=BASE, registrationId=reg_id, data=payload)
            notes = None
            for _ in range(20):
                notes = await e.js("const r = await navigator.serviceWorker.getRegistration(location.href); "
                                   "return (await r.getNotifications()).map((n) => ({title: n.title, body: n.body, tag: n.tag, data: n.data}));")
                if notes:
                    break
                await asyncio.sleep(0.25)
            n0 = (notes or [{}])[0]
            ck("worker: the notification is shown with the share's label and the sentence",
               n0.get("title") == "Visit from Riley" and n0.get("body") == "Someone is at the door.", notes)
            ck("worker: it opens this share's page with the door's reference",
               (n0.get("data") or {}).get("url", "").startswith(f"/scifx-share/{sid}?xn=ring&c="), n0)
            await e.js("""const r = await navigator.serviceWorker.getRegistration(location.href);
                          r.active.postMessage('noop'); return 1;""")
            # A text that tries to be HTML or another page stays text, and stays on this share
            await e.cdp("ServiceWorker.deliverPushMessage", origin=BASE, registrationId=reg_id,
                        data=json.dumps({"kind": "alert", "title": "<b>x</b>\nline", "body": "y" * 500,
                                         "url": "https://evil.example/", "tag": "t1"}))
            await asyncio.sleep(1)
            odd = await e.js("const r = await navigator.serviceWorker.getRegistration(location.href); "
                             "return (await r.getNotifications({tag: 't1'})).map((n) => ({title: n.title, body: n.body, data: n.data}));")
            o = (odd or [{}])[0]
            ck("worker: odd text is shown as plain short text, and a foreign address is not followed",
               o.get("title") == "<b>x</b> line" and len(o.get("body", "")) == 140 and o.get("data", {}).get("url") == f"/scifx-share/{sid}", odd)

            print("\n3. Tapping it: the open page starts live view of that door")
            ok_click = await e.js("""
                const ns = await self.registration.getNotifications();
                const n = ns.find((x) => x.data && x.data.kind === 'ring');
                self.dispatchEvent(new NotificationEvent('notificationclick', { notification: n }));
                return !!n;""", session=sw, helpers=False) if sw else False
            ck("tap: the worker gets the click", ok_click)
            ck("tap: the page starts live video of the front door", await e.until(
                "const v = tile('Front door').querySelector('video'); return vis(v) && v.videoWidth > 0;", 15))
            ck("tap: not the garden camera", await e.js("return !vis(tile('Garden').querySelector('video'));"))
            await e.shot("3-tap-live.png")
            await e.js("return press(tile('Front door'), 'Stop');")

            print("\n4. Tapping it with no page open: the address it opens starts live view")
            url = (n0.get("data") or {}).get("url", "")
            ck("open: the page opens from the notification's address (secret from this device's storage)",
               await e.go(BASE + url, before=stub_js(f"{FAKE}/p/edge", k)))
            ck("open: live video of the front door starts", await e.until(
                "const v = tile('Front door').querySelector('video'); return vis(v) && v.videoWidth > 0;", 15))
            ck("open: the address is clean again, the #k= secret kept", await e.js(
                "return !location.search && /#k=/.test(location.hash);"))
            await e.js("return press(tile('Front door'), 'Stop');")

            print("\n5. Stop notifications")
            ck("stop: the box remembers it is on", await e.until("return !!btnIn(box(), 'Stop notifications');", 8))
            await e.js("return press(box(), 'Stop notifications');")
            ck("stop: back to Notify me", await e.until("return !!btnIn(box(), 'Notify me');", 8))
            ck("stop: the browser's subscription is ended", await e.js("return window.__push.unsubscribed >= 1 && !window.__push.sub;"))
            r = await owner(s, {"type": "xenia/push_info", "share_id": sid})
            ck("stop: the home deleted it", r["result"]["devices"] == [], r)
            await e.js("box() && box().scrollIntoView({block: 'center'}); return 1;")
            await e.shot("4-stopped.png")

            print("\n5b. A share that opens once: a tapped notification does not use the open up")
            r = await owner(s, {"type": "xenia/create", "label": "Once for Riley", "no_end": True, "max_uses": 1,
                                "entities": [{"entity_id": "camera.front_door", "access": "watch"}]})
            once = r["result"]
            once_local = once["link"].replace(host, BASE)
            ck("once: the page opens (the one open)", await e.go(once_local, before=stub_js(f"{FAKE}/p/edge", k)))
            ck("once: Notify me", await e.until("return !!btnIn(box(), 'Notify me');", 8))
            await e.js("return press(box(), 'Notify me');")
            ck("once: on", await e.until("return !!btnIn(box(), 'Stop notifications');", 10))
            # A new window from the notification: none of this tab's marks (sessionStorage).
            await e.js("sessionStorage.clear(); return 1;")
            ck("once: a page opened from a notification loads, as the same phone",
               await e.go(BASE + f"/scifx-share/{once['id']}?xn=alert", before=stub_js(f"{FAKE}/p/edge", k))
               and await e.until("return !!tile('Front door') && !document.querySelector('.screen');", 10),
               await e.js("return document.body.textContent.slice(0, 200);"))
            lines = (await owner(s, {"type": "xenia/ledger", "share_id": once["id"], "limit": 40}))["result"]
            lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
            opens = [x for x in lines if x.get("what") == "open"]
            ck("once: one counted open and one open via the notification",
               len([x for x in opens if not x.get("via")]) == 1 and len([x for x in opens if x.get("via") == "notification"]) == 1,
               opens)
            await e.js("sessionStorage.clear(); return 1;")
            await e.go(BASE + f"/scifx-share/{once['id']}", before=stub_js(f"{FAKE}/p/edge", k))
            ck("once: a fresh open that did not come from a notification is refused (used up)",
               await e.until("return !!document.querySelector('.screen') && !tile('Front door');", 8),
               await e.js("return document.body.textContent.slice(0, 200);"))
            await e.js("sessionStorage.clear(); return 1;")
            ck("once: a notification still opens it after that",
               await e.go(BASE + f"/scifx-share/{once['id']}?xn=ring", before=stub_js(f"{FAKE}/p/edge", k))
               and await e.until("return !!tile('Front door') && !document.querySelector('.screen');", 10))
            await e.js("const b = box(); if (b && btnIn(b, 'Stop notifications')) press(b, 'Stop notifications'); return 1;")
            await asyncio.sleep(1)
            await owner(s, {"type": "xenia/revoke", "share_id": once["id"]})

            print("\n6. Blocked, iPhone, public, not secure")
            await e.cdp("Browser.setPermission", origin=BASE, permission={"name": "notifications"}, setting="denied")
            await e.go(local)
            ck("denied: says they are blocked in the browser's settings", await e.until(
                "return box().textContent.includes('blocked for this page');", 8))
            await e.cdp("Browser.setPermission", origin=BASE, permission={"name": "notifications"}, setting="granted")
            await e.cdp("Emulation.setUserAgentOverride", userAgent=IPHONE, platform="iPhone")
            await e.go(local)
            ck("iphone: in Safari it says Share, then Add to Home Screen", await e.until(
                "return box().textContent.includes('Tap Share, then Add to Home Screen.') && !btnIn(box(), 'Notify me');", 8),
               await e.js("return box() && box().textContent;"))
            ck("iphone: the manifest is already linked for Add to Home Screen",
               await e.js("return !!document.querySelector('link[rel=manifest]') && !!document.querySelector('link[rel=apple-touch-icon]');"))
            await e.js("box() && box().scrollIntoView({block: 'center'}); return 1;")
            await e.shot("5-iphone.png")
            await e.cdp("Emulation.setUserAgentOverride", userAgent="")
            await e.go(local_pub)
            ck("public: no Notifications box on a public link", await e.until(
                "return !!tile('Garden') && (!box() || !vis(box()));", 8))
            await e.go(lan)
            ck("lan: not a secure context", await e.js("return !window.isSecureContext;"))
            ck("lan: says notifications need a secure (https) address", await e.until(
                "return box().textContent.includes('Notifications need a secure (https) address.');", 8))
            await e.js("box() && box().scrollIntoView({block: 'center'}); return 1;")
            await e.shot("6-not-secure.png")
        await owner(s, {"type": "xenia/revoke", "share_id": sid})
        await owner(s, {"type": "xenia/revoke", "share_id": pub_row["id"]})

        print("\n7. The owner's panel: alerts for a share")
        sys.path.insert(0, os.path.dirname(os.path.abspath(DIR)))
        from panel_cdp import Panel   # .dev/panel_cdp.py: signs in as the frontend does
        creds = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))
        r = await owner(s, {"type": "xenia/create", "label": "Garage for Jordan", "no_end": True, "entities": [
            {"entity_id": "input_boolean.garage_light", "access": "view"}, {"entity_id": "camera.garden", "access": "view"}]})
        g_row = r["result"]
        async with Panel(s, OUT, port=9351) as pn:
            await pn.open(BASE, creds)
            card = "cardOf('Garage for Jordan')"
            await pn.js(f"click('Notifications', {card}); return 1;", 1.0)
            ck("panel: a share's card opens its Notifications box", await pn.js(
                f"return !!btn('Add alert', {card}) && {card}.textContent.includes('No device has notifications on yet');", 0))
            ck("panel: only devices that can raise an alert are offered (not the camera)", await pn.js(
                f"const o = [...{card}.querySelectorAll('select[aria-label=Device] option')].map((x) => x.textContent); "
                "return o.length === 1 && o[0] === 'Garage light';", 0))
            ck("panel: conditions fit the device (turns on / turns off)", await pn.js(
                f"return [...{card}.querySelectorAll('select[aria-label=Condition] option')].map((x) => x.value).join() === 'on,off';", 0))
            await pn.js(f"const c = {card}; const sel = c.querySelector('select[aria-label=\"When to tell\"]'); sel.value = '900'; "
                        "sel.dispatchEvent(new Event('change')); "
                        "type(c.querySelector('input[aria-label^=Text]'), 'Garage light left on'); return 1;", 0.2)
            await pn.js(f"click('Add alert', {card}); return 1;", 1.0)
            ck("panel: the alert is listed", await pn.js(
                f"return {card}.textContent.includes('Garage light · turns on · after 15 min · “Garage light left on”');", 0),
               await pn.js(f"return {card}.querySelector('.push') && {card}.querySelector('.push').textContent;", 0))
            r = await owner(s, {"type": "xenia/push_info", "share_id": g_row["id"]})
            rl = r["result"]["rules"]
            ck("panel: saved on the home", len(rl) == 1 and rl[0]["after"] == 900 and rl[0]["text"] == "Garage light left on", rl)
            await pn.js(f"type({card}.querySelector('input[aria-label^=Text]'), 'see input_boolean.garage_light'); return 1;", 0.1)
            await pn.js(f"click('Add alert', {card}); return 1;", 1.0)
            ck("panel: an entity id in the text is refused with a sentence", await pn.js(
                f"const f = {card}.querySelector('.push .failure'); return !!f && f.textContent.includes('device ids');", 0))
            await pn.js(f"click('Send a test', {card}); return 1;", 1.0)
            ck("panel: Send a test says nobody can be told yet", await pn.js(
                f"return {card}.textContent.includes('No device can be told right now.');", 0))
            await pn.js(f"{card}.scrollIntoView(); return 1;", 0.2)
            await pn.shot("7-panel-alerts.png", width=1100)
            await pn.js(f"const b = [...{card}.querySelectorAll('.push button')].find((x) => x.textContent === 'Remove'); b.click(); return 1;", 1.0)
            r = await owner(s, {"type": "xenia/push_info", "share_id": g_row["id"]})
            ck("panel: Remove takes it away", r["result"]["rules"] == [], r)
            await pn.js(f"click('Activity', {card}); return 1;", 1.5)
            ck("panel: the activity says the alerts changed (the Activity tab's words)", await pn.js(
                f"return {card}.textContent.includes('You changed the notification rules of Garage for Jordan');", 0))
        await owner(s, {"type": "xenia/revoke", "share_id": g_row["id"]})
    await runner.cleanup()
    print(f"\n{sum(results)}/{len(results)} page checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
