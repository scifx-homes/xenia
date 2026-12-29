"""The intercom on the real phone page, in headless Edge (CDP), on a TEST Home Assistant (haC).

    python tools/e2e_intercom_page.py http://127.0.0.1:18145 <haC dir> <out dir for screenshots>

Needs the `testcam` and fake `reolink` dev integrations on that home (see e2e_intercom.py).
Edge gets a fake microphone. Section 4b: a Reolink camera talks over WebRTC like any
other (nothing reaches the fake NVR's own connection), and a camera without two-way
audio in Home Assistant shows no Talk button, only a plain sentence. 127.0.0.1 is a
secure context for the browser; the home's LAN
address over http is not, which is how "Talking needs a secure (https) address" is
checked. Fictional people only.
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

import aiohttp

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18145"
DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.environ.get("XENIA_DEV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev"), "haC")
OUT = sys.argv[3] if len(sys.argv) > 3 else os.path.join(tempfile.gettempdir(), "xenia-intercom-shots")
TOK = json.load(open(os.path.join(DIR, "dev_creds.json"), encoding="utf-8"))["token"]
OWNER = {"Authorization": f"Bearer {TOK}"}
PORT = 9347
results = []

HELP = r"""
window.tile = (name) => [...document.querySelectorAll('article')].find((a) => a.getAttribute('aria-label') === name);
window.vis = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';   // laid out, as a person sees it
window.btnIn = (root, text) => [...(root || document).querySelectorAll('button')].find((b) => vis(b) && b.textContent.trim() === text);
window.press = (root, text) => { const b = btnIn(root, text); if (!b) throw new Error('no button ' + text); b.click(); return true; };
"""


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else f"  -- {detail}"))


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
        return await self.until("return !!document.querySelector('article, .signin-form, .screen');", 15)

    async def shot(self, name):
        await asyncio.sleep(0.4)
        img = await self.cdp("Page.captureScreenshot", format="png")
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(base64.b64decode(img["data"]))
        print("  shot", os.path.join(OUT, name))


async def owner_ws(s):
    """One short owner connection per call: a connection left unread through a long
    browser step would miss Home Assistant's heartbeat and be closed."""
    async def call(msg):
        async with s.ws_connect(BASE + "/api/websocket") as w:
            await w.receive_json()
            await w.send_json({"type": "auth", "access_token": TOK})
            await w.receive_json()
            await w.send_json({"id": 1, **msg})
            while True:
                r = await w.receive_json(timeout=30)
                if r.get("id") == 1 and r.get("type") == "result":
                    return r
    return call


async def stats(s):
    async with s.get(BASE + "/api/testcam/stats", headers=OWNER) as r:
        return await r.json()


async def nvr(s):
    async with s.get(BASE + "/api/reolinkfake/stats", headers=OWNER) as r:
        return await r.json()


async def visitor(s, share_id, want, timeout=6.0):
    """The owner's person sensor of a share (sensor.py): wait until it says `want`."""
    end, cur = time.time() + timeout, None
    while time.time() < end:
        async with s.get(BASE + "/api/states", headers=OWNER) as r:
            cur = next((x["state"] for x in await r.json() if x["entity_id"].startswith("sensor.")
                        and x["attributes"].get("share_id") == share_id), None)
        if cur == want:
            return True
        await asyncio.sleep(0.3)
    return cur


