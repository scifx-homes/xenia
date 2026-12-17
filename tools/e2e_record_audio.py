"""Doorbell sound repair test on a TEST Home Assistant (haV) with the dev-only fake Reolink.

    python tools/e2e_record_audio.py http://127.0.0.1:18190 <haV dir>

Needs <haV dir>/dev_creds.json (onboard.py), and in that home's custom_components the dev-only
fake `reolink` (camera.yard, with with a "Record audio" switch on its own
device). Fictional names only. Never point this at a real home.

Covers: Record audio off on a Reolink camera shared to talk -> one repair, named after the
camera, with the switch and the share; switch on -> the repair goes; off again -> back; the
repair's fix turns the switch on; the camera leaves the share -> the repair goes; back in to
watch (it has two-way audio) -> back; a share turned off -> no repair.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import aiohttp

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18190"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
    os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"),
    "haV")
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
CAM, SW = "camera.yard", "switch.yard_record_audio"
ISSUE = "record_audio_" + CAM
LABEL = "Yard gate"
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


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        ws = WS(s)
        await ws.open()

        async def issues():
            r = await ws.call({"type": "repairs/list_issues"})
            return {i["issue_id"]: i for i in (r.get("result") or {}).get("issues") or []
                    if i.get("domain") == "xenia" and i["issue_id"].startswith("record_audio_")}

        async def wait_issue(iid, there, secs=8.0):
            end = time.time() + secs
            cur = {}
            while time.time() < end:
                cur = await issues()
                if (iid in cur) == there:
                    return cur
                await asyncio.sleep(0.25)
            return cur

        async def switch(service, eid):
            async with s.post(f"{BASE}/api/services/switch/{service}", headers=OWNER, json={"entity_id": eid}) as r:
                return r.status

        async def sw_state(eid):
            async with s.get(f"{BASE}/api/states/{eid}", headers=OWNER) as r:
                return (await r.json()).get("state") if r.status == 200 else None

        for _ in range(60):
            if (await ws.call({"type": "xenia/info"})).get("success"):
                break
            await asyncio.sleep(1)
        r = await ws.call({"type": "xenia/info"})
        for row in (r.get("result") or {}).get("shares") or []:
            if row.get("label") == LABEL:
                await ws.call({"type": "xenia/revoke", "share_id": row["id"]})
                await ws.call({"type": "xenia/delete", "share_id": row["id"]})
        for _ in range(40):
            if await sw_state(SW) is not None:
                break
            await asyncio.sleep(0.5)
        await switch("turn_on", SW)
        ck("setup: the fake Reolink yard camera's Record audio switch is there, on", await sw_state(SW) == "on")
        busy = [row["label"] for row in (r.get("result") or {}).get("shares") or []
                if row.get("status") == "active" and CAM in [e.get("entity_id") for e in row.get("entities") or []]]
        ck("setup: no other share on the yard camera", not busy, busy)
        cur = await wait_issue(ISSUE, False)
        ck("setup: no Record audio repair to start with", not cur, cur)

        print("\n1. Record audio off on a shared doorbell")
        r = await ws.call({"type": "xenia/create", "label": LABEL, "no_end": True, "auth": True,
                           "people": [{"name": "Jordan", "code": "97531864"}],
                           "entities": [{"entity_id": CAM, "access": "talk"}]})
        ck("share: Yard gate made with the yard camera (talk)", r.get("success"), r)
        share = r.get("result") or {}
        cur = await wait_issue(ISSUE, False, 1.5)
        ck("repair: none while Record audio is on", ISSUE not in cur, cur)
        await switch("turn_off", SW)
        cur = await wait_issue(ISSUE, True)
        i = cur.get(ISSUE) or {}
        ck("repair: Record audio off -> a repair for the yard camera", i, cur)
        ph = i.get("translation_placeholders") or {}
        ck("repair: it names the camera, the switch and the share",
           i.get("translation_key") == "record_audio" and ph.get("camera") == "Yard"
           and ph.get("switch") == "Yard Record audio" and ph.get("shares") == LABEL, i)
        ck("repair: a warning, with a fix", i.get("severity") == "warning" and i.get("is_fixable"), i)

        print("\n2. Turned on, and off again")
        await switch("turn_on", SW)
        cur = await wait_issue(ISSUE, False)
        ck("repair: Record audio on -> gone", ISSUE not in cur, cur)
        await switch("turn_off", SW)
        cur = await wait_issue(ISSUE, True)
        ck("repair: off again -> back", ISSUE in cur, cur)

        print("\n3. The fix turns it on")
        async with s.post(f"{BASE}/api/repairs/issues/fix", headers=OWNER,
                          json={"handler": "xenia", "issue_id": ISSUE}) as fr:
            f = await fr.json()
        ck("fix: a confirm step, with the camera in it",
           f.get("type") == "form" and f.get("step_id") == "confirm"
           and (f.get("description_placeholders") or {}).get("camera") == "Yard", f)
        async with s.post(f"{BASE}/api/repairs/issues/fix/{f.get('flow_id')}", headers=OWNER, json={}) as fr:
            f2 = await fr.json()
        ck("fix: done", f2.get("type") == "create_entry", f2)
        ck("fix: the switch is on", await sw_state(SW) == "on")
        cur = await wait_issue(ISSUE, False)
        ck("fix: the repair is gone", ISSUE not in cur, cur)

        print("\n4. The camera leaves the share")
        await switch("turn_off", SW)
        cur = await wait_issue(ISSUE, True)
        ck("repair: back while it is shared and off", ISSUE in cur, cur)
        r = await ws.call({"type": "xenia/update", "share_id": share.get("id"),
                           "entities": [{"entity_id": "light.porch_light", "access": "view"}]})
        ck("share: the camera taken out", r.get("success"), r)
        cur = await wait_issue(ISSUE, False)
        ck("repair: the camera left the share -> gone", ISSUE not in cur, cur)
        r = await ws.call({"type": "xenia/update", "share_id": share.get("id"),
                           "entities": [{"entity_id": CAM, "access": "watch"}]})
        cur = await wait_issue(ISSUE, True)
        ck("repair: back in to watch (the camera has two-way audio) -> back", ISSUE in cur, cur)

        print("\n5. The share is turned off")
        await ws.call({"type": "xenia/revoke", "share_id": share.get("id")})
        cur = await wait_issue(ISSUE, False)
        ck("repair: share turned off -> gone", ISSUE not in cur, cur)
        await ws.call({"type": "xenia/delete", "share_id": share.get("id")})
        await switch("turn_on", SW)
    ok = sum(results)
    print(f"\n{ok} of {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
