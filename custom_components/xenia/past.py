"""Every place Xenia reads Home Assistant's history. Nothing else does.

Reads the recorder the same way Home Assistant's own history page does, in the
recorder's own worker, so a long read never holds up the house. What comes out
is built new: a time, the state, and a few readings from SAFE_ATTRS that make
sense over time (a thermostat's temperatures, a light's brightness). Never a
Home Assistant state object.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from homeassistant.core import HomeAssistant

from . import grant as G

_LOGGER = logging.getLogger(__name__)

# Readings worth keeping over time. All are in SAFE_ATTRS. Home Assistant itself
# does not record a light's brightness or colour, so a light's history is on/off.
OVER_TIME = ("current_temperature", "temperature", "target_temp_high", "target_temp_low",
             "hvac_action", "current_humidity", "humidity", "brightness", "current_position",
             "percentage", "preset_mode")
MAX_POINTS = 2000   # per device per request; longer series are thinned evenly


class NoRecorder(Exception):
    pass


def _dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=timezone.utc)


def _thin(points: list) -> list:
    if len(points) <= MAX_POINTS:
        return points
    step = len(points) / (MAX_POINTS - 1)
    out = [points[int(i * step)] for i in range(MAX_POINTS - 1)]
    out.append(points[-1])
    return out


def project(states: list) -> list[dict]:
    out = []
    for st in states:
        last = getattr(st, "last_changed", None) or getattr(st, "last_updated", None)
        attrs = dict(getattr(st, "attributes", {}) or {})
        a = {k: attrs[k] for k in OVER_TIME if k in attrs and k in G.SAFE_ATTRS}
        p = {"t": last.timestamp() if last else None, "s": getattr(st, "state", None)}
        if a:
            p["a"] = a
        out.append(p)
    return _thin(out)


async def read(hass: HomeAssistant, entity_ids: list[str], start: float, end: float
               ) -> dict[str, list[dict]]:
    """entity_id -> points, oldest first, from `start` to `end` (seconds since 1970).
    The first point is the state at `start`."""
    if not entity_ids:
        return {}
    try:
        from homeassistant.components.recorder import get_instance, history
        rec = get_instance(hass)
    except Exception as err:  # noqa: BLE001 - no recorder, or it moved
        raise NoRecorder from err

    def job():
        return history.get_significant_states(
            hass, _dt(start), _dt(end), entity_ids=list(entity_ids),
            include_start_time_state=True, significant_changes_only=False,
            minimal_response=False, no_attributes=False)

    try:
        got = await rec.async_add_executor_job(job)
    except Exception as err:  # noqa: BLE001 - a recorder that changed shape
        _LOGGER.warning("Xenia could not read history: %s", type(err).__name__)
        raise NoRecorder from err
    return {eid: project(got.get(eid, [])) for eid in entity_ids}
