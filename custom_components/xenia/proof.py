"""Xenia — a home's answer anyone can check, without trusting the wire, us, or DNS.

THE ONE IDEA IN THIS FILE

A scifx id names its home by the home's own key: `scifx://<hash of the first key>/...`.
So when the house answers a question about one of its things, it signs the answer,
and the reader checks three things it can do alone:

    1. the key events are a valid chain (each event commits to the next key);
    2. the chain's first key hashes to the authority in the id it was given;
    3. the answer is signed by the key in force now, and names that same id.

Nobody is asked. No registry, no certificate, no company in the middle. A house that is not
this one cannot pass (2); an old key that was rotated away (lost, stolen) cannot
pass (3); an answer about a different thing, or for a different share, or replayed
from earlier (the reader's own `nonce`), is refused by name.

PURE BY DESIGN

No Home Assistant import, and `cryptography` only if it is there. Where a Python has
no `cryptography`, verification falls back to the RFC 8032 reference arithmetic
below -- slow (tens of ms) and only ever used to VERIFY, never to sign.
`tools/check_proof.py` checks the two agree. A reader outside Home Assistant can
carry a byte-identical copy of this file and of identity.py.

    answer -> {..., "proof": {"alg", "kid", "pub", "over", "at", "sig", "key_events"?}}
    signed:   ANSWER_CONTEXT NUL canonical(answer, with proof minus sig and key_events)

The key events ride along unsigned by the answer because each event is signed by
itself; leaving them out of the answer's own signature is what lets one log serve
every answer.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, NamedTuple, Optional

try:
    from .identity import authority_from_pubkey
except ImportError:                      # a vendored copy, outside the package
    from identity import authority_from_pubkey  # type: ignore

EVENT_CONTEXT = b"scifx/key-event/1"
ANSWER_CONTEXT = b"scifx/answer/1"
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


# ------------------------------------------------------------------ small things
def canonical(obj: Any) -> bytes:
    """Byte-identical to the format's canonical JSON (sorted keys, no spaces, UTF-8)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def kid_of(pub: bytes) -> str:
    return hashlib.sha256(pub).hexdigest()[:16]


def digest(pub: bytes) -> str:
    """What an event commits to: the fingerprint of the next public key, `sha256:<hex>`."""
    return "sha256:" + hashlib.sha256(pub).hexdigest()


def event_hash(ev: dict) -> str:
    """The fingerprint of an event as stored, `sha256:<hex>`: what the next event's `prev` holds."""
    return "sha256:" + hashlib.sha256(canonical(ev)).hexdigest()


def event_signing_input(ev: dict) -> bytes:
    body = {k: v for k, v in ev.items() if k not in ("sig", "sig_old")}
    return EVENT_CONTEXT + b"\x00" + canonical(body)


# ------------------------------------------------------------------ ed25519, verify only
# RFC 8032 section 6 (the reference implementation), cofactorless like OpenSSL.
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _add(a: tuple, b: tuple) -> tuple:
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F, G * H, F * G, E * H)


def _mul(s: int, pt: tuple) -> tuple:
    out = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            out = _add(out, pt)
        pt = _add(pt, pt)
        s >>= 1
    return out


