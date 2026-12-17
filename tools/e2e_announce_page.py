"""Speak to the house on the real phone page, in headless Edge (CDP), on a TEST Home Assistant (haE).

    python tools/e2e_announce_page.py http://127.0.0.1:18165 <haE dir> <out dir for screenshots>

Needs the dev `speakertest` and `alexa_media` stand-in integrations on that home (see
e2e_announce.py), and the dev panel helper .dev/panel_cdp.py next to the home's folder for the
owner's panel part (skipped without it). Edge gets a fake microphone (its built-in test tone), so MediaRecorder
records real audio. 127.0.0.1 is a secure context; the home's LAN address over http is
not, which is how "Recording needs a secure (https) address" is checked. Fictional people only.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import random
import socket

import aiohttp

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18165"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haE")
OUT = sys.argv[3] if len(sys.argv) > 3 else os.path.join(tempfile.gettempdir(), "xenia-announce-shots")
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
PORT = 9367
KITCHEN, HALL, ECHO = "media_player.kitchen_speaker", "assist_satellite.hall_voice", "media_player.echo_kitchen"
results = []

HELP = r"""
window.box = () => document.querySelector('section.ann');
window.vis = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
window.btnIn = (root, text) => [...(root || document).querySelectorAll('button')].find((b) => vis(b) && b.textContent.trim() === text);
window.press = (root, text) => { const b = btnIn(root, text); if (!b) throw new Error('no button ' + text); b.click(); return true; };
window.spk = (name) => [...box().querySelectorAll('.ann-spk')].find((b) => b.textContent.trim() === name);
window.pd = (el, type) => el.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerId: 7, button: 0, isPrimary: true }));
window.note = () => { const n = box().querySelector('.ann-note'); return vis(n) ? n.textContent : ''; };
window.stat = () => box().querySelector('.ann-status').textContent;
"""


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {str(detail)[:500]}"))


class Edge:
    def __init__(self, s):
        self.s, self.n = s, 0

    async def __aenter__(self):
        os.makedirs(OUT, exist_ok=True)
        self.prof = tempfile.mkdtemp()
        self.p = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={self.prof}",
                                   "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                   "--autoplay-policy=no-user-gesture-required", "--window-size=420,1000",
                                   "--hide-scrollbars", "about:blank"])
        for _ in range(60):
            try:
                async with self.s.get(f"http://127.0.0.1:{PORT}/json") as r:
                    tab = next(t for t in await r.json() if t.get("type") == "page")
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.25)
        self.ws = await self.s.ws_connect(tab["webSocketDebuggerUrl"], max_msg_size=0)
        await self.cdp("Page.enable")
        await self.cdp("Emulation.setDeviceMetricsOverride", width=400, height=900, deviceScaleFactor=2, mobile=True)
        return self

    async def __aexit__(self, *exc):
        self.p.terminate()

    async def cdp(self, method, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        while True:
            m = await self.ws.receive_json()
            if m.get("id") == self.n:
                return m.get("result", {})

    async def js(self, expr):
        r = await self.cdp("Runtime.evaluate", expression=HELP + f"(async () => {{ {expr} }})()", returnByValue=True,
                           awaitPromise=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description") or str(r))
        return r.get("result", {}).get("value")

    async def until(self, expr, s=12.0):
        end = time.time() + s
        while time.time() < end:
            try:
                if await self.js(expr):
                    return True
            except RuntimeError:
                pass
            await asyncio.sleep(0.25)
        return False

    async def go(self, url):
        await self.cdp("Page.navigate", url="about:blank")
        await asyncio.sleep(0.3)
        await self.cdp("Page.navigate", url=url)
        return await self.until("return !!document.querySelector('article, .signin-form, .screen, section.ann');", 15)

    async def signin(self, code):
        await self.until("return !!document.querySelector('.signin-form');", 10)
        await self.js(f"const i = document.querySelector('.code-in'); i.value = '{code}'; "
                      "document.querySelector('.signin-form').requestSubmit(); return 1;")

    async def shot(self, name):
        await asyncio.sleep(0.4)
        img = await self.cdp("Page.captureScreenshot", format="png")
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(base64.b64decode(img["data"]))
        print("  shot", os.path.join(OUT, name))


def lan_ip() -> str:
    """This machine's own address on its network (a UDP socket is pointed, nothing is sent)."""
    k = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        k.connect(("192.0.2.1", 9))
        return k.getsockname()[0]
    finally:
        k.close()


