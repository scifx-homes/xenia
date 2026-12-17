"""Every place Xenia reads Home Assistant's dashboards. Nothing else does.

Home Assistant has no public Python call for "read dashboard X", so this file
uses the dashboard objects the frontend's own `lovelace/config` command uses.
If a release moves them, this is the one file to fix, and the tests say so.

Reads are cached per dashboard and dropped when Home Assistant announces a save
(`lovelace_updated`), which is also when shares that follow that dashboard tell
their open pages and connected homes to read again.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

_LOGGER = logging.getLogger(__name__)
EVENT_SAVED = "lovelace_updated"


def _all(hass: HomeAssistant) -> dict:
    """Every dashboard by url path. If Home Assistant moved its dashboards,
    shares fall back to the layout saved with them; nothing else breaks."""
    try:
        from homeassistant.components.lovelace.const import LOVELACE_DATA
        data = hass.data.get(LOVELACE_DATA)
        return dict(data.dashboards) if data else {}
    except Exception:  # noqa: BLE001 - an internal that moved
        _LOGGER.warning("Xenia cannot read dashboards in this Home Assistant version; shares use their saved layout")
        return {}


def _key(url_path: Optional[str]) -> Optional[str]:
    """The default dashboard is stored under None; shares may say "" or "lovelace"."""
    return None if url_path in (None, "", "lovelace") else url_path


class Dashboards:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._cache: dict[Optional[str], Any] = {}

    async def load(self, url_path: Optional[str]) -> Optional[dict]:
        """The stored config of one dashboard; None if missing or generated."""
        key = _key(url_path)
        dash = _all(self.hass).get(key)
        if dash is None:              # deleted: no event is sent for that
            self._cache.pop(key, None)
            return None
        if key in self._cache:
            return self._cache[key]
        try:
            got = await dash.async_load(False)
            cfg = got if isinstance(got, dict) else None
        except HomeAssistantError:
            cfg = None
        except Exception:  # noqa: BLE001 - a broken dashboard must not break shares
            _LOGGER.debug("Xenia could not read dashboard %s", url_path, exc_info=True)
            cfg = None
        self._cache[key] = cfg
        return cfg

    def cached(self, url_path: Optional[str]) -> Optional[dict]:
        key = _key(url_path)
        return self._cache.get(key) if key in _all(self.hass) else None

    async def listing(self) -> list[tuple[Optional[str], Optional[str], Optional[dict]]]:
        """(url_path, title, config or None) for every dashboard."""
        out = []
        for url_path, dash in _all(self.hass).items():
            title = (getattr(dash, "config", None) or {}).get("title") if url_path else "Overview"
            out.append((url_path, title, await self.load(url_path)))
        return out

    def follow(self, on_saved: Callable[[Optional[str]], None]) -> Callable[[], None]:
        """Call `on_saved(url_path)` after a dashboard is saved."""
        @callback
        def saved(ev: Event) -> None:
            key = _key(ev.data.get("url_path"))
            self._cache.pop(key, None)
            on_saved(key)
        return self.hass.bus.async_listen(EVENT_SAVED, saved)
