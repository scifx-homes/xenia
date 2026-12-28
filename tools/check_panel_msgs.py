"""Send the exact websocket messages the panel builds (panel.js) to dev Home A and B,
so the panel and the server cannot drift apart unnoticed. Dev homes only.

    python tools/check_panel_msgs.py
"""
import asyncio
import json
import os
import re
import sys

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2e_xenia import A, B, DEV, HA_A, HA_B  # noqa: E402  (the test homes, XENIA_* to choose others)
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + detail))


class WS:
    def __init__(self, s, base, home):
        self.s, self.base = s, base
        self.tok = json.load(open(os.path.join(DEV, home, "dev_creds.json")))["token"]
        self.n = 0

    async def open(self):
        self.ws = await self.s.ws_connect(f"{self.base}/api/websocket")
        await self.ws.receive_json()
        await self.ws.send_json({"type": "auth", "access_token": self.tok})
        await self.ws.receive_json()

    async def __call__(self, msg):
        self.n += 1
        await self.ws.send_json({"id": self.n, **msg})
        while True:
            r = await self.ws.receive_json()
            if r.get("id") == self.n and r.get("type") == "result":
                return r["success"], r.get("result") if r["success"] else r.get("error")


async def main():
    async with aiohttp.ClientSession() as s:
        a, b = WS(s, A, HA_A), WS(s, B, HA_B)
        await a.open()
        await b.open()
        ok, d = await a({"type": "xenia/dashboards"})
        view = next(x for x in d["dashboards"] if x["url_path"] == "sitter-test")["views"][0]
        ents = [{"entity_id": "light.living_lamp", "access": "control"},
                {"entity_id": "sensor.living_temperature", "access": "view"}]
        # create: dashboard view, no end, open limit, sign-in with one generated and one own code
        ok, row = await a({"type": "xenia/create", "label": "Panel check", "entities": ents,
                           "layout": view["cards"], "source": {"dashboard": "sitter-test", "view": view["path"]},
                           "no_end": True, "max_uses": 5, "auth": True,
                           "people": [{"name": "Ann"}, {"name": "Bo", "code": "bo-1234"}]})
        ck("create as the panel sends it", ok and row["until"] is None and row["max_uses"] == 5 and
           row["auth"] and len(row["people"]) == 2, str(row)[:200])
        sid = row["id"]
        ok, r = await a({"type": "xenia/update", "share_id": sid, "label": "Panel check 2",
                         "layout": None, "source": None, "max_uses": None, "hours": 1})
        ck("update: back to a plain list, clear limit, 1 hour", ok and r["source"] is None and
           r["max_uses"] is None and r["until"] and all(c["type"] == "tile" for c in r["layout"]), str(r)[:200])
        ok, r = await a({"type": "xenia/update", "share_id": sid, "no_end": True})
        ck("update: no end", ok and r["until"] is None)
        ok, r = await a({"type": "xenia/update", "share_id": sid, "auth": False})
        ck("update: sign-in toggle alone", ok and r["auth"] is False)
        ok, r = await a({"type": "xenia/person_add", "share_id": sid, "name": "Cy"})
        ck("person_add without code", ok and any(p["name"] == "Cy" and p["code"] for p in r["people"]))
        ok, r2 = await a({"type": "xenia/person_add", "share_id": sid, "name": "Dee", "code": "1234"})
        ck("too short a code (4): plain message", not ok and "6 to 32" in r2.get("message", ""), str(r2))
        cy = next(p for p in r["people"] if p["name"] == "Cy")
        ok, r = await a({"type": "xenia/person_remove", "share_id": sid, "person_id": cy["id"]})
        ck("person_remove", ok and any(p["name"] == "Cy" and p["removed"] for p in r["people"]))
        ok, r = await a({"type": "xenia/ledger", "share_id": sid, "limit": 50})
        whats = {x["what"] for x in r["rows"]}
        ck("ledger has the edit and people rows", {"created", "edited", "person_added", "person_removed"} <= whats,
           str(whats))
        ok, r = await a({"type": "xenia/create", "label": "x", "entities": ents, "auth": True})
        ck("sign-in with nobody yet is allowed (panel warns first)", ok)
        await a({"type": "xenia/revoke", "share_id": r["id"]})
        ok, r = await b({"type": "xenia/received"})
        ck("received answers with cards", ok and all("cards" in x and "entity_ids" in x for x in r["links"]))
        ok, r = await b({"type": "xenia/connect", "link": "nonsense", "name": None, "code": None})
        ck("connect error has code and message", not ok and r["code"] == "invalid_link" and r["message"])
        await a({"type": "xenia/revoke", "share_id": sid})
        # public and load, as the panel sends them
        ok, row = await a({"type": "xenia/create", "label": "Panel public", "no_end": True,
                           "entities": [{"entity_id": "sensor.living_temperature", "access": "view"}],
                           "public": True, "limits": {"every": 30, "watchers": 50, "per_minute": 20, "quiet": True}})
        ck("create public with limits", ok and row["public"] and row["limits"]["every"] == 30, str(row)[:200])
        ok, r = await a({"type": "xenia/update", "share_id": row["id"], "limits": {"every": 60, "quiet": True}})
        ck("update limits alone", ok and r["limits"] == {"every": 60, "quiet": True}, str(r)[:200])
        ok, r = await a({"type": "xenia/update", "share_id": row["id"], "public": False, "auth": True})
        ck("public off and sign-in on together", ok and not r["public"] and r["auth"], str(r)[:200])
        ok, r2 = await a({"type": "xenia/update", "share_id": row["id"], "limits": {"watchers": "lots"}})
        ck("a bad limit is refused", not ok, str(r2))
        await a({"type": "xenia/revoke", "share_id": row["id"]})
        await panel_error(a)
        await limits(a)
        await homes(a, b)
        await recovery(a)
        await bring_back(a, b)
    print("\n  %d of %d" % (sum(results), len(results)))
    return 0 if all(results) else 1


