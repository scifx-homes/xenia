"""The Activity tab's server side: websocket commands (admin only), the CSV download,
and keeping activity only as long as the owner chose.

    xenia/activity                  one page of the home's activity, newest first
    xenia/activity/verify           walk the chain (a budget per call; call again while "checking")
    xenia/activity/attention        what needs a look from the last 7 days
    xenia/activity/dismiss          hide one needs-attention item (kept here, never in the history)
    xenia/activity/settings         how long activity is kept, and how much disk it takes
    GET /api/xenia-activity.csv     the current filter as CSV, streamed, capped

The words are activity.py's; this file only hands it what Home Assistant knows.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any, Optional

import voluptuous as vol
from aiohttp import web

from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from . import activity as A
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

VERIFY_BUDGET = 24 * 1024 * 1024     # bytes of history checked per call
NO_STORE = {"Cache-Control": "no-store"}

FILTER = {
    vol.Optional("share_id"): vol.Any(None, vol.All(str, vol.Length(max=80))),
    vol.Optional("person_id"): vol.Any(None, vol.All(str, vol.Length(max=80))),
    vol.Optional("groups"): vol.Any(None, [vol.In(A.GROUP_KEYS)]),
    vol.Optional("start"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("end"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("q"): vol.Any(None, vol.All(str, vol.Length(max=200))),
}
CURSOR = vol.Any(None, vol.All(str, vol.Match(r"^\d{4}-\d{2}:\d{1,12}$")))


def _parts(hass: HomeAssistant):
    d = hass.data.get(DOMAIN) or {}
    st = d.get("store")
    sync = d.get("scifx")
    return st, (sync.home if sync is not None else None), d.get("activity")


def _filter(names: A.Names, msg: dict) -> A.Filter:
    return A.Filter.make(names, share=msg.get("share_id"), person=msg.get("person_id"), groups=msg.get("groups"),
                         start=msg.get("start"), end=msg.get("end"), q=msg.get("q"))


async def _settled(st) -> None:
    """Lines logged a moment ago are on disk before anything reads the history."""
    await st.async_ledger(limit=1)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/activity", vol.Optional("before"): CURSOR,
                                  vol.Optional("limit", default=50): vol.All(int, vol.Range(1, A.MAX_LIMIT)),
                                  **FILTER})
@websocket_api.async_response
async def ws_activity(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    from .store import activity_names
    st, home, _ = _parts(hass)
    if st is None or home is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    await _settled(st)
    names = activity_names(hass, st)
    flt = _filter(names, msg)
    res = await hass.async_add_executor_job(A.query, home, names, flt, msg.get("before"), msg["limit"])
    res["groups"] = [{"id": g, "label": label} for g, label in A.GROUPS]
    conn.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/activity/verify",
                                  vol.Optional("full", default=False): bool})
@websocket_api.async_response
async def ws_verify(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    st, home, _ = _parts(hass)
    if st is None or home is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    await _settled(st)
    res = await hass.async_add_executor_job(home.verify_chain, "access", VERIFY_BUDGET, msg["full"])
    conn.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/activity/attention"})
@websocket_api.async_response
async def ws_attention(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    from .store import activity_names
    st, home, cfg = _parts(hass)
    if st is None or home is None or cfg is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    await _settled(st)
    names = activity_names(hass, st)
    res = await hass.async_add_executor_job(A.attention, home, names, time.time(), dict(cfg.dismissed))
    conn.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/activity/dismiss",
                                  vol.Required("item"): vol.All(str, vol.Length(min=1, max=200)),
                                  vol.Optional("undo", default=False): bool})
@websocket_api.async_response
async def ws_dismiss(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    _, _, cfg = _parts(hass)
    if cfg is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    if msg["undo"]:
        cfg.dismissed.pop(msg["item"], None)
    else:
        cfg.dismissed[msg["item"]] = A.iso_now()
    await cfg.async_save()
    conn.send_result(msg["id"], {"ok": True, "item": msg["item"], "dismissed": not msg["undo"]})


def _disk(home) -> dict:
    files = home.history_files("access")
    return {"bytes": sum(b for _, b in files), "files": len(files),
            "oldest": A.month_name(files[0][0]) if files else None,
            "newest": A.month_name(files[-1][0]) if files else None}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "xenia/activity/settings",
                                  vol.Optional("retention"): vol.In(A.RETENTION_CHOICES)})
@websocket_api.async_response
async def ws_settings(hass: HomeAssistant, conn: Any, msg: dict) -> None:
    st, home, cfg = _parts(hass)
    if st is None or home is None or cfg is None:
        conn.send_error(msg["id"], "not_ready", "Xenia is still starting. Try again in a moment.")
        return
    pruned = None
    if "retention" in msg and msg["retention"] != cfg.retention:
        cfg.retention = msg["retention"]
        await cfg.async_save()
        st.log("retention", None, months=cfg.retention or None)
        await _settled(st)
        pruned = await async_prune(hass)
    disk = await hass.async_add_executor_job(_disk, home)
    conn.send_result(msg["id"], {"retention": cfg.retention, "choices": list(A.RETENTION_CHOICES),
                                 "keep_from": A.keep_from(time.time(), cfg.retention),
                                 "pruned": (pruned or {}).get("through"), **disk})


COMMANDS = (ws_activity, ws_verify, ws_attention, ws_dismiss, ws_settings)


# ------------------------------------------------------------------ retention
async def async_prune(hass: HomeAssistant) -> Optional[dict]:
    """Remove whole month files older than the owner keeps. The `pruned` line that
    says so is signed and chained, so the rest still verifies."""
    st, home, cfg = _parts(hass)
    if st is None or home is None or cfg is None or not cfg.retention:
        return None
    keep = A.keep_from(time.time(), cfg.retention)
    if keep is None:
        return None
    await _settled(st)
    try:
        row = await hass.async_add_executor_job(home.prune_history, keep, "access")
    except OSError:
        _LOGGER.exception("Xenia could not remove old activity")
        return None
    if row is not None:
        _LOGGER.info("Xenia: activity through %s removed (kept %d months)", row.get("through"), cfg.retention)
    return row


async def async_setup(hass: HomeAssistant, entry: Any) -> None:
    """Load the settings, prune once at start and once a day."""
    from homeassistant.helpers.event import async_track_time_interval

    from .store import ActivitySettings
    cfg = ActivitySettings(hass)
    await cfg.async_load()
    hass.data[DOMAIN]["activity"] = cfg

    async def _daily(_now=None) -> None:
        await async_prune(hass)

    entry.async_on_unload(async_track_time_interval(hass, _daily, timedelta(hours=24)))
    from homeassistant.helpers.start import async_at_started

    async def _first(_hass) -> None:
        try:
            await async_prune(hass)
        except Exception:  # noqa: BLE001 - keeping activity tidy must never stop sharing
            _LOGGER.exception("Xenia could not prune old activity")
    entry.async_on_unload(async_at_started(hass, _first))


# ------------------------------------------------------------------ CSV
class ActivityCsvView(HomeAssistantView):
    """The Activity tab's filter as a CSV download, streamed as it is read, capped at
    activity.CSV_MAX_ROWS rows. Admin only, like `Export my home`."""
    url = "/api/xenia-activity.csv"
    name = "xenia:activity:csv"
    requires_auth = True

    async def get(self, request: web.Request) -> web.StreamResponse:
        from .store import activity_names
        hass = request.app["hass"]
        user = request.get("hass_user")
        if not (user and user.is_admin):
            return web.json_response({"ok": False, "code": "admin",
                                      "say": "Only an administrator can download activity."},
                                     status=403, headers=NO_STORE)
        st, home, _ = _parts(hass)
        if st is None or home is None:
            return web.json_response({"ok": False, "code": "not_ready",
                                      "say": "Xenia is still starting. Try again in a moment."},
                                     status=503, headers=NO_STORE)
        q = request.query

        def num(k: str) -> Optional[float]:
            try:
                return float(q[k]) if q.get(k) else None
            except ValueError:
                return None
        groups = [g for g in (q.get("groups") or "").split(",") if g in A.GROUP_KEYS]
        await _settled(st)
        names = activity_names(hass, st)
        flt = A.Filter.make(names, share=q.get("share_id") or None, person=q.get("person_id") or None,
                            groups=groups, start=num("start"), end=num("end"), q=(q.get("q") or "")[:200])
        stamp = time.strftime("%Y-%m-%d", time.localtime())
        resp = web.StreamResponse(headers={**NO_STORE, "Content-Type": "text/csv; charset=utf-8",
                                           "Content-Disposition": f'attachment; filename="xenia-activity-{stamp}.csv"'})
        await resp.prepare(request)
        await resp.write(("﻿" + A.csv_header()).encode("utf-8"))
        rows, cursor = 0, None
        while rows < A.CSV_MAX_ROWS:
            page = await hass.async_add_executor_job(A.query, home, names, flt, cursor, A.MAX_LIMIT, A.MAX_SCAN * 5)
            chunk = "".join(A.csv_row(e, names.tz) for e in page["entries"][:A.CSV_MAX_ROWS - rows])
            rows += len(page["entries"])
            if chunk:
                await resp.write(chunk.encode("utf-8"))
            cursor = page["cursor"]
            if cursor is None:
                break
        else:
            await resp.write(A.csv_line([f"(stopped at {A.CSV_MAX_ROWS} rows: narrow the filter for older lines)"])
                             .encode("utf-8"))
        await resp.write_eof()
        return resp


VIEWS = (ActivityCsvView,)
