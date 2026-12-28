"""The receiving side: one connection to another home's share.

A `LinkRuntime` keeps a live copy of the shared entities. Each connection starts
with both homes proving their keys before anything about the share is said
(`grant`, "home to home"): this home asks `hello` with its key and a nonce and no
secret, checks the answer against the other home's key pinned when the link was
added -- a different Home Assistant answering at the same address is refused, not
trusted -- then proves its own key and that it holds the link secret, without
sending the secret. Every later request, reply and streamed event carries a MAC
under a key only the two homes can make (`Conn`).

Then it reads `state` and follows `events`; a `changed` event (the owner edited
the share) reads `state` again. When the stream drops it reconnects with backoff;
when the owner revokes, the share ends or this home is signed out it stops, marks
everything unavailable and raises a repair notice.

Local entities are keyed on the owner's stable key (`grant.stable_key`), never
on the owner's entity_id, so a rename over there does not break automations here.

The other home's KEY can change (recovery.py: a routine rotation, a recovery kit).
The pin is the other home's authority + the last key event seen, next to its key.
When hello offers another key, its key events must carry the pinned key forward
(`recovery.successor`); then the new key is pinned, a repair notice says so, and
the link carries on. Anything else is "wrong_home".

What this home accepts from another is capped, whatever it sends: the size of a
reply and of one event, the number of shared things (per reply and ever made on
one link), the length of every text, how deep a dashboard view goes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from typing import Any, Callable, Optional

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import grant as G
from . import recovery as R
from . import view as V
from .alerts import md
from .const import DOMAIN, EVENT_LINK_STATUS

_LOGGER = logging.getLogger(__name__)

STATUS_SAYS = {
    "connecting": "Connecting to the other home.",
    "live": "Connected.",
    "offline": "The other home cannot be reached right now. Retrying.",
    "revoked": "The owner turned this share off.",
    "expired": "This share has ended.",
    "used_up": "This share has been used as many times as allowed.",
    "not_yet": "This share is not open yet.",
    "invalid": "The link is no longer valid. If the other home made a new link, paste the new one here.",
    "new_link": "The other home made a new link for this share. Ask them for it and paste it here.",
    "wrong_home": "A different Home Assistant answered at that address. Stopped for safety.",
    "signed_out": "The other home signed this connection out. Connect again with a new code.",
    "this_old": "The other home speaks a newer Xenia protocol than this one. Update Xenia here.",
    "other_old": "The other home speaks an older Xenia protocol than this one. It needs an update.",
    "other_home": "Another home is already using this link. Ask the owner for a new one.",
    "not_co_owner": "The owner gave this link to another home.",
    "home_only": "The owner requires the home this link was given to, and this home could not prove it is.",
}
WAIT_FOR_UPDATE = {"this_old", "other_old"}   # not final: retried slowly, with a notice
# Ended in a way the owner can undo (Extend, Add opens, Turn on again): shown as ended, and
# tried again more and more slowly, so the link comes back by itself when the owner brings
# the share back. A link the owner shared again under a new one stays dead: only the new
# link, pasted here, works.
COMEBACK = {"revoked", "expired", "used_up"}
COMEBACK_FIRST = 120.0          # first try after it ended
COMEBACK_MAX = 1800.0           # tries at most this far apart for the first days
COMEBACK_SLOW_AFTER = 3 * 86400
COMEBACK_SLOW = 6 * 3600.0      # after that, four times a day
COMEBACK_STOP = 30 * 86400      # and not at all after a month ("Try again" still works)

# What this home accepts from another, whatever it sends.
MAX_BODY = 4_000_000        # one reply
MAX_EVENT = MAX_BODY        # one streamed event: no bigger than a reply
MAX_ITEMS = 500             # shared things in one reply
MAX_KNOWN = 500             # shared things ever made on one link (each one is an entity here)
MAX_TEXT = 200              # a name, a label, a sentence
MAX_ATTRS = 64              # attributes of one shared thing
MAX_LIST = 100              # items in one attribute list (modes, options)
REFRESH_EVERY = 5.0         # at most one full read per this many seconds, however often `changed` comes
FINAL = {"revoked", "expired", "used_up", "invalid", "wrong_home", "signed_out", "other_home", "not_co_owner",
         "home_only", "new_link"}
# The kinds that arrive with only these attributes, whatever else the other home sends.
_COMMON = ("friendly_name", "icon", "device_class", "supported_features")
DOMAIN_ATTRS = {
    "alarm_control_panel": frozenset(_COMMON + ("code_format", "code_arm_required", "changed_by_type")),
    "media_player": frozenset(_COMMON + ("media_title", "media_artist", "volume_level", "is_volume_muted")),
    "scene": frozenset(_COMMON),
    "script": frozenset(_COMMON),
    "event": frozenset(_COMMON + ("event_type", "event_types")),
}
SHORT = 64                  # an event type, a code format: a word, not a sentence
_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
_EID_RE = re.compile(r"^[a-z0-9_]{1,64}\.[a-z0-9_]{1,128}$")


class LinkError(Exception):
    def __init__(self, code: Any, say: Any = "") -> None:
        code = str(code)[:40] if code else "invalid"
        super().__init__(code)
        self.code, self.say = code, clip(say)


class Unproven(LinkError):
    """A refusal that came before the other home proved anything (no MAC, no proof).
    Whoever answers at the address can send it, so it is never final: the link treats
    it as offline and tries again. Its sentence is always this home's own."""

    def __init__(self, code: Any, say: Any = "") -> None:
        super().__init__(code)
        if say:
            _LOGGER.debug("Xenia: an unproven refusal %s: %s", self.code, clip(say, 80))
        self.say = STATUS_SAYS.get(self.code) or G.Refused(self.code).say


