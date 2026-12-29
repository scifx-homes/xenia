"""Live intercom test on a TEST Home Assistant with the dev test camera (haC).

    python tools/e2e_intercom.py http://127.0.0.1:18145 <haC dir>

Needs <haC dir>/dev_creds.json (onboard.py) and the `testcam` dev integration there
(a camera that answers WebRTC with aiortc and reports what it received). The "phone"
is aiortc too. Fictional people only. Never point this at a real home.

Covers: watch works (video frames arrive); a watch-only phone that offers to send
sound is rewritten to receive-only and the camera receives no sound; talk works
(the camera receives sound); a picture-only camera is refused; no relay list in
/state; the per-share and per-home limits; revoke, person removal and silence close
a live view (the camera session is closed); a doorbell press reaches /events.

Section 7 needs the dev fake `reolink` integration on that home
(haC/custom_components/reolink: two cameras behind a fake "NVR" whose connection
records anything sent to it). Since 1.0.3 a Reolink camera talks like any other
camera, over WebRTC (Home Assistant's own two-way audio), and nothing ever reaches
the Reolink integration's own connection. A camera without two-way audio in Home
Assistant is not offered Talk, and gets no sound.
"""
from __future__ import annotations

import asyncio
import fractions
import json
import math
import os
import re
import sys
import time

import aiohttp
import av
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, MediaStreamTrack
from aiortc.sdp import candidate_from_sdp
from aiortc.mediastreams import MediaStreamError

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18145"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haC")
SKIP_SILENT = "--quick" in sys.argv
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
DOOR, GARDEN = "camera.front_door", "camera.garden"
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {detail}"))


class Tone(MediaStreamTrack):
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.pts, self.t0 = 0, None

    async def recv(self):
        rate, n = 48000, 960
        if self.t0 is None:
            self.t0 = time.time()
        wait = self.t0 + self.pts / rate - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        t = (np.arange(n) + self.pts) / rate
        s = (0.05 * 32767 * np.sin(2 * math.pi * 440 * t)).astype(np.int16)
        f = av.AudioFrame.from_ndarray(s.reshape(1, -1), format="s16", layout="mono")
        f.sample_rate, f.pts, f.time_base = rate, self.pts, fractions.Fraction(1, rate)
        self.pts += n
        return f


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
    """One share page, as aiortc."""

    def __init__(self, s, share_id, key, label):
        self.s, self.id, self.key, self.label = s, share_id, key, label
        self.session = None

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


class Live:
    def __init__(self, phone, entity, send_audio=True):
        self.p, self.entity, self.send_audio = phone, entity, send_audio
        self.frames = {"video": 0, "audio": 0}
        self.pc = None
        self.sid = None
        self.start_body = None
        self.tasks = []

    async def start(self):
        st, b = await self.p.req("POST", "/live", {"entity_id": self.entity})
        self.start_body = b
        if st != 200:
            return st, b
        self.sid = b["session"]
        self.pc = pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))   # same machine: no relay needed
        pc.addTransceiver("video", direction="recvonly")
        if self.send_audio:
            pc.addTransceiver(Tone(), direction="sendrecv")   # tries to talk, whatever it may do
        else:
            pc.addTransceiver("audio", direction="recvonly")

        @pc.on("track")
        def on_track(track):
            async def eat():
                try:
                    while True:
                        await track.recv()
                        self.frames[track.kind] += 1
                except MediaStreamError:
                    pass
            self.tasks.append(asyncio.create_task(eat()))
        await pc.setLocalDescription(await pc.createOffer())
        st, a = await self.p.req("POST", f"/live/{self.sid}/offer", {"offer": pc.localDescription.sdp})
        if st != 200:
            return st, a
        self.answer = a["answer"]
        await pc.setRemoteDescription(RTCSessionDescription(a["answer"], "answer"))
        await self.add(a.get("candidates"))
        # one of ours, trickled, as a browser would
        c = re.search(r"(?m)^a=(candidate:[^\r\n]+)", pc.localDescription.sdp)
        if c:
            await self.p.req("POST", f"/live/{self.sid}/candidate",
                             {"candidate": {"candidate": c.group(1), "sdpMid": "0", "sdpMLineIndex": 0}})
        return 200, a

    async def add(self, cands):
        for c in cands or []:
            try:
                cand = candidate_from_sdp(c["candidate"].split(":", 1)[1])
                cand.sdpMid, cand.sdpMLineIndex = c.get("sdpMid"), c.get("sdpMLineIndex")
                await self.pc.addIceCandidate(cand)
            except Exception:  # noqa: BLE001
                pass

    async def alive(self, **body):
        st, b = await self.p.req("POST", f"/live/{self.sid}/alive", body)
        if st == 200:
            await self.add(b.get("candidates"))
        return st, b

    async def wait_connected(self, s=10):
        end = time.time() + s
        while time.time() < end and self.pc.connectionState != "connected":
            await asyncio.sleep(0.2)
        return self.pc.connectionState

    async def close(self, tell=True):
        if tell and self.sid:
            await self.p.req("POST", f"/live/{self.sid}/close", {})
        if self.pc:
            await self.pc.close()
        for t in self.tasks:
            t.cancel()