async def main() -> int:
    async with aiohttp.ClientSession() as s:
        call = await owner_ws(s)
        r = await call({"type": "xenia/create", "label": "Riley's visit", "no_end": True, "entities": [
            {"entity_id": "camera.front_door", "access": "watch"}, {"entity_id": "camera.garden", "access": "watch"}]})
        w_row = r["result"]
        r = await call({"type": "xenia/create", "label": "Sam at the door", "no_end": True, "auth": True,
                        "people": [{"name": "Sam", "code": "24681357"}],
                        "entities": [{"entity_id": "camera.front_door", "access": "talk"}]})
        t_row = r["result"]
        r = await call({"type": "xenia/create", "label": "Sam at the side door", "no_end": True, "auth": True,
                        "people": [{"name": "Sam", "code": "24681357"}],
                        "entities": [{"entity_id": "camera.side_door", "access": "talk"},
                                     {"entity_id": "camera.garden", "access": "talk"}]})
        n_row = r["result"]
        lan_w, lan_t = w_row["link"], t_row["link"]
        host = lan_w.split("/scifx-share/")[0]
        local_w, local_t = lan_w.replace(host, BASE), lan_t.replace(host, BASE)

        async with Edge(s) as e:
            print("\n1. Watch on the phone page (127.0.0.1: a secure context)")
            ck("page: opens", await e.go(local_w))
            ck("page: idle tiles show no video box and no live buttons", await e.until(
                "const t = tile('Front door'); return !vis(t.querySelector('video')) && !btnIn(t, 'Stop') && !btnIn(t, 'Sound on');", 5))
            ck("page: both camera tiles offer Live",
               await e.until("return !!btnIn(tile('Front door'), 'Live') && !!btnIn(tile('Garden'), 'Live');"))
            await e.shot("1-watch-idle.png")
            await e.js("return press(tile('Front door'), 'Live');")
            ck("live: video plays within 10 s", await e.until(
                "const v = tile('Front door').querySelector('video'); return vis(v) && v.videoWidth > 0 && v.currentTime > 0.5;", 12))
            ck("live: Sound on and Stop are shown", await e.js(
                "const t = tile('Front door'); return !!btnIn(t, 'Sound on') && !!btnIn(t, 'Stop');"))
            ck("live: no Talk for watch", await e.js("return !btnIn(tile('Front door'), 'Talk');"))
            ck("live: the still picture and the Live button are out of sight", await e.js(
                "const t = tile('Front door'); return !vis(t.querySelector('img.snap')) && !btnIn(t, 'Live') && !btnIn(t, 'New picture');"))
            ck("live: says Live", await e.js("return tile('Front door').querySelector('.snap-note').textContent === 'Live';"))
            await e.js("return press(tile('Front door'), 'Sound on');")
            ck("live: Sound on unmutes (button says Sound off)", await e.js(
                "return !tile('Front door').querySelector('video').muted && !!btnIn(tile('Front door'), 'Sound off');"))
            await e.shot("2-watch-live.png")
            await e.js("return press(tile('Front door'), 'Stop');")
            ck("stop: back to the picture and Live", await e.until(
                "const t = tile('Front door'); return !!btnIn(t, 'Live') && vis(t.querySelector('img.snap')) && !vis(t.querySelector('video'));"))
            await asyncio.sleep(0.5)
            ck("stop: the camera session was closed", all(x["closed"] for x in (await stats(s))["sessions"]))

            print("\n2. The doorbell")
            async with s.post(BASE + "/api/testcam/ring", headers=OWNER, json={"via": "event"}) as rr:
                pass
            ck("ring: 'Someone is at the door' shows", await e.until(
                "const r = document.querySelector('.ic-ring'); return vis(r) && r.textContent.includes('Someone is at the door');", 5))
            ck("ring: with Watch live", await e.js("return !!btnIn(document.querySelector('.ic-ring'), 'Watch live');"))
            await e.shot("3-ring.png")
            await e.js("return press(document.querySelector('.ic-ring'), 'Watch live');")
            ck("ring: Watch live starts the door's video", await e.until(
                "const v = tile('Front door').querySelector('video'); return vis(v) && v.videoWidth > 0;", 12))
            ck("ring: the banner goes away", await e.js("return !vis(document.querySelector('.ic-ring'));"))
            await e.js("return press(tile('Front door'), 'Stop');")

            print("\n3. Falling back to the picture")
            async with s.post(BASE + "/api/testcam/mode", headers=OWNER, json={"no_answer": ["camera.garden"]}):
                pass
            t0 = time.time()
            await e.js("return press(tile('Garden'), 'Live');")
            ok = await e.until("const t = tile('Garden'); return !!btnIn(t, 'Live') && "
                               "t.querySelector('.snap-note').textContent.includes('Showing a picture');", 16)
            ck("fallback: a camera that does not answer falls back to the picture with a sentence", ok,
               await e.js("return tile('Garden').querySelector('.snap-note').textContent;"))
            ck("fallback: within about 10 s", time.time() - t0 < 13, round(time.time() - t0, 1))
            await e.js("tile('Garden').scrollIntoView({block: 'center'}); return 1;")
            await e.shot("4-fallback.png")
            async with s.post(BASE + "/api/testcam/mode", headers=OWNER, json={"no_answer": []}):
                pass

            print("\n3b. The 10-minute end, as the page shows it (the home's answer is stood in for)")
            await e.js("return press(tile('Garden'), 'Live');")
            await e.until("return tile('Garden').querySelector('video').videoWidth > 0;", 12)
            await e.js("""window.__f = window.fetch; window.fetch = (u, i) => String(u).endsWith('/alive')
                ? Promise.resolve(new Response(JSON.stringify({ok: false, code: 'time_up', live_code: 'time_up',
                  say: 'Live view ended after 10 minutes.'}), {status: 410, headers: {'Content-Type': 'application/json'}}))
                : window.__f(u, i); return 1;""")
            ck("time: after the limit the page offers Keep watching", await e.until(
                "const t = tile('Garden'); return !!btnIn(t, 'Keep watching') && "
                "t.querySelector('.snap-note').textContent === 'Live view ended after 10 minutes.';", 30))
            await e.js("tile('Garden').scrollIntoView({block: 'center'}); return 1;")
            await e.shot("4b-time-up.png")
            await e.js("window.fetch = window.__f; return press(tile('Garden'), 'Keep watching');")
            ck("time: Keep watching starts a new live view", await e.until(
                "const v = tile('Garden').querySelector('video'); return vis(v) && v.videoWidth > 0;", 12))
            await e.js("return press(tile('Garden'), 'Stop');")

            print("\n4. Talk (127.0.0.1, fake microphone)")
            ck("talk page: opens to sign-in", await e.go(local_t) and await e.until("return !!document.querySelector('.signin-form');"))
            await e.js("const i = document.querySelector('.code-in'); i.value = '24681357'; "
                       "document.querySelector('.signin-form').requestSubmit(); return 1;")
            ck("talk page: signed in, Live shown", await e.until("return !!btnIn(tile('Front door'), 'Live');", 10))
            await e.js("return press(tile('Front door'), 'Live');")
            ck("talk: video plays", await e.until(
                "const v = tile('Front door').querySelector('video'); return v.videoWidth > 0 && v.currentTime > 0.5;", 12))
            ck("talk: Talk is shown", await e.js("return !!btnIn(tile('Front door'), 'Talk');"))
            before = {x["session"]: x["audio_in_frames"] for x in (await stats(s))["sessions"]}
            await e.js("return press(tile('Front door'), 'Talk');")
            ck("talk: button says Stop talking", await e.until("return !!btnIn(tile('Front door'), 'Stop talking');", 5))
            v = await visitor(s, t_row["id"], "talking")
            ck("talk: the owner's sensor for Sam says talking at once", v is True, v)
            await asyncio.sleep(3)
            now = [x for x in (await stats(s))["sessions"] if not x["closed"]]
            ck("talk: the camera hears the phone's microphone", now and now[-1]["audio_in_frames"] > 50 and
               dict(now[-1]["offer_dirs"]).get("audio") == "sendrecv", now)
            await e.shot("5-talk.png")
            await e.js("return press(tile('Front door'), 'Stop talking');")
            a1 = [x for x in (await stats(s))["sessions"] if not x["closed"]][-1]["audio_in_frames"]
            await asyncio.sleep(2)
            a2 = [x for x in (await stats(s))["sessions"] if not x["closed"]][-1]["audio_in_frames"]
            ck("talk: Stop talking stops the sound", a2 - a1 < 10, (a1, a2))
            v = await visitor(s, t_row["id"], "watching")
            ck("talk: ... and the sensor is back to watching", v is True, v)
            await e.js("return press(tile('Front door'), 'Stop');")

            print("\n4b. A Reolink camera talks over WebRTC; a camera without two-way audio has no Talk")
            local_n = n_row["link"].replace(host, BASE)
            ck("reolink page: opens to sign-in", await e.go(local_n) and await e.until("return !!document.querySelector('.signin-form');"))
            await e.js("const i = document.querySelector('.code-in'); i.value = '24681357'; "
                       "document.querySelector('.signin-form').requestSubmit(); return 1;")
            ck("reolink page: signed in, Live shown", await e.until("return !!btnIn(tile('Side door'), 'Live');", 10))
            n0 = len((await nvr(s)).get("talks") or [])
            c0 = len((await nvr(s)).get("cmds") or [])
            before = {x["session"] for x in (await stats(s))["sessions"]}
            await e.js("return press(tile('Side door'), 'Live');")
            ck("reolink page: video plays", await e.until(
                "const v = tile('Side door').querySelector('video'); return v.videoWidth > 0 && v.currentTime > 0.5;", 12))
            ck("reolink page: Talk is shown", await e.js("return !!btnIn(tile('Side door'), 'Talk');"))
            await e.js("return press(tile('Side door'), 'Talk');")
            ck("reolink page: button says Stop talking", await e.until("return !!btnIn(tile('Side door'), 'Stop talking');", 5))
            await asyncio.sleep(3)
            new = [x for x in (await stats(s))["sessions"] if x["session"] not in before and not x["closed"]]
            ck("reolink page: the camera hears the microphone over WebRTC (sendrecv)",
               new and new[-1]["audio_in_frames"] > 50 and dict(new[-1]["offer_dirs"]).get("audio") == "sendrecv", new)
            nv = await nvr(s)
            ck("reolink page: nothing reaches the Reolink integration's own connection",
               len(nv.get("talks") or []) == n0 and len(nv.get("cmds") or []) == c0 and not nv.get("open"),
               {k: nv.get(k) for k in ("talks", "open")})
            v = await visitor(s, n_row["id"], "talking", 3)
            ck("reolink page: the owner's sensor for Sam says talking", v is True, v)
            await e.shot("5b-talk-reolink.png")
            await e.js("return press(tile('Side door'), 'Stop talking');")
            ck("reolink page: Stop talking puts Talk back", await e.until("return !!btnIn(tile('Side door'), 'Talk');", 5))
            ck("reolink page: no error hint", await e.js(
                "return ![...tile('Side door').querySelectorAll('.ic-hint')].some((x) => vis(x) && x.textContent);"))
            await e.js("return press(tile('Side door'), 'Stop');")
            await e.js("return press(tile('Garden'), 'Live');")
            ck("no two-way audio: video plays", await e.until(
                "const v = tile('Garden').querySelector('video'); return v.videoWidth > 0 && v.currentTime > 0.5;", 12))
            ck("no two-way audio: no Talk button", await e.js("return !btnIn(tile('Garden'), 'Talk');"))
            ck("no two-way audio: says so plainly", await e.until(
                "return [...tile('Garden').querySelectorAll('.ic-hint')].some((x) => vis(x) && "
                "x.textContent === \"Talking back isn't available for this camera.\");", 3))
            ck("no two-way audio: no error on the page", await e.js(
                "return !tile('Garden').querySelector('.snap-note').textContent.toLowerCase().includes('error');"))
            await e.js("tile('Garden').scrollIntoView({block: 'center'}); return 1;")
            await e.shot("5c-no-talk.png")
            await e.js("return press(tile('Garden'), 'Stop');")

            print("\n5. Not a secure address (the home's LAN address over http)")
            ck("lan page: opens to sign-in", await e.go(lan_t) and await e.until("return !!document.querySelector('.signin-form');"))
            await e.js("const i = document.querySelector('.code-in'); i.value = '24681357'; "
                       "document.querySelector('.signin-form').requestSubmit(); return 1;")
            await e.until("return !!btnIn(tile('Front door'), 'Live');", 10)
            ck("lan: not a secure context", await e.js("return !window.isSecureContext;"))
            await e.js("return press(tile('Front door'), 'Live');")
            ck("lan: watching still works", await e.until(
                "const v = tile('Front door').querySelector('video'); return v.videoWidth > 0;", 12))
            ck("lan: says 'Talking needs a secure (https) address'", await e.until(
                "return [...tile('Front door').querySelectorAll('.ic-hint')].some((x) => vis(x) && "
                "x.textContent === 'Talking needs a secure (https) address.');", 3))
            await e.shot("6-not-secure.png")
            await e.js("return press(tile('Front door'), 'Stop');")

            print("\n6. The owner turns the share off while watching")
            ck("revoke page: opens", await e.go(local_w))
            await e.until("return !!btnIn(tile('Front door'), 'Live');")
            await e.js("return press(tile('Front door'), 'Live');")
            await e.until("return tile('Front door').querySelector('video').videoWidth > 0;", 12)
            await call({"type": "xenia/revoke", "share_id": w_row["id"]})
            ck("revoke: the page says the share has ended", await e.until(
                "const t = document.querySelector('.screen-title'); return t && t.textContent === 'This share has ended';", 6))
            await asyncio.sleep(0.5)
            ck("revoke: no camera session left open", all(x["closed"] for x in (await stats(s))["sessions"]),
               [x for x in (await stats(s))["sessions"] if not x["closed"]])
            await e.shot("7-revoked.png")
        await call({"type": "xenia/revoke", "share_id": t_row["id"]})
        await call({"type": "xenia/revoke", "share_id": n_row["id"]})
    print(f"\n{sum(results)}/{len(results)} page checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
