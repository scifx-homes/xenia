"""Shared events (a doorbell, a button), as events here: when the one over there
fires, this one fires the same event type, for automations here ("the doorbell at
Sam's rang"). A press is passed on while it is fresh; one that happened while
this home could not hear it is shown, not fired late."""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import XeniaEntity, setup_platform

CLASSES = {c.value for c in EventDeviceClass}
FRESH_S = 120       # a press older than this is not news by the time it arrives


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "event", SharedEvent)


def _types(e: dict) -> list[str]:
    v = (e.get("attributes") or {}).get("event_types")
    return [str(x) for x in v if isinstance(x, str) and x] if isinstance(v, list) else []


class SharedEvent(XeniaEntity, EventEntity):
    def __init__(self, rt, key) -> None:
        super().__init__(rt, key)
        self._attr_event_types = _types(self.raw)
        self._seen = self.raw.get("state")      # what was there before: never fired here

    @property
    def device_class(self):
        dc = self.raw.get("attributes", {}).get("device_class")
        # A doorbell here must know the "ring" type; until it does, it is a plain event.
        if dc in CLASSES and (dc != EventDeviceClass.DOORBELL or "ring" in self._attr_event_types):
            return EventDeviceClass(dc)
        return None

    async def async_added_to_hass(self) -> None:
        # In place of the base's plain redraw: each update may also be a press.
        self.async_on_remove(self.rt.listen(self.key, self._update))

    @callback
    def _update(self) -> None:
        e = self.raw
        st = e.get("state")
        types = _types(e)
        if types and types != self._attr_event_types:
            self._attr_event_types = types
        if st != self._seen:
            self._seen = st
            et = (e.get("attributes") or {}).get("event_type")
            at = dt_util.parse_datetime(st) if isinstance(st, str) else None
            if (self.rt.available and at is not None and et in self._attr_event_types
                    and abs((dt_util.utcnow() - at).total_seconds()) <= FRESH_S):
                self._trigger_event(et)
        self.async_write_ha_state()
