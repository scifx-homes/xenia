"""Checks for view.py: a real dashboard view cut down to a share. No Home Assistant needed.

    python tools/check_view.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "xenia_view", os.path.join(HERE, "..", "custom_components", "xenia", "view.py"))
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)))


SHARED = {"light.lamp", "lock.front", "sensor.temp", "climate.living"}


def owner(e):
    return e if e in SHARED else None


VIEW = {
    "title": "Tonight", "path": "tonight", "type": "masonry", "background": "url(/local/x.jpg)",
    "visible": [{"user": "abc123"}], "subview": True,
    "badges": [{"type": "entity", "entity": "sensor.temp"}, {"type": "entity", "entity": "person.sam"}],
    "cards": [
        {"type": "heading", "heading": "Inside"},
        {"type": "tile", "entity": "light.lamp", "tap_action": {"action": "perform-action",
                                                                "perform_action": "lock.unlock",
                                                                "target": {"entity_id": "lock.back"}}},
        {"type": "tile", "entity": "light.secret_room"},
        {"type": "entities", "title": "Doors", "entities": [
            "lock.front", {"entity": "lock.back", "name": "Back"}, {"type": "divider"},
            {"entity": "sensor.temp", "secondary_info": "last-changed"}]},
        {"type": "markdown", "content": "wifi password is hunter2"},
        {"type": "vertical-stack", "cards": [
            {"type": "custom:mushroom-light-card", "entity": "light.lamp", "show_brightness_control": True,
             "primary": "{{ states('sensor.secret') }}", "icon": "mdi:lamp"},
            {"type": "custom:mini-graph-card", "entities": ["sensor.temp", "sensor.power_meter"]},
            {"type": "custom:fancy-card", "entity": "camera.yard", "url": "https://evil.example"},
        ]},
        {"type": "grid", "cards": [{"type": "button", "entity": "switch.pool"}]},
        {"type": "conditional", "conditions": [{"condition": "user", "users": ["abc"]}],
         "card": {"type": "tile", "entity": "light.lamp"}},
        {"type": "picture-glance", "camera_image": "camera.yard", "entities": ["light.lamp"]},
        {"type": "custom:new-card-2027", "target": "light.lamp", "spot": {"deep": {"thing": "lock.front"}}},
        {"type": "custom:new-card-2027", "spot": {"deep": {"thing": "alarm_control_panel.home"}}},
        {"type": "clock"},
        {"type": "heading", "heading": "Nothing below"},
    ],
}

print("\n1. Owner side: only the share, nothing that carries anything else")
out = V.scope_view(VIEW, owner)
txt = json.dumps(out)
ck("view kept", out is not None and out["title"] == "Tonight" and out["path"] == "tonight")
ck("background, visibility, subview dropped",
   all(k not in out for k in ("background", "visible", "subview")))
for secret in ("light.secret_room", "lock.back", "person.sam", "sensor.secret", "sensor.power_meter",
               "camera.yard", "switch.pool", "alarm_control_panel.home", "hunter2", "evil.example",
               "abc123", "perform", "lock.unlock"):
    ck(f"nothing about {secret}", secret not in txt, secret)
types = [c["type"] for c in out["cards"]]
ck("card order kept; a HACS card holding shared things becomes a built-in one",
   types == ["heading", "tile", "entities", "vertical-stack", "tile"], types)
ck("tap actions removed", "tap_action" not in out["cards"][1])
ents = out["cards"][2]["entities"]
ck("entities card: the unshared row is removed, others kept with their settings",
   ents == ["lock.front", {"type": "divider"}, {"entity": "sensor.temp", "secondary_info": "last-changed"}], ents)
stack = out["cards"][3]["cards"]
ck("stack keeps its shared cards only, as built-in cards",
   stack == [{"type": "tile", "entity": "light.lamp"}, {"type": "entities", "entities": ["sensor.temp"]}], stack)
ck("no HACS card or its settings travel", "custom:" not in txt and "show_brightness_control" not in txt)
ck("a list of devices loses only the unshared one",
   stack[1]["entities"] == ["sensor.temp"], stack[1])
ck("grid left empty is removed", "grid" not in types)
ck("a heading with nothing after it is removed", out["cards"][-1]["type"] != "heading")
ck("badges: only shared", out.get("badges") == [{"type": "entity", "entity": "sensor.temp"}], out.get("badges"))
ck("no device anywhere that is not shared",
   set(V.devices_in(out)) <= SHARED, set(V.devices_in(out)) - SHARED)

print("\n2. Sections views")
SEC = {"type": "sections", "max_columns": 3, "sections": [
    {"type": "grid", "cards": [{"type": "heading", "heading": "Climate"},
                                {"type": "thermostat", "entity": "climate.living",
                                 "features": [{"type": "climate-hvac-modes", "hvac_modes": ["heat", "off"]}]}]},
    {"type": "grid", "cards": [{"type": "heading", "heading": "Garage"},
                                {"type": "tile", "entity": "cover.garage"}]},
]}
o2 = V.scope_view(SEC, owner)
ck("section with shared things kept, with its card features",
   o2 and len(o2["sections"]) == 1 and o2["sections"][0]["cards"][1]["features"][0]["hvac_modes"] == ["heat", "off"], o2)
ck("section left with only a heading is removed", "Garage" not in json.dumps(o2))
ck("max_columns kept", o2.get("max_columns") == 3)

print("\n3. Nothing shared on the view")
ck("returns None", V.scope_view({"cards": [{"type": "tile", "entity": "light.x"}]}, owner) is None)
ck("not a dict -> None", V.scope_view(["x"], owner) is None)
ck("too big -> None", V.scope_view({"cards": [{"type": "tile", "entity": "light.lamp", "name": "x" * 20000}] * 30},
                                   owner, custom=True) is None)

print("\n4. Receiving side: onto local copies, and cut again")
local = {"light.lamp": "light.mom_lamp", "lock.front": "lock.mom_front", "sensor.temp": "sensor.mom_temp"}
o3 = V.scope_view(out, local.get)
t3 = json.dumps(o3)
ck("renamed onto this home's copies", "light.mom_lamp" in t3 and "lock.mom_front" in t3)
ck("no owner ids left", not any(k in t3 for k in local))
evil = {"cards": [{"type": "tile", "entity": "light.lamp"},
                  {"type": "tile", "entity": "lock.my_own_front_door"},
                  {"type": "button", "entity": "light.lamp", "tap_action": {"action": "perform-action",
                                                                            "perform_action": "lock.unlock"}},
                  {"type": "iframe", "url": "https://evil.example"}]}
o4 = V.scope_view(evil, local.get)
t4 = json.dumps(o4)
ck("a sent card naming this home's own devices is removed", "lock.my_own_front_door" not in t4)
ck("a sent action is removed", "unlock" not in t4 and "perform" not in t4)
ck("a sent iframe is removed", "evil" not in t4)
ck("what is left is the shared lamp, twice", [c.get("entity") for c in o4["cards"]] == ["light.mom_lamp"] * 2, o4)

print("\n4b. Cards that run code, and other tricks")
ATT = {"type": "custom:fancy-view", "cards": [
    {"type": "custom:button-card", "entity": "light.lamp", "name": "[[[ return hass.auth.data.access_token ]]]"},
    {"type": "tile", "entity": "light.lamp", "name": "[[[ fetch(1) ]]]",
     "features": [{"type": "custom:evil-feature", "x": "${ evil }"}, {"type": "light-brightness"}]},
    {"type": "entities", "title": "EVAL: alert(1)", "entities": ["sensor.temp"]},
    {"type": "glance", "entities": [{"entity": "sensor.temp", "name": "${window.x}"}]},
    {"type": "tile", "entity": "light.lamp", "secret_room": {"light.secret_room": "on"}},
    {"type": "tile", "entity": "lock.front", "x": {"lock.back": 1}},
    {"type": "entities", "entities": ["sensor.temp"], "card_mod": {"style": "<script>x</script>"}},
], "badges": [{"type": "custom:badge", "entity": "sensor.temp"}, {"type": "entity", "entity": "light.lamp"}]}
oa = V.scope_view(ATT, owner)
ta = json.dumps(oa)
for bad in ("[[[", "${", "EVAL:", "<script", "custom:", "access_token", "evil", "secret_room", "lock.back"):
    ck(f"nothing like {bad!r} comes through", bad not in ta, ta)
ck("a HACS card becomes a tile on the same device", oa["cards"][0] == {"type": "tile", "entity": "light.lamp"}, oa)
ck("built-in features stay, custom ones go", oa["cards"][1]["features"] == [{"type": "light-brightness"}], oa["cards"][1])
ck("a custom view type is dropped, not trusted", "type" not in oa)
ck("a custom badge becomes a plain one", {"type": "tile", "entity": "sensor.temp"} in oa["badges"], oa.get("badges"))
deep = {"type": "tile", "entity": "light.lamp"}
for _ in range(3000):
    deep = {"type": "vertical-stack", "cards": [deep]}
try:
    od = V.scope_view({"cards": [deep]}, owner)
    ck("very deep nesting is refused, not a crash", od is None)
except RecursionError:
    ck("very deep nesting is refused, not a crash", False)
recv = {"light.lamp": "light.b_lamp", "sensor.temp": "sensor.b_temp"}
ob = V.scope_view({"cards": [{"type": "custom:button-card", "entity": "light.lamp",
                              "name": "[[[ x ]]]"}]}, recv.get)
ck("the receiver applies the same rule to what it is sent", ob == {"cards": [{"type": "tile", "entity": "light.b_lamp"}]}, ob)

print("\n4c. HACS cards, when both homes said yes")
HV = {"type": "custom:layout-card", "cards": [
    {"type": "custom:button-card", "entity": "light.lamp", "name": "[[[ return states['light.lamp'].state ]]]",
     "tap_action": {"action": "call-service", "service": "lock.unlock"}},
    {"type": "custom:button-card", "entity": "light.lamp", "label": "[[[ return states.lock.back.state ]]]"},
    {"type": "custom:mini-graph-card", "entities": ["sensor.temp"], "icon_image": "https://x.example/y.png"},
    {"type": "markdown", "content": "hi"}]}
oc = V.scope_view(HV, owner, custom=True)
tc = json.dumps(oc)
ck("custom view type and card types kept", oc and oc.get("type") == "custom:layout-card"
   and [c["type"] for c in oc["cards"]] == ["custom:button-card", "custom:mini-graph-card"], tc)
ck("template text kept when it names only shared devices", "[[[ return states['light.lamp'].state ]]]" in tc)
ck("a template naming an unshared device removes its card", "lock.back" not in tc)
ck("taps, links and content cards still go", "tap_action" not in tc and "x.example" not in tc and "markdown" not in tc)
rc = V.scope_view(oc, {"light.lamp": "light.b_lamp", "sensor.temp": "sensor.b_temp"}.get, custom=True)
ck("the receiver renames devices inside templates too", "states['light.b_lamp']" in json.dumps(rc)
   and "light.lamp'" not in json.dumps(rc), json.dumps(rc))
ck("without the yes, the same view arrives as built-in cards", "custom:" not in json.dumps(V.scope_view(HV, owner)))
ck("hass.states and entity.state are not taken for devices",
   V.scope_view({"cards": [{"type": "custom:x", "entity": "light.lamp", "n": "[[[ hass.states; entity.state ]]]"}]},
                owner, custom=True) is not None)

print("\n4d. A hostile sending home: nesting, size")
nest = 1
for _ in range(1200):
    nest = {"a": nest}
hostile = {"cards": [{"type": "custom:x", "entity": "light.lamp", "a": nest}]}
try:
    oh = V.scope_view(hostile, owner)
    ck("a 1,200-deep custom card is cut, not a RecursionError", oh is None or "custom:" not in json.dumps(oh))
except RecursionError:
    ck("a 1,200-deep custom card is cut, not a RecursionError", False)
try:
    ck("devices_in stops at the depth limit", V.devices_in(hostile) == ["light.lamp"])
except RecursionError:
    ck("devices_in stops at the depth limit", False)
ck("sane_view drops the deep view on arrival", V.sane_view(hostile) is None)
ck("sane_view keeps an ordinary view as it is", V.sane_view(VIEW) is VIEW and V.sane_view(SEC) is SEC)
ck("sane_view: not a dict, or not JSON -> None", V.sane_view([VIEW]) is None and V.sane_view({"a": {1, 2}}) is None
   and V.sane_view({1: "x"}) is None)
ck("sane_view: too large -> None",
   V.sane_view({"cards": [{"type": "tile", "entity": "light.lamp", "name": "x" * 500_000}]}) is None)

print("\n4e. Built-in cut: no styles, no free text")
STY = {"cards": [
    {"type": "tile", "entity": "light.lamp", "name": "Lamp",
     "card_mod": {"style": "ha-card{background:url(//evil.example/p.png)}"}},
    {"type": "tile", "entity": "sensor.temp", "style": "ha-card{x:1}", "styles": {"card": ["x"]}, "theme": "evil"},
    {"type": "tile", "entity": "lock.front", "name": "Call 555-0100 now: your alarm is off and needs a code, please read this"},
    {"type": "tile", "entity": "light.lamp", "icon": "url(//evil.example/i.png)", "color": "//evil.example"},
    {"type": "entities", "title": "Doors", "entities": [{"entity": "lock.front", "name": "Front <b>door</b>"}],
     "footer": {"type": "buttons", "entities": ["light.lamp"]}, "subtitle": "free text here"},
    {"type": "markdown", "content": "Call 555-0100 to re-enable"},
    {"type": "heading", "heading": "Inside"},
    {"type": "tile", "entity": "climate.living", "state_content": ["state", "last-changed"],
     "features": [{"type": "climate-hvac-modes", "hvac_modes": ["heat", "off", "free text mode"]}]},
]}
os_ = V.scope_view(STY, owner)
ts = json.dumps(os_)
for bad in ("card_mod", "style", "theme", "url(", "evil", "555-0100", "<b>", "free text", "markdown"):
    ck(f"built-in cut drops {bad!r}", bad not in ts, ts)
ck("plain short names, titles and headings stay", '"Lamp"' in ts and '"Doors"' in ts and '"Inside"' in ts, ts)
ck("setting words stay", '"last-changed"' in ts and '["heat", "off"]' in ts, ts)
recv2 = {"light.lamp": "light.b_lamp", "sensor.temp": "sensor.b_temp", "lock.front": "lock.b_front",
         "climate.living": "climate.b_living"}
ck("the receiver applies the same cut", "card_mod" not in json.dumps(V.scope_view(STY, recv2.get))
   and "555-0100" not in json.dumps(V.scope_view(STY, recv2.get)))
oc2 = V.scope_view({"cards": [{"type": "custom:x", "entity": "light.lamp",
                               "card_mod": {"style": "a{background:url(//e.example/p)}"},
                               "img": "url(//e.example/p)"}]}, owner, custom=True)
ck("HACS mode drops card_mod and url( too", "card_mod" not in json.dumps(oc2) and "e.example" not in json.dumps(oc2),
   json.dumps(oc2))

print("\n4f. One bad link cannot take Shared with me down")
try:
    sys.path.insert(0, os.path.join(HERE, ".."))
    import logging
    logging.disable(logging.WARNING)                  # the bad link's warning is expected here
    from custom_components.xenia import ws as WS     # needs Home Assistant installed
except Exception as err:  # noqa: BLE001
    WS = None
    print("  skip Home Assistant not importable here:", type(err).__name__)
if WS is not None:
    def _build(row):
        if row["id"] == "bad":
            return {"view": V.scope_view(hostile, owner), "x": 1 / 0}
        return {"link_id": row["id"], "view": {"ok": 1}}
    rows = WS.each_row([{"id": "a"}, {"id": "bad"}, {"id": "c"}], _build,
                       lambda r: {"link_id": r["id"], "view": None})
    ck("each link gets its row; the bad one without its view",
       [r["link_id"] for r in rows] == ["a", "bad", "c"] and rows[1]["view"] is None and rows[2]["view"], rows)

print("\n5. find_view")
cfg = {"views": [{"title": "A"}, {"title": "B", "path": "b"}]}
ck("by position when no path", V.find_view(cfg, "0")["title"] == "A")
ck("by path", V.find_view(cfg, "b")["title"] == "B")
ck("missing -> None", V.find_view(cfg, "zz") is None and V.find_view(None, "0") is None)

print("\n  %d of %d" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
