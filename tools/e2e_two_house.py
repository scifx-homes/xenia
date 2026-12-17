"""The two-house test (a release gate), simulated at home.

    python tools/e2e_two_house.py            # scenarios 1-8 and 10
    python tools/e2e_two_house.py --restart  # also 7b: B restarts after the end and stays ended

Home B reaches Home A ONLY through a cable this script owns: a TCP proxy on 127.0.0.1:18223.
"Cutting B's internet" closes every connection on the cable and makes it refuse new ones;
"silent" makes it accept and never answer (a dead route). Both homes keep running.

What this does NOT prove (it still needs the real two-house run with a second house):
real TLS and certificates, Nabu Casa or a reverse proxy, NAT, trusted_proxies and the real
source address, two different clocks (scenario 9), HA OS backups (scenario 11).

Needs .dev/haA and .dev/haB running (.dev/up.sh) and onboarded. Nothing here touches a real house.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2e_xenia import A, B, DEV, HA, HA_A, HA_B, PORT_A, PORT_B, _is, ck, connect, creds, ensure_owner, results, stop_ha, until  # noqa: E402

CABLE = int(os.environ.get("XENIA_CABLE_PORT") or 18223)   # the cuttable wire in front of A


class Cable:
    """A WAN between B and A that the test can unplug."""

    def __init__(self, port: int, to_port: int):
        self.port, self.to = port, to_port
        self.mode = "up"            # up | cut | silent
        self.conns: set[asyncio.StreamWriter] = set()
        self.server = None
        self.passed = 0             # connections let through, for the report

    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", self.port)

    async def stop(self):
        self._drop()
        self.server.close()
        await self.server.wait_closed()

    def _drop(self):
        for w in list(self.conns):
            w.close()
        self.conns.clear()

    def cut(self):
        self.mode = "cut"
        self._drop()

    def silent(self):
        self.mode = "silent"
        self._drop()

    def up(self):
        self.mode = "up"

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter):
        if self.mode == "cut":
            w.close()
            return
        self.conns.add(w)
        if self.mode == "silent":
            try:
                await r.read()      # swallow, never answer
            finally:
                self.conns.discard(w)
            return
        try:
            ur, uw = await asyncio.open_connection("127.0.0.1", self.to)
        except OSError:
            w.close()
            self.conns.discard(w)
            return
        self.passed += 1
        self.conns.add(uw)

        async def pipe(src, dst):
            try:
                while (b := await src.read(65536)):
                    if self.mode != "up":
                        break
                    dst.write(b)
                    await dst.drain()
            except (OSError, asyncio.CancelledError):
                pass
            finally:
                dst.close()

        await asyncio.gather(pipe(r, uw), pipe(ur, w))
        self.conns.discard(w)
        self.conns.discard(uw)


def via_cable(link: str) -> str:
    return link.replace(f"127.0.0.1:{PORT_A}", f"127.0.0.1:{CABLE}", 1)


async def status(b: HA, link_id: str) -> dict:
    return next((x for x in (await b.call("xenia/info"))["links"] if x["link_id"] == link_id), {})


async def status_is(b: HA, link_id: str, *want: str):
    return (await status(b, link_id)).get("status") in want


async def mirrors(b: HA, title: str) -> dict:
    return {x["attributes"]["shared_entity"]: x["entity_id"] for x in await b.states()
            if x["attributes"].get("shared_from") == title}


async def rows(a: HA, sid: str) -> list[dict]:
    return (await a.call("xenia/ledger", share_id=sid, limit=500))["rows"]


async def has_row(a: HA, sid: str, what: str, code: str | None = None, since: float = 0):
    for x in await rows(a, sid):
        at = x.get("at")
        t = at if isinstance(at, (int, float)) else 0
        if x.get("what") == what and (code is None or x.get("code") == code) and (not since or not t or t >= since):
            return True
    return False


async def acts_between(a: HA, sid: str, t0: float, t1: float) -> int:
    n = 0
    for x in await rows(a, sid):
        at = x.get("at")
        if x.get("what") == "act" and isinstance(at, (int, float)) and t0 <= at <= t1:
            n += 1
    return n


async def b_service(b: HA, dom: str, svc: str, eid: str) -> int:
    async with b.s.post(f"{b.base}/api/services/{dom}/{svc}", headers=b.h, json={"entity_id": eid}) as r:
        return r.status


async def pair(a: HA, b: HA, label: str, until_s: float | None, people=None, code=None):
    kw = {"label": label, "kind": "home", "entities": [
        {"entity_id": "light.living_lamp", "access": "control"},
        {"entity_id": "sensor.living_temperature", "access": "view"},
        {"entity_id": "lock.front_door_lock", "access": "control"}]}
    if until_s:
        kw["until"] = time.time() + until_s
    if people:
        kw["auth"] = True
        kw["people"] = people
    sh = await a.call("xenia/create", **kw)
    ok, res = await connect(b, via_cable(sh["link"]), label, code)
    if not ok:
        return sh, None, {}
    await until(lambda: _n3(b, label), 20)
    return sh, res["link_id"], await mirrors(b, label)


class Tap:
    """Collects Home Assistant events of some types on a second websocket."""
    def __init__(self, h: HA, *types: str) -> None:
        self.h, self.types, self.got = h, types, []

    async def start(self) -> "Tap":
        self.c = HA(self.h.base, self.h.tok, self.h.s)
        await self.c.connect()
        for i, t in enumerate(self.types, 1):
            await self.c.ws.send_json({"id": i, "type": "subscribe_events", "event_type": t})
        self.task = asyncio.create_task(self._read())
        return self

    async def _read(self) -> None:
        async for msg in self.c.ws:
            d = msg.json()
            if d.get("type") == "event":
                self.got.append(d["event"])

    def of(self, t: str) -> list[dict]:
        return [e for e in self.got if e.get("event_type") == t]

    async def stop(self) -> None:
        self.task.cancel()
        await self.c.ws.close()


async def b_service_said(b: HA, dom: str, svc: str, eid: str, **data) -> tuple[int, str]:
    """A service call the way the frontend makes it (websocket), so the refusal's words come back
    on every Home Assistant version (the REST API of 2026.9 answers a refusal with a bare 500)."""
    try:
        await b.call("call_service", domain=dom, service=svc, service_data=data, target={"entity_id": eid})
        return 200, ""
    except RuntimeError as err:
        e = err.args[0] if err.args and isinstance(err.args[0], dict) else {}
        return 400, str(e.get("message") or err)


async def link_sensor(b: HA, title: str) -> dict:
    return next((x for x in await b.states() if x["entity_id"].startswith("sensor.")
                 and x["attributes"].get("share") == title and "reason" in x["attributes"]), {})


async def set_alert_script(h: HA, script: str | None) -> bool:
    """Xenia -> Configure -> Alerts, through the options flow, as a person would."""
    eid = (await h.entries())[0]["entry_id"]
    async with h.s.post(f"{h.base}/api/config/config_entries/options/flow", headers=h.h,
                        json={"handler": eid}) as r:
        fid = (await r.json())["flow_id"]
    async with h.s.post(f"{h.base}/api/config/config_entries/options/flow/{fid}", headers=h.h,
                        json={"next_step_id": "alerts"}) as r:
        await r.json()
    async with h.s.post(f"{h.base}/api/config/config_entries/options/flow/{fid}", headers=h.h,
                        json={"notify_script": script} if script else {}) as r:
        return (await r.json()).get("type") == "create_entry"


async def make_alert_script(h: HA) -> None:
    """A stand-in for the owner's own alert script: it fires an event with what it got."""
    async with h.s.post(f"{h.base}/api/config/script/config/xenia_e2e_alert", headers=h.h, json={
            "alias": "Xenia e2e alert", "mode": "queued",
            "sequence": [{"event": "xenia_e2e_alert_ran", "event_data": {
                "title": "{{ title }}", "message": "{{ message }}", "tag": "{{ tag }}",
                "importance": "{{ importance }}"}}]}) as r:
        assert r.status == 200, await r.text()
    assert await until(lambda: _exists(h, "script.xenia_e2e_alert"), 10), (
        "script.xenia_e2e_alert did not appear: the test home needs `script: !include scripts.yaml`")


