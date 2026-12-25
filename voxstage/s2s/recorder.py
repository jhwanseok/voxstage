"""Recording of one test call (decision S2S-D13), on this PC only: `runs/s2s/<session>/`.

    customer.wav   16 kHz mono, what the microphone sent (with silence where the stream paused for more than 0.2 s)
    bot.wav        24 kHz mono, what was actually PLAYED, placed on the call's time line
    call.wav       16 kHz stereo, customer left, bot right, made from the two above
    transcript.jsonl   {t, turn, speaker, text}, t = seconds from the start of the recording
    meta.json      times, sample rates, status (`recording` until the call ends normally)

The bot's audio is played by the browser in the order it arrives, one chunk after the other, so the moment each sample is heard is
`max(arrival, end of the queue)`. This is worked out here (the browser's own output delay, tens of ms, is not included). When the
customer barges in, the queue is flushed: what had not yet been played is not written to `bot.wav` or `call.wav`, and the dropped
seconds are reported as an event. WAV headers are rewritten after every write, so a call that ends abnormally still opens.
Keypad digits never get here: the page sends no audio for them and the transcript is scrubbed.
"""

from __future__ import annotations

import array
import json
import os
import struct
import time
from typing import Callable, Optional

CUSTOMER_RATE, BOT_RATE = 16000, 24000
PAD_AFTER_S = 0.2


