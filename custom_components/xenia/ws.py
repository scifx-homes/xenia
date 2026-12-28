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
from . import newlink as NL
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
ADDRESS = vol.Any(None, {vol.Required("mode"): vol.In(G.ADDRESS_MODES),
                         vol.Optional("url"): vol.Any(None, vol.All(str, vol.Length(max=G.MAX_ADDRESS + 20)))})
LABEL = vol.All(str, vol.Length(min=1, max=80))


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


def share_row(hass: HomeAssistant, st: Any, s: G.Share, urls: Any) -> dict:
    """One share for the panel. `urls` is `base_urls(hass)` (a plain base is taken as automatic)."""
    if not isinstance(urls, dict):
        urls = {"base": urls, "external": urls, "internal": None}
    base, no_base = G.link_base(s, urls)
    status = s.status()
    return {
        "id": s.id, "label": s.label, "kind": s.kind, "status": status,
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
        "address": {"mode": (s.address or {}).get("mode") or "auto", "url": (s.address or {}).get("url"),
                    "base": base, "say": no_base},
        "outside": ({"at": G.iso(s.outside.get("at")), "https": bool(s.outside.get("https")),
                     "by": s.outside.get("by")} if (s.outside or {}).get("at") else None),
        "opens_left": G.opens_left(s),
        # Issue #3: what turning it back on does, its own switch, and when its link was made new.
        "back_on": s.back_on if s.back_on in G.BACK_ON else "new",
        "switch": ({"on": True, "notify": s.switch_notify, "entity_id": _switch_entity(hass, s.id)}
                   if s.switch else None),
        "link_made": ({"at": G.iso(s.link_made.get("at")), "by": s.link_made.get("by")}
                      if (s.link_made or {}).get("at") else None),
        # The ways back for an ended share (section 3 of the 1.0.2 plan), never for one
        # that failed its signature.
        "back": _ways_back(st, s, status),
    }


def _switch_entity(hass: HomeAssistant, sid: str) -> Optional[str]:
    return er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"share-switch-{sid}")


def _ways_back(st: Any, s: G.Share, status: str) -> list:
    if status in ("active", "not_yet") or not st.verified(s):
        return []
    if status == "revoked":
        # Issue #3: a new link by default (the old one never works again); the same link
        # first only when the owner chose it for this share. Share again always offered.
        if s.back_on == "same":
            return ["turn_on_again", "turn_on_new_link", "share_again"]
        return ["turn_on_new_link", "turn_on_again", "share_again"]
    if status == "expired":
        return ["extend", "share_again"]
    if status == "used_up":
        return ["add_opens", "share_again"]
    return ["share_again"]


def _sensitive(s: G.Share) -> bool:
    return not s.public and any(e.access == G.ACCESS_CONTROL and G.domain_of(e.entity_id) in G.SENSITIVE_DOMAINS
                                for e in s.entities)


def _shown_row(hass: HomeAssistant, s: G.Share) -> dict:
    sh = L.shown_cached(hass, s)
    return {"source": s.source, "cards": len(sh.layout), "layout": sh.layout,
            "follows": sh.follows, "unshared": sh.unshared}


def _row(hass: HomeAssistant, s: G.Share) -> dict:
    return share_row(hass, hass.data[DOMAIN]["store"], s, base_urls(hass))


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
        "shares": [share_row(hass, st, s, urls)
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
    vol.Optional("address"): ADDRESS,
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
                        allow_custom=bool(msg.get("allow_custom")),
                        address=G.clean_address(msg.get("address")))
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
    vol.Optional("address"): ADDRESS,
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
        if "address" in msg:
            s.address = G.clean_address(msg["address"])
            changed.append("address")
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
        s.uses, s.last_used, s.outside = live.uses, live.last_used, live.outside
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


# ------------------------------------------------------------------ can people reach you?
@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/reach", vol.Optional("force"): bool,
                                  vol.Optional("url"): vol.Any(None, vol.All(str, vol.Length(max=G.MAX_ADDRESS + 20)))})