def _same(a: tuple, b: tuple) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _x_of(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 % _P == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point(s: bytes) -> Optional[tuple]:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _x_of(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _x_of(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def verify_pure(pub: bytes, sig: bytes, msg: bytes) -> bool:
    if len(pub) != 32 or len(sig) != 64:
        return False
    A, R = _point(pub), _point(sig[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _Q:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _Q
    return _same(_mul(s, _G), _add(R, _mul(h, A)))


def _verify_lib(pub: bytes, sig: bytes, msg: bytes) -> bool:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return True
    except Exception:  # noqa: BLE001 - any failure is "not proven"
        return False


try:
    import cryptography.hazmat.primitives.asymmetric.ed25519  # noqa: F401
    HAVE_LIB = True
except ImportError:
    HAVE_LIB = False


def verify_sig(pub: bytes, sig: Optional[str], msg: bytes) -> bool:
    if not sig:
        return False
    try:
        raw = unb64u(sig)
    except (ValueError, TypeError):
        return False
    return (_verify_lib if HAVE_LIB else verify_pure)(pub, raw, msg)


def readable_key(pub: bytes) -> bool:
    return len(pub) == 32 and _point(pub) is not None


# ------------------------------------------------------------------ the key event log
@dataclass
class LogState:
    inception: bytes      # the first key: the authority comes from it, forever
    pub: bytes            # the key in force now
    next: str             # fingerprint of the committed next key
    n: int
    authority: str
    pubs: tuple           # every key the log ever held, oldest first
    head: str             # fingerprint of the last event


# A home makes a key event when it rotates or makes a new recovery kit. A log longer
# than this is refused before any signature is checked: it would only cost time.
MAX_KEY_EVENTS = 256


def verify_log(events: Any) -> LogState:
    """The whole chain, or a ValueError saying where it breaks."""
    if not isinstance(events, list) or not events:
        raise ValueError("No key events.")
    if len(events) > MAX_KEY_EVENTS:
        raise ValueError(f"More than {MAX_KEY_EVENTS} key events.")
    pubs: list[bytes] = []
    cur: Optional[bytes] = None
    nxt = ""
    prev: Optional[dict] = None
    for i, ev in enumerate(events):
        if not isinstance(ev, dict) or ev.get("n") != i:
            raise ValueError(f"Key event {i} is missing or out of order.")
        try:
            pub = unb64u(str(ev["pub"]))
        except Exception as err:  # noqa: BLE001
            raise ValueError(f"Key event {i} has no readable key.") from err
        if not readable_key(pub):
            raise ValueError(f"Key event {i} has no readable key.")
        if ev.get("kid") != kid_of(pub) or not isinstance(ev.get("next"), str):
            raise ValueError(f"Key event {i} is malformed.")
        msg = event_signing_input(ev)
        if i == 0:
            if ev.get("type") != "inception" or "prev" in ev:
                raise ValueError("The first key event must be the inception.")
        else:
            if ev.get("prev") != event_hash(prev):
                raise ValueError(f"Key event {i} does not follow event {i - 1}.")
            t = ev.get("type")
            if t == "rotation":
                if digest(pub) != nxt:
                    raise ValueError(f"Key event {i} rotates to a key event {i - 1} never committed to.")
                if "sig_old" in ev and not verify_sig(cur, ev["sig_old"], msg):
                    raise ValueError(f"Key event {i}: the old key's signature does not check.")
            elif t == "recommit":
                if pub != cur:
                    raise ValueError(f"Key event {i} recommits with a key that is not in force.")
            else:
                raise ValueError(f"Key event {i} has an unknown type.")
        if not verify_sig(pub, ev.get("sig"), msg):
            raise ValueError(f"Key event {i}: its signature does not check.")
        if pub not in pubs:
            pubs.append(pub)
        cur, nxt, prev = pub, ev["next"], ev
    return LogState(inception=pubs[0], pub=cur, next=nxt, n=len(events) - 1,
                    authority=authority_from_pubkey(pubs[0]), pubs=tuple(pubs), head=event_hash(prev))


def names_of(state: LogState) -> set:
    """Every name a key in this log derives: the authority and each key's own
    name. An earlier name counts as this home's only if it is one of these: never
    a name another key held."""
    out = {state.authority}
    for p in state.pubs:
        out.add(authority_from_pubkey(p))
    return out


# ------------------------------------------------------------------ answers
def _answer_input(answer: dict) -> bytes:
    body = dict(answer)
    body["proof"] = {k: v for k, v in (answer.get("proof") or {}).items() if k not in ("sig", "key_events")}
    return ANSWER_CONTEXT + b"\x00" + canonical(body)


def sign_answer(key: Any, pub: bytes, events: Optional[list], body: dict, at: str) -> dict:
    """`body` with a proof. `key` is anything with `.sign(bytes) -> bytes` (the home's
    Ed25519 key). `body` must already carry `id`, and `nonce` / `share` when asked."""
    out = json.loads(json.dumps(body))
    out.pop("proof", None)
    out["proof"] = {"alg": "ed25519", "kid": kid_of(pub), "pub": b64u(pub),
                    "over": ANSWER_CONTEXT.decode("ascii"), "at": at}
    out["proof"]["sig"] = b64u(key.sign(_answer_input(out)))
    if events:
        out["proof"]["key_events"] = events
    return out


class Checked(NamedTuple):
    ok: bool
    code: str            # "ok" or why not, as a word a program can branch on
    say: str             # the same, for a person
    authority: Optional[str] = None


def authority_of(ident: str) -> Optional[str]:
    if not isinstance(ident, str) or not ident.startswith("scifx://"):
        return None
    a = ident[8:].split("/", 1)[0]
    return a or None


def check_answer(answer: Any, ident: str, nonce: Optional[str] = None, share: Optional[str] = None) -> Checked:
    """Is `answer` really from the home `ident` names, about `ident`, and fresh?
    `ident` is the scifx id the reader was GIVEN -- never the one inside the answer."""
    def no(code: str, say: str) -> Checked:
        return Checked(False, code, say)
    if not isinstance(answer, dict):
        return no("not_an_answer", "That is not an answer.")
    p = answer.get("proof")
    if not isinstance(p, dict) or p.get("alg") != "ed25519" or p.get("over") != ANSWER_CONTEXT.decode():
        return no("unsigned", "The house did not sign this answer.")
    want = authority_of(ident)
    if want is None:
        return no("not_an_id", "%r is not a scifx id." % (ident,))
    if answer.get("id") != ident:
        return no("wrong_thing", "The answer is about %r, not the thing asked for." % (answer.get("id"),))
    try:
        pub = unb64u(str(p.get("pub") or ""))
    except (ValueError, TypeError):
        return no("bad_key", "The answer names no readable key.")
    if not readable_key(pub) or p.get("kid") != kid_of(pub):
        return no("bad_key", "The answer names no readable key.")
    events = p.get("key_events")
    if events:
        try:
            state = verify_log(events)
        except ValueError as err:
            return no("bad_key_events", "The house's key events do not check: %s" % err)
        if pub != state.pub:
            return no("old_key", "Signed by a key this house no longer uses.")
        names = names_of(state)
    else:
        names = {authority_from_pubkey(pub)}
    if want not in names:
        return no("wrong_home", "Signed by a different house than the one this id names.")
    if not verify_sig(pub, p.get("sig"), _answer_input(answer)):
        return no("bad_signature", "The signature does not check: the answer was changed or forged.")
    if nonce is not None and answer.get("nonce") != nonce:
        return no("stale", "The answer is not to this question (the nonce does not match).")
    if share is not None and answer.get("share") != share:
        return no("wrong_share", "The answer was given to a different share.")
    return Checked(True, "ok", "Signed by the house this id names.", want)
