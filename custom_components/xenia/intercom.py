"""Xenia intercom: live video, and talking back, through a share.

Xenia carries no video. It judges who may start a live view, passes the set-up
messages (offer, answer, ICE candidates) between the phone page and the camera
through Home Assistant's own camera WebRTC API, keeps a list of the open live
views, and closes them itself. Video and sound go browser <-> camera (go2rtc or a
camera with its own WebRTC), directly or through the relay the camera's client
configuration names. The one exception is talk to a Reolink camera ("stream",
below): the phone's sound passes through the home on its way to the camera.

    POST /api/scifx-share/<id>/live                    {"entity_id"} -> {session, ice_servers, talk}
    POST /api/scifx-share/<id>/live/<session>/offer    {"offer"} -> {answer, candidates}
    POST /api/scifx-share/<id>/live/<session>/candidate {"candidate": {candidate, sdpMid, sdpMLineIndex}}
    POST /api/scifx-share/<id>/live/<session>/alive    {"talking"?} -> {candidates, left_s}; every 20 s
    POST /api/scifx-share/<id>/live/<session>/close
    POST /api/scifx-share/<id>/live/<session>/talk     -> {ticket}   (talk "stream" only)
    GET  /api/scifx-share/<id>/live/<session>/talk     WebSocket: the ticket, then 16 kHz PCM frames

Talking goes one of two ways, and the answer to starting a live view says which
(`talk`: "webrtc", "stream" or null):

- "webrtc": the phone's microphone is a WebRTC audio track to the camera
  (go2rtc's backchannel, or a camera with its own WebRTC).
- "stream": a Reolink camera or doorbell (also behind a Reolink NVR) that can take
  sound over Reolink's own connection (reolink_talk.py). Preferred for Reolink
  always: go2rtc's backchannel does not reach a camera behind an NVR. The WebRTC
  offer stays receive-only for audio; the page sends its microphone as 16 kHz
  16-bit mono PCM over a WebSocket opened with a one-time ticket, which only a
  holder with `talk` gets, from a judged request. The home buffers it, encodes it,
  paces it and ends it on the same rules as the live view (and on 45 s without sound).

Every call is judged like the rest of the share (secret, window, person, pass,
home) and then against the live view itself. The rules:

- `watch` (live video and the camera's sound) and `talk` (also the phone's
  microphone) are per camera in a share. `talk` needs sign-in with codes and is
  never on a public link (grant.check_scoping / check_public).
- With `watch` only, the phone's offer is rewritten before the camera sees it:
  every audio and video section the phone offered to send becomes receive-only
  (sendrecv -> recvonly, sendonly -> inactive) and its stream ids are dropped.
  The camera's answer is checked too: it must not ask to receive audio.
- The relay servers (TURN, with short-lived credentials) come from the camera's
  client configuration, only in the answer to starting a live view, only to a
  holder with watch or talk on that camera. /state and /home never carry them.
- A live view ends when the share is turned off, paused, ends or leaves its
  window, the camera leaves the share or drops to a lower level, the person is
  removed, signed out or outside their hours, no ping comes for 45 s, or after
  10 minutes. Re-judged on every change to the share and every 5 s anyway.
- At most 2 live views per share and 4 per home at once.
- One activity line when a live view starts and one when it ends (how long,
  why, whether the microphone was used). No video or sound is recorded.

A doorbell press (an `event` entity with device class doorbell, or the visitor
sensor some doorbells have) on the same device as a shared camera is sent to
the share's open pages as a `ring` event on the existing /events stream.

The top of this file is pure (no Home Assistant imports) so tools/check_intercom.py
can test it offline. Home Assistant is imported inside the functions below it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import grant as G

_LOGGER = logging.getLogger(__name__)

PING_S = 20               # the page pings this often
SILENT_S = 45             # no ping for this long: closed
MAX_S = 600               # longest live view; then "Keep watching" starts a new one
PER_SHARE = 2             # live views open at once on one share
PER_HOME = 4              # ... and on the whole home
TICK_S = 5                # re-judged this often (and on every change to the share)
STARTS_PER_MINUTE = 12    # live views started per share per minute, whoever asks
MAX_SDP = 32_000          # bytes in an offer
MAX_MEDIA = 6             # m= sections in an offer
MAX_CAND_IN = 64          # candidates a phone may send for one live view
MAX_CAND_OUT = 64         # candidates kept for the phone to collect
MAX_ICE_SERVERS = 8
ANSWER_WAIT_S = 10        # how long the camera has to answer
RING_GAP_S = 10           # one ring per camera in this many seconds
TOMBSTONES = 200          # ended live views remembered, so a late ping hears why
TICKET_S = 20             # a talk ticket must be used within this long, once
TALK_HELLO_S = 5          # the page has this long to send its ticket on the talk WebSocket
TALK_OVER_LIMIT = 40      # frames refused for going too fast before a talk is ended
TALK_PATHS = ("webrtc", "stream")
MAX_BODY = 48_000         # an offer's body: an offer of MAX_SDP, JSON-quoted (http.MAX_BODY is 16 KB)
RT_RATE = 16000           # what the page sends on the "stream" path (reolink_talk.RATE_IN)

SAYS = {
    "no_live": "This share shows a picture from this camera, not live video.",
    "live_full": "Live view is busy right now. Try again in a few minutes.",
    "no_webrtc": "This camera can't show live video here.",
    "live_failed": "The camera did not start live video.",
    "bad_offer": "That live view request was not valid.",
    "live_ended": "This live view has ended.",
    "time_up": "Live view ended after 10 minutes.",
    "silent": "Live view stopped because this page went quiet.",
    "closed": "Live view ended.",
    "replaced": "Live view moved to a new window.",
    "paused": "The owner has paused this share.",
    "no_talk": "The owner changed this share. Start live view again.",
    "out_of_scope": "This camera is no longer part of this share.",
    "camera_gone": "The camera stopped.",
    "talk_busy": "Someone else is talking through this camera right now.",
    "no_talk_here": "This camera can't take your voice right now.",
    "talk_failed": "Talking stopped: the camera did not take the sound.",
    "talk_too_fast": "Talking stopped: too much sound was sent.",
    "talk_silent": "Talking stopped after 45 seconds without sound.",
}


def refused(code: str, http: int = 403) -> G.Refused:
    return G.Refused(code, http, SAYS.get(code) or G.Refused.SAYS.get(code))


def say(code: str) -> str:
    return SAYS.get(code) or G.Refused.SAYS.get(code) or SAYS["live_ended"]


# ------------------------------------------------------------------ permission
def live_access(share: G.Share, entity_id: str, paused: bool = False) -> Optional[str]:
    """`watch` or `talk` when this share lets its holders see this camera live, else None.
    A public, summaries or zone-only share, or a paused one, never does."""
    if paused or share.public or share.stats_only or share.presence:
        return None
    if G.domain_of(entity_id) != "camera":
        return None
    sc = next((e for e in share.entities if e.entity_id == entity_id), None)
    if sc is None or sc.access not in G.LIVE_LEVELS:
        return None
    return sc.access


def judge_live(share: G.Share, entity_id: str, bound: Optional[set] = None, paused: bool = False) -> str:
    """May a holder of this share start a live view of this camera? Returns the level."""
    sc = next((e for e in share.entities if e.entity_id == entity_id), None)
    if sc is None or (bound is not None and entity_id not in bound):
        raise refused("out_of_scope")
    if paused and sc.access in G.LIVE_LEVELS:
        raise refused("paused")
    acc = live_access(share, entity_id, paused)
    if acc is None:
        raise refused("no_live")
    return acc


# ------------------------------------------------------------------ SDP
DIRS = ("sendrecv", "sendonly", "recvonly", "inactive")
_DIR_RE = re.compile(r"^a=(sendrecv|sendonly|recvonly|inactive)\s*$")
_SEND_ONLY_ATTRS = re.compile(r"^a=(ssrc|ssrc-group|msid|msid-semantic)[:\s]")
NO_SEND = {"sendrecv": "recvonly", "sendonly": "inactive", "recvonly": "recvonly", "inactive": "inactive"}


def _split(sdp: str) -> tuple[list[str], list[list[str]]]:
    lines = [ln for ln in sdp.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln != ""]
    head: list[str] = []
    media: list[list[str]] = []
    for ln in lines:
        if ln.startswith("m="):
            media.append([ln])
        elif media:
            media[-1].append(ln)
        else:
            head.append(ln)
    return head, media


def _kind(sec: list[str]) -> str:
    return sec[0][2:].split(" ", 1)[0].lower()


def _dir(sec: list[str], default: str = "sendrecv") -> str:
    found = [m.group(1) for m in (_DIR_RE.match(ln) for ln in sec[1:]) if m]
    return found[-1] if found else default


def directions(sdp: str) -> list[tuple[str, str]]:
    """[(kind, direction)] for each m= section, as the side that wrote this SDP sees it."""
    head, media = _split(sdp)
    dflt = _dir(["-"] + head)
    return [(_kind(sec), _dir(sec, dflt)) for sec in media]


def check_offer(sdp: Any) -> str:
    """A phone's offer, as far as Xenia needs it to be sane. Raises Refused("bad_offer")."""
    if not isinstance(sdp, str) or not sdp or len(sdp) > MAX_SDP or "\x00" in sdp:
        raise refused("bad_offer", 400)
    if not sdp.lstrip().startswith("v=0"):
        raise refused("bad_offer", 400)
    head, media = _split(sdp)
    kinds = [_kind(sec) for sec in media]
    if not media or len(media) > MAX_MEDIA or not any(k in ("audio", "video") for k in kinds):
        raise refused("bad_offer", 400)
    return sdp


