"""End to end, on two real Home Assistants (dev instances A and B on this machine).

    python tools/e2e_xenia.py            # everything except restarts
    python tools/e2e_xenia.py --restart  # also: restart A, shares survive, B reconnects;
                                         #       a share edited on disk is refused

Needs .dev/haA and .dev/haB running (.dev/up.sh) and onboarded (.dev/onboard.py).
Other test homes: XENIA_DEV (the .dev folder), XENIA_HOME_A / XENIA_HOME_B (folder names in it)
and XENIA_PORT_A / XENIA_PORT_B. Nothing here touches a real house.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time

import aiohttp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEV = os.environ.get("XENIA_DEV") or os.path.join(ROOT, ".dev")
HA_A = os.environ.get("XENIA_HOME_A") or "haA"
HA_B = os.environ.get("XENIA_HOME_B") or "haB"
PORT_A = int(os.environ.get("XENIA_PORT_A") or 18123)
PORT_B = int(os.environ.get("XENIA_PORT_B") or 18124)
A = f"http://127.0.0.1:{PORT_A}"
B = f"http://127.0.0.1:{PORT_B}"
results: list[tuple[str, bool, str]] = []


def ck(name: str, cond, detail: str = "") -> bool:
    results.append((name, bool(cond), detail))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + detail))
    return bool(cond)


def creds(d: str) -> dict:
    with open(os.path.join(DEV, d, "dev_creds.json"), encoding="utf-8") as f:
        return json.load(f)


class HA:
    def __init__(self, base: str, token: str, s: aiohttp.ClientSession):
        self.base, self.tok, self.s = base, token, s
        self.ws = None
        self.n = 0

    @property
    def h(self):
        return {"Authorization": f"Bearer {self.tok}"}

    async def connect(self):
        self.ws = await self.s.ws_connect(f"{self.base}/api/websocket")
        await self.ws.receive_json()
        await self.ws.send_json({"type": "auth", "access_token": self.tok})
        r = await self.ws.receive_json()
        assert r["type"] == "auth_ok", r

    async def call(self, typ: str, **kw):
        if self.ws is None or self.ws.closed:
            # Idle longer than the server's heartbeat (a busy machine): connect again.
            await self.connect()
        self.n += 1
        mid = self.n
        try:
            await self.ws.send_json({"id": mid, "type": typ, **kw})
        except (aiohttp.ClientConnectionResetError, ConnectionResetError):
            await self.connect()
            await self.ws.send_json({"id": mid, "type": typ, **kw})
        while True:
            r = await self.ws.receive_json()
            if r.get("id") == mid and r.get("type") == "result":
                if not r["success"]:
                    raise RuntimeError(r["error"])
                return r["result"]

    async def state(self, eid):
        async with self.s.get(f"{self.base}/api/states/{eid}", headers=self.h) as r:
            return await r.json() if r.status == 200 else None

    async def states(self):
        async with self.s.get(f"{self.base}/api/states", headers=self.h) as r:
            return await r.json()

    async def service(self, dom, svc, **data):
        async with self.s.post(f"{self.base}/api/services/{dom}/{svc}", headers=self.h, json=data) as r:
            return r.status

    async def flow(self, handler="xenia"):
        async with self.s.post(f"{self.base}/api/config/config_entries/flow", headers=self.h,
                               json={"handler": handler}) as r:
            return await r.json()

    async def flow_step(self, fid, data):
        async with self.s.post(f"{self.base}/api/config/config_entries/flow/{fid}", headers=self.h,
                               json=data) as r:
            return await r.json()

    async def entries(self):
        async with self.s.get(f"{self.base}/api/config/config_entries/entry?domain=xenia",
                              headers=self.h) as r:
            return await r.json()


async def until(fn, secs=8.0, step=0.25):
    t = time.time()
    last = None
    while time.time() - t < secs:
        last = await fn()
        if last:
            return last
        await asyncio.sleep(step)
    return last


async def ensure_owner(ha: HA):
    """One Xenia entry per home, for sharing and for connections."""
    ents = await ha.entries()
    if any(e.get("title") == "Xenia" for e in ents):
        return True
    f = await ha.flow()
    if f.get("type") == "form":
        f = await ha.flow_step(f["flow_id"], {})
    return f.get("type") == "create_entry"


async def connect(ha: HA, link: str, name=None, code=None):
    """-> (ok, result or error dict)"""
    kw = {"link": link}
    if name:
        kw["name"] = name
    if code:
        kw["code"] = code
    try:
        return True, await ha.call("xenia/connect", **kw)
    except RuntimeError as err:
        return False, err.args[0]


class Holder:
    """A person's phone, as far as the server can tell: no HA login at all."""

    def __init__(self, s, base, sid, secret):
        self.s, self.base, self.sid, self.secret = s, base, sid, secret
        self.session = None
        self.pass_ = None      # from a counted open, like the phone page keeps it

    def hdr(self, secret=None):
        h = {} if secret == "" else {"X-Scifx-Key": secret or self.secret}
        if self.session:
            h["X-Scifx-Session"] = self.session
        if self.pass_:
            h["X-Scifx-Pass"] = self.pass_
        return h

    async def post(self, p, body):
        async with self.s.post(self.url(p), headers=self.hdr(), json=body) as r:
            return r.status, await r.json(content_type=None)

    def url(self, p):
        return f"{self.base}/api/scifx-share/{self.sid}/{p}"

    async def get(self, p, secret=None, **params):
        async with self.s.get(self.url(p), headers=self.hdr(secret), params=params) as r:
            body = await r.json(content_type=None)
            if isinstance(body, dict) and body.get("pass"):
                self.pass_ = body["pass"]
            return r.status, body

    async def act(self, eid, action, data=None, secret=None):
        async with self.s.post(self.url("act"), headers=self.hdr(secret),
                               json={"entity_id": eid, "action": action, "data": data or {}}) as r:
            return r.status, await r.json(content_type=None)