async def stats(s):
    async with s.get(BASE + "/api/testcam/stats", headers=OWNER) as r:
        return await r.json()


async def nvr(s):
    async with s.get(BASE + "/api/reolinkfake/stats", headers=OWNER) as r:
        return await r.json()


def cam_session(st, before):
    new = [x for x in st["sessions"] if x["session"] not in before]
    return new[-1] if new else None


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        ws = WS(s)
        await ws.open()
        r = await ws.call({"type": "labs/update", "domain": "camera", "preview_feature": "two_way_audio",
                           "enabled": True})
        ck("setup: two-way audio Labs feature on", r.get("success"), r)
        # Xenia's entry
        async with s.post(BASE + "/api/config/config_entries/flow", headers=OWNER, json={"handler": "xenia"}) as fr:
            f = await fr.json()
        if f.get("type") == "form":
            async with s.post(BASE + f"/api/config/config_entries/flow/{f['flow_id']}", headers=OWNER, json={}) as fr:
                f = await fr.json()
        ck("setup: Xenia is set up", f.get("type") in ("create_entry", "abort"), f)
        for _ in range(60):
            r = await ws.call({"type": "xenia/info"})
            if r.get("success"):
                break
            await asyncio.sleep(1)

        async def make(label, ents, **kw):
            r = await ws.call({"type": "xenia/create", "label": label, "entities": ents, "no_end": True, **kw})
            if not r.get("success"):
                return r, None
            row = r["result"]
            return row, row["link"].split("#k=", 1)[1]

        print("\n1. Shares and their levels")
        row, _ = await make("Bad", [{"entity_id": DOOR, "access": "talk"}])
        ck("panel: talk without sign-in codes is refused with a sentence",
           not row.get("success", True) and "sign-in" in str(row.get("error", {}).get("message", "")), row)
        row, _ = await make("Bad2", [{"entity_id": "event.front_door_doorbell", "access": "watch"}])
        ck("panel: watch on something that is not a camera is refused", not row.get("success", True), row)
        row, _ = await make("Bad3", [{"entity_id": DOOR, "access": "watch"}], public=True)
        ck("panel: a public link drops live to a picture",
           row.get("entities") and row["entities"][0]["access"] == "view", row)
        a_row, a_key = await make("Visit from Riley", [{"entity_id": DOOR, "access": "watch"},
                                                       {"entity_id": GARDEN, "access": "view"}])
        b_row, b_key = await make("Sam at the door", [{"entity_id": DOOR, "access": "talk"}], auth=True,
                                  people=[{"name": "Sam", "code": "24681357"}, {"name": "Jordan", "code": "13572468"}])
        c_row, c_key = await make("Garden live", [{"entity_id": GARDEN, "access": "watch"}])
        ck("panel: watch and talk shares made", a_key and b_key and c_key)

        riley = Phone(s, a_row["id"], a_key, "Riley")
        st, body = await riley.req("GET", "/state?open=1")
        ck("state: the page is told the level (watch)",
           st == 200 and {e["entity_id"]: e["access"] for e in body["entities"]}.get(DOOR) == "watch", body)
        ck("state: no relay servers or credentials in /state",
           not re.search(r"ice_?servers|iceServers|turns?:|\"credential\"|\"username\"", json.dumps(body), re.I))

        print("\n2. Watch")
        st, b = await riley.req("POST", "/live", {"entity_id": GARDEN})
        ck("watch: a picture-only camera is refused (403 no_live)", st == 403 and b.get("code") == "no_live", (st, b))
        before = {x["session"] for x in (await stats(s))["sessions"]}
        lw = Live(riley, DOOR, send_audio=True)
        st, a = await lw.start()
        ck("watch: live view starts", st == 200, (st, a))
        ck("watch: relay list handed over at start (a list)", isinstance(lw.start_body.get("ice_servers"), list))
        ck("watch: the page is not offered Talk", lw.start_body.get("talk") is None and
           lw.start_body.get("may_talk") is False)
        state = await lw.wait_connected()
        ck("watch: connected", state == "connected", state)
        for _ in range(4):
            await asyncio.sleep(1)
            await lw.alive()
        ck("watch: video frames arrive", lw.frames["video"] > 20, lw.frames)
        ck("watch: the camera's sound arrives", lw.frames["audio"] > 20, lw.frames)
        cs = cam_session(await stats(s), before)
        ck("watch: the camera saw the phone's audio as receive-only (rewritten)",
           cs and dict(cs["offer_dirs"]).get("audio") == "recvonly", cs)
        ck("watch: the camera answered send-only audio", cs and dict(cs["answer_dirs"]).get("audio") == "sendonly", cs)
        ck("watch: the camera received no sound from the phone", cs and cs["audio_in_frames"] == 0, cs)
        ck("watch: the phone's trickled candidate reached the camera", cs and cs["candidates_in"] >= 1, cs)
        ck("watch: the answer the phone got is send-only audio",
           re.search(r"m=audio[\s\S]*?a=sendonly", lw.answer) is not None)
        await lw.close()
        await asyncio.sleep(0.5)
        cs = next(x for x in (await stats(s))["sessions"] if x["session"] == cs["session"])
        ck("watch: Stop closes the camera session", cs["closed"], cs)

        print("\n3. Talk")
        sam = Phone(s, b_row["id"], b_key, "Sam")
        st, _ = await sam.signin("24681357")
        ck("talk: Sam signs in", st == 200 and sam.session)
        st, body = await sam.req("GET", "/state?open=1")
        before = {x["session"] for x in (await stats(s))["sessions"]}
        lt = Live(sam, DOOR, send_audio=True)
        st, a = await lt.start()
        ck("talk: live view starts with Talk offered (over WebRTC)", st == 200 and lt.start_body.get("talk") == "webrtc",
           lt.start_body)
        ck("talk: connected", await lt.wait_connected() == "connected")
        for _ in range(4):
            await asyncio.sleep(1)
            await lt.alive(talking=True)
        cs = cam_session(await stats(s), before)
        ck("talk: the camera saw sendrecv audio", cs and dict(cs["offer_dirs"]).get("audio") == "sendrecv", cs)
        ck("talk: the camera received the phone's sound", cs and cs["audio_in_frames"] > 20, cs)
        ck("talk: video still arrives", lt.frames["video"] > 20, lt.frames)
        r = await ws.call({"type": "xenia/ledger", "share_id": b_row["id"], "limit": 20})
        lines = r.get("result") or []
        lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
        ck("talk: activity says Sam started live video and talked",
           any(x.get("what") == "live" and x.get("who") == "Sam" for x in lines) and
           any(x.get("what") == "talk" and x.get("who") == "Sam" for x in lines), lines[:5])

        print("\n4. Limits")
        jordan = Phone(s, b_row["id"], b_key, "Jordan")
        await jordan.signin("13572468")
        l2 = Live(jordan, DOOR, send_audio=False)
        st, _ = await l2.start()
        ck("limits: a second live view on the share is fine", st == 200, st)
        st2, b2 = await riley.req("POST", "/live", {"entity_id": DOOR})
        ck("limits: (share A) one live view", st2 == 200, (st2, b2))
        gp = Phone(s, c_row["id"], c_key, "Riley")
        await gp.req("GET", "/state?open=1")
        st3, b3 = await gp.req("POST", "/live", {"entity_id": GARDEN})
        ck("limits: (share C) the fourth on the home is fine", st3 == 200, (st3, b3))
        st4, b4 = await gp.req("POST", "/live", {"entity_id": GARDEN})
        ck("limits: a fifth on the home is refused (503 live_full)", st4 == 503 and b4.get("code") == "live_full", (st4, b4))
        sam2 = Phone(s, b_row["id"], b_key, "Sam")
        sam2.session = sam.session
        st5, b5 = await jordan.req("POST", "/live", {"entity_id": DOOR})
        ck("limits: Jordan starting again replaces Jordan's own (not refused)", st5 == 200, (st5, b5))
        await riley.req("POST", f"/live/{b2['session']}/close", {})
        await gp.req("POST", f"/live/{b3['session']}/close", {})
        await jordan.req("POST", f"/live/{b5['session']}/close", {})
        st6, b6 = await riley.req("POST", f"/live/{b2['session']}/alive", {})
        ck("limits: a closed live view answers 410 with why", st6 == 410 and b6.get("live_code") == "closed", (st6, b6))
        st7, b7 = await riley.req("POST", f"/live/{lt.sid}/alive", {})
        ck("holder: another share's page cannot ping Sam's live view", st7 == 410, (st7, b7))
        st8, b8 = await jordan.req("POST", f"/live/{lt.sid}/alive", {})
        ck("holder: Jordan cannot ping Sam's live view", st8 == 410, (st8, b8))

        print("\n5. Ending it")
        # person removed -> Sam's live view closes
        sam_id = next(p["id"] for p in b_row["people"] if p["name"] == "Sam")
        before_closed = {x["session"] for x in (await stats(s))["sessions"] if x["closed"]}
        r = await ws.call({"type": "xenia/person_remove", "share_id": b_row["id"], "person_id": sam_id})
        ck("end: Sam removed", r.get("success"), r)
        await asyncio.sleep(0.5)
        st, b = await sam.req("POST", f"/live/{lt.sid}/alive", {})
        ck("end: removing Sam ends Sam's live view (401/410)", st in (401, 410), (st, b))
        cs = next(x for x in (await stats(s))["sessions"] if x["session"] not in before_closed and x["entity"] == DOOR
                  and dict(x["offer_dirs"]).get("audio") == "sendrecv")
        ck("end: ...and closes the camera session", cs["closed"], cs)
        await lt.close(tell=False)
        # 1.0.2: New link while watching, on a share without codes: the live view started on
        # the old link ends at once (not 45 s later, when its pings stop), camera session too
        n_row, n_key = await make("Porch new link", [{"entity_id": DOOR, "access": "watch"}])
        nphone = Phone(s, n_row["id"], n_key, "Riley")
        ln = Live(nphone, DOOR, send_audio=False)
        st, _ = await ln.start()
        await ln.wait_connected()
        ck("new link: watching on the old link", st == 200, st)
        before = {x["session"]: x["closed"] for x in (await stats(s))["sessions"]}
        r = await ws.call({"type": "xenia/new_link", "share_id": n_row["id"], "sure": True})
        ck("new link: made", r.get("success") and r["result"]["link"].split("#k=", 1)[1] != n_key, r)
        await asyncio.sleep(0.5)
        closed_now = [x for x in (await stats(s))["sessions"] if x["closed"] and not before.get(x["session"], True)]
        ck("new link: the live view on the old link ends at once, its camera session closed", len(closed_now) == 1,
           closed_now)
        r = await ws.call({"type": "xenia/ledger", "share_id": n_row["id"], "limit": 30})
        lines = r.get("result") or []
        lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
        ck("new link: the history says the live view ended for the new link",
           any(x.get("what") == "live_end" and x.get("why") == "new_link" for x in lines), lines[:6])
        await ln.close(tell=False)
        await ws.call({"type": "xenia/revoke", "share_id": n_row["id"]})
        # revoke while watching
        lr = Live(riley, DOOR, send_audio=False)
        st, _ = await lr.start()
        await lr.wait_connected()
        before = {x["session"]: x["closed"] for x in (await stats(s))["sessions"]}
        sse = await s.get(f"{BASE}/api/scifx-share/{riley.id}/events", headers=riley.hdr())
        txt = ""
        async with asyncio.timeout(5):          # the stream is listening once its hello arrives
            async for chunk in sse.content.iter_any():
                txt += chunk.decode()
                if "event: hello" in txt and txt.endswith("\n\n"):
                    break
        r = await ws.call({"type": "xenia/revoke", "share_id": a_row["id"]})
        await asyncio.sleep(0.5)
        st, b = await lr.alive()
        ck("end: turning the share off ends the live view (410)", st == 410, (st, b))
        closed_now = [x for x in (await stats(s))["sessions"] if x["closed"] and not before.get(x["session"], True)]
        ck("end: ...and the camera session is closed at once", len(closed_now) == 1, closed_now)
        try:
            async with asyncio.timeout(3):
                async for chunk in sse.content.iter_any():
                    txt += chunk.decode()
                    if "event: end" in txt:
                        break
        except TimeoutError:
            pass
        sse.close()
        ck("end: the page hears live_end and end on /events", "event: live_end" in txt and "event: end" in txt, txt[-300:])
        await lr.close(tell=False)

        print("\n6. The doorbell")
        jordan2 = Phone(s, c_row["id"], c_key, "Riley")
        d_row, d_key = await make("Door for Riley", [{"entity_id": DOOR, "access": "watch"}])
        pd = Phone(s, d_row["id"], d_key, "Riley")
        await pd.req("GET", "/state?open=1")
        got = []

        async def listen(p, name):
            async with s.get(f"{BASE}/api/scifx-share/{p.id}/events", headers=p.hdr()) as r:
                buf = ""
                async for chunk in r.content.iter_any():
                    buf += chunk.decode()
                    for m in re.finditer(r"event: ring\ndata: (\{.*?\})\n", buf):
                        got.append((name, json.loads(m.group(1))))
                    buf = buf[-2000:]
        t1 = asyncio.create_task(listen(pd, "door"))
        t2 = asyncio.create_task(listen(jordan2, "garden"))
        await asyncio.sleep(1)
        async with s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"}) as r:
            ck("ring: doorbell event pressed", r.status == 200)
        await asyncio.sleep(1.5)
        ck("ring: the share watching that door hears 'ring' for its camera",
           any(n == "door" and d["entity_id"] == DOOR for n, d in got), got)
        ck("ring: a share watching another camera hears nothing", not any(n == "garden" for n, _ in got), got)
        await asyncio.sleep(10)
        got.clear()
        async with s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "visitor"}) as r:
            pass
        await asyncio.sleep(1.5)
        ck("ring: a Reolink-style visitor sensor rings too", any(n == "door" for n, _ in got), got)
        t1.cancel()
        t2.cancel()

        print("\n7. Reolink cameras talk only through Home Assistant's own two-way audio")
        # The dev fake `reolink` integration is still on this home, with its fake NVR connection:
        # Xenia must never use it. Talk goes over WebRTC, like any other camera.
        SIDE = "camera.side_door"
        e_row, e_key = await make("Sam at the side door", [{"entity_id": SIDE, "access": "talk"},
                                                          {"entity_id": GARDEN, "access": "talk"}], auth=True,
                                  people=[{"name": "Sam", "code": "11223344"}])
        sam = Phone(s, e_row["id"], e_key, "Sam")
        await sam.signin("11223344")
        await sam.req("GET", "/state?open=1")
        n0 = len((await nvr(s)).get("talks") or [])
        c0 = len((await nvr(s)).get("cmds") or [])
        before = {x["session"] for x in (await stats(s))["sessions"]}
        ls = Live(sam, SIDE, send_audio=True)
        st, a = await ls.start()
        ck("reolink: the live view offers talk over WebRTC (never 'stream')",
           st == 200 and ls.start_body.get("talk") == "webrtc", ls.start_body)
        ck("reolink: connected", await ls.wait_connected() == "connected")
        for _ in range(4):
            await asyncio.sleep(1)
            await ls.alive(talking=True)
        cs = cam_session(await stats(s), before)
        ck("reolink: the camera saw sendrecv audio and got the phone's sound",
           cs and dict(cs["offer_dirs"]).get("audio") == "sendrecv" and cs["audio_in_frames"] > 20, cs)
        nv = await nvr(s)
        ck("reolink: nothing was sent over the Reolink integration's own connection",
           len(nv.get("talks") or []) == n0 and len(nv.get("cmds") or []) == c0, {k: nv.get(k) for k in ("talks", "open")})
        st, b = await sam.req("POST", f"/live/{ls.sid}/talk", {})
        ck("reolink: the old talk-ticket route is gone (400 bad_action)", st == 400 and b.get("code") == "bad_action", (st, b))
        async with s.get(BASE + f"/api/scifx-share/{e_row['id']}/live/{ls.sid}/talk") as r:
            ck("reolink: the old talk WebSocket is gone", r.status in (404, 405), r.status)
        await ls.close()
        # a camera Home Assistant has no two-way audio for: the page is not offered Talk
        before = {x["session"] for x in (await stats(s))["sessions"]}
        lg = Live(sam, GARDEN, send_audio=True)
        st, a = await lg.start()
        ck("no two-way audio: talk access, but no Talk offered (talk null, may_talk true)",
           st == 200 and lg.start_body.get("talk") is None and lg.start_body.get("may_talk") is True, lg.start_body)
        ck("no two-way audio: video still connects", await lg.wait_connected() == "connected")
        await asyncio.sleep(1)
        await lg.alive(talking=True)
        cs = cam_session(await stats(s), before)
        ck("no two-way audio: the camera gets a receive-only offer and no sound",
           cs and dict(cs["offer_dirs"]).get("audio") in ("recvonly", "inactive") and cs["audio_in_frames"] == 0, cs)
        r = await ws.call({"type": "xenia/ledger", "share_id": e_row["id"], "limit": 30})
        lines = r.get("result") or []
        lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
        ck("no two-way audio: a page saying it talks is not written as talking there",
           sum(1 for x in lines if x.get("what") == "talk") == 1, [x.get("what") for x in lines][:8])
        await lg.close()
        await ws.call({"type": "xenia/revoke", "share_id": e_row["id"]})

        if not SKIP_SILENT:
            print("\n8. Silence")
            ls = Live(pd, DOOR, send_audio=False)
            st, _ = await ls.start()
            await ls.wait_connected()
            print("   (waiting 52 s without a ping)")
            await asyncio.sleep(52)
            st, b = await ls.alive()
            ck("silent: no ping for 45 s ends it (410 silent)", st == 410 and b.get("live_code") == "silent", (st, b))
            await ls.close(tell=False)

        r = await ws.call({"type": "xenia/ledger", "share_id": a_row["id"], "limit": 30})
        lines = r.get("result") or []
        lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
        ck("activity: live start and end with how long and why are written",
           any(x.get("what") == "live" for x in lines) and
           any(x.get("what") == "live_end" and x.get("why") == "revoked" and "seconds" in x for x in lines), lines[:6])
        for sid in (b_row["id"], c_row["id"], d_row["id"]):
            await ws.call({"type": "xenia/revoke", "share_id": sid})
    print(f"\n{sum(results)}/{len(results)} live intercom checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
