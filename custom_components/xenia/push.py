"""Xenia notifications: web push to the phones that hold a share.

A holder taps "Notify me" on the share page. The browser makes a push
subscription (an address at Apple, Google, Mozilla or Microsoft, and two keys)
and the page hands it to the home under that share, and under the person when
the share signs people in. The home then sends, encrypted end to end (RFC 8291,
aes128gcm) and signed with this home's own VAPID key (RFC 8292):

- a doorbell press, to shares that may watch that door's camera live (the ring
  that intercom.py detects; `ring()` below is called from there);
- the owner's alerts for a share: a device in the share turns on, turns off,
  opens, unlocks or its alarm goes off, optionally only when it stays that way;
- "Your access ends in 1 hour" when the share has an end.

    POST /api/scifx-share/<id>/push   {"op": "info" | "on" | "off" | "resume", ...}
    GET  /scifx-share/<id>/app.webmanifest?m=<tag>   the home-screen app of this share
    GET  /xenia-push/sw.js                           the service worker (scope: one share page)
    GET  /xenia-push/icon-<n>.png

The rules:

- Never on a public link. With sign-in codes, a subscription belongs to the
  person and the device session it was made under; signing out, being removed
  or the share asking for codes later ends it. Without codes, it belongs to the
  device and the share.
- Subscriptions live in `.storage/xenia.push`, next to the VAPID private key:
  never in the .scifx folder, its export or the history. Other holders never see
  them; the owner sees how many devices, per person.
- They are deleted when the share is turned off, removed or ends, when the
  person is removed or signed out, when the push service says the address is
  gone (404/410), or when the holder taps "Stop notifications". A paused share
  (after a restore) keeps them and sends nothing until the owner confirms it; so
  does a share outside its time, or a person outside their hours.
- Caps: devices per person, per share and per home; notifications per share
  and deliveries per home per minute; one ring per door per 30 s.
- Text is short, plain and made here: the share's label as the title, a
  sentence as the body. No pictures, no entity ids. The push service sees that
  something was sent, when, and its padded size; never what.
- Sends run as background tasks. A failure never blocks anything else.

The top of this file is pure (no Home Assistant imports) so tools/check_push.py
can test it offline.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import grant as G

_LOGGER = logging.getLogger(__name__)

# ------------------------------------------------------------------ limits
PER_PERSON = 5            # devices one person may have notified on one share
PER_SHARE = 20            # devices per share
PER_HOME = 200            # devices on the whole home
EVENTS_PER_SHARE_MIN = 10     # notifications per share per minute (each goes to all its devices)
SENDS_PER_HOME_MIN = 120      # deliveries to push services per minute, whole home
SUBSCRIBES_PER_SHARE_MIN = 10  # "Notify me" taps per share per minute
RING_GAP_S = 30           # one ring per door (per share) in this many seconds
ENDS_BEFORE_S = 3600      # "Your access ends in 1 hour"
MAX_RULES = 10            # owner alerts per share
AFTERS = (0, 300, 900, 3600)  # "right away", 5 min, 15 min, 1 hour
MAX_TEXT = 80
MAX_TITLE = 60
MAX_BODY = 140
MAX_ENDPOINT = 1024
FAILS_TO_DROP = 10        # this many failures in a row, none good for a week: dropped
SEND_TIMEOUT_S = 10
PAD_TO = 256              # plaintext is padded to a multiple of this, so its size says little
JWT_LIFE_S = 3600
JWT_REUSE_S = 1200

TTL = {"ring": 120, "alert": 3600, "ends": 1800, "test": 600}
URGENCY = {"ring": "high", "alert": "high", "ends": "normal", "test": "normal"}

# Push services a holder's browser may hand us. Anything else is refused, so a
# link holder can never make the home send requests into its own network.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "web.push.apple.com",
              "updates.push.services.mozilla.com")
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com")
DEV_ENV = "XENIA_PUSH_DEV_ENDPOINTS"   # dev only: extra endpoint prefixes (a local fake push service)

SAYS = {
    "no_push": "Notifications are not available on a public link.",
    "push_full": "This share has as many devices with notifications as it can hold.",
    "push_bad": "This browser's notification address was not accepted.",
    "push_sign_in": "Sign in with your code to turn on notifications.",
}


def refused(code: str, http: int = 403) -> G.Refused:
    return G.Refused(code, http, SAYS.get(code))


# ------------------------------------------------------------------ base64url
def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def unb64u(s: str) -> bytes:
    if not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9_\-]*={0,2}", s):
        raise ValueError("not base64url")
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ------------------------------------------------------------------ keys
CURVE = ec.SECP256R1()


def new_private() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(CURVE)


def private_from(raw: bytes) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(raw, "big"), CURVE)


def private_raw(k: ec.EllipticCurvePrivateKey) -> bytes:
    return k.private_numbers().private_value.to_bytes(32, "big")


def public_raw(k: Any) -> bytes:
    pub = k.public_key() if hasattr(k, "public_key") else k
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_from(raw: bytes) -> ec.EllipticCurvePublicKey:
    return ec.EllipticCurvePublicKey.from_encoded_point(CURVE, raw)


# ------------------------------------------------------------------ VAPID (RFC 8292)
def audience(endpoint: str) -> str:
    u = urlsplit(endpoint)
    return f"{u.scheme}://{u.netloc}"


def vapid_jwt(key: ec.EllipticCurvePrivateKey, aud: str, sub: str, t: Optional[float] = None) -> str:
    t = time.time() if t is None else t
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps({"aud": aud, "exp": int(t) + JWT_LIFE_S, "sub": sub}, separators=(",", ":")).encode())
    signing = f"{head}.{body}".encode()
    r, s = decode_dss_signature(key.sign(signing, ec.ECDSA(hashes.SHA256())))
    return f"{head}.{body}." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def vapid_header(key: ec.EllipticCurvePrivateKey, token: str) -> str:
    return f"vapid t={token}, k={b64u(public_raw(key))}"


def subject_for(*candidates: Optional[str]) -> str:
    """The VAPID contact: the home's own https address. Never a person's e-mail.
    A local or bare-IP address is skipped (Apple refuses those)."""
    for c in candidates:
        if not c:
            continue
        u = urlsplit(c)
        host = (u.hostname or "").lower()
        if u.scheme != "https" or not host or host == "localhost" or host.endswith(".local") \
                or re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
            continue
        return f"https://{u.netloc}"
    return "mailto:xenia@localhost"   # only reached without any https address: a dev box


# ------------------------------------------------------------------ RFC 8291 (aes128gcm)
def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(plain: bytes, ua_public: bytes, auth_secret: bytes, as_private: Optional[ec.EllipticCurvePrivateKey] = None,
            salt: Optional[bytes] = None, rs: int = 4096, pad_to: int = 0) -> bytes:
    """One aes128gcm record for this subscription (RFC 8291 section 3.4, RFC 8188).
    `as_private` and `salt` are fresh each time; given only by the test vector."""
    as_private = as_private or new_private()
    salt = salt or secrets.token_bytes(16)
    as_public = public_raw(as_private)
    ecdh = as_private.exchange(ec.ECDH(), public_from(ua_public))
    prk_key = _hmac(auth_secret, ecdh)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    padded = plain + b"\x02"
    if pad_to:
        padded += b"\x00" * ((-len(padded)) % pad_to)
    if len(padded) + 16 > rs:
        raise ValueError("payload too large for one record")
    head = salt + struct.pack("!I", rs) + bytes([len(as_public)]) + as_public
    return head + AESGCM(cek).encrypt(nonce, padded, None)


# ------------------------------------------------------------------ subscriptions from a browser
def endpoint_ok(endpoint: Any, dev_prefixes: tuple = ()) -> bool:
    if not isinstance(endpoint, str) or not endpoint or len(endpoint) > MAX_ENDPOINT:
        return False
    if any(c in endpoint for c in "\r\n\x00 "):
        return False
    if any(endpoint.startswith(p) for p in dev_prefixes if p):
        return True
    try:
        u = urlsplit(endpoint)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.username or u.password or (u.port not in (None, 443)):
        return False
    return host in PUSH_HOSTS or any(host.endswith(s) for s in PUSH_SUFFIXES)


def clean_subscription(raw: Any, dev_prefixes: tuple = ()) -> dict:
    """PushSubscription.toJSON() -> {endpoint, p256dh, auth}. Raises Refused("push_bad")."""
    if not isinstance(raw, dict):
        raise refused("push_bad", 400)
    endpoint = raw.get("endpoint")
    keys = raw.get("keys") if isinstance(raw.get("keys"), dict) else {}
    if not endpoint_ok(endpoint, dev_prefixes):
        raise refused("push_bad", 400)
    try:
        p256dh, auth = unb64u(keys.get("p256dh") or ""), unb64u(keys.get("auth") or "")
        if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) != 16:
            raise ValueError
        public_from(p256dh)                     # a point on the curve
    except (ValueError, TypeError):
        raise refused("push_bad", 400) from None
    return {"endpoint": endpoint, "p256dh": b64u(p256dh), "auth": b64u(auth)}


# ------------------------------------------------------------------ text
_ENTITY_ID = re.compile(r"\b[a-z][a-z0-9_]{1,30}\.[a-z0-9_]{2,}\b")
_CTRL = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]")


def plain(text: Any, limit: int) -> str:
    """One short line: no control characters, no line breaks, no direction tricks."""
    t = _CTRL.sub(" ", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


def clean_text(raw: Any) -> Optional[str]:
    """The owner's own words for an alert. Raises ValueError with a sentence."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("The text must be words.")
    t = plain(raw, 10_000)
    if not t:
        return None
    if len(t) > MAX_TEXT:
        raise ValueError(f"Keep the text under {MAX_TEXT} characters.")
    if _ENTITY_ID.search(t):
        raise ValueError("Write it in words: device ids are never shown in notifications.")
    return t