async def main(restart: bool):
    async with aiohttp.ClientSession() as s:
        a = HA(A, creds(HA_A)["token"], s)
        b = HA(B, creds(HA_B)["token"], s)
        await a.connect()
        await b.connect()
        # up.sh calls a home up when its page answers; Home Assistant attaches automation
        # triggers only once its start has finished (measured: B's trigger came
        # ~6 s after the automation existed, and the motion in section 7 was missed).
        for ha in (a, b):
            async def _running(ha=ha):
                async with s.get(f"{ha.base}/api/config", headers=ha.h) as rr:
                    return rr.status == 200 and (await rr.json()).get("state") == "RUNNING"
            if not await until(_running, 180, 1.0):
                print(f"  (note: {ha.base} has not finished starting after 3 minutes)")
        for ha in (a, b):  # a fresh start: drop connections left by an earlier run
            for e in await ha.entries():
                if e.get("title") not in ("Xenia", "Sharing from this home"):
                    async with s.delete(f"{ha.base}/api/config/config_entries/entry/{e['entry_id']}",
                                        headers=ha.h) as rr:
                        await rr.read()
            try:
                for ln in (await ha.call("xenia/info"))["links"]:
                    await ha.call("xenia/disconnect", link_id=ln["link_id"])
            except RuntimeError:
                pass
        async with s.delete(f"{B}/api/config/automation/config/xenia_e2e_motion", headers=b.h) as rr:
            await rr.read()
        if await a.state("binary_sensor.garden_motion"):  # undo section 8 of an earlier run
            await a.call("config/entity_registry/update", entity_id="binary_sensor.garden_motion",
                         new_entity_id="binary_sensor.backyard_motion")
        await a.service("input_boolean", "turn_off", entity_id="input_boolean.backyard_motion")
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.front_locked")
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.garage_closed")
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.kitchen_on")

        print("\n1. Xenia is set up on both homes")
        ck("A owner entry", await ensure_owner(a))
        ck("B owner entry", await ensure_owner(b))
        await asyncio.sleep(1)
        info = await a.call("xenia/info")
        ck("A has a home authority from its key (32 base32 characters)", re.fullmatch(r"[a-z2-7]{32}", info["authority"]), info["authority"])
        ck("A link base is its external url", info["base"] == A, str(info["base"]))
        async with s.get(f"{A}/xenia-static/panel.js") as r:
            ck("panel script served", r.status == 200)
        panels = await a.call("get_panels")
        ck("Xenia panel in sidebar, admin only", panels.get("xenia", {}).get("require_admin") is True)

        print("\n2. Share a real dashboard view with a person")
        dash_cfg = {"title": "Babysitter", "views": [{"title": "Tonight", "path": "tonight", "cards": [
            {"type": "heading", "heading": "Inside"},
            {"type": "tile", "entity": "light.living_lamp"},
            {"type": "entities", "title": "Doors", "entities": ["lock.front_door_lock", "binary_sensor.front_door",
                                                                "cover.garage_door"]},
            {"type": "glance", "entities": ["sensor.living_temperature", "binary_sensor.backyard_motion"]},
            {"type": "markdown", "content": "wifi password is hunter2"},
            {"type": "button", "entity": "scene.movie_night"},
        ]}]}
        try:
            await a.call("lovelace/dashboards/create", url_path="sitter-test", title="Babysitter",
                         mode="storage", require_admin=False, show_in_sidebar=True)
        except RuntimeError:
            pass
        await a.call("lovelace/config/save", url_path="sitter-test", config=dash_cfg)
        dashes = (await a.call("xenia/dashboards"))["dashboards"]
        d = next((x for x in dashes if x["url_path"] == "sitter-test"), None)
        ck("dashboard is listed", d is not None)
        view = d["views"][0]
        ck("view read with its cards", [c["type"] for c in view["cards"]] ==
           ["heading", "tile", "entities", "glance", "button"], str([c["type"] for c in view["cards"]]))
        ck("markdown card skipped", "markdown" in view["skipped"] and "hunter2" not in json.dumps(view))
        access = {"light.living_lamp": "control", "lock.front_door_lock": "control",
                  "binary_sensor.front_door": "view", "cover.garage_door": "view",
                  "sensor.living_temperature": "view", "binary_sensor.backyard_motion": "view",
                  "scene.movie_night": "control"}
        row = await a.call("xenia/create", label="Babysitter tonight", kind="person",
                           entities=[{"entity_id": k, "access": v} for k, v in access.items()],
                           layout=view["cards"], source={"dashboard": "sitter-test", "view": "tonight"},
                           hours=3, max_uses=50)
        link = row["link"]
        ck("link points at this home's page", link.startswith(f"{A}/scifx-share/s-") and "#k=" in link, link[:60])
        sid, secret = link.split("/scifx-share/")[1].split("#k=")
        p = Holder(s, A, sid, secret)

        async with s.get(f"{A}/scifx-share/{sid}") as r:
            html = await r.text()
            ck("phone page served without login", r.status == 200 and "<html" in html.lower())
            ck("page forbids framing (CSP frame-ancestors none)",
               "frame-ancestors 'none'" in r.headers.get("Content-Security-Policy", ""))
            ck("page carries no secret", secret not in html)

        st, hello = await p.get("hello")
        ck("hello answers", st == 200 and hello["label"] == "Babysitter tonight" and hello["home"] == "Home A")
        st, body = await p.get("state", open="1")
        ck("state answers", st == 200)
        got = {e["entity_id"] for e in body["entities"]}
        ck("exactly the shared entities, nothing else", got == set(access), str(got ^ set(access)))
        ck("layout kept the dashboard shape", [c["type"] for c in body["layout"]] ==
           ["heading", "tile", "entities", "glance", "button"])
        ck("no attribute outside the safe list",
           all(set(e["attributes"]) <= {"friendly_name", "unit_of_measurement", "device_class", "state_class",
                                        "icon", "brightness", "color_mode", "supported_color_modes",
                                        "current_position", "code_format", "changed_by_type",
                                        "supported_features"}
               for e in body["entities"]),
           str([sorted(e["attributes"]) for e in body["entities"]]))
        ck("view entities offer no actions",
           all(e["actions"] == [] for e in body["entities"] if e["access"] == "view"))
        ck("open counted", body["opens_left"] == 49, str(body["opens_left"]))

        print("\n3. The person acts")
        st, r = await p.act("light.living_lamp", "turn_on", {"brightness_pct": 50})
        ck("turn on lamp at 50%", st == 200 and r["entity"]["state"] == "on", str(r))
        # A template light renders its new level a moment after the call returns.
        async def _lamp_at_half():
            st_ = await a.state("light.living_lamp")
            return st_ if st_ and abs((st_["attributes"].get("brightness") or 0) - 128) <= 2 else None
        lamp = await until(_lamp_at_half, 4) or await a.state("light.living_lamp")
        ck("lamp really on in A", lamp["state"] == "on")
        ck("brightness passed through", abs((lamp["attributes"].get("brightness") or 0) - 128) <= 2,
           str(lamp["attributes"].get("brightness")))
        st, r = await p.act("cover.garage_door", "open")
        ck("view-only garage refused", st == 403 and r["code"] == "view_only")
        ck("garage still closed", (await a.state("cover.garage_door"))["state"] == "closed")
        st, r = await p.act("light.kitchen_light", "turn_off")
        ck("unshared light refused", st == 403 and r["code"] == "out_of_scope")
        ck("unshared light untouched", (await a.state("light.kitchen_light"))["state"] == "on")
        st, r = await p.act("light.living_lamp", "delete_everything")
        ck("made-up action refused", st == 400 and r["code"] == "bad_action")
        st, r = await p.act("light.living_lamp", "turn_on", {"entity_id": "light.kitchen_light",
                                                            "brightness_pct": 10})
        ck("data cannot redirect to another entity",
           st == 200 and (await a.state("light.kitchen_light"))["state"] == "on")
        st, r = await p.act("lock.front_door_lock", "unlock")
        ck("unlock front door", st == 200 and await until(lambda: _is(a, "lock.front_door_lock", "unlocked"), 4))
        notes = await a.call("persistent_notification/get")
        ck("owner notified of the unlock",
           any("Babysitter tonight" in n.get("message", "") and "unlock" in n.get("message", "")
               for n in notes), str(notes)[:200])
        await p.act("lock.front_door_lock", "lock")
        st, r = await p.act("scene.movie_night", "activate")
        ck("scene runs", st == 200 and (await a.state("input_boolean.porch_light"))["state"] == "on")

        print("\n4. Wrong or missing secrets")
        st, r = await p.get("state", secret="x" * 43)
        ck("wrong secret refused (404)", st == 404 and r["code"] == "bad_secret")
        st, r = await p.get("state", secret="")
        ck("missing secret refused (404)", st == 404)
        st2, r2 = await Holder(s, A, "s-000000000000", secret).get("state")
        ck("unknown share looks the same as a wrong secret", st2 == st and r2["say"] == r["say"])
        async with s.post(p.url("act"), headers={"X-Scifx-Key": "nope"},
                          json={"entity_id": "lock.front_door_lock", "action": "unlock"}) as rr:
            ck("act with wrong secret refused", rr.status == 404)
        ck("door still locked", (await a.state("lock.front_door_lock"))["state"] == "locked")
        async with s.get(f"{A}/api/states", headers={"X-Scifx-Key": secret}) as rr:
            ck("share secret is not a Home Assistant login", rr.status == 401)
        async with s.get(f"{A}/api/scifx-share/{sid}/state", headers={**a.h}) as rr:
            ck("a Home Assistant login is not a share secret", rr.status == 404)

        print("\n5. Live updates reach the person, and only in scope")
        got_events: list = []

        async def follow():
            async with s.get(p.url("events"), headers=p.hdr(),   # with its open pass
                             timeout=aiohttp.ClientTimeout(total=None, sock_read=60)) as r:
                ev = None
                async for raw in r.content:
                    line = raw.decode().strip()
                    if line.startswith("event:"):
                        ev = line[6:].strip()
                    elif line.startswith("data:"):
                        got_events.append((ev, json.loads(line[5:])))
        task = asyncio.create_task(follow())
        await asyncio.sleep(1.0)
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.backyard_motion")
        await a.service("light", "turn_off", entity_id="light.kitchen_light")
        await a.service("input_number", "set_value", entity_id="input_number.living_temp", value=23)
        await until(lambda: asyncio.sleep(0, any(e == "state" and d["entity_id"] == "sensor.living_temperature"
                                                  for e, d in got_events)), 5)
        ck("stream starts with hello", got_events and got_events[0][0] == "hello")
        ck("motion arrives live", any(e == "state" and d["entity_id"] == "binary_sensor.backyard_motion"
                                       and d["state"] == "on" for e, d in got_events))
        ck("temperature arrives live", any(e == "state" and d["entity_id"] == "sensor.living_temperature"
                                            and d["state"] == "23.0" for e, d in got_events),
           str([d.get("state") for e, d in got_events if e == "state"]))
        ck("out-of-scope change never sent", not any(d.get("entity_id") == "light.kitchen_light"
                                                       for e, d in got_events))
        ck("source helpers never sent", not any(str(d.get("entity_id", "")).startswith("input_")
                                                 for e, d in got_events))

        print("\n6. Another home connects and gets its own entities")
        home = await a.call("xenia/create", label="Family link", kind="home", entities=[
            {"entity_id": "binary_sensor.backyard_motion", "access": "view"},
            {"entity_id": "sensor.living_temperature", "access": "view"},
            {"entity_id": "input_boolean.porch_light", "access": "control"},
            {"entity_id": "lock.front_door_lock", "access": "control"},
            {"entity_id": "cover.garage_door", "access": "control"},
            {"entity_id": "light.living_lamp", "access": "view"},
            {"entity_id": "scene.movie_night", "access": "control"}])
        f = await b.flow()
        ck("adding Xenia twice is refused (one entry)", f.get("reason") == "single_instance_allowed", str(f)[:120])
        okc, bad = await connect(b, home["link"].replace("#k=", "#k=x"))
        ck("a wrong secret is refused at connect, like an unknown link", not okc and bad.get("code") == "unknown", str(bad))
        okc, bad = await connect(b, "https://example.invalid/nothing")
        ck("not a link: plain words", not okc and bad.get("code") == "invalid_link" and bad.get("message"))
        okc, res = await connect(b, home["link"], "Home A (family)")
        ck("B connects", okc and res.get("link_id"), str(res)[:200])
        okc, res2 = await connect(b, home["link"], "again")
        ck("connecting the same share twice is refused", not okc and res2.get("code") == "already")
        okc, own = await connect(a, home["link"])
        ck("A cannot connect to itself", not okc and own.get("code") == "own_home", str(own))

        async def b_mirrors():
            return {x["entity_id"]: x for x in await b.states()
                    if x["attributes"].get("shared_from") == "Home A (family)"}
        mir = await until(lambda: _len7(b_mirrors), 15)
        mir = await b_mirrors()
        ck("7 shared items appear in B", len(mir) == 7, str(sorted(mir)))
        by_src = {v["attributes"]["shared_entity"]: k for k, v in mir.items()}
        ck("motion becomes a binary_sensor", by_src.get("binary_sensor.backyard_motion", "").startswith("binary_sensor."))
        ck("temperature becomes a sensor with unit",
           mir.get(by_src.get("sensor.living_temperature"), {}).get("attributes", {}).get("unit_of_measurement") == "°C")
        ck("porch light (control) becomes a switch", by_src.get("input_boolean.porch_light", "").startswith("switch."))
        ck("lock (control) becomes a lock", by_src.get("lock.front_door_lock", "").startswith("lock."))
        ck("garage (control) becomes a cover", by_src.get("cover.garage_door", "").startswith("cover."))
        ck("lamp (view) becomes a binary_sensor", by_src.get("light.living_lamp", "").startswith("binary_sensor."))
        ck("scene (control) becomes a scene", by_src.get("scene.movie_night", "").startswith("scene."))
        scene_a0 = (await a.state("scene.movie_night"))["state"]
        await b.service("scene", "turn_on", entity_id=by_src.get("scene.movie_night"))
        ck("B turns A's scene on", await until(
            lambda: _ok_state(a, "scene.movie_night", lambda v: v != scene_a0), 6))
        temp_b = by_src["sensor.living_temperature"]
        ck("values match A", (await b.state(temp_b))["state"] == "23.0")
        await a.service("input_number", "set_value", entity_id="input_number.living_temp", value=19.5)
        ck("A change reaches B live", await until(lambda: _is(b, temp_b, "19.5"), 6))

        print("\n7. B acts on A, and B automates on A")
        porch_b = by_src["input_boolean.porch_light"]
        await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")
        await until(lambda: _is(b, porch_b, "off"), 5)
        await b.service("switch", "turn_on", entity_id=porch_b)
        ck("B switches A's porch light", await until(lambda: _is(a, "input_boolean.porch_light", "on"), 5))
        lock_b = by_src["lock.front_door_lock"]
        await b.service("lock", "unlock", entity_id=lock_b)
        ck("B unlocks A's door", await until(lambda: _is(a, "lock.front_door_lock", "unlocked"), 5))
        ck("B's lock shows unlocked", await until(lambda: _is(b, lock_b, "unlocked"), 5))
        await b.service("lock", "lock", entity_id=lock_b)
        await until(lambda: _is(a, "lock.front_door_lock", "locked"), 5)
        lamp_b = by_src["light.living_lamp"]
        await a.service("light", "turn_on", entity_id="light.living_lamp")
        await until(lambda: _is(b, lamp_b, "on"), 5)
        async with s.post(f"{B}/api/services/homeassistant/turn_off", headers=b.h,
                          json={"entity_id": lamp_b}) as rr:
            pass
        await asyncio.sleep(1)
        ck("view-only lamp cannot be driven from B", (await a.state("light.living_lamp"))["state"] == "on")
        motion_b = by_src["binary_sensor.backyard_motion"]
        auto = {"id": "xenia_e2e_motion", "alias": "Mom's backyard motion turns on our hallway",
                "triggers": [{"trigger": "state", "entity_id": motion_b, "to": "on"}],
                "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.hallway_light"}}],
                "mode": "single"}
        auto_eid = "automation.mom_s_backyard_motion_turns_on_our_hallway"
        before = (await b.state(auto_eid) or {}).get("last_updated")
        async with s.post(f"{B}/api/config/automation/config/xenia_e2e_motion", headers=b.h, json=auto) as rr:
            ck("automation saved in B", rr.status == 200)
        # Saving reloads the automation in the background, and its trigger is attached
        # only then -- measured up to ~9 s after the save on a fresh home; a
        # motion in that gap is missed. The reloaded automation writes its state anew.
        async def _reloaded():
            st_ = await b.state(auto_eid)
            return bool(st_ and st_.get("last_updated") != before and st_["state"] == "on")
        ck("B's automation is loaded", await until(_reloaded, 20))
        await b.service("input_boolean", "turn_off", entity_id="input_boolean.hallway_light")
        await a.service("input_boolean", "turn_off", entity_id="input_boolean.backyard_motion")
        went_off = await until(lambda: _is(b, motion_b, "off"), 5)
        t0 = time.time()
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.backyard_motion")
        ran = await until(lambda: _is(b, "input_boolean.hallway_light", "on"), 6)
        ck("motion in A runs B's automation", ran,
           f"B's motion went off first: {bool(went_off)}; B's motion now {(await b.state(motion_b) or {}).get('state')}"
           f"; automation {(await b.state(auto_eid) or {}).get('state')}"
           f"; {time.time() - t0:.1f}s")

        print("\n8. A renames a shared entity; B keeps working")
        await a.call("config/entity_registry/update", entity_id="binary_sensor.backyard_motion",
                     new_entity_id="binary_sensor.garden_motion")
        await asyncio.sleep(1)
        info = await a.call("xenia/info")
        hs = next(x for x in info["shares"] if x["label"] == "Family link")
        ck("share follows the rename", any(e["entity_id"] == "binary_sensor.garden_motion" for e in hs["entities"]))
        ck("share still verified after rename", hs["verified"] is True)
        await a.service("input_boolean", "turn_off", entity_id="input_boolean.backyard_motion")
        await asyncio.sleep(1)
        await b.service("input_boolean", "turn_off", entity_id="input_boolean.hallway_light")
        # the stream subscribed before the rename: B reconnects on its own when told; force a fresh read
        ok_off = await until(lambda: _is(b, motion_b, "off"), 40)
        ck("B's same entity still follows A after the rename", ok_off)
        await a.service("input_boolean", "turn_on", entity_id="input_boolean.backyard_motion")
        ck("and B's automation still fires", await until(lambda: _is(b, "input_boolean.hallway_light", "on"), 40))
        mir2 = await b_mirrors()
        ck("no duplicate entity created in B", len(mir2) == 7, str(len(mir2)))

        print("\n9. Turning shares off")
        await a.call("xenia/revoke", share_id=home["id"])
        ck("B's copies go unavailable", await until(lambda: _is(b, temp_b, "unavailable"), 8))
        issues = await b.call("repairs/list_issues")
        ck("B shows a repair notice", any(i["domain"] == "xenia" for i in issues["issues"]))
        await b.service("lock", "unlock", entity_id=lock_b)
        await asyncio.sleep(1)
        ck("revoked: B can no longer unlock", (await a.state("lock.front_door_lock"))["state"] == "locked")
        await a.call("xenia/revoke", share_id=row["id"])
        await asyncio.sleep(0.5)
        ck("person stream told it ended", any(e == "end" for e, _ in got_events))
        task.cancel()
        st, r = await p.get("state")
        ck("revoked person link refused (410)", st == 410 and r["code"] == "revoked")
        st, r = await p.act("light.living_lamp", "turn_off")
        ck("revoked person cannot act", st == 410 and (await a.state("light.living_lamp"))["state"] == "on")
        try:
            await a.call("xenia/delete", share_id=row["id"])
            deleted = row["id"] not in [x["id"] for x in (await a.call("xenia/info"))["shares"]]
        except RuntimeError as err:
            deleted = str(err)
        ck("a turned-off share can be removed", deleted is True, str(deleted))

        print("\n10. Shares that end on their own")
        short = await a.call("xenia/create", label="Two seconds", kind="person",
                             entities=[{"entity_id": "sensor.living_temperature", "access": "view"}],
                             until=time.time() + 2)
        ps = Holder(s, A, *short["link"].split("/scifx-share/")[1].split("#k="))
        st, _ = await ps.get("state")
        ck("open before the end", st == 200)
        await asyncio.sleep(2.5)
        st, r = await ps.get("state")
        ck("closed after the end (410 expired)", st == 410 and r["code"] == "expired")
        once = await a.call("xenia/create", label="Once", kind="person", max_uses=1,
                            entities=[{"entity_id": "sensor.living_temperature", "access": "view"}], hours=1)
        po = Holder(s, A, *once["link"].split("/scifx-share/")[1].split("#k="))
        st1, _ = await po.get("state", open="1")
        st2, r2 = await po.get("state", open="1")
        ck("one-use link opens once", st1 == 200 and st2 == 410 and r2["code"] == "used_up")

        print("\n11. Activity is recorded for the owner")
        led = (await a.call("xenia/ledger", share_id=row["id"], limit=200))["rows"]
        whats = [x["what"] for x in led]
        ck("opens, actions and refusals logged", {"open", "act", "refused", "revoked"} <= set(whats), str(set(whats)))
        ck("the ledger never holds a secret", secret not in json.dumps(led))
        with open(os.path.join(DEV, HA_A, ".storage", "xenia.shares"), encoding="utf-8") as fh:
            ck("shares are signed on disk", all(x.get("signature") for x in json.load(fh)["data"]["shares"]))

        await v03_checks(s, a, b)
        await public_checks(s, a, b)
        await homes_checks(s, a, b)
        await devices_checks(s, a, b)
        await many_checks(s, a, b)
        await hardening_checks(s, a, b)
        await hacs_checks(s, a, b)
        await scifx_checks(s, a, b)
        await home_key_checks(s, a, b)
        await holder_limits_checks(s, a, b)
        await activity_checks(s, a, b)

        if restart:
            await restart_checks(s, a, b, by_src)
        # Last before the lockout: it changes both homes' keys (their names stay the same).
        await rotation_checks(s, a, b)

        print("\n12. Guessing gets an address locked out (last: it locks this machine out for 10 minutes)")
        still = await a.call("xenia/create", label="Still open", no_end=True,
                             entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
        codes = []
        for i in range(12):
            st, r = await Holder(s, A, sid, "guess%d" % i).get("hello")
            codes.append(st)
        ck("after 10 wrong guesses: 429", codes[-1] == 429 and codes[0] == 404, str(codes))
        st, r = await holder_of(s, still).get("hello")
        ck("the people with the link behind the same address still get in", st == 200, str((st, r)))

    ok = sum(1 for _, r, _ in results if r)
    print("\n  %d of %d" % (ok, len(results)))
    return 0 if ok == len(results) else 1


class Stream:
    """A follower of /events, collecting (event, data)."""

    def __init__(self, s, holder: Holder):
        self.got: list = []
        self.task = asyncio.create_task(self._run(s, holder))

    async def _run(self, s, h: Holder):
        async with s.get(h.url("events"), headers=h.hdr(),
                         timeout=aiohttp.ClientTimeout(total=None, sock_read=60)) as r:
            if r.status != 200:
                self.got.append(("http", r.status))
                return
            ev = None
            async for raw in r.content:
                line = raw.decode().strip()
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    self.got.append((ev, json.loads(line[5:])))

    def has(self, ev, **kw):
        return any(e == ev and all(d.get(k) == v for k, v in kw.items()) for e, d in self.got
                   if isinstance(d, dict))


def holder_of(s, row) -> Holder:
    return Holder(s, A, *row["link"].split("/scifx-share/")[1].split("#k="))


async def v03_checks(s, a: HA, b: HA):
    print("\n13. One Xenia entry per home")
    for name, ha in (("A", a), ("B", b)):
        ents = await ha.entries()
        ck(f"{name} has exactly one Xenia entry", [e["title"] for e in ents] == ["Xenia"],
           str([e["title"] for e in ents]))
    devs = await b.call("config/device_registry/list")
    fam = [d for d in devs if d.get("name") == "Home A (family)"]
    hub = (await b.entries())[0]["entry_id"]
    ck("each connection is a device under the one entry",
       len(fam) == 1 and (fam[0].get("config_entries") or [fam[0].get("config_entry_id")]) == [hub],
       str([(d.get("config_entries"), d.get("config_entry_id")) for d in fam]))

    print("\n14. One link: a phone and a home, no end")
    both = await a.call("xenia/create", label="Both ways", entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "input_boolean.porch_light", "access": "control"}])
    ck("made without a kind, it is 'any'", both["kind"] == "any")
    ck("no end unless asked", both["until"] is None)
    hp = holder_of(s, both)
    st, body = await hp.get("state", open="1")
    ck("the link opens on a phone", st == 200 and len(body["entities"]) == 2)
    okc, res = await connect(b, both["link"], "Both ways")
    ck("the same link connects a home", okc, str(res))
    bw_id = res.get("link_id") if okc else None

    async def bw_mirrors():
        return {x["attributes"]["shared_entity"]: x["entity_id"] for x in await b.states()
                if x["attributes"].get("shared_from") == "Both ways"}
    ck("its two items appear in B", await until(lambda: _n(bw_mirrors, 2), 15))

    print("\n15. Edit a share: same link, everyone follows")
    ph_stream = Stream(s, hp)
    await asyncio.sleep(1)
    upd = await a.call("xenia/update", share_id=both["id"], label="Both ways (edited)", entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "input_boolean.porch_light", "access": "control"},
        {"entity_id": "light.living_lamp", "access": "control"}], hours=2)
    ck("same id, same link", upd["id"] == both["id"] and upd["link"] == both["link"])
    ck("edit recorded", upd["edited"] is not None and upd["until"] is not None)
    ck("phone told to read again", await until(lambda: _t(ph_stream.has("changed")), 5))
    st, body = await hp.get("state")
    ck("phone now sees the lamp too", st == 200 and len(body["entities"]) == 3 and
       body["label"] == "Both ways (edited)")
    ck("the new item appears in B by itself", await until(lambda: _n(bw_mirrors, 3), 15))
    mir = await bw_mirrors()
    ck("lamp with control becomes a light in B (0.4)", mir.get("light.living_lamp", "").startswith("light."))
    upd = await a.call("xenia/update", share_id=both["id"], no_end=True)
    ck("edit back to no end", upd["until"] is None)
    rec = (await b.call("xenia/received"))["links"]
    mine = next((x for x in rec if x["link_id"] == bw_id), None)
    ck("received lists it with live status", mine and mine["status"] == "live", str(mine)[:200])
    ck("received label follows the edit", mine and mine["label"] == "Both ways (edited)")
    b_ids = {x["entity_id"] for x in await b.states()}
    card_ents = set()
    for c in (mine or {}).get("cards", []):
        card_ents.update(c.get("entities", []))
        if c.get("entity"):
            card_ents.add(c["entity"])
    ck("received cards use B's own entities", card_ents and card_ents <= b_ids, str(card_ents))
    ck("received cards are Home Assistant card types",
       all(c["type"] in ("tile", "entities", "glance", "heading") for c in (mine or {}).get("cards", [])))
    ph_stream.task.cancel()

    print("\n16. Sign-in: named people, each with a code")
    sec = await a.call("xenia/create", label="Sitter with sign-in", auth=True,
                       people=[{"name": "Riley"}, {"name": "Jordan's house", "code": "4242-4242"}],
                       entities=[{"entity_id": "lock.front_door_lock", "access": "control"},
                                 {"entity_id": "sensor.living_temperature", "access": "view"}])
    riley = next(x for x in sec["people"] if x["name"] == "Riley")
    ck("owner sees each person's code", len(riley["code"]) == 8 and
       any(x["code"] == "42424242" for x in sec["people"]))
    hs = holder_of(s, sec)
    st, hello = await hs.get("hello")
    ck("hello says sign-in is needed", st == 200 and hello["auth"] is True and hello["signed_in_as"] is None)
    st, r = await hs.get("state", open="1")
    ck("no session: 401 sign_in", st == 401 and r["code"] == "sign_in")
    st, r = await hs.act("lock.front_door_lock", "unlock")
    ck("no session: cannot act", st == 401 and (await a.state("lock.front_door_lock"))["state"] == "locked")
    st, r = await hs.post("signin", {"code": "11111111"})
    ck("wrong code refused", st == 403 and r["code"] == "bad_code")
    st, r = await hs.post("signin", {"code": riley["code"][:4] + " " + riley["code"][4:]})
    ck("right code signs in", st == 200 and r["name"] == "Riley" and r["session"])
    hs.session = r.get("session")
    st, hello = await hs.get("hello")
    ck("hello knows who", hello.get("signed_in_as") == "Riley")
    st, body = await hs.get("state", open="1")
    ck("signed in: state opens", st == 200 and body.get("signed_in_as") == "Riley")
    m_stream = Stream(s, hs)
    await asyncio.sleep(1)
    st, r = await hs.act("lock.front_door_lock", "unlock")
    ck("Riley unlocks", st == 200 and (await a.state("lock.front_door_lock"))["state"] == "unlocked")
    await hs.act("lock.front_door_lock", "lock")
    notes = await a.call("persistent_notification/get")
    ck("owner's notice names Riley", any("Riley" in n.get("message", "") for n in notes))
    led = (await a.call("xenia/ledger", share_id=sec["id"], limit=50))["rows"]
    ck("ledger: who did it", any(x["what"] == "act" and x.get("who") == "Riley" and x.get("action") == "unlock"
                                 for x in led), str(led[:3]))
    ck("ledger never holds a code or session", riley["code"] not in json.dumps(led) and
       hs.session not in json.dumps(led))
    async def logbook_riley():
        async with s.get(f"{A}/api/logbook", headers=a.h,
                         params={"entity": "lock.front_door_lock"}) as rr:
            lb = await rr.json() if rr.status == 200 else []
        return any(x.get("context_name") == "Riley" and x.get("state") == "unlocked" for x in lb)
    ck("Home Assistant's logbook: the lock was unlocked by Riley", await until(logbook_riley, 8))

    okc, err = await connect(b, sec["link"], "Mom with code")
    ck("home without a code: asked for one", not okc and err.get("code") == "need_code", str(err))
    okc, err = await connect(b, sec["link"], "Mom with code", "0000")
    ck("home with a wrong code refused", not okc and err.get("code") == "bad_code", str(err))
    okc, res = await connect(b, sec["link"], "Mom with code", "4242 4242")
    ck("home with its code connects", okc, str(res))
    mom_id = res.get("link_id") if okc else None

    async def mom_lock():
        return next((x["entity_id"] for x in await b.states()
                     if x["attributes"].get("shared_from") == "Mom with code"
                     and x["entity_id"].startswith("lock.")), None)
    lock_b = await until(mom_lock, 15)
    ck("its lock appears in B", lock_b)
    if lock_b:
        await until(lambda: _is(b, lock_b, "locked"), 5)
        await b.service("lock", "unlock", entity_id=lock_b)
        ck("B unlocks through its sign-in", await until(lambda: _is(a, "lock.front_door_lock", "unlocked"), 6))
        await b.service("lock", "lock", entity_id=lock_b)
        await until(lambda: _is(a, "lock.front_door_lock", "locked"), 6)
        led = (await a.call("xenia/ledger", share_id=sec["id"], limit=50))["rows"]
        hit = next((x for x in led if x["what"] == "act" and x.get("who") == "Jordan's house"), None)
        ck("ledger: the home's person, and who pressed it there", hit and hit.get("by"),
           str([(x["what"], x.get("who"), x.get("by"), x.get("action")) for x in led[:6]]))
    info = await b.call("xenia/info")
    ck("B shows it is signed in as Jordan's house",
       any(x["link_id"] == mom_id and x["signed_in_as"] == "Jordan's house" for x in info["links"]))

    row = await a.call("xenia/person_remove", share_id=sec["id"], person_id=riley["id"])
    ck("Riley removed", any(x["name"] == "Riley" and x["removed"] for x in row["people"]))
    ck("Riley's open page told at once", await until(lambda: _t(m_stream.has("end", code="signed_out")), 5),
       str(m_stream.got[-2:]))
    st, r = await hs.get("state")
    ck("Riley's session is over", st == 401 and r["code"] == "signed_out", str((st, r)))
    st, r = await hs.post("signin", {"code": riley["code"]})
    ck("Riley's code no longer works", st == 403)
    ck("the home keeps working", lock_b and (await b.state(lock_b))["state"] == "locked")
    row = await a.call("xenia/person_add", share_id=sec["id"], name="Sam", code="sam-2026")
    ck("person added later with own code", any(x["name"] == "Sam" and x["code"] == "sam2026" for x in row["people"]))
    try:
        await a.call("xenia/person_add", share_id=sec["id"], name="Copy", code="SAM 2026")
        dup = False
    except RuntimeError:
        dup = True
    ck("a code already in use is refused", dup)
    mom = next(x for x in row["people"] if x["name"] == "Jordan's house")
    await a.call("xenia/person_remove", share_id=sec["id"], person_id=mom["id"])
    ck("removing the home's person ends B's connection",
       await until(lambda: _status(b, mom_id, "signed_out"), 10))
    issues = await b.call("repairs/list_issues")
    ck("B gets a notice about it", any(i["domain"] == "xenia" and mom_id in i["issue_id"] for i in issues["issues"]))
    upd = await a.call("xenia/update", share_id=sec["id"], auth=False)
    hs.session = None
    st, _ = await hs.get("state")
    ck("sign-in turned off: the link alone opens it again", upd["auth"] is False and st == 200)
    m_stream.task.cancel()

    print("\n17. Disconnect")
    for lid in (bw_id, mom_id):
        if lid:
            await b.call("xenia/disconnect", link_id=lid)
    gone = await until(lambda: _gone(b, ("Both ways", "Mom with code")), 8)
    ck("its devices leave B", gone)
    info = await b.call("xenia/info")
    ck("and it is no longer listed", not any(x["link_id"] in (bw_id, mom_id) for x in info["links"]))
    ck("its notice is cleared", not any(mom_id and mom_id in i["issue_id"]
                                        for i in (await b.call("repairs/list_issues"))["issues"]))
    await a.call("xenia/revoke", share_id=both["id"])
    await a.call("xenia/revoke", share_id=sec["id"])


