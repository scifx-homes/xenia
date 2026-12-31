"""The share, served by Home Assistant's own web server.

Whatever already makes this Home Assistant reachable from outside -- Home
Assistant Link (formerly Cloud), a tunnel, a reverse proxy -- carries these routes too. Xenia
adds no server and no service in the middle.

    GET  /scifx-share/<id>                 the phone page (HTML; the secret stays in #k=)
    GET  /api/scifx-share/<id>/hello       who is sharing, is the share open, is sign-in needed
    POST /api/scifx-share/<id>/signin      {"code"} -> a session, when the share asks for sign-in
    POST /api/scifx-share/<id>/signout     ends that session
    GET  /api/scifx-share/<id>/state       cards + the scoped entities, projected
    GET  /api/scifx-share/<id>/events      live changes (server-sent events)
    POST /api/scifx-share/<id>/act         {"entity_id", "action", "data", "by"?}
    GET  /api/scifx-share/<id>/history     ?entity=&start=&end= -> past states, inside the
                                           period the share allows (`grant.judge_history`)
    GET  /api/scifx-share/<id>/snapshot    ?entity= -> one camera picture, judged per request
    GET  /api/scifx-share/<id>/credential  ?id= -> a Wi-Fi name, password and join text
    POST /api/scifx-share/<id>/home        a receiving home proves its key -> a connection token,
                                           or {"leave": true} on that connection
    GET  /api/scifx-share/<id>/ledger      a co-owned share's activity, for the co-owner home
    POST /api/xenia-recover                "Recover my home" with an export (admin only)

The same link serves a phone and another Home Assistant. A phone sends the secret
in `X-Scifx-Key`. A home never sends it: both homes prove their keys first and
every request on the connection carries a MAC under a key made from the secret
(`grant`, "home to home"). The first home to prove is pinned on the share and a
different home with the same link is refused; the owner can also refuse phones
(`home_only`, always on a co-owned share).

None of these use a Home Assistant login (`requires_auth = False`). Each one is
judged on every call (`grant.judge_open` or the connection's MAC); when the share
asks for sign-in, everything past hello/signin also needs `X-Scifx-Session`
(`grant.judge_session`), and the entity-level calls ask `grant.judge_action`. The
JSON is built by `grant.project_state`, never a Home Assistant state object.
Request bodies are refused above MAX_BODY.
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import math
import os
import re
from typing import Any, Optional

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.helpers import entity_registry as er

from . import grant as G
from . import live as L
from . import recovery as R
from . import past as P
from . import controls as C
from . import proof as PF
import time

from . import i18n as I18N
from .const import DOMAIN, EVENT_ACCESS, HEARTBEAT_S
from .store import ShareStore

_LOGGER = logging.getLogger(__name__)
HERE = os.path.dirname(__file__)
HISTORY_PER_MINUTE = 20      # history reads per share and holder per minute; one at a time each
HISTORY_AT_ONCE = 3          # history reads running at once for one share
BAD_NONCE = "A nonce is 8 to 64 letters, digits, - or _."
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff"}
MAX_BODY = 16_384            # a request body: an action, a code, a proof
HELLO_PER_MINUTE = 60        # proofs asked by one address, any share
CHALLENGES = 2000            # outstanding home challenges, whole home
CHALLENGES_PER_ADDRESS = 20
MAX_CONNS = 1000             # proven home connections kept in memory
_FIELD_RE = re.compile(r"^[a-z0-9_.]{1,100}$")


def _field(x: Any) -> str:
    """A holder-given id for the history: kept when it looks like one, else marked."""
    x = str(x if x is not None else "")
    return x if _FIELD_RE.match(x) else "(not valid: %d characters)" % len(x)


async def _raw(request: web.Request, limit: int = MAX_BODY) -> bytes:
    """The body's bytes, read to the end. Refused above `limit` (G.Refused "too_big").
    MAX_BODY everywhere, except the few routes that name their own cap (a live
    view's offer, a recorded voice message)."""
    if request.content_length is not None and request.content_length > limit:
        raise G.Refused("too_big", 413)
    buf = bytearray()
    while True:
        chunk = await request.content.read(limit + 1 - len(buf))
        if not chunk:
            break
        buf += chunk
        if len(buf) > limit:
            raise G.Refused("too_big", 413)
    return bytes(buf)


async def _body(request: web.Request, limit: int = MAX_BODY) -> dict:
    """The JSON body, read to the end. Refused above `limit` (G.Refused "too_big").
    The raw bytes are kept for a home connection's MAC."""
    buf = await _raw(request, limit)
    request["xenia_body"] = bytes(buf)
    try:
        got = json.loads(buf) if buf else {}
    except (ValueError, RecursionError):
        return {}
    return got if isinstance(got, dict) else {}


def _reply(request: Optional[web.Request], body: dict, status: int = 200) -> web.Response:
    """JSON with the no-store headers. On a home connection the reply carries its MAC."""
    data = json.dumps(body, separators=(",", ":")).encode()
    headers = dict(NO_STORE)
    k = request.get("xenia_k") if request is not None else None
    if k:
        headers["X-Scifx-Mac"] = G.resp_mac(k, request["xenia_mac"], status, data)
    return web.Response(body=data, status=status, content_type="application/json", headers=headers)


def _route(request: web.Request) -> str:
    """The part of the path a home's MAC covers: `<share id>/<route>`."""
    return request.path.split("/api/scifx-share/", 1)[-1]


def _conn(hass: HomeAssistant, request: web.Request, share_id: str, token: str) -> dict:
    """A proven home's connection: its MAC must hold for this exact request, and each
    sequence number counts once. Raises G.Refused("home_proof"): the home proves again."""
    conns: dict = hass.data[DOMAIN].setdefault("conns", {})
    c = conns.get(G.hash_session(token))
    try:
        seq = int(request.headers.get("X-Scifx-Seq") or "")
    except ValueError:
        seq = -1
    if c is None or c["share"] != share_id or seq <= c["low"] or seq in c["seen"]:
        raise G.Refused("home_proof", 401)
    want = G.req_mac(c["k"], request.method, _route(request), request.query, seq,
                     request.get("xenia_body", b""), request.headers.get("X-Scifx-Session"),
                     request.headers.get("X-Scifx-Pass"))
    if not G.same(request.headers.get("X-Scifx-Mac"), want):
        raise G.Refused("home_proof", 401)
    c["seen"].add(seq)
    if len(c["seen"]) > 4096:
        keep = sorted(c["seen"])[-2048:]
        c["low"], c["seen"] = keep[0] - 1, set(keep)
    c["last"] = G.now()
    request["xenia_k"], request["xenia_mac"] = c["k"], want
    return c


def _keep_conn(hass: HomeAssistant, token: str, share_id: str, k: bytes, key: str) -> None:
    conns: dict = hass.data[DOMAIN].setdefault("conns", {})
    if len(conns) >= MAX_CONNS:
        for h in sorted(conns, key=lambda h: conns[h]["last"])[:len(conns) - MAX_CONNS + 1]:
            conns.pop(h, None)
    conns[G.hash_session(token)] = {"k": k, "share": share_id, "key": key, "low": -1, "seen": set(),
                                    "last": G.now()}


def drop_conns(hass: HomeAssistant, share_id: str) -> int:
    """A new link: every connection key made from the old secret goes at once."""
    conns: dict = hass.data.get(DOMAIN, {}).get("conns") or {}
    gone = [h for h, c in conns.items() if c.get("share") == share_id]
    for h in gone:
        conns.pop(h, None)
    return len(gone)


def _store(hass: HomeAssistant) -> Optional[ShareStore]:
    return hass.data.get(DOMAIN, {}).get("store")


def _authorities(key_hex: str) -> tuple:
    """A home's names from its key."""
    from . import identity as I
    return (I.authority_from_pubkey(bytes.fromhex(key_hex)),)


def _authority(key_hex: Optional[str]) -> Optional[str]:
    try:
        return _authorities(key_hex)[0] if key_hex else None
    except ValueError:
        return None


def _is_home(request: web.Request) -> bool:
    """The request says it comes from a home that can prove its key (not proof yet)."""
    return G.is_key_hex(request.headers.get("X-Scifx-Home"))


def _home(request: web.Request) -> Optional[str]:
    """The proven home behind this request (its authority), for the ledger."""
    try:
        return request.get("xenia_home")
    except (TypeError, AttributeError):
        return None


def _home_name(hass: HomeAssistant) -> str:
    return hass.config.location_name or "Home"


def _by(body: dict) -> Optional[str]:
    """Who pressed it in a connected home. Told to us, not proven: logged as such."""
    v = body.get("by")
    return v.strip()[:60] if isinstance(v, str) and v.strip() else None


class _Base(HomeAssistantView):
    requires_auth = False
    cors_allowed = False

    def _who(self, request: web.Request) -> str:
        return G.who_key(request.remote)

    def _refuse(self, err: G.Refused, request: Optional[web.Request] = None) -> web.Response:
        return _reply(request, {"ok": False, "code": err.code, "say": err.say, **err.extra}, err.http)

    def _open(self, request: web.Request, share_id: str, opening: bool = False,
              session: bool = True, need_pass: bool = True, pending_ok: bool = False
              ) -> tuple[ShareStore, G.Share, Optional[G.Person]]:
        """Judge the request. Raises G.Refused. Logs refusals.
        `session=False` for hello/signin, which come before signing in.
        `need_pass=False` for hello, sign-in and the counted open itself: on a
        share that counts opens, everything else needs the pass that open gave.
        `pending_ok`: a home that proved its key but has not signed in yet may ask
        hello and sign in. A POST view reads its body (`_body`) before this."""
        hass: HomeAssistant = request.app["hass"]
        st = _store(hass)
        if st is None:
            raise G.Refused("unknown", 404)
        lim: G.AttemptLimiter = hass.data[DOMAIN]["limiter"]
        who = self._who(request)
        share = st.shares.get(share_id)
        token = request.headers.get("X-Scifx-Home-Token")
        request["xenia_home"] = None
        if token and "X-Scifx-Key" not in request.headers:
            # A proven home: the connection key stands in for the secret.
            try:
                _conn(hass, request, share_id, token)
            except G.Refused:
                if share is not None:
                    st.note("refused", share, code="home_proof", src=who)
                raise
            if share is None:
                raise G.Refused("unknown", 404)
            stat = share.status(opening=opening)
            if stat != "active":
                st.note("refused", share, code=stat, src=who)
                raise G.Refused(stat, 410 if stat in ("revoked", "expired", "used_up") else 403)
        else:
            if _is_home(request) or request.headers.get("X-Scifx-Nonce"):
                # A home always proves its key first (HelloView, HomeView); one that
                # sends the secret instead is refused.
                if share is not None:
                    st.note("refused", share, code="home_proof", src=who)
                raise G.Refused("home_proof", 403)
            try:
                G.judge_open(share, request.headers.get("X-Scifx-Key"), opening=opening)
            except G.Refused as err:
                if err.code in ("unknown", "bad_secret"):
                    # Wrong secrets count per address. A blocked address is refused
                    # without a line each, so guessing cannot fill the history.
                    blocked = lim.blocked(who)
                    lim.miss(who)
                    if blocked:
                        raise G.Refused("too_many", 429) from None
                    st.log("refused", share_id if share else None, code=err.code, src=who)
                elif share is not None:
                    st.note("refused", share, code=err.code, src=who)
                raise
        if not st.verified(share):
            st.note("refused", share, code="bad_signature", src=who)
            raise G.Refused("bad_signature", 403)
        if not hass.data[DOMAIN]["rate"].allow(share.id, who, share.limit("per_minute") or G.PER_MINUTE):
            st.note("refused", share, code="slow_down", src=who)
            raise G.Refused("slow_down", 429)
        try:
            rec = G.judge_home(share, token, pending_ok=pending_ok)
        except G.Refused as err:
            st.note("refused", share, code=err.code, src=who)
            raise
        if rec is not None:
            request["xenia_home"] = None if rec.get("pending") else (share.home_authority or _authority(rec["key"]))
        elif G.home_required(share):
            st.note("refused", share, code="home_only", src=who)
            raise G.Refused("home_only", 403)
        person = None
        if session:
            person = G.judge_session(share, request.headers.get("X-Scifx-Session"))
            try:
                G.judge_windows(person, zone=hass.config.time_zone)
            except G.Refused as err:
                st.note("refused", share, code=err.code, who=person.name if person else None, pid=person.id if person else None, src=who)
                raise
        if need_pass and not opening:
            try:
                G.judge_pass(share, request.headers.get("X-Scifx-Pass"))
            except G.Refused as err:
                st.note("refused", share, code=err.code, src=who)
                raise
        _arrived(st, share, request)
        return st, share, person


OUTSIDE_EVERY = 300.0   # an open from outside is recorded at most this often per share (unless it changes)


def _local_addr(addr: str) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address(addr)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return G.local_host("http://" + addr)


def _arrived(st: ShareStore, share: G.Share, request: web.Request) -> None:
    """How an accepted request reached this home, for the share card's "last opened from
    outside". Proof from the real world, not a guess: shown to the owner, never used to
    decide anything (so a proxy's X-Forwarded-Proto may be read here as it is)."""
    host = (request.host or "").rsplit("@", 1)[-1]
    try:
        far = not _local_addr(request.remote or "127.0.0.1") or not G.local_host("http://" + host)
    except ValueError:
        far = False
    if not far:
        return
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    https = request.secure or proto == "https" or host.split(":")[0].endswith(".ui.nabu.casa")
    by = "home" if request.get("xenia_home") or request.headers.get("X-Scifx-Home-Token") else "phone"
    o = share.outside or {}
    t = G.now()
    if o.get("https") == https and o.get("by") == by and t - (o.get("at") or 0) < OUTSIDE_EVERY:
        return
    share.outside = {"at": t, "https": bool(https), "by": by}
    st.touch()


def _signed(hass: HomeAssistant, request: web.Request, body: dict, share_id: str) -> Optional[dict]:
    """An answer about a scifx id, signed by this home (proof.py), for the share it was asked through.
    The reader's `?nonce=` comes back inside the signed bytes, so an answer cannot be
    replayed to a later question. None when the nonce is malformed."""
    sync = hass.data.get(DOMAIN, {}).get("scifx")
    nonce = request.query.get("nonce")
    if nonce is not None and not PF.NONCE_RE.match(nonce):
        return None
    out = dict(body, share=share_id)
    if nonce is not None:
        out["nonce"] = nonce
    h = sync.home
    return PF.sign_answer(h.key, h.pub_raw, list(h.events or []) or None, out, G.iso(G.now()))


def _bound(hass: HomeAssistant, share: G.Share) -> set:
    """Shared entity ids still answering for the device that was shared."""
    reg = er.async_get(hass)

    def reg_id(eid: str):
        ent = reg.async_get(eid)
        return ent.id if ent else None
    return G.still_bound(share, reg_id)


def _projected(hass: HomeAssistant, share: G.Share) -> list[dict]:
    out = []
    bound = _bound(hass, share)
    for e in share.entities:
        # A name now used by another device shows as unavailable, never as that device.
        s = hass.states.get(e.entity_id) if e.entity_id in bound else None
        item = _item(share, e, s)
        u = _scifx_id(hass, e.entity_id)
        if u:
            item["id"] = u         # the thing's permanent identity in this home's .scifx
        out.append(item)
    return out


def _item(share: G.Share, sc: Optional[G.Scoped], s: Any) -> dict:
    """One entity as this share shows it. A summaries share never shows a reading:
    `_with_stats` fills in the last whole hour."""
    item = G.project_for(share, sc, s.state if s else None, dict(s.attributes) if s else None,
                         s.last_changed.isoformat() if s else None)
    if R.is_paused(share) and sc is not None and sc.access == G.ACCESS_CONTROL:
        item["paused"] = True     # its actions are refused until the owner confirms the share
    if share.stats_only:
        a = item["attributes"]
        item["attributes"] = {k: a[k] for k in ("friendly_name", "unit_of_measurement", "device_class",
                                                "state_class", "icon") if k in a}
        item["state"], item["last_changed"] = "unknown", None
    item["controls"] = C.controls_for(item)   # what the page draws; the judge still decides
    return item


async def _with_stats(hass: HomeAssistant, share: G.Share, items: list[dict]) -> list[dict]:
    """Hourly min / mean / max for a summaries share, from the recorder. Only
    whole hours: the hour still running would give the reading away."""
    if not share.stats_only:
        return items
    hours = share.stats_only.get("hours") or 24
    end = G.now()
    start = end - hours * 3600
    try:
        series = await P.read(hass, [i["entity_id"] for i in items], start, end)
    except P.NoRecorder:
        series = {}
    for i in items:
        done = [b for b in G.buckets(series.get(i["entity_id"], []), start, end) if b["from"] + 3600 <= end]
        i["stats"] = {"every": "hour", "hours": hours, "buckets": done}
        if done:
            i["state"] = str(done[-1]["mean"])
            i["last_changed"] = G.iso(done[-1]["from"] + 3600)
    return items


def _scifx_id(hass: HomeAssistant, entity_id: str) -> Optional[str]:
    sync = hass.data.get(DOMAIN, {}).get("scifx")
    return sync.scifx_id_of(entity_id) if sync else None


def _share_info(hass: HomeAssistant, st: ShareStore, share: G.Share, full: bool = True) -> dict:
    """What a holder is told about the share. Before sign-in (`full=False`) only what
    the sign-in screen needs: whose share it is, what it is called and whether it is open."""
    if not full:
        return {"v": G.PROTOCOL, "id": share.id, "label": share.label, "home": _home_name(hass),
                "authority": st.authority, "home_key": st.pub_hex, "status": share.status(opening=False),
                "auth": True, "public": False, "paused": R.is_paused(share)}
    return {"v": G.PROTOCOL, "id": share.id, "label": share.label, "kind": share.kind,
            "home": _home_name(hass), "authority": st.authority, "home_key": st.pub_hex,
            "until": G.iso(share.until), "status": share.status(opening=False),
            "opens_left": None if share.max_uses is None else max(0, share.max_uses - share.uses),
            "auth": bool(share.auth), "public": bool(share.public),
            "every": share.limit("every") or 0,
            "temp_unit": hass.config.units.temperature_unit,
            "history": _history_info(share),
            "presence": share.presence, "stats_only": dict(share.stats_only or {}) or None,
            "opens_on": ({"label": share.opens_on.get("label") or share.opens_on.get("entity_id"),
                          "state": share.opens_on.get("state")} if share.opens_on else None),
            "credentials": [G.credential_public(c) for c in share.credentials],
            "home_only": G.home_required(share), "co_owner": bool(share.co_owner),
            # Restored from a backup: control is held until the owner confirms (recovery.py).
            "paused": R.is_paused(share)}


def _history_info(share: G.Share) -> Optional[dict]:
    try:
        lo, hi = G.history_window(share)
    except G.Refused:
        return None
    return {"from": lo, "to": hi, "rolling_hours": share.history.get("hours")}


def _seen(st: ShareStore, share: G.Share, request: web.Request) -> None:
    rec = share.sessions.get(G.hash_session(request.headers.get("X-Scifx-Session") or ""))
    if rec is not None:
        rec["last"] = G.now()
        st.touch()


OPEN_EVENT_S = 300.0  # one xenia_access "open" per holder per share in this time, however often they open
OPEN_EVENT_KEEP = 5000


def _open_news(hass: HomeAssistant, share: G.Share, person: Optional[G.Person], request: web.Request) -> bool:
    """Is this open news for the event bus? The recorder keeps every event, so a page
    reloaded in a loop is one event per holder per OPEN_EVENT_S, not one per load."""
    book: dict = hass.data[DOMAIN].setdefault("open_fired", {})
    who = person.id if person else (_home(request) or G.who_key(request.remote))
    key, t = (share.id, who), G.now()
    if t - book.get(key, -OPEN_EVENT_S) < OPEN_EVENT_S:
        return False
    if len(book) >= OPEN_EVENT_KEEP:
        for k in [k for k, v in book.items() if t - v >= OPEN_EVENT_S]:
            book.pop(k, None)
        while len(book) >= OPEN_EVENT_KEEP:
            book.pop(next(iter(book)))
    book[key] = t
    return True


CONFIRM_S = 10.0     # how long the device has to show the change before the action stays `declared`


async def _record_action(hass: HomeAssistant, sync: Any, eid: str, tid: str, ctx: Context,
                         at: str, says: str, actor: str) -> None:
    """Write the action once we know how it is known: `measured` when the
    device's state changed under this call's context within CONFIRM_S, else
    `declared` (the holder said so; nobody witnessed it)."""
    source = None
    end = time.monotonic() + CONFIRM_S
    while True:
        s = hass.states.get(eid)
        if s is not None and s.context is not None and (s.context.id == ctx.id or s.context.parent_id == ctx.id):
            source = sync.home.thing_scifx_id(tid)
            break
        if time.monotonic() >= end:
            break
        await asyncio.sleep(0.25)
    try:
        await hass.async_add_executor_job(sync.home.record_action, at, tid, says, actor, source)
        sync.actions_soon()
    except Exception:  # noqa: BLE001 - the action happened; a record that can't be written is logged, not raised
        _LOGGER.exception("Xenia: could not record an action on %s", eid)


def _md(text: Any) -> str:
    """Text from a holder or another home, made inert in a Markdown notice."""
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~-])", r"\\\1", str(text))[:120]


