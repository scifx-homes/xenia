"""Offline checks for talking through Reolink's own connection (reolink_talk.py) and
its routing in intercom.py. Run from tools/check_intercom.py (which passes its `ck`).

Nothing here talks to a device. The "device" is a fake Baichuan object that records
every message; the decoder below is written separately from the encoder (and
libsndfile, through the `soundfile` package, decodes the same blocks when it is
installed, e.g. in the dev venv).
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import struct
import sys
import time
import types


# ------------------------------------------------------------------ an independent IMA decoder
_IMA_STEPS = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
    107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767]


def decode_wav_ima_block(block: bytes) -> list:
    """WAV IMA ADPCM, mono: header (int16 sample, u8 index, u8 0), then nibbles low-first."""
    sample = int.from_bytes(block[0:2], "little", signed=True)
    index = block[2]
    out = [sample]
    nibbles = []
    for b in block[4:]:
        nibbles += [b & 15, b >> 4]
    for nib in nibbles:
        step = _IMA_STEPS[index]
        mag = nib & 7
        diff = step >> 3
        diff += step if mag & 4 else 0
        diff += step >> 1 if mag & 2 else 0
        diff += step >> 2 if mag & 1 else 0
        sample = max(-32768, min(32767, sample - diff if nib & 8 else sample + diff))
        index = max(0, min(88, index + (-1 if mag < 4 else 2 * (mag - 3))))
        out.append(sample)
    return out


def wav_ima(blocks: list, rate: int, block_align: int, spb: int) -> bytes:
    """A WAV file around the blocks (format 0x11), for libsndfile."""
    data = b"".join(blocks)
    fmt = struct.pack("<HHIIHHHH", 0x11, 1, rate, rate * block_align // spb, block_align, 4, 2, spb)
    fact = struct.pack("<I", spb * len(blocks))
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<I", 4) + fact
            + b"data" + struct.pack("<I", len(data)) + data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def snr(ref: list, got: list) -> float:
    n = min(len(ref), len(got))
    sig = sum(x * x for x in ref[:n])
    err = sum((a - b) ** 2 for a, b in zip(ref[:n], got[:n]))
    return 10 * math.log10(sig / max(err, 1))


def melody(rate: int, seconds: float) -> list:
    """A spoken-like test signal: a gliding tone with a syllable rhythm."""
    out = []
    for k in range(int(rate * seconds)):
        t = k / rate
        f = 300 + 200 * math.sin(2 * math.pi * 0.7 * t)
        env = max(0.0, math.sin(2 * math.pi * 3 * t)) ** 0.5
        out.append(int(9000 * env * math.sin(2 * math.pi * f * t + 3 * math.sin(2 * math.pi * 5 * t))))
    return out


def pcm_bytes(samples: list) -> bytes:
    return struct.pack("<%dh" % len(samples), *samples)


def fill(pump, samples: list) -> None:
    """Put this much sound in at once, in 20 ms frames (the byte cap is lifted: a test shortcut)."""
    for k in range(0, len(samples), 320):
        pump.bucket = pump.bucket_t = 0.0      # refilled to a full second at every frame
        assert pump.feed(pcm_bytes(samples[k:k + 320]))


# ------------------------------------------------------------------ a fake reolink_aio
class FakeApiError(Exception):
    def __init__(self, message: str, translation_key: str = "", rspCode=None):
        super().__init__(message)
        self.rspCode = rspCode


ABILITY_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body><TalkAbility version="1.1">
<duplexList><duplex>FDX</duplex></duplexList>
<audioStreamModeList><audioStreamMode>followVideoStream</audioStreamMode></audioStreamModeList>
<audioConfigList><audioConfig><priority>0</priority><audioType>adpcm</audioType><sampleRate>16000</sampleRate>
<samplePrecision>16</samplePrecision><lengthPerEncoder>1024</lengthPerEncoder><soundTrack>mono</soundTrack>
</audioConfig></audioConfigList></TalkAbility></body>
"""


