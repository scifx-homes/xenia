"""Key recovery and the rollback guard. No Home Assistant imports: everything here is
pure, so `tools/check_recovery.py` runs it without a home.

THE KEY EVENT LOG

A home's authority is derived ONCE, from its first ("inception") key, and never
changes. Each key event commits to the NEXT key by its hash, so whoever holds the
next private key -- the owner's recovery kit, never the box -- can later prove it
is this home's rightful key:

    {"n": 0, "type": "inception", "kid", "pub", "next", "at", "sig"}
    {"n": 1, "type": "rotation",  "kid", "pub", "next", "prev", "why", "at", "sig", "sig_old"?}
    {"n": 2, "type": "recommit",  "kid", "pub", "next", "prev", "why", "at", "sig"}

- `pub` is the key in force from this event on (b64u, 32 raw bytes); `kid` its id.
- `next` is "sha256:<hex>" of the next public key. Only its hash is public.
- `prev` is "sha256:<hex>" of canonical(event n-1): the log is a chain.
- A rotation is signed by the NEW key, which must hash to the previous `next`;
  `sig_old` is added when the old key is still at hand (routine, stolen).
- A recommit keeps the key and replaces the committed next key ("Replace kit"
  when the old kit is lost). It is signed by the current key, so it is weaker
  than a rotation: a thief holding the box key could make one too. A rotation
  with a kit made BEFORE the thief's recommit can no longer be done, which is
  why "Replace kit" with the old kit at hand is a rotation, not a recommit.
- Signed over `scifx/key-event/1` NUL canonical(event without sig and sig_old).

THE KIT

The next private key, encrypted: scrypt (n 2^17, r 8, p 1) -> AES-256-GCM, with
the kit's public header as associated data, so the ciphertext can't be moved to
another home's kit. The kit also carries the log as it was when the kit was
made, so a home can be recovered from the kit alone. Its check word (six
characters of the kit's own hash) is what the owner types back to say "I saved it".

THE ROLLBACK GUARD

`xenia.shares` carries a generation that grows with every write. After each
write the home also writes a small JOURNAL (`<config>/backups/.xenia-guard.json`)
naming every share by the digest of what it signs, whether it is revoked, its use
count, and the shares that were deleted. Home Assistant's own restore wipes the
config folder EXCEPT `backups/` (homeassistant/backup_restore.py, KEEP_BACKUPS), so
after restoring an older backup on the same box the journal is newer than the
shares, and `judge_restore` says exactly which shares to revoke again. Where the
home can't know (a new box, a Supervisor restore, no journal) but the shares were
written by a backup (the `in_backup` marker from the backup platform), every
active control share is PAUSED until the owner confirms it. View shares keep working.
The journal holds no secret: digests, times and counts.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import grant as G
from .identity import authority_from_pubkey  # noqa: F401 (callers read it here)
from .proof import (LogState, b64u, canonical, digest, event_hash, kid_of, names_of,  # noqa: F401
                    unb64u, verify_log)
from .proof import event_signing_input as _signing_input
from .proof import verify_sig as _verify  # noqa: F401

EVENT_CONTEXT = b"scifx/key-event/1"
KIT_FORMAT = "scifx/recovery-kit/1"
JOURNAL_FORMAT = "scifx/guard/1"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 17, 8, 1
MIN_PASSPHRASE = 10
WHY_ROTATE = ("lost", "stolen", "routine")


# ------------------------------------------------------------------ small things
def iso(t: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if t is None else t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pub_of(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def priv_raw(key: Ed25519PrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())


# ------------------------------------------------------------------ events
def inception(key: Ed25519PrivateKey, next_pub: bytes, at: Optional[str] = None) -> dict:
    pub = pub_of(key)
    ev = {"n": 0, "type": "inception", "kid": kid_of(pub), "pub": b64u(pub), "next": digest(next_pub),
          "at": at or iso()}
    ev["sig"] = b64u(key.sign(_signing_input(ev)))
    return ev


def rotation(events: list[dict], new_key: Ed25519PrivateKey, next_pub: bytes, why: str,
             old_key: Optional[Ed25519PrivateKey] = None, at: Optional[str] = None) -> dict:
    """The kit's key takes over. Raises ValueError if it is not the committed one."""
    if why not in WHY_ROTATE:
        raise ValueError("Say why: lost, stolen or routine.")
    state = verify_log(events)
    pub = pub_of(new_key)
    if digest(pub) != state.next:
        raise ValueError("This kit is not the one this home last committed to. A newer kit replaced it.")
    last = events[-1]
    ev = {"n": last["n"] + 1, "type": "rotation", "kid": kid_of(pub), "pub": b64u(pub), "next": digest(next_pub),
          "prev": event_hash(last), "why": why, "at": at or iso()}
    msg = _signing_input(ev)
    ev["sig"] = b64u(new_key.sign(msg))
    if old_key is not None and pub_of(old_key) == state.pub:
        ev["sig_old"] = b64u(old_key.sign(msg))
    return ev


