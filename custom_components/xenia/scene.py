"""Shared scenes you may turn on, as scenes here: in scene lists, for voice and
automations. Turning one on here turns it on over there."""
from __future__ import annotations

from typing import Any

from homeassistant.components.scene import Scene
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "scene", SharedScene)


class SharedScene(XeniaEntity, Scene):
    async def async_activate(self, **kwargs: Any) -> None:
        await self._act("activate")
