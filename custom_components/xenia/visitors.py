"""Who is visiting a share right now, for the person sensors (sensor.py).

Derived only from what Xenia already holds in memory: the share pages open now
(the /events streams of pages, not of connected homes) and the live views of the
intercom. Nothing here is stored, sent to another home or shown to a holder.

One sensor per active person of a sign-in share, and one "Visitors" sensor for a
share without sign-in. Their state, the strongest that holds:

    talking   they are talking through a camera of the share now
    watching  a live view they started is running
    on_page   their share page is open
    away      none of these

No Home Assistant import at module level: tools/check_visitors.py runs it bare.
"""
from __future__ import annotations

import itertools
from typing import Any, Callable, Iterable, Optional

from . import grant as G

AWAY, ON_PAGE, WATCHING, TALKING = "away", "on_page", "watching", "talking"
STATES = [AWAY, ON_PAGE, WATCHING, TALKING]
ANYONE = "*"              # the key of a share without sign-in: "someone with the link"
SIGNAL = "xenia_visitors"  # dispatcher signal, with the share id; sensor.py listens
DEBOUNCE_S = 0.25         # changes close together reach the sensors once


def key_of(pid: Optional[str]) -> str:
    """The sensor a page or live view counts for: the person, or ANYONE without sign-in."""
    return pid or ANYONE


def wanted(share: G.Share) -> list[str]:
    """The sensors a share has: one per active person when it uses sign-in, else one
    for anyone with the link. None for a share only a connected home may use: its
    visitor is that home, not a person on a page."""
    if share.auth:
        return [p.id for p in share.active_people()]
    if G.home_required(share):
        return []
    return [ANYONE]


def unique_id(share_id: str, key: str) -> str:
    return f"visit-{share_id}-{'anyone' if key == ANYONE else key}"


def available(share: Optional[G.Share], key: str) -> bool:
    """A sensor of a share that is turned off or over, or of a person removed, is unavailable."""
    if share is None or share.status(opening=False) not in ("active", "not_yet"):
        return False
    return key in wanted(share)


def derive(share_id: str, key: str, pages: int, lives: Iterable[Any]) -> tuple[str, Optional[str]]:
    """(state, camera) for one sensor. `pages`: how many of its pages are open.
    `lives`: live views (intercom.Live) of any share; those of this share and key count."""
    mine = [lv for lv in lives if lv.share_id == share_id and key_of(lv.pid) == key]
    talking = [lv for lv in mine if lv.talking_now]
    if talking:
        return TALKING, max(talking, key=lambda lv: lv.started).entity_id
    if mine:
        return WATCHING, max(mine, key=lambda lv: lv.started).entity_id
    return (ON_PAGE if pages > 0 else AWAY), None


def camera_name(state: Any, entity_id: Optional[str]) -> Optional[str]:
    """The camera's name as the owner sees it: its friendly name, else the entity id."""
    if not entity_id:
        return None
    name = (getattr(state, "attributes", None) or {}).get("friendly_name") if state is not None else None
    return str(name) if name else entity_id


def last_seen(share: G.Share, key: str) -> Optional[float]:
    """When they last did something on the share, from what the share keeps (it survives a
    restart): the newest sign-in session of the person, or the last open without sign-in."""
    if key == ANYONE:
        return share.last_used
    t = [rec.get("last") or 0 for rec in share.sessions.values() if rec.get("person") == key]
    return max(t) if t else None


class Visits:
    """The share pages open now, by share and person. Pure: the caller passes how to
    schedule and whom to tell, so changes close together are told once per share."""

    def __init__(self, later: Callable[[float, Callable[[], None]], Any],
                 tell: Callable[[str], None]) -> None:
        self._later, self._tell = later, tell
        self.pages: dict[int, tuple[str, str]] = {}
        self._n = itertools.count(1)
        self._dirty: set[str] = set()
        self._timer: Any = None

    def count(self, share_id: str, key: str) -> int:
        return sum(1 for v in self.pages.values() if v == (share_id, key))

    def page_open(self, share_id: str, pid: Optional[str]) -> int:
        tok = next(self._n)
        self.pages[tok] = (share_id, key_of(pid))
        self.changed(share_id)
        return tok

    def page_close(self, tok: int) -> None:
        v = self.pages.pop(tok, None)
        if v is not None:
            self.changed(v[0])

    def changed(self, share_id: str) -> None:
        self._dirty.add(share_id)
        if self._timer is None:
            self._timer = self._later(DEBOUNCE_S, self.flush)

    def flush(self) -> None:
        self._timer = None
        dirty, self._dirty = self._dirty, set()
        for sid in sorted(dirty):
            self._tell(sid)

    def stop(self) -> None:
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._timer = None
        self._dirty.clear()


DATA = "visits"


def get(hass: Any) -> Optional[Visits]:
    from .const import DOMAIN
    return (getattr(hass, "data", None) or {}).get(DOMAIN, {}).get(DATA)


def changed(hass: Any, share_id: str) -> None:
    """From the intercom and the /events stream: something of this share's visitors changed."""
    v = get(hass)
    if v is not None:
        v.changed(share_id)


def async_setup(hass: Any, entry: Any) -> Visits:
    """From the hub's setup, before the platforms."""
    from homeassistant.helpers.dispatcher import async_dispatcher_send
    from .const import DOMAIN
    d = hass.data[DOMAIN]
    v = Visits(hass.loop.call_later, lambda sid: async_dispatcher_send(hass, SIGNAL, sid))
    d[DATA] = v

    def _stop() -> None:
        v.stop()
        if d.get(DATA) is v:
            d.pop(DATA, None)
    entry.async_on_unload(_stop)
    return v
