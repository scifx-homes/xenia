"""Key recovery and the rollback guard, without a running home.

    python tools/check_recovery.py

1-5 are pure (recovery.py, grant.py, scifx_home.py). 6-9 run the real ShareStore on a
Home Assistant core made in a temp folder (no integrations, no network): a restore of
an older `xenia.shares`, a backup's marker, a rotation, and "Recover my home" on a
second box -- then tools/check_scifx.py on both folders. Never prints a key or a passphrase.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from custom_components.xenia import grant as G  # noqa: E402
from custom_components.xenia import recovery as R  # noqa: E402
from custom_components.xenia.identity import authority_from_pubkey  # noqa: E402
from custom_components.xenia.scifx_home import ScifxHome  # noqa: E402

results: list[tuple[str, bool]] = []
PW = "correct horse battery staple"     # a test passphrase; never a real one
FAST = 2 ** 14                           # scrypt cost for the many test kits (the real one is 2^17)


def ck(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except (ValueError, G.Refused) as err:
        return err
    return None


def share(sid="s1", control=("lock.front",), view=("sensor.t",), **kw) -> G.Share:
    ents = [G.Scoped(entity_id=e, access="control", reg_id="r-" + e) for e in control] + \
           [G.Scoped(entity_id=e, access="view", reg_id="r-" + e) for e in view]
    return G.Share(id=sid, label="Test " + sid, kind="any", entities=ents, secret_sha256=G.hash_secret("x" * 10),
                   created=1_800_000_000.0, **kw)


# ---------------------------------------------------------------------------- pure
def pure() -> None:
    print("\n0. Turn on again in the journal (pure)")
    xs = share("x1", revoked=1_800_000_100.0)
    on = share("x1")
    jn = R.journal(9, "a.home", [], [on], {}, on_again={"x1": 1_800_000_200.0})
    pl = R.judge_restore(5, None, None, "a.home", [], {"x1": xs}, jn)
    ck("off in the backup, on again after: reopened, not paused (the same version)",
       pl.reopen == ("x1",) and pl.pause == () and pl.revoke == ())
    jn2 = R.journal(9, "a.home", [], [on], {}, on_again={"x1": 1_800_000_050.0})
    pl = R.judge_restore(5, None, None, "a.home", [], {"x1": xs}, jn2)
    ck("turned on again BEFORE the revoke the backup holds: stays off", pl.reopen == ())
    jn3 = R.journal(9, "a.home", [], [on], {})
    pl = R.judge_restore(5, None, None, "a.home", [], {"x1": xs}, jn3)
    ck("no owner act in the journal: stays off (as before 1.0.2)", pl.reopen == ())
    edited = share("x1", until=1_900_000_000.0)
    jn4 = R.journal(9, "a.home", [], [edited], {}, on_again={"x1": 1_800_000_200.0})
    pl = R.judge_restore(5, None, None, "a.home", [], {"x1": xs}, jn4)
    ck("on again, then changed: reopened and paused", pl.reopen == ("x1",) and pl.pause == ("x1",))
    ck("judging never changes the share", xs.revoked == 1_800_000_100.0)

    print("\n0b. A new link in the journal (pure)")
    old_s = share("k1", control=())
    new_s = share("k1", control=())
    new_s.secret_sha256 = G.hash_secret("a newer secret")
    jk = R.journal(9, "a.home", [], [new_s], {})
    ck("the journal names which secret a share has, by a tag, never the secret or its hash",
       jk["shares"]["k1"]["k"] == R.secret_tag(new_s) and new_s.secret_sha256 not in json.dumps(jk)
       and len(jk["shares"]["k1"]["k"]) == 32)
    pl = R.judge_restore(5, None, None, "a.home", [], {"k1": old_s}, jk)
    ck("a backup's share with an older secret than the journal's: a new link (rekey)", pl.rekey == ("k1",))
    pl = R.judge_restore(5, None, None, "a.home", [], {"k1": new_s}, jk)
    ck("the same secret: no new link", pl.rekey == ())
    jold = R.journal(9, "a.home", [], [new_s], {})
    del jold["shares"]["k1"]["k"]
    pl = R.judge_restore(5, None, None, "a.home", [], {"k1": old_s}, jold)
    ck("a journal from before 1.0.2 (no tags): nothing rekeyed", pl.rekey == ())
    jrev = R.journal(9, "a.home", [], [share("k1", control=(), revoked=1_800_000_300.0)], {})
    pl = R.judge_restore(5, None, None, "a.home", [], {"k1": old_s}, jrev)
    ck("turned off after the backup: turned off again, not given a new link", pl.revoke == ("k1",) and pl.rekey == ())
    ck("judging never changes the secret", old_s.secret_sha256 == G.hash_secret("x" * 10))

    print("\n1. The key event log")
    k0, n1 = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    log = [R.inception(k0, R.pub_of(n1))]
    st = R.verify_log(log)
    ck("inception verifies; authority = the one form from the first key",
       st.authority == authority_from_pubkey(R.pub_of(k0)) and st.pub == R.pub_of(k0))
    n2 = Ed25519PrivateKey.generate()
    ck("a rotation to an uncommitted key is refused", raises(R.rotation, log, n2, R.pub_of(n2), "lost") is not None)
    log1 = log + [R.rotation(log, n1, R.pub_of(n2), "routine", old_key=k0)]
    st1 = R.verify_log(log1)
    ck("a rotation by the committed key keeps the authority, moves the key",
       st1.authority == st.authority and st1.pub == R.pub_of(n1) and st1.n == 1 and "sig_old" in log1[1])
    bad = json.loads(json.dumps(log1))
    bad[1]["why"] = "stolen"
    ck("an edited event no longer verifies", raises(R.verify_log, bad) is not None)
    bad = json.loads(json.dumps(log1))
    bad[0]["next"] = R.digest(R.pub_of(n2))
    ck("an edited inception breaks the chain", raises(R.verify_log, bad) is not None)
    thief = Ed25519PrivateKey.generate()
    forged = log + [{"n": 1, "type": "rotation", "kid": R.kid_of(R.pub_of(thief)), "pub": R.b64u(R.pub_of(thief)),
                     "next": "x", "prev": R.event_hash(log[0]), "why": "lost", "at": "2026-10-28T00:00:00Z"}]
    forged[1]["sig"] = R.b64u(thief.sign(R._signing_input(forged[1])))
    ck("a self-signed rotation to someone else's name is refused", raises(R.verify_log, forged) is not None)
    n3 = Ed25519PrivateKey.generate()
    log2 = log1 + [R.recommit(log1, n1, R.pub_of(n3))]
    ck("a recommit by the key in force replaces the next key", R.verify_log(log2).next == R.digest(R.pub_of(n3)))
    ck("a recommit by a retired key is refused", raises(R.recommit, log1, k0, R.pub_of(n3)) is not None)
    ck("extends(): a longer log continues a shorter one", R.extends(log2, log1) and not R.extends(log1, log2))
    ck("names_of(): the first key's name counts, a stranger's doesn't",
       authority_from_pubkey(R.pub_of(k0)) in R.names_of(st1)
       and all(re.fullmatch(r"[a-z2-7]{32}", n) for n in R.names_of(st1))
       and authority_from_pubkey(R.pub_of(thief)) not in R.names_of(st1))

    print("\n2. The recovery kit")
    raw, check = R.make_kit(n1, PW, log, "Test home", _n=FAST)
    key, kit = R.open_kit(raw, PW)
    ck("round trip: the same next key comes back", R.pub_of(key) == R.pub_of(n1))
    ck("check word: six letters, from the file", len(check) == 6 and check == R.check_word(raw))
    ck("the private key is not in the file in the clear", R.b64u(R.priv_raw(n1)).encode() not in raw
       and R.priv_raw(n1).hex().encode() not in raw)
    e = raises(R.open_kit, raw, PW + "!")
    ck("wrong passphrase: refused with a sentence", e is not None and "passphrase" in str(e))
    k2 = json.loads(raw)
    k2["authority"] = authority_from_pubkey(R.pub_of(thief))
    ck("the kit's header can't be moved to another home", raises(R.open_kit, json.dumps(k2), PW) is not None)
    ck("not a kit: refused", raises(R.open_kit, b'{"hello": 1}', PW) is not None)
    ck("a short passphrase is refused", raises(R.make_kit, n1, "short", log, _n=FAST) is not None)
    ck("a kit for a key the log doesn't commit to is refused", raises(R.make_kit, n2, PW, log, _n=FAST) is not None)
    full, _ = R.make_kit(n1, PW, log)
    ck("a kit at the real cost (scrypt n 2^17) opens", R.pub_of(R.open_kit(full, PW)[0]) == R.pub_of(n1)
       and json.loads(full)["kdf"]["n"] == 2 ** 17)

    print("\n3. Recovery links the new box to the old name, verifiably")
    box = Ed25519PrivateKey.generate()            # the new box's own throwaway key
    nxt = Ed25519PrivateKey.generate()
    best = R.best_log(kit, [None])
    rec = best + [R.rotation(best, key, R.pub_of(nxt), "lost")]
    sr = R.verify_log(rec)
    ck("after recovery the authority is the OLD home's, proven by the old line",
       sr.authority == st.authority and sr.pub == R.pub_of(n1) and "sig_old" not in rec[-1])
    ck("the new box's own key can't take the old name",
       raises(R.rotation, best, box, R.pub_of(nxt), "lost") is not None)
    ck("a spent kit can't rotate a second time", raises(R.rotation, rec, n1, R.pub_of(nxt), "lost") is not None)
    ck("best_log takes a newer verified copy that continues the kit's", R.best_log(kit, [log1, None]) == log1)
    ck("successor(): a linked home that pinned the old key follows the chain to the new one",
       R.successor(rec, R.pub_of(k0).hex()).pub == R.pub_of(n1))
    ck("successor(): a key outside the chain is wrong_home", raises(R.successor, rec, R.pub_of(box).hex()) is not None)
    ck("successor(): an older log than one already seen is refused",
       raises(R.successor, log, R.pub_of(k0).hex(), 1) is not None)

    print("\n4. A pause never touches a signature")
    s = share("s1")
    s.signature = G.sign(k0, s)
    before = (s.signed_part(), s.signature, json.dumps(s.to_dict(), sort_keys=True))
    R.pause(s)
    ck("paused: same signed part, same signature, same stored form",
       (s.signed_part(), s.signature, json.dumps(s.to_dict(), sort_keys=True)) == before and G.verify(k0.public_key(), s))
    e = raises(G.judge_action, s, "lock.front", "unlock")
    ck("paused: control is refused, code `paused`", isinstance(e, G.Refused) and e.code == "paused", e and e.code)
    ck("paused: what it shows is unchanged", set(s.scope()) == {"lock.front", "sensor.t"})
    ck("paused: still a Share for every reader", isinstance(s, G.Share) and s.status() == "active")
    R.unpause(s)
    ck("confirmed: control works again", G.judge_action(s, "lock.front", "unlock")[1] == "unlock")

    print("\n5. The guard's decision (pure)")
    a, b, c, v = share("a"), share("b"), share("c"), share("v", control=())
    for x in (a, b, c, v):
        x.signature = G.sign(k0, x)
    auth = st.authority
    j_then = R.journal(5, auth, log, [a, b, c, v], {})
    b2 = share("b")
    b2.revoked = 1_800_000_100.0
    c2 = share("c")
    c2.until = 1_900_000_000.0
    j_now = R.journal(9, auth, log, [a, b2, c2, v], {"d": 1_800_000_200.0})
    d = share("d")
    plan = R.judge_restore(5, None, "2026-10-01T00:00:00Z", auth, log, {x.id: x for x in (a, b, c, v, d)}, j_now)
    ck("known: revoked-since and deleted-since are revoked again", plan.known and plan.revoke == ("b", "d"))
    ck("known: a share changed since is paused (control), unchanged ones aren't", plan.pause == ("c",))
    plan = R.judge_restore(5, None, None, auth, log, {x.id: x for x in (a, b, c, v)}, j_then)
    ck("same generation: nothing to do", not plan.restored)
    plan = R.judge_restore(5, {"at": "2026-10-01T00:00:00Z"}, None, auth, log, {x.id: x for x in (a, b, c, v)}, None)
    ck("unknown (marker, no journal): every control share paused, view untouched",
       plan.restored and not plan.known and plan.pause == ("a", "b", "c") and plan.since == "2026-10-01T00:00:00Z")
    plan = R.judge_restore(5, None, None, auth, log, {x.id: x for x in (a, b, c, v)}, None)
    ck("no marker, no journal: a fresh home, nothing paused", not plan.restored and not plan.pause)
    j_other = R.journal(99, "xqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", log, [], {"a": 1.0})
    ck("another home's journal is ignored", not R.judge_restore(5, None, None, auth, log, {"a": a}, j_other).restored)
    j_key = R.journal(9, auth, log1, [a, b, c, v], {})
    plan = R.judge_restore(5, None, None, auth, log, {x.id: x for x in (a, b, c, v)}, j_key)
    ck("a key rotated after the backup: flagged, every control share paused",
       plan.key_rolled_back and plan.pause == ("a", "b", "c"))


# ---------------------------------------------------------------------------- with a Home Assistant core
async def _hass(config: str):
    from homeassistant.core import HomeAssistant
    hass = HomeAssistant(config)
    hass.config.location_name = "Test home"
    await hass.async_start()
    return hass


def _store_file(cfg: str) -> str:
    return os.path.join(cfg, ".storage", "xenia.shares")


async def _new_store(hass):
    from custom_components.xenia.store import ShareStore
    st = ShareStore(hass)
    await st.async_load()
    return st


async def _close(st) -> None:
    await st.async_close()
    if st._writing:
        await st.async_ledger(limit=1)


def _home(cfg: str, st) -> ScifxHome:
    return ScifxHome(os.path.join(cfg, "scifx"), st.key, st.pub_raw, st.authority, owner="Test home",
                     events=st.events)


async def homes(tmp: str) -> None:
    import custom_components.xenia.recovery as RR
    RR.SCRYPT_N = FAST                                # faster kits in the store; the cost is checked in 2.
    _make = RR.make_kit
    RR.make_kit = lambda *a, **kw: _make(*a, **{**kw, "_n": FAST})

    cfgA = os.path.join(tmp, "A")
    os.makedirs(cfgA)
    hass = await _hass(cfgA)
    try:
        print("\n6. A restore of older shares on the same box")
        st = await _new_store(hass)
        ck("first start: a key event log, authority from the first key",
           len(st.events) == 1 and st.authority == authority_from_pubkey(st.pub_raw))
        ck("first start: the guard's journal is written (in backups/, which a restore keeps)",
           os.path.isfile(st.guard_path) and os.path.basename(os.path.dirname(st.guard_path)) == "backups")
        lock, view, edit = share("lock1"), share("view1", control=()), share("edit1")
        for x in (lock, view, edit):
            await st.async_create(x)
        await st.async_backup_begin()
        backup = open(_store_file(cfgA), "rb").read()     # what Home Assistant copies now
        await st.async_backup_end()
        ck("the copy carries the backup marker; the live store doesn't",
           "in_backup" in json.loads(backup)["data"] and "in_backup" not in json.loads(open(_store_file(cfgA)).read())["data"])
        await st.async_revoke("lock1")
        e2 = st.shares["edit1"]
        e2.until = G.now() + 3600
        await st.async_save_share(e2)
        await _close(st)
        with open(_store_file(cfgA), "wb") as f:
            f.write(backup)                                 # the older backup, put back (journal kept)
        st = await _new_store(hass)
        ck("revoked after the backup: revoked again", st.shares["lock1"].status() == "revoked"
           and st.verified(st.shares["lock1"]))
        ck("changed after the backup: its control is paused", R.is_paused(st.shares["edit1"])
           and "edit1" in st.paused)
        ck("unchanged view share: keeps working", not R.is_paused(st.shares["view1"])
           and st.shares["view1"].status() == "active")
        ck("every share still verifies", all(st.verified(s) for s in st.shares.values()))
        e = raises(G.judge_action, st.shares["edit1"], "lock.front", "unlock")
        ck("the paused share refuses to unlock", isinstance(e, G.Refused) and e.code == "paused")
        ck("the restore is remembered for the repair", st.restore and st.restore["known"]
           and st.restore["revoked"] == ["lock1"] and st.restore["paused"] == ["edit1"])
        await _close(st)
        st = await _new_store(hass)
        ck("a restart keeps it paused (no second restore found)", R.is_paused(st.shares["edit1"])
           and st.restore["revoked"] == ["lock1"])
        done = await st.async_confirm(["edit1"])
        ck("the owner confirms: control works again", done == ["edit1"] and not st.paused
           and G.judge_action(st.shares["edit1"], "lock.front", "unlock")[1] == "unlock")

        print("\n7. A backup restored where the home can't know (no journal)")
        await st.async_backup_begin()
        backup = open(_store_file(cfgA), "rb").read()
        await st.async_backup_end()
        await _close(st)
        os.remove(st.guard_path)                           # a new box / a Supervisor restore: no journal
        with open(_store_file(cfgA), "wb") as f:
            f.write(backup)
        st = await _new_store(hass)
        ck("every active control share is paused", R.is_paused(st.shares["edit1"]) and not st.restore["known"])
        ck("revoked stays revoked, view keeps working", st.shares["lock1"].status() == "revoked"
           and not R.is_paused(st.shares["view1"]))
        await st.async_confirm(list(st.paused))

        print("\n8. Recovery kit, Rotate key now")
        home = _home(cfgA, st)
        st.scifx = home
        await hass.async_add_executor_job(home.refresh_manifest)
        from custom_components.xenia.scifx_ha import NO_SHAPE, share_dict
        await hass.async_add_executor_job(home.put_structure, [], [], [
            {"id": t, "entity_id": e, "domain": e.split(".")[0], "name": e, "geometry": {"id": None, "why": NO_SHAPE}}
            for e, t in (("lock.front", "lock-0a1b2c3d4e5f"), ("sensor.t", "sensor-0a1b2c3d4e5f"))])
        await hass.async_add_executor_job(home.put_grants, [share_dict(s) for s in st.shares.values()],
                                          {"lock.front": "lock-0a1b2c3d4e5f", "sensor.t": "sensor-0a1b2c3d4e5f"})
        ck("No recovery kit yet", st.kit_info()["state"] == "none")
        name, kit1, check = await st.async_make_kit(PW, "Test home")
        ck("kit made: not yet saved, the next key still here", st.kit_info()["state"] == "made"
           and st._kd.get("pending_next"))
        ck("a wrong check word doesn't confirm it", not await st.async_confirm_kit("nope"))
        ck("the check word confirms it; the next key's private half leaves the box",
           await st.async_confirm_kit(check) and st.kit_info()["state"] == "saved" and "pending_next" not in st._kd)
        auth0, key0 = st.authority, st.pub_raw
        e = None
        try:
            await st.async_rotate(kit1, PW + "x", "routine", None)
        except ValueError as err:
            e = err
        ck("rotate with a wrong passphrase: refused, nothing changed", e is not None and st.pub_raw == key0)
        out = await st.async_rotate(kit1, PW, "routine", None, home="Test home")
        ck("rotated: same authority, a new key, sig_old by the retired key",
           st.authority == auth0 and st.pub_raw != key0 and "sig_old" in st.events[-1])
        ck("every share signed again and verifies with the new key", all(st.verified(s) for s in st.shares.values()))
        ck("a new kit comes back, not yet saved", out["kit"] and st.kit_info()["state"] == "made")
        try:
            await st.async_rotate(kit1, PW, "routine", None)
            e = None
        except ValueError as err:
            e = err
        ck("the spent kit can't rotate again", e is not None)
        await st.async_confirm_kit(out["check"])
        kit2 = out["kit"]
        name, z = await hass.async_add_executor_job(home.export)
        await _close(st)
    finally:
        await hass.async_stop()

    print("\n9. Recover my home on a new box")
    cfgB = os.path.join(tmp, "B")
    os.makedirs(cfgB)
    hass = await _hass(cfgB)
    try:
        stB = await _new_store(hass)
        homeB = _home(cfgB, stB)
        stB.scifx = homeB
        await hass.async_add_executor_job(homeB.refresh_manifest)
        ck("the new box starts as its own home", stB.authority != auth0)
        try:
            await stB.async_recover(kit2, PW + "x", "lost", None, export_zip=z)
            e = None
        except ValueError as err:
            e = err
        ck("wrong passphrase: refused, the box is untouched", e is not None and stB.authority != auth0)
        res = await stB.async_recover(kit2, PW, "lost", "another long passphrase", export_zip=z, home="Test home")
        ck("recovered: the OLD home's authority on the new box", stB.authority == auth0 and res["authority"] == auth0)
        ck("the new key is the one the old line committed to", R.verify_log(stB.events).pub == stB.pub_raw)
        ck("the shares that were on the lost box are listed as ended", {x["share"] for x in res["ended"]}
           >= {"edit1", "view1"}, res["ended"])
        ck("the throwaway folder was set aside, not deleted", res["set_aside"] and os.path.isdir(res["set_aside"]))
        ck("a NEW kit with the new passphrase", R.pub_of(R.open_kit(res["kit"], "another long passphrase")[0]))
        await _close(stB)
    finally:
        await hass.async_stop()

    print("\n10. tools/check_scifx.py on both folders")
    for label, cfg in (("the rotated home", cfgA), ("the recovered home", cfgB)):
        got = subprocess.run([sys.executable, os.path.join(HERE, "check_scifx.py"), cfg], capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        fails = [ln for ln in got.stdout.splitlines() if "FAIL" in ln]
        ck(f"check_scifx passes {label}", got.returncode == 0, fails[:4] or got.stdout[-300:])
    man = json.load(open(os.path.join(cfgB, "scifx", "home.scifx"), encoding="utf-8"))
    aka = {a["authority"] for a in man["identity"].get("also_known_as") or []}
    ck("the recovered home claims no name its log doesn't derive", not (aka - R.names_of(R.verify_log(
        json.load(open(os.path.join(cfgB, "scifx", "records", "keys.json"), encoding="utf-8"))["events"]))))


# ---------------------------------------------------------------------------- the history, and a share edited on disk
async def history_and_disk(tmp: str) -> None:
    """What a holder sends cannot grow the
    history without end, and a share that failed its signature is never signed again."""
    from custom_components.xenia import scifx_home as SH
    from custom_components.xenia import store as ST
    cfg = os.path.join(tmp, "H")
    os.makedirs(cfg)
    hass = await _hass(cfg)
    try:
        print("\n11. What a holder can write into the history")
        st = await _new_store(hass)
        st.scifx = _home(cfg, st)
        sh = share("h1")
        await st.async_create(sh)
        row = st.log("refused", sh.id, entity="x" * 1_000_000, action="y" * 5000)
        ck("a value in a history line is cut", len(row["entity"]) <= ST.MAX_VALUE + 1 and len(row["action"]) <= ST.MAX_VALUE + 1)
        for i in range(ST.REFUSED_LINES + 70):
            st.note("refused", sh, code="out_of_scope", entity="light.x", src="192.0.2.1")
        st.flush_counts()
        await st.async_ledger(limit=1)
        rows = st.scifx.read_history("access", sh.id, 1000)
        refl = [r for r in rows if r["what"] == "refused" and r.get("code") == "out_of_scope"]
        cnt = [r for r in rows if r["what"] == "count" and r.get("code") == "out_of_scope"]
        ck("refusals: a line each up to the limit, then counted",
           len(refl) == ST.REFUSED_LINES and len(cnt) == 1 and cnt[0]["times"] == 70, (len(refl), cnt))
        h = SH.ScifxHome(os.path.join(cfg, "budget"), st.key, st.pub_raw, st.authority)
        was = SH.MONTH_BYTES
        SH.MONTH_BYTES = 4000
        try:
            at = "2026-12-01T00:00:00Z"
            h.append_history([{"at": at, "what": "refused", "share": "s", "code": "x" * 50} for _ in range(60)])
            h.append_history([{"at": at, "what": "refused", "share": "s"} for _ in range(50)]
                             + [{"at": at, "what": "act", "share": "s", "entity": "lock.front"}])
        finally:
            SH.MONTH_BYTES = was
        got = h.read_history("access", None, 1000)
        ck("a full month keeps the owner's lines and actions, and counts the rest",
           any(r["what"] == "act" for r in got[-3:]) and any(r["what"] == "over_budget" and r["n_left_out"] == 50
                                                            for r in got), [r["what"] for r in got[-3:]])
        ck("and the chain stays whole", h.verify_history()[0] and h._check_stream("access").endswith("chain intact"))

        print("\n11b. Requests a holder can repeat at will")
        h = SH.ScifxHome(os.path.join(cfg, "budget2"), st.key, st.pub_raw, st.authority)
        was, was_all = SH.MONTH_BYTES, SH.MONTH_BYTES_ALL
        SH.MONTH_BYTES, SH.MONTH_BYTES_ALL = 4000, 8000
        try:
            at = "2026-12-01T00:00:00Z"
            h.append_history([{"at": at, "what": "refused", "share": "s", "code": "x" * 50} for _ in range(60)])
            h.append_history([{"at": at, "what": w, "share": "s"} for w in
                              ("credential", "signin", "signout", "home_left", "co_owner_left") for _ in range(10)])
            got = h.read_history("access", None, 1000)
            ck("Wi-Fi reads, sign-ins and homes leaving are under the month's budget",
               not any(r["what"] in ("credential", "signin", "home_left") for r in got)
               and any(r["what"] == "over_budget" and r["n_left_out"] == 50 for r in got), [r["what"] for r in got[-3:]])
            h.append_history([{"at": at, "what": "act", "share": "s", "entity": "lock.front", "x": "y" * 200}
                              for _ in range(40)])
            h.append_history([{"at": at, "what": w, "share": "s"} for w in ("act", "failed", "created")])
            got = h.read_history("access", None, 1000)
            ck("past the whole-month ceiling, actions are counted too, and the owner's own lines still written",
               got[-2]["what"] == "created" and got[-1]["what"] == "over_budget" and got[-1]["n_left_out"] == 2,
               [(r["what"], r.get("n_left_out")) for r in got[-3:]])
        finally:
            SH.MONTH_BYTES, SH.MONTH_BYTES_ALL = was, was_all
        from unittest import mock
        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request
        import custom_components.xenia as XI
        from custom_components.xenia import http as H
        XI._data(hass)["store"] = st
        app = web.Application()
        app["hass"] = hass

        def req(path, addr="192.0.2.7", **hdr):
            tr = mock.Mock()
            tr.get_extra_info = lambda k, d=None: (addr, 4000) if k == "peername" else d
            return make_mocked_request("GET", path, headers={"X-Scifx-Key": "x" * 10, **hdr}, app=app, transport=tr)

        ok_n, last = 0, None
        for _ in range(G.PER_MINUTE + 1):
            try:
                H._Base()._open(req(f"/api/scifx-share/{sh.id}/state"), sh.id)
                ok_n += 1
            except G.Refused as err:
                last = err.code
        ck(f"a share with no limit set still allows {G.PER_MINUTE} requests a minute from one address, not more",
           ok_n == G.PER_MINUTE and last == "slow_down", (ok_n, last))
        ck("... and another address is not held up by it",
           H._Base()._open(req(f"/api/scifx-share/{sh.id}/state", addr="192.0.2.8"), sh.id)[1] is sh)
        r1 = req(f"/api/scifx-share/{sh.id}/state?open=1", addr="192.0.2.9")
        fired = [H._open_news(hass, sh, None, r1) for _ in range(50)]
        ck("a page opened 50 times in a row is one xenia_access event, not 50", fired.count(True) == 1, fired.count(True))
        ck("... and someone else opening it is news again",
           H._open_news(hass, sh, None, req(f"/api/scifx-share/{sh.id}/state?open=1", addr="198.51.100.1")))

        print("\n11c. An action costs the same however full the month is")
        h = SH.ScifxHome(os.path.join(cfg, "acts"), st.key, st.pub_raw, st.authority, owner="Test home")
        h.refresh_manifest()
        rec = h.p("records", "actions-2026-12.json")
        for i in range(30):
            h.record_action("2026-12-09T10:00:00Z", "t1", f"turn_on {i}", "someone with the link")
        h.fold_actions()
        before = (os.stat(rec).st_mtime_ns, os.stat(h.p("home.scifx")).st_mtime_ns)
        for i in range(30, 40):
            h.record_action("2026-12-09T10:00:01Z", "t1", f"turn_on {i}", "someone with the link")
        ck("an action does not rewrite the month's record or the manifest (one line appended instead)",
           (os.stat(rec).st_mtime_ns, os.stat(h.p("home.scifx")).st_mtime_ns) == before
           and os.path.isfile(h.p(SH.ACTIONS_PENDING)))

        def folded():
            doc = json.load(open(rec, encoding="utf-8"))
            man = json.load(open(h.p("home.scifx"), encoding="utf-8"))
            return doc, man["history"]["actions-2026-12"]["hash"] == SH.fingerprint(doc)
        # A fold cut short after the record was written: the same lines are folded again.
        keep = open(h.p(SH.ACTIONS_PENDING), "rb").read()
        h.fold_actions()
        with open(h.p(SH.ACTIONS_PENDING), "wb") as f:
            f.write(keep + b'{"month":"2026-12","action":{"id":"a20')       # and a line cut by a power cut
        h2 = SH.ScifxHome(h.root, st.key, st.pub_raw, st.authority, owner="Test home")   # a restart
        h2.refresh_manifest()
        doc, matches = folded()
        ck("folded: every action once, in order, numbered 1..n, and the manifest's hash is the record's",
           [a["says"] for a in doc["actions"]] == [f"turn_on {i}" for i in range(40)]
           and [a["id"] for a in doc["actions"]] == [f"a202612-{i}" for i in range(1, 41)] and matches
           and not os.path.exists(h.p(SH.ACTIONS_PENDING)), (len(doc["actions"]), matches))
        h2.record_action("2026-12-09T10:00:02Z", "t1", "turn_on 40", "someone with the link")
        name, raw = h2.export()
        import io
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(raw))
        inzip = json.loads(z.read("home.scifx/records/actions-2026-12.json"))
        ck("an export has the newest action in its record, and no pending lines",
           inzip["actions"][-1]["says"] == "turn_on 40" and folded()[1]
           and not any(n.endswith(SH.ACTIONS_PENDING) for n in z.namelist()))
        doc = json.load(open(rec, encoding="utf-8"))
        doc["actions"][0]["says"] = "edited on disk"
        open(rec, "w", encoding="utf-8").write(json.dumps(doc, indent=1, sort_keys=True))
        h2.refresh_manifest()
        ck("a record changed on disk is hashed again for the manifest (nothing stale is kept)", folded()[1])

        print("\n12. A share edited on disk stays refused")
        await _close(st)
        data = json.load(open(_store_file(cfg), encoding="utf-8"))
        for d in data["data"]["shares"]:
            if d["id"] == "h1":
                d["entities"][1]["access"] = "control"        # widened outside Home Assistant
                d["sessions"] = {}
        json.dump(data, open(_store_file(cfg), "w", encoding="utf-8"))
        st = await _new_store(hass)
        bad = st.shares["h1"]
        ck("it is refused after the load", not st.verified(bad))
        st.resign(bad)
        ck("a rename or a delete under it does not sign it again", not st.verified(bad))
        bad.label = "Edited by the owner"
        try:
            await st.async_save_share(bad)
            said = None
        except ValueError as err:
            said = str(err)
        ck("an owner edit is refused with a sentence", said and said.endswith("."), said)
        ck("and it stays refused", not st.verified(bad))
        await _close(st)
    finally:
        await hass.async_stop()


async def on_again(tmp: str) -> None:
    """Turn on again (1.0.2): an owner act with its own journal entry, so a restore neither
    turns it off again nor turns it on by surprise."""
    cfg = os.path.join(tmp, "C")
    os.makedirs(cfg)
    hass = await _hass(cfg)

    async def restore(blob):
        await _close(st_[0])
        with open(_store_file(cfg), "wb") as f:
            f.write(blob)
        st_[0] = await _new_store(hass)
        return st_[0]

    async def backup():
        st = st_[0]
        await st.async_backup_begin()
        b = open(_store_file(cfg), "rb").read()
        await st.async_backup_end()
        return b

    try:
        print("\n6b. Turn on again, and a restore after it")
        st_ = [await _new_store(hass)]
        st = st_[0]
        x, v = share("x1"), share("v1", control=())
        await st.async_create(x)
        await st.async_create(v)
        e = None
        try:
            await st.async_turn_on_again("x1")
        except ValueError as err:
            e = err
        ck("a share that is on can't be turned on again", e is not None)
        b0 = await backup()                                  # x on
        await st.async_revoke("x1")
        b1 = await backup()                                  # x off
        s = await st.async_turn_on_again("x1")
        ck("turned on again: the same share, on, signed, the same secret",
           s is st.shares["x1"] and s.status() == "active" and st.verified(s) and s.secret_sha256 == x.secret_sha256)
        j = R.read_journal(st.guard_path)
        ck("the journal has the owner's act, and the share as on",
           "x1" in (j.get("on_again") or {}) and j["shares"]["x1"]["revoked"] is None, j.get("on_again"))
        st = await restore(b1)
        ck("a backup made while it was off, restored: on again, as the owner left it",
           st.shares["x1"].status() == "active" and st.verified(st.shares["x1"]))
        ck("...not paused: it is exactly the version the owner turned on", not R.is_paused(st.shares["x1"]))
        ck("...and the restore says so", st.restore and st.restore.get("reopened") == ["x1"], st.restore)
        b2 = await backup()                                  # x on
        await st.async_revoke("x1")
        st = await restore(b2)
        ck("turned off again after a backup made while on: off again after its restore",
           st.shares["x1"].status() == "revoked" and st.restore.get("revoked") == ["x1"], st.restore)
        b3 = await backup()                                  # x off
        await st.async_turn_on_again("x1")
        xx = st.shares["x1"]
        xx.until = G.now() + 7200
        await st.async_save_share(xx)                        # and changed after
        st = await restore(b3)
        ck("on again and changed after the backup: on again, its control paused until confirmed",
           st.shares["x1"].status() == "active" and R.is_paused(st.shares["x1"]) and "x1" in st.paused)
        await st.async_confirm(["x1"])
        await st.async_revoke("x1")
        await st.async_turn_on_again("x1")
        st = await restore(b0)                               # made before any of it, x on
        ck("a backup from before it was turned off: stays on, nothing reopened, not paused",
           st.shares["x1"].status() == "active" and not R.is_paused(st.shares["x1"])
           and not (st.restore or {}).get("reopened"), st.restore)
        ck("the view share kept working throughout", st.shares["v1"].status() == "active"
           and not R.is_paused(st.shares["v1"]))
        await st.async_revoke("v1")
        st.shares["v1"].label = "edited outside"
        st.shares["v1"].entities[0].access = "control"      # changed on disk: no longer its signature
        st.bad.discard("v1")
        e = None
        try:
            await st.async_turn_on_again("v1")
        except ValueError as err:
            e = err
        ck("a share changed outside Home Assistant can't be turned on again",
           e is not None and st.shares["v1"].revoked is not None)
        await _close(st)
    finally:
        await hass.async_stop()


async def new_links(tmp: str) -> None:
    """New link / Turn on with a new link (issue #3): every new link is in the journal
    before it is said done, so no restore of an older backup brings an old secret back."""
    cfg = os.path.join(tmp, "N")
    os.makedirs(cfg)
    hass = await _hass(cfg)

    async def restore(blob):
        await _close(st_[0])
        with open(_store_file(cfg), "wb") as f:
            f.write(blob)
        st_[0] = await _new_store(hass)
        return st_[0]

    async def backup():
        st = st_[0]
        await st.async_backup_begin()
        b = open(_store_file(cfg), "rb").read()
        await st.async_backup_end()
        return b

    def opens(st, sid, secret):
        try:
            G.judge_open(st.shares[sid], secret)
            return st.verified(st.shares[sid])
        except G.Refused:
            return False

    try:
        print("\n6c. A new link, and a restore after it")
        st_ = [await _new_store(hass)]
        st = st_[0]
        a, b = share("n1", control=()), share("n2")
        a.secret = "a-first-secret-" + "x" * 30
        a.secret_sha256 = G.hash_secret(a.secret)
        b.secret = "b-first-secret-" + "y" * 30
        b.secret_sha256 = G.hash_secret(b.secret)
        await st.async_create(a)
        await st.async_create(b)
        first_a, first_b = a.secret, b.secret
        b0 = await backup()                                  # both on, first secrets
        j0 = R.read_journal(st.guard_path)
        s, sec1, dropped = await st.async_new_link("n1")
        j1 = R.read_journal(st.guard_path)
        ck("new link on a share that is on: the same share, a newly made secret, signed",
           s is st.shares["n1"] and sec1 != first_a and st.verified(s) and s.status() == "active")
        ck("the old secret is refused at once; the new one opens it",
           not opens(st, "n1", first_a) and opens(st, "n1", sec1))
        ck("the journal was written with it (its secret tag changed), and holds no secret",
           j1["shares"]["n1"]["k"] != j0["shares"]["n1"]["k"] and j1["gen"] > j0["gen"]
           and sec1 not in json.dumps(j1) and s.secret_sha256 not in json.dumps(j1))
        ck("the other share's tag is untouched", j1["shares"]["n2"]["k"] == j0["shares"]["n2"]["k"])
        st = await restore(b0)
        ck("a backup from before the new link, restored: the backup's (old) secret never opens it",
           not opens(st, "n1", first_a))
        ck("...nor the link made after the backup (the journal keeps no secret): a third one, signed",
           not opens(st, "n1", sec1) and st.shares["n1"].secret not in (first_a, sec1)
           and opens(st, "n1", st.shares["n1"].secret))
        ck("...and the restore says so, and when the link was made", st.restore.get("rekeyed") == ["n1"]
           and st.shares["n1"].link_made.get("by") == "restore", st.restore)
        ck("...the share stays on, the same share", st.shares["n1"].status() == "active"
           and st.shares["n1"].label == "Test n1")
        ck("a share given no new link keeps its secret through the restore", opens(st, "n2", first_b)
           and "n2" not in st.restore.get("rekeyed"))
        j2 = R.read_journal(st.guard_path)
        ck("the journal after the restore knows the third secret", j2["shares"]["n1"]["k"]
           == R.secret_tag(st.shares["n1"]))

        print("\n6d. Turn on with a new link, and a restore of a backup made while it was off")
        await st.async_revoke("n2")
        e = None
        try:
            await st.async_new_link("n2")
        except ValueError as err:
            e = err
        ck("a share that is off gets no new link without turning it on", e is not None
           and opens(st, "n2", first_b) is False)
        boff = await backup()                                # n2 off, first secret
        s2, sec2, _d = await st.async_new_link("n2", turn_on=True)
        ck("turned on with a new link: on, the same share, the old secret refused, the new one works",
           s2.status() == "active" and s2.id == "n2" and not opens(st, "n2", first_b) and opens(st, "n2", sec2))
        jn = R.read_journal(st.guard_path)
        ck("the journal has it on, as the owner's act, with the new secret's tag",
           jn["shares"]["n2"]["revoked"] is None and "n2" in jn["on_again"]
           and jn["shares"]["n2"]["k"] == R.secret_tag(s2))
        e = None
        try:
            await st.async_new_link("n2", turn_on=True)
        except ValueError as err:
            e = err
        ck("a share that is on is not 'turned on' again", e is not None)
        st = await restore(boff)
        n2 = st.shares["n2"]
        ck("restored from while it was off: on, as the owner left it", n2.status() == "active")
        ck("...but never with the backup's secret, nor the one made after", not opens(st, "n2", first_b)
           and not opens(st, "n2", sec2) and opens(st, "n2", n2.secret))
        ck("...paused: its control waits for the owner (its version changed)", R.is_paused(n2) and "n2" in st.paused)
        ck("...and said", "n2" in st.restore.get("rekeyed") and "n2" in st.restore.get("reopened"), st.restore)

        print("\n6e. A share changed on disk is not signed again by a restore")
        await st.async_confirm(["n2"])
        bgood = await backup()
        await st.async_new_link("n2")
        bad = json.loads(bgood)
        for d in bad["data"]["shares"]:
            if d["id"] == "n2":
                d["entities"][0]["access"] = "control"
                d["entities"].append({"entity_id": "lock.back", "access": "control", "reg_id": None, "label": None})
        st = await restore(json.dumps(bad).encode())
        ck("a share edited on disk in the backup gets a new secret but stays refused (not signed again)",
           not st.verified(st.shares["n2"]) and not opens(st, "n2", first_b))

        print("\n6f. The switch: always a new link, sent only where the owner chose")
        from custom_components.xenia import newlink as NL
        from custom_components.xenia.const import DOMAIN
        hass.data.setdefault(DOMAIN, {})["store"] = st
        await hass.config.async_update(external_url="https://home.example.org")
        got = []

        async def phone(call):
            got.append(dict(call.data))
        hass.services.async_register("notify", "test_phone", phone)
        w = share("w1", control=())
        w.secret = "w-first-secret-" + "z" * 30
        w.secret_sha256 = G.hash_secret(w.secret)
        w.switch, w.switch_notify, w.back_on = True, "notify.test_phone", "same"
        await st.async_create(w)
        await st.async_revoke("w1")
        st._pending.clear()
        jw0 = R.read_journal(st.guard_path)
        s = await NL.async_new_link(hass, "w1", turn_on=True, by="switch")
        await hass.async_block_till_done()
        ck("the switch turns it on with a new link, even when the share's choice is the same link",
           s.status() == "active" and s.secret != "w-first-secret-" + "z" * 30
           and not opens(st, "w1", "w-first-secret-" + "z" * 30) and opens(st, "w1", s.secret))
        ck("...written to the journal", R.read_journal(st.guard_path)["shares"]["w1"]["k"] != jw0["shares"]["w1"]["k"]
           and "w1" in R.read_journal(st.guard_path)["on_again"])
        ck("the new link went to the notify service the owner chose, and only there",
           len(got) == 1 and s.secret in got[0]["message"] and "https://home.example.org/scifx-share/w1#k=" in got[0]["message"])
        whats = [r["what"] for r in st._pending if r.get("share") == "w1"]
        ck("activity: turned on from its switch, the link sent", "switched_on" in whats and "link_sent" in whats, whats)
        ck("activity never holds the link or its secret", s.secret not in json.dumps(st._pending))
        await NL.async_switch_off(hass, "w1")
        ck("the switch off: the share off", st.shares["w1"].status() == "revoked"
           and "switched_off" in [r["what"] for r in st._pending])
        st.shares["w1"].until = 1.0          # ended long ago, and off
        st.shares["w1"].signature = G.sign(st.key, st.shares["w1"])
        s = await NL.async_new_link(hass, "w1", turn_on=True, by="switch")
        ck("the switch on a share whose end passed: on, as long as it was, with a new link", s.status() == "active")
        await _close(st)
    finally:
        await hass.async_stop()


def main() -> int:
    pure()
    tmp = tempfile.mkdtemp(prefix="xenia-recovery-")
    try:
        asyncio.run(homes(tmp))
        asyncio.run(history_and_disk(tmp))
        asyncio.run(on_again(tmp))
        asyncio.run(new_links(tmp))
    finally:
        if not os.environ.get("KEEP"):
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print("kept", tmp)
    ok = sum(1 for _, r in results if r)
    print(f"\n  {ok} of {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
