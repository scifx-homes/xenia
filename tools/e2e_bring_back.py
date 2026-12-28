"""Xenia 1.0.2 end to end, on the two dev homes (A shares, B receives).

    python tools/e2e_bring_back.py            # everything except the restore
    python tools/e2e_bring_back.py --restart  # also: a restore of an older store after Turn on again

  R. Can people reach you? (the check, the reach route, the Repairs issue, the last open from outside)
  X. Extend and Add opens: the same link works again, codes and the home on the link come back
  S. Share again: a new share and a NEW link; the old link stays dead, everywhere
  O. Turn on again: the same link again, written to the rollback guard's journal
  L. The link's address, per share
  P. Ready-made shares: save, use with a name, edit, delete; a use can't widen anything
  N. New link on a share that is on: the same share, the old link shut out at once
  T. Turn on with a new link: the same share back on; the old link never again
  W. The share's own switch: opt-in, on is always a new link, nothing secret in the entity
  B. (--restart) a restore of a backup from before those: no old secret comes back

Needs .dev/haA and .dev/haB running and onboarded, like e2e_xenia.py. Nothing here touches a
real house: the only addresses asked are 127.0.0.1 and names that are never looked up.
Every share it makes is turned off and removed at the end.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e2e_xenia as X  # noqa: E402

A, B, DEV = X.A, X.B, X.DEV
results: list = []
made: list = []        # share ids on A, removed at the end


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))
    return bool(cond)


async def says(a, sid):
    return [e["say"] for e in (await a.call("xenia/activity", share_id=sid, limit=50))["entries"]]


async def row_of(a, sid):
    return next((x for x in (await a.call("xenia/info"))["shares"] if x["id"] == sid), None)


async def create(a, **kw):
    r = await a.call("xenia/create", **kw)
    made.append(r["id"])
    return r


async def fails(coro):
    try:
        await coro
    except RuntimeError as err:
        return err.args[0] if err.args else True
    return None


async def link_id_for(b, title):
    for _ in range(40):
        for x in (await b.call("xenia/info"))["links"]:
            if x["title"] == title:
                return x["link_id"]
        await asyncio.sleep(0.25)
    return None


async def reach_checks(s, a, b):
    print("\nR. Can people reach you?")
    r = await a.call("xenia/reach", force=True)
    ck("the check answers in plain words: A's external URL is a home address", r["state"] == "local"
       and r["level"] == "home" and r["cant_open"] and "home Wi-Fi" in r["say"], r)
    rb = await b.call("xenia/reach", force=True)
    ck("B has no external URL: not set", rb["state"] == "not_set" and rb["cant_open"], rb)
    async with s.get(f"{A}/api/xenia-reach", params={"n": "not-a-nonce-of-ours"}) as resp:
        body = await resp.json()
        ck("the reach route needs no login, says only that Xenia is here, and that a stranger's nonce isn't ours",
           resp.status == 200 and body == {"xenia": True, "mine": False}
           and "no-store" in resp.headers.get("Cache-Control", ""), body)
    e = await fails(a.call("xenia/reach", url="http://plain.example.org"))
    ck("checking one's own address: http is refused before anything is asked", e and "https" in str(e), e)
    e = await fails(a.call("xenia/reach", url="https://192.168.1.4"))
    ck("...and so is a number address", e is not None, e)
    sh = await create(a, label="Reach e2e", hours=1, entities=[{"entity_id": "sensor.living_temperature",
                                                                "access": "view"}])
    await a.call("xenia/reach", force=True)
    iss = (await a.call("repairs/list_issues"))["issues"]
    mine = [i for i in iss if i["domain"] == "xenia" and i["issue_id"] == "links_cannot_open"]
    ck("a Repairs issue while a share is on and links can't open from outside",
       mine and mine[0]["translation_placeholders"]["why"] == r["say"], mine)
    h = X.holder_of(s, sh)
    async with s.get(h.url("state"), headers={**h.hdr(), "Host": "home.example.org", "X-Forwarded-Proto": "https"},
                     params={"open": "1"}) as resp:
        ck("a phone opens it from outside, through a proxy that says https", resp.status == 200)
    row = await row_of(a, sh["id"])
    ck("the share card: last opened from outside, over https, by a phone",
       row["outside"] and row["outside"]["https"] is True and row["outside"]["by"] == "phone", row["outside"])
    st, _ = await h.get("state", open="1")
    row2 = await row_of(a, sh["id"])
    ck("an open from the home network does not count as outside", st == 200 and row2["outside"] == row["outside"])
    async with s.get(h.url("state"), headers={**h.hdr(), "Host": "home.example.org:8123"}, params={"open": "1"}) as resp:
        await resp.read()
    row3 = await row_of(a, sh["id"])
    ck("...and plain http from outside is said as such", row3["outside"]["https"] is False, row3["outside"])
    info = await a.call("xenia/info")
    ck("no link secret in what the check or the card says", all(
        x.get("link") is None or x["link"].split("#k=")[1] not in json.dumps({k: v for k, v in x.items() if k != "link"})
        for x in info["shares"]))
    await a.call("xenia/revoke", share_id=sh["id"])


async def extend_checks(s, a, b):
    print("\nX. Extend and Add opens: the same link works again")
    t = time.time()
    sh = await create(a, label="Extend e2e", until=t + 6, auth=True, kind="person", people=[{"name": "Ann"}],
                      entities=[{"entity_id": "light.living_lamp", "access": "control"}])
    code = sh["people"][0]["code"]
    h = X.holder_of(s, sh)
    st, r = await h.post("signin", {"code": code})
    h.session = r.get("session")
    ok, got = await X.connect(b, sh["link"], "Extend e2e", code)
    ck("B connects while it is on", ok, got)
    lid = got.get("link_id") if ok else None
    ck("B is live", await X.until(lambda: X._status(b, lid, "live"), 20))
    while time.time() < t + 7:
        await asyncio.sleep(0.5)
    st, r = await h.get("state")
    ck("past its end: refused", st == 410 and r.get("code") == "expired", (st, r))
    ck("B sees it ended", await X.until(lambda: X._status(b, lid, "expired"), 20))
    row = await row_of(a, sh["id"])
    ck("its card offers Extend (and Share again), not Turn on again", row["back"] == ["extend", "share_again"],
       row["back"])
    e = await fails(a.call("xenia/extend", share_id=sh["id"], until=time.time() - 60))
    ck("an end in the past is refused", e is not None)
    r = await a.call("xenia/extend", share_id=sh["id"], hours=2)
    ck("extended: on again, the same link", r["status"] == "active" and r["link"] == sh["link"], r.get("status"))
    st, r2 = await h.get("state")
    ck("the same phone, still signed in, works again", st == 200 and r2.get("signed_in_as") == "Ann", (st, r2))
    await b.call("xenia/link_retry", link_id=lid)
    ck("B connects again by itself (Try again only makes it now)", await X.until(lambda: X._status(b, lid, "live"), 30))
    w = await says(a, sh["id"])
    ck("Activity: You extended Extend e2e until …", any(x.startswith("You extended Extend e2e until ") for x in w), w[:4])

    sh2 = await create(a, label="Opens e2e", hours=1, max_uses=1,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    h2 = X.holder_of(s, sh2)
    st1, _ = await h2.get("state", open="1")
    st2, r = await h2.get("state", open="1")
    ck("one open allowed, the second refused: used up", st1 == 200 and st2 == 410 and r.get("code") == "used_up")
    row = await row_of(a, sh2["id"])
    ck("its card offers Add opens", row["back"] == ["add_opens", "share_again"] and row["opens_left"] == 0, row["back"])
    r = await a.call("xenia/extend", share_id=sh2["id"], add_opens=2)
    ck("two more opens: the same link", r["max_uses"] == 3 and r["link"] == sh2["link"] and r["status"] == "active")
    st3, _ = await h2.get("state", open="1")
    st4, _ = await h2.get("state", open="1")
    st5, _ = await h2.get("state", open="1")
    ck("...exactly two", st3 == 200 and st4 == 200 and st5 == 410, (st3, st4, st5))
    w = await says(a, sh2["id"])
    ck("Activity: You added 2 opens to Opens e2e", "You added 2 opens to Opens e2e" in w, w[:4])
    await a.call("xenia/revoke", share_id=sh2["id"])
    e = await fails(a.call("xenia/extend", share_id=sh2["id"], hours=1))
    ck("a share that was turned off is not extended (Share again or Turn on again)", e and "turned off" in str(e), e)
    return sh, lid


async def again_checks(s, a, b, sh, lid):
    print("\nS. Share again: a new share and a new link; the old link stays dead")
    old_h = X.holder_of(s, sh)
    await a.call("xenia/revoke", share_id=sh["id"])
    ck("B sees it turned off", await X.until(lambda: X._status(b, lid, "revoked"), 20))
    e = await fails(a.call("xenia/share_again", share_id=made[-1] if False else "s-nope"))
    ck("no such share: refused", e is not None)
    on = await create(a, label="Still on", hours=1, entities=[{"entity_id": "sensor.living_temperature",
                                                               "access": "view"}])
    e = await fails(a.call("xenia/share_again", share_id=on["id"]))
    ck("a share that is still on is not shared again", e and "still on" in str(e), e)
    await a.call("xenia/revoke", share_id=on["id"])
    new = await a.call("xenia/share_again", share_id=sh["id"], label="Extend e2e again", hours=3)
    made.append(new["id"])
    old_sid, old_secret = sh["link"].split("/scifx-share/")[1].split("#k=")
    new_sid, new_secret = new["link"].split("/scifx-share/")[1].split("#k=")
    ck("a new share: new id, new link, a newly made secret", new_sid != old_sid and new_secret != old_secret
       and len(new_secret) >= 40 and new["status"] == "active", new["link"][:60])
    ck("the same devices and access, the same person, sign-in on", [(e_["entity_id"], e_["access"]) for e_ in
                                                                    new["entities"]] == [("light.living_lamp", "control")]
       and [p["name"] for p in new["people"]] == ["Ann"] and new["auth"])
    ck("Ann keeps her code", new["people"][0]["code"] == sh["people"][0]["code"])
    st, r = await old_h.get("state")
    ck("the old link, old session: still refused", st == 410 and r.get("code") == "revoked", (st, r))
    st, r = await X.Holder(s, A, new_sid, old_secret).get("hello")
    ck("the old secret does not open the new share", st == 404, (st, r))
    st, r = await X.Holder(s, A, old_sid, new_secret).get("hello")
    ck("the new secret does not open the old share", st in (404, 410) and r.get("code") in ("bad_secret", "unknown",
                                                                                             "revoked"), (st, r))
    nh = X.holder_of(s, new)
    st, r = await nh.get("state")
    ck("on the new link, nobody is signed in yet", st in (401, 403) and r.get("code") == "sign_in", (st, r))
    st, r = await nh.post("signin", {"code": new["people"][0]["code"]})
    nh.session = r.get("session")
    st, r = await nh.get("state")
    ck("Ann signs in on the new link with her code", st == 200 and r.get("signed_in_as") == "Ann", (st, r))
    await b.call("xenia/link_retry", link_id=lid)
    await asyncio.sleep(3)
    ck("B's old connection stays ended", await X._status(b, lid, "revoked"))
    old_row = await row_of(a, sh["id"])
    ck("the old share is still off, untouched", old_row["status"] == "revoked" and old_row["link"] is None)
    w_old, w_new = await says(a, sh["id"]), await says(a, new["id"])
    ck("Activity on the old: You shared Extend e2e again as Extend e2e again",
       "You shared Extend e2e again as Extend e2e again" in w_old, w_old[:3])
    ck("Activity on the new: copied from the old", "You created Extend e2e again, copied from Extend e2e" in w_new,
       w_new[:3])
    ok, got = await X.connect(b, new["link"], "Extend e2e again", new["people"][0]["code"])
    ck("the new link pasted in B: connected", ok and await X.until(lambda: X._status(b, got["link_id"], "live"), 20), got)
    if ok:
        await b.call("xenia/disconnect", link_id=got["link_id"])
    await a.call("xenia/revoke", share_id=new["id"])


async def on_again_checks(s, a, b, restart):
    print("\nO. Turn on again: the same link again, written to the journal")
    sh = await create(a, label="On again e2e", no_end=True,
                      entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    ok, got = await X.connect(b, sh["link"], "On again e2e")
    lid = got.get("link_id") if ok else None
    ck("B connected", ok and await X.until(lambda: X._status(b, lid, "live"), 20))
    await a.call("xenia/revoke", share_id=sh["id"])
    ck("turned off: B sees it", await X.until(lambda: X._status(b, lid, "revoked"), 20))
    row = await row_of(a, sh["id"])
    ck("its card offers Turn on with a new link first, then Turn on again (same link) and Share again",
       row["back"] == ["turn_on_new_link", "turn_on_again", "share_again"], row["back"])
    e = await fails(a.call("xenia/turn_on_again", share_id=sh["id"]))
    ck("not without saying sure (the panel's warning)", e is not None)
    guard = os.path.join(DEV, X.HA_A, "backups", ".xenia-guard.json")
    before = json.load(open(guard, encoding="utf-8")) if os.path.isfile(guard) else {}
    off_copy = open(os.path.join(DEV, X.HA_A, ".storage", "xenia.shares"), "rb").read()
    r = await a.call("xenia/turn_on_again", share_id=sh["id"], sure=True)
    ck("on again: the same link", r["status"] == "active" and r["link"] == sh["link"])
    j = json.load(open(guard, encoding="utf-8"))
    ck("the rollback guard's journal has the owner's act, and the share on",
       sh["id"] in (j.get("on_again") or {}) and j["shares"][sh["id"]]["revoked"] is None
       and sh["id"] not in (before.get("on_again") or {}))
    st, _ = await X.holder_of(s, sh).get("state")
    ck("the old link works again", st == 200)
    await b.call("xenia/link_retry", link_id=lid)
    ck("B connects again", await X.until(lambda: X._status(b, lid, "live"), 30))
    w = await says(a, sh["id"])
    ck("Activity: You turned On again e2e on again", "You turned On again e2e on again" in w, w[:3])
    if restart:
        print("\nO2. A restore of the store from while it was off")
        X.stop_ha(X.HA_A)
        with open(os.path.join(DEV, X.HA_A, ".storage", "xenia.shares"), "wb") as f:
            f.write(off_copy)
        subprocess.run(["bash", os.path.join(DEV, "up.sh"), X.HA_A, str(X.PORT_A)], check=False)
        await asyncio.sleep(6)
        await a.connect()
        row = await row_of(a, sh["id"])
        ck("after the restore it is on, as the owner left it, not turned off by surprise",
           row and row["status"] == "active" and row["verified"], row and row["status"])
        w = await says(a, sh["id"])
        ck("Activity says so", "On again e2e was turned on again after a restore, as you had left it" in w, w[:4])
        st, _ = await X.holder_of(s, sh).get("state")
        ck("its link works", st == 200)
    await b.call("xenia/disconnect", link_id=lid)
    await a.call("xenia/revoke", share_id=sh["id"])


async def address_checks(s, a, b):
    print("\nL. The link's address, per share")
    sh = await create(a, label="Address e2e", hours=1, entities=[{"entity_id": "sensor.living_temperature",
                                                                  "access": "view"}],
                      address={"mode": "custom", "url": "https://Home.Example.org/"})
    ck("own https address: the link carries it", sh["link"].startswith("https://home.example.org/scifx-share/")
       and sh["address"]["mode"] == "custom", sh["link"][:50])
    secret = sh["link"].split("#k=")[1]
    r = await a.call("xenia/update", share_id=sh["id"], address={"mode": "internal"})
    ck("home network only: the internal address, the same secret", r["link"].startswith(f"http://127.0.0.1:{X.PORT_A}/")
       and r["link"].endswith(secret))
    r = await a.call("xenia/update", share_id=sh["id"], address={"mode": "external"})
    ck("outside address", r["link"].startswith(A + "/scifx-share/"))
    r = await a.call("xenia/update", share_id=sh["id"], address={"mode": "auto"})
    ck("automatic again", r["link"].startswith(A + "/") and r["address"]["mode"] == "auto")
    for bad in ("http://home.example.org", "https://home.example.org/path", "https://10.0.0.4", "https://ha.local",
                "https://user@home.example.org"):
        e = await fails(a.call("xenia/update", share_id=sh["id"], address={"mode": "custom", "url": bad}))
        ck(f"refused: {bad}", e is not None, e)
    e = await fails(a.call("xenia/update", share_id=sh["id"], address={"mode": "somewhere"}))
    ck("an unknown choice is refused", e is not None)
    w = await says(a, sh["id"])
    ck("Activity: the change is listed", any("address" in x for x in w), w[:3])
    bs = await b.call("xenia/create", label="Address e2e B", hours=1, address={"mode": "external"},
                      entities=[{"entity_id": "sensor.outdoor_temperature", "access": "view"}])
    ck("on a home with no outside address, 'outside address' makes no link, and says why",
       bs["link"] is None and "no outside address" in (bs["address"]["say"] or ""), bs["address"])
    await b.call("xenia/revoke", share_id=bs["id"])
    await b.call("xenia/delete", share_id=bs["id"])
    await a.call("xenia/revoke", share_id=sh["id"])


async def preset_checks(s, a, b):
    print("\nP. Ready-made shares")
    src = await create(a, label="Guest room", hours=48, auth=True, people=[{"name": "Sam", "code": "sam-code-77"}],
                       entities=[{"entity_id": "light.living_lamp", "access": "control"},
                                 {"entity_id": "sensor.living_temperature", "access": "view"}],
                       credentials=[{"kind": "wifi", "ssid": "Guests", "security": "WPA", "secret": "guest-pw-123"}])
    r = await a.call("xenia/preset_save", share_id=src["id"], name="Guest room")
    p = r["preset"]
    ck("saved as ready-made: what, how and how long", p["name"] == "Guest room" and p["hours"] == 48.0
       and p["auth"] and [e["access"] for e in p["entities"]] == ["control", "view"] and p["wifi"] == ["Guests"], p)
    blob = json.dumps(r)
    ck("what the panel gets holds no code, no person, no secret", "sam-code" not in blob and "Sam" not in blob
       and "guest-pw" not in blob and src["link"].split("#k=")[1] not in blob)
    disk = open(os.path.join(DEV, X.HA_A, ".storage", "xenia.presets"), encoding="utf-8").read()
    ck("on disk: no link secret, no person or code", src["link"].split("#k=")[1] not in disk and "sam-code" not in disk
       and "Sam" not in disk)
    e = await fails(a.call("xenia/preset_use", preset_id=p["id"], name="Anna",
                           entities=[{"entity_id": "lock.front_door_lock", "access": "control"}]))
    ck("using it can't add a device: anything but its id and a name is refused", e is not None, e)
    e = await fails(a.call("xenia/preset_use", preset_id=p["id"], name="Anna", auth=False))
    ck("...nor turn off its sign-in", e is not None, e)
    new = await a.call("xenia/preset_use", preset_id=p["id"], name="Anna")
    made.append(new["id"])
    ck("pick it, type a name, Share: Guest room: Anna", new["label"] == "Guest room: Anna" and new["status"] == "active")
    ck("exactly what it holds", [(x["entity_id"], x["access"]) for x in new["entities"]]
       == [("light.living_lamp", "control"), ("sensor.living_temperature", "view")] and new["auth"])
    ck("the one person it is for, with a new code", [x["name"] for x in new["people"]] == ["Anna"]
       and new["people"][0]["code"] and new["people"][0]["code"] != "sam-code-77")
    ck("a new link, never the source's", new["link"] != src["link"] and new["link"].split("#k=")[1]
       != src["link"].split("#k=")[1])
    ck("lasts as long as it says", abs(time.mktime(time.strptime(new["until"], "%Y-%m-%dT%H:%M:%SZ"))
                                       - time.mktime(time.gmtime()) - 48 * 3600) < 120, new["until"])
    nh = X.holder_of(s, new)
    st, r = await nh.post("signin", {"code": new["people"][0]["code"]})
    nh.session = r.get("session")
    st, r = await nh.get("credential", id=new["credentials"][0]["id"])
    ck("its Wi-Fi network comes with it", st == 200 and r.get("ssid") == "Guests", (st, r))
    st, r = await X.Holder(s, A, new["id"], src["link"].split("#k=")[1]).get("hello")
    ck("the source's secret doesn't open it", st == 404)
    w = await says(a, new["id"])
    ck("Activity: You shared Guest room: Anna from the ready-made share Guest room",
       "You shared Guest room: Anna from the ready-made share Guest room" in w, w[:3])
    w = await says(a, src["id"])
    ck("Activity: You saved Guest room as the ready-made share Guest room",
       "You saved Guest room as the ready-made share Guest room" in w, w[:3])
    r = await a.call("xenia/preset_update", preset_id=p["id"], name="Guest room (weekend)", hours=72)
    ck("renamed, and a new length", r["preset"]["name"] == "Guest room (weekend)" and r["preset"]["hours"] == 72.0)
    e = await fails(a.call("xenia/preset_update", preset_id=p["id"], hours=0))
    ck("a length of nothing is refused", e is not None)
    pub = await create(a, label="Porch", no_end=True, public=True,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    r = await a.call("xenia/preset_save", share_id=pub["id"], name="Porch", replace=p["id"])
    ck("saving a share over a ready-made one replaces what it holds", r["preset"]["id"] == p["id"]
       and r["preset"]["public"] and r["preset"]["no_end"] and len(r["presets"]) >= 1)
    new2 = await a.call("xenia/preset_use", preset_id=p["id"], name="Porch for the street party")
    made.append(new2["id"])
    ck("...and its uses: public, see only, no end", new2["public"] and new2["until"] is None
       and all(x["access"] == "view" for x in new2["entities"]) and new2["label"] == "Porch for the street party")
    r = await a.call("xenia/preset_delete", preset_id=p["id"])
    ck("deleted", all(x["id"] != p["id"] for x in r["presets"]))
    still = await row_of(a, new["id"])
    ck("shares made from it stay as they are", still["status"] == "active")
    e = await fails(a.call("xenia/preset_use", preset_id=p["id"], name="Late"))
    ck("a deleted one can't be used", e is not None)
    for x in (src, new, new2, pub):
        await a.call("xenia/revoke", share_id=x["id"])


GUARD = os.path.join(DEV, X.HA_A, "backups", ".xenia-guard.json")


def secret_of(row):
    return row["link"].split("#k=")[1] if row and row.get("link") else None


def tag(secret):
    """recovery.secret_tag, from the secret: which secret the journal says a share has."""
    sha = hashlib.sha256(("scifx/share/1\x00" + secret).encode()).hexdigest()
    return hashlib.sha256(b"xenia/journal/secret/1\x00" + sha.encode()).hexdigest()[:32]


def journal():
    return json.load(open(GUARD, encoding="utf-8"))


async def b_says(b):
    return [e["say"] for e in (await b.call("xenia/activity", limit=80))["entries"]]


async def refusals(a, sid):
    return sum(1 for e in (await a.call("xenia/activity", share_id=sid, limit=200))["entries"]
               if "wrong link" in e["say"] or "could not prove" in e["say"])


async def new_link_checks(s, a, b):
    print("\nN. New link on a share that is on: the old link is shut out at once")
    sh = await create(a, label="New link e2e", no_end=True, auth=True, kind="person", people=[{"name": "Ann"}],
                      entities=[{"entity_id": "light.living_lamp", "access": "control"}])
    sid, code, first = sh["id"], sh["people"][0]["code"], secret_of(sh)
    h = X.holder_of(s, sh)
    st, r = await h.post("signin", {"code": code})
    h.session = r.get("session")
    ok, got = await X.connect(b, sh["link"], "New link e2e", code)
    lid = got.get("link_id") if ok else None
    ck("B connected", ok and await X.until(lambda: X._status(b, lid, "live"), 20), got)
    stream = X.Stream(s, h)
    ck("a phone watches it live on the old link", await X.until(lambda: _true(stream.has("hello")), 10))
    e = await fails(a.call("xenia/new_link", share_id=sid))
    ck("not without the panel's confirmation", e is not None)
    j0 = journal()
    r = await a.call("xenia/new_link", share_id=sid, sure=True)
    new = secret_of(r)
    ck("the same share, still on, with a newly made link", r["id"] == sid and r["status"] == "active"
       and new and new != first and r["link_made"]["by"] == "panel", r.get("link_made"))
    ck("the same people, the same code", [p["name"] for p in r["people"]] == ["Ann"] and r["people"][0]["code"] == code)
    j1 = journal()
    ck("the rollback guard's journal was written with it: the new secret's tag, no secret",
       j1["shares"][sid]["k"] == tag(new) and j0["shares"][sid]["k"] == tag(first) and j1["gen"] > j0["gen"]
       and new not in json.dumps(j1) and first not in json.dumps(j1))
    ck("the phone page open on the old link is ended at once, in plain words",
       await X.until(lambda: _true(stream.has("end", code="new_link")), 10), stream.got[-2:])
    stream.task.cancel()
    st, rr = await h.get("state")
    ck("the old link (and its session) is refused", st == 404 and rr.get("code") in ("unknown", "bad_secret"), (st, rr))
    st, rr = await X.Holder(s, A, sid, first).get("hello")
    ck("the old secret is refused even for hello", st == 404, (st, rr))
    ck("B: the connection stopped, saying a new link was made",
       await X.until(lambda: X._status(b, lid, "new_link"), 20))
    n0 = await refusals(a, sid)
    await asyncio.sleep(8)
    ck("B does not keep trying the old link", await X._status(b, lid, "new_link") and await refusals(a, sid) == n0,
       (n0, await refusals(a, sid)))
    wb = await b_says(b)
    ck("Activity on B: the other home made a new link for New link e2e",
       any("made a new link for New link e2e" in x for x in wb), wb[:4])
    nh = X.holder_of(s, r)
    st, rr = await nh.get("state")
    ck("on the new link, Ann signs in again", st in (401, 403) and rr.get("code") == "sign_in", (st, rr))
    st, rr = await nh.post("signin", {"code": code})
    nh.session = rr.get("session")
    st, rr = await nh.get("state")
    ck("...with her same code", st == 200 and rr.get("signed_in_as") == "Ann", (st, rr))
    await b.call("xenia/disconnect", link_id=lid)
    ok, got2 = await X.connect(b, r["link"], "New link e2e (new)", code)
    ck("the new link pasted in B: connected, the same share",
       ok and await X.until(lambda: X._status(b, got2["link_id"], "live"), 20), got2)
    w = await says(a, sid)
    ck("Activity: You made a new link for New link e2e; the old link no longer works",
       "You made a new link for New link e2e; the old link no longer works" in w, w[:4])
    if ok:
        await b.call("xenia/disconnect", link_id=got2["link_id"])
    await a.call("xenia/revoke", share_id=sid)


async def _true(x):
    return x


async def turn_on_new_checks(s, a, b):
    print("\nT. Turn on with a new link: the same share, the old link never again")
    sh = await create(a, label="Turn on new e2e", no_end=True,
                      entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    sid, first = sh["id"], secret_of(sh)
    ok, got = await X.connect(b, sh["link"], "Turn on new e2e")
    lid = got.get("link_id") if ok else None
    ck("B connected", ok and await X.until(lambda: X._status(b, lid, "live"), 20))
    await a.call("xenia/revoke", share_id=sid)
    ck("turned off: B sees it (and would come back with Turn on again)",
       await X.until(lambda: X._status(b, lid, "revoked"), 20))
    row = await row_of(a, sid)
    ck("its card: Turn on with a new link first (the share's choice: a new link)",
       row["back"][0] == "turn_on_new_link" and row["back_on"] == "new", row["back"])
    j0 = journal()
    r = await a.call("xenia/turn_on_new_link", share_id=sid)
    new = secret_of(r)
    ck("on again: the same share (id, name, card), a new link", r["id"] == sid and r["status"] == "active"
       and r["label"] == "Turn on new e2e" and new and new != first)
    j1 = journal()
    ck("the journal: on, as the owner's act, with the new secret's tag", j1["shares"][sid]["revoked"] is None
       and sid in j1["on_again"] and j1["shares"][sid]["k"] == tag(new) and j0["shares"][sid]["k"] == tag(first))
    st, _ = await X.Holder(s, A, sid, first).get("state")
    ck("the old link is refused", st == 404)
    st, _ = await X.holder_of(s, r).get("state")
    ck("the new link works", st == 200)
    await b.call("xenia/link_retry", link_id=lid)
    ck("B, trying the old link again, gets a plain refusal and stops",
       await X.until(lambda: X._status(b, lid, "invalid"), 30))
    n0 = await refusals(a, sid)
    await asyncio.sleep(8)
    ck("...and does not keep retrying", await X._status(b, lid, "invalid") and await refusals(a, sid) == n0)
    info = next(x for x in (await b.call("xenia/info"))["links"] if x["link_id"] == lid)
    ck("B says why in words: paste the new one", "new link" in (info.get("say") or ""), info.get("say"))
    wb = await b_says(b)
    ck("Activity on B: the link is no longer valid, not tried again",
       any("Turn on new e2e" in x and "no longer valid" in x for x in wb), wb[:3])
    w = await says(a, sid)
    ck("Activity: You turned Turn on new e2e on again with a new link",
       "You turned Turn on new e2e on again with a new link; the old link no longer works" in w, w[:3])
    e = await fails(a.call("xenia/turn_on_new_link", share_id=sid))
    ck("a share that is on is not turned on again", e is not None)
    r = await a.call("xenia/share_options", share_id=sid, back_on="same")
    await a.call("xenia/revoke", share_id=sid)
    row = await row_of(a, sid)
    ck("the share's choice 'the same link': Turn on again first, a new link still offered",
       row["back"] == ["turn_on_again", "turn_on_new_link", "share_again"], row["back"])
    w = await says(a, sid)
    ck("Activity: You chose the same link for when … is turned back on",
       "You chose the same link for when Turn on new e2e is turned back on" in w, w[:3])
    await b.call("xenia/disconnect", link_id=lid)


async def switch_checks(s, a, b):
    print("\nW. The share's own switch")
    sh = await create(a, label="Guest room", hours=1,
                      entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    sid, first = sh["id"], secret_of(sh)
    ck("no switch unless the owner asks for one", sh["switch"] is None
       and not any(x["entity_id"].startswith("switch.guest_room_share") for x in await a.states()))
    for bad in ("notify.persistent_notification", "notify.no_such_phone", "light.turn_on"):
        e = await fails(a.call("xenia/share_options", share_id=sid, switch=True, switch_notify=bad))
        ck(f"the new link can't be sent with {bad}", e is not None, e)
    r = await a.call("xenia/share_options", share_id=sid, switch=True)
    ck("Show a switch for this share: on", r["switch"] and r["switch"]["notify"] is None)

    async def eid_of():
        x = (await row_of(a, sid))["switch"]
        return x and x.get("entity_id")
    eid = await X.until(eid_of, 10)
    ck("the switch is named after the share: Guest room share", eid == "switch.guest_room_share", eid)
    stt = await a.state(eid) if eid else None
    ck("it is on while the share is on", stt and stt["state"] == "on", stt)
    blob = json.dumps(stt)
    ck("the entity carries no link, no secret, no address", stt and first not in blob and "#k=" not in blob
       and "scifx-share" not in blob and "127.0.0.1" not in blob and set(stt["attributes"]) <= {
           "status", "ends", "friendly_name", "icon"}, stt and stt["attributes"])
    ck("its name in Home Assistant", stt and stt["attributes"].get("friendly_name") == "Guest room share")
    store = os.path.join(DEV, X.HA_A, ".storage", "xenia.shares")
    await a.service("switch", "turn_off", entity_id=eid)
    ck("turning the switch off turns the share off", await X.until(lambda: _row_is(a, sid, "revoked"), 10))
    ck("...and the switch shows off", await X.until(lambda: X._is(a, eid, "off"), 10))
    w = await says(a, sid)
    ck("Activity: The Guest room share was turned off from its switch",
       any(x.startswith("The Guest room share was turned off from its switch") for x in w), w[:3])
    await a.call("xenia/share_options", share_id=sid, back_on="same")
    j0 = journal()
    await a.service("switch", "turn_on", entity_id=eid)
    ck("turning the switch on turns the share on", await X.until(lambda: _row_is(a, sid, "active"), 10))
    row = await row_of(a, sid)
    new = secret_of(row)
    ck("...always with a new link, even when the share's choice is the same link", new and new != first
       and row["link_made"]["by"] == "switch", row.get("link_made"))
    st, _ = await X.Holder(s, A, sid, first).get("state")
    ck("the switch never brings the old link back", st == 404)
    st, _ = await X.holder_of(s, row).get("state")
    ck("the new link works (shown only in the panel)", st == 200)
    j1 = journal()
    ck("written to the journal: on, the new secret's tag", j1["shares"][sid]["k"] == tag(new)
       and j0["shares"][sid]["k"] == tag(first) and sid in j1["on_again"])
    allst = json.dumps(await a.states())
    ck("no state or attribute anywhere in Home Assistant holds the new link or its secret", new not in allst
       and first not in allst)
    w = await says(a, sid)
    ck("Activity: The Guest room share was turned on from its switch, with a new link",
       any(x.startswith("The Guest room share was turned on from its switch") and x.endswith("with a new link")
           for x in w), w[:3])
    ck("...the history holds no secret", new not in json.dumps(await a.call("xenia/activity", share_id=sid, limit=50)))
    await a.service("switch", "turn_on", entity_id=eid)
    await asyncio.sleep(1)
    ck("turning on a switch that is on changes nothing (no new link)", secret_of(await row_of(a, sid)) == new)
    r = await a.call("xenia/share_options", share_id=sid, switch=False)
    ck("the switch taken away", r["switch"] is None and await X.until(lambda: _gone_eid(a, eid), 10))
    await a.call("xenia/revoke", share_id=sid)
    return store


async def _row_is(a, sid, status):
    r = await row_of(a, sid)
    return r is not None and r["status"] == status


async def _gone_eid(a, eid):
    return await a.state(eid) is None


async def restore_checks(s, a, b):
    print("\nB. A restore of a backup from before a new link: no old secret comes back")
    one = await create(a, label="Restore new link e2e", no_end=True,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    two = await create(a, label="Restore switch e2e", no_end=True,
                       entities=[{"entity_id": "sensor.living_temperature", "access": "view"}])
    await a.call("xenia/share_options", share_id=two["id"], switch=True)
    await a.call("xenia/revoke", share_id=two["id"])
    await asyncio.sleep(1)
    before = open(os.path.join(DEV, X.HA_A, ".storage", "xenia.shares"), "rb").read()   # one on, two off
    r1 = await a.call("xenia/new_link", share_id=one["id"], sure=True)

    async def eid_of():
        x = (await row_of(a, two["id"]))["switch"]
        return x and x.get("entity_id")
    eid = await X.until(eid_of, 10)
    await a.service("switch", "turn_on", entity_id=eid)
    await X.until(lambda: _row_is(a, two["id"], "active"), 10)
    r2 = await row_of(a, two["id"])
    X.stop_ha(X.HA_A)
    with open(os.path.join(DEV, X.HA_A, ".storage", "xenia.shares"), "wb") as f:
        f.write(before)
    subprocess.run(["bash", os.path.join(DEV, "up.sh"), X.HA_A, str(X.PORT_A)], check=False)
    await asyncio.sleep(6)
    await a.connect()
    for label, sh, mid in (("New link", one, r1), ("the switch", two, r2)):
        row = await row_of(a, sh["id"])
        third = secret_of(row)
        ck(f"after {label}, restored from before it: on", row and row["status"] == "active", row and row["status"])
        st1, _ = await X.Holder(s, A, sh["id"], secret_of(sh)).get("state")
        st2, _ = await X.Holder(s, A, sh["id"], secret_of(mid)).get("state")
        ck(f"...the backup's secret is refused, and so is the one {label} made", st1 == 404 and st2 == 404, (st1, st2))
        st3, _ = await X.holder_of(s, row).get("state")
        ck("...a third, newly made link works", third and third not in (secret_of(sh), secret_of(mid)) and st3 == 200
           and row["link_made"]["by"] == "restore")
        w = await says(a, sh["id"])
        ck("...and Activity says so", any("got a new link after a restore" in x for x in w), w[:3])
    iss = [i for i in (await a.call("repairs/list_issues"))["issues"]
           if i["domain"] == "xenia" and i["issue_id"] == "new_links_restored"]
    ck("a Repairs issue names them: hand out the new links", iss and "Restore new link e2e"
       in iss[0]["translation_placeholders"]["names"], iss)
    ck("the switch is there again, on", await X.until(lambda: X._is(a, eid, "on"), 15))
    for x in (one, two):
        await a.call("xenia/revoke", share_id=x["id"])
    iss = [i for i in (await a.call("repairs/list_issues"))["issues"]
           if i["domain"] == "xenia" and i["issue_id"] == "new_links_restored"]
    ck("...gone once those shares are off", not iss, iss)


async def main(restart):
    async with aiohttp.ClientSession() as s:
        a = X.HA(A, X.creds(X.HA_A)["token"], s)
        b = X.HA(B, X.creds(X.HA_B)["token"], s)
        await a.connect()
        await b.connect()
        ck("A owner entry", await X.ensure_owner(a))
        ck("B owner entry", await X.ensure_owner(b))
        try:
            await reach_checks(s, a, b)
            sh, lid = await extend_checks(s, a, b)
            await again_checks(s, a, b, sh, lid)
            if lid:
                await b.call("xenia/disconnect", link_id=lid)
            await on_again_checks(s, a, b, restart)
            await address_checks(s, a, b)
            await preset_checks(s, a, b)
            await new_link_checks(s, a, b)
            await turn_on_new_checks(s, a, b)
            await switch_checks(s, a, b)
            if restart:
                await restore_checks(s, a, b)
        finally:
            for sid in made:
                try:
                    await a.call("xenia/revoke", share_id=sid)
                    await a.call("xenia/delete", share_id=sid)
                except RuntimeError:
                    pass
            for p in (await a.call("xenia/presets"))["presets"]:
                await a.call("xenia/preset_delete", preset_id=p["id"])
    print("\n  %d of %d" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--restart" in sys.argv)))
