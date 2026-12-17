"""Live "Speak to the house" test on a TEST Home Assistant with the dev speakers (haE).

    python tools/e2e_announce.py http://127.0.0.1:18165 <haE dir>

Needs <haE dir>/dev_creds.json (onboard.py) and, in that home's custom_components, the
dev-only `speakertest` integration (test speakers that record play_media / announce and
fetch the audio as a real speaker would, a voice satellite, a local test voice) and the
`alexa_media` stand-in (an Echo media player and notify.alexa_media). Fictional people
only. Never point this at a real home.

Covers: typed text spoken in the home's voice and played with announce on the allowed
speaker only; the speaker fetches the address over plain HTTP and it decodes; a voice
message (webm/opus, as Chrome records) gets the name in front and plays; the satellite
and the Echo get theirs the right way; refusals for a speaker not allowed, a share
without sign-in, a public link, the limits, quiet hours, bad recordings; the address
without its signature, and after the share is turned off; the share's activity lines
(never the words), the Logbook; removing the person ends it.
"""
from __future__ import annotations

import asyncio
import fractions
import io
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import aiohttp
import av
import numpy as np

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18165"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haE")
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
KITCHEN, LIVING, BED, RADIO = ("media_player.kitchen_speaker", "media_player.living_room_speaker",
                               "media_player.bedroom_speaker", "media_player.old_radio")
HALL, ECHO = "assist_satellite.hall_voice", "media_player.echo_kitchen"
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {str(detail)[:600]}"))


def tone(seconds, fmt="webm", codec="libopus", rate=48000):
    """A recording like a browser's MediaRecorder makes: 440 Hz, mono."""
    buf = io.BytesIO()
    with av.open(buf, "w", format=fmt) as oc:
        st = oc.add_stream(codec, rate=rate)
        st.codec_context.layout = "mono"
        n, pts = 960, 0
        while pts < seconds * rate:
            t = (np.arange(n) + pts) / rate
            s = (0.2 * 32767 * np.sin(2 * math.pi * 440 * t)).astype(np.int16)
            fr = av.AudioFrame.from_ndarray(s.reshape(1, -1), format="s16", layout="mono")
            fr.sample_rate, fr.pts, fr.time_base = rate, pts, fractions.Fraction(1, rate)
            pts += n
            for p in st.encode(fr):
                oc.mux(p)
        for p in st.encode(None):
            oc.mux(p)
    return buf.getvalue()


class WS:
    def __init__(self, s):
        self.s, self.n, self.ws = s, 0, None

    async def call(self, msg):
        async with self.s.ws_connect(BASE + "/api/websocket") as w:
            await w.receive_json()
            await w.send_json({"type": "auth", "access_token": TOK})
            await w.receive_json()
            await w.send_json({"id": 1, **msg})
            while True:
                r = await w.receive_json(timeout=30)
                if r.get("id") == 1 and r.get("type") == "result":
                    return r


class Phone:
    def __init__(self, s, row, key):
        self.s, self.id, self.key = s, row["id"], key
        self.session = None

    def hdr(self, ctype="application/json"):
        h = {"X-Scifx-Key": self.key, "Content-Type": ctype}
        if self.session:
            h["X-Scifx-Session"] = self.session
        return h

    async def req(self, method, path, body=None, raw=None, ctype="application/json"):
        data = raw if raw is not None else (None if body is None else json.dumps(body))
        async with self.s.request(method, f"{BASE}/api/scifx-share/{self.id}{path}", headers=self.hdr(ctype),
                                  data=data) as r:
            try:
                b = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                b = {}
            return r.status, b or {}

    async def signin(self, code):
        st, b = await self.req("POST", "/signin", {"code": code})
        self.session = b.get("session")
        return st, b

    async def say(self, to, text):
        return await self.req("POST", "/announce", {"to": to, "text": text})

    async def voice(self, to, blob, ctype="audio/webm;codecs=opus"):
        q = to if to == "all" else ",".join(to)
        return await self.req("POST", f"/announce/voice?to={q}", raw=blob, ctype=ctype)


async def calls(s):
    async with s.get(BASE + "/api/speakertest/calls", headers=OWNER) as r:
        return await r.json()


async def reset(s):
    async with s.post(BASE + "/api/speakertest/reset", headers=OWNER) as r:
        await r.read()


async def mode(s, **kw):
    async with s.post(BASE + "/api/speakertest/mode", headers=OWNER, json=kw) as r:
        await r.read()


