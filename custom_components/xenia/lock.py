"""Shared locks with control access: lock, unlock, and open the door when the
lock over there can. A lock that asks for a code asks for it here too; the code
is checked by the lock over there. The owner is notified of every use."""
from __future__ import annotations

from homeassistant.components.lock import LockEntity, LockEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "lock", SharedLock)


class SharedLock(XeniaEntity, LockEntity):
    @property
    def _a(self) -> dict:
        return self.shared.get("attributes", {})

    @property
    def supported_features(self):
        f = LockEntityFeature(0)
        sf = self._a.get("supported_features")
        if "open" in self.shared.get("actions", []) and isinstance(sf, int) and sf & LockEntityFeature.OPEN:
            f |= LockEntityFeature.OPEN
        return f

    @property
    def code_format(self):
        cf = self._a.get("code_format")
        return cf if isinstance(cf, str) and cf else None

    def _st(self):
        return self.shared.get("state")

    @property
    def is_locked(self):
        v = self._st()
        return None if v in (None, "unavailable", "unknown") else v == "locked"

    @property
    def is_locking(self):
        return self._st() == "locking"

    @property
    def is_unlocking(self):
        return self._st() == "unlocking"

    @property
    def is_jammed(self):
        return self._st() == "jammed"

    @property
    def is_open(self):
        return self._st() == "open"

    @property
    def is_opening(self):
        return self._st() == "opening"

    def _code(self, kwargs) -> dict | None:
        code = kwargs.get("code")
        return {"code": str(code)} if code not in (None, "") else None

    async def async_lock(self, **kwargs) -> None:
        await self._act("lock", self._code(kwargs))

    async def async_unlock(self, **kwargs) -> None:
        await self._act("unlock", self._code(kwargs))

    async def async_open(self, **kwargs) -> None:
        await self._act("open", self._code(kwargs))