def recommit(events: list[dict], key: Ed25519PrivateKey, next_pub: bytes, at: Optional[str] = None) -> dict:
    """Same key, a new committed next key (the old kit is lost)."""
    state = verify_log(events)
    pub = pub_of(key)
    if pub != state.pub:
        raise ValueError("Only the key in force can replace the kit.")
    last = events[-1]
    ev = {"n": last["n"] + 1, "type": "recommit", "kid": kid_of(pub), "pub": b64u(pub), "next": digest(next_pub),
          "prev": event_hash(last), "why": "kit_replaced", "at": at or iso()}
    ev["sig"] = b64u(key.sign(_signing_input(ev)))
    return ev


def successor(events: Any, pinned_pub_hex: str, pinned_n: int = 0) -> LogState:
    """For a home that pinned another home's key (link.py): does this log carry the
    pinned key forward to the key offered now? Returns the log's state (its `pub` is the
    key to pin next, its `n` the event to remember), or raises ValueError (`wrong_home`).
    A log shorter than the event already seen is a rollback and is refused."""
    state = verify_log(events)
    try:
        pinned = bytes.fromhex(pinned_pub_hex)
    except (TypeError, ValueError) as err:
        raise ValueError("No pinned key.") from err
    if pinned not in state.pubs:
        raise ValueError("The pinned key is not in this home's key events.")
    if state.n < pinned_n:
        raise ValueError("These key events are older than ones this home already saw.")
    return state


def extends(longer: list[dict], shorter: list[dict]) -> bool:
    """`longer` is `shorter` with events after it (the same chain, further on)."""
    return (isinstance(longer, list) and isinstance(shorter, list) and len(longer) >= len(shorter) > 0
            and canonical(longer[:len(shorter)]) == canonical(shorter))