def clip(x: Any, n: int = MAX_TEXT) -> str:
    """Text from the other home: a string, no longer than n."""
    return x[:n] if isinstance(x, str) else ""


def _clean_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v[:MAX_TEXT]
    if isinstance(v, list):
        return [x if isinstance(x, (bool, int, float)) or x is None else str(x)[:MAX_TEXT]
                for x in v[:MAX_LIST] if not isinstance(x, (dict, list))]
    return None


def clean_item(e: Any) -> Optional[dict]:
    """One shared thing from the other home, or None. Its key, id and domain must
    look like what Xenia sends; every text is cut; attributes are flat and few."""
    if not isinstance(e, dict) or not isinstance(e.get("key"), str) or not _KEY_RE.match(e["key"]):
        return None
    eid, dom = e.get("entity_id"), e.get("domain")
    if not isinstance(eid, str) or not _EID_RE.match(eid) or dom != eid.split(".", 1)[0]:
        return None
    attrs = e.get("attributes") if isinstance(e.get("attributes"), dict) else {}
    only = DOMAIN_ATTRS.get(dom)
    a = {}
    for k, v in list(attrs.items())[:MAX_ATTRS]:
        if isinstance(k, str) and len(k) <= 64 and (only is None or k in only):
            cv = _clean_value(v)
            if cv is not None or v is None:
                a[k] = cv
    if only is not None:
        for k in ("code_format", "event_type", "device_class"):
            if isinstance(a.get(k), str):
                a[k] = a[k][:SHORT]
        if isinstance(a.get("event_types"), list):
            a["event_types"] = [x[:SHORT] for x in a["event_types"] if isinstance(x, str)]
    acts = e.get("actions") if isinstance(e.get("actions"), list) else []
    out = {"key": e["key"], "entity_id": eid, "domain": dom, "state": clip(e.get("state"), 255) or "unknown",
           "attributes": a, "last_changed": clip(e.get("last_changed"), 40) or None,
           "access": e.get("access") if e.get("access") in G.ACCESS_LEVELS else G.ACCESS_VIEW,
           "actions": [x for x in acts if isinstance(x, str) and len(x) <= 40][:32]}
    for k in ("paused", "confirm"):
        if e.get(k) is True:
            out[k] = True
    if isinstance(e.get("clamp"), dict):
        out["clamp"] = {k: v for k, v in list(e["clamp"].items())[:8] if isinstance(k, str)
                        and isinstance(v, list) and len(v) == 2 and all(G._num(x) for x in v)}
    if isinstance(e.get("id"), str) and e["id"].startswith("scifx://") and len(e["id"]) <= 300:
        out["id"] = e["id"]
    if isinstance(e.get("controls"), list):
        out["controls"] = [c for c in e["controls"][:16] if isinstance(c, dict)]
    return out


def key_pin(hello: dict) -> tuple[Optional[str], Optional[int]]:
    """The other home's authority and key event number from its hello, when its key
    events verify and end at the key it answers with. (None, None) otherwise: then
    only the raw key is pinned."""
    try:
        state = R.verify_log(hello.get("key_events"))
    except (ValueError, TypeError):
        return None, None
    if state.pub.hex() != hello.get("home_key"):
        return None, None
    return state.authority, state.n


def _own_events(hass: HomeAssistant) -> Optional[list]:
    st = hass.data.get(DOMAIN, {}).get("store")
    ev = getattr(st, "events", None) if st is not None else None
    return list(ev) if ev else None


def _own_key(hass: HomeAssistant):
    """This home's key and its public half (hex), or (None, None) before Xenia loaded it."""
    st = hass.data.get(DOMAIN, {}).get("store")
    key = getattr(st, "key", None) if st is not None else None
    return (key, st.pub_hex) if key is not None else (None, None)