@websocket_api.async_response
async def ws_reach(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """The address links carry, checked from this home (reach.py); with `url`, one's own
    https address for a share (checked only once it is a valid one: never any other place)."""
    from . import reach as RCH

    async def run() -> None:
        if msg.get("url"):
            url = G.clean_custom_url(msg["url"])
            conn.send_result(msg["id"], await RCH.async_check(hass, url, bool(msg.get("force"))))
            return
        conn.send_result(msg["id"], await RCH.async_home(hass, bool(msg.get("force"))))
    await _guard(conn, msg, run)


# ------------------------------------------------------------------ bring an ended share back
def _until_from(msg: dict, t: float) -> tuple[bool, Optional[float]]:
    """(given, until) from hours / until / no_end in a message."""
    if msg.get("no_end"):
        return True, None
    if msg.get("until") is not None:
        u = float(msg["until"])
        if u <= t:
            raise ValueError("Choose an end in the future.")
        return True, u
    if msg.get("hours"):
        return True, t + float(msg["hours"]) * 3600
    return False, None


def _usable(st: Any, s: Optional[G.Share]) -> G.Share:
    if s is None:
        raise ValueError("No such share.")
    if not st.verified(s):
        raise ValueError("This share was changed outside Home Assistant, so it can't be brought back. "
                         "Make a new one.")
    return s


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/extend", vol.Required("share_id"): str,
    vol.Optional("hours"): HOURS, vol.Optional("no_end"): bool,
    vol.Optional("until"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("add_opens"): vol.All(int, vol.Range(min=1, max=100000)),
})
@websocket_api.async_response
async def ws_extend(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Extend (a new end) and Add opens: the SAME share and link work again, with its
    people, codes and the home on its link. Not for a share that was turned off."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = _usable(st, st.shares.get(msg["share_id"]))
        if s.revoked is not None:
            raise ValueError("This share was turned off. Share it again (a new link), or turn it on again.")
        t = G.now()
        given, until = _until_from(msg, t)
        n = msg.get("add_opens")
        if not given and not n:
            raise ValueError("Choose a new end, or how many more opens.")
        if s.co_owner and (n or (given and until is not None)):
            raise ValueError("A co-owner share has no end and no count.")
        live, s = s, G.Share.from_dict(s.to_dict())
        if given:
            s.until = until
        if n:
            if s.max_uses is None:
                raise ValueError("This share has no limit on opens.")
            s.max_uses = max(s.max_uses, s.uses) + n
        G.check_scoping(s)
        s.edited = t
        s.sessions, s.uses, s.last_used, s.outside = live.sessions, live.uses, live.last_used, live.outside
        live.__dict__.update(s.__dict__)
        s = live
        await st.async_save_share(s)
        if given:
            st.log("extended", s.id, until=G.iso(until) if until else None, no_end=True if until is None else None)
        if n:
            st.log("opens_added", s.id, opens=n, max_uses=s.max_uses)
        await L.warm(hass, [s])
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


def _resolve(hass: HomeAssistant, ents: list[G.Scoped]) -> tuple[list[G.Scoped], list[str]]:
    """Devices of an older share or a ready-made one, where they answer today: followed by
    their registry id through a rename, left out (and named) when gone from Home Assistant."""
    reg = er.async_get(hass)
    out, gone, seen = [], [], set()
    for e in ents:
        eid = e.entity_id
        entry = reg.entities.get_entry(e.reg_id) if e.reg_id else None
        if entry is not None:
            eid = entry.entity_id
        elif e.reg_id or (reg.async_get(eid) is None and hass.states.get(eid) is None):
            # Its registry entry is gone: deleted. A new device that took the same
            # name later is never shared in its place.
            gone.append(e.label or eid.split(".", 1)[-1].replace("_", " ").capitalize())
            continue
        if eid in seen:
            continue
        seen.add(eid)
        e.entity_id = eid
        e.reg_id = entry.id if entry is not None else (reg.async_get(eid).id if reg.async_get(eid) else None)
        e.clamp = G.clean_clamp(eid, e.clamp)
        out.append(e)
    if not out:
        raise ValueError("None of its devices are in Home Assistant any more. Make a new share.")
    return out[:MAX_ENTITIES], gone


def _check_opens_on(hass: HomeAssistant, s: G.Share) -> None:
    o = s.opens_on or {}
    if o.get("entity_id"):
        st_ = hass.states.get(o["entity_id"])
        if st_ is None and er.async_get(hass).async_get(o["entity_id"]) is None:
            # Never dropped: without its condition the share would control at all times.
            raise ValueError(f"The device it opens on ({o.get('label') or o['entity_id']}) is no longer in "
                             "Home Assistant. Make a new share.")
        else:
            s.opens_on = G.clean_opens_on({"entity_id": o["entity_id"], "state": o.get("state")},
                                          st_.name if st_ else None)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/share_again", vol.Required("share_id"): str,
    vol.Optional("label"): LABEL, vol.Optional("hours"): HOURS, vol.Optional("no_end"): bool,
    vol.Optional("until"): vol.Any(None, vol.Coerce(float)),
})
@websocket_api.async_response
async def ws_share_again(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Share again: a new share with the same settings and a NEW link (grant.again_from).
    The old share stays exactly as it was: its link never works again."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        old = _usable(st, st.shares.get(msg["share_id"]))
        if old.status() in ("active", "not_yet"):
            raise ValueError("This share is still on. Share again is for a share that has ended.")
        t = G.now()
        given, until = _until_from(msg, t)
        if not given:
            span = (old.until - (old.valid_from or old.created)) if old.until else None
            until = t + max(span, 180.0) if span else None
        new, _secret, left = G.again_from(old, msg.get("label") or old.label, t, until)
        new.created_by = conn.user.id if conn.user else None
        new.entities, gone = _resolve(hass, new.entities)
        new.layout = _layout(new.layout, new.entities)
        _check_opens_on(hass, new)
        G.check_public(new)
        G.check_scoping(new)
        await st.async_create(new)
        st.log("shared_again", old.id, again=new.id)
        st.log("copied", new.id, copy_of=old.id, entities=len(new.entities), until=G.iso(until),
               people=len(new.people) or None, left_out=len(gone) or None)
        await L.warm(hass, [new])
        conn.send_result(msg["id"], {**_row(hass, new), "left_out": gone, "new_codes": left})
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/turn_on_again", vol.Required("share_id"): str,
                                  vol.Required("sure"): True})