def rewrite_offer(sdp: str, talk: bool) -> str:
    """The offer the camera sees. Video is always receive-only. Audio may be sent
    only with `talk`; otherwise it becomes receive-only too. A session-level
    direction is moved into each section, so nothing is inherited by accident."""
    head, media = _split(sdp)
    dflt = _dir(["-"] + head)
    out = [ln for ln in head if not _DIR_RE.match(ln)]
    if not talk:
        out = [ln for ln in out if not _SEND_ONLY_ATTRS.match(ln)]
    for sec in media:
        kind = _kind(sec)
        if kind not in ("audio", "video"):
            out.extend(sec)                      # a data channel carries no camera media
            continue
        cur = _dir(sec, dflt)
        keep_send = kind == "audio" and talk
        new = cur if keep_send else NO_SEND[cur]
        body = [ln for ln in sec[1:] if not _DIR_RE.match(ln)]
        if not keep_send:
            body = [ln for ln in body if not _SEND_ONLY_ATTRS.match(ln)]
        out.append(sec[0])
        out.extend(body)
        out.append("a=" + new)
    return "\r\n".join(out) + "\r\n"


def answer_ok(answer: Any, talk: bool) -> bool:
    """The camera's answer, from its side: without `talk` it may send audio but never receive it."""
    if not isinstance(answer, str) or not answer.lstrip().startswith("v=0"):
        return False
    if talk:
        return True
    return all(d in ("sendonly", "inactive") for k, d in directions(answer) if k in ("audio", "video"))