async def read_capped(r: aiohttp.ClientResponse, limit: int = MAX_BODY) -> bytes:
    """A whole reply body, read to the end (one read may return only part of it).
    LinkError past `limit`."""
    if r.content_length is not None and r.content_length > limit:
        raise LinkError("not_xenia", "The other home sent more than a share can hold.")
    buf = bytearray()
    while True:
        chunk = await r.content.read(min(1 << 16, limit + 1 - len(buf)))
        if not chunk:
            break
        buf += chunk
        if len(buf) > limit:
            raise LinkError("not_xenia", "The other home sent more than a share can hold.")
    return bytes(buf)


def _parse(raw: bytes) -> dict:
    try:
        got = json.loads(raw)
    except (ValueError, RecursionError) as err:
        raise LinkError("not_xenia", "That address did not answer like a Xenia share.") from err
    if not isinstance(got, dict):
        raise LinkError("not_xenia", "That address did not answer like a Xenia share.")
    return got


def protocol_check(hello: dict) -> None:
    """Raises LinkError when the two homes cannot understand each other: anything
    but this protocol's major version is refused with one sentence."""
    v = hello.get("v")
    m = re.fullmatch(r"scifx/(\d+)(?:\.\d+)?", v) if isinstance(v, str) else None
    if m is None:
        raise LinkError("not_xenia", "That address did not answer like a Xenia share.")
    major = int(m.group(1))
    if major > G.PROTOCOL_MAJOR:
        raise LinkError("this_old", STATUS_SAYS["this_old"])
    if major < G.PROTOCOL_MAJOR:
        raise LinkError("other_old", STATUS_SAYS["other_old"])


def new_nonce() -> str:
    return secrets.token_urlsafe(24)


def _url(base: str, sid: str, route: str) -> str:
    return f"{base}/api/scifx-share/{sid}/{route}"


