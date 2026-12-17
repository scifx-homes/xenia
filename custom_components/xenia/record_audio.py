"""Doorbell sound: a repair when a shared Reolink camera's "Record audio" switch is off.

On Reolink cameras that switch also silences the microphone in the live stream, so a
person on the share hears nothing from the door while they watch or talk back. For each
Reolink camera with two-way audio in a share that is on, Xenia finds the reolink
`switch.*_record_audio` of the same device; while it is off, the owner sees a repair
"Turn on Record audio on <camera>", whose fix turns it on. The repair goes when the
switch is on, or the camera leaves every share (or its shares end).

The top of this file is pure (no Home Assistant): tools/check_record_audio.py runs it bare.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Callable, Iterable, Optional

from . import grant as G

_LOGGER = logging.getLogger(__name__)

ISSUE = "record_audio"            # translation key
PREFIX = ISSUE + "_"              # issue id: record_audio_<camera entity id>
DATA = "record_audio"
REFRESH_S = 60                    # a share's end comes with time, not with a change


def issue_id(camera: str) -> str:
    return PREFIX + camera


def shared_cameras(shares: Iterable[G.Share], t: Optional[float] = None) -> dict[str, dict]:
    """Cameras live in a share that is on (or starts later): {entity_id: {"shares": [labels], "talk": bool}}."""
    out: dict[str, dict] = {}
    for s in shares:
        if s.status(t, opening=False) not in ("active", "not_yet"):
            continue
        for sc in s.entities:
            if not sc.entity_id.startswith("camera.") or sc.access not in G.LIVE_LEVELS:
                continue
            c = out.setdefault(sc.entity_id, {"shares": [], "talk": False})
            if s.label not in c["shares"]:
                c["shares"].append(s.label)
            c["talk"] = c["talk"] or sc.access == G.ACCESS_TALK
    return out


def is_record_audio(e: Any) -> bool:
    """A Reolink "Record audio" switch (entity registry entry)."""
    eid = getattr(e, "entity_id", "") or ""
    uid = str(getattr(e, "unique_id", "") or "")
    return (getattr(e, "platform", None) == "reolink" and eid.startswith("switch.")
            and (uid.endswith("record_audio") or eid.endswith("_record_audio")))


def find_switch(entries: Iterable[Any], device_id: Optional[str]) -> Optional[str]:
    """The Record audio switch of this device, or None (not there, or disabled)."""
    if not device_id:
        return None
    hits = sorted(e.entity_id for e in entries
                  if getattr(e, "device_id", None) == device_id and is_record_audio(e)
                  and not getattr(e, "disabled_by", None))
    return hits[0] if hits else None


def plan(shares: Iterable[G.Share], reg: Callable[[str], Any], entries: Callable[[str], Iterable[Any]],
         state: Callable[[str], Optional[str]], two_way: Callable[[str], bool],
         t: Optional[float] = None) -> dict[str, dict]:
    """The repairs that should be open now: {camera: {"switch": entity_id, "shares": [labels]}}.

    `reg(entity_id)`: its entity registry entry or None; `entries(device_id)`: the entries of a
    device; `state(entity_id)`: its state or None; `two_way(camera)`: the camera says it has
    two-way audio. Shared to talk counts as two-way audio too."""
    out: dict[str, dict] = {}
    for cam, info in shared_cameras(shares, t).items():
        e = reg(cam)
        if e is None or getattr(e, "platform", None) != "reolink":
            continue
        if not (info["talk"] or two_way(cam)):
            continue
        sw = find_switch(entries(e.device_id), e.device_id)
        if sw is None or state(sw) != "off":
            continue
        out[cam] = {"switch": sw, "shares": sorted(info["shares"])}
    return out


# ------------------------------------------------------------------ in Home Assistant
class RecordAudio:
    """Keeps the record_audio repairs in step with the shares, the registry and the switches."""

    def __init__(self, hass: Any, st: Any) -> None:
        self.hass, self.st = hass, st
        self.open: set[str] = set()
        self.watch: set[str] = set()
        self.unsubs: list = []
        self._pending = False

    def start(self) -> None:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_STATE_CHANGED
        from homeassistant.core import CoreState, callback
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers.event import async_track_time_interval

        self.unsubs.append(self.st.subscribe(lambda _sid: self.soon()))
        self.unsubs.append(self.hass.bus.async_listen(
            EVENT_STATE_CHANGED, callback(lambda ev: self.soon() if ev.data.get("entity_id") in self.watch else None)))
        self.unsubs.append(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, callback(lambda _ev: self.soon())))
        self.unsubs.append(async_track_time_interval(
            self.hass, callback(lambda _n: self.sync()), timedelta(seconds=REFRESH_S)))
        if self.hass.state is CoreState.running:
            self.sync(sweep=True)
        else:
            self.unsubs.append(self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, callback(lambda _ev: self.sync(sweep=True))))

    def stop(self) -> None:
        for u in self.unsubs:
            try:
                u()
            except Exception:  # noqa: BLE001
                pass
        self.unsubs.clear()
        from homeassistant.helpers import issue_registry as ir
        from .const import DOMAIN
        for cam in list(self.open):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(cam))
        self.open.clear()

    def soon(self) -> None:
        """Changes close together (a share saved, a registry burst at start) sync once."""
        if self._pending:
            return
        self._pending = True

        def _go() -> None:
            self._pending = False
            self.sync()
        self.hass.loop.call_soon(_go)

    def _two_way(self, cam: str) -> bool:
        from .intercom import _camera, _two_way
        c = _camera(self.hass, cam, need_on=False)
        return c is not None and _two_way(c)

    def sync(self, sweep: bool = False) -> None:
        try:
            self._sync(sweep)
        except Exception:  # noqa: BLE001 - a repair must never break sharing
            _LOGGER.exception("Xenia: checking Record audio on shared Reolink cameras failed")

    def _sync(self, sweep: bool) -> None:
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers import issue_registry as ir
        from .const import DOMAIN
        hass = self.hass
        reg = er.async_get(hass)

        def state(eid: str) -> Optional[str]:
            s = hass.states.get(eid)
            return s.state if s else None

        def name(eid: str) -> str:
            s = hass.states.get(eid)
            return s.name if s else eid

        want = plan(self.st.shares.values(), reg.async_get,
                    lambda dev: er.async_entries_for_device(reg, dev) if dev else [],
                    state, self._two_way)
        cams = shared_cameras(self.st.shares.values())
        watch = set(cams)
        for cam in cams:
            e = reg.async_get(cam)
            sw = find_switch(er.async_entries_for_device(reg, e.device_id), e.device_id) if e and e.device_id else None
            if sw:
                watch.add(sw)
        self.watch = watch
        for cam, w in want.items():
            ir.async_create_issue(
                hass, DOMAIN, issue_id(cam), is_fixable=True, is_persistent=False,
                severity=ir.IssueSeverity.WARNING, translation_key=ISSUE,
                data={"switch": w["switch"], "camera": cam},
                translation_placeholders={"camera": name(cam), "switch": name(w["switch"]),
                                          "shares": ", ".join(w["shares"])})
        gone = set(self.open) - set(want)
        if sweep:
            gone |= {i[len(PREFIX):] for (dom, i) in ir.async_get(hass).issues
                     if dom == DOMAIN and i.startswith(PREFIX)} - set(want)
        for cam in gone:
            ir.async_delete_issue(hass, DOMAIN, issue_id(cam))
        self.open = set(want)


def async_setup(hass: Any, entry: Any) -> None:
    """From the hub's setup."""
    from .const import DOMAIN
    d = hass.data[DOMAIN]
    ra = RecordAudio(hass, d["store"])
    try:
        ra.start()
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Xenia: the Record audio check could not start")
        ra.stop()
        return
    d[DATA] = ra

    def _stop() -> None:
        ra.stop()
        if d.get(DATA) is ra:
            d.pop(DATA, None)
    entry.async_on_unload(_stop)