def clean_candidate(raw: Any) -> Optional[dict]:
    """A phone's ICE candidate -> {candidate, sdpMid, sdpMLineIndex}, or None when it is not one."""
    if not isinstance(raw, dict):
        return None
    c = raw.get("candidate")
    if not isinstance(c, str) or len(c) > 512 or "\n" in c or "\r" in c:
        return None
    if c and not c.startswith(("candidate:", "a=candidate:")):
        return None
    c = c[2:] if c.startswith("a=") else c
    mid = raw.get("sdpMid")
    idx = raw.get("sdpMLineIndex")
    if mid is not None and (not isinstance(mid, str) or len(mid) > 32):
        return None
    if idx is not None and (not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < MAX_MEDIA):
        return None
    if mid is None and idx is None:
        idx = 0
    out: dict = {"candidate": c}
    if mid is not None:
        out["sdpMid"] = mid
    if idx is not None:
        out["sdpMLineIndex"] = idx
    return out


def ice_servers(frontend: Any) -> list[dict]:
    """The camera's client configuration (`to_frontend_dict()`) -> what the phone's
    RTCPeerConnection takes: urls, and a username and credential where the relay has them."""
    try:
        raw = frontend["configuration"]["iceServers"]
    except (KeyError, TypeError):
        return []
    out = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict):
            continue
        urls = s.get("urls")
        urls = [urls] if isinstance(urls, str) else urls
        urls = [u for u in (urls or []) if isinstance(u, str) and re.match(r"^(stun|turn|turns):", u)]
        if not urls:
            continue
        item: dict = {"urls": urls[:8]}
        if isinstance(s.get("username"), str) and isinstance(s.get("credential"), str):
            item["username"], item["credential"] = s["username"], s["credential"]
        out.append(item)
    return out[:MAX_ICE_SERVERS]


# ------------------------------------------------------------------ the list of live views
def holder_of(token: Optional[str]) -> str:
    """Who holds a live view: the sign-in session it was started under ("" without sign-in)."""
    return G.hash_session(token) if token else ""


def public_id(live_id: str) -> str:
    """What other pages of the same share may see of a live view's id."""
    return hashlib.sha256(("scifx/live/1\x00" + live_id).encode()).hexdigest()[:16]


@dataclass
class Live:
    id: str
    share_id: str
    entity_id: str
    access: str
    holder: str
    started: float
    last: float
    who: Optional[str] = None
    pid: Optional[str] = None              # the person's id, next to the name in the history
    home: Optional[str] = None
    src: Optional[str] = None
    ha_sid: Optional[str] = None           # Home Assistant's own session id for the camera
    offered: bool = False
    talked: bool = False
    cand_in: int = 0
    out: list = field(default_factory=list)   # the camera's candidates, waiting for the phone
    path: Optional[str] = None             # how talk goes: "webrtc", "stream" (reolink_talk) or None
    ticket: Optional[tuple] = None         # (sha256 of the one-time talk ticket, expires)
    run: Any = None                        # the talk going on now ("stream"): a TalkRun
    speaking: bool = False                 # the page says its microphone is on now ("webrtc")
    link: str = ""                         # the share's secret hash when it started: a new link ends it

    @property
    def talk(self) -> bool:
        return self.access == G.ACCESS_TALK

    @property
    def webrtc_talk(self) -> bool:
        """The phone may send sound in the WebRTC offer: only with talk, and only when talk goes that way."""
        return self.talk and self.path == "webrtc"

    @property
    def stream_talk(self) -> bool:
        return self.talk and self.path == "stream"

    @property
    def talking_now(self) -> bool:
        """Talking through the camera right now: a talk running on the "stream" path, or
        the page's microphone on over WebRTC (it says so on every ping, and at once on a change)."""
        return self.talk and (self.run is not None if self.path == "stream"
                              else self.path == "webrtc" and self.speaking)


def talk_path(talk: bool, stream_ok: bool, two_way: bool) -> Optional[str]:
    """How a holder with this level talks through this camera. Reolink's own connection
    first (it works behind an NVR, where go2rtc's backchannel stays silent), then WebRTC."""
    if not talk:
        return None
    if stream_ok:
        return "stream"
    return "webrtc" if two_way else None


def new_ticket(lv: Live, t: float) -> str:
    """A one-time ticket for the talk WebSocket (a browser cannot put headers on one)."""
    tok = secrets.token_urlsafe(24)
    lv.ticket = (hashlib.sha256(tok.encode()).hexdigest(), t + TICKET_S)
    return tok


def use_ticket(lv: Live, tok: Any, t: float) -> bool:
    """True once for a ticket that is this live view's, unused and in time."""
    held, lv.ticket = lv.ticket, None
    if held is None or not isinstance(tok, str) or not tok or len(tok) > 128 or t > held[1]:
        return False
    return secrets.compare_digest(held[0], hashlib.sha256(tok.encode()).hexdigest())


