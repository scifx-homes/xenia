"""Where Xenia tells the owner something: their own notification script, or HA's notifications.

An owner who already has one script for every alert (phone first, watch, quiet hours)
picks it under Xenia -> Configure -> Alerts. Xenia then runs it with these variables:

    title       short line, e.g. "Xenia: shared device used"
    message     one or two sentences, plain text
    tag         stable per subject, so a newer alert replaces the older one
    importance  info | important | critical
    actions     a list of {"action": id, "title": label}; empty in release 1

With no script chosen, or when the script is missing or fails, the alert goes to
Home Assistant's notifications as before. An alert is never dropped.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CONF_NOTIFY_SCRIPT = "notify_script"
IMPORTANCE = ("info", "important", "critical")
_BOLD = re.compile(r"(?<!\\)(?:\*\*|__|`)")
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()<>#+!|~-])")


def md(text) -> str:
    """Text from another home, made inert in a Markdown notice (the same as http._md)."""
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~-])", r"\\\1", str(text))[:120]


def plain(message: str) -> str:
    """HA-notification Markdown (bold, and names escaped by http._md) as plain text."""
    return _ESCAPED.sub(r"\1", _BOLD.sub("", message))


def notify_script(hass: HomeAssistant) -> Optional[str]:
    for e in hass.config_entries.async_entries(DOMAIN):
        s = (e.options or {}).get(CONF_NOTIFY_SCRIPT)
        if isinstance(s, str) and s.startswith("script."):
            return s
    return None


@callback
def alert(hass: HomeAssistant, title: str, message: str, *, tag: str,
          importance: str = "info", actions: Optional[list] = None) -> None:
    """Tell the owner. `message` may hold **bold** for HA's notifications; a script gets plain text."""
    if importance not in IMPORTANCE:
        importance = "info"
    script = notify_script(hass)
    _log(hass, title, message, tag, importance, "script" if script and hass.states.get(script) is not None
         else "notifications")
    if script and hass.states.get(script) is not None:
        hass.async_create_task(_run_script(hass, script, title, message, tag, importance, actions or []))
        return
    _fallback(hass, title, message, tag)


_SHARE_IN_TAG = re.compile(r"(?:^|_)(s-[A-Za-z0-9_-]+?)(?:_|$)")


def _log(hass: HomeAssistant, title: str, message: str, tag: str, importance: str, to: str) -> None:
    """Every alert is a line in the home's activity (the Activity tab's Alerts)."""
    st = (hass.data.get(DOMAIN) or {}).get("store")
    if st is None:
        return
    m = _SHARE_IN_TAG.search(tag or "")
    sid = m.group(1) if m and m.group(1) in st.shares else None
    if sid is None:
        sid = next((s for s in st.shares if s in (tag or "")), None)
    t = title[len("Xenia: "):] if title.startswith("Xenia: ") else title
    st.log("alert", sid, title=t[:1].upper() + t[1:], message=plain(message), importance=importance, to=to)


def _fallback(hass: HomeAssistant, title: str, message: str, tag: str) -> None:
    from homeassistant.components import persistent_notification
    persistent_notification.async_create(hass, message, title=title, notification_id=tag)


async def _run_script(hass: HomeAssistant, script: str, title: str, message: str, tag: str,
                      importance: str, actions: list) -> None:
    try:
        await hass.services.async_call(
            "script", "turn_on",
            {"entity_id": script,
             "variables": {"title": title, "message": plain(message), "tag": tag,
                           "importance": importance, "actions": actions}},
            blocking=True)
    except Exception:  # noqa: BLE001 - an alert is never dropped
        _LOGGER.warning("Xenia: the alert script %s failed; using Home Assistant's notifications", script,
                        exc_info=True)
        _fallback(hass, title, message, tag)
