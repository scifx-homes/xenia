"""Checks for the Xenia intercom (intercom.py and its grant.py seam). No Home Assistant needed.

    python tools/check_intercom.py

Covers: who may start live video or talk, the rewrite of a watch-only offer, the
camera's answer check, candidates, the relay (TURN) list, the limits, every
reason a live view ends, the teardown on a change to the share, and doorbells.
And how talk is routed: only over WebRTC, where Home Assistant's own two-way audio
works (the Reolink path through the Reolink integration's connection is gone since 1.0.3).
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")

# A bare package, so `from . import grant` inside intercom.py works without
# running the integration's __init__ (which needs Home Assistant).
pkg = types.ModuleType("xenia_ic")
pkg.__path__ = [PKG]
sys.modules["xenia_ic"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_ic." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
I = _load("intercom")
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


def raises(fn, exc=ValueError):
    try:
        fn()
    except exc:
        return True
    return False


T0 = 1_800_000_000.0
CAM = "camera.front_door"
CAM2 = "camera.garden"


def share(ents, **kw):
    s = G.Share(id=kw.pop("id", "s1"), label="Visit", kind=G.KIND_ANY,
                entities=[G.Scoped(entity_id=e, access=a) for e, a in ents],
                secret_sha256=G.hash_secret("k"), created=T0, valid_from=T0 - 10, **kw)
    return s


# ================================================================== 1. access levels (grant seam)
ck("grant: watch and talk are access levels", {"watch", "talk"} <= set(G.ACCESS_LEVELS))
ck("grant: view and control still are", {"view", "control"} <= set(G.ACCESS_LEVELS))
ck("grant: watch on a light is refused", raises(lambda: G.check_scoping(share([("light.hall", "watch")]))))
ck("grant: talk on a lock is refused", raises(lambda: G.check_scoping(
    share([("lock.front", "talk")], auth=True))))
ck("grant: talk without sign-in is refused", raises(lambda: G.check_scoping(share([(CAM, "talk")]))))
s_ok = share([(CAM, "talk")], auth=True)
G.add_person(s_ok, "Sam", "12345678", T0)
ck("grant: talk with sign-in is fine", not raises(lambda: G.check_scoping(s_ok)))
ck("grant: watch without sign-in is fine", not raises(lambda: G.check_scoping(share([(CAM, "watch")]))))
pub = share([(CAM, "watch")])
pub.public = True
ck("grant: a public link with watch is refused", raises(lambda: G.check_public(pub)))
pub2 = share([(CAM, "talk"), ("light.hall", "control")])
G.make_public(pub2)
ck("grant: making a share public drops live to a picture",
   all(e.access == "view" for e in pub2.entities))
ck("grant: actions_for watch/talk is nothing to press", G.actions_for(CAM, "talk") == [] and
   G.actions_for(CAM, "watch") == [])
ck("grant: judge_action refuses a camera at talk (view_only)",
   refused(lambda: G.judge_action(share([(CAM, "talk")], auth=True), CAM, "turn_on"), "view_only"))
sig_a = share([(CAM, "watch")]).signed_part()
sig_b = share([(CAM, "talk")]).signed_part()
ck("grant: the level is signed (watch and talk sign differently)", sig_a != sig_b)
st_proj = G.project_state(CAM, "idle", {"friendly_name": "Door"}, None, "talk")
ck("grant: the page is told the level, nothing else", st_proj["access"] == "talk" and
   "ice" not in str(st_proj).lower())

# ================================================================== 2. who may start live
s_view = share([(CAM, "view")])
s_watch = share([(CAM, "watch"), ("light.hall", "control")])
s_talk = share([(CAM, "talk")], auth=True)
ck("live: picture-only camera is refused (no_live)", refused(lambda: I.judge_live(s_view, CAM), "no_live"))
ck("live: watch is allowed as watch", I.judge_live(s_watch, CAM) == "watch")
ck("live: talk is allowed as talk", I.judge_live(s_talk, CAM) == "talk")
ck("live: a camera not in the share is refused", refused(lambda: I.judge_live(s_watch, CAM2), "out_of_scope"))
ck("live: a light is never live", refused(lambda: I.judge_live(s_watch, "light.hall"), "no_live"))
ck("live: a camera no longer bound to its device is refused",
   refused(lambda: I.judge_live(s_watch, CAM, bound={"light.hall"}), "out_of_scope"))
ck("live: a paused share is refused", refused(lambda: I.judge_live(s_watch, CAM, paused=True), "paused"))
s_pubw = share([(CAM, "watch")])
s_pubw.public = True
ck("live: a public share never goes live, even if stored as watch",
   refused(lambda: I.judge_live(s_pubw, CAM), "no_live"))
s_stats = share([(CAM, "watch")])
s_stats.stats_only = {"every": "hour", "hours": 24}
ck("live: a summaries share never goes live", refused(lambda: I.judge_live(s_stats, CAM), "no_live"))
ck("live: a refusal carries a sentence", "not live video" in I.refused("no_live").say)

# ================================================================== 3. the offer
OFFER = "\r\n".join([
    "v=0", "o=- 4611731400430051336 2 IN IP4 127.0.0.1", "s=-", "t=0 0",
    "a=group:BUNDLE 0 1", "a=extmap-allow-mixed", "a=msid-semantic: WMS stream1",
    "m=video 9 UDP/TLS/RTP/SAVPF 96 97", "c=IN IP4 0.0.0.0", "a=rtcp:9 IN IP4 0.0.0.0",
    "a=ice-ufrag:abcd", "a=ice-pwd:abcdefghijklmnopqrstuvwx", "a=fingerprint:sha-256 00:11",
    "a=setup:actpass", "a=mid:0", "a=recvonly", "a=rtcp-mux", "a=rtpmap:96 VP8/90000",
    "a=rtpmap:97 H264/90000",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111 0", "c=IN IP4 0.0.0.0", "a=rtcp:9 IN IP4 0.0.0.0",
    "a=ice-ufrag:abcd", "a=ice-pwd:abcdefghijklmnopqrstuvwx", "a=fingerprint:sha-256 00:11",
    "a=setup:actpass", "a=mid:1", "a=sendrecv", "a=msid:stream1 track-mic", "a=rtcp-mux",
    "a=rtpmap:111 opus/48000/2", "a=rtpmap:0 PCMU/8000",
    "a=ssrc:1001 cname:abcd", "a=ssrc:1001 msid:stream1 track-mic",
    "a=candidate:1 1 udp 2122260223 192.168.1.20 50000 typ host", "",
])
ck("offer: a browser offer is accepted", I.check_offer(OFFER) == OFFER)
w = I.rewrite_offer(OFFER, talk=False)
ck("offer: watch-only -> audio recvonly", I.directions(w) == [("video", "recvonly"), ("audio", "recvonly")])
ck("offer: watch-only -> no outgoing stream ids (msid/ssrc) left", not re.search(r"(?m)^a=(msid|ssrc)", w))
ck("offer: watch-only keeps codecs, ICE and DTLS lines", all(x in w for x in (
    "a=rtpmap:111 opus/48000/2", "a=ice-ufrag:abcd", "a=fingerprint:sha-256 00:11", "a=candidate:1 1 udp")))
ck("offer: watch-only keeps one direction line per section",
   all(len(re.findall(r"(?m)^a=(sendrecv|sendonly|recvonly|inactive)\r?$", sec)) == 1
       for sec in w.split("m=")[1:]))
t = I.rewrite_offer(OFFER, talk=True)
ck("offer: talk keeps audio sendrecv, video recvonly",
   I.directions(t) == [("video", "recvonly"), ("audio", "sendrecv")])
ck("offer: talk keeps the microphone's stream id", "a=msid:stream1 track-mic" in t)
send_only = OFFER.replace("a=sendrecv", "a=sendonly")
ck("offer: a send-only microphone without talk becomes inactive",
   dict(I.directions(I.rewrite_offer(send_only, False)))["audio"] == "inactive")
vid_send = OFFER.replace("a=recvonly", "a=sendrecv")
ck("offer: video the phone tries to send is never sent, even with talk",
   dict(I.directions(I.rewrite_offer(vid_send, True)))["video"] == "recvonly")
no_dir = OFFER.replace("a=sendrecv\r\n", "")
ck("offer: an audio section without a direction (= sendrecv) becomes recvonly",
   dict(I.directions(I.rewrite_offer(no_dir, False)))["audio"] == "recvonly")
sess_dir = OFFER.replace("a=sendrecv\r\n", "").replace("a=recvonly\r\n", "").replace(
    "a=extmap-allow-mixed", "a=extmap-allow-mixed\r\na=sendrecv")
rw = I.rewrite_offer(sess_dir, False)
ck("offer: a session-level sendrecv cannot leak into a section",
   I.directions(rw) == [("video", "recvonly"), ("audio", "recvonly")] and
   not re.search(r"(?m)^a=sendrecv", rw.split("m=")[0]))
lf = OFFER.replace("\r\n", "\n")
ck("offer: LF-only offers are handled the same", I.directions(I.rewrite_offer(lf, False))[1] == ("audio", "recvonly"))
dc = OFFER + "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=mid:2\r\na=sctp-port:5000\r\n"
ck("offer: a data channel section is left as it is", "m=application 9 UDP/DTLS/SCTP webrtc-datachannel"
   in I.rewrite_offer(dc, False) and I.directions(I.rewrite_offer(dc, False))[2] == ("application", "sendrecv"))
ck("offer: not a string is refused", refused(lambda: I.check_offer({"x": 1}), "bad_offer"))
ck("offer: empty is refused", refused(lambda: I.check_offer(""), "bad_offer"))
ck("offer: not SDP is refused", refused(lambda: I.check_offer("hello\r\nm=audio 9 x 0"), "bad_offer"))
ck("offer: no audio or video is refused", refused(lambda: I.check_offer(
    "v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"), "bad_offer"))
ck("offer: too big is refused", refused(lambda: I.check_offer(OFFER + "a=x\r\n" * 10000), "bad_offer"))
ck("offer: too many sections is refused", refused(lambda: I.check_offer(
    "v=0\r\n" + "m=audio 9 UDP/TLS/RTP/SAVPF 0\r\n" * 7), "bad_offer"))
ck("offer: a NUL byte is refused", refused(lambda: I.check_offer(OFFER + "\x00"), "bad_offer"))

ANSWER_OK = "v=0\r\ns=-\r\nm=video 9 X 96\r\na=sendonly\r\nm=audio 9 X 111\r\na=sendonly\r\n"
ANSWER_BAD = "v=0\r\ns=-\r\nm=video 9 X 96\r\na=sendonly\r\nm=audio 9 X 111\r\na=sendrecv\r\n"
ck("answer: a camera that only sends is fine for watch", I.answer_ok(ANSWER_OK, False))
ck("answer: a camera asking to receive sound on watch is refused", not I.answer_ok(ANSWER_BAD, False))
ck("answer: a camera receiving sound is fine for talk", I.answer_ok(ANSWER_BAD, True))
ck("answer: not SDP is refused", not I.answer_ok("nope", True) and not I.answer_ok(None, False))

# ================================================================== 4. candidates
ck("cand: a host candidate passes", I.clean_candidate(
    {"candidate": "candidate:1 1 udp 1 10.0.0.2 5000 typ host", "sdpMid": "0", "sdpMLineIndex": 0})
   == {"candidate": "candidate:1 1 udp 1 10.0.0.2 5000 typ host", "sdpMid": "0", "sdpMLineIndex": 0})
ck("cand: end-of-candidates (empty) passes", I.clean_candidate({"candidate": "", "sdpMid": "0"}) is not None)
ck("cand: a=candidate: prefix is trimmed", I.clean_candidate({"candidate": "a=candidate:1 1 udp 1 h 1 typ host"})
   ["candidate"].startswith("candidate:"))
ck("cand: no mid or index gets index 0", I.clean_candidate({"candidate": "candidate:x"})["sdpMLineIndex"] == 0)
ck("cand: a newline (SDP injection) is refused", I.clean_candidate(
    {"candidate": "candidate:1\r\na=sendrecv"}) is None)
ck("cand: other text is refused", I.clean_candidate({"candidate": "a=sendrecv"}) is None)
ck("cand: too long is refused", I.clean_candidate({"candidate": "candidate:" + "x" * 600}) is None)
ck("cand: a bad index is refused", I.clean_candidate({"candidate": "candidate:x", "sdpMLineIndex": 99}) is None
   and I.clean_candidate({"candidate": "candidate:x", "sdpMLineIndex": True}) is None)
ck("cand: not a dict is refused", I.clean_candidate("candidate:x") is None)

# ================================================================== 5. the relay list (TURN)
CFG = {"configuration": {"iceServers": [
    {"urls": ["stun:stun.example.net:3478"]},
    {"urls": ["turn:turn.example.net:3478?transport=udp", "turns:turn.example.net:443?transport=tcp"],
     "username": "u-short", "credential": "c-short"},
    {"urls": "stun:one.example.net"},
    {"urls": ["http://not-ice.example.net"]},
    "junk"]}, "dataChannel": "x"}
ice = I.ice_servers(CFG)
ck("ice: stun and turn kept, credentials only where given", ice == [
    {"urls": ["stun:stun.example.net:3478"]},
    {"urls": ["turn:turn.example.net:3478?transport=udp", "turns:turn.example.net:443?transport=tcp"],
     "username": "u-short", "credential": "c-short"},
    {"urls": ["stun:one.example.net"]}])
ck("ice: nothing else from the configuration is passed on", "dataChannel" not in str(ice))
ck("ice: an empty or broken configuration gives nothing", I.ice_servers({}) == [] and I.ice_servers(None) == [])
ck("ice: at most a handful of servers", len(I.ice_servers({"configuration": {"iceServers":
                                                              [{"urls": "stun:a"}] * 50}})) == I.MAX_ICE_SERVERS)
# TURN gating, by reading the code: only the live-start route asks the camera for its
# client configuration, after judging; no other route names ICE servers at all.
src_http = open(os.path.join(PKG, "http.py"), encoding="utf-8").read()
src_ws = open(os.path.join(PKG, "ws.py"), encoding="utf-8").read()
src_ic = open(os.path.join(PKG, "intercom.py"), encoding="utf-8").read()
ck("ice: /state, /home, /events and the panel never carry ICE servers",
   not re.search(r"ice_?servers|iceServers|webrtc_client_configuration", src_http + src_ws, re.I))
calls = [m.start() for m in re.finditer(r"async_get_webrtc_client_configuration\(\)", src_ic)]
start_view = src_ic.index("class LiveStartView")
judged = src_ic.index("judge_live(share, eid", start_view)
opened = src_ic.index("ic.reg.open(", start_view)
ck("ice: asked for in one place only, in the live-start route", len(calls) == 1 and calls[0] > start_view
   and calls[0] < src_ic.index("class LiveSessionView"))
ck("ice: only after the holder was judged and the live view counted", judged < opened < calls[0])

# ================================================================== 6. limits
R = I.Registry()
a = R.open("s1", CAM, "watch", "", T0)
b = R.open("s1", CAM, "watch", "", T0)
ck("limit: a third live view on one share is refused (2 per share)",
   refused(lambda: R.open("s1", CAM, "watch", "", T0), "live_full"))
c = R.open("s2", CAM, "watch", "", T0)
d = R.open("s3", CAM, "watch", "", T0)
ck("limit: a fifth live view on the home is refused (4 per home)",
   refused(lambda: R.open("s4", CAM, "watch", "", T0), "live_full"))
R.end(a.id, "closed")
ck("limit: one ending frees a place", R.open("s4", CAM, "watch", "", T0) is not None)
ck("limit: busy is a 503 with a sentence", (lambda e: e.http == 503 and "busy" in e.say)(I.refused("live_full", 503)))
ck("ids: a live view id is long and random", len(b.id) >= 30 and b.id != c.id)
ck("ids: what other pages see is not the id", I.public_id(b.id) != b.id and len(I.public_id(b.id)) == 16)
R2 = I.Registry()
x = R2.open("s1", CAM, "talk", "h-sam", T0)
ck("holder: another session cannot use Sam's live view", refused(lambda: R2.get(x.id, "s1", "h-riley"), "live_ended"))
ck("holder: another share cannot use it", refused(lambda: R2.get(x.id, "s2", "h-sam"), "live_ended"))
ck("holder: Sam can", R2.get(x.id, "s1", "h-sam") is x)
ck("holder: Sam's earlier view of the same camera is found to be replaced", R2.stale_of("s1", "h-sam", CAM) == [x])
ck("holder: without sign-in nothing is replaced (others look the same)", R2.stale_of("s1", "", CAM) == [])
R2.end(x.id, "time_up")
try:
    R2.get(x.id, "s1", "h-sam")
    why = None
except G.Refused as e:
    why = (e.code, e.http, e.extra.get("live_code"), e.say)
ck("ended: a late ping hears why (time_up, 410)", why and why[0] == "time_up" and why[1] == 410
   and "10 minutes" in why[3])
for i in range(I.TOMBSTONES + 5):
    R2.end(R2.open("s9", CAM, "watch", "", T0).id, "closed")
ck("ended: the list of ended views stays bounded", len(R2.ended) <= I.TOMBSTONES)

# ================================================================== 7. when a live view ends
def fresh(acc="watch", auth=False):
    s = share([(CAM, acc), ("light.hall", "control")], auth=auth)
    p = G.add_person(s, "Sam", "12345678", T0) if auth else None
    tok, _ = G.sign_in(s, "12345678", T0) if auth else (None, None)
    lv = I.Live(id="L1", share_id=s.id, entity_id=CAM, access=acc, holder=I.holder_of(tok),
                started=T0, last=T0)
    return s, p, tok, lv


s, p, tok, lv = fresh()
ck("still: fine at first", I.judge_still(s, lv, T0 + 5) is None)
ck("still: share deleted -> revoked", I.judge_still(None, lv, T0 + 5) == "revoked")
s.revoked = T0 + 1
ck("still: share turned off -> revoked", I.judge_still(s, lv, T0 + 5) == "revoked")
s, p, tok, lv = fresh()
s.until = T0 + 3
ck("still: share ended -> expired", I.judge_still(s, lv, T0 + 5) == "expired")
s, p, tok, lv = fresh()
ck("still: paused -> paused", I.judge_still(s, lv, T0 + 5, paused=True) == "paused")
s.entities = [e for e in s.entities if e.entity_id != CAM]
ck("still: camera taken out of the share -> out_of_scope", I.judge_still(s, lv, T0 + 5) == "out_of_scope")
s, p, tok, lv = fresh()
s.entities[0].access = "view"
ck("still: camera set back to picture only -> out_of_scope", I.judge_still(s, lv, T0 + 5) == "out_of_scope")
s, p, tok, lv = fresh()
ck("still: camera no longer bound to its device -> out_of_scope",
   I.judge_still(s, lv, T0 + 5, bound={"light.hall"}) == "out_of_scope")
s, p, tok, lv = fresh("talk", auth=True)
ck("still (talk): fine at first", I.judge_still(s, lv, T0 + 5) is None)
s.entities[0].access = "watch"
ck("still: talk lowered to watch -> ends (start again as watch)", I.judge_still(s, lv, T0 + 5) == "no_talk")
s, p, tok, lv = fresh("talk", auth=True)
G.remove_person(s, p.id, T0 + 2)
ck("still: person removed -> signed_out", I.judge_still(s, lv, T0 + 5) == "signed_out")
s, p, tok, lv = fresh("talk", auth=True)
G.sign_out(s, tok)
ck("still: signed out -> signed_out", I.judge_still(s, lv, T0 + 5) == "signed_out")
s, p, tok, lv = fresh("talk", auth=True)
lv.holder = ""
ck("still: a sign-in share with no holder -> signed_out", I.judge_still(s, lv, T0 + 5) == "signed_out")
s, p, tok, lv = fresh("talk", auth=True)
# Sam's window: Mondays 09:00-10:00 UTC. T0 (2027-01-15) is a Friday.
p.windows = [{"days": ["mon"], "from": "09:00", "to": "10:00"}]
ck("still: person's window closed -> outside_window", I.judge_still(s, lv, T0 + 5, zone="UTC") == "outside_window")
s, p, tok, lv = fresh()
ck("still: 44 s without a ping is fine", I.judge_still(s, lv, T0 + 44) is None)
ck("still: 46 s without a ping -> silent", I.judge_still(s, lv, T0 + 46) == "silent")
lv.last = T0 + 599
ck("still: 9:59 with pings is fine", I.judge_still(s, lv, T0 + 599) is None)
ck("still: 10 minutes -> time_up", I.judge_still(s, lv, T0 + 600) == "time_up")
s, p, tok, lv = fresh()
s.home_only = True
s.home_key = "aa" * 32
ck("still: the owner now requires the home -> home_only", I.judge_still(s, lv, T0 + 5) == "home_only")
# 1.0.2: a new link ends a live view started on the old one, with or without sign-in
for _auth in (False, True):
    s, p, tok, lv = fresh("talk" if _auth else "watch", auth=_auth)
    lv.link = s.secret_sha256
    ck("still: on the share's own link it goes on (%s)" % ("codes" if _auth else "no codes"),
       I.judge_still(s, lv, T0 + 5) is None)
    G.new_link(s, T0 + 2)
    ck("still: New link ends it -> new_link (%s)" % ("codes" if _auth else "no codes"),
       I.judge_still(s, lv, T0 + 5) == "new_link")
s, p, tok, lv = fresh()
lv.link = s.secret_sha256
s.revoked = T0 + 1
G.new_link(s, T0 + 2)
s.revoked = None
ck("still: Turn on with a new link does not bring back a view from before -> new_link",
   I.judge_still(s, lv, T0 + 5) == "new_link")
ck("still: the new link's sentence says so", "new link" in I.say("new_link"))
ck("still: every end reason has a sentence", all(I.say(c) for c in (
    "revoked", "expired", "paused", "out_of_scope", "no_talk", "signed_out", "outside_window", "silent",
    "time_up", "home_only", "closed", "camera_gone", "replaced", "new_link")))


# ================================================================== 8. teardown through the Intercom
class FakeCam:
    def __init__(self):
        self.closed = []
        self.is_on = True

    def close_webrtc_session(self, sid):
        self.closed.append(sid)


class FakeStore:
    def __init__(self, shares):
        self.shares = {s.id: s for s in shares}
        self.lines = []
        self.subs = []

    def subscribe(self, cb):
        self.subs.append(cb)
        return lambda: self.subs.remove(cb)

    def changed(self, sid):
        for cb in list(self.subs):
            cb(sid)

    def log(self, what, sid, **kw):
        self.lines.append((what, sid, {k: v for k, v in kw.items() if v is not None}))

    def note(self, what, share, **kw):
        self.log(what, share.id, **kw)


class FakeHass:
    class config:
        time_zone = "UTC"


class TestIntercom(I.Intercom):
    def __init__(self, st, cam):
        super().__init__(FakeHass(), st)
        self.cam = cam
        self.paused = set()
        self.unbound = set()
        self.events = []
        self.device = {"dev1": {CAM}}

    def _cam(self, entity_id, need_on=True):
        return self.cam if entity_id in (CAM, CAM2) and (self.cam.is_on or not need_on) else None

    def _bound(self, share):
        return {e.entity_id for e in share.entities} - self.unbound

    def _paused(self, share):
        return share is not None and share.id in self.paused

    def _announce(self, share, what, **extra):
        self.events.append((share.id, what, extra))

    def _cams_of_device(self, device_id):
        return self.device.get(device_id, set())


now = [T0]
I._now = lambda: now[0]
G_now = G.now
G.now = lambda: now[0]

s1 = share([(CAM, "watch"), (CAM2, "watch")], id="s1")
s2 = share([(CAM, "talk")], id="s2", auth=True)
G.add_person(s2, "Jordan", "87654321", T0)
tokj, _ = G.sign_in(s2, "87654321", T0)
st = FakeStore([s1, s2])
cam = FakeCam()
ic = TestIntercom(st, cam)
ic.st.subscribe(ic._share_changed)          # what start() does, without Home Assistant
heard = []
unsub = ic.listen("s1", lambda k, d: heard.append((k, d)))


def open_live(sid, eid, acc, holder=""):
    lv = ic.reg.open(sid, eid, acc, holder, now[0])
    lv.ha_sid = "ha-" + lv.id[:6]
    return lv


l1 = open_live("s1", CAM, "watch")
l2 = open_live("s2", CAM, "talk", I.holder_of(tokj))
ic.rejudge()
ck("teardown: nothing ends while all is well", len(ic.reg.lives) == 2 and not cam.closed)
s1.revoked = now[0]
st.changed("s1")
ck("teardown: turning the share off closes its live view at once", l1.id not in ic.reg.lives
   and cam.closed == [l1.ha_sid])
ck("teardown: ...and only that share's", l2.id in ic.reg.lives)
ck("teardown: the camera session is closed with Home Assistant's own id", cam.closed[0].startswith("ha-"))
ck("teardown: the page is told, without the live view's id", heard and heard[-1][0] == "live_end"
   and heard[-1][1]["code"] == "revoked" and heard[-1][1]["session"] == I.public_id(l1.id)
   and l1.id not in str(heard))
ck("teardown: one activity line with how long and why", any(
    w == "live_end" and sid == "s1" and kw.get("why") == "revoked" and "seconds" in kw for w, sid, kw in st.lines))
ck("teardown: the Logbook event is fired", any(e[1] == "live_end" for e in ic.events))
ck("teardown: a late ping on it hears 'revoked'", refused(lambda: ic.reg.get(l1.id, "s1", ""), "revoked"))
ic.paused.add("s2")
st.changed("s2")
ck("teardown: pausing the share closes it", l2.id not in ic.reg.lives and ic.reg.ended[l2.id] == "paused")
ic.paused.clear()
l3 = open_live("s2", CAM, "talk", I.holder_of(tokj))
G.remove_person(s2, s2.people[0].id, now[0])
st.changed("s2")
ck("teardown: removing the person closes it", ic.reg.ended.get(l3.id) == "signed_out")
s3 = share([(CAM, "watch")], id="s3")
st.shares["s3"] = s3
l4 = open_live("s3", CAM, "watch")
now[0] += 30
ic.rejudge()
ck("teardown: 30 s without a ping is fine", l4.id in ic.reg.lives)
now[0] += 20
ic.rejudge()
ck("teardown: 50 s without a ping closes it (the 5 s timer)", ic.reg.ended.get(l4.id) == "silent")
l5 = open_live("s3", CAM, "watch")
for _ in range(I.MAX_S // I.PING_S):
    now[0] += I.PING_S
    l5.last = now[0]
    ic.rejudge()
ck("teardown: pinging every 20 s still ends at 10 minutes", ic.reg.ended.get(l5.id) == "time_up")
l6 = open_live("s3", CAM, "watch")
cam.is_on = False
ic.rejudge()
ck("teardown: the camera switched off closes it", ic.reg.ended.get(l6.id) == "camera_gone")
cam.is_on = True
l7 = open_live("s3", CAM, "watch")
ic.unbound.add(CAM)
ic.rejudge()
ck("teardown: the camera's name now used by another device closes it", ic.reg.ended.get(l7.id) == "out_of_scope")
ic.unbound.clear()
l8 = open_live("s3", CAM, "watch")
s3.until = now[0] - 1
ic.rejudge()
ck("teardown: the share's end time closes it", ic.reg.ended.get(l8.id) == "expired")
s3.until = None
l9 = open_live("s3", CAM, "watch")
ic.stop()
ck("teardown: unloading Xenia closes every live view", not ic.reg.lives and ic.reg.ended.get(l9.id) == "closed")


class Boom(TestIntercom):
    def why_end(self, lv, t=None):
        raise RuntimeError("judge broke")


ib = Boom(FakeStore([share([(CAM, "watch")], id="s5")]), FakeCam())
lb = ib.reg.open("s5", CAM, "watch", "", now[0])
ib.rejudge()
ck("teardown: a judge that fails closes the live view (fails closed)", lb.id not in ib.reg.lives)

# ================================================================== 9. doorbells
ck("ring: a doorbell event entity's new timestamp rings",
   I.is_ring("event", "2026-12-04T10:00:00", "2026-12-04T10:05:00", "doorbell", None))
ck("ring: the event entity coming back from unavailable does not",
   not I.is_ring("event", "unavailable", "2026-12-04T10:05:00", "doorbell", None))
ck("ring: first state after start (no old state) does not", not I.is_ring("event", None, "2026", "doorbell", None))
ck("ring: a button event entity does not", not I.is_ring("event", "a", "b", "button", None))
ck("ring: a visitor sensor (Reolink) going on rings", I.is_ring("binary_sensor", "off", "on", None, "visitor"))
ck("ring: ...going off does not", not I.is_ring("binary_sensor", "on", "off", None, "visitor"))
ck("ring: a motion sensor does not", not I.is_ring("binary_sensor", "off", "on", "motion", "motion"))
ck("ring: going unavailable does not", not I.is_ring("event", "a", "unavailable", "doorbell", None))

now[0] = T0 + 5000
sa = share([(CAM, "watch")], id="ra")
sb = share([(CAM, "view")], id="rb")                    # picture only: no ring
sc_ = share([("event.front_bell", "view"), (CAM2, "watch")], id="rc")   # bell shared next to another camera
sd = share([(CAM, "watch")], id="rd")
sd.revoked = T0
st2 = FakeStore([sa, sb, sc_, sd])
ir = TestIntercom(st2, FakeCam())
rings = {k: [] for k in ("ra", "rb", "rc", "rd")}
for k in rings:
    ir.listen(k, lambda kind, data, k=k: rings[k].append((kind, data)))
n = ir.ring("event.front_bell", "dev1")
ck("ring: reaches a share watching that doorbell's camera", rings["ra"] and rings["ra"][0][0] == "ring"
   and rings["ra"][0][1]["entity_id"] == CAM)
ck("ring: not a share with a picture only", not rings["rb"])
ck("ring: a share holding the bell itself rings its live camera", rings["rc"] and rings["rc"][0][1]["entity_id"] == CAM2)
ck("ring: not a share that was turned off", not rings["rd"])
ck("ring: counted per share", n == 2)
ir.ring("event.front_bell", "dev1")
ck("ring: a second press within 10 s is not sent again", len(rings["ra"]) == 1)
now[0] += 11
ir.ring("event.front_bell", "dev1")
ck("ring: after 10 s it is", len(rings["ra"]) == 2)
ck("ring: written to the share's activity", any(w == "ring" and sid == "ra" for w, sid, _ in st2.lines))
ck("ring: carries only the camera and the time", set(rings["ra"][0][1]) == {"entity_id", "at"})
ir.paused.add("ra")
now[0] += 11
ir.ring("event.front_bell", "dev1")
ck("ring: not to a paused share", len(rings["ra"]) == 2)

G.now = G_now
# ================================================================== 10. the seams are marked
for f, mark in (("__init__.py", "# intercom-seam"), ("http.py", "# intercom-seam"), ("grant.py", "# intercom-seam"),
                ("www/share.js", "// intercom-seam"), ("www/panel.js", "// intercom-seam"),
                ("www/share.html", "intercom-seam")):
    txt = open(os.path.join(PKG, f), encoding="utf-8").read()
    ck(f"seam: {f} marks its intercom lines", mark in txt)

ck("seam: the share page allows no WebSocket (talk is WebRTC only)",
   "wss://" not in open(os.path.join(PKG, "http.py"), encoding="utf-8").read())

# ================================================================== 11. talk goes over WebRTC only
ck("route: talk + Home Assistant two-way audio -> 'webrtc'", I.talk_path(True, True) == "webrtc")
ck("route: talk, no two-way audio in Home Assistant -> None (no Talk button)", I.talk_path(True, False) is None)
ck("route: watch never talks", I.talk_path(False, True) is None and I.talk_path(False, False) is None)
_lv = I.Live(id="L", share_id="s", entity_id="camera.side_door", access="talk", holder="h", started=0, last=0,
             path="webrtc")
ck("route: talk over webrtc lets the offer send sound", _lv.webrtc_talk)
_lv.speaking = True
ck("route: the page's microphone on over webrtc is talking", _lv.talking_now)
_ln = I.Live(id="L1", share_id="s", entity_id="camera.side_door", access="talk", holder="h", started=0, last=0,
             path=None)
_ln.speaking = True
ck("route: talk access on a camera without two-way audio: no sound out, never talking",
   not _ln.webrtc_talk and not _ln.talking_now)
ck("route: its offer's audio is rewritten receive-only", dict(I.directions(I.rewrite_offer(
    "v=0\r\nm=audio 9 X 111\r\na=sendrecv\r\na=msid:s t\r\n", _ln.webrtc_talk)))["audio"] == "recvonly")
_src = open(os.path.join(PKG, "intercom.py"), encoding="utf-8").read()
ck("route: the offer rewrite and the answer check use webrtc_talk, not talk",
   "rewrite_offer(check_offer(body.get(\"offer\")), lv.webrtc_talk)" in _src
   and "answer_ok(got.get(\"answer\"), lv.webrtc_talk)" in _src)
ck("route: no talk WebSocket, ticket or stream path is left",
   all(x not in _src for x in ("_talk_socket", "new_ticket", "TalkRun", "WebSocketResponse", '"stream"', "reolink_talk")))
ck("route: the live view starts with talk decided by two-way audio, never behind a Reolink NVR",
   "path = talk_path(acc == G.ACCESS_TALK, _two_way(cam) and not _behind_nvr(hass, eid))" in _src)
ck("nvr: a Reolink camera reached through an NVR is an NVR channel", I.nvr_channel("reolink", "dev-nvr") is True)
ck("nvr: a Reolink camera on its own is not", I.nvr_channel("reolink", None) is False and I.nvr_channel("reolink", "") is False)
ck("nvr: another camera through a hub is not judged by this rule", I.nvr_channel("onvif", "dev-hub") is False)
ck("nvr: read from Home Assistant's public registries only",
   "entity_registry as er" in _src and "device_registry as dr" in _src and "runtime_data" not in _src)
_js = open(os.path.join(PKG, "www", "intercom.js"), encoding="utf-8").read()
ck("page: Talk is shown only for talk over webrtc", "c.talkBtn.hidden = !(c.sess && c.sess.talk === 'webrtc');" in _js)
import json  # noqa: E402
_en = json.load(open(os.path.join(PKG, "www", "i18n", "en.json"), encoding="utf-8"))   # the page's words
ck("page: says plainly when talking back isn't available",
   'hint(c, tr("page_intercom.talking_back_isnt_available_for"))' in _js
   and _en["page_intercom"]["talking_back_isnt_available_for"] == "Talking back isn't available for this camera.")
ck("page: no WebSocket, worklet or /talk call left",
   all(x not in _js for x in ("WebSocket", "audioWorklet", "/talk", "intercom-mic")))
ck("files: reolink_talk.py and intercom-mic.js are gone",
   not os.path.exists(os.path.join(PKG, "reolink_talk.py"))
   and not os.path.exists(os.path.join(PKG, "www", "intercom-mic.js")))

# ================================================================== 11. the levels in the .scifx export
# scifx_home.grants_for: watch, talk and announce each become their own grant, with the
# verbs defs/access.grant.json names for them (pure: no key or folder needed for this part).
import json as _json  # noqa: E402
SH = _load("scifx_home")
_home = SH.ScifxHome.__new__(SH.ScifxHome)
_home.base = "scifx://hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh"
_sd = {"id": "s-1", "label": "Door for Riley", "kind": "any", "public": False, "created": 1_796_600_000.0,
       "valid_from": None, "until": 1_796_700_000.0, "max_uses": None, "uses": 0, "revoked": None,
       "secret": "k" * 43,
       "entities": [{"entity_id": "camera.front", "access": "watch", "domain": "camera", "actions": []},
                    {"entity_id": "camera.side", "access": "talk", "domain": "camera", "actions": []},
                    {"entity_id": "media_player.kitchen", "access": "announce", "domain": "media_player", "actions": []},
                    {"entity_id": "assist_satellite.hall", "access": "announce", "domain": "assist_satellite", "actions": []},
                    {"entity_id": "light.porch", "access": "control", "domain": "light", "actions": ["turn_on"]}],
       "opens_on": {}, "presence": False, "stats_only": {}, "windows": []}
_things = {e["entity_id"]: "t" + str(i) for i, e in enumerate(_sd["entities"])}
_gs = {g["id"].rsplit("/", 1)[1]: g for g in _home.grants_for(_sd, _things)}
ck("scifx: watch, talk and announce each get their own grant",
   {"s-1-see", "s-1-control", "s-1-watch", "s-1-talk", "s-1-announce"} == set(_gs))
ck("scifx: watch is camera.live on the watched camera only",
   _gs["s-1-watch"]["verbs"] == ["camera.live"] and _gs["s-1-watch"]["things"] == ["scifx://hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh/things/t0"])
ck("scifx: talk is camera.live and camera.talk, and the owner is told",
   _gs["s-1-talk"]["verbs"] == ["camera.live", "camera.talk"] and _gs["s-1-talk"]["things"] == ["scifx://hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh/things/t1"]
   and _gs["s-1-talk"].get("notify"))
ck("scifx: announce is <domain>.announce for each kind of speaker",
   _gs["s-1-announce"]["verbs"] == ["assist_satellite.announce", "media_player.announce"]
   and len(_gs["s-1-announce"]["things"]) == 2)
ck("scifx: the level is named in xenia_limits", all(_gs[f"s-1-{x}"]["xenia_limits"]["level"] == x for x in ("watch", "talk", "announce")))
ck("scifx: control still holds only what can be controlled", _gs["s-1-control"]["things"] == ["scifx://hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh/things/t4"])
with open(os.path.join(HERE, "scifx_schemas", "access.grant.json"), encoding="utf-8") as _fh:
    _verbs = _json.load(_fh)["consequence"]["verbs"]
ck("scifx: every new verb is classified in the format's table (none falls to the default `high`)",
   all(v in _verbs for x in ("watch", "talk", "announce") for v in _gs[f"s-1-{x}"]["verbs"])
   and _verbs["camera.live"] == "private")
ck("scifx: every verb has the schema's verb shape",
   all(re.fullmatch(r"[a-z_]+\.[a-z_]+", v) for g in _gs.values() for v in g["verbs"]))

bad = [n for n, ok in results if not ok]
print(f"{len(results) - len(bad)}/{len(results)} intercom checks passed")
sys.exit(1 if bad else 0)
