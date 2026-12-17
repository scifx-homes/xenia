"""Home Assistant -> the home's .scifx. Every contact with HA for the format is here;
`scifx_home.py` has none.

- Structure: floors, areas and entities from HA's own registries, rebuilt (debounced)
  when any of them changes. A thing's id comes from what the device IS (integration,
  type, unique id, as in identity.py); the entity id is only its binding.
- Grants: every share, written as signed grants whenever shares change.
- History: Xenia's activity, chained (store.py writes through `ScifxHome.append_history`).
- Gaps: when Xenia starts after being stopped, the time in between is recorded as a gap.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from . import grant as G
from .identity import anchor_from_registry_entry
from .scifx_home import ScifxHome, slug

_LOGGER = logging.getLogger(__name__)
NO_SHAPE = "Home Assistant does not know this thing's shape."
DEBOUNCE_S = 10
FOLD_S = 5                 # actions reach records/actions-YYYY-MM.json and the manifest this soon
HEARTBEAT_MIN = 5          # how often Xenia notes it is still running (state.json, not the history)


def thing_id_for(entry) -> str:
    """The permanent id of one entity-registry entry."""
    a = anchor_from_registry_entry({"unique_id": entry.unique_id, "platform": entry.platform,
                                    "entity_id": entry.entity_id})
    if a is not None:
        return a.slug()                       # light-3f9a1c2b4d5e: from the device itself
    return "reg-" + slug(entry.id, 60)       # no unique id: HA's registry id, which survives renames


def structure(hass: HomeAssistant) -> tuple[list, list, list, dict]:
    """(floors, rooms, things, entity_id -> thing id) from HA's registries."""
    floors = []
    for f in fr.async_get(hass).async_list_floors():
        if isinstance(f.level, int):      # a floor without a known level is left out, never given a guess
            floors.append({"id": slug(f.floor_id), "name": f.name or f.floor_id, "level": f.level})
    known_floors = {f["id"] for f in floors}
    rooms = []
    for a in ar.async_get(hass).async_list_areas():
        r = {"id": slug(a.id), "name": a.name or a.id}
        fid = getattr(a, "floor_id", None)
        if fid and slug(fid) in known_floors:
            r["floor"] = slug(fid)
        rooms.append(r)
    devs = dr.async_get(hass)
    things, ids = [], {}
    for e in er.async_get(hass).entities.values():
        if e.disabled_by is not None:
            continue
        tid = thing_id_for(e)
        if tid in ids.values():
            continue                          # two handles, one identity: keep the first, never two things
        ids[e.entity_id] = tid
        area = e.area_id
        if not area and e.device_id:
            d = devs.async_get(e.device_id)
            area = d.area_id if d else None
        st = hass.states.get(e.entity_id)
        t = {"id": tid, "entity_id": e.entity_id, "domain": e.entity_id.split(".", 1)[0],
             "name": (st.name if st else None) or e.name or e.original_name or e.entity_id,
             "geometry": {"id": None, "why": NO_SHAPE}}
        if area:
            t["room"] = slug(area)
        things.append(t)
    things.sort(key=lambda t: t["id"])
    rooms.sort(key=lambda r: r["id"])
    floors.sort(key=lambda f: (f["level"], f["id"]))
    return floors, rooms, things, ids


def share_dict(s: G.Share) -> dict:
    return {"id": s.id, "label": s.label, "kind": s.kind, "public": s.public, "created": s.created,
            "valid_from": s.valid_from, "until": s.until, "max_uses": s.max_uses, "uses": s.uses,
            "revoked": s.revoked, "secret": s.secret or s.secret_sha256,
            "entities": [{"entity_id": e.entity_id, "access": e.access, "domain": G.domain_of(e.entity_id),
                          "actions": G.actions_for(e.entity_id, e.access),
                          **({"clamp": dict(e.clamp)} if e.clamp else {}),
                          **({"confirm": True} if e.confirm else {})} for e in s.entities],
            "opens_on": dict(s.opens_on or {}), "presence": s.presence, "stats_only": dict(s.stats_only or {}),
            "windows": [p.windows for p in s.people if p.windows and p.removed is None]}