# ------------------------------------------------------------------ the kit
def _kdf(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def _kit_header(kit: dict) -> bytes:
    return canonical({k: kit[k] for k in ("kit", "authority", "inception", "for_n", "next", "kdf")})


def check_word(kit_bytes: bytes) -> str:
    """Six letters the owner types back to show the kit was saved (not secret)."""
    return base64.b32encode(hashlib.sha256(kit_bytes).digest()).decode("ascii")[:6].lower()


def make_kit(next_key: Ed25519PrivateKey, passphrase: str, events: list[dict], home: str = "",
             _n: int = SCRYPT_N) -> tuple[bytes, str]:
    """The kit as file bytes, and its check word. Raises ValueError on a weak passphrase
    or a key the log does not commit to."""
    if not isinstance(passphrase, str) or not MIN_PASSPHRASE <= len(passphrase.strip()) <= 1024:
        raise ValueError(f"Use a passphrase of {MIN_PASSPHRASE} to 1024 characters.")
    state = verify_log(events)
    if digest(pub_of(next_key)) != state.next:
        raise ValueError("That key is not the one this home committed to.")
    salt = secrets.token_bytes(16)
    kit = {"kit": KIT_FORMAT, "authority": state.authority, "inception": b64u(state.inception),
           "for_n": state.n, "next": state.next,
           "kdf": {"alg": "scrypt", "n": _n, "r": SCRYPT_R, "p": SCRYPT_P, "salt": b64u(salt)}}
    nonce = secrets.token_bytes(12)
    data = AESGCM(_kdf(passphrase, salt, _n, SCRYPT_R, SCRYPT_P)).encrypt(
        nonce, canonical({"next_private": b64u(priv_raw(next_key))}), _kit_header(kit))
    kit.update({"home": home or "", "made_at": iso(), "events": events,
                "enc": {"alg": "AES-256-GCM", "nonce": b64u(nonce), "data": b64u(data)},
                "says": "Xenia recovery kit. Keep it somewhere other than this home's computer, with its "
                        "passphrase kept apart from it. It can take over this home's identity."})
    raw = json.dumps(kit, indent=1, sort_keys=True).encode("utf-8") + b"\n"
    return raw, check_word(raw)


def open_kit(kit_bytes: Any, passphrase: str) -> tuple[Ed25519PrivateKey, dict]:
    """(the next private key, the kit). ValueError with a sentence on anything wrong."""
    try:
        kit = json.loads(kit_bytes) if not isinstance(kit_bytes, dict) else kit_bytes
        if kit.get("kit") != KIT_FORMAT:
            raise ValueError
        kdf, enc = kit["kdf"], kit["enc"]
        if kdf.get("alg") != "scrypt" or enc.get("alg") != "AES-256-GCM":
            raise ValueError
        n, r, p = int(kdf["n"]), int(kdf["r"]), int(kdf["p"])
        if not (2 ** 14 <= n <= 2 ** 20 and 1 <= r <= 16 and 1 <= p <= 4):
            raise ValueError
        salt, nonce, data = unb64u(kdf["salt"]), unb64u(enc["nonce"]), unb64u(enc["data"])
    except (ValueError, KeyError, TypeError) as err:
        raise ValueError("This is not a Xenia recovery kit.") from err
    try:
        plain = AESGCM(_kdf(passphrase or "", salt, n, r, p)).decrypt(nonce, data, _kit_header(kit))
    except InvalidTag as err:
        raise ValueError("Wrong passphrase, or the kit was changed.") from err
    key = Ed25519PrivateKey.from_private_bytes(unb64u(json.loads(plain)["next_private"]))
    if digest(pub_of(key)) != kit["next"]:
        raise ValueError("The kit's key does not match what it says it is for.")
    return key, kit


def best_log(kit: dict, others: Iterable[Optional[list]]) -> list[dict]:
    """The longest verified log that continues the kit's own (a newer copy from the
    old `scifx/` folder or the journal may know events the kit doesn't)."""
    base = kit.get("events") or []
    st = verify_log(base)
    if st.authority != kit.get("authority"):
        raise ValueError("The kit's own key events don't belong to the home it names.")
    best = base
    for o in others:
        if o and extends(o, best):
            try:
                verify_log(o)
            except ValueError:
                continue
            best = o
    return best


# ------------------------------------------------------------------ the rollback guard
def share_digest(share: G.Share) -> str:
    """What the share signs, hashed: equal digests = the same version of the share."""
    return hashlib.sha256(share.signed_part()).hexdigest()


def secret_tag(share: G.Share) -> str:
    """Which link secret the share has, without saying anything about it: a hash of its
    hash under a name of its own (the hash itself keys a home's connection, so it is
    never written here). A restored share whose tag is not the journal's has an older
    secret than the owner left it with: it gets a newly made one, never the old one back."""
    return hashlib.sha256(b"xenia/journal/secret/1\x00" + share.secret_sha256.encode()).hexdigest()[:32]


def has_control(share: G.Share) -> bool:
    """Anything a holder could DO (not only see): lock, unlock, switch, open."""
    if share.public or share.stats_only or share.presence:
        return False
    return any(e.access == G.ACCESS_CONTROL for e in share.entities)


def journal(gen: int, authority: str, events: list[dict], shares: Iterable[G.Share],
            deleted: dict, at: Optional[str] = None, on_again: Optional[dict] = None) -> dict:
    """`on_again`: share id -> when the owner last turned it on again ("Turn on again").
    An owner act of its own, so a restore of a backup made while the share was off
    brings it back on (and one made before it was turned off again does not)."""
    return {"v": JOURNAL_FORMAT, "gen": gen, "at": at or iso(), "authority": authority,
            "events": events,
            "shares": {s.id: {"d": share_digest(s), "revoked": s.revoked, "uses": s.uses, "k": secret_tag(s)}
                       for s in shares},
            "deleted": dict(deleted), "on_again": dict(on_again or {}),
            "says": "Xenia's rollback guard: which shares exist and in which version. No secret."}


def read_journal(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        return None
    return j if isinstance(j, dict) and j.get("v") == JOURNAL_FORMAT else None


def write_journal(path: str, j: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(j, f, sort_keys=True, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@dataclass
class Plan:
    restored: bool = False         # this load is a restore (or a rollback) of older shares
    known: bool = False            # the journal says exactly what changed since
    since: Optional[str] = None    # when the restored shares were written
    revoke: tuple = ()             # revoked or deleted after that: revoke again
    pause: tuple = ()              # control shares the home can't vouch for: pause
    uses: dict = None              # share id -> the higher use count the journal knew
    lost: tuple = ()               # shares made after it (gone: their links no longer work)
    key_rolled_back: bool = False  # the key was rotated after that backup
    reopen: tuple = ()             # off in the backup, turned on again by the owner after it: on again
    rekey: tuple = ()              # given a new link after the backup: never the backup's secret again


def judge_restore(gen: int, marker: Optional[dict], saved_at: Optional[str], authority: str,
                  events: list[dict], shares: dict, j: Optional[dict]) -> Plan:
    """Decide what to do with the shares that just loaded. Pure: no writing."""
    plan = Plan(uses={})
    ours = j is not None and j.get("authority") == authority
    if ours and int(j.get("gen") or 0) > gen:
        plan.restored, plan.known = True, True
        plan.since = (marker or {}).get("at") or saved_at
        js, gone = j.get("shares") or {}, j.get("deleted") or {}
        again = j.get("on_again") if isinstance(j.get("on_again"), dict) else {}
        rev, pause, reopen = [], [], []
        for sid, s in shares.items():
            rec = js.get(sid)
            if sid in gone or (rec and rec.get("revoked") is not None):
                if s.revoked is None:
                    rev.append(sid)
                continue
            if (s.revoked is not None and rec is not None and _num(again.get(sid))
                    and float(again[sid]) > float(s.revoked)):
                # Off in the backup; the owner turned it on again after that, and it is
                # on in the journal: as the owner left it. Control the home can't match
                # to the version the owner turned on waits for the owner, like any other.
                reopen.append(sid)
                if has_control(s) and rec.get("d") != _reopened_digest(s):
                    pause.append(sid)
                continue
            if rec is None or rec.get("d") != share_digest(s):
                if s.revoked is None and has_control(s):
                    pause.append(sid)
            if rec and int(rec.get("uses") or 0) > s.uses:
                plan.uses[sid] = int(rec["uses"])
        plan.revoke, plan.pause, plan.reopen = tuple(sorted(rev)), tuple(sorted(pause)), tuple(sorted(reopen))
        # A new link was made after the backup (New link, Turn on with a new link, the
        # switch): the backup holds the old secret, which must never work again. The new
        # one is not in the journal (nothing secret is), so it gets another new one.
        plan.rekey = tuple(sorted(sid for sid, s in shares.items()
                                  if sid not in rev and isinstance((js.get(sid) or {}).get("k"), str)
                                  and js[sid]["k"] != secret_tag(s)))
        plan.lost = tuple(sorted(sid for sid in js if sid not in shares))
        je = j.get("events") or []
        if events and je and len(je) > len(events) and extends(je, events):
            plan.key_rolled_back = True
    elif marker:
        # Written by a backup, and nothing on this box says what came after it.
        plan.restored, plan.since = True, marker.get("at") or saved_at
        plan.pause = tuple(sorted(sid for sid, s in shares.items() if s.revoked is None and has_control(s)))
    if plan.key_rolled_back:
        plan.pause = tuple(sorted(set(plan.pause) | {sid for sid, s in shares.items()
                                                     if (s.revoked is None or sid in plan.reopen)
                                                     and has_control(s) and sid not in plan.revoke}))
    return plan


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _reopened_digest(share: G.Share) -> str:
    """The digest the share would have turned on again, without changing it."""
    was = share.revoked
    try:
        share.revoked = None
        return share_digest(share)
    finally:
        share.revoked = was


# ------------------------------------------------------------------ a paused share
class _PausedScope(dict):
    """A paused share's scope: control reads as view, and asking for a control
    entity's access says why (judge_action reads it with `.get`)."""

    def get(self, key, default=None):  # noqa: D401
        if key in self and key in getattr(self, "_held", ()):
            raise G.Refused("paused", 403, "The owner has to confirm this share again before it can "
                                           "control anything (the home was restored from a backup).")
        return super().get(key, default)


class PausedShare(G.Share):
    """The SAME share object, signed and stored exactly as before, whose control
    is held back. Only the class changes, so every reference to the share (open
    pages, sessions, counters) sees it at once, and pausing never touches a
    signature."""

    def scope(self) -> dict:
        out = _PausedScope({e.entity_id: (G.ACCESS_VIEW if e.access == G.ACCESS_CONTROL else e.access)
                            for e in self.entities})
        out._held = {e.entity_id for e in self.entities if e.access == G.ACCESS_CONTROL}
        return out


def pause(share: G.Share) -> None:
    if type(share) is G.Share:
        share.__class__ = PausedShare


def unpause(share: G.Share) -> None:
    if isinstance(share, PausedShare):
        share.__class__ = G.Share


def is_paused(share: G.Share) -> bool:
    return isinstance(share, PausedShare)
