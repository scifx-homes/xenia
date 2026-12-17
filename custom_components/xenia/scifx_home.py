"""The home, written as .scifx. No Home Assistant imports: everything HA-specific
is handed in as plain data.

    <config>/scifx/
      home.scifx                    the home's record (scifx 0.1): who this home is (identity), what it is
                                    like (description), who may do what (permissions), what happened
                                    (history), and its seal
      home.memory.json              home.memory 1.0: what the home IS (floors, rooms, things) and
                                    when that changed (ledger: opened, structure, gap, note)
      records/grants.json           scifx-grant 0.1: every share as signed grants, revoked ones kept
      records/actions-YYYY-MM.json  record-1.1 actions: what was done to a thing through a share
      actions.pending.jsonl         actions written since the last fold into records/ (seconds old)
      history/access/YYYY-MM.jsonl  every open, action, refusal and edit, each line chained to the last
      received/<link>/              what other homes shared with this one, as .scifx slices
      exports/                      `Export my home` packages

The rules it keeps (from the format's own definitions):
- identity is never the handle: a thing's id comes from what the device IS (integration, type,
  unique id); the Home Assistant entity id is only a binding and may change;
- a fact is stored only if it cannot be replayed: no current states here, ever;
- append-only history, each line naming the hash of the one before;
- grants are signed by the format's grant rule (`scifx/grant/1`, a NUL, canonical JSON), so
  any verifier of that rule accepts them;
- times are UTC, literal Z, seconds.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from .identity import FORMAT_AUTHORITY, HOMES_AUTHORITY

FORMAT = "0.1"
PROFILE = f"scifx://{HOMES_AUTHORITY}/defs/home@1.0.0"
MEMORY_PROFILE = f"scifx://{HOMES_AUTHORITY}/defs/home.memory@1.0.0"
GRANT_PROFILE = f"scifx://{FORMAT_AUTHORITY}/defs/access.grant@1.0.0"
GRANT_CONTEXT = b"scifx/grant/1"
ALIAS_CONTEXT = b"scifx/alias/1"    # signs "<old authority> NUL <new authority>": both names are this key's home
HOLDER_DOMAIN = b"scifx/holder/1\x00"
SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
SENSITIVE = ("lock", "cover", "alarm_control_panel", "valve")
# Xenia's levels past view and control, as the format's verbs (defs/access.grant.json
# verb_grammar). One grant per level: the format applies every verb to every thing.
LEVEL_VERBS = {"watch": ("camera.live",), "talk": ("camera.live", "camera.talk")}
LEVEL_SAYS = {"watch": "live video and the camera's sound; nothing is recorded",
              "talk": "live video, the camera's sound and the holder's voice through its speaker; nothing is recorded",
              "announce": "short spoken messages, typed or recorded, starting with the holder's name; never play, pause or volume"}

# Xenia's action names -> the Home Assistant service ids the format's verbs are.
VERBS = {
    ("light", "turn_on"): "light.turn_on", ("light", "turn_off"): "light.turn_off", ("light", "toggle"): "light.toggle",
    ("switch", "turn_on"): "switch.turn_on", ("switch", "turn_off"): "switch.turn_off", ("switch", "toggle"): "switch.toggle",
    ("lock", "lock"): "lock.lock", ("lock", "unlock"): "lock.unlock", ("lock", "open"): "lock.open",
    ("cover", "open"): "cover.open_cover", ("cover", "close"): "cover.close_cover", ("cover", "stop"): "cover.stop_cover",
    ("cover", "set_position"): "cover.set_cover_position", ("valve", "open"): "valve.open_valve",
    ("valve", "close"): "valve.close_valve", ("scene", "activate"): "scene.turn_on", ("script", "run"): "script.turn_on",
    ("climate", "set_temperature"): "climate.set_temperature", ("climate", "set_hvac_mode"): "climate.set_hvac_mode",
}


# ------------------------------------------------------------------ small things
def canonical(obj: Any) -> bytes:
    """Byte-identical to the format's canonical JSON (sorted keys, no spaces, UTF-8)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def iso(t: Optional[float]) -> Optional[str]:
    if t is None:
        return None
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fingerprint(obj: Any) -> str:
    """The format's fingerprint of a JSON value: "sha256:<hex>" of its canonical form."""
    return "sha256:" + sha(canonical(obj))


def sealed(record: dict, at: str) -> dict:
    """The format's seal: take `seal` out, hash the canonical form of what is left, put it back."""
    out = {k: v for k, v in record.items() if k != "seal"}
    out["seal"] = {"hash": fingerprint(out), "at": at}
    return out


def _ref(ref: str, at: str, doc: Any) -> dict:
    """A slot reference to a JSON file next to the record."""
    return {"ref": ref, "at": at, "hash": fingerprint(doc), "hash_of": "canonical"}


def authority_of_record(man: Any) -> Optional[str]:
    """The authority a home.scifx names under `identity`, or None."""
    if not isinstance(man, dict) or not isinstance(man.get("identity"), dict):
        return None
    return man["identity"].get("authority")


def kid_of(pub_raw: bytes) -> str:
    return hashlib.sha256(pub_raw).hexdigest()[:16]


def slug(s: str, limit: int = 64) -> str:
    out = SLUG_RE.sub("-", s).strip("-_")[:limit]
    return out if out and out[0].isalnum() else ("x" + out)[:limit]


def holder_pub(secret: str) -> bytes:
    """The link holder's public key, derived from the link's secret. The secret
    seeds an Ed25519 key, so a holder can later prove it holds the link by
    signing with it; the public half reveals nothing about the secret."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    seed = hashlib.sha256(HOLDER_DOMAIN + secret.encode()).digest()
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


# A month of the access history past this keeps the owner's lines and actions only;
# opens, streams, refusals, counts and the other lines a holder can repeat at will
# are left out and counted in one line.
MONTH_BYTES = 64 * 1024 * 1024
SPARE = frozenset({"refused", "open", "stream", "history", "snapshot", "count", "credential", "signin",
                   "signout", "home_left", "co_owner_left", "push_on", "push_off", "ring", "live", "live_end"})
# Past this, actions and the rest a holder can cause are counted too: only the
# owner's own lines are still written one by one.
MONTH_BYTES_ALL = 4 * MONTH_BYTES
LATE = frozenset({"act", "failed", "announce", "talk", "push", "alert", "placed", "home_pinned",
                  "home_rekeyed", "co_owner_joined"})


def _lines_backwards(path: str, block: int = 65536):
    """The non-empty lines of a file, last first, read in blocks from the end."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos, rest = f.tell(), b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + rest
            parts = buf.split(b"\n")
            rest = parts[0]
            for ln in reversed(parts[1:]):
                ln = ln.rstrip(b"\r")
                if ln.strip():
                    yield ln
        rest = rest.rstrip(b"\r")
        if rest.strip():
            yield rest


