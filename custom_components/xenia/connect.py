"""Connecting this home to another home's share, and letting go of it.

Used by the panel's Connect box and by the Xenia entry's Configure dialog. The
link is the same one a phone opens; this side reads it as a home: both homes
prove their keys before anything is said, and the owner pins this home's key on
the share (on a share with sign-in, once this home has signed in).

Also the websocket commands for that (`WS_COMMANDS`):
  xenia/share_home  {share_id}                       the receiving home pinned on one of OUR shares
  xenia/home_set    {share_id, required?, forget?}   refuse phones on this link / let the home go
  xenia/co_owner    {share_id, home: authority|null} make another home a co-owner, or withdraw it
  xenia/co_ledger   {link_id}                        a co-owned share's activity, from the home hosting it
"""
from __future__ import annotations

from typing import Any, Optional

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import grant as G
from .const import DOMAIN, SIGNAL_LINK_ADDED
from .link import LinkError, LinkRuntime, connect_home, key_pin, pre_hello, protocol_check, prove

SAYS = {
    "invalid_link": "That does not look like a Xenia link. Copy the whole link, including the part after #.",
    "unreachable": "Could not reach that home. It may be offline, or only reachable on its own network.",
    "not_xenia": "That address did not answer like a Xenia share.",
    "own_home": "That link is from this home. Open it on a phone instead.",
    "already": "This home is already connected to that share.",
    "need_code": "This share asks for a code. Ask the person who shared it.",
    "bad_code": "That code is not right.",
    "not_ready": "Xenia is still starting. Try again in a moment.",
    "other_home": "Another home is already using this link. Ask the owner for a new one.",
    "not_co_owner": "The owner gave this link to another home.",
}


