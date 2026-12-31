"""Xenia: speak to the house. A holder of a share sends a short spoken message to
speakers in the home: typed text (spoken by the home's own text-to-speech) or a
voice message recorded on the phone. One way, phone -> speakers.

    GET  /api/scifx-share/<id>/announce                  -> which speakers, limits, quiet hours
    POST /api/scifx-share/<id>/announce        {"to": [entity ids] | "all", "text"}
    POST /api/scifx-share/<id>/announce/voice?to=a,b|all  body: the recording (audio/webm, audio/ogg, audio/mp4)
    GET  /api/xenia-announce/clip/<token>.<ext>?authSig=...   what a speaker fetches (signed, 5 minutes)

The rules:

- A speaker takes messages only at the `announce` level in a share (media_player
  or assist_satellite). That level needs sign-in with codes, never on a public,
  summaries or zone-only share (grant.check_scoping / check_public), so every
  message carries the name the owner gave the person. Separate from `control`:
  `announce` cannot play, pause or change the volume.
- Every message starts with "Message from <name>." in the home's own voice (the
  preferred Assist pipeline's text-to-speech, else Home Assistant's default
  engine). Without any text-to-speech a voice message starts with a short chime.
- Media players get `media_player.play_media` with `announce: true` and
  `media_content_type: music` (players that support announcements duck the music
  and resume). Voice satellites get `assist_satellite.announce` with the same
  audio (and the text, for those with a screen). Echo speakers from the Alexa
  Media Player integration (platform `alexa_media`) get typed text only, through
  its `notify.alexa_media` service; the page hides Record for them.
- Audio for speakers is always one MP3 made here (PyAV, which Home Assistant
  itself ships): the name, then the recording. It is kept in a temporary folder
  and served from a path signed with Home Assistant's own `async_sign_path`, at
  the home's internal address (speakers fetch it over the home network), for 5
  minutes; then the file is deleted. Turning the share off deletes its files at once.
  Typed text is spoken with the text-to-speech cache off, so the message is not
  written to the home's TTS cache folder.
- Without PyAV (never on a stock install), Google Cast speakers get the
  recording as it is, and the others say "<name> sent a voice message, but this
  speaker can't play it".
- Limits per person: one message every 15 s and 20 per hour; per share, 60 per
  hour. Text at most 200 characters, recordings at most 20 s and 1.5 MB, only
  WebM, Ogg or MP4 audio, checked by content and decoded before anything plays.
- Quiet hours per share ("not between 22:00 and 07:00", the home's time zone).
- The share's activity gets one line per message: who, which speakers, typed or
  voice, its length (characters or seconds). Never the words or the sound.

The top of this file is pure (no Home Assistant imports) so tools/check_announce.py
can test it offline. PyAV and Home Assistant are imported inside functions.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import re
import secrets
import shutil
import tempfile
import unicodedata
from array import array
from dataclasses import dataclass
from typing import Any, Optional

from . import grant as G

_LOGGER = logging.getLogger(__name__)

MAX_CHARS = 200            # typed text
MAX_S = 20                 # a recording, as the page limits it
MAX_S_SERVER = 21.5        # what the home accepts (a little over, for the page's timer)
MIN_S = 0.4
MAX_BYTES = 1_500_000      # a recording, as uploaded
MIN_BYTES = 200
MAX_TARGETS = 20
GAP_S = 15                 # one message per person in this many seconds
PER_HOUR = 20              # ... and this many per hour
SHARE_PER_HOUR = 60        # one share, everyone together
CLIP_S = 300               # a speaker can fetch the audio for this long; then it is deleted
MAX_CLIPS = 60             # files kept at once on the whole home
SEND_WAIT_S = 8.0          # how long the page waits for the speakers to take it
RATE = 44100               # the MP3 the speakers get
BITRATE = 96000
GAP_PCM_S = 0.25           # silence between the name and the recording

KIND_PLAYER, KIND_SATELLITE, KIND_ALEXA = "player", "satellite", "alexa"
ALEXA_PLATFORM = "alexa_media"
CAST_PLATFORM = "cast"
F_PLAY_MEDIA = 512             # MediaPlayerEntityFeature.PLAY_MEDIA
F_MEDIA_ANNOUNCE = 1048576     # MediaPlayerEntityFeature.MEDIA_ANNOUNCE
F_SAT_ANNOUNCE = 1             # AssistSatelliteEntityFeature.ANNOUNCE

# What a phone may upload: declared type -> container, and the container's first bytes.
AUDIO_TYPES = {"audio/webm": "webm", "video/webm": "webm", "audio/ogg": "ogg", "application/ogg": "ogg",
               "audio/mp4": "mp4", "audio/x-m4a": "mp4", "audio/m4a": "mp4", "video/mp4": "mp4"}
MIME = {"mp3": "audio/mpeg", "webm": "audio/webm", "ogg": "audio/ogg", "mp4": "audio/mp4",
        "wav": "audio/wav", "flac": "audio/flac"}

SAYS = {
    "no_announce": "This share can't speak in the house.",
    "no_speaker": "Pick a speaker first.",
    "quiet_hours": "Messages are off right now.",
    "paused": "The owner has paused this share.",
    "announce_wait": "Wait a moment before the next message.",
    "announce_hour": "That is the most messages for this hour. Try again later.",
    "announce_busy": "Many messages were sent through this share this hour. Try again later.",
    "empty_text": "Type a message first.",
    "long_text": f"A message can be at most {MAX_CHARS} characters.",
    "bad_audio": "That recording could not be played. Record it again.",
    "audio_type": "That kind of recording is not accepted. Record it again in this page.",
    "long_audio": f"A voice message can be at most {MAX_S} seconds.",
    "short_audio": "That recording is too short.",
    "big_audio": "That recording is too large.",
    "typed_only": "These speakers take typed messages only.",
    "no_voice": "This home has no voice for typed messages. Record one instead.",
    "cant_take": "This speaker can't take messages.",
    "unavailable": "This speaker is not available right now.",
    "failed": "The speaker did not respond.",
}


def refused(code: str, http: int = 403, say: Optional[str] = None, extra: Optional[dict] = None) -> G.Refused:
    return G.Refused(code, http, say or SAYS.get(code) or G.Refused.SAYS.get(code), extra)


# ------------------------------------------------------------------ text
_MARKUP = set("<>&{}[]\\`|^")


def clean_text(raw: Any, max_chars: int = MAX_CHARS) -> str:
    """Typed text -> what is spoken. Control and format characters and markup
    characters (which some voices read as SSML) are dropped, white space folded.
    Raises Refused("empty_text"/"long_text"); never cuts a message silently."""
    if not isinstance(raw, str):
        raise refused("empty_text", 400)
    s = unicodedata.normalize("NFC", raw)
    out = []
    for ch in s:
        if ch in "\r\n\t":
            out.append(" ")
            continue
        if ch in _MARKUP or unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cs", "Cn"):
            continue
        out.append(ch)
    s = re.sub(r"\s+", " ", "".join(out)).strip()
    if not any(ch.isalnum() for ch in s):
        raise refused("empty_text", 400)
    if len(s) > max_chars:
        raise refused("long_text", 400)
    return s


def clean_name(name: Any) -> str:
    try:
        return clean_text(str(name or ""), 40)
    except G.Refused:
        return "someone"


def prefix(name: Any) -> str:
    return f"Message from {clean_name(name)}."


def cant_play(name: Any) -> str:
    return f"{clean_name(name)} sent a voice message, but this speaker can't play it."


# ------------------------------------------------------------------ quiet hours
def parse_quiet(q: Any) -> Optional[tuple[str, str]]:
    """'22:00-07:00' -> ('22:00', '07:00'); None when not set or not readable."""
    if not isinstance(q, str) or "-" not in q:
        return None
    a, _, b = q.partition("-")
    try:
        G._hm(a)
        G._hm(b)
    except ValueError:
        return None
    return a.strip(), b.strip()


def in_quiet(q: Any, t: float, zone: Optional[str] = None) -> bool:
    """Is `t` inside the share's quiet hours (every day, in the home's zone)?"""
    p = parse_quiet(q)
    if p is None:
        return False
    from datetime import datetime as _dt, timezone as _tz
    try:
        # `zone` is always hass.config.time_zone, which Home Assistant loaded in the executor at
        # start: ZoneInfo hands back its cached copy and reads nothing from disk here.
        from zoneinfo import ZoneInfo
        z = ZoneInfo(zone) if zone else _tz.utc
    except Exception:  # noqa: BLE001 - an unknown zone: judge in UTC rather than not at all
        z = _tz.utc
    return G.in_windows([{"days": list(G.DAYS), "from": p[0], "to": p[1]}], _dt.fromtimestamp(t, z))


def quiet_say(q: Any) -> str:
    p = parse_quiet(q)
    return f"Messages are off between {p[0]} and {p[1]}." if p else SAYS["quiet_hours"]


# ------------------------------------------------------------------ speakers
def speaker_kind(domain: str, platform: Optional[str], features: int) -> Optional[str]:
    """How a speaker takes a message, from its integration (never its name):
    player, satellite, alexa (typed text only), or None (it can't)."""
    if domain == "media_player":
        if platform == ALEXA_PLATFORM:
            return KIND_ALEXA
        return KIND_PLAYER if int(features or 0) & F_PLAY_MEDIA else None
    if domain == "assist_satellite":
        return KIND_SATELLITE if int(features or 0) & F_SAT_ANNOUNCE else None
    return None


def voice_plan(kind: Optional[str], platform: Optional[str], have_mp3: bool) -> str:
    """What a speaker gets for a voice message: `clip` (the MP3 made here),
    `original` (the recording as it is), `cant` (a sentence saying it can't play
    it), or `skip` (typed text only)."""
    if kind is None or kind == KIND_ALEXA:
        return "skip"
    if have_mp3:
        return "clip"
    if kind == KIND_PLAYER and platform == CAST_PLATFORM:
        return "original"           # Google Cast plays WebM/Opus, Ogg and MP4/AAC itself
    return "cant"


def announce_entities(share: G.Share, bound: Optional[set] = None) -> list[str]:
    """The speakers this share lets its holders speak on."""
    if share.public or share.stats_only or share.presence:
        return []
    return [e.entity_id for e in share.entities
            if e.access == G.ACCESS_ANNOUNCE and G.domain_of(e.entity_id) in G.SPEAKER_DOMAINS
            and (bound is None or e.entity_id in bound)]


def judge_announce(share: G.Share, person: Optional[G.Person], want: Any, voice: bool,
                   kinds: dict, bound: Optional[set] = None, paused: bool = False,
                   t: Optional[float] = None, zone: Optional[str] = None,
                   plans: Optional[dict] = None) -> tuple[list[str], dict]:
    """May this holder speak on these speakers now? Returns (targets, skipped)
    where skipped is {entity_id: code} for speakers left out of an "all" or a
    voice message. Raises Refused."""
    allowed = announce_entities(share, bound)
    if not allowed:
        raise refused("no_announce")
    if not share.auth or person is None:
        raise G.Refused("sign_in", 401)
    if paused:
        raise refused("paused")
    t = G.now() if t is None else t
    q = share.limit("announce_quiet")
    if in_quiet(q, t, zone):
        raise refused("quiet_hours", 403, quiet_say(q), {"quiet": q})
    if want == "all":
        asked = list(allowed)
    elif isinstance(want, list) and want and all(isinstance(x, str) for x in want):
        asked = list(dict.fromkeys(want))[:MAX_TARGETS]
        if any(x not in allowed for x in asked):
            raise G.Refused("out_of_scope")
    else:
        raise refused("no_speaker", 400)
    targets, skipped = [], {}
    for eid in asked:
        kind = kinds.get(eid)
        if kind is None:
            skipped[eid] = "cant_take"
        elif voice and (plans or {}).get(eid, "skip" if kind == KIND_ALEXA else "clip") == "skip":
            skipped[eid] = "typed_only"
        else:
            targets.append(eid)
    if not targets:
        codes = set(skipped.values())
        raise refused("typed_only" if codes == {"typed_only"} else "cant_take", 409)
    return targets, skipped


# ------------------------------------------------------------------ limits
class Limiter:
    """Messages per person (gap and per hour) and per share (per hour). In memory."""

    def __init__(self, gap: float = GAP_S, per_hour: int = PER_HOUR, share_per_hour: int = SHARE_PER_HOUR):
        self.gap, self.per_hour, self.share_per_hour = gap, per_hour, share_per_hour
        self.hits: dict[str, list[float]] = {}

    def _recent(self, key: str, t: float) -> list[float]:
        h = [x for x in self.hits.get(key, []) if t - x < 3600]
        if h:
            self.hits[key] = h
        else:
            self.hits.pop(key, None)
        return h

    def check(self, share_id: str, who: str, t: float) -> None:
        """Raises Refused with `wait_s` when this message has to wait."""
        mine = self._recent(share_id + "\x00" + who, t)
        if mine and t - mine[-1] < self.gap:
            w = int(math.ceil(self.gap - (t - mine[-1])))
            raise refused("announce_wait", 429, f"Wait {w} s before the next message.", {"wait_s": w})
        if len(mine) >= self.per_hour:
            w = int(math.ceil(3600 - (t - mine[0])))
            raise refused("announce_hour", 429, None, {"wait_s": w})
        all_ = self._recent(share_id, t)
        if len(all_) >= self.share_per_hour:
            w = int(math.ceil(3600 - (t - all_[0])))
            raise refused("announce_busy", 429, None, {"wait_s": w})

    def take(self, share_id: str, who: str, t: float) -> None:
        self.check(share_id, who, t)
        self.hits.setdefault(share_id + "\x00" + who, []).append(t)
        self.hits.setdefault(share_id, []).append(t)
        if len(self.hits) > 5000:
            self.hits = {k: v for k, v in self.hits.items() if v and t - v[-1] < 3600}

    def wait_s(self, share_id: str, who: str, t: float) -> int:
        try:
            self.check(share_id, who, t)
        except G.Refused as err:
            return int(err.extra.get("wait_s") or 0)
        return 0


# ------------------------------------------------------------------ uploads
def sniff_audio(data: bytes, content_type: Optional[str]) -> Optional[str]:
    """The container of an upload when both its declared type and its first bytes
    say it is one we take (webm, ogg, mp4), else None."""
    base = (content_type or "").split(";", 1)[0].strip().lower()
    want = AUDIO_TYPES.get(base)
    if want is None or not isinstance(data, (bytes, bytearray)) or len(data) < 12:
        return None
    if data[:4] == b"\x1a\x45\xdf\xa3":
        got = "webm"
    elif data[:4] == b"OggS":
        got = "ogg"
    elif data[4:8] == b"ftyp":
        got = "mp4"
    else:
        return None
    return got if got == want else None


def check_upload(data: bytes, content_type: Optional[str]) -> str:
    """Raises Refused for a recording that is too big, too small or not audio we take."""
    if len(data) > MAX_BYTES:
        raise refused("big_audio", 413)
    if len(data) < MIN_BYTES:
        raise refused("short_audio", 400)
    ext = sniff_audio(data, content_type)
    if ext is None:
        raise refused("audio_type", 415)
    return ext


# ------------------------------------------------------------------ the files speakers fetch
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")


@dataclass
class Clip:
    token: str
    share_id: str
    path: str
    ext: str
    expires: float


class Clips:
    """Short-lived audio files. Pure: the caller writes and deletes the files."""

    def __init__(self, life: float = CLIP_S, most: int = MAX_CLIPS) -> None:
        self.life, self.most = life, most
        self.clips: dict[str, Clip] = {}

    def add(self, share_id: str, path: str, ext: str, t: float, token: Optional[str] = None) -> tuple[Clip, list]:
        """Returns the new clip and the clips pushed out to make room (delete their files)."""
        out = []
        while len(self.clips) >= self.most:
            out.append(self.clips.pop(next(iter(self.clips))))
        c = Clip(token or secrets.token_urlsafe(32), share_id, path, ext, t + self.life)
        self.clips[c.token] = c
        return c, out

    def get(self, name: str, t: float) -> Optional[Clip]:
        """`name` is <token>.<ext> as in the URL."""
        token, _, ext = str(name).partition(".")
        if not TOKEN_RE.match(token):
            return None
        c = self.clips.get(token)
        if c is None or c.ext != ext or t >= c.expires:
            return None
        return c

    def sweep(self, t: float, share_ids: Optional[set] = None) -> list[Clip]:
        """Expired clips (or all clips of these shares), removed from the list."""
        gone = [c for c in self.clips.values() if t >= c.expires or (share_ids is not None and c.share_id in share_ids)]
        for c in gone:
            self.clips.pop(c.token, None)
        return gone


def clip_path(token: str, ext: str) -> str:
    return f"/api/xenia-announce/clip/{token}.{ext}"


# ------------------------------------------------------------------ audio (PyAV, no Home Assistant)
def have_av() -> bool:
    try:
        import av  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


class AudioError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def decode_pcm(data: bytes, rate: int = RATE, max_s: float = MAX_S_SERVER) -> bytes:
    """Any audio PyAV can read -> 16-bit mono PCM at `rate`. AudioError("long_audio")
    past max_s, AudioError("bad_audio") when it does not decode."""
    import av
    limit = int(max_s * rate) * 2
    out = bytearray()
    try:
        with av.open(io.BytesIO(data), mode="r") as c:
            st = next((s for s in c.streams if s.type == "audio"), None)
            if st is None:
                raise AudioError("bad_audio")
            rs = av.AudioResampler(format="s16", layout="mono", rate=rate)

            def take(frames: Any) -> None:
                for f in frames or []:
                    out.extend(bytes(f.planes[0])[: f.samples * 2])
                if len(out) > limit:
                    raise AudioError("long_audio")
            for frame in c.decode(st):
                take(rs.resample(frame))
            take(rs.resample(None))
    except AudioError:
        raise
    except Exception as exc:  # noqa: BLE001 - anything PyAV can't read is not a recording
        raise AudioError("bad_audio") from exc
    return bytes(out)


def pcm_seconds(pcm: bytes, rate: int = RATE) -> float:
    return len(pcm) / 2 / rate


def silence(s: float, rate: int = RATE) -> bytes:
    return bytes(int(s * rate) * 2)


def chime(rate: int = RATE) -> bytes:
    """Two short soft tones, for a voice message when the home has no voice to say the name."""
    a = array("h")
    for hz, dur in ((880.0, 0.14), (1318.5, 0.2)):
        n = int(dur * rate)
        for i in range(n):
            env = min(1.0, i / (0.01 * rate), (n - i) / (0.06 * rate))
            a.append(int(0.28 * 32767 * env * math.sin(2 * math.pi * hz * i / rate)))
    return a.tobytes() + silence(0.15, rate)


def encode_mp3(pcm: bytes, rate: int = RATE) -> bytes:
    """16-bit mono PCM -> MP3."""
    import av
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp3") as oc:
        try:
            st = oc.add_stream("libmp3lame", rate=rate)
        except Exception:  # noqa: BLE001 - a build without LAME
            st = oc.add_stream("mp3", rate=rate)
        cc = st.codec_context
        cc.layout = "mono"
        cc.bit_rate = BITRATE
        cc.format = "s16p"
        cc.open()
        n = cc.frame_size or 1152
        pts = 0
        step = n * 2
        for i in range(0, len(pcm), step):
            chunk = pcm[i:i + step]
            if len(chunk) < step:
                chunk = chunk + bytes(step - len(chunk))
            fr = av.AudioFrame(format="s16p", layout="mono", samples=n)
            fr.planes[0].update(chunk)
            fr.sample_rate = rate
            fr.pts = pts
            pts += n
            for p in st.encode(fr):
                oc.mux(p)
        for p in st.encode(None):
            oc.mux(p)
    return buf.getvalue()


def build_clip(parts: list) -> tuple[bytes, float]:
    """[bytes of any audio | ("pcm", pcm)] -> (one MP3, seconds). Raises AudioError."""
    pcm = bytearray()
    for p in parts:
        if isinstance(p, tuple) and p[0] == "pcm":
            pcm.extend(p[1])
        else:
            pcm.extend(decode_pcm(p, max_s=60))
    return encode_mp3(bytes(pcm)), pcm_seconds(bytes(pcm))


def voice_clip(recording: bytes, name_audio: Optional[bytes]) -> tuple[bytes, float]:
    """The name (spoken, or a chime), a short gap, the recording -> (MP3, the recording's seconds).
    Raises AudioError (bad_audio, long_audio, short_audio)."""
    rec = decode_pcm(recording)
    secs = pcm_seconds(rec)
    if secs < MIN_S:
        raise AudioError("short_audio")
    head = None
    if name_audio:
        try:
            head = decode_pcm(name_audio, max_s=30)
        except AudioError:
            head = None
    head = head if head else chime()
    return encode_mp3(head + silence(GAP_PCM_S) + rec), secs


# ================================================================== Home Assistant
DATA = "announce"


def _now() -> float:
    return G.now()


class Announcer:
    """One per home: the limiter, the temporary files and their timer."""

    def __init__(self, hass: Any, st: Any) -> None:
        self.hass, self.st = hass, st
        self.limiter = Limiter()
        self.decoding: set[str] = set()   # shares with a recording being read or decoded right now
        self.clips = Clips()
        self.dir: Optional[str] = None
        self.unsubs: list = []
        self.av = False                   # PyAV is there: set by async_setup (the import runs in the executor)

    # ------------------------------------------------------------ life
    def start(self) -> None:
        from datetime import timedelta
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_time_interval
        self.unsubs.append(async_track_time_interval(self.hass, callback(lambda _n: self.sweep()),
                                                     timedelta(seconds=30)))
        self.unsubs.append(self.st.subscribe(self._share_changed))

    def stop(self) -> None:
        for u in self.unsubs:
            try:
                u()
            except Exception:  # noqa: BLE001
                pass
        self.unsubs.clear()
        self.clips.clips.clear()
        d, self.dir = self.dir, None
        if d:
            try:
                self.hass.async_add_executor_job(shutil.rmtree, d, True)
            except Exception:  # noqa: BLE001 - shutting down: the folder is in the system's temp
                pass

    def _delete(self, gone: list) -> None:
        for c in gone:
            try:
                os.remove(c.path)
            except OSError:
                pass

    def sweep(self, share_ids: Optional[set] = None) -> None:
        gone = self.clips.sweep(_now(), share_ids)
        if gone:
            self.hass.async_add_executor_job(self._delete, gone)

    def _share_changed(self, sid: str) -> None:
        share = self.st.shares.get(sid) if self.st else None
        if share is None or share.status(opening=False) != "active" or not announce_entities(share):
            self.sweep({sid})       # turned off, ended, or no speakers left: its audio goes now

    # ------------------------------------------------------------ speakers
    def platform_of(self, eid: str) -> Optional[str]:
        from homeassistant.helpers import entity_registry as er
        ent = er.async_get(self.hass).async_get(eid)
        if ent is not None:
            return ent.platform
        try:
            comp = self.hass.data.get("entity_components", {}).get(G.domain_of(eid))
            obj = comp.get_entity(eid) if comp is not None else None
            return obj.platform.platform_name if obj is not None else None
        except Exception:  # noqa: BLE001
            return None

    def kind_of(self, eid: str) -> tuple[Optional[str], Optional[str]]:
        s = self.hass.states.get(eid)
        platform = self.platform_of(eid)
        feats = int((s.attributes.get("supported_features") if s is not None else 0) or 0)
        kind = speaker_kind(G.domain_of(eid), platform, feats)
        if kind == KIND_ALEXA and not self.hass.services.has_service("notify", "alexa_media"):
            kind = None
        return kind, platform

    def speakers(self, share: G.Share, bound: Optional[set]) -> list[dict]:
        out = []
        labels = {e.entity_id: e.label for e in share.entities}
        for eid in announce_entities(share, bound):
            s = self.hass.states.get(eid)
            kind, platform = self.kind_of(eid)
            plan = voice_plan(kind, platform, self.av)
            out.append({"entity_id": eid, "name": labels.get(eid) or (s.name if s is not None else eid),
                        "kind": kind, "typed": kind is not None,
                        "voice": plan in ("clip", "original"),
                        "available": s is not None and s.state != "unavailable",
                        "ducks": bool(kind == KIND_PLAYER and s is not None and
                                      int(s.attributes.get("supported_features") or 0) & F_MEDIA_ANNOUNCE)})
        return out

    # ------------------------------------------------------------ text-to-speech
    def _tts_choice(self) -> Optional[tuple]:
        """The voice the home's preferred Assist pipeline speaks with, else Home Assistant's default engine."""
        try:
            from homeassistant.components import tts
        except Exception:  # noqa: BLE001
            return None
        try:
            from homeassistant.components import assist_pipeline
            p = assist_pipeline.async_get_pipeline(self.hass)
            if p is not None and p.tts_engine and tts.async_resolve_engine(self.hass, p.tts_engine):
                return p.tts_engine, p.tts_language, ({"voice": p.tts_voice} if p.tts_voice else None)
        except Exception:  # noqa: BLE001 - no pipelines: the default engine
            pass
        try:
            eng = tts.async_default_engine(self.hass)
        except Exception:  # noqa: BLE001 - tts not loaded
            return None
        return (eng, None, None) if eng else None

    async def tts(self, text: str) -> Optional[tuple[str, bytes]]:
        """(extension, audio) of `text` in the home's voice, or None. Not cached on disk."""
        choice = self._tts_choice()
        if choice is None:
            return None
        from homeassistant.components import tts
        eng, lang, opts = choice
        for args in ((lang, opts), (None, None)):
            try:
                mid = tts.generate_media_source_id(self.hass, text, engine=eng, language=args[0],
                                                   options=args[1], cache=False)
                ext, data = await tts.async_get_media_source_audio(self.hass, mid)
                if data:
                    return ext, data
            except Exception as exc:  # noqa: BLE001 - try once more with the engine's own defaults
                _LOGGER.warning("Xenia announce: text-to-speech with %s failed: %s", eng, type(exc).__name__)
        return None

    # ------------------------------------------------------------ files
    def _write(self, path: str, data: bytes) -> None:
        with open(path, "wb") as f:
            f.write(data)

    async def keep(self, share_id: str, data: bytes, ext: str) -> Clip:
        if self.dir is None:
            self.dir = await self.hass.async_add_executor_job(lambda: tempfile.mkdtemp(prefix="xenia-announce-"))
        token = secrets.token_urlsafe(32)
        path = os.path.join(self.dir, token + "." + ext)
        await self.hass.async_add_executor_job(self._write, path, data)
        c, pushed = self.clips.add(share_id, path, ext, _now(), token)
        if pushed:
            self.hass.async_add_executor_job(self._delete, pushed)
        return c

    def url(self, c: Clip) -> str:
        """The address a speaker fetches: the home's internal URL, a signed path, 5 minutes."""
        from datetime import timedelta
        from homeassistant.components.http.auth import async_sign_path
        from homeassistant.helpers.network import NoURLAvailableError, get_url
        signed = async_sign_path(self.hass, clip_path(c.token, c.ext), timedelta(seconds=CLIP_S),
                                 use_content_user=True)
        try:
            base = get_url(self.hass, prefer_external=False, allow_cloud=False)
        except NoURLAvailableError:
            base = get_url(self.hass)
        return base.rstrip("/") + signed

    # ------------------------------------------------------------ playing
    async def _call(self, eid: str, kind: str, url: Optional[str], text: str, ctx: Any) -> None:
        hass = self.hass
        if kind == KIND_PLAYER:
            await hass.services.async_call("media_player", "play_media", {
                "entity_id": eid, "media_content_id": url, "media_content_type": "music", "announce": True},
                blocking=True, context=ctx)
        elif kind == KIND_SATELLITE:
            data = {"entity_id": eid, "preannounce": True, "message": text}
            if url:
                data["media_id"] = url
            await hass.services.async_call("assist_satellite", "announce", data, blocking=True, context=ctx)
        elif kind == KIND_ALEXA:
            await hass.services.async_call("notify", "alexa_media", {
                "message": text, "target": [eid], "data": {"type": "announce", "method": "all"}},
                blocking=True, context=ctx)
        else:
            raise AudioError("cant_take")

    async def deliver(self, jobs: list[tuple[str, str, Optional[str], str]], ctx: Any) -> dict:
        """[(entity_id, kind, url, text)] -> {entity_id: None (taken) | code}. Waits up to
        SEND_WAIT_S; a speaker still busy then (a satellite blocks while it speaks) counts as taken."""
        out: dict = {}
        tasks = {}
        for eid, kind, url, text in jobs:
            s = self.hass.states.get(eid)
            if s is None or s.state == "unavailable":
                out[eid] = "unavailable"
                continue
            tasks[self.hass.async_create_task(self._call(eid, kind, url, text, ctx), f"xenia announce {eid}")] = eid
        if tasks:
            done, _pending = await asyncio.wait(tasks, timeout=SEND_WAIT_S)
            for t, eid in tasks.items():
                if t in done and t.exception() is not None:
                    _LOGGER.warning("Xenia announce: %s did not take the message: %s", eid,
                                    type(t.exception()).__name__)
                    out[eid] = "failed"
                else:
                    out[eid] = None
        return out


def get(hass: Any) -> Optional[Announcer]:
    from .const import DOMAIN
    return hass.data.get(DOMAIN, {}).get(DATA)


async def async_setup(hass: Any, entry: Any) -> None:
    """From the hub's setup (announce-seam in __init__.py). Never raises."""
    from .const import DOMAIN
    d = hass.data[DOMAIN]
    an = Announcer(hass, d["store"])
    try:
        # Importing PyAV reads many files: never on the event loop.
        an.av = await hass.async_add_executor_job(have_av)
        an.start()
    except Exception:  # noqa: BLE001 - speaking must never stop sharing from starting
        _LOGGER.exception("Xenia could not start speaking to the house; it is off")
        an.stop()
        return
    d[DATA] = an

    def _stop() -> None:
        an.stop()
        if d.get(DATA) is an:
            d.pop(DATA, None)
    entry.async_on_unload(_stop)
    if not d.get("announce_views"):
        for view in views():
            hass.http.register_view(view())
        d["announce_views"] = True


# ------------------------------------------------------------------ the routes
async def _read_body(request: Any) -> bytes:
    """The whole upload, up to MAX_BYTES (one read returns only what has arrived so far).
    Raises Refused("big_audio") as soon as it passes the cap."""
    buf = bytearray()
    while True:
        chunk = await request.content.read(65536)
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > MAX_BYTES:
            raise refused("big_audio", 413)


def _names(hass: Any, share: G.Share, eids: list) -> list[str]:
    labels = {e.entity_id: e.label for e in share.entities}
    out = []
    for e in eids:
        s = hass.states.get(e)
        out.append(labels.get(e) or (s.name if s is not None else e))
    return out


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def views() -> tuple:
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView
    from homeassistant.core import Context
    from .http import _Base, NO_STORE, _body, _bound, _fire, _home, _reply

    def _ok(request: Any, body: dict) -> Any:
        return _reply(request, {"ok": True, **body})

    class _AnnounceBase(_Base):
        def _judge(self, request: Any, an: Announcer, share: G.Share, person: Any, want: Any,
                   voice: bool) -> tuple[list, dict, dict]:
            hass = request.app["hass"]
            bound = _bound(hass, share)
            kinds, plans = {}, {}
            for eid in announce_entities(share, bound):
                kinds[eid], plat = an.kind_of(eid)
                plans[eid] = voice_plan(kinds[eid], plat, an.av)
            from . import recovery as R
            targets, skipped = judge_announce(share, person, want, voice, kinds, bound, R.is_paused(share),
                                              _now(), hass.config.time_zone, plans)
            return targets, skipped, {"kinds": kinds, "plans": plans}

        def _refused(self, st: Any, share: G.Share, person: Any, request: Any, err: G.Refused) -> Any:
            st.note("refused", share, code=err.code, action="announce", who=person.name if person else None, pid=person.id if person else None,
                    src=self._who(request))
            return self._refuse(err, request)

        async def _finish(self, request: Any, an: Announcer, st: Any, share: G.Share, person: Any,
                          jobs: list, skipped: dict, kind: str, length: dict) -> Any:
            hass = request.app["hass"]
            ctx = Context()
            targets = [j[0] for j in jobs]
            _fire(hass, share, "announce", person, ctx, entity_id=targets[0] if targets else None,
                  kind=kind, to=targets)
            res = await an.deliver(jobs, ctx)
            sent = [e for e in targets if res.get(e) is None]
            st.log("announce", share.id, who=person.name if person else None, pid=person.id if person else None, kind=kind, to=targets,
                   sent=len(sent), home=_home(request), src=self._who(request), **length)
            for e in targets:
                if res.get(e):
                    st.log("failed", share.id, entity=e, action="announce", who=person.name if person else None, pid=person.id if person else None,
                           error=res[e])
            rows = []
            for e, nm in zip(targets, _names(hass, share, targets)):
                rows.append({"entity_id": e, "name": nm, "ok": res.get(e) is None,
                             "say": None if res.get(e) is None else SAYS.get(res[e], SAYS["failed"])})
            for e, code in skipped.items():
                rows.append({"entity_id": e, "name": _names(hass, share, [e])[0], "ok": False, "say": SAYS[code]})
            ok_names = [r["name"] for r in rows if r["ok"]]
            bad = [r for r in rows if not r["ok"]]
            say = (f"Sent to {_join(ok_names)}." if ok_names else "Not sent.") + "".join(
                f" {r['name']}: {r['say']}" for r in bad)
            body = {"sent": rows, "say": say, "wait_s": an.limiter.wait_s(share.id, person.id if person else "", _now())}
            if not ok_names:
                return _reply(request, {"ok": False, "code": "failed", **body}, 502)
            return _ok(request, body)

    class AnnounceView(_AnnounceBase):
        url = "/api/scifx-share/{share_id}/announce"
        name = "api:xenia:announce"

        async def get(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            try:
                st, share, person = self._open(request, share_id)
            except G.Refused as err:
                return self._refuse(err, request)
            an = get(hass)
            bound = _bound(hass, share)
            if an is None or not announce_entities(share, bound):
                return self._refuse(refused("no_announce"), request)
            from . import recovery as R
            q = share.limit("announce_quiet")
            return _ok(request, {"speakers": an.speakers(share, bound), "max_chars": MAX_CHARS, "max_s": MAX_S,
                        "max_bytes": MAX_BYTES, "types": sorted(set(AUDIO_TYPES) - {"application/ogg"}),
                        "quiet": q, "quiet_now": in_quiet(q, _now(), hass.config.time_zone),
                        "quiet_say": quiet_say(q) if q else None, "paused": R.is_paused(share),
                        "signed_in": person is not None, "gap_s": GAP_S, "per_hour": PER_HOUR,
                        "wait_s": an.limiter.wait_s(share.id, person.id if person else "", _now())})

        async def post(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            try:
                body = await _body(request)            # a typed message: the usual 16 KB cap
                st, share, person = self._open(request, share_id)
            except G.Refused as err:
                return self._refuse(err, request)
            an = get(hass)
            if an is None:
                return self._refuse(refused("no_announce"), request)
            try:
                targets, skipped, info = self._judge(request, an, share, person, body.get("to"), False)
                text = clean_text(body.get("text"))
                an.limiter.take(share.id, person.id, _now())
            except G.Refused as err:
                return self._refused(st, share, person, request, err)
            spoken = f"{prefix(person.name)} {text}"
            kinds = info["kinds"]
            url = None
            if any(kinds[e] in (KIND_PLAYER, KIND_SATELLITE) for e in targets):
                got = await an.tts(spoken)
                if got is None:
                    if all(kinds[e] != KIND_ALEXA for e in targets):
                        return self._refused(st, share, person, request, refused("no_voice", 409))
                    skipped.update({e: "no_voice" for e in targets if kinds[e] != KIND_ALEXA})
                    targets = [e for e in targets if kinds[e] == KIND_ALEXA]
                else:
                    ext, data = got
                    if ext != "mp3" and an.av:
                        try:
                            data, _s = await hass.async_add_executor_job(build_clip, [data])
                            ext = "mp3"
                        except AudioError:
                            pass
                    url = an.url(await an.keep(share.id, data, ext))
            jobs = [(e, kinds[e], url, spoken) for e in targets]
            return await self._finish(request, an, st, share, person, jobs, skipped, "text", {"chars": len(text)})

    class AnnounceVoiceView(_AnnounceBase):
        url = "/api/scifx-share/{share_id}/announce/voice"
        name = "api:xenia:announce:voice"

        async def post(self, request: Any, share_id: str) -> Any:
            hass = request.app["hass"]
            # The one route past http.MAX_BODY: a recording of at most MAX_BYTES (1.5 MB),
            # refused on Content-Length and capped while reading. It is judged before any
            # of the upload is read, so nobody without the link and a code makes the home
            # read 1.5 MB. A proven home's MAC covers the body it read first (none here),
            # so a home connection cannot send one: voice is from a phone.
            try:
                st, share, person = self._open(request, share_id)
            except G.Refused as err:
                return self._refuse(err, request)
            an = get(hass)
            if an is None:
                return self._refuse(refused("no_announce"), request)
            raw_to = request.query.get("to") or ""
            want = "all" if raw_to == "all" else [x for x in raw_to.split(",") if x][:MAX_TARGETS]
            try:
                targets, skipped, info = self._judge(request, an, share, person, want, True)
                if request.content_length is not None and request.content_length > MAX_BYTES:
                    raise refused("big_audio", 413)
                # One recording at a time per share is read and decoded.
                if share.id in an.decoding:
                    raise refused("announce_wait", 429, "Another message is being sent. Try again in a moment.",
                                  {"wait_s": 2})
                # The attempt counts before anything is read: a recording that fails
                # (not audio, too long, cannot be decoded) uses up a message like one
                # that plays, so failures cannot be repeated without limit.
                an.limiter.take(share.id, person.id, _now())
            except G.Refused as err:
                return self._refused(st, share, person, request, err)
            plans = info["plans"]
            kinds = info["kinds"]
            jobs: list = []
            secs = None
            an.decoding.add(share.id)
            try:
                try:
                    data = await _read_body(request)
                    ext = check_upload(data, request.headers.get("Content-Type"))
                except G.Refused as err:
                    return self._refused(st, share, person, request, err)
                if any(plans[e] == "clip" for e in targets):
                    name_audio = await an.tts(prefix(person.name))
                    try:
                        mp3, secs = await hass.async_add_executor_job(
                            voice_clip, data, name_audio[1] if name_audio else None)
                    except AudioError as err:
                        code = err.code if err.code in SAYS else "bad_audio"
                        return self._refused(st, share, person, request, refused(code, 400))
            finally:
                an.decoding.discard(share.id)
            if secs is not None:
                url = an.url(await an.keep(share.id, mp3, "mp3"))
                jobs += [(e, kinds[e], url, prefix(person.name)) for e in targets if plans[e] == "clip"]
            if any(plans[e] == "original" for e in targets):
                url = an.url(await an.keep(share.id, data, ext))
                jobs += [(e, kinds[e], url, prefix(person.name)) for e in targets if plans[e] == "original"]
            cant = [e for e in targets if plans[e] == "cant"]
            if cant:
                got = await an.tts(cant_play(person.name))
                if got is not None:
                    url = an.url(await an.keep(share.id, got[1], got[0]))
                    jobs += [(e, kinds[e], url, cant_play(person.name)) for e in cant]
                else:
                    skipped.update({e: "no_voice" for e in cant})
            length = {"seconds": round(secs, 1)} if secs is not None else {"bytes": len(data)}
            return await self._finish(request, an, st, share, person, jobs, skipped, "voice", length)

    class ClipView(HomeAssistantView):
        """What a speaker fetches. The path is signed by Home Assistant (requires_auth with
        authSig) and holds a 256-bit token that ends after CLIP_S."""
        url = "/api/xenia-announce/clip/{name}"
        name = "api:xenia:announce:clip"
        requires_auth = True
        cors_allowed = False

        async def get(self, request: Any, name: str) -> Any:
            hass = request.app["hass"]
            an = get(hass)
            c = an.clips.get(name, _now()) if an is not None else None
            # A look at the disk: in the executor, never on the event loop.
            if c is None or not await hass.async_add_executor_job(os.path.isfile, c.path):
                return web.Response(status=404, headers=NO_STORE)
            return web.FileResponse(c.path, headers={**NO_STORE, "Content-Type": MIME.get(c.ext, "audio/mpeg")})

    return (AnnounceView, AnnounceVoiceView, ClipView)