async def _exists(h: HA, eid: str) -> bool:
    async with h.s.get(f"{h.base}/api/states/{eid}", headers=h.h) as r:
        return r.status == 200


async def _running(h: HA) -> bool:
    async with h.s.get(f"{h.base}/api/config", headers=h.h) as r:
        return r.status == 200 and (await r.json()).get("state") == "RUNNING"


async def _ok(v):
    return v


async def _n3(b, label):
    return len(await mirrors(b, label)) >= 3


async def main(restart: bool) -> int:
    cable = Cable(CABLE, PORT_A)
    await cable.start()
    made: list[str] = []
    async with aiohttp.ClientSession() as s:
        a = HA(A, creds(HA_A)["token"], s)
        b = HA(B, creds(HA_B)["token"], s)
        await a.connect()
        await b.connect()
        # "answers on http" is not "started": template devices follow their sources only once HA runs
        for h in (a, b):
            ck(f"{h.base[-5:]} has finished starting", await until(lambda h=h: _running(h), 120))
        await ensure_owner(a)
        await ensure_owner(b)
        await a.service("lock", "lock", entity_id="lock.front_door_lock")
        try:
            # ---------------------------------------------------------------- 1-4
            print("\n 1. Pair over the cable, with sign-in")
            sh, lid, m = await pair(a, b, "Two-house test", 30 * 60,
                                    people=[{"name": "Tester", "code": "2house-2026"}], code="2house-2026")
            made.append(sh["id"])
            ck("B connects through the cable with Tester's code", lid is not None)
            ck("B gets a device per shared thing (3)", len(m) == 3, str(m))
            ck("B says Connected (live)", await until(lambda: status_is(b, lid, "live"), 15))
            ck("A logs the sign-in", await has_row(a, sh["id"], "signin"))
            ck("traffic really goes through the cable", cable.passed > 0)
            lamp, temp, lock = (m.get("light.living_lamp"), m.get("sensor.living_temperature"),
                                m.get("lock.front_door_lock"))

            print("\n 2. Read")
            await a.service("input_number", "set_value", entity_id="input_number.living_temp", value=21.5)
            ck("A's sensor change reaches B", await until(lambda: _is(b, temp, "21.5"), 10))

            print("\n 3. Control a light")
            await a.service("light", "turn_off", entity_id="light.living_lamp")
            await until(lambda: _is(b, lamp, "off"), 6)
            await b_service(b, "light" if lamp.startswith("light.") else "switch", "turn_on", lamp)
            ck("B turns A's lamp on", await until(lambda: _is(a, "light.living_lamp", "on"), 8))
            ck("A logs act by Tester", await until(lambda: _act_by(a, sh["id"], "Tester"), 5))

            print("\n 4. Lock grant used")
            b4 = await b.state(lock)
            st4 = await b_service_said(b, "lock", "unlock", lock)
            ck("B unlocks A's door", await until(lambda: _is(a, "lock.front_door_lock", "unlocked"), 8),
               f"HTTP {st4[0]} {st4[1][:200]} A={(await a.state('lock.front_door_lock'))['state']} B-before={b4.get('state')} rows={[{k: r.get(k) for k in ('what', 'action', 'code', 'say')} for r in (await rows(a, sh['id']))[:4]]}")
            await b_service(b, "lock", "lock", lock)
            ck("and locks it again", await until(lambda: _is(a, "lock.front_door_lock", "locked"), 8))

            print("\n 4a. Alerts through the owner's own script (P1)")
            await make_alert_script(a)
            ck("A picks its alert script under Configure -> Alerts", await set_alert_script(a, "script.xenia_e2e_alert"))
            tap_a = await Tap(a, "xenia_e2e_alert_ran").start()
            await b_service(b, "lock", "unlock", lock)
            ran = await until(lambda: _ok(bool(tap_a.of("xenia_e2e_alert_ran"))), 8)
            ev = (tap_a.of("xenia_e2e_alert_ran") or [{}])[0].get("data", {})
            ck("an unlock from B runs A's script, not a notification", ran, str(ev))
            ck("with title, plain message, tag and importance",
               ev.get("title") == "Xenia: shared device used" and "**" not in ev.get("message", "**")
               and ev.get("tag", "").startswith("xenia_") and ev.get("importance") == "important", str(ev))
            await b_service(b, "lock", "lock", lock)
            await until(lambda: _is(a, "lock.front_door_lock", "locked"), 8)
            ck("A clears the script: back to Home Assistant notifications", await set_alert_script(a, None))
            await tap_a.stop()

            print("\n 4b. The connection sensor (P3)")
            conn = await link_sensor(b, "Two-house test")
            ck("B has a Connection sensor for the link, Connected", conn.get("state") == "live", str(conn)[:200])
            ck("it says which home and when the share ends",
               bool(conn.get("attributes", {}).get("home")) and bool(conn.get("attributes", {}).get("ends_at")),
               str(conn.get("attributes")))

            # ---------------------------------------------------------------- 4c
            await kinds(a, b, made)

            # ---------------------------------------------------------------- 8
            print("\n 8. A unreachable while B tries (cable cut), then back")
            tap_b = await Tap(b, "xenia_link_unreachable", "xenia_link_status").start()
            cable.cut()
            t_cut = time.time()
            ck("B's lock shows unknown, never a stale 'locked' (P2)",
               await until(lambda: _is(b, lock, "unknown"), 40))
            ck("B's temperature drops its value too", await until(lambda: _is(b, temp, "unknown"), 5))
            conn = await link_sensor(b, "Two-house test")
            ck("B's Connection sensor says offline, with when it was last seen",
               conn.get("state") == "offline" and bool(conn.get("attributes", {}).get("last_seen")), str(conn)[:200])
            ck("xenia_link_status fired: live -> offline",
               any(e["data"].get("status") == "offline" and e["data"].get("was") == "live"
                   for e in tap_b.of("xenia_link_status")))
            # TH-1 fixed: the lock stays available, so the tap reaches Xenia and fails loudly.
            code, said = await b_service_said(b, "lock", "unlock", lock)
            ck("B's unlock fails at once with 'Could not reach'", code >= 400 and "Could not reach" in said,
               f"{code} {said[:160]}")
            ck("and fires xenia_link_unreachable for automations",
               await until(lambda: _ok(any(e["data"].get("entity_id") == lock and e["data"].get("action") == "unlock"
                                       for e in tap_b.of("xenia_link_unreachable"))), 5))
            await b_service(b, "light" if lamp.startswith("light.") else "switch", "turn_off", lamp)
            await asyncio.sleep(3)
            cable.up()
            ck("B comes back to live by itself", await until(lambda: status_is(b, lid, "live"), 75))
            ck("B's lock shows A's real state again", await until(lambda: _is(b, lock, "locked"), 10))
            ck("xenia_link_status fired: back to live",
               await until(lambda: _ok(any(e["data"].get("status") == "live" for e in tap_b.of("xenia_link_status"))), 5))
            await tap_b.stop()
            await asyncio.sleep(3)
            ck("no late unlock at A after the cable is back",
               (await a.state("lock.front_door_lock"))["state"] == "locked")
            ck("A's history has no act in the cut minutes", await acts_between(a, sh["id"], t_cut, time.time()) == 0)

            print("\n 8s. A route that swallows packets (silent), then back")
            cable.silent()
            ck("silent route: B shows the lock unknown", await until(lambda: _is(b, lock, "unknown"), 75))
            t0 = time.time()
            code, said = await b_service_said(b, "lock", "unlock", lock)
            ck("silent route: an unlock fails loudly within 10 s, not a hang",
               code >= 400 and "Could not reach" in said and time.time() - t0 < 10, f"{code} {time.time() - t0:.1f}s")
            cable.up()
            ck("B recovers from the silent route", await until(lambda: status_is(b, lid, "live"), 90))

            # ---------------------------------------------------------------- 5
            print("\n 5. Lock grant expires while B is offline")
            sh5, lid5, m5 = await pair(a, b, "Expires offline", 25)
            made.append(sh5["id"])
            ck("5: connected", lid5 is not None and await until(lambda: status_is(b, lid5, "live"), 15))
            cable.cut()
            await asyncio.sleep(32)                     # the end passes while B can't reach A
            ck("5: while cut, B's lock is unknown", await _is(b, m5["lock.front_door_lock"], "unknown"))
            cable.up()
            ck("5: on return B says ended (expired), final",
               await until(lambda: status_is(b, lid5, "expired"), 75), str(await status(b, lid5)))
            await asyncio.sleep(2)
            ck("5: still ended a while later (no flapping)", await status_is(b, lid5, "expired"))
            st = await b_service(b, "lock", "unlock", m5["lock.front_door_lock"])
            ck("5: unlock from B is refused", (await a.state("lock.front_door_lock"))["state"] == "locked", f"HTTP {st}")
            ck("5: A logged the refusal (expired)", await until(lambda: has_row(a, sh5["id"], "refused", "expired"), 5))

            print("\n 5b. Expires while B is online")
            sh6, lid6, m6 = await pair(a, b, "Expires online", 15)
            made.append(sh6["id"])
            ck("5b: B ends by itself within ~25 s of the end",
               await until(lambda: status_is(b, lid6, "expired"), 50), str(await status(b, lid6)))
            st = await b_service(b, "lock", "unlock", m6["lock.front_door_lock"])
            ck("5b: no unlock after the end", (await a.state("lock.front_door_lock"))["state"] == "locked")

            # ---------------------------------------------------------------- 6
            print("\n 6. Lock grant revoked while B is offline")
            sh7, lid7, m7 = await pair(a, b, "Revoked offline", None)
            made.append(sh7["id"])
            ck("6: connected", lid7 is not None and await until(lambda: status_is(b, lid7, "live"), 15))
            cable.cut()
            await a.call("xenia/revoke", share_id=sh7["id"])
            await asyncio.sleep(3)
            cable.up()
            ck("6: on return B says the owner turned it off",
               await until(lambda: status_is(b, lid7, "revoked"), 75), str(await status(b, lid7)))
            await b_service(b, "lock", "unlock", m7["lock.front_door_lock"])
            ck("6: unlock refused", (await a.state("lock.front_door_lock"))["state"] == "locked")
            ck("6: A logged the refusal (revoked)", await until(lambda: has_row(a, sh7["id"], "refused", "revoked"), 5))

            # ---------------------------------------------------------------- 10
            print("\n 10. A person removed while B is offline")
            sh8, lid8, m8 = await pair(a, b, "Person removed", None,
                                       people=[{"name": "Tester2", "code": "tester2-26"}], code="tester2-26")
            made.append(sh8["id"])
            ck("10: connected as Tester2", lid8 is not None and await until(lambda: status_is(b, lid8, "live"), 15))
            p2 = next(x for x in sh8["people"] if x["name"] == "Tester2")
            cable.cut()
            await a.call("xenia/person_remove", share_id=sh8["id"], person_id=p2["id"])
            cable.up()
            ck("10: on return B is signed out, final",
               await until(lambda: status_is(b, lid8, "signed_out"), 75), str(await status(b, lid8)))
            await b_service(b, "lock", "unlock", m8["lock.front_door_lock"])
            ck("10: unlock refused", (await a.state("lock.front_door_lock"))["state"] == "locked")

            # ---------------------------------------------------------------- 7b
            if restart:
                print("\n 7b. B restarts after the end and stays ended")
                stop_ha(HA_B)
                subprocess.run(["bash", os.path.join(DEV, "up.sh"), HA_B, str(PORT_B)], check=False)
                await asyncio.sleep(8)
                await b.connect()
                ok5 = await until(lambda: status_is(b, lid5, "expired"), 75)
                ck("7b: after a restart B still says ended", ok5, str(await status(b, lid5)))
                await b_service(b, "lock", "unlock", m5["lock.front_door_lock"])
                ck("7b: and still cannot unlock", (await a.state("lock.front_door_lock"))["state"] == "locked")
        finally:
            cable.up()
            # leave the dev homes clean: B forgets these links, A turns the shares off
            try:
                for ln in (await b.call("xenia/info"))["links"]:
                    if ln.get("title") in ("Two-house test", "Kinds test", "Expires offline", "Expires online",
                                           "Revoked offline", "Person removed"):
                        await b.call("xenia/disconnect", link_id=ln["link_id"])
                for sid in made:
                    try:
                        await a.call("xenia/revoke", share_id=sid)
                    except RuntimeError:
                        pass
                await a.service("lock", "lock", entity_id="lock.front_door_lock")
                await a.service("alarm_control_panel", "alarm_disarm", entity_id=ALARM, code=ALARM_CODE)
                await a.service("media_player", "volume_mute", entity_id=MEDIA, is_volume_muted=False)
                await a.service("media_player", "volume_set", entity_id=MEDIA, volume_level=1.0)
                await a.service("media_player", "media_play", entity_id=MEDIA)
            except Exception as err:  # noqa: BLE001 - cleanup must not hide the results
                print("  (cleanup:", err, ")")
            await cable.stop()
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} two-house checks pass (simulated WAN)")
    return 1 if bad else 0


