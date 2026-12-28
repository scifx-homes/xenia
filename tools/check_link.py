"""Checks for the receiving side of a home-to-home link (link.py), without a running home.

    python tools/check_link.py

What another home sends is read whole and capped: a reply served in many pieces is
read to its end, an event line may be as long as a reply, shared things must look
like what Xenia sends, one link makes a bounded number of entities, every text is
cut, and a refusal with a strange code cannot stop the link. A local web server on
127.0.0.1 stands in for the other home.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from aiohttp import web, ClientSession

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from custom_components.xenia import grant as G  # noqa: E402
from custom_components.xenia import link as L  # noqa: E402

results: list[tuple[str, bool]] = []


def ck(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:200]))


def item(i: int, **kw) -> dict:
    e = {"key": "%016x" % i, "entity_id": "sensor.t%d" % i, "domain": "sensor", "state": "1",
         "attributes": {"friendly_name": "T%d" % i}, "access": "view", "actions": []}
    e.update(kw)
    return e


async def served() -> None:
    print("\n1. A reply is read to its end")
    big = json.dumps({"ok": True, "entities": [item(i, attributes={"friendly_name": "x" * 900}) for i in range(1000)]}).encode()

    async def pieces(request):
        resp = web.StreamResponse(headers={"Content-Type": "application/json"})
        await resp.prepare(request)
        for i in range(0, len(big), 20_000):
            await resp.write(big[i:i + 20_000])
            await asyncio.sleep(0.002)
        await resp.write_eof()
        return resp

    async def toobig(request):
        return web.Response(body=b"x" * (L.MAX_BODY + 10), content_type="application/json")

    async def stream(request):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        line = json.dumps({"entities": [item(i, attributes={"friendly_name": "y" * 900}) for i in range(700)]})
        await resp.write(("event: hello\ndata: %s\n\n" % line).encode())
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_get("/pieces", pieces)
    app.router.add_get("/toobig", toobig)
    app.router.add_get("/stream", stream)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{port}/pieces") as r:
                raw = await L.read_capped(r)
            ck("a %d KB reply sent in pieces is read whole" % (len(big) // 1000), raw == big, len(raw))
            async with s.get(f"http://127.0.0.1:{port}/toobig") as r:
                try:
                    await L.read_capped(r)
                    ck("a reply past the cap is refused", False)
                except L.LinkError as err:
                    ck("a reply past the cap is refused", err.code == "not_xenia")
            async with s.get(f"http://127.0.0.1:{port}/stream") as r:
                lines = [ln async for ln in L._lines(r)]
            data = next((ln for ln in lines if ln.startswith("data:")), "")
            ck("an event line of %d KB arrives whole" % (len(data) // 1000), len(data) > 600_000
               and len(json.loads(data[5:])["entities"]) == 700)
    finally:
        await runner.cleanup()


class _Hass:
    def __init__(self):
        self.data = {}


def applied() -> None:
    print("\n2. What a link accepts")
    sent: list = []
    L.async_dispatcher_send = lambda hass, sig, new: sent.append(len(new))
    rt = L.LinkRuntime.__new__(L.LinkRuntime)
    rt.hass, rt.id, rt.link, rt.info = _Hass(), "l-test", {"title": "Test"}, {}
    rt.states, rt._known, rt._entity_listeners, rt.updated, rt._said_full = {}, set(), {}, None, False
    rt._apply([item(i) for i in range(L.MAX_ITEMS)], replace=True)
    ck("a full share arrives", len(rt.states) == L.MAX_ITEMS)
    for n in range(5):
        rt._apply([item(10_000 * (n + 1) + i) for i in range(L.MAX_ITEMS)], replace=True)
    ck("new keys reply after reply: never more than %d entities on one link" % L.MAX_KNOWN,
       len(rt._known) == L.MAX_KNOWN and sum(sent) == L.MAX_KNOWN, (len(rt._known), sum(sent)))
    ck("a key that is not 16 hex is refused", L.clean_item(item(1, key="x" * 5000)) is None
       and L.clean_item(item(1, key="../../etc")) is None)
    ck("an entity id that is not one is refused", L.clean_item(item(1, entity_id="sensor." + "a" * 300)) is None
       and L.clean_item(item(1, entity_id="light.x", domain="sensor")) is None)
    long = L.clean_item(item(1, state="s" * 10_000, attributes={"friendly_name": "n" * 10_000,
                                                                 **{"a%d" % i: i for i in range(500)},
                                                                 "options": ["o"] * 5000, "deep": {"a": {"b": 1}}}))
    ck("every text is cut, attributes are few and flat",
       len(long["state"]) <= 255 and len(long["attributes"]["friendly_name"]) <= L.MAX_TEXT
       and len(long["attributes"]) <= L.MAX_ATTRS and "deep" not in long["attributes"]
       and len(long["attributes"].get("options", [])) <= L.MAX_LIST)
    info = L._info({"label": "l" * 5000, "home": "h" * 5000, "say": "s" * 9000, "until": 5, "co_owner": "yes",
                    "history": {"from": 1, "to": "x"}})
    ck("what the link keeps about the share is short and typed",
       len(info["label"]) <= L.MAX_TEXT and len(info["home"]) <= L.MAX_TEXT and "until" not in info
       and info["co_owner"] is True and info["history"] == {"from": 1})
    err = L.LinkError(["not", "a", "string"], {"say": 1})
    ck("a refusal code that is not a string cannot stop the link", isinstance(err.code, str)
       and (err.code in L.FINAL) is False and err.say == "")
    err = L.LinkError("revoked", "r" * 9000)
    ck("a refusal's sentence is cut", len(err.say) <= L.MAX_TEXT and err.code == "revoked")
    for v, code in (({"v": "scifx/1"}, None), ({"v": "scifx/2"}, "this_old"), ({"v": "scifx/0"}, "other_old"),
                    ({"v": "other/1"}, "not_xenia"), ({}, "not_xenia")):
        try:
            L.protocol_check(v)
            got = None
        except L.LinkError as e:
            got = e.code
        ck(f"protocol {v.get('v')}: {code or 'spoken'}", got == code, got)


def kinds() -> None:
    print("\n4. Alarm panels, media players, scenes, scripts and events from another home")
    for dom, acts, want in (("alarm_control_panel", ["disarm"], "alarm_control_panel"),
                            ("alarm_control_panel", [], "alarm_control_panel"),
                            ("media_player", ["play"], "media_player"), ("media_player", [], "media_player"),
                            ("scene", ["activate"], "scene"), ("scene", [], "sensor"),
                            ("script", ["run"], "button"), ("script", [], "sensor"),
                            ("event", [], "event")):
        got = L.platform_for({"domain": dom, "actions": acts})
        ck(f"{dom} ({'control' if acts else 'see only'}) arrives as {want}", got == want, got)
    al = L.clean_item(item(2, entity_id="alarm_control_panel.home", domain="alarm_control_panel",
                           attributes={"friendly_name": "Alarm", "code_format": "number" * 40,
                                       "code_arm_required": True, "changed_by": "Sam", "code": "1234",
                                       "supported_features": 63, "options": ["x"]}))
    ck("alarm: only its own attributes, short", set(al["attributes"]) == {
        "friendly_name", "code_format", "code_arm_required", "supported_features"}
       and len(al["attributes"]["code_format"]) <= L.SHORT, al["attributes"])
    mp = L.clean_item(item(3, entity_id="media_player.tv", domain="media_player",
                           attributes={"media_title": "t" * 900, "media_artist": "Riley", "volume_level": 0.3,
                                       "is_volume_muted": False, "entity_picture": "/api/media_player_proxy/x?token=y",
                                       "source_list": ["a"], "media_content_id": "secret-url"}))
    ck("media: title, artist and volume; no picture, sources or what plays where",
       set(mp["attributes"]) == {"media_title", "media_artist", "volume_level", "is_volume_muted"}
       and len(mp["attributes"]["media_title"]) <= L.MAX_TEXT, mp["attributes"])
    ev = L.clean_item(item(4, entity_id="event.door", domain="event", state="2026-12-04T13:02:00+00:00",
                           attributes={"event_type": "r" * 500, "event_types": ["ring", "x" * 500, {"a": 1}],
                                       "device_class": "doorbell", "button": "1", "last_code": "1234"}))
    ck("event: its type, types and kind, every one short",
       set(ev["attributes"]) == {"event_type", "event_types", "device_class"}
       and len(ev["attributes"]["event_type"]) <= L.SHORT
       and ev["attributes"]["event_types"] == ["ring", "x" * L.SHORT], ev["attributes"])
    sc = L.clean_item(item(5, entity_id="scene.movie", domain="scene", attributes={
        "friendly_name": "Movie", "entity_id": ["light.a", "light.b"], "id": "123"}))
    ck("scene: its name, not what it sets", set(sc["attributes"]) == {"friendly_name"}, sc["attributes"])
    sn = L.clean_item(item(6, attributes={"friendly_name": "T", "anything": 1}))
    ck("other kinds keep their attributes as before", sn["attributes"] == {"friendly_name": "T", "anything": 1})

    print("\n5. A shared doorbell rings here only for a fresh press")
    from homeassistant.util import dt as dt_util
    from custom_components.xenia import event as EV

    class _Rt:
        available = True
        states: dict = {}

    rang: list = []
    ent = EV.SharedEvent.__new__(EV.SharedEvent)
    ent.rt, ent.key = _Rt(), "k"
    ent._attr_event_types, ent._seen = ["ring"], "2026-01-01T00:00:00+00:00"
    ent._trigger_event = lambda et, attrs=None: rang.append(et)
    ent.async_write_ha_state = lambda: None

    def press(at, et="ring", available=True):
        ent.rt.available = available
        ent.rt.states = {"k": {"state": at, "attributes": {"event_type": et, "event_types": ["ring"]}}}
        n = len(rang)
        ent._update()
        return len(rang) > n

    now = dt_util.utcnow()
    ck("a press now rings here", press(now.isoformat()))
    ck("the same press read again does not ring twice", not press(now.isoformat()))
    ck("a press from ten minutes ago (read after an outage) does not ring",
       not press((now - dt_util.dt.timedelta(minutes=10)).isoformat()))
    ck("an event type this home was not told about does not ring",
       not press((now + dt_util.dt.timedelta(seconds=1)).isoformat(), "knock"))
    ck("nothing rings while the other home is offline",
       not press((now + dt_util.dt.timedelta(seconds=2)).isoformat(), available=False))
    ck("a state that is not a time does not ring", not press("unknown"))


def conn() -> None:
    print("\n3. A reply that does not carry the connection's MAC is not believed")
    k = os.urandom(32)
    c = L.Conn(None, "https://x", "s-1", "tok", k)
    h, mac = c.headers("get", "state", {}, b"")
    body = json.dumps({"ok": False, "code": "revoked", "say": "x"}).encode()
    try:
        c.check(mac, 410, {}, body)
        ck("a refusal without a MAC (a relay making one up) is not final", False)
    except L.LinkError as err:
        ck("a refusal without a MAC (a relay making one up) is not final", err.code == "unreachable"
           and err.code not in L.FINAL)
    good = c.check(mac, 410, {"X-Scifx-Mac": G.resp_mac(k, mac, 410, body)}, body)
    ck("the same refusal with the connection's MAC is believed", good["code"] == "revoked")
    h2, mac2 = c.headers("get", "state", {}, b"")
    ck("every request has its own number and MAC", h2["X-Scifx-Seq"] != h["X-Scifx-Seq"] and mac2 != mac
       and "X-Scifx-Key" not in h2)


def unproven() -> None:
    print("\n6. A refusal nobody proved cannot end a link, and no remote text reaches a notice")
    import types
    issues: list = []
    real_ir, real_send, real_key = L.ir, L._send, L._own_key
    L.ir = types.SimpleNamespace(
        async_create_issue=lambda hass, dom, iid, **kw: issues.append(kw["translation_placeholders"]),
        async_delete_issue=lambda *a, **k: None, IssueSeverity=types.SimpleNamespace(WARNING="warning"))
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    own = Ed25519PrivateKey.generate()
    L._own_key = lambda hass: (own, "ab" * 32)
    evil = "![x](https://attacker.example/b.png) [Re-enable here](https://attacker.example/login)"

    class _Bus:
        def async_fire(self, *a, **k):
            pass

    def runtime(title="Sam's home"):
        rt = L.LinkRuntime.__new__(L.LinkRuntime)
        rt.hass, rt.id, rt.base, rt.sid, rt.secret, rt.pinned = _Hass(), "l-1", "https://x", "s-1", "k", "cd" * 32
        rt.hass.bus, rt.hass.config = _Bus(), types.SimpleNamespace(location_name="Here")
        rt.link, rt.session, rt.pass_token, rt.conn = {"title": title}, None, None, None
        rt.status, rt.say, rt.info, rt._entity_listeners = "connecting", "", {}, {}
        rt._wake = asyncio.Event()      # 1.0.2: "Try again" wakes a waiting link
        return rt

    async def answer(hass, method, url, headers, data=None, timeout=15, params=None):
        return 410, {}, json.dumps({"ok": False, "code": "revoked", "say": evil}).encode()

    async def run_a_while(rt):
        try:
            await asyncio.wait_for(rt._run(), 0.5)
            return True       # the task ended by itself
        except asyncio.TimeoutError:
            return False

    try:
        L._send = answer
        rt = runtime()
        ended = asyncio.run(run_a_while(rt))
        ck("an unproven 'revoked' to the first hello: the link keeps trying, offline",
           not ended and rt.status == "offline" and not rt.ended, (ended, rt.status))
        ck("... and nothing of the answerer's text in a notice", not any(
            "attacker" in str(v) for p in issues for v in p.values()), issues)
        try:
            asyncio.run(L.prove(rt.hass, "https://x", "s-1", "secret",
                                {"nonce": "n", "challenge": "c", "home_key": "cd" * 32}))
            got = None
        except L.LinkError as err:
            got = err
        ck("a refusal to the proof without the connection's MAC is unproven, in this home's words",
           isinstance(got, L.Unproven) and "attacker" not in got.say, got and (type(got), got.say))

        # 1.0.2: "not valid here" signed by the owner's key for this nonce and challenge
        # (a new link was made, or the share is gone) is final; anything else stays unproven.
        owner_key = Ed25519PrivateKey.generate()
        owner_hex = owner_key.public_key().public_bytes_raw().hex()
        other_key = Ed25519PrivateKey.generate()
        pre = {"nonce": "n" * 16, "challenge": "c" * 16, "home_key": owner_hex}

        def not_here(by, nonce, chal, home="ab" * 32, code="unknown"):
            async def ans(hass, method, url, headers, data=None, timeout=15, params=None):
                return 404, {}, json.dumps({"ok": False, "code": code, "say": evil,
                                            "not_here": G.not_here_proof(by, "s-1", nonce, chal, home)}).encode()
            return ans

        def prove_with(ans):
            L._send = ans
            try:
                asyncio.run(L.prove(rt.hass, "https://x", "s-1", "secret", dict(pre)))
                return None
            except L.LinkError as err:
                return err

        got = prove_with(not_here(owner_key, pre["nonce"], pre["challenge"]))
        ck("not valid here, signed by the owner for this try: believed ('unknown'), in this home's words",
           got is not None and not isinstance(got, L.Unproven) and got.code == "unknown" and "attacker" not in got.say,
           got and (type(got), got.code, got.say))
        rt2 = runtime()

        async def gone():
            raise got
        rt2._session = gone
        ended = asyncio.run(run_a_while(rt2))
        ck("... and a running link on it stops for good as 'invalid', without trying again",
           ended and rt2.status == "invalid" and rt2.ended and rt2.say == L.STATUS_SAYS["invalid"], (ended, rt2.status))
        for why, ans in (("another key", not_here(other_key, pre["nonce"], pre["challenge"])),
                         ("another nonce (a replay)", not_here(owner_key, "m" * 16, pre["challenge"])),
                         ("another challenge (a replay)", not_here(owner_key, pre["nonce"], "d" * 16)),
                         ("for another home", not_here(owner_key, pre["nonce"], pre["challenge"], home="ef" * 32)),
                         ("with another code", not_here(owner_key, pre["nonce"], pre["challenge"], code="revoked"))):
            got = prove_with(ans)
            ck(f"not valid here {why}: unproven, the link keeps trying", isinstance(got, L.Unproven), got and type(got))
        hp = G.hello_proof(owner_key, "s-1", pre["nonce"], pre["challenge"], "ab" * 32)
        ck("a hello proof cannot stand in for 'not valid here'",
           not G.check_not_here_proof(owner_hex, "s-1", pre["nonce"], pre["challenge"], "ab" * 32, hp))
        L._send = answer

        rt = runtime(title="[Click](https://attacker.example) ![i](https://a.example/p.png)")

        async def proven_end():
            raise L.LinkError("revoked", evil)
        rt._session = proven_end
        ended = asyncio.run(run_a_while(rt))
        why, name = issues[-1]["why"], issues[-1]["name"] if issues else ("", "")
        # 1.0.2: a share that was turned off may be turned on again, so the link waits and
        # tries again later (less and less often) instead of stopping for good.
        ck("a proven 'revoked' still ends the link (it waits to try again later, 1.0.2)",
           not ended and rt.status == "revoked" and rt.ended, (ended, rt.status))
        ck("... with this home's own sentence in the repair, not the other home's",
           "attacker" not in why and rt.say == L.STATUS_SAYS["revoked"], why)
        ck("... and the link's name is inert Markdown there", "](" not in name and "\\[" in name, name)
        said: list = []
        from custom_components.xenia import alerts as A
        from custom_components.xenia import entity as EN
        real_alert, real_en_alert = A.alert, EN.alert
        A.alert = EN.alert = lambda hass, title, message, **kw: said.append(message)
        try:
            rt.info = {"co_owner": False}
            rt._co_owner_check(True)
            ent = EN.XeniaEntity.__new__(EN.XeniaEntity)
            ent.hass, ent.rt, ent._context, ent.entity_id = rt.hass, rt, None, "light.x"
            ent._attr_name = "![n](https://attacker.example/n.png)"
            rt.link["peer_name"] = "[Home](https://attacker.example)"
            ent._unreachable("turn_on", None)
        finally:
            A.alert, EN.alert = real_alert, real_en_alert
        ck("alerts about a link carry its names as inert Markdown",
           len(said) == 2 and not any("](" in m for m in said), said)
    finally:
        L.ir, L._send, L._own_key = real_ir, real_send, real_key


def orphans() -> None:
    print("\n7. A link this home no longer keeps leaves no device behind")
    import types
    import custom_components.xenia as X
    from custom_components.xenia import connect as C
    D = "xenia"
    dev = lambda did, ident: types.SimpleNamespace(id=did, identifiers={(D, ident)})
    devices = [dev("d-live", "l-aaaaaaaaaaaa"), dev("d-gone", "l-091a97000883"),
               dev("d-share", "share-s-1"), dev("d-oldshare", "share-s-9")]
    ents = [types.SimpleNamespace(entity_id=e, unique_id=u) for e, u in (
        ("light.live", "l-aaaaaaaaaaaa-k1"), ("light.gone", "l-091a97000883-k1"),
        ("sensor.gone", "l-091a97000883-link_status"), ("sensor.visit", "visit-s-1-anyone"))]
    removed_d, removed_e = [], []
    devreg = types.SimpleNamespace(async_remove_device=removed_d.append)
    entreg = types.SimpleNamespace(async_remove=removed_e.append)
    real_dr, real_er = C.dr, C.er
    C.dr = types.SimpleNamespace(async_get=lambda h: devreg,
                                 async_entries_for_config_entry=lambda r, eid: list(devices))
    C.er = types.SimpleNamespace(async_get=lambda h: entreg,
                                 async_entries_for_config_entry=lambda r, eid: list(ents))
    share = G.Share(id="s-1", label="Porch", kind=G.KIND_ANY, entities=[], secret_sha256="", created=0)
    hass = types.SimpleNamespace(data={D: {
        "linkstore": types.SimpleNamespace(links={"l-aaaaaaaaaaaa": {"id": "l-aaaaaaaaaaaa"}}),
        "store": types.SimpleNamespace(shares={"s-1": share})}})
    try:
        if hasattr(C, "prune_links"):
            C.prune_links(hass, types.SimpleNamespace(entry_id="e1"))
    finally:
        C.dr, C.er = real_dr, real_er
    ck("at startup the device of a link no longer kept is removed, nothing else",
       removed_d == ["d-gone"], removed_d)
    ck("... and its entities with it", sorted(removed_e) == ["light.gone", "sensor.gone"], removed_e)
    rm = getattr(X, "async_remove_config_entry_device", None)
    can = {d.id: rm and asyncio.run(rm(hass, None, d)) for d in devices}
    ck("an orphaned link's device can be deleted by hand", can["d-gone"] is True, can)
    ck("an active link's device cannot", can["d-live"] is False, can)
    ck("an active share's device cannot; a deleted share's can",
       can["d-share"] is False and can["d-oldshare"] is True, can)


def main() -> int:
    asyncio.run(served())
    applied()
    kinds()
    conn()
    unproven()
    orphans()
    ok = sum(1 for _, r in results if r)
    print(f"\n  {ok} of {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
