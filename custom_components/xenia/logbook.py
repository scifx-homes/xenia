"""Xenia in Home Assistant's Logbook: who, through which share, did what.

The share page fires `xenia_access` with the same context it then uses for the
device action, so the device's own Logbook line ("Front door unlocked") also
says it was Xenia, and who. The words are the Activity tab's (activity.py), so
a line reads the same in both places.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
)
from homeassistant.core import HomeAssistant, callback

from .activity import logbook_message
from .const import DOMAIN, EVENT_ACCESS


def who_text(data: dict) -> str:
    who = data.get("who") or "Someone with the link"
    if data.get("by"):
        who = f"{who} ({data['by']})"
    return who


@callback
def async_describe_events(hass: HomeAssistant, async_describe_event: Callable) -> None:
    @callback
    def describe(event: Any) -> dict[str, Any]:
        d = event.data
        out = {LOGBOOK_ENTRY_NAME: who_text(d), LOGBOOK_ENTRY_MESSAGE: logbook_message(d)}
        if d.get("entity_id") and d.get("what") not in (None, "open", "signin", "signout"):
            out[LOGBOOK_ENTRY_ENTITY_ID] = d["entity_id"]
        return out

    async_describe_event(DOMAIN, EVENT_ACCESS, describe)
