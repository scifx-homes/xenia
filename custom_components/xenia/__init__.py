"""Xenia: share parts of this home with people and with other homes, and receive theirs.

One config entry, "Xenia", does both:
  out -- the Xenia panel, the share routes and the owner's websocket commands.
  in  -- every connection to another home's share (kept in .storage/xenia.links).
         Each one is a device here; its shared items are entities, usable in
         automations like any other.
"""
from __future__ import annotations

import logging
import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from . import grant as G
from .const import DOMAIN, PANEL_URL, PLATFORMS_LINK, URL_STATIC

_LOGGER = logging.getLogger(__name__)
HERE = os.path.dirname(__file__)


def _data(hass: HomeAssistant) -> dict:
    return hass.data.setdefault(DOMAIN, {"links": {}, "streams": set(), "watching": {},
                                          "stream_count": 0,
                                          "limiter": G.AttemptLimiter(),
                                          "codes": G.CodeGuard(),
                                          "rate": G.RateLimiter(),
                                          "history_busy": set(),
                                          "history_rate": G.RateLimiter()})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await _setup_hub(hass, entry)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    d = _data(hass)
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS_LINK)
    for rt in list(d["links"].values()):
        await rt.stop()
    d["links"].clear()
    d.pop("hub", None)
    d.pop("linkstore", None)
    unsub = d.pop("count_timer", None)
    if unsub:
        unsub()
    st = d.pop("store", None)
    if st:
        st.flush_counts()
        await st.async_ledger(limit=1)          # waits until every queued line is written
        sync = d.pop("scifx", None)
        if sync:
            await sync.async_stop()
        await st.async_close()
    from homeassistant.components import frontend
    frontend.async_remove_panel(hass, PANEL_URL)
    for resp in list(d["streams"]):
        try:
            await resp.write_eof()
        except Exception:  # noqa: BLE001
            pass
    d["streams"].clear()
    return ok


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigEntry, device) -> bool:
    """Delete in the device page: only a device that no longer stands for one of this
    home's shares or links. An active one is let go from the Xenia panel instead."""
    from . import visitors as V
    from .connect import link_ids_of
    d = hass.data.get(DOMAIN, {})
    ls, st = d.get("linkstore"), d.get("store")
    if ls is None or st is None:
        return False
    if any(i in ls.links for i in link_ids_of(device)):
        return False
    for (dom, i) in device.identifiers:
        if dom == DOMAIN and str(i).startswith("share-"):
            share = st.shares.get(str(i)[len("share-"):])
            if share is not None and V.wanted(share):
                return False
    return True


