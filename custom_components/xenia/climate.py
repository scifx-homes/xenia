"""Shared thermostats, as thermostats here. See-only ones show the readings.
Ones you may control can do what the thermostat over there can: target
temperature or a range, mode, presets, fan, swing, humidity, on and off.

What it can do is read from the thermostat's own features each time, so a
thermostat that changes (a mode that adds a range) is followed here.
"""
from __future__ import annotations

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

MODES = {m.value for m in HVACMode}
ACTIONS = {a.value for a in HVACAction}
F = ClimateEntityFeature
# Feature -> the share action that needs to be allowed for it.
NEEDS = {F.TARGET_TEMPERATURE: "set_temperature", F.TARGET_TEMPERATURE_RANGE: "set_temperature",
         F.PRESET_MODE: "set_preset_mode", F.FAN_MODE: "set_fan_mode",
         F.SWING_MODE: "set_swing_mode", F.TARGET_HUMIDITY: "set_humidity",
         F.TURN_ON: "turn_on", F.TURN_OFF: "turn_off"}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "climate", SharedClimate)


class SharedClimate(XeniaEntity, ClimateEntity):
    """Temperatures are given in the sharing home's unit (`native_*`); Home Assistant
    converts them. Home Assistant before 2026.12 reads the same values under the names
    without `native_`; both are given, so neither version reads a name it warns about."""

    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        unit = rt.info.get("temp_unit")
        self._unit = (unit if unit in (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)
                      else rt.hass.config.units.temperature_unit)

    @property
    def native_temperature_unit(self) -> str:
        return self._unit

    temperature_unit = native_temperature_unit

    @property
    def _a(self) -> dict:
        return self.shared.get("attributes", {})

    def _num(self, k):
        v = self._a.get(k)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    @property
    def supported_features(self):
        acts = set(self.shared.get("actions", []))
        theirs = self._a.get("supported_features")
        ok = isinstance(theirs, int) and not isinstance(theirs, bool)
        have = F(theirs & sum(int(f) for f in NEEDS)) if ok else F(0)
        out = F(0)
        for f, act in NEEDS.items():
            if f in have and act in acts:
                out |= f
        return out

    @property
    def hvac_modes(self):
        st = self.shared.get("state")
        here = [st] if st in MODES else [HVACMode.OFF]
        if "set_hvac_mode" not in self.shared.get("actions", []):
            return here
        modes = [m for m in self._a.get("hvac_modes") or [] if m in MODES]
        return modes or here

    @property
    def hvac_mode(self):
        st = self.shared.get("state")
        return st if st in MODES else None

    @property
    def hvac_action(self):
        v = self._a.get("hvac_action")
        return v if v in ACTIONS else None

    @property
    def min_temp(self):
        return self._num("min_temp") if self._num("min_temp") is not None else super().min_temp

    @property
    def max_temp(self):
        return self._num("max_temp") if self._num("max_temp") is not None else super().max_temp

    @property
    def target_temperature_step(self):
        return self._num("target_temp_step")

    @property
    def native_current_temperature(self):
        return self._num("current_temperature")

    @property
    def native_target_temperature(self):
        return self._num("temperature")

    @property
    def native_target_temperature_high(self):
        return self._num("target_temp_high")

    @property
    def native_target_temperature_low(self):
        return self._num("target_temp_low")

    current_temperature = native_current_temperature
    target_temperature = native_target_temperature
    target_temperature_high = native_target_temperature_high
    target_temperature_low = native_target_temperature_low

    @property
    def current_humidity(self):
        return self._num("current_humidity")

    @property
    def target_humidity(self):
        return self._num("humidity")

    @property
    def min_humidity(self):
        return self._num("min_humidity") if self._num("min_humidity") is not None else super().min_humidity

    @property
    def max_humidity(self):
        return self._num("max_humidity") if self._num("max_humidity") is not None else super().max_humidity

    def _list(self, k):
        v = self._a.get(k)
        return [str(x) for x in v] if isinstance(v, list) else None

    @property
    def preset_mode(self):
        return self._a.get("preset_mode")

    @property
    def preset_modes(self):
        return self._list("preset_modes")

    @property
    def fan_mode(self):
        return self._a.get("fan_mode")

    @property
    def fan_modes(self):
        return self._list("fan_modes")

    @property
    def swing_mode(self):
        return self._a.get("swing_mode")

    @property
    def swing_modes(self):
        return self._list("swing_modes")

    async def async_set_temperature(self, **kwargs) -> None:
        data = {k: kwargs[k] for k in (ATTR_TEMPERATURE, "target_temp_high", "target_temp_low") if k in kwargs}
        if data:
            await self._act("set_temperature", data)
        if kwargs.get("hvac_mode"):
            await self.async_set_hvac_mode(kwargs["hvac_mode"])

    async def async_set_hvac_mode(self, hvac_mode) -> None:
        await self._act("set_hvac_mode", {"hvac_mode": str(hvac_mode)})

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._act("set_preset_mode", {"preset_mode": preset_mode})

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._act("set_fan_mode", {"fan_mode": fan_mode})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self._act("set_swing_mode", {"swing_mode": swing_mode})

    async def async_set_humidity(self, humidity: int) -> None:
        await self._act("set_humidity", {"humidity": humidity})

    async def async_turn_on(self) -> None:
        await self._act("turn_on")

    async def async_turn_off(self) -> None:
        await self._act("turn_off")