class ConnectError(Exception):
    def __init__(self, code: str, say: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.say = say or SAYS.get(code) or G.Refused(code).say


def _hub(hass: HomeAssistant) -> Optional[ConfigEntry]:
    return hass.data.get(DOMAIN, {}).get("hub")


def start_link(hass: HomeAssistant, entry: ConfigEntry, link: dict) -> LinkRuntime:
    rt = LinkRuntime(hass, entry, link)
    hass.data[DOMAIN]["links"][rt.id] = rt
    async_dispatcher_send(hass, SIGNAL_LINK_ADDED, rt)
    rt.start()
    return rt


async def async_connect(hass: HomeAssistant, link: str, name: Optional[str] = None,
                        code: Optional[str] = None) -> LinkRuntime:
    entry, ls = _hub(hass), hass.data.get(DOMAIN, {}).get("linkstore")
    if entry is None or ls is None:
        raise ConnectError("not_ready")
    try:
        base, sid, secret = G.parse_link(link)
    except ValueError as err:
        raise ConnectError("invalid_link", str(err) if "https" in str(err) else "") from err
    try:
        # The other home proves its key first; it is pinned from here on.
        pre = await pre_hello(hass, base, sid)
    except LinkError as err:
        raise ConnectError(err.code, err.say) from err
    st = hass.data[DOMAIN].get("store")
    if st is not None and pre["home_key"] == st.pub_hex:
        raise ConnectError("own_home")
    peer_auth, peer_n = key_pin(pre)
    if any(x["share_id"] == sid and (x["peer_key"] == pre["home_key"]
                                     or (peer_auth and x.get("peer_authority") == peer_auth))
           for x in ls.links.values()):
        raise ConnectError("already")
    session = who = None
    try:
        # Then this home proves its own key, and that it holds the link's secret.
        conn, proved = await prove(hass, base, sid, secret, pre)
        hello = await conn.request("get", "hello")
        protocol_check(hello)
        if hello.get("auth"):
            if not G.norm_code(code):
                raise ConnectError("need_code")
            got = await conn.request("post", "signin", body={"code": code or ""})
            session, who = got.get("session"), got.get("name")
            if not isinstance(session, str):
                raise ConnectError("not_xenia")
            # Signed in: now the owner pins this home on the share.
            conn, _pre, proved = await connect_home(hass, base, sid, secret, session, pinned=pre["home_key"])
    except LinkError as err:
        raise ConnectError(err.code, err.say) from err
    if proved.get("pending"):
        raise ConnectError("not_xenia")
    title = (name or "").strip()[:80] or f"{str(hello.get('home') or 'Shared home')[:60]}: {str(hello.get('label') or sid)[:60]}"
    row = {"id": G.new_id("l"), "title": title, "base": base, "share_id": sid, "secret": secret,
           "peer_key": pre["home_key"], "peer_authority": peer_auth, "peer_n": peer_n,
           "peer_name": str(hello.get("home") or "")[:80] or None, "session": session,
           "who": str(who)[:60] if who else None, "added": G.now()}
    ls.links[row["id"]] = row
    await ls.async_save()
    return start_link(hass, entry, row)


async def async_disconnect(hass: HomeAssistant, link_id: str) -> bool:
    d = hass.data.get(DOMAIN, {})
    ls = d.get("linkstore")
    row = ls.links.get(link_id) if ls else None
    if row is None:
        return False
    rt: Optional[LinkRuntime] = d["links"].pop(link_id, None)
    if rt is not None:
        await rt.stop()
        rt.forget_issue()
        await rt.leave()          # signs out, and the owner sees this home leave
    # Found through the Xenia entry: the same call works on every recent version,
    # where direct lookups on the registries are being retired.
    hub = _hub(hass)
    devs, reg = dr.async_get(hass), er.async_get(hass)
    if hub is not None:
        for dev in dr.async_entries_for_config_entry(devs, hub.entry_id):
            if (DOMAIN, link_id) in dev.identifiers:
                devs.async_remove_device(dev.id)
        for ent in er.async_entries_for_config_entry(reg, hub.entry_id):
            if (ent.unique_id or "").startswith(f"{link_id}-"):
                reg.async_remove(ent.entity_id)
    sync = d.get("scifx")
    if sync is not None:
        await hass.async_add_executor_job(sync.home.forget_received, link_id)
    ls.links.pop(link_id, None)
    await ls.async_save()
    return True


def link_ids_of(dev) -> list[str]:
    """The link ids a device of the Xenia entry stands for (l-...), if it is a link's."""
    return [i for (dom, i) in dev.identifiers if dom == DOMAIN and str(i).startswith("l-")]


def prune_links(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """At startup: the device and entities of a link this home no longer keeps (let go
    while a device was left behind) are removed, so no orphan stays under the entry."""
    ls = hass.data.get(DOMAIN, {}).get("linkstore")
    if ls is None:
        return
    devs, reg = dr.async_get(hass), er.async_get(hass)
    gone: set[str] = set()
    for dev in dr.async_entries_for_config_entry(devs, entry.entry_id):
        ids = link_ids_of(dev)
        if ids and not any(i in ls.links for i in ids):
            gone.update(ids)
            devs.async_remove_device(dev.id)
    for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
        if any((ent.unique_id or "").startswith(f"{i}-") for i in gone):
            reg.async_remove(ent.entity_id)


# ------------------------------------------------------------------ websocket commands
def _authority_of(key_hex: str) -> Optional[str]:
    from .http import _authority
    return _authority(key_hex)


def _share_or_error(hass: HomeAssistant, conn: Any, msg: dict):
    st = hass.data[DOMAIN].get("store")
    s = st.shares.get(msg["share_id"]) if st else None
    if s is None:
        conn.send_error(msg["id"], "not_found", "No such share.")
    return st, s


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/share_home", vol.Required("share_id"): str})
@websocket_api.async_response
async def ws_share_home(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    """Which home holds this share: pinned key, its name, since when, required or not."""
    st, s = _share_or_error(hass, conn, msg)
    if s is not None:
        conn.send_result(msg["id"], {"share_id": s.id, "home": G.home_row(s, _authority_of)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/home_set", vol.Required("share_id"): str,
                                  vol.Optional("required"): bool, vol.Optional("forget"): bool})
@websocket_api.async_response
async def ws_home_set(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    """`required`: only the pinned home opens this share; phones with the link are
    refused. `forget`: let the link go; the next home to prove is pinned."""
    st, s = _share_or_error(hass, conn, msg)
    if s is None:
        return
    if s.revoked is not None:
        conn.send_error(msg["id"], "revoked", "This share is turned off.")
        return
    if s.co_owner and (msg.get("forget") or msg.get("required") is False):
        conn.send_error(msg["id"], "co_owned", "Withdraw co-ownership first: the co-owner home is told.")
        return
    changed = []
    if msg.get("forget") and (s.home_key or s.homes):
        was = s.home_authority or (_authority_of(s.home_key) if s.home_key else None)
        G.forget_home(s)
        changed.append("forget")
        st.log("home_forgotten", s.id, home=was)
    if "required" in msg and bool(msg["required"]) != s.home_only:
        s.home_only = bool(msg["required"])
        changed.append("required")
        st.log("home_required" if s.home_only else "home_not_required", s.id)
    if changed:
        await st.async_save_share(s)     # open streams are judged again: a dropped home must prove again
    conn.send_result(msg["id"], {"share_id": s.id, "changed": changed, "home": G.home_row(s, _authority_of)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/co_owner", vol.Required("share_id"): str,
                                  vol.Required("home"): vol.Any(None, str)})
@websocket_api.async_response
async def ws_co_owner(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    """Two owners of one device. `home` = the other home's authority (its Xenia
    panel shows it): only that home, proving its key, can use the share, with
    full control and no end. `null` withdraws it; the co-owner home is told."""
    st, s = _share_or_error(hass, conn, msg)
    if s is None:
        return
    if s.revoked is not None:
        conn.send_error(msg["id"], "revoked", "This share is turned off.")
        return
    if msg["home"] is None:
        if s.co_owner:
            was, s.co_owner = s.co_owner, None
            await st.async_save_share(s)    # the co-owner's stream reads it again and is told
            st.log("co_owner_withdrawn", s.id, home=was)
        conn.send_result(msg["id"], {"share_id": s.id, "home": G.home_row(s, _authority_of)})
        return
    try:
        auth = G.clean_authority(msg["home"])
        if auth == st.authority:
            raise ValueError("That is this home. Name the other home.")
        if s.home_key and auth != s.home_authority and auth not in _names(s.home_key):
            raise ValueError("Another home already holds this link. Make a new share for the co-owner.")
        trial = G.Share.from_dict(s.to_dict())
        trial.co_owner = auth
        G.check_scoping(trial)
    except ValueError as err:
        conn.send_error(msg["id"], "invalid", str(err))
        return
    if s.co_owner != auth:
        s.co_owner = auth
        await st.async_save_share(s)
        st.log("co_owner_set", s.id, home=auth)
    conn.send_result(msg["id"], {"share_id": s.id, "home": G.home_row(s, _authority_of)})


def _names(key_hex: str) -> tuple:
    from .http import _authorities
    try:
        return _authorities(key_hex)
    except ValueError:
        return ()


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/co_ledger", vol.Required("link_id"): str,
                                  vol.Optional("limit", default=100): vol.All(int, vol.Range(1, 200))})
@websocket_api.async_response
async def ws_co_ledger(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    """The receiving side of two owners: what both homes did with the device."""
    rt = hass.data[DOMAIN]["links"].get(msg["link_id"])
    if rt is None:
        conn.send_error(msg["id"], "not_found", "No such connection.")
        return
    try:
        rows = await rt.co_ledger(msg["limit"])
    except LinkError as err:
        conn.send_error(msg["id"], err.code, err.say or err.code)
        return
    conn.send_result(msg["id"], {"rows": rows, "co_owner": bool(rt.info.get("co_owner"))})


WS_COMMANDS = (ws_share_home, ws_home_set, ws_co_owner, ws_co_ledger)


def async_setup_link_extras(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Registers WS_COMMANDS (once per run) and the co-owned devices' watch (per
    entry). Called by __init__._setup_hub; idempotent."""
    d = hass.data.setdefault(DOMAIN, {})
    if not d.get("link_ws_done"):
        for cmd in WS_COMMANDS:
            websocket_api.async_register_command(hass, cmd)
        d["link_ws_done"] = True
    if d.get("co_watch_entry") != entry.entry_id:
        from .http import async_watch_co_owned
        async_watch_co_owned(hass, entry)
        d["co_watch_entry"] = entry.entry_id

        def _unwatched() -> None:
            if d.get("co_watch_entry") == entry.entry_id:
                d.pop("co_watch_entry", None)
        entry.async_on_unload(_unwatched)