# ------------------------------------------------------------------ the one entry
async def _setup_hub(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from homeassistant.components import panel_custom, websocket_api
    from homeassistant.components.http import StaticPathConfig

    from .connect import start_link
    from .http import VIEWS
    from .store import LinkStore, PresetStore, ShareStore
    from .ws import COMMANDS

    d = _data(hass)

    st = ShareStore(hass)
    await st.async_load()
    d["store"] = st
    bad = [s.id for s in st.shares.values() if not st.verified(s)]
    if bad:
        _LOGGER.warning("Xenia: %d share(s) fail their signature and are refused: %s",
                        len(bad), ", ".join(bad))

    # The home, written as .scifx underneath (<config>/scifx). Its history is
    # the activity ledger.
    from . import recovery as R
    from .guard import sync_issues
    from .scifx_home import ScifxHome
    from .scifx_ha import ScifxSync
    home = ScifxHome(hass.config.path("scifx"), st.key, st.pub_raw, st.authority,
                     owner=hass.config.location_name, events=st.events)
    # A folder another home wrote (copied onto a new box before "Recover my home") is
    # set aside, never written over: recovery finds it there.
    try:
        names = R.names_of(st.key_state())
    except ValueError:
        names = {st.authority}
    other = await hass.async_add_executor_job(home.foreign, names)
    if other:
        moved = await hass.async_add_executor_job(home.set_aside, "foreign-" + R.iso().replace(":", ""))
        _LOGGER.warning("Xenia: the scifx folder belongs to another home (%s); moved to %s. Use Recover "
                        "my home with that home's recovery kit to take it over.", other, moved)
    st.scifx = home
    sync_issues(hass, st)
    entry.async_on_unload(st.subscribe(lambda _sid: sync_issues(hass, st)))
    d["scifx"] = sync = ScifxSync(hass, home, st)
    from .activity_ha import async_setup as setup_activity
    await setup_activity(hass, entry)

    from homeassistant.helpers.start import async_at_started

    async def _start_scifx(_hass) -> None:
        try:
            await sync.async_start()
        except Exception:  # noqa: BLE001 - writing the format must never stop sharing
            _LOGGER.exception("Xenia could not write the home's .scifx")
    entry.async_on_unload(async_at_started(hass, _start_scifx))

    # Quiet shares count their opens; write the counts once an hour.
    from datetime import timedelta
    from homeassistant.helpers.event import async_track_time_interval
    d["count_timer"] = async_track_time_interval(
        hass, lambda _now: st.flush_counts(), timedelta(hours=1))

    # Shares made from a dashboard follow it: a save there reaches every open
    # page and connected home of those shares.
    from .dashboards import Dashboards, _key
    d["dash"] = dash = Dashboards(hass)

    @callback
    def on_dash_saved(key) -> None:
        for s in list(st.shares.values()):
            src = s.source if isinstance(s.source, dict) else None
            if src and "view" in src and _key(src.get("dashboard")) == key:
                st.poke(s.id)

    entry.async_on_unload(dash.follow(on_dash_saved))

    ls = LinkStore(hass)
    await ls.async_load()
    d["linkstore"], d["hub"] = ls, entry
    from .connect import prune_links
    prune_links(hass, entry)
    ps = PresetStore(hass)
    await ps.async_load()
    d["presets"] = ps

    # Can people reach you? The address links carry, checked from here once Home
    # Assistant has started and every few hours; a Repairs issue while links can't open.
    from . import reach as RCH

    async def _reach(_now=None) -> None:
        try:
            await RCH.async_home(hass, force=True)
        except Exception:  # noqa: BLE001 - a check must never stop sharing
            _LOGGER.debug("Xenia: the reach check failed", exc_info=True)
    entry.async_on_unload(async_at_started(hass, _reach))
    entry.async_on_unload(async_track_time_interval(hass, _reach, timedelta(hours=6)))
    entry.async_on_unload(st.subscribe(lambda _sid: RCH.sync_issue(hass, d.get("reach_last") or {})))

    if not d.get("http_done"):
        # Routes cannot be removed from a running server; register them once and
        # let them answer "unknown" while the entry is not loaded.
        from .activity_ha import COMMANDS as ACTIVITY_COMMANDS, VIEWS as ACTIVITY_VIEWS
        for view in VIEWS + ACTIVITY_VIEWS:
            hass.http.register_view(view())
        await hass.http.async_register_static_paths(
            [StaticPathConfig(URL_STATIC, os.path.join(HERE, "www"), False)])
        # The "Shared with me" dashboard: Home Assistant's own way for an
        # integration to generate a dashboard (a dashboard strategy).
        from homeassistant.components.frontend import add_extra_js_url
        add_extra_js_url(hass, f"{URL_STATIC}/strategy.js?v={await hass.async_add_executor_job(_version)}")
        for cmd in COMMANDS + ACTIVITY_COMMANDS:
            websocket_api.async_register_command(hass, cmd)
        d["http_done"] = True

    # Who is visiting a share now, for the person sensors (visitors.py, sensor.py)
    from .visitors import async_setup as _visitors_setup
    _visitors_setup(hass, entry)
    # intercom-seam: live video and talk through a share (intercom.py registers its own routes once)
    from .intercom import async_setup as _intercom_setup
    _intercom_setup(hass, entry)
    # A shared Reolink camera whose Record audio is off is silent on the share: a repair (record_audio.py)
    from .record_audio import async_setup as _record_audio_setup
    _record_audio_setup(hass, entry)
    # push-seam: notifications to phones that hold a share (push.py registers its own routes once; never raises)
    from .push import async_setup as _push_setup
    await _push_setup(hass, entry)
    # announce-seam: spoken messages through a share (announce.py registers its own routes once)
    from .announce import async_setup as _announce_setup
    await _announce_setup(hass, entry)

    await panel_custom.async_register_panel(
        hass, frontend_url_path=PANEL_URL, webcomponent_name="xenia-panel",
        sidebar_title="Xenia", sidebar_icon="mdi:share-variant",
        module_url=f"{URL_STATIC}/panel.js?v={await hass.async_add_executor_job(_version)}",
        require_admin=True, embed_iframe=False)

    @callback
    def on_registry(ev: Event) -> None:
        """An entity under a share was renamed: follow it, so the share still
        points at the same device and the other home's copy keeps working.
        Deleted: drop it from the share."""
        if ev.data.get("action") == "remove":
            # Deleted: it leaves every share, so a new device that later takes
            # the same name is never shared by accident.
            gone = ev.data.get("entity_id")
            for s in st.shares.values():
                if any(sc.entity_id == gone for sc in s.entities):
                    s.entities = [sc for sc in s.entities if sc.entity_id != gone]
                    for card in s.layout:
                        card["entities"] = [e for e in card.get("entities", []) if e != gone]
                    st.resign(s)
                    st.poke(s.id)
                    st.log("removed", s.id, entity=gone)
            return
        if ev.data.get("action") != "update" or "old_entity_id" not in ev.data:
            return
        old, new = ev.data["old_entity_id"], ev.data["entity_id"]
        for s in st.shares.values():
            hit = False
            for sc in s.entities:
                if sc.entity_id == old:
                    sc.entity_id, hit = new, True
            if hit:
                for card in s.layout:
                    card["entities"] = [new if e == old else e for e in card.get("entities", [])]
                st.resign(s)
                st.log("renamed", s.id, old=old, new=new)

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, on_registry))

    # Home to home: the link's websocket commands (receiving-home pin, co-owners)
    # and the watch that writes a co-owned device's local use into its share's ledger.
    from .connect import async_setup_link_extras
    async_setup_link_extras(hass, entry)

    # Platforms first, so they are listening when the connections start.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS_LINK)
    for row in ls.links.values():
        start_link(hass, entry, row)
    return True


def _version() -> str:
    try:
        import json
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "0")
    except (OSError, ValueError):
        return "0"
