"""Shared numbers you may set (a target, a level), as numbers here."""
from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "number", SharedNumber)


class SharedNumber(XeniaEntity, NumberEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        a = self.raw.get("attributes", {})
        for k, attr in (("min", "_attr_native_min_value"), ("max", "_attr_native_max_value"),
                        ("step", "_attr_native_step")):
            if isinstance(a.get(k), (int, float)) and not isinstance(a.get(k), bool):
                setattr(self, attr, a[k])
        if a.get("unit_of_measurement"):
            self._attr_native_unit_of_measurement = a["unit_of_measurement"]
        if a.get("mode") in ("box", "slider"):
            self._attr_mode = NumberMode(a["mode"])

    @property
    def native_value(self):
        try:
            return float(self.shared.get("state"))
        except (TypeError, ValueError):
            return None

    async def async_set_native_value(self, value: float) -> None:
        await self._act("set_value", {"value": value})