async def _send(hass: HomeAssistant, method: str, url: str, headers: dict, data: Optional[bytes] = None,
                timeout: float = 15, params: Optional[dict] = None) -> tuple[int, dict, bytes]:
    """One request, never following a redirect. Returns (status, headers, body)."""
    sess = async_get_clientsession(hass)
    h = dict(headers)
    if data is not None:
        h["Content-Type"] = "application/json"
    try:
        async with sess.request(method, url, headers=h, data=data, params=params, allow_redirects=False,
                                timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            return r.status, dict(r.headers), await read_capped(r)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise LinkError("unreachable", "Could not reach that home.") from err


async def pre_hello(hass: HomeAssistant, base: str, sid: str) -> dict:
    """Step 1, no secret: the other home proves it holds the key it names, for this
    home's key and nonce. Returns its answer with `nonce` added; the CALLER decides
    whether that key is the one it pinned."""
    key, pub = _own_key(hass)
    if key is None:
        raise LinkError("not_ready", "Xenia is still starting. Try again in a moment.")
    nonce = new_nonce()
    status, _h, raw = await _send(hass, "get", _url(base, sid, "hello"), {"X-Scifx-Home": pub, "X-Scifx-Nonce": nonce})
    got = _parse(raw)
    if status != 200 or not got.get("ok"):
        raise Unproven(got.get("code") or "not_xenia", got.get("say"))
    protocol_check(got)
    owner, chal = got.get("home_key"), got.get("challenge")
    if not G.is_key_hex(owner) or not G.is_nonce(chal) or not G.check_hello_proof(
            owner, sid, nonce, chal, pub, got.get("proof")):
        raise LinkError("wrong_home", STATUS_SAYS["wrong_home"])
    got["nonce"] = nonce
    return got


class Conn:
    """One proven connection to the other home. Requests carry a MAC and a sequence
    number; every reply and streamed event must carry the right MAC back, or it is
    not believed (a relay in between can cut the connection, never change it)."""

    def __init__(self, hass: HomeAssistant, base: str, sid: str, token: str, k: bytes) -> None:
        self.hass, self.base, self.sid, self.token, self.k = hass, base, sid, token, k
        self.seq = 0
        self.session: Optional[str] = None
        self.pass_token: Optional[str] = None

    def headers(self, method: str, route: str, query: Optional[dict], body: bytes) -> tuple[dict, str]:
        self.seq += 1
        mac = G.req_mac(self.k, method, f"{self.sid}/{route}", query or {}, self.seq, body,
                        self.session, self.pass_token)
        h = {"X-Scifx-Home-Token": self.token, "X-Scifx-Seq": str(self.seq), "X-Scifx-Mac": mac}
        if self.session:
            h["X-Scifx-Session"] = self.session
        if self.pass_token:
            h["X-Scifx-Pass"] = self.pass_token
        return h, mac

    def check(self, mac: str, status: int, headers: dict, raw: bytes) -> dict:
        got = _parse(raw)
        if not G.same(headers.get("X-Scifx-Mac"), G.resp_mac(self.k, mac, status, raw)):
            # Not from the home that proved itself: never believed, never final.
            raise LinkError("unreachable", "The other home's answer did not check out.")
        return got

    async def request(self, method: str, route: str, query: Optional[dict] = None, body: Optional[dict] = None,
                      timeout: float = 20) -> dict:
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        h, mac = self.headers(method, route, query, data)
        status, rh, raw = await _send(self.hass, method, _url(self.base, self.sid, route), h,
                                      data if body is not None else None, timeout, query)
        got = self.check(mac, status, rh, raw)
        if status != 200 or not got.get("ok"):
            raise LinkError(got.get("code") or "failed", got.get("say") or "")
        return got


async def prove(hass: HomeAssistant, base: str, sid: str, secret: str, pre: dict,
                session: Optional[str] = None) -> tuple[Conn, dict]:
    """Step 2: sign the owner's challenge with this home's key and show this home
    made the connection key (so it holds the secret) -> (a Conn, the answer).
    On a sign-in share the answer says `pending` until `session` is given."""
    key, pub = _own_key(hass)
    nonce, chal, owner = pre["nonce"], pre["challenge"], pre["home_key"]
    k = G.conn_key(G.hash_secret(secret), sid, nonce, chal, pub, owner)
    mac = G.home_mac(k)
    body = {"key": pub, "nonce": nonce, "challenge": chal, "mac": mac,
            "proof": G.home_proof(key, sid, nonce, chal, owner, pub),
            "name": (hass.config.location_name or "")[:60] or None}
    events = _own_events(hass)
    if events:
        body["key_events"] = events   # so a rotation of THIS home keeps the owner's pin
    data = json.dumps(body, separators=(",", ":")).encode()
    h = {"X-Scifx-Session": session} if session else {}
    status, rh, raw = await _send(hass, "post", _url(base, sid, "home"), h, data)
    got = _parse(raw)
    if "X-Scifx-Mac" not in rh:
        if got.get("code") == "unknown" and G.check_not_here_proof(owner, sid, nonce, chal, pub, got.get("not_here")):
            # The owner's key says, for this nonce and challenge, that the link is not
            # valid there (a new link was made, or the share is gone): believed, in our
            # words. Pasting it says so as before; a running link stops ("invalid").
            raise LinkError("unknown", G.Refused("unknown").say)
        # Refused before the other home could check the secret: anyone at the address
        # can send this, so it is not believed as final (the link keeps trying).
        raise Unproven(got.get("code") or "invalid", got.get("say"))
    if not G.same(rh.get("X-Scifx-Mac"), G.resp_mac(k, mac, status, raw)):
        raise LinkError("unreachable", "The other home's answer did not check out.")
    if status != 200 or not got.get("ok"):
        raise LinkError(got.get("code") or "invalid", got.get("say") or "")
    tok = got.get("token")
    if not isinstance(tok, str) or not tok:
        raise LinkError("not_xenia", "The other home did not answer like a Xenia share.")
    c = Conn(hass, base, sid, tok, k)
    c.session = session
    return c, got


async def connect_home(hass: HomeAssistant, base: str, sid: str, secret: str,
                       session: Optional[str] = None, pinned: Optional[str] = None) -> tuple[Conn, dict, dict]:
    """Steps 1 and 2 -> (Conn, the pre-hello, the proof's answer). With `pinned`,
    a different key is refused here (the runtime follows rotations itself)."""
    pre = await pre_hello(hass, base, sid)
    if pinned is not None and pre["home_key"] != pinned:
        raise LinkError("wrong_home", STATUS_SAYS["wrong_home"])
    conn, got = await prove(hass, base, sid, secret, pre, session)
    return conn, pre, got


class LinkRuntime:
    """`link` is one row of the LinkStore: id, title, base, share_id, secret,
    peer_key (pinned at connect), peer_name, and session/who when signed in."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, link: dict) -> None:
        self.hass, self.entry, self.link = hass, entry, link
        self.id: str = link["id"]
        self.base: str = link["base"]
        self.sid: str = link["share_id"]
        self.secret: str = link["secret"]
        self.pinned: str = link["peer_key"]
        self.session: Optional[str] = link.get("session")
        self.pass_token: Optional[str] = link.get("pass")   # when the share counts opens
        self.conn: Optional[Conn] = None        # proven again on every connection
        self.states: dict[str, dict] = {}      # stable key -> projected entity
        self.layout: list[dict] = []
        self.view: Optional[dict] = None       # the owner's dashboard view, cut to the share
        self.view_full: Optional[dict] = None  # the same with HACS cards, when the owner offers them
        self.info: dict = {}
        self.status = "connecting"
        self.updated: Optional[float] = None    # last time anything arrived from the other home
        self.say = STATUS_SAYS["connecting"]
        self._task: Optional[asyncio.Task] = None
        self._known: set[str] = set()
        self._entity_listeners: dict[str, Callable[[], None]] = {}
        self._last_refresh = 0.0
        self._said_full = False
        self._wake = asyncio.Event()

    @property
    def signal_new(self) -> str:
        return f"{DOMAIN}_{self.id}_new"

    @property
    def title(self) -> str:
        return self.link.get("title") or clip(self.info.get("label"), 80) or self.sid

    @property
    def available(self) -> bool:
        """Connected right now: what is shown is current."""
        return self.status == "live"

    @property
    def ended(self) -> bool:
        """The share is over for this home (revoked, ended, signed out...). Not coming back by itself."""
        return self.status in FINAL

    @property
    def home(self) -> str:
        return self.link.get("peer_name") or clip(self.info.get("home"), 80) or "the other home"

    def platform_of(self, ent: dict) -> str:
        """The local entity type for one shared item."""
        return platform_for(ent)

    def listen(self, key: str, cb: Callable[[], None]) -> Callable[[], None]:
        self._entity_listeners[key] = cb
        return lambda: self._entity_listeners.pop(key, None)

    @callback
    def _push(self, keys: Optional[list[str]] = None) -> None:
        for k, cb in list(self._entity_listeners.items()):
            if keys is None or k in keys:
                cb()

    def _set_status(self, status: str, say: str = "") -> None:
        if status == self.status and not say:
            return
        was, self.status = self.status, status
        self.say = say or STATUS_SAYS.get(status, status)
        self._push()
        self.hass.bus.async_fire(EVENT_LINK_STATUS, {
            "link_id": self.id, "title": self.title, "home": self.home,
            "status": status, "was": was, "say": self.say})
        issue_id = f"link_{self.id}"
        if status in FINAL or status in WAIT_FOR_UPDATE:
            ir.async_create_issue(
                self.hass, DOMAIN, issue_id, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key="link_ended",
                translation_placeholders={"name": md(self.title), "why": md(self.say)})
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # --------------------------------------------------------------- run
    def start(self) -> None:
        self._task = self.entry.async_create_background_task(
            self.hass, self._run(), f"xenia link {self.title}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def forget_issue(self) -> None:
        ir.async_delete_issue(self.hass, DOMAIN, f"link_{self.id}")
        ir.async_delete_issue(self.hass, DOMAIN, f"link_{self.id}_key")

    async def _keep_pass(self, token: Optional[str]) -> None:
        self.pass_token = token if isinstance(token, str) and len(token) <= 200 else None
        if self.conn is not None:
            self.conn.pass_token = self.pass_token
        self.link["pass"] = self.pass_token
        await self._save_link()

    def retry_now(self) -> None:
        """Try again at once (the panel's "Try again"): wakes a waiting link, or starts
        one that stopped."""
        if self._task is None or self._task.done():
            self.start()
        else:
            self._wake.set()

    async def _wait(self, secs: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), secs)
        except asyncio.TimeoutError:
            pass

    async def _run(self) -> None:
        delay = 2.0
        ended_at: Optional[float] = None
        later = COMEBACK_FIRST
        while True:
            try:
                await self._session()
                delay, ended_at, later = 2.0, None, COMEBACK_FIRST
            except Unproven as err:
                # Nothing proved it came from the other home: offline, tried again.
                _LOGGER.debug("Xenia link %s: unproven refusal %s", self.title, err.code)
                self._set_status("offline")
            except LinkError as err:
                if err.code in COMEBACK:
                    if err.say:
                        _LOGGER.info("Xenia link %s ended (%s): %s", self.title, err.code, clip(err.say, 80))
                    # Our own sentence, never the other home's: it lands in a repair notice.
                    self._set_status(err.code)
                    now = time.time()
                    ended_at = ended_at or now
                    if now - ended_at > COMEBACK_STOP:
                        return
                    await self._wait(later if now - ended_at < COMEBACK_SLOW_AFTER else COMEBACK_SLOW)
                    later = min(later * 2, COMEBACK_MAX)
                    continue
                if err.code in FINAL or err.code in ("bad_secret", "unknown", "sign_in"):
                    code = {"bad_secret": "invalid", "unknown": "invalid",
                            "sign_in": "signed_out"}.get(err.code, err.code)
                    if err.say:
                        _LOGGER.info("Xenia link %s ended (%s): %s", self.title, code, clip(err.say, 80))
                    # Our own sentence, never the other home's: it lands in a repair notice.
                    self._set_status(code)
                    if code in ("invalid", "new_link"):
                        # A plain refusal, said once and not tried again: a new link made by
                        # the owner never lets the old one back in (only the new link, pasted
                        # here, connects).
                        st = self.hass.data.get(DOMAIN, {}).get("store")
                        if st is not None:
                            st.log("link_refused", None, link=self.id, title=self.title,
                                   home=self.link.get("peer_authority"), code=code)
                    return
                if err.code in WAIT_FOR_UPDATE:
                    self._set_status(err.code)
                    await asyncio.sleep(600)
                    continue
                self._set_status("offline")
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError, ValueError) as err:
                _LOGGER.debug("Xenia link %s dropped: %s", self.title, err)
                self._set_status("offline")
            except Exception:  # noqa: BLE001 - whatever the other home sent, keep going
                _LOGGER.warning("Xenia link %s: unexpected reply, retrying", self.title, exc_info=True)
                self._set_status("offline")
            if self.status in FINAL and self.status not in COMEBACK:
                return
            await self._wait(delay)
            delay = min(delay * 2, 60.0)

    async def _get(self, route: str, query: Optional[dict] = None, timeout: float = 20) -> dict:
        if self.conn is None:
            raise LinkError("unreachable", f"Could not reach {self.home}.")
        return await self.conn.request("get", route, query, timeout=timeout)

    async def _refresh(self) -> None:
        """Everything again: on connect, and each time the owner edits the share."""
        self._last_refresh = time.monotonic()
        counted = self.info.get("opens_left") is not None
        if counted and not self.pass_token:
            body = await self._get("state", {"open": "1"})     # counts one open, gives a pass
            await self._keep_pass(body.get("pass"))
        else:
            try:
                body = await self._get("state")
            except LinkError as err:
                if err.code != "open_first":
                    raise
                await self._keep_pass(None)                   # the pass was dropped over there
                body = await self._get("state", {"open": "1"})
                await self._keep_pass(body.get("pass"))
        layout = body.get("layout")
        self.layout = layout[:MAX_ITEMS] if isinstance(layout, list) and len(json.dumps(layout)) <= 200_000 else []
        self.view = V.sane_view(body.get("view"))
        self.view_full = V.sane_view(body.get("view_full"))
        was_co = bool(self.info.get("co_owner"))
        self.info.update(_info(body))
        self._co_owner_check(was_co)
        self._apply(body.get("entities", []), replace=True)
        from .scifx_ha import async_put_received
        self.hass.async_create_task(async_put_received(self.hass, self))

    async def _session(self) -> None:
        self.conn = None
        pre = await pre_hello(self.hass, self.base, self.sid)
        # The pinned key must sign this fresh challenge: an address taken over by
        # someone else cannot answer it, whatever key it claims to have. A key it
        # rotated to is followed only when its key events prove it.
        if pre["home_key"] != self.pinned:
            await self._follow_rotation(pre, pre["home_key"])
        else:
            await self._keep_pin(pre)
        self.conn, _ = await prove(self.hass, self.base, self.sid, self.secret, pre, self.session)
        self.conn.pass_token = self.pass_token
        hello = await self.conn.request("get", "hello")
        was_co = bool(self.info.get("co_owner"))
        self.info = _info(hello)
        self._co_owner_check(was_co)
        await self._refresh()
        await self._stream()

    async def _stream(self) -> None:
        conn = self.conn
        h, mac = conn.headers("get", "events", {}, b"")
        sess = async_get_clientsession(self.hass)
        async with sess.get(_url(self.base, self.sid, "events"), headers=h, allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=None, sock_read=90)) as r:
            if r.status != 200:
                raw = await read_capped(r)
                got = conn.check(mac, r.status, dict(r.headers), raw)
                raise LinkError(got.get("code") or "offline", got.get("say") or "")
            self._set_status("live")
            event, data, size, eid, n = None, [], 0, None, 0
            pending_refresh: Optional[asyncio.TimerHandle] = None
            try:
                async for line in _lines(r):
                    if line.startswith(":"):
                        continue
                    if line.startswith("id:"):
                        eid = line[3:].strip()
                    elif line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        size += len(line)
                        if size > MAX_EVENT:
                            raise ConnectionError("event too big")
                        data.append(line[5:].strip())
                    elif line == "" and event:
                        text = "\n".join(data)
                        if not G.same(eid, G.event_mac(conn.k, mac, n, event, text)):
                            raise ConnectionError("an event that did not check out")
                        n += 1
                        payload = _parse(text.encode()) if data else {}
                        if event == "hello":
                            self._apply(payload.get("entities", []), replace=True)
                        elif event == "state":
                            self._apply([payload])
                        elif event == "changed":
                            # Read again at most every REFRESH_EVERY seconds, however often it comes.
                            wait = self._last_refresh + REFRESH_EVERY - time.monotonic()
                            if wait <= 0:
                                await self._refresh()
                            elif pending_refresh is None:
                                pending_refresh = self.hass.loop.call_later(wait, self._refresh_later)
                        elif event == "end":
                            raise LinkError(payload.get("code") or "revoked", payload.get("say") or "")
                        event, data, size, eid = None, [], 0, None
            finally:
                if pending_refresh is not None:
                    pending_refresh.cancel()
        raise ConnectionError("stream closed")

    def _refresh_later(self) -> None:
        async def run() -> None:
            try:
                await self._refresh()
            except Exception:  # noqa: BLE001 - the stream goes on; the next `changed` reads again
                _LOGGER.debug("Xenia link %s: a delayed read failed", self.title, exc_info=True)
        self.hass.async_create_task(run(), f"xenia link {self.id} read")

    @callback
    def _apply(self, ents: Any, replace: bool = False) -> None:
        ents = [c for c in (clean_item(e) for e in (ents if isinstance(ents, list) else [])[:MAX_ITEMS])
                if c is not None]
        # A key never seen is a new entity here: at most MAX_KNOWN on one link, ever.
        room = MAX_KNOWN - len(self._known)
        fresh = [e for e in ents if e["key"] not in self._known]
        if len(fresh) > room:
            drop = {e["key"] for e in fresh[max(0, room):]}
            ents = [e for e in ents if e["key"] not in drop]
            if not self._said_full:
                self._said_full = True
                _LOGGER.warning("Xenia link %s: the other home sent more shared things than one link can hold "
                                "(%d); the rest are left out", self.title, MAX_KNOWN)
        if replace:
            self.states = {e["key"]: e for e in ents}
        else:
            for e in ents:
                self.states[e["key"]] = e
        self.updated = G.now()
        new = [e for e in self.states.values() if e["key"] not in self._known]
        if new:
            self._known.update(e["key"] for e in new)
            async_dispatcher_send(self.hass, self.signal_new, new)
        self._push(None if replace else [e["key"] for e in ents])

    async def _save_link(self) -> None:
        ls = self.hass.data.get(DOMAIN, {}).get("linkstore")
        if ls is not None:
            await ls.async_save()

    async def _keep_pin(self, hello: dict) -> None:
        """Same key: remember the authority and a newer event number (a recommit),
        so a shorter log is refused later."""
        auth, n = key_pin(hello)
        if auth is None:
            return
        if self.link.get("peer_authority") not in (None, auth):
            raise LinkError("wrong_home", STATUS_SAYS["wrong_home"])
        if self.link.get("peer_authority") != auth or int(self.link.get("peer_n") or 0) < n:
            self.link["peer_authority"], self.link["peer_n"] = auth, max(n, int(self.link.get("peer_n") or 0))
            await self._save_link()

    async def _follow_rotation(self, hello: dict, offered: str) -> None:
        """The other home answers with another key. Its key events must carry the
        pinned key forward to that one, under the same authority; else wrong_home."""
        try:
            state = R.successor(hello.get("key_events"), self.pinned, int(self.link.get("peer_n") or 0))
        except (ValueError, TypeError):
            raise LinkError("wrong_home", STATUS_SAYS["wrong_home"]) from None
        if state.pub.hex() != offered or self.link.get("peer_authority") not in (None, state.authority):
            raise LinkError("wrong_home", STATUS_SAYS["wrong_home"])
        old = self.pinned
        self.pinned = self.link["peer_key"] = offered
        self.link["peer_authority"], self.link["peer_n"] = state.authority, state.n
        await self._save_link()
        st = self.hass.data.get(DOMAIN, {}).get("store")
        if st is not None:
            st.log("peer_rekeyed", None, link=self.id, home=state.authority, key=offered[:16], old_key=old[:16],
                   n=state.n)
        _LOGGER.warning("Xenia link %s: the other home changed its key (event %d); following it",
                        self.title, state.n)
        ir.async_create_issue(
            self.hass, DOMAIN, f"link_{self.id}_key", is_fixable=False, is_persistent=False,
            severity=ir.IssueSeverity.WARNING, translation_key="peer_key_changed",
            translation_placeholders={"name": md(self.link.get("peer_name") or self.title), "link": md(self.title)})

    def _co_owner_check(self, was: bool) -> None:
        """Two owners: the other home withdrawing co-ownership is never silent here."""
        now_co = bool(self.info.get("co_owner"))
        if was and not now_co:
            from .alerts import alert
            alert(self.hass, "Xenia: co-ownership withdrawn",
                  f"{md(self.title)}: the other home withdrew this home's co-ownership. "
                  "What the share still allows keeps working.",
                  tag=f"xenia_co_{self.id}", importance="important")

    async def co_ledger(self, limit: int = 100) -> list:
        """A co-owned share's activity, read from the home that hosts the device."""
        body = await self._get("ledger", {"limit": str(int(limit))})
        rows = body.get("rows")
        return [r for r in rows if isinstance(r, dict)][:200] if isinstance(rows, list) else []

    async def leave(self) -> None:
        """Best effort, when this home disconnects: sign out, and the owner sees the home leave."""
        if self.conn is None:
            return
        for route, body in (("signout", {}), ("home", {"leave": True})):
            if route == "signout" and not self.session:
                continue
            try:
                await self.conn.request("post", route, body=body, timeout=10)
            except LinkError:
                pass

    # --------------------------------------------------------------- history
    async def history(self, key: Optional[str], start: Optional[float], end: Optional[float]) -> dict:
        """The other home's history for one shared item (or all), inside the
        period their share allows. Series come back keyed on the stable key."""
        params: dict = {}
        if key is not None:
            ent = self.states.get(key)
            if ent is None:
                raise LinkError("out_of_scope", "That is not part of this share.")
            params["entity"] = ent["entity_id"]
        if start is not None:
            params["start"] = str(start)
        if end is not None:
            params["end"] = str(end)
        try:
            return await self._get("history", params, timeout=60)
        except LinkError as err:
            if err.code == "unreachable":
                raise LinkError("unreachable", f"Could not reach {self.home}.") from err
            raise

    # --------------------------------------------------------------- act
    async def act(self, key: str, action: str, data: Optional[dict] = None,
                  by: Optional[str] = None) -> None:
        ent = self.states.get(key)
        if ent is None:
            raise LinkError("out_of_scope", "That is not part of this share.")
        if self.conn is None:
            raise LinkError("unreachable", f"Could not reach {self.home}.")
        body = {"entity_id": ent["entity_id"], "action": action, "data": data or {}}
        if by:
            body["by"] = by[:60]
        try:
            # known offline: still try (it may be back), but do not keep the person waiting
            got = await self.conn.request("post", "act", body=body, timeout=20 if self.available else 6)
        except LinkError as err:
            if err.code == "unreachable":
                raise LinkError("unreachable", f"Could not reach {self.home}.") from err
            raise
        if isinstance(got.get("entity"), dict):
            self._apply([got["entity"]])


async def _lines(r: aiohttp.ClientResponse):
    """The lines of a server-sent event stream, split here so a line may be as long
    as MAX_EVENT (aiohttp's own line reader stops far below that)."""
    buf = bytearray()
    async for chunk in r.content.iter_any():
        buf += chunk
        while True:
            i = buf.find(b"\n")
            if i < 0:
                break
            line, buf = bytes(buf[:i]), buf[i + 1:]
            yield line.decode("utf-8", "replace").rstrip("\r")
        if len(buf) > MAX_EVENT:
            raise ConnectionError("event too big")


def _info(body: dict) -> dict:
    """What this home keeps from a hello or state answer: a few fields, short."""
    out = {}
    for k in ("label", "home", "status", "until", "v", "authority"):
        if isinstance(body.get(k), str):
            out[k] = body[k][:MAX_TEXT]
    if G.is_key_hex(body.get("home_key")):
        out["home_key"] = body["home_key"]
    if isinstance(body.get("every"), int) and not isinstance(body.get("every"), bool):
        out["every"] = body["every"]
    h = body.get("history")
    if isinstance(h, dict):
        out["history"] = {k: h[k] for k in ("from", "to", "rolling_hours") if G._num(h.get(k))}
    for k in ("auth", "co_owner", "home_only", "public"):
        if k in body:
            out[k] = bool(body.get(k))
    if body.get("temp_unit") in ("°C", "°F"):
        out["temp_unit"] = body["temp_unit"]
    if isinstance(body.get("opens_left"), int) and not isinstance(body.get("opens_left"), bool):
        out["opens_left"] = body["opens_left"]
    elif "opens_left" in body:
        out["opens_left"] = None
    return out


def platform_for(ent: dict) -> str:
    """Which local entity type mirrors a shared one."""
    if ent.get("actions") and ent["domain"] in NATIVE:
        return NATIVE[ent["domain"]]
    dom, ctl = ent["domain"], bool(ent.get("actions"))
    if dom == "climate":
        return "climate"     # see-only still reads best as a thermostat
    if dom == "binary_sensor":
        return "binary_sensor"
    if dom in ("light", "switch", "input_boolean", "fan", "siren"):
        return "switch" if ctl else "binary_sensor"
    if dom == "lock":
        return "lock" if ctl else "sensor"
    if dom == "cover":
        return "cover" if ctl else "sensor"
    if dom in ("alarm_control_panel", "media_player", "event"):
        return dom           # see-only still reads best as the same kind: an alarm shows its state
    if dom in ("script", "button", "input_button"):
        return "button" if ctl else "sensor"
    return "sensor"


# A shared device you may control arrives as the same kind of device, so
# Home Assistant's own cards, voice and automations treat it as one. A script
# arrives as a button: an integration cannot add scripts, and a script run from
# another home is a press, not something this home can edit or follow.
NATIVE = {"light": "light", "fan": "fan", "climate": "climate", "number": "number",
          "input_number": "number", "select": "select", "input_select": "select",
          "scene": "scene"}

