"""Shared items that read as a value: sensors, and anything without a closer match."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from datetime import timedelta

from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import intercom as I, visitors as V
from .const import DOMAIN
from .entity import STATUS_KEY, XeniaEntity, follow_links, setup_platform
from .link import FINAL, WAIT_FOR_UPDATE

NUMERIC_CLASSES = {c.value for c in SensorDeviceClass} - {"enum", "date", "timestamp"}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "sensor", SharedSensor)
    follow_links(hass, entry, callback(lambda rt: add([LinkStatus(rt)])))
    st = hass.data.get(DOMAIN, {}).get("store")
    if st is not None:
        Visitors(hass, entry, add, st).start()


LINK_STATES = ["connecting", "live", "offline", "update_needed", "ended"]


class LinkStatus(SensorEntity):
    """One per connection: is the other home there right now, and when does the share end.
    Made for widgets and automations that show a connection only while it matters."""
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = LINK_STATES
    _attr_translation_key = "link_status"
    _attr_icon = "mdi:home-switch-outline"

    def __init__(self, rt) -> None:
        self.rt = rt
        self._attr_unique_id = f"{rt.id}-link_status"
        # The same device as the shared things, named: this sensor is often made first, and a
        # device without a name would make it sensor.xenia_connection instead of <name>_connection.
        home = rt.link.get("peer_name") or rt.info.get("home") or "Shared home"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, rt.id)}, name=rt.title,
                                            manufacturer="Xenia", model=f"Shared by {home}")

    @property
    def native_value(self) -> str:
        st = self.rt.status
        if st in FINAL:
            return "ended"
        if st in WAIT_FOR_UPDATE:
            return "update_needed"
        return st if st in LINK_STATES else "offline"

    @property
    def extra_state_attributes(self) -> dict:
        a = {"link_id": self.rt.id, "reason": self.rt.status, "say": self.rt.say, "home": self.rt.home,
             "share": self.rt.title, "ends_at": self.rt.info.get("until"),
             "signed_in_as": self.rt.link.get("who")}
        if self.rt.updated:
            a["last_seen"] = dt_util.utc_from_timestamp(self.rt.updated).isoformat()
        return a

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.rt.listen(STATUS_KEY, self.async_write_ha_state))


class SharedSensor(XeniaEntity, SensorEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        a = self.raw.get("attributes", {})
        self._numeric = False
        unit = a.get("unit_of_measurement")
        if unit:
            self._attr_native_unit_of_measurement = unit
            self._numeric = True
        dc = a.get("device_class")
        if dc in NUMERIC_CLASSES and self.raw.get("domain") == "sensor":
            self._attr_device_class = SensorDeviceClass(dc)
            self._numeric = True
        if a.get("state_class") and self._numeric:
            self._attr_state_class = a["state_class"]

    @property
    def native_value(self):
        v = self.shared.get("state")
        if v in (None, "unavailable", "unknown"):
            return None
        if self._numeric:
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        return v


# ------------------------------------------------------------------ who is visiting (visitors.py)
def _share_device(share) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, f"share-{share.id}")}, name=share.label,
                      manufacturer="Xenia", model="Share")


class Visitors:
    """The person sensors of this home's shares: one per active person of a sign-in share,
    one "Visitors" for a share without sign-in. Made and removed as people and shares come
    and go; the sensor of a removed person or a deleted share leaves the entity registry."""

    REFRESH = timedelta(seconds=60)      # a share's end comes with time, not with a change

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback, st) -> None:
        self.hass, self.entry, self.add, self.st = hass, entry, add, st
        self.ents: dict[tuple[str, str], VisitorSensor] = {}

    def start(self) -> None:
        self.sync(None)
        self.entry.async_on_unload(self.st.subscribe(self._on_share))
        self.entry.async_on_unload(async_dispatcher_connect(self.hass, V.SIGNAL, self._on_visit))
        self.entry.async_on_unload(async_track_time_interval(
            self.hass, callback(lambda _now: self.refresh(None)), self.REFRESH))

    def want(self) -> set[tuple[str, str]]:
        return {(s.id, k) for s in self.st.shares.values() for k in V.wanted(s)}

    @callback
    def sync(self, sid: str | None) -> None:
        """Add what is wanted and missing; remove what is no longer wanted (from the registry too)."""
        want = self.want()
        new = [VisitorSensor(self, a, b) for (a, b) in sorted(want - set(self.ents))]
        for ent in new:
            self.ents[(ent.sid, ent.vkey)] = ent
        if new:
            self.add(new)
        reg = er.async_get(self.hass)
        for k in [k for k in self.ents if k not in want]:
            ent = self.ents.pop(k)
            if ent.entity_id and reg.async_get(ent.entity_id) is not None:
                reg.async_remove(ent.entity_id)          # the entity goes with it
            elif ent.hass is not None:
                self.hass.async_create_task(ent.async_remove(force_remove=True))
        if sid is None:
            # From an earlier run: sensors of people and shares that are gone.
            uids = {V.unique_id(a, b) for a, b in want}
            for e in er.async_entries_for_config_entry(reg, self.entry.entry_id):
                if e.domain == "sensor" and (e.unique_id or "").startswith("visit-") and e.unique_id not in uids:
                    reg.async_remove(e.entity_id)
        dev = dr.async_get(self.hass)
        for d in dr.async_entries_for_config_entry(dev, self.entry.entry_id):
            ids = [i for (dom, i) in d.identifiers if dom == DOMAIN and str(i).startswith("share-")]
            if not ids:
                continue
            share = self.st.shares.get(ids[0][len("share-"):])
            if share is None or not V.wanted(share):
                dev.async_remove_device(d.id)
            elif d.name != share.label:
                dev.async_update_device(d.id, name=share.label)

    @callback
    def _on_share(self, sid: str) -> None:
        self.sync(sid)
        self.refresh(sid)

    @callback
    def _on_visit(self, sid: str) -> None:
        self.refresh(sid)

    @callback
    def refresh(self, sid: str | None) -> None:
        for (s, _k), ent in list(self.ents.items()):
            if sid is None or s == sid:
                ent.refresh()


class VisitorSensor(SensorEntity):
    """Who is visiting a share now: `away`, `on_page`, `watching` or `talking` (visitors.py).
    Only in this home: the names the owner typed; never a code, a session or an address."""
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = V.STATES

    def __init__(self, mgr: Visitors, sid: str, key: str) -> None:
        self.mgr, self.sid, self.vkey = mgr, sid, key
        share = mgr.st.shares[sid]
        self._attr_unique_id = V.unique_id(sid, key)
        self._attr_device_info = _share_device(share)
        if key == V.ANYONE:
            self._attr_translation_key = "visitors"
            self._attr_icon = "mdi:account-group-outline"
        else:
            self._attr_translation_key = "visitor"
            self._attr_icon = "mdi:account-eye-outline"
            p = share.person(key)
            self._attr_name = p.name if p else "Visitor"
        self._now: tuple[str, str | None] = (V.AWAY, None)
        self._avail = V.available(share, key)
        self._since = dt_util.utcnow().timestamp()
        self._seen: float | None = None

    def _read(self) -> bool:
        """Work the state out again. True when anything shown changed."""
        share = self.mgr.st.shares.get(self.sid)
        avail = V.available(share, self.vkey)
        now: tuple[str, str | None] = (V.AWAY, None)
        if avail:
            visits = V.get(self.mgr.hass)
            ic = I.get(self.mgr.hass)
            now = V.derive(self.sid, self.vkey, visits.count(self.sid, self.vkey) if visits else 0,
                           list(ic.reg.lives.values()) if ic else [])
        t = dt_util.utcnow().timestamp()
        if now[0] != V.AWAY or self._now[0] != V.AWAY:
            self._seen = t                   # here now, or just left
        if now == self._now and avail == self._avail:
            return False
        if now[0] != self._now[0]:
            self._since = t
        self._now, self._avail = now, avail
        return True

    @callback
    def refresh(self) -> None:
        if self._read() and self.hass is not None and self.entity_id:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._avail

    @property
    def native_value(self) -> str:
        return self._now[0]

    @property
    def extra_state_attributes(self) -> dict:
        share = self.mgr.st.shares.get(self.sid)
        p = share.person(self.vkey) if share is not None and self.vkey != V.ANYONE else None
        kept = V.last_seen(share, self.vkey) if share is not None else None
        seen = max([x for x in (kept, self._seen) if x], default=None)
        cam = self._now[1]
        return {"share": share.label if share is not None else None, "share_id": self.sid,
                "person": p.name if p else None, "camera": cam,
                "camera_name": V.camera_name(self.mgr.hass.states.get(cam) if cam else None, cam),
                "since": dt_util.utc_from_timestamp(self._since).isoformat(),
                "last_seen": dt_util.utc_from_timestamp(seen).isoformat() if seen else None}

    async def async_added_to_hass(self) -> None:
        self._read()

    async def async_will_remove_from_hass(self) -> None:
        if self.mgr.ents.get((self.sid, self.vkey)) is self:
            self.mgr.ents.pop((self.sid, self.vkey), None)
