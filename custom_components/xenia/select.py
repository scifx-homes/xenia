"""Shared choices you may change (a mode, a preset), as selects here."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "select", SharedSelect)


class SharedSelect(XeniaEntity, SelectEntity):
    @property
    def options(self):
        o = self.shared.get("attributes", {}).get("options")
        return [str(x) for x in o] if isinstance(o, list) else []

    @property
    def current_option(self):
        v = self.shared.get("state")
        return v if v in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self._act("select", {"option": option})
