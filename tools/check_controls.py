#!/usr/bin/env python3
"""Checks for controls.py: what the share page is offered, per device.

Each case is a projected entity with a KNOWN answer -- which controls it must
get, which it must not -- plus one invariant over every domain Xenia can share:
nothing is ever offered outside the item's own `actions`. A control offered
for an action the share does not carry would be refused by the judge, so it
would be harmless; it would also be a button that never works, which is the
thing this exists to stop.

    python tools/check_controls.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "custom_components", "xenia")


def load(name):
    spec = importlib.util.spec_from_file_location("xenia_" + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


C = load("controls")
G = load("grant")

PASS = FAIL = 0


def ok(cond, what):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL", what)


def item(domain, attrs, state="on", access="control", actions=None, clamp=None):
    it = {"domain": domain, "state": state, "attributes": attrs, "access": access,
          "actions": sorted(G.ACTIONS.get(domain, {})) if actions is None else actions}
    if clamp:
        it["clamp"] = clamp
    return it


def kinds(cs):
    return [(c["kind"], c.get("key") or c.get("label")) for c in cs]


def find(cs, kind, key=None):
    return [c for c in cs if c["kind"] == kind and (key is None or c.get("key") == key)]


# ---- lights
colour = item("light", {"supported_color_modes": ["color_temp", "hs"], "brightness": 128,
                        "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500, "hs_color": [30, 80]})
cs = C.controls_for(colour)
ok(len(find(cs, "slider", "brightness_pct")) == 1, "colour light: brightness")
ok(len(find(cs, "slider", "color_temp_kelvin")) == 1, "colour light: white slider")
w = find(cs, "slider", "color_temp_kelvin")
ok(w and w[0]["min"] == 2000 and w[0]["max"] == 6500, "white slider spans the bulb's own kelvin range")
ok(len(find(cs, "hue")) == 1, "colour light: hue")

onoff = item("light", {"supported_color_modes": ["onoff"]})
ok(C.controls_for(onoff) == [], "on/off light: nothing below the switch")

dim = item("light", {"supported_color_modes": ["brightness"], "brightness": 255})
ok(kinds(C.controls_for(dim)) == [("slider", "brightness_pct")], "dimmable light: brightness only")

ct_only = item("light", {"supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2700,
                         "max_color_temp_kelvin": 2700})
ok(not find(C.controls_for(ct_only), "slider", "color_temp_kelvin"), "a zero-width kelvin range offers no slider")

ok(C.controls_for(item("light", colour["attributes"], access="view", actions=[])) == [],
   "view access: no controls")
ok(C.controls_for(dict(colour, paused=True)) == [], "paused share: no controls")
capped = C.controls_for(item("light", colour["attributes"], clamp={"brightness_pct": [10, 60]}))
b = find(capped, "slider", "brightness_pct")[0]
ok(b["min"] == 10 and b["max"] == 60, "a limit on brightness narrows its slider")

# ---- thermostats
heat = item("climate", {"temperature": 21, "min_temp": 7, "max_temp": 35, "target_temp_step": 0.5,
                        "hvac_modes": ["off", "heat"], "preset_modes": ["home", "away", "eco"],
                        "fan_modes": ["auto"], "swing_modes": ["off", "on"]}, state="heat")
cs = C.controls_for(heat)
t = find(cs, "thermostat")
ok(len(t) == 1 and t[0]["min"] == 7 and t[0]["max"] == 35 and t[0]["step"] == 0.5, "thermostat: range + step")
ok([c["key"] for c in find(cs, "select")] == ["hvac_mode", "preset_mode", "swing_mode"],
   "thermostat selects: mode, preset, swing -- NOT fan, which has one option")
lim = C.controls_for(item("climate", heat["attributes"], state="heat", clamp={"temperature": [19, 23]}))
t = find(lim, "thermostat")[0]
ok(t["min"] == 19 and t["max"] == 23, "a 19-23 limit narrows the thermostat")
dual = item("climate", {"temperature": None, "target_temp_low": 19, "target_temp_high": 24,
                        "hvac_modes": ["heat_cool", "off"]}, state="heat_cool")
ok(len(find(C.controls_for(dual), "thermostat")) == 1, "heat / cool thermostat: still a thermostat")
hum = item("climate", {"temperature": 21, "humidity": 45, "min_humidity": 30, "max_humidity": 60})
h = find(C.controls_for(hum), "slider", "humidity")
ok(h and h[0]["min"] == 30 and h[0]["max"] == 60, "thermostat humidity target")
no_set = item("climate", heat["attributes"], actions=["set_hvac_mode"], state="heat")
cs = C.controls_for(no_set)
ok(find(cs, "thermostat")[0]["action"] is None, "no set_temperature: the target is shown, not offered")

# ---- the rest
ok(find(C.controls_for(item("media_player", {"volume_level": 0.4})), "slider", "volume_level")[0]["send_scale"] == 0.01,
   "volume shows 0-100 and sends 0-1")
cov = C.controls_for(item("cover", {"current_position": 40}, state="open"))
ok([c["kind"] for c in cov] == ["seg", "slider"], "cover: open/stop/close + position")
valve = C.controls_for(item("valve", {}, state="closed"))
ok(len(valve) == 1 and [i["action"] for i in valve[0]["items"]] == ["open", "close"], "valve: no stop, no position")
ok(kinds(C.controls_for(item("select", {"options": ["a"]}))) == [], "a select with one option offers nothing")
ok(C.controls_for(item("scene", {}))[0]["kind"] == "press", "scene: run")
ok(C.controls_for(item("event", {"event_type": "ring", "device_class": "doorbell"}, access="control")) == [],
   "event (a doorbell): shown, never a control")

# ---- the invariant: never outside the item's own actions, for every shareable domain
RICH = {"supported_color_modes": ["hs", "color_temp", "brightness"], "brightness": 100,
        "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500, "hs_color": [0, 100],
        "percentage": 50, "temperature": 21, "min_temp": 5, "max_temp": 30, "hvac_modes": ["off", "heat"],
        "preset_modes": ["a", "b"], "fan_modes": ["a", "b"], "swing_modes": ["a", "b"], "humidity": 40,
        "operation_list": ["a", "b"], "available_modes": ["a", "b"], "volume_level": 0.5,
        "current_position": 50, "min": 0, "max": 10, "step": 1, "options": ["a", "b"]}
for dom, acts in G.ACTIONS.items():
    names = sorted(acts)
    full = C.controls_for(item(dom, RICH, actions=names))
    for n in range(len(names) + 1):
        sub = names[:n]
        for c in C.controls_for(item(dom, RICH, actions=sub)):
            offered = [i["action"] for i in c.get("items", [])] or ([c["action"]] if c.get("action") else [])
            ok(all(a in sub for a in offered), "%s with %s offered %s" % (dom, sub, offered))
            ok(all(a in G.ACTIONS[dom] for a in offered), "%s offered an action the grant does not know" % dom)
            for c2 in [c]:
                if c2.get("key"):
                    action = c2["action"]
                    if action:
                        ok(c2["key"] in G.ACTIONS[dom][action][1],
                           "%s.%s sends '%s', which the judge would drop" % (dom, action, c2["key"]))

# The page's row of buttons (an alarm's four, a lock with Open, a cover, a player) wraps on a
# narrow phone instead of running past the card's right edge (seen on a phone with 1.0.0).
_css = open(os.path.join(PKG, "www", "share.css"), encoding="utf-8").read()
_seg = next((ln for ln in _css.splitlines() if ln.startswith(".seg {")), "")
_btn = next((ln for ln in _css.splitlines() if ln.startswith(".seg .btn {")), "")
ok("flex-wrap: wrap" in _seg, "share.css: .seg must wrap: " + _seg)
ok("min-width: max-content" in _btn and "flex: 1 1 0" in _btn, "share.css: .seg .btn must keep its label and share the line: " + _btn)
print("%d of %d" % (PASS, PASS + FAIL))
sys.exit(1 if FAIL else 0)