class Registry:
    """Open live views. Pure: the caller passes the time and does the closing."""

    def __init__(self, per_share: int = PER_SHARE, per_home: int = PER_HOME) -> None:
        self.per_share, self.per_home = per_share, per_home
        self.lives: dict[str, Live] = {}
        self.ended: dict[str, str] = {}       # id -> why, the last TOMBSTONES of them

    def of_share(self, share_id: str) -> list[Live]:
        return [x for x in self.lives.values() if x.share_id == share_id]

    def stale_of(self, share_id: str, holder: str, entity_id: str) -> list[Live]:
        """The same signed-in person's earlier live view of the same camera: the new one replaces it."""
        if not holder:
            return []
        return [x for x in self.lives.values()
                if x.share_id == share_id and x.holder == holder and x.entity_id == entity_id]

    def open(self, share_id: str, entity_id: str, access: str, holder: str, t: float, **kw: Any) -> Live:
        """Counted at once (before any await), so live views asked for together cannot all pass."""
        if len(self.lives) >= self.per_home or len(self.of_share(share_id)) >= self.per_share:
            raise refused("live_full", 503)
        lv = Live(id=secrets.token_urlsafe(24), share_id=share_id, entity_id=entity_id, access=access,
                  holder=holder, started=t, last=t, **kw)
        self.lives[lv.id] = lv
        return lv

    def get(self, live_id: str, share_id: str, holder: str) -> Live:
        lv = self.lives.get(live_id)
        if lv is None or lv.share_id != share_id or (lv.holder and lv.holder != holder):
            why = self.ended.get(live_id) if lv is None else None
            raise G.Refused(why or "live_ended", 410, say(why or "live_ended"), {"live_code": why or "live_ended"})
        return lv

    def end(self, live_id: str, why: str) -> Optional[Live]:
        lv = self.lives.pop(live_id, None)
        if lv is not None:
            self.ended[live_id] = why
            while len(self.ended) > TOMBSTONES:
                self.ended.pop(next(iter(self.ended)))
        return lv


def judge_still(share: Optional[G.Share], lv: Live, t: float, bound: Optional[set] = None,
                paused: bool = False, zone: Optional[str] = None) -> Optional[str]:
    """None while this live view may go on, else why it ends."""
    if share is None:
        return "revoked"
    st = share.status(t, opening=False)
    if st != "active":
        return st
    if lv.link and not G.same(share.secret_sha256, lv.link):
        return "new_link"           # started on the old link: it ends with it, sign-in or not
    if paused:
        return "paused"
    acc = live_access(share, lv.entity_id)
    if acc is None or (bound is not None and lv.entity_id not in bound):
        return "out_of_scope"
    if lv.talk and acc != G.ACCESS_TALK:
        return "no_talk"            # cannot renegotiate down: start again as watch
    if G.home_required(share) and lv.home is None:
        return "home_only"
    if share.auth:
        rec = share.sessions.get(lv.holder) if lv.holder else None
        p = share.person(rec.get("person")) if rec else None
        if p is None or p.removed is not None:
            return "signed_out"
        try:
            G.judge_windows(p, t, zone)
        except G.Refused as err:
            return err.code
    if t - lv.last > SILENT_S:
        return "silent"
    if t - lv.started >= MAX_S:
        return "time_up"
    return None


# ------------------------------------------------------------------ doorbells
def is_ring(domain: str, old: Optional[str], new: Optional[str], device_class: Optional[str],
            translation_key: Optional[str]) -> bool:
    """A doorbell press, from one state change. An `event` entity with device class
    doorbell gets a new timestamp per press; a visitor sensor (Reolink) goes off -> on."""
    if new in (None, "unavailable", "unknown") or old in (None, "unavailable"):
        return False
    if domain == "event" and device_class == "doorbell":
        return new != old
    if domain == "binary_sensor" and (translation_key == "visitor" or device_class == "doorbell"):
        return old == "off" and new == "on"
    return False


class TalkRun:
    """One talk on the "stream" path: the page's frames in, a reolink_talk.TalkPump out.
    The live view holds it (Live.run); ending the live view aborts it at once."""

    def __init__(self, pump: Any, on_ready: Optional[Callable[[], None]] = None) -> None:
        self.pump = pump
        self.on_ready = on_ready
        self.over = 0
        self.done = asyncio.Event()

    def feed(self, data: Any) -> bool:
        ok = self.pump.feed(data)
        if not ok and not self.pump.stopping and not self.pump.aborted:
            self.over += 1
            if self.over > TALK_OVER_LIMIT:
                self.abort("talk_too_fast")
        return ok

    def stop(self) -> None:
        self.pump.stop()

    def abort(self, why: str) -> None:
        self.pump.abort(why)

    def ready(self) -> None:
        if self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:  # noqa: BLE001
                pass


def talk_end_code(why: str) -> str:
    """What the page is told when a talk ends: the pump's own reasons get talk wording."""
    return {"silent": "talk_silent"}.get(why, why)


# ================================================================== Home Assistant
DATA = "intercom"


def _now() -> float:
    return G.now()


