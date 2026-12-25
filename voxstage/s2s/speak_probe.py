"""S2S-2 speech test: does the model speak an engine reply unchanged when the backend sends it as text?

The keypad and the buttons give the engine a reply but no function call, so the model does not speak on its own. This sends the
text to the model in the two documented ways (`send_realtime_input(text=...)` and `send_client_content`, a user turn) and measures,
for 3 sentences x 2 ways x 2 repeats = 12 trials at most: whether the spoken text equals the sent text, whether the model called
`ask_engine` when it must not, and the time to first audio from the moment the text was sent. A sentence with a number in it is
counted separately (a spoken number may be transcribed in words). Paid; counted in the S2S-2 cap.

    .venv/Scripts/python -m voxstage.s2s.speak_probe --paid --max-usd 3 [--fake]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from typing import Optional

import yaml

from . import measure
from .live import FakeLive, GeminiLive, scrub
from .spend import SpendGuard

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data", "s2s")
MAX_TRIALS = 12
METHODS = {"R": "realtime", "C": "content"}
TAG = "[안내] "


def load_config() -> dict:
    with open(os.path.join(DATA, "s2s2.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def sentences(cfg: dict) -> list:
    """The three texts that reach the model by text: the greeting, a keypad prompt and the balance (a number in it).
    The last two are what the engine really answers to the keypad; the first is the call's own greeting."""
    return [{"id": "greet", "text": cfg["greeting"], "has_number": False},
            {"id": "keypad", "text": "본인 확인을 위해 비밀번호(PIN) 네 자리를 눌러 주세요.", "has_number": False},
            {"id": "balance", "text": "현재 잔액은 1,250달러입니다.", "has_number": True}]


def plan(cfg: dict, repeats: int = 2) -> list:
    out = []
    for rep in range(1, repeats + 1):
        for s in sentences(cfg):
            for m in METHODS:
                out.append({"trial_id": f"probe-{m}-{s['id']}-{rep}", "method": m, "sentence": s, "repeat": rep})
    assert len(out) <= MAX_TRIALS
    return out


async def run_trial(live, text: str, method: str, timeout_s: float = 30.0, grace_s: float = 2.0) -> dict:
    rec = {"sent": text, "spoken": "", "calls": [], "usage_messages": [], "ttfa_s": None, "audio_out_bytes": 0,
           "timed_out": False, "error": None}
    await live.send_text(TAG + text, METHODS[method])
    t0 = time.monotonic()

    async def consume():
        it = live.events().__aiter__()
        done_audio = False
        while True:
            try:
                ev = await (asyncio.wait_for(it.__anext__(), grace_s) if done_audio else it.__anext__())
            except (asyncio.TimeoutError, StopAsyncIteration):
                return
            if ev.kind == "audio":
                if rec["ttfa_s"] is None:
                    rec["ttfa_s"] = time.monotonic() - t0
                rec["audio_out_bytes"] += len(ev.data)
            elif ev.kind == "output_text":
                rec["spoken"] += ev.text
            elif ev.kind == "tool_call":
                rec["calls"].append(ev.args.get("utterance", ""))
                await live.send_tool_response(ev.call_id, ev.name, "")
            elif ev.kind == "usage":
                rec["usage_messages"].append({"prompt": ev.prompt, "response": ev.response})
            elif ev.kind == "turn_complete" and rec["ttfa_s"] is not None:
                done_audio = True              # a stray call right after the turn still counts, for grace_s

    try:
        await asyncio.wait_for(consume(), timeout_s)
    except asyncio.TimeoutError:
        rec["timed_out"] = True
    except Exception as e:  # noqa: BLE001
        rec["error"] = scrub(f"{type(e).__name__}: {str(e)[:300]}")
    rec["usage"] = {"prompt": sum(m["prompt"] for m in rec["usage_messages"]),
                    "response": sum(m["response"] for m in rec["usage_messages"])}
    rec["audio_out_s"] = rec.pop("audio_out_bytes") / 48000
    rec["wording_kept"] = measure.wording_preserved(text, rec["spoken"]) if rec["spoken"] else False
    rec["unwanted_calls"] = len(rec["calls"])
    return rec


