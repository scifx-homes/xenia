"""Shared fans you may control, as fans here: on, off and speed."""
from __future__ import annotations

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "fan", SharedFan)


class SharedFan(XeniaEntity, FanEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        f = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if "percentage" in self.raw.get("attributes", {}):
            f |= FanEntityFeature.SET_SPEED
        self._attr_supported_features = f

    @property
    def is_on(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "on"

    @property
    def percentage(self):
        return self.shared.get("attributes", {}).get("percentage")

    async def async_turn_on(self, percentage=None, preset_mode=None, **kwargs) -> None:
        await self._act("turn_on", {"percentage": percentage} if percentage is not None else None)

    async def async_turn_off(self, **kwargs) -> None:
        await self._act("turn_off")

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage == 0:
            await self._act("turn_off")
        else:
            await self._act("turn_on", {"percentage": percentage})