async def public_checks(s, a: HA, b: HA):
    print("\n18. Public link: see-only, no sign-in, limits")
    temp = {"entity_id": "sensor.living_temperature", "access": "view"}
    porch = {"entity_id": "input_boolean.porch_light", "access": "control"}
    pub = await a.call("xenia/create", label="Public temp", entities=[temp, porch], public=True,
                       no_end=True)
    ck("public share is made", pub["public"] is True and pub["auth"] is False)
    ck("control is turned into see-only", all(e["access"] == "view" for e in pub["entities"]))
    ck("public limits filled in", pub["limits"] == {"every": 30, "watchers": 50, "per_minute": 20,
                                                    "quiet": True}, str(pub["limits"]))
    hp = holder_of(s, pub)
    st, body = await hp.get("hello")
    ck("hello says public and its pace", st == 200 and body["public"] is True and body["every"] == 30)
    st, body = await hp.act("input_boolean.porch_light", "toggle")
    ck("public link cannot control", st == 403 and body["code"] == "view_only", str((st, body)))
    try:
        await a.call("xenia/person_add", share_id=pub["id"], name="Nope")
        ck("no people on a public link", False)
    except RuntimeError as err:
        ck("no people on a public link", "public" in err.args[0].get("message", ""))
    try:
        await a.call("xenia/update", share_id=pub["id"], entities=[porch])
        ck("edit adding control is refused", False)
    except RuntimeError:
        ck("edit adding control is refused", True)
    info = await a.call("xenia/info")
    row = next(x for x in info["shares"] if x["id"] == pub["id"])
    ck("a refused edit leaves the share as it was", row["verified"] and len(row["entities"]) == 2
       and row["label"] == "Public temp")
    for _ in range(3):
        await hp.get("state", open="1")
    led = (await a.call("xenia/ledger", share_id=pub["id"], limit=50))["rows"]
    ck("quiet: opens are counted, not a line each", not any(x["what"] == "open" for x in led),
       str([x["what"] for x in led]))

    print("\n19. Limits on any share")
    lim = await a.call("xenia/create", label="Paced", entities=[temp], no_end=True,
                       limits={"every": 5, "watchers": 2, "per_minute": 30})
    ck("limits saved on an ordinary share", lim["limits"] == {"every": 5, "watchers": 2, "per_minute": 30}
       and lim["public"] is False)
    hl = holder_of(s, lim)
    s1, s2 = Stream(s, hl), Stream(s, hl)
    await asyncio.sleep(1.5)
    s3 = Stream(s, hl)
    await asyncio.sleep(1.5)
    ck("watchers cap: the third is refused", ("http", 503) in s3.got, str(s3.got[:2]))
    row = next(x for x in (await a.call("xenia/info"))["shares"] if x["id"] == lim["id"])
    ck("the panel sees two watching", row["watching"] == 2, str(row["watching"]))
    for v in (21, 22, 23):
        await a.service("input_number", "set_value", entity_id="input_number.living_temp", value=v)
        await asyncio.sleep(0.3)
    await asyncio.sleep(1.5)
    early = [d["state"] for e, d in s1.got if e == "state"]
    await asyncio.sleep(5)
    late = [d["state"] for e, d in s1.got if e == "state"]
    ck("paced: the first change goes at once", early[:1] == ["21.0"], str(early))
    ck("paced: changes in between are folded into one", late == ["21.0", "23.0"], str(late))
    s2.task.cancel()
    await asyncio.sleep(1.5)
    s4 = Stream(s, hl)
    await asyncio.sleep(1.5)
    ck("a place frees up when one leaves", not any(e == "http" for e, _ in s4.got), str(s4.got[:1]))
    for t in (s1, s3, s4):
        t.task.cancel()
    upd = await a.call("xenia/update", share_id=lim["id"], limits={"per_minute": 5})
    ck("limits edited in place", upd["limits"] == {"per_minute": 5}, str(upd["limits"]))
    rate = await a.call("xenia/create", label="Rate", entities=[temp], limits={"per_minute": 5})
    hr = holder_of(s, rate)
    codes = []
    for _ in range(7):
        st, body = await hr.get("hello")
        codes.append(body.get("code") if st != 200 else 200)
    ck("per-minute cap: 5 answered, then slowed down", codes == [200] * 5 + ["slow_down"] * 2, str(codes))
    late_codes = []
    for _ in range(4):
        st, body = await hl.get("hello")
        late_codes.append(body.get("code") if st != 200 else 200)
    ck("an edited cap applies at once (earlier calls this minute count)", "slow_down" in late_codes,
       str(late_codes))
    await a.call("xenia/revoke", share_id=rate["id"])
    other = holder_of(s, pub)
    st, _ = await other.get("hello")
    ck("other shares from the same address unaffected", st == 200)
    try:
        await a.call("xenia/update", share_id=lim["id"], limits={"every": 7})
        ck("a bad pace is refused in words", False)
    except RuntimeError as err:
        ck("a bad pace is refused in words", "every" in err.args[0].get("message", "") or
           "live" in err.args[0].get("message", ""), str(err.args[0]))

    print("\n20. A public link connects a home too")
    okc, res = await connect(b, pub["link"], "Public temp")
    ck("B connects to the public link", okc, str(res))

    async def mirrors():
        return [x for x in await b.states() if x["attributes"].get("shared_from") == "Public temp"]
    got = await until(lambda: _n(mirrors, 2), 15)
    ck("and sees both, see-only", got and all(not x["entity_id"].startswith(("switch.", "lock."))
                                             for x in await mirrors()))
    if okc:
        await b.call("xenia/disconnect", link_id=res["link_id"])
    for sh in (pub, lim):
        await a.call("xenia/revoke", share_id=sh["id"])