async def panel_error(a):
    """1.0.2: a failure the panel shows goes to the Home Assistant log at debug (GitHub
    discussion #4), as the panel sends it. The dev homes log custom_components.xenia at debug."""
    tag = "check-%d" % int(asyncio.get_running_loop().time() * 1000)
    ok, r = await a({"type": "xenia/panel_error", "what": "Could not load your shares",
                     "text": "Lost the connection to Home Assistant.", "tab": "received",
                     "detail": '{"type":"result","success":false,"error":{"code":3,"message":"Connection lost"}} ' + tag})
    ck("panel_error, as the panel sends it", ok and r == {"ok": True}, str(r))
    ok, r = await a({"type": "xenia/panel_error", "what": "x", "text": "y" * 501})
    ck("panel_error: an over-long text is refused, not logged", not ok, str(r))
    log = os.path.join(DEV, HA_A, "home-assistant.log")
    line = ""
    for _ in range(20):
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                line = next((ln for ln in f if tag in ln), "")
        except OSError:
            pass
        if line:
            break
        await asyncio.sleep(0.5)
    ck("...and it is in the Home Assistant log, at debug, saying what failed and why",
       "DEBUG" in line and "Panel (received tab): Could not load your shares: Lost the connection" in line, line[:300])


async def bring_back(a, b):
    """1.0.2: can people reach you, the ways back, the link's address, ready-made shares,
    as the panel sends them."""
    ok, r = await a({"type": "xenia/reach", "force": False})
    ck("reach, as the header asks it", ok and r["level"] and r["say"], str(r)[:200])
    ok, r = await a({"type": "xenia/reach", "url": "https://home.example.org", "force": True})
    ck("reach for one's own address (Check it)", ok and r["url"] == "https://home.example.org", str(r)[:200])
    ents = [{"entity_id": "light.living_lamp", "access": "control"}]
    ok, row = await a({"type": "xenia/create", "label": "Panel ways back", "entities": ents, "hours": 1, "max_uses": 2,
                       "address": {"mode": "custom", "url": "https://home.example.org"}})
    ck("create with the link's address", ok and row["address"]["mode"] == "custom", str(row)[:200])
    sid = row["id"]
    ok, r = await a({"type": "xenia/update", "share_id": sid, "address": None})
    ck("update: back to automatic (the panel sends null)", ok and r["address"]["mode"] == "auto", str(r)[:200])
    ok, r = await a({"type": "xenia/extend", "share_id": sid, "hours": 24})
    ck("Extend, as the dialog sends it", ok and r["status"] == "active", str(r)[:200])
    ok, r = await a({"type": "xenia/extend", "share_id": sid, "no_end": True})
    ck("Extend with no end", ok and r["until"] is None)
    ok, r = await a({"type": "xenia/extend", "share_id": sid, "add_opens": 3})
    ck("Add opens", ok and r["max_uses"] == 5, str(r)[:200])
    ok, p = await a({"type": "xenia/preset_save", "share_id": sid, "name": "Panel ready-made"})
    ck("Save as ready-made", ok and p["preset"]["name"] == "Panel ready-made", str(p)[:200])
    pid = p["preset"]["id"] if ok else "x"
    ok, r = await a({"type": "xenia/preset_save", "share_id": sid, "name": "Panel ready-made", "replace": pid})
    ck("Save as ready-made, replacing", ok and r["preset"]["id"] == pid)
    ok, r = await a({"type": "xenia/preset_update", "preset_id": pid, "hours": 24, "name": "Panel ready-made 2"})
    ck("Edit a ready-made share", ok and r["preset"]["name"] == "Panel ready-made 2")
    ok, r = await a({"type": "xenia/preset_update", "preset_id": pid, "no_end": True})
    ck("Edit a ready-made share: no end", ok and r["preset"]["no_end"])
    ok, r = await a({"type": "xenia/presets"})
    ck("the list", ok and any(x["id"] == pid for x in r["presets"]))
    ok, used = await a({"type": "xenia/preset_use", "preset_id": pid, "name": "Sam"})
    ck("Use: a name, Share", ok and used["label"] == "Panel ready-made 2: Sam", str(used)[:200])
    await a({"type": "xenia/revoke", "share_id": sid})
    ok, again = await a({"type": "xenia/share_again", "share_id": sid, "hours": 3})
    ck("Share again, as the dialog sends it", ok and again["id"] != sid and again["link"], str(again)[:200])
    ok, again2 = await a({"type": "xenia/share_again", "share_id": sid, "label": "Panel again", "no_end": True})
    ck("Share again with a new name, no end", ok and again2["label"] == "Panel again" and again2["until"] is None)
    ok, r = await a({"type": "xenia/turn_on_again", "share_id": sid, "sure": True})
    ck("Turn on again, after the warning", ok and r["status"] == "active", str(r)[:200])
    link0 = r.get("link") if ok else None
    ok, r = await a({"type": "xenia/new_link", "share_id": sid})
    ck("New link without the confirmation: refused", not ok)
    ok, r = await a({"type": "xenia/new_link", "share_id": sid, "sure": True})
    ck("New link, after 'Anyone using the old link will be shut out'", ok and r["status"] == "active"
       and r["link"] and r["link"] != link0 and r["id"] == sid and r["link_made"]["by"] == "panel", str(r)[:200])
    await a({"type": "xenia/revoke", "share_id": sid})
    ok, r = await a({"type": "xenia/info"})
    row = next((x for x in r["shares"] if x["id"] == sid), {}) if ok else {}
    ck("a turned-off card: Turn on with a new link first", row.get("back", [None])[0] == "turn_on_new_link"
       and row.get("back_on") == "new", row.get("back"))
    ok, r = await a({"type": "xenia/turn_on_new_link", "share_id": sid})
    ck("Turn on with a new link, as the dialog sends it", ok and r["status"] == "active" and r["id"] == sid, str(r)[:200])
    ok, r = await a({"type": "xenia/notify_services"})
    ck("the notify services for the switch, never the one every user sees", ok and isinstance(r["services"], list)
       and "notify.persistent_notification" not in r["services"], str(r)[:200])
    ok, r = await a({"type": "xenia/share_options", "share_id": sid, "back_on": "same", "switch": True,
                     "switch_notify": None})
    ck("Turning on and off: the same link, a switch", ok and r["back_on"] == "same" and r["switch"]
       and r["switch"]["notify"] is None, str(r)[:200])
    ok, r = await a({"type": "xenia/share_options", "share_id": sid, "back_on": "new", "switch": False,
                     "switch_notify": None})
    ck("...and back: a new link, no switch", ok and r["back_on"] == "new" and r["switch"] is None, str(r)[:200])
    ok, r = await a({"type": "xenia/share_options", "share_id": sid, "back_on": "old"})
    ck("an unknown choice is refused", not ok)
    ok, r = await b({"type": "xenia/link_retry", "link_id": "nope"})
    ck("Try again on a connection that isn't there: a plain error", not ok and r.get("message"))
    ok, r = await a({"type": "xenia/preset_delete", "preset_id": pid})
    ck("Delete a ready-made share", ok)
    for x in (sid, used.get("id") if isinstance(used, dict) else None, again.get("id"), again2.get("id")):
        if x:
            await a({"type": "xenia/revoke", "share_id": x})