def name_for(name: Any) -> str:
    """A device's name as a holder sees it, never its entity id."""
    n = plain(name, 40)
    return "A device" if not n or _ENTITY_ID.fullmatch(n) else n


# ------------------------------------------------------------------ owner alerts
CONDITIONS = {
    "on": ("turns on", frozenset({"light", "switch", "fan", "input_boolean", "binary_sensor", "siren", "humidifier"})),
    "off": ("turns off", frozenset({"light", "switch", "fan", "input_boolean", "binary_sensor", "siren", "humidifier"})),
    "open": ("opens", frozenset({"cover", "valve", "binary_sensor"})),
    "unlock": ("unlocks", frozenset({"lock"})),
    "alarm": ("alarm triggered", frozenset({"alarm_control_panel"})),
}
_NOT_A_STATE = (None, "unavailable", "unknown")


def conditions_for(entity_id: str) -> list[str]:
    dom = G.domain_of(entity_id)
    return [k for k, (_say, doms) in CONDITIONS.items() if dom in doms]


def holds(when: str, domain: str, state: Optional[str]) -> bool:
    """Is the condition true in this state?"""
    if state in _NOT_A_STATE:
        return False
    if when == "on":
        return state == "on"
    if when == "off":
        return state == "off"
    if when == "open":
        return state == "on" if domain == "binary_sensor" else state in ("open", "opening")
    if when == "unlock":
        return state in ("unlocked", "open", "opening")
    if when == "alarm":
        return state == "triggered"
    return False


def fires(when: str, domain: str, old: Optional[str], new: Optional[str]) -> bool:
    """Did this change make the condition true? Coming back from unavailable never does."""
    if old in _NOT_A_STATE or new in _NOT_A_STATE:
        return False
    return holds(when, domain, new) and not holds(when, domain, old)


_DONE = {"on": "turned on", "off": "turned off", "open": "opened", "unlock": "unlocked", "alarm": "alarm triggered"}
_STILL = {"on": "still on", "off": "still off", "open": "still open", "unlock": "still unlocked",
          "alarm": "alarm still going"}


