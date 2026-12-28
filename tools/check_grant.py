"""Checks for Xenia's pure logic: grant.py and dashboard.py. No Home Assistant needed.

    python tools/check_grant.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_" + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
D = _load("dashboard")
results = []


def ck(name, cond):
    results.append((name, bool(cond)))
    if not cond:
        print("FAIL", name)


def refused(fn, code):
    try:
        fn()
    except G.Refused as e:
        return e.code == code
    return False


def make(**kw):
    secret = G.new_secret()
    d = dict(id="s-1", label="Babysitter", kind="person",
             entities=[G.Scoped("light.porch", "control", "r1"), G.Scoped("sensor.temp", "view", "r2"),
                       G.Scoped("lock.front", "control", "r3"), G.Scoped("cover.blind", "view", None)],
             secret_sha256=G.hash_secret(secret), created=1000.0, valid_from=1000.0, until=5000.0)
    d.update(kw)
    return G.Share(**d), secret


# ---- secrets and links
s, sec = make()
ck("secret is long", len(sec) >= 43)
ck("two secrets differ", G.new_secret() != G.new_secret())
ck("hash is not the secret", G.hash_secret(sec) != sec and len(G.hash_secret(sec)) == 64)
link = G.make_link("https://home.example.org/", "s-1", sec)
ck("link puts secret in fragment", link == "https://home.example.org/scifx-share/s-1#k=" + sec)
ck("parse round trip", G.parse_link(link) == ("https://home.example.org", "s-1", sec))
for bad in ("", "https://x/scifx-share/s-1", "ftp://x/scifx-share/s-1#k=a", "https://x/other/s-1#k=a",
            "https://x/scifx-share/#k=a", "https://x/scifx-share/s-1#k="):
    try:
        G.parse_link(bad)
        ck("parse refuses %r" % bad, False)
    except ValueError:
        ck("parse refuses %r" % bad, True)

# ---- opening
ck("right secret opens", G.judge_open(s, sec, 2000) is s)
ck("wrong secret refused", refused(lambda: G.judge_open(s, "nope", 2000), "bad_secret"))
ck("no secret refused", refused(lambda: G.judge_open(s, None, 2000), "bad_secret"))
ck("unknown share refused same way", refused(lambda: G.judge_open(None, sec, 2000), "unknown"))
def _caught(fn):
    try:
        fn()
    except G.Refused as e:
        return e


e1, e2 = _caught(lambda: G.judge_open(None, sec, 2000)), _caught(lambda: G.judge_open(s, "nope", 2000))
ck("unknown and wrong secret look identical", (e1.http, e1.say) == (e2.http, e2.say))
ck("before window refused", refused(lambda: G.judge_open(s, sec, 999), "not_yet"))
ck("at until refused", refused(lambda: G.judge_open(s, sec, 5000), "expired"))
ck("expired is 410", (lambda: (G.judge_open(s, sec, 6000)))
   and refused(lambda: G.judge_open(s, sec, 6000), "expired"))
s2, sec2 = make(until=None)
ck("no end stays open", G.judge_open(s2, sec2, 10 ** 10) is s2)
s3, sec3 = make(max_uses=2, uses=2)
ck("used up refused", refused(lambda: G.judge_open(s3, sec3, 2000), "used_up"))
s4, sec4 = make(revoked=1500.0)
ck("revoked refused", refused(lambda: G.judge_open(s4, sec4, 2000), "revoked"))
ck("revoked wins over expiry", s4.status(9999) == "revoked")

# ---- actions
ck("toggle light allowed", G.judge_action(s, "light.porch", "toggle") ==
   ("light", "toggle", {"entity_id": "light.porch"}))
ck("brightness passes", G.judge_action(s, "light.porch", "turn_on", {"brightness_pct": 40})[2] ==
   {"brightness_pct": 40, "entity_id": "light.porch"})
ck("extra data dropped", G.judge_action(s, "light.porch", "turn_on",
                                        {"brightness_pct": 40, "entity_id": "lock.front", "x": 1})[2]
   == {"brightness_pct": 40, "entity_id": "light.porch"})
ck("entity_id cannot be overridden by data",
   G.judge_action(s, "light.porch", "toggle", {"entity_id": "lock.front"})[2]["entity_id"] == "light.porch")
ck("nested data refused", refused(lambda: G.judge_action(s, "light.porch", "turn_on",
                                                         {"brightness_pct": {"a": 1}}), "bad_action"))
ck("bool data refused", refused(lambda: G.judge_action(s, "light.porch", "turn_on",
                                                       {"brightness_pct": True}), "bad_action"))
ck("view only refused", refused(lambda: G.judge_action(s, "sensor.temp", "toggle"), "view_only"))
ck("out of scope refused", refused(lambda: G.judge_action(s, "light.kitchen", "toggle"), "out_of_scope"))
ck("unknown action refused", refused(lambda: G.judge_action(s, "light.porch", "delete"), "bad_action"))
ck("service name not accepted as action", refused(lambda: G.judge_action(s, "lock.front", "unlock_all"),
                                                  "bad_action"))
ck("lock unlock maps", G.judge_action(s, "lock.front", "unlock")[:2] == ("lock", "unlock"))
ck("lock is sensitive", "lock" in G.SENSITIVE_DOMAINS and "cover" in G.SENSITIVE_DOMAINS)
ck("view gives no actions", G.actions_for("light.porch", "view") == [])
ck("control lists actions", G.actions_for("light.porch", "control") == ["toggle", "turn_off", "turn_on"])
ck("sensor control has no actions", G.actions_for("sensor.temp", "control") == [])
ck("no script.* free service", all(v[0] in ("turn_on",) for v in G.ACTIONS["script"].values()))

# ---- projection
p = G.project_state("camera.door", "idle", {"friendly_name": "Door cam", "entity_picture": "/api/x?token=abc",
                                            "access_token": "abc", "latitude": 1, "longitude": 2,
                                            "user_id": "u", "brightness": 10}, "t", "view", None, "k1")
ck("token never projected", "entity_picture" not in p["attributes"] and "access_token" not in p["attributes"])
ck("location never projected", "latitude" not in p["attributes"] and "longitude" not in p["attributes"])
ck("user id never projected", "user_id" not in p["attributes"])
ck("safe attr kept", p["attributes"]["brightness"] == 10)
ck("projection keys fixed", set(p) == {"entity_id", "key", "domain", "state", "attributes",
                                      "last_changed", "access", "actions"})
ck("missing state is unavailable", G.project_state("x.y", None, None, None, "view")["state"] == "unavailable")
ck("label overrides name", G.project_state("x.y", "1", {"friendly_name": "a"}, None, "view", "B")
   ["attributes"]["friendly_name"] == "B")

# ---- stable keys
k1 = G.stable_key("s-1", G.Scoped("light.a", "view", "reg1"))
k2 = G.stable_key("s-1", G.Scoped("light.renamed", "view", "reg1"))
ck("key survives rename", k1 == k2)
ck("key differs per share", k1 != G.stable_key("s-2", G.Scoped("light.a", "view", "reg1")))
ck("key reveals nothing", "reg1" not in k1 and "light" not in k1)

# ---- limiter
L = G.AttemptLimiter(limit=3, window=60)
for i in range(3):
    L.miss("1.2.3.4", 100 + i)
ck("limiter blocks after limit", L.blocked("1.2.3.4", 105))
ck("limiter per address", not L.blocked("5.6.7.8", 105))
ck("limiter forgives after window", not L.blocked("1.2.3.4", 200))

# ---- signing
try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    s5, _ = make()
    s5.signature = G.sign(k, s5)
    ck("signature verifies", G.verify(k.public_key(), s5))
    s5.uses = 9
    s5.last_used = 123.0
    ck("use counting keeps signature", G.verify(k.public_key(), s5))
    s5.entities[1].access = "control"
    ck("widening access breaks signature", not G.verify(k.public_key(), s5))
    s5.entities[1].access = "view"
    s5.until = 10 ** 10
    ck("extending window breaks signature", not G.verify(k.public_key(), s5))
    ck("other key fails", not G.verify(Ed25519PrivateKey.generate().public_key(), s5))
except ImportError:
    ck("cryptography available for signing checks", False)

# ---- round trip
s6, _ = make()
ck("dict round trip", G.Share.from_dict(s6.to_dict()) == s6)
ck("unknown fields ignored", G.Share.from_dict({**s6.to_dict(), "future": 1}) == s6)

# ---- dashboard
view = {"title": "Home", "path": "home", "badges": ["person.sam"], "cards": [
    {"type": "tile", "entity": "light.porch", "name": "Porch"},
    {"type": "entities", "title": "Climate", "entities": ["sensor.temp", {"entity": "climate.hall"},
                                                          {"type": "divider"}]},
    {"type": "vertical-stack", "title": "Doors", "cards": [
        {"type": "glance", "entities": ["lock.front", "binary_sensor.door"]},
        {"type": "button", "entity": "scene.movie"}]},
    {"type": "markdown", "content": "secret wifi password"},
    {"type": "custom:mushroom-light-card", "entity": "light.desk"},
    {"type": "conditional", "card": {"type": "thermostat", "entity": "climate.hall"}},
]}
cards, skipped = D.view_cards(view)
types = [c["type"] for c in cards]
ck("badge first", cards[0]["entities"] == ["person.sam"])
ck("tile kept", {"type": "tile", "title": "Porch", "entities": ["light.porch"]} in cards)
ck("entities card keeps order, drops divider", any(c["entities"] == ["sensor.temp", "climate.hall"]
                                                   for c in cards))
ck("stack title becomes heading", {"type": "heading", "title": "Doors", "entities": []} in cards)
ck("glance kept", any(c["type"] == "glance" and c["entities"] == ["lock.front", "binary_sensor.door"]
                      for c in cards))
ck("button kept", any(c["type"] == "button" and c["entities"] == ["scene.movie"] for c in cards))
ck("markdown skipped", "markdown" in skipped and not any("wifi" in str(c) for c in cards))
ck("custom card with entity kept as tile", any(c["entities"] == ["light.desk"] for c in cards))
ck("conditional inner card kept", any(c["type"] == "thermostat" for c in cards))
sec_view = {"sections": [{"cards": [{"type": "heading", "heading": "Kitchen"},
                                    {"type": "tile", "entity": "light.k"}]}]}
c2, _ = D.view_cards(sec_view)
ck("sections layout read", c2 == [{"type": "heading", "title": "Kitchen", "entities": []},
                                  {"type": "tile", "title": None, "entities": ["light.k"]}])
ents = D.entities_in(cards)
ck("entities unique in order", ents[:3] == ["person.sam", "light.porch", "sensor.temp"]
   and len(ents) == len(set(ents)))
r = D.restrict(cards, {"light.porch", "lock.front"})
ck("restrict drops others", set(D.entities_in(r)) == {"light.porch", "lock.front"})
ck("restrict keeps heading before content", [c["type"] for c in r] == ["tile", "heading", "glance"])
ck("restrict drops trailing heading", D.restrict([{"type": "heading", "title": "x", "entities": []}],
                                                  set()) == [])
vs = D.views({"views": [view, {"cards": []}]})
ck("views listed with titles", [v["title"] for v in vs] == ["Home", "View 2"] and vs[0]["path"] == "home")
ck("default layout one tile each", D.default_layout(["a.b", "c.d"]) ==
   [{"type": "tile", "title": None, "entities": ["a.b"]}, {"type": "tile", "title": None, "entities": ["c.d"]}])


# ------------------------------------------------------------------ people, codes, sessions
import json as _json


def mk(auth=False):
    return G.Share(id="s-test03", label="Sitter", kind=G.KIND_ANY,
                   entities=[G.Scoped("lock.front", "control")], secret_sha256=G.hash_secret("k"),
                   created=1000.0, auth=auth)


plain = mk()
body = _json.loads(plain.signed_part())
ck("a share without people signs no people", "auth" not in body and "people" not in body)
ck("kind any is a known kind", G.KIND_ANY in G.KINDS)
sh = mk(auth=True)
before = sh.signed_part()
sam = G.add_person(sh, "  Sam  ", t=1000.0)
ck("person name trimmed", sam.name == "Sam")
ck("generated code is 8 digits", len(sam.code) == 8 and sam.code.isdigit())
ck("code stored as hash too", sam.code_sha256 == G.hash_code(sh.id, sam.code))
ck("adding a person changes what is signed", sh.signed_part() != before)
ck("signed part carries auth", _json.loads(sh.signed_part())["auth"] is True)
own = G.add_person(sh, "Ann", "12-34 ab")
ck("own code normalized", own.code == "1234ab")
try:
    G.add_person(sh, "Copy", "1234AB")
    ck("duplicate code refused", False)
except ValueError:
    ck("duplicate code refused", True)
for bad in ("12", "1234", "12345", "x" * 40):
    try:
        G.add_person(sh, "Bad", bad)
        ck("code length enforced " + str(len(bad)), False)
    except ValueError:
        ck("code length enforced " + str(len(bad)), True)
try:
    G.add_person(sh, "   ")
    ck("empty name refused", False)
except ValueError:
    ck("empty name refused", True)
ck("hash is per share", G.hash_code("s-a", "1234") != G.hash_code("s-b", "1234"))

ck("auth share without session -> sign_in", refused(lambda: G.judge_session(sh, None), "sign_in"))
ck("auth share with junk session -> sign_in", refused(lambda: G.judge_session(sh, "junk"), "sign_in"))
ck("plain share needs no session", G.judge_session(plain, None) is None)
ck("wrong code -> bad_code", refused(lambda: G.sign_in(sh, "00000000x"), "bad_code"))
ck("empty code -> bad_code", refused(lambda: G.sign_in(sh, ""), "bad_code"))
tok, who = G.sign_in(sh, sam.code[:4] + " " + sam.code[4:], t=2000.0)
ck("sign in with spaced code works", who.id == sam.id and tok)
ck("session stored hashed, not raw", tok not in _json.dumps(sh.to_dict()))
ck("session judged to the person", G.judge_session(sh, tok).name == "Sam")
ck("whoami finds the person", G.whoami(sh, tok).name == "Sam")
ck("whoami on junk is None", G.whoami(sh, "junk") is None)
tok2, _ = G.sign_in(sh, "1234ab")
ck("second person signs in separately", G.judge_session(sh, tok2).name == "Ann")
sig_before_session = sh.signed_part()
G.sign_in(sh, "1234ab")
ck("signing in does not change what is signed", sh.signed_part() == sig_before_session)

G.remove_person(sh, sam.id, t=3000.0)
ck("removed person -> signed_out", refused(lambda: G.judge_session(sh, tok), "signed_out"))
ck("removed person is nobody to hello", G.whoami(sh, tok) is None)
ck("removed person cannot sign in again", refused(lambda: G.sign_in(sh, sam.code), "bad_code"))
ck("others still signed in", G.judge_session(sh, tok2).name == "Ann")
ck("removing twice is harmless", G.remove_person(sh, sam.id).removed == 3000.0)
reuse = G.add_person(sh, "New Sam", sam.code)
ck("a removed person's code can be given again", reuse.code == sam.code)
# A session whose person record is marked removed while the session was kept:
ghost = mk(auth=True)
gp = G.add_person(ghost, "Ghost", "555555")
gt, _ = G.sign_in(ghost, "555555")
gp.removed = 1.0
ck("session of removed person -> signed_out", refused(lambda: G.judge_session(ghost, gt), "signed_out"))
ck("sign out ends the session", G.sign_out(sh, tok2) and refused(lambda: G.judge_session(sh, tok2), "sign_in"))
ck("sign out twice is harmless", G.sign_out(sh, tok2) is False)

rt = G.Share.from_dict(_json.loads(_json.dumps(sh.to_dict())))
ck("people survive save and load", [p.name for p in rt.people] == [p.name for p in sh.people])
ck("signed part survives save and load", rt.signed_part() == sh.signed_part())

cap = mk(auth=True)
G.add_person(cap, "Many", "777777")
for i in range(G.MAX_SESSIONS + 5):
    G.sign_in(cap, "777777", t=float(i))
ck("sessions capped per person", len(cap.sessions) == G.MAX_SESSIONS_PER_PERSON)
for code in ("sign_in", "bad_code", "signed_out"):
    ck("plain words for " + code, G.Refused(code).say and "Not allowed" not in G.Refused(code).say)

# ---------------------------------------------------------------- public and limits
plain2 = mk()
ck("no limits: nothing about limits is signed", "limits" not in _json.loads(plain2.signed_part())
   and "public" not in _json.loads(plain2.signed_part()))
ck("clean limits drops unknown and empty", G.clean_limits({"every": 0, "watchers": None, "x": 5,
                                                           "quiet": False}) == {})
ck("clean limits keeps good values", G.clean_limits({"every": 30, "watchers": 10, "per_minute": 20,
                                                     "quiet": True}) ==
   {"every": 30, "watchers": 10, "per_minute": 20, "quiet": True})
for bad in ({"every": 7}, {"watchers": -1}, {"watchers": G.MAX_WATCHERS + 1}, {"per_minute": 2},
            {"every": "soon"}, {"watchers": True}):
    try:
        G.clean_limits(bad)
        ck("refuses " + str(bad), False)
    except ValueError as e:
        ck("refuses " + str(bad) + " with a sentence", str(e).endswith("."))
lim = mk()
lim.limits = {"every": 30}
ck("limits are signed", _json.loads(lim.signed_part())["limits"] == {"every": 30})
ck("changing a limit changes what is signed", lim.signed_part() != plain2.signed_part())
pub = mk(auth=True)
G.make_public(pub)
ck("public: every device see-only", all(e.access == G.ACCESS_VIEW for e in pub.entities))
ck("public: sign-in off", pub.auth is False)
ck("public: default limits", pub.limit_dict() == G.PUBLIC_LIMITS)
ck("public: owner limits win", (lambda x: (G.make_public(x, {"every": 5}), x.limits["every"])[1])(mk()) == 5)
ck("public is signed", _json.loads(pub.signed_part())["public"] is True)
pub.entities[0].access = G.ACCESS_CONTROL
ck("public refuses control even if stored", refused(lambda: G.judge_action(pub, "lock.front", "unlock"),
                                                    "view_only"))
try:
    G.check_public(pub)
    ck("check_public catches control", False)
except ValueError:
    ck("check_public catches control", True)
rtp = G.Share.from_dict(_json.loads(_json.dumps(pub.to_dict())))
ck("public and limits survive save and load", rtp.signed_part() == pub.signed_part())
rl = G.RateLimiter()
hits = [rl.allow("s", "1.2.3.4", 5, t=100.0 + i) for i in range(7)]
ck("rate: 5 per minute allowed, 6th refused", hits == [True] * 5 + [False] * 2)
ck("rate: other address unaffected", rl.allow("s", "5.6.7.8", 5, t=106.0))
ck("rate: other share unaffected", rl.allow("t", "1.2.3.4", 5, t=106.0))
ck("rate: after a minute allowed again", rl.allow("s", "1.2.3.4", 5, t=161.0))
ck("rate: no limit means always", all(rl.allow("s", "9.9.9.9", None) for _ in range(1000)))
for code in ("slow_down", "full"):
    ck("plain words for " + code, "Not allowed" not in G.Refused(code).say)

# ------------------------------------------------------------------ devices like Home Assistant's, history
def mk4():
    return G.Share(id="s-test04", label="Office", kind=G.KIND_ANY, secret_sha256=G.hash_secret("k"),
                   created=1000.0, entities=[G.Scoped("light.strip", "control"), G.Scoped("lock.side", "control"),
                                             G.Scoped("climate.office", "control"), G.Scoped("sensor.t", "view")])


s4 = mk4()
_, svc, data = G.judge_action(s4, "light.strip", "turn_on", {"hs_color": [120, 80], "brightness_pct": 40})
ck("light: colour passes", svc == "turn_on" and data["hs_color"] == [120, 80] and data["brightness_pct"] == 40)
ck("light: white in kelvin passes", G.judge_action(s4, "light.strip", "turn_on", {"color_temp_kelvin": 3000})[2]
   ["color_temp_kelvin"] == 3000)
ck("light: a colour must be 2 or 3 numbers", refused(lambda: G.judge_action(s4, "light.strip", "turn_on",
                                                                            {"rgb_color": [1, 2, 3, 4]}), "bad_action")
   and refused(lambda: G.judge_action(s4, "light.strip", "turn_on", {"rgb_color": ["a", 2, 3]}), "bad_action")
   and refused(lambda: G.judge_action(s4, "light.strip", "turn_on", {"rgb_color": [True, 2, 3]}), "bad_action"))
ck("light: a list only for colours", refused(lambda: G.judge_action(s4, "light.strip", "turn_on",
                                                                    {"brightness_pct": [1, 2]}), "bad_action"))
ck("light: effects and the rest still dropped", "effect" not in
   G.judge_action(s4, "light.strip", "turn_on", {"effect": "disco", "entity_id": "light.other"})[2]
   and G.judge_action(s4, "light.strip", "turn_on", {"entity_id": "light.other"})[2]["entity_id"] == "light.strip")
ck("lock: a code passes to the lock", G.judge_action(s4, "lock.side", "open", {"code": "1234"})[2]["code"] == "1234")
for act, key, val in (("set_temperature", "target_temp_low", 19), ("set_preset_mode", "preset_mode", "eco"),
                      ("set_fan_mode", "fan_mode", "low"), ("set_swing_mode", "swing_mode", "vertical"),
                      ("set_humidity", "humidity", 45)):
    ck(f"thermostat: {act}", G.judge_action(s4, "climate.office", act, {key: val})[2][key] == val)
ck("thermostat: on and off", G.judge_action(s4, "climate.office", "turn_off")[1] == "turn_off")
ck("new readings are safe to send", {"supported_features", "fan_modes", "swing_mode"} <= G.SAFE_ATTRS)
_wx = {"temperature": 4.0, "temperature_unit": "°C", "humidity": 88, "pressure": 998.0, "pressure_unit": "hPa",
       "wind_speed": 31.0, "wind_speed_unit": "km/h", "wind_bearing": 250, "cloud_coverage": 90,
       "latitude": 44.2, "longitude": -76.9, "attribution": "x"}
_pw = G.project_state("weather.home", "rainy", _wx, None, "view")["attributes"]
ck("weather: its measurements and units pass", {"pressure", "wind_speed", "wind_bearing", "cloud_coverage",
                                                "temperature_unit", "humidity"} <= set(_pw))
ck("weather: never where it is", not {"latitude", "longitude"} & set(_pw))
ck("weather fields only on weather", "pressure" not in G.project_state("sensor.x", "1", _wx, None, "view")["attributes"])
ck("the sun's position stays private", not {"elevation", "azimuth"} & set(
    G.project_state("sun.sun", "above_horizon", {"elevation": 30, "azimuth": 120}, None, "view")["attributes"]))

ck("history: none by default, and not signed", s4.history == {} and "history" not in _json.loads(s4.signed_part()))
ck("history: refused when none", refused(lambda: G.judge_history(s4, None, None, None, t=10_000.0), "no_history"))
ck("history: hours must be a choice", (lambda: (G.clean_history({"hours": 24}) == {"hours": 24}))())
for bad in ({"hours": 5}, {"hours": True}, {"from": 10}, {"from": 20, "to": 10}, {"from": 0, "to": 400 * 86400},
            {"from": "x", "to": 5}, "24"):
    try:
        G.clean_history(bad)
        ck(f"history: refuses {bad}", False)
    except ValueError:
        ck(f"history: refuses {bad}", True)
ck("history: empty means none", G.clean_history({}) == {} and G.clean_history(None) == {})
s4.history = {"hours": 24}
before4 = s4.signed_part()
ck("history: signed when set", _json.loads(before4)["history"] == {"hours": 24})
T = 1_000_000.0
st_, en_, cut = G.judge_history(s4, "sensor.t", None, None, t=T)
ck("history: rolling window ends now", (st_, en_, cut) == (T - 86400, T, False))
st_, en_, cut = G.judge_history(s4, "sensor.t", T - 999999, T + 5000, t=T)
ck("history: asked too far back or ahead is cut to the window", (st_, en_, cut) == (T - 86400, T, True))
ck("history: a device not in the share is refused",
   refused(lambda: G.judge_history(s4, "sensor.other", None, None, t=T), "out_of_scope"))
ck("history: a period wholly outside is refused",
   refused(lambda: G.judge_history(s4, None, T - 900000, T - 800000, t=T), "history_window"))
s4.history = {"from": T - 30 * 86400, "to": T - 10 * 86400}
st_, en_, cut = G.judge_history(s4, None, None, None, t=T)
ck("history: a fixed period, read at most 7 days at a time", (en_, en_ - st_, cut) == (T - 10 * 86400, 7 * 86400, True))
ck("history: a fixed period never shows after its end",
   refused(lambda: G.judge_history(s4, None, T - 5 * 86400, T, t=T), "history_window"))
s4.history = {"from": T - 3600, "to": T + 3600}
ck("history: a period not over yet stops at now", G.judge_history(s4, None, None, None, t=T)[1] == T)
rt4 = G.Share.from_dict(_json.loads(_json.dumps(s4.to_dict())))
ck("history survives save and load", rt4.history == s4.history and rt4.signed_part() == s4.signed_part())

# ------------------------------------------------------------------ a device renamed, passes, addresses
s5 = mk4()
ck("a device whose name now belongs to another is out of the share",
   refused(lambda: G.judge_action(s5, "lock.side", "unlock", bound={"light.strip"}), "out_of_scope"))
s5.entities[1].reg_id = "reg-lock"
ck("still_bound: registry id must match", G.still_bound(s5, lambda e: "other" if e == "lock.side" else None)
   == {"light.strip", "climate.office", "sensor.t"})
ck("still_bound: the same registry id stays", "lock.side" in G.still_bound(s5, lambda e: "reg-lock"))
ck("history refused for a device no longer bound",
   (lambda: (setattr(s5, "history", {"hours": 24}),
             refused(lambda: G.judge_history(s5, "lock.side", None, None, t=T, bound=set()), "out_of_scope"))[1])())
ck("history refuses NaN", refused(lambda: G.judge_history(s5, None, float("nan"), None, t=T), "history_window"))

old = mk4()
body5 = _json.loads(old.signed_part())
ck("the entity id is signed too", body5["v"] == "scifx/share/1" and ["", "lock.side", "control"] in body5["entities"])
b_before = old.signed_part()
old.entities[1].entity_id = "lock.front"
ck("re-pointing a device changes what is signed", old.signed_part() != b_before)

pz = mk4()
G.judge_pass(pz, None)
ck("no pass needed when opens are not counted", True)
pz.max_uses = 3
ck("a counted share needs a pass", refused(lambda: G.judge_pass(pz, None), "open_first")
   and refused(lambda: G.judge_pass(pz, "made-up"), "open_first"))
tok = G.issue_pass(pz, t=5.0)
G.judge_pass(pz, tok, t=6.0)
ck("a pass from a counted open works", pz.passes[G.hash_session(tok)]["last"] == 6.0)
ck("passes are stored hashed", tok not in _json.dumps(pz.to_dict()))
ck("passes are not signed", "passes" not in _json.loads(pz.signed_part()))

ck("IPv6 counted by /64", G.who_key("2001:db8:1:2:aaaa::1") == G.who_key("2001:db8:1:2:bbbb::9") == "2001:db8:1:2::/64")
ck("IPv4 as is", G.who_key("192.0.2.7") == "192.0.2.7" and G.who_key("::ffff:192.0.2.7") == "192.0.2.7")
al = G.AttemptLimiter()
for i in range(1000):
    al.blocked("10.0.%d.%d" % (i // 250, i % 250))
ck("limiter keeps nothing for addresses that never missed", len(al.misses) == 0)

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
k = Ed25519PrivateKey.generate()
pubhex = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
HK = "ab" * 32
pr = G.hello_proof(k, "s-1", "n0nce-n0nce-n0nce", "chal-chal-chal-chal", HK)
ck("hello proof checks with the pinned key", G.check_hello_proof(pubhex, "s-1", "n0nce-n0nce-n0nce", "chal-chal-chal-chal", HK, pr))
ck("and fails for another nonce, challenge, share, home or key",
   not G.check_hello_proof(pubhex, "s-1", "other-other-other", "chal-chal-chal-chal", HK, pr)
   and not G.check_hello_proof(pubhex, "s-1", "n0nce-n0nce-n0nce", "chal-other-other", HK, pr)
   and not G.check_hello_proof(pubhex, "s-2", "n0nce-n0nce-n0nce", "chal-chal-chal-chal", HK, pr)
   and not G.check_hello_proof(pubhex, "s-1", "n0nce-n0nce-n0nce", "chal-chal-chal-chal", "cd" * 32, pr)
   and not G.check_hello_proof(Ed25519PrivateKey.generate().public_key().public_bytes(
       serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(), "s-1", "n0nce-n0nce-n0nce",
       "chal-chal-chal-chal", HK, pr)
   and not G.check_hello_proof(pubhex, "s-1", "n0nce-n0nce-n0nce", "chal-chal-chal-chal", HK, None))

for good in ("https://x.ui.nabu.casa/scifx-share/s-1#k=a", "http://192.168.1.50:8123/scifx-share/s-1#k=a",
             "http://127.0.0.1:18123/scifx-share/s-1#k=a", "http://homeassistant.local:8123/scifx-share/s-1#k=a",
             "http://homeassistant:8123/scifx-share/s-1#k=a"):
    ck(f"link accepted: {good[:30]}", G.parse_link(good)[1] == "s-1")
for bad in ("http://my.example.com/scifx-share/s-1#k=a", "http://8.8.8.8/scifx-share/s-1#k=a"):
    try:
        G.parse_link(bad)
        ck(f"plain http outside home refused: {bad[:28]}", False)
    except ValueError as e:
        ck(f"plain http outside home refused: {bad[:28]}", "https" in str(e))

# ---------------------------------------------------------------- scoping
from datetime import datetime as _DT
from zoneinfo import ZoneInfo as _Z

def _share3(**kw):
    kw.setdefault("entities", [])
    s = G.Share(id="s-step3", label="t", kind="any", secret_sha256="0" * 64, created=0.0, **kw)
    return s

th = G.Scoped("climate.heat", "control", clamp=G.clean_clamp("climate.heat", {"temperature": [19, 23]}))
s3 = _share3(entities=[th])
ck("clamp: 21 passes", G.judge_action(s3, "climate.heat", "set_temperature", {"temperature": 21})[2]["temperature"] == 21)
ck("clamp: 27 refused", refused(lambda: G.judge_action(s3, "climate.heat", "set_temperature", {"temperature": 27}), "clamped"))
ck("clamp: 18.5 refused", refused(lambda: G.judge_action(s3, "climate.heat", "set_temperature", {"temperature": 18.5}), "clamped"))
ck("clamp: a string can't slip past", refused(lambda: G.judge_action(s3, "climate.heat", "set_temperature", {"temperature": "27"}), "bad_action"))
ck("clamp: holds the heat/cool targets too", refused(lambda: G.judge_action(
    s3, "climate.heat", "set_temperature", {"target_temp_low": 15, "target_temp_high": 22}), "clamped"))
try:
    G.judge_action(s3, "climate.heat", "set_temperature", {"temperature": 30})
except G.Refused as e:
    ck("clamp: the refusal says the range", "19" in e.say and "23" in e.say and e.extra.get("range") == [19, 23])
for bad in ({"temperature": [23, 19]}, {"brightness_pct": [1, 2]}, {"temperature": [1]}, {"temperature": ["a", 3]}):
    try:
        G.clean_clamp("climate.heat", bad)
        ck(f"clamp refused: {bad}", False)
    except ValueError:
        ck(f"clamp refused: {bad}", True)
p3 = G.project_for(s3, th, "heat", {"min_temp": 7, "max_temp": 35, "temperature": 20}, None)
ck("clamp narrows min/max for the holder's slider", p3["attributes"]["min_temp"] == 19 and p3["attributes"]["max_temp"] == 23)
plain = _share3(entities=[G.Scoped("climate.heat", "control")])
before = plain.signed_part()
ck("an entity without a limit signs no clamp", b'"clamp"' not in before)
ck("a clamp is signed", b'"clamp"' in s3.signed_part())

win = G.clean_windows([{"days": ["mon", "tue", "wed", "thu", "fri"], "from": "12:00", "to": "13:00"}])
z = _Z("Europe/Berlin")
ck("window: Wed 12:30 inside", G.in_windows(win, _DT(2026, 10, 28, 12, 30, tzinfo=z)))
ck("window: Wed 13:00 outside", not G.in_windows(win, _DT(2026, 10, 28, 13, 0, tzinfo=z)))
ck("window: Sat 12:30 outside", not G.in_windows(win, _DT(2026, 10, 31, 12, 30, tzinfo=z)))
night = G.clean_windows([{"days": ["fri"], "from": "22:00", "to": "06:00"}])
ck("overnight window: Sat 03:00 belongs to Friday's night", G.in_windows(night, _DT(2026, 10, 31, 3, 0, tzinfo=z)))
ck("overnight window: Fri 21:00 outside", not G.in_windows(night, _DT(2026, 10, 30, 21, 0, tzinfo=z)))
ck("next opening after Fri 14:00 is Mon 12:00",
   G.next_opening(win, _DT(2026, 10, 30, 14, 0, tzinfo=z)) == _DT(2026, 11, 2, 12, 0, tzinfo=z))
walker = G.Person(id="p1", name="Walker", code_sha256="x", windows=win)
t_out = _DT(2026, 10, 28, 9, 0, tzinfo=z).timestamp()
try:
    G.judge_windows(walker, t_out, "Europe/Berlin")
    ck("outside the window refused", False)
except G.Refused as e:
    ck("outside the window refused, saying when it opens", e.code == "outside_window"
       and "today at 12:00" in e.say and e.extra.get("opens_at"))
G.judge_windows(walker, _DT(2026, 10, 28, 12, 10, tzinfo=z).timestamp(), "Europe/Berlin")
ck("inside the window: no refusal", True)
for bad in ([{"days": ["xyz"], "from": "1:00", "to": "2:00"}], [{"from": "25:00", "to": "2:00"}], [{"from": "10:00", "to": "10:00"}]):
    try:
        G.clean_windows(bad)
        ck(f"window refused: {bad}", False)
    except ValueError:
        ck(f"window refused: {bad}", True)

valve = G.Scoped("valve.main", "control")
leak = _share3(entities=[valve], opens_on=G.clean_opens_on({"entity_id": "binary_sensor.wet", "state": "on"}, "Basement floor"))
ck("opens_on: refused while dry", refused(lambda: G.judge_action(leak, "valve.main", "close", cond="off"), "not_open_now"))
ck("opens_on: refused when the sensor is gone", refused(lambda: G.judge_action(leak, "valve.main", "close", cond=None), "not_open_now"))
ck("opens_on: allowed while wet", G.judge_action(leak, "valve.main", "close", cond="on")[1] == "close_valve")

lockc = G.Scoped("lock.front", "control", confirm=True)
sc = _share3(entities=[lockc], auth=True)
pp = G.add_person(sc, "Sitter", "432198")
ck("code again: refused without it", refused(lambda: G.judge_action(sc, "lock.front", "unlock", person=pp), "confirm"))
ck("code again: refused with another code", refused(lambda: G.judge_action(sc, "lock.front", "unlock", person=pp, confirm="111111"), "confirm"))
ck("code again: allowed with the person's own code", G.judge_action(sc, "lock.front", "unlock", person=pp, confirm="4321 98")[1] == "unlock")
try:
    G.check_scoping(_share3(entities=[lockc]))
    ck("code again needs sign-in", False)
except ValueError:
    ck("code again needs sign-in", True)

jordan = G.Scoped("device_tracker.jordan", "view")
zs = _share3(entities=[jordan], presence="zone")
pz = G.project_for(zs, jordan, "not_home", {"friendly_name": "Jordan", "latitude": 1, "longitude": 2, "source_type": "gps"}, "2026-10-28T10:00:00")
ck("zone-only: away, a name, nothing else", pz["state"] == "away" and pz["attributes"] == {"friendly_name": "Jordan"}
   and pz["last_changed"] is None)
ck("zone-only: a named zone stays a name", G.project_for(zs, jordan, "Work", {}, None)["state"] == "Work")
ck("zone-only: no history", refused(lambda: G.judge_history(zs, "device_tracker.jordan", None, None), "presence"))
for bad in (dict(entities=[G.Scoped("lock.x", "view")], presence="zone"),
            dict(entities=[G.Scoped("device_tracker.m", "control")], presence="zone")):
    try:
        G.check_scoping(_share3(**bad))
        ck("zone-only refused: " + bad["entities"][0].entity_id, False)
    except ValueError:
        ck("zone-only refused: " + bad["entities"][0].entity_id, True)

pts = [{"t": 0, "s": "10"}, {"t": 1800, "s": "20"}, {"t": 3600, "s": "x"}, {"t": 5400, "s": "40"}]
b = G.buckets(pts, 0, 7200)
ck("stats: time-weighted hourly mean", b[0] == {"from": 0, "min": 10.0, "mean": 15.0, "max": 20.0})
ck("stats: a non-number is a gap, not a value", b[1]["min"] == 40.0 and b[1]["mean"] == 40.0)
ss = _share3(entities=[G.Scoped("sensor.power", "view")], stats_only=G.clean_stats({"every": "hour"}))
ck("stats: no history of readings", refused(lambda: G.judge_history(ss, "sensor.power", None, None), "stats_only"))
try:
    G.check_scoping(_share3(entities=[G.Scoped("weather.x", "view")], stats_only={"every": "hour", "hours": 24}))
    ck("stats: sensors only", False)
except ValueError:
    ck("stats: sensors only", True)

cr = G.clean_credentials([{"kind": "wifi", "ssid": 'Guest;"A"', "secret": "pa:ss,word"}])
ck("wifi: stored with WPA by default", cr[0]["security"] == "WPA" and cr[0]["id"].startswith("c-"))
ck("wifi: the join text escapes ; , : \"", G.wifi_qr_text(cr[0]) == 'WIFI:T:WPA;S:Guest\\;\\"A\\";P:pa\\:ss\\,word;;')
ck("wifi: what a holder sees first has no password", "secret" not in G.credential_public(cr[0]))
sw = _share3(entities=[G.Scoped("lock.x", "view")], credentials=cr)
ck("wifi: the password is not in what is signed, only its hash", b"pa:ss" not in sw.signed_part()
   and b'"credentials"' in sw.signed_part())
for bad in ([{"kind": "wifi", "ssid": "", "secret": "12345678"}], [{"kind": "wifi", "ssid": "a", "secret": "short"}],
            [{"kind": "bank", "ssid": "a"}]):
    try:
        G.clean_credentials(bad)
        ck(f"wifi refused: {bad[0]}", False)
    except ValueError:
        ck(f"wifi refused: {bad[0]}", True)
try:
    G.check_scoping(_share3(entities=[G.Scoped("lock.x", "view")], credentials=cr, public=True))
    ck("a public link carries no Wi-Fi password", False)
except ValueError:
    ck("a public link carries no Wi-Fi password", True)
for dom, act, svc in (("water_heater.b", "set_temperature", "set_temperature"), ("vacuum.v", "start", "start"),
                      ("humidifier.h", "set_humidity", "set_humidity"), ("lawn_mower.m", "start", "start_mowing"),
                      ("alarm_control_panel.a", "disarm", "alarm_disarm"), ("media_player.m", "volume_set", "volume_set")):
    sh = _share3(entities=[G.Scoped(dom, "control")])
    ck(f"new device type: {dom.split('.')[0]} {act}", G.judge_action(sh, dom, act, {})[1] == svc)

# ---- what a linked home rebuilds: alarm panels, media players, scenes, scripts, events
for dom, act, svc in (("alarm_control_panel.a", "arm_away", "alarm_arm_away"), ("media_player.m", "play", "media_play"),
                      ("media_player.m", "pause", "media_pause"), ("media_player.m", "volume_mute", "volume_mute"),
                      ("scene.s", "activate", "turn_on"), ("script.r", "run", "turn_on")):
    sh = _share3(entities=[G.Scoped(dom, "control")])
    ck(f"linked kinds: {dom.split('.')[0]} {act}", G.judge_action(sh, dom, act, {})[1] == svc)
sh = _share3(entities=[G.Scoped("alarm_control_panel.a", "control")])
ck("alarm: the panel's code is passed on to the panel, nothing else",
   G.judge_action(sh, "alarm_control_panel.a", "disarm", {"code": "1234", "x": 1})[2]
   == {"code": "1234", "entity_id": "alarm_control_panel.a"})
ck("alarm: a share shows whether arming asks for the code",
   G.project_state("alarm_control_panel.a", "disarmed", {"code_format": "number", "code_arm_required": True,
                                                          "changed_by": "Sam"}, None, "control")["attributes"]
   == {"code_format": "number", "code_arm_required": True})
sh = _share3(entities=[G.Scoped("media_player.m", "control")])
ck("media: mute takes true or false",
   G.judge_action(sh, "media_player.m", "volume_mute", {"is_volume_muted": True})[2]["is_volume_muted"] is True)
ck("media: true or false is refused anywhere else",
   refused(lambda: G.judge_action(sh, "media_player.m", "volume_set", {"volume_level": True}), "bad_action"))
ck("media: no artwork and no browsing in what is shared",
   "entity_picture" not in G.project_state("media_player.m", "playing", {"entity_picture": "/api/x?token=t",
                                                                         "media_title": "Song"}, None, "view")["attributes"])
sh = _share3(entities=[G.Scoped("media_player.m", "view")])
ck("media: see only cannot pause", refused(lambda: G.judge_action(sh, "media_player.m", "pause", {}), "view_only"))
ev = G.project_state("event.door", "2026-12-04T13:02:00.000+00:00",
                     {"event_type": "ring", "event_types": ["ring"], "device_class": "doorbell", "extra": "x"}, None, "view")
ck("event: the press, its type and kind are shared, nothing else",
   ev["attributes"] == {"event_type": "ring", "event_types": ["ring"], "device_class": "doorbell"} and ev["actions"] == [])
sh = _share3(entities=[G.Scoped("event.door", "control")])
ck("event: there is nothing to do to an event", refused(lambda: G.judge_action(sh, "event.door", "press", {}), "bad_action"))

# ---- the receiving home proves its own key; two owners
owner_k, home_k, other_k = (Ed25519PrivateKey.generate() for _ in range(3))


def _hex(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


oh, hh, xh = _hex(owner_k), _hex(home_k), _hex(other_k)
NR, NO = "nonce-of-the-home-1", "challenge-of-owner1"
hp = G.home_proof(home_k, "s-1", NR, NO, oh, hh)
ck("home proof checks with the key it names", G.check_home_proof(hh, "s-1", NR, NO, oh, hp))
ck("home proof fails for another nonce, challenge, share, owner or key",
   not G.check_home_proof(hh, "s-1", NR, NO + "x", oh, hp) and not G.check_home_proof(hh, "s-1", NR + "x", NO, oh, hp)
   and not G.check_home_proof(hh, "s-2", NR, NO, oh, hp)
   and not G.check_home_proof(hh, "s-1", NR, NO, xh, hp) and not G.check_home_proof(xh, "s-1", NR, NO, oh, hp)
   and not G.check_home_proof(hh, "s-1", NR, NO, oh, None) and not G.check_home_proof("zz", "s-1", NR, NO, oh, hp))
ck("a home proof is no hello proof (signing domains differ)",
   not G.check_hello_proof(hh, "s-1", NR, NO, oh, hp)
   and not G.check_home_proof(oh, "s-1", NR, NO, oh, G.hello_proof(owner_k, "s-1", NR, NO, oh)))
ck("key hex: 64 lowercase hex only", G.is_key_hex(hh) and not G.is_key_hex(hh.upper()) and not G.is_key_hex(hh[:-1])
   and not G.is_key_hex(None))

sp, _ = make()
sp.signature = G.sign(owner_k, sp)
plain_part = _json.loads(sp.signed_part())
ck("a share without a pinned home signs no home",
   not {"home", "home_only", "co_owner"} & set(plain_part))
sp.homes["x"] = {"key": hh}
ck("home tokens are not signed", G.verify(owner_k.public_key(), sp))
sp.homes = {}
ck("first home to prove is pinned", G.pin_home(sp, hh, ("aqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",), t=10.0) is True and sp.home_key == hh
   and sp.home_pinned == 10.0)
ck("the pin is signed: an unsigned pin fails the old signature", not G.verify(owner_k.public_key(), sp))
sp.signature = G.sign(owner_k, sp)
ck("signed again with the pin, it verifies", G.verify(owner_k.public_key(), sp))
ck("the same home again: no new pin", G.pin_home(sp, hh, ("aqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",)) is False)
ck("another home with the same link: refused", refused(lambda: G.pin_home(sp, xh, ("bqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",)), "other_home"))
sp2 = G.Share.from_dict(sp.to_dict())
sp2.home_key = xh
ck("a different key edited in on disk breaks the signature", not G.verify(owner_k.public_key(), sp2))
tok = G.issue_home_token(sp, hh, "Neighbour")
ck("a proven home's token opens as that home", G.judge_home(sp, tok)["key"] == hh)
ck("no token: nothing proven (a phone)", G.judge_home(sp, None) is None)
ck("an unknown token: prove again", refused(lambda: G.judge_home(sp, "nope"), "home_proof"))
ck("a phone still opens a pinned share unless the owner requires the home", not G.home_required(sp))
row = G.home_row(sp, lambda k: "auth-of-" + k[:4])
ck("home_row: pinned key, name and authority for the owner", row["key_id"] == hh[:16]
   and row["authority"] == "auth-of-" + hh[:4] and row["name"] == "Neighbour" and row["required"] is False)
sp.home_only = True
ck("required: home_only is signed", "home_only" in _json.loads(sp.signed_part()) and G.home_required(sp))
G.forget_home(sp)
ck("forget: the token no longer opens, the next home can be pinned",
   refused(lambda: G.judge_home(sp, tok), "home_proof") and G.pin_home(sp, xh, ("bqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",)) is True)
many = make()[0]
for i in range(G.MAX_HOME_TOKENS + 5):
    G.issue_home_token(many, hh, t=float(i))
ck("home tokens are capped", len(many.homes) == G.MAX_HOME_TOKENS)

co = _share3(entities=[G.Scoped("switch.charger", "control", "r9")])
co.co_owner = "abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"
G.check_scoping(co)
ck("co-owned: requires the home", G.home_required(co) and "co_owner" in _json.loads(co.signed_part()))
ck("co-owned: only the named home is pinned",
   refused(lambda: G.pin_home(co, xh, ("bqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", "bqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq")), "not_co_owner")
   and co.home_key is None and G.pin_home(co, hh, ("abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",)) is True)
ck("co-owned: an earlier name from its key events counts too",
   G.pin_home(_share3(entities=[], co_owner="oldqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"), hh, ("newqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", "oldqqqqqqqqqqqqqqqqqqqqqqqqqqqqq")) is True)
for what, kw in (("an end", {"until": 99.0}), ("a count", {"max_uses": 3}),
                 ("see-only", {"entities": [G.Scoped("switch.charger", "view")]}),
                 ("a clamp", {"entities": [G.Scoped("climate.c", "control", clamp={"temperature": [1, 2]})]}),
                 ("a public link", {"public": True}), ("codes", {"auth": True}),
                 ("a condition", {"opens_on": {"entity_id": "x.y", "state": "on"}})):
    t = _share3(entities=[G.Scoped("switch.charger", "control")], co_owner="abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq")
    for k2, v2 in kw.items():
        setattr(t, k2, v2)
    try:
        G.check_scoping(t)
        ck(f"co-owned: {what} refused (narrowing needs withdrawing first)", False)
    except ValueError:
        ck(f"co-owned: {what} refused (narrowing needs withdrawing first)", True)
rk = _share3(entities=[G.Scoped("switch.x", "control")])
G.pin_home(rk, hh, ("abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",), t=1.0)
ck("a pin without key events signs as [key, pinned]", _json.loads(rk.signed_part())["home"] == [hh, 1.0])
rk2 = _share3(entities=[G.Scoped("switch.x", "control")])
G.pin_home(rk2, hh, ("abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",), t=1.0, authority="abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", n=2)
ck("with key events: the authority and event number are signed too",
   _json.loads(rk2.signed_part())["home"] == [hh, 1.0, "abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", 2])
old_tok = G.issue_home_token(rk2, hh)
G.rekey_home(rk2, xh, "abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", 3)
ck("a rotated home re-keyed: new key and event pinned, its old-key tokens stop",
   rk2.home_key == xh and rk2.home_n == 3 and refused(lambda: G.judge_home(rk2, old_tok), "home_proof")
   and G.home_row(rk2)["authority"] == "abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq" and G.home_row(rk2)["key_n"] == 3)
G.forget_home(rk2)
ck("forget clears the authority and event too", rk2.home_authority is None and rk2.home_n is None)
ck("authority from a scifx id or bare", G.clean_authority("scifx://" + "a" * 32 + "/things/x") == "a" * 32
   and G.clean_authority("B" * 32) == "b" * 32)
try:
    G.clean_authority("a" * 32 + ".home")
    ck("an authority with a suffix is refused", False)
except ValueError:
    ck("an authority with a suffix is refused", True)
try:
    G.clean_authority("neighbour.home")
    ck("a made-up authority is refused", False)
except ValueError:
    ck("a made-up authority is refused", True)


# ------------------------------------------------------------------ abuse limits
# 1 + 13: wrong codes are counted per share and per address; only the share pauses
cg = G.CodeGuard()
tripped, tries = None, 0
for net in range(1000):                       # one /48 rotating through its /64s
    who = G.who_key("2001:db8:%x::1" % net)
    if cg.blocked("s-g", who, t=1000.0) is not None:
        break
    tries += 1
    tripped = cg.miss("s-g", who, t=1000.0) or tripped
ck("codes: 20 wrong ones from any number of addresses pause sign-in on the share", tries == 20 and tripped == "share")
ck("codes: the pause is about an hour", 3500 < cg.blocked("s-g", "9.9.9.9", t=1000.0) - 1000.0 <= 3600)
ck("codes: another share is not paused", cg.blocked("s-h", "9.9.9.9", t=1000.0) is None)
ck("codes: after the pause, codes may be tried again", cg.blocked("s-g", "9.9.9.9", t=1000.0 + 3601) is None)
for i in range(20):
    cg.miss("s-g", "10.0.0.%d" % i, t=5000.0)
ck("codes: tripping again within a day doubles the pause", 7100 < cg.blocked("s-g", "1.1.1.1", t=5000.0) - 5000.0 <= 7200)
cg2 = G.CodeGuard()
for i in range(10):
    cg2.miss("s-a", "1.2.3.4", t=100.0 + i)
ck("codes: 10 from one address stop that address on that share",
   cg2.blocked("s-a", "1.2.3.4", t=111.0) is not None and cg2.blocked("s-a", "5.6.7.8", t=111.0) is None
   and cg2.blocked("s-b", "1.2.3.4", t=111.0) is None)
ck("codes: an owner-chosen code is at least 6 characters", G.MIN_CODE == 6)
al2 = G.AttemptLimiter()
for i in range(G.AttemptLimiter.MAX_ADDRESSES + 500):
    al2.miss("10.%d.%d.%d" % (i // 65536, (i // 256) % 256, i % 256), t=1000.0)
ck("addresses: the wrong-secret book is bounded", len(al2.misses) <= G.AttemptLimiter.MAX_ADDRESSES)
# 5: a code typed again counts, and five wrong ones end that person's sessions
cs5 = _share3(entities=[G.Scoped("lock.front", "control", confirm=True)], auth=True)
p5 = G.add_person(cs5, "Riley", "246810")
t5a, _ = G.sign_in(cs5, "246810")
t5b, _ = G.sign_in(cs5, "246810")
cg5 = G.CodeGuard()
ends = [cg5.confirm_miss(cs5.id, p5.id) for _ in range(5)]
ck("code again: the fifth wrong one ends the person's sessions", ends == [False] * 4 + [True])
ck("code again: end_sessions signs that person out everywhere", G.end_sessions(cs5, p5.id) == 2
   and refused(lambda: G.judge_session(cs5, t5a), "sign_in") and refused(lambda: G.judge_session(cs5, t5b), "sign_in"))
# 9: a clamp holds every action that sets that quantity
cl = _share3(entities=[G.Scoped("cover.garage", "control", clamp={"position": [0, 20]}),
                       G.Scoped("light.hall", "control", clamp={"brightness_pct": [0, 30]}),
                       G.Scoped("climate.t", "control", clamp={"temperature": [19, 23]}),
                       G.Scoped("fan.f", "control", clamp={"percentage": [0, 40]}),
                       G.Scoped("valve.v", "control", clamp={"position": [10, 100]}),
                       G.Scoped("humidifier.h", "control", clamp={"humidity": [30, 50]})])
ck("clamp: open past the range is refused", refused(lambda: G.judge_action(cl, "cover.garage", "open"), "clamped"))
ck("clamp: close inside the range is allowed", G.judge_action(cl, "cover.garage", "close")[1] == "close_cover")
ck("clamp: a valve that may not close fully", refused(lambda: G.judge_action(cl, "valve.v", "close"), "clamped")
   and G.judge_action(cl, "valve.v", "open")[1] == "open_valve")
ck("clamp: a light turned on without a brightness comes on at the limit",
   G.judge_action(cl, "light.hall", "turn_on")[2]["brightness_pct"] == 30
   and G.judge_action(cl, "light.hall", "turn_on", {"rgb_color": [255, 255, 255]})[2]["brightness_pct"] == 30)
ck("clamp: a toggle back to the last brightness is refused", refused(lambda: G.judge_action(cl, "light.hall", "toggle"), "clamped"))
ck("clamp: a preset is refused on a temperature limit",
   refused(lambda: G.judge_action(cl, "climate.t", "set_preset_mode", {"preset_mode": "boost"}), "clamped"))
ck("clamp: a fan turned on comes on at the limit", G.judge_action(cl, "fan.f", "turn_on")[2]["percentage"] == 40
   and refused(lambda: G.judge_action(cl, "fan.f", "toggle"), "clamped"))
ck("clamp: a humidifier mode is refused on a humidity limit",
   refused(lambda: G.judge_action(cl, "humidifier.h", "set_mode", {"mode": "boost"}), "clamped"))
ck("clamp: what is refused is not offered", "open" not in G.project_for(cl, cl.entities[0], "closed", {}, None)["actions"]
   and "toggle" not in G.project_for(cl, cl.entities[1], "off", {}, None)["actions"]
   and "set_preset_mode" not in G.project_for(cl, cl.entities[2], "heat", {}, None)["actions"])
nocl = _share3(entities=[G.Scoped("cover.garage", "control"), G.Scoped("light.hall", "control")])
ck("clamp: without one, open and a plain turn on are as they were",
   G.judge_action(nocl, "cover.garage", "open")[1] == "open_cover"
   and G.judge_action(nocl, "light.hall", "turn_on")[2] == {"entity_id": "light.hall"})
# 4: when a person's window closes
wz = G.clean_windows([{"days": ["wed"], "from": "12:00", "to": "13:00"}, {"days": ["fri"], "from": "22:00", "to": "06:00"}])
ck("window closes: inside, at its end", G.window_closes(wz, _DT(2026, 10, 28, 12, 30, tzinfo=z).timestamp(), "Europe/Berlin")
   == _DT(2026, 10, 28, 13, 0, tzinfo=z).timestamp())
ck("window closes: over midnight, the next morning", G.window_closes(wz, _DT(2026, 10, 30, 23, 0, tzinfo=z).timestamp(),
   "Europe/Berlin") == _DT(2026, 10, 31, 6, 0, tzinfo=z).timestamp())
ck("window closes: outside every window, nothing", G.window_closes(wz, _DT(2026, 10, 28, 9, 0, tzinfo=z).timestamp(),
   "Europe/Berlin") is None)
# 10: the connection key needs the secret; a relay cannot make it
sec10 = G.new_secret()
k10 = G.conn_key(G.hash_secret(sec10), "s-1", NR, NO, hh, oh)
ck("link: both homes make the same key from the secret and both nonces and keys",
   k10 == G.conn_key(G.hash_secret(sec10), "s-1", NR, NO, hh, oh))
ck("link: another secret, nonce, challenge or key makes another key",
   len({k10, G.conn_key(G.hash_secret("x"), "s-1", NR, NO, hh, oh), G.conn_key(G.hash_secret(sec10), "s-1", NR + "x", NO, hh, oh),
        G.conn_key(G.hash_secret(sec10), "s-1", NR, NO + "x", hh, oh), G.conn_key(G.hash_secret(sec10), "s-1", NR, NO, xh, oh),
        G.conn_key(G.hash_secret(sec10), "s-1", NR, NO, hh, xh)}) == 6)
ck("link: the proof of the secret is not the secret", sec10 not in G.home_mac(k10) and G.home_mac(k10) != G.home_mac(
   G.conn_key(G.hash_secret("guess"), "s-1", NR, NO, hh, oh)))
m1 = G.req_mac(k10, "post", "s-1/act", {}, 7, b'{"a":1}', "sess", None)
ck("link: a request MAC covers method, path, query, number, body, session and pass",
   len({m1, G.req_mac(k10, "get", "s-1/act", {}, 7, b'{"a":1}', "sess", None),
        G.req_mac(k10, "post", "s-1/state", {}, 7, b'{"a":1}', "sess", None),
        G.req_mac(k10, "post", "s-1/act", {"open": "1"}, 7, b'{"a":1}', "sess", None),
        G.req_mac(k10, "post", "s-1/act", {}, 8, b'{"a":1}', "sess", None),
        G.req_mac(k10, "post", "s-1/act", {}, 7, b'{"a":2}', "sess", None),
        G.req_mac(k10, "post", "s-1/act", {}, 7, b'{"a":1}', "other", None),
        G.req_mac(k10, "post", "s-1/act", {}, 7, b'{"a":1}', "sess", "pass")}) == 8)
ck("link: a reply and an event are bound to their request",
   G.resp_mac(k10, m1, 200, b"x") != G.resp_mac(k10, m1 + "x", 200, b"x") != G.resp_mac(k10, m1, 403, b"x")
   and G.event_mac(k10, m1, 0, "state", "{}") != G.event_mac(k10, m1, 1, "state", "{}"))
# 14: a home that proved its key on a sign-in share is not pinned until it signs in
pend = _share3(entities=[G.Scoped("lock.x", "control")], auth=True)
ptok = G.issue_home_token(pend, hh, "Pending home", pending=True)
ck("pending: may say hello and sign in", G.judge_home(pend, ptok, pending_ok=True)["pending"] is True)
ck("pending: may not do anything else", refused(lambda: G.judge_home(pend, ptok), "sign_in"))
G.pin_home(pend, xh, ("bqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",))
ck("pending: once another home is pinned, the pending token is refused",
   refused(lambda: G.judge_home(pend, ptok, pending_ok=True), "home_proof"))

# 15: a share holds at most MAX_ENTITIES devices; past that the owner is told, not cut silently
many = [{"entity_id": "light.l%d" % i, "access": "see"} for i in range(G.MAX_ENTITIES + 5)]
kept, cut = G.cap_entities(many + many[:3])
ck("cap: keeps the first MAX_ENTITIES, each once, and counts the rest",
   len(kept) == G.MAX_ENTITIES and kept[0]["entity_id"] == "light.l0" and cut == 5)
ck("cap: duplicates do not use up the cap", G.cap_entities(many[:2] * 300) == (many[:2], 0))
ck("cap: the owner reads one plain sentence", G.cut_sentence(5).startswith(
   "Only the first %d devices are shared. A share holds at most %d" % (G.MAX_ENTITIES, G.MAX_ENTITIES))
   and G.cut_sentence(0) == "")
with open(os.path.join(PKG, "ws.py"), encoding="utf-8") as fh:
    ws_src = fh.read()
with open(os.path.join(PKG, "www", "panel.js"), encoding="utf-8") as fh:
    panel_src = fh.read()
ck("cap: create and edit replies carry the cut",
   ws_src.count("_with_cut(_row(hass,") == 2 and "ents[:MAX_ENTITIES]" not in ws_src)
ck("cap: the panel shows it after create and edit", "s.cut_say" in panel_src and "row.cut_say" in panel_src)

import json  # noqa: E402


def raises_value(fn):
    try:
        fn()
    except ValueError:
        return True
    return False

# ---------------------------------------------------------------- 1.0.2: the link's address
def _bad_addr(u):
    try:
        G.clean_custom_url(u)
    except ValueError:
        return True
    return False


ck("address: automatic is stored as nothing", G.clean_address({"mode": "auto"}) == {} and G.clean_address(None) == {})
ck("address: external and internal", G.clean_address({"mode": "external"}) == {"mode": "external"}
   and G.clean_address({"mode": "internal", "url": "https://x.example"}) == {"mode": "internal"})
ck("address: a custom https domain, cleaned",
   G.clean_address({"mode": "custom", "url": " https://Home.Example.org/ "}) == {"mode": "custom",
                                                                               "url": "https://home.example.org"})
ck("address: a port is kept, 443 dropped", G.clean_custom_url("https://h.example.org:8443") == "https://h.example.org:8443"
   and G.clean_custom_url("https://h.example.org:443") == "https://h.example.org")
for u in ("http://h.example.org", "h.example.org", "https://", "https://h.example.org/path", "https://h.example.org?x=1",
          "https://h.example.org#k=1", "https://user@h.example.org", "https://user:pw@h.example.org",
          "https://192.168.1.4", "https://203.0.113.9", "https://homeassistant", "https://ha.local",
          "https://h_x.example.org", "https://-h.example.org", "https://h.example.org:99999", "ftp://h.example.org",
          "https://" + "a" * 250 + ".org", None, 7, ""):
    ck(f"address: refused: {str(u)[:40]}", _bad_addr(u))
ck("address: an unknown mode is refused", raises_value(lambda: G.clean_address({"mode": "elsewhere"})))
ab = _share3(entities=[G.Scoped("light.x", "view")])
urls = {"base": "https://ext.example.org", "external": "https://ext.example.org", "internal": "http://192.168.1.5:8123"}
ck("link base: automatic is the home's", G.link_base(ab, urls) == ("https://ext.example.org", None))
ab.address = {"mode": "internal"}
ck("link base: home network", G.link_base(ab, urls) == ("http://192.168.1.5:8123", None))
ab.address = {"mode": "external"}
ck("link base: outside address, and none when there is none",
   G.link_base(ab, urls)[0] == "https://ext.example.org"
   and G.link_base(ab, {"base": "http://192.168.1.5:8123", "internal": "http://192.168.1.5:8123"})[0] is None)
ab.address = {"mode": "custom", "url": "https://mine.example.net"}
ck("link base: one's own address", G.link_base(ab, urls) == ("https://mine.example.net", None))
ab.address = {"mode": "custom", "url": "http://evil.example.net"}
ck("link base: a bad own address on disk makes no link", G.link_base(ab, urls)[0] is None)
ck("link base: the address is not signed (where the link points, not what it reaches)",
   b"mine.example" not in ab.signed_part() and b"evil" not in ab.signed_part())

# ---------------------------------------------------------------- 1.0.2: share again
old = G.Share(id="s-old", label="Guest room", kind="person",
              entities=[G.Scoped("lock.front", "control", reg_id="r1", confirm=True),
                        G.Scoped("climate.guest", "control", reg_id="r2", clamp={"temperature": [19, 23]}),
                        G.Scoped("sensor.t", "view", reg_id="r3")],
              secret_sha256=G.hash_secret("old-secret"), secret="old-secret", created=1000.0, valid_from=1000.0,
              until=1000.0 + 7200, max_uses=3, uses=3, revoked=1500.0, auth=True,
              limits={"every": 30}, history={"hours": 24}, opens_on={}, home_key="ab" * 32, home_pinned=1100.0,
              home_authority="b.home", home_n=1, homes={"tok": {"key": "ab" * 32}}, sessions={"x": {"person": "p"}},
              passes={"y": {}}, credentials=[{"id": "c-1", "kind": "wifi", "ssid": "Guest", "security": "WPA",
                                              "secret": "wifi-pw-123"}],
              outside={"at": 1200.0, "https": True, "by": "phone"}, address={"mode": "external"})
ann = G.add_person(old, "Ann", "ann-code-1")
ann.windows = [{"days": ["mon"], "from": "09:00", "to": "12:00"}]
bo = G.add_person(old, "Bo")
gone = G.add_person(old, "Gone")
G.remove_person(old, gone.id)
before = json.dumps(old.to_dict(), sort_keys=True)
new, sec_new, left = G.again_from(old, "Guest room (again)", 5000.0, 5000.0 + 7200)
ck("share again: a new id and a newly made secret", new.id != old.id and sec_new != "old-secret"
   and new.secret == sec_new and new.secret_sha256 == G.hash_secret(sec_new) and len(sec_new) >= 40)
ck("share again: the old share is not touched", json.dumps(old.to_dict(), sort_keys=True) == before)
ck("share again: the old secret does not open the new share", refused(lambda: G.judge_open(new, "old-secret", 5001.0),
                                                                       "bad_secret"))
ck("share again: the new secret does not open the old one",
   refused(lambda: G.judge_open(old, sec_new, 5001.0), "bad_secret")
   and refused(lambda: G.judge_open(old, "old-secret", 5001.0), "revoked"))
ck("share again: the new one is open, from now, uses at zero", G.judge_open(new, sec_new, 5001.0) is new
   and new.uses == 0 and new.valid_from == 5000.0 and new.revoked is None and new.max_uses == 3)
ck("share again: the same devices, access, limits and code-again",
   [(e.entity_id, e.access, e.clamp, e.confirm, e.reg_id) for e in new.entities]
   == [(e.entity_id, e.access, e.clamp, e.confirm, e.reg_id) for e in old.entities])
ck("share again: the same settings", new.auth and new.limits == old.limits and new.history == {"hours": 24}
   and new.kind == "person" and new.address == {"mode": "external"})
ck("share again: the people still on it, with their own codes and times, hashed for the new share",
   [p.name for p in new.people] == ["Ann", "Bo"] and new.people[0].code == ann.code
   and new.people[0].code_sha256 == G.hash_code(new.id, ann.code) != ann.code_sha256
   and new.people[0].windows == ann.windows and new.people[0].id != ann.id and left == [])
ck("share again: Ann's code signs in on the new share", G.sign_in(new, "ann-code-1", 5001.0)[1].name == "Ann")
ck("share again: nobody is signed in, no home is pinned, no pass or token carried",
   len(new.sessions) == 1 and not new.passes and not new.homes and new.home_key is None and new.home_authority is None)
ck("share again: nothing is carried that says how it was used", new.outside == {} and new.last_used is None)
ck("share again: the Wi-Fi network, under a new id", new.credentials[0]["ssid"] == "Guest"
   and new.credentials[0]["secret"] == "wifi-pw-123" and new.credentials[0]["id"] != "c-1")
ck("share again: a co-owner is never carried over", G.again_from(
    G.Share(id="s-c", label="Co", kind="home", entities=[G.Scoped("light.x", "control")],
            secret_sha256=G.hash_secret("z"), created=1.0, co_owner="c.home", revoked=2.0), "Co", 10.0)[0].co_owner is None)
past = G.Share(id="s-p", label="Past", kind="any", entities=[G.Scoped("sensor.t", "view")],
               secret_sha256=G.hash_secret("z"), created=1.0, history={"from": 10.0, "to": 20.0}, revoked=30.0)
ck("share again: a fixed history period long past is not carried",
   G.again_from(past, "Past", 10.0 + 400 * 86400)[0].history == {}
   and G.again_from(past, "Past", 100.0)[0].history == {"from": 10.0, "to": 20.0})
ck("opens left", G.opens_left(old) == 0 and G.opens_left(new) == 3 and G.opens_left(past) is None)

# ---------------------------------------------------------------- 1.0.2: ready-made shares
pre = G.preset_from(old, "Guest room", 6000.0)
blob = json.dumps(pre)
ck("ready-made: no link secret, no person, no code, no session, no home",
   "old-secret" not in blob and old.secret_sha256 not in blob and "ann-code" not in blob and "Ann" not in blob
   and ann.code_sha256 not in blob and "tok" not in blob and "ab" * 32 not in blob and "people" not in pre
   and "sessions" not in pre and "secret_sha256" not in pre)
ck("ready-made: what and how, and for how long", pre["dur"] == {"hours": 2.0} and pre["auth"] and pre["max_uses"] == 3
   and [e["access"] for e in pre["entities"]] == ["control", "control", "view"] and pre["windows"] == ann.windows)
ck("ready-made: needs a name", raises_value(lambda: G.preset_from(old, "  ")))
made, msec = G.share_from_preset(pre, "Guest room: Cy", "Cy", 7000.0)
ck("ready-made, used: a new share with a new secret", made.id not in (old.id, new.id) and msec not in (sec_new, "old-secret")
   and G.judge_open(made, msec, 7001.0) is made)
ck("ready-made, used: exactly the devices and access it holds", [(e.entity_id, e.access, e.clamp, e.confirm)
                                                                for e in made.entities]
   == [(e.entity_id, e.access, e.clamp, e.confirm) for e in old.entities])
ck("ready-made, used: the one person it is for, with a new code and its times", [p.name for p in made.people] == ["Cy"]
   and made.people[0].code and made.people[0].windows == ann.windows and made.auth)
ck("ready-made, used: lasts as long as it says", made.until == 7000.0 + 7200 and made.valid_from == 7000.0)
ck("ready-made, used: asks for the person when it asks for codes",
   raises_value(lambda: G.share_from_preset(pre, "Guest room", "  ", 7000.0)))
pub = G.preset_from(G.Share(id="s-pub", label="Pub", kind="any", entities=[G.Scoped("sensor.t", "view")],
                            secret_sha256=G.hash_secret("z"), created=1.0, public=True,
                            limits=dict(G.PUBLIC_LIMITS)), "Porch", 1.0)
ck("ready-made: no end is kept", pub["dur"] == {"no_end": True}
   and G.share_from_preset(pub, "Porch", None, 9.0)[0].until is None)
tam = json.loads(json.dumps(pub))
tam["entities"][0]["access"] = "control"
ck("ready-made: a public one stays see-only, even if its file says control",
   G.share_from_preset(tam, "Porch", None, 9.0)[0].entities[0].access == "view")
tam2 = json.loads(json.dumps(pre))
tam2["entities"][0]["access"] = "owner"
ck("ready-made: an unknown access on disk is see-only, never more",
   G.share_from_preset(tam2, "Guest room: Dee", "Dee", 9.0)[0].entities[0].access == "view")
tam3 = json.loads(json.dumps(pre))
tam3["presence"] = "exact"
ck("ready-made: a presence setting the form would not take is refused",
   raises_value(lambda: G.share_from_preset(tam3, "Guest room: Eve", "Eve", 9.0)))
tam4 = json.loads(json.dumps(pre))
tam4["credentials"][0]["kind"] = "door-code"
ck("ready-made: a credential the form would not take is refused",
   raises_value(lambda: G.share_from_preset(tam4, "Guest room: Eve", "Eve", 9.0)))
ck("ready-made: duration", G.clean_preset_dur({"hours": 3}) == {"hours": 3.0}
   and G.clean_preset_dur({"no_end": True}) == {"no_end": True}
   and raises_value(lambda: G.clean_preset_dur({"hours": 0})) and raises_value(lambda: G.clean_preset_dur({"hours": True})))

# ---- a new link for the same share (issue #3)
_k = Ed25519PrivateKey.generate()
rs, rsec = make(id="s-rot", auth=True, until=None, max_uses=None)
G.add_person(rs, "Anna", "4455-6677", 1000.0)
tok, _who = G.sign_in(rs, "4455-6677", 1001.0)
G.issue_pass(rs, 1001.0)
G.pin_home(rs, "ab" * 32, ("other.home",), 1002.0, authority="other.home", n=0)
htok = G.issue_home_token(rs, "ab" * 32, "Other", 1002.0)
rs.signature = G.sign(_k, rs)
before_id, before_people, before_label = rs.id, [p.id for p in rs.people], rs.label
old_sha = rs.secret_sha256
old_k = G.conn_key(old_sha, rs.id, "n1", "c1", "ab" * 32, "cd" * 32)
nsec, dropped = G.new_link(rs, 2000.0, by="panel")
rs.signature = G.sign(_k, rs)
ck("new link: a newly made secret, not the old one", nsec != rsec and rs.secret == nsec
   and rs.secret_sha256 == G.hash_secret(nsec) and rs.secret_sha256 != old_sha)
ck("new link: the same share (id, name, people)", rs.id == before_id and rs.label == before_label
   and [p.id for p in rs.people] == before_people)
ck("new link: the old secret is refused", refused(lambda: G.judge_open(rs, rsec, 2001.0), "bad_secret"))
ck("new link: the new secret opens it", G.judge_open(rs, nsec, 2001.0) is rs)
ck("new link: sessions made under the old secret are gone (sign in again)",
   rs.sessions == {} and refused(lambda: G.judge_session(rs, tok), "sign_in"))
ck("new link: people keep their codes", G.sign_in(rs, "4455-6677", 2002.0)[1].name == "Anna")
ck("new link: open passes are gone", rs.passes == {})
ck("new link: the pinned home and its tokens are gone", rs.home_key is None and rs.homes == {}
   and refused(lambda: G.judge_home(rs, htok), "home_proof"))
ck("new link: what was dropped is counted", dropped == {"sessions": 1, "homes": 1})
ck("new link: a home's connection key from the old secret is not the new one's",
   G.conn_key(rs.secret_sha256, rs.id, "n1", "c1", "ab" * 32, "cd" * 32) != old_k)
ck("new link: when and how it was made is kept", rs.link_made == {"at": 2000.0, "by": "panel"})
ck("new link: signed again, it verifies", G.verify(_k.public_key(), rs))
stale = G.Share.from_dict(rs.to_dict())
stale.secret_sha256 = old_sha
ck("new link: the old secret put back on disk breaks the signature", not G.verify(_k.public_key(), stale))
x, _ = make()
G.new_link(x, 5.0, by="sneaky")
ck("new link: only panel, switch or restore are kept as how", x.link_made["by"] == "panel")
co, _ = make(co_owner="friend.home", until=None)
G.new_link(co, 5.0)
ck("new link: a co-owner stays named (only that home can take the new link)", co.co_owner == "friend.home"
   and co.home_key is None)
ho, _ = make(home_only=True)
G.new_link(ho, 5.0)
ck("new link: 'only the home on the link' stays as the owner set it", ho.home_only)

e1, _ = make(valid_from=1000.0, until=1000.0 + 7200, max_uses=3, uses=3)
did = G.renew_ended(e1, 50000.0)
ck("switch on: an end that passed starts again, as long as it was",
   e1.valid_from == 50000.0 and e1.until == 50000.0 + 7200 and "until" in did)
ck("switch on: used-up opens start again, as many as it had", e1.max_uses == 6 and "max_uses" in did)
e2, _ = make(valid_from=1000.0, until=90000.0, max_uses=5, uses=1)
ck("switch on: nothing renewed that has not ended", G.renew_ended(e2, 50000.0) == [] and e2.until == 90000.0
   and e2.max_uses == 5)
e3, _ = make(until=None)
ck("switch on: no end stays no end", G.renew_ended(e3, 50000.0) == [] and e3.until is None)

ck("back on: new or same, nothing else", G.clean_back_on("new") == "new" and G.clean_back_on("same") == "same"
   and raises_value(lambda: G.clean_back_on("old")) and raises_value(lambda: G.clean_back_on(None)))
ck("a new share's choice is a new link", make()[0].back_on == "new")
ck("notify: a service name", G.clean_notify("notify.mobile_app_anna") == "notify.mobile_app_anna"
   and G.clean_notify("mobile_app_anna") == "notify.mobile_app_anna" and G.clean_notify("") is None
   and G.clean_notify(None) is None)
ck("notify: never the notification every user sees",
   raises_value(lambda: G.clean_notify("notify.persistent_notification"))
   and raises_value(lambda: G.clean_notify("persistent_notification")))
ck("notify: nothing that is not a service name", raises_value(lambda: G.clean_notify("notify.a b"))
   and raises_value(lambda: G.clean_notify("light.turn_on")) and raises_value(lambda: G.clean_notify("notify.x/../y")))
sw, _ = make()
plain = sw.signed_part()
sw.back_on = "same"
sw.link_made = {"at": 1.0, "by": "panel"}
ck("the back-on choice and when the link was made are not signed (shown only)", sw.signed_part() == plain)
sw.switch = True
ck("a switch is signed (anyone who sees it can flip it)", sw.signed_part() != plain)
with_sw = sw.signed_part()
sw.switch_notify = "notify.mobile_app_anna"
ck("...and where it sends the new link", sw.signed_part() != with_sw)
again, _, _ = G.again_from(sw, "Again", 9.0)
ck("share again keeps the back-on choice, never the switch", again.back_on == "same" and not again.switch
   and again.switch_notify is None)
rt = G.Share.from_dict(sw.to_dict())
ck("the new settings survive the disk", rt.switch and rt.switch_notify == "notify.mobile_app_anna"
   and rt.back_on == "same" and rt.link_made == {"at": 1.0, "by": "panel"})
old_disk = sw.to_dict()
for _f in ("back_on", "switch", "switch_notify", "link_made"):
    old_disk.pop(_f)
od = G.Share.from_dict(old_disk)
ck("a share written before the switch loads with a new link as its choice and no switch",
   od.back_on == "new" and not od.switch and od.switch_notify is None and od.link_made == {})
ck("a stream on the old link ends with a plain sentence", "new link" in G.Refused("new_link").say)

ok = sum(1 for _, r in results if r)
print("\n  %d of %d" % (ok, len(results)))
sys.exit(0 if ok == len(results) else 1)
