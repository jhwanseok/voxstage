"""One call (S2S-2): the browser (or a replay) on one side, a Live session and the engine bridge on the other.

The same `CallSession` serves a real browser through a WebSocket and a scripted replay through an in-memory channel, so the replay
checks the path the browser uses. Rules kept here:
- the model's only function is `ask_engine`; the engine runs in a worker thread so the event loop is never blocked (S2S-1 lesson);
- the keypad and the buttons go to the engine, never to the model; the engine's reply (and the greeting) reach the model as text it must
  speak unchanged (the speech test of 2026-12-25);
- barge-in: the model says `interrupted`; the page flushes playback, the recorder drops what was not played, and the calls of that model
  turn are marked not delivered (the engine's state is not rolled back);
- the spend cap is checked every second; near the cap the caller is told and the call ends; it is enforced across restarts (spend.py);
- every event goes to `events.jsonl` with the times needed to derive the time to first audio.
"""

from __future__ import annotations

import array
import asyncio
import os
import time
from typing import Callable, Optional

from .bridge import BridgeClosed, EngineBridge
from .privacy import scrub
from .recorder import CallRecorder
from .spend import SpendGuard

VOICED_PEAK = 1500           # a chunk whose peak sample is above this counts as speech (about 4.6 percent of full scale)
SPEECH_END_AFTER_S = 0.3     # this much quiet after speech marks its end, for the time-to-first-audio figure
TEXT_PREFIX = "[안내] "


class Disconnected(Exception):
    pass


def peak(pcm: bytes) -> int:
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) // 2 * 2])
    return max((abs(x) for x in a), default=0)


class EventFeed:
    """Event rows for the on-screen log. `listener` is called from any thread (the engine runs in a worker thread); the rows are
    handed to the event loop and sent by `drain`. Only short, already scrubbed rows go to the page."""

    SHOW = {"dm_response", "s2s_text_sent", "s2s_first_audio", "s2s_speech_end", "s2s_tool_call", "s2s_tool_response",
            "s2s_interrupted", "s2s_bot_audio_dropped", "s2s_call_not_delivered", "s2s_handoff", "s2s_ending", "s2s_cap_stop",
            "s2s_call_start", "s2s_call_end", "s2s_tool_refused", "s2s_reply_withheld", "s2s_call_error"}

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.loop = None

    def listener(self, ev: dict) -> None:
        if ev["type"] not in self.SHOW:
            return
        data = {k: v for k, v in ev["data"].items() if k not in ("trace", "slots")}
        row = {"type": ev["type"], "turn": ev["turn"], "t": round(ev["t"] % 100000, 3), "data": data}
        try:
            loop = self.loop or asyncio.get_running_loop()
            loop.call_soon_threadsafe(self.q.put_nowait, row)
        except RuntimeError:
            pass

    async def drain(self, channel) -> None:
        self.loop = asyncio.get_running_loop()
        while True:
            row = await self.q.get()
            await channel.send({"type": "event", "row": row})