class Intercom:
    """One per home: the registry, its timer, the doorbell watch, and who listens per share."""

    def __init__(self, hass: Any, st: Any) -> None:
        self.hass, self.st = hass, st
        self.reg = Registry()
        self.listeners: dict[str, set] = {}
        self.unsubs: list = []
        self.ring_last: dict[str, float] = {}
        self.starts = G.RateLimiter()
        self._reolink: Any = None

    @property
    def reolink(self) -> Any:
        """Talk over Reolink's own connection (reolink_talk.ReolinkTalk), made on first use."""
        if self._reolink is None:
            from .reolink_talk import ReolinkTalk
            self._reolink = ReolinkTalk(self.hass)
        return self._reolink

    async def stream_ok(self, entity_id: str) -> bool:
        """This camera takes sound over Reolink's own connection."""
        try:
            return await self.reolink.can_talk(entity_id)
        except Exception:  # noqa: BLE001 - never stop a live view over it
            _LOGGER.exception("Xenia intercom: asking %s for its talk ability failed", entity_id)
            return False

    def talked(self, share: G.Share, lv: Live) -> None:
        """The first time a live view's microphone is used: one activity line and a notification."""
        if lv.talked or not lv.talk:
            return
        lv.talked = True
        if self.st is not None:
            self.st.log("talk", share.id, entity=lv.entity_id, who=lv.who, pid=lv.pid, src=lv.src)
        try:
            from .alerts import alert
            from .http import _md
            s = self.hass.states.get(lv.entity_id)
            name = s.name if s else lv.entity_id
            alert(self.hass, "Xenia: someone is talking",
                  f"{_md(lv.who or 'Someone with the link')} is talking through {_md(name)} "
                  f"via {_md(share.label)}.", tag=f"xenia_{share.id}_{lv.entity_id}_talk",
                  importance="important")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Xenia intercom: the talk notification failed")

    def talk_state(self, share: Optional[G.Share], lv: Live, was: bool) -> None:
        """After anything that may start or stop a talk: the person sensors hear of it, and a
        start is the `talk` event (an instant trigger), next to the one-time line and alert."""
        if lv.talking_now == was:
            return
        from .visitors import changed
        changed(self.hass, lv.share_id)
        if lv.talking_now and share is not None:
            self.talked(share, lv)
            self._announce(share, "talk", entity_id=lv.entity_id, **({"who": lv.who} if lv.who else {}))

    async def run_talk(self, lv: Live, run: TalkRun) -> str:
        """One talk through Reolink's own connection. Returns why it ended."""
        from .reolink_talk import TalkBusy
        try:
            why = await self.reolink.talk(lv.entity_id, run.pump, on_ready=run.ready)
        except TalkBusy:
            why = "talk_busy"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Xenia intercom: talking through %s failed", lv.entity_id)
            why = "talk_failed"
        finally:
            if lv.run is run:
                lv.run = None
                self.talk_state(self.st.shares.get(lv.share_id) if self.st else None, lv, True)
            run.done.set()
        return why

    # ------------------------------------------------------------ life
    def start(self) -> None:
        from homeassistant.const import EVENT_STATE_CHANGED
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_time_interval
        from datetime import timedelta
        # Both run in the event loop (callback), never in a worker thread.
        self.unsubs.append(self.st.subscribe(self._share_changed))
        self.unsubs.append(async_track_time_interval(self.hass, callback(lambda _n: self.rejudge()),
                                                     timedelta(seconds=TICK_S)))
        self.unsubs.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, callback(lambda ev: self._on_state(ev))))
        # The Reolink talk self-check, once, at start (logged once if anything it needs is missing).
        self.hass.async_create_task(self.reolink.async_check())

    def stop(self) -> None:
        for u in self.unsubs:
            try:
                u()
            except Exception:  # noqa: BLE001
                pass
        self.unsubs.clear()
        for lid in list(self.reg.lives):
            self.end(lid, "closed", log=False)

    # ------------------------------------------------------------ listeners (the /events seam)
    def listen(self, share_id: str, cb: Callable[[str, dict], None]) -> Callable[[], None]:
        self.listeners.setdefault(share_id, set()).add(cb)
        return lambda: self.listeners.get(share_id, set()).discard(cb)

    def tell(self, share_id: str, kind: str, data: dict) -> None:
        for cb in list(self.listeners.get(share_id, ())):
            try:
                cb(kind, data)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Xenia intercom listener failed")

    # ------------------------------------------------------------ judging
    def _bound(self, share: G.Share) -> set:
        from .http import _bound
        return _bound(self.hass, share)

    def _cam(self, entity_id: str, need_on: bool = True) -> Any:
        return _camera(self.hass, entity_id, need_on)

    def _announce(self, share: G.Share, what: str, **extra: Any) -> None:
        """The xenia_access event (Logbook, automations), like every other use of a share."""
        from .http import _fire
        _fire(self.hass, share, what, None, **extra)

    def _cams_of_device(self, device_id: Optional[str]) -> set:
        if not device_id:
            return set()
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(self.hass)
        return {e.entity_id for e in er.async_entries_for_device(reg, device_id) if e.domain == "camera"}

    def _paused(self, share: Optional[G.Share]) -> bool:
        from . import recovery as R
        return share is not None and R.is_paused(share)

    def why_end(self, lv: Live, t: Optional[float] = None) -> Optional[str]:
        share = self.st.shares.get(lv.share_id) if self.st else None
        bound = self._bound(share) if share is not None else None
        why = judge_still(share, lv, _now() if t is None else t, bound, self._paused(share),
                          self.hass.config.time_zone)
        if why is None and self._cam(lv.entity_id) is None:
            why = "camera_gone"
        return why

    def rejudge(self, share_id: Optional[str] = None) -> None:
        for lv in list(self.reg.lives.values()):
            if share_id is not None and lv.share_id != share_id:
                continue
            try:
                why = self.why_end(lv)
            except Exception:  # noqa: BLE001 - a judge that fails closes the live view
                _LOGGER.exception("Xenia intercom: judging a live view failed")
                why = "closed"
            if why:
                self.end(lv.id, why)

    def _share_changed(self, sid: str) -> None:
        self.rejudge(sid)

    # ------------------------------------------------------------ closing
    def end(self, live_id: str, why: str, log: bool = True) -> Optional[Live]:
        lv = self.reg.end(live_id, why)
        if lv is None:
            return None
        from .visitors import changed
        changed(self.hass, lv.share_id)          # the person sensors: no longer watching
        if lv.run is not None:
            lv.run.abort(why)                # the talk stops with the live view, at once
        lv.ticket = None
        if lv.ha_sid:
            cam = self._cam(lv.entity_id, need_on=False)
            if cam is not None:
                try:
                    cam.close_webrtc_session(lv.ha_sid)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Xenia intercom: closing a camera session failed")
        if log and self.st is not None:
            secs = int(round(_now() - lv.started))
            share = self.st.shares.get(lv.share_id)
            self.st.log("live_end", lv.share_id, entity=lv.entity_id, who=lv.who, pid=lv.pid, home=lv.home, seconds=secs,
                        why=why, talked=lv.talked or None)
            if share is not None:
                self._announce(share, "live_end", entity_id=lv.entity_id, seconds=secs, why=why,
                               **({"talked": True} if lv.talked else {}), **({"who": lv.who} if lv.who else {}))
        self.tell(lv.share_id, "live_end", {"session": public_id(lv.id), "entity_id": lv.entity_id,
                                            "code": why, "say": say(why)})
        return lv

    # ------------------------------------------------------------ doorbells
    def _on_state(self, ev: Any) -> None:
        eid = ev.data.get("entity_id") or ""
        dom = eid.split(".", 1)[0]
        if dom not in ("event", "binary_sensor"):
            return
        new, old = ev.data.get("new_state"), ev.data.get("old_state")
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(self.hass).async_get(eid)
        dc = (new.attributes.get("device_class") if new is not None else None) or (
            ent.device_class or ent.original_device_class if ent else None)
        if not is_ring(dom, old.state if old else None, new.state if new else None, dc,
                       ent.translation_key if ent else None):
            return
        self.ring(eid, ent.device_id if ent else None)

    def ring(self, source: str, device_id: Optional[str]) -> int:
        """Tell every open page of every share that may watch a camera of this doorbell. Returns how many shares."""
        cams = self._cams_of_device(device_id)
        n = 0
        t = _now()
        for share in list(self.st.shares.values()):
            if share.status(opening=False) != "active" or self._paused(share):
                continue
            live = [e.entity_id for e in share.entities if live_access(share, e.entity_id)]
            hit = [c for c in live if c in cams]
            if not hit and source in share.scope():
                hit = live[:1]           # the doorbell itself is shared, next to a camera
            if not hit:
                continue
            cam = hit[0]
            key = share.id + "\x00" + cam
            if t - self.ring_last.get(key, 0) < RING_GAP_S:
                continue
            self.ring_last[key] = t
            self.st.note("ring", share, entity=cam)
            self.tell(share.id, "ring", {"entity_id": cam, "at": G.iso(t)})
            from .push import ring as _push_ring   # push-seam: and to the phones with notifications on
            _push_ring(self.hass, share, cam)
            n += 1
        return n


