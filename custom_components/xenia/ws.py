"""The owner's panel talks to Xenia over Home Assistant's websocket. Admin only."""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import dashboard as D
from . import grant as G
from . import live as L
from . import view as V
from .http import _authority
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

MAX_ENTITIES = G.MAX_ENTITIES
ENTITY_LIST = [{vol.Required("entity_id"): str, vol.Required("access"): vol.In(G.ACCESS_LEVELS),
                vol.Optional("clamp"): vol.Any(None, dict), vol.Optional("confirm"): bool}]
WINDOWS = vol.Any(None, [dict])
OPENS_ON = vol.Any(None, {vol.Required("entity_id"): str, vol.Required("state"): vol.Coerce(str)})
STATS = vol.Any(None, {vol.Optional("every"): str, vol.Optional("hours"): int})
CREDENTIALS = vol.Any(None, [{vol.Required("kind"): str, vol.Optional("ssid"): str, vol.Optional("id"): str,
                              vol.Optional("secret"): vol.Any(None, str),
                              vol.Optional("security"): vol.Any(None, str),
                              vol.Optional("label"): vol.Any(None, str)}])
HOURS = vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0.05, max=24 * 3650)))
MAX_USES = vol.Any(None, vol.All(int, vol.Range(min=1, max=100000)))
SOURCE = vol.Any(None, {vol.Optional("dashboard"): vol.Any(None, vol.All(str, vol.Length(max=100))),
                        vol.Required("view"): vol.All(vol.Coerce(str), vol.Length(max=100))})
HISTORY = vol.Any(None, {vol.Optional("hours"): vol.Any(None, int),
                         vol.Optional("from"): vol.Any(None, vol.Coerce(float)),
                         vol.Optional("to"): vol.Any(None, vol.Coerce(float))})
# announce-seam: quiet hours for spoken messages are a "22:00-07:00" text (grant.clean_limits checks it)
LIMITS = vol.Any(None, {**{vol.Optional(k): vol.Any(None, bool, int) for k in G.LIMIT_KEYS if k != "announce_quiet"},
                        vol.Optional("announce_quiet"): vol.Any(None, vol.All(str, vol.Length(max=11)))})


def base_urls(hass: HomeAssistant) -> dict:
    """The address a link should carry. External if this home has one."""
    ext = None
    try:
        ext = get_url(hass, allow_internal=False, allow_ip=True, prefer_cloud=True)
    except NoURLAvailableError:
        pass
    internal = None
    try:
        internal = get_url(hass, allow_external=False, allow_cloud=False)
    except NoURLAvailableError:
        pass
    return {"external": ext, "internal": internal, "base": ext or internal}


def _person_row(s: G.Share, p: G.Person) -> dict:
    mine = [v for v in s.sessions.values() if v.get("person") == p.id]
    last = max((v.get("last") or 0 for v in mine), default=0) or None
    return {"id": p.id, "name": p.name, "code": p.code, "added": G.iso(p.added),
            "removed": G.iso(p.removed), "sessions": len(mine), "last_seen": G.iso(last),
            "windows": list(p.windows or [])}


def share_row(hass: HomeAssistant, st: Any, s: G.Share, base: str | None) -> dict:
    return {
        "id": s.id, "label": s.label, "kind": s.kind, "status": s.status(),
        "verified": st.verified(s),
        "entities": [{"entity_id": e.entity_id, "access": e.access, "clamp": dict(e.clamp or {}),
                      "confirm": bool(e.confirm),
                      "name": (hass.states.get(e.entity_id).name if hass.states.get(e.entity_id)
                               else e.label or e.entity_id)} for e in s.entities],
        "created": G.iso(s.created), "edited": G.iso(s.edited), "until": G.iso(s.until),
        "revoked": G.iso(s.revoked),
        "uses": s.uses, "max_uses": s.max_uses, "last_used": G.iso(s.last_used),
        **_shown_row(hass, s),
        "auth": bool(s.auth), "people": [_person_row(s, p) for p in s.people],
        "public": bool(s.public), "limits": s.limit_dict(), "history": dict(s.history or {}),
        "allow_custom": bool(s.allow_custom),
        "opens_on": dict(s.opens_on or {}), "presence": s.presence, "stats_only": dict(s.stats_only or {}),
        "credentials": [G.credential_public(c) for c in s.credentials],
        "watching": hass.data[DOMAIN]["watching"].get(s.id, 0),
        "home": G.home_row(s, _authority),       # the receiving home pinned on it
        # The rollback guard: a paused share's control waits for the owner's confirmation.
        "paused": st.paused_info(s.id) if hasattr(st, "paused_info") else None,
        # A share that can unlock or open something while no recovery kit is saved.
        "needs_kit": bool(s.revoked is None and _sensitive(s) and hasattr(st, "kit_saved")
                          and not st.kit_saved()),
        "link": (G.make_link(base, s.id, s.secret)
                 if (base and s.secret and s.status(opening=False) == "active") else None),
    }