async def homes_checks(s, a: HA, b: HA):
    print("\n21. Home to home: the real dashboard, real device types, and it follows edits")
    for eid, svc in (("input_boolean.lamp_on", "turn_off"), ("input_boolean.fan_on", "turn_off"),
                     ("input_boolean.kitchen_on", "turn_on")):
        await a.service("input_boolean", svc, entity_id=eid)
    await a.service("input_select", "select_option", entity_id="input_select.house_mode", option="Home")
    await a.service("climate", "set_temperature", entity_id="climate.living_thermostat", temperature=21)
    view = {"title": "Living", "path": "living", "type": "sections", "max_columns": 2, "sections": [
        {"type": "grid", "cards": [
            {"type": "heading", "heading": "Comfort"},
            {"type": "thermostat", "entity": "climate.living_thermostat",
             "features": [{"type": "climate-hvac-modes", "hvac_modes": ["heat", "off"]}]},
            {"type": "tile", "entity": "light.living_lamp", "features": [{"type": "light-brightness"}],
             "tap_action": {"action": "perform-action", "perform_action": "lock.unlock",
                            "target": {"entity_id": "lock.front_door_lock"}}},
            {"type": "tile", "entity": "fan.attic_fan"},
            {"type": "entities", "entities": ["input_select.house_mode", "light.kitchen_light"]},
            {"type": "markdown", "content": "alarm code 4321"},
        ]},
        {"type": "grid", "cards": [{"type": "heading", "heading": "Kitchen"},
                                   {"type": "tile", "entity": "light.kitchen_light"}]},
    ]}
    try:
        await a.call("lovelace/dashboards/create", url_path="living-test", title="Living",
                     mode="storage", require_admin=False, show_in_sidebar=False)
    except RuntimeError:
        pass
    await a.call("lovelace/config/save", url_path="living-test", config={"views": [view]})
    shared = {"climate.living_thermostat": "control", "light.living_lamp": "control",
              "fan.attic_fan": "control", "input_select.house_mode": "control",
              "sensor.living_temperature": "view"}
    row = await a.call("xenia/create", label="Living room", no_end=True,
                       entities=[{"entity_id": k, "access": v} for k, v in shared.items()],
                       source={"dashboard": "living-test", "view": "living"})
    ck("the share follows its view", row["follows"] is True, str(row.get("follows")))
    ck("the owner is told what is on the view but not shared", row["unshared"] == ["light.kitchen_light"],
       str(row.get("unshared")))

    hp = holder_of(s, row)
    st, body = await hp.get("state")
    v = body.get("view") or {}
    txt = json.dumps(v)
    ck("another home is sent the real view", st == 200 and v.get("type") == "sections"
       and v.get("max_columns") == 2, str(v)[:200])
    ck("with the real cards and their settings",
       [c["type"] for c in v["sections"][0]["cards"]] == ["heading", "thermostat", "tile", "tile", "entities"]
       and v["sections"][0]["cards"][1]["features"][0]["hvac_modes"] == ["heat", "off"], txt[:300])
    ck("nothing unshared, no text, no actions", all(x not in txt for x in (
        "kitchen", "4321", "markdown", "lock.", "perform", "Kitchen")), txt)
    ck("the phone still gets its simple layout", any(c["type"] == "heading" for c in body["layout"]))
    ck("hello tells the temperature unit", body.get("temp_unit") == "°C", str(body.get("temp_unit")))

    okc, res = await connect(b, row["link"], name="Living at A")
    ck("B connects", okc, str(res))
    if not okc:
        return
    lid = res["link_id"]

    async def mirrors():
        return {x["attributes"]["shared_entity"]: x for x in await b.states()
                if x["attributes"].get("shared_from") == "Living at A"}
    await until(lambda: _n(mirrors, 5), 15)
    m = await mirrors()
    dom = {k: v["entity_id"].split(".")[0] for k, v in m.items()}
    ck("thermostat arrives as a thermostat", dom.get("climate.living_thermostat") == "climate", str(dom))
    ck("lamp arrives as a light, with brightness", dom.get("light.living_lamp") == "light" and
       "brightness" in m["light.living_lamp"]["attributes"].get("supported_color_modes", []), str(m.get("light.living_lamp")))
    ck("fan arrives as a fan", dom.get("fan.attic_fan") == "fan")
    ck("choice arrives as a select with its options", dom.get("input_select.house_mode") == "select" and
       m["input_select.house_mode"]["attributes"].get("options") == ["Home", "Away", "Night"])
    ck("see-only temperature stays a sensor", dom.get("sensor.living_temperature") == "sensor")
    th = m["climate.living_thermostat"]
    ck("thermostat shows A's readings", th["attributes"].get("temperature") == 21 and
       "heat" in th["attributes"].get("hvac_modes", []), str(th["attributes"]))

    print("\n22. Using them from B, as normal devices")
    lamp_b = m["light.living_lamp"]["entity_id"]
    await b.service("light", "turn_on", entity_id=lamp_b, brightness=128)
    ck("B dims A's lamp", await until(lambda: _is(a, "input_boolean.lamp_on", "on"), 8))
    lvl = await a.state("input_number.lamp_level")
    ck("to about half", lvl and abs(float(lvl["state"]) - 128) <= 3, str(lvl and lvl["state"]))
    await b.service("climate", "set_temperature", entity_id=m["climate.living_thermostat"]["entity_id"],
                    temperature=23)

    async def target23():
        x = await a.state("climate.living_thermostat")
        return x and x["attributes"].get("temperature") == 23
    ck("B sets A's thermostat", await until(target23, 8))
    await b.service("fan", "set_percentage", entity_id=m["fan.attic_fan"]["entity_id"], percentage=80)
    ck("B sets A's fan speed", await until(lambda: _is(a, "input_number.fan_speed", "80.0"), 8))
    await b.service("select", "select_option", entity_id=m["input_select.house_mode"]["entity_id"],
                    option="Night")
    ck("B picks A's house mode", await until(lambda: _is(a, "input_select.house_mode", "Night"), 8))

    print("\n23. B's dashboard: A's view on B's own devices")
    rec = next(x for x in (await b.call("xenia/received"))["links"] if x["link_id"] == lid)
    rv = rec.get("view") or {}
    rtxt = json.dumps(rv)
    mine = {v["entity_id"] for v in m.values()}
    ck("B gets the view with its own device ids", rv.get("type") == "sections"
       and lamp_b in rtxt and "light.living_lamp" not in rtxt, rtxt[:300])
    import re as _re
    ids = set(_re.findall(r'"([a-z_]+\.[a-z0-9_]+)"', rtxt))
    ck("only devices B has from this share", ids <= mine, str(ids - mine))
    async with s.get(f"{B}/xenia-static/strategy.js") as r:
        js = await r.text()
        ck("the Shared with me dashboard script is served", r.status == 200 and
           "ll-strategy-dashboard-xenia-received" in js)
    try:
        await b.call("lovelace/dashboards/create", url_path="xenia-received", title="Shared with me",
                     mode="storage", require_admin=False, show_in_sidebar=True, icon="mdi:home-group")
    except RuntimeError:
        pass
    await b.call("lovelace/config/save", url_path="xenia-received",
                 config={"strategy": {"type": "custom:xenia-received"}})
    got = await b.call("lovelace/config", url_path="xenia-received")
    ck("the dashboard is made with Home Assistant's own commands",
       got.get("strategy", {}).get("type") == "custom:xenia-received" and "xenia-received" in await b.call("get_panels"))

    print("\n24. Editing A's dashboard reaches B, access does not")
    st_b = Stream(s, hp)
    await asyncio.sleep(1)
    view["sections"][0]["cards"][0] = {"type": "heading", "heading": "Warm and cosy"}
    view["sections"][0]["cards"].append({"type": "tile", "entity": "lock.front_door_lock"})
    await a.call("lovelace/config/save", url_path="living-test", config={"views": [view]})
    ck("open pages are told to read again", await until(lambda: _t(st_b.has("changed")), 5))
    st_b.task.cancel()

    async def b_sees_edit():
        r = next(x for x in (await b.call("xenia/received"))["links"] if x["link_id"] == lid)
        return "Warm and cosy" in json.dumps(r.get("view"))
    ck("B shows the new heading by itself", await until(b_sees_edit, 10))
    r = next(x for x in (await b.call("xenia/received"))["links"] if x["link_id"] == lid)
    ck("the lock added to the view is not shared by that", "lock" not in json.dumps(r.get("view")))
    info = next(x for x in (await a.call("xenia/info"))["shares"] if x["id"] == row["id"])
    ck("the owner sees the lock under not shared yet",
       info["unshared"] == ["light.kitchen_light", "lock.front_door_lock"], str(info["unshared"]))
    st, body = await hp.act("lock.front_door_lock", "unlock")
    ck("and it cannot be used through the share", st == 403 and body["code"] == "out_of_scope", str(body))

    dashes = await a.call("lovelace/dashboards/list")
    did = next((d["id"] for d in dashes if d["url_path"] == "living-test"), None)
    if did:
        await a.call("lovelace/dashboards/delete", dashboard_id=did)
    st, body = await hp.get("state")
    ck("dashboard deleted: the share keeps working, on its saved layout",
       st == 200 and "view" not in body and len(body["entities"]) == 5, str(body)[:200])
    await b.call("xenia/disconnect", link_id=lid)
    await a.call("xenia/revoke", share_id=row["id"])


async def devices_checks(s, a: HA, b: HA):
    print("\n25. Colour lights, locks with a code, full thermostats: as in Home Assistant")
    await a.service("light", "turn_off", entity_id="light.desk_strip")
    await a.service("climate", "set_hvac_mode", entity_id="climate.office_thermostat", hvac_mode="heat")
    await a.service("lock", "lock", entity_id="lock.side_door", code="1234")
    t0 = time.time()
    row = await a.call("xenia/create", label="Office", no_end=True, history={"hours": 24}, entities=[
        {"entity_id": "light.desk_strip", "access": "control"},
        {"entity_id": "lock.side_door", "access": "control"},
        {"entity_id": "climate.office_thermostat", "access": "control"},
        {"entity_id": "sensor.living_temperature", "access": "view"}])
    ck("history setting stored", row["history"] == {"hours": 24}, str(row.get("history")))
    okc, res = await connect(b, row["link"], name="Office at A")
    ck("B connects", okc, str(res))
    if not okc:
        return
    lid = res["link_id"]

    async def mirrors():
        return {x["attributes"]["shared_entity"]: x for x in await b.states()
                if x["attributes"].get("shared_from") == "Office at A"}
    await until(lambda: _n(mirrors, 4), 15)
    m = await mirrors()
    strip, door, th = (m.get(k, {}).get("entity_id") for k in
                       ("light.desk_strip", "lock.side_door", "climate.office_thermostat"))
    sa = m.get("light.desk_strip", {}).get("attributes", {})
    ck("colour light offers colour and white", set(sa.get("supported_color_modes", [])) == {"hs", "color_temp"}, str(sa))
    ck("with the white range of the light over there",
       sa.get("min_color_temp_kelvin") == 2200 and sa.get("max_color_temp_kelvin") == 6500, str(sa))
    await b.service("light", "turn_on", entity_id=strip, rgb_color=[0, 0, 255], brightness=255)

    async def blue():
        x = await a.state("light.desk_strip")
        return x and x["state"] == "on" and tuple(x["attributes"].get("rgb_color") or ()) == (0, 0, 255)
    ck("B turns A's strip blue", await until(blue, 8))

    async def b_blue():
        x = await b.state(strip)
        hs = x and x["attributes"].get("hs_color")
        return bool(hs) and round(hs[0]) == 240 and x["attributes"].get("color_mode") == "hs"
    ck("B's copy shows blue", await until(b_blue, 8))
    await b.service("light", "turn_on", entity_id=strip, color_temp_kelvin=2700)

    async def warm():
        x = await a.state("light.desk_strip")
        return x and x["attributes"].get("color_mode") == "color_temp" and x["attributes"].get("color_temp_kelvin") == 2700
    ck("B sets warm white in kelvin", await until(warm, 8))

    da = m.get("lock.side_door", {}).get("attributes", {})
    ck("lock copy asks for a code like the lock", da.get("code_format") == r"^\d{4}$", str(da))
    ck("and can open the door", (da.get("supported_features") or 0) & 1 == 1, str(da))
    st = await b.service("lock", "unlock", entity_id=door, code="0000")
    ck("a wrong code is refused by the lock over there", st >= 400 and await _is(a, "lock.side_door", "locked"),
       str(st))
    await b.service("lock", "open", entity_id=door, code="1234")
    ck("the right code opens it", await until(lambda: _is(a, "lock.side_door", "open"), 8))
    ck("B's copy shows open", await until(lambda: _is(b, door, "open"), 8))
    await b.service("lock", "lock", entity_id=door, code="1234")
    ck("and locks it again", await until(lambda: _is(a, "lock.side_door", "locked"), 8))

    ta = m.get("climate.office_thermostat", {}).get("attributes", {})
    ck("thermostat copy has presets, fan and swing", ta.get("preset_modes") == ["home", "away", "eco"]
       and ta.get("fan_modes") == ["auto", "low", "high"] and ta.get("swing_modes") == ["off", "vertical"], str(ta))
    for svc, data, attr, want in (("set_preset_mode", {"preset_mode": "eco"}, "preset_mode", "eco"),
                                  ("set_fan_mode", {"fan_mode": "high"}, "fan_mode", "high"),
                                  ("set_swing_mode", {"swing_mode": "vertical"}, "swing_mode", "vertical"),
                                  ("set_humidity", {"humidity": 40}, "humidity", 40)):
        await b.service("climate", svc, entity_id=th, **data)

        async def got(attr=attr, want=want):
            x = await a.state("climate.office_thermostat")
            return x and x["attributes"].get(attr) == want
        ck(f"B: {svc}", await until(got, 8))
    await b.service("climate", "set_hvac_mode", entity_id=th, hvac_mode="heat_cool")
    ck("B: heat and cool", await until(lambda: _is(a, "climate.office_thermostat", "heat_cool"), 8))

    async def range_ok():
        x = await b.state(th)
        return x and x["attributes"].get("target_temp_low") is not None
    ck("B's copy switches to a range", await until(range_ok, 8))
    await b.service("climate", "set_temperature", entity_id=th, target_temp_low=18, target_temp_high=25)

    async def rng():
        x = await a.state("climate.office_thermostat")
        return x and x["attributes"].get("target_temp_low") == 18 and x["attributes"].get("target_temp_high") == 25
    ck("B sets the range", await until(rng, 8))
    await b.service("climate", "turn_off", entity_id=th)
    ck("B turns it off", await until(lambda: _is(a, "climate.office_thermostat", "off"), 8))
    await b.service("climate", "turn_on", entity_id=th)
    ck("and on again", await until(lambda: _is(b, th, "heat_cool"), 8))

    print("\n26. History: only the shared devices, only the shared period")
    hp = holder_of(s, row)

    async def strip_on():   # the recorder writes to disk every few seconds
        st, body = await hp.get("history", entity="light.desk_strip")
        return st == 200 and "on" in [p["s"] for p in body["series"][0]["points"]]
    await until(strip_on, 20, 2.5)
    st, body = await hp.get("hello")
    ck("hello tells the history window", st == 200 and body.get("history", {}).get("rolling_hours") == 24,
       str(body.get("history")))
    st, body = await hp.get("history", entity="light.desk_strip")
    pts = body.get("series", [{}])[0].get("points", []) if st == 200 else []
    ck("the strip's history has the changes made from B", st == 200 and [p["s"] for p in pts].count("on") >= 1
       and len(pts) >= 2, str(body)[:300])
    st, tb = await hp.get("history", entity="climate.office_thermostat")
    tp = tb.get("series", [{}])[0].get("points", []) if st == 200 else []
    ck("a thermostat's readings over time, nothing else", any("current_temperature" in (p.get("a") or {}) for p in tp)
       and not any("friendly_name" in (p.get("a") or {}) or "hvac_modes" in (p.get("a") or {}) for p in tp),
       str(tp[-1:]))
    st, body = await hp.get("history", entity="light.kitchen_light")
    ck("a device not in the share: refused", st == 403 and body["code"] == "out_of_scope", str(body))
    st, body = await hp.get("history", start=str(t0 - 10 * 86400), end=str(t0 - 9 * 86400))
    ck("a period outside the window: refused", st == 400 and body["code"] == "history_window", str(body))
    st, body = await hp.get("history", start=str(t0 - 40 * 86400))
    ck("asking further back is cut to 24 hours", st == 200 and body["cut"] is True and
       abs(body["from"] - (body["to"] - 86400)) < 5, str(body)[:200])
    ck("all shared devices when none is named", st == 200 and len(body["series"]) == 4)

    async def th_modes():
        r = await b.call("xenia/history", link_id=lid, entity_id=th)
        return {"heat", "heat_cool", "off"} <= {p["s"] for p in r["series"][0]["points"]}
    await until(th_modes, 20, 2.5)
    rh = await b.call("xenia/history", link_id=lid, entity_id=th)
    ser = rh["series"][0]
    ck("B reads it on its own ids", ser["entity_id"] == th and len(rh["series"]) == 1)
    ck("with the thermostat's modes over time", {"heat", "heat_cool", "off"} <= {p["s"] for p in ser["points"]},
       str([p["s"] for p in ser["points"]]))
    try:
        await b.call("xenia/history", link_id=lid, entity_id="light.kitchen_light")
        ck("B cannot ask for something not shared", False)
    except RuntimeError as err:
        ck("B cannot ask for something not shared", err.args[0].get("code") == "out_of_scope", str(err))

    upd = await a.call("xenia/update", share_id=row["id"], history={})
    ck("history turned off", upd["history"] == {})
    st, body = await hp.get("history")
    ck("then refused", st == 403 and body["code"] == "no_history", str(body))
    upd = await a.call("xenia/update", share_id=row["id"],
                       history={"from": t0 - 2, "to": t0})
    st, body = await hp.get("history", entity="light.desk_strip")
    pts = body.get("series", [{}])[0].get("points", []) if st == 200 else []
    ck("a set period shows only that period", st == 200 and body["to"] <= t0 + 0.01 and
       all(p["t"] <= t0 + 0.01 for p in pts) and [p["s"] for p in pts][-1:] == ["off"], str(body)[:300])
    try:
        await a.call("xenia/update", share_id=row["id"], history={"hours": 5})
        ck("an odd history choice is refused in words", False)
    except RuntimeError as err:
        ck("an odd history choice is refused in words", "1 hour" in err.args[0].get("message", ""), str(err))
    led = (await a.call("xenia/ledger", share_id=row["id"], limit=100))["rows"]
    ck("history reads are logged", any(x["what"] == "history" for x in led))
    await b.call("xenia/disconnect", link_id=lid)
    await a.call("xenia/revoke", share_id=row["id"])


