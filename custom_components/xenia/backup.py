"""Home Assistant's backup platform: mark the shares that go into a backup.

Home Assistant calls these around every backup it makes (components/backup/manager.py,
async_pre_backup_actions / async_post_backup_actions; HA 2026.10.1). The shares written
just before the copy carry `in_backup`; right after, they are written again without it.
So shares that later load WITH the marker came out of a backup: a restore (recovery.py).
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_pre_backup(hass: HomeAssistant) -> None:
    st = hass.data.get(DOMAIN, {}).get("store")
    if st is not None:
        await st.async_backup_begin()


async def async_post_backup(hass: HomeAssistant) -> None:
    st = hass.data.get(DOMAIN, {}).get("store")
    if st is not None:
        await st.async_backup_end()