def _sensitive(s: G.Share) -> bool:
    return not s.public and any(e.access == G.ACCESS_CONTROL and G.domain_of(e.entity_id) in G.SENSITIVE_DOMAINS
                                for e in s.entities)


def _shown_row(hass: HomeAssistant, s: G.Share) -> dict:
    sh = L.shown_cached(hass, s)
    return {"source": s.source, "cards": len(sh.layout), "layout": sh.layout,
            "follows": sh.follows, "unshared": sh.unshared}


def _row(hass: HomeAssistant, s: G.Share) -> dict:
    return share_row(hass, hass.data[DOMAIN]["store"], s, base_urls(hass)["base"])


def _with_cut(row: dict, ents: list[dict]) -> dict:
    """A create or edit reply says when devices past MAX_ENTITIES were left out."""
    cut = G.cap_entities(ents)[1]
    return {**row, "cut": cut, "cut_say": G.cut_sentence(cut)} if cut else row


def _scoped(hass: HomeAssistant, ents: list[dict]) -> list[G.Scoped]:
    """Checked list of what to share. Raises ValueError with a sentence."""
    ents = G.cap_entities(ents)[0]
    if not ents:
        raise ValueError("Pick at least one thing to share.")
    reg = er.async_get(hass)
    scoped, seen = [], set()
    for e in ents:
        eid = e["entity_id"]
        if eid in seen:
            continue
        entry = reg.async_get(eid)
        if hass.states.get(eid) is None and entry is None:
            raise ValueError(f"{eid} does not exist.")
        seen.add(eid)
        scoped.append(G.Scoped(entity_id=eid, access=e["access"], reg_id=entry.id if entry else None,
                               clamp=G.clean_clamp(eid, e.get("clamp")), confirm=bool(e.get("confirm"))))
    return scoped


def _layout(cards: Any, scoped: list[G.Scoped]) -> list[dict]:
    return L.fit_layout(cards, [s.entity_id for s in scoped])


def _links_info(hass: HomeAssistant) -> list[dict]:
    d = hass.data[DOMAIN]
    out = []
    for row in d["linkstore"].links.values():
        rt = d["links"].get(row["id"])
        out.append({"link_id": row["id"], "title": row.get("title"),
                    "home": row.get("peer_name"), "status": rt.status if rt else "not_loaded",
                    "say": rt.say if rt else None, "entities": len(rt.states) if rt else 0,
                    "auth": bool(row.get("session")), "signed_in_as": row.get("who")})
    return out


async def _guard(conn: websocket_api.ActiveConnection, msg: dict, fn) -> None:
    """Run one command; a ValueError becomes a plain error message."""
    try:
        await fn()
    except ValueError as err:
        conn.send_error(msg["id"], "invalid", str(err))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/info"})