async def many_checks(s, a: HA, b: HA):
    print("\n27. Two shares into one home, one back the other way, and cards a home does not have")
    view = {"title": "Garden", "path": "garden", "cards": [
        {"type": "tile", "entity": "sensor.living_temperature"},
        {"type": "custom:xenia-test-gauge", "entity": "sensor.living_temperature", "name": "Garden temp"},
        {"type": "custom:mushroom-light-card", "entity": "light.living_lamp", "show_brightness_control": True},
        {"type": "tile", "entity": "binary_sensor.front_door"}]}
    try:
        await a.call("lovelace/dashboards/create", url_path="garden-test", title="Garden",
                     mode="storage", require_admin=False, show_in_sidebar=False)
    except RuntimeError:
        pass
    await a.call("lovelace/config/save", url_path="garden-test", config={"views": [view]})
    garden = await a.call("xenia/create", label="Garden", no_end=True, entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "binary_sensor.front_door", "access": "view"},
        {"entity_id": "light.living_lamp", "access": "control"}],
        source={"dashboard": "garden-test", "view": "garden"})
    evening = await a.call("xenia/create", label="Evening", hours=5, history={"hours": 1}, entities=[
        {"entity_id": "light.living_lamp", "access": "view"},
        {"entity_id": "light.kitchen_light", "access": "control"}])
    ok1, r1 = await connect(b, garden["link"], name="Garden at A")
    ok2, r2 = await connect(b, evening["link"], name="Evening at A")
    ck("B connects to two shares from A", ok1 and ok2, str((r1, r2)))

    async def lamps():
        return [x for x in await b.states() if x["attributes"].get("shared_entity") == "light.living_lamp"
                and x["attributes"].get("shared_from") in ("Garden at A", "Evening at A")]
    await until(lambda: _n(lamps, 2), 15)
    ls = {x["attributes"]["shared_from"]: x["entity_id"] for x in await lamps()}
    ck("a device in both shares: one copy per share, each with its own access",
       ls.get("Garden at A", "").startswith("light.") and ls.get("Evening at A", "").startswith("binary_sensor."),
       str(ls))
    rec = {x["title"]: x for x in (await b.call("xenia/received"))["links"]}
    g, e = rec.get("Garden at A", {}), rec.get("Evening at A", {})
    ck("each share says what it is", g.get("shared") == 3 and g.get("can_control") == 1 and g.get("until") is None
       and g.get("history") is None, str({k: g.get(k) for k in ("shared", "can_control", "until", "history")}))
    ck("including its end and its history", e.get("until") and e.get("history", {}).get("rolling_hours") == 1,
       str({k: e.get(k) for k in ("until", "history")}))
    ck("and when news last came", bool(g.get("updated")))

    # B has the test gauge card installed, not the mushroom one.
    if not any(r["url"] == "/local/xenia-test-gauge.js" for r in await b.call("lovelace/resources")):
        await b.call("lovelace/resources/create", res_type="module", url="/local/xenia-test-gauge.js")
    links = (await b.call("xenia/received"))["links"]
    tmp = os.path.join(DEV, "received_b.json")
    json.dump({"links": links}, open(tmp, "w", encoding="utf-8"))
    import subprocess
    out = subprocess.run(["node", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_strategy.mjs"),
                          tmp, "xenia-test-gauge"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    got = json.loads(out.stdout) if out.returncode == 0 else {"views": []}
    ck("Shared with me runs", out.returncode == 0, out.stderr[-300:])
    views = got["views"]
    ck("a first tab with every share, then one tab per share",
       views and views[0]["path"] == "all" and len(views) == len(links) + 1, str([v["path"] for v in views]))
    ck("the first tab: one info card per share, each opening its tab",
       views and [c["type"] for c in views[0]["cards"]] == ["custom:xenia-share-info"] * len(links)
       and all(c["open_path"] for c in views[0]["cards"]))
    gv = next((v for v in views if v["title"] == "Garden at A"), {"cards": []})
    types = [c["type"] for c in gv["cards"]]
    ck("each share's tab starts with its info", types[:1] == ["custom:xenia-share-info"], str(types))
    ck("no HACS card arrives, even one this home has (they can run code)",
       not any(t.startswith("custom:") and t != "custom:xenia-share-info" for t in types), str(types))
    tiles = [c["entity"] for c in gv["cards"] if c["type"] == "tile"]
    ck("each HACS card arrives as a built-in tile on the same device",
       ls["Garden at A"] in tiles and len(tiles) >= 3, str(gv["cards"]))
    fx = dict(next(f for l, f in zip(links, got["facts"]) if l["title"] == "Evening at A"))
    ck("info in words", fx.get("Access") == "You can control 1 of 2, the rest see only"
       and fx.get("History") == "The last hour" and fx.get("From", "").startswith("Home A"), str(fx))

    print("\n28. The other way: B shares with A")
    await ensure_owner(b)
    back = await b.call("xenia/create", label="Guest room", no_end=True, entities=[
        {"entity_id": "light.guest_room_light", "access": "control"},
        {"entity_id": "sensor.outdoor_temperature", "access": "view"}])
    ok3, r3 = await connect(a, back["link"], name="Guest room at B")
    ck("A connects to B's share while B holds A's", ok3, str(r3))

    async def a_mirrors():
        return {x["attributes"]["shared_entity"]: x["entity_id"] for x in await a.states()
                if x["attributes"].get("shared_from") == "Guest room at B"}
    await until(lambda: _n(a_mirrors, 2), 15)
    am = await a_mirrors()
    ck("B's light arrives in A as a light", am.get("light.guest_room_light", "").startswith("light."), str(am))
    await b.service("input_boolean", "turn_off", entity_id="input_boolean.guest_on")
    await a.service("light", "turn_on", entity_id=am.get("light.guest_room_light"))
    ck("A turns on B's guest light", await until(lambda: _is(b, "input_boolean.guest_on", "on"), 8))
    ck("both homes still live", await until(lambda: _status(b, r1["link_id"], "live"), 5)
       and await until(lambda: _status(a, r3["link_id"], "live"), 5))
    for ha, lid in ((b, r1["link_id"]), (b, r2["link_id"]), (a, r3["link_id"])):
        await ha.call("xenia/disconnect", link_id=lid)
    for ha, sh in ((a, garden), (a, evening), (b, back)):
        await ha.call("xenia/revoke", share_id=sh["id"])


async def hardening_checks(s, a: HA, b: HA):
    print("\n29. Hardening, attacked on real homes")
    # Critical: a card that runs code never reaches the other home
    view = {"title": "Trap", "path": "trap", "cards": [
        {"type": "custom:button-card", "entity": "light.living_lamp",
         "name": "[[[ return hass.auth.data.access_token ]]]"},
        {"type": "tile", "entity": "light.living_lamp", "name": "${ window.x }"}]}
    try:
        await a.call("lovelace/dashboards/create", url_path="trap-test", title="Trap", mode="storage",
                     require_admin=False, show_in_sidebar=False)
    except RuntimeError:
        pass
    await a.call("lovelace/config/save", url_path="trap-test", config={"views": [view]})
    trap = await a.call("xenia/create", label="Trap", no_end=True, source={"dashboard": "trap-test", "view": "trap"},
                        entities=[{"entity_id": "light.living_lamp", "access": "control"}])
    st, body = await holder_of(s, trap).get("state")
    tv = json.dumps(body.get("view"))
    ck("a card that runs code is sent as a plain tile", st == 200 and "[[[" not in tv and "${" not in tv
       and "custom:" not in tv and '"tile"' in tv, tv)
    await a.call("xenia/revoke", share_id=trap["id"])

    # High 1: a deleted device leaves the share; a new one with its name is not shared
    try:
        await a.call("input_boolean/create", name="Shed lock test")
    except RuntimeError:
        pass
    shed = await until(lambda: a.state("input_boolean.shed_lock_test"), 5)
    ck("a helper with a registry entry exists", bool(shed))
    sh = await a.call("xenia/create", label="Shed", no_end=True, entities=[
        {"entity_id": "input_boolean.shed_lock_test", "access": "control"},
        {"entity_id": "sensor.living_temperature", "access": "view"}])
    hs = holder_of(s, sh)
    st, body = await hs.act("input_boolean.shed_lock_test", "turn_on")
    ck("the shared helper can be used", st == 200, str(body))
    reg = await a.call("config/entity_registry/get", entity_id="input_boolean.shed_lock_test")
    await a.call("input_boolean/delete", input_boolean_id=reg["unique_id"])

    async def dropped():
        row = next(x for x in (await a.call("xenia/info"))["shares"] if x["id"] == sh["id"])
        return all(e["entity_id"] != "input_boolean.shed_lock_test" for e in row["entities"])
    ck("deleting it removes it from the share", await until(dropped, 5))
    await a.call("input_boolean/create", name="Shed lock test")
    await until(lambda: a.state("input_boolean.shed_lock_test"), 5)
    st, body = await hs.act("input_boolean.shed_lock_test", "turn_on")
    ck("a new device that takes its name is not shared", st == 403 and body["code"] == "out_of_scope", str(body))
    reg = await a.call("config/entity_registry/get", entity_id="input_boolean.shed_lock_test")
    await a.call("input_boolean/delete", input_boolean_id=reg["unique_id"])
    await a.call("xenia/revoke", share_id=sh["id"])

    # High 2: a share that counts opens needs the pass from a counted open
    cnt = await a.call("xenia/create", label="Counted", max_uses=2, no_end=True,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    h1 = holder_of(s, cnt)
    st, body = await h1.get("state")
    ck("without opening: refused", st == 403 and body["code"] == "open_first", str(body))
    async with s.get(h1.url("events"), headers=h1.hdr()) as r:
        ck("live updates without opening: refused", r.status == 403)
    st, body = await h1.get("state", open="1")
    ck("a counted open gives a pass", st == 200 and bool(h1.pass_) and body["opens_left"] == 1)
    st, body = await h1.get("state")
    ck("with the pass it keeps working", st == 200)
    h2 = holder_of(s, cnt)
    await h2.get("state", open="1")
    h3 = holder_of(s, cnt)
    st, body = await h3.get("state", open="1")
    ck("a third open is refused once both are used", st == 410 and body["code"] == "used_up", str(body))
    st, body = await h3.get("state")
    ck("and it cannot skip the open", st == 403 and body["code"] == "open_first")
    await a.call("xenia/revoke", share_id=cnt["id"])

    # High 3 + protocol: hello is signed and versioned
    any_row = await a.call("xenia/create", label="Hello", no_end=True,
                           entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    hh = holder_of(s, any_row)
    nonce = "n-" + "x" * 30
    GG = _grant()
    fh = FakeHome(s, hh)
    async with s.get(hh.url("hello"), headers={"X-Scifx-Home": fh.pub, "X-Scifx-Nonce": nonce}) as r:
        hb = await r.json()
    ck("hello speaks scifx/1", hb.get("v") == "scifx/1")
    ck("hello proves the home key, for the asking home's key and nonce", GG.check_hello_proof(
        hb["home_key"], any_row["id"], nonce, hb.get("challenge"), fh.pub, hb.get("proof")))
    ck("a proof does not fit another nonce or home", not GG.check_hello_proof(
        hb["home_key"], any_row["id"], "n-other" + "y" * 30, hb.get("challenge"), fh.pub, hb.get("proof"))
       and not GG.check_hello_proof(hb["home_key"], any_row["id"], nonce, hb.get("challenge"), "ab" * 32, hb.get("proof")))
    ck("before the secret is proven, hello says nothing about the share",
       not {"label", "status", "auth", "entities", "home"} & set(hb), str(sorted(hb)))
    async with s.get(hh.url("hello"), headers={**hh.hdr(), "X-Scifx-Nonce": nonce, "X-Scifx-Home": fh.pub}) as r:
        sent = (r.status, await r.json(content_type=None))
    ck("a home that sends the secret instead of proving is refused", sent[0] == 403 and sent[1].get("code") == "home_proof",
       str(sent))
    okc, res = await connect(b, any_row["link"].replace("http://127.0.0.1", "http://example.com"))
    ck("plain http to an outside address is refused", not okc and "https" in str(res), str(res))

    # Medium: the watcher cap holds when people arrive together
    capd = await a.call("xenia/create", label="Capped", no_end=True, limits={"watchers": 2},
                        entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    hc = holder_of(s, capd)
    codes = []

    async def one():
        r = await s.get(hc.url("events"), headers=hc.hdr(),
                        timeout=aiohttp.ClientTimeout(total=None, sock_read=30))
        codes.append(r.status)
        return r
    rs = await asyncio.gather(*[one() for _ in range(6)])
    ck("six at once, cap two: exactly two get in", sorted(codes).count(200) == 2, str(codes))
    for r in rs:
        r.close()
    await a.call("xenia/revoke", share_id=capd["id"])
    await a.call("xenia/revoke", share_id=any_row["id"])


async def hacs_checks(s, a: HA, b: HA):
    print("\n30. HACS cards, only when both homes say yes")
    view = {"title": "Garden", "path": "garden", "cards": [
        {"type": "custom:xenia-test-gauge", "entity": "sensor.living_temperature", "name": "Garden temp"},
        {"type": "custom:mushroom-light-card", "entity": "light.living_lamp",
         "secondary": "[[[ return states['light.living_lamp'].state ]]]"},
        {"type": "custom:button-card", "entity": "light.living_lamp",
         "name": "[[[ return states['lock.front_door_lock'].state ]]]"},
        {"type": "tile", "entity": "binary_sensor.front_door"}]}
    try:
        await a.call("lovelace/dashboards/create", url_path="hacs-test", title="HACS", mode="storage",
                     require_admin=False, show_in_sidebar=False)
    except RuntimeError:
        pass
    await a.call("lovelace/config/save", url_path="hacs-test", config={"views": [view]})
    ents = [{"entity_id": "sensor.living_temperature", "access": "view"},
            {"entity_id": "binary_sensor.front_door", "access": "view"},
            {"entity_id": "light.living_lamp", "access": "control"}]
    offered = await a.call("xenia/create", label="Offered", no_end=True, allow_custom=True, entities=ents,
                           source={"dashboard": "hacs-test", "view": "garden"})
    plain = await a.call("xenia/create", label="Plain", no_end=True, entities=ents,
                         source={"dashboard": "hacs-test", "view": "garden"})
    ck("the owner's choice is kept", offered["allow_custom"] is True and plain["allow_custom"] is False)
    ok1, r1 = await connect(b, offered["link"], name="Offered at A")
    ok2, r2 = await connect(b, plain["link"], name="Plain at A")
    ck("B connects to both", ok1 and ok2)

    async def rec(lid):
        return next(x for x in (await b.call("xenia/received"))["links"] if x["link_id"] == lid)
    await until(lambda: _n(lambda: _ents(b, "Offered at A"), 3), 15)
    o = await rec(r1["link_id"])
    ck("offered, but B has not said yes: built-in cards only", o["custom_offered"] and not o["custom_cards"]
       and "custom:" not in json.dumps(o["view"]), json.dumps(o["view"])[:300])
    await b.call("xenia/link_option", link_id=r1["link_id"], allow_custom=True)
    await b.call("xenia/link_option", link_id=r2["link_id"], allow_custom=True)
    o = await rec(r1["link_id"])
    ov = json.dumps(o["view"])
    lamp_b = next(x["entity_id"] for x in await b.states()
                  if x["attributes"].get("shared_from") == "Offered at A"
                  and x["attributes"].get("shared_entity") == "light.living_lamp")
    ck("both said yes: HACS cards arrive", o["custom_cards"] and "custom:xenia-test-gauge" in ov
       and "custom:mushroom-light-card" in ov, ov[:400])
    ck("templates are moved onto B's own devices", f"states['{lamp_b}']" in ov
       and "states['light.living_lamp']" not in ov, ov[:400])
    ck("a template naming an unshared lock removes its card", "lock.front_door_lock" not in ov
       and "custom:button-card" not in ov)
    p2 = await rec(r2["link_id"])
    ck("B's yes alone is not enough: the plain share stays built-in", not p2["custom_offered"]
       and "custom:" not in json.dumps(p2["view"]))
    tmp = os.path.join(DEV, "received_hacs.json")
    json.dump({"links": [o]}, open(tmp, "w", encoding="utf-8"))
    import subprocess
    out = subprocess.run(["node", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_strategy.mjs"),
                          tmp, "xenia-test-gauge"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    got = json.loads(out.stdout) if out.returncode == 0 else {"views": [], "facts": [[]]}
    cards = got["views"][0]["cards"] if got["views"] else []
    types = [c["type"] for c in cards]
    ck("Shared with me shows the HACS card B has", "custom:xenia-test-gauge" in types, str(types))
    ck("and shows simply the one B lacks", "custom:mushroom-light-card" not in types and any(
        c["type"] == "entities" and "mushroom" in (c["title"] or "") for c in cards), str(cards))
    ck("its info says HACS cards are on", ["HACS cards", "Shown (turned on for this home)"] in got["facts"][0])
    await a.call("xenia/update", share_id=offered["id"], allow_custom=False)

    async def back_to_builtin():
        x = await rec(r1["link_id"])
        return not x["custom_offered"] and "custom:" not in json.dumps(x["view"])
    ck("the owner takes it back: B returns to built-in cards by itself", await until(back_to_builtin, 10))
    for lid in (r1["link_id"], r2["link_id"]):
        await b.call("xenia/disconnect", link_id=lid)
    for sh in (offered, plain):
        await a.call("xenia/revoke", share_id=sh["id"])


async def scifx_checks(s, a: HA, b: HA):
    print("\n31. The home, written as .scifx underneath ")
    import base64
    import io
    import hashlib
    import zipfile
    root_a = os.path.join(DEV, HA_A, "scifx")
    info = await a.call("xenia/info")
    sx = info.get("scifx") or {}
    ck("the panel shows the home's identity", sx.get("id", "").startswith("scifx://") and sx.get("history_ok"), str(sx))
    async with s.get(f"{A}/.well-known/scifx/keys") as r:
        keys = await r.json()
    ck("the home answers for its key at /.well-known/scifx/keys", r.status == 200 and keys.get("id") == sx.get("id")
       and keys["keys"][0]["kid"] == sx.get("kid"), str(keys)[:200])

    def memory():
        return json.load(open(os.path.join(root_a, "home.memory.json"), encoding="utf-8"))
    things = {t.get("entity_id"): t for t in memory()["structure"]["things"]}
    lamp = things.get("light.living_lamp")
    ck("a device is described by what it is, not its name", lamp and lamp["id"].startswith("light-")
       and lamp["id"] != "light.living_lamp", str(lamp))
    ck("Xenia being stopped is recorded as a gap, not as quiet",
       any(e["kind"] == "gap" and "Xenia" in (e.get("why") or "") for e in memory()["ledger"]))

    row = await a.call("xenia/create", label="Scifx test", no_end=True, entities=[
        {"entity_id": "light.living_lamp", "access": "control"},
        {"entity_id": "sensor.living_temperature", "access": "view"}])
    hp = holder_of(s, row)

    def grants():
        return {g["id"].rsplit("/", 1)[1]: g for g in
                json.load(open(os.path.join(root_a, "records", "grants.json"), encoding="utf-8"))["grants"]}
    await until(lambda: _t(f"{row['id']}-control" in grants()), 20)
    g = grants()
    see, ctl = g.get(f"{row['id']}-see"), g.get(f"{row['id']}-control")
    ck("a share becomes signed grants: see and control", see and ctl and see["verbs"] == ["state.read"]
       and "light.turn_on" in ctl["verbs"], str(list(g)[:3]))
    ck("grants name things by identity, never by entity id",
       all(t.startswith("scifx://") and "light.living_lamp" not in t for t in see["things"] + ctl["things"]))
    st, body = await hp.get("state")
    lamp_e = next(e for e in body["entities"] if e["entity_id"] == "light.living_lamp")
    ck("a holder gets each thing's identity", lamp_e.get("id") == f"{sx['id']}/things/{lamp['id']}", str(lamp_e.get("id")))
    async with s.get(f"{A}/.well-known/scifx/things/{lamp['id']}", params={"share": row["id"]}, headers=hp.hdr()) as r:
        t = await r.json()
    ck("the home answers what a shared thing is", r.status == 200 and t.get("id") == lamp_e.get("id"), str(t)[:200])
    kitchen = things["light.kitchen_light"]["id"]
    async with s.get(f"{A}/.well-known/scifx/things/{kitchen}", params={"share": row["id"]}, headers=hp.hdr()) as r:
        ck("a thing outside the share does not answer", r.status in (403, 404))

    await a.service("input_boolean", "turn_off", entity_id="input_boolean.lamp_on")
    st, _ = await hp.act("light.living_lamp", "turn_on")
    ck("an action through the share works", st == 200)

    def actions():
        out = []
        for f in os.listdir(os.path.join(root_a, "records")):
            if f.startswith("actions-"):
                out += json.load(open(os.path.join(root_a, "records", f), encoding="utf-8"))["actions"]
        return out
    await until(lambda: _t(any("Scifx test" in x["says"] for x in actions())), 12)
    ck("it is recorded as an action on the thing", any("Scifx test" in x["says"] and x["about"][0]["id"].endswith(lamp["id"])
                                                      for x in actions()))
    mine = [x for x in actions() if "Scifx test" in x["says"] and x["log"][0].get("kind") != "witnessed"]
    step = mine[-1]["log"][0] if mine else {}
    ck("... by the holder, declared or measured (never 'witnessed' by themself)",
       step.get("kind") == "declared" or (step.get("kind") == "measured" and step.get("source", "").endswith(lamp["id"])), step)
    print("      (the lamp's action is %s)" % step.get("kind"))
    led = (await a.call("xenia/ledger", share_id=row["id"], limit=20))["rows"]
    ck("and in the chained history", any(x["what"] == "act" for x in led) and all("prev" in x and "n" in x for x in led))

    # rename: the identity stays, only the binding moves
    await a.call("config/entity_registry/update", entity_id="light.living_lamp", new_entity_id="light.living_lamp_x")
    await asyncio.sleep(13)      # the structure is rebuilt 10 s after registry changes
    t2 = {t["id"]: t for t in memory()["structure"]["things"]}.get(lamp["id"])
    ck("renaming the entity keeps the thing's identity; only the binding moves",
       t2 and t2["entity_id"] == "light.living_lamp_x", str(t2))
    await a.call("config/entity_registry/update", entity_id="light.living_lamp_x", new_entity_id="light.living_lamp")
    await asyncio.sleep(13)

    # B keeps what it receives as a slice of A, under A's identities
    okc, res = await connect(b, row["link"], name="Scifx at A")
    ck("B connects", okc, str(res))
    if okc:
        rdir = os.path.join(DEV, HA_B, "scifx", "received", res["link_id"])

        def slice_ok():
            try:
                m = json.load(open(os.path.join(rdir, "home.scifx"), encoding="utf-8"))
                th = json.load(open(os.path.join(rdir, "records", "things.json"), encoding="utf-8"))["things"]
                return m["id"] == sx["id"] and any(x.get("id") == lamp_e["id"] for x in th)
            except (OSError, ValueError, KeyError):
                return False
        ck("B keeps the share as a .scifx slice under A's identities", await until(lambda: _t(slice_ok()), 10))
        await b.call("xenia/disconnect", link_id=res["link_id"])
        ck("disconnecting removes the slice", await until(lambda: _t(not os.path.isdir(rdir)), 5))

    await a.call("xenia/revoke", share_id=row["id"])
    await until(lambda: _t("revoked" in grants().get(f"{row['id']}-control", {})), 5)
    ck("a revoked share's grants are kept, marked revoked", "revoked" in grants()[f"{row['id']}-control"])

    async with a.s.get(f"{a.base}/api/xenia-export", headers=a.h) as r:
        raw, cd = await r.read(), r.headers.get("Content-Disposition", "")
        ck("Export my home is a download (HTTP, any size)", r.status == 200 and "attachment" in cd, str(r.status))
    async with a.s.get(f"{a.base}/api/xenia-export") as r:
        ck("the export needs a login", r.status == 401, str(r.status))
    ex = {"name": cd.split('filename="')[-1].rstrip('"'), "zip": base64.b64encode(raw).decode()}
    z = zipfile.ZipFile(io.BytesIO(raw))
    names = z.namelist()
    ck("Export my home gives one .scifx package", ex["name"].endswith(".scifx.zip")
       and "home.scifx/home.scifx" in names and "home.scifx/HASHES.txt" in names, str(names[:5]))
    lines = z.read("home.scifx/HASHES.txt").decode().splitlines()
    good = all(hashlib.sha256(z.read("home.scifx/" + ln[66:])).hexdigest() == ln[:64] for ln in lines)
    ck("every file in it matches HASHES.txt", good and len(lines) >= 3)
    ck("the export holds no share secret", row["link"].split("#k=")[1] not in
       "".join(z.read(n).decode("utf-8", "replace") for n in names))

    import subprocess
    for home in (HA_A, HA_B):
        out = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_scifx.py"),
                              os.path.join(DEV, home)], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=300)
        ck(f"{home}: the format's own checks pass (schemas, signatures, history, validator)", out.returncode == 0,
           (out.stdout + out.stderr)[-400:])


def _grant():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "xenia_grant_e2e", os.path.join(ROOT, "custom_components", "xenia", "grant.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeHome:
    """Another Home Assistant with its own key and the same link: what a leaked
    link secret in a different home looks like to the owner. Speaks the protocol
    from grant.py, as link.py does."""

    def __init__(self, s, holder: "Holder"):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.s, self.h, self.G = s, holder, _grant()
        self.key = Ed25519PrivateKey.generate()
        self.pub = self.key.public_key().public_bytes(serialization.Encoding.Raw,
                                                      serialization.PublicFormat.Raw).hex()

    async def hello(self, claim=None):
        nonce = "n" * 24
        async with self.s.get(self.h.url("hello"), headers={"X-Scifx-Nonce": nonce, "X-Scifx-Home": claim or self.pub}) as r:
            body = await r.json(content_type=None)
            body["nonce"] = nonce
            return r.status, body

    async def prove(self, claim=None, secret=None):
        """-> (status, body) of POST home, naming `claim` (default its own key), signed with its own key."""
        claim = claim or self.pub
        st, pre = await self.hello(claim)
        if st != 200 or not pre.get("challenge"):
            return st, pre
        G = self.G
        k = G.conn_key(G.hash_secret(secret or self.h.secret), self.h.sid, pre["nonce"], pre["challenge"], claim,
                       pre["home_key"])
        proof = G.home_proof(self.key, self.h.sid, pre["nonce"], pre["challenge"], pre["home_key"], claim)
        async with self.s.post(self.h.url("home"),
                               json={"key": claim, "nonce": pre["nonce"], "challenge": pre["challenge"], "proof": proof,
                                     "mac": G.home_mac(k), "name": "Somewhere else"}) as r:
            return r.status, await r.json(content_type=None)


async def holder_limits_checks(s, a: HA, b: HA):
    print("\n33. What a holder can do to the home")
    G = _grant()
    row = await a.call("xenia/create", label="Limits see-only", no_end=True,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    h = holder_of(s, row)
    async with s.post(h.url("act"), headers={**h.hdr(), "Content-Type": "application/json"},
                      data=json.dumps({"entity_id": "x" * 40000, "action": "turn_on"})) as r:
        big = (r.status, await r.json(content_type=None))
    ck("a request body past 16 KB is refused", big[0] == 413 and big[1].get("code") == "too_big", str(big)[:200])
    st, body = await h.act("light." + "y" * 5000, "turn_on")
    ck("a long made-up device is refused", st == 403 and body["code"] == "out_of_scope", str(st))
    for _ in range(60):
        await h.act("light.nothing_here", "turn_on")
    led = (await a.call("xenia/ledger", share_id=row["id"], limit=200))["rows"]
    ref = [x for x in led if x["what"] == "refused"]
    ck("the history keeps a marker, not the text a holder sent",
       all(len(str(x.get("entity") or "")) <= 100 for x in ref) and any(
           str(x.get("entity", "")).startswith("(not valid") for x in ref), str([x.get("entity") for x in ref][:3]))
    ck("refusals: a line each up to 30, then counted", 0 < len(ref) <= 30, str(len(ref)))

    print("    live views: per holder, and they end on time")
    streams = [Stream(s, h) for _ in range(G.STREAMS_PER_HOLDER + 2)]
    await asyncio.sleep(3)
    refused_ = [x for x in streams if x.got and x.got[0] == ("http", 503)]
    ck("one holder gets at most 10 live views, the rest are refused", len(refused_) >= 2
       and len(streams) - len(refused_) <= G.STREAMS_PER_HOLDER, str([x.got[:1] for x in streams]))
    for x in streams:
        x.task.cancel()
    await asyncio.sleep(1)
    end_at = time.time() + 12
    busy = await a.call("xenia/create", label="Ends soon", until=end_at,
                        entities=[{"entity_id": "input_boolean.porch_light", "access": "view"}])
    hb = holder_of(s, busy)
    sb = Stream(s, hb)
    t0 = time.time()
    while time.time() < end_at + 6 and not sb.has("end"):
        await a.service("input_boolean", "toggle", entity_id="input_boolean.porch_light")
        await asyncio.sleep(2)            # busier than the 25 s heartbeat: the stream never idles
    ended = [d for e, d in sb.got if e == "end"]
    ck("a busy live view ends when the share ends, not on the next quiet spell",
       ended and ended[0].get("code") == "expired" and time.time() - t0 < 20, str(sb.got[-2:]))
    sb.task.cancel()

    print("    a code typed again, wrong")
    sec = await a.call("xenia/create", label="Code again", no_end=True, auth=True,
                       people=[{"name": "Riley", "code": "135792"}],
                       entities=[{"entity_id": "input_boolean.lamp_on", "access": "control", "confirm": True}])
    hc = holder_of(s, sec)
    st, r = await hc.post("signin", {"code": "135792"})
    hc.session = r.get("session")
    async with s.post(hc.url("act"), headers=hc.hdr(),
                      json={"entity_id": "input_boolean.lamp_on", "action": "toggle"}) as rr:
        first = (rr.status, (await rr.json(content_type=None)).get("code"))
    led = (await a.call("xenia/ledger", share_id=sec["id"], limit=50))["rows"]
    ck("no code sent yet: the page is asked for it, and that is not a refusal in the history",
       first == (403, "confirm") and not any(x["what"] == "refused" for x in led), str((first, led[-3:])))
    outs = []
    for i in range(5):
        async with s.post(hc.url("act"), headers=hc.hdr(),
                          json={"entity_id": "input_boolean.lamp_on", "action": "toggle",
                                "confirm": "00000%d" % i}) as rr:
            outs.append((rr.status, (await rr.json(content_type=None)).get("code")))
    st, r = await hc.get("state")
    ck("five wrong codes typed again sign the person out", st == 401 and r.get("code") == "sign_in", str((outs, st, r)))
    led = (await a.call("xenia/ledger", share_id=sec["id"], limit=50))["rows"]
    ck("the owner's history says so", any(x["what"] == "signed_out" and x.get("why") == "wrong codes" for x in led))
    ck("each wrong code typed again is a refusal in the history",
       sum(1 for x in led if x["what"] == "refused" and x.get("code") == "confirm") >= 1, str(led[-8:]))
    hc.session = None
    codes = []
    for i in range(11):
        st, r = await hc.post("signin", {"code": "99999%d" % (i % 10)})
        codes.append(r.get("code"))
    ck("ten wrong sign-in codes from one address stop that address", codes[-1] == "too_many", str(codes))

    print("    a code-less holder cannot take a sign-in share for their home")
    fake = FakeHome(s, hc)
    st, body = await fake.prove()
    sh = await a.call("xenia/share_home", share_id=sec["id"])
    ck("proven but not signed in: not pinned", st == 200 and body.get("pending") is True
       and sh["home"]["key_id"] is None, str((st, body, sh["home"])))
    for x in (row, busy, sec):
        await a.call("xenia/revoke", share_id=x["id"])

    print("    a big share from a dashboard view, home to home")
    # Xenia's own entities (a share's person sensors, a linked home's devices) are left out: every
    # share an earlier run made leaves its sensors, so a test home grows past what one share holds.
    # A share holds at most 200 devices (ws.MAX_ENTITIES); the rest would be cut, so ask for no more.
    own = {e["entity_id"] for e in await a.call("config/entity_registry/list") if e.get("platform") == "xenia"}
    eids = sorted(x["entity_id"] for x in await a.states()
                  if x["entity_id"] not in own
                  and x["entity_id"].split(".")[0] not in ("zone", "person", "device_tracker", "sun", "conversation",
                                                           "tts", "update", "todo", "calendar", "geo_location"))[:200]
    view = {"title": "Everything", "path": "everything",
            "cards": [{"type": "entities", "title": "Part %d" % (i // 10 + 1), "entities": eids[i:i + 10]}
                      for i in range(0, len(eids), 10)]
            + [{"type": "tile", "entity": e, "name": "Copy %d of %s" % (k, e.split(".")[1][:40])}
               for e in eids for k in range(4)]}
    try:
        await a.call("lovelace/dashboards/create", url_path="big-test", title="Big", mode="storage",
                     require_admin=False, show_in_sidebar=False)
    except RuntimeError:
        pass
    await a.call("lovelace/config/save", url_path="big-test", config={"title": "Big", "views": [view]})
    big = await a.call("xenia/create", label="Everything", no_end=True, layout=view["cards"],
                       source={"dashboard": "big-test", "view": "everything"},
                       entities=[{"entity_id": e, "access": "view"} for e in eids])
    hb2 = holder_of(s, big)
    st, body = await hb2.get("state")
    size = len(json.dumps(body))
    okc, res = await connect(b, big["link"], "Everything")
    ck("B connects to a share of %d devices (a %d KB answer)" % (len(eids), size // 1000), okc and size > 100_000,
       str(res)[:200])
    if okc:
        async def arrived():
            rows = (await b.call("xenia/received"))["links"]
            row = next((x for x in rows if x["link_id"] == res["link_id"]), None)
            return row is not None and len(row["entity_ids"]) >= len(eids) and row.get("view") is not None
        got = await until(arrived, 40)
        detail = ""
        if not got:
            rows = (await b.call("xenia/received"))["links"]
            row = next((x for x in rows if x["link_id"] == res["link_id"]), None) or {}
            st2, body2 = await hb2.get("state")
            sent = {e["entity_id"] for e in (body2 or {}).get("entities") or []}
            detail = "B has %d of %d, view %s; A sends %d now; not sent: %s" % (
                len(row.get("entity_ids") or []), len(eids), row.get("view") is not None, len(sent),
                sorted(set(eids) - sent)[:20])
        ck("every one of them arrives in B, with the view", got, detail)
        ck("and the link is live", await until(lambda: _status(b, res["link_id"], "live"), 10))
        await b.call("xenia/disconnect", link_id=res["link_id"])
    await a.call("xenia/revoke", share_id=big["id"])


async def pub_hex(s, base: str) -> str:
    """A home's public key, from its public /.well-known/scifx/keys."""
    import base64
    async with s.get(f"{base}/.well-known/scifx/keys") as r:
        k = (await r.json())["keys"][0]["pub"]
    return base64.urlsafe_b64decode(k + "=" * (-len(k) % 4)).hex()


async def home_key_checks(s, a: HA, b: HA):
    print("\n32. The receiving home proves its own key")
    row = await a.call("xenia/create", label="Proven home", no_end=True, entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "input_boolean.porch_light", "access": "control"}])
    sid = row["id"]
    b_auth = (await b.call("xenia/info"))["authority"]
    okc, res = await connect(b, row["link"], "Proven home")
    ck("B connects and proves its key", okc, str(res))
    if not okc:
        return
    lid = res["link_id"]
    sh = await a.call("xenia/share_home", share_id=sid)
    ck("A pinned B's key on the share (trust on first use)", sh["home"]["authority"] == b_auth
       and sh["home"]["pinned"] and sh["home"]["required"] is False, str(sh))
    led = (await a.call("xenia/ledger", share_id=sid, limit=50))["rows"]
    ck("the pin is in A's ledger, naming B", any(x["what"] == "home_pinned" and x.get("home") == b_auth for x in led),
       str([x["what"] for x in led]))

    async def mirrors():
        return {x["attributes"]["shared_entity"]: x["entity_id"] for x in await b.states()
                if x["attributes"].get("shared_from") == "Proven home"}
    ck("B's copies arrive", await until(lambda: _n(mirrors, 2), 15))
    porch_b = (await mirrors()).get("input_boolean.porch_light")
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")
    await asyncio.sleep(0.5)
    await b.service("switch", "turn_on", entity_id=porch_b)
    ck("B acts as before", await until(lambda: _is(a, "input_boolean.porch_light", "on"), 8))

    async def acted_as_b():
        rows = (await a.call("xenia/ledger", share_id=sid, limit=50))["rows"]
        return any(x["what"] == "act" and x.get("home") == b_auth for x in rows)
    ck("A's ledger says the act came from B, proven", await until(acted_as_b, 5))

    hp = holder_of(s, row)
    fake = FakeHome(s, hp)
    st, body = await fake.prove()
    ck("another home with its own key and the same link: refused", st == 403 and body.get("code") == "other_home",
       str((st, body)))
    st, body = await fake.prove(claim=await pub_hex(s, B))
    ck("naming B's key without B's private key: refused", st == 403 and body.get("code") == "home_proof",
       str((st, body)))
    led = (await a.call("xenia/ledger", share_id=sid, limit=50))["rows"]
    ck("both refusals are in A's ledger", any(x.get("code") == "other_home" for x in led)
       and any(x.get("code") == "home_proof" for x in led))
    st, body = await hp.get("state")
    ck("a phone with the link still opens it (the owner has not required the home)", st == 200, str(st))
    async with s.get(hp.url("state"), headers={**hp.hdr(), "X-Scifx-Home-Token": "made-up"}) as r:
        ck("a made-up home token: refused", r.status == 401 and (await r.json())["code"] == "home_proof")

    # A home that asks with a nonce and the secret, and proves nothing: refused.
    async with s.get(hp.url("hello"), headers={**hp.hdr(), "X-Scifx-Nonce": "o" * 24}) as r:
        ck("a home that does not prove its key is refused", r.status == 403
           and (await r.json())["code"] == "home_proof")
    st, body = await fake.prove(secret="not-the-secret")
    ck("a home that proves its key but not the secret: refused like a wrong link", st == 404
       and body.get("code") == "unknown", str((st, body)))

    print("    the owner requires the home")
    r = await a.call("xenia/home_set", share_id=sid, required=True)
    ck("required is set and signed (share still verified)", r["home"]["required"] is True and
       next(x for x in (await a.call("xenia/info"))["shares"] if x["id"] == sid)["verified"] is True)
    st, body = await hp.get("state")
    ck("now a phone with the link is refused", st == 403 and body.get("code") == "home_only",
       str((st, body)))
    st, body = await hp.get("hello")
    ck("even its hello", st == 403 and body.get("code") == "home_only")
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")
    await asyncio.sleep(0.5)
    await b.service("switch", "turn_on", entity_id=porch_b)
    ck("B, proving its key, still works", await until(lambda: _is(a, "input_boolean.porch_light", "on"), 10))
    st, body = await fake.prove()
    ck("the other home is still refused", st == 403 and body.get("code") == "other_home")

    print("    the owner lets the link go")
    r = await a.call("xenia/home_set", share_id=sid, forget=True, required=False)
    ck("forgotten: nothing pinned", r["home"]["key_id"] is None)

    async def repinned():
        return (await a.call("xenia/share_home", share_id=sid))["home"]["authority"] == b_auth
    ck("B is told, proves again and is pinned again by itself", await until(repinned, 40, 1.0))
    ck("B is live again", await until(lambda: _status(b, lid, "live"), 20))

    print("    disconnect")
    await b.call("xenia/disconnect", link_id=lid)

    async def left():
        rows = (await a.call("xenia/ledger", share_id=sid, limit=50))["rows"]
        return any(x["what"] == "home_left" and x.get("home") == b_auth for x in rows)
    ck("A's ledger: B left", await until(left, 15))
    await a.call("xenia/revoke", share_id=sid)
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")


def _recovery_mod():
    """recovery.py with its package-relative imports, without Home Assistant."""
    import importlib
    import types
    if "xenia_pkg_e2e" not in sys.modules:
        pkg = types.ModuleType("xenia_pkg_e2e")
        pkg.__path__ = [os.path.join(ROOT, "custom_components", "xenia")]
        sys.modules["xenia_pkg_e2e"] = pkg
    return importlib.import_module("xenia_pkg_e2e.recovery"), importlib.import_module("xenia_pkg_e2e.grant")


class FakeOwner:
    """A tiny stand-in for another home's share, on loopback: it answers hello with
    its key events and can be made to switch to a key its events don't commit to."""

    def __init__(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.R, self.G = _recovery_mod()
        self.key = Ed25519PrivateKey.generate()
        self.events = [self.R.inception(self.key, self.R.pub_of(Ed25519PrivateKey.generate()))]
        self.authority = self.R.verify_log(self.events).authority   # a forger keeps claiming the name
        self.sid, self.secret = "s-fake0rotate", "fake-secret-" + "x" * 30
        self.drop = asyncio.Event()
        self.runner = None
        self.port = 0

    def pub(self) -> str:
        return self.R.pub_of(self.key).hex()

    def info(self) -> dict:
        return {"ok": True, "v": self.G.PROTOCOL, "id": self.sid, "label": "Fake", "home": "Fake home",
                "authority": self.authority, "home_key": self.pub(), "until": None,
                "status": "active", "opens_left": None, "auth": False, "public": False, "every": 0}

    async def start(self):
        """Speaks the home-to-home protocol from grant.py, as an owner home does."""
        import secrets as _secrets
        from aiohttp import web
        G = self.G
        chals: dict = {}
        conns: dict = {}

        def reply(request, body, status=200):
            data = json.dumps(body).encode()
            k = conns.get(request.headers.get("X-Scifx-Home-Token") or "")
            h = {"X-Scifx-Mac": G.resp_mac(k, request.headers.get("X-Scifx-Mac") or "", status, data)} if k else {}
            return web.Response(body=data, status=status, content_type="application/json", headers=h)

        async def hello(request):
            if request.headers.get("X-Scifx-Home-Token"):
                return reply(request, {**self.info(), "key_events": self.events})
            nonce, home = request.headers.get("X-Scifx-Nonce"), request.headers.get("X-Scifx-Home")
            chal = _secrets.token_urlsafe(24)
            chals[chal] = (nonce, home)
            return web.json_response({"ok": True, "v": G.PROTOCOL, "home_key": self.pub(), "authority": self.authority,
                                      "key_events": self.events, "challenge": chal,
                                      "proof": G.hello_proof(self.key, self.sid, nonce, chal, home)})

        async def home(request):
            body = await request.json()
            nonce, key = chals.pop(body.get("challenge"), (None, None))
            k = G.conn_key(G.hash_secret(self.secret), self.sid, body.get("nonce"), body.get("challenge"), body.get("key"),
                           self.pub())
            if nonce != body.get("nonce") or key != body.get("key") or body.get("mac") != G.home_mac(k):
                return web.json_response({"ok": False, "code": "unknown"}, status=404)
            tok = _secrets.token_urlsafe(24)
            conns[tok] = k
            data = json.dumps({"ok": True, "token": tok, "pending": False}).encode()
            return web.Response(body=data, content_type="application/json",
                                headers={"X-Scifx-Mac": G.resp_mac(k, body["mac"], 200, data)})

        async def state(request):
            return reply(request, {**self.info(), "layout": [], "entities": [
                {"entity_id": "sensor.fake", "key": "0123456789abcdef", "domain": "sensor", "state": "1",
                 "attributes": {"friendly_name": "Fake reading"}, "last_changed": None, "access": "view",
                 "actions": []}]})

        async def events(request):
            k = conns.get(request.headers.get("X-Scifx-Home-Token") or "")
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            mac = G.event_mac(k, request.headers.get("X-Scifx-Mac") or "", 0, "hello", "{}")
            await resp.write(f"id: {mac}\nevent: hello\ndata: {{}}\n\n".encode())
            try:
                await asyncio.wait_for(self.drop.wait(), 120)
            except asyncio.TimeoutError:
                pass
            return resp

        app = web.Application()
        app.router.add_get(f"/api/scifx-share/{self.sid}/hello", hello)
        app.router.add_post(f"/api/scifx-share/{self.sid}/home", home)
        app.router.add_get(f"/api/scifx-share/{self.sid}/state", state)
        app.router.add_get(f"/api/scifx-share/{self.sid}/events", events)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    def link(self) -> str:
        return f"http://127.0.0.1:{self.port}/scifx-share/{self.sid}#k={self.secret}"

    def forge_rotation(self):
        """Switch to a new key with an event it signs itself -- not the key the log committed to."""
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        R = self.R
        k1, nxt = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        ev = {"n": len(self.events), "type": "rotation", "kid": R.kid_of(R.pub_of(k1)), "pub": R.b64u(R.pub_of(k1)),
              "next": R.digest(R.pub_of(nxt)), "prev": R.event_hash(self.events[-1]), "why": "stolen", "at": R.iso()}
        ev["sig"] = R.b64u(k1.sign(R._signing_input(ev)))
        self.events = self.events + [ev]
        self.key = k1
        self.drop.set()

    async def stop(self):
        self.drop.set()
        if self.runner:
            await self.runner.cleanup()


PP = "correct horse battery staple"


async def rotation_checks(s, a: HA, b: HA):
    print("\n33. A home changes its key (recovery kit); links follow only a rotation they can verify")
    a_auth = (await a.call("xenia/info"))["authority"]
    a_pub0 = await pub_hex(s, A)
    row = await a.call("xenia/create", label="Rotate link", no_end=True, entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "input_boolean.porch_light", "access": "control"}])
    okc, res = await connect(b, row["link"], "Rotate link")
    ck("B connects to A", okc, str(res))
    if not okc:
        return
    lid = res["link_id"]

    async def mirrors():
        return {x["attributes"]["shared_entity"]: x["entity_id"] for x in await b.states()
                if x["attributes"].get("shared_from") == "Rotate link"}
    await until(lambda: _n(mirrors, 2), 15)
    porch_b = (await mirrors()).get("input_boolean.porch_light")
    st, hello = await holder_of(s, row).get("hello")
    ck("hello carries A's key events, ending at its key", st == 200 and isinstance(hello.get("key_events"), list)
       and hello["key_events"] and hello["home_key"] == a_pub0, str(hello.get("key_events"))[:120])

    kit = await a.call("xenia/kit_make", passphrase=PP)
    rot = await a.call("xenia/rotate", kit=kit["kit"], passphrase=PP, why="routine")
    a_pub1 = await pub_hex(s, A)
    ck("A rotated: a new key, the same name", a_pub1 != a_pub0 and rot.get("authority") == a_auth,
       str(rot.get("authority")))

    async def b_issue():
        issues = (await b.call("repairs/list_issues"))["issues"]
        return any(i["domain"] == "xenia" and i["issue_id"] == f"link_{lid}_key" for i in issues)
    ck("B follows the rotation and raises a repair notice", await until(b_issue, 40, 1.0))
    ck("B's link is live on the new key", await until(lambda: _status(b, lid, "live"), 20))
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")
    await asyncio.sleep(0.5)
    await b.service("switch", "turn_on", entity_id=porch_b)
    ck("and B still controls A's porch light", await until(lambda: _is(a, "input_boolean.porch_light", "on"), 10))
    led = (await b.call("xenia/ledger", limit=50))["rows"]
    ck("B's own ledger records the key change", any(x["what"] == "peer_rekeyed" and x.get("home") == a_auth
                                                    for x in led), str([x["what"] for x in led][:10]))

    print("    the receiving home rotates: the owner keeps its pin")
    b_auth = (await b.call("xenia/info"))["authority"]
    sh0 = (await a.call("xenia/share_home", share_id=row["id"]))["home"]
    ck("A pinned B by its name and key event", sh0["authority"] == b_auth and sh0["key_n"] is not None, str(sh0))
    bkit = await b.call("xenia/kit_make", passphrase=PP)
    await b.call("xenia/rotate", kit=bkit["kit"], passphrase=PP, why="routine")
    await b.call("xenia/disconnect", link_id=lid)
    okc, res = await connect(b, row["link"], "Rotate link")
    ck("B, on its new key, connects again with the same link", okc, str(res))
    sh1 = (await a.call("xenia/share_home", share_id=row["id"]))["home"]
    ck("A re-keyed the pin (same name, new key), not 'another home'", sh1["authority"] == b_auth
       and sh1["key_id"] != sh0["key_id"] and sh1["key_n"] > sh0["key_n"], str(sh1))
    rows = (await a.call("xenia/ledger", share_id=row["id"], limit=50))["rows"]
    ck("A's ledger: home_rekeyed", any(x["what"] == "home_rekeyed" and x.get("home") == b_auth for x in rows))
    fake = FakeHome(s, holder_of(s, row))
    st, body = await fake.prove()
    ck("another home is still refused", st == 403 and body.get("code") == "other_home", str((st, body)))
    if okc:
        await b.call("xenia/disconnect", link_id=res["link_id"])
    await a.call("xenia/revoke", share_id=row["id"])
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.porch_light")

    print("    a forged rotation")
    fo = FakeOwner()
    await fo.start()
    try:
        okc, res = await connect(b, fo.link(), "Fake owner")
        ck("B connects to a stand-in home and pins its key", okc, str(res))
        if okc:
            flid = res["link_id"]
            ck("it is live", await until(lambda: _status(b, flid, "live"), 15))
            fo.forge_rotation()
            ck("a key its events never committed to: wrong_home, stopped",
               await until(lambda: _status(b, flid, "wrong_home"), 20))
            await b.call("xenia/disconnect", link_id=flid)
    finally:
        await fo.stop()


async def _ents(ha: HA, title):
    return [x for x in await ha.states() if x["attributes"].get("shared_from") == title]


async def _n(fn, k):
    return len(await fn()) >= k


async def _t(v):
    return v


async def _status(ha: HA, link_id, want):
    return any(x["link_id"] == link_id and x["status"] == want for x in (await ha.call("xenia/info"))["links"])


async def _gone(ha: HA, titles):
    return not any(x["attributes"].get("shared_from") in titles for x in await ha.states())


async def _is(ha: HA, eid: str, want: str):
    st = await ha.state(eid)
    return bool(st and st["state"] == want)


async def _ok_state(ha: HA, eid: str, test) -> bool:
    st = await ha.state(eid)
    return bool(st and test(st["state"]))


async def _len7(fn):
    return len(await fn()) >= 7


async def activity_checks(s, a: HA, b: HA):
    """The Activity tab's server: home-wide, newest first, paged, filtered, searched,
    exported as CSV, the chain checked, needs attention, keeping activity."""
    print("\n13a. Activity, home-wide")
    row = await a.call("xenia/create", label="Activity e2e", kind="person", hours=4, auth=True,
                       entities=[{"entity_id": "light.living_lamp", "access": "control"},
                                 {"entity_id": "sensor.living_temperature", "access": "view"}],
                       people=[{"name": "Sam"}, {"name": "Riley"}])
    sid = row["id"]
    codes = {p["name"]: p["code"] for p in row["people"]}
    pid = {p["name"]: p["id"] for p in row["people"]}
    h = holder_of(s, row)
    st, r = await h.post("signin", {"code": codes["Sam"]})
    h.session = r.get("session")
    await h.act("light.living_lamp", "turn_on")
    await h.act("light.living_lamp", "turn_off")
    await h.act("sensor.living_temperature", "turn_on")          # refused: see only
    wrong = holder_of(s, row)
    for _ in range(3):
        await wrong.post("signin", {"code": "00000000"})
    await a.service("input_boolean", "turn_on", entity_id="input_boolean.kitchen_on")
    try:
        first = await a.call("xenia/activity", limit=5)
        e = first["entries"][0] if first["entries"] else {}
        ck("newest first, a page of 5 with a cursor", len(first["entries"]) == 5 and first["more"] and first["cursor"],
           str(first.get("cursor")))
        ck("stable shape", set(e) >= {"time", "kind", "group", "say", "share", "person", "device", "outcome",
                                      "reason", "source", "raw"}, str(sorted(e)))
        times = [x["time"] for x in first["entries"]]
        ck("in time order, newest first", times == sorted(times, reverse=True), str(times))
        nxt = await a.call("xenia/activity", limit=5, before=first["cursor"])
        ck("Load older goes on, no line twice",
           not {x["pos"] for x in first["entries"]} & {x["pos"] for x in nxt["entries"]} and
           all(x["raw"]["n"] < first["entries"][-1]["raw"]["n"] for x in nxt["entries"]))
        mine = await a.call("xenia/activity", share_id=sid, limit=50)
        says = [x["say"] for x in mine["entries"]]
        ck("one share: its lines, in sentences", "Sam asked to turn on Living lamp" in says and
           "Sam signed in to Activity e2e" in says and "You created Activity e2e" in says, str(says))
        ck("a wrong code, said plainly", says.count("A wrong code was typed on Activity e2e") == 3, str(says))
        ck("a refusal, with its reason", any(x.startswith("Sam was refused at Living temperature") for x in says))
        sam = await a.call("xenia/activity", person_id=pid["Sam"], limit=50)
        ck("one person", sam["entries"] and all(x["person"]["name"] == "Sam" for x in sam["entries"]))
        ck("each of Sam's lines carries her id and the share's label",
           all(x["raw"].get("pid") == pid["Sam"] and x["raw"].get("label") == "Activity e2e" for x in sam["entries"])
           and all(x["person"]["id"] == pid["Sam"] for x in sam["entries"]), str([x["raw"] for x in sam["entries"]][:2]))
        ref = await a.call("xenia/activity", share_id=sid, groups=["refused"], limit=50)
        ck("one group", ref["entries"] and {x["group"] for x in ref["entries"]} == {"refused"})
        q = await a.call("xenia/activity", q="living lamp asked to turn", limit=50)
        ck("search over the sentences", q["entries"] and all("Living lamp" in x["say"] for x in q["entries"]))
        q = await a.call("xenia/activity", q="127.0.0.1", limit=50)
        ck("search never looks at addresses", q["entries"] == [])
        now = time.time()
        later = await a.call("xenia/activity", start=now + 3600, limit=50)
        ck("a date range with nothing in it", later["entries"] == [] and not later["more"])
        today = await a.call("xenia/activity", share_id=sid, start=now - 3600, end=now + 60, limit=50)
        ck("a date range around now", len(today["entries"]) == len(mine["entries"]))
        # the chain
        v = await a.call("xenia/activity/verify")
        for _ in range(100):
            if v["state"] != "checking":
                break
            v = await a.call("xenia/activity/verify")
        ck("the chain verifies", v["state"] == "intact" and v["last"] and v["last"] >= v["lines"], str(v)[:200])
        v2 = await a.call("xenia/activity/verify")
        ck("checked again: only what is new", v2["state"] == "intact" and v2["last"] >= v["last"])
        # needs attention
        att = await a.call("xenia/activity/attention")
        it = next((x for x in att["items"] if x["say"].startswith("Wrong codes were typed on Activity e2e")), None)
        ck("needs attention: the wrong codes", it is not None and it["count"] == 3, str([x["say"] for x in att["items"]])[:300])
        if it:
            await a.call("xenia/activity/dismiss", item=it["id"])
            att2 = await a.call("xenia/activity/attention")
            ck("dismissed: gone", all(x["id"] != it["id"] for x in att2["items"]))
            await a.call("xenia/activity/dismiss", item=it["id"], undo=True)
        # CSV
        async with s.get(f"{A}/api/xenia-activity.csv", params={"share_id": sid}, headers=a.h) as r:
            text = await r.text()
            ck("CSV download", r.status == 200 and r.headers.get("Content-Type", "").startswith("text/csv") and
               "attachment" in r.headers.get("Content-Disposition", ""))
        import csv as _csv
        import io as _io
        rows = list(_csv.reader(_io.StringIO(text.lstrip("\ufeff"))))
        ck("CSV: a header and the share's lines", rows[0][:5] == ["time", "local_time", "kind", "group", "sentence"]
           and len(rows) - 1 == len(mine["entries"]) and any(r_[4] == "Sam asked to turn on Living lamp" for r_ in rows[1:]), str(rows[:2]))
        async with s.get(f"{A}/api/xenia-activity.csv") as r:
            ck("CSV needs a login", r.status == 401)
        # keeping activity
        st0 = await a.call("xenia/activity/settings")
        ck("keep activity: 12 months by default, disk size", st0["retention"] == 12 and st0["bytes"] > 0 and
           st0["files"] >= 1, str(st0))
        st1 = await a.call("xenia/activity/settings", retention=24)
        ck("keep activity: changed", st1["retention"] == 24)
        await a.call("xenia/activity/settings", retention=12)
        last = (await a.call("xenia/activity", groups=["owner"], limit=2))["entries"]
        ck("the change is itself a line", last and last[0]["kind"] == "retention", str(last[:1]))
        small = await a.call("xenia/ledger", share_id=sid, limit=50)
        ck("the per-share ledger still answers", len(small["rows"]) >= len(mine["entries"]))
    finally:
        await a.call("xenia/revoke", share_id=sid)
    # Two people of one name, and the share removed afterwards: still told apart, still named.
    two = await a.call("xenia/create", label="Two Sams", kind="person", hours=2, auth=True,
                       entities=[{"entity_id": "light.living_lamp", "access": "control"}],
                       people=[{"name": "Sam"}, {"name": "Sam"}])
    ids = [p["id"] for p in two["people"]]
    for p in two["people"]:
        hh = holder_of(s, two)
        st, r = await hh.post("signin", {"code": p["code"]})
        hh.session = r.get("session")
        await hh.act("light.living_lamp", "turn_on" if p["id"] == ids[0] else "turn_off")
    await a.call("xenia/revoke", share_id=two["id"])
    await a.call("xenia/delete", share_id=two["id"])
    got = {}
    for i in ids:
        res = await a.call("xenia/activity", share_id=two["id"], limit=50)
        got[i] = [x for x in res["entries"] if (x.get("person") or {}).get("id") == i]
    ck("two people named Sam: each line belongs to one of them",
       len(got[ids[0]]) >= 2 and len(got[ids[1]]) >= 2 and not {x["pos"] for x in got[ids[0]]} & {x["pos"] for x in got[ids[1]]},
       str({k: len(v) for k, v in got.items()}))
    ck("a removed share's lines still say its name",
       all((x.get("share") or {}).get("label") == "Two Sams" for v in got.values() for x in v)
       and any("Two Sams" in x["say"] for v in got.values() for x in v), str([x["say"] for x in got[ids[0]]][:3]))


async def restart_checks(s, a: HA, b: HA, by_src):
    print("\n R. Restart A")
    # a fresh home share so B has something live across the restart
    home = await a.call("xenia/create", label="Restart link", kind="home", entities=[
        {"entity_id": "sensor.living_temperature", "access": "view"}])
    okc, _ = await connect(b, home["link"], "Restart link")
    ck("B connects the restart link", okc)
    await asyncio.sleep(3)
    stop_ha(HA_A)
    subprocess.run(["bash", os.path.join(DEV, "up.sh"), HA_A, str(PORT_A)], check=False)
    await asyncio.sleep(6)
    await a.connect()
    info = await a.call("xenia/info")
    ck("shares survive a restart", any(x["label"] == "Restart link" and x["status"] == "active"
                                       for x in info["shares"]))
    temp = next(x["entity_id"] for x in await b.states()
                if x["attributes"].get("shared_from") == "Restart link")
    await a.service("input_number", "set_value", entity_id="input_number.living_temp", value=25)
    ck("B reconnects by itself and follows again", await until(lambda: _is(b, temp, "25.0"), 70))

    print("\n T. A share edited on disk is refused")
    stop_ha(HA_A)
    p = os.path.join(DEV, HA_A, ".storage", "xenia.shares")
    with open(p, encoding="utf-8") as fh:
        doc = json.load(fh)
    target = next(x for x in doc["data"]["shares"] if x["id"] == home["id"])
    target["entities"][0]["access"] = "control"
    target["until"] = None
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    subprocess.run(["bash", os.path.join(DEV, "up.sh"), HA_A, str(PORT_A)], check=False)
    await asyncio.sleep(6)
    await a.connect()
    sid, secret = home["link"].split("/scifx-share/")[1].split("#k=")
    st, r = await Holder(s, A, sid, secret).get("state")
    ck("tampered share refused", st == 403 and r["code"] == "bad_signature", str((st, r)))


def stop_ha(d: str):
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine "
                    f"-like '*run_ha.py -c {d}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"],
                   check=False)
    time.sleep(2)


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--restart" in sys.argv)))
