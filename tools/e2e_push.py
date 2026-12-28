"""Live notifications test on a TEST Home Assistant (haD) with the dev test camera.

    python tools/e2e_push.py http://127.0.0.1:18148 <haD dir>

The home must run with XENIA_PUSH_DEV_ENDPOINTS=http://127.0.0.1:18990/ so it may
send to the fake push service this script runs there (aiohttp). The "phones" are
key pairs made here; every push that arrives is decrypted as a browser would.
Fictional people only. Never point this at a real home.

Covers: info, manifest and service worker routes; who may subscribe (public no,
codes need sign-in, a home address or unknown service refused); a doorbell press
reaches exactly the shares that may watch that door, one encrypted push each that
decrypts to the expected payload with a valid VAPID token; repeated rings within
30 s are one; an owner alert; a test from the panel; "Stop notifications"; a person
removed; a push service answering 410; a share turned off; "ends in 1 hour"; the
history lines carry no addresses, and the .scifx folder holds none.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import sys
import time

import aiohttp
from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18148"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haD")
FAKE_PORT = 18990
FAKE = f"http://127.0.0.1:{FAKE_PORT}"
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
DOOR, GARDEN, LIGHT = "camera.front_door", "camera.garden", "input_boolean.garage_light"
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {str(detail)[:300]}"))


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def ub(s):
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hk(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def raw_pub(k):
    return k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ------------------------------------------------------------------ the fake push service
class PushService:
    def __init__(self):
        self.got: list = []            # (name, headers, body)
        self.status: dict = {}         # name -> status to answer

    async def handle(self, request):
        name = request.match_info["name"]
        body = await request.read()
        self.got.append((name, dict(request.headers), body))
        return web.Response(status=self.status.get(name, 201))

    def of(self, name):
        return [g for g in self.got if g[0] == name]


class Phone:
    """One browser: its push keys and, when it has one, its share session."""

    def __init__(self, s, name, share_id, key):
        self.s, self.name, self.id, self.key = s, name, share_id, key
        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)
        self.session = None
        self.pass_ = None              # this tab's pass, on a share that counts opens
        self.endpoint = f"{FAKE}/p/{name}"

    def sub(self, endpoint=None):
        return {"endpoint": endpoint or self.endpoint, "expirationTime": None,
                "keys": {"p256dh": b64u(raw_pub(self.priv)), "auth": b64u(self.auth)}}

    def hdr(self):
        h = {"X-Scifx-Key": self.key, "Content-Type": "application/json", "Origin": "https://door.example.org"}
        if self.session:
            h["X-Scifx-Session"] = self.session
        if self.pass_:
            h["X-Scifx-Pass"] = self.pass_
        return h

    async def req(self, method, path, body=None):
        async with self.s.request(method, f"{BASE}/api/scifx-share/{self.id}{path}", headers=self.hdr(),
                                  data=None if body is None else json.dumps(body)) as r:
            try:
                b = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                b = {}
            return r.status, b or {}

    async def push(self, op, **kw):
        return await self.req("POST", "/push", {"op": op, **kw})

    async def signin(self, code):
        st, b = await self.req("POST", "/signin", {"code": code})
        self.session = b.get("session")
        return st

    def decrypt(self, body):
        salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
        as_raw = body[21:21 + idlen]
        ua_raw = raw_pub(self.priv)
        shared = self.priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_raw))
        ikm = hk(hk(self.auth, shared), b"WebPush: info\x00" + ua_raw + as_raw + b"\x01")
        prk = hk(salt, ikm)
        pt = AESGCM(hk(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]).decrypt(
            hk(prk, b"Content-Encoding: nonce\x00\x01")[:12], body[21 + idlen:], None).rstrip(b"\x00")
        assert pt.endswith(b"\x02") and rs >= len(body) - 21 - idlen
        return json.loads(pt[:-1])


def vapid_ok(headers, key_b64, aud):
    m = re.fullmatch(r"vapid t=([^,]+), k=(\S+)", headers.get("Authorization", ""))
    if not m or m.group(2) != key_b64:
        return False
    h64, c64, s64 = m.group(1).split(".")
    sig = ub(s64)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ub(key_b64))
    try:
        pub.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                   f"{h64}.{c64}".encode(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    c = json.loads(ub(c64))
    return c["aud"] == aud and c["exp"] > time.time() and c["exp"] - time.time() <= 86400 and c["sub"].startswith(("https://", "mailto:"))


class WS:
    def __init__(self, s):
        self.s, self.n, self.ws = s, 0, None

    async def open(self):
        self.ws = await self.s.ws_connect(BASE + "/api/websocket")
        await self.ws.receive_json()
        await self.ws.send_json({"type": "auth", "access_token": TOK})
        assert (await self.ws.receive_json())["type"] == "auth_ok"

    async def call(self, msg):
        if self.ws is None or self.ws.closed:      # the long waits below outlast an idle socket
            await self.open()
        self.n += 1
        await self.ws.send_json({"id": self.n, **msg})
        while True:
            r = await self.ws.receive_json(timeout=30)
            if r.get("id") == self.n and r.get("type") == "result":
                return r


async def wait_for(fn, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        await asyncio.sleep(0.2)
    return fn()


def cam_ref(sid, eid):
    return hashlib.sha256(("scifx/push-cam/1\x00" + sid + "\x00" + eid).encode()).hexdigest()[:16]


async def main() -> int:
    svc = PushService()
    app = web.Application()
    app.router.add_post("/p/{name}", svc.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", FAKE_PORT).start()
    async with aiohttp.ClientSession() as s:
        ws = WS(s)
        await ws.open()
        async with s.post(BASE + "/api/config/config_entries/flow", headers=OWNER, json={"handler": "xenia"}) as fr:
            f = await fr.json()
        if f.get("type") == "form":
            async with s.post(BASE + f"/api/config/config_entries/flow/{f['flow_id']}", headers=OWNER, json={}) as fr:
                f = await fr.json()
        ck("setup: Xenia is set up", f.get("type") in ("create_entry", "abort"), f)
        for _ in range(60):
            if (await ws.call({"type": "xenia/info"})).get("success"):
                break
            await asyncio.sleep(1)
        await s.post(BASE + "/api/services/input_boolean/turn_off", headers=OWNER, json={"entity_id": LIGHT})

        async def make(label, ents, **kw):
            r = await ws.call({"type": "xenia/create", "label": label, "entities": ents,
                               **({} if "until" in kw else {"no_end": True}), **kw})
            if not r.get("success"):
                return r, None
            row = r["result"]
            return row, row["link"].split("#k=", 1)[1]

        print("\n1. Shares, info, manifest, service worker")
        a_row, a_key = await make("Door for Riley", [{"entity_id": DOOR, "access": "watch"},
                                                     {"entity_id": LIGHT, "access": "view"}])
        b_row, b_key = await make("Sam at the door", [{"entity_id": DOOR, "access": "watch"}], auth=True,
                                  people=[{"name": "Sam", "code": "24681357"}, {"name": "Jordan", "code": "13572468"}])
        c_row, c_key = await make("Garden live", [{"entity_id": GARDEN, "access": "watch"}])
        p_row, p_key = await make("Public garden", [{"entity_id": GARDEN, "access": "view"}], public=True)
        ck("setup: four shares made", all((a_key, b_key, c_key, p_key)), (a_row, b_row, c_row, p_row))
        riley = Phone(s, "riley", a_row["id"], a_key)
        st, info = await riley.push("info")
        ck("info: allowed, with the home's VAPID key (65 bytes)", st == 200 and info.get("allowed") and len(ub(info["key"])) == 65, info)
        key_b64 = info.get("key", "")
        ck("info: says what the holder will get (the doorbell)", "Someone at the door" in (info.get("kinds") or []), info)
        ck("info: no subscription yet", info.get("on") is False)
        async with s.get(BASE + info["manifest"]) as r:
            mf = await r.json(content_type=None)
            ck("manifest: served to the tag a holder was given", r.status == 200 and mf.get("name") == "Door for Riley", mf)
            ck("manifest: no start_url; id and scope are this share's page",
               "start_url" not in mf and mf.get("scope") == f"/scifx-share/{riley.id}" and mf.get("display") == "standalone", mf)
        async with s.get(BASE + f"/scifx-share/{riley.id}/app.webmanifest?m=wrongtag") as r:
            ck("manifest: a wrong tag gets 404 (the label is not given away)", r.status == 404)
        async with s.get(BASE + f"/scifx-share/{c_row['id']}/app.webmanifest?m=" + info["manifest"].split("m=")[1]) as r:
            ck("manifest: one share's tag does not open another's", r.status == 404)
        async with s.get(BASE + "/xenia-push/sw.js") as r:
            js = await r.text()
            ck("worker: served with Service-Worker-Allowed: /scifx-share/",
               r.status == 200 and r.headers.get("Service-Worker-Allowed") == "/scifx-share/" and "notificationclick" in js)
        async with s.get(BASE + "/xenia-push/icon-512.png") as r:
            ck("icon: the home-screen icon is served", r.status == 200 and r.headers.get("Content-Type") == "image/png")
        async with s.get(BASE + f"/scifx-share/{riley.id}") as r:
            html = await r.text()
            i_push, i_share = html.find('src="/xenia-static/push.js"'), html.find('src="/xenia-static/share.js"')
            ck("page: loads push.js before share.js", 0 < i_push < i_share)

        print("\n1b. A share that counts opens: a tapped notification does not use one up")
        m_row, m_key = await make("Twice for Riley", [{"entity_id": LIGHT, "access": "view"}], max_uses=2)
        mp = Phone(s, "twice", m_row["id"], m_key) if m_key else None
        if mp is None:
            ck("opens: share made", False, m_row)
        else:
            st, b = await mp.req("GET", "/state?open=1")
            mp.pass_ = b.get("pass")
            ck("opens: the first open counts (1 left) and hands out a pass", st == 200 and b.get("opens_left") == 1 and mp.pass_, b)
            st, b = await mp.push("on", subscription=mp.sub())
            ck("opens: notifications on, inside that visit", st == 200 and b.get("on") is True, (st, b))
            mp.pass_ = None              # a new window opened by the notification: no pass in it
            st, b = await mp.req("GET", "/state")
            ck("opens: without a pass the page would have to open again", st == 403 and b.get("code") == "open_first", (st, b))
            st, b = await mp.push("resume", endpoint=mp.endpoint, auth=b64u(os.urandom(16)))
            ck("resume: another browser's secret is refused", st == 403 and b.get("code") == "open_first", (st, b))
            other = Phone(s, "twice2", m_row["id"], m_key)
            st, b = await other.push("resume", endpoint=other.endpoint, auth=b64u(other.auth))
            ck("resume: a browser without notifications on is refused", st == 403, (st, b))
            st, b = await mp.push("resume", endpoint=mp.endpoint, auth=b64u(mp.auth))
            mp.pass_ = b.get("pass")
            ck("resume: the phone that turned them on gets a pass", st == 200 and mp.pass_, (st, b))
            st, b = await mp.req("GET", "/state")
            ck("resume: the page loads with it and no open was counted (still 1 left)",
               st == 200 and b.get("opens_left") == 1, (st, b.get("opens_left")))
            st, b = await other.req("GET", "/state?open=1")
            ck("opens: someone else's open counts (0 left)", st == 200 and b.get("opens_left") == 0, b.get("opens_left"))
            mp.pass_ = None
            st, b = await mp.push("resume", endpoint=mp.endpoint, auth=b64u(mp.auth))
            mp.pass_ = b.get("pass")
            st2, b2 = await mp.req("GET", "/state")
            ck("resume: with the opens used up, the phone that opened before still gets back in",
               st == 200 and st2 == 200 and b2.get("opens_left") == 0, (st, b, st2))
            st, b = await other.req("GET", "/state?open=1")
            ck("opens: a new open is refused (used up)", st in (403, 410) and b.get("code") == "used_up", (st, b))
            r = await ws.call({"type": "xenia/ledger", "share_id": m_row["id"], "limit": 40})
            res = r.get("result") or []
            rows = res.get("rows", res) if isinstance(res, dict) else res
            ck("history: the reopen is an open line marked via notification",
               any(x.get("what") == "open" and x.get("via") == "notification" for x in rows), rows[:6])
            await ws.call({"type": "xenia/revoke", "share_id": m_row["id"]})

        print("\n2. Who may subscribe")
        st, b = await riley.push("on", subscription=riley.sub())
        ck("on: a code-less share's device subscribes", st == 200 and b.get("on") is True, (st, b))
        st, b = await riley.push("info", endpoint=riley.endpoint)
        ck("info: knows this browser is on", b.get("on") is True)
        nosy = Phone(s, "nosy", a_row["id"], "not-the-key")
        st, b = await nosy.push("on", subscription=nosy.sub())
        ck("on: a wrong link secret is refused", st == 404, (st, b))
        sam = Phone(s, "sam", b_row["id"], b_key)
        st, b = await sam.push("on", subscription=sam.sub())
        ck("on: a share with codes refuses before sign-in", st == 401, (st, b))
        await sam.signin("24681357")
        st, b = await sam.push("on", subscription=sam.sub())
        ck("on: Sam, signed in, subscribes", st == 200, (st, b))
        jordan = Phone(s, "jordan", b_row["id"], b_key)
        await jordan.signin("13572468")
        st, _ = await jordan.push("on", subscription=jordan.sub())
        ck("on: Jordan subscribes on his own phone", st == 200)
        garden = Phone(s, "garden", c_row["id"], c_key)
        st, _ = await garden.push("on", subscription=garden.sub())
        ck("on: a share watching another camera subscribes", st == 200)
        pub = Phone(s, "pub", p_row["id"], p_key)
        st, b = await pub.push("on", subscription=pub.sub())
        ck("on: a public link is refused (no_push)", st == 403 and b.get("code") == "no_push", (st, b))
        st, b = await pub.push("info")
        ck("info: a public link says not allowed", b.get("allowed") is False)
        for ep, why in ((f"{BASE}/api/services/lock/unlock", "the home itself"), ("https://evil.example/p/1", "an unknown service"),
                        ("http://192.168.1.50:8123/api", "a LAN address")):
            st, b = await riley.push("on", subscription=riley.sub(ep))
            ck(f"on: refused, endpoint is {why}", st == 400 and b.get("code") == "push_bad", (st, b))
        bad = riley.sub()
        bad["keys"]["p256dh"] = b64u(b"\x04" + b"\x01" * 64)
        st, b = await riley.push("on", subscription=bad)
        ck("on: a key that is not a curve point is refused", st == 400)
        r = await ws.call({"type": "xenia/push_info", "share_id": b_row["id"]})
        devs = sorted((d["who"], d["devices"]) for d in r["result"]["devices"])
        ck("panel: devices per person, no addresses", devs == [("Jordan", 1), ("Sam", 1)] and FAKE not in json.dumps(r["result"]), r)

        print("\n3. The doorbell")
        svc.got.clear()
        async with s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"}) as r:
            ck("ring: doorbell pressed", r.status == 200)
        await wait_for(lambda: len(svc.got) >= 3, 6)
        await asyncio.sleep(1)
        names = sorted(g[0] for g in svc.got)
        ck("ring: one push each to Riley, Sam and Jordan; none to the garden share", names == ["jordan", "riley", "sam"], names)
        g = svc.of("riley")[0] if svc.of("riley") else ("", {}, b"")
        msg = riley.decrypt(g[2]) if g[2] else {}
        ck("ring: decrypts to the expected payload",
           msg.get("kind") == "ring" and msg.get("title") == "Door for Riley" and msg.get("body") == "Someone is at the door.", msg)
        ck("ring: tapping opens this share with the door's reference",
           msg.get("url") == f"/scifx-share/{riley.id}?xn=ring&c={cam_ref(riley.id, DOOR)}", msg)
        ck("ring: no entity id anywhere in it", "camera." not in json.dumps(msg) and "front_door" not in json.dumps(msg))
        h = g[1]
        ck("ring: aes128gcm, TTL, urgency high, topic",
           h.get("Content-Encoding") == "aes128gcm" and h.get("TTL") == "120" and h.get("Urgency") == "high" and h.get("Topic") == "ring", h)
        ck("ring: VAPID token verifies with the home's key, aud = the push service", vapid_ok(h, key_b64, FAKE), h.get("Authorization"))
        sm = sam.decrypt(svc.of("sam")[0][2]) if svc.of("sam") else {}
        ck("ring: Sam's copy has his share's title", sm.get("title") == "Sam at the door")
        ck("ring: each phone's copy opens only with its own keys",
           svc.of("riley") and not _opens(sam, svc.of("riley")[0][2]))
        ck("ring: padded, so the size says little", all((len(x[2]) - 86 - 16) % 256 == 0 for x in svc.got))

        print("   (coalescing: pressing again at +12 s and +20 s, then at +32 s)")
        await asyncio.sleep(11)
        svc.got.clear()
        await s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"})
        await asyncio.sleep(8)
        await s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "visitor"})
        await asyncio.sleep(2)
        ck("coalesce: presses within 30 s of the last push send nothing more", len(svc.got) == 0, [x[0] for x in svc.got])
        await asyncio.sleep(11)
        await s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"})
        await wait_for(lambda: len(svc.got) >= 3, 6)
        ck("coalesce: after 30 s the door rings again (once per phone)", sorted(x[0] for x in svc.got) == ["jordan", "riley", "sam"],
           [x[0] for x in svc.got])

        print("\n4. Owner alerts and a test")
        r = await ws.call({"type": "xenia/push_rules", "share_id": a_row["id"],
                           "rules": [{"entity_id": "camera.garden", "when": "on"}]})
        ck("alerts: a device outside the share is refused", not r.get("success"), r)
        r = await ws.call({"type": "xenia/push_rules", "share_id": a_row["id"],
                           "rules": [{"entity_id": LIGHT, "when": "on", "text": "light.garage is on"}]})
        ck("alerts: an entity id in the text is refused", not r.get("success"), r)
        r = await ws.call({"type": "xenia/push_rules", "share_id": a_row["id"],
                           "rules": [{"entity_id": LIGHT, "when": "on", "text": "Garage light left on"}]})
        ck("alerts: rule saved", r.get("success") and len(r["result"]["rules"]) == 1, r)
        ck("alerts: the holder sees it in what they will get",
           "Garage light left on" in ((await riley.push("info", endpoint=riley.endpoint))[1].get("kinds") or []))
        svc.got.clear()
        await s.post(BASE + "/api/services/input_boolean/turn_on", headers=OWNER, json={"entity_id": LIGHT})
        await wait_for(lambda: svc.of("riley"), 5)
        am = riley.decrypt(svc.of("riley")[0][2]) if svc.of("riley") else {}
        ck("alerts: turning on sends the owner's words", am.get("kind") == "alert" and am.get("body") == "Garage light left on", am)
        ck("alerts: only that share's phones", sorted(x[0] for x in svc.got) == ["riley"], [x[0] for x in svc.got])
        svc.got.clear()
        await s.post(BASE + "/api/services/input_boolean/turn_on", headers=OWNER, json={"entity_id": LIGHT})
        await asyncio.sleep(1.5)
        ck("alerts: staying on is not a second alert", not svc.got)
        svc.got.clear()
        r = await ws.call({"type": "xenia/push_test", "share_id": b_row["id"]})
        await wait_for(lambda: len(svc.got) >= 2, 5)
        ck("test: the panel's test reaches both of Sam's share's phones",
           r.get("result", {}).get("queued") == 2 and sorted(x[0] for x in svc.got) == ["jordan", "sam"], (r, [x[0] for x in svc.got]))

        print("\n5. Ending")
        st, b = await jordan.push("off", endpoint=jordan.endpoint)
        ck("off: Jordan's 'Stop notifications'", st == 200 and b.get("on") is False)
        jordan.session = None
        st, b = await jordan.push("off", endpoint=jordan.endpoint)
        ck("off: works signed out too (and twice)", st == 200)
        sam_id = next(p["id"] for p in b_row["people"] if p["name"] == "Sam")
        await ws.call({"type": "xenia/person_remove", "share_id": b_row["id"], "person_id": sam_id})
        await asyncio.sleep(0.5)
        r = await ws.call({"type": "xenia/push_info", "share_id": b_row["id"]})
        ck("remove person: Sam's subscription is gone at once", r["result"]["devices"] == [], r["result"]["devices"])
        svc.status["riley"] = 410
        svc.got.clear()
        await s.post(BASE + "/api/services/input_boolean/turn_off", headers=OWNER, json={"entity_id": LIGHT})
        await s.post(BASE + "/api/services/input_boolean/turn_on", headers=OWNER, json={"entity_id": LIGHT})
        await wait_for(lambda: svc.of("riley"), 5)
        await asyncio.sleep(0.5)
        r = await ws.call({"type": "xenia/push_info", "share_id": a_row["id"]})
        ck("410: the push service said gone, the subscription is deleted", r["result"]["devices"] == [], r["result"]["devices"])
        await ws.call({"type": "xenia/revoke", "share_id": c_row["id"]})
        await asyncio.sleep(0.5)
        r = await ws.call({"type": "xenia/push_info", "share_id": c_row["id"]})
        ck("revoke: the garden share's subscription is deleted", r.get("success") and r["result"]["devices"] == [], r)
        # 1.0.2: New link on a share without codes: a phone that turned notifications on
        # under the old link is not told anything more
        n_row, n_key = await make("Porch for Riley", [{"entity_id": LIGHT, "access": "view"}])
        nph = Phone(s, "newlink", n_row["id"], n_key)
        st, b = await nph.push("on", subscription=nph.sub())
        ck("new link: notifications on under the old link", st == 200 and b.get("on") is True, (st, b))
        r = await ws.call({"type": "xenia/new_link", "share_id": n_row["id"], "sure": True})
        ck("new link: made", r.get("success"), r)
        await asyncio.sleep(0.5)
        r = await ws.call({"type": "xenia/push_info", "share_id": n_row["id"]})
        ck("new link: that phone's subscription is deleted at once", r.get("success") and r["result"]["devices"] == [],
           r)
        r = await ws.call({"type": "xenia/ledger", "share_id": n_row["id"], "limit": 30})
        res = r.get("result") or []
        res = res.get("rows", res) if isinstance(res, dict) else res
        ck("new link: the history says why (new_link)",
           any(x.get("what") == "push_off" and x.get("why") == "new_link" for x in res), res[:6])
        st, b = await nph.push("on", subscription=nph.sub())
        ck("new link: the old link cannot turn them on again", st in (401, 403, 404, 410) and not b.get("on"), (st, b))
        await ws.call({"type": "xenia/revoke", "share_id": n_row["id"]})

        print("\n6. 'Your access ends' (waits for the minute check)")
        e_row, e_key = await make("Weekend for Jordan", [{"entity_id": LIGHT, "access": "view"}], until=time.time() + 50 * 60)
        jj = Phone(s, "weekend", e_row["id"], e_key)
        st, b = await jj.push("on", subscription=jj.sub())
        ck("ends: the holder is told they will hear before it ends",
           "An hour before your access ends" in (b.get("kinds") or []), b)
        await wait_for(lambda: svc.of("weekend"), 70)
        em = jj.decrypt(svc.of("weekend")[0][2]) if svc.of("weekend") else {}
        ck("ends: 'Your access ends in 50 minutes.'", em.get("kind") == "ends" and em.get("body") == "Your access ends in 50 minutes.", em)
        n_before = len(svc.of("weekend"))
        await asyncio.sleep(62)
        ck("ends: told once", len(svc.of("weekend")) == n_before)

        print("\n7. What is kept, and where")
        lines = []
        for sid in (a_row["id"], b_row["id"], c_row["id"], e_row["id"]):
            r = await ws.call({"type": "xenia/ledger", "share_id": sid, "limit": 60})
            res = r.get("result") or []
            lines += res.get("rows", res) if isinstance(res, dict) else res
        whats = {x.get("what") for x in lines}
        ck("history: subscriptions added and removed, pushes counted", {"push_on", "push_off", "push"} <= whats, whats)
        ck("history: a ring line per share counts its devices (Riley 1, Sam's share 2)",
           {1, 2} <= {x.get("devices") for x in lines if x.get("what") == "push" and x.get("kind") == "ring"})
        whys = {x.get("why") for x in lines if x.get("what") == "push_off"}
        ck("history: why each ended (stopped, person removed, gone, revoked)",
           {"stopped", "person_removed", "gone", "revoked"} <= whys, whys)
        ck("history: no push address in any line", FAKE not in json.dumps(lines) and "/p/" not in json.dumps(lines))
        found = []
        for root, _d, files in os.walk(os.path.join(DIR, "scifx")):
            for fn in files:
                try:
                    with open(os.path.join(root, fn), "rb") as fh:
                        data = fh.read()
                    if b"18990" in data or b"p256dh" in data:
                        found.append(fn)
                except OSError:
                    pass
        ck("scifx folder: no subscription in the home's .scifx (export, history)", not found, found)
        async with s.get(BASE + "/api/xenia-export", headers=OWNER) as r:
            blob = await r.read()
        ck("export: the zip the owner downloads has no subscription",
           r.status == 200 and b"18990" not in blob and b"p256dh" not in blob, r.status)
        with open(os.path.join(DIR, ".storage", "xenia.push"), encoding="utf-8") as fh:
            stored = json.load(fh)["data"]
        ck("storage: subscriptions and the VAPID key live in .storage/xenia.push",
           stored.get("vapid") and any(x["endpoint"].startswith(FAKE) for x in stored["subs"]))

        for sid in (a_row["id"], b_row["id"], e_row["id"], p_row["id"]):
            await ws.call({"type": "xenia/revoke", "share_id": sid})
        await asyncio.sleep(0.5)
        r = await ws.call({"type": "xenia/push_info", "share_id": e_row["id"]})
        ck("revoke: the last subscription goes with its share", r["result"]["devices"] == [])
    await runner.cleanup()
    print(f"\n{sum(results)}/{len(results)} live notification checks passed")
    return 0 if all(results) else 1


def _opens(phone, body):
    try:
        phone.decrypt(body)
        return True
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