async def wait_fetched(s, n=1, t=10):
    """Until n speaker calls have fetched their audio."""
    end = time.time() + t
    c = {}
    while time.time() < end:
        c = await calls(s)
        done = [x for x in c["calls"] if x.get("kind") in ("play_media", "announce") and "fetch" in x]
        if len(done) >= n:
            return c
        await asyncio.sleep(0.3)
    return c


async def ledger(ws, sid, n=60):
    r = await ws.call({"type": "xenia/ledger", "share_id": sid, "limit": n})
    rows = r.get("result") or []
    return rows.get("rows", rows) if isinstance(rows, dict) else rows


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        ws = WS(s)
        print("0. Setup (test home only)")
        # No internet voices: the onboarding's Google Translate voice goes, the test voice stays.
        async with s.get(BASE + "/api/config/config_entries/entry", headers=OWNER) as r:
            entries = await r.json()
        for e in entries:
            if e["domain"] == "google_translate":
                async with s.delete(BASE + f"/api/config/config_entries/entry/{e['entry_id']}", headers=OWNER) as r:
                    await r.read()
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
        await reset(s)
        await mode(s)
        async with s.get(BASE + "/api/states/tts.google_translate_en_com", headers=OWNER) as r:
            ck("setup: no internet voice left (only the local test voice)", r.status == 404, r.status)

        async def make(label, ents, **kw):
            r = await ws.call({"type": "xenia/create", "label": label, "entities": ents, "no_end": True, **kw})
            if not r.get("success"):
                return r, None
            row = r["result"]
            return row, row["link"].split("#k=", 1)[1]

        print("\n1. Shares and the Announce level")
        row, _ = await make("Bad", [{"entity_id": KITCHEN, "access": "announce"}])
        ck("panel: announce without sign-in codes is refused with a sentence",
           not row.get("success", True) and "sign-in" in str(row.get("error", {}).get("message", "")), row)
        row, _ = await make("Bad2", [{"entity_id": "tts.test_voice", "access": "announce"}], auth=True,
                            people=[{"name": "Sam", "code": "24681357"}])
        ck("panel: announce on something that is not a speaker is refused", not row.get("success", True), row)
        pub_row, pub_key = await make("Bad3", [{"entity_id": KITCHEN, "access": "announce"}], public=True)
        ck("panel: a public link drops announce to see only",
           pub_row.get("entities") and pub_row["entities"][0]["access"] == "view", pub_row)
        a_row, a_key = await make("Sam and Jordan at home", [
            {"entity_id": KITCHEN, "access": "announce"}, {"entity_id": HALL, "access": "announce"},
            {"entity_id": ECHO, "access": "announce"}, {"entity_id": LIVING, "access": "control"},
            {"entity_id": RADIO, "access": "announce"}], auth=True,
            people=[{"name": "Sam", "code": "24681357"}, {"name": "Jordan", "code": "13572468"}])
        ck("panel: the announce share is made", a_key, a_row)
        b_row, b_key = await make("Riley's visit", [{"entity_id": KITCHEN, "access": "view"}])
        now = datetime.now(timezone.utc)
        q = f"{(now - timedelta(hours=1)):%H:%M}-{(now + timedelta(hours=1)):%H:%M}"
        q_row, q_key = await make("Quiet house", [{"entity_id": KITCHEN, "access": "announce"}], auth=True,
                                  people=[{"name": "Riley", "code": "11223344"}], limits={"announce_quiet": q})
        ck("panel: a share with quiet hours", q_key and (q_row.get("limits") or {}).get("announce_quiet") == q, q_row)
        r = await ws.call({"type": "xenia/create", "label": "Bad4", "no_end": True, "entities": [{"entity_id": KITCHEN, "access": "announce"}],
                           "auth": True, "people": [{"name": "Sam", "code": "24681357"}], "limits": {"announce_quiet": "07:00-07:00"}})
        ck("panel: quiet hours that end when they start are refused", not r.get("success"), r)

        sam = Phone(s, a_row, a_key)
        st, b = await sam.req("GET", "/announce")
        ck("page: before sign-in, /announce asks to sign in (401)", st == 401 and b.get("code") == "sign_in", (st, b))
        st, _ = await sam.signin("24681357")
        ck("sam: signs in", st == 200 and sam.session)
        st, body = await sam.req("GET", "/state?open=1")
        acc = {e["entity_id"]: e["access"] for e in body.get("entities", [])}
        ck("state: speakers carry the announce level, the control one control",
           acc.get(KITCHEN) == "announce" and acc.get(HALL) == "announce" and acc.get(LIVING) == "control", acc)
        ck("state: no audio addresses in /state", "xenia-announce" not in json.dumps(body))
        ck("state: announce gives no play/pause actions", not next(e for e in body["entities"] if e["entity_id"] == KITCHEN).get("actions"))
        st, info = await sam.req("GET", "/announce")
        spk = {x["entity_id"]: x for x in info.get("speakers", [])}
        ck("info: the four announce speakers are listed", set(spk) == {KITCHEN, HALL, ECHO, RADIO}, spk)
        ck("info: kitchen takes typed and voice, and ducks the music",
           spk.get(KITCHEN, {}).get("voice") and spk[KITCHEN].get("typed") and spk[KITCHEN].get("ducks"), spk.get(KITCHEN))
        ck("info: the Echo (Alexa Media Player, by platform) is typed only",
           spk.get(ECHO, {}).get("kind") == "alexa" and spk[ECHO]["typed"] and not spk[ECHO]["voice"], spk.get(ECHO))
        ck("info: the satellite takes voice", spk.get(HALL, {}).get("kind") == "satellite" and spk[HALL]["voice"])
        ck("info: the radio without play_media can't take messages", spk.get(RADIO, {}).get("typed") is False)
        ck("info: limits and no quiet hours", info.get("max_chars") == 200 and info.get("max_s") == 20
           and info.get("quiet") is None and info.get("quiet_now") is False, info)

        print("\n2. A typed message")
        # Home Assistant keeps spoken audio in memory for a while: a fresh text each run, so the voice is asked again.
        dinner = f"Dinner is ready, come down {random.randint(0, 99999):05d}"
        leaving = f"Leaving in five minutes {random.randint(0, 99999):05d}"
        st, b = await sam.say([KITCHEN], dinner)
        ck("typed: sent to the kitchen (200)", st == 200 and b.get("ok") and b["sent"][0]["ok"], (st, b))
        ck("typed: the page is told who got it", b.get("say") == "Sent to Kitchen speaker.", b.get("say"))
        c = await wait_fetched(s, 1)
        pm = [x for x in c["calls"] if x.get("kind") == "play_media"]
        ck("typed: one play_media, on the kitchen only", len(pm) == 1 and pm[0]["entity_id"] == KITCHEN, pm)
        p = pm[0] if pm else {}
        ck("typed: with announce=True and media_content_type music",
           p.get("announce") is True and p.get("media_type") == "music", p)
        ck("typed: an address at the home's internal URL, signed",
           str(p.get("media_id", "")).startswith(BASE + "/api/xenia-announce/clip/") and "authSig=" in p.get("media_id", ""), p.get("media_id"))
        fx = p.get("fetch", {})
        ck("typed: the speaker fetched it without a login (200, audio/mpeg)",
           fx.get("status") == 200 and fx.get("content_type") == "audio/mpeg", fx)
        ck("typed: it decodes as MP3 with sound", fx.get("format") == "mp3" and fx.get("seconds", 0) > 0.5, fx)
        ck("typed: the home's voice was asked 'Message from Sam. ...'",
           c["tts"] and c["tts"][-1]["message"] == "Message from Sam. " + dinner, c["tts"])
        ck("typed: no other speaker was touched", not any(x.get("entity_id") in (BED, LIVING) for x in c["calls"]))
        clip_url = p.get("media_id")

        print("\n3. Limits")
        st, b = await sam.say([KITCHEN], "Again")
        ck("limit: a second message within 15 s waits (429, with seconds)",
           st == 429 and b.get("code") == "announce_wait" and 0 < b.get("wait_s", 0) <= 15, (st, b))
        jordan = Phone(s, a_row, a_key)
        await jordan.signin("13572468")
        await reset(s)
        st, b = await jordan.say("all", leaving)
        rows = {x["entity_id"]: x for x in b.get("sent", [])}
        ck("all: Jordan is not held up by Sam's limit", st == 200, (st, b))
        ck("all: kitchen, hall and the Echo got it", all(rows.get(e, {}).get("ok") for e in (KITCHEN, HALL, ECHO)), rows)
        ck("all: the radio is listed as not able to take messages",
           rows.get(RADIO, {}).get("ok") is False and "can't take messages" in rows[RADIO].get("say", ""), rows.get(RADIO))
        c = await wait_fetched(s, 2)
        an = [x for x in c["calls"] if x.get("kind") == "announce"]
        ck("satellite: assist_satellite.announce with the audio and the text",
           an and an[0]["entity_id"] == HALL and an[0]["message"] == "Message from Jordan. " + leaving
           and str(an[0]["original_media_id"]).startswith(BASE + "/api/xenia-announce/clip/"), an)
        ck("satellite: it fetched and decoded the audio", an and an[0].get("fetch", {}).get("format") == "mp3", an)
        alx = [x for x in c["calls"] if x.get("kind") == "alexa_notify"]
        ck("alexa: notify.alexa_media with the text, the Echo as target, type announce",
           alx and alx[0]["message"] == "Message from Jordan. " + leaving and alx[0]["target"] == [ECHO]
           and (alx[0].get("data") or {}).get("type") == "announce", alx)
        ck("alexa: never sent audio (no play_media on the Echo)",
           not any(x.get("kind") == "play_media" and x.get("entity_id") == ECHO for x in c["calls"]))
        ck("all: the control-only living room was not touched", not any(x.get("entity_id") == LIVING for x in c["calls"]))

        print("\n4. A voice message")
        await reset(s)
        print("   (waiting 15 s for Sam's next message)")
        await asyncio.sleep(15.2)
        rec = tone(4)
        st, b = await sam.voice("all", rec)
        rows = {x["entity_id"]: x for x in b.get("sent", [])}
        ck("voice: sent (200)", st == 200 and b.get("ok"), (st, b))
        ck("voice: kitchen and hall got it", rows.get(KITCHEN, {}).get("ok") and rows.get(HALL, {}).get("ok"), rows)
        ck("voice: the Echo is left out, saying typed messages only",
           rows.get(ECHO, {}).get("ok") is False and rows[ECHO].get("say") == "These speakers take typed messages only.", rows.get(ECHO))
        c = await wait_fetched(s, 2)
        pm = [x for x in c["calls"] if x.get("kind") == "play_media" and x["entity_id"] == KITCHEN]
        ck("voice: play_media with announce on the kitchen", pm and pm[0]["announce"] is True and pm[0]["media_type"] == "music", pm)
        fx = pm[0].get("fetch", {}) if pm else {}
        name_s = None
        ck("voice: the speaker fetched an MP3 and it decodes", fx.get("status") == 200 and fx.get("format") == "mp3", fx)
        name_s = min(8.0, max(0.6, 0.05 * len("Message from Sam.")))
        ck("voice: the name in the home's voice goes first (asked now, or still in its memory and as long)",
           any(x["message"] == "Message from Sam." for x in c["tts"]) or abs(fx.get("seconds", 0) - (name_s + 4.25)) < 0.35, c["tts"])
        ck("voice: the MP3 is the name, a short gap and the 4 s recording",
           abs(fx.get("seconds", 0) - (name_s + 0.25 + 4)) < 0.35, (fx.get("seconds"), name_s + 4.25))
        an = [x for x in c["calls"] if x.get("kind") == "announce"]
        ck("voice: the satellite got the same audio", an and an[0].get("fetch", {}).get("format") == "mp3"
           and an[0]["original_media_id"] == pm[0]["media_id"], an)
        voice_url = pm[0]["media_id"] if pm else None
        ck("voice: no audio to the Echo", not any(x.get("kind") == "alexa_notify" for x in c["calls"]))

        print("\n5. Refusals")
        await asyncio.sleep(15.2)
        await reset(s)
        st, b = await sam.voice([ECHO], tone(1))
        ck("refuse: a voice message to the Echo alone (409 typed_only)", st == 409 and b.get("code") == "typed_only", (st, b))
        st, b = await sam.say([BED], "Hello")
        ck("refuse: a speaker not in the share (403 out_of_scope)", st == 403 and b.get("code") == "out_of_scope", (st, b))
        st, b = await sam.say([LIVING], "Hello")
        ck("refuse: a speaker the share only controls (403 out_of_scope)", st == 403 and b.get("code") == "out_of_scope", (st, b))
        st, b = await sam.say([KITCHEN, BED], "Hello")
        ck("refuse: one allowed and one not refuses the whole message", st == 403, (st, b))
        st, b = await sam.say([KITCHEN], "x" * 201)
        ck("refuse: 201 characters (400 long_text)", st == 400 and b.get("code") == "long_text", (st, b))
        st, b = await sam.say([KITCHEN], "  ")
        ck("refuse: empty text (400)", st == 400 and b.get("code") == "empty_text", (st, b))
        st, b = await sam.voice([KITCHEN], b"RIFF" + bytes(4000), "audio/wav")
        ck("refuse: a WAV upload (415 audio_type)", st == 415 and b.get("code") == "audio_type", (st, b))
        # A recording counts before it is read, so each refused one uses up Sam's
        # message: wait out the gap before the next, or it is refused as announce_wait.
        print("   (waiting 15 s between refused recordings: each one counts)")
        await asyncio.sleep(15.2)
        st, b = await sam.voice([KITCHEN], rec, "audio/mp4")
        ck("refuse: webm bytes declared as mp4 (415)", st == 415, (st, b))
        await asyncio.sleep(15.2)
        st, b = await sam.voice([KITCHEN], b"\x1a\x45\xdf\xa3" + os.urandom(6000))
        ck("refuse: random bytes behind a webm header (400 bad_audio)", st == 400 and b.get("code") == "bad_audio", (st, b))
        st, b = await sam.voice([KITCHEN], b"\x1a\x45\xdf\xa3" + bytes(1_600_000))
        ck("refuse: over 1.5 MB (413)", st == 413 and b.get("code") == "big_audio", (st, b))
        await asyncio.sleep(15.2)
        st, b = await sam.voice([KITCHEN], tone(23))
        ck("refuse: 23 s (400 long_audio)", st == 400 and b.get("code") == "long_audio", (st, b))
        c = await calls(s)
        ck("refuse: none of these reached a speaker", not c["calls"], c["calls"][:3])
        riley = Phone(s, b_row, b_key)
        await riley.req("GET", "/state?open=1")
        st, b = await riley.say("all", "Hello")
        ck("refuse: a share without announce (403 no_announce)", st == 403 and b.get("code") == "no_announce", (st, b))
        pub = Phone(s, pub_row, pub_key) if pub_key else None
        if pub:
            await pub.req("GET", "/state?open=1")
            st, b = await pub.say("all", "Hello")
            ck("refuse: a public link never speaks (403 no_announce)", st == 403 and b.get("code") == "no_announce", (st, b))
        nobody = Phone(s, a_row, a_key)
        st, b = await nobody.say("all", "Hello")
        ck("refuse: no sign-in on the announce share (401 sign_in)", st == 401 and b.get("code") == "sign_in", (st, b))
        rq = Phone(s, q_row, q_key)
        await rq.signin("11223344")
        st, info = await rq.req("GET", "/announce")
        ck("quiet: the page is told it is quiet now, with the hours", info.get("quiet_now") is True and
           info.get("quiet_say") == f"Messages are off between {q.replace('-', ' and ')}.", info)
        st, b = await rq.say("all", "Hello")
        ck("quiet: refused (403 quiet_hours) with the hours", st == 403 and b.get("code") == "quiet_hours"
           and q.split("-")[0] in b.get("say", ""), (st, b))
        c = await calls(s)
        ck("refuse: still nothing reached a speaker", not c["calls"], c["calls"][:3])

        print("\n6. The address a speaker fetches")
        async with s.get(clip_url) as r:
            ck("clip: the typed message's audio still fetches within 5 minutes", r.status == 200, r.status)
        bare = clip_url.split("?", 1)[0]
        async with s.get(bare) as r:
            ck("clip: without its signature it is refused (401)", r.status == 401, r.status)
        tok = bare.rsplit("/", 1)[1]
        other = clip_url.replace(tok, ("A" if tok[0] != "A" else "B") + tok[1:])
        async with s.get(other) as r:
            ck("clip: another token with this signature is refused", r.status in (401, 403, 404), r.status)
        async with s.get(bare, headers=OWNER) as r:
            ck("clip: the owner's own Home Assistant login can fetch it too", r.status == 200, r.status)

        print("\n7. Speakers that do not answer")
        await mode(s, fail=[KITCHEN])
        await asyncio.sleep(15.2)
        st, b = await sam.say([KITCHEN], "Is anyone home")
        ck("fail: a speaker that refuses -> 502 with a sentence", st == 502 and b.get("sent") and
           b["sent"][0]["say"] == "The speaker did not respond.", (st, b))
        await mode(s, unavailable=[HALL])
        await asyncio.sleep(15.2)
        st, b = await sam.say([KITCHEN, HALL], "Is anyone home")
        rows = {x["entity_id"]: x for x in b.get("sent", [])}
        ck("fail: an unavailable speaker is said so, the others still get it",
           st == 200 and rows.get(KITCHEN, {}).get("ok") and rows.get(HALL, {}).get("say") ==
           "This speaker is not available right now.", (st, b))
        await mode(s)

        print("\n8. History")
        lines = await ledger(ws, a_row["id"])
        ann = [x for x in lines if x.get("what") == "announce"]
        ck("history: a line per message", len(ann) >= 4, len(ann))
        t1 = next((x for x in ann if x.get("who") == "Sam" and x.get("kind") == "text" and x.get("chars") == len(dinner)), None)
        ck("history: Sam, typed, its length in characters, to the kitchen", t1 and t1.get("to") == [KITCHEN] and t1.get("sent") == 1, ann[:4])
        v1 = next((x for x in ann if x.get("kind") == "voice"), None)
        ck("history: Sam, voice, 4 s, to kitchen and hall", v1 and v1.get("who") == "Sam" and abs(v1.get("seconds", 0) - 4) < 0.3
           and set(v1.get("to", [])) == {KITCHEN, HALL}, v1)
        j1 = next((x for x in ann if x.get("who") == "Jordan"), None)
        ck("history: Jordan's to all", j1 and set(j1.get("to", [])) == {KITCHEN, HALL, ECHO}, j1)
        blob = json.dumps(lines)
        ck("history: never the words", "Dinner" not in blob and "Leaving" not in blob and "anyone home" not in blob)
        ref = {x.get("code") for x in lines if x.get("what") == "refused"}
        ck("history: refusals written with their codes",
           {"announce_wait", "out_of_scope", "typed_only", "long_text", "audio_type", "bad_audio", "big_audio",
            "long_audio"} <= ref, ref)
        ck("history: a failed speaker is written", any(x.get("what") == "failed" and x.get("entity") == KITCHEN
                                                     and x.get("action") == "announce" for x in lines))
        qlines = await ledger(ws, q_row["id"])
        ck("history: quiet hours refusal on that share", any(x.get("code") == "quiet_hours" for x in qlines))
        start = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
        async with s.get(BASE + f"/api/logbook/{start}", headers=OWNER) as r:
            lb = await r.json()
        # The Logbook says it in the Activity tab's words (activity.logbook_message).
        ck("logbook: 'Sam announced on it via ...' on the kitchen",
           any(x.get("name") == "Sam" and "announced on it via Sam and Jordan at home" in (x.get("message") or "")
               and x.get("entity_id") == KITCHEN for x in lb), [x for x in lb if "via" in (x.get("message") or "")][:3])
        ck("logbook: a voice message line", any("sent a voice message to it via" in (x.get("message") or "") for x in lb))
        ck("logbook: never the words", "Dinner" not in json.dumps(lb))

        print("\n9. Ending it")
        sam_id = next(p["id"] for p in a_row["people"] if p["name"] == "Sam")
        r = await ws.call({"type": "xenia/person_remove", "share_id": a_row["id"], "person_id": sam_id})
        ck("end: Sam removed", r.get("success"), r)
        await asyncio.sleep(15.2)
        st, b = await sam.say([KITCHEN], "Still here")
        ck("end: Sam's session can no longer speak (401 signed_out)", st == 401 and b.get("code") == "signed_out", (st, b))
        async with s.get(voice_url) as r:
            ck("end: the voice message's audio still fetches before the share is off", r.status == 200, r.status)
        r = await ws.call({"type": "xenia/revoke", "share_id": a_row["id"]})
        await asyncio.sleep(0.5)
        st, b = await jordan.say([KITCHEN], "Hello")
        ck("end: turning the share off ends it (410 revoked)", st == 410 and b.get("code") == "revoked", (st, b))
        async with s.get(voice_url) as r:
            ck("end: ...and its audio is deleted at once (404)", r.status == 404, r.status)
        async with s.get(clip_url) as r:
            ck("end: ...all of its audio", r.status == 404, r.status)
        for sid in (b_row["id"], q_row["id"]):
            await ws.call({"type": "xenia/revoke", "share_id": sid})
    print(f"\n{sum(results)}/{len(results)} live announce checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
