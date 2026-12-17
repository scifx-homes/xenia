"""The base for every entity a connection creates in this home.

All connections live under the one Xenia entry; each connected share is its own
device here, named after it, holding that share's items.
"""
from __future__ import annotations

from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from homeassistant.util import dt as dt_util

from .alerts import alert, md
from .const import DOMAIN, EVENT_LINK_UNREACHABLE, SIGNAL_LINK_ADDED
from .link import LinkError, LinkRuntime


STATUS_KEY = "__link_status__"   # the per-connection status sensor listens under this key


def follow_links(hass: HomeAssistant, entry: ConfigEntry, made: Callable[[LinkRuntime], None]) -> None:
    """Call `made` once for every connection, now and as connections are added."""
    for rt in list(hass.data.get(DOMAIN, {}).get("links", {}).values()):
        made(rt)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_LINK_ADDED, made))


def setup_platform(hass: HomeAssistant, entry: ConfigEntry, add: Callable, platform: str,
                   factory: Callable[[LinkRuntime, str], Entity]) -> None:
    """Add an entity for every shared item of this platform, for every connection,
    now and as connections and items appear."""
    @callback       # in the event loop: the dispatcher runs a plain function in a worker thread
    def follow(rt: LinkRuntime) -> None:
        made: set[str] = set()

        @callback
        def on_new(ents: list[dict]) -> None:
            if hass.data.get(DOMAIN, {}).get("links", {}).get(rt.id) is not rt:
                return   # disconnected meanwhile
            mine = [e for e in ents if rt.platform_of(e) == platform and e["key"] not in made]
            made.update(e["key"] for e in mine)
            if mine:
                add([factory(rt, e["key"]) for e in mine])

        entry.async_on_unload(async_dispatcher_connect(hass, rt.signal_new, on_new))
        on_new(list(rt.states.values()))

    for rt in list(hass.data.get(DOMAIN, {}).get("links", {}).values()):
        follow(rt)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_LINK_ADDED, follow))


# What a shared item keeps while the other home is offline: how it looks and what it can do,
# never a value that may have changed since.
_STATIC = {"friendly_name", "icon", "supported_features", "code_format", "unit_of_measurement",
           "device_class", "state_class", "options", "step", "mode", "color_modes",
           "supported_color_modes", "effect_list", "entity_picture"}


def _kept_offline(k: str) -> bool:
    return k in _STATIC or k.endswith(("_modes", "_list")) or k.startswith(("min_", "max_"))


class XeniaEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, rt: LinkRuntime, key: str) -> None:
        self.rt, self.key = rt, key
        e = rt.states[key]
        self._attr_unique_id = f"{rt.id}-{key}"
        self._attr_name = e["attributes"].get("friendly_name") or e["entity_id"]
        home = rt.link.get("peer_name") or rt.info.get("home") or "Shared home"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, rt.id)}, name=rt.title,
            manufacturer="Xenia", model=f"Shared by {home}")
        icon = e["attributes"].get("icon")
        if icon:
            self._attr_icon = icon

    @property
    def raw(self) -> dict:
        """The shared item exactly as the other home last sent it. For what a device CAN do
        (features, modes, units), decided once; never for what it shows."""
        return self.rt.states.get(self.key) or {}

    @property
    def shared(self) -> dict:
        """The shared item as the other home last sent it. While that home cannot be reached
        the state is `unknown` and the live values are dropped: never a stale "locked"."""
        e = self.rt.states.get(self.key) or {}
        if self.rt.available or not e:
            return e
        a = {k: v for k, v in (e.get("attributes") or {}).items() if _kept_offline(k)}
        return {**e, "state": "unknown" if e.get("state") not in (None, "unavailable") else e.get("state"),
                "attributes": a}

    @property
    def available(self) -> bool:
        """Available while the link stands, even when the other home is offline for a while:
        then a tap reaches Xenia and fails loudly instead of being skipped by Home Assistant.
        Unavailable once the share is over, or when the item itself is unavailable over there."""
        return not self.rt.ended and self.shared.get("state") not in (None, "unavailable")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        e = self.shared
        a = {"shared_from": self.rt.title, "shared_entity": e.get("entity_id"),
             "access": e.get("access"), "link_status": self.rt.status}
        if not self.rt.available and self.rt.updated:
            a["last_seen"] = dt_util.utc_from_timestamp(self.rt.updated).isoformat()
        if e.get("paused"):
            a["paused"] = True     # the owner's home was restored: control waits for the owner to confirm
        for k in ("current_temperature", "temperature", "battery_level", "brightness",
                  "current_position", "hvac_action", "percentage"):
            if k in e.get("attributes", {}):
                a[k] = e["attributes"][k]
        return a

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.rt.listen(self.key, self.async_write_ha_state))

    async def _by(self) -> str | None:
        """Who pressed it here, so the other home's history can say so."""
        uid = self._context.user_id if self._context else None
        if not uid:
            return None
        user = await self.hass.auth.async_get_user(uid)
        return user.name if user else None

    async def _act(self, action: str, data: dict | None = None) -> None:
        if self.rt.ended:
            raise HomeAssistantError(self.rt.say)
        by = await self._by()
        try:
            await self.rt.act(self.key, action, data, by)
        except LinkError as err:
            if err.code == "unreachable":
                self._unreachable(action, by)
                raise HomeAssistantError(f"{err.say} Nothing was done.") from err
            raise HomeAssistantError(err.say or err.code) from err

    def _unreachable(self, action: str, by: str | None) -> None:
        """Loud, for people and for automations: an event, and an alert when no one was there to see it."""
        self.hass.bus.async_fire(EVENT_LINK_UNREACHABLE, {
            "link_id": self.rt.id, "home": self.rt.home, "entity_id": self.entity_id,
            "action": action, "by": by}, context=self._context)
        if by is None:   # an automation or a script asked: tell the owner of this home
            alert(self.hass, "Xenia: could not reach the other home",
                  f"{md(action)} on {md(self.name)} was not done: {md(self.rt.home)} could not be reached.",
                  tag=f"xenia_unreachable_{self.rt.id}", importance="important")
