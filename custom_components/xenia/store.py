"""The owner's side: shares on disk, the home's key, the access ledger.

Shares live in `.storage/xenia.shares` (Home Assistant's own store, written
atomically). Each one is signed with the home's Ed25519 key; a share whose
signature no longer matches was edited outside Home Assistant and is refused
(`bad_signature`), never silently trusted.

The key lives in `.storage/xenia.key` with its key event log (recovery.py): the
authority comes from the FIRST key, so a rotation (a recovery kit, a stolen box)
keeps the home's name and every scifx id. The committed next key's private half stays
here only until the owner says the kit is saved.

Every write of the shares also writes the rollback guard's journal (recovery.py).
A load that finds older shares than the journal knew -- an older backup put back
-- revokes again what was revoked since, and pauses the control shares the home
can't vouch for until the owner confirms them.

The ledger is the home's .scifx history (`<config>/scifx/history/access/`):
one line per open, action, refusal and edit, each chained to the line before
(scifx_home.py). It is for the owner to read. It never holds a secret. Lines
logged before the folder is ready wait in memory until it is.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from . import grant as G
from . import recovery as R
from .const import (ACTIVITY_STORE_KEY, DOMAIN, GUARD_FILE, KEY_STORE, LINK_STORE_KEY, PRESET_STORE_KEY, STORE_KEY,
                    STORE_VERSION)
from .identity import authority_from_pubkey
from .scifx_home import authority_of_record

_LOGGER = logging.getLogger(__name__)
MAX_VALUE = 200            # characters of one value in a history line
REFUSED_LINES = 30         # refusal lines per share per REFUSED_WINDOW; the rest are counted
REFUSED_WINDOW = 600.0


def _cap(v: Any) -> Any:
    """A history value of bounded size: long text is cut, anything not plain is
    written as its cut text."""
    if isinstance(v, (bool, int, float)) or v is None:
        return v
    if isinstance(v, (list, dict)):
        try:
            if len(json.dumps(v)) <= MAX_VALUE:
                return v
        except (TypeError, ValueError):
            pass
    v = v if isinstance(v, str) else str(v)
    return v if len(v) <= MAX_VALUE else v[:MAX_VALUE] + "…"


class ShareStore:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store = Store(hass, STORE_VERSION, STORE_KEY, private=True)
        self._kstore: Store = Store(hass, STORE_VERSION, KEY_STORE, private=True)
        self.shares: dict[str, G.Share] = {}
        self.bad: set[str] = set()          # shares that failed their signature: never signed again
        self.key: Optional[Ed25519PrivateKey] = None
        self.pub_raw: bytes = b""
        self.authority = ""
        self.events: list[dict] = []        # the key event log (recovery.py)
        self._kd: dict = {}                 # what xenia.key holds
        self._listeners: list[Callable[[str], None]] = []
        self.guard_path = hass.config.path(*GUARD_FILE.split("/"))
        self._pending: list[str] = []
        self._writing = False
        self._tally: dict[tuple[str, str], int] = {}
        self._tally_since: Optional[float] = None
        self._refused: dict[str, list[float]] = {}
        self._scifx = None     # ScifxHome, set by __init__ once the key is loaded
        # The rollback guard
        self.gen = 0
        self.paused: dict[str, dict] = {}    # share id -> {"since", "from", "why"}
        self.restore: Optional[dict] = None  # the last restore found, kept until the owner clears it
        self.newer_events: Optional[list] = None   # a longer key log the journal knew (key rolled back)
        self._deleted: dict[str, float] = {}
        self._on_again: dict[str, float] = {}   # share id -> when the owner turned it on again
        self._in_backup: Optional[dict] = None
        self._flush_lock = asyncio.Lock()
        self._later = None
        self._final = None

    # --------------------------------------------------------------- load
    async def _load_key(self) -> None:
        kd = await self._kstore.async_load() or {}
        if kd.get("ed25519"):
            self.key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(kd["ed25519"]))
        else:
            self.key = Ed25519PrivateKey.generate()
            kd = {"ed25519": R.priv_raw(self.key).hex()}
        self.pub_raw = R.pub_of(self.key)
        if not kd.get("events"):
            # The first start since key events exist: the key in use now is the
            # inception, so the authority stays exactly what it was.
            nxt = Ed25519PrivateKey.generate()
            kd["events"] = [R.inception(self.key, R.pub_of(nxt))]
            kd["pending_next"] = R.priv_raw(nxt).hex()
            await self._kstore.async_save(kd)
        self._kd = kd
        self.events = kd["events"]
        try:
            state = R.verify_log(self.events)
            self.authority = state.authority
            if state.pub != self.pub_raw:
                _LOGGER.error("Xenia: this home's key is not the one its key events say is in force")
        except ValueError as err:
            _LOGGER.error("Xenia: this home's key events do not verify (%s)", err)
            self.authority = authority_from_pubkey(self.pub_raw)

    async def async_load(self) -> None:
        await self._load_key()
        data = await self._store.async_load() or {}
        for d in data.get("shares", []):
            try:
                s = G.Share.from_dict(d)
            except TypeError:
                _LOGGER.warning("Xenia: skipped an unreadable share")
                continue
            self.shares[s.id] = s
        await self._guard_on_load(data)
        await self.async_flush()
        self._final = self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, self._final_write)

    async def _final_write(self, _ev=None) -> None:
        self._final = None
        await self.async_flush()

    async def _guard_on_load(self, data: dict) -> None:
        """Older shares than this box last wrote: put revokes back, pause what can't be vouched for."""
        j = await self.hass.async_add_executor_job(R.read_journal, self.guard_path)
        guard = data.get("guard") or {}
        self.gen = int(data.get("gen") or 0)
        self.restore = guard.get("restore")
        self._on_again = {k: float(v) for k, v in (guard.get("on_again") or {}).items()
                          if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if j is not None and j.get("authority") == self.authority:
            self._deleted = dict(j.get("deleted") or {})
            self.gen = max(self.gen, int(j.get("gen") or 0))
            for k, v in (j.get("on_again") or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    self._on_again[k] = max(float(v), self._on_again.get(k, 0.0))
        plan = R.judge_restore(int(data.get("gen") or 0), data.get("in_backup"), data.get("saved_at"),
                               self.authority, self.events, self.shares, j)
        paused = {k: v for k, v in (guard.get("paused") or {}).items() if isinstance(v, dict)}
        if plan.restored:
            t = G.now()
            # Only a share that still carries this home's signature is signed again here:
            # one changed on disk stays refused, whatever the restore does to it.
            pub = self.key.public_key()
            good = {sid for sid in set(plan.revoke) | set(plan.reopen) | set(plan.rekey)
                    if G.verify(pub, self.shares[sid])}
            for sid in plan.revoke:
                s = self.shares[sid]
                s.revoked = t
                if sid in good:
                    s.signature = G.sign(self.key, s)
                paused.pop(sid, None)
            for sid in plan.reopen:
                if sid not in good:
                    continue
                s = self.shares[sid]
                s.revoked = None
                s.signature = G.sign(self.key, s)
            for sid in plan.rekey:
                # The backup's secret is older than the one the owner left: a newly made
                # one, so a link handed out before the new one never works again.
                s = self.shares[sid]
                G.new_link(s, t, by="restore")
                if sid in good:
                    s.signature = G.sign(self.key, s)
            for sid, n in (plan.uses or {}).items():
                self.shares[sid].uses = max(self.shares[sid].uses, n)
            why = "key" if plan.key_rolled_back else "restored"
            for sid in plan.pause:
                paused.setdefault(sid, {"since": R.iso(t), "from": plan.since, "why": why})
            for sid in plan.lost:
                self._deleted.setdefault(sid, t)
            if plan.key_rolled_back:
                self.newer_events = j.get("events")
            self.restore = {"from": plan.since, "found": R.iso(t), "known": plan.known,
                            "revoked": list(plan.revoke), "paused": list(plan.pause), "lost": len(plan.lost),
                            "reopened": list(plan.reopen), "rekeyed": list(plan.rekey),
                            "key_rolled_back": plan.key_rolled_back}
            self.log("restore_found", None, since=plan.since, known=plan.known, revoked=len(plan.revoke),
                     paused=len(plan.pause), lost=len(plan.lost), key=plan.key_rolled_back or None,
                     reopened=len(plan.reopen) or None, rekeyed=len(plan.rekey) or None)
            for sid in plan.revoke:
                self.log("revoked_again", sid, why="revoked after the restored backup was made")
            for sid in plan.reopen:
                self.log("reopened", sid, why="turned on again after the restored backup was made")
            for sid in plan.rekey:
                self.log("new_link_restored", sid, why="a new link was made after the restored backup")
            for sid in plan.pause:
                self.log("paused", sid, why=why)
            _LOGGER.warning("Xenia: shares restored from %s: %d revoked again, %d control share(s) paused "
                            "until the owner confirms them", plan.since, len(plan.revoke), len(plan.pause))
        self.paused = {}
        for sid, info in paused.items():
            s = self.shares.get(sid)
            if s is not None and s.revoked is None:
                R.pause(s)
                self.paused[sid] = info

    def verified(self, share: G.Share) -> bool:
        if share.id in self.bad:
            return False
        if G.verify(self.key.public_key(), share):
            return True
        self.bad.add(share.id)
        return False

    def _can_sign(self, share: G.Share) -> None:
        """A share that failed its signature stays refused: an edit, a rename or a
        delete of one of its devices does not sign it again. Raises ValueError."""
        if not self.verified(share):
            raise ValueError("This share was changed outside Home Assistant, so it is refused. "
                             "Turn it off and make a new one.")

    @property
    def pub_hex(self) -> str:
        return self.pub_raw.hex()

    # --------------------------------------------------------------- write
    def _data(self) -> dict:
        self.gen += 1
        data = {"shares": [s.to_dict() for s in self.shares.values()], "gen": self.gen,
                "saved_at": R.iso(), "guard": {"paused": dict(self.paused), "restore": self.restore,
                                               "on_again": dict(self._on_again)}}
        if self._in_backup:
            data["in_backup"] = dict(self._in_backup)
        return data

    def _schedule(self) -> None:
        if self._later is None:
            self._later = async_call_later(self.hass, 1.0, self._delayed)

    async def _delayed(self, _now=None) -> None:
        self._later = None
        await self.async_flush()

    async def async_flush(self) -> None:
        """Write the shares, THEN the guard's journal: a crash in between leaves the
        journal behind the shares (harmless), never ahead of them (a false restore)."""
        if self._later is not None:
            self._later()
            self._later = None
        async with self._flush_lock:
            data = self._data()
            await self._store.async_save(data)
            j = R.journal(self.gen, self.authority, self.events, list(self.shares.values()), self._deleted,
                          on_again={k: v for k, v in self._on_again.items() if k in self.shares})
            try:
                await self.hass.async_add_executor_job(R.write_journal, self.guard_path, j)
            except OSError:
                _LOGGER.warning("Xenia could not write its rollback guard (%s)", self.guard_path)

    async def async_close(self) -> None:
        if self._final is not None:
            self._final()
            self._final = None
        await self.async_flush()

    # --------------------------------------------------------------- backups
    async def async_backup_begin(self) -> None:
        """Home Assistant is about to copy the config folder: whatever reads these
        shares back later knows they came from a backup made now."""
        self._in_backup = {"at": R.iso(), "gen": self.gen + 1}
        await self.async_flush()

    async def async_backup_end(self) -> None:
        self._in_backup = None
        await self.async_flush()

    # --------------------------------------------------------------- the guard
    def paused_info(self, sid: str) -> Optional[dict]:
        return self.paused.get(sid)

    async def async_confirm(self, sids: list[str]) -> list[str]:
        """The owner vouches for these paused shares: they control again."""
        done = []
        for sid in sids:
            if self.paused.pop(sid, None) is None:
                continue
            s = self.shares.get(sid)
            if s is not None:
                R.unpause(s)
            done.append(sid)
            self.log("confirmed", sid)
        if not self.paused and self.restore is not None:
            self.restore = None
        if done:
            await self.async_flush()
            for sid in done:
                self._changed(sid)
        return done

    async def async_clear_restore(self) -> None:
        if self.restore is not None and not self.paused:
            self.restore = None
            await self.async_flush()

    def subscribe(self, cb: Callable[[str], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    def _changed(self, sid: str) -> None:
        for cb in list(self._listeners):
            try:
                cb(sid)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Xenia listener failed")

    async def async_create(self, share: G.Share) -> None:
        share.signature = G.sign(self.key, share)
        self.shares[share.id] = share
        await self.async_flush()
        self._changed(share.id)

    async def async_revoke(self, sid: str) -> Optional[G.Share]:
        s = self.shares.get(sid)
        if s is None or s.revoked is not None:
            return s
        s.revoked = G.now()
        s.signature = G.sign(self.key, s)
        if self.paused.pop(sid, None) is not None:
            R.unpause(s)
        await self.async_flush()
        self._changed(sid)
        return s

    async def async_delete(self, sid: str) -> bool:
        if self.shares.pop(sid, None) is None:
            return False
        self.paused.pop(sid, None)
        self._on_again.pop(sid, None)
        self._deleted[sid] = G.now()
        await self.async_flush()
        self._changed(sid)
        return True

    async def async_turn_on_again(self, sid: str) -> Optional[G.Share]:
        """"Turn on again": the SAME share, the same link, working again. An owner act of
        its own, written to the rollback guard's journal with the shares, so a later
        restore of a backup made while it was off brings it back on, and one made before
        it was turned off does not turn it on. Raises ValueError."""
        s = self.shares.get(sid)
        if s is None:
            return None
        self._can_sign(s)
        if s.revoked is None:
            raise ValueError("This share is not turned off.")
        s.revoked = None
        s.signature = G.sign(self.key, s)
        self._on_again[sid] = G.now()
        await self.async_flush()
        self._changed(sid)
        return s

    async def async_new_link(self, sid: str, turn_on: bool = False, by: str = "panel",
                             renew: bool = False) -> tuple[G.Share, str, dict]:
        """"New link" (turn_on False: a share that is on) and "Turn on with a new link"
        (turn_on True: a share that was turned off; with `renew`, an end that passed or
        opens used up start again, for the switch). The SAME share under a newly made
        secret (grant.new_link). Written to the rollback guard's journal before it returns,
        so a restore of an older backup never brings the old secret back; turning on is
        kept as the owner's act like Turn on again. Raises ValueError."""
        s = self.shares.get(sid)
        if s is None:
            raise ValueError("No such share.")
        self._can_sign(s)
        t = G.now()
        if turn_on:
            if s.revoked is None and not renew:
                raise ValueError("This share is not turned off.")
        elif s.revoked is not None:
            raise ValueError("This share is turned off. Turn it on with a new link instead.")
        secret, dropped = G.new_link(s, t, by)
        if turn_on and s.revoked is not None:
            s.revoked = None
            self._on_again[sid] = t
        dropped["renewed"] = G.renew_ended(s, t) if renew else []
        s.edited = t
        s.signature = G.sign(self.key, s)
        await self.async_flush()
        self._changed(sid)
        return s, secret, dropped

    async def async_save_share(self, share: G.Share) -> None:
        """After the owner edits a share (scope, time, people, sign-in): sign it
        again, write it, and tell open pages and connected homes. A paused share
        stays paused: an edit is not a confirmation. Raises ValueError for a share
        that failed its signature before this change."""
        if share.id in self.bad:
            self._can_sign(share)
        share.signature = G.sign(self.key, share)
        await self.async_flush()
        self._changed(share.id)

    def poke(self, sid: str) -> None:
        """Nothing stored changed, but what the share shows did (its dashboard
        was saved): open pages and connected homes read it again."""
        self._changed(sid)

    def touch(self) -> None:
        """Sessions or counters changed: write soon, no need to wait."""
        self._schedule()

    def resign(self, share: G.Share) -> None:
        """After a change Xenia itself made (an entity renamed under a share). A share
        that failed its signature before is left as it is: still refused."""
        if share.id in self.bad:
            return
        share.signature = G.sign(self.key, share)
        self._schedule()

    # --------------------------------------------------------------- the key
    def key_state(self) -> R.LogState:
        return R.verify_log(self.events)

    def kit_saved(self) -> bool:
        return bool((self._kd.get("kit") or {}).get("saved_at"))

    def kit_info(self) -> dict:
        """For the panel: is there a saved recovery kit? (Never the key, never a passphrase.)"""
        kit = self._kd.get("kit") or {}
        try:
            st = self.key_state()
            n, kid, first = st.n, R.kid_of(st.pub), R.kid_of(st.inception)
        except ValueError:
            n, kid, first = None, R.kid_of(self.pub_raw), None
        state = "saved" if kit.get("saved_at") else ("made" if kit.get("made_at") else "none")
        return {"state": state, "made_at": kit.get("made_at"), "saved_at": kit.get("saved_at"),
                "events": len(self.events), "n": n, "kid": kid, "inception_kid": first,
                "rotated_at": next((e["at"] for e in reversed(self.events) if e.get("type") == "rotation"), None),
                "key_rolled_back": bool(self.newer_events),
                "says": {"none": "No recovery kit yet.",
                         "made": "Recovery kit made, not yet confirmed as saved.",
                         "saved": "Recovery kit saved."}[state]}

    async def _save_key(self) -> None:
        self._kd["ed25519"] = R.priv_raw(self.key).hex()
        self._kd["events"] = self.events
        await self._kstore.async_save(self._kd)

    def _kit_name(self) -> str:
        from datetime import datetime, timezone
        return "xenia-recovery-kit-%s-%s.json" % (self.authority.split(".")[0][:8],
                                                  datetime.now(timezone.utc).strftime("%Y-%m-%d"))

    async def async_make_kit(self, passphrase: str, home: str = "") -> tuple[str, bytes, str]:
        """A kit for the committed next key. While the owner has not confirmed a kit,
        the same next key is encrypted again; after that, a new next key is committed
        (a `recommit`, signed by the key in force)."""
        if len((passphrase or "").strip()) < R.MIN_PASSPHRASE:
            raise ValueError(f"Use a passphrase of at least {R.MIN_PASSPHRASE} characters.")
        events = list(self.events)
        if self._kd.get("pending_next"):
            nxt = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(self._kd["pending_next"]))
            if R.digest(R.pub_of(nxt)) != self.key_state().next:
                nxt = None
        else:
            nxt = None
        if nxt is None:
            nxt = Ed25519PrivateKey.generate()
            events.append(R.recommit(events, self.key, R.pub_of(nxt)))
        raw, check = await self.hass.async_add_executor_job(R.make_kit, nxt, passphrase, events, home)
        self.events = events
        self._kd["pending_next"] = R.priv_raw(nxt).hex()
        self._kd["kit"] = {"made_at": R.iso(), "check": check}
        await self._save_key()
        await self._rekeyed()
        self.log("kit_made", None, n=len(events) - 1)
        return self._kit_name(), raw, check

    async def async_confirm_kit(self, check: str) -> bool:
        """The owner typed the kit's check word back: it is saved, and the next key's
        private half leaves this box for good."""
        kit = self._kd.get("kit") or {}
        if not kit.get("check") or (check or "").strip().lower() != kit["check"]:
            return False
        kit["saved_at"] = R.iso()
        self._kd["kit"] = kit
        self._kd.pop("pending_next", None)
        await self._save_key()
        self.log("kit_saved", None)
        return True

    async def async_rotate(self, kit_bytes: Any, passphrase: str, why: str, new_passphrase: Optional[str],
                           home: str = "", recovering: bool = False) -> dict:
        """The kit's key becomes this home's key; a new next key and a new kit are made.
        Every share is signed again by the new key. Returns the new kit."""
        np_ = new_passphrase or passphrase
        if len((np_ or "").strip()) < R.MIN_PASSPHRASE:
            raise ValueError(f"Use a passphrase of at least {R.MIN_PASSPHRASE} characters for the new kit.")
        new_key, kit = await self.hass.async_add_executor_job(R.open_kit, kit_bytes, passphrase)
        if recovering:
            if kit.get("authority") == self.authority:
                raise ValueError("This box already is that home. Use Rotate key now instead.")
        elif kit.get("authority") != self.authority:
            raise ValueError("This kit is for another home.")
        others = [self.events if not recovering else None, self.newer_events, self._recovery_log]
        events = list(R.best_log(kit, others))
        state = R.verify_log(events)
        old = self.key if state.pub == self.pub_raw else None
        nxt = Ed25519PrivateKey.generate()
        events.append(R.rotation(events, new_key, R.pub_of(nxt), why, old_key=old))
        raw, check = await self.hass.async_add_executor_job(R.make_kit, nxt, np_, events, home)
        good = [s for s in self.shares.values() if self.verified(s)]     # a refused share stays refused
        self.key, self.pub_raw, self.events = new_key, R.pub_of(new_key), events
        self.authority = R.verify_log(events).authority
        self.newer_events = None
        self._kd["pending_next"] = R.priv_raw(nxt).hex()
        self._kd["kit"] = {"made_at": R.iso(), "check": check}
        for s in good:
            s.signature = G.sign(self.key, s)
        await self._save_key()
        await self.async_flush()
        await self._rekeyed()
        self.log("key_rotated", None, n=len(events) - 1, why=why, recovered=recovering or None)
        for sid in list(self.shares):
            self._changed(sid)
        return {"name": self._kit_name(), "kit": raw, "check": check, "n": len(events) - 1}

    _recovery_log: Optional[list] = None

    async def async_recover(self, kit_bytes: Any, passphrase: str, why: str, new_passphrase: Optional[str],
                            export_zip: Optional[bytes] = None, home: str = "") -> dict:
        """"Recover my home" on a new box: the kit's key takes over the OLD home's name.

        The new authority is linked to the old one by the old line itself: a rotation to a
        key the old log committed to (never a name this box signs itself into). The old
        `scifx/` folder comes from an export zip, or is already in place; without either,
        the folder starts again under the old name. (A folder copied in before the
        first start was set aside then, never written over: `find_aside` finds it.) Shares were on the lost box: every
        grant still in force is ended, and listed, so the owner can send new links."""
        if why not in ("lost", "stolen"):
            raise ValueError("Say what happened to the old box: lost or stolen.")
        if self.scifx is None:
            raise ValueError("Xenia is still starting. Try again in a moment.")
        _key, kit = await self.hass.async_add_executor_job(R.open_kit, kit_bytes, passphrase)
        old_name = kit.get("authority")
        if old_name == self.authority:
            raise ValueError("This box already is that home. Use Rotate key now instead.")
        files, source = None, "new"
        if export_zip:
            man, ev, files = await self.hass.async_add_executor_job(self.scifx.read_export, export_zip)
            if authority_of_record(man) != old_name:
                raise ValueError("That export is of another home than the kit.")
            source = "export"
        else:
            found = await self.hass.async_add_executor_job(self.scifx.find_aside, old_name)
            if found is not None:
                man, ev, files = found
                source = "folder"
        self._recovery_log = ev if files is not None else None
        tag = "recovery-" + R.iso().replace(":", "").replace("-", "")
        moved = await self.hass.async_add_executor_job(self.scifx.set_aside, tag)
        if files is not None:
            await self.hass.async_add_executor_job(self.scifx.adopt, files)
        try:
            out = await self.async_rotate(kit_bytes, passphrase, why, new_passphrase, home=home, recovering=True)
        finally:
            self._recovery_log = None
        ended = await self.hass.async_add_executor_job(
            self.scifx.end_grants, "Ended in recovery: the home's box was " + why + " and its shares with it.")
        self.log("recovered", None, why=why, ended=len(ended), folder=source)
        return {**out, "authority": self.authority, "ended": ended, "set_aside": moved}

    async def _rekeyed(self) -> None:
        """The .scifx folder follows: keys.json, the manifest, grants signed by the new key."""
        if self.scifx is not None:
            await self.hass.async_add_executor_job(self.scifx.rekey, self.key, self.pub_raw, self.authority,
                                                   self.events)

    def count_use(self, share: G.Share) -> None:
        share.uses += 1
        share.last_used = G.now()
        self._schedule()

    # --------------------------------------------------------------- ledger
    @property
    def scifx(self):
        return self._scifx

    @scifx.setter
    def scifx(self, home) -> None:
        """The history folder is ready: write what was logged before it was."""
        self._scifx = home
        if home is not None and self._pending and not self._writing:
            self._writing = True
            self.hass.async_create_task(self._drain(), "xenia ledger")

    def log(self, what: str, share_id: Optional[str], **detail: Any) -> dict:
        """Queue one ledger line. A single writer drains the queue in order, so
        lines never interleave or reorder. Every value is cut to MAX_VALUE."""
        row = {"at": G.iso(G.now()), "what": what, "share": share_id,
               **{k: _cap(v) for k, v in detail.items() if v is not None}}
        s = self.shares.get(share_id) if share_id else None
        if s is not None and "label" not in row:
            row["label"] = _cap(s.label)   # the share's name then, so a removed share still has one
        self._pending.append(row)
        if not self._writing:
            self._writing = True
            self.hass.async_create_task(self._drain(), "xenia ledger")
        return row

    def note(self, what: str, share: G.Share, **detail: Any) -> None:
        """An open, a stream or a refusal under load. A share set to `quiet`
        counts these and writes one line per kind per hour (`flush_counts`);
        any other share writes a line each. Refusals are written a line each up to
        REFUSED_LINES per share in REFUSED_WINDOW, and counted past that, so a holder
        sending refused requests cannot grow the history without end."""
        busy = False
        if what == "refused":
            t = G.now()
            w = [x for x in self._refused.get(share.id, []) if t - x < REFUSED_WINDOW]
            busy = len(w) >= REFUSED_LINES
            if not busy:
                w.append(t)
            self._refused[share.id] = w
        if busy or share.limit("quiet"):
            key = (share.id, what if what != "refused" else "refused:" + str(detail.get("code")))
            self._tally[key] = self._tally.get(key, 0) + 1
            if self._tally_since is None:
                self._tally_since = G.now()
            return
        self.log(what, share.id, **detail)

    def flush_counts(self) -> None:
        if not self._tally:
            return
        since = G.iso(self._tally_since)
        tally, self._tally, self._tally_since = self._tally, {}, None
        for (sid, what), n in sorted(tally.items()):
            kind, _, code = what.partition(":")
            self.log("count", sid, of=kind, code=code or None, times=n, since=since)

    async def _drain(self) -> None:
        try:
            while self._pending and self.scifx is not None:
                batch, self._pending = self._pending, []
                await self.hass.async_add_executor_job(self._write, batch)
        finally:
            self._writing = False

    def _write(self, rows: list[dict]) -> None:
        try:
            self.scifx.append_history(rows)
        except OSError:
            _LOGGER.exception("Xenia could not write its history")

    def _read_tail(self, share_id: Optional[str], limit: int) -> list[dict]:
        if self.scifx is None:
            return []
        return list(reversed(self.scifx.read_history("access", share_id, limit)))

    async def async_ledger(self, share_id: Optional[str] = None, limit: int = 50) -> list[dict]:
        while self._writing:
            await asyncio.sleep(0.05)
        return await self.hass.async_add_executor_job(self._read_tail, share_id, limit)


class LinkStore:
    """The receiving side: other homes' shares this home is connected to.
    One Xenia entry holds them all; each one shows up as a device."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORE_VERSION, LINK_STORE_KEY, private=True)
        self.links: dict[str, dict] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.links = {d["id"]: d for d in data.get("links", []) if d.get("id")}

    async def async_save(self) -> None:
        await self._store.async_save({"links": list(self.links.values())})


class PresetStore:
    """Ready-made shares (grant.preset_from): what to share and how, never who and never a
    secret. Kept beside the shares in `.storage/xenia.presets`, private like them, for the
    owner's Wi-Fi passwords."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORE_VERSION, PRESET_STORE_KEY, private=True)
        self.presets: dict[str, dict] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.presets = {p["id"]: p for p in data.get("presets", [])
                        if isinstance(p, dict) and p.get("id") and p.get("v") == G.PRESET_FORMAT}

    async def async_save(self) -> None:
        await self._store.async_save({"presets": list(self.presets.values())})


class ActivitySettings:
    """The owner's choices about the Activity tab, kept beside the shares (never in the
    history): how long activity is kept, and which needs-attention items were dismissed."""

    MAX_DISMISSED = 500

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORE_VERSION, ACTIVITY_STORE_KEY, private=True)
        self.retention: int = 12
        self.dismissed: dict[str, str] = {}

    async def async_load(self) -> None:
        from .activity import RETENTION_CHOICES, RETENTION_DEFAULT
        data = await self._store.async_load() or {}
        r = data.get("retention", RETENTION_DEFAULT)
        self.retention = r if r in RETENTION_CHOICES else RETENTION_DEFAULT
        d = data.get("dismissed")
        self.dismissed = {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}

    async def async_save(self) -> None:
        if len(self.dismissed) > self.MAX_DISMISSED:
            keep = sorted(self.dismissed.items(), key=lambda kv: kv[1])[-self.MAX_DISMISSED:]
            self.dismissed = dict(keep)
        await self._store.async_save({"retention": self.retention, "dismissed": self.dismissed})


def activity_names(hass: HomeAssistant, st: "ShareStore"):
    """What Home Assistant knows that the Activity sentences need (activity.Names)."""
    from homeassistant.util import dt as dt_util

    from .activity import Names
    shares, people, homes = {}, {}, {}
    for s in st.shares.values():
        shares[s.id] = s.label
        for p in s.people:
            people[p.id] = (s.id, p.name)
        for r in (s.homes or {}).values():
            if isinstance(r, dict) and r.get("name") and r.get("authority"):
                homes.setdefault(r["authority"], r["name"])
        try:
            row = G.home_row(s)
            if row.get("authority") and row.get("name"):
                homes[row["authority"]] = row["name"]
        except Exception:  # noqa: BLE001
            pass
    for rt in (hass.data.get(DOMAIN, {}).get("links") or {}).values():
        try:
            auth = rt.link.get("peer_authority")
            if auth and getattr(rt, "home", None):
                homes.setdefault(auth, rt.home)
        except Exception:  # noqa: BLE001
            continue
    ents = {s.entity_id: s.name for s in hass.states.async_all()}
    return Names(shares=shares, people=people, entities=ents, homes=homes, me=st.authority,
                 tz=dt_util.get_default_time_zone())
