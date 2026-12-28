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

Talk through Reolink's own connection (section 7) needs the dev fake `reolink`
integration on that home (haC/custom_components/reolink: a "NVR" whose Baichuan
object records the talk blocks and decodes them): the live view says talk "stream",
the WebRTC offer stays receive-only for sound, PCM over the talk WebSocket arrives at
the "NVR" as paced ADPCM blocks with sound in them, then the reset; tickets are one-time;
one talk per channel; watch cannot talk; removing the person stops the talk at once;
45 s without sound ends it.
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


def melody(rate, seconds):
    t = np.arange(int(rate * seconds)) / rate
    f = 300 + 200 * np.sin(2 * math.pi * 0.7 * t)
    env = np.maximum(0, np.sin(2 * math.pi * 3 * t)) ** 0.5
    return (9000 * env * np.sin(2 * math.pi * f * t)).astype("<i2")


class TalkSocket:
    """The page's talk WebSocket: ticket first, then 20 ms PCM frames in real time."""

    def __init__(self, s, phone, sid):
        self.s, self.p, self.sid = s, phone, sid
        self.ws, self.msgs = None, []

    async def open(self, ticket):
        url = (BASE + f"/api/scifx-share/{self.p.id}/live/{self.sid}/talk").replace("http", "ws", 1)
        self.ws = await self.s.ws_connect(url)
        await self.ws.send_str(json.dumps({"ticket": ticket}))

    async def next(self, timeout=10):
        try:
            m = await self.ws.receive(timeout=timeout)
        except asyncio.TimeoutError:
            return None
        if m.type == aiohttp.WSMsgType.TEXT:
            d = json.loads(m.data)
            self.msgs.append(d)
            return d
        return {"type": "closed", "close": m.type.name}

    async def stream(self, pcm, stop=True):
        t0 = time.monotonic()
        for k in range(0, len(pcm), 320):
            if self.ws.closed:
                return False
            await self.ws.send_bytes(pcm[k:k + 320].tobytes())
            await asyncio.sleep(max(0, t0 + (k + 320) / 16000 - time.monotonic()))
        if stop:
            await self.ws.send_str("stop")
        return True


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

        print("\n7. Talk through Reolink's own connection (fake NVR)")
        SIDE, YARD = "camera.side_door", "camera.yard"
        e_row, e_key = await make("Sam at the side door", [{"entity_id": SIDE, "access": "talk"},
                                                          {"entity_id": YARD, "access": "talk"}], auth=True,
                                  people=[{"name": "Sam", "code": "11223344"}, {"name": "Jordan", "code": "44332211"}])
        f_row, f_key = await make("Riley watches the side door", [{"entity_id": SIDE, "access": "watch"}])
        sam = Phone(s, e_row["id"], e_key, "Sam")
        await sam.signin("11223344")
        await sam.req("GET", "/state?open=1")
        before = {x["session"] for x in (await stats(s))["sessions"]}
        ls = Live(sam, SIDE, send_audio=True)                  # aiortc offers to send sound anyway
        st, a = await ls.start()
        ck("nvr: Sam's live view starts with talk 'stream'", st == 200 and ls.start_body.get("talk") == "stream",
           ls.start_body)
        ck("nvr: connected (video through WebRTC as usual)", await ls.wait_connected() == "connected")
        cs = cam_session(await stats(s), before)
        ck("nvr: the WebRTC offer the camera saw only receives sound",
           cs and dict(cs["offer_dirs"]).get("audio") == "recvonly", cs)
        n0 = len((await nvr(s))["talks"])
        st, t = await sam.req("POST", f"/live/{ls.sid}/talk", {})
        ck("nvr: Sam gets a talk ticket", st == 200 and isinstance(t.get("ticket"), str) and t.get("rate") == 16000, (st, t))
        ts = TalkSocket(s, sam, ls.sid)
        await ts.open(t["ticket"])
        m = await ts.next()
        ck("nvr: the home says ready (TalkConfig accepted)", m and m.get("type") == "ready", m)
        pcm = melody(16000, 2.0)
        t_send = time.monotonic()
        await ts.stream(pcm)
        m = await ts.next(10)
        took = time.monotonic() - t_send
        ck("nvr: after stop the home plays what it has, resets and says the talk ended",
           m and m.get("type") == "end" and m.get("code") == "stopped", m)
        nv = await nvr(s)
        tk = nv["talks"][n0] if len(nv["talks"]) > n0 else {}
        ck(f"nvr: blocks arrived at the NVR ({tk.get('blocks')} of 64 ms; 2 s sent)", 30 <= tk.get("blocks", 0) <= 34, tk)
        ck(f"nvr: they decode to sound (rms {tk.get('rms')})", tk.get("rms", 0) > 1000, tk)
        ck("nvr: well formed, one message id, channel 0 (ch_id 1), adpcm config",
           tk.get("bad") == 0 and len(tk.get("mess_ids", [])) == 1 and tk.get("ch_ids") == [1] and tk.get("config_ok"), tk)
        ck(f"nvr: paced in real time ({tk.get('span_s')} s span, largest gap {tk.get('max_gap_s')} s)",
           tk.get("span_s", 0) >= 1.6 and tk.get("max_gap_s", 1) < 0.2, tk)
        ck("nvr: and reset at the end (cmd 11)", tk.get("reset") is True and nv["open"] is False, tk)
        ck(f"nvr: the stop round trip is short ({took - 2.0:.2f} s after the last frame)", took - 2.0 < 1.5)
        ts2 = TalkSocket(s, sam, ls.sid)
        await ts2.open(t["ticket"])
        m = await ts2.next()
        ck("nvr: a used ticket does not open a second talk", m and m.get("type") == "end" and m.get("code") == "live_ended", m)
        r = await ws.call({"type": "xenia/ledger", "share_id": e_row["id"], "limit": 20})
        lines = r.get("result") or []
        lines = lines.get("rows", lines) if isinstance(lines, dict) else lines
        ck("nvr: the activity says Sam talked", any(x.get("what") == "talk" and x.get("who") == "Sam" for x in lines),
           lines[:5])

        # the yard camera says it has no talk format: talk goes the WebRTC way there
        ly = Live(sam, YARD, send_audio=True)
        st, _ = await ly.start()
        ck("nvr: a Reolink channel without talk ability falls back to WebRTC talk",
           st == 200 and ly.start_body.get("talk") == "webrtc", ly.start_body)
        st, b = await sam.req("POST", f"/live/{ly.sid}/talk", {})
        ck("nvr: ...and gets no talk ticket there (409)", st == 409 and b.get("code") == "no_talk_here", (st, b))
        await ly.close()

        # watch-only cannot talk
        riley = Phone(s, f_row["id"], f_key, "Riley")
        await riley.req("GET", "/state?open=1")
        lw = Live(riley, SIDE, send_audio=False)
        st, _ = await lw.start()
        ck("nvr: watch-only: no talk offered", st == 200 and lw.start_body.get("talk") is None, lw.start_body)
        st, b = await riley.req("POST", f"/live/{lw.sid}/talk", {})
        ck("nvr: watch-only: no ticket (409)", st == 409, (st, b))
        st, b = await riley.req("POST", f"/live/{ls.sid}/talk", {})
        ck("nvr: another share's page cannot get a ticket for Sam's live view (410)", st == 410, (st, b))
        async with s.ws_connect((BASE + f"/api/scifx-share/{e_row['id']}/live/{ls.sid}/talk").replace("http", "ws", 1)) as w:
            await w.send_str(json.dumps({"ticket": "made-up"}))
            m = await w.receive(timeout=5)
            ck("nvr: a made-up ticket is refused", m.type == aiohttp.WSMsgType.TEXT and json.loads(m.data).get("code") == "live_ended")
        await lw.close()

        # one talk per channel
        jordan = Phone(s, e_row["id"], e_key, "Jordan")
        await jordan.signin("44332211")
        await jordan.req("GET", "/state?open=1")
        lj = Live(jordan, SIDE, send_audio=False)
        st, _ = await lj.start()
        st, t = await sam.req("POST", f"/live/{ls.sid}/talk", {})
        ts = TalkSocket(s, sam, ls.sid)
        await ts.open(t["ticket"])
        await ts.next()
        feeder = asyncio.create_task(ts.stream(melody(16000, 8.0), stop=False))
        await asyncio.sleep(0.5)
        st, b = await jordan.req("POST", f"/live/{lj.sid}/talk", {})
        ck("nvr: while Sam talks, Jordan is told someone else is talking (409 talk_busy)",
           st == 409 and b.get("code") == "talk_busy", (st, b))
        # removing Sam stops Sam's talk at once
        n1 = len((await nvr(s))["talks"])
        sam_id = next(p["id"] for p in e_row["people"] if p["name"] == "Sam")
        t_rm = time.monotonic()
        r = await ws.call({"type": "xenia/person_remove", "share_id": e_row["id"], "person_id": sam_id})
        m = await ts.next(5)
        ck(f"nvr: removing Sam ends the talk at once ({time.monotonic() - t_rm:.2f} s, code {m and m.get('code')})",
           m and m.get("type") == "end" and m.get("code") == "signed_out" and time.monotonic() - t_rm < 1.5, m)
        feeder.cancel()
        await asyncio.sleep(0.5)
        nv = await nvr(s)
        ck("nvr: ...and the NVR got its reset", nv["talks"][n1 - 1]["reset"] is True and nv["open"] is False, nv["talks"][-1:])
        await ls.close(tell=False)
        # Jordan can talk now
        st, t = await jordan.req("POST", f"/live/{lj.sid}/talk", {})
        tj = TalkSocket(s, jordan, lj.sid)
        if st == 200:
            await tj.open(t["ticket"])
        m = await tj.next() if st == 200 else None
        ck("nvr: Jordan can talk once Sam's talk is over", m and m.get("type") == "ready", (st, t, m))
        await tj.stream(melody(16000, 0.5))
        await tj.next()
        await lj.close()

        if not SKIP_SILENT:
            st, t = await jordan.req("POST", f"/live/{lj.sid}/talk", {})
            lj2 = Live(jordan, SIDE, send_audio=False)
            await lj2.start()
            st, t = await jordan.req("POST", f"/live/{lj2.sid}/talk", {})
            tq = TalkSocket(s, jordan, lj2.sid)
            await tq.open(t["ticket"])
            await tq.next()
            await tq.stream(melody(16000, 0.5), stop=False)
            print("   (talk open, no sound for 45 s; the page keeps pinging)")
            t_q = time.monotonic()
            m = None
            while time.monotonic() - t_q < 55:
                m = await tq.next(5)
                if m and m.get("type") == "end":
                    break
                await lj2.alive()
            ck(f"nvr: 45 s without sound ends the talk (talk_silent after {time.monotonic() - t_q:.0f} s), the live view goes on",
               m and m.get("code") == "talk_silent" and (await lj2.alive())[0] == 200, m)
            await lj2.close()
        for sid in (e_row["id"], f_row["id"]):
            await ws.call({"type": "xenia/revoke", "share_id": sid})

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