class CallSession:
    """`channel` has `async recv() -> dict` (`{"type": "audio", "pcm": bytes}`, `{"type": "dtmf", "digits": ...}`,
    `{"type": "button", ...}`, `{"type": "hangup"}`; raises `Disconnected`), `async send_audio(bytes)` and `async send(dict)`."""

    def __init__(self, *, cfg: dict, channel, live, bridge: EngineBridge, recorder: CallRecorder, guard: SpendGuard,
                 call_id: str, clock: Callable = time.monotonic, feed: Optional[EventFeed] = None):
        self.cfg, self.ch, self.live, self.bridge, self.rec, self.guard = cfg, channel, live, bridge, recorder, guard
        self.call_id, self.clock, self.feed = call_id, clock, feed
        self.usage_msgs: list = []
        self.audio_in_bytes = 0
        self.audio_out_bytes = 0
        self.turn = 0
        self.turn_calls: list = []          # ask_engine calls of the model's current turn
        self.awaiting_first_audio: Optional[tuple] = None     # (reference time, kind) of the turn whose first audio we wait for
        self.last_voiced: Optional[float] = None
        self.speech_open = False
        self.ending: Optional[str] = None
        self.end_event = asyncio.Event()
        self.bot_idle = asyncio.Event()
        self.bot_idle.set()
        self.bot_started = False
        self.results: dict = {"interrupted": 0, "not_delivered": 0, "tool_calls": 0}

    # ------------------------------------------------------------ small helpers
    def emit(self, etype: str, t: Optional[float] = None, **data) -> None:
        """An S2S event, numbered with the engine's turn so it lines up with `input`, `dm_request` and `dm_response`."""
        self.bridge.log.emit(self.call_id, self.bridge.engine.state.turn, etype, t=t, **data)

    def _usage(self) -> dict:
        return {"prompt": sum(m["prompt"] for m in self.usage_msgs), "response": sum(m["response"] for m in self.usage_msgs)}

    async def say(self, text: str, why: str) -> None:
        """Send text the model must speak unchanged (keypad answer, greeting, an announcement)."""
        self.awaiting_first_audio = (self.clock(), why)
        self.bot_started = False
        self.emit("s2s_text_sent", why=why, method=self.cfg["text_method"])
        self.bot_idle.clear()
        await self.live.send_text(TEXT_PREFIX + text, self.cfg["text_method"])

    def _end(self, reason: str) -> None:
        if not self.ending:
            self.ending = reason
        self.end_event.set()

    async def _end_after_playback(self, reason: str) -> None:
        """Let what the bot is saying finish playing, then end."""
        self.ending = self.ending or reason
        while self.rec.now() < self.rec.queue_end + 0.4 and not self.end_event.is_set():
            await asyncio.sleep(0.1)
        self.end_event.set()

    # ------------------------------------------------------------ the model's side
    async def pump_live(self) -> None:
        async for ev in self.live.events():
            k = ev.kind
            if k == "audio":
                now = self.clock()
                if self.awaiting_first_audio is not None:
                    ref, kind = self.awaiting_first_audio
                    self.emit("s2s_first_audio", since_s=round(now - ref, 3), ref=kind)
                    self.awaiting_first_audio = None
                self.bot_started = True
                self.audio_out_bytes += len(ev.data)
                start = self.rec.bot_audio(ev.data)
                await self.ch.send_audio(ev.data)
            elif k == "input_text":
                self.rec.transcript("customer", ev.text, self.turn)
                await self.ch.send({"type": "transcript", "speaker": "customer", "text": scrub(ev.text, set(), self.bridge.keyed)})
            elif k == "output_text":
                self.rec.transcript("bot", ev.text, self.turn)
                await self.ch.send({"type": "transcript", "speaker": "bot", "text": scrub(ev.text, set(), self.bridge.keyed)})
            elif k == "usage":
                self.usage_msgs.append({"prompt": ev.prompt, "response": ev.response})
            elif k == "tool_call":
                self.results["tool_calls"] += 1
                self.bot_idle.clear()
                self.bot_started = False
                try:
                    r = await asyncio.to_thread(self.bridge.tool, ev.name, ev.args, ev.call_id)
                except BridgeClosed:
                    r = {"reply": "", "actions": [], "closed": True, "refused": True}
                if not r.get("refused"):
                    self.turn_calls.append(ev.call_id)
                await self.live.send_tool_response(ev.call_id, ev.name, r["reply"])
                if r.get("closed") and r.get("actions"):
                    await self.ch.send({"type": "handoff", "actions": r["actions"]})
                    self.emit("s2s_handoff", actions=r["actions"])
                    self.ending = "handoff"
            elif k == "interrupted":
                await self._on_interrupted()
            elif k == "turn_complete":
                self.turn_calls.clear()
                self.bot_idle.set()
                self.turn += 1
                if self.ending in ("handoff", "cap", "time") and self.bot_started:
                    asyncio.create_task(self._end_after_playback(self.ending))

    async def _on_interrupted(self) -> None:
        dropped = self.rec.interrupt("barge-in")
        undelivered = [c for c in self.turn_calls if self.bridge.cancel(c)]
        self.results["interrupted"] += 1
        self.results["not_delivered"] += len(undelivered)
        self.emit("s2s_interrupted", dropped_s=round(dropped, 3), not_delivered=undelivered)
        await self.ch.send({"type": "interrupted"})
        self.turn_calls.clear()
        self.bot_idle.set()

    # ------------------------------------------------------------ the customer's side
    async def _keypad(self, kind: str, msg: dict) -> None:
        self.bot_started = False
        try:
            if kind == "dtmf":
                r = await asyncio.to_thread(self.bridge.dtmf, str(msg.get("digits", "")))
            else:
                r = await asyncio.to_thread(self.bridge.button, str(msg.get("button_id", "")), msg.get("value"))
        except (BridgeClosed, ValueError):
            return
        await self.say(r["reply"], why=kind)
        if r["closed"] and r["actions"]:
            await self.ch.send({"type": "handoff", "actions": r["actions"]})
            self.emit("s2s_handoff", actions=r["actions"])
            self.ending = "handoff"

    def _track_speech(self, pcm: bytes) -> None:
        now = self.clock()
        if peak(pcm) > VOICED_PEAK:
            self.last_voiced = now
            self.speech_open = True
        elif self.speech_open and self.last_voiced is not None and now - self.last_voiced >= SPEECH_END_AFTER_S:
            self.speech_open = False
            self.awaiting_first_audio = (self.last_voiced, "voice")
            self.emit("s2s_speech_end", t=self.last_voiced, quiet_s=SPEECH_END_AFTER_S)

    async def receive(self) -> None:
        while not self.end_event.is_set():
            try:
                msg = await self.ch.recv()
            except Disconnected:
                self._end("disconnected")
                return
            t = msg.get("type")
            if t == "audio":
                pcm = msg["pcm"]
                self.audio_in_bytes += len(pcm)
                self.rec.customer_audio(pcm)
                self._track_speech(pcm)
                await self.live.send_audio(pcm)
            elif t in ("dtmf", "button"):
                await self._keypad(t, msg)
            elif t == "hangup":
                self._end("hangup")
                return

    async def watch(self) -> None:
        """Spend cap and the vendor's time limit, once a second."""
        t0 = self.clock()
        warned = False
        while not self.end_event.is_set():
            await asyncio.sleep(1.0)
            state = self.guard.update(self.call_id, self._usage(), self.audio_in_bytes / 32000, self.audio_out_bytes / 48000)
            over_time = self.clock() - t0 >= self.cfg["max_call_minutes"] * 60
            if state == "stop":
                self.emit("s2s_cap_stop", spent=round(self.guard.spent(), 4))
                self._end("cap")
                return
            if (state == "near" or over_time) and not warned:
                warned = True
                reason = "cap" if state == "near" else "time"
                self.emit("s2s_ending", reason=reason, spent=round(self.guard.spent(), 4))
                self.ending = reason
                await self.say(self.cfg["announce_near_cap" if reason == "cap" else "announce_time_limit"], why=reason)
                await self.ch.send({"type": "ending", "reason": reason})

    # ------------------------------------------------------------ the call
    async def run(self) -> dict:
        self.guard.begin(self.call_id)
        error = False
        tasks = []
        try:
            await self.ch.send({"type": "ready", "call_id": self.call_id})
            self.emit("s2s_call_start", model=self.cfg["model"], behavior=self.cfg["function_behavior"],
                      text_method=self.cfg["text_method"], voice=self.cfg.get("voice") or "default")
            tasks = [asyncio.create_task(self.pump_live()), asyncio.create_task(self.receive()), asyncio.create_task(self.watch())]
            if self.feed:
                self.feed.loop = asyncio.get_running_loop()
                tasks.append(asyncio.create_task(self.feed.drain(self.ch)))
            await self.say(self.cfg["greeting"], why="greeting")
            waiter = asyncio.create_task(self.end_event.wait())
            done, _ = await asyncio.wait([waiter, *tasks], return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not waiter and t.exception():
                    raise t.exception()
            waiter.cancel()
        except Exception as e:  # noqa: BLE001
            error = True
            self.ending = self.ending or "error"
            self.emit("s2s_call_error", error=f"{type(e).__name__}: {str(e)[:200]}")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await self.live.close()
            except Exception:  # noqa: BLE001
                pass
            cost = self.guard.finish(self.call_id, self._usage(), self.audio_in_bytes / 32000, self.audio_out_bytes / 48000, error=error)
            self.emit("s2s_call_end", reason=self.ending or "ended", cost_usd=round(cost, 5), **self.results)
            self.rec.meta["cost_usd"] = round(cost, 5)
            self.rec.close(self.ending or "ended")
            self.bridge.log.close()
            try:
                await self.ch.send({"type": "ended", "reason": self.ending or "ended"})
            except Exception:  # noqa: BLE001
                pass
        return {"call_id": self.call_id, "reason": self.ending or "ended", "cost_usd": cost, **self.results}