class FakeConn:
    def __init__(self, bc):
        self.bc = bc
        self.connection_open = True

    async def send_without_wait(self, data: bytes, cmd_id=None, timeout=15):
        self.bc.log.append(("raw", cmd_id, data, time.monotonic()))


class FakeBaichuan:
    """Records every message; answers 10/201/11 like the NVR did."""

    def __init__(self, ability=ABILITY_XML, busy_once=False, config_error=None, ability_error=None):
        self._mess_id = 41
        self._connection = FakeConn(self)
        self.log = []
        self.ability_xml, self.busy_once, self.config_error, self.ability_error = ability, busy_once, config_error, ability_error

    def _aes_encrypt(self, b: bytes) -> bytes:
        return bytes(x ^ 0x5A for x in b)       # stands in for AES: same length, not the plain text

    async def send(self, cmd_id, channel=None, sub_channel=None, body="", extension="", payload=b"",
                   enc_type=None, message_class="1464", ch_id=None, mess_id=None, retry=3):
        self._mess_id += 1
        self.log.append(("send", cmd_id, channel, body))
        if cmd_id == 10:
            if self.ability_error:
                raise self.ability_error
            return self.ability_xml
        if cmd_id == 201:
            if self.busy_once:
                self.busy_once = False
                raise sys.modules["reolink_aio.exceptions"].ApiError("busy", rspCode=422)
            if self.config_error:
                raise self.config_error
            return ""
        return ""


