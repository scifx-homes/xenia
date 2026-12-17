"""Shared lights you may control, as lights here: on, off, brightness, colour
and white temperature, as far as the light over there can do them.

Colour travels as hue and saturation whatever the light uses over there (rgb,
rgbw, xy...); Home Assistant converts both ways. White travels in kelvin.
"""
from __future__ import annotations

from homeassistant.components.light import (ATTR_BRIGHTNESS, ATTR_COLOR_TEMP_KELVIN, ATTR_HS_COLOR,
                                            ColorMode, LightEntity)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

COLOUR = {"hs", "xy", "rgb", "rgbw", "rgbww"}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "light", SharedLight)


def modes_for(attrs: dict) -> set[ColorMode]:
    """The owner's colour modes -> the ones this copy offers (a valid set)."""
    theirs = set(attrs.get("supported_color_modes") or [])
    mine: set[ColorMode] = set()
    if theirs & COLOUR:
        mine.add(ColorMode.HS)
    if "color_temp" in theirs:
        mine.add(ColorMode.COLOR_TEMP)
    if not mine:
        dims = bool(theirs - {"onoff"}) or "brightness" in attrs
        mine.add(ColorMode.BRIGHTNESS if dims else ColorMode.ONOFF)
    return mine


class SharedLight(XeniaEntity, LightEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        self._attr_supported_color_modes = modes_for(self.raw.get("attributes", {}))

    @property
    def _a(self) -> dict:
        return self.shared.get("attributes", {})

    @property
    def is_on(self):
        v = self.shared.get("state")
        return None if v in (None, "unavailable", "unknown") else v == "on"

    @property
    def color_mode(self):
        modes = self._attr_supported_color_modes
        theirs = self._a.get("color_mode")
        if theirs == "color_temp" and ColorMode.COLOR_TEMP in modes:
            return ColorMode.COLOR_TEMP
        if theirs in COLOUR and ColorMode.HS in modes:
            return ColorMode.HS
        if ColorMode.HS in modes and self._a.get("hs_color"):
            return ColorMode.HS
        return next(iter(sorted(modes)))

    @property
    def brightness(self):
        return self._a.get("brightness") if self.is_on else None

    @property
    def hs_color(self):
        hs = self._a.get("hs_color")
        return tuple(hs) if isinstance(hs, (list, tuple)) and len(hs) == 2 else None

    @property
    def color_temp_kelvin(self):
        return self._a.get("color_temp_kelvin")

    @property
    def min_color_temp_kelvin(self):
        return self._a.get("min_color_temp_kelvin") or 2000

    @property
    def max_color_temp_kelvin(self):
        return self._a.get("max_color_temp_kelvin") or 6500

    async def async_turn_on(self, **kwargs) -> None:
        data: dict = {}
        modes = self._attr_supported_color_modes
        if ATTR_BRIGHTNESS in kwargs and modes != {ColorMode.ONOFF}:
            data["brightness_pct"] = max(1, min(100, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255)))
        if ATTR_HS_COLOR in kwargs and ColorMode.HS in modes:
            h, s = kwargs[ATTR_HS_COLOR]
            data["hs_color"] = [round(float(h), 2), round(float(s), 2)]
        if ATTR_COLOR_TEMP_KELVIN in kwargs and ColorMode.COLOR_TEMP in modes:
            data["color_temp_kelvin"] = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
        await self._act("turn_on", data or None)

    async def async_turn_off(self, **kwargs) -> None:
        await self._act("turn_off")
