"""Shared lights, switches and fans with control access, as switches here."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "switch", SharedSwitch)


class SharedSwitch(XeniaEntity, SwitchEntity):
    @property
    def is_on(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "on"

    async def async_turn_on(self, **kwargs) -> None:
        await self._act("turn_on")

    async def async_turn_off(self, **kwargs) -> None:
        await self._act("turn_off")