class ScifxSync:
    """Keeps <config>/scifx in step with Home Assistant and with Xenia's shares."""

    def __init__(self, hass: HomeAssistant, home: ScifxHome, store) -> None:
        self.hass, self.home, self.store = hass, home, store
        self.ids: dict[str, str] = {}
        self._unsubs: list = []
        self._timer = None
        self._grants_due = False
        self._grants_task = None
        self._fold_timer = None

    async def async_start(self) -> None:
        await self.hass.async_add_executor_job(self.home.refresh_manifest)
        await self._mark_start()
        await self.async_structure()
        await self.async_grants()
        for ev in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED, ar.EVENT_AREA_REGISTRY_UPDATED):
            self._unsubs.append(self.hass.bus.async_listen(ev, self._changed))
        self._unsubs.append(self.hass.bus.async_listen(fr.EVENT_FLOOR_REGISTRY_UPDATED, self._changed))
        self._unsubs.append(self.store.subscribe(lambda _sid: self._grants_soon()))
        from datetime import timedelta
        self._unsubs.append(async_track_time_interval(self.hass, self._beat, timedelta(minutes=HEARTBEAT_MIN)))

    async def async_stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self._timer:
            self._timer()
        if self._fold_timer:
            self._fold_timer()
            self._fold_timer = None
        await self.hass.async_add_executor_job(self.home.fold_actions)
        await self.hass.async_add_executor_job(
            self.home.append_history, [{"at": G.iso(G.now()), "what": "stopped", "share": None}])
        await self.hass.async_add_executor_job(self.home.alive, G.now())

    async def _beat(self, _now=None) -> None:
        await self.hass.async_add_executor_job(self.home.alive, G.now())

    async def _mark_start(self) -> None:
        """Nothing was watching while Xenia was not running: a gap. After a clean
        stop the gap starts at the stop; after a crash or a power cut, at the last
        heartbeat (at most HEARTBEAT_MIN minutes before it really stopped)."""
        def run():
            from datetime import datetime, timezone
            last = self.home.read_history(limit=1)
            if last and last[-1].get("what") == "stopped":
                t = datetime.strptime(last[-1]["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                self.home.note_gap(t, G.now(), "Xenia was not running")
            else:
                seen = self.home.last_alive()
                if seen:
                    self.home.note_gap(seen, G.now(), "Xenia stopped without saying so; this is when it was last "
                                                      "seen running")
            self.home.append_history([{"at": G.iso(G.now()), "what": "started", "share": None}])
            self.home.alive(G.now())
        await self.hass.async_add_executor_job(run)

    @callback
    def actions_soon(self) -> None:
        """An action was written: fold it into the month's record in FOLD_S, together
        with every other action in that time (not one rewrite per action)."""
        if self._fold_timer is None:
            self._fold_timer = async_call_later(self.hass, FOLD_S, self._fold)

    async def _fold(self, _now) -> None:
        self._fold_timer = None
        await self.hass.async_add_executor_job(self.home.fold_actions)

    @callback
    def _changed(self, _ev: Event) -> None:
        if self._timer:
            self._timer()
        self._timer = async_call_later(self.hass, DEBOUNCE_S, self._fire)

    async def _fire(self, _now) -> None:
        self._timer = None
        await self.async_structure()
        await self.async_grants()

    async def async_structure(self) -> None:
        floors, rooms, things, ids = structure(self.hass)
        self.ids = ids
        await self.hass.async_add_executor_job(self.home.put_structure, floors, rooms, things)

    def _grants_soon(self) -> None:
        """One grants write for a burst of share changes, one write at a time (the
        last one always holds the newest shares). A key rotation changes every share
        at once: a write each verified every share again on the event loop (O(n^2)
        Ed25519 checks), which froze a home with 1,365 shares for minutes."""
        self._grants_due = True
        if self._grants_task is None or self._grants_task.done():
            self._grants_task = self.hass.async_create_task(self._grants_loop(), "xenia grants")

    async def _grants_loop(self) -> None:
        while self._grants_due:
            await asyncio.sleep(0.2)
            self._grants_due = False
            await self.async_grants()

    async def async_grants(self) -> None:
        shares = [share_dict(s) for s in self.store.shares.values() if self.store.verified(s)]
        try:
            await self.hass.async_add_executor_job(self.home.put_grants, shares, dict(self.ids))
        except Exception:  # noqa: BLE001 - the format must never stop sharing from working
            _LOGGER.exception("Xenia could not write its grants")

    def thing_of(self, entity_id: str) -> Optional[str]:
        return self.ids.get(entity_id)

    def scifx_id_of(self, entity_id: str) -> Optional[str]:
        t = self.ids.get(entity_id)
        return self.home.thing_scifx_id(t) if t else None


def received_things(hass: HomeAssistant, rt) -> list[dict]:
    """A connection's shared things, with the sender's identities and where they answer here."""
    reg = er.async_get(hass)
    out = []
    for e in rt.states.values():
        local = reg.async_get_entity_id(rt.platform_of(e), "xenia", f"{rt.id}-{e['key']}")
        t = {"key": slug(e["key"]), "name": (e.get("attributes") or {}).get("friendly_name") or e["entity_id"],
             "domain": e.get("domain"), "access": e.get("access"),
             "geometry": {"id": None, "why": NO_SHAPE}}
        if e.get("id"):
            t["id"] = e["id"]
        if local:
            t["entity_id"] = local
        out.append(t)
    return sorted(out, key=lambda t: t["key"])


async def async_put_received(hass: HomeAssistant, rt) -> None:
    sync = hass.data.get("xenia", {}).get("scifx")
    if sync is None or not rt.info.get("authority"):
        return
    sender = {"id": "scifx://" + rt.info["authority"], "name": rt.info.get("home"), "key": rt.info.get("home_key")}
    try:
        await hass.async_add_executor_job(sync.home.put_received, rt.id, sender, received_things(hass, rt))
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Xenia could not write what %s shared", rt.title)

