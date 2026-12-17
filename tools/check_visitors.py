"""Checks for the person sensors: who is visiting a share (visitors.py, its intercom seam). No Home Assistant needed.

    python tools/check_visitors.py

Covers: which shares get which sensors (one per active person; "Visitors" without sign-in;
none for a home-only share), availability (turned off, ended, person removed), the state
and its priority (talking > watching > on_page > away) on both talk paths, that another
person's or another share's live view never counts, last_seen from what the share keeps, camera_name
(friendly name, else the entity id),
the open-page count and its debounce, and in the Intercom: a talk start is one `talk`
event and the sensors hear of every start, stop and end.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")

pkg = types.ModuleType("xenia_vs")
pkg.__path__ = [PKG]
sys.modules["xenia_vs"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_vs." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
I = _load("intercom")
V = _load("visitors")
results = []


def ck(name, cond):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name)


T0 = 1_800_000_000.0
CAM, CAM2 = "camera.front_door", "camera.porch"


def share(sid="s-1", auth=False, **kw):
    ents = [G.Scoped(entity_id=CAM, access="talk" if auth else "watch"),
            G.Scoped(entity_id=CAM2, access="watch")]
    return G.Share(id=sid, label="Porch", kind=G.KIND_ANY, entities=ents,
                   secret_sha256=G.hash_secret("k"), created=T0, auth=auth, **{"valid_from": T0 - 10, **kw})


def live(sid, eid, acc, pid=None, started=T0, path=None, lid=None):
    return I.Live(id=lid or f"L-{sid}-{eid}-{pid}-{started}", share_id=sid, entity_id=eid, access=acc,
                  holder="h" if pid else "", started=started, last=started, pid=pid,
                  who=None, path=path)


# ================================================================== 1. which sensors
s = share(auth=True)
dad = G.add_person(s, "Dad", "12345678", T0)
sam = G.add_person(s, "Sam", "87654321", T0)
ck("wanted: one sensor per active person of a sign-in share", V.wanted(s) == [dad.id, sam.id])
G.remove_person(s, sam.id, T0 + 1)
ck("wanted: a removed person has none", V.wanted(s) == [dad.id])
ck("wanted: a share without sign-in has one, for anyone with the link", V.wanted(share()) == [V.ANYONE])
ck("wanted: a sign-in share with nobody in it has none", V.wanted(share(auth=True)) == [])
ck("wanted: a share only a connected home may use has none", V.wanted(share(home_only=True)) == [])
ck("wanted: a co-owned share has none", V.wanted(share(co_owner="home.example")) == [])
ck("unique id: share id + person id, stable across renames",
   V.unique_id("s-1", dad.id) == f"visit-s-1-{dad.id}" and V.unique_id("s-1", V.ANYONE) == "visit-s-1-anyone")
dad.name = "Father"
ck("unique id: a rename changes nothing", V.unique_id("s-1", dad.id) == f"visit-s-1-{dad.id}")
dad.name = "Dad"

# ================================================================== 2. available
G_now = G.now
G.now = lambda: T0 + 5
ck("available: an active share and an active person", V.available(s, dad.id))
ck("available: a removed person is not", not V.available(s, sam.id))
ck("available: a deleted share is not", not V.available(None, dad.id))
s_off = share(auth=True)
p_off = G.add_person(s_off, "Dad", "12345678", T0)
s_off.revoked = T0 + 1
ck("available: a share turned off is not", not V.available(s_off, p_off.id))
s_end = share(until=T0 + 2)
ck("available: a share that has ended is not", not V.available(s_end, V.ANYONE))
s_soon = share(valid_from=T0 + 100)
ck("available: a share that has not started yet is (away)", V.available(s_soon, V.ANYONE))
ck("available: the anyone sensor of a share that now uses sign-in is not", not V.available(s, V.ANYONE))

# ================================================================== 3. the state, and its priority
ck("derive: nothing open -> away", V.derive("s-1", dad.id, 0, []) == ("away", None))
ck("derive: a page open -> on_page", V.derive("s-1", dad.id, 1, []) == ("on_page", None))
w = live("s-1", CAM2, "watch", pid=dad.id)
ck("derive: a live view -> watching, with its camera", V.derive("s-1", dad.id, 1, [w]) == ("watching", CAM2))
ck("derive: watching even if the page count missed it", V.derive("s-1", dad.id, 0, [w]) == ("watching", CAM2))
t_rtc = live("s-1", CAM, "talk", pid=dad.id, started=T0 - 50, path="webrtc")
ck("derive: talk access, microphone off -> still watching (the newest live view's camera)",
   V.derive("s-1", dad.id, 1, [w, t_rtc]) == ("watching", CAM2))
t_rtc.speaking = True
ck("derive: microphone on over WebRTC -> talking, through that camera",
   V.derive("s-1", dad.id, 1, [w, t_rtc]) == ("talking", CAM))
w.speaking = True
ck("live: a watch-only live view that says it talks is not talking", not w.talking_now)
t_st = live("s-1", CAM, "talk", pid=dad.id, path="stream")
t_st.speaking = True
ck("live: on the stream path the page's word alone is not talking", not t_st.talking_now)
t_st.run = object()
ck("live: a talk running on the stream path is talking", t_st.talking_now)
ck("derive: talking over the stream path -> talking", V.derive("s-1", dad.id, 0, [t_st]) == ("talking", CAM))
t_st.run = None
ck("derive: the stream talk ends -> back to watching", V.derive("s-1", dad.id, 0, [t_st]) == ("watching", CAM))
other = live("s-1", CAM, "talk", pid=sam.id, path="webrtc")
other.speaking = True
ck("derive: another person's live view does not count", V.derive("s-1", dad.id, 1, [other]) == ("on_page", None))
elsewhere = live("s-2", CAM, "talk", pid=dad.id, path="webrtc")
elsewhere.speaking = True
ck("derive: another share's live view does not count", V.derive("s-1", dad.id, 0, [elsewhere]) == ("away", None))
anon = live("s-3", CAM2, "watch")
ck("derive: without sign-in a live view counts for anyone", V.derive("s-3", V.ANYONE, 0, [anon]) == ("watching", CAM2))
ck("derive: ... and never for a person", V.derive("s-3", dad.id, 0, [anon]) == ("away", None))
ck("states: the four, in the sensor's order", V.STATES == ["away", "on_page", "watching", "talking"])

# ================================================================== 4. last_seen
ck("last_seen: never signed in -> unknown", V.last_seen(s, dad.id) is None)
G.sign_in(s, "12345678", T0 + 10)
tok, _ = G.sign_in(s, "12345678", T0 + 20)
ck("last_seen: the newest of the person's sessions", V.last_seen(s, dad.id) == T0 + 20)
s.sessions[G.hash_session(tok)]["last"] = T0 + 99
ck("last_seen: follows the session's last use", V.last_seen(s, dad.id) == T0 + 99)
ck("last_seen: never another person's", V.last_seen(s, "p-nobody") is None)
s_anon = share()
s_anon.last_used = T0 + 7
ck("last_seen: without sign-in, the last open", V.last_seen(s_anon, V.ANYONE) == T0 + 7)
G.now = G_now


# ================================================================== 4b. camera_name
class St:
    def __init__(self, **attrs):
        self.attributes = attrs


ck("camera_name: the camera's friendly name", V.camera_name(St(friendly_name="Front door camera"), CAM) == "Front door camera")
ck("camera_name: no friendly name -> the entity id", V.camera_name(St(), CAM) == CAM)
ck("camera_name: camera not in the states -> the entity id", V.camera_name(None, CAM) == CAM)
ck("camera_name: no camera -> empty", V.camera_name(None, None) is None)


# ================================================================== 5. open pages and the debounce
class Timer:
    def __init__(self, fn):
        self.fn, self.cancelled = fn, False

    def cancel(self):
        self.cancelled = True


timers, told = [], []


def later(_s, fn):
    timers.append(Timer(fn))
    return timers[-1]


vis = V.Visits(later, told.append)
a = vis.page_open("s-1", dad.id)
b = vis.page_open("s-1", dad.id)
c = vis.page_open("s-3", None)
ck("pages: counted per share and person", vis.count("s-1", dad.id) == 2 and vis.count("s-3", V.ANYONE) == 1)
ck("debounce: changes close together set one timer", len(timers) == 1 and told == [])
timers[0].fn()
ck("debounce: each share is told once", told == ["s-1", "s-3"])
vis.page_close(a)
ck("pages: one of two closed -> still one open", vis.count("s-1", dad.id) == 1)
vis.page_close(a)
ck("pages: closing twice counts once", vis.count("s-1", dad.id) == 1)
vis.page_close(b)
ck("pages: all closed -> none", vis.count("s-1", dad.id) == 0)
ck("debounce: a new change sets a new timer", len(timers) == 2)
vis.stop()
ck("stop: the pending timer is cancelled", timers[1].cancelled)


# ================================================================== 6. the intercom tells the sensors, and fires `talk`
class FakeStore:
    def __init__(self, shares):
        self.shares = {x.id: x for x in shares}
        self.lines = []

    def subscribe(self, cb):
        return lambda: None

    def log(self, what, sid, **kw):
        self.lines.append(what)

    def note(self, what, share, **kw):
        self.log(what, share.id)


class FakeHass:
    class config:
        time_zone = "UTC"

    def __init__(self):
        self.data = {}


hass = FakeHass()
pokes = []
hass.data["xenia"] = {"visits": V.Visits(lambda _s, fn: None, lambda sid: None)}
hass.data["xenia"]["visits"].changed = pokes.append


class TestIntercom(I.Intercom):
    def __init__(self, st):
        super().__init__(hass, st)
        self.events, self.talks = [], []

    def _cam(self, entity_id, need_on=True):
        return None

    def _announce(self, share, what, **extra):
        self.events.append((what, extra))

    def talked(self, share, lv):
        self.talks.append(lv.id)      # the real one writes a line and alerts; recorded here instead


st = FakeStore([s])
ic = TestIntercom(st)
lv = ic.reg.open("s-1", CAM, "talk", "h", T0, who="Dad", pid=dad.id, path="webrtc")
was = lv.talking_now
lv.speaking = True
ic.talk_state(s, lv, was)
ck("talk: the start fires one `talk` event with the camera and the name",
   ic.events == [("talk", {"entity_id": CAM, "who": "Dad"})])
ck("talk: ... writes the line and alerts (talked)", ic.talks == [lv.id])
ck("talk: ... and the sensors hear of it", pokes == ["s-1"])
ic.talk_state(s, lv, lv.talking_now)
ck("talk: still talking on the next ping: nothing new", len(ic.events) == 1 and pokes == ["s-1"])
was = lv.talking_now
lv.speaking = False
ic.talk_state(s, lv, was)
ck("talk: the stop reaches the sensors, without an event", len(ic.events) == 1 and pokes == ["s-1", "s-1"])
was = lv.talking_now
lv.speaking = True
ic.talk_state(s, lv, was)
ck("talk: talking again is a new `talk` event", [e[0] for e in ic.events] == ["talk", "talk"])
pokes.clear()
ic.end(lv.id, "closed")
ck("end: a live view that ends tells the sensors", pokes == ["s-1"])
ck("end: ... and is no longer counted",
   V.derive("s-1", dad.id, 0, list(ic.reg.lives.values())) == ("away", None))
lv2 = ic.reg.open("s-1", CAM, "watch", "h", T0, who="Dad", pid=dad.id, path=None)
lv2.speaking = True
pokes.clear()
ic.talk_state(s, lv2, False)
ck("talk: a watch-only live view never fires `talk`",
   [e[0] for e in ic.events if e[0] == "talk"] == ["talk", "talk"] and pokes == [])
ic2 = TestIntercom(st)
hass.data.clear()
lv3 = ic2.reg.open("s-1", CAM, "talk", "h", T0, pid=dad.id, path="webrtc")
lv3.speaking = True
ic2.talk_state(s, lv3, False)
ck("talk: without the sensors set up it still fires and does not fail", [e[0] for e in ic2.events] == ["talk"])

bad = [n for n, ok in results if not ok]
print(f"{len(results) - len(bad)} of {len(results)}")
sys.exit(1 if bad else 0)