@websocket_api.async_response
async def ws_info(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    urls = base_urls(hass)
    await L.warm(hass, st.shares.values())
    sync = hass.data[DOMAIN].get("scifx")
    scifx = await hass.async_add_executor_job(_scifx_summary, sync) if sync else None
    conn.send_result(msg["id"], {
        "home": hass.config.location_name, "authority": st.authority, **urls, "scifx": scifx,
        "recovery": _recovery(hass, st),
        "shares": [share_row(hass, st, s, urls["base"])
                   for s in sorted(st.shares.values(), key=lambda x: -x.created)],
        "links": _links_info(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/dashboards"})
@websocket_api.async_response
async def ws_dashboards(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    out = []
    for url_path, title, cfg in await hass.data[DOMAIN]["dash"].listing():
        if cfg is None:
            out.append({"url_path": url_path, "title": title or url_path, "views": [], "note": "auto"})
            continue
        out.append({"url_path": url_path, "title": title or str(url_path), "views": D.views(cfg)})
    conn.send_result(msg["id"], {"dashboards": out})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/create",
    vol.Required("label"): vol.All(str, vol.Length(min=1, max=80)),
    vol.Optional("kind"): vol.In(G.KINDS),
    vol.Required("entities"): ENTITY_LIST,
    vol.Optional("layout"): vol.Any(None, list),
    vol.Optional("source"): SOURCE,
    vol.Optional("hours"): HOURS,
    vol.Optional("no_end"): bool,
    vol.Optional("until"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("max_uses"): MAX_USES,
    vol.Optional("auth"): bool,
    vol.Optional("people"): [{vol.Required("name"): str, vol.Optional("code"): vol.Any(None, str),
                              vol.Optional("windows"): WINDOWS}],
    vol.Optional("public"): bool,
    vol.Optional("limits"): LIMITS,
    vol.Optional("history"): HISTORY,
    vol.Optional("allow_custom"): bool,
    vol.Optional("opens_on"): OPENS_ON,
    vol.Optional("presence"): vol.Any(None, str),
    vol.Optional("stats_only"): STATS,
    vol.Optional("credentials"): CREDENTIALS,
})
@websocket_api.async_response
async def ws_create(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        scoped = _scoped(hass, msg["entities"])
        t = G.now()
        until = None if msg.get("no_end") else msg.get("until")
        if until is None and msg.get("hours") and not msg.get("no_end"):
            until = t + float(msg["hours"]) * 3600
        secret = G.new_secret()
        share = G.Share(id=G.new_id(), label=msg["label"].strip(), kind=msg.get("kind") or G.KIND_ANY,
                        entities=scoped, secret_sha256=G.hash_secret(secret), secret=secret,
                        created=t, created_by=conn.user.id if conn.user else None, valid_from=t,
                        until=until, max_uses=msg.get("max_uses"),
                        layout=_layout(msg.get("layout"), scoped), source=msg.get("source"),
                        auth=bool(msg.get("auth")), limits=G.clean_limits(msg.get("limits")),
                        history=G.clean_history(msg.get("history")),
                        allow_custom=bool(msg.get("allow_custom")))
        if msg.get("public"):
            if msg.get("auth") or msg.get("people"):
                raise ValueError("A public link has no sign-in. Turn off public to ask for codes.")
            G.make_public(share, msg.get("limits"))
        _scoping(hass, share, msg)
        for p in msg.get("people") or []:
            G.add_person(share, p["name"], p.get("code"), t).windows = G.clean_windows(p.get("windows"))
        G.check_scoping(share)
        await st.async_create(share)
        st.log("created", share.id, entities=len(scoped), until=G.iso(until),
               auth=share.auth or None, people=len(share.people) or None,
               public=share.public or None, limits=share.limit_dict() or None,
               scoping=",".join(_scoping_names(share)) or None)
        await L.warm(hass, [share])
        conn.send_result(msg["id"], _with_cut(_row(hass, share), msg["entities"]))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/update",
    vol.Required("share_id"): str,
    vol.Optional("label"): vol.All(str, vol.Length(min=1, max=80)),
    vol.Optional("entities"): ENTITY_LIST,
    vol.Optional("layout"): vol.Any(None, list),
    vol.Optional("source"): SOURCE,
    vol.Optional("hours"): HOURS,
    vol.Optional("no_end"): bool,
    vol.Optional("max_uses"): MAX_USES,
    vol.Optional("auth"): bool,
    vol.Optional("public"): bool,
    vol.Optional("limits"): LIMITS,
    vol.Optional("history"): HISTORY,
    vol.Optional("allow_custom"): bool,
    vol.Optional("opens_on"): OPENS_ON,
    vol.Optional("presence"): vol.Any(None, str),
    vol.Optional("stats_only"): STATS,
    vol.Optional("credentials"): CREDENTIALS,
})
@websocket_api.async_response
async def ws_update(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Change a share in place: same id, same secret, same link. Pages and homes
    already using it get a `changed` event and read it again."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = st.shares.get(msg["share_id"])
        if s is None:
            conn.send_error(msg["id"], "not_found", "No such share.")
            return
        if s.revoked is not None:
            conn.send_error(msg["id"], "revoked", "This share is turned off. Make a new one instead.")
            return
        # Work on a copy: a refused edit must leave the stored share untouched
        # (a half-applied edit would no longer match its signature).
        live, s = s, G.Share.from_dict(s.to_dict())
        changed = []
        if "label" in msg:
            s.label = msg["label"].strip()
            changed.append("label")
        if "entities" in msg:
            s.entities = _scoped(hass, msg["entities"])
            changed.append("entities")
        if "entities" in msg or "layout" in msg:
            s.layout = _layout(msg["layout"] if "layout" in msg else s.layout, s.entities)
            changed.append("layout")
        if "source" in msg:
            s.source = msg["source"]
        if msg.get("no_end"):
            s.until = None
            changed.append("until")
        elif msg.get("hours"):
            s.until = G.now() + float(msg["hours"]) * 3600
            changed.append("until")
        if "max_uses" in msg:
            s.max_uses = msg["max_uses"]
            changed.append("max_uses")
        if "auth" in msg:
            s.auth = bool(msg["auth"])
            changed.append("auth")
        if "limits" in msg:
            s.limits = G.clean_limits(msg["limits"])
            changed.append("limits")
        if "history" in msg:
            s.history = G.clean_history(msg["history"])
            changed.append("history")
        if "allow_custom" in msg:
            s.allow_custom = bool(msg["allow_custom"])
            changed.append("hacs_cards")
        if msg.get("public") is True and not s.public:
            G.make_public(s, msg.get("limits") if "limits" in msg else s.limits)
            changed.append("public")
        elif msg.get("public") is False and s.public:
            s.public = False
            changed.append("public")
        for k in ("opens_on", "presence", "stats_only", "credentials"):
            if k in msg:
                changed.append(k)
        _scoping(hass, s, msg, keep=live)
        G.check_public(s)
        G.check_scoping(s)
        s.edited = G.now()
        s.sessions = live.sessions          # signed in meanwhile: keep them
        s.uses, s.last_used = live.uses, live.last_used
        # Into the same object: open pages hold it and must see the edit.
        live.__dict__.update(s.__dict__)
        s = live
        await st.async_save_share(s)
        st.log("edited", s.id, changed=",".join(dict.fromkeys(changed)) or None,
               until=G.iso(s.until) if "until" in changed else None)
        await L.warm(hass, [s])
        conn.send_result(msg["id"], _with_cut(_row(hass, s), msg.get("entities") or []))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/person_add", vol.Required("share_id"): str,
                                  vol.Required("name"): str, vol.Optional("code"): vol.Any(None, str),
                                  vol.Optional("windows"): WINDOWS})
@websocket_api.async_response
async def ws_person_add(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = st.shares.get(msg["share_id"])
        if s is None:
            conn.send_error(msg["id"], "not_found", "No such share.")
            return
        if s.public:
            raise ValueError("A public link has no sign-in. Turn off public to ask for codes.")
        windows = G.clean_windows(msg.get("windows"))
        if windows and not s.auth:
            raise ValueError("Time windows per person need sign-in with codes.")
        p = G.add_person(s, msg["name"], msg.get("code"))
        p.windows = windows
        await st.async_save_share(s)
        st.log("person_added", s.id, who=p.name, pid=p.id, windows=len(windows) or None)
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/person_windows", vol.Required("share_id"): str,
                                  vol.Required("person_id"): str, vol.Required("windows"): WINDOWS})
@websocket_api.async_response
async def ws_person_windows(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """When one person may use the share: repeating windows in this home's time zone."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = st.shares.get(msg["share_id"])
        p = s.person(msg["person_id"]) if s else None
        if s is None or p is None or p.removed is not None:
            conn.send_error(msg["id"], "not_found", "No such person in that share.")
            return
        windows = G.clean_windows(msg.get("windows"))
        if windows and not s.auth:
            raise ValueError("Time windows per person need sign-in with codes.")
        p.windows = windows
        await st.async_save_share(s)       # open pages hear `changed` and are judged again
        st.log("person_windows", s.id, who=p.name, pid=p.id, windows=len(windows))
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


def _scoping(hass: HomeAssistant, s: G.Share, msg: dict, keep: Optional[G.Share] = None) -> None:
    """The narrower share settings from a create or update message. On an update a
    credential sent back with only its id keeps the password already stored."""
    if "opens_on" in msg:
        o = msg.get("opens_on")
        st = hass.states.get(o["entity_id"]) if o else None
        if o and st is None and er.async_get(hass).async_get(o["entity_id"]) is None:
            raise ValueError(f"{o['entity_id']} does not exist.")
        s.opens_on = G.clean_opens_on(o, st.name if st else None)
    if "presence" in msg:
        s.presence = G.clean_presence(msg.get("presence"))
    if "stats_only" in msg:
        s.stats_only = G.clean_stats(msg.get("stats_only"))
    if "credentials" in msg:
        old = {c["id"]: c for c in (keep.credentials if keep else [])}
        raw = []
        for c in msg.get("credentials") or []:
            c = dict(c)
            if c.get("id") in old and not c.get("secret"):
                c["secret"] = old[c["id"]]["secret"]
            raw.append(c)
        s.credentials = G.clean_credentials(raw)


def _scoping_names(s: G.Share) -> list:
    out = []
    if any(e.clamp for e in s.entities):
        out.append("clamp")
    if any(e.confirm for e in s.entities):
        out.append("confirm")
    if any(p.windows for p in s.people):
        out.append("windows")
    for k in ("opens_on", "presence", "stats_only", "credentials"):
        if getattr(s, k):
            out.append(k)
    return out


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/person_remove",
                                  vol.Required("share_id"): str, vol.Required("person_id"): str})
@websocket_api.async_response
async def ws_person_remove(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    s = st.shares.get(msg["share_id"])
    p = s.person(msg["person_id"]) if s else None
    if s is None or p is None:
        conn.send_error(msg["id"], "not_found", "No such person in that share.")
        return
    was = p.removed
    G.remove_person(s, p.id)
    await st.async_save_share(s)       # ends that person's open pages at once
    if was is None:
        st.log("person_removed", s.id, who=p.name, pid=p.id)
    conn.send_result(msg["id"], _row(hass, s))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/revoke", vol.Required("share_id"): str})
@websocket_api.async_response
async def ws_revoke(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    was = st.shares.get(msg["share_id"])
    already = was is not None and was.revoked is not None
    s = await st.async_revoke(msg["share_id"])
    if s is None:
        conn.send_error(msg["id"], "not_found", "No such share.")
        return
    if not already:
        st.log("revoked", s.id)
    conn.send_result(msg["id"], {"id": s.id, "status": s.status()})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/delete", vol.Required("share_id"): str})
@websocket_api.async_response
async def ws_delete(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    s = st.shares.get(msg["share_id"])
    if s is not None and s.status() == "active":
        conn.send_error(msg["id"], "active", "Turn the share off before removing it.")
        return
    ok = await st.async_delete(msg["share_id"])
    if ok:
        st.log("deleted", msg["share_id"])
    conn.send_result(msg["id"], {"deleted": ok})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/ledger", vol.Optional("share_id"): str,
                                  vol.Optional("limit", default=50): vol.All(int, vol.Range(1, 500))})
@websocket_api.async_response
async def ws_ledger(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    conn.send_result(msg["id"], {"rows": await st.async_ledger(msg.get("share_id"), msg["limit"])})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/connect", vol.Required("link"): str,
                                  vol.Optional("name"): vol.Any(None, str),
                                  vol.Optional("code"): vol.Any(None, str)})
@websocket_api.async_response
async def ws_connect(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """The same link a phone opens; this home reads it as a home."""
    from .connect import ConnectError, async_connect
    try:
        rt = await async_connect(hass, msg["link"], msg.get("name"), msg.get("code"))
    except ConnectError as err:
        conn.send_error(msg["id"], err.code, err.say)
        return
    conn.send_result(msg["id"], {"ok": True, "link_id": rt.id, "title": rt.title})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/disconnect", vol.Required("link_id"): str})
@websocket_api.async_response
async def ws_disconnect(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    from .connect import async_disconnect
    if not await async_disconnect(hass, msg["link_id"]):
        conn.send_error(msg["id"], "not_found", "No such connection.")
        return
    conn.send_result(msg["id"], {"ok": True})


def native_cards(layout: list[dict], local: dict[str, str]) -> list[dict]:
    """The owner's reduced cards -> Home Assistant card configs on this home's
    own copies (`local`: the owner's entity id -> the entity id here). Entities
    not created here yet are left out; a card left empty is dropped."""
    out: list[dict] = []
    for c in layout:
        title = c.get("title")
        if c.get("type") == "heading":
            if title:
                out.append({"type": "heading", "heading": title})
            continue
        ents = [local[e] for e in c.get("entities", []) if e in local]
        if not ents:
            continue
        if c.get("type") in ("entities", "glance") and (len(ents) > 1 or title):
            card: dict = {"type": c["type"], "entities": ents}
            if title:
                card["title"] = title
            out.append(card)
            continue
        for e in ents:
            card = {"type": "tile", "entity": e}
            if title and len(ents) == 1:
                card["name"] = title
            out.append(card)
    # Remove headings with nothing under them.
    return [c for i, c in enumerate(out)
            if c["type"] != "heading" or (i + 1 < len(out) and out[i + 1]["type"] != "heading")]


def _about(rt: Any) -> dict:
    """What the other home says about the share, for the info above it."""
    if rt is None:
        return {}
    i = rt.info
    ents = list(rt.states.values())
    hist = i.get("history") if isinstance(i.get("history"), dict) else None
    return {"until": i.get("until") if isinstance(i.get("until"), str) else None,
            "public": bool(i.get("public")), "every": i.get("every") or 0,
            "co_owner": bool(i.get("co_owner")),
            "history": ({"from": hist.get("from"), "to": hist.get("to"),
                         "rolling_hours": hist.get("rolling_hours")} if hist else None),
            "shared": len(ents), "can_control": sum(1 for e in ents if e.get("actions")),
            "updated": G.iso(rt.updated)}


def received_view(rt: Any, local: dict[str, str], allow_custom: bool = False) -> Optional[dict]:
    """The other home's dashboard view, on this home's copies. Cut again here:
    this home does not take the other home's word for what is in it. HACS
    cards only when the other home offers them AND this home said yes."""
    if rt is None:
        return None
    if allow_custom and rt.view_full:
        got = V.scope_view(V.sane_view(rt.view_full), local.get, custom=True)
        if got is not None:
            return got
    if not rt.view:
        return None
    return V.scope_view(V.sane_view(rt.view), local.get)


def each_row(rows: list, build: Callable[[dict], dict], fallback: Callable[[dict], dict]) -> list:
    """One row per connection, each built on its own: whatever one other home sent
    cannot take the rows of the others down (it gets `fallback`, without a view)."""
    out = []
    for row in rows:
        try:
            out.append(build(row))
        except Exception:  # noqa: BLE001 - one bad link, not the whole list
            _LOGGER.warning("Xenia: could not show the share from %s; shown without its view",
                            row.get("title") or row.get("id"), exc_info=True)
            out.append(fallback(row))
    return out


# Not admin only: the "Shared with me" dashboard is for everyone in this home.
# It carries no link secret, only what this home already shows as devices.
@websocket_api.websocket_command({vol.Required("type"): "xenia/received"})
@websocket_api.async_response
async def ws_received(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    d = hass.data[DOMAIN]
    reg = er.async_get(hass)

    def build(row: dict) -> dict:
        rt = d["links"].get(row["id"])
        local: dict[str, str] = {}
        if rt is not None:
            for e in rt.states.values():
                eid: Optional[str] = reg.async_get_entity_id(rt.platform_of(e), DOMAIN, f"{rt.id}-{e['key']}")
                if eid:
                    local[e["entity_id"]] = eid
        layout = (rt.layout if rt and rt.layout else
                  D.default_layout(list(local)))
        return {"link_id": row["id"], "title": row.get("title"), "home": row.get("peer_name"),
                "label": rt.info.get("label") if rt else None,
                "status": rt.status if rt else "not_loaded", "say": rt.say if rt else None,
                "auth": bool(row.get("session")), "signed_in_as": row.get("who"),
                "cards": native_cards(layout, local), "entity_ids": list(local.values()),
                "view": received_view(rt, local, bool(row.get("allow_custom"))),
                "custom_offered": bool(rt and rt.view_full),
                "custom_cards": bool(row.get("allow_custom") and rt and rt.view_full), **_about(rt)}

    def fallback(row: dict) -> dict:
        rt = d["links"].get(row["id"])
        return {"link_id": row["id"], "title": row.get("title"), "home": row.get("peer_name"),
                "label": None, "status": rt.status if rt else "not_loaded", "say": rt.say if rt else None,
                "auth": bool(row.get("session")), "signed_in_as": row.get("who"),
                "cards": [], "entity_ids": [], "view": None, "custom_offered": False, "custom_cards": False}

    conn.send_result(msg["id"], {"links": each_row(list(d["linkstore"].links.values()), build, fallback)})


# Like xenia/received: for everyone in this home, it reads only what was shared with it.
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/history", vol.Required("link_id"): str,
    vol.Optional("entity_id"): str,
    vol.Optional("start"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("end"): vol.Any(None, vol.Coerce(float)),
})
@websocket_api.async_response
async def ws_history(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """History of a received share, from the home that shared it, on this home's ids."""
    from .link import LinkError
    rt = hass.data[DOMAIN]["links"].get(msg["link_id"])
    if rt is None:
        conn.send_error(msg["id"], "not_found", "No such connection.")
        return
    reg = er.async_get(hass)
    here = {}   # stable key -> entity id here
    for e in rt.states.values():
        eid = reg.async_get_entity_id(rt.platform_of(e), DOMAIN, f"{rt.id}-{e['key']}")
        if eid:
            here[e["key"]] = eid
    key = None
    if msg.get("entity_id"):
        key = next((k for k, v in here.items() if v == msg["entity_id"]), None)
        if key is None:
            conn.send_error(msg["id"], "out_of_scope", "That is not part of this share.")
            return
    try:
        got = await rt.history(key, msg.get("start"), msg.get("end"))
    except LinkError as err:
        conn.send_error(msg["id"], err.code, err.say or err.code)
        return
    series = [{"entity_id": here[x["key"]], "points": x.get("points") or []}
              for x in got.get("series") or [] if isinstance(x, dict) and x.get("key") in here]
    conn.send_result(msg["id"], {"from": got.get("from"), "to": got.get("to"), "cut": bool(got.get("cut")),
                                 "window": got.get("window"), "series": series})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/link_option", vol.Required("link_id"): str,
                                  vol.Required("allow_custom"): bool})
@websocket_api.async_response
async def ws_link_option(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """This home's own choice for one connection: show the other home's HACS cards."""
    ls = hass.data[DOMAIN]["linkstore"]
    row = ls.links.get(msg["link_id"])
    if row is None:
        conn.send_error(msg["id"], "not_found", "No such connection.")
        return
    row["allow_custom"] = bool(msg["allow_custom"])
    await ls.async_save()
    conn.send_result(msg["id"], {"ok": True, "allow_custom": row["allow_custom"]})


def _scifx_summary(sync) -> dict:
    """What the home's .scifx holds, for the panel. Read from the files, so the panel shows what is written."""
    import json as _json
    import os as _os
    h = sync.home
    def rd(*p):
        try:
            with open(h.p(*p), encoding="utf-8") as f:
                return _json.load(f)
        except (OSError, ValueError):
            return None
    mem = rd("home.memory.json") or {}
    gr = rd("records", "grants.json") or {}
    ok, says = h.verify_history("access")
    received = sorted(_os.listdir(h.p("received"))) if _os.path.isdir(h.p("received")) else []
    return {"id": h.base, "kid": h.kid, "things": len((mem.get("structure") or {}).get("things") or []),
            "rooms": len((mem.get("structure") or {}).get("rooms") or []),
            "grants": len(gr.get("grants") or []),
            "grants_active": sum(1 for g in gr.get("grants") or [] if "revoked" not in g),
            "history_ok": ok, "history": says, "received": len(received)}


WS_EXPORT_MAX = 2_500_000   # bytes of zip; base64 makes it ~3.3 MB, under the 4 MB a client takes


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/export"})
@websocket_api.async_response
async def ws_export(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """`Export my home`: the home's .scifx folder as one zip, for the browser to save."""
    import base64 as _b64
    sync = hass.data[DOMAIN].get("scifx")
    if sync is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    name, data = await hass.async_add_executor_job(sync.home.export)
    if len(data) > WS_EXPORT_MAX:
        # base64 adds a third: past this a websocket client refuses the message and drops the connection
        conn.send_error(msg["id"], "too_big", f"The home is {len(data) // 1_000_000} MB. Download it from /api/xenia-export instead.")
        return
    hass.data[DOMAIN]["store"].log("exported", None, file=name, bytes=len(data))
    conn.send_result(msg["id"], {"name": name, "bytes": len(data), "zip": _b64.b64encode(data).decode()})


# ------------------------------------------------------------------ recovery + the rollback guard
# Plain `str`: a length rule would put the value in the error Home Assistant logs. Checked in the code.
PASSPHRASE = str
KIT_TEXT = vol.All(str, vol.Length(max=200_000))


def _recovery(hass: HomeAssistant, st: Any) -> dict:
    from .guard import paused_rows
    return {"kit": st.kit_info(), "paused": paused_rows(hass, st), "restore": st.restore}


def _after_key_change(hass: HomeAssistant) -> None:
    """The .scifx folder writes what the home is and its grants again, under the key in force."""
    sync = hass.data[DOMAIN].get("scifx")
    if sync is not None:
        async def run():
            await sync.async_structure()
            await sync.async_grants()
        hass.async_create_task(run(), "xenia rekeyed")


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/recovery"})
@websocket_api.async_response
async def ws_recovery(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """The recovery kit's state, the paused shares, the last restore found."""
    conn.send_result(msg["id"], _recovery(hass, hass.data[DOMAIN]["store"]))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/kit_make", vol.Required("passphrase"): PASSPHRASE})
@websocket_api.async_response
async def ws_kit_make(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Make (or replace) the recovery kit. Returns the file for the browser to save, and
    the check word the owner types back (`xenia/kit_confirm`)."""
    st = hass.data[DOMAIN]["store"]

    async def run():
        name, raw, check = await st.async_make_kit(msg["passphrase"], hass.config.location_name or "")
        conn.send_result(msg["id"], {"name": name, "kit": raw.decode("utf-8"), "check": check,
                                     "recovery": _recovery(hass, st)})
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/kit_confirm",
                                  vol.Required("check"): vol.All(str, vol.Length(max=40))})
@websocket_api.async_response
async def ws_kit_confirm(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    st = hass.data[DOMAIN]["store"]
    if not await st.async_confirm_kit(msg["check"]):
        conn.send_error(msg["id"], "invalid", "That is not the kit's check word.")
        return
    conn.send_result(msg["id"], _recovery(hass, st))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/rotate", vol.Required("kit"): KIT_TEXT,
                                  vol.Required("passphrase"): PASSPHRASE,
                                  vol.Required("why"): vol.In(("routine", "stolen")),
                                  vol.Optional("new_passphrase"): vol.Any(None, PASSPHRASE)})
@websocket_api.async_response
async def ws_rotate(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Rotate key now: the kit's key takes over on this box, the old key is retired, every
    share is signed again, and a NEW kit comes back (the old one is spent)."""
    st = hass.data[DOMAIN]["store"]

    async def run():
        out = await st.async_rotate(msg["kit"], msg["passphrase"], msg["why"], msg.get("new_passphrase"),
                                    home=hass.config.location_name or "")
        _after_key_change(hass)
        conn.send_result(msg["id"], {"name": out["name"], "kit": out["kit"].decode("utf-8"), "check": out["check"],
                                     "n": out["n"], "authority": st.authority, "recovery": _recovery(hass, st)})
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/guard_confirm",
                                  vol.Required("share_ids"): vol.All([str], vol.Length(max=500))})
@websocket_api.async_response
async def ws_guard_confirm(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """After a restore: the owner vouches for these paused shares; they control again."""
    from .guard import sync_issues
    st = hass.data[DOMAIN]["store"]
    done = await st.async_confirm(msg["share_ids"])
    await st.async_clear_restore()          # nothing left paused: the restore notice is done with
    sync_issues(hass, st)
    conn.send_result(msg["id"], {"confirmed": done, **_recovery(hass, st)})


COMMANDS = (ws_recovery, ws_kit_make, ws_kit_confirm, ws_rotate, ws_guard_confirm, ws_info, ws_dashboards, ws_create, ws_update, ws_person_add, ws_person_windows, ws_person_remove,
            ws_revoke, ws_delete, ws_ledger, ws_connect, ws_disconnect, ws_received, ws_history, ws_link_option, ws_export)
