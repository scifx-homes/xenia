"""Person sensors test on a TEST Home Assistant with the dev test camera and speakers (haV).

    python tools/e2e_visitors.py http://127.0.0.1:18190 <haV dir> [--keep]

Needs <haV dir>/dev_creds.json (onboard.py), and in that home's custom_components the dev-only
`testcam` (a WebRTC camera with two-way audio, camera.front_door) and `speakertest`
(media_player.kitchen_speaker). Fictional people only. Never point this at a real home.

Covers: a sign-in share gets sensor.<share>_<person>; Dad's page open -> on_page; a live view
-> watching (camera and camera_name attributes); microphone on -> talking and one `xenia_access` what=talk;
microphone off -> watching; live view closed -> on_page; page closed -> away within the
heartbeat; no code, session or address in the attributes; a person added/removed adds/removes
the sensor; a share without sign-in has a "Visitors" sensor; a share turned off makes its
sensors unavailable, and removing it removes them.

--keep leaves the "Porch" share (Dad, code 24681357) for a demo and prints its link.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import aiohttp

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18190"
DIR = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else os.path.join(
    os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"),
    "haV")
KEEP = "--keep" in sys.argv
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
DOOR, GARDEN, SPEAKER = "camera.front_door", "camera.garden", "media_player.kitchen_speaker"
DAD_CODE, SAM_CODE = "24681357", "13572468"
HEARTBEAT_S = 25
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {detail}"))


class WS:
    def __init__(self, s):
        self.s, self.n, self.ws = s, 0, None

    async def open(self):
        self.ws = await self.s.ws_connect(BASE + "/api/websocket")
        await self.ws.receive_json()
        await self.ws.send_json({"type": "auth", "access_token": TOK})
        assert (await self.ws.receive_json())["type"] == "auth_ok"

    async def call(self, msg):
        self.n += 1
        await self.ws.send_json({"id": self.n, **msg})
        while True:
            r = await self.ws.receive_json(timeout=30)
            if r.get("id") == self.n and r.get("type") == "result":
                return r


class Phone:
    """One share page: the API calls the page makes, and its /events stream."""

    def __init__(self, s, share_id, key):
        self.s, self.id, self.key = s, share_id, key
        self.session = None
        self.stream = None
        self.reader = None

    def hdr(self):
        h = {"X-Scifx-Key": self.key, "Content-Type": "application/json"}
        if self.session:
            h["X-Scifx-Session"] = self.session
        return h

    async def req(self, method, path, body=None):
        async with self.s.request(method, f"{BASE}/api/scifx-share/{self.id}{path}", headers=self.hdr(),
                                  data=None if body is None else json.dumps(body)) as r:
            try:
                b = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                b = {}
            return r.status, b or {}

    async def signin(self, code):
        st, b = await self.req("POST", "/signin", {"code": code})
        self.session = b.get("session")
        return st, b

    async def open_page(self):
        await self.req("GET", "/state?open=1")
        self.stream = await self.s.get(f"{BASE}/api/scifx-share/{self.id}/events", headers=self.hdr(),
                                       timeout=aiohttp.ClientTimeout(total=None, sock_read=None))

        async def eat():
            try:
                async for _ in self.stream.content.iter_any():
                    pass
            except Exception:  # noqa: BLE001
                pass
        self.reader = asyncio.create_task(eat())
        return self.stream.status

    async def close_page(self):
        if self.reader:
            self.reader.cancel()
        if self.stream:
            self.stream.close()


async def state(s, eid):
    async with s.get(f"{BASE}/api/states/{eid}", headers=OWNER) as r:
        return (await r.json()) if r.status == 200 else None


async def wait_state(s, eid, want, timeout=10.0):
    end = time.time() + timeout
    cur = None
    while time.time() < end:
        cur = await state(s, eid)
        if cur is not None and cur["state"] == want:
            return cur
        await asyncio.sleep(0.25)
    return cur


async def wait_gone(s, eid, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if await state(s, eid) is None:
            return True
        await asyncio.sleep(0.25)
    return False


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        ws = WS(s)
        await ws.open()
        r = await ws.call({"type": "labs/update", "domain": "camera", "preview_feature": "two_way_audio",
                           "enabled": True})
        ck("setup: two-way audio Labs feature on", r.get("success"), r)
        async with s.post(BASE + "/api/config/config_entries/flow", headers=OWNER, json={"handler": "xenia"}) as fr:
            f = await fr.json()
        if f.get("type") == "form":
            async with s.post(BASE + f"/api/config/config_entries/flow/{f['flow_id']}", headers=OWNER, json={}) as fr:
                f = await fr.json()
        ck("setup: Xenia is set up", f.get("type") in ("create_entry", "abort"), f)
        for _ in range(60):
            if (await ws.call({"type": "xenia/info"})).get("success"):
                break
            await asyncio.sleep(1)
        # Leftovers of an earlier run: turned off and removed, so names come out the same.
        r = await ws.call({"type": "xenia/info"})
        for row in (r.get("result") or {}).get("shares") or []:
            if row.get("label") in ("Porch", "Garden"):
                await ws.call({"type": "xenia/revoke", "share_id": row["id"]})
                await ws.call({"type": "xenia/delete", "share_id": row["id"]})

        # the owner's event bus, for `talk`
        evws = WS(s)
        await evws.open()
        await evws.call({"type": "subscribe_events", "event_type": "xenia_access"})
        events = []

        async def collect():
            try:
                while True:
                    m = await evws.ws.receive_json()
                    if m.get("type") == "event":
                        events.append(m["event"]["data"])
            except Exception:  # noqa: BLE001
                pass
        ev_task = asyncio.create_task(collect())

        async def make(label, ents, **kw):
            r = await ws.call({"type": "xenia/create", "label": label, "entities": ents, "no_end": True, **kw})
            if not r.get("success"):
                return r, None
            row = r["result"]
            return row, row["link"].split("#k=", 1)[1]

        print("\n1. A sign-in share: one sensor per person")
        porch, porch_key = await make("Porch", [{"entity_id": DOOR, "access": "talk"},
                                                {"entity_id": SPEAKER, "access": "announce"}],
                                      auth=True, people=[{"name": "Dad", "code": DAD_CODE}])
        ck("share: Porch made with Dad", porch_key, porch)
        dad_id = next(p["id"] for p in porch["people"] if p["name"] == "Dad")
        DAD = "sensor.porch_dad"
        cur = await wait_state(s, DAD, "away")
        ck("sensor: sensor.porch_dad is there, away", cur and cur["state"] == "away", cur)
        a = (cur or {}).get("attributes", {})
        ck("sensor: attributes name the share and the person",
           a.get("share") == "Porch" and a.get("share_id") == porch["id"] and a.get("person") == "Dad"
           and a.get("camera") is None and a.get("camera_name") is None and a.get("since"), a)
        ck("sensor: an enum with the four states",
           a.get("device_class") == "enum" and a.get("options") == ["away", "on_page", "watching", "talking"], a)

        print("\n2. Dad visits")
        dad = Phone(s, porch["id"], porch_key)
        st, _ = await dad.signin(DAD_CODE)
        ck("page: Dad signs in", st == 200 and dad.session)
        st = await dad.open_page()
        ck("page: his page's stream is open", st == 200, st)
        cur = await wait_state(s, DAD, "on_page", 5)
        ck("sensor: page open -> on_page", cur and cur["state"] == "on_page", cur)
        ck("sensor: last_seen is set", cur and cur["attributes"].get("last_seen"), cur)
        st, b = await dad.req("POST", "/live", {"entity_id": DOOR})
        ck("live: Dad starts live view (talk over WebRTC)", st == 200 and b.get("talk") == "webrtc", (st, b))
        lid = b.get("session")
        cur = await wait_state(s, DAD, "watching", 5)
        ck("sensor: live view -> watching, with the camera",
           cur and cur["state"] == "watching" and cur["attributes"].get("camera") == DOOR, cur)
        async with s.get(f"{BASE}/api/states/{DOOR}", headers=OWNER) as r:
            door_name = ((await r.json()).get("attributes") or {}).get("friendly_name") or DOOR
        ck("sensor: camera_name is the camera's friendly name",
           cur and cur["attributes"].get("camera_name") == door_name, (door_name, cur))
        n_talk = len([e for e in events if e.get("what") == "talk"])
        st, _ = await dad.req("POST", f"/live/{lid}/alive", {"talking": True})
        cur = await wait_state(s, DAD, "talking", 5)
        ck("sensor: microphone on -> talking", cur and cur["state"] == "talking"
           and cur["attributes"].get("camera") == DOOR, cur)
        await asyncio.sleep(0.5)
        talks = [e for e in events if e.get("what") == "talk"]
        ck("event: one xenia_access what=talk, with who and the camera",
           len(talks) == n_talk + 1 and talks[-1].get("who") == "Dad" and talks[-1].get("entity_id") == DOOR
           and talks[-1].get("share") == porch["id"], talks)
        await dad.req("POST", f"/live/{lid}/alive", {"talking": True})
        await asyncio.sleep(0.5)
        ck("event: still talking on the next ping is not a new event",
           len([e for e in events if e.get("what") == "talk"]) == n_talk + 1)
        await dad.req("POST", f"/live/{lid}/alive", {"talking": False})
        cur = await wait_state(s, DAD, "watching", 5)
        ck("sensor: microphone off -> watching", cur and cur["state"] == "watching", cur)
        await dad.req("POST", f"/live/{lid}/close", {})
        cur = await wait_state(s, DAD, "on_page", 5)
        ck("sensor: live view closed -> on_page", cur and cur["state"] == "on_page", cur)
        text = json.dumps(cur)
        ck("privacy: no code, session or address in the sensor",
           DAD_CODE not in text and dad.session not in text and "127.0.0.1" not in text, cur)
        t0 = time.time()
        await dad.close_page()
        cur = await wait_state(s, DAD, "away", HEARTBEAT_S + 10)
        ck(f"sensor: page closed -> away within the heartbeat ({time.time() - t0:.0f} s)",
           cur and cur["state"] == "away", cur)

        print("\n3. People come and go")
        r = await ws.call({"type": "xenia/person_add", "share_id": porch["id"], "name": "Sam", "code": SAM_CODE})
        ck("people: Sam added", r.get("success"), r)
        sam_id = next(p["id"] for p in r["result"]["people"] if p["name"] == "Sam")
        cur = await wait_state(s, "sensor.porch_sam", "away")
        ck("sensor: sensor.porch_sam appears", cur and cur["state"] == "away", cur)
        r = await ws.call({"type": "xenia/person_remove", "share_id": porch["id"], "person_id": sam_id})
        ck("people: Sam removed", r.get("success"), r)
        ck("sensor: sensor.porch_sam is removed", await wait_gone(s, "sensor.porch_sam"))
        r = await ws.call({"type": "config/entity_registry/get", "entity_id": "sensor.porch_sam"})
        ck("sensor: ... from the entity registry too", not r.get("success"), r)
        ck("sensor: Dad's is still there", (await state(s, DAD) or {}).get("state") == "away")

        print("\n4. A share without sign-in: Visitors")
        garden, garden_key = await make("Garden", [{"entity_id": GARDEN, "access": "view"}])
        V = "sensor.garden_visitors"
        cur = await wait_state(s, V, "away")
        ck("sensor: sensor.garden_visitors is there, away", cur and cur["state"] == "away"
           and cur["attributes"].get("person") is None, cur)
        anyone = Phone(s, garden["id"], garden_key)
        await anyone.open_page()
        cur = await wait_state(s, V, "on_page", 5)
        ck("sensor: someone with the link opens it -> on_page", cur and cur["state"] == "on_page", cur)
        await anyone.close_page()
        cur = await wait_state(s, V, "away", HEARTBEAT_S + 10)
        ck("sensor: closed -> away", cur and cur["state"] == "away", cur)

        print("\n5. Turned off, then removed")
        if not KEEP:
            dad2 = Phone(s, porch["id"], porch_key)
            await dad2.signin(DAD_CODE)
            await dad2.open_page()
            await wait_state(s, DAD, "on_page", 5)
            await ws.call({"type": "xenia/revoke", "share_id": porch["id"]})
            cur = await wait_state(s, DAD, "unavailable", 5)
            ck("sensor: share turned off -> unavailable", cur and cur["state"] == "unavailable", cur)
            await dad2.close_page()
            r = await ws.call({"type": "xenia/delete", "share_id": porch["id"]})
            ck("share: removed", r.get("success"), r)
            ck("sensor: removed with the share", await wait_gone(s, DAD))
            r = await ws.call({"type": "config/device_registry/list"})
            ck("device: the share's device is gone too",
               not any(d.get("name") == "Porch" for d in r.get("result") or []), r.get("result"))
        await ws.call({"type": "xenia/revoke", "share_id": garden["id"]})
        await ws.call({"type": "xenia/delete", "share_id": garden["id"]})
        ck("sensor: Visitors removed with its share", await wait_gone(s, V))
        if KEEP:
            print(f"\nKept for the demo: share Porch ({porch['id']}), Dad's code {DAD_CODE}, sensor {DAD}")
            print("Link:", porch["link"])
        ev_task.cancel()
    ok = sum(results)
    print(f"\n{ok} of {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