def run(ck, G, I, _load, PKG):
    # reolink_aio.exceptions is imported inside reolink_talk; stand one in where the real one is missing.
    try:
        import reolink_aio.baichuan.baichuan  # noqa: F401  (0.2x, as Home Assistant ships it)
        real_aio = True
    except Exception:  # noqa: BLE001
        real_aio = False
    try:
        import reolink_aio.exceptions  # noqa: F401
    except Exception:  # noqa: BLE001
        for name in ("reolink_aio", "reolink_aio.exceptions"):
            sys.modules[name] = types.ModuleType(name)
        sys.modules["reolink_aio.exceptions"].ApiError = FakeApiError
    if not real_aio:
        print("  (reolink_aio with Baichuan not installed: its self-check is skipped; run with the dev venv for it)")
    RT = _load("reolink_talk")

    # ============================================================== 11. encoder
    ck("rt: the step table is the standard IMA table", list(RT.STEP_TABLE) == _IMA_STEPS)
    enc = RT.ImaBlockEncoder(512)
    ck("rt: 1024-byte encoder -> 1025 samples per block", enc.samples_per_block == 1025)
    sig = melody(16000, 2.0)
    pad = (-len(sig)) % 1025
    blocks = [enc.encode_block((sig + [0] * pad)[i:i + 1025]) for i in range(0, len(sig) + pad, 1025)]
    ck("rt: every block is 516 bytes (lengthPerEncoder/2 + 4)", all(len(b) == 516 for b in blocks))
    ck("rt: block header: first sample verbatim, index byte, zero",
       struct.unpack_from("<h", blocks[0])[0] == sig[0] and blocks[0][3] == 0)
    dec = []
    for b in blocks:
        dec += decode_wav_ima_block(b)
    s1 = snr(sig, dec)
    ck(f"rt: decodes back with an independent IMA decoder (SNR {s1:.1f} dB > 20)", s1 > 20)
    ck("rt: the step index carries over between blocks", any(b[2] != 0 for b in blocks[1:]))
    try:
        import numpy as np
        import soundfile as sf
        data, rate = sf.read(io.BytesIO(wav_ima(blocks, 16000, 516, 1025)), dtype="int16")
        s2 = snr(sig, [int(x) for x in np.asarray(data).ravel()])
        ck(f"rt: libsndfile decodes the same blocks (SNR {s2:.1f} dB > 20, {rate} Hz)", s2 > 20 and rate == 16000)
        ck("rt: libsndfile and the independent decoder agree sample for sample",
           [int(x) for x in np.asarray(data).ravel()[:len(dec)]] == dec[:len(np.asarray(data).ravel())])
    except ImportError:
        print("  (soundfile not installed: libsndfile cross-check skipped; run with the dev venv for it)")
    loud = [32767, -32768] * 512 + [32767]
    e2 = RT.ImaBlockEncoder(512)
    ck("rt: full-scale square wave does not overflow", len(e2.encode_block(loud)) == 516 and 0 <= e2.index <= 88)
    ck("rt: a block of the wrong length is refused", _raises(lambda: e2.encode_block([0] * 10)))

    # ============================================================== 12. framing and XML
    fr = RT.frame_adpcm(blocks[0])
    ck("rt: media packet: '01wb', size 520 twice, 0x0100, 256",
       fr[:4] == b"01wb" and struct.unpack_from("<HHHH", fr, 4) == (520, 520, 0x0100, 256))
    ck("rt: media packet: 528 bytes (block + 12, padded on size, as proven)", len(fr) == 528 and fr[12:528] == blocks[0])
    ext = b"x" * 100
    msg = RT.data_message(ext, 0, 0x123456, fr)
    hdr = struct.unpack_from("<4sIIBBBBHHI", msg)
    ck("rt: 202 header: magic, cmd 202, length = ext + media",
       msg[:4] == bytes.fromhex("f0debc0a") and hdr[1] == 202 and hdr[2] == 100 + 528)
    ck("rt: 202 header: ch_id = channel + 1, then the 24-bit message id",
       msg[12] == 1 and int.from_bytes(msg[13:16], "little") == 0x123456)
    ck("rt: 202 header: status 0, class 0x6414 (written 14 64), payload offset = ext length",
       msg[16:18] == b"\0\0" and msg[18:20] == bytes.fromhex("1464") and struct.unpack_from("<I", msg, 20)[0] == 100)
    ck("rt: 202 body: extension then the media packet as it is", msg[24:124] == ext and msg[124:] == fr)
    ck("rt: channel 3 -> ch_id 4", RT.data_message(b"", 3, 1, b"")[12] == 4)
    ck("rt: data extension names binaryData and the channel",
       "<binaryData>1</binaryData>" in RT.talk_data_ext_xml(2) and "<channelId>2</channelId>" in RT.talk_data_ext_xml(2))
    ab = RT.parse_talk_ability(ABILITY_XML)
    ck("rt: ability parsed", ab.duplex == ("FDX",) and ab.stream_modes == ("followVideoStream",)
       and ab.configs[0] == RT.AudioCfg("adpcm", 16000, 16, 1024, "mono"))
    pick = RT.choose(ab)
    ck("rt: choose: FDX, followVideoStream, adpcm 16 kHz", pick and pick[0] == "FDX" and pick[1] == "followVideoStream")
    cfg_xml = RT.talk_config_xml(0, *pick)
    ck("rt: TalkConfig echoes the choice with the channel, no priority",
       all(x in cfg_xml for x in ("<channelId>0</channelId>", "<duplex>FDX</duplex>",
                                  "<audioStreamMode>followVideoStream</audioStreamMode>", "<audioType>adpcm</audioType>",
                                  "<sampleRate>16000</sampleRate>", "<lengthPerEncoder>1024</lengthPerEncoder>",
                                  "<soundTrack>mono</soundTrack>")) and "priority" not in cfg_xml
       and cfg_xml.startswith('<?xml version="1.0" encoding="UTF-8" ?>'))
    ck("rt: no ability (empty lists) -> no talk", RT.choose(RT.parse_talk_ability(
        "<body><TalkAbility><duplexList/><audioStreamModeList/><audioConfigList/></TalkAbility></body>")) is None)
    ck("rt: a format we cannot send (aac) -> no talk", RT.choose(RT.parse_talk_ability(
        ABILITY_XML.replace("adpcm", "aac"))) is None)
    ck("rt: a reply without TalkAbility is refused", _raises(lambda: RT.parse_talk_ability("<body/>")))
    ck("rt: an XML entity trick is refused", _raises(lambda: RT.parse_talk_ability(
        '<!DOCTYPE x [<!ENTITY a "b">]><TalkAbility/>')))

    # ============================================================== 13. the pump: cap, late audio, silence, pacing
    clock = [100.0]
    p = RT.TalkPump(clock=lambda: clock[0])
    frame = b"\x01\x00" * 320                                   # 20 ms
    ok = [p.feed(frame) for _ in range(62)]                     # 39 680 bytes at one instant: inside the 1 s burst
    ck("rt cap: a second's worth at once is taken", all(ok))
    ck("rt cap: more than CAP_BPS is refused", not p.feed(frame) and p.dropped_cap == 640)
    clock[0] += 0.5
    ck("rt cap: half a second later there is room again", p.feed(frame))
    ck("rt cap: odd sizes, empty and oversized frames are refused",
       not p.feed(b"\x00") and not p.feed(b"") and not p.feed(b"\x00" * (RT.FRAME_MAX + 2)) and not p.feed("text"))
    before = len(p.buf)
    blk = p.take_block()
    ck("rt late: more than 300 ms waiting is cut to the newest (prebuffer - lead) before the next block",
       p.dropped_late == before - int((RT.PREBUF_S - RT.LEAD_S) * 16000) and len(blk) == 1025)
    p2 = RT.TalkPump(clock=lambda: clock[0])
    p2.feed(b"\x10\x00" * 100)
    blk = p2.take_block()
    ck("rt silence: a short buffer is padded with silence", blk[:100] == [16] * 100 and blk[100:] == [0] * 925
       and p2.silent_samples == 925)
    ck("rt silence: an empty buffer gives a silent block", p2.take_block() == [0] * 1025)
    p3 = RT.TalkPump()
    p3.configure(8000, 256)
    fill(p3, melody(16000, 0.2))
    ck("rt rate: an 8 kHz camera gets 513-sample blocks from 1026 input samples",
       p3.spb == 513 and p3.n_in == 1026 and len(p3.take_block()) == 513)
    p.stop()
    ck("rt stop: nothing is taken after stop", not p.feed(frame))

    async def paced(seconds: float, lead: float = RT.LEAD_S, prebuf: float = RT.PREBUF_S):
        sent = []
        sig = melody(16000, seconds)

        async def send(pkt):
            sent.append((time.monotonic(), pkt))
        pump = RT.TalkPump(send, prebuf_s=prebuf, lead_s=lead)
        t_start = time.monotonic()

        async def page():
            for k in range(0, len(sig), 320):              # 20 ms frames, in real time
                pump.feed(pcm_bytes(sig[k:k + 320]))
                due = t_start + (k + 320) / 16000
                await asyncio.sleep(max(0, due - time.monotonic()))
            pump.stop()
        feeder = asyncio.ensure_future(page())
        why = await pump.run()
        await feeder
        return why, sent, sig, t_start, time.monotonic(), pump

    why, sent, sig, t_start, t_end, pump = asyncio.run(paced(1.6))
    n_expected = math.ceil(len(sig) / 1025)
    ck("rt pace: ends 'stopped' after the page stops", why == "stopped")
    ck(f"rt pace: every sample went out ({len(sent)} blocks, {n_expected} expected, +1 for the tail at most)",
       n_expected <= len(sent) <= n_expected + 1)
    first = sent[0][0] - t_start
    ck(f"rt pace: the first block waits for the prebuffer ({first * 1000:.0f} ms, ~{RT.PREBUF_S * 1000:.0f})",
       RT.PREBUF_S - 0.03 <= first <= RT.PREBUF_S + 0.12)
    t0 = sent[0][0]
    worst = max(s[0] - (t0 + i * pump.block_s - RT.LEAD_S) for i, s in enumerate(sent) if t0 + i * pump.block_s - RT.LEAD_S > t0)
    early = min(s[0] - (t0 + i * pump.block_s - RT.LEAD_S) for i, s in enumerate(sent))
    ck(f"rt pace: blocks follow the wall clock (late by at most {worst * 1000:.0f} ms, never early: {early * 1000:.0f} ms)",
       worst < 0.06 and early > -0.005)
    span = sent[-1][0] - sent[0][0]
    ck(f"rt pace: {len(sent)} blocks over {span:.2f} s (real time, not a burst)",
       span >= (len(sent) - 1) * pump.block_s - RT.LEAD_S - 0.05)
    ck(f"rt pace: after the last block it waits for the camera to play it ({(t_end - sent[-1][0]) * 1000:.0f} ms)",
       t_end - sent[-1][0] >= RT.TAIL_S)
    out = []
    for _, pkt in sent:
        out += decode_wav_ima_block(pkt[12:12 + 516])
    energy = sum(x * x for x in out) / max(1, len(out))
    ck(f"rt pace: what went out decodes to the page's sound (rms {math.sqrt(energy):.0f}, SNR {snr(sig, out):.1f} dB)",
       snr(sig, out) > 18)
    ck("rt pace: nothing dropped or padded in a clean run", pump.dropped_late == 0 and pump.silent_samples <= 1025)

    async def idle():
        sent = []

        async def send(pkt):
            sent.append(pkt)
        p = RT.TalkPump(send, idle_s=0.4)
        t = time.monotonic()
        why = await p.run()
        p2 = RT.TalkPump(send, idle_s=0.4)
        fill(p2, [100] * 6000)
        why2 = await p2.run()
        return why, time.monotonic() - t, why2, len(sent)
    why, took, why2, n = asyncio.run(idle())
    ck("rt idle: no sound at all for the idle time ends it 'silent'", why == "silent")
    ck("rt idle: sound and then none keeps sending silence, then ends 'silent'", why2 == "silent" and n > 6)

    async def abort():
        sent = []

        async def send(pkt):
            sent.append(pkt)
        p = RT.TalkPump(send)
        fill(p, [100] * 16000)
        task = asyncio.ensure_future(p.run())
        await asyncio.sleep(0.4)
        t = time.monotonic()
        p.abort("revoked")
        why = await task
        return why, time.monotonic() - t, len(sent)
    why, took, n = asyncio.run(abort())
    ck(f"rt abort: ends at once with the reason ({took * 1000:.0f} ms)", why == "revoked" and took < 0.1)

    # ============================================================== 14. the adapter (a fake Baichuan)
    class Talk(RT.ReolinkTalk):
        def __init__(self, bc, ch=0):
            super().__init__(hass=None)
            self.ok = True
            self.bc, self.ch = bc, ch

        def target(self, entity_id):
            if self.ok is False:
                return None
            return RT.Target(entity_id, "entry1", self.ch, object(), self.bc) if self.bc else None

    async def one(bc, seconds=0.5, ch=0, abort_at=None):
        t = Talk(bc, ch)
        p = RT.TalkPump()
        fill(p, melody(16000, seconds))
        if abort_at is None:
            p.stop()
        ready = []
        if abort_at is not None:
            asyncio.get_running_loop().call_later(abort_at, p.abort, "revoked")
        why = await t.talk("camera.side_door", p, on_ready=lambda: ready.append(1))
        return why, ready, p

    bc = FakeBaichuan()
    why, ready, pump = asyncio.run(one(bc, 0.5, ch=2))
    cmds = [e[1] for e in bc.log]
    ck("adapter: ability, config, data, reset, in that order",
       cmds[0] == 10 and cmds[1] == 201 and cmds[-1] == 11 and set(cmds[2:-1]) == {202})
    ck("adapter: the talk was ready before data went out", ready == [1])
    raws = [e[2] for e in bc.log if e[0] == "raw"]
    ids = {int.from_bytes(r[13:16], "little") for r in raws}
    ck("adapter: every data message uses one message id, a fresh one", len(ids) == 1 and min(ids) > 41)
    ck("adapter: channel 2 -> ch_id 3 in every data message, channel in the extension",
       all(r[12] == 3 for r in raws) and all(b"<channelId>2</channelId>" in bytes(x ^ 0x5A for x in r[24:24 + struct.unpack_from("<I", r, 20)[0]]) for r in raws))
    ck("adapter: the extension is encrypted (never plain XML on the wire)", all(b"<?xml" not in r for r in raws))
    ck("adapter: TalkConfig body names channel 2", "<channelId>2</channelId>" in bc.log[1][3])
    ck("adapter: ends 'stopped'", why == "stopped")

    bc = FakeBaichuan(busy_once=True)
    why, ready, _ = asyncio.run(one(bc, 0.2))
    cmds = [e[1] for e in bc.log if e[0] == "send"]
    ck("adapter: 422 on config -> reset and one retry", cmds[:4] == [10, 201, 11, 201] and why == "stopped")

    bc = FakeBaichuan(config_error=sys.modules["reolink_aio.exceptions"].ApiError("bad", rspCode=400))
    why, ready, _ = asyncio.run(one(bc, 0.2))
    cmds = [e[1] for e in bc.log if e[0] == "send"]
    ck("adapter: a refused config ends 'talk_failed' and still resets", why == "talk_failed" and cmds[-1] == 11
       and not ready)

    bc = FakeBaichuan()
    why, ready, _ = asyncio.run(one(bc, 1.0, abort_at=0.6))
    ck("adapter: revoked mid-talk -> ends 'revoked' and still resets", why == "revoked" and bc.log[-1][1] == 11
       and sum(1 for e in bc.log if e[0] == "raw") >= 5)

    bc = FakeBaichuan()

    async def lost():
        t = Talk(bc)
        p = RT.TalkPump()
        fill(p, [5] * 8000)
        p.stop()
        bc._connection.connection_open = False
        return await t.talk("camera.side_door", p)
    ck("adapter: the connection gone -> ends 'camera_gone' and still tries the reset",
       asyncio.run(lost()) == "camera_gone" and bc.log[-1][1] == 11)

    async def busy():
        bc = FakeBaichuan()
        t = Talk(bc)
        p1, p2 = RT.TalkPump(), RT.TalkPump()
        fill(p1, [5] * 16000)
        first = asyncio.ensure_future(t.talk("camera.side_door", p1))
        await asyncio.sleep(0.1)
        try:
            await t.talk("camera.side_door", p2)
            second = "ran"
        except RT.TalkBusy:
            second = "busy"
        is_busy = t._locks[("entry1", 0)].locked()
        p1.abort("closed")
        await first
        return second, is_busy, t._locks[("entry1", 0)].locked()
    second, was, now_ = asyncio.run(busy())
    ck("adapter: one talk per channel: a second one is refused (TalkBusy)", second == "busy" and was)
    ck("adapter: the channel is free again after the first ends", not now_)

    bc = FakeBaichuan(ability=ABILITY_XML.replace("adpcm", "aac"))
    why, ready, _ = asyncio.run(one(bc, 0.2))
    ck("adapter: a channel without a usable format: no talk, nothing sent but the ability question",
       why == "no_talk_here" and [e[1] for e in bc.log] == [10])

    bc = FakeBaichuan()

    async def cached():
        t = Talk(bc)
        a = await t.ability(t.target("camera.side_door"))
        b = await t.ability(t.target("camera.side_door"))
        return a is b and [e[1] for e in bc.log] == [10]
    ck("adapter: the ability is asked once and kept", asyncio.run(cached()))
    bc = FakeBaichuan(ability_error=asyncio.TimeoutError())

    async def failing():
        t = Talk(bc)
        return await t.can_talk("camera.side_door")
    ck("adapter: an ability question that fails means no stream talk (falls back)", asyncio.run(failing()) is False)

    # self-check
    if real_aio:
        ok, why = RT.self_check()
        ck(f"self-check: the installed reolink_aio has everything ({why or 'ok'})", ok)
    if real_aio:
        from reolink_aio.baichuan import baichuan as _bcmod
        saved = _bcmod.Baichuan._aes_encrypt
        del _bcmod.Baichuan._aes_encrypt
        ok, why = RT.self_check()
        _bcmod.Baichuan._aes_encrypt = saved
        ck(f"self-check: a missing internal turns stream talk off ({why})", not ok and "_aes_encrypt" in why)
    seen = []

    class H(logging.Handler):
        def emit(self, rec):
            seen.append(rec.getMessage())
    h = H()
    logging.getLogger(RT.__name__).addHandler(h)
    t = Talk(FakeBaichuan())
    t.apply_check((False, "Baichuan._aes_encrypt is missing"))
    t.apply_check((False, "Baichuan._aes_encrypt is missing"))
    logging.getLogger(RT.__name__).removeHandler(h)
    ck("self-check: off is logged once", len([m for m in seen if "is off" in m]) == 1)
    ck("self-check: off -> no Reolink target, so no stream talk", t.target("camera.side_door") is None
       and asyncio.run(t.can_talk("camera.side_door")) is False)
    ck("self-check: instance checks name what is missing", RT.instance_ok(object()).startswith("Baichuan._mess_id")
       and RT.instance_ok(FakeBaichuan()) == "")
    nb = FakeBaichuan()
    nb._connection = object()
    ck("self-check: a connection without send_without_wait is caught on the live object",
       "send_without_wait" in RT.instance_ok(nb))
    nb._connection = None
    ck("self-check: not yet connected is fine (the ability question connects)", RT.instance_ok(nb) == "")

    # ============================================================== 15. routing in intercom.py
    ck("route: talk + Reolink stream -> 'stream' (even when WebRTC two-way exists)", I.talk_path(True, True, True) == "stream")
    ck("route: talk + WebRTC two-way only -> 'webrtc'", I.talk_path(True, False, True) == "webrtc")
    ck("route: talk, no speaker either way -> None", I.talk_path(True, False, False) is None)
    ck("route: watch never talks", I.talk_path(False, True, True) is None)
    lv = I.Live(id="L", share_id="s", entity_id="camera.side_door", access="talk", holder="h", started=0, last=0,
                path="stream")
    ck("route: on 'stream' the WebRTC offer keeps audio receive-only", not lv.webrtc_talk and lv.stream_talk)
    src = open(os.path.join(PKG, "intercom.py"), encoding="utf-8").read()
    ck("route: the offer rewrite and the answer check use webrtc_talk, not talk",
       "rewrite_offer(check_offer(body.get(\"offer\")), lv.webrtc_talk)" in src
       and "answer_ok(got.get(\"answer\"), lv.webrtc_talk)" in src)
    ck("route: 'stream' audio rewritten receive-only", dict(I.directions(I.rewrite_offer(
        "v=0\r\nm=audio 9 X 111\r\na=sendrecv\r\na=msid:s t\r\n", lv.webrtc_talk)))["audio"] == "recvonly")
    lw = I.Live(id="L2", share_id="s", entity_id="camera.side_door", access="watch", holder="", started=0, last=0,
                path=None)
    ck("route: watch is never stream talk", not lw.stream_talk and not lw.webrtc_talk)
    tk = I.new_ticket(lv, 1000.0)
    ck("ticket: used once", I.use_ticket(lv, tk, 1001.0) and not I.use_ticket(lv, tk, 1001.0))
    tk = I.new_ticket(lv, 1000.0)
    ck("ticket: a wrong one burns it", not I.use_ticket(lv, "nope", 1001.0) and not I.use_ticket(lv, tk, 1001.0))
    tk = I.new_ticket(lv, 1000.0)
    ck("ticket: late (after 20 s) is refused", not I.use_ticket(lv, tk, 1000.0 + I.TICKET_S + 1))
    tk = I.new_ticket(lv, 1000.0)
    ck("ticket: another live view's ticket does not open this one", not I.use_ticket(lw, tk, 1001.0))
    ck("ticket: stored hashed, not as it is", lv.ticket and tk not in str(lv.ticket))
    ck("route: the ticket is only handed out for stream talk, after the judged POST",
       src.index('if what == "talk":') > src.index("why = ic.why_end(lv)")
       and "if not lv.stream_talk:" in src[src.index('if what == "talk":'):])
    ck("route: the WebSocket re-judges the live view after the ticket", "why = ic.why_end(lv)" in
       src[src.index("async def _talk_socket"):])

    # teardown: ending the live view aborts the talk at once
    class St:
        shares = {}
        lines = []

        def log(self, what, sid, **kw):
            self.lines.append((what, sid, kw))

        def subscribe(self, cb):
            return lambda: None

    class Ic(I.Intercom):
        def _cam(self, entity_id, need_on=True):
            return None

        def _announce(self, *a, **k):
            pass

    ic = Ic(types.SimpleNamespace(config=types.SimpleNamespace(time_zone="UTC")), St())
    for why in ("revoked", "signed_out", "no_talk", "time_up", "silent", "paused", "closed"):
        lv = ic.reg.open("s", "camera.side_door", "talk", "h", 0.0, path="stream")
        run = I.TalkRun(RT.TalkPump())
        lv.run = run
        I.new_ticket(lv, 0.0)
        ic.end(lv.id, why)
        ck(f"teardown: the live view ending ({why}) stops the talk at once and burns the ticket",
           run.pump.aborted == why and lv.ticket is None)
    run = I.TalkRun(RT.TalkPump())
    for _ in range(I.TALK_OVER_LIMIT + 2):
        run.feed(b"\x00")
    ck("talk: a page sending junk is cut off (talk_too_fast)", run.pump.aborted == "talk_too_fast")
    run = I.TalkRun(RT.TalkPump())
    for _ in range(I.TALK_OVER_LIMIT * 3):
        run.feed(b"\x00\x00" * 4000)                 # 8000 B frames: far above 40 000 B/s
    ck("talk: a page sending far too much is cut off", run.pump.aborted == "talk_too_fast")
    ck("talk: the pump's 'silent' is told as talk_silent", I.talk_end_code("silent") == "talk_silent"
       and "45 seconds" in I.say("talk_silent"))
    ck("talk: every talk ending has a sentence", all(I.say(c) for c in (
        "talk_busy", "no_talk_here", "talk_failed", "talk_too_fast", "talk_silent", "camera_gone")))
    share = types.SimpleNamespace(id="s", label="Visit")
    lv = ic.reg.open("s", "camera.side_door", "talk", "h", 0.0, path="stream", who="Sam")
    ic.hass.states = types.SimpleNamespace(get=lambda e: None)
    logging.getLogger(I.__name__).disabled = True        # the notification needs Home Assistant: not here
    ic.talked(share, lv)
    ic.talked(share, lv)
    logging.getLogger(I.__name__).disabled = False
    ck("talk: the first talk writes one activity line (Sam)", [x for x in ic.st.lines if x[0] == "talk"]
       == [("talk", "s", {"entity": "camera.side_door", "who": "Sam", "pid": None, "src": None})])


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False