ALARM, ALARM_CODE = "alarm_control_panel.security", "1234"     # the demo's alarm panel and its code
MEDIA, MEDIA_SEE = "media_player.kitchen", "media_player.living_room"
SCENE, SCRIPT, BELL = "scene.movie_night", "script.porch_welcome", "event.front_doorbell"


async def b_call(b: HA, dom: str, svc: str, eid: str, **data) -> tuple[int, str]:
    return await b_service_said(b, dom, svc, eid, **data)


async def _attr(h: HA, eid: str, k: str, want) -> bool:
    st = await h.state(eid)
    return bool(st) and st["attributes"].get(k) == want


async def _changed(h: HA, eid: str, was) -> bool:
    st = await h.state(eid)
    return bool(st) and st["state"] not in (was, "unknown", "unavailable")


async def kinds(a: HA, b: HA, made: list) -> None:
    """The rest of the house: an alarm panel, media players, a scene, a script and a doorbell."""
    print("\n 4c. An alarm, media, a scene, a script and a doorbell")
    for need in (ALARM, MEDIA, MEDIA_SEE, SCENE, SCRIPT, BELL):
        ck(f"A has {need}", await _exists(a, need))
    await a.service("alarm_control_panel", "alarm_disarm", entity_id=ALARM, code=ALARM_CODE)
    await a.service("input_boolean", "turn_off", entity_id="input_boolean.welcome_ran")
    await a.service("media_player", "media_play", entity_id=MEDIA)
    await a.service("media_player", "media_play", entity_id=MEDIA_SEE)
    sh = await a.call("xenia/create", label="Kinds test", kind="home", entities=[
        {"entity_id": ALARM, "access": "control"}, {"entity_id": MEDIA, "access": "control"},
        {"entity_id": MEDIA_SEE, "access": "view"}, {"entity_id": SCENE, "access": "control"},
        {"entity_id": SCRIPT, "access": "control"}, {"entity_id": BELL, "access": "view"}])
    made.append(sh["id"])
    ok, res = await connect(b, via_cable(sh["link"]), "Kinds test")
    ck("4c: B connects", ok, str(res)[:200])
    await until(lambda: _n(b, "Kinds test", 6), 20)
    m = await mirrors(b, "Kinds test")
    kind = {k: v.split(".")[0] for k, v in m.items()}
    ck("4c: each arrives as its own kind", kind == {
        ALARM: "alarm_control_panel", MEDIA: "media_player", MEDIA_SEE: "media_player", SCENE: "scene",
        SCRIPT: "button", BELL: "event"}, str(kind))
    if len(m) < 6:
        return
    al, mp, mv, sc, sp, bell = (m[x] for x in (ALARM, MEDIA, MEDIA_SEE, SCENE, SCRIPT, BELL))

    # alarm
    ck("alarm: B shows disarmed", await until(lambda: _is(b, al, "disarmed"), 8))
    ck("alarm: B asks for a number code, for arming too",
       await _attr(b, al, "code_format", "number") and await _attr(b, al, "code_arm_required", True))
    st, said = await b_call(b, "alarm_control_panel", "alarm_arm_home", al)
    await asyncio.sleep(2)
    ck("alarm: arming without the code is refused in B, nothing sent",
       st >= 400 and (await a.state(ALARM))["state"] == "disarmed", f"{st} {said[:120]}")
    st, said = await b_call(b, "alarm_control_panel", "alarm_arm_home", al, code="0000")
    await asyncio.sleep(2)
    ck("alarm: a wrong code is refused by A's panel, and B says so",
       st >= 400 and "refused" in said and (await a.state(ALARM))["state"] == "disarmed", f"{st} {said[:120]}")
    st, said = await b_call(b, "alarm_control_panel", "alarm_arm_home", al, code=ALARM_CODE)
    ck("alarm: with the code, B arms A's panel (home)",
       await until(lambda: _is(a, ALARM, "armed_home"), 15), f"{st} {said[:120]}")
    ck("alarm: B follows (armed home)", await until(lambda: _is(b, al, "armed_home"), 8))
    await b_call(b, "alarm_control_panel", "alarm_disarm", al, code=ALARM_CODE)
    ck("alarm: B disarms with the code", await until(lambda: _is(a, ALARM, "disarmed"), 8))
    rows_txt = str(await rows(a, sh["id"]))
    stored = "".join(open(os.path.join(DEV, HA_B, ".storage", f), encoding="utf-8", errors="replace").read()
                     for f in os.listdir(os.path.join(DEV, HA_B, ".storage")) if f.startswith("xenia"))
    ck("alarm: the code is in neither A's history nor B's Xenia files",
       f"'{ALARM_CODE}'" not in rows_txt and f'"{ALARM_CODE}"' not in stored and "'0000'" not in rows_txt)
    ck("alarm: A's history has the arm and the disarm", "arm_home" in rows_txt and "disarm" in rows_txt)

    # media
    ck("media: B shows what plays", await until(lambda: _is(b, mp, "playing"), 8)
       and (await b.state(mp))["attributes"].get("media_title") == (await a.state(MEDIA))["attributes"].get("media_title"))
    await b_call(b, "media_player", "media_pause", mp)
    ck("media: B pauses A's player", await until(lambda: _is(a, MEDIA, "paused"), 8))
    ck("media: and follows", await until(lambda: _is(b, mp, "paused"), 8))
    await b_call(b, "media_player", "media_play", mp)
    ck("media: B plays it again", await until(lambda: _is(a, MEDIA, "playing"), 8))
    await b_call(b, "media_player", "volume_set", mp, volume_level=0.3)
    ck("media: B sets the volume", await until(lambda: _attr(a, MEDIA, "volume_level", 0.3), 8))
    ck("media: B's volume follows", await until(lambda: _attr(b, mp, "volume_level", 0.3), 8))
    await b_call(b, "media_player", "volume_mute", mp, is_volume_muted=True)
    ck("media: B mutes", await until(lambda: _attr(a, MEDIA, "is_volume_muted", True), 8))
    title0 = (await a.state(MEDIA))["attributes"].get("media_title")
    await b_call(b, "media_player", "media_next_track", mp)
    ck("media: B skips to the next track, and the title follows",
       await until(lambda: _title_not(a, MEDIA, title0), 8)
       and await until(lambda: _title_not(b, mp, title0), 8))
    await b_call(b, "media_player", "turn_off", mp)
    ck("media: B turns it off", await until(lambda: _is(a, MEDIA, "off"), 8))
    await b_call(b, "media_player", "turn_on", mp)
    ck("media: and on", await until(lambda: _changed(a, MEDIA, "off"), 8))
    ck("media: no picture comes over", not (await b.state(mp))["attributes"].get("entity_picture"))
    ck("media (see only): B shows it, with no controls",
       await until(lambda: _is(b, mv, "playing"), 8) and not (await b.state(mv))["attributes"].get("supported_features"))
    st, said = await b_call(b, "media_player", "media_pause", mv)
    await asyncio.sleep(2)
    ck("media (see only): a pause from B is refused", st >= 400 and (await a.state(MEDIA_SEE))["state"] == "playing",
       f"{st} {said[:120]}")

    # scene and script
    was = (await a.state(SCENE))["state"]
    await b_call(b, "scene", "turn_on", sc)
    ck("scene: B turns A's scene on", await until(lambda: _changed(a, SCENE, was), 8))
    await b_call(b, "button", "press", sp)
    ck("script: B's button runs A's script", await until(lambda: _is(a, "input_boolean.welcome_ran", "on"), 8))

    # doorbell
    tap = await Tap(b, "state_changed").start()
    async with a.s.post(f"{a.base}/api/events/xenia_test_ring", headers=a.h, json={}) as r:
        ck("doorbell: A's doorbell rings", r.status == 200)
    ck("doorbell: A's event fired", await until(lambda: _attr(a, BELL, "event_type", "ring"), 8))
    fired = await until(lambda: _ok(any(e["data"].get("entity_id") == bell and (e["data"].get("new_state") or {})
                                        .get("attributes", {}).get("event_type") == "ring" for e in tap.of("state_changed"))), 10)
    ck("doorbell: B's doorbell fires 'ring' too", fired)
    ck("doorbell: B's is a doorbell", await _attr(b, bell, "device_class", "doorbell"))
    rings = lambda: len([e for e in tap.of("state_changed") if e["data"].get("entity_id") == bell  # noqa: E731
                         and e["data"]["new_state"]["state"] != (e["data"].get("old_state") or {}).get("state")])
    n = rings()
    await asyncio.sleep(3)
    ck("doorbell: one press, one ring in B", rings() == n == 1, str(n))
    await tap.stop()


async def _title_not(h: HA, eid: str, title) -> bool:
    st = await h.state(eid)
    return bool(st) and st["attributes"].get("media_title") not in (None, title)


async def _n(b, label, k):
    return len(await mirrors(b, label)) >= k


async def _act_by(a: HA, sid: str, who: str):
    return any(x.get("what") == "act" and who in str(x.get("who", "")) for x in await rows(a, sid))


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--restart" in sys.argv)))