def _span(s: int) -> str:
    return "1 hour" if s == 3600 else f"{s // 60} minutes"


def alert_text(rule: dict, name: str) -> str:
    if rule.get("text"):
        return rule["text"]
    n = name_for(name)
    if rule.get("after"):
        return f"{n}: {_STILL[rule['when']]} after {_span(rule['after'])}"
    return f"{n}: {_DONE[rule['when']]}" if rule["when"] == "alarm" else f"{n} {_DONE[rule['when']]}"


def clean_rules(raw: Any, share: G.Share) -> list[dict]:
    """The owner's alerts for one share. Only devices in the share. Raises ValueError."""
    if not isinstance(raw, list):
        raise ValueError("Alerts must be a list.")
    if len(raw) > MAX_RULES:
        raise ValueError(f"A share can have at most {MAX_RULES} alerts.")
    scope = share.scope()
    out, seen = [], set()
    for r in raw:
        if not isinstance(r, dict):
            raise ValueError("Each alert needs a device and a condition.")
        eid, when = r.get("entity_id"), r.get("when")
        if not isinstance(eid, str) or eid not in scope:
            raise ValueError("An alert can only be about a device in this share.")
        if when not in conditions_for(eid):
            raise ValueError("That condition does not fit that device.")
        after = r.get("after") or 0
        if after not in AFTERS:
            raise ValueError("Pick when to tell: right away, after 5 or 15 minutes, or after 1 hour.")
        if when == "alarm" and after:
            after = 0
        key = (eid, when, after)
        if key in seen:
            continue
        seen.add(key)
        rid = r.get("id") if isinstance(r.get("id"), str) and re.fullmatch(r"[a-z0-9]{4,16}", r.get("id")) \
            else secrets.token_hex(4)
        out.append({"id": rid, "entity_id": eid, "when": when, "after": after, "text": clean_text(r.get("text"))})
    return out


# ------------------------------------------------------------------ what a notification carries
def cam_ref(share_id: str, entity_id: str) -> str:
    """Which camera to open, without naming it: the page computes the same from its own list."""
    return hashlib.sha256(("scifx/push-cam/1\x00" + share_id + "\x00" + entity_id).encode()).hexdigest()[:16]


def page_url(share_id: str, **q: str) -> str:
    from urllib.parse import quote, urlencode
    base = "/scifx-share/" + quote(share_id, safe="")
    return base + ("?" + urlencode(q) if q else "")


def message(share: G.Share, kind: str, body: str, url: Optional[str] = None, tag: Optional[str] = None,
            t: Optional[float] = None) -> dict:
    return {"v": 1, "kind": kind, "title": plain(share.label, MAX_TITLE) or "Xenia",
            "body": plain(body, MAX_BODY), "url": url or page_url(share.id),
            "tag": tag or f"{kind}-{share.id}", "at": G.iso(G.now() if t is None else t)}


def ring_message(share: G.Share, cam: str, t: Optional[float] = None) -> dict:
    ref = cam_ref(share.id, cam)
    return message(share, "ring", "Someone is at the door.", page_url(share.id, xn="ring", c=ref),
                   tag=f"ring-{ref}", t=t)


def ends_message(share: G.Share, t: Optional[float] = None) -> dict:
    t = G.now() if t is None else t
    left = max(0, int((share.until or t) - t))
    words = "in 1 hour" if left >= 50 * 60 else ("in 1 minute" if left < 90 else f"in {round(left / 60)} minutes")
    return message(share, "ends", f"Your access ends {words}.", t=t)


def encode(msg: dict) -> bytes:
    return json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode()


# ------------------------------------------------------------------ who may, and for how long
def may_subscribe(share: G.Share, person: Optional[G.Person]) -> None:
    """After the usual judging of the request (secret, window, session). Raises Refused."""
    if share.public:
        raise refused("no_push")
    if share.auth and person is None:
        raise refused("push_sign_in", 401)


def may_resume(share: G.Share, rec: Optional[dict], auth: Any, person: Optional[G.Person],
               session: Optional[str]) -> bool:
    """A page opened from a tapped notification, without this tab's pass: is it the
    phone that turned notifications on? It shows its subscription's `auth` secret
    (16 random bytes the browser made; only it and this home have them). With codes
    it must also be the same person and the same sign-in the subscription was made
    under. Then it is the holder that opened the share before, not a new open."""
    if rec is None or not isinstance(auth, str) or not auth or len(auth) > 64:
        return False
    if not hmac.compare_digest(str(rec.get("auth") or "").encode(), auth.rstrip("=").encode()):
        return False
    if why_drop(share, rec) is not None:
        return False
    if share.auth:
        return person is not None and rec.get("person") == person.id and bool(session) \
            and hmac.compare_digest(str(rec.get("session") or ""), session or "")
    return True


def link_tag(share: G.Share) -> str:
    """Which link a subscription was made on: a tag of the share's secret hash under a
    name of its own (the hash itself keys a home's connection, so it is never written here)."""
    return hashlib.sha256(b"xenia/push/link/1\x00" + share.secret_sha256.encode()).hexdigest()[:16]


def why_drop(share: Optional[G.Share], rec: dict, t: Optional[float] = None) -> Optional[str]:
    """None while this subscription may stay, else why it is deleted. Holding (a
    paused share, outside hours, not open yet, opens used up) is not a reason."""
    if share is None:
        return "deleted"
    st = share.status(t, opening=False)
    if st in ("revoked", "expired"):
        return st
    if rec.get("link") and not hmac.compare_digest(str(rec["link"]), link_tag(share)):
        return "new_link"           # made on the old link: a new link ends it, sign-in or not
    if share.public:
        return "public"
    if share.auth:
        if not rec.get("person"):
            return "sign_in"
        p = share.person(rec["person"])
        if p is None or p.removed is not None:
            return "person_removed"
        sess = share.sessions.get(rec.get("session") or "")
        if sess is None or sess.get("person") != rec["person"]:
            return "signed_out"
    return None