class WavWriter:
    """PCM16 mono WAV that is valid after every `write` (header rewritten), so it can be opened while the call is still going."""

    def __init__(self, path: str, rate: int, channels: int = 1):
        self.path, self.rate, self.channels = path, rate, channels
        self.f = open(path, "wb")
        self.n = 0
        self._header()

    def _header(self) -> None:
        size = self.n * 2 * self.channels
        h = b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, self.channels, self.rate,
                                                                                  self.rate * 2 * self.channels, 2 * self.channels, 16)
        h += b"data" + struct.pack("<I", size)
        self.f.seek(0)
        self.f.write(h)
        self.f.seek(0, 2)
        self.f.flush()

    def write(self, pcm: bytes) -> None:
        self.f.write(pcm)
        self.n += len(pcm) // (2 * self.channels)
        self._header()

    def silence(self, samples: int) -> None:
        if samples > 0:
            self.write(b"\0" * (2 * self.channels * samples))

    def close(self) -> None:
        if not self.f.closed:
            self._header()
            self.f.close()


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Linear interpolation of 16-bit mono PCM; enough for a listening copy."""
    if src == dst or not pcm:
        return pcm
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) // 2 * 2])
    n_out = int(len(a) * dst / src)
    out = array.array("h", bytes(2 * n_out))
    ratio = src / dst
    last = len(a) - 1
    for i in range(n_out):
        x = i * ratio
        j = int(x)
        frac = x - j
        v0 = a[j]
        v1 = a[j + 1] if j < last else v0
        out[i] = int(v0 + (v1 - v0) * frac)
    return out.tobytes()


def read_pcm(path: str) -> tuple:
    """(rate, pcm bytes) of a mono WAV written by `WavWriter`, tolerant of a header that was not closed."""
    with open(path, "rb") as f:
        raw = f.read()
    rate = struct.unpack("<I", raw[24:28])[0]
    return rate, raw[44:]


def mix_call(folder: str) -> Optional[str]:
    """Build `call.wav` (16 kHz stereo, customer left, bot right) from `customer.wav` and `bot.wav`; usable on a call that ended badly."""
    cpath, bpath = os.path.join(folder, "customer.wav"), os.path.join(folder, "bot.wav")
    if not os.path.exists(cpath) and not os.path.exists(bpath):
        return None
    c = read_pcm(cpath)[1] if os.path.exists(cpath) else b""
    b = resample(read_pcm(bpath)[1], BOT_RATE, CUSTOMER_RATE) if os.path.exists(bpath) else b""
    n = max(len(c), len(b)) // 2
    ca, ba = array.array("h"), array.array("h")
    ca.frombytes(c[:len(c) // 2 * 2]); ba.frombytes(b[:len(b) // 2 * 2])
    ca.extend([0] * (n - len(ca))); ba.extend([0] * (n - len(ba)))
    st = array.array("h", bytes(4 * n))
    st[0::2] = ca
    st[1::2] = ba
    out = os.path.join(folder, "call.wav")
    w = WavWriter(out, CUSTOMER_RATE, channels=2)
    w.write(st.tobytes())
    w.close()
    return out


class CallRecorder:
    def __init__(self, folder: str, session_id: str, emit: Optional[Callable] = None, clock: Callable = time.monotonic,
                 scrub_text: Optional[Callable] = None):
        os.makedirs(folder, exist_ok=True)
        self.folder, self.session_id, self.emit, self.clock = folder, session_id, emit or (lambda *a, **k: None), clock
        self.scrub_text = scrub_text or (lambda s: s)
        self.t0 = clock()
        self.customer = WavWriter(os.path.join(folder, "customer.wav"), CUSTOMER_RATE)
        self.bot = WavWriter(os.path.join(folder, "bot.wav"), BOT_RATE)
        self.transcript_f = open(os.path.join(folder, "transcript.jsonl"), "a", encoding="utf-8")
        self.queue_end = 0.0           # when the browser's playback queue runs empty (seconds from t0)
        self.pending: list = []        # [start_s, pcm] not yet written to bot.wav: they may still be flushed
        self.dropped_s = 0.0
        self.closed = False
        self.meta = {"session_id": session_id, "status": "recording", "started_wall": time.time(), "t0_monotonic": self.t0,
                     "customer_rate": CUSTOMER_RATE, "bot_rate": BOT_RATE, "dropped_bot_s": 0.0}
        self._write_meta()

    # ------------------------------------------------------------ helpers
    def now(self) -> float:
        return self.clock() - self.t0

    def _write_meta(self) -> None:
        with open(os.path.join(self.folder, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=1)

    def _flush_played(self, upto: float) -> None:
        """Write the pending chunks that have finished playing by `upto`."""
        rest = []
        for start, pcm in self.pending:
            end = start + len(pcm) / 2 / BOT_RATE
            if end <= upto:
                self.bot.silence(int(round(start * BOT_RATE)) - self.bot.n)
                self.bot.write(pcm)
            else:
                rest.append([start, pcm])
        self.pending = rest

    # ------------------------------------------------------------ the call
    def customer_audio(self, pcm: bytes) -> None:
        if self.closed:
            return
        t = self.now() - len(pcm) / 2 / CUSTOMER_RATE      # the chunk ended now
        target = int(round(max(0.0, t) * CUSTOMER_RATE))
        if target - self.customer.n > PAD_AFTER_S * CUSTOMER_RATE:
            self.customer.silence(target - self.customer.n)
        self.customer.write(pcm)
        self._flush_played(self.now())

    def bot_audio(self, pcm: bytes) -> float:
        """A 24 kHz chunk arrived from the model. Returns the moment (seconds from t0) it starts to play."""
        if self.closed:
            return 0.0
        now = self.now()
        start = max(now, self.queue_end)
        self.pending.append([start, pcm])
        self.queue_end = start + len(pcm) / 2 / BOT_RATE
        self._flush_played(now)
        return start

    def interrupt(self, reason: str = "barge-in") -> float:
        """The customer spoke over the bot (or the call ended): what is still queued is not played. Returns the dropped seconds."""
        now = self.now()
        dropped = 0.0
        keep = []
        for start, pcm in self.pending:
            dur = len(pcm) / 2 / BOT_RATE
            if start + dur <= now:
                keep.append([start, pcm])
            elif start >= now:
                dropped += dur
            else:                                           # being played right now: the played part stays
                played = int((now - start) * BOT_RATE) * 2
                keep.append([start, pcm[:played]])
                dropped += dur - played / 2 / BOT_RATE
        self.pending = keep
        self._flush_played(float("inf"))
        self.queue_end = min(self.queue_end, now)
        self.dropped_s += dropped
        self.meta["dropped_bot_s"] = round(self.dropped_s, 3)
        self.emit("s2s_bot_audio_dropped", reason=reason, seconds=round(dropped, 3), at=round(now, 3))
        return dropped

    def transcript(self, speaker: str, text: str, turn: int = 0) -> None:
        if self.closed or not text:
            return
        self.transcript_f.write(json.dumps({"t": round(self.now(), 3), "turn": turn, "speaker": speaker,
                                            "text": self.scrub_text(text)}, ensure_ascii=False) + "\n")
        self.transcript_f.flush()

    def close(self, reason: str = "ended") -> None:
        if self.closed:
            return
        self.interrupt(reason="hangup" if reason != "ended" else "end")
        self.closed = True
        self.customer.close(); self.bot.close(); self.transcript_f.close()
        self.meta.update(status="ended", reason=reason, ended_wall=time.time(), duration_s=round(self.now(), 3))
        self._write_meta()
        mix_call(self.folder)