def _fire(hass: HomeAssistant, share: G.Share, what: str, person: Optional[G.Person],
          context: Optional[Context] = None, **extra: Any) -> None:
    data = {"share": share.id, "label": share.label, "what": what, **extra}
    if person is not None:
        data["who"] = person.name
    hass.bus.async_fire(EVENT_ACCESS, data, context=context)


class PageView(_Base):
    url = "/scifx-share/{share_id}"
    name = "xenia:page"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        # The page itself holds nothing: it is the same file for every share,
        # and asks the API with the secret from its own #fragment.
        hass: HomeAssistant = request.app["hass"]
        html = await hass.async_add_executor_job(_read, os.path.join(HERE, "www", "share.html"))
        # the words, in the browser's language (English for any key it lacks): i18n.py
        html = await hass.async_add_executor_job(I18N.page, html, request.headers.get("Accept-Language"))
        # intercom-seam: the page opens no WebSocket (talking back is WebRTC, set up through
        # the same judged POSTs), so default-src 'self' covers every request it makes.
        # push-seam: the service worker (/xenia-push/sw.js) and the home-screen manifest are
        # this home's own files, named so a later tightening of default-src keeps them.
        # Nothing plays media from a blob: (live video is a MediaStream; spoken messages
        # play on the home's speakers, not on the page), so there is no media-src.
        return web.Response(text=html, content_type="text/html", headers={
            **NO_STORE,
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; "
                                       "worker-src 'self'; manifest-src 'self'; "
                                       "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
            "X-Frame-Options": "DENY"})