def may_send(share: G.Share, rec: dict, t: Optional[float] = None, paused: bool = False,
             zone: Optional[str] = None) -> bool:
    """Is this device told right now? (Assumes why_drop said keep.) A phone with
    notifications on has opened the share already, and tapping one reopens the page
    without counting another open (`resume`), so opens used up do not hold them."""
    if paused or share.status(t, opening=False) != "active":
        return False
    if share.auth:
        try:
            G.judge_windows(share.person(rec.get("person")), t, zone)
        except G.Refused:
            return False
    return True


@dataclass
class Book:
    """Every subscription of the home, and the owner's alerts. Pure: no I/O."""
    subs: dict = field(default_factory=dict)         # id -> rec
    rules: dict = field(default_factory=dict)        # share id -> [rule]
    warned: dict = field(default_factory=dict)       # share id -> the `until` it was warned for

    def of_share(self, share_id: str) -> list[dict]:
        return [r for r in self.subs.values() if r["share"] == share_id]

    def find(self, share_id: str, endpoint: str) -> Optional[dict]:
        return next((r for r in self.subs.values() if r["share"] == share_id and r["endpoint"] == endpoint), None)

    def add(self, share: G.Share, person: Optional[G.Person], session: Optional[str], sub: dict,
            t: Optional[float] = None, src: Optional[str] = None) -> tuple[dict, bool]:
        """(rec, new). The same browser again replaces its keys and owner. Caps are
        checked before anything changes; a person over their cap loses their oldest.
        Without a person (a share without sign-in), one address (`src`) is held to the
        same cap, so one link holder cannot take every slot of the share."""
        t = G.now() if t is None else t
        pid = person.id if person else None
        rec = self.find(share.id, sub["endpoint"])
        if rec is not None:
            rec.update(p256dh=sub["p256dh"], auth=sub["auth"], person=pid, session=session, created=t, fails=0,
                       link=link_tag(share))
            return rec, False
        if len(self.of_share(share.id)) >= PER_SHARE or len(self.subs) >= PER_HOME:
            raise refused("push_full", 409)
        if pid or src:
            mine = sorted((r for r in self.of_share(share.id) if (r.get("person") == pid if pid else
                                                                   not r.get("person") and r.get("src") == src)),
                          key=lambda r: r["created"])
            for old in mine[:max(0, len(mine) - PER_PERSON + 1)]:
                self.subs.pop(old["id"], None)
        rec = {"id": secrets.token_hex(8), "share": share.id, "person": pid, "session": session,
               "endpoint": sub["endpoint"], "p256dh": sub["p256dh"], "auth": sub["auth"],
               "created": t, "last_ok": None, "fails": 0, "link": link_tag(share)}
        if src and not pid:
            rec["src"] = src
        self.subs[rec["id"]] = rec
        return rec, True

    def remove(self, share_id: str, endpoint: str) -> Optional[dict]:
        rec = self.find(share_id, endpoint)
        if rec is not None:
            self.subs.pop(rec["id"], None)
        return rec

    def sweep(self, shares: dict, share_id: Optional[str] = None, t: Optional[float] = None) -> list[tuple[dict, str]]:
        """Delete what may no longer stay. Returns [(rec, why)]."""
        gone = []
        for rec in list(self.subs.values()):
            if share_id is not None and rec["share"] != share_id:
                continue
            why = why_drop(shares.get(rec["share"]), rec, t)
            if why:
                self.subs.pop(rec["id"], None)
                gone.append((rec, why))
        for sid in [s for s in self.rules if s not in shares]:
            self.rules.pop(sid, None)
        for sid in [s for s in self.warned if s not in shares]:
            self.warned.pop(sid, None)
        return gone

    def targets(self, share: G.Share, t: Optional[float] = None, paused: bool = False,
                zone: Optional[str] = None) -> list[dict]:
        return [r for r in self.of_share(share.id)
                if why_drop(share, r, t) is None and may_send(share, r, t, paused, zone)]

    def due_ends(self, shares: dict, t: Optional[float] = None) -> list[G.Share]:
        """Shares with devices whose end is within the hour and not yet warned for."""
        t = G.now() if t is None else t
        out = []
        for s in shares.values():
            if s.until is None or not self.of_share(s.id) or self.warned.get(s.id) == s.until:
                continue
            if 0 < s.until - t <= ENDS_BEFORE_S and s.status(t, opening=False) == "active":
                out.append(s)
        return out

    def devices(self, share: G.Share) -> list[dict]:
        """For the owner: how many devices, per person. Never an address."""
        n: dict = {}
        for r in self.of_share(share.id):
            n[r.get("person")] = n.get(r.get("person"), 0) + 1
        return [{"who": (share.person(pid).name if pid and share.person(pid) else None), "devices": k}
                for pid, k in n.items()]

    def to_dict(self) -> dict:
        return {"subs": list(self.subs.values()), "rules": self.rules, "warned": self.warned}

    @classmethod
    def from_dict(cls, d: dict) -> "Book":
        b = cls()
        for r in d.get("subs") or []:
            if isinstance(r, dict) and r.get("id") and r.get("endpoint"):
                b.subs[r["id"]] = r
        b.rules = {k: v for k, v in (d.get("rules") or {}).items() if isinstance(v, list)}
        b.warned = dict(d.get("warned") or {})
        return b


class Gap:
    """At most one per key in `gap` seconds (rings per door)."""

    def __init__(self, gap: float = RING_GAP_S) -> None:
        self.gap, self.last = gap, {}

    def allow(self, key: str, t: Optional[float] = None) -> bool:
        t = G.now() if t is None else t
        if t - self.last.get(key, -1e18) < self.gap:
            return False
        self.last[key] = t
        if len(self.last) > 2000:
            self.last = {k: v for k, v in self.last.items() if t - v < self.gap}
        return True