def summarize(records: list) -> dict:
    out = {}
    for m in METHODS:
        rs = [r for r in records if r["method"] == m and not r["error"]]
        plain = [r for r in rs if not r["has_number"]]
        num = [r for r in rs if r["has_number"]]
        tt = sorted(r["ttfa_s"] for r in rs if r["ttfa_s"] is not None)
        out[m] = {"n": len(rs), "plain_n": len(plain), "plain_kept": sum(r["wording_kept"] for r in plain),
                  "number_n": len(num), "number_kept": sum(r["wording_kept"] for r in num),
                  "unwanted_calls": sum(r["unwanted_calls"] for r in rs), "errors": len([r for r in records if r["method"] == m and r["error"]]),
                  "no_audio": len([r for r in rs if r["ttfa_s"] is None]),
                  "ttfa_p50": measure.percentile(tt, 50), "ttfa_max": max(tt) if tt else None}
    return out


async def run(cfg: dict, guard: SpendGuard, out_path: str, fake: bool, log=print) -> list:
    with open(os.path.join(DATA, "s2s2_system.md"), encoding="utf-8") as f:
        system = f.read().strip()
    records = []
    for spec in plan(cfg):
        guard.begin(spec["trial_id"])
        live = None
        try:
            if fake:
                live = FakeLive({})
            else:
                live = await GeminiLive.open(cfg["model"], system, blocking=(cfg["function_behavior"] == "BLOCKING"),
                                             language_code=cfg["language_code"], voice=cfg.get("voice") or None)
            rec = await run_trial(live, spec["sentence"]["text"], spec["method"])
        except Exception as e:  # noqa: BLE001
            rec = {"sent": spec["sentence"]["text"], "spoken": "", "calls": [], "usage_messages": [], "usage": None, "ttfa_s": None,
                   "audio_out_s": 0.0, "timed_out": False, "wording_kept": False, "unwanted_calls": 0,
                   "error": scrub(f"{type(e).__name__}: {str(e)[:300]}")}
        finally:
            if live is not None:
                try:
                    await live.close()
                except Exception:  # noqa: BLE001
                    pass
        cost = guard.finish(spec["trial_id"], rec["usage"], 0.3, rec["audio_out_s"], error=bool(rec["error"]))
        rec.update(trial_id=spec["trial_id"], method=spec["method"], sentence_id=spec["sentence"]["id"],
                   has_number=spec["sentence"]["has_number"], cost_usd=round(cost, 6))
        records.append(rec)
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log(f"{rec['trial_id']}: kept={rec['wording_kept']} calls={rec['unwanted_calls']} ttfa={rec['ttfa_s']} "
            f"cost={cost:.4f} spent={guard.spent():.4f}" + (f" ERROR {rec['error']}" if rec["error"] else ""))
        if rec["error"]:
            log("stopping at the first error: the test is small and an error is a finding")
            break
        await asyncio.sleep(0.5)
    return records


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voxstage.s2s.speak_probe")
    ap.add_argument("--max-usd", type=float, required=True)
    ap.add_argument("--paid", action="store_true")
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "runs", "s2s", "speak_probe.jsonl"))
    ap.add_argument("--budget", default=None)
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.max_usd > cfg["cap_usd"] + 1e-9:
        ap.error(f"--max-usd {a.max_usd} is above the S2S-2 cap of {cfg['cap_usd']} USD")
    if not a.fake and not a.paid:
        ap.error("a real run spends money: add --paid (or --fake)")
    if not a.fake:
        from .live import get_client
        if not os.environ.get("GEMINI_API_KEY"):
            print("GEMINI_API_KEY is not set", file=sys.stderr)
            return 3
        get_client()
    with open(os.path.join(DATA, "prices.yaml"), encoding="utf-8") as f:
        prices = yaml.safe_load(f)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    guard = SpendGuard.open(prices, a.max_usd, cfg["near_cap_fraction"], a.budget)
    recs = asyncio.run(run(cfg, guard, a.out, a.fake))
    print(json.dumps(summarize(recs), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
