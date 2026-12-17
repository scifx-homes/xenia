"""Talking through a Reolink camera or doorbell over Reolink's own connection.

Home Assistant's WebRTC talk (go2rtc's backchannel) cannot reach a camera behind
a Reolink NVR. Reolink's own app talks over the native "Baichuan" protocol, and
Home Assistant's Reolink integration already holds a logged-in Baichuan
connection (reolink_aio) for every NVR and camera. Xenia borrows that connection
for the length of one talk: no second login, no password stored.

One talk, on the wire:

    10  TalkAbility   -> what the channel takes (IMA ADPCM, 16 kHz, mono, block size)
    201 TalkConfig    -> the chosen format; 422 = a talk is still open: reset, retry once
    202 talk data     -> one ADPCM block per message, paced to the wall clock
    11  TalkReset     -> always, in a finally

The phone page sends 16 kHz 16-bit mono PCM; TalkPump buffers it, drops audio
that is too late, encodes and paces it.

The top of this file is pure (no Home Assistant, no reolink_aio) so
tools/check_intercom.py can test it offline. Our own code, written from the
public IMA ADPCM algorithm and our protocol notes.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import sys
import time
import xml.etree.ElementTree as ET
from array import array
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

_LOGGER = logging.getLogger(__name__)

# Baichuan message ids
CMD_TALK_ABILITY = 10
CMD_TALK_RESET = 11
CMD_TALK_CONFIG = 201
CMD_TALK_DATA = 202

RATE_IN = 16000           # what the page sends: 16 kHz, 16-bit, mono, little-endian
FRAME_MAX = 8192          # bytes in one message from the page (it sends 640: 20 ms)
CAP_BPS = 40000           # bytes per second from one page (32000 is real time), burst of one second
PREBUF_S = 0.25           # buffered before the first block goes out
LEAD_S = 0.128            # audio kept queued in the camera ahead of the wall clock (2 blocks)
MAX_LAG_S = 0.30          # more than this waiting here: drop the oldest, back to PREBUF_S - LEAD_S
CATCHUP_S = 0.30          # sending fell this far behind (a stall): start the clock again
TAIL_S = 0.15             # after the last block, let the camera play it before the reset
IDLE_S = 45               # no sound from the page for this long: the talk ends ("silent")
PREROLL_MAX_S = 0.6       # start anyway this long after the first sound, with what there is
ABILITY_TIMEOUT_S = 5
CONFIG_TIMEOUT_S = 6
RESET_TIMEOUT_S = 5
ABILITY_TTL_S = 600       # a channel's talk ability is asked again after this
NO_ABILITY_TTL_S = 60     # ... and a "no" or a failure after this

XML_DECL = '<?xml version="1.0" encoding="UTF-8" ?>\n'
HEADER_MAGIC = bytes.fromhex("f0debc0a")
MESSAGE_CLASS = bytes.fromhex("1464")   # modern 24-byte header with a payload offset


# ------------------------------------------------------------------ IMA ADPCM
STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)
INDEX_ADJUST = (-1, -1, -1, -1, 2, 4, 6, 8)


class ImaBlockEncoder:
    """16-bit mono PCM -> IMA (DVI-4) blocks, WAV layout: a 4-byte header (first
    sample, int16 LE, which is also the predictor; step index; 0) and then the
    4-bit codes, the earlier sample in the low nibble. One block carries
    1 + 2 * data_bytes samples. The step index carries over from block to block."""

    def __init__(self, data_bytes: int) -> None:
        if data_bytes <= 0:
            raise ValueError("data_bytes must be positive")
        self.data_bytes = data_bytes
        self.samples_per_block = 1 + 2 * data_bytes
        self.index = 0

    def encode_block(self, pcm: Any) -> bytes:
        if len(pcm) != self.samples_per_block:
            raise ValueError("wrong block length")
        pred = int(pcm[0])
        pred = -32768 if pred < -32768 else 32767 if pred > 32767 else pred
        idx = self.index
        out = bytearray(struct.pack("<hBB", pred, idx, 0))
        steps, adjust = STEP_TABLE, INDEX_ADJUST
        lo = -1
        for k in range(1, len(pcm)):
            step = steps[idx]
            diff = int(pcm[k]) - pred
            code = 0
            if diff < 0:
                code = 8
                diff = -diff
            delta = step >> 3
            if diff >= step:
                code |= 4
                diff -= step
                delta += step
            half = step >> 1
            if diff >= half:
                code |= 2
                diff -= half
                delta += half
            if diff >= (step >> 2):
                code |= 1
                delta += step >> 2
            pred = pred - delta if code & 8 else pred + delta
            if pred > 32767:
                pred = 32767
            elif pred < -32768:
                pred = -32768
            idx += adjust[code & 7]
            if idx < 0:
                idx = 0
            elif idx > 88:
                idx = 88
            if lo < 0:
                lo = code
            else:
                out.append(lo | (code << 4))
                lo = -1
        self.index = idx
        return bytes(out)


# ------------------------------------------------------------------ framing
MEDIA_MAGIC_ADPCM = b"01wb"
HISI_AUDIO = 0x0100


def frame_adpcm(block: bytes) -> bytes:
    """One ADPCM block as a Baichuan media packet:
    "01wb" | u16 size | u16 size | u16 0x0100 | u16 (len(block) - 4) / 2 | block | zero pad,
    size = len(block) + 4, padded to 8 bytes on size (what the device itself sends:
    a 516-byte block gives a 528-byte packet). Proven on an NVR doorbell."""
    size = len(block) + 4
    head = MEDIA_MAGIC_ADPCM + struct.pack("<HHHH", size, size, HISI_AUDIO, (len(block) - 4) // 2)
    return head + block + b"\x00" * ((-size) % 8)


def data_header(cmd_id: int, channel: int, mess_id: int, ext_len: int, payload_len: int) -> bytes:
    """The 24-byte header: magic | u32 cmd | u32 body length | u8 ch_id | u24 mess_id |
    u16 status 0 | u16 class 0x6414 | u32 payload offset (= the extension's length).
    ch_id is channel + 1, as reolink_aio addresses channels."""
    return (HEADER_MAGIC + struct.pack("<II", cmd_id, ext_len + payload_len)
            + bytes([(channel + 1) & 0xFF]) + (mess_id % 16777216).to_bytes(3, "little")
            + b"\x00\x00" + MESSAGE_CLASS + struct.pack("<I", ext_len))


def data_message(enc_ext: bytes, channel: int, mess_id: int, media: bytes) -> bytes:
    """A 202 talk-data message: header, encrypted extension, then the media packet as it is."""
    return data_header(CMD_TALK_DATA, channel, mess_id, len(enc_ext), len(media)) + enc_ext + media


def talk_data_ext_xml(channel: int) -> str:
    return (XML_DECL + '<Extension version="1.1">\n<binaryData>1</binaryData>\n'
            f"<channelId>{int(channel)}</channelId>\n</Extension>\n")


# ------------------------------------------------------------------ ability and config
@dataclass(frozen=True)
class AudioCfg:
    audio_type: str
    sample_rate: int
    sample_precision: int
    length_per_encoder: int
    sound_track: str


@dataclass(frozen=True)
class TalkAbility:
    duplex: tuple
    stream_modes: tuple
    configs: tuple


def _int(text: Optional[str]) -> int:
    try:
        return int((text or "0").strip())
    except ValueError:
        return 0


def parse_talk_ability(xml_text: str) -> TalkAbility:
    """The reply to cmd 10. Raises ValueError when there is no <TalkAbility>."""
    if not isinstance(xml_text, str) or "<TalkAbility" not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        raise ValueError("no TalkAbility")
    root = ET.fromstring(xml_text.strip())
    ta = root if root.tag == "TalkAbility" else root.find(".//TalkAbility")
    if ta is None:
        raise ValueError("no TalkAbility")
    configs = tuple(AudioCfg(
        audio_type=(ac.findtext("audioType") or "").strip(),
        sample_rate=_int(ac.findtext("sampleRate")),
        sample_precision=_int(ac.findtext("samplePrecision")),
        length_per_encoder=_int(ac.findtext("lengthPerEncoder")),
        sound_track=(ac.findtext("soundTrack") or "").strip(),
    ) for ac in ta.findall("./audioConfigList/audioConfig"))
    return TalkAbility(
        duplex=tuple((e.text or "").strip() for e in ta.findall("./duplexList/duplex")),
        stream_modes=tuple((e.text or "").strip() for e in ta.findall("./audioStreamModeList/audioStreamMode")),
        configs=configs,
    )


def usable(cfg: AudioCfg) -> bool:
    return (cfg.audio_type.lower() == "adpcm" and cfg.sample_precision == 16 and cfg.sound_track.lower() == "mono"
            and 4000 <= cfg.sample_rate <= 48000 and 64 <= cfg.length_per_encoder <= 4096
            and cfg.length_per_encoder % 2 == 0)


def choose(ab: Optional[TalkAbility]) -> Optional[tuple[str, str, AudioCfg]]:
    """(duplex, stream mode, audio config) to ask for, or None when this channel cannot
    take our sound. The first of each that the device lists (what the proven test used)."""
    if ab is None or not ab.duplex or not ab.stream_modes:
        return None
    cfg = next((c for c in ab.configs if usable(c)), None)
    if cfg is None or not ab.duplex[0] or not ab.stream_modes[0]:
        return None
    return ab.duplex[0], ab.stream_modes[0], cfg


def _x(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def talk_config_xml(channel: int, duplex: str, mode: str, cfg: AudioCfg) -> str:
    """The ability echoed back with one choice each, plus the channel, minus the priority."""
    return (XML_DECL + "<body>\n" + '<TalkConfig version="1.1">\n'
            + f"<channelId>{int(channel)}</channelId>\n"
            + f"<duplex>{_x(duplex)}</duplex>\n"
            + f"<audioStreamMode>{_x(mode)}</audioStreamMode>\n"
            + "<audioConfig>\n"
            + f"<audioType>{_x(cfg.audio_type)}</audioType>\n"
            + f"<sampleRate>{int(cfg.sample_rate)}</sampleRate>\n"
            + f"<samplePrecision>{int(cfg.sample_precision)}</samplePrecision>\n"
            + f"<lengthPerEncoder>{int(cfg.length_per_encoder)}</lengthPerEncoder>\n"
            + f"<soundTrack>{_x(cfg.sound_track)}</soundTrack>\n"
            + "</audioConfig>\n" + "</TalkConfig>\n" + "</body>\n")


# ------------------------------------------------------------------ the pump
def resample(pcm: Any, n_out: int) -> list:
    """Linear resampling of one block's worth of samples to exactly n_out samples."""
    n_in = len(pcm)
    if n_in == n_out:
        return list(pcm)
    if n_in == 0:
        return [0] * n_out
    if n_in == 1:
        return [int(pcm[0])] * n_out
    out = []
    scale = (n_in - 1) / max(1, n_out - 1)
    for k in range(n_out):
        x = k * scale
        i = int(x)
        f = x - i
        a = pcm[i]
        b = pcm[i + 1] if i + 1 < n_in else a
        out.append(int(round(a + (b - a) * f)))
    return out


class TalkPump:
    """The page's PCM in, paced ADPCM media packets out.

    feed() takes what the page sends (refuses odd sizes, oversized frames and
    anything above CAP_BPS). run() waits for PREBUF_S of sound, then sends one
    block whenever the camera has less than LEAD_S queued, by the wall clock.
    Missing sound is sent as silence so the camera keeps the talk open; more
    than MAX_LAG_S waiting here is dropped, oldest first, so the delay cannot
    grow. stop() sends what is left and lets it play; abort() ends at once."""

    def __init__(self, send: Optional[Callable[[bytes], Awaitable[None]]] = None, *,
                 rate_in: int = RATE_IN, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                 prebuf_s: float = PREBUF_S, lead_s: float = LEAD_S, idle_s: float = IDLE_S) -> None:
        self.send = send
        self.rate_in = rate_in
        self.clock, self.sleep = clock, sleep
        self.prebuf_s, self.lead_s, self.idle_s = prebuf_s, lead_s, idle_s
        self.buf = array("h")
        self.stopping = False
        self.aborted: Optional[str] = None
        t = clock()
        self.created = t
        self.last_feed: Optional[float] = None
        self.first_feed: Optional[float] = None
        self.bucket, self.bucket_t = float(CAP_BPS), t
        self.bytes_in = 0
        self.dropped_cap = 0       # bytes refused for going too fast
        self.dropped_late = 0      # samples dropped for being too late
        self.silent_samples = 0    # samples of silence sent for sound that was not there
        self.blocks = 0
        self.sent_at: list = []    # when each block went out (kept for the first 2000)
        self.configure(RATE_IN, 512)

    def configure(self, rate_out: int, data_bytes: int) -> None:
        """The camera's format (from its talk ability)."""
        self.enc = ImaBlockEncoder(data_bytes)
        self.spb = self.enc.samples_per_block
        self.rate_out = rate_out
        self.block_s = self.spb / rate_out
        self.n_in = max(1, round(self.spb * self.rate_in / rate_out))

    # ------------------------------------------------------------ in
    def feed(self, data: Any) -> bool:
        if self.stopping or self.aborted:
            return False
        if not isinstance(data, (bytes, bytearray, memoryview)):
            return False
        n = len(data)
        if n == 0 or n % 2 or n > FRAME_MAX:
            return False
        now = self.clock()
        self.bucket = min(float(CAP_BPS), self.bucket + (now - self.bucket_t) * CAP_BPS)
        self.bucket_t = now
        if n > self.bucket:
            self.dropped_cap += n
            return False
        self.bucket -= n
        a = array("h")
        a.frombytes(bytes(data))
        if sys.byteorder != "little":
            a.byteswap()
        self.buf.extend(a)
        self.bytes_in += n
        self.last_feed = now
        if self.first_feed is None:
            self.first_feed = now
        return True

    def stop(self) -> None:
        self.stopping = True

    def abort(self, why: str) -> None:
        if not self.aborted:
            self.aborted = why

    @property
    def buffered_s(self) -> float:
        return len(self.buf) / self.rate_in

    # ------------------------------------------------------------ out
    def take_block(self) -> list:
        """The next block's samples at the camera's rate: drops what is too late,
        pads what is missing with silence."""
        if len(self.buf) > MAX_LAG_S * self.rate_in:
            keep = int(max(self.prebuf_s - self.lead_s, 0.05) * self.rate_in)
            drop = len(self.buf) - keep
            del self.buf[:drop]
            self.dropped_late += drop
        got = self.buf[:self.n_in]
        del self.buf[:self.n_in]
        pcm = list(got)
        if len(pcm) < self.n_in:
            self.silent_samples += self.n_in - len(pcm)
            pcm.extend([0] * (self.n_in - len(pcm)))
        return resample(pcm, self.spb)

    def next_packet(self) -> bytes:
        return frame_adpcm(self.enc.encode_block(self.take_block()))

    async def run(self) -> str:
        """Until stop() has drained, abort(), or IDLE_S without sound. Returns why it ended:
        "stopped", "silent" or the abort reason."""
        if self.send is None:
            raise RuntimeError("no sender")
        # 1. wait for enough sound (or the first sound and a little time)
        while True:
            if self.aborted:
                return self.aborted
            now = self.clock()
            if self.stopping and not self.buf:
                return "stopped"
            if self.buffered_s >= self.prebuf_s or self.stopping:
                break
            if self.first_feed is not None and now - self.first_feed >= PREROLL_MAX_S:
                break
            if now - (self.last_feed or self.created) >= self.idle_s:
                return "silent"
            await self.sleep(0.01)
        # 2. paced blocks
        t0 = self.clock()
        i = 0
        why = "stopped"
        while True:
            if self.aborted:
                return self.aborted
            if self.stopping and not self.buf:
                break
            now = self.clock()
            if not self.stopping and now - (self.last_feed or t0) >= self.idle_s:
                why = "silent"
                break
            due = t0 + i * self.block_s - self.lead_s
            if due > now:
                await self.sleep(min(due - now, 0.05))
                continue
            if now - due > CATCHUP_S:
                t0 = now - i * self.block_s + self.lead_s        # a stall: start the clock again
            pkt = self.next_packet()
            await self.send(pkt)
            if len(self.sent_at) < 2000:
                self.sent_at.append(self.clock())
            self.blocks += 1
            i += 1
        # 3. let the camera play what it has, then the caller resets
        end = t0 + i * self.block_s + TAIL_S
        while not self.aborted and self.clock() < end:
            await self.sleep(min(0.05, end - self.clock()))
        return self.aborted or why


# ================================================================== reolink_aio (Home Assistant side)
# What we use from reolink_aio; a self-check looks for each before talk is offered.
NEEDS = (
    "reolink_aio.baichuan.baichuan.Baichuan.send(cmd_id, channel, body, retry)",
    "reolink_aio.baichuan.baichuan.Baichuan._aes_encrypt",
    "reolink_aio.exceptions.ApiError.rspCode",
    "Baichuan instance: _mess_id (int), _connection (once connected: send_without_wait)",
)


def self_check() -> tuple[bool, str]:
    """(True, "") when every reolink_aio internal we need is there, else (False, what is missing).
    Imports reolink_aio: run it where a blocking import is fine, or when it is imported already."""
    try:
        import inspect
        from reolink_aio.baichuan.baichuan import Baichuan
        from reolink_aio.exceptions import ApiError
    except Exception as err:  # noqa: BLE001 - reolink_aio missing or moved
        return False, f"reolink_aio not importable ({type(err).__name__}: {err})"
    try:
        params = inspect.signature(Baichuan.send).parameters
    except (TypeError, ValueError):
        return False, "Baichuan.send has no signature"
    missing = [p for p in ("cmd_id", "channel", "body", "retry") if p not in params]
    if missing:
        return False, f"Baichuan.send lacks {', '.join(missing)}"
    if not callable(getattr(Baichuan, "_aes_encrypt", None)):
        return False, "Baichuan._aes_encrypt is missing"
    try:
        if ApiError("x", rspCode=422).rspCode != 422:
            return False, "ApiError.rspCode is not kept"
    except TypeError:
        return False, "ApiError has no rspCode"
    return True, ""


def instance_ok(bc: Any) -> str:
    """"" when this Baichuan object has what one talk needs, else what is missing."""
    if bc is None:
        return "no Baichuan connection"
    if not isinstance(getattr(bc, "_mess_id", None), int):
        return "Baichuan._mess_id is missing"
    if not hasattr(bc, "_connection"):
        return "Baichuan._connection is missing"
    for name in ("send", "_aes_encrypt"):
        if not callable(getattr(bc, name, None)):
            return f"Baichuan.{name} is missing"
    con = getattr(bc, "_connection", None)
    if con is not None and not callable(getattr(con, "send_without_wait", None)):
        return "Baichuan._connection.send_without_wait is missing"
    return ""


class TalkBusy(Exception):
    """Someone is already talking through this channel (from this home)."""


class TalkLost(Exception):
    """The connection to the camera is gone."""


@dataclass
class Target:
    entity_id: str
    entry_id: str
    channel: int
    api: Any        # reolink_aio Host
    bc: Any         # its logged-in Baichuan

    @property
    def key(self) -> tuple:
        return (self.entry_id, self.channel)


class ReolinkTalk:
    """One per home. Finds the Reolink connection behind a camera entity and runs talks on it."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self.ok: Optional[bool] = None
        self.why = ""
        self._said: set = set()
        self._ability: dict = {}           # (entry_id, channel) -> (expires, TalkAbility or None)
        self._locks: dict = {}             # (entry_id, channel) -> asyncio.Lock

    def _once(self, key: str, level: int, msg: str, *args: Any) -> None:
        if key in self._said:
            return
        self._said.add(key)
        _LOGGER.log(level, msg, *args)

    # ------------------------------------------------------------ the self-check
    def check_now(self) -> bool:
        """The self-check, when reolink_aio is already imported (it is whenever a Reolink entry is loaded)."""
        if self.ok is None and "reolink_aio" in sys.modules:
            self.apply_check(self_check())
        return bool(self.ok)

    def apply_check(self, res: tuple[bool, str]) -> None:
        self.ok, self.why = res
        if self.ok:
            self._once("check", logging.INFO, "Xenia intercom: talking through Reolink cameras over Reolink's own connection is on")
        else:
            self._once("check", logging.WARNING, "Xenia intercom: talking through Reolink cameras behind an NVR is off: %s. "
                       "Watching and other cameras are not affected.", self.why)

    async def async_check(self) -> None:
        """At start: only when Reolink is set up (importing reolink_aio otherwise is pointless)."""
        try:
            if not self.hass.config_entries.async_entries("reolink") and "reolink_aio" not in sys.modules:
                return
            if self.ok is None:
                self.apply_check(await self.hass.async_add_executor_job(self_check))
        except Exception:  # noqa: BLE001 - a self-check must never break the intercom
            _LOGGER.exception("Xenia intercom: Reolink talk self-check failed")
            self.ok, self.why = False, "self-check failed"

    # ------------------------------------------------------------ entity -> connection
    def target(self, entity_id: str) -> Optional[Target]:
        """The Reolink connection and channel behind this camera entity, or None
        (not a Reolink camera, Reolink not loaded, or talk over Baichuan is off)."""
        hass = self.hass
        if self.ok is False:
            return None
        try:
            from homeassistant.config_entries import ConfigEntryState
            from homeassistant.helpers import entity_registry as er
            ent = er.async_get(hass).async_get(entity_id)
            if ent is None or ent.platform != "reolink" or not ent.config_entry_id:
                return None
            if not self.check_now():
                return None
            entry = hass.config_entries.async_get_entry(ent.config_entry_id)
            if entry is None or entry.domain != "reolink" or entry.state is not ConfigEntryState.LOADED:
                return None
            host = getattr(getattr(entry, "runtime_data", None), "host", None)   # ReolinkData.host (ReolinkHost)
            api = getattr(host, "api", None)                                       # reolink_aio Host
            bc = getattr(api, "baichuan", None)
            if api is None or bc is None:
                self._once("shape", logging.WARNING, "Xenia intercom: the Reolink integration's runtime data has no "
                           "host.api.baichuan; Reolink talk is off")
                return None
            from .intercom import _camera
            cam = _camera(hass, entity_id, need_on=False)
            ch = getattr(cam, "_channel", None)                                    # ReolinkChannelCoordinatorEntity
            if not isinstance(ch, int) or isinstance(ch, bool) or not 0 <= ch < 250:
                self._once("ch:" + entity_id, logging.WARNING, "Xenia intercom: no Reolink channel for %s; "
                           "talk goes over WebRTC there", entity_id)
                return None
            chans = getattr(api, "channels", None)
            if isinstance(chans, (list, tuple, set)) and chans and ch not in chans:
                return None
            bad = instance_ok(bc)
            if bad:
                self._once("inst", logging.WARNING, "Xenia intercom: Reolink talk is off: %s", bad)
                return None
            return Target(entity_id, entry.entry_id, ch, api, bc)
        except Exception:  # noqa: BLE001 - never let a lookup break live video
            self._once("lookup", logging.WARNING, "Xenia intercom: looking up the Reolink connection for %s failed",
                       entity_id, exc_info=True)
            return None

    # ------------------------------------------------------------ talk ability
    async def ability(self, t: Target, fresh: bool = False) -> Optional[TalkAbility]:
        now = time.monotonic()
        hit = self._ability.get(t.key)
        if hit and hit[0] > now and not fresh:
            return hit[1]
        ab: Optional[TalkAbility] = None
        try:
            xml = await asyncio.wait_for(t.bc.send(cmd_id=CMD_TALK_ABILITY, channel=t.channel, retry=1),
                                         ABILITY_TIMEOUT_S)
            ab = parse_talk_ability(xml)
            if choose(ab) is None:
                self._once("noab:%s" % (t.key,), logging.INFO, "Xenia intercom: %s offers no talk format Xenia can "
                           "send (%s)", t.entity_id, ab)
                ab = None
        except Exception as err:  # noqa: BLE001 - no talk on this channel, or the device did not answer
            _LOGGER.debug("Xenia intercom: talk ability of %s: %s", t.entity_id, err)
            ab = None
        self._ability[t.key] = (now + (ABILITY_TTL_S if ab else NO_ABILITY_TTL_S), ab)
        return ab

    async def can_talk(self, entity_id: str) -> bool:
        t = self.target(entity_id)
        return t is not None and await self.ability(t) is not None

    def busy(self, entity_id: str) -> bool:
        t = self.target(entity_id)
        lock = self._locks.get(t.key) if t else None
        return bool(lock and lock.locked())

    # ------------------------------------------------------------ one talk
    async def _configure(self, t: Target, body: str) -> None:
        from reolink_aio.exceptions import ApiError
        try:
            await t.bc.send(cmd_id=CMD_TALK_CONFIG, channel=t.channel, body=body, retry=1)
        except ApiError as err:
            if getattr(err, "rspCode", None) != 422:
                raise
            # 422: a talk is still open (ours, left by a restart, or another client's).
            # Reset and try once more, as Reolink's own app does.
            _LOGGER.info("Xenia intercom: %s had a talk open; resetting it", t.entity_id)
            await t.bc.send(cmd_id=CMD_TALK_RESET, channel=t.channel, retry=1)
            await t.bc.send(cmd_id=CMD_TALK_CONFIG, channel=t.channel, body=body, retry=1)

    async def talk(self, entity_id: str, pump: TalkPump, on_ready: Optional[Callable[[], None]] = None) -> str:
        """Run one talk: ability, config, the pump's blocks, reset (always). Returns why it ended.
        Raises TalkBusy when this channel is already talking."""
        t = self.target(entity_id)
        if t is None:
            return "no_talk_here"
        lock = self._locks.setdefault(t.key, asyncio.Lock())
        if lock.locked():
            raise TalkBusy(entity_id)
        async with lock:
            ab = await self.ability(t)
            pick = choose(ab)
            if pick is None:
                return "no_talk_here"
            duplex, mode, cfg = pick
            pump.configure(cfg.sample_rate, cfg.length_per_encoder // 2)
            try:
                await asyncio.wait_for(self._configure(t, talk_config_xml(t.channel, duplex, mode, cfg)),
                                       CONFIG_TIMEOUT_S)
                if pump.aborted:
                    return pump.aborted
                bad = instance_ok(t.bc)              # connected now: the connection's writer is checked too
                if bad:
                    self._once("inst", logging.WARNING, "Xenia intercom: Reolink talk is off: %s", bad)
                    self.ok, self.why = False, bad
                    return "talk_failed"
                enc_ext = t.bc._aes_encrypt(talk_data_ext_xml(t.channel).encode("utf-8"))
                bc = t.bc
                bc._mess_id = (bc._mess_id + 1) % 16777216     # one message id for the whole talk
                mess_id = bc._mess_id

                async def send(media: bytes) -> None:
                    con = bc._connection
                    if con is None or getattr(con, "connection_open", True) is False:
                        raise TalkLost(entity_id)
                    await con.send_without_wait(data_message(enc_ext, t.channel, mess_id, media), CMD_TALK_DATA)
                pump.send = send
                if on_ready is not None:
                    on_ready()
                return await pump.run()
            except TalkLost:
                return "camera_gone"
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Xenia intercom: talking through %s failed: %s", entity_id, err)
                self._ability.pop(t.key, None)
                return "talk_failed"
            finally:
                try:
                    await asyncio.wait_for(t.bc.send(cmd_id=CMD_TALK_RESET, channel=t.channel, retry=1),
                                           RESET_TIMEOUT_S)
                except Exception as err:  # noqa: BLE001 - the next talk resets on 422 anyway
                    _LOGGER.debug("Xenia intercom: talk reset on %s: %s", entity_id, err)