def _lines_back_from(path: str, end: Optional[int] = None, block: int = 65536):
    """(start offset, line) of the complete lines of a file that start before `end`
    (the whole file when None), last first. A last line still being written (no
    newline yet) is left for the next read."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if end is None or end > size:
            end = size
            if size:
                f.seek(size - 1)
                if f.read(1) != b"\n":
                    # cut the unfinished tail: find the last newline
                    pos = size
                    while pos > 0:
                        step = min(block, pos)
                        pos -= step
                        f.seek(pos)
                        buf = f.read(step)
                        i = buf.rfind(b"\n")
                        if i >= 0:
                            end = pos + i + 1
                            break
                    else:
                        end = 0
        pos, rest = end, b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + rest
            parts = buf.split(b"\n")
            rest = parts[0]
            off = pos + len(parts[0]) + 1
            starts = []
            for part in parts[1:]:
                starts.append((off, part))
                off += len(part) + 1
            for st, ln in reversed(starts):
                ln = ln.rstrip(b"\r")
                if ln.strip() and st < end:
                    yield st, ln
        rest = rest.rstrip(b"\r")
        if rest.strip():
            yield 0, rest


PRUNE_CONTEXT = b"scifx/history-pruned/1"
PRUNE_FIELDS = ("what", "through", "removed", "next", "kid")   # signs the pruning line's own fields: what was removed, where the chain goes on


# Each action is one line appended here (flat cost, however full the month is); the
# lines are folded into records/actions-YYYY-MM.json, and the manifest rebuilt, a few
# seconds later (ScifxSync), on start, on export and on stop. Outside records/, so the
# manifest never names a file that is still growing.
ACTIONS_PENDING = "actions.pending.jsonl"
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _action_n(a: dict) -> int:
    try:
        return int(str(a.get("id", "")).rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def month_of(name: str) -> str:
    return name[:-len(".jsonl")] if name.endswith(".jsonl") else name


def _write_atomic(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _write_json(path: str, obj: Any) -> None:
    _write_atomic(path, json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n")


def _read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------------ the home
def _xenia_limits(share: dict, things: dict, thing_scifx_id) -> dict:
    """Limits Xenia enforces that a scifx grant has no field for yet (value ranges,
    repeating time windows, the code asked again). Written next to the grant so
    a reader sees them; marked as Xenia's, not the format's."""
    out = {}
    cl = {thing_scifx_id(things[e["entity_id"]]): e["clamp"] for e in share["entities"]
          if e.get("clamp") and e["entity_id"] in things}
    if cl:
        out["ranges"] = cl
    cf = sorted(thing_scifx_id(things[e["entity_id"]]) for e in share["entities"]
                if e.get("confirm") and e["entity_id"] in things)
    if cf:
        out["code_again"] = cf
    if share.get("windows"):
        out["windows"] = share["windows"]
    if out:
        out["by"] = "xenia"
    return out


class ScifxHome:
    def __init__(self, root: str, key: Any, pub_raw: bytes, authority: str, owner: Optional[str] = None,
                 now=time.time, events: Optional[list] = None) -> None:
        self.root, self.key, self.pub_raw, self.authority = root, key, pub_raw, authority
        self.owner = owner
        self.events = list(events or [])   # the key event log (recovery.py)
        self.kid = kid_of(pub_raw)
        self.base = f"scifx://{authority}"
        self.now = now
        self.lock = threading.Lock()       # one writer, whatever thread calls
        self._forgotten: set[str] = set()  # link ids removed while running (ids are never reused)
        # Per stream: the chain's last (number, hash), and what its check said for which
        # files. Kept here so a line written does not mean reading the whole history.
        self._heads: dict[str, tuple[int, Optional[str]]] = {}
        self._checked: dict[str, tuple[tuple, str]] = {}
        self._vstate: dict[str, dict] = {}   # per stream: how far the chain check got (verify_chain)
        self._action_n: dict[str, int] = {}  # per month: the number of the last action written
        # Per record file: its size and time when last hashed, its id and hash. A file not
        # written since is not read again for the manifest.
        self._refs: dict[str, tuple[tuple[int, int], Optional[str], str]] = {}

    # ------------------------------------------------------------ paths
    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def thing_scifx_id(self, thing_id: str) -> str:
        return f"{self.base}/things/{thing_id}"

    # ------------------------------------------------------------ structure
    def put_structure(self, floors: list[dict], rooms: list[dict], things: list[dict],
                      by: str = "xenia") -> bool:
        """What the home IS, from Home Assistant's own lists. Returns True when
        something changed (and a `structure` entry was recorded)."""
        with self.lock:
            path = self.p("home.memory.json")
            doc = _read_json(path)
            at = iso(self.now())
            new = {"floors": floors, "rooms": rooms, "things": things}
            if doc is None:
                doc = {"scifx": FORMAT, "record": "home.memory", "profile": MEMORY_PROFILE,
                       "id": f"{self.base}/homes/home", "updated": at,
                       "why": "What this home is and when that changed. Written by Xenia from Home Assistant.",
                       "structure": {"rev": 1, "at": at, "source": "homeassistant", **new},
                       "ledger": [{"n": 1, "at": at, "kind": "opened", "thing": None, "by": by,
                                   "why": "Xenia opened this home's memory"}]}
            else:
                old = doc["structure"]
                if canonical({k: old.get(k) for k in new}) == canonical(new):
                    return False
                doc["structure"] = {"rev": int(old.get("rev", 0)) + 1, "at": at, "source": "homeassistant", **new}
                doc["updated"] = at
            n = len(doc["ledger"]) + 1
            doc["ledger"].append({"n": n, "at": at, "kind": "structure", "thing": None, "by": by,
                                  "where": "homeassistant",
                                  "why": "%d floors, %d rooms, %d things" % (len(floors), len(rooms), len(things))})
            _write_json(path, doc)
            self._manifest()
            return True

    def note_gap(self, start: float, end: Optional[float], why: str, by: str = "xenia") -> None:
        """Nothing was watching between `start` and `end` (Xenia not running)."""
        with self.lock:
            path = self.p("home.memory.json")
            doc = _read_json(path)
            if doc is None:
                return
            n = len(doc["ledger"]) + 1
            # As the schema enforces it: the gap runs from `was` to `now`, and `at` is
            # when it was discovered (= its end). (The def's prose says otherwise in one
            # place; the enforced rule wins, and the prose has been reported.)
            end_iso = iso(end if end is not None else self.now())
            doc["ledger"].append({"n": n, "at": end_iso, "kind": "gap", "thing": None, "was": iso(start),
                                  "now": end_iso, "by": by, "why": why})
            doc["updated"] = iso(self.now())
            _write_json(path, doc)
            # Every writer refreshes the manifest under the same lock. This one did not, so after
            # a gap at start the manifest held the old memory hash until the next write.
            self._manifest()

    # ------------------------------------------------------------ grants
    def _sign(self, doc: dict) -> dict:
        doc = json.loads(json.dumps(doc))
        doc["signature"] = {"alg": "ed25519", "kid": self.kid, "value": "",
                            "over": GRANT_CONTEXT.decode("ascii"), "at": iso(self.now())}
        clone = json.loads(json.dumps(doc))
        clone.pop("revoked", None)         # issuer-local: never part of what was signed
        doc["signature"]["value"] = b64u(self.key.sign(GRANT_CONTEXT + b"\x00" + canonical(clone)))
        return doc

    def _signed_now(self, g: dict) -> bool:
        """Signed over this context, by the key in force. Anything else is signed again."""
        sig = g.get("signature") or {}
        return sig.get("over") == GRANT_CONTEXT.decode("ascii") and sig.get("kid") == self.kid

    def grants_for(self, share: dict, things: dict[str, str]) -> list[dict]:
        """One Xenia share -> one or two grants. The format applies every verb to
        every thing, so `see these, control those` is two grants, on purpose.
        `share`: id, label, kind, public, created, valid_from, until, max_uses,
        uses, revoked, secret, entities [(entity_id, access, domain, actions)].
        `things`: entity_id -> thing id here."""
        holder = {"id": f"{self.base}/holders/{share['id']}", "pub": b64u(holder_pub(share["secret"])),
                  "kind": "home" if share.get("kind") == "home" else "person", "says": share["label"]}
        base = {"issuer": self.base, "holder": holder, "delegable": False, "reason": share["label"],
                "issued_at": iso(share["created"]),
                "window": {"from": iso(share.get("valid_from") or share["created"]), "until": iso(share.get("until"))}}
        if share.get("max_uses"):
            base["uses"] = max(0, int(share["max_uses"]) - int(share.get("uses") or 0))
        else:
            base["uses"] = "unlimited"
            base["unlimited_because"] = "The owner set no limit on how many times the link may be opened."
        out = []
        see = [things[e["entity_id"]] for e in share["entities"] if e["entity_id"] in things]
        if see:
            out.append({**base, "id": f"{self.base}/grants/{share['id']}-see",
                        "things": [self.thing_scifx_id(t) for t in sorted(set(see))], "verbs": ["state.read"]})
        ctl = [e for e in share["entities"] if e["access"] == "control" and e["entity_id"] in things]
        verbs = sorted({VERBS.get((e["domain"], a), f"{e['domain']}.{a}") for e in ctl for a in e["actions"]})
        if ctl and verbs and not share.get("public"):
            g = {**base, "id": f"{self.base}/grants/{share['id']}-control",
                 "things": [self.thing_scifx_id(things[e["entity_id"]]) for e in ctl], "verbs": verbs}
            if any(e["domain"] in SENSITIVE for e in ctl):
                g["notify"] = ["the owner, by a notification in Home Assistant"]
            o = share.get("opens_on") or {}
            if o.get("entity_id") in things:
                # The format's own precondition on the issuer's state, checked at actuation.
                g["requires"] = [{"id": self.thing_scifx_id(things[o["entity_id"]]), "prop": "state", "is": o["state"],
                                  "says": f"only while {o.get('label') or o['entity_id']} is {o['state']}"}]
            lim = _xenia_limits(share, things, self.thing_scifx_id)
            if lim:
                g["xenia_limits"] = lim
            out.append(g)
        for level in ("watch", "talk", "announce"):
            ents = [e for e in share["entities"] if e["access"] == level and e["entity_id"] in things]
            if not ents or share.get("public"):
                continue
            verbs = sorted({f"{e['domain']}.announce" for e in ents} if level == "announce" else LEVEL_VERBS[level])
            g = {**base, "id": f"{self.base}/grants/{share['id']}-{level}",
                 "things": [self.thing_scifx_id(things[e["entity_id"]]) for e in ents], "verbs": verbs,
                 "xenia_limits": {"level": level, "says": LEVEL_SAYS[level]}}
            if level == "talk":
                g["notify"] = ["the owner, by a notification in Home Assistant, when someone starts talking"]
            out.append(g)
        for g in out:
            if share.get("presence"):
                g["xenia_limits"] = {**g.get("xenia_limits", {}), "presence": "zone",
                                     "says": "home / away / a named zone only; no coordinates, no history"}
            if share.get("stats_only"):
                g["xenia_limits"] = {**g.get("xenia_limits", {}), "stats_only": share["stats_only"],
                                     "says": "hourly min / mean / max of whole hours only; no readings"}
        return out

    def put_grants(self, shares: Iterable[dict], things: dict[str, str]) -> None:
        """Every share, as signed grants. A grant is re-signed only when what it
        grants changed. Grants of shares that are gone stay, marked revoked:
        the issuer's copy keeps every grant it ever wrote."""
        with self.lock:
            path = self.p("records", "grants.json")
            doc = _read_json(path) or {"scifx": FORMAT, "record": "grants", "profile": GRANT_PROFILE,
                                       "id": f"{self.base}/records/grants", "of": self.base,
                                       "why": "Every share this home has made, as signed grants. Revoked ones are kept.",
                                       "grants": []}
            old = {g["id"]: g for g in doc["grants"]}
            now_ids = set()
            out = []
            for share in shares:
                for g in self.grants_for(share, things):
                    now_ids.add(g["id"])
                    prev = old.get(g["id"])
                    if prev is not None:
                        same = {k: v for k, v in prev.items() if k not in ("signature", "revoked")}
                        if canonical(same) == canonical(g) and self._signed_now(prev):
                            g = {k: v for k, v in prev.items() if k != "revoked"}
                        else:
                            g = self._sign(g)
                    else:
                        g = self._sign(g)
                    if share.get("revoked"):
                        g["revoked"] = {"at": iso(share["revoked"]), "by": "the owner", "why": "Turned off by the owner."}
                    out.append(g)
            for u, g in old.items():
                if u not in now_ids:
                    if not self._signed_now(g):
                        rv = g.get("revoked")
                        g = self._sign({k: v for k, v in g.items() if k not in ("signature", "revoked")})
                        if rv is not None:
                            g["revoked"] = rv
                    if "revoked" not in g:
                        g = {**g, "revoked": {"at": iso(self.now()), "by": "the owner",
                                              "why": "The share was removed, or this part of it was taken away."}}
                    out.append(g)
            doc["grants"] = sorted(out, key=lambda g: g["id"])
            _write_json(path, doc)
            self._manifest()

    # ------------------------------------------------------------ history and actions
    def _stream_path(self, stream: str, t: float) -> str:
        return self.p("history", stream, datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m") + ".jsonl")

    def _head(self, stream: str) -> tuple[int, Optional[str]]:
        """The last line's number and hash in a stream, across months."""
        if stream in self._heads:
            return self._heads[stream]
        d = self.p("history", stream)
        head: tuple[int, Optional[str]] = (0, None)
        if os.path.isdir(d):
            for name in sorted((f for f in os.listdir(d) if f.endswith(".jsonl")), reverse=True):
                last = next(_lines_backwards(os.path.join(d, name)), None)
                if last is not None:
                    head = (int(json.loads(last)["n"]), sha(last))
                    break
        self._heads[stream] = head
        return head

    def _files(self, stream: str) -> tuple:
        d = self.p("history", stream)
        if not os.path.isdir(d):
            return ()
        out = []
        for name in sorted(f for f in os.listdir(d) if f.endswith(".jsonl")):
            st = os.stat(os.path.join(d, name))
            out.append((name, st.st_size, st.st_mtime_ns))
        return tuple(out)

    def forget_heads(self) -> None:
        """The history folder was replaced (set aside, adopted): read it again."""
        self._heads.clear()
        self._checked.clear()
        self._vstate.clear()

    def append_history(self, rows: list[dict], stream: str = "access") -> None:
        """Rows in order, each chained to the previous line. A row's `at` is when
        it happened; `recorded` is when it was written. A month past MONTH_BYTES keeps
        the owner's own lines and actions, and counts the rest in one line."""
        if not rows:
            return
        with self.lock:
            was_checked = self._checked.get(stream)
            fresh = was_checked is not None and was_checked[0] == self._files(stream)
            n, prev = self._head(stream)
            now = self.now()
            by_file: dict[str, list[bytes]] = {}
            sizes: dict[str, int] = {}
            dropped: dict[str, int] = {}
            for row in rows:
                at = row.get("at")
                t = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() if at else now
                path = self._stream_path(stream, t)
                if path not in sizes:
                    sizes[path] = os.path.getsize(path) if os.path.isfile(path) else 0
                what = row.get("what")
                if sizes[path] > MONTH_BYTES and (what in SPARE or (sizes[path] > MONTH_BYTES_ALL and what in LATE)):
                    dropped[path] = dropped.get(path, 0) + 1
                    continue
                n += 1
                line = {**row, "n": n, "recorded": iso(now), "prev": prev}
                b = json.dumps(line, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode("utf-8")
                prev = sha(b)
                sizes[path] += len(b) + 1
                by_file.setdefault(path, []).append(b)
            for path, k in dropped.items():
                n += 1
                line = {"at": iso(now), "what": "over_budget", "share": None, "n_left_out": k,
                        "n": n, "recorded": iso(now), "prev": prev}
                b = json.dumps(line, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode("utf-8")
                prev = sha(b)
                by_file.setdefault(path, []).append(b)
            for path, lines in by_file.items():
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "ab") as f:
                    f.write(b"\n".join(lines) + b"\n")
                    f.flush()
                    os.fsync(f.fileno())
            self._heads[stream] = (n, prev)
            if fresh:
                # Written on top of a chain checked whole: still whole, n lines long.
                self._checked[stream] = (self._files(stream), f"{n} lines, chain intact")

    def read_history(self, stream: str = "access", share_id: Optional[str] = None, limit: int = 50) -> list[dict]:
        """The newest `limit` lines (of one share), read from the end of the files."""
        d = self.p("history", stream)
        if not os.path.isdir(d):
            return []
        out: list[dict] = []
        for name in sorted((f for f in os.listdir(d) if f.endswith(".jsonl")), reverse=True):
            for ln in _lines_backwards(os.path.join(d, name)):
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if share_id is None or r.get("share") == share_id:
                    out.append(r)
                    if len(out) >= limit:
                        return list(reversed(out))
        return list(reversed(out))

    def verify_history(self, stream: str = "access") -> tuple[bool, str]:
        """The whole chain, checked (incrementally: what was checked before and has not
        changed is not read again). (intact, what to say). Under the lock: the walk's
        state is shared with the writers' own check, and two walks at once misread the chain."""
        with self.lock:
            r = self._verify(stream, None)
        return r["state"] in ("intact", "empty"), r["says"]

    def verify_chain(self, stream: str = "access", budget: Optional[int] = None, full: bool = False) -> dict:
        """Walk the chain from where the last walk stopped, at most `budget` bytes.
        Returns {"state": intact | broken | checking | empty, "says", "lines", "first", "last",
        "pruned_through", "where": {file, line, n, at} when broken, "done": bytes walked of all}."""
        with self.lock:
            if full:
                self._vstate.pop(stream, None)
            return self._verify(stream, budget)

    def _keys_by_kid(self) -> dict:
        out = {self.kid: self.pub_raw}
        for ev in self.events or []:
            try:
                pub = base64.urlsafe_b64decode(ev["pub"] + "=" * (-len(ev["pub"]) % 4))
            except (KeyError, ValueError, TypeError):
                continue
            out[kid_of(pub)] = pub
        return out

    def _prune_ok(self, row: dict) -> bool:
        """A pruning line carries its own signature, by one of this home's keys."""
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = self._keys_by_kid().get(row.get("kid"))
        sig = row.get("sig")
        if pub is None or not isinstance(sig, str):
            return False
        body = {k: row.get(k) for k in PRUNE_FIELDS}
        try:
            Ed25519PublicKey.from_public_bytes(pub).verify(
                base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)), PRUNE_CONTEXT + b"\x00" + canonical(body))
            return True
        except (InvalidSignature, ValueError, TypeError):
            return False

    def _verify(self, stream: str, budget: Optional[int]) -> dict:
        d = self.p("history", stream)
        files = []
        if os.path.isdir(d):
            for name in sorted(f for f in os.listdir(d) if f.endswith(".jsonl")):
                st_ = os.stat(os.path.join(d, name))
                files.append((name, st_.st_size, st_.st_mtime_ns))
        base = {"lines": 0, "first": None, "last": None, "pruned_through": None, "where": None, "done": 1.0}
        if not files:
            self._vstate.pop(stream, None)
            return {**base, "state": "empty", "says": "no history yet"}
        vs = self._vstate.get(stream)
        if vs is not None:
            # Still good while every file walked whole is as it was and the file the walk
            # stopped in has only grown (a broken one must not have changed at all).
            seen, fi = vs["files"], vs["fi"]
            upto = fi + 1 if vs["broken"] is not None else fi
            if (len(files) <= fi or [f[0] for f in files[:fi + 1]] != [f[0] for f in seen[:fi + 1]]
                    or files[:upto] != seen[:upto] or files[fi][1] < vs["off"]):
                vs = None
        if vs is None:
            vs = {"fi": 0, "off": 0, "fline": 0, "n": None, "prev": None, "lines": 0,
                  "start": None, "first_where": None, "anchors": {}, "broken": None}
            self._vstate[stream] = vs
        vs["files"] = files
        walked = 0
        out_of_budget = False
        while vs["broken"] is None:
            name, size, _ = files[vs["fi"]]
            try:
                with open(os.path.join(d, name), "rb") as f:
                    f.seek(vs["off"])
                    while True:
                        if budget is not None and walked >= budget:
                            out_of_budget = True
                            break
                        ln = f.readline()
                        if not ln.endswith(b"\n"):
                            break           # the end, or a line still being written
                        walked += len(ln)
                        where = {"file": name, "offset": vs["off"]}
                        vs["off"] += len(ln)
                        raw = ln.rstrip(b"\r\n")
                        if not raw.strip():
                            continue
                        vs["fline"] += 1
                        where["line"] = vs["fline"]
                        try:
                            row = json.loads(raw)
                        except ValueError:
                            vs["broken"] = {**where, "n": None, "at": None, "why": "this line is not readable"}
                            break
                        where.update(n=row.get("n"), at=row.get("at"))
                        if vs["n"] is None:
                            vs["start"], vs["first_where"] = (row.get("n"), row.get("prev")), where
                        elif row.get("n") != vs["n"] + 1:
                            vs["broken"] = {**where, "why": f"line number {row.get('n')} follows {vs['n']}: "
                                                            "lines are missing or were added"}
                            break
                        elif row.get("prev") != vs["prev"]:
                            vs["broken"] = {**where, "why": "the line before it was changed or removed"}
                            break
                        if row.get("what") == "pruned":
                            if not self._prune_ok(row):
                                vs["broken"] = {**where, "why": "a pruning line whose signature does not match"}
                                break
                            nx = row.get("next") or {}
                            vs["anchors"][(nx.get("n"), nx.get("prev"))] = row.get("through")
                        vs["n"], vs["prev"] = row.get("n"), sha(raw)
                        vs["lines"] += 1
            except FileNotFoundError:
                self._vstate.pop(stream, None)
                return {**base, "state": "checking", "says": "checking", "done": 0.0}
            if vs["broken"] is not None or out_of_budget or vs["off"] < size or vs["fi"] == len(files) - 1:
                break
            vs["fi"] += 1
            vs["off"] = vs["fline"] = 0
        out = {**base, "lines": vs["lines"], "first": (vs["start"] or (None,))[0], "last": vs["n"]}
        if vs["broken"] is not None:
            b = vs["broken"]
            out.update(state="broken", where=b, says=f"broken at line {b['line']} of {stream}/{b['file']}: {b['why']}")
            return out
        if out_of_budget:
            done = sum(f[1] for f in files[:vs["fi"]]) + vs["off"]
            out.update(state="checking", says="checking", done=round(done / (sum(f[1] for f in files) or 1), 3))
            return out
        start = vs["start"]
        if start is None:
            out.update(state="empty", says="no history yet")
        elif start == (1, None):
            out.update(state="intact", says=f"{vs['lines']} lines, chain intact")
        elif start in vs["anchors"]:
            through = vs["anchors"][start]
            out.update(state="intact", pruned_through=through,
                       says=f"{vs['lines']} lines from line {start[0]}, chain intact "
                            f"(earlier lines pruned through {through})")
        else:
            fw = vs["first_where"]
            out.update(state="broken", where={**fw, "why": "the lines before this one are missing, and no signed "
                                                             "pruning line says they were removed"},
                       says=f"broken at line {fw['line']} of {stream}/{fw['file']}: the lines before it are missing")
        return out

    def _check_stream(self, stream: str) -> str:
        """What the manifest says of a stream (the incremental check above)."""
        return self._verify(stream, None)["says"]

    # ------------------------------------------------------------ reading back, sizes, pruning
    def history_files(self, stream: str = "access") -> list[tuple[str, int]]:
        """(file name, bytes), oldest first."""
        d = self.p("history", stream)
        if not os.path.isdir(d):
            return []
        return [(f, os.path.getsize(os.path.join(d, f))) for f in sorted(os.listdir(d)) if f.endswith(".jsonl")]

    def iter_back(self, stream: str = "access", before: Optional[str] = None,
                  oldest_month: Optional[str] = None, newest_month: Optional[str] = None):
        """(position, line bytes) newest first, starting strictly before `before`
        ("YYYY-MM:offset"; None = the newest line). Months outside the range are
        never opened. Nothing is held in memory but a block of the current file."""
        d = self.p("history", stream)
        if not os.path.isdir(d):
            return
        names = sorted((f for f in os.listdir(d) if f.endswith(".jsonl")), reverse=True)
        cur_month, cur_end = None, None
        if before:
            cur_month, _, off = before.partition(":")
            try:
                cur_end = int(off)
            except ValueError:
                cur_end = None
        for name in names:
            m = month_of(name)
            if cur_month is not None and m > cur_month:
                continue
            if newest_month and m > newest_month:
                continue
            if oldest_month and m < oldest_month:
                return
            end = cur_end if m == cur_month else None
            try:
                for st_, ln in _lines_back_from(os.path.join(d, name), end):
                    yield f"{m}:{st_}", ln
            except FileNotFoundError:
                continue

    def prune_history(self, keep_from: str, stream: str = "access") -> Optional[dict]:
        """Remove whole month files older than `keep_from` ("YYYY-MM"), never the
        newest file, then write one signed, chained `pruned` line naming what was
        removed and where the chain now starts, so the rest stays verifiable.
        Returns that line, or None when there was nothing to remove."""
        with self.lock:
            files = self.history_files(stream)
            if not files:
                return None
            newest = files[-1][0]
            gone = [(f, b) for f, b in files if month_of(f) < keep_from and f != newest]
            if not gone:
                return None
            d = self.p("history", stream)
            rest = [f for f, _ in files if f not in {g for g, _ in gone}]
            nxt = None
            for f in rest:
                first = None
                with open(os.path.join(d, f), "rb") as fh:
                    for ln in fh:
                        if ln.strip():
                            first = json.loads(ln)
                            break
                if first is not None:
                    nxt = {"n": first.get("n"), "prev": first.get("prev")}
                    break
            removed = []
            for f, b in gone:
                with open(os.path.join(d, f), "rb") as fh:
                    data = fh.read()
                removed.append({"file": f, "bytes": b, "lines": sum(1 for x in data.splitlines() if x.strip()),
                                "sha256": sha(data)})
            n, prev = self._head(stream)
            if nxt is None:      # nothing left after the removed files: the chain goes on at this very line
                nxt = {"n": n + 1, "prev": prev}
            through = month_of(gone[-1][0])
            body = {"what": "pruned", "through": through, "removed": removed, "next": nxt, "kid": self.kid}
            sig = self.key.sign(PRUNE_CONTEXT + b"\x00" + canonical({k: body.get(k) for k in PRUNE_FIELDS}))
            now = self.now()
            row = {"at": iso(now), "share": None, **body, "sig": b64u(sig)}
        # The line first (chained to the head), then the files: a crash in between leaves
        # files a pruning line already names, which a later prune removes.
        self.append_history([row], stream)
        with self.lock:
            for f, _ in gone:
                try:
                    os.remove(os.path.join(d, f))
                except FileNotFoundError:
                    pass
            self._vstate.pop(stream, None)
            self._checked.pop(stream, None)
            self._manifest()
        return row

    def alive(self, t: float) -> None:
        """A heartbeat in state.json (not the history): when Xenia was last seen running."""
        _write_json(self.p("state.json"), {"alive_at": iso(t)})

    def last_alive(self) -> Optional[float]:
        st = _read_json(self.p("state.json")) or {}
        try:
            return datetime.strptime(st["alive_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError, TypeError):
            return None

    def record_action(self, at: str, thing_id: str, says: str, by: str, source: Optional[str] = None) -> None:
        """Something was done to a thing through a share: a record.action, performed.

        `by` is the holder who did it, so the transition is `declared` -- never
        `witnessed`: nobody witnesses their own act. It is `measured` only when
        Home Assistant saw the device's state change under this very call
        (`source` = the device's entity id)."""
        step = {"at": at, "by": by, "to": "performed", "kind": "measured" if source else "declared"}
        if source:
            step["source"] = source
        with self.lock:
            month = at[:7]
            if month not in self._action_n:
                # Once per month per start: what the record and the pending lines already hold.
                doc = _read_json(self.p("records", f"actions-{month}.json")) or {}
                have = len(doc.get("actions") or [])
                self._action_n[month] = max([have] + [_action_n(a) for m, a in self._pending_actions() if m == month])
            n = self._action_n[month] + 1
            action = {"id": f"a{month.replace('-', '')}-{n}",
                      "about": [{"id": self.thing_scifx_id(thing_id), "role": "subject"}],
                      "says": says, "state": "performed",
                      "log": [step]}
            os.makedirs(self.root, exist_ok=True)
            with open(self.p(ACTIONS_PENDING), "ab") as f:
                f.write(canonical({"month": month, "action": action}) + b"\n")
                f.flush()
                os.fsync(f.fileno())
            self._action_n[month] = n

    def _pending_actions(self) -> list[tuple[str, dict]]:
        """The actions not folded yet, in order. A line cut short by a crash is skipped."""
        out = []
        try:
            with open(self.p(ACTIONS_PENDING), "rb") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return out
        for ln in lines:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if (isinstance(e, dict) and isinstance(e.get("month"), str) and _MONTH_RE.match(e["month"])
                    and isinstance(e.get("action"), dict) and _action_n(e["action"]) > 0):
                out.append((e["month"], e["action"]))
        return out

    def fold_actions(self) -> None:
        """The pending actions into their month's record, and the manifest after them."""
        with self.lock:
            if self._fold_actions():
                self._manifest()

    def _fold_actions(self) -> bool:
        """Under the lock. True when a record changed. An action already in its record
        (a fold cut short by a crash) is not added twice: each one has its number."""
        path = self.p(ACTIONS_PENDING)
        pending = self._pending_actions()
        if not pending:
            if os.path.exists(path):
                os.remove(path)
            return False
        by_month: dict[str, list[dict]] = {}
        for month, a in pending:
            by_month.setdefault(month, []).append(a)
        for month, acts in by_month.items():
            mpath = self.p("records", f"actions-{month}.json")
            doc = _read_json(mpath) or {"scifx": FORMAT, "record": "actions",
                                        "id": f"{self.base}/records/actions-{month}", "of": self.base,
                                        "why": "What was done to things in this home through a share.",
                                        "actions": []}
            have = len(doc["actions"])
            for a in acts:
                n = _action_n(a)
                if n <= have and canonical(doc["actions"][n - 1]) == canonical(a):
                    continue                          # already folded before a crash
                if n != have + 1:                     # the record changed under it (a restore): next number
                    a = {**a, "id": f"a{month.replace('-', '')}-{have + 1}"}
                doc["actions"].append(a)
                have += 1
            self._action_n[month] = max(self._action_n.get(month, 0), have)
            _write_json(mpath, doc)
        os.remove(path)
        return True

    # ------------------------------------------------------------ received
    def put_received(self, link_id: str, sender: dict, things: list[dict]) -> None:
        """What another home shared with this one, as a .scifx slice: the sender's
        identities for the things, and where they answer here."""
        with self.lock:
            if link_id in self._forgotten:   # a sync that finished after the link was removed
                return
            d = self.p("received", slug(link_id))
            doc = {"scifx": FORMAT, "record": "things", "id": f"{sender['id']}/records/things", "of": sender["id"],
                   "why": "Things another home shared with this one. Their identities are that home's.",
                   "things": things}
            _write_json(os.path.join(d, "records", "things.json"), doc)
            man = {"scifx": FORMAT, "profile": PROFILE,
                   "id": sender["id"], "name": sender.get("name") or "Shared home", "owner": None,
                   "kind": "home.slice", "created": iso(self.now()),
                   "identity": {"received_by": self.base, "key": sender.get("key")},
                   "description": {"things": _ref("scifx:/records/things", "records/things.json", doc)}}
            _write_json(os.path.join(d, "home.scifx"), sealed(man, iso(self.now())))

    def forget_received(self, link_id: str) -> None:
        # Under the same lock as put_received: unlocked, a removal in the middle of
        # a write left a manifest pointing at a things.json that was gone.
        import shutil
        with self.lock:
            self._forgotten.add(link_id)
            shutil.rmtree(self.p("received", slug(link_id)), ignore_errors=True)

    # ------------------------------------------------------------ manifest
    def _manifest(self) -> None:
        """home.scifx: the four words and the seal. Each file the home keeps is a reference
        (`ref`, `at`, `hash`, `hash_of`) under the word it answers to."""
        identity: dict[str, Any] = {"authority": self.authority,
                                    "keys": [{"kid": self.kid, "alg": "ed25519", "pub": b64u(self.pub_raw),
                                              "role": "issuer"}]}
        description: dict[str, Any] = {}
        permissions: dict[str, Any] = {}
        history: dict[str, Any] = {}
        rels = ["home.memory.json"]
        if os.path.isdir(self.p("records")):
            rels += [f"records/{f}" for f in sorted(os.listdir(self.p("records"))) if f.endswith(".json")]
        for rel in rels:
            full = self.p(*rel.split("/"))
            try:
                st_ = os.stat(full)
            except OSError:
                continue
            seen = self._refs.get(full)
            if seen is not None and seen[0] == (st_.st_size, st_.st_mtime_ns):
                ident, h = seen[1], seen[2]           # not written since it was hashed
            else:
                doc = _read_json(full)
                if doc is None:
                    continue
                ident = doc.get("id") if isinstance(doc, dict) else None
                h = fingerprint(doc)
                self._refs[full] = ((st_.st_size, st_.st_mtime_ns), ident, h)
            name = rel.rsplit("/", 1)[-1][:-len(".json")]
            rid = "scifx:/" + ident[len(self.base) + 1:] if isinstance(ident, str) and ident.startswith(self.base + "/") \
                else "scifx:/" + rel[:-len(".json")]
            ref = {"ref": rid, "at": rel, "hash": h, "hash_of": "canonical"}
            if name == "keys":
                last = self.events[-1] if self.events else {}
                ref["x-scifx:hint"] = {"n": last.get("n"), "inception": (self.events or [{}])[0].get("kid"),
                                       "says": "The name comes from the first key. Each event commits to the next key."}
                identity["key_events"] = ref
            elif name == "grants":
                permissions["grants"] = ref
            elif name.startswith("actions-"):
                history[name] = ref
            elif name == "home.memory":
                description["memory"] = ref
            else:
                description[name] = ref
        if self.events:
            identity["next"] = self.events[-1].get("next")
        streams = {}
        hdir = self.p("history")
        if os.path.isdir(hdir):
            for s in sorted(os.listdir(hdir)):
                v = self._verify(s, None)
                streams[s] = {"at": f"history/{s}/", "says": v["says"]}
                if v.get("pruned_through"):
                    # Older months were removed (the owner's retention); a signed `pruned` line
                    # in the stream names them and where the chain goes on.
                    streams[s]["starts_at"] = v.get("first")
                    streams[s]["pruned_through"] = v["pruned_through"]
        history["streams"] = streams
        prev = _read_json(self.p("home.scifx")) or {}
        aka = self._aliases(prev)
        if aka:
            identity["also_known_as"] = aka
        man = {"scifx": FORMAT, "profile": PROFILE,
               "id": self.base, "name": self.owner or "Home", "owner": self.owner, "kind": "home",
               "created": prev.get("created") or iso(self.now()),
               "identity": identity, "description": description, "permissions": permissions, "history": history}
        _write_json(self.p("home.scifx"), sealed(man, iso(self.now())))

    def _aliases(self, prev: dict) -> list[dict]:
        """Earlier names of this home, each signed by its key. Records and
        history written under an old name are never rewritten (the history is
        hash-chained); the signed alias is what makes them still this home's."""
        l0 = prev.get("identity") or {}
        # Only names a key of THIS home's key log derives (a key's own
        # authority). A manifest left by another
        # key (a box rebuilt with a new key over an old scifx/ folder) must not let
        # the new key sign itself into the old name: taking an old name over is a
        # rotation the old line committed to.
        from .identity import authority_from_pubkey
        pubs = []
        for ev in self.events or []:
            try:
                pubs.append(base64.urlsafe_b64decode(ev["pub"] + "=" * (-len(ev["pub"]) % 4)))
            except (KeyError, ValueError, TypeError):
                continue
        if not pubs:
            prev_pub = ((l0.get("keys") or [{}])[0] or {}).get("pub")
            if prev_pub and prev_pub != b64u(self.pub_raw):
                return []
            pubs = [self.pub_raw]
        ours = {authority_from_pubkey(p) for p in pubs if len(p) == 32}
        old = {a.get("authority") for a in l0.get("also_known_as") or [] if a.get("authority")}
        if l0.get("authority"):
            old.add(l0["authority"])
        old &= ours
        old.discard(self.authority)
        out = []
        for a in sorted(old):
            sig = self.key.sign(ALIAS_CONTEXT + b"\x00" + a.encode("ascii") + b"\x00" + self.authority.encode("ascii"))
            out.append({"authority": a, "id": f"scifx://{a}", "over": ALIAS_CONTEXT.decode("ascii"),
                        "kid": self.kid, "sig": b64u(sig)})
        return out

    def refresh_manifest(self) -> None:
        with self.lock:
            os.makedirs(self.root, exist_ok=True)
            self._write_keys()
            self._fold_actions()
            self._manifest()

    # ------------------------------------------------------------ keys
    def _write_keys(self) -> None:
        """records/keys.json: the key event log, public. Rewritten only when it grew."""
        if not self.events:
            return
        path = self.p("records", "keys.json")
        doc = {"scifx": FORMAT, "record": "keys", "id": f"{self.base}/records/keys", "of": self.base,
               "why": "This home's key events: the first key names the home; each event commits to the next "
                      "key by its hash, so a lost or stolen key can be replaced without changing the name.",
               "events": self.events}
        if canonical(_read_json(path)) != canonical(doc):
            _write_json(path, doc)

    def rekey(self, key: Any, pub_raw: bytes, authority: str, events: list) -> None:
        """A new key (rotation, recovery) or a new committed next key: keys.json, every
        grant signed again by the key in force, the manifest. History is never rewritten."""
        with self.lock:
            changed = pub_raw != self.pub_raw
            self.key, self.pub_raw, self.kid, self.events = key, pub_raw, kid_of(pub_raw), list(events)
            self.authority, self.base = authority, f"scifx://{authority}"
            os.makedirs(self.root, exist_ok=True)
            self._write_keys()
            path = self.p("records", "grants.json")
            doc = _read_json(path)
            if changed and doc and doc.get("grants"):
                out = []
                for g in doc["grants"]:
                    rv = g.get("revoked")
                    ng = self._sign({k: v for k, v in g.items() if k not in ("signature", "revoked")})
                    if rv is not None:
                        ng["revoked"] = rv
                    out.append(ng)
                doc["grants"] = out
                _write_json(path, doc)
            self._manifest()

    def end_grants(self, why: str) -> list[dict]:
        """After a recovery: every grant still in force ends (its share was on the lost box).
        Returns what each one was, so the owner can send new links."""
        with self.lock:
            path = self.p("records", "grants.json")
            doc = _read_json(path)
            if not doc:
                return []
            ended, seen = [], set()
            for g in doc.get("grants") or []:
                if "revoked" in g:
                    continue
                g["revoked"] = {"at": iso(self.now()), "by": "the owner", "why": why}
                sid = g["id"].rsplit("/", 1)[-1].rsplit("-", 1)[0]
                if sid not in seen:
                    seen.add(sid)
                    h = g.get("holder") or {}
                    ended.append({"share": sid, "says": h.get("says") or g.get("reason"), "kind": h.get("kind")})
            _write_json(path, doc)
            self._manifest()
            return ended

    def authority_on_disk(self) -> Optional[str]:
        return authority_of_record(_read_json(self.p("home.scifx")))

    def set_aside(self, tag: str) -> Optional[str]:
        """Move the folder out of the way, never deleted: `<root>.before-<tag>`."""
        with self.lock:
            if not os.path.isdir(self.root):
                return None
            dest = f"{self.root}.before-{tag}"
            n = 1
            while os.path.exists(dest):
                n += 1
                dest = f"{self.root}.before-{tag}-{n}"
            os.replace(self.root, dest)
            self.forget_heads()
            return dest

    @staticmethod
    def read_export(zip_bytes: bytes) -> tuple[dict, Optional[list], dict]:
        """An `Export my home` zip -> (its manifest, its key events, {relative path: bytes}).
        Raises ValueError with a sentence."""
        try:
            z = zipfile.ZipFile(io.BytesIO(zip_bytes))
        except (zipfile.BadZipFile, ValueError) as err:
            raise ValueError("That is not an Export my home zip.") from err
        files = {}
        total = 0
        for info in z.infolist():
            name = info.filename.replace(chr(92), "/")
            if info.is_dir() or not name.startswith("home.scifx/"):
                continue
            rel = name[len("home.scifx/"):]
            parts = rel.split("/")
            if not rel or rel == "HASHES.txt" or any(x in ("", ".", "..") for x in parts) or ":" in rel:
                continue
            total += info.file_size
            if total > 500_000_000:
                raise ValueError("That export is too big.")
            files[rel] = z.read(info)
        try:
            man = json.loads(files["home.scifx"])
        except (KeyError, ValueError) as err:
            raise ValueError("That zip has no home manifest.") from err
        ev = None
        if "records/keys.json" in files:
            try:
                ev = json.loads(files["records/keys.json"]).get("events")
            except ValueError:
                ev = None
        return man, ev, files

    def adopt(self, files: dict) -> None:
        """Write an exported folder's files in as this home's folder (after `set_aside`)."""
        with self.lock:
            for rel, b in files.items():
                full = self.p(*rel.split("/"))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as f:
                    f.write(b)
            self.forget_heads()

    def find_aside(self, authority: str) -> Optional[tuple[dict, Optional[list], dict]]:
        """The newest folder set aside next to this one (`<root>.before-*`) that is the
        home named `authority`: (manifest, key events, {relative path: bytes})."""
        parent, base = os.path.split(self.root)
        best = None
        for name in os.listdir(parent) if os.path.isdir(parent) else []:
            full = os.path.join(parent, name)
            if not name.startswith(base + ".before-") or not os.path.isdir(full):
                continue
            man = _read_json(os.path.join(full, "home.scifx")) or {}
            if authority_of_record(man) != authority:
                continue
            t = os.path.getmtime(full)
            if best is None or t > best[0]:
                best = (t, full, man)
        if best is None:
            return None
        files = {}
        for d, _, fs in os.walk(best[1]):
            rel_d = os.path.relpath(d, best[1])
            if rel_d.split(os.sep)[0] == "exports":
                continue
            for f in fs:
                if f.endswith(".tmp"):
                    continue
                full = os.path.join(d, f)
                with open(full, "rb") as fh:
                    files[os.path.relpath(full, best[1]).replace(os.sep, "/")] = fh.read()
        ev = (_read_json(os.path.join(best[1], "records", "keys.json")) or {}).get("events")
        return best[2], ev if isinstance(ev, list) else None, files

    def foreign(self, names: set) -> Optional[str]:
        """The folder on disk belongs to another home (its authority is none of `names`):
        that authority, else None. Such a folder is set aside, never written over."""
        a = self.authority_on_disk()
        return a if a and a not in names else None

    # ------------------------------------------------------------ export
    def export(self) -> tuple[str, bytes]:
        """`Export my home`: the whole folder (without earlier exports) as one
        zip, with HASHES.txt. Nothing secret is in the folder to begin with."""
        with self.lock:
            if self._fold_actions():
                self._manifest()
            buf = io.BytesIO()
            hashes = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for d, _, fs in os.walk(self.root):
                    rel_d = os.path.relpath(d, self.root)
                    if rel_d.split(os.sep)[0] == "exports":
                        continue
                    for f in sorted(fs):
                        if f.endswith(".tmp"):
                            continue
                        full = os.path.join(d, f)
                        rel = os.path.relpath(full, self.root).replace("\\", "/")
                        b = open(full, "rb").read()
                        z.writestr(f"home.scifx/{rel}", b)
                        hashes.append(f"{sha(b)}  {rel}")
                z.writestr("home.scifx/HASHES.txt", "\n".join(sorted(hashes, key=lambda x: x[66:])) + "\n")
            name = f"home-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.scifx.zip"
            return name, buf.getvalue()