def manifest_tag(secret: bytes, share_id: str) -> str:
    return b64u(_hmac(secret, b"scifx/push-manifest/1\x00" + share_id.encode())[:16])


def manifest(share: G.Share) -> dict:
    """The home-screen app of one share. No start_url: the browser then uses the
    page's own address, #k= secret and all, which is the only thing that carries
    the share into an iPhone home-screen app."""
    base = page_url(share.id)
    return {"name": plain(share.label, 45) or "Xenia", "short_name": plain(share.label, 12) or "Xenia",
            "id": base, "scope": base, "display": "standalone",
            "background_color": "#f5f3ef", "theme_color": "#f5f3ef",
            "icons": [{"src": "/xenia-push/icon-256.png", "sizes": "256x256", "type": "image/png"},
                      {"src": "/xenia-push/icon-512.png", "sizes": "512x512", "type": "image/png"}]}


# ================================================================== Home Assistant
DATA = "push"
STORE_KEY = "xenia.push"
TICK_S = 60


class Push:
    """One per home: the book, the VAPID key, the senders and the watches."""

    def __init__(self, hass: Any, st: Any) -> None:
        self.hass, self.st = hass, st
        self.book = Book()
        self.key: Optional[ec.EllipticCurvePrivateKey] = None
        self.secret = b""
        self.site: Optional[str] = None          # no longer used (it came from a request); kept so an older file loads
        self.store: Any = None
        self.unsubs: list = []
        self.gap = Gap()
        self.events = G.RateLimiter()
        self.sends = G.RateLimiter()
        self.subscribes = G.RateLimiter()
        self.timers: dict = {}                   # (share, rule id) -> cancel
        self.jwts: dict = {}                     # audience -> (token, made)
        self.dev = tuple(p.strip() for p in (os.environ.get(DEV_ENV) or "").split(",") if p.strip())
        self.sent: list = []                     # recent results, for the tests: [(kind, share, status)]

    # ------------------------------------------------------------ store
    async def async_load(self) -> None:
        from homeassistant.helpers.storage import Store
        self.store = Store(self.hass, 1, STORE_KEY, private=True)
        d = await self.store.async_load() or {}
        self.book = Book.from_dict(d)
        # A subscription from before 1.0.2 has no link tag: it was made on the link the
        # share has now, so it gets that one (a new link made later ends it).
        for rec in self.book.subs.values():
            share = self.st.shares.get(rec.get("share")) if self.st is not None else None
            if not rec.get("link") and share is not None:
                rec["link"] = link_tag(share)
        self.site = d.get("site")
        # Key work (reading the key, or making one at first start) runs in the executor,
        # never on the event loop.
        try:
            self.key = await self.hass.async_add_executor_job(private_from, unb64u(d["vapid"]))
            self.secret = unb64u(d["secret"])
        except (KeyError, ValueError, TypeError):
            self.key, self.secret = await self.hass.async_add_executor_job(new_private), secrets.token_bytes(32)
            await self.store.async_save(self._data())
            _LOGGER.info("Xenia: made this home's notification key")

    def _data(self) -> dict:
        return {"vapid": b64u(private_raw(self.key)), "secret": b64u(self.secret), "site": self.site,
                **self.book.to_dict()}

    def save(self) -> None:
        if self.store is not None:
            self.store.async_delay_save(self._data, 1)

    # ------------------------------------------------------------ life
    def start(self) -> None:
        from datetime import timedelta
        from homeassistant.const import EVENT_STATE_CHANGED
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_time_interval
        self.unsubs.append(self.st.subscribe(callback(lambda sid: self._share_changed(sid))))
        self.unsubs.append(async_track_time_interval(self.hass, callback(lambda _n: self.tick()),
                                                     timedelta(seconds=TICK_S)))
        self.unsubs.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, callback(lambda ev: self._on_state(ev))))
        self.tick()

    def stop(self) -> None:
        for u in self.unsubs + list(self.timers.values()):
            try:
                u()
            except Exception:  # noqa: BLE001
                pass
        self.unsubs.clear()
        self.timers.clear()

    def _paused(self, share: G.Share) -> bool:
        from . import recovery as R
        return R.is_paused(share)

    def _zone(self) -> Optional[str]:
        return self.hass.config.time_zone

    # ------------------------------------------------------------ keeping the book right
    def _share_changed(self, sid: str) -> None:
        self.sweep(sid)
        share = self.st.shares.get(sid)
        if share is not None and sid in self.book.rules:
            try:
                kept = clean_rules(self.book.rules[sid], share)
            except ValueError:
                kept = [r for r in self.book.rules[sid] if r.get("entity_id") in share.scope()
                        and r.get("when") in conditions_for(r.get("entity_id"))]
            if kept != self.book.rules[sid]:
                self.book.rules[sid] = kept
                self.save()

    def sweep(self, sid: Optional[str] = None) -> int:
        gone = self.book.sweep(self.st.shares, sid)
        if not gone:
            return 0
        by: dict = {}
        for rec, why in gone:
            by.setdefault((rec["share"], why, rec.get("person")), []).append(rec)
        for (share_id, why, pid), recs in by.items():     # one line per person, with their id
            share = self.st.shares.get(share_id)
            p = share.person(pid) if share and pid else None
            self.st.log("push_off", share_id, why=why, devices=len(recs), who=p.name if p else None,
                        pid=pid if p else None)
        self.save()
        return len(gone)

    def tick(self) -> None:
        try:
            self.sweep()
            for share in self.book.due_ends(self.st.shares):
                self.book.warned[share.id] = share.until
                self.save()
                self.notify(share, ends_message(share))
        except Exception:  # noqa: BLE001 - a tick that fails tries again in a minute
            _LOGGER.exception("Xenia notifications: the minute check failed")

    # ------------------------------------------------------------ the doorbell (called from intercom.py)
    def ring(self, share: G.Share, cam: str) -> bool:
        if not self.book.of_share(share.id) or not self.gap.allow(share.id + "\x00" + cam):
            return False
        return self.notify(share, ring_message(share, cam))

    # ------------------------------------------------------------ owner alerts
    def _on_state(self, ev: Any) -> None:
        eid = ev.data.get("entity_id") or ""
        if not self.book.rules:
            return
        new, old = ev.data.get("new_state"), ev.data.get("old_state")
        ns, os_ = (new.state if new else None), (old.state if old else None)
        dom = G.domain_of(eid)
        for sid, rules in list(self.book.rules.items()):
            for rule in rules:
                if rule.get("entity_id") != eid:
                    continue
                key = (sid, rule["id"])
                if not holds(rule["when"], dom, ns) and key in self.timers:
                    self.timers.pop(key)()
                if not fires(rule["when"], dom, os_, ns):
                    continue
                if rule.get("after"):
                    self._later(sid, rule)
                else:
                    self._alert(sid, rule)

    def _later(self, sid: str, rule: dict) -> None:
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_call_later
        key = (sid, rule["id"])
        if key in self.timers:
            return

        @callback
        def due(_now: Any) -> None:
            self.timers.pop(key, None)
            s = self.hass.states.get(rule["entity_id"])
            if s is not None and holds(rule["when"], G.domain_of(rule["entity_id"]), s.state):
                self._alert(sid, rule)
        self.timers[key] = async_call_later(self.hass, rule["after"], due)

    def _alert(self, sid: str, rule: dict) -> bool:
        share = self.st.shares.get(sid)
        if share is None or rule["entity_id"] not in share.scope():
            return False
        from .http import _bound
        if rule["entity_id"] not in _bound(self.hass, share):
            return False
        sc = next((e for e in share.entities if e.entity_id == rule["entity_id"]), None)
        s = self.hass.states.get(rule["entity_id"])
        name = (sc.label if sc and sc.label else None) or (s.name if s is not None else None)
        return self.notify(share, message(share, "alert", alert_text(rule, name or ""), tag=f"alert-{rule['id']}"))

    # ------------------------------------------------------------ sending
    def notify(self, share: G.Share, msg: dict) -> bool:
        """Queue one notification to every device of this share that may have it now."""
        recs = self.book.targets(share, paused=self._paused(share), zone=self._zone())
        if not recs:
            return False
        if not self.events.allow(share.id, "*", EVENTS_PER_SHARE_MIN):
            self.st.log("push", share.id, kind=msg["kind"], devices=0, limited=len(recs))
            return False
        self.hass.async_create_background_task(self._send_all(share.id, msg, recs), "xenia push")
        return True

    async def _token(self, aud: str) -> str:
        tok, made = self.jwts.get(aud, (None, 0.0))
        if tok is None or time.time() - made > JWT_REUSE_S:
            from .ws import base_urls
            try:
                ext = base_urls(self.hass).get("external")
            except Exception:  # noqa: BLE001
                ext = None
            # Signing runs in the executor, never on the event loop.
            tok = await self.hass.async_add_executor_job(vapid_jwt, self.key, aud, subject_for(ext))
            self.jwts[aud] = (tok, time.time())
        return tok

    async def _send_all(self, share_id: str, msg: dict, recs: list) -> None:
        import asyncio
        kind = msg["kind"]
        plain_bytes = encode(msg)
        ok = failed = limited = 0
        results = []
        for rec in recs:
            if not self.sends.allow("home", "*", SENDS_PER_HOME_MIN):
                limited += 1
                continue
            results.append(self._deliver(rec, plain_bytes, kind))
        for res in await asyncio.gather(*results, return_exceptions=True):
            if res == "ok":
                ok += 1
            else:
                failed += 1
        self.st.log("push", share_id, kind=kind, devices=ok, failed=failed or None, limited=limited or None)
        self.save()

    async def _deliver(self, rec: dict, plain_bytes: bytes, kind: str) -> str:
        import aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        try:
            # A new key, the key exchange and the encryption, for each phone: in the executor,
            # never on the event loop.
            body = await self.hass.async_add_executor_job(
                _seal, plain_bytes, unb64u(rec["p256dh"]), unb64u(rec["auth"]))
            token = await self._token(audience(rec["endpoint"]))
            headers = {"TTL": str(TTL.get(kind, 600)), "Urgency": URGENCY.get(kind, "normal"),
                       "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                       "Authorization": vapid_header(self.key, token)}
            if kind == "ring":
                headers["Topic"] = "ring"
            session = async_get_clientsession(self.hass)
            async with session.post(rec["endpoint"], data=body, headers=headers, allow_redirects=False,
                                    timeout=aiohttp.ClientTimeout(total=SEND_TIMEOUT_S)) as r:
                status = r.status
        except Exception as exc:  # noqa: BLE001 - a push service that fails is counted, never raised
            _LOGGER.debug("Xenia notifications: send failed (%s)", type(exc).__name__)
            status = 0
        self.sent.append((kind, rec["share"], status))
        del self.sent[:-50]
        if status in (200, 201, 202):
            rec["last_ok"], rec["fails"] = G.now(), 0
            return "ok"
        if status in (404, 410):
            if self.book.subs.pop(rec["id"], None) is not None:
                share = self.st.shares.get(rec["share"])
                p = share.person(rec.get("person")) if share and rec.get("person") else None
                self.st.log("push_off", rec["share"], why="gone", devices=1, who=p.name if p else None, pid=p.id if p else None)
            return "gone"
        rec["fails"] = int(rec.get("fails") or 0) + 1
        if status:
            _LOGGER.warning("Xenia notifications: %s answered %s", urlsplit(rec["endpoint"]).hostname, status)
        if rec["fails"] >= FAILS_TO_DROP and G.now() - (rec.get("last_ok") or rec["created"]) > 7 * 86400:
            self.book.subs.pop(rec["id"], None)
            self.st.log("push_off", rec["share"], why="failing", devices=1)
        return "fail"

    # ------------------------------------------------------------ what the page and the panel see
    def kinds(self, share: G.Share) -> list[str]:
        """What a holder of this share is told, in words."""
        out = []
        if self._has_bell(share):
            out.append("Someone at the door")
        for r in self.book.rules.get(share.id, []):
            s = self.hass.states.get(r["entity_id"])
            sc = next((e for e in share.entities if e.entity_id == r["entity_id"]), None)
            out.append(alert_text(r, (sc.label if sc and sc.label else None) or (s.name if s else "")))
        if share.until is not None:
            out.append("An hour before your access ends")
        return out[:12]

    def _has_bell(self, share: G.Share) -> bool:
        from .intercom import live_access
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(self.hass)
        for e in share.entities:
            if not live_access(share, e.entity_id):
                continue
            ent = reg.async_get(e.entity_id)
            if ent is None or not ent.device_id:
                continue
            for x in er.async_entries_for_device(reg, ent.device_id):
                dc = x.device_class or x.original_device_class
                if (x.domain == "event" and dc == "doorbell") or \
                        (x.domain == "binary_sensor" and (x.translation_key == "visitor" or dc == "doorbell")):
                    return True
        return False

    def tag(self, share_id: str) -> str:
        return manifest_tag(self.secret, share_id)


def _seal(plain_bytes: bytes, ua_public: bytes, auth_secret: bytes) -> bytes:
    """encrypt() for one phone, padded: what Push._deliver runs in the executor."""
    return encrypt(plain_bytes, ua_public, auth_secret, pad_to=PAD_TO)


def get(hass: Any) -> Optional[Push]:
    from .const import DOMAIN
    return (getattr(hass, "data", None) or {}).get(DOMAIN, {}).get(DATA)


def ring(hass: Any, share: G.Share, cam: str) -> None:
    """From intercom.Intercom.ring (push-seam): a doorbell rang for this share's camera."""
    try:
        p = get(hass)
        if p is not None:
            p.ring(share, cam)
    except Exception:  # noqa: BLE001 - a notification must never break the ring
        _LOGGER.exception("Xenia notifications: ring failed")


async def async_setup(hass: Any, entry: Any) -> None:
    """From the hub's setup (push-seam in __init__.py). Never raises."""
    from .const import DOMAIN
    d = hass.data[DOMAIN]
    p = Push(hass, d["store"])
    try:
        await p.async_load()
        p.start()
    except Exception:  # noqa: BLE001 - notifications must never stop sharing from starting
        _LOGGER.exception("Xenia notifications could not start; they are off")
        p.stop()
        return
    d[DATA] = p

    async def _stop() -> None:
        p.stop()
        if p.store is not None:
            await p.store.async_save(p._data())
        if d.get(DATA) is p:
            d.pop(DATA, None)
    entry.async_on_unload(_stop)
    if not d.get("push_views"):
        from homeassistant.components import websocket_api
        for view in views():
            hass.http.register_view(view())
        for cmd in commands():
            websocket_api.async_register_command(hass, cmd)
        d["push_views"] = True


# ------------------------------------------------------------------ the routes
HERE = os.path.dirname(__file__)


def _file(name: str) -> bytes:
    with open(os.path.join(HERE, name), "rb") as f:
        return f.read()


def views() -> tuple:
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView
    from .const import DOMAIN
    from .http import _Base, NO_STORE, _body, _reply, _seen

    def _ok(request: Any, body: dict) -> Any:
        return _reply(request, {"ok": True, **body})

    class PushView(_Base):
        url = "/api/scifx-share/{share_id}/push"
        name = "api:xenia:push"

        async def post(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            p = get(hass)
            try:
                body = await _body(request)
                op = body.get("op")
                # "off" needs the link and the browser's own address, not a session: a
                # signed-out phone can still stop its notifications. "resume" comes
                # before the pass: it is how a tapped notification gets one.
                st, share, person = self._open(request, share_id, session=op != "off",
                                               need_pass=op not in ("off", "resume"))
                if p is None:
                    raise G.Refused("unknown", 404)
            except G.Refused as err:
                return self._refuse(err, request)
            if op == "info":
                endpoint = body.get("endpoint")
                rec = p.book.find(share.id, endpoint) if isinstance(endpoint, str) else None
                mine = rec is not None and (not share.auth or (person is not None and rec.get("person") == person.id))
                allowed = not share.public
                return _ok(request, {"allowed": allowed, "say": None if allowed else SAYS["no_push"],
                            "key": b64u(public_raw(p.key)), "on": bool(mine),
                            "kinds": p.kinds(share) if allowed else [],
                            "manifest": f"/scifx-share/{share.id}/app.webmanifest?m={p.tag(share.id)}",
                            "sw": "/xenia-push/sw.js", "scope": page_url(share.id)})
            if op == "on":
                try:
                    may_subscribe(share, person)
                    if not p.subscribes.allow(share.id, "*", SUBSCRIBES_PER_SHARE_MIN):
                        raise G.Refused("slow_down", 429)
                    sub = clean_subscription(body.get("subscription"), p.dev)
                    session = G.hash_session(request.headers.get("X-Scifx-Session") or "") if share.auth else None
                    rec, new = p.book.add(share, person, session, sub, src=self._who(request))
                except G.Refused as err:
                    st.note("refused", share, code=err.code, who=person.name if person else None, pid=person.id if person else None,
                            src=self._who(request))
                    return self._refuse(err, request)
                # The push services' contact (VAPID `sub`) is never taken from a request:
                # anyone with the link could send any Origin. It is the owner's own
                # external address (see _token).
                p.save()
                if new:
                    st.log("push_on", share.id, who=person.name if person else None, pid=person.id if person else None,
                           devices=len(p.book.of_share(share.id)), src=self._who(request))
                return _ok(request, {"on": True, "kinds": p.kinds(share)})
            if op == "off":
                endpoint = body.get("endpoint")
                rec = p.book.remove(share.id, endpoint) if isinstance(endpoint, str) else None
                if rec is not None:
                    pp = share.person(rec.get("person")) if rec.get("person") else None
                    st.log("push_off", share.id, why="stopped", devices=1, who=pp.name if pp else None, pid=pp.id if pp else None,
                           src=self._who(request))
                    p.save()
                return _ok(request, {"on": False})
            if op == "resume":
                # A tapped notification opened the page in a new window. The phone shows
                # it is the device that turned notifications on (its subscription's own
                # auth secret, which only that browser and this home hold), so this is
                # the same holder coming back: a pass without counting another open.
                rec = p.book.find(share.id, body.get("endpoint")) if isinstance(body.get("endpoint"), str) else None
                session = G.hash_session(request.headers.get("X-Scifx-Session") or "") if share.auth else None
                if not may_resume(share, rec, body.get("auth"), person, session):
                    st.note("refused", share, code="open_first", who=person.name if person else None, pid=person.id if person else None,
                            src=self._who(request))
                    return self._refuse(G.Refused("open_first", 403), request)
                token = G.issue_pass(share) if share.max_uses else None
                _seen(st, share, request)
                st.touch()
                st.note("open", share, who=person.name if person else None, pid=person.id if person else None, via="notification",
                        src=self._who(request))
                return _ok(request, {"pass": token})
            return self._refuse(G.Refused("bad_action", 400), request)

    class ManifestView(HomeAssistantView):
        """The share's home-screen app. Asked by the browser without our headers, so
        the address carries a tag only a holder was given (from op=info)."""
        url = "/scifx-share/{share_id}/app.webmanifest"
        name = "xenia:push:manifest"
        requires_auth = False

        async def get(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            p = get(hass)
            st = hass.data.get(DOMAIN, {}).get("store")
            share = st.shares.get(share_id) if st else None
            tag = request.query.get("m") or ""
            if p is None or share is None or not hmac.compare_digest(tag, p.tag(share_id)) \
                    or share.status(opening=False) in ("revoked", "expired"):
                return web.Response(status=404, headers=NO_STORE)
            return web.Response(text=json.dumps(manifest(share)), content_type="application/manifest+json",
                                 headers={**NO_STORE})

    class WorkerView(HomeAssistantView):
        url = "/xenia-push/sw.js"
        name = "xenia:push:sw"
        requires_auth = False

        async def get(self, request: Any) -> Any:
            hass = request.app["hass"]
            js = await hass.async_add_executor_job(_file, os.path.join("www", "sw.js"))
            return web.Response(body=js, content_type="text/javascript", headers={
                "Cache-Control": "no-cache", "Service-Worker-Allowed": "/scifx-share/",
                "X-Content-Type-Options": "nosniff"})

    class IconView(HomeAssistantView):
        url = "/xenia-push/icon-{size}.png"
        name = "xenia:push:icon"
        requires_auth = False

        async def get(self, request: Any, size: str) -> Any:
            if size not in ("256", "512"):
                return web.Response(status=404)
            hass = request.app["hass"]
            png = await hass.async_add_executor_job(_file, os.path.join("brand", "icon.png" if size == "256"
                                                                         else "icon@2x.png"))
            return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "max-age=86400"})

    return (PushView, ManifestView, WorkerView, IconView)


# ------------------------------------------------------------------ the panel
def commands() -> tuple:
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from .const import DOMAIN

    def _info(hass: Any, p: Push, share: G.Share) -> dict:
        names = {}
        for e in share.entities:
            s = hass.states.get(e.entity_id)
            names[e.entity_id] = e.label or (s.name if s else e.entity_id)
        return {"share_id": share.id, "allowed": not share.public, "rules": p.book.rules.get(share.id, []),
                "devices": p.book.devices(share),
                "choices": [{"entity_id": e.entity_id, "name": names[e.entity_id],
                             "when": conditions_for(e.entity_id)} for e in share.entities
                            if conditions_for(e.entity_id)],
                "conditions": {k: v[0] for k, v in CONDITIONS.items()}, "afters": list(AFTERS),
                "kinds": p.kinds(share)}

    def _get(hass: Any, conn: Any, msg: dict) -> Optional[tuple]:
        p = get(hass)
        st = hass.data.get(DOMAIN, {}).get("store")
        share = st.shares.get(msg["share_id"]) if st else None
        if p is None or share is None:
            conn.send_error(msg["id"], "not_found", "No such share, or notifications are off.")
            return None
        return p, share

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "xenia/push_info", vol.Required("share_id"): str})
    @websocket_api.async_response
    async def ws_push_info(hass: Any, conn: Any, msg: dict) -> None:
        got = _get(hass, conn, msg)
        if got:
            conn.send_result(msg["id"], _info(hass, got[0], got[1]))

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "xenia/push_rules", vol.Required("share_id"): str,
                                      vol.Required("rules"): list})
    @websocket_api.async_response
    async def ws_push_rules(hass: Any, conn: Any, msg: dict) -> None:
        got = _get(hass, conn, msg)
        if not got:
            return
        p, share = got
        try:
            rules = clean_rules(msg["rules"], share)
        except ValueError as err:
            conn.send_error(msg["id"], "invalid", str(err))
            return
        if rules:
            p.book.rules[share.id] = rules
        else:
            p.book.rules.pop(share.id, None)
        for key in [k for k in p.timers if k[0] == share.id]:
            p.timers.pop(key)()
        p.save()
        p.st.log("push_rules", share.id, alerts=len(rules))
        conn.send_result(msg["id"], _info(hass, p, share))

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "xenia/push_test", vol.Required("share_id"): str})
    @websocket_api.async_response
    async def ws_push_test(hass: Any, conn: Any, msg: dict) -> None:
        got = _get(hass, conn, msg)
        if not got:
            return
        p, share = got
        n = len(p.book.targets(share, paused=p._paused(share), zone=p._zone()))
        sent = p.notify(share, message(share, "test", "A test from the owner. Notifications work."))
        conn.send_result(msg["id"], {"queued": n if sent else 0})

    return (ws_push_info, ws_push_rules, ws_push_test)