def _read(p: str) -> str:
    with open(p, encoding="utf-8") as f:
        return f.read()


class HelloView(_Base):
    """Who is sharing, is the share open, is sign-in needed. A home asks first with
    its key and a nonce and no secret (`_pre`): the answer proves the owner's key and
    says nothing about the share, which may not even exist."""
    url = "/api/scifx-share/{share_id}/hello"
    name = "api:xenia:hello"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        hass = request.app["hass"]
        if ("X-Scifx-Key" not in request.headers and "X-Scifx-Home-Token" not in request.headers
                and _is_home(request)):
            return self._pre(request, share_id)
        try:
            st, share, _ = self._open(request, share_id, session=False, need_pass=False, pending_ok=True)
        except G.Refused as err:
            return self._refuse(err, request)
        me = G.whoami(share, request.headers.get("X-Scifx-Session"))
        full = not share.auth or me is not None
        body = {"ok": True, **_share_info(hass, st, share, full), "signed_in_as": me.name if me else None,
                # The key log (recovery.py): a home that pinned an earlier key of this
                # home follows a rotation it can verify, instead of stopping.
                "key_events": list(st.events or [])}
        return _reply(request, body)

    def _pre(self, request: web.Request, share_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        st = _store(hass)
        nonce = request.headers.get("X-Scifx-Nonce")
        if st is None or not G.is_nonce(nonce) or len(share_id) > 64:
            return self._refuse(G.Refused("home_proof", 400))
        who = self._who(request)
        if not hass.data[DOMAIN]["rate"].allow("*hello", who, HELLO_PER_MINUTE):
            return self._refuse(G.Refused("slow_down", 429))
        key = request.headers["X-Scifx-Home"]
        chal = _challenge(hass, share_id, key, nonce, who)
        if chal is None:
            return self._refuse(G.Refused("slow_down", 429))
        return _reply(request, {"ok": True, "v": G.PROTOCOL, "home_key": st.pub_hex, "authority": st.authority,
                                "key_events": list(st.events or []), "challenge": chal,
                                "proof": G.hello_proof(st.key, share_id, nonce, chal, key)})


def _challenge(hass: HomeAssistant, share_id: str, key: str, nonce: str, who: str) -> Optional[str]:
    """A fresh challenge for one home key on one share, good for CHALLENGE_S, used once.
    At most CHALLENGES_PER_ADDRESS waiting per address, so one address cannot push
    out the others' challenges. None when that address has too many waiting."""
    import secrets as _secrets
    book: dict = hass.data[DOMAIN].setdefault("home_challenges", {})
    t = G.now()
    if len(book) >= CHALLENGES:
        for k in [k for k, v in book.items() if v[3] < t]:
            book.pop(k, None)
    if sum(1 for v in book.values() if v[4] == who and v[3] >= t) >= CHALLENGES_PER_ADDRESS:
        return None
    while len(book) >= CHALLENGES:
        book.pop(next(iter(book)))
    c = _secrets.token_urlsafe(24)
    book[c] = (share_id, key, nonce, t + G.CHALLENGE_S, who)
    return c


class HomeView(_Base):
    """A receiving home proves its key and that it holds the link secret, and gets a
    connection (`_prove`). The first home to prove is pinned on the share. On a share
    with sign-in, the pin waits until the home is signed in. `{"leave": true}` on the
    connection: it disconnected."""
    url = "/api/scifx-share/{share_id}/home"
    name = "api:xenia:home"

    async def post(self, request: web.Request, share_id: str) -> web.Response:
        try:
            body = await _body(request)
        except G.Refused as err:
            return self._refuse(err)
        if request.headers.get("X-Scifx-Home-Token"):
            return await self._leave(request, share_id, body)
        return await self._prove(request, share_id, body)

    async def _leave(self, request: web.Request, share_id: str, body: dict) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, _ = self._open(request, share_id, session=False, need_pass=False, pending_ok=True)
        except G.Refused as err:
            return self._refuse(err, request)
        if body.get("leave") is not True:
            return self._refuse(G.Refused("bad_action", 400), request)
        tok = request.headers.get("X-Scifx-Home-Token")
        rec = G.drop_home_token(share, tok)
        hass.data[DOMAIN].setdefault("conns", {}).pop(G.hash_session(tok or ""), None)
        if rec is not None:
            st.touch()
            home = share.home_authority or _authority(rec["key"])
            st.log("co_owner_left" if share.co_owner else "home_left", share.id, home=home,
                   name=rec.get("name"), src=self._who(request))
            if share.co_owner:
                from .alerts import alert
                alert(hass, "Xenia: a co-owner left",
                      f"{_md(rec.get('name') or home)} stopped co-owning {_md(share.label)}. "
                      "The share stays on until you turn it off.",
                      tag=f"xenia_co_{share.id}", importance="important")
        return _reply(request, {"ok": True})

    async def _prove(self, request: web.Request, share_id: str, body: dict) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        st = _store(hass)
        if st is None:
            return self._refuse(G.Refused("unknown", 404))
        who = self._who(request)
        lim: G.AttemptLimiter = hass.data[DOMAIN]["limiter"]
        share = st.shares.get(share_id)
        key, nonce, chal, proof = body.get("key"), body.get("nonce"), body.get("challenge"), body.get("proof")
        book: dict = hass.data[DOMAIN].setdefault("home_challenges", {})
        entry = book.pop(chal, None) if isinstance(chal, str) else None
        if (not G.is_key_hex(key) or entry is None or entry[:3] != (share_id, key, nonce) or entry[3] < G.now()
                or not G.check_home_proof(key, share_id, nonce, chal, st.pub_hex, proof)):
            if share is not None:
                st.note("refused", share, code="home_proof", src=who)
            return self._refuse(G.Refused("home_proof", 403))
        k = G.conn_key(share.secret_sha256, share_id, nonce, chal, key, st.pub_hex) if share else None
        if share is None or not G.same(body.get("mac"), G.home_mac(k)):
            # The link secret is wrong (or the share is gone): a wrong guess, like a wrong secret.
            blocked = lim.blocked(who)
            lim.miss(who)
            if blocked:
                return self._refuse(G.Refused("too_many", 429))
            st.log("refused", share_id if share else None, code="unknown" if share is None else "bad_secret", src=who)
            # The home proved its key against this one-time challenge: it may know, under
            # this home's signature, that its link is not valid here (a new link, or the
            # share is gone), so it stops instead of trying again. Nothing else is said.
            return self._refuse(G.Refused("unknown", 404, None, {
                "not_here": G.not_here_proof(st.key, share_id, nonce, chal, key)}))
        # From here on, the reply carries a MAC under the connection key.
        request["xenia_k"], request["xenia_mac"] = k, body["mac"]
        stat = share.status(opening=False)
        if stat != "active":
            st.note("refused", share, code=stat, src=who)
            return self._refuse(G.Refused(stat, 410 if stat in ("revoked", "expired", "used_up") else 403), request)
        if not st.verified(share):
            st.note("refused", share, code="bad_signature", src=who)
            return self._refuse(G.Refused("bad_signature", 403), request)
        if not hass.data[DOMAIN]["rate"].allow(share.id, who, share.limit("per_minute") or G.PER_MINUTE):
            st.note("refused", share, code="slow_down", src=who)
            return self._refuse(G.Refused("slow_down", 429), request)
        name = body.get("name").strip()[:60] if isinstance(body.get("name"), str) and body["name"].strip() else None
        # Its key events, when it sends them: the home's name comes from its FIRST key,
        # so a home that rotated keeps its name and can show the pinned key led here.
        events, state = body.get("key_events"), None
        if events is not None:
            try:
                state = R.verify_log(events)
            except ValueError:
                state = None
            if state is None or state.pub.hex() != key:
                st.note("refused", share, code="home_proof", src=who)
                return self._refuse(G.Refused("home_proof", 403), request)
        names = (state.authority, *sorted(R.names_of(state) - {state.authority})) if state else _authorities(key)
        # On a sign-in share the pin waits for a signed-in person: a link holder
        # without a code cannot take the link for their home.
        if share.auth and not share.home_key and G.whoami(share, request.headers.get("X-Scifx-Session")) is None:
            token = G.issue_home_token(share, key, name, pending=True)
            _keep_conn(hass, token, share.id, k, key)
            st.touch()
            return _reply(request, {"ok": True, "token": token, "home": names[0], "pinned_now": False,
                                    "pending": True, "co_owner": False})
        rekeyed = False
        try:
            pinned_now = G.pin_home(share, key, names, authority=state.authority if state else None,
                                    n=state.n if state else None)
        except G.Refused as err:
            if err.code != "other_home" or state is None or not _continues(share, events, state):
                st.note("refused", share, code=err.code, home=names[0], src=who)
                return self._refuse(err, request)
            old = share.home_key
            G.rekey_home(share, key, state.authority, state.n)
            pinned_now, rekeyed = False, True
            st.log("home_rekeyed", share.id, home=state.authority, key=key[:16], old_key=old[:16], n=state.n,
                   src=who)
        token = G.issue_home_token(share, key, name)
        _keep_conn(hass, token, share.id, k, key)
        if pinned_now:
            await st.async_save_share(share)    # the pin is signed: a different key edited in is refused
            st.log("co_owner_joined" if share.co_owner else "home_pinned", share.id, home=names[0],
                   name=name, key=key[:16], src=who)
        elif rekeyed:
            await st.async_save_share(share)
        elif state is not None and (share.home_authority != state.authority or (share.home_n or 0) < state.n):
            # The same key with a newer log (a recommit).
            share.home_authority, share.home_n = state.authority, state.n
            await st.async_save_share(share)
        else:
            st.touch()
        return _reply(request, {"ok": True, "token": token, "home": names[0], "pinned_now": pinned_now,
                                "pending": False, "co_owner": bool(share.co_owner)})


def _continues(share: G.Share, events: Any, state: Any) -> bool:
    """A pinned home that rotated: its key events carry the pinned key forward."""
    try:
        R.successor(events, share.home_key or "", share.home_n or 0)
    except ValueError:
        return False
    return share.home_authority in (None, state.authority)


class LedgerView(_Base):
    """A co-owned share's activity -- the co-owner's own actions, this home's
    actions on the same devices and the owner's edits -- for the co-owner home.
    Addresses are left out: they are this home's business."""
    url = "/api/scifx-share/{share_id}/ledger"
    name = "api:xenia:ledger"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        try:
            st, share, _ = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        if not share.co_owner or _home(request) is None:
            return self._refuse(G.Refused("co_owner_only", 403), request)
        try:
            limit = max(1, min(200, int(request.query.get("limit") or 100)))
        except ValueError:
            limit = 100
        rows = await st.async_ledger(share.id, limit)
        return _reply(request, {"ok": True, "rows": [{k: v for k, v in r.items() if k != "src"} for r in rows]})


def _codes_paused(hass: HomeAssistant, st: ShareStore, share: G.Share, until: float) -> None:
    st.log("codes_paused", share.id, until=G.iso(until))
    from .alerts import alert
    alert(hass, "Xenia: wrong codes",
          f"Someone typed many wrong codes on {_md(share.label)}. Signing in there is paused until "
          f"{G.iso(until)} (UTC). People already signed in are not affected.",
          tag=f"xenia_codes_{share.id}", importance="important")


def _code_miss(hass: HomeAssistant, st: ShareStore, share: G.Share, who: str) -> None:
    guard: G.CodeGuard = hass.data[DOMAIN]["codes"]
    if guard.miss(share.id, who) == "share":
        _codes_paused(hass, st, share, guard.paused[share.id][0])


def _confirm_miss(hass: HomeAssistant, st: ShareStore, share: G.Share, person: G.Person, who: str) -> None:
    """A wrong code typed again: it counts like a wrong sign-in, and five of them
    sign that person out everywhere."""
    _code_miss(hass, st, share, who)
    guard: G.CodeGuard = hass.data[DOMAIN]["codes"]
    if guard.confirm_miss(share.id, person.id):
        n = G.end_sessions(share, person.id)
        st.touch()
        st.log("signed_out", share.id, who=person.name, pid=person.id, why="wrong codes", sessions=n, src=who)
        st.poke(share.id)           # open pages of that person end now
        from .alerts import alert
        alert(hass, "Xenia: wrong codes",
              f"Someone signed in as {_md(person.name)} on {_md(share.label)} typed the code wrong "
              f"{guard.PERSON_LIMIT} times. They were signed out and have to sign in again.",
              tag=f"xenia_confirm_{share.id}_{person.id}", importance="important")


class SignInView(_Base):
    url = "/api/scifx-share/{share_id}/signin"
    name = "api:xenia:signin"

    async def post(self, request: web.Request, share_id: str) -> web.Response:
        try:
            body = await _body(request)
        except G.Refused as err:
            return self._refuse(err)
        return await self.sign_in(request, share_id, body.get("code"))

    async def sign_in(self, request: web.Request, share_id: str, code: Any) -> web.Response:
        """The one sign-in path; an assistant connector calls it with the code it was given."""
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, _ = self._open(request, share_id, session=False, need_pass=False, pending_ok=True)
        except G.Refused as err:
            return self._refuse(err, request)
        who = self._who(request)
        guard: G.CodeGuard = hass.data[DOMAIN]["codes"]
        if guard.blocked(share.id, who) is not None:
            st.note("refused", share, code="too_many", src=who)
            return self._refuse(G.Refused("too_many", 429), request)
        try:
            token, person = G.sign_in(share, code if isinstance(code, str) else "")
        except G.Refused as err:
            _code_miss(hass, st, share, who)
            st.note("refused", share, code=err.code, src=who)
            return self._refuse(err, request)
        st.touch()
        st.log("signin", share.id, who=person.name, pid=person.id, src=who)
        _fire(hass, share, "signin", person)
        return _reply(request, {"ok": True, "session": token, "name": person.name})


class SignOutView(_Base):
    url = "/api/scifx-share/{share_id}/signout"
    name = "api:xenia:signout"

    async def post(self, request: web.Request, share_id: str) -> web.Response:
        try:
            await _body(request)
            st, share, _ = self._open(request, share_id, session=False, need_pass=False, pending_ok=True)
        except G.Refused as err:
            return self._refuse(err, request)
        tok = request.headers.get("X-Scifx-Session")
        me = G.whoami(share, tok)
        if G.sign_out(share, tok):
            st.touch()
            st.log("signout", share.id, who=me.name if me else None, pid=me.id if me else None, src=self._who(request))
        return _reply(request, {"ok": True})


class StateView(_Base):
    url = "/api/scifx-share/{share_id}/state"
    name = "api:xenia:state"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        hass = request.app["hass"]
        opening = request.query.get("open") == "1"
        try:
            st, share, person = self._open(request, share_id, opening)
        except G.Refused as err:
            return self._refuse(err, request)
        pass_token = None
        if opening:
            st.count_use(share)
            if share.max_uses:
                pass_token = G.issue_pass(share)
                st.touch()
            _seen(st, share, request)
            st.note("open", share, who=person.name if person else None, pid=person.id if person else None, home=_home(request),
                    src=self._who(request))
            if _open_news(hass, share, person, request):
                _fire(hass, share, "open", person)
        shown = await L.shown(hass, share)
        body = {"ok": True, **_share_info(hass, st, share),
                "signed_in_as": person.name if person else None,
                "layout": shown.layout, "entities": await _with_stats(hass, share, _projected(hass, share))}
        if pass_token:
            body["pass"] = pass_token
        if shown.view is not None:
            body["view"] = shown.view
        return _reply(request, body)


class ActView(_Base):
    url = "/api/scifx-share/{share_id}/act"
    name = "api:xenia:act"

    async def post(self, request: web.Request, share_id: str) -> web.Response:
        try:
            body = await _body(request)
        except G.Refused as err:
            return self._refuse(err)
        return await self.act(request, share_id, body)

    async def act(self, request: web.Request, share_id: str, body: dict) -> web.Response:
        """The one path an action takes, whoever asks: the phone page, another home,
        or an assistant connector with the body it was handed."""
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, person = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        eid = body.get("entity_id") if isinstance(body.get("entity_id"), str) else ""
        action = body.get("action") if isinstance(body.get("action"), str) else ""
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        by = _by(body)
        who = person.name if person else None
        pid = person.id if person else None
        src = self._who(request)
        cond = None
        if share.opens_on:
            cs = hass.states.get(share.opens_on.get("entity_id"))
            cond = cs.state if cs else None
        confirm = body.get("confirm") if isinstance(body.get("confirm"), str) else None
        try:
            dom, service, clean = G.judge_action(share, eid, action, data, bound=_bound(hass, share),
                                                 person=person, confirm=confirm, cond=cond)
        except G.Refused as err:
            if err.code == "confirm" and person is not None and confirm:
                _confirm_miss(hass, st, share, person, src)
            # "Type your code again" with no code sent is the first step of a normal use
            # (the page asks for the code, then sends it): not a refusal. A wrong code is.
            if err.code == "confirm" and not confirm:
                return self._refuse(err, request)
            # Refusals are written up to a number per share, then counted (store.note);
            # the names a holder sends are written only when they look like names.
            st.note("refused", share, code=err.code, entity=_field(eid), action=_field(action), who=who, pid=pid, by=by,
                    home=_home(request), src=src)
            return self._refuse(err, request)
        if confirm and person is not None:
            hass.data[DOMAIN]["codes"].confirm_ok(share.id, person.id)
        # One context for the Logbook line about Xenia and the device's own line,
        # so the device's history says who did it.
        ctx = Context()
        hass.data[DOMAIN].setdefault("act_ctx", deque(maxlen=500)).append(ctx.id)
        _fire(hass, share, "act", person, ctx, entity_id=eid, action=action,
              **({"by": by} if by else {}))
        try:
            await hass.services.async_call(dom, service, clean, blocking=True, context=ctx)
        except Exception as exc:  # noqa: BLE001 - report, do not leak internals
            st.log("failed", share.id, entity=eid, action=action, who=who, pid=pid, by=by,
                   error=type(exc).__name__)
            # The device's own "no" (a wrong alarm or lock code) is not an outage. Its words stay here.
            say = ("The device refused it." if isinstance(exc, ServiceValidationError)
                   else "The device did not respond.")
            return _reply(request, {"ok": False, "code": "failed", "say": say}, 502)
        st.log("act", share.id, entity=eid, action=action, who=who, pid=pid, by=by, home=_home(request), src=src)
        sync = hass.data[DOMAIN].get("scifx")
        tid = sync.thing_of(eid) if sync else None
        if tid:
            nm = hass.states.get(eid).name if hass.states.get(eid) else eid
            actor = who or ("the co-owner home" if share.co_owner and _home(request) else
                            "a connected home" if _home(request) else "someone with the link")
            hass.async_create_task(_record_action(
                hass, sync, eid, tid, ctx, G.iso(G.now()),
                f"{action} on {nm} through the share {share.label}" + (f" ({by})" if by else ""), actor))
        _seen(st, share, request)
        if dom in G.SENSITIVE_DOMAINS:
            from .alerts import alert
            name = hass.states.get(eid).name if hass.states.get(eid) else eid
            actor = who or "Someone with the link"
            if by:
                actor = f"{actor} ({by})"
            alert(hass, "Xenia: shared device used",
                  f"{_md(actor)} used **{_md(action)}** on {_md(name)} through {_md(share.label)}.",
                  tag=f"xenia_{share.id}_{eid}", importance="important")
        s = hass.states.get(eid)
        sc = next((e for e in share.entities if e.entity_id == eid), None)
        return _reply(request, {"ok": True, "entity": _item(share, sc, s)})


def _deadline(hass: HomeAssistant, share: G.Share, person: Optional[G.Person]) -> Optional[float]:
    """When this holder's stream has to end by itself: the share's end, or the close
    of the person's current time window. None when neither comes."""
    ends = [share.until] if share.until is not None else []
    if person is not None and person.windows:
        c = G.window_closes(person.windows, G.now(), hass.config.time_zone)
        if c is not None:
            ends.append(c)
    return min(ends) if ends else None


class EventsView(_Base):
    url = "/api/scifx-share/{share_id}/events"
    name = "api:xenia:events"

    async def get(self, request: web.Request, share_id: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, person = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        token = request.headers.get("X-Scifx-Session")
        home_token = request.headers.get("X-Scifx-Home-Token")
        d = hass.data[DOMAIN]
        watching: dict = d["watching"]
        holders: dict = d.setdefault("watching_holder", {})
        home = _home(request)
        holder = ("home", home) if home else ("addr", self._who(request))
        key_then = st.pub_hex           # a rotation of THIS home's key ends the stream: hello again
        secret_then = share.secret_sha256   # a new link ends a stream opened with the old one
        cap = share.limit("watchers") or G.STREAMS_PER_SHARE
        room = G.MAX_STREAMS_TOTAL - (0 if home else G.STREAMS_FOR_HOMES)
        if (d["stream_count"] >= room or watching.get(share.id, 0) >= cap
                or holders.get(holder, 0) >= G.STREAMS_PER_HOLDER):
            st.note("refused", share, code="full", src=self._who(request))
            return self._refuse(G.Refused("full", 503), request)

        def count(n: int) -> None:
            watching[share.id] = max(0, watching.get(share.id, 0) + n)
            holders[holder] = max(0, holders.get(holder, 0) + n)
            if not holders[holder]:
                holders.pop(holder, None)
            d["stream_count"] = max(0, d["stream_count"] + n)
        # Counted before the first await, so connections arriving together
        # cannot all pass the check.
        count(1)
        k, rmac = request.get("xenia_k"), request.get("xenia_mac")
        resp = web.StreamResponse(headers={**NO_STORE, "Content-Type": "text/event-stream",
                                           "X-Accel-Buffering": "no"})
        try:
            await resp.prepare(request)
        except Exception:
            count(-1)
            raise
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        sent = {"n": 0}

        async def send(kind: str, item: Any) -> None:
            """One event; on a home connection with its MAC as the event id."""
            data = json.dumps(item, separators=(",", ":"))
            head = ""
            if k:
                head = "id: %s\n" % G.event_mac(k, rmac, sent["n"], kind, data)
                sent["n"] += 1
            await resp.write(("%sevent: %s\ndata: %s\n\n" % (head, kind, data)).encode())

        def still_ok() -> Optional[str]:
            """None while this stream may go on, else the code to end it with."""
            cur = st.shares.get(share.id)
            if cur is None:
                return "revoked"
            if not G.same(cur.secret_sha256, secret_then):
                return "new_link"
            stat = cur.status(opening=False)
            if stat != "active":
                return stat
            try:
                G.judge_windows(G.judge_session(cur, token), zone=hass.config.time_zone)
                if G.judge_home(cur, home_token) is None and G.home_required(cur):
                    return "home_only"
            except G.Refused as err:
                return err.code
            return None

        def end_item(code: str) -> tuple[str, dict]:
            return "end", {"code": code, "say": G.Refused(code).say}

        def end_now(code: str) -> None:
            keep = []
            while not q.empty():
                item = q.get_nowait()
                if item[0] == "live_end":      # intercom-seam: why a live view ended still reaches the page
                    keep.append(item)
            for item in keep:
                q.put_nowait(item)
            q.put_nowait(end_item(code))

        # The share's end and the person's window close end the stream on time,
        # however busy it is (`still_ok` also runs before every event).
        timer = {"h": None}

        def arm() -> None:
            if timer["h"] is not None:
                timer["h"].cancel()
            cur = st.shares.get(share.id)
            when = _deadline(hass, cur, G.whoami(cur, token)) if cur is not None else None
            timer["h"] = hass.loop.call_later(max(0.0, when - G.now()) + 0.2, on_deadline) if when else None

        def on_deadline() -> None:
            timer["h"] = None
            code = still_ok()
            if code:
                end_now(code)
            else:
                arm()

        # Paced updates: with `every` set, keep only the newest state of each
        # device and send them together once per period.
        latest: dict[str, dict] = {}
        pace = {"last": 0.0, "timer": None}

        def flush() -> None:
            pace["timer"] = None
            pace["last"] = time.monotonic()
            for it in latest.values():
                if not q.full():
                    q.put_nowait(("state", it))
            latest.clear()

        @callback
        def on_state(ev: Event) -> None:
            eid = ev.data["entity_id"]
            cur = share.scope()
            if eid not in cur or eid not in _bound(hass, share) or share.stats_only:
                return      # a summaries share sends no readings; it says `changed` on the hour
            s = ev.data.get("new_state")
            sc = next((e for e in share.entities if e.entity_id == eid), None)
            item = _item(share, sc, s)
            every = share.limit("every")
            if every:
                latest[eid] = item
                if pace["timer"] is None:
                    wait = max(0.0, pace["last"] + every - time.monotonic())
                    pace["timer"] = hass.loop.call_later(wait, flush)
                return
            if not q.full():
                q.put_nowait(("state", item))

        @callback
        def on_share(sid: str) -> None:
            if sid != share.id:
                return
            code = still_ok() or ("rekeyed" if st.pub_hex != key_then else None)
            if code:
                end_now(code)
                return
            while q.full():
                q.get_nowait()
            # Edited but still open to this holder: tell them to read it again.
            q.put_nowait(("changed", {}))
            arm()

        # Filtered against the share's CURRENT scope on every event: edits and
        # renames (both change the share in place) apply without a reconnect.
        unsub_state = hass.bus.async_listen(EVENT_STATE_CHANGED, on_state)
        unsub_share = st.subscribe(on_share)
        arm()
        # intercom-seam: a doorbell press and the end of a live view reach this share's open pages
        from .intercom import listen as _intercom_listen
        unsub_intercom = _intercom_listen(hass, share.id, lambda kind, data: q.full() or q.put_nowait((kind, data)))

        def on_hour() -> None:
            if not q.full():
                q.put_nowait(("changed", {}))
            pace["hour"] = hass.loop.call_later(3600 - (G.now() % 3600) + 5, on_hour)
        pace["hour"] = (hass.loop.call_later(3600 - (G.now() % 3600) + 5, on_hour)
                        if share.stats_only else None)
        streams = d["streams"]
        streams.add(resp)
        # The owner's person sensors (visitors.py): a page is open. A connected home's
        # stream is not a person on a page.
        from .visitors import get as _visits
        visits = _visits(hass) if not home_token else None
        page = visits.page_open(share.id, person.id if person else None) if visits is not None else None
        st.note("stream", share, who=person.name if person else None, pid=person.id if person else None, home=home,
                src=self._who(request))
        try:
            await send("hello", {"entities": await _with_stats(hass, share, _projected(hass, share))})
            # Judged again now that every listener is on: a change between the page's
            # request and here (turned off, signed out) ends it at once, not at the next beat.
            code = still_ok()
            if code:
                end_now(code)
            while True:
                try:
                    kind, item = await asyncio.wait_for(q.get(), HEARTBEAT_S)
                except asyncio.TimeoutError:
                    code = still_ok()
                    if code:
                        await send(*end_item(code))
                        break
                    await resp.write(b": beat\n\n")
                    continue
                if kind not in ("end", "live_end"):   # intercom-seam: why a live view ended still goes out
                    code = still_ok()
                    if code:
                        kind, item = end_item(code)
                await send(kind, item)
                if kind == "end":
                    break
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            unsub_state()
            unsub_share()
            unsub_intercom()   # intercom-seam
            for h in (pace["timer"], pace.get("hour"), timer["h"]):
                if h is not None:
                    h.cancel()
            streams.discard(resp)
            count(-1)
            if page is not None:
                visits.page_close(page)
        return resp


class HistoryView(_Base):
    url = "/api/scifx-share/{share_id}/history"
    name = "api:xenia:history"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, person = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        q = request.query
        eid = q.get("entity") or None

        def num(k):
            try:
                v = float(q[k]) if q.get(k) not in (None, "") else None
            except ValueError:
                return None
            return v if v is None or math.isfinite(v) else None
        try:
            start, end, cut = G.judge_history(share, eid, num("start"), num("end"), bound=_bound(hass, share))
        except G.Refused as err:
            st.note("refused", share, code=err.code, src=self._who(request))
            return self._refuse(err, request)
        bound = _bound(hass, share)
        which = [eid] if eid else [e.entity_id for e in share.entities if e.entity_id in bound]
        # One read at a time per holder, a few per share: one holder cannot keep the
        # others from reading.
        holder = _home(request) or person and person.id or self._who(request)
        busy: set = hass.data[DOMAIN]["history_busy"]
        running = sum(1 for b in busy if b[0] == share.id)
        if ((share.id, holder) in busy or running >= HISTORY_AT_ONCE
                or not hass.data[DOMAIN]["history_rate"].allow(share.id, holder, HISTORY_PER_MINUTE)):
            st.note("refused", share, code="busy_history", src=self._who(request))
            return self._refuse(G.Refused("busy_history", 429), request)
        busy.add((share.id, holder))
        try:
            series = await P.read(hass, which, start, end)
        except P.NoRecorder:
            return _reply(request, {"ok": False, "code": "no_recorder", "say": "This home does not keep history."},
                          503)
        finally:
            busy.discard((share.id, holder))
        keys = {e.entity_id: G.stable_key(share.id, e) for e in share.entities}
        st.note("history", share, who=person.name if person else None, pid=person.id if person else None, src=self._who(request),
                entity=eid, start=G.iso(start), end=G.iso(end))
        return _reply(request, {
            "ok": True, "v": G.PROTOCOL, "from": start, "to": end, "cut": cut, "window": _history_info(share),
            "series": [{"entity_id": e, "key": keys[e], "points": series.get(e, [])} for e in which]})


SNAPSHOTS_PER_MINUTE = 60   # per share, whoever asks


class SnapshotView(_Base):
    """One camera picture. Judged like an action on every request (secret,
    window, person, scope, the device still being the one shared); the camera's
    own access token and picture address never leave this home."""
    url = "/api/scifx-share/{share_id}/snapshot"
    name = "api:xenia:snapshot"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, person = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        eid = request.query.get("entity") or ""
        if eid not in share.scope() or eid not in _bound(hass, share):
            st.note("refused", share, code="out_of_scope", entity=_field(eid), src=self._who(request))
            return self._refuse(G.Refused("out_of_scope"), request)
        if G.domain_of(eid) != "camera":
            return self._refuse(G.Refused("not_camera", 400), request)
        rate = hass.data[DOMAIN].setdefault("snap_rate", G.RateLimiter())
        if not rate.allow(share.id, "*", SNAPSHOTS_PER_MINUTE):
            return self._refuse(G.Refused("slow_down", 429), request)
        try:
            from homeassistant.components.camera import async_get_image
            img = await async_get_image(hass, eid, timeout=10)
        except Exception as exc:  # noqa: BLE001 - report, do not leak internals
            st.note("failed", share, entity=eid, error=type(exc).__name__)
            return _reply(request, {"ok": False, "code": "failed", "say": "The camera did not answer."}, 502)
        st.note("snapshot", share, entity=eid, who=person.name if person else None, pid=person.id if person else None, src=self._who(request))
        ctype = img.content_type if str(img.content_type).startswith("image/") else "image/jpeg"
        return web.Response(body=img.content, content_type=ctype, headers=NO_STORE)


class CredentialView(_Base):
    """A Wi-Fi network in the share: its name, password and the text a phone
    camera reads to join. Logged as shown, never with the password."""
    url = "/api/scifx-share/{share_id}/credential"
    name = "api:xenia:credential"

    async def get(self, request: web.Request, share_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            st, share, person = self._open(request, share_id)
        except G.Refused as err:
            return self._refuse(err, request)
        c = next((x for x in share.credentials if x["id"] == request.query.get("id")), None)
        if c is None:
            return self._refuse(G.Refused("no_credential", 404), request)
        st.log("credential", share.id, kind=c["kind"], who=person.name if person else None, pid=person.id if person else None, src=self._who(request))
        text = G.wifi_qr_text(c)
        # Importing PyQRCode reads it from disk and drawing the code is pure Python:
        # both run in the executor, never on Home Assistant's event loop.
        qr_svg = await hass.async_add_executor_job(_qr_svg, text)
        return _reply(request, {"ok": True, **G.credential_public(c), "secret": c.get("secret") or "",
                                "join": text, "qr_svg": qr_svg})


def _qr_svg(text: str) -> Optional[str]:
    """A QR code as SVG when PyQRCode is installed (it ships with Home Assistant's
    two-factor module); otherwise the page shows the name and password."""
    try:
        import io
        import pyqrcode
        buf = io.BytesIO()
        pyqrcode.create(text, error="M").svg(buf, scale=6, xmldecl=False, svgns=True, omithw=True)
        return buf.getvalue().decode()
    except Exception:  # noqa: BLE001 - optional
        return None


class ScifxKeysView(HomeAssistantView):
    """`/.well-known/scifx/keys`: this home's identity and public key. Public by
    nature: a public key is what lets anyone check this home's signatures."""
    url = "/.well-known/scifx/keys"
    name = "xenia:scifx:keys"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        sync = hass.data.get(DOMAIN, {}).get("scifx")
        if sync is None:
            return web.json_response({"ok": False}, status=404, headers=NO_STORE)
        h = sync.home
        import base64
        return web.json_response({"id": h.base, "authority": h.authority, "keys": [
            {"kid": h.kid, "alg": "ed25519", "pub": base64.urlsafe_b64encode(h.pub_raw).decode().rstrip("="),
             "role": "issuer"}], "key_events": list(h.events or [])}, headers=NO_STORE)


class ScifxThingView(_Base):
    """`/.well-known/scifx/things/<id>?share=<share id>` with the share's key: what
    a shared thing is. Only things in that share answer; anything else looks
    exactly like a thing that does not exist."""
    url = "/.well-known/scifx/things/{thing_id}"
    name = "xenia:scifx:thing"

    async def get(self, request: web.Request, thing_id: str) -> web.Response:
        hass = request.app["hass"]
        sid = request.query.get("share") or ""
        try:
            st, share, _ = self._open(request, sid)
        except G.Refused as err:
            return self._refuse(err, request)
        sync = hass.data[DOMAIN].get("scifx")
        bound = _bound(hass, share)
        for e in share.entities:
            if e.entity_id in bound and sync and sync.thing_of(e.entity_id) == thing_id:
                s = hass.states.get(e.entity_id)
                out = _signed(hass, request, {"ok": True, "id": sync.home.thing_scifx_id(thing_id), "thing": thing_id,
                                              "name": e.label or (s.name if s else e.entity_id),
                                              "domain": G.domain_of(e.entity_id), "access": e.access,
                                              "issuer": sync.home.base}, share.id)
                if out is None:
                    return _reply(request, {"ok": False, "code": "bad_nonce", "say": BAD_NONCE}, 400)
                return _reply(request, out)
        return self._refuse(G.Refused("out_of_scope", 404), request)


class ExportView(HomeAssistantView):
    """`Export my home` as a plain download: the home's .scifx folder as one zip.

    Over HTTP, not the websocket: a home with months of history is past the 4 MB a
    websocket message can carry."""
    url = "/api/xenia-export"
    name = "xenia:export"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        user = request.get("hass_user")
        if not (user and user.is_admin):
            return web.json_response({"ok": False, "code": "admin", "say": "Only an administrator can export the home."},
                                     status=403, headers=NO_STORE)
        sync = hass.data.get(DOMAIN, {}).get("scifx")
        if sync is None:
            return web.json_response({"ok": False, "code": "not_ready", "say": "Xenia is still starting. Try again in a moment."},
                                     status=503, headers=NO_STORE)
        name, data = await hass.async_add_executor_job(sync.home.export)
        hass.data[DOMAIN]["store"].log("exported", None, file=name, bytes=len(data))
        safe = "".join(c for c in name if c.isalnum() or c in "._-") or "home.scifx.zip"
        return web.Response(body=data, content_type="application/zip",
                            headers=dict(NO_STORE, **{"Content-Disposition": f'attachment; filename="{safe}"'}))


MAX_RECOVER = 512 * 1024 * 1024    # the export zip; the kit and passphrases are small


class RecoverView(HomeAssistantView):
    """"Recover my home" on a new box, as an upload: the kit, its passphrase and an
    optional `Export my home` zip, multipart. Over HTTP for the same reason as the
    export: the zip of a home with history is past what one websocket message carries."""
    url = "/api/xenia-recover"
    name = "xenia:recover"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        user = request.get("hass_user")
        if not (user and user.is_admin):
            return _reply(None, {"ok": False, "code": "admin", "say": "Only an administrator can recover the home."},
                          403)
        st = hass.data.get(DOMAIN, {}).get("store")
        if st is None:
            return _reply(None, {"ok": False, "code": "not_ready", "say": "Xenia is still starting. Try again in a moment."},
                          503)
        fields: dict = {}
        try:
            reader = await request.multipart()
            while (part := await reader.next()) is not None:
                if part.name not in ("kit", "passphrase", "why", "new_passphrase", "export"):
                    continue
                limit = MAX_RECOVER if part.name == "export" else 200_000
                buf = bytearray()
                while chunk := await part.read_chunk(1 << 16):
                    buf += chunk
                    if len(buf) > limit:
                        raise ValueError("That file is too large.")
                fields[part.name] = bytes(buf)
        except (ValueError, AssertionError) as err:
            return _reply(None, {"ok": False, "code": "invalid", "say": str(err) or "The upload could not be read."},
                          400)
        text = {k: v.decode("utf-8", "replace") for k, v in fields.items() if k != "export"}
        if not text.get("kit") or not text.get("passphrase"):
            return _reply(None, {"ok": False, "code": "invalid", "say": "Choose the kit file and type its passphrase."},
                          400)
        try:
            out = await st.async_recover(text["kit"], text["passphrase"], text.get("why") or "", text.get("new_passphrase") or None,
                                         export_zip=fields.get("export") or None,
                                         home=hass.config.location_name or "")
        except ValueError as err:
            return _reply(None, {"ok": False, "code": "invalid", "say": str(err)}, 400)
        from .ws import _after_key_change, _recovery
        _after_key_change(hass)
        return _reply(None, {"ok": True, "name": out["name"], "kit": out["kit"].decode("utf-8"),
                             "check": out["check"], "authority": out["authority"], "ended": out["ended"],
                             "set_aside": out["set_aside"], "recovery": _recovery(hass, st)})


class ReachView(HomeAssistantView):
    """`Can people reach you?`: this home asking its own outside address (reach.py). Says
    only that Xenia is here and whether the nonce is one this home just made. No secret,
    nothing about any share."""
    url = "/api/xenia-reach"
    name = "api:xenia:reach"
    requires_auth = False
    cors_allowed = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        d = hass.data.get(DOMAIN, {})
        rate = d.get("rate")
        if rate is not None and not rate.allow("xenia-reach", G.who_key(request.remote), 30):
            return _reply(None, {"ok": False, "code": "slow_down"}, 429)
        nn = d.get("reach_nonces")
        n = request.query.get("n")
        return _reply(None, {"xenia": True, "mine": bool(nn is not None and isinstance(n, str) and len(n) < 100
                                                        and nn.mine(n))})


VIEWS = (ReachView, ScifxKeysView, ScifxThingView, PageView, HelloView, SignInView, SignOutView, StateView, ActView, EventsView, HistoryView,
         SnapshotView, CredentialView, HomeView, LedgerView, ExportView, RecoverView)


def async_watch_co_owned(hass: HomeAssistant, entry: Any) -> None:
    """Two owners: a co-owned device used HERE (the owner's dashboard, an
    automation, a voice assistant) goes into that share's ledger as `owner_act`,
    so the co-owner home sees this home's actions as this home sees theirs.
    Changes made through the share itself are already its `act` rows."""
    @callback
    def on_state(ev: Event) -> None:
        st = _store(hass)
        old, new = ev.data.get("old_state"), ev.data.get("new_state")
        if st is None or old is None or new is None or old.state == new.state:
            return
        eid = ev.data.get("entity_id")
        shares = [s for s in st.shares.values()
                  if s.co_owner and eid in s.scope() and s.status(opening=False) == "active"]
        if not shares:
            return
        ctx = ev.context
        mine = hass.data[DOMAIN].get("act_ctx") or ()
        if ctx is not None and (ctx.id in mine or (ctx.parent_id and ctx.parent_id in mine)):
            return

        async def write() -> None:
            by = None
            if ctx is not None and ctx.user_id:
                user = await hass.auth.async_get_user(ctx.user_id)
                by = user.name if user else None
            how = "person" if by else ("automation" if ctx is not None and ctx.parent_id else "device")
            for s in shares:
                st.log("owner_act", s.id, entity=eid, state=str(new.state)[:60], by=by, how=how)
        hass.async_create_task(write())

    entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, on_state))