@websocket_api.async_response
async def ws_turn_on_again(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Turn on again (the panel warns first): the same link works again, for everyone who
    still has it. Written to the rollback guard's journal (store.async_turn_on_again)."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = _usable(st, st.shares.get(msg["share_id"]))
        s = await st.async_turn_on_again(s.id)
        st.log("turned_on_again", s.id, status=s.status())
        await L.warm(hass, [s])
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/new_link", vol.Required("share_id"): str,
                                  vol.Required("sure"): True})
@websocket_api.async_response
async def ws_new_link(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """New link (the panel asks first: "Anyone using the old link will be shut out"): the
    same share stays on under a newly made secret; the old link stops working at once."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = _usable(st, st.shares.get(msg["share_id"]))
        s = await NL.async_new_link(hass, s.id, turn_on=False, by="panel", user=conn.user)
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/turn_on_new_link", vol.Required("share_id"): str})
@websocket_api.async_response
async def ws_turn_on_new_link(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Turn on with a new link: the SAME share (its card, settings, people and history)
    on again under a newly made secret. The old link never works again."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = _usable(st, st.shares.get(msg["share_id"]))
        s = await NL.async_new_link(hass, s.id, turn_on=True, by="panel", user=conn.user)
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "xenia/share_options", vol.Required("share_id"): str,
    vol.Optional("back_on"): vol.In(G.BACK_ON),
    vol.Optional("switch"): bool,
    vol.Optional("switch_notify"): vol.Any(None, vol.All(str, vol.Length(max=100))),
})
@websocket_api.async_response
async def ws_share_options(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """"When this share is turned back on" (a new link or the same link) and "Show a switch
    for this share" (off unless the owner turns it on, per share), with where the switch
    may send the new link. Allowed on a share that is off, too."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        s = _usable(st, st.shares.get(msg["share_id"]))
        if "switch" in msg and msg["switch"] and s.co_owner:
            raise ValueError("A co-owner share can't have a switch: it has no end and is not turned on and off.")
        notify = G.clean_notify(msg.get("switch_notify")) if "switch_notify" in msg else s.switch_notify
        if notify and not hass.services.has_service("notify", notify.split(".", 1)[1]):
            raise ValueError(f"There is no {notify} in Home Assistant. Choose one from the list.")
        before = (s.back_on, s.switch, s.switch_notify)
        if "back_on" in msg:
            s.back_on = G.clean_back_on(msg["back_on"])
        if "switch" in msg:
            s.switch = bool(msg["switch"])
        s.switch_notify = notify if s.switch else None
        if (s.back_on, s.switch, s.switch_notify) != before:
            await st.async_save_share(s)
            if s.back_on != before[0]:
                st.log("back_on_set", s.id, back_on=s.back_on)
            if s.switch != before[1]:
                st.log("switch_shown" if s.switch else "switch_hidden", s.id)
            elif s.switch and s.switch_notify != before[2]:
                st.log("switch_shown", s.id, notify=s.switch_notify or "none")
        conn.send_result(msg["id"], _row(hass, s))
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/notify_services"})
@websocket_api.callback
def ws_notify_services(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """The notify services the switch may send a new link to (never the one every user sees)."""
    out = []
    for name in sorted(hass.services.async_services().get("notify", {})):
        try:
            out.append(G.clean_notify("notify." + name))
        except ValueError:
            continue
    conn.send_result(msg["id"], {"services": out})


# ------------------------------------------------------------------ ready-made shares
def _presets(hass: HomeAssistant):
    return hass.data[DOMAIN]["presets"]


def preset_row(hass: HomeAssistant, p: dict) -> dict:
    """A ready-made share for the panel: what it shares in words, never a secret."""
    ents = []
    for e in p.get("entities") or []:
        st_ = hass.states.get(e["entity_id"])
        ents.append({"entity_id": e["entity_id"], "access": e.get("access"),
                     "name": st_.name if st_ else e["entity_id"].split(".", 1)[-1].replace("_", " ").capitalize()})
    d = p.get("dur") or {}
    return {"id": p["id"], "name": p.get("name"), "created": G.iso(p.get("created")), "edited": G.iso(p.get("edited")),
            "entities": ents, "hours": d.get("hours"), "no_end": bool(d.get("no_end")),
            "max_uses": p.get("max_uses"), "auth": bool(p.get("auth")), "public": bool(p.get("public")),
            "wifi": [c.get("ssid") for c in p.get("credentials") or []], "windows": list(p.get("windows") or []),
            "address": {"mode": (p.get("address") or {}).get("mode") or "auto",
                        "url": (p.get("address") or {}).get("url")}}


def _list_presets(hass: HomeAssistant) -> list:
    return [preset_row(hass, p) for p in sorted(_presets(hass).presets.values(),
                                                key=lambda x: (x.get("name") or "").lower())]


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/presets"})
@websocket_api.async_response
async def ws_presets(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    conn.send_result(msg["id"], {"presets": _list_presets(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/preset_save", vol.Required("share_id"): str,
                                  vol.Required("name"): LABEL, vol.Optional("replace"): str})
@websocket_api.async_response
async def ws_preset_save(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Save as ready-made, from any share (on or ended): what and how, never who."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        ps = _presets(hass)
        s = _usable(st, st.shares.get(msg["share_id"]))
        if s.co_owner:
            raise ValueError("A co-owner share is between two homes; it can't be made ready-made.")
        p = G.preset_from(s, msg["name"])
        if msg.get("replace"):
            was = ps.presets.get(msg["replace"])
            if was is None:
                raise ValueError("No such ready-made share.")
            p["id"], p["created"], p["edited"] = was["id"], was.get("created"), G.now()
        elif len(ps.presets) >= G.MAX_PRESETS:
            raise ValueError(f"You have {G.MAX_PRESETS} ready-made shares. Delete one first.")
        ps.presets[p["id"]] = p
        await ps.async_save()
        st.log("preset_saved", s.id, preset=p["name"])
        conn.send_result(msg["id"], {"preset": preset_row(hass, p), "presets": _list_presets(hass)})
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/preset_update", vol.Required("preset_id"): str,
                                  vol.Optional("name"): LABEL,
                                  vol.Optional("hours"): HOURS, vol.Optional("no_end"): bool})
@websocket_api.async_response
async def ws_preset_update(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Rename a ready-made share, or change how long shares made from it last. What it
    shares changes only by saving a share over it (`preset_save` with `replace`)."""
    async def run() -> None:
        ps = _presets(hass)
        p = ps.presets.get(msg["preset_id"])
        if p is None:
            raise ValueError("No such ready-made share.")
        if "name" in msg:
            if not msg["name"].strip():
                raise ValueError("Give the ready-made share a name.")
            p["name"] = msg["name"].strip()[:80]
        if msg.get("no_end") or msg.get("hours"):
            p["dur"] = G.clean_preset_dur({"no_end": True} if msg.get("no_end") else {"hours": msg["hours"]})
        p["edited"] = G.now()
        await ps.async_save()
        hass.data[DOMAIN]["store"].log("preset_changed", None, preset=p["name"])
        conn.send_result(msg["id"], {"preset": preset_row(hass, p), "presets": _list_presets(hass)})
    await _guard(conn, msg, run)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/preset_delete", vol.Required("preset_id"): str})
@websocket_api.async_response
async def ws_preset_delete(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete a ready-made share. Shares already made from it stay as they are."""
    ps = _presets(hass)
    p = ps.presets.pop(msg["preset_id"], None)
    if p is None:
        conn.send_error(msg["id"], "not_found", "No such ready-made share.")
        return
    await ps.async_save()
    hass.data[DOMAIN]["store"].log("preset_deleted", None, preset=p.get("name"))
    conn.send_result(msg["id"], {"presets": _list_presets(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/preset_use", vol.Required("preset_id"): str,
                                  vol.Required("name"): LABEL})
@websocket_api.async_response
async def ws_preset_use(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Using a ready-made share: pick it, type a name, Share. The only inputs are the
    ready-made share and the name (the share's name, and the person's when it asks for a
    code): nothing in this message can add a device, raise an access, or lift a limit."""
    async def run() -> None:
        st = hass.data[DOMAIN]["store"]
        p = _presets(hass).presets.get(msg["preset_id"])
        if p is None:
            raise ValueError("No such ready-made share.")
        typed = msg["name"].strip()
        if not typed:
            raise ValueError("Type a name.")
        pname = (p.get("name") or "").strip()
        label = typed if not pname or typed.lower().startswith(pname.lower()) else f"{pname}: {typed}"
        new, _secret = G.share_from_preset(p, label[:80], typed)
        new.created_by = conn.user.id if conn.user else None
        new.entities, gone = _resolve(hass, new.entities)
        new.layout = _layout(new.layout, new.entities)
        _check_opens_on(hass, new)
        G.check_public(new)
        G.check_scoping(new)
        await st.async_create(new)
        st.log("from_preset", new.id, preset=p.get("name"), entities=len(new.entities), until=G.iso(new.until),
               people=len(new.people) or None, left_out=len(gone) or None)
        await L.warm(hass, [new])
        conn.send_result(msg["id"], {**_row(hass, new), "left_out": gone})
    await _guard(conn, msg, run)


# ------------------------------------------------------------------ the receiving side
@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/link_retry", vol.Required("link_id"): str})
@websocket_api.async_response
async def ws_link_retry(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """Try an ended connection again now (the other home may have extended it or turned it
    on again); it also tries again by itself, more and more slowly."""
    rt = hass.data[DOMAIN]["links"].get(msg["link_id"])
    if rt is None:
        conn.send_error(msg["id"], "not_found", "No such connection.")
        return
    rt.retry_now()
    conn.send_result(msg["id"], {"ok": True, "status": rt.status})


# ------------------------------------------------------------------ the panel's own failures
@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/panel_error",
                                  vol.Required("what"): vol.All(str, vol.Length(max=120)),
                                  vol.Required("text"): vol.All(str, vol.Length(max=500)),
                                  vol.Optional("detail"): vol.All(str, vol.Length(max=1000)),
                                  vol.Optional("tab"): vol.All(str, vol.Length(max=20))})
@websocket_api.callback
def ws_panel_error(hass: HomeAssistant, conn: websocket_api.ActiveConnection, msg: dict) -> None:
    """What the panel showed as a failure, for the log: debug level, so it is there when
    someone turns on debug logging for Xenia and is silent otherwise."""
    _LOGGER.debug("Panel (%s tab): %s: %s. Raw error: %s", msg.get("tab") or "?", msg["what"], msg["text"],
                  msg.get("detail") or "-")
    conn.send_result(msg["id"], {"ok": True})


COMMANDS = (ws_panel_error, ws_reach, ws_extend, ws_share_again, ws_turn_on_again, ws_new_link, ws_turn_on_new_link, ws_share_options,
            ws_notify_services, ws_presets, ws_preset_save, ws_preset_update,
            ws_preset_delete, ws_preset_use, ws_link_retry, ws_recovery, ws_kit_make, ws_kit_confirm, ws_rotate, ws_guard_confirm, ws_info, ws_dashboards, ws_create, ws_update, ws_person_add, ws_person_windows, ws_person_remove,
            ws_revoke, ws_delete, ws_ledger, ws_connect, ws_disconnect, ws_received, ws_history, ws_link_option, ws_export)
