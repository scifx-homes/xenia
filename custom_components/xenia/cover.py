"""Shared covers (blinds, garage doors) with control access."""
from __future__ import annotations

from homeassistant.components.cover import CoverDeviceClass, CoverEntity, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

CLASSES = {c.value for c in CoverDeviceClass}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "cover", SharedCover)


class SharedCover(XeniaEntity, CoverEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        acts = set(self.raw.get("actions", []))
        f = CoverEntityFeature(0)
        if "open" in acts:
            f |= CoverEntityFeature.OPEN
        if "close" in acts:
            f |= CoverEntityFeature.CLOSE
        if "stop" in acts:
            f |= CoverEntityFeature.STOP
        if "set_position" in acts and "current_position" in self.raw.get("attributes", {}):
            f |= CoverEntityFeature.SET_POSITION
        self._attr_supported_features = f
        dc = self.raw.get("attributes", {}).get("device_class")
        if dc in CLASSES:
            self._attr_device_class = CoverDeviceClass(dc)

    @property
    def is_closed(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "closed"

    @property
    def is_opening(self):
        return self.shared.get("state") == "opening"

    @property
    def is_closing(self):
        return self.shared.get("state") == "closing"

    @property
    def current_cover_position(self):
        return self.shared.get("attributes", {}).get("current_position")

    async def async_open_cover(self, **kwargs) -> None:
        await self._act("open")

    async def async_close_cover(self, **kwargs) -> None:
        await self._act("close")

    async def async_stop_cover(self, **kwargs) -> None:
        await self._act("stop")

    async def async_set_cover_position(self, **kwargs) -> None:
        await self._act("set_position", {"position": kwargs.get("position")})
