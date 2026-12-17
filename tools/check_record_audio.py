"""Checks for the doorbell sound repair (record_audio.py). No Home Assistant needed.

    python tools/check_record_audio.py

Covers: which shared cameras count (live access, a share that is on or starts later; not
ended, turned off or view-only), finding the Reolink "Record audio" switch of the camera's
own device (platform, unique id or entity id, not another device's, not a disabled one),
and the plan: a repair only for a Reolink camera with two-way audio (shared to talk, or the
camera says so) whose switch is off; none when it is on, unknown or missing; it goes when the
switch turns on or the camera leaves the share. And the translations name the camera.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")

pkg = types.ModuleType("xenia_ra")
pkg.__path__ = [PKG]
sys.modules["xenia_ra"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_ra." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
R = _load("record_audio")
results = []


def ck(name, cond, info=None):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or info is None else f"  -> {info}"))


T0 = 1_800_000_000.0
DOOR, YARD, NEST = "camera.front_door", "camera.yard", "camera.nest_hall"
SW_DOOR, SW_YARD = "switch.front_door_record_audio", "switch.yard_record_audio"


def share(sid, label, ents, **kw):
    return G.Share(id=sid, label=label, kind=G.KIND_ANY,
                   entities=[G.Scoped(entity_id=e, access=a) for e, a in ents],
                   secret_sha256=G.hash_secret("k"), created=T0, **{"valid_from": T0 - 10, **kw})


def ent(eid, platform, device, uid=None, disabled=None):
    return NS(entity_id=eid, platform=platform, device_id=device, unique_id=uid or eid, disabled_by=disabled)


ENTRIES = [
    ent(DOOR, "reolink", "dev-door", "ABC_0_main"),
    ent(SW_DOOR, "reolink", "dev-door", "ABC_0_record_audio"),
    ent("switch.front_door_siren", "reolink", "dev-door", "ABC_0_siren"),
    ent(YARD, "reolink", "dev-yard", "ABC_1_main"),
    ent(SW_YARD, "reolink", "dev-yard", "ABC_1_record_audio"),
    ent(NEST, "nest", "dev-nest"),
    ent("switch.hall_record_audio", "template", "dev-nest"),
]
REG = {e.entity_id: e for e in ENTRIES}


def by_dev(dev):
    return [e for e in ENTRIES if e.device_id == dev]


STATES = {SW_DOOR: "off", SW_YARD: "off", "switch.hall_record_audio": "off"}


def run(shares, states=None, two_way=()):
    st = STATES if states is None else states
    return R.plan(shares, REG.get, by_dev, st.get, lambda c: c in two_way, t=T0)


# ================================================================== 1. shared cameras
s_porch = share("s-1", "Porch", [(DOOR, "talk"), ("light.porch", "control")])
s_view = share("s-2", "Yard", [(YARD, "view")])
c = R.shared_cameras([s_porch, s_view], T0)
ck("cameras: a camera shared to talk counts, with its share", c == {DOOR: {"shares": ["Porch"], "talk": True}}, c)
ck("cameras: view-only (a still picture) does not", YARD not in c)
s_watch = share("s-3", "Yard", [(YARD, "watch")])
ck("cameras: shared to watch counts, not as talk", R.shared_cameras([s_watch], T0)[YARD]["talk"] is False)
both = R.shared_cameras([s_porch, share("s-4", "Garden", [(DOOR, "watch")])], T0)
ck("cameras: two shares of one camera: both named, talk from either", both[DOOR] == {"shares": ["Porch", "Garden"], "talk": True}, both)
ck("cameras: a share turned off does not count", R.shared_cameras([share("s-5", "X", [(DOOR, "talk")], revoked=T0 - 1)], T0) == {})
ck("cameras: a share that has ended does not count", R.shared_cameras([share("s-6", "X", [(DOOR, "talk")], until=T0 - 1)], T0) == {})
ck("cameras: a share that starts later counts", DOOR in R.shared_cameras([share("s-7", "X", [(DOOR, "talk")], valid_from=T0 + 99)], T0))
ck("cameras: a share used up still counts (its open pages keep working)",
   DOOR in R.shared_cameras([share("s-8", "X", [(DOOR, "talk")], max_uses=1, uses=1)], T0))

# ================================================================== 2. the switch
ck("switch: Record audio of the camera's own device", R.find_switch(by_dev("dev-door"), "dev-door") == SW_DOOR)
ck("switch: never another device's", R.find_switch(ENTRIES, "dev-yard") == SW_YARD)
ck("switch: none without a device", R.find_switch(ENTRIES, None) is None)
ck("switch: not a Reolink entity -> not it", R.find_switch(by_dev("dev-nest"), "dev-nest") is None)
ck("switch: found by unique id even after a rename",
   R.is_record_audio(ent("switch.porch_mic", "reolink", "d", "XYZ_0_record_audio")))
ck("switch: found by entity id", R.is_record_audio(ent("switch.porch_record_audio", "reolink", "d", "XYZ_0_whatever")))
ck("switch: the siren is not it", not R.is_record_audio(ent("switch.front_door_siren", "reolink", "d", "ABC_0_siren")))
ck("switch: a disabled one is not used",
   R.find_switch([ent(SW_DOOR, "reolink", "d", "ABC_0_record_audio", disabled="user")], "d") is None)

# ================================================================== 3. the plan
p = run([s_porch])
ck("plan: Reolink, shared to talk, Record audio off -> a repair naming the switch and the share",
   p == {DOOR: {"switch": SW_DOOR, "shares": ["Porch"]}}, p)
ck("plan: Record audio on -> none", run([s_porch], {**STATES, SW_DOOR: "on"}) == {})
ck("plan: switch unavailable or unknown -> none",
   run([s_porch], {**STATES, SW_DOOR: "unavailable"}) == {} and run([s_porch], {SW_YARD: "off"}) == {})
ck("plan: shared to watch, no two-way audio -> none", run([s_watch]) == {})
ck("plan: shared to watch, the camera has two-way audio -> a repair",
   run([s_watch], two_way={YARD}) == {YARD: {"switch": SW_YARD, "shares": ["Yard"]}})
ck("plan: shared view-only -> none, even with two-way audio", run([s_view], two_way={YARD}) == {})
ck("plan: not a Reolink camera -> none",
   run([share("s-9", "Hall", [(NEST, "talk")])], two_way={NEST}) == {})
ck("plan: a camera not in the registry -> none", run([share("s-10", "X", [("camera.gone", "talk")])]) == {})
ck("plan: the camera leaves the share -> none", run([share("s-1", "Porch", [("light.porch", "control")])]) == {})
ck("plan: the share is turned off -> none", run([share("s-1", "Porch", [(DOOR, "talk")], revoked=T0 - 1)]) == {})
ck("plan: two cameras, two repairs", set(run([s_porch], two_way={YARD}) | run([s_watch], two_way={YARD})) == {DOOR, YARD})
ck("issue id: one per camera", R.issue_id(DOOR) == "record_audio_camera.front_door")

# ================================================================== 4. the words
for name in ("strings.json", os.path.join("translations", "en.json")):
    t = json.load(open(os.path.join(PKG, name), encoding="utf-8"))["issues"].get(R.ISSUE) or {}
    conf = ((t.get("fix_flow") or {}).get("step") or {}).get("confirm") or {}
    ck(f"{name}: title names the camera", "Record audio" in t.get("title", "") and "{camera}" in t.get("title", ""), t)
    ck(f"{name}: the fix says who hears what, with the camera, switch and shares",
       all(k in conf.get("description", "") for k in ("{camera}", "{switch}", "{shares}", "hear the doorbell")), conf)

bad = [n for n, ok in results if not ok]
print(f"{len(results) - len(bad)} of {len(results)}")
sys.exit(1 if bad else 0)
