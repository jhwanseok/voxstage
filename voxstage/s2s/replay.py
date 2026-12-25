"""Scripted calls through the same path as the browser, with no microphone (S2S-2, item 7).

    .venv/Scripts/python -m voxstage.s2s.replay --paid --max-usd 3 [--scenario balance]    paid: real Gemini
    .venv/Scripts/python -m voxstage.s2s.replay --fake [--real-pace]                       scripted model, no network, no cost

Each scenario is a call: the greeting, then the customer's steps (a spoken sentence sent as audio at real speed followed by 2.5 s of
silence, or keypad digits), waiting for the bot to finish between steps. Every call is recorded and logged exactly like a browser call
(`runs/s2s/<session>/`) and counts against the S2S-2 spend cap.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import wave
from typing import Optional

import yaml

from .call import Disconnected
from .live import FakeLive
from .server import DATA, DOMAINS, RUNS, Settings, gemini_live_factory, load_config, run_call
from .spend import SpendGuard

AUDIO_DIR = os.path.join(DATA, "s2s2_audio")
CHUNK = 3200


def load_replay() -> dict:
    with open(os.path.join(DATA, "s2s2_replay.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def ensure_audio(spec: dict, out_dir: str = AUDIO_DIR) -> dict:
    """The 16 kHz mono PCM of each sentence; made with the Windows voice when missing."""
    from .make_probe_audio import check_wav, synthesise
    os.makedirs(out_dir, exist_ok=True)
    pcm = {}
    for s in spec["sentences"]:
        path = os.path.join(out_dir, f"{s['id']}.wav")
        if not os.path.exists(path):
            synthesise(s["text"], path)
        check_wav(path)
        with wave.open(path, "rb") as w:
            pcm[s["id"]] = w.readframes(w.getnframes())
    return pcm


class ReplayChannel:
    """The page's side of the call, played by a script."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.messages: list = []
        self.audio_bytes = 0

    async def recv(self) -> dict:
        item = await self.inbox.get()
        if item is None:
            raise Disconnected()
        return item

    async def send_audio(self, pcm: bytes) -> None:
        self.audio_bytes += len(pcm)

    async def send(self, obj: dict) -> None:
        self.messages.append(obj)

    def put(self, obj) -> None:
        self.inbox.put_nowait(obj)


async def drive(channel: ReplayChannel, steps: list, pcm: dict, get_session, pace_s: float = 0.1, silence_s: float = 2.5,
                step_timeout_s: float = 40.0, log=print) -> None:
    """Play `steps` into the channel. `get_session()` returns the running CallSession once it exists."""
    while get_session() is None:
        await asyncio.sleep(0.02)
    s = get_session()

    async def wait_bot(n0: int, out0: int) -> bool:
        """A bot turn finished (turn counter up, audio came) and its playback is over."""
        deadline = time.monotonic() + step_timeout_s
        while time.monotonic() < deadline and not s.end_event.is_set():
            if s.turn > n0 and s.audio_out_bytes > out0 and s.rec.now() >= s.rec.queue_end + 0.3:
                return True
            await asyncio.sleep(0.05)
        return False

    await wait_bot(0, 0)            # the greeting: the first bot turn must have produced audio and finished playing
    for step in steps:
        if s.end_event.is_set():
            break
        n0, out0 = s.turn, s.audio_out_bytes
        if "say" in step:
            data = pcm[step["say"]]
            for i in range(0, len(data), CHUNK):
                channel.put({"type": "audio", "pcm": data[i:i + CHUNK]})
                await asyncio.sleep(pace_s)
            for _ in range(int(silence_s / 0.1)):
                channel.put({"type": "audio", "pcm": b"\0" * CHUNK})
                await asyncio.sleep(pace_s)
        elif "key" in step:
            channel.put({"type": "dtmf", "digits": str(step["key"])})
        elif "button" in step:
            channel.put({"type": "button", "button_id": step["button"]})
        ok = await wait_bot(n0, out0)
        if not ok:
            log(f"  step {step} did not finish within {step_timeout_s:.0f} s")
    await asyncio.sleep(0.3)
    channel.put({"type": "hangup"})


async def run_scenario(st: Settings, scenario: dict, pcm: dict, pace_s: float = 0.1, silence_s: float = 2.5, log=print) -> dict:
    ch = ReplayChannel()
    st.session = None
    driver = asyncio.create_task(drive(ch, scenario["steps"], pcm, lambda: st.session, pace_s, silence_s, log=log))
    try:
        result = await run_call(st, ch)
    finally:
        driver.cancel()
        await asyncio.gather(driver, return_exceptions=True)
    return {"scenario": scenario["id"], "result": result, "messages": ch.messages}


def fake_factory_for(scenario: dict, sentences: dict):
    steps = [x for x in scenario["steps"] if "say" in x]
    text = sentences[steps[0]["say"]] if steps else ""

    async def f():
        return FakeLive({"calls": [text], "heard": text} if text else {})
    return f


async def run_all(args, cfg, guard, only: Optional[str], fake: bool, real_pace: bool, log=print) -> list:
    spec = load_replay()
    texts = {s["id"]: s["text"] for s in spec["sentences"]}
    pcm = ensure_audio(spec)
    out = []
    for sc in spec["scenarios"]:
        if only and sc["id"] != only:
            continue
        factory = fake_factory_for(sc, texts) if fake else gemini_live_factory(cfg)
        st = Settings(cfg, guard, factory, runs_dir=args.runs_dir)
        pace = 0.1 if (real_pace or not fake) else 0.0
        r = await run_scenario(st, sc, pcm, pace_s=pace, silence_s=2.5 if pace else 0.5, log=log)
        res = r["result"] or {}
        log(f"{sc['id']}: {res.get('reason')}  cost={res.get('cost_usd')}  interrupted={res.get('interrupted')}  "
            f"spent={guard.spent():.4f}/{guard.budget.cap:.2f}")
        out.append(r)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voxstage.s2s.replay")
    ap.add_argument("--max-usd", type=float, required=True)
    ap.add_argument("--paid", action="store_true")
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--real-pace", action="store_true", help="with --fake: audio at real speed")
    ap.add_argument("--scenario")
    ap.add_argument("--runs-dir", default=RUNS)
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.max_usd > cfg["cap_usd"] + 1e-9:
        ap.error(f"--max-usd {a.max_usd} is above the S2S-2 cap of {cfg['cap_usd']} USD")
    if not a.fake and not a.paid:
        ap.error("a real replay spends money: add --paid (or --fake)")
    if not a.fake:
        if not os.environ.get("GEMINI_API_KEY"):
            print("GEMINI_API_KEY is not set", file=sys.stderr)
            return 3
        from .live import get_client
        get_client()
    with open(os.path.join(DATA, "prices.yaml"), encoding="utf-8") as f:
        prices = yaml.safe_load(f)
    os.makedirs(a.runs_dir, exist_ok=True)
    guard = SpendGuard.open(prices, a.max_usd, cfg["near_cap_fraction"], os.path.join(a.runs_dir, "budget.json"))
    from .server import warm_up
    warm_up(DOMAINS)
    asyncio.run(run_all(a, cfg, guard, a.scenario, a.fake, a.real_pace))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
