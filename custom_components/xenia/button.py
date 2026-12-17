"""Shared scenes, scripts and buttons with control access, as buttons here."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "button", SharedButton)


class SharedButton(XeniaEntity, ButtonEntity):
    async def async_press(self) -> None:
        acts = self.shared.get("actions", [])
        await self._act(acts[0] if acts else "press")