def _camera(hass: Any, entity_id: str, need_on: bool = True) -> Any:
    """The camera entity object, or None."""
    try:
        from homeassistant.components.camera.const import DATA_COMPONENT
        comp = hass.data.get(DATA_COMPONENT)
        cam = comp.get_entity(entity_id) if comp is not None else None
    except Exception:  # noqa: BLE001
        return None
    if cam is None or (need_on and not cam.is_on):
        return None
    return cam


def _webrtc(cam: Any) -> bool:
    from homeassistant.components.camera.const import StreamType
    try:
        return StreamType.WEB_RTC in cam.camera_capabilities.frontend_stream_types
    except Exception:  # noqa: BLE001
        return False


def _two_way(cam: Any) -> bool:
    try:
        return bool(cam.camera_capabilities.two_way_audio)
    except Exception:  # noqa: BLE001
        return False


def get(hass: Any) -> Optional[Intercom]:
    from .const import DOMAIN
    return hass.data.get(DOMAIN, {}).get(DATA)


def listen(hass: Any, share_id: str, cb: Callable[[str, dict], None]) -> Callable[[], None]:
    """For the /events stream (intercom-seam in http.py): rings and live-view endings of one share."""
    ic = get(hass)
    return ic.listen(share_id, cb) if ic is not None else (lambda: None)


def async_setup(hass: Any, entry: Any) -> None:
    """From the hub's setup (intercom-seam in __init__.py)."""
    from .const import DOMAIN
    d = hass.data[DOMAIN]
    ic = Intercom(hass, d["store"])
    try:
        ic.start()
    except Exception:  # noqa: BLE001 - the intercom must never stop sharing from starting
        _LOGGER.exception("Xenia intercom could not start; live video is off")
        ic.stop()
        return
    d[DATA] = ic

    def _stop() -> None:
        ic.stop()
        if d.get(DATA) is ic:
            d.pop(DATA, None)
    entry.async_on_unload(_stop)
    if not d.get("intercom_views"):
        for view in views():
            hass.http.register_view(view())
        d["intercom_views"] = True