async def owner_call(s, msg):
    async with s.ws_connect(BASE + "/api/websocket") as w:
        await w.receive_json()
        await w.send_json({"type": "auth", "access_token": TOK})
        await w.receive_json()
        await w.send_json({"id": 1, **msg})
        while True:
            r = await w.receive_json(timeout=30)
            if r.get("id") == 1 and r.get("type") == "result":
                return r


async def calls(s):
    async with s.get(BASE + "/api/speakertest/calls", headers=OWNER) as r:
        return await r.json()


async def reset(s):
    async with s.post(BASE + "/api/speakertest/reset", headers=OWNER) as r:
        await r.read()


async def fetched(s, kind="play_media", t=10):
    end = time.time() + t
    while time.time() < end:
        c = await calls(s)
        hit = [x for x in c["calls"] if x.get("kind") == kind and "fetch" in x]
        if hit:
            return hit, c
        await asyncio.sleep(0.3)
    return [], await calls(s)


async def panel(s) -> None:
    """The owner's side: Can announce on speakers, satellites pickable, the note, quiet hours, saved."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(DIR)))
    try:
        from panel_cdp import Panel, ha_ws
    except ImportError:
        print("\n9. Panel: skipped (no .dev/panel_cdp.py)")
        return
    print("\n9. The owner's panel")
    creds = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))
    async with Panel(s, OUT, port=9368) as p:
        await p.open(BASE, creds)
        await p.js("newForm(); return true;")
        await p.js("type($('#label'), 'Panel speakers'); click('Pick devices'); return true;", 1.0)
        await p.js("type($('input[type=search]'), 'kitchen speaker'); tick('media_player.kitchen_speaker'); return true;")
        segs = await p.js("return [...row('media_player.kitchen_speaker').querySelectorAll('.seg button')].map((b) => b.textContent);", 0)
        ck("panel: a media player offers See only, Can control, Can announce", segs == ["See only", "Can control", "Can announce"], segs)
        await p.js("row('media_player.kitchen_speaker').querySelector('[data-a=announce]').click(); return true;")
        note = await p.js("const n = row('media_player.kitchen_speaker').querySelector('.notify'); return visible(n) ? n.textContent : '';", 0)
        ck("panel: without codes the note says announcing needs sign-in", note.startswith("Announcing needs sign-in with codes"), note)
        ck("panel: the count says 1 can announce", "1 can announce" in (await p.js("return P().host._countEl.textContent;", 0) or ""))
        ck("panel: quiet hours fields show once a speaker can announce", await p.js("return visible($('#aqfrom')) && visible($('#aqto'));", 0))
        await p.js("type($('input[type=search]'), 'hall voice'); return true;")
        ck("panel: voice satellites can be picked now", await p.js("return !!row('assist_satellite.hall_voice');", 0))
        await p.js("tick('assist_satellite.hall_voice'); return true;")
        segs = await p.js("return [...row('assist_satellite.hall_voice').querySelectorAll('.seg button')].map((b) => b.textContent);", 0)
        ck("panel: a satellite offers See only, Can announce (no control)", segs == ["See only", "Can announce"], segs)
        await p.js("row('assist_satellite.hall_voice').querySelector('[data-a=announce]').click(); return true;")
        await p.js("$('#auth').click(); return true;")
        await p.js("type($('input[aria-label=\"Name of the person\"]'), 'Sam'); click('Add person'); return true;")
        await p.js("type($('input[type=search]'), 'kitchen speaker'); return true;")
        note = await p.js("const n = row('media_player.kitchen_speaker').querySelector('.notify'); return visible(n) ? n.textContent : '';", 0)
        ck("panel: with codes the note says what they can and can't do",
           note == "They can send short spoken messages to this speaker. They can't play, pause or change the volume.", note)
        await p.js("type($('#aqfrom'), '22:00'); type($('#aqto'), '07:00'); return true;")
        await p.shot("7-panel-form.png", 1100)
        await p.js("click('Create share'); return true;", 2.5)
        err = await p.js("const e = $('.footer .failure'); return e && !e.hidden ? e.textContent : '';", 0)
        ck("panel: the share is created", not err, err)
        tok = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
        call = await ha_ws(s, BASE, tok)
        ok, info = await call({"type": "xenia/info"})
        rows = info.get("shares", info) if isinstance(info, dict) else info
        row = next((x for x in rows if isinstance(x, dict) and x.get("label") == "Panel speakers"), None)
        acc = {e["entity_id"]: e["access"] for e in (row or {}).get("entities", [])}
        ck("panel: saved with announce on both speakers", acc == {KITCHEN: "announce", HALL: "announce"}, acc)
        ck("panel: saved with sign-in and quiet hours 22:00-07:00",
           row and row.get("auth") and (row.get("limits") or {}).get("announce_quiet") == "22:00-07:00", row and row.get("limits"))
        line = await p.js("const s = {id: 'x', entities: [{entity_id: 'media_player.kitchen_speaker', name: 'Kitchen speaker'}]};"
                          " return P().host._sayRow({what: 'announce', who: 'Sam', kind: 'text', chars: 15,"
                          " to: ['media_player.kitchen_speaker']}, s)[0];", 0)
        ck("panel: the activity line reads 'Sam spoke on Kitchen speaker (typed message, 15 characters)'",
           line == "Sam spoke on Kitchen speaker (typed message, 15 characters)", line)
        line = await p.js("const s = {id: 'x', entities: []};"
                          " return P().host._sayRow({what: 'refused', who: 'Sam', code: 'quiet_hours'}, s)[0];", 0)
        ck("panel: a quiet-hours refusal reads plainly", line == "Refused for Sam: quiet hours for messages", line)
        if row:
            await call({"type": "xenia/revoke", "share_id": row["id"]})


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        r = await owner_call(s, {"type": "xenia/create", "label": "Home with Sam", "no_end": True, "auth": True,
                                 "people": [{"name": "Sam", "code": "24681357"}],
                                 "entities": [{"entity_id": KITCHEN, "access": "announce"},
                                              {"entity_id": HALL, "access": "announce"},
                                              {"entity_id": ECHO, "access": "announce"}]})
        row = r["result"]
        local = row["link"].replace(row["link"].split("/scifx-share/")[0], BASE)
        lan = local.replace("127.0.0.1", lan_ip())     # this machine's own LAN address: not a secure context
        word = f"Dinner is {random.randint(0, 99999):05d}"   # Home Assistant keeps spoken text in memory a while
        await reset(s)

        async with Edge(s) as e:
            print("\n1. The box (127.0.0.1: a secure context)")
            ck("page: opens to sign-in", await e.go(local))
            await e.signin("24681357")
            ck("page: 'Speak to the house' shows after sign-in", await e.until(
                "return vis(box()) && box().querySelector('.ann-title').textContent === 'Speak to the house';", 10))
            ck("page: the speakers to pick, and All speakers", await e.until(
                "return ['All speakers', 'Kitchen speaker', 'Hall voice', 'Echo kitchen'].every((n) => vis(spk(n)));"))
            ck("page: All speakers is picked first", await e.js("return spk('All speakers').getAttribute('aria-pressed') === 'true';"))
            ck("page: Type and Record are offered", await e.js("return !!btnIn(box(), 'Type') && !!btnIn(box(), 'Record');"))
            ck("page: Send is off until something is typed", await e.js("return btnIn(box(), 'Send').disabled;"))
            await e.shot("1-box.png")

            print("\n2. A typed message")
            await e.js("const t = box().querySelector('textarea'); t.value = '" + word + "'; "
                       "t.dispatchEvent(new Event('input', {bubbles: true})); return 1;")
            ck("typed: the counter says 15/200", await e.js("return box().querySelector('.ann-count').textContent === '15/200';"))
            await e.js("return press(box(), 'Send');")
            ck("typed: the page says who got it", await e.until(
                "return stat() === 'Sent to Kitchen speaker, Hall voice and Echo kitchen.';", 12),
               await e.js("return stat();"))
            ck("typed: the box is emptied", await e.js("return box().querySelector('textarea').value === '';"))
            hit, c = await fetched(s)
            ck("typed: the kitchen played it with announce, and it decodes",
               hit and hit[0]["announce"] is True and hit[0]["fetch"].get("format") == "mp3", hit)
            ck("typed: the home's voice said 'Message from Sam. <the text>'",
               any(x["message"] == "Message from Sam. " + word for x in c["tts"]), c["tts"])
            ck("typed: the Echo got the text through notify.alexa_media",
               any(x.get("kind") == "alexa_notify" and x["target"] == [ECHO] for x in c["calls"]))
            ck("limit: the next message waits, the page says so", await e.until(
                "return /^Next message in \\d+ s\\.$/.test(note());", 3), await e.js("return note();"))
            await e.shot("2-sent.png")

            print("\n3. Typed only on the Echo")
            await e.js("spk('Echo kitchen').click(); return 1;")
            ck("echo: picking only the Echo hides Record", await e.until(
                "return spk('Echo kitchen').getAttribute('aria-pressed') === 'true' && !btnIn(box(), 'Record');", 3))
            await e.js("spk('Kitchen speaker').click(); return 1;")
            ck("echo: with the kitchen too, Record is back", await e.until("return !!btnIn(box(), 'Record');", 3))
            await e.js("return press(box(), 'Record');")
            ck("echo: Record says the Echo takes typed messages only", await e.until(
                "return note().includes('Echo kitchen takes typed messages only.') || note().startsWith('Next message');", 3),
               await e.js("return note();"))
            await e.js("spk('Echo kitchen').click(); return 1;")   # just the kitchen now

            print("\n4. A voice message (hold to record)")
            await reset(s)
            print("   (waiting for the 15 s gap)")
            ck("voice: the wait ends by itself", await e.until("return note() === '';", 20), await e.js("return note();"))
            ck("voice: Hold to record", await e.js("return !!btnIn(box(), 'Hold to record');"))
            await e.js("pd(btnIn(box(), 'Hold to record'), 'pointerdown'); return 1;")
            ck("voice: while held it says Release to stop, with a timer", await e.until(
                "return !!btnIn(box(), 'Release to stop') && /^0:0\\d \\/ 0:20$/.test(box().querySelector('.ann-timer').textContent);", 5))
            await asyncio.sleep(2.6)
            await e.shot("3-recording.png")
            await e.js("pd(btnIn(box(), 'Release to stop'), 'pointerup'); return 1;")
            ck("voice: released: Recorded 0:02 (or 0:03), Send and Record again", await e.until(
                "return /^Recorded 0:0[23]$/.test(box().querySelector('.ann-timer').textContent) && !!btnIn(box(), 'Send') && !!btnIn(box(), 'Record again');", 5),
               await e.js("return box().querySelector('.ann-timer').textContent;"))
            await e.shot("4-recorded.png")
            await e.js("return press(box(), 'Send');")
            ck("voice: sent to the kitchen", await e.until("return stat() === 'Sent to Kitchen speaker.';", 12),
               await e.js("return stat();"))
            hit, c = await fetched(s)
            fx = hit[0]["fetch"] if hit else {}
            ck("voice: the kitchen fetched an MP3 that decodes", fx.get("status") == 200 and fx.get("format") == "mp3", fx)
            ck("voice: it is the name and Edge's recording (about 0.85 + 0.25 + 2.6 to 3.5 s)", 3.4 < fx.get("seconds", 0) < 5.0, fx.get("seconds"))
            ck("voice: the name came first (asked now, or still in the voice's memory)",
               any(x["message"] == "Message from Sam." for x in c["tts"]) or fx.get("seconds", 0) > 3.4, c["tts"])

            print("\n5. Tap to start, tap to stop")
            ck("tap: wait for the gap", await e.until("return note() === '';", 20))
            await e.js("const b = btnIn(box(), 'Hold to record'); pd(b, 'pointerdown'); pd(b, 'pointerup'); return 1;")
            ck("tap: a short tap keeps recording (Tap to stop)", await e.until("return !!btnIn(box(), 'Tap to stop');", 5))
            await asyncio.sleep(1.6)
            await e.js("pd(btnIn(box(), 'Tap to stop'), 'pointerdown'); pd(box().querySelector('.ann-rec'), 'pointerup'); return 1;")
            ck("tap: a second tap stops it", await e.until(
                "return /^Recorded 0:0[12]$/.test(box().querySelector('.ann-timer').textContent);", 5),
               await e.js("return box().querySelector('.ann-timer').textContent;"))
            await e.js("const b = box().querySelector('.ann-row button.primary:not([hidden])') || btnIn(box(), 'Send'); if (b) b.click(); return 1;")
            await asyncio.sleep(0.8)
            ck("tap: the tap that stopped it does not also Send",
               await e.js("return /^Recorded/.test(box().querySelector('.ann-timer').textContent) && !!btnIn(box(), 'Send');"))
            await e.js("return press(box(), 'Record again');")
            ck("tap: Record again goes back to Hold to record", await e.until("return !!btnIn(box(), 'Hold to record');", 3))

            print("\n6. Quiet hours, set by the owner while the page is open")
            now = datetime.now(timezone.utc)
            q = f"{(now - timedelta(hours=1)):%H:%M}-{(now + timedelta(hours=1)):%H:%M}"
            r = await owner_call(s, {"type": "xenia/update", "share_id": row["id"], "limits": {"announce_quiet": q}})
            ck("quiet: the owner sets quiet hours", r.get("success"), r)
            ck("quiet: the page says messages are off, with the hours", await e.until(
                f"return note() === 'Messages are off between {q.replace('-', ' and ')}.';", 10), await e.js("return note();"))
            await e.js("return press(box(), 'Type');")
            await e.js("const t = box().querySelector('textarea'); t.value = 'Hello'; t.dispatchEvent(new Event('input', {bubbles: true})); return 1;")
            ck("quiet: Send stays off", await e.js("return btnIn(box(), 'Send').disabled;"))
            await e.shot("5-quiet.png")
            await owner_call(s, {"type": "xenia/update", "share_id": row["id"], "limits": {}})
            ck("quiet: lifted, Send is back", await e.until("return !btnIn(box(), 'Send').disabled;", 10))

            print("\n7. Not a secure address (the home's LAN address over http)")
            ck("lan: opens", await e.go(lan))
            if await e.js("return !!document.querySelector('.signin-form');"):
                await e.signin("24681357")
            await e.until("return vis(box());", 10)
            ck("lan: not a secure context", await e.js("return !window.isSecureContext;"))
            ck("lan: typing still works, Record is not offered", await e.js(
                "return vis(box().querySelector('textarea')) && !btnIn(box(), 'Record');"))
            ck("lan: says 'Recording needs a secure (https) address.'", await e.until(
                "return note() === 'Recording needs a secure (https) address.';", 3), await e.js("return note();"))
            await e.shot("6-not-secure.png")

            print("\n8. A share without announce shows no box; turning the share off ends the page")
            r = await owner_call(s, {"type": "xenia/update", "share_id": row["id"],
                                     "entities": [{"entity_id": KITCHEN, "access": "view"}]})
            ck("edit: the owner lowers the kitchen to see only", r.get("success"), r)
            ck("edit: the box goes away on the open page", await e.until("return !box();", 10))
            await owner_call(s, {"type": "xenia/revoke", "share_id": row["id"]})
            ck("revoke: the page says the share has ended", await e.until(
                "const t = document.querySelector('.screen-title'); return t && t.textContent === 'This share has ended';", 8))
        await panel(s)
    print(f"\n{sum(results)}/{len(results)} page checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
