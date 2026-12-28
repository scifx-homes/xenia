"""A new link for the same share (1.0.2, GitHub issue #3: "a 'permanent' share which can
be switched and rotates the link").

- **New link**: a share that is on gets a newly made secret now; the old link stops at once.
- **Turn on with a new link**: a share that was turned off comes back on, the same share
  (id, card, settings, people, history), under a newly made secret.
- **The share's switch** (opt-in per share, `switch.py`): on always means a new link, never
  the old one; off turns the share off.

Each one is written to the rollback guard's journal before it is said done
(store.async_new_link), so a backup restore can never bring an older secret back. People
keep their codes; sessions, open passes, proven-home tokens and the pinned home made under
the old secret are dropped (grant.new_link). The new link is shown only in the panel
(admins), and, for the switch, sent to the one notify service the owner chose. Never in an
entity's state or attributes, never in the activity history.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from homeassistant.core import HomeAssistant

from . import grant as G
from . import live as L
from .const import DOMAIN
from .http import drop_conns

_LOGGER = logging.getLogger(__name__)


def _name_of(user: Any) -> Optional[str]:
    n = getattr(user, "name", None)
    return str(n)[:60] if n else None


async def async_new_link(hass: HomeAssistant, sid: str, *, turn_on: bool, by: str = "panel",
                         user: Any = None) -> G.Share:
    """Make the link new (and turn the share on when `turn_on`). `by` is "panel" or
    "switch"; a switch also starts an end that passed or opens used up again. Raises
    ValueError with a sentence."""
    st = hass.data[DOMAIN]["store"]
    s, _secret, dropped = await st.async_new_link(sid, turn_on=turn_on, by=by, renew=(by == "switch"))
    drop_conns(hass, sid)
    detail = {"sessions": dropped.get("sessions") or None, "home_dropped": True if dropped.get("homes") else None,
              "renewed": ",".join(dropped.get("renewed") or []) or None, "user": _name_of(user)}
    if by == "switch":
        st.log("switched_on", s.id, **detail)
    elif turn_on:
        st.log("turned_on_new_link", s.id, **detail)
    else:
        st.log("new_link", s.id, **detail)
    await L.warm(hass, [s])
    if by == "switch" and s.switch_notify:
        hass.async_create_task(_send(hass, s), f"xenia new link {s.id}")
    return s


async def async_switch_off(hass: HomeAssistant, sid: str, user: Any = None) -> Optional[G.Share]:
    st = hass.data[DOMAIN]["store"]
    s = st.shares.get(sid)
    if s is None or s.revoked is not None:
        return s
    s = await st.async_revoke(sid)
    st.log("switched_off", sid, user=_name_of(user))
    return s


def link_of(hass: HomeAssistant, s: G.Share) -> Optional[str]:
    from .ws import base_urls      # ws imports this module
    base, _no = G.link_base(s, base_urls(hass))
    return G.make_link(base, s.id, s.secret) if base and s.secret else None


async def _send(hass: HomeAssistant, s: G.Share) -> None:
    """The new link, to the notify service the owner chose for this share. Said in
    activity as sent or not, never with the link."""
    st = hass.data[DOMAIN]["store"]
    svc = (s.switch_notify or "").split(".", 1)[-1]
    link = link_of(hass, s)
    if not svc or not link:
        st.log("link_not_sent", s.id, notify=s.switch_notify, why="no address for the link" if not link else None)
        return
    try:
        await hass.services.async_call("notify", svc, {
            "title": f"Xenia: {s.label} is on",
            "message": f"The {s.label} share was turned on with a new link. The old link no longer works. "
                       f"New link: {link}"}, blocking=True)
    except Exception as err:  # noqa: BLE001 - the share is on either way; the owner is told
        _LOGGER.warning("Xenia: could not send the new link for %s with %s: %s", s.label, s.switch_notify, err)
        st.log("link_not_sent", s.id, notify=s.switch_notify)
        return
    st.log("link_sent", s.id, notify=s.switch_notify)