# ------------------------------------------------------------------ the routes
def views() -> tuple:
    from aiohttp import web
    from .http import MAX_BODY as BODY, _Base, _body, _bound, _fire, _home, _reply

    def _ok(request: Any, body: dict) -> Any:
        return _reply(request, {"ok": True, **body})

    class LiveStartView(_Base):
        url = "/api/scifx-share/{share_id}/live"
        name = "api:xenia:live"

        async def post(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            try:
                body = await _body(request)
                st, share, person = self._open(request, share_id)
            except G.Refused as err:
                return self._refuse(err, request)
            ic = get(hass)
            if ic is None:
                return self._refuse(G.Refused("unknown", 404), request)
            eid = str(body.get("entity_id") or "")
            who = person.name if person else None
            pid = person.id if person else None
            try:
                acc = judge_live(share, eid, _bound(hass, share), ic._paused(share))
            except G.Refused as err:
                st.note("refused", share, code=err.code, entity=eid, who=who, pid=pid, src=self._who(request))
                return self._refuse(err, request)
            cam = ic._cam(eid)
            if cam is None or not _webrtc(cam):
                return self._refuse(refused("no_webrtc", 409), request)
            # How talk goes, decided before the live view is counted (asking a Reolink
            # channel for its talk ability is a round trip; the answer is kept a while).
            path = talk_path(acc == G.ACCESS_TALK, acc == G.ACCESS_TALK and await ic.stream_ok(eid), _two_way(cam))
            holder = holder_of(request.headers.get("X-Scifx-Session"))
            for old in ic.reg.stale_of(share.id, holder, eid):
                ic.end(old.id, "replaced")
            if not ic.starts.allow(share.id, "*", STARTS_PER_MINUTE):
                return self._refuse(G.Refused("slow_down", 429), request)
            try:
                lv = ic.reg.open(share.id, eid, acc, holder, _now(), who=who, pid=pid, home=_home(request),
                                 src=self._who(request), path=path, link=share.secret_sha256)
            except G.Refused as err:
                st.note("refused", share, code=err.code, entity=eid, who=who, pid=pid, src=self._who(request))
                return self._refuse(err, request)
            try:
                ice = ice_servers(cam.async_get_webrtc_client_configuration().to_frontend_dict())
            except Exception:  # noqa: BLE001 - no relay: direct connections still work on the same network
                _LOGGER.exception("Xenia intercom: no client configuration for %s", eid)
                ice = []
            st.log("live", share.id, entity=eid, who=who, pid=pid, home=lv.home, talk=lv.talk or None, src=lv.src)
            from .visitors import changed
            changed(hass, share.id)              # the person sensors: watching
            _fire(hass, share, "live", person, entity_id=eid)
            return _ok(request, {"session": lv.id, "public": public_id(lv.id), "entity_id": eid, "access": acc,
                        "talk": lv.path, "may_talk": lv.talk,
                        "ice_servers": ice, "ping_s": PING_S, "max_s": MAX_S})

    class LiveSessionView(_Base):
        url = "/api/scifx-share/{share_id}/live/{live_id}/{what}"
        name = "api:xenia:live:session"

        async def post(self, request: Any, share_id: str, live_id: str, what: str) -> Any:
            hass = request.app["hass"]
            ic = get(hass)
            try:
                # An offer is the one body here that may pass the usual 16 KB (MAX_SDP, JSON-quoted).
                body = await _body(request, MAX_BODY if what == "offer" else BODY)
                st, share, person = self._open(request, share_id)
                if ic is None:
                    raise G.Refused("unknown", 404)
                lv = ic.reg.get(live_id, share.id, holder_of(request.headers.get("X-Scifx-Session")))
            except G.Refused as err:
                return self._refuse(err, request)
            if what == "close":
                ic.end(lv.id, "closed")
                return _ok(request, {})
            why = ic.why_end(lv)
            if why:
                ic.end(lv.id, why)
                return self._refuse(G.Refused(why, 410, say(why), {"live_code": why}), request)
            if what == "offer":
                return await self._offer(request, ic, share, lv, body)
            if what == "candidate":
                return await self._candidate(request, ic, lv, body)
            if what == "alive":
                lv.last = _now()
                was = lv.talking_now
                lv.speaking = body.get("talking") is True
                ic.talk_state(share, lv, was)
                out, lv.out = lv.out, []
                return _ok(request, {"candidates": out, "left_s": max(0, int(lv.started + MAX_S - _now()))})
            if what == "talk":
                # A one-time ticket for the talk WebSocket: only for talk on the "stream" path,
                # judged like every other call above (share, person, pass, home, the live view).
                if not lv.stream_talk:
                    return self._refuse(refused("no_talk_here", 409), request)
                if ic.reolink.busy(lv.entity_id) and lv.run is None:
                    return self._refuse(refused("talk_busy", 409), request)
                return _ok(request, {"ticket": new_ticket(lv, _now()), "rate": RT_RATE, "frame_ms": 20})
            return self._refuse(G.Refused("bad_action", 400), request)

        async def get(self, request: Any, share_id: str, live_id: str, what: str) -> Any:
            """The talk WebSocket. A browser cannot send headers here, so the page first
            gets a one-time ticket from the judged POST .../talk and sends it as the first message."""
            hass = request.app["hass"]
            ic = get(hass)
            lv = ic.reg.lives.get(live_id) if ic is not None and what == "talk" else None
            if lv is None or lv.share_id != share_id or not lv.stream_talk:
                return self._refuse(G.Refused("live_ended", 410, say("live_ended"), {"live_code": "live_ended"}), request)
            return await _talk_socket(hass, ic, lv, request)

        async def _offer(self, request: Any, ic: Intercom, share: G.Share, lv: Live, body: dict) -> Any:
            if lv.offered:
                return self._refuse(refused("bad_offer", 400), request)
            try:
                # Sound from the phone goes in the offer only when talk goes over WebRTC.
                sdp = rewrite_offer(check_offer(body.get("offer")), lv.webrtc_talk)
            except G.Refused as err:
                return self._refuse(err, request)
            cam = ic._cam(lv.entity_id)
            if cam is None or not _webrtc(cam):
                ic.end(lv.id, "camera_gone")
                return self._refuse(refused("no_webrtc", 409), request)
            from homeassistant.components.camera.webrtc import WebRTCAnswer, WebRTCCandidate, WebRTCError
            lv.offered = True
            lv.ha_sid = secrets.token_hex(16)
            got: dict = {}
            done = asyncio.Event()

            def send_message(msg: Any) -> None:
                if ic.reg.lives.get(lv.id) is not lv:
                    return               # ended meanwhile: nothing more reaches the page
                if isinstance(msg, WebRTCAnswer):
                    got["answer"] = msg.answer
                    done.set()
                elif isinstance(msg, WebRTCCandidate):
                    if len(lv.out) < MAX_CAND_OUT:
                        lv.out.append(msg.candidate.to_dict())
                elif isinstance(msg, WebRTCError):
                    got["error"] = msg.code
                    done.set()
            try:
                await cam.async_handle_async_webrtc_offer(sdp, lv.ha_sid, send_message)
                await asyncio.wait_for(done.wait(), ANSWER_WAIT_S)
            except Exception as exc:  # noqa: BLE001 - report, do not leak internals
                _LOGGER.warning("Xenia intercom: %s did not answer: %s", lv.entity_id, type(exc).__name__)
                got.setdefault("error", type(exc).__name__)
            if "answer" not in got or not answer_ok(got.get("answer"), lv.webrtc_talk):
                if "answer" in got:
                    _LOGGER.warning("Xenia intercom: %s answered asking to receive sound on a watch-only "
                                    "live view; closed", lv.entity_id)
                ic.end(lv.id, "live_failed")
                return self._refuse(G.Refused("live_failed", 502, say("live_failed")), request)
            out, lv.out = lv.out, []
            lv.last = _now()
            return _ok(request, {"answer": got["answer"], "candidates": out})

        async def _candidate(self, request: Any, ic: Intercom, lv: Live, body: dict) -> Any:
            c = clean_candidate(body.get("candidate"))
            if c is None or not lv.offered or lv.cand_in >= MAX_CAND_IN:
                return self._refuse(refused("bad_offer", 400), request)
            lv.cand_in += 1
            if not c["candidate"]:
                return _ok(request, {})           # end of candidates
            cam = ic._cam(lv.entity_id)
            if cam is None:
                return self._refuse(refused("no_webrtc", 409), request)
            from webrtc_models import RTCIceCandidateInit
            try:
                await cam.async_on_webrtc_candidate(lv.ha_sid, RTCIceCandidateInit(
                    c["candidate"], sdp_mid=c.get("sdpMid"), sdp_m_line_index=c.get("sdpMLineIndex")))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Xenia intercom: candidate refused by %s: %s", lv.entity_id, exc)
            return _ok(request, {})

    async def _talk_socket(hass: Any, ic: Intercom, lv: Live, request: Any) -> Any:
        from aiohttp import WSMsgType
        from . import reolink_talk as RT
        ws = web.WebSocketResponse(max_msg_size=RT.FRAME_MAX + 256, heartbeat=20)
        await ws.prepare(request)

        async def end(code: str, close: int = 1000) -> Any:
            if not ws.closed:
                try:
                    await ws.send_json({"type": "end", "code": code, "say": "" if code == "stopped" else say(code)})
                    await ws.close(code=close)
                except Exception:  # noqa: BLE001 - the page is gone
                    pass
            return ws

        try:
            first = await asyncio.wait_for(ws.receive(), TALK_HELLO_S)
        except asyncio.TimeoutError:
            return await end("live_ended", 4401)
        tok = None
        if first.type == WSMsgType.TEXT:
            try:
                tok = json.loads(first.data).get("ticket")
            except Exception:  # noqa: BLE001
                tok = None
        if ic.reg.lives.get(lv.id) is not lv or not use_ticket(lv, tok, _now()):
            return await end("live_ended", 4401)
        why = ic.why_end(lv)
        if why:
            ic.end(lv.id, why)
            return await end(why)
        share = ic.st.shares.get(lv.share_id)
        old = lv.run
        if old is not None:                      # an earlier talk of this live view: finish it first
            old.abort("replaced")
            try:
                await asyncio.wait_for(old.done.wait(), RT.RESET_TIMEOUT_S + 2)
            except asyncio.TimeoutError:
                return await end("talk_busy")
            if ic.reg.lives.get(lv.id) is not lv:   # the live view ended while the earlier talk finished
                return await end(ic.reg.ended.get(lv.id) or "live_ended")

        def ready() -> None:
            if not ws.closed:
                hass.async_create_task(ws.send_json({"type": "ready"}))
        run = TalkRun(RT.TalkPump(), ready)
        was = lv.talking_now
        lv.run = run
        ic.talk_state(share, lv, was)
        task = hass.async_create_background_task(ic.run_talk(lv, run), f"xenia talk {lv.entity_id}")

        async def finish() -> None:
            why = await asyncio.shield(task)
            await end(talk_end_code(why))
        fin = hass.async_create_task(finish())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    run.feed(msg.data)
                elif msg.type == WSMsgType.TEXT and msg.data.strip() in ('"stop"', "stop", '{"type":"stop"}'):
                    run.stop()
                if task.done():
                    break
        finally:
            run.stop()                           # the page stopped or went away: what is left plays, then reset
        try:
            await asyncio.wait_for(asyncio.shield(fin), RT.RESET_TIMEOUT_S + 5)
        except Exception:  # noqa: BLE001
            pass
        return ws

    return (LiveStartView, LiveSessionView)
