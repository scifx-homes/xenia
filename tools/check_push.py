"""Checks for Xenia notifications (push.py and its seams). No Home Assistant needed.

    python tools/check_push.py

Covers: the encryption against RFC 8291's own test vector and an independent
decrypt written here from the receiving side; the VAPID token; which push
services a browser may hand us; who may subscribe; where subscriptions go when a
share is turned off, ends, is removed, a person is removed or signs out, or the
share changes; what holds instead (paused, outside hours, not open yet); the caps;
the doorbell coalescing; the "ends in 1 hour" timing; the owner's alerts; the
text rules; the home-screen manifest; the seams.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import struct
import sys
import types

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")

pkg = types.ModuleType("xenia_push")
pkg.__path__ = [PKG]
sys.modules["xenia_push"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_push." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
P = _load("push")
results = []


def ck(name, cond):
    results.append((name, bool(cond)))
    if not cond:
        print("FAIL", name)


def refused(fn, code):
    try:
        fn()
    except G.Refused as e:
        return e.code == code
    return False


def raises(fn, exc=ValueError):
    try:
        fn()
    except exc:
        return True
    return False


# ================================================================== an independent decrypt
# Written from RFC 8291 section 3.4 / RFC 8188 as the browser does it, sharing
# nothing with push.py but the base64 helpers' alphabet.
import base64


def ub(s):
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hk(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def browser_decrypt(body: bytes, ua_private: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
    as_pub_raw = body[21:21 + idlen]
    ct = body[21 + idlen:]
    assert len(ct) <= rs
    ua_pub_raw = ua_private.public_key().public_bytes(
        __import__("cryptography.hazmat.primitives.serialization", fromlist=["Encoding"]).Encoding.X962,
        __import__("cryptography.hazmat.primitives.serialization", fromlist=["PublicFormat"]).PublicFormat.UncompressedPoint)
    as_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_raw)
    shared = ua_private.exchange(ec.ECDH(), as_pub)
    ikm = hk(hk(auth, shared), b"WebPush: info\x00" + ua_pub_raw + as_pub_raw + b"\x01")
    prk = hk(salt, ikm)
    cek = hk(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = hk(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    pt = pt.rstrip(b"\x00")
    assert pt.endswith(b"\x02"), "last record delimiter"
    return pt[:-1]


# ================================================================== 1. RFC 8291 appendix A
V = {
    "plain": b"When I grow up, I want to be a watermelon",
    "as_private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "as_public": "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8",
    "ua_private": "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94",
    "ua_public": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg",
    "message": "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN",
}
as_priv = P.private_from(ub(V["as_private"]))
ua_priv = ec.derive_private_key(int.from_bytes(ub(V["ua_private"]), "big"), ec.SECP256R1())
ck("rfc8291: the sender key in the vector gives its public key", P.b64u(P.public_raw(as_priv)) == V["as_public"])
ck("rfc8291: the receiver key in the vector gives its public key", P.public_raw(ua_priv) == ub(V["ua_public"]))
out = P.encrypt(V["plain"], ub(V["ua_public"]), ub(V["auth"]), as_priv, ub(V["salt"]))
ck("rfc8291: encrypt gives the vector's message byte for byte", P.b64u(out) == V["message"])
ck("rfc8291: the independent decrypt opens the vector's message", browser_decrypt(ub(V["message"]), ua_priv, ub(V["auth"])) == V["plain"])
ck("rfc8291: header is salt, rs 4096, keyid = the sender's public key",
   out[:16] == ub(V["salt"]) and struct.unpack("!I", out[16:20])[0] == 4096 and out[20] == 65 and out[21:86] == ub(V["as_public"]))

# Round trips with fresh keys, a real message, padding
phone = ec.generate_private_key(ec.SECP256R1())
phone_pub = P.public_raw(phone)
auth = os.urandom(16)
msg = P.encode({"v": 1, "kind": "ring", "title": "Visit from Riley", "body": "Someone is at the door."})
a = P.encrypt(msg, phone_pub, auth, pad_to=P.PAD_TO)
b = P.encrypt(msg, phone_pub, auth, pad_to=P.PAD_TO)
ck("round trip: a padded notification decrypts to the same JSON", browser_decrypt(a, phone, auth) == msg)
ck("round trip: every message has its own salt and sender key", a[:16] != b[:16] and a[21:86] != b[21:86])
ck("round trip: padded to a fixed step, so the size says little",
   (len(a) - 86 - 16) % P.PAD_TO == 0 and len(P.encrypt(b"x", phone_pub, auth, pad_to=P.PAD_TO)) == len(P.encrypt(b"y" * 200, phone_pub, auth, pad_to=P.PAD_TO)))
ck("round trip: a wrong auth secret does not open it", raises(lambda: browser_decrypt(a, phone, os.urandom(16)), Exception))
ck("round trip: too large for one record is refused", raises(lambda: P.encrypt(b"x" * 5000, phone_pub, auth)))

# ================================================================== 2. VAPID
key = P.new_private()
tok = P.vapid_jwt(key, "https://web.push.apple.com", "https://home.example.org", t=1_800_000_000)
h64, c64, s64 = tok.split(".")
head, claims, sig = json.loads(ub(h64)), json.loads(ub(c64)), ub(s64)
ck("vapid: ES256 JWT", head == {"typ": "JWT", "alg": "ES256"} and len(sig) == 64)
ck("vapid: aud is the push service's origin, sub the home, exp within a day",
   claims["aud"] == "https://web.push.apple.com" and claims["sub"] == "https://home.example.org"
   and 0 < claims["exp"] - 1_800_000_000 <= 86400)
try:
    key.public_key().verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                            f"{h64}.{c64}".encode(), ec.ECDSA(hashes.SHA256()))
    good = True
except InvalidSignature:
    good = False
ck("vapid: the signature verifies with the home's public key", good)
hdr = P.vapid_header(key, tok)
ck("vapid: Authorization header carries t= and k= (65-byte key)",
   hdr.startswith("vapid t=" + tok + ", k=") and len(ub(hdr.split("k=")[1])) == 65)
ck("vapid: audience of an endpoint is its origin",
   P.audience("https://fcm.googleapis.com/fcm/send/abc:def") == "https://fcm.googleapis.com")
ck("vapid: subject is the home's https address", P.subject_for("https://riley.example.net:8443/x") == "https://riley.example.net:8443")
ck("vapid: local, .local, IP and http addresses are skipped",
   P.subject_for("http://home.example.net", "https://localhost:8123", "https://192.168.1.5", "https://ha.local",
                 "https://[::1]") == "mailto:xenia@localhost")
ck("vapid: the first good one of several wins", P.subject_for(None, "https://10.0.0.2", "https://a.example.org") == "https://a.example.org")
k2 = P.private_from(P.private_raw(key))
ck("vapid: the key survives being stored", P.public_raw(k2) == P.public_raw(key))

# ================================================================== 3. what a browser may hand us
for url, ok in (("https://fcm.googleapis.com/fcm/send/abc", True),
                ("https://web.push.apple.com/QGk1", True),
                ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
                ("https://wns2-db5p.notify.windows.com/w/?token=x", True),
                ("https://api.push.apple.com/x", True),
                ("http://fcm.googleapis.com/fcm/send/abc", False),
                ("https://fcm.googleapis.com.evil.example/x", False),
                ("https://evil.example/fcm.googleapis.com", False),
                ("https://192.168.1.50/api", False),
                ("https://127.0.0.1:8123/api/services", False),
                ("https://user:pw@fcm.googleapis.com/x", False),
                ("https://fcm.googleapis.com:8443/x", False),
                ("https://fcm.googleapis.com/x y", False),
                ("https://fcm.googleapis.com/" + "a" * 1100, False),
                ("", False), (None, False), (42, False)):
    ck(f"endpoint: {str(url)[:50]} -> {'ok' if ok else 'refused'}", P.endpoint_ok(url) is ok)
ck("endpoint: a dev prefix is allowed only when given", P.endpoint_ok("http://127.0.0.1:18999/p/1", ("http://127.0.0.1:18999/",))
   and not P.endpoint_ok("http://127.0.0.1:18999/p/1"))

good_sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": P.b64u(phone_pub), "auth": P.b64u(auth)}}
ck("subscription: a browser's toJSON() is taken", P.clean_subscription(good_sub)["p256dh"] == P.b64u(phone_pub))
for bad, why in (({**good_sub, "keys": {"p256dh": P.b64u(phone_pub[:64]), "auth": P.b64u(auth)}}, "short key"),
                 ({**good_sub, "keys": {"p256dh": P.b64u(b"\x04" + b"\x01" * 64), "auth": P.b64u(auth)}}, "not on the curve"),
                 ({**good_sub, "keys": {"p256dh": P.b64u(phone_pub), "auth": P.b64u(auth[:8])}}, "short auth"),
                 ({**good_sub, "keys": {"p256dh": "!!", "auth": P.b64u(auth)}}, "not base64url"),
                 ({**good_sub, "endpoint": "https://evil.example/x"}, "unknown service"),
                 ({"endpoint": good_sub["endpoint"]}, "no keys"), ("x", "not an object")):
    ck(f"subscription: refused ({why})", refused(lambda b=bad: P.clean_subscription(b), "push_bad"))


# ================================================================== 4. who may subscribe
def share(ents=None, **kw):
    s = G.Share(id=G.new_id(), label=kw.pop("label", "Visit from Riley"), kind=G.KIND_ANY,
                entities=ents or [G.Scoped("camera.front_door", "watch"), G.Scoped("cover.garage", "view"),
                                  G.Scoped("lock.front", "control"), G.Scoped("sensor.temp", "view"),
                                  G.Scoped("alarm_control_panel.home", "view"), G.Scoped("binary_sensor.window", "view")],
                secret_sha256=G.hash_secret("k"), created=G.now(), **kw)
    return s


def sub(n):
    return {"endpoint": f"https://fcm.googleapis.com/fcm/send/{n}", "p256dh": P.b64u(phone_pub), "auth": P.b64u(auth)}


open_s = share()
ck("who: a code-less share lets the device subscribe", P.may_subscribe(open_s, None) is None)
pub = share(public=True)
ck("who: never on a public link", refused(lambda: P.may_subscribe(pub, None), "no_push"))
auth_s = share(auth=True)
sam = G.add_person(auth_s, "Sam")
jordan = G.add_person(auth_s, "Jordan")
ck("who: a share with codes needs the person", refused(lambda: P.may_subscribe(auth_s, None), "push_sign_in"))
ck("who: a signed-in person may", P.may_subscribe(auth_s, sam) is None)
tok_sam, _ = G.sign_in(auth_s, sam.code)
tok_jordan, _ = G.sign_in(auth_s, jordan.code)
hs, hj = G.hash_session(tok_sam), G.hash_session(tok_jordan)

# ================================================================== 5. the book: caps, replace, sweep
bk = P.Book()
r1, new1 = bk.add(auth_s, sam, hs, sub("sam1"))
r1b, new1b = bk.add(auth_s, sam, hs, {**sub("sam1"), "auth": P.b64u(os.urandom(16))})
ck("book: the same browser again replaces, not adds", new1 and not new1b and r1b is r1 and len(bk.of_share(auth_s.id)) == 1)
for i in range(2, 7):
    bk.add(auth_s, sam, hs, sub(f"sam{i}"))
ck(f"caps: one person keeps at most {P.PER_PERSON} devices per share (oldest goes)",
   len([r for r in bk.of_share(auth_s.id) if r["person"] == sam.id]) == P.PER_PERSON and bk.find(auth_s.id, sub("sam1")["endpoint"]) is None)
bk.add(auth_s, jordan, hj, sub("jordan1"))
ck("book: the owner sees devices per person, no addresses",
   sorted((d["who"], d["devices"]) for d in bk.devices(auth_s)) == [("Jordan", 1), ("Sam", P.PER_PERSON)]
   and "endpoint" not in json.dumps(bk.devices(auth_s)))

cap_s = share()
cb = P.Book()
for i in range(P.PER_SHARE):
    cb.add(cap_s, None, None, sub(f"c{i}"))
ck(f"caps: at most {P.PER_SHARE} devices per share", refused(lambda: cb.add(cap_s, None, None, sub("one-more")), "push_full"))
ck("caps: a known device may still refresh at the cap", cb.add(cap_s, None, None, sub("c0"))[1] is False)
hb = P.Book()
shares_h = [share() for _ in range(P.PER_HOME // P.PER_SHARE + 1)]
n = 0
for s_ in shares_h:
    for i in range(P.PER_SHARE):
        if n >= P.PER_HOME:
            break
        hb.add(s_, None, None, sub(f"h{n}"))
        n += 1
ck(f"caps: at most {P.PER_HOME} devices per home", refused(lambda: hb.add(shares_h[-1], None, None, sub("over")), "push_full"))
ab = P.Book()
for i in range(P.PER_SHARE):
    ab.add(cap_s, None, None, sub(f"a{i}"), src="203.0.113.9")
ck(f"caps: without sign-in, one address keeps at most {P.PER_PERSON} devices (oldest goes); the share has room for others",
   len(ab.of_share(cap_s.id)) == P.PER_PERSON and ab.add(cap_s, None, None, sub("other"), src="198.51.100.4")[1])

ck("book: removing needs this share's own browser address",
   bk.remove(open_s.id, sub("jordan1")["endpoint"]) is None and bk.remove(auth_s.id, sub("jordan1")["endpoint"]) is not None)
bk.add(auth_s, jordan, hj, sub("jordan1"))

t0 = G.now()
shares = {auth_s.id: auth_s, open_s.id: open_s}
ob = P.Book()
o1, _ = ob.add(open_s, None, None, sub("o1"))
ck("keep: a code-less device stays while the share is on", P.why_drop(open_s, o1) is None)
ck("keep: a signed-in device stays", P.why_drop(auth_s, r1b if r1b["id"] in bk.subs else next(iter(bk.subs.values()))) is None)

# signed out
G.sign_out(auth_s, tok_jordan)
gone = bk.sweep(shares)
ck("drop: signing out ends that device's notifications",
   [(r["person"], w) for r, w in gone] == [(jordan.id, "signed_out")])
# person removed
G.remove_person(auth_s, sam.id)
gone = bk.sweep(shares)
ck("drop: removing a person ends all their devices",
   len(gone) == P.PER_PERSON and all(w == "person_removed" for _, w in gone) and not bk.of_share(auth_s.id))
# 1.0.2: a new link ends what was turned on under the old one, with or without codes
nl = share()
nb = P.Book()
n1, _ = nb.add(nl, None, None, sub("nl1"))
ck("new link: a subscription carries a tag of its link, never the secret or its hash",
   n1.get("link") == P.link_tag(nl) and nl.secret_sha256 not in json.dumps(n1))
ck("new link: kept while the share is on its own link", nb.sweep({nl.id: nl}) == [])
G.new_link(nl)
ck("new link: New link ends a code-less device's notifications",
   [w for _, w in nb.sweep({nl.id: nl})] == ["new_link"] and not nb.of_share(nl.id))
n2, _ = nb.add(nl, None, None, sub("nl2"))
ck("new link: a phone that turns them on again on the new link is kept", nb.sweep({nl.id: nl}) == [])
old_rec = dict(n2)
old_rec.pop("link")
ck("new link: a subscription from 1.0.1 (no tag) is not dropped by itself", P.why_drop(nl, old_rec) is None)
na = share(auth=True)
pna = G.add_person(na, "Robin", "12345678")
tna, _ = G.sign_in(na, "12345678")
nab = P.Book()
nab.add(na, pna, G.hash_session(tna), sub("na1"))
G.new_link(na)
ck("new link: a signed-in device's notifications end too",
   [w for _, w in nab.sweep({na.id: na})] in (["new_link"], ["signed_out"]) and not nab.of_share(na.id))

# share asks for codes later
ob2 = P.Book()
s2 = share()
ob2.add(s2, None, None, sub("x"))
s2.auth = True
ck("drop: a code-less device ends when the share starts asking for codes", ob2.sweep({s2.id: s2})[0][1] == "sign_in")
# public later
s3 = share()
ob3 = P.Book()
ob3.add(s3, None, None, sub("x"))
s3.public = True
ck("drop: making the link public ends them", ob3.sweep({s3.id: s3})[0][1] == "public")
# revoked, expired, deleted
for what in ("revoked", "expired", "deleted"):
    s4 = share()
    b4 = P.Book()
    b4.add(s4, None, None, sub("x"))
    b4.rules[s4.id] = [{"id": "abcd", "entity_id": "cover.garage", "when": "open", "after": 0, "text": None}]
    if what == "revoked":
        s4.revoked = t0
        out4 = b4.sweep({s4.id: s4})
    elif what == "expired":
        s4.until = t0 - 1
        out4 = b4.sweep({s4.id: s4})
    else:
        out4 = b4.sweep({})
    ck(f"drop: a share {what} takes its devices with it", [w for _, w in out4] == [what] and not b4.subs)
    if what == "deleted":
        ck("drop: a removed share's alerts go too", s4.id not in b4.rules)
# holds
s5 = share()
b5 = P.Book()
r5, _ = b5.add(s5, None, None, sub("x"))
ck("hold: a paused share keeps its devices and tells nobody",
   not b5.sweep({s5.id: s5}) and b5.targets(s5, paused=True) == [] and b5.targets(s5) == [r5])
s5.valid_from = t0 + 3600
ck("hold: not open yet keeps them, tells nobody", not b5.sweep({s5.id: s5}) and b5.targets(s5) == [])
s5.valid_from = None
s5.max_uses, s5.uses = 3, 3
ck("opens used up: the phone opened already and a tap reopens without counting, so it is still told",
   not b5.sweep({s5.id: s5}) and b5.targets(s5) == [r5])
# resume: a tapped notification reopens the page on the same phone without counting an open
ck("resume: the phone's own subscription secret lets it back in", P.may_resume(s5, r5, r5["auth"], None, None))
ck("resume: with padding too", P.may_resume(s5, r5, r5["auth"] + "==", None, None))
ck("resume: a wrong secret does not", not P.may_resume(s5, r5, P.b64u(os.urandom(16)), None, None))
ck("resume: no subscription, no resume", not P.may_resume(s5, None, r5["auth"], None, None))
ck("resume: no secret, no resume", not P.may_resume(s5, r5, None, None, None) and not P.may_resume(s5, r5, "", None, None))
s5.revoked = G.now()
ck("resume: a share turned off does not", not P.may_resume(s5, r5, r5["auth"], None, None))
s5.revoked = None
s5.max_uses = None
s7 = share(auth=True)
sam7 = G.add_person(s7, "Sam")
jordan7 = G.add_person(s7, "Jordan")
tk7, _ = G.sign_in(s7, sam7.code)
b7 = P.Book()
r7, _ = b7.add(s7, sam7, G.hash_session(tk7), sub("r7"))
ck("resume: with codes, the same person and sign-in", P.may_resume(s7, r7, r7["auth"], sam7, G.hash_session(tk7)))
tk7b, _ = G.sign_in(s7, sam7.code)
ck("resume: with codes, another sign-in of the same person does not",
   not P.may_resume(s7, r7, r7["auth"], sam7, G.hash_session(tk7b)))
ck("resume: with codes, another person does not", not P.may_resume(s7, r7, r7["auth"], jordan7, G.hash_session(tk7)))
ck("resume: with codes, no person does not", not P.may_resume(s7, r7, r7["auth"], None, None))
s6 = share(auth=True)
riley = G.add_person(s6, "Riley")
riley.windows = [{"days": ["mon"], "from": "09:00", "to": "10:00"}]
tk, _ = G.sign_in(s6, riley.code)
b6 = P.Book()
b6.add(s6, riley, G.hash_session(tk), sub("x"))
monday_930 = 1_796_635_800.0      # 2026-12-07 09:30 UTC, a Monday
tuesday = monday_930 + 86400
ck("hold: outside their hours a person is not told, and keeps the device",
   len(b6.targets(s6, t=monday_930, zone="UTC")) == 1 and b6.targets(s6, t=tuesday, zone="UTC") == []
   and not b6.sweep({s6.id: s6}, t=tuesday))

# ================================================================== 6. limits and coalescing
gap = P.Gap()
ck("ring: the first press of a door goes out", gap.allow("s\x00camera.front_door", t=1000))
ck("ring: presses within 30 s of it are one notification",
   not gap.allow("s\x00camera.front_door", t=1010) and not gap.allow("s\x00camera.front_door", t=1029.9))
ck("ring: after 30 s it rings again", gap.allow("s\x00camera.front_door", t=1030.5))
ck("ring: another door is not held back", gap.allow("s\x00camera.back_door", t=1011))
rl = G.RateLimiter()
ok_n = sum(rl.allow("s1", "*", P.EVENTS_PER_SHARE_MIN, t=2000 + i) for i in range(P.EVENTS_PER_SHARE_MIN + 5))
ck(f"caps: {P.EVENTS_PER_SHARE_MIN} notifications per share per minute", ok_n == P.EVENTS_PER_SHARE_MIN)
ck("caps: the next minute is open again", rl.allow("s1", "*", P.EVENTS_PER_SHARE_MIN, t=2061))
ck("caps: the home-wide delivery and subscribe caps are set",
   P.SENDS_PER_HOME_MIN >= P.PER_SHARE and 0 < P.SUBSCRIBES_PER_SHARE_MIN <= 20)

# ================================================================== 7. "Your access ends in 1 hour"
s7 = share(until=t0 + 2 * 3600)
b7 = P.Book()
b7.add(s7, None, None, sub("x"))
ck("ends: nothing two hours before", b7.due_ends({s7.id: s7}, t=t0) == [])
ck("ends: due within the last hour", b7.due_ends({s7.id: s7}, t=t0 + 3600 + 30) == [s7])
b7.warned[s7.id] = s7.until
ck("ends: told once", b7.due_ends({s7.id: s7}, t=t0 + 3600 + 90) == [])
s7.until = t0 + 3 * 3600
ck("ends: a new end date is told again", b7.due_ends({s7.id: s7}, t=t0 + 2 * 3600 + 60) == [s7])
s8 = share()
b8 = P.Book()
b8.add(s8, None, None, sub("x"))
ck("ends: a share without an end never says it", b8.due_ends({s8.id: s8}, t=t0) == [])
s9 = share(until=t0 + 600)
ck("ends: a share without devices is skipped", P.Book().due_ends({s9.id: s9}, t=t0) == [])
m = P.ends_message(s7, t=s7.until - 3600)
ck("ends: says 'in 1 hour'", m["body"] == "Your access ends in 1 hour." and m["kind"] == "ends")
ck("ends: a later start says the minutes left", P.ends_message(s7, t=s7.until - 1200)["body"] == "Your access ends in 20 minutes.")

# ================================================================== 8. the owner's alerts
ck("alerts: conditions per kind of device",
   P.conditions_for("cover.garage") == ["open"] and P.conditions_for("lock.front") == ["unlock"]
   and P.conditions_for("light.porch") == ["on", "off"] and P.conditions_for("binary_sensor.window") == ["on", "off", "open"]
   and P.conditions_for("alarm_control_panel.home") == ["alarm"] and P.conditions_for("sensor.temp") == []
   and P.conditions_for("camera.front_door") == [])
ck("alerts: a cover opening fires once (closed -> opening), not again at open",
   P.fires("open", "cover", "closed", "opening") and not P.fires("open", "cover", "opening", "open"))
ck("alerts: a window sensor opens off -> on", P.fires("open", "binary_sensor", "off", "on"))
ck("alerts: unlock fires locked -> unlocked, not unlocking -> unlocked twice",
   P.fires("unlock", "lock", "locked", "unlocked") and not P.fires("unlock", "lock", "unlocked", "open"))
ck("alerts: alarm triggered", P.fires("alarm", "alarm_control_panel", "armed_away", "triggered")
   and not P.fires("alarm", "alarm_control_panel", "triggered", "triggered"))
ck("alerts: turns on / off", P.fires("on", "switch", "off", "on") and P.fires("off", "light", "on", "off")
   and not P.fires("on", "switch", "on", "on"))
ck("alerts: coming back from unavailable or a restart never fires",
   not P.fires("on", "switch", "unavailable", "on") and not P.fires("open", "cover", None, "open")
   and not P.fires("on", "switch", "unknown", "on") and not P.fires("off", "switch", "on", "unavailable"))
ck("alerts: 'still open' holds while open or opening", P.holds("open", "cover", "open") and not P.holds("open", "cover", "closing"))
s10 = share()
rules = P.clean_rules([{"entity_id": "cover.garage", "when": "open", "after": 900, "text": "  Garage   left open "},
                       {"entity_id": "lock.front", "when": "unlock"},
                       {"entity_id": "lock.front", "when": "unlock"},
                       {"entity_id": "alarm_control_panel.home", "when": "alarm", "after": 300}], s10)
ck("alerts: cleaned, duplicates dropped, text tidied",
   len(rules) == 3 and rules[0]["text"] == "Garage left open" and rules[0]["after"] == 900 and rules[1]["text"] is None)
ck("alerts: an alarm is told right away", rules[2]["after"] == 0)
ck("alerts: only devices in the share",
   raises(lambda: P.clean_rules([{"entity_id": "lock.back", "when": "unlock"}], s10)))
ck("alerts: the condition must fit the device",
   raises(lambda: P.clean_rules([{"entity_id": "lock.front", "when": "open"}], s10))
   and raises(lambda: P.clean_rules([{"entity_id": "sensor.temp", "when": "on"}], s10)))
ck("alerts: 'after' is one of the choices", raises(lambda: P.clean_rules([{"entity_id": "lock.front", "when": "unlock", "after": 7}], s10)))
ck(f"alerts: at most {P.MAX_RULES} per share",
   raises(lambda: P.clean_rules([{"entity_id": "lock.front", "when": "unlock"}] * (P.MAX_RULES + 1), s10)))
ck("alerts: not a list is refused", raises(lambda: P.clean_rules("x", s10)))
ck("alerts: default words",
   P.alert_text({"when": "open", "after": 0}, "Garage door") == "Garage door opened"
   and P.alert_text({"when": "open", "after": 900}, "Garage door") == "Garage door: still open after 15 minutes"
   and P.alert_text({"when": "unlock", "after": 3600}, "Front door") == "Front door: still unlocked after 1 hour"
   and P.alert_text({"when": "alarm", "after": 0}, "House") == "House: alarm triggered")
ck("alerts: the owner's words win", P.alert_text({"when": "open", "after": 900, "text": "Garage left open"}, "x") == "Garage left open")
ck("alerts: a name that is an entity id is never shown", P.alert_text({"when": "on", "after": 0}, "switch.pump") == "A device turned on")

# ================================================================== 9. text rules
ck("text: short", raises(lambda: P.clean_text("x" * (P.MAX_TEXT + 1))) and P.clean_text("x" * P.MAX_TEXT) == "x" * P.MAX_TEXT)
ck("text: no entity ids in the owner's words", raises(lambda: P.clean_text("Check cover.garage now")))
ck("text: line breaks, control and direction characters become spaces",
   P.clean_text("Garage\nleft\x00open‮!") == "Garage left open !")
ck("text: empty means the default", P.clean_text("   ") is None and P.clean_text(None) is None)
ck("text: not words is refused", raises(lambda: P.clean_text(5)))
long_label = share(label="L" * 100)
mm = P.message(long_label, "test", "B" * 300)
ck("text: title is the share's label, cut short; body cut short",
   len(mm["title"]) == P.MAX_TITLE and mm["title"].startswith("LLL") and len(mm["body"]) == P.MAX_BODY)
rm = P.ring_message(open_s, "camera.front_door")
blob = json.dumps(rm)
ck("ring: the notification names no entity id", "camera." not in blob and "front_door" not in blob)
ck("ring: title is the label, body plain", rm["title"] == "Visit from Riley" and rm["body"] == "Someone is at the door.")
ck("ring: tapping opens this share's page with the camera's reference",
   rm["url"] == f"/scifx-share/{open_s.id}?xn=ring&c={P.cam_ref(open_s.id, 'camera.front_door')}")
ck("ring: one tag per door, so a new press replaces the last", rm["tag"] == "ring-" + P.cam_ref(open_s.id, "camera.front_door"))
ck("ring: the camera reference differs per share", P.cam_ref("s-1", "camera.x") != P.cam_ref("s-2", "camera.x"))
ck("ring: the reference is the page's own sha256 (same recipe as push.js)",
   P.cam_ref("s-abc", "camera.front_door") == hashlib.sha256("scifx/push-cam/1\x00s-abc\x00camera.front_door".encode()).hexdigest()[:16])
ck("ring: messages stay well under one record", len(P.encode(P.message(long_label, "alert", "é" * 300))) < 1000)
ck("ttl: a ring is stale after 2 minutes; urgency high", P.TTL["ring"] == 120 and P.URGENCY["ring"] == "high")

# ================================================================== 10. the home-screen app
mf = P.manifest(open_s)
ck("manifest: no start_url, so the page's own address (with #k=) is kept", "start_url" not in mf)
ck("manifest: one app per share (id and scope are the share page)",
   mf["id"] == f"/scifx-share/{open_s.id}" and mf["scope"] == mf["id"] and mf["display"] == "standalone")
ck("manifest: named after the share", mf["name"] == "Visit from Riley")
sec = os.urandom(32)
ck("manifest: its address tag differs per share and per home",
   P.manifest_tag(sec, "s-1") != P.manifest_tag(sec, "s-2") and P.manifest_tag(sec, "s-1") != P.manifest_tag(os.urandom(32), "s-1"))
ck("manifest: the tag is not the share's secret", P.manifest_tag(sec, "s-1") not in json.dumps(mf))

# ================================================================== 11. storage shape
bk2 = P.Book.from_dict(json.loads(json.dumps(b5.to_dict())))
ck("store: the book survives a write and a read", list(bk2.subs) == list(b5.subs))
ck("store: a broken row is skipped", not P.Book.from_dict({"subs": [{"x": 1}, "y"]}).subs)

# ================================================================== 12. the seams are marked
for f, mark in (("__init__.py", "# push-seam"), ("intercom.py", "# push-seam"),
                ("www/share.js", "// push-seam"), ("www/panel.js", "// push-seam"),
                ("www/intercom.js", "// push-seam"), ("www/share.html", "push-seam")):
    with open(os.path.join(PKG, f), encoding="utf-8") as fh:
        txt = fh.read()
    ck(f"seam: {f} marks its notification lines", mark in txt)
with open(os.path.join(PKG, "www", "share.js"), encoding="utf-8") as fh:
    sjs = fh.read()
ck("seam: share.js asks push.js to resume before counting an open",
   sjs.index("XeniaPush.resume") < sjs.index("'/state?open=1'"))
with open(os.path.join(PKG, "http.py"), encoding="utf-8") as fh:
    hsrc = fh.read()
csp = hsrc[hsrc.index('"Content-Security-Policy": "default-src'):hsrc.index("frame-ancestors 'none'")]
ck("csp: the page names its own service worker and manifest, and nothing more",
   "worker-src 'self'; manifest-src 'self'" in csp and "media-src" not in csp and "unsafe-eval" not in csp
   and "script-src" not in csp and "*" not in csp)
with open(os.path.join(PKG, "www", "sw.js"), encoding="utf-8") as fh:
    swjs = fh.read()
ck("sw: a page opened from a notification says so (xn), and an open page is focused instead",
   "searchParams.set('xn'" in swjs and "c.focus()" in swjs)
for f in ("www/sw.js", "www/push.js", "www/push_panel.js"):
    with open(os.path.join(PKG, f), encoding="utf-8") as fh:
        js = fh.read()
    ck(f"page: {f} never writes HTML from text", "innerHTML" not in js and "insertAdjacentHTML" not in js)
with open(os.path.join(PKG, "push.py"), encoding="utf-8") as fh:
    src = fh.read()
ck("logs: no endpoint is written to the history or the log",
   "endpoint=" not in src.replace('"endpoint": sub["endpoint"]', "") and "%s answered" in src and "hostname" in src)
ck("vapid: the contact is the owner's external address, never a request's Origin",
   'headers.get("Origin")' not in src and "subject_for(ext)" in src and "p.site =" not in src)

import re as _re
ck("history: no line uses `n` (the chained history numbers its lines with it)",
   not _re.search(r"st\.log\([^)]*\bn=", src))

bad = [n for n, ok in results if not ok]
print(f"{len(results) - len(bad)}/{len(results)} push checks passed")
sys.exit(1 if bad else 0)
