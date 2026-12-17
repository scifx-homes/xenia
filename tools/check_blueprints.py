"""Load each Xenia blueprint into a running test home as an automation, fire its trigger, and
check the automation ran with the right message.

    python tools/check_blueprints.py      # needs the test home B (:18124)

The blueprints are copied into the home's blueprints folder; the automations made from them are
removed again at the end.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2e_xenia import B, DEV, HA, HA_B, ck, creds, results, until  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "blueprints", "automation", "xenia")
DST = os.path.join(DEV, HA_B, "blueprints", "automation", "xenia")


async def automation(h: HA, aid: str, body: dict) -> int:
    async with h.s.post(f"{h.base}/api/config/automation/config/{aid}", headers=h.h, json=body) as r:
        return r.status


async def drop(h: HA, aid: str) -> None:
    async with h.s.delete(f"{h.base}/api/config/automation/config/{aid}", headers=h.h) as r:
        await r.read()


async def fire(h: HA, event: str, data: dict) -> None:
    async with h.s.post(f"{h.base}/api/events/{event}", headers=h.h, json=data) as r:
        assert r.status == 200, await r.text()


async def main() -> int:
    os.makedirs(DST, exist_ok=True)
    for f in os.listdir(SRC):
        shutil.copy(os.path.join(SRC, f), DST)
    async with aiohttp.ClientSession() as s:
        b = HA(B, creds(HA_B)["token"], s)
        await b.connect()
        from e2e_two_house import Tap
        tap = await Tap(b, "xenia_bp_ran").start()
        ran = lambda: [e["data"] for e in tap.of("xenia_bp_ran")]  # noqa: E731
        then = lambda name: [{"event": "xenia_bp_ran", "event_data": {"bp": name, "message": "{{ message }}"}}]  # noqa: E731
        made = []
        try:
            print("\n Shared device used")
            aid = "xenia_bp_used"
            made.append(aid)
            ck("loads", await automation(b, aid, {"alias": "bp used", "use_blueprint": {
                "path": "xenia/shared_device_used.yaml",
                "input": {"devices": ["lock.front_door_lock"], "alert_action": then("used")}}}) == 200)
            await asyncio.sleep(1.5)
            await fire(b, "xenia_access", {"what": "act", "who": "Tester", "label": "Weekend",
                                           "entity_id": "lock.front_door_lock", "action": "unlock"})
            await fire(b, "xenia_access", {"what": "act", "who": "Tester", "label": "Weekend",
                                           "entity_id": "light.other", "action": "turn_on"})
            await fire(b, "xenia_access", {"what": "open", "label": "Weekend"})
            ok = await until(lambda: _v([x for x in ran() if x["bp"] == "used"]), 5)
            got = [x for x in ran() if x["bp"] == "used"]
            ck("runs for the chosen device, with the message", bool(ok) and "Tester used unlock on" in got[0]["message"]
               and "through Weekend" in got[0]["message"], str(got))
            await asyncio.sleep(1)
            ck("and only for it (not another device, not an open)", len([x for x in ran() if x["bp"] == "used"]) == 1,
               str(ran()))

            print("\n Linked home unreachable")
            aid = "xenia_bp_unreach"
            made.append(aid)
            ck("loads", await automation(b, aid, {"alias": "bp unreach", "use_blueprint": {
                "path": "xenia/linked_home_unreachable.yaml",
                "input": {"alert_action": then("unreach")}}}) == 200)
            await asyncio.sleep(1.5)
            await fire(b, "xenia_link_unreachable", {"link_id": "x", "home": "Mum's", "entity_id": "lock.front_door_lock",
                                                     "action": "lock", "by": "Sam"})
            await fire(b, "xenia_link_unreachable", {"link_id": "x", "home": "Mum's", "entity_id": "lock.front_door_lock",
                                                     "action": "lock", "by": None})
            await until(lambda: _v([x for x in ran() if x["bp"] == "unreach"]), 5)
            await asyncio.sleep(1)
            got = [x for x in ran() if x["bp"] == "unreach"]
            ck("runs once: for the automation, not for the person who saw the error", len(got) == 1, str(got))
            ck("says what was not done and why", bool(got) and got[0]["message"].startswith("lock on ")
               and "Mum's could not be reached" in got[0]["message"], str(got))

            print("\n Share ending soon")
            sensor = "sensor.xenia_bp_test_connection"
            end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3 * 3600))
            async with s.post(f"{b.base}/api/states/{sensor}", headers=b.h, json={
                    "state": "live", "attributes": {"home": "Mum's", "share": "Weekend",
                                                    "ends_at": None}}) as r:
                await r.read()
            aid = "xenia_bp_ending"
            made.append(aid)
            st = await automation(b, aid, {"alias": "bp ending", "use_blueprint": {
                "path": "xenia/share_ending_soon.yaml",
                "input": {"connection": sensor, "hours": 24, "alert_action": then("ending")}}})
            ck("loads", st == 200, f"HTTP {st}")
            await asyncio.sleep(1.5)
            async with s.post(f"{b.base}/api/states/{sensor}", headers=b.h, json={
                    "state": "live", "attributes": {"home": "Mum's", "share": "Weekend", "ends_at": end}}) as r:
                await r.read()
            ok = await until(lambda: _v([x for x in ran() if x["bp"] == "ending"]), 6)
            got = [x for x in ran() if x["bp"] == "ending"]
            ck("runs when the end comes within the hours chosen", bool(ok), str(got))
            ck("says the share, the home and when", bool(got) and got[0]["message"].startswith("Weekend from Mum's ends in "),
               str(got))
        finally:
            for aid in made:
                await drop(b, aid)
            async with s.delete(f"{b.base}/api/states/sensor.xenia_bp_test_connection", headers=b.h) as r:
                await r.read()
            await tap.stop()
    n_ok = sum(1 for r in results if r[1])
    print(f"\n{n_ok}/{len(results)} blueprint checks pass")
    return 0 if n_ok == len(results) else 1


async def _v(v):
    return v


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
