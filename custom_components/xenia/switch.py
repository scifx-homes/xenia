"""Shared lights, switches and fans with control access, as switches here; and, for this
home's own shares, the switch the owner chose to show ("Show a switch for this share").

A share's switch is off by default and opt-in per share in the panel. Turning it on always
gives the share a NEW link (newlink.py), never the old one, whatever the share's "when it is
turned back on" choice; turning it off turns the share off. Any user who can see the entity
can flip it (docs/PROTECTION.md), so it carries nothing about the link: no secret, no link,
no address, in its state or its attributes. The new link is shown in the Xenia panel only,
and sent to the notify service the owner chose, if any.
"""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import grant as G
from .const import DOMAIN
from .entity import XeniaEntity, setup_platform

SWITCH_ID = "share-switch-%s"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "switch", SharedSwitch)
    st = hass.data.get(DOMAIN, {}).get("store")
    if st is None:
        return
    made: dict[str, ShareSwitch] = {}

    @callback
    def sync(_sid=None) -> None:
        """Add a switch for every share that asks for one; take it away when it no longer does."""
        want = {sid for sid, s in st.shares.items() if s.switch}
        new = [ShareSwitch(hass, sid) for sid in sorted(want - set(made))]
        for sw in new:
            made[sw.sid] = sw
        if new:
            add(new)
        reg = er.async_get(hass)
        for sid in set(made) - want:
            made.pop(sid, None)
            eid = reg.async_get_entity_id("switch", DOMAIN, SWITCH_ID % sid)
            if eid:
                reg.async_remove(eid)
        # Switches of shares removed earlier (or turned off while Home Assistant was down).
        for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
            if (ent.domain == "switch" and ent.unique_id.startswith("share-switch-")
                    and ent.unique_id[len("share-switch-"):] not in want):
                reg.async_remove(ent.entity_id)

    sync()
    entry.async_on_unload(st.subscribe(sync))


class SharedSwitch(XeniaEntity, SwitchEntity):
    @property
    def is_on(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "on"

    async def async_turn_on(self, **kwargs) -> None:
        await self._act("turn_on")

    async def async_turn_off(self, **kwargs) -> None:
        await self._act("turn_off")


class ShareSwitch(SwitchEntity):
    """"Guest room share": on while the share is on. No link, no secret, nowhere in it."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_icon = "mdi:link-variant"

    def __init__(self, hass: HomeAssistant, sid: str) -> None:
        self.hass, self.sid = hass, sid
        self._attr_unique_id = SWITCH_ID % sid
        self._unsub = None

    @property
    def _store(self):
        return self.hass.data[DOMAIN]["store"]

    @property
    def _share(self):
        return self._store.shares.get(self.sid)

    @property
    def name(self) -> str:
        s = self._share
        label = (s.label if s else "Removed")
        return label if label.lower().endswith(" share") else f"{label} share"

    @property
    def available(self) -> bool:
        s = self._share
        return s is not None and s.switch and self._store.verified(s)

    @property
    def is_on(self) -> bool:
        s = self._share
        return s is not None and s.status() in ("active", "not_yet")

    @property
    def extra_state_attributes(self) -> dict:
        # How it is, in words a dashboard can show. Never the link, its secret or address.
        s = self._share
        if s is None:
            return {}
        return {"status": s.status(), "ends": G.iso(s.until)}

    async def async_added_to_hass(self) -> None:
        @callback
        def changed(sid: str) -> None:
            if sid == self.sid and self.hass is not None and self.entity_id:
                self.async_write_ha_state()
        self._unsub = self._store.subscribe(changed)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def _user(self):
        uid = self._context.user_id if self._context else None
        return await self.hass.auth.async_get_user(uid) if uid else None

    async def async_turn_on(self, **kwargs) -> None:
        from .newlink import async_new_link
        s = self._share
        if s is None or not s.switch:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="switch_gone")
        if s.status() in ("active", "not_yet"):
            return
        try:
            await async_new_link(self.hass, self.sid, turn_on=True, by="switch", user=await self._user())
        except ValueError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="switch_refused",
                                     translation_placeholders={"why": str(err)}) from err

    async def async_turn_off(self, **kwargs) -> None:
        from .newlink import async_switch_off
        await async_switch_off(self.hass, self.sid, user=await self._user())
