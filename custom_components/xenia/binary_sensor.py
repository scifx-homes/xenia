"""Shared items that are on or off: binary sensors, and view-only lights or switches."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

CLASSES = {c.value for c in BinarySensorDeviceClass}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "binary_sensor", SharedBinary)


class SharedBinary(XeniaEntity, BinarySensorEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        dc = self.raw.get("attributes", {}).get("device_class")
        if dc in CLASSES:
            self._attr_device_class = BinarySensorDeviceClass(dc)
        elif self.raw.get("domain") == "light":
            self._attr_device_class = BinarySensorDeviceClass.LIGHT

    @property
    def is_on(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "on"
