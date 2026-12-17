"""Checks for "Speak to the house" (announce.py and its seams). No Home Assistant needed.

    python tools/check_announce.py

Covers: the announce level and where it may be used (grant seams), who may speak and
where, quiet hours, the limits, text cleaning, recordings (type, size, length, decode),
the MP3 the speakers get, the short-lived files and their signed path, how a speaker
is told (Alexa by integration, never by name), the panel and page seams, and that
nothing a person said is written to the activity. PyAV checks run when av is installed
(Home Assistant's own venv has it).
"""
from __future__ import annotations

import importlib.util
import io
import math
import os
import re
import subprocess
import sys
import types
from array import array

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
PKG = os.path.join(ROOT, "custom_components", "xenia")

pkg = types.ModuleType("xenia_an")
pkg.__path__ = [PKG]
sys.modules["xenia_an"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia_an." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("grant")
A = _load("announce")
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


def refusal(fn):
    try:
        fn()
    except G.Refused as e:
        return e
    return None


def raises(fn, exc=ValueError):
    try:
        fn()
    except exc:
        return True
    return False


SAM = G.Person(id="p-sam", name="Sam", code_sha256="x")
JORDAN = G.Person(id="p-jordan", name="Jordan", code_sha256="y")
KITCHEN, LIVING, HALL, ECHO, BED, RADIO = ("media_player.kitchen_speaker", "media_player.living_room_speaker",
                                           "assist_satellite.hall_voice", "media_player.echo_kitchen",
                                           "media_player.bedroom_speaker", "media_player.old_radio")


def share(ents, **kw):
    s = G.Share(id="s-1", label="Visit", kind="any", entities=[G.Scoped(e, a) for e, a in ents],
                secret_sha256="0" * 64, created=0.0, auth=kw.pop("auth", True), people=[SAM, JORDAN], **kw)
    return s


KINDS = {KITCHEN: "player", LIVING: "player", HALL: "satellite", ECHO: "alexa", RADIO: None}
T0 = 1_796_400_000.0          # a fixed moment; 2026-12-04 in UTC
NOON = T0 - (T0 % 86400) + 12 * 3600

print("1. The level and where it may be used")
ck("level: announce is an access level", "announce" in G.ACCESS_LEVELS and G.ACCESS_ANNOUNCE == "announce")
ck("level: view, control, watch, talk still there", {"view", "control", "watch", "talk"} <= set(G.ACCESS_LEVELS))
ck("level: control on a media player gives play/pause, announce gives no actions",
   G.actions_for(KITCHEN, "control") and G.actions_for(KITCHEN, "announce") == [])
s = share([(KITCHEN, "announce"), (HALL, "announce")])
ck("scoping: announce on a media player and a satellite with sign-in is fine", not raises(lambda: G.check_scoping(s)))
ck("scoping: announce on a light is refused",
   raises(lambda: G.check_scoping(share([("light.hall", "announce")]))))
ck("scoping: announce on a camera is refused",
   raises(lambda: G.check_scoping(share([("camera.door", "announce")]))))
ck("scoping: announce without sign-in codes is refused with a sentence",
   raises(lambda: G.check_scoping(share([(KITCHEN, "announce")], auth=False))))
try:
    G.check_scoping(share([(KITCHEN, "announce")], auth=False))
except ValueError as e:
    ck("scoping: ...the sentence says sign-in with codes", "sign-in with codes" in str(e))
ck("scoping: announce on a summaries share is refused",
   raises(lambda: G.check_scoping(share([(KITCHEN, "announce")], stats_only={"every": "hour", "hours": 24}))))
ck("public: a public share with announce is refused",
   raises(lambda: G.check_public(share([(KITCHEN, "announce")], auth=False, public=True))))
pub = share([(KITCHEN, "announce")])
G.make_public(pub)
ck("public: making a share public turns the speaker back to see only",
   pub.entities[0].access == "view" and not raises(lambda: G.check_public(pub)))
ck("co-owner: a co-owned share can't hold announce (all control)",
   raises(lambda: G.check_co_owned(share([(KITCHEN, "announce")], auth=False, co_owner="x"))))
s1 = share([(KITCHEN, "control")])
s2 = share([(KITCHEN, "announce")])
ck("signed: the level is part of the signed share body", s1.signed_part() != s2.signed_part())

print("2. Quiet hours (limits.announce_quiet)")
ck("quiet: '22:00-07:00' is kept", G.clean_limits({"announce_quiet": "22:00-07:00"}) == {"announce_quiet": "22:00-07:00"})
ck("quiet: '7:05-9:00' is written with two digits", G.clean_limits({"announce_quiet": "7:05-9:00"})["announce_quiet"] == "07:05-09:00")
ck("quiet: a bad time is refused", raises(lambda: G.clean_limits({"announce_quiet": "25:00-07:00"})))
ck("quiet: same start and end is refused", raises(lambda: G.clean_limits({"announce_quiet": "07:00-07:00"})))
ck("quiet: no dash is refused", raises(lambda: G.clean_limits({"announce_quiet": "22:00"})))
ck("quiet: empty means none", G.clean_limits({"announce_quiet": ""}) == {})
ck("quiet: is a limit key, so it is signed", "announce_quiet" in G.LIMIT_KEYS)
sq = share([(KITCHEN, "announce")], limits={"announce_quiet": "22:00-07:00"})
ck("quiet: signed body carries it", b"announce_quiet" in sq.signed_part())
ck("quiet: other limits still clean", G.clean_limits({"every": 30, "per_minute": 20, "quiet": True}) ==
   {"every": 30, "per_minute": 20, "quiet": True})
ck("quiet: making public keeps a quiet setting harmlessly", "announce_quiet" in
   G.clean_limits({**G.PUBLIC_LIMITS, "announce_quiet": "22:00-07:00"}))
day = T0 - (T0 % 86400)
ck("in_quiet: 23:30 UTC is inside 22:00-07:00", A.in_quiet("22:00-07:00", day + 23.5 * 3600, "UTC"))
ck("in_quiet: 06:59 is inside", A.in_quiet("22:00-07:00", day + 6 * 3600 + 59 * 60, "UTC"))
ck("in_quiet: 07:00 is outside", not A.in_quiet("22:00-07:00", day + 7 * 3600, "UTC"))
ck("in_quiet: noon is outside", not A.in_quiet("22:00-07:00", NOON, "UTC"))
ck("in_quiet: a daytime window 12:00-13:00 holds noon", A.in_quiet("12:00-13:00", NOON, "UTC"))
ck("in_quiet: the home's time zone counts (noon UTC is 21:00 in Tokyo, inside 20:00-06:00)",
   A.in_quiet("20:00-06:00", NOON, "Asia/Tokyo") and not A.in_quiet("20:00-06:00", NOON, "UTC"))
ck("in_quiet: unknown zone judged in UTC, not skipped", A.in_quiet("12:00-13:00", NOON, "Not/AZone"))
ck("in_quiet: none set", not A.in_quiet(None, NOON, "UTC") and not A.in_quiet("garbage", NOON, "UTC"))
ck("quiet_say: says the hours", A.quiet_say("22:00-07:00") == "Messages are off between 22:00 and 07:00.")

print("3. Who may speak, where")
J = A.judge_announce
s = share([(KITCHEN, "announce"), (HALL, "announce"), (ECHO, "announce"), (LIVING, "control"), (RADIO, "announce")])
tg, sk = J(s, SAM, "all", False, KINDS, t=NOON, zone="UTC")
ck("judge: 'all' is every announce speaker that can take it",
   tg == [KITCHEN, HALL, ECHO] and sk == {RADIO: "cant_take"})
ck("judge: a control-only speaker is not part of 'all'", LIVING not in tg)
ck("judge: a picked speaker", J(s, SAM, [KITCHEN], False, KINDS, t=NOON)[0] == [KITCHEN])
ck("judge: a speaker at control level is out of scope", refused(lambda: J(s, SAM, [LIVING], False, KINDS, t=NOON), "out_of_scope"))
ck("judge: a speaker not in the share is out of scope", refused(lambda: J(s, SAM, [BED], False, KINDS, t=NOON), "out_of_scope"))
ck("judge: one allowed and one not -> refused whole", refused(lambda: J(s, SAM, [KITCHEN, BED], False, KINDS, t=NOON), "out_of_scope"))
ck("judge: nothing picked", refused(lambda: J(s, SAM, [], False, KINDS, t=NOON), "no_speaker"))
ck("judge: junk target", refused(lambda: J(s, SAM, {"x": 1}, False, KINDS, t=NOON), "no_speaker"))
ck("judge: duplicates are folded", J(s, SAM, [KITCHEN, KITCHEN], False, KINDS, t=NOON)[0] == [KITCHEN])
ck("judge: not signed in", refused(lambda: J(s, None, "all", False, KINDS, t=NOON), "sign_in"))
ck("judge: not signed in is 401", (refusal(lambda: J(s, None, "all", False, KINDS, t=NOON)) or G.Refused("x")).http == 401)
nos = share([(KITCHEN, "announce")], auth=False)
ck("judge: a share without sign-in never speaks (even if it got through)",
   refused(lambda: J(nos, None, "all", False, KINDS, t=NOON), "sign_in"))
pubs = share([(KITCHEN, "announce")], public=True)
ck("judge: a public share never speaks", refused(lambda: J(pubs, SAM, "all", False, KINDS, t=NOON), "no_announce"))
vs = share([(KITCHEN, "view")])
ck("judge: a share without announce speakers", refused(lambda: J(vs, SAM, "all", False, KINDS, t=NOON), "no_announce"))
ck("judge: paused share", refused(lambda: J(s, SAM, "all", False, KINDS, paused=True, t=NOON), "paused"))
ck("judge: a speaker that left the device (not bound) is out of scope",
   refused(lambda: J(s, SAM, [KITCHEN], False, KINDS, bound={HALL}, t=NOON), "out_of_scope"))
ck("judge: 'all' leaves out a speaker that is no longer bound", J(s, SAM, "all", False, KINDS, bound={HALL}, t=NOON)[0] == [HALL])
sq = share([(KITCHEN, "announce")], limits={"announce_quiet": "22:00-07:00"})
e = refusal(lambda: J(sq, SAM, "all", False, KINDS, t=day + 23 * 3600, zone="UTC"))
ck("judge: quiet hours refuse with the hours in the sentence",
   e is not None and e.code == "quiet_hours" and "22:00 and 07:00" in e.say and e.extra.get("quiet") == "22:00-07:00")
ck("judge: outside quiet hours it goes", J(sq, SAM, "all", False, KINDS, t=NOON, zone="UTC")[0] == [KITCHEN])
tg, sk = J(s, SAM, "all", True, KINDS, t=NOON)
ck("judge: a voice message to 'all' leaves out the Echo (typed only)", ECHO not in tg and sk.get(ECHO) == "typed_only")
ck("judge: a voice message to the Echo alone is refused typed_only (409)",
   refused(lambda: J(s, SAM, [ECHO], True, KINDS, t=NOON), "typed_only"))
ck("judge: typed text to the Echo is fine", J(s, SAM, [ECHO], False, KINDS, t=NOON)[0] == [ECHO])
ck("judge: a radio without play_media only -> cant_take", refused(lambda: J(s, SAM, [RADIO], False, KINDS, t=NOON), "cant_take"))
ck("judge: more than 20 targets are cut to 20", len(A.judge_announce(
    share([(f"media_player.s{i}", "announce") for i in range(30)]), SAM, [f"media_player.s{i}" for i in range(30)],
    False, {f"media_player.s{i}": "player" for i in range(30)}, t=NOON)[0]) == 20)

print("4. How a speaker is told (by integration, never by name)")
ck("kind: a media player that plays media", A.speaker_kind("media_player", "cast", 512 | 1048576) == "player")
ck("kind: a media player without play_media can't", A.speaker_kind("media_player", "sonos", 16389) is None)
ck("kind: Alexa Media Player by its platform", A.speaker_kind("media_player", "alexa_media", 512) == "alexa")
ck("kind: an Alexa without play_media is still Alexa (typed via notify)", A.speaker_kind("media_player", "alexa_media", 0) == "alexa")
ck("kind: a speaker NAMED Echo or Alexa on another platform is a player",
   A.speaker_kind("media_player", "sonos", 512) == "player")
ck("kind: a satellite with announce", A.speaker_kind("assist_satellite", "esphome", 1) == "satellite")
ck("kind: a satellite without announce can't", A.speaker_kind("assist_satellite", "esphome", 0) is None)
ck("kind: other domains can't", A.speaker_kind("light", "hue", 512) is None)
ck("plan: with the MP3 maker, players and satellites get the clip",
   A.voice_plan("player", "sonos", True) == "clip" and A.voice_plan("satellite", "esphome", True) == "clip")
ck("plan: Alexa is skipped for voice", A.voice_plan("alexa", "alexa_media", True) == "skip")
ck("plan: without the MP3 maker, Cast gets the recording as it is", A.voice_plan("player", "cast", False) == "original")
ck("plan: without it, others say they can't play it", A.voice_plan("player", "sonos", False) == "cant"
   and A.voice_plan("satellite", "esphome", False) == "cant")
ck("plan: a speaker that can't is skipped", A.voice_plan(None, "x", True) == "skip")
ck("plan: judge leaves out 'cant' only when told skip",
   A.judge_announce(s, SAM, [KITCHEN], True, KINDS, t=NOON, plans={KITCHEN: "cant"})[0] == [KITCHEN])

print("5. Text")
ck("text: plain text kept", A.clean_text("Dinner is ready!") == "Dinner is ready!")
ck("text: white space folded, new lines become spaces", A.clean_text("  Come\n\n down\tplease ") == "Come down please")
ck("text: markup characters dropped (no SSML)", A.clean_text("<speak>Hi & <break time='9s'/>bye</speak>") ==
   "speakHi break time='9s'/bye/speak")
ck("text: control and format characters dropped", A.clean_text("Hi\x00 there​‮!") == "Hi there!")
ck("text: 200 characters fine", len(A.clean_text("a" * 200)) == 200)
ck("text: 201 refused, never cut", refused(lambda: A.clean_text("a" * 201), "long_text"))
ck("text: empty refused", refused(lambda: A.clean_text("   "), "empty_text"))
ck("text: punctuation only refused", refused(lambda: A.clean_text("?!..."), "empty_text"))
ck("text: not a string refused", refused(lambda: A.clean_text(None), "empty_text") and refused(lambda: A.clean_text(5), "empty_text"))
ck("text: other scripts kept", A.clean_text("Ужин готов") == "Ужин готов" and A.clean_text("ご飯だよ") == "ご飯だよ")
ck("prefix: 'Message from Sam.'", A.prefix("Sam") == "Message from Sam.")
ck("prefix: a name with markup is cleaned", A.prefix("<Sam>") == "Message from Sam.")
ck("prefix: no name -> someone", A.prefix("") == "Message from someone.")
ck("cant_play sentence", A.cant_play("Riley") == "Riley sent a voice message, but this speaker can't play it.")

print("6. Limits")
L = A.Limiter()
t = NOON
L.take("s-1", "p-sam", t)
e = refusal(lambda: L.take("s-1", "p-sam", t + 5))
ck("limit: a second message within 15 s waits, saying how long", e is not None and e.code == "announce_wait"
   and e.http == 429 and e.extra.get("wait_s") == 10 and "10 s" in e.say)
ck("limit: another person is not held up", refusal(lambda: L.take("s-1", "p-jordan", t + 5)) is None)
ck("limit: another share is not held up", refusal(lambda: L.take("s-2", "p-sam", t + 5)) is None)
ck("limit: after 15 s it goes", refusal(lambda: L.take("s-1", "p-sam", t + 15)) is None)
L2 = A.Limiter()
for i in range(20):
    L2.take("s-1", "p-sam", t + i * 16)
e = refusal(lambda: L2.take("s-1", "p-sam", t + 20 * 16))
ck("limit: the 21st in an hour is refused (announce_hour) with a wait", e is not None and e.code == "announce_hour"
   and 0 < e.extra.get("wait_s", 0) <= 3600)
ck("limit: an hour after the first, it goes again", refusal(lambda: L2.take("s-1", "p-sam", t + 3600 + 1)) is None)
L3 = A.Limiter()
for i in range(60):
    L3.take("s-1", f"p-{i}", t + i)
e = refusal(lambda: L3.take("s-1", "p-new", t + 61))
ck("limit: 60 per share per hour, everyone together (announce_busy)", e is not None and e.code == "announce_busy")
ck("limit: check does not count", (lambda L4: (L4.check("s", "p", t), L4.check("s", "p", t), L4.wait_s("s", "p", t))[-1])(A.Limiter()) == 0)
L5 = A.Limiter()
L5.take("s", "p", t)
ck("limit: wait_s says the seconds left", L5.wait_s("s", "p", t + 3) == 12)

print("7. Recordings: type and size")
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 300
OGG = b"OggS" + b"\x00" * 300
MP4 = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 300
ck("sniff: webm with audio/webm;codecs=opus", A.sniff_audio(WEBM, "audio/webm;codecs=opus") == "webm")
ck("sniff: ogg with audio/ogg", A.sniff_audio(OGG, "audio/ogg; codecs=opus") == "ogg")
ck("sniff: mp4 with audio/mp4 (iPhone)", A.sniff_audio(MP4, "audio/mp4") == "mp4")
ck("sniff: type and bytes must agree (webm bytes as mp4)", A.sniff_audio(WEBM, "audio/mp4") is None)
ck("sniff: a WAV is not taken", A.sniff_audio(b"RIFF" + b"\x00" * 300, "audio/wav") is None)
ck("sniff: an MP3 is not taken", A.sniff_audio(b"ID3" + b"\x00" * 300, "audio/mpeg") is None)
ck("sniff: HTML dressed as webm is not taken", A.sniff_audio(b"<html>" + b"\x00" * 300, "audio/webm") is None)
ck("sniff: no type", A.sniff_audio(WEBM, None) is None)
ck("upload: too big (413)", (refusal(lambda: A.check_upload(b"\x1a\x45\xdf\xa3" + bytes(A.MAX_BYTES), "audio/webm")) or G.Refused("x")).http == 413)
ck("upload: too small", refused(lambda: A.check_upload(b"\x1a\x45\xdf\xa3", "audio/webm"), "short_audio"))
ck("upload: wrong type (415)", (refusal(lambda: A.check_upload(b"RIFF" + bytes(400), "audio/wav")) or G.Refused("x")).http == 415)
ck("upload: fine", A.check_upload(WEBM, "audio/webm") == "webm")
ck("limits: 20 s, 1.5 MB, 200 characters", A.MAX_S == 20 and A.MAX_BYTES == 1_500_000 and A.MAX_CHARS == 200)

print("8. The files speakers fetch")
C = A.Clips(life=300, most=3)
c1, out = C.add("s-1", "/tmp/a.mp3", "mp3", NOON)
ck("clip: token is long and URL-safe", A.TOKEN_RE.match(c1.token) and len(c1.token) >= 43)
ck("clip: two tokens differ", C.add("s-1", "/tmp/b.mp3", "mp3", NOON)[0].token != c1.token)
ck("clip: found by token.ext", C.get(c1.token + ".mp3", NOON + 10) is c1)
ck("clip: wrong extension is not found", C.get(c1.token + ".webm", NOON + 10) is None)
ck("clip: a guessed token is not found", C.get("A" * 43 + ".mp3", NOON) is None)
ck("clip: path tricks are not tokens", C.get("../../secrets.mp3", NOON) is None and C.get(c1.token + "/../x.mp3", NOON) is None)
ck("clip: gone after 5 minutes", C.get(c1.token + ".mp3", NOON + 300) is None)
gone = C.sweep(NOON + 301)
ck("clip: the sweep hands back the expired ones to delete", c1 in gone and c1.token not in C.clips)
C2 = A.Clips(life=300, most=2)
a, _ = C2.add("s-1", "a", "mp3", NOON)
b, _ = C2.add("s-2", "b", "mp3", NOON)
c, pushed = C2.add("s-1", "c", "mp3", NOON)
ck("clip: at most N files; the oldest is pushed out to delete", pushed == [a] and len(C2.clips) == 2)
gone = C2.sweep(NOON, {"s-2"})
ck("clip: turning a share off deletes its files at once", gone == [b] and c.token in C2.clips)
ck("clip: the path is under /api/xenia-announce/clip/", A.clip_path("tok", "mp3") == "/api/xenia-announce/clip/tok.mp3")
ck("clip: kept 5 minutes", A.CLIP_S == 300)

print("9. Audio: decode, length, the MP3 (PyAV)")
if not A.have_av():
    print("   (PyAV not installed here: skipped; run with Home Assistant's venv)")
else:
    import av

    def tone(fmt, codec, seconds, rate=48000, layout="mono"):
        buf = io.BytesIO()
        with av.open(buf, "w", format=fmt) as oc:
            st = oc.add_stream(codec, rate=rate)
            st.codec_context.layout = layout
            cc = st.codec_context
            n = 960 if codec == "libopus" else 1024
            pts = 0
            while pts < seconds * rate:
                a = array("h", [int(8000 * math.sin(2 * math.pi * 440 * (pts + i) / rate)) for i in range(n)])
                fr = av.AudioFrame(format="s16", layout="mono", samples=n)
                fr.planes[0].update(a.tobytes())
                fr.sample_rate = rate
                fr.pts = pts
                pts += n
                for p in st.encode(fr):
                    oc.mux(p)
            for p in st.encode(None):
                oc.mux(p)
        return buf.getvalue()

    def probe(mp3):
        with av.open(io.BytesIO(mp3)) as c:
            st = c.streams.audio[0]
            n = sum(f.samples for f in c.decode(st))
            return c.format.name, st.codec_context.name, n / st.rate, st.rate

    webm = tone("webm", "libopus", 3)
    ck("audio: a Chrome-like webm/opus recording is sniffed", A.sniff_audio(webm, "audio/webm;codecs=opus") == "webm")
    mp3, secs = A.voice_clip(webm, None)
    fmt, codec, total, rate = probe(mp3)
    ck("audio: webm -> one MP3 (mp3, 44.1 kHz)", fmt == "mp3" and codec.startswith("mp3") and rate == 44100)
    ck("audio: the recording's length is reported (3 s)", abs(secs - 3.0) < 0.1)
    ck("audio: chime + gap + recording in the MP3 (about 3.75 s)", 3.5 < total < 4.2)
    ogg = tone("ogg", "libopus", 2)
    ck("audio: a Firefox-like ogg/opus recording", A.sniff_audio(ogg, "audio/ogg") == "ogg" and abs(A.voice_clip(ogg, None)[1] - 2) < 0.1)
    m4a = tone("mp4", "aac", 2, rate=44100)
    ck("audio: an iPhone-like mp4/aac recording", A.sniff_audio(m4a, "audio/mp4") == "mp4" and abs(A.voice_clip(m4a, None)[1] - 2) < 0.15)
    name = A.encode_mp3(A.silence(1.0))
    mp3b, secs = A.voice_clip(webm, name)
    ck("audio: the spoken name goes first instead of the chime (1 s + gap + 3 s)", 4.1 < probe(mp3b)[2] < 4.5 and abs(secs - 3) < 0.1)
    ck("audio: a name that does not decode falls back to the chime", 3.5 < probe(A.voice_clip(webm, b"junk" * 40)[0])[2] < 4.2)
    long = tone("webm", "libopus", 23)
    ck("audio: 23 s is refused", raises(lambda: A.voice_clip(long, None), A.AudioError))
    try:
        A.voice_clip(long, None)
    except A.AudioError as err:
        ck("audio: ...with the code long_audio", err.code == "long_audio")
    short = tone("webm", "libopus", 0.2)
    try:
        A.voice_clip(short, None)
        ck("audio: 0.2 s is refused (short_audio)", False)
    except A.AudioError as err:
        ck("audio: 0.2 s is refused (short_audio)", err.code == "short_audio")
    try:
        A.voice_clip(b"\x1a\x45\xdf\xa3" + os.urandom(5000), None)
        ck("audio: random bytes behind a webm header are refused (bad_audio)", False)
    except A.AudioError as err:
        ck("audio: random bytes behind a webm header are refused (bad_audio)", err.code == "bad_audio")
    ck("audio: a video-less upload with no audio stream is refused", raises(lambda: A.decode_pcm(b"OggS" + bytes(500)), A.AudioError))
    clip, s2 = A.build_clip([A.encode_mp3(A.silence(0.5)), ("pcm", A.chime())])
    ck("audio: build_clip joins TTS audio and PCM into one MP3", probe(clip)[0] == "mp3" and 0.8 < s2 < 1.1)
    ck("audio: the chime is short (< 1 s) and not silent", 0.3 < A.pcm_seconds(A.chime()) < 1.0
       and max(array("h", A.chime())) > 5000)

print("10. Seams and what is written down")
src = {f: open(os.path.join(PKG, f), encoding="utf-8").read() for f in
       ("__init__.py", "grant.py", "logbook.py", "ws.py", "announce.py", "www/share.js", "www/share.html",
        "www/panel.js", "www/announce.js")}
for f, mark in (("__init__.py", "# announce-seam"), ("grant.py", "# announce-seam"),
                ("ws.py", "# announce-seam"), ("www/share.js", "// announce-seam"), ("www/panel.js", "// announce-seam"),
                ("www/share.html", "announce-seam")):
    ck(f"seam: {f} carries its announce-seam mark", mark in src[f])
toml = open(os.path.join(ROOT, "components.toml"), encoding="utf-8").read()
ck("seam: components.toml has [component.announce]", "[component.announce]" in toml and "announce-seam" in toml)
ck("size: a recording is the one upload past the usual 16 KB, refused on Content-Length and capped while reading",
   "content_length > MAX_BYTES" in src["announce.py"] and "len(buf) > MAX_BYTES" in src["announce.py"]
   and "await _body(request)" in src["announce.py"])
ck("seam: share.html loads announce.js before share.js",
   src["www/share.html"].index("announce.js") < src["www/share.html"].index("/share.js"))
ck("seam: share.js hands announce.js the refusal screens", "refuse: refusalScreen" in src["www/share.js"])
ck("seam: setup is behind the seam in __init__.py", "from .announce import async_setup" in src["__init__.py"])
_act = open(os.path.join(PKG, "activity.py"), encoding="utf-8").read()
ck("logbook: the Activity words say announced / sent a voice message, never the words",
   "logbook_message" in src["logbook.py"] and "announced on it via" in _act and "sent a voice message to it via" in _act
   and 'd.get("text")' not in src["logbook.py"] and 'd.get("text")' not in _act)
log_calls = re.findall(r'st\.log\("announce".*?\*\*length\)', src["announce.py"], re.S)
ck("privacy: the activity line holds kind, length and speakers, never the text",
   log_calls and all("text" not in c.replace('kind="text"', "").replace("text\",", "") for c in log_calls)
   and "**length" in log_calls[0])
ck("privacy: the TTS cache is off for messages", "cache=False" in src["announce.py"])
ck("privacy: no message text in Home Assistant's log", not re.search(r"_LOGGER\.\w+\([^)]*,\s*(text|spoken|body)\b", src["announce.py"]))
ck("page: no innerHTML in announce.js", "innerHTML" not in src["www/announce.js"])
ck("page: max 200 characters in the box", 'maxlength: \'200\'' in src["www/announce.js"])
ck("page: Record is hidden when no picked speaker takes voice", "voiceOk" in src["www/announce.js"])
ck("panel: Can announce on speakers, apart from Can control", '"Can announce"' in src["www/panel.js"]
   and 'data-a": "announce"' in src["www/panel.js"])
ck("panel: satellites can be picked", 'HIDDEN_DOMAINS.delete("assist_satellite")' in src["www/panel.js"])
ck("panel: activity line for announce", 'case "announce"' in src["www/panel.js"])
ck("panel: quiet hours field", "announce_quiet" in src["www/panel.js"])
ck("ws: the limits schema takes the quiet hours text", 'vol.Optional("announce_quiet")' in src["ws.py"])
ck("no emoji in the page or the panel seams", not re.search(r"[\U0001F300-\U0001FAFF]", src["www/announce.js"]))
for js in ("www/announce.js", "www/panel.js", "www/share.js"):
    try:
        r = subprocess.run(["node", "--check", os.path.join(PKG, js)], capture_output=True, text=True, timeout=30)
        ck(f"js: {js} parses", r.returncode == 0)
    except FileNotFoundError:
        print("   (node not found: JS parse check skipped)")
        break
guide = open(os.path.join(ROOT, "docs", "GUIDE.md"), encoding="utf-8").read()
prot = open(os.path.join(ROOT, "docs", "PROTECTION.md"), encoding="utf-8").read()
ck("docs: GUIDE.md has Speak to the house", "## Speak to the house" in guide and "Alexa" in guide and "Sonos" in guide)
ck("docs: PROTECTION.md explains what is logged", "Speak to the house" in prot and "never the words" in prot)


def voice_uploads_that_fail() -> None:
    """A recording that fails still counts, and one share decodes one recording at a time."""
    import asyncio
    print("11. Voice uploads that fail")
    VoiceView = A.views()[1]
    decodes = []
    gate = {"ev": None}

    def fake_clip(data, name):
        decodes.append(1)
        raise A.AudioError("bad_audio")

    class _Content:
        def __init__(self, data):
            self.data = data

        async def read(self, n):
            out, self.data = self.data[:n], self.data[n:]
            return out

    class _Hass:
        data: dict = {}

        async def async_add_executor_job(self, fn, *a):
            if gate["ev"] is not None:
                await gate["ev"].wait()
            return fn(*a)

    hass = _Hass()
    an = A.Announcer.__new__(A.Announcer)
    an.limiter, an.decoding, an.hass = A.Limiter(), set(), hass

    async def no_tts(text):
        return None
    an.tts = no_tts
    hass.data = {"xenia": {A.DATA: an}}
    sh = types.SimpleNamespace(id="s-voice")

    def view(pid):
        v = VoiceView()
        v._open = lambda request, sid: (None, sh, types.SimpleNamespace(id=pid, name=pid))
        v._judge = lambda *a: (["media_player.k"], {}, {"plans": {"media_player.k": "clip"},
                                                         "kinds": {"media_player.k": A.KIND_PLAYER}})
        v._refused = lambda st, share, p, request, err: err.code
        return v

    def req():
        return types.SimpleNamespace(app={"hass": hass}, query={"to": "all"}, content_length=None,
                                     headers={"Content-Type": "audio/ogg"},
                                     content=_Content(b"OggS" + bytes(4000)))

    real = A.voice_clip
    A.voice_clip = fake_clip
    try:
        got = [asyncio.run(view("p1").post(req(), "s-voice")) for _ in range(5)]
        ck("voice: a recording that cannot be decoded counts; repeating it is refused, not decoded again",
           got[0] == "bad_audio" and all(g == "announce_wait" for g in got[1:]) and len(decodes) == 1)

        async def two_at_once():
            gate["ev"] = asyncio.Event()
            first = asyncio.ensure_future(view("p2").post(req(), "s-voice"))
            await asyncio.sleep(0.01)
            try:
                second = await asyncio.wait_for(view("p3").post(req(), "s-voice"), 1)
            except asyncio.TimeoutError:
                second = "decoded alongside"      # it went on to a second decode
            gate["ev"].set()
            return await first, second
        decodes.clear()
        first, second = asyncio.run(two_at_once())
        ck("voice: one recording at a time per share; a second one meanwhile is refused unread",
           first == "bad_audio" and second == "announce_wait" and len(decodes) == 1 and not an.decoding)
    finally:
        A.voice_clip = real
        gate["ev"] = None


voice_uploads_that_fail()

bad =[n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} announce checks passed")
sys.exit(1 if bad else 0)