async def _pinned(a, sid, want=True):
    """The home on a share's link, once B has proved itself (connect is quick, the pin follows)."""
    h = {}
    for _ in range(30):
        ok, r = await a({"type": "xenia/share_home", "share_id": sid})
        h = r["home"] if ok else {}
        if bool(h.get("key_id")) == want:
            break
        await asyncio.sleep(0.5)
    return h


async def homes(a, b):
    """The home on the link and a co-owner home, as the panel sends them
    (share card: share_home / home_set; form: create or update, then co_owner;
    received: co_ledger)."""
    ok, ia = await a({"type": "xenia/info"})
    ok, ib = await b({"type": "xenia/info"})
    auth_a, auth_b = ia["authority"], ib["authority"]
    ck("info carries this home's authority", re.fullmatch(r"[a-z2-7]{32}", auth_a) and re.fullmatch(r"[a-z2-7]{32}", auth_b) and auth_a != auth_b)
    ents = [{"entity_id": "light.living_lamp", "access": "control"}]
    # The home on a plain link: B connects, A sees it, requires it, lets it go.
    ok, row = await a({"type": "xenia/create", "label": "Panel home", "no_end": True, "entities": ents})
    sid = row["id"]
    ok, h = await a({"type": "xenia/share_home", "share_id": sid})
    ck("share_home before any home: nothing pinned", ok and h["home"]["key_id"] is None and not h["home"]["required"],
       str(h)[:200])
    ok, c = await b({"type": "xenia/connect", "link": row["link"], "name": "Panel home"})
    ck("B connects to the plain share", ok, str(c)[:200])
    link_plain = c.get("link_id") if ok else None
    h = await _pinned(a, sid)
    ck("share_home names B by its authority", h.get("authority") == auth_b, str(h))
    ok, r = await a({"type": "xenia/home_set", "share_id": sid, "required": True})
    ck("home_set required", ok and r["home"]["required"] and "required" in r["changed"], str(r)[:200])
    ok, r = await a({"type": "xenia/home_set", "share_id": sid, "required": False})
    ck("home_set required off", ok and not r["home"]["required"], str(r)[:200])
    if link_plain:
        ok, r = await b({"type": "xenia/co_ledger", "link_id": link_plain})
        ck("co_ledger on a plain link is refused", not ok and r.get("code") == "co_owner_only", str(r))
    ok, r = await a({"type": "xenia/home_set", "share_id": sid, "forget": True})
    ck("home_set forget lets the home go", ok and r["home"]["key_id"] is None and "forget" in r["changed"], str(r)[:200])
    if link_plain:
        await b({"type": "xenia/disconnect", "link_id": link_plain})
    await a({"type": "xenia/revoke", "share_id": sid})
    # A co-owned share: the panel creates it full control, no end, then names the co-owner.
    ok, row = await a({"type": "xenia/create", "label": "Panel co-owned", "no_end": True,
                       "entities": [{"entity_id": "light.living_lamp", "access": "control"},
                                    {"entity_id": "sensor.living_temperature", "access": "control"}]})
    sid = row["id"]
    ok, r = await a({"type": "xenia/co_owner", "share_id": sid, "home": "scifx://" + auth_b + "/family"})
    ck("co_owner set (scifx:// form accepted)", ok and r["home"]["co_owner"] == auth_b and r["home"]["required"], str(r)[:200])
    ok, r = await a({"type": "xenia/co_owner", "share_id": sid, "home": auth_a})
    ck("co_owner with this home's own name: server's sentence", not ok and "this home" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/co_owner", "share_id": sid, "home": "not a home"})
    ck("co_owner with a bad name: server's sentence", not ok and "authority" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/update", "share_id": sid, "hours": 3})
    ck("a co-owned share can't get an end", not ok and "no end" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/update", "share_id": sid, "auth": True})
    ck("a co-owned share can't ask for codes", not ok and "co-owned" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/update", "share_id": sid, "entities": [
        {"entity_id": "light.living_lamp", "access": "view"}]})
    ck("a co-owned share can't be narrowed", not ok and "Withdraw" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/home_set", "share_id": sid, "forget": True})
    ck("forget on a co-owned share is refused", not ok and r.get("code") == "co_owned", str(r))
    ok, r = await a({"type": "xenia/update", "share_id": sid, "label": "Panel co-owned 2",
                     "limits": {"every": 5}, "history": {"hours": 24}})
    ck("a co-owned share may change its name, load and history", ok, str(r)[:200])
    ok, c = await b({"type": "xenia/connect", "link": row["link"], "name": "Panel co-owned"})
    ck("B (the co-owner) connects", ok, str(c)[:200])
    link_co = c.get("link_id") if ok else None
    h = await _pinned(a, sid)
    ck("A sees the co-owner home connected", h.get("authority") == auth_b and h.get("co_owner") == auth_b, str(h))
    if link_co:
        rows = []
        for _ in range(10):
            ok, r = await b({"type": "xenia/co_ledger", "link_id": link_co, "limit": 50})
            rows = r.get("rows", []) if ok else []
            if any(x.get("what") == "co_owner_joined" for x in rows):
                break
            await asyncio.sleep(0.5)
        ck("co_ledger on B shows both homes' activity", ok and r.get("co_owner") is True and
           {"co_owner_set", "co_owner_joined"} <= {x.get("what") for x in rows}, str(r)[:300])
        ok, recv = await b({"type": "xenia/received"})
        mine = next((x for x in recv["links"] if x["link_id"] == link_co), {})
        ck("received row for the co-owned link (co_owner field: %s)" % ("present" if "co_owner" in mine else "absent"),
           ok and mine, str(mine)[:200])
    # Withdraw, then narrow, as the panel's edit does in that order.
    ok, r = await a({"type": "xenia/co_owner", "share_id": sid, "home": None})
    ck("co_owner withdrawn", ok and r["home"]["co_owner"] is None, str(r)[:200])
    ok, r = await a({"type": "xenia/update", "share_id": sid, "hours": 3})
    ck("after withdrawing, an end is allowed again", ok and r["until"], str(r)[:200])
    if link_co:
        await b({"type": "xenia/disconnect", "link_id": link_co})
    await a({"type": "xenia/revoke", "share_id": sid})


async def limits(a):
    """Limits, in the shapes the panel's share form sends them (panel.js _save)."""
    week = {"days": ["mon", "tue", "wed", "thu", "fri"], "from": "08:00", "to": "18:00"}
    night = {"days": ["sat", "sun"], "from": "22:00", "to": "06:00"}
    # create: a device limit, the code again on a lock, times per person, Wi-Fi
    ok, row = await a({"type": "xenia/create", "label": "Panel limits", "hours": 3,
                       "entities": [{"entity_id": "climate.living_thermostat", "access": "control",
                                     "clamp": {"temperature": [18, 22]}},
                                    {"entity_id": "climate.ecobee", "access": "control",
                                     "clamp": {"target_temp_low": [17, 20], "target_temp_high": [22, 25]}},
                                    {"entity_id": "lock.front_door_lock", "access": "control", "confirm": True},
                                    {"entity_id": "sensor.living_temperature", "access": "view"}],
                       "auth": True,
                       "people": [{"name": "Ann", "windows": [week, night]}, {"name": "Bo", "code": "bo-1234"}],
                       "credentials": [{"kind": "wifi", "ssid": "Home A guest", "security": "WPA",
                                        "secret": "panel-pass-1"}]})
    ents = {e["entity_id"]: e for e in (row or {}).get("entities", [])} if ok else {}
    ck("create with clamp, confirm, windows and Wi-Fi", ok and
       ents["climate.living_thermostat"]["clamp"] == {"temperature": [18, 22]} and
       ents["climate.ecobee"]["clamp"]["target_temp_high"] == [22, 25] and
       ents["lock.front_door_lock"]["confirm"] is True and not ents["sensor.living_temperature"]["confirm"],
       str(row)[:300])
    if not ok:
        return
    sid = row["id"]
    ann = next(p for p in row["people"] if p["name"] == "Ann")
    ck("windows saved, overnight kept as written", ann["windows"] == [week, night], str(ann["windows"]))
    cred = row["credentials"][0] if row["credentials"] else {}
    ck("Wi-Fi saved, password not in the row", cred.get("ssid") == "Home A guest" and cred.get("security") == "WPA"
       and "secret" not in cred and "panel-pass-1" not in str(row), str(row["credentials"]))
    # update: a changed limit, the code no longer asked, the Wi-Fi sent back with only its id
    ok, r = await a({"type": "xenia/update", "share_id": sid,
                     "entities": [{"entity_id": "climate.living_thermostat", "access": "control",
                                   "clamp": {"temperature": [19, 21]}},
                                  {"entity_id": "lock.front_door_lock", "access": "control"},
                                  {"entity_id": "sensor.living_temperature", "access": "view"}],
                     "credentials": [{"kind": "wifi", "ssid": "Home A guest 2", "security": "WPA", "id": cred.get("id")}]})
    ents = {e["entity_id"]: e for e in (r or {}).get("entities", [])} if ok else {}
    ck("update limits and keep the saved Wi-Fi password", ok and
       ents["climate.living_thermostat"]["clamp"] == {"temperature": [19, 21]} and
       not ents["lock.front_door_lock"]["confirm"] and r["credentials"][0]["id"] == cred.get("id") and
       r["credentials"][0]["ssid"] == "Home A guest 2", str(r)[:300])
    ok, r2 = await a({"type": "xenia/update", "share_id": sid, "credentials": [
        {"kind": "wifi", "ssid": "Open cafe", "security": "WPA"}]})
    ck("a new WPA network without a password: server's sentence", not ok and "8 to 63" in r2.get("message", ""), str(r2))
    ok, r = await a({"type": "xenia/update", "share_id": sid, "credentials": []})
    ck("Wi-Fi removed", ok and r["credentials"] == [], str(r)[:200])
    # people: add with windows (sign-in already on), change them, clear them
    ok, r = await a({"type": "xenia/person_add", "share_id": sid, "name": "Cy", "windows": [week]})
    cy = next((p for p in r["people"] if p["name"] == "Cy"), {}) if ok else {}
    ck("person_add with windows", ok and cy.get("windows") == [week], str(r)[:200])
    ok, r = await a({"type": "xenia/person_windows", "share_id": sid, "person_id": ann["id"], "windows": [night]})
    ck("person_windows changes one person", ok and
       next(p for p in r["people"] if p["id"] == ann["id"])["windows"] == [night], str(r)[:200])
    ok, r = await a({"type": "xenia/person_windows", "share_id": sid, "person_id": ann["id"], "windows": []})
    ck("person_windows back to any time", ok and
       next(p for p in r["people"] if p["id"] == ann["id"])["windows"] == [], str(r)[:200])
    ok, r2 = await a({"type": "xenia/person_windows", "share_id": sid, "person_id": cy.get("id", "x"),
                      "windows": [{"days": ["mon"], "from": "09:00", "to": "09:00"}]})
    ck("a window that ends when it starts: server's sentence", not ok and "another time" in r2.get("message", ""), str(r2))
    # sign-in off while a device still asks for the code: refused with the server's words
    ok, r = await a({"type": "xenia/update", "share_id": sid,
                     "entities": [{"entity_id": "lock.front_door_lock", "access": "control", "confirm": True}]})
    ck("confirm on again", ok, str(r)[:200])
    ok, r2 = await a({"type": "xenia/update", "share_id": sid, "auth": False})
    ck("sign-in off with the code asked again is refused", not ok and "needs sign-in" in r2.get("message", ""), str(r2))
    ok, r2 = await a({"type": "xenia/update", "share_id": sid, "entities": [
        {"entity_id": "light.living_lamp", "access": "control", "clamp": {"humidity": [30, 40]}}]})
    ck("a limit the device can't take: server's sentence", not ok and "can't be limited" in r2.get("message", ""), str(r2))
    await a({"type": "xenia/revoke", "share_id": sid})
    # opens only when: an entity + a state, changed, then cleared
    ok, row = await a({"type": "xenia/create", "label": "Panel opens on", "hours": 1,
                       "entities": [{"entity_id": "lock.front_door_lock", "access": "control"},
                                    {"entity_id": "binary_sensor.front_door", "access": "view"}],
                       "opens_on": {"entity_id": "binary_sensor.front_door", "state": "on"}})
    ck("create with opens_on", ok and row["opens_on"].get("entity_id") == "binary_sensor.front_door" and
       row["opens_on"].get("state") == "on", str(row)[:200])
    if ok:
        ok2, r = await a({"type": "xenia/update", "share_id": row["id"],
                          "opens_on": {"entity_id": "binary_sensor.garden_motion", "state": "off"}})
        ck("update opens_on", ok2 and r["opens_on"]["entity_id"] == "binary_sensor.garden_motion", str(r)[:200])
        ok2, r = await a({"type": "xenia/update", "share_id": row["id"], "opens_on": None})
        ck("opens_on cleared", ok2 and not r["opens_on"], str(r)[:200])
        await a({"type": "xenia/revoke", "share_id": row["id"]})
    ok, r2 = await a({"type": "xenia/create", "label": "x", "hours": 1,
                      "entities": [{"entity_id": "binary_sensor.front_door", "access": "view"}],
                      "opens_on": {"entity_id": "binary_sensor.garden_motion", "state": "on"}})
    ck("opens_on with nothing to control: server's sentence", not ok and "something to control" in r2.get("message", ""),
       str(r2))
    # presence only
    ok, row = await a({"type": "xenia/create", "label": "Panel presence", "no_end": True, "presence": "zone",
                       "entities": [{"entity_id": "person.test_owner", "access": "view"},
                                    {"entity_id": "device_tracker.demo_paulus", "access": "view"}]})
    ck("create presence only", ok and row["presence"] == "zone", str(row)[:200])
    if ok:
        ok2, r = await a({"type": "xenia/update", "share_id": row["id"], "presence": None})
        ck("presence off again", ok2 and not r["presence"], str(r)[:200])
        await a({"type": "xenia/revoke", "share_id": row["id"]})
    ok, r2 = await a({"type": "xenia/create", "label": "x", "hours": 1, "presence": "zone",
                      "entities": [{"entity_id": "light.living_lamp", "access": "view"}]})
    ck("presence with a light: server's sentence", not ok and "people and trackers" in r2.get("message", ""), str(r2))
    # summaries only
    ok, row = await a({"type": "xenia/create", "label": "Panel summaries", "no_end": True,
                       "stats_only": {"every": "hour", "hours": 168},
                       "entities": [{"entity_id": "sensor.outside_temperature", "access": "view"},
                                    {"entity_id": "sensor.living_temperature", "access": "view"}]})
    ck("create summaries of 7 days", ok and row["stats_only"] == {"every": "hour", "hours": 168}, str(row)[:200])
    if ok:
        ok2, r = await a({"type": "xenia/update", "share_id": row["id"], "stats_only": {"every": "hour", "hours": 24}})
        ck("summaries to 24 hours", ok2 and r["stats_only"]["hours"] == 24, str(r)[:200])
        ok2, r = await a({"type": "xenia/update", "share_id": row["id"], "stats_only": None})
        ck("summaries off again", ok2 and not r["stats_only"], str(r)[:200])
        await a({"type": "xenia/revoke", "share_id": row["id"]})
    ok, r2 = await a({"type": "xenia/create", "label": "x", "hours": 1, "stats_only": {"every": "hour", "hours": 24},
                      "entities": [{"entity_id": "sensor.living_temperature", "access": "view"}],
                      "history": {"hours": 24}})
    ck("summaries with history: server's sentence", not ok and "no history" in r2.get("message", ""), str(r2))


async def recover(a, kit: str, pw: str, export: bytes):
    """POST /api/xenia-recover as the panel does: multipart, with the owner's login."""
    form = aiohttp.FormData(default_to_multipart=True)
    form.add_field("kit", kit)
    form.add_field("passphrase", pw)
    form.add_field("why", "lost")
    if export:
        form.add_field("export", export, filename="home.scifx.zip", content_type="application/zip")
    async with a.s.post(f"{a.base}/api/xenia-recover", data=form,
                        headers={"Authorization": f"Bearer {a.tok}"}) as r:
        return r.status, await r.json(content_type=None)


async def recovery(a):
    """The kit and the rollback guard, as the panel's This home card sends them. Never a
    rotation or a recovery that succeeds: those are refused on purpose (wrong passphrase,
    this box already is that home), so the dev home keeps its key."""
    pw = "panel check passphrase"          # a dev home's test kit, not a secret
    ok, r = await a({"type": "xenia/recovery"})
    ck("recovery: kit, paused, restore", ok and {"kit", "paused", "restore"} <= set(r) and "state" in r["kit"], str(r)[:200])
    ok, info = await a({"type": "xenia/info"})
    ck("info carries recovery; share rows carry paused and needs_kit", ok and "recovery" in info and
       all("paused" in x and "needs_kit" in x for x in info["shares"][:20]))
    ok, r = await a({"type": "xenia/kit_make", "passphrase": "short"})
    ck("kit_make with a short passphrase: server's sentence", not ok and "10" in r.get("message", "")
       and "short" not in r.get("message", ""), str(r))
    ok, made = await a({"type": "xenia/kit_make", "passphrase": pw})
    ck("kit_make: file name, kit text, six-letter check word", ok and made["name"] and made["kit"].startswith("{")
       and len(made["check"]) == 6 and made["recovery"]["kit"]["state"] == "made", str(made)[:120])
    if not ok:
        return
    import base64
    import hashlib
    word = base64.b32encode(hashlib.sha256(made["kit"].encode("utf-8")).digest()).decode()[:6].lower()
    ck("the check word is the saved file's (the panel computes it from the file)", word == made["check"])
    ok, r = await a({"type": "xenia/kit_confirm", "check": "aaaaaa"})
    ck("kit_confirm with a wrong word is refused", not ok and "check word" in r.get("message", ""), str(r))
    ok, r = await a({"type": "xenia/kit_confirm", "check": made["check"].upper()})
    ck("kit_confirm: saved", ok and r["kit"]["state"] == "saved" and r["kit"]["saved_at"], str(r)[:200])
    ok, r = await a({"type": "xenia/rotate", "kit": made["kit"], "passphrase": pw + "x", "why": "routine"})
    ck("rotate with a wrong passphrase: refused, key unchanged", not ok and "passphrase" in r.get("message", "").lower(),
       str(r))
    # Recover my home is an upload (POST /api/xenia-recover), as panel.js sends it: an export
    # of a home with history is past what one websocket message carries.
    st, r = await recover(a, made["kit"], pw, b"")
    ck("recover on the box that already is that home: refused", st == 400 and "already is that home" in r.get("say", ""),
       str((st, r)))
    st, r = await recover(a, made["kit"], pw + "x", os.urandom(6 * 1024 * 1024))
    ck("a 6 MB export arrives whole and is answered with a sentence", st == 400 and r.get("say", "").endswith("."),
       str((st, r)))
    ok, r = await a({"type": "xenia/recover", "kit": made["kit"], "passphrase": pw, "why": "lost"})
    ck("the websocket recover command is gone", not ok, str(r))
    ok, r = await a({"type": "xenia/guard_confirm", "share_ids": ["s-nonexistent"]})
    ck("guard_confirm of a share that isn't paused: nothing confirmed", ok and r["confirmed"] == [] and "kit" in r, str(r)[:200])
    ok, row = await a({"type": "xenia/create", "label": "Panel kit lock", "hours": 1,
                       "entities": [{"entity_id": "lock.front_door_lock", "access": "control"}]})
    ck("a lock share with a saved kit doesn't need one", ok and row["needs_kit"] is False and row["paused"] is None,
       str(row)[:200])
    if ok:
        await a({"type": "xenia/revoke", "share_id": row["id"]})


sys.exit(asyncio.run(main()))
