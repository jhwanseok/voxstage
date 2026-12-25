"""S2S-1 runner: 20 Korean sentences x 3 repeats x 2 configurations through Gemini Live in front of the engine.

    .venv/Scripts/python -m voxstage.s2s.feasibility plan
    .venv/Scripts/python -m voxstage.s2s.feasibility run --paid --max-usd 2 [--workers 1]   (needs GEMINI_API_KEY; paid; owner-approved)
    python -m voxstage.s2s.feasibility run --fake --run-dir runs/s2s1-fake  (no network, no key, no cost)
    python -m voxstage.s2s.feasibility report --run-dir runs/s2s1 [--out docs/ledger/s2s-1-feasibility.md]

The spend cap is enforced here (budget.py): a trial that could pass the cap does not start; the total survives a
restart; a finished trial is never run again. The key is read from the environment by the adapter only.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import re
import sys
import time
import wave
from typing import Callable, Optional

import yaml

from . import measure
from .budget import Budget, BudgetExceeded, trial_cost
from .engine import EngineSession, warm as warm_engine
from .live import FakeLive, GeminiLive, LiveEvent, get_client, scrub

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data", "s2s")
DOMAINS = os.path.join(ROOT, "domains")
CONFIGS = ("N", "B")       # N: ask_engine NON_BLOCKING (default); B: BLOCKING
CHUNK = 3200               # 0.1 s of 16 kHz mono PCM16
CALL_WITHIN_S = 10.0
STALL_LIMIT_S = 0.25       # a trial during which our own event loop stood still longer than this is an environment problem, not a model result


class LoopMonitor:
    """Measures how long our own event loop stands still. A background task sleeps `interval` and records how much later than
    that it woke; any synchronous work in the loop (an SSL context, an engine start, a file read) shows up as a long lag.
    The figures are recorded with each trial; they never enter a gate."""

    def __init__(self, interval: float = 0.02, keep_s: float = 900.0, clock: Callable = time.monotonic):
        self.interval, self.keep_s, self.clock = interval, keep_s, clock
        self.samples: collections.deque = collections.deque()      # (time the sample ended, lag in seconds)
        self._task = None
        self._t0 = None

    async def _run(self):
        while True:
            t0 = self._t0 = self.clock()
            await asyncio.sleep(self.interval)
            t1 = self.clock()
            self.samples.append((t1, max(0.0, t1 - t0 - self.interval)))
            while self.samples and self.samples[0][0] < t1 - self.keep_s:
                self.samples.popleft()

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def max_since(self, t: float) -> float:
        """The longest stall of a sample that ended at or after `t` (a stall that began just before `t` counts: errs high)."""
        lag = max([lag for end, lag in self.samples if end >= t], default=0.0)
        if self._t0 is not None:       # a stall still in progress (or just ended, before the monitor woke) has no sample yet
            lag = max(lag, self.clock() - self._t0 - self.interval)
        return lag


def load_sentences(path: Optional[str] = None) -> list:
    with open(path or os.path.join(DATA, "s2s1_sentences.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)["sentences"]


def read_wav(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise ValueError(f"{path}: need 16 kHz mono 16-bit, got {w.getframerate()} Hz, {w.getnchannels()} ch")
        return w.readframes(w.getnframes())


SILENCE_FRAC = 0.02        # trailing silence: samples below 2 percent of the file's peak amplitude


def trailing_silence_s(pcm: bytes, frac: float = SILENCE_FRAC, rate: int = 16000) -> float:
    """Length of the silence at the end of a 16-bit mono clip: everything after the last sample whose absolute value
    exceeds `frac` of the clip's peak. `ttfa_s` is measured from the last chunk SENT, so with this much silence in the file the
    speaker had already stopped that long before; add it to get the time from the end of the speech."""
    import array
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) // 2 * 2])
    peak = max((abs(x) for x in a), default=0)
    if not peak:
        return len(a) / rate
    limit = frac * peak
    last = max((i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > limit), default=-1)
    return (len(a) - 1 - last) / rate


def plan_trials(sentences: list, repeats: int = 3, configs=CONFIGS) -> list:
    """Deterministic order, configurations interleaved: the first configuration alternates with sentence and repeat."""
    out = []
    for rep in range(1, repeats + 1):
        for i, s in enumerate(sentences):
            order = configs if (i + rep) % 2 == 0 else tuple(reversed(configs))
            for c in order:
                out.append({"trial_id": f"{s['id']}-{c}-{rep}", "sentence_id": s["id"], "config": c, "repeat": rep})
    return out


# --------------------------------------------------------------------------- one trial

async def run_trial(live, sentence: dict, pcm: bytes, engine: EngineSession, *, pace_s: float = 0.1,
                    silence_chunks: int = 25, timeout_s: float = 40.0, grace_s: float = 2.0, clock: Callable = time.monotonic) -> dict:
    rec = {"calls": [], "heard": "", "spoken": "", "audio_out_bytes": 0, "usage": None, "usage_messages": [],
           "first_audio_t": None,
           "timed_out": False, "error": None}
    marks = {}
    t_start = clock()

    async def sender():
        for i in range(0, len(pcm), CHUNK):
            await live.send_audio(pcm[i:i + CHUNK])
            await asyncio.sleep(pace_s)
        marks["end"] = clock()
        for _ in range(silence_chunks):
            await live.send_audio(b"\0" * CHUNK)
            await asyncio.sleep(pace_s)

    state = {"audio_after_reply": False, "unanswered": 0}

    async def handle(ev) -> bool:
        """Apply one event; True when the trial is complete."""
        if ev.kind == "usage":
            # The docs do not say whether usage messages are running totals or per-message figures, so every message is
            # kept and the sum is used (the high side); a total that is really cumulative only makes the cost look larger.
            rec["usage_messages"].append({"prompt": ev.prompt, "response": ev.response})
            rec["usage"] = {"prompt": sum(m["prompt"] for m in rec["usage_messages"]),
                            "response": sum(m["response"] for m in rec["usage_messages"])}
        elif ev.kind == "input_text":
            rec["heard"] += ev.text
        elif ev.kind == "output_text":
            rec["spoken"] += ev.text
        elif ev.kind == "audio":
            if rec["first_audio_t"] is None:
                rec["first_audio_t"] = clock()
            rec["audio_out_bytes"] += len(ev.data)
            if rec["calls"] and not state["unanswered"]:
                state["audio_after_reply"] = True
        elif ev.kind == "tool_call":
            state["unanswered"] += 1
            t = clock()
            utt = str(ev.args.get("utterance", ""))
            result = await asyncio.to_thread(engine.ask, utt)       # off the loop; calls of one session stay in order (awaited here)
            rec["calls"].append({"t": t, "utterance": utt, "reply": result["reply"], "actions": result["actions"],
                                 "flow_id": result["flow_id"], "node_id": result["node_id"],
                                 "slots": result["slots"], "trace_rule": result["trace_rule"]})
            await live.send_tool_response(ev.call_id, ev.name, result["reply"])
            state["unanswered"] -= 1
            state["audio_after_reply"] = False
        elif ev.kind == "turn_complete" and rec["first_audio_t"] is not None:
            return bool(rec["calls"]) and state["audio_after_reply"]
        return False

    async def consume():
        """A turn that ends with no call is given `grace_s` more for a late call before it counts as a miss."""
        it = live.events().__aiter__()
        quiet = False
        while True:
            try:
                ev = await (asyncio.wait_for(it.__anext__(), grace_s) if quiet else it.__anext__())
            except asyncio.TimeoutError:
                return
            except StopAsyncIteration:
                return
            if await handle(ev):
                return
            quiet = ev.kind == "turn_complete" and rec["first_audio_t"] is not None and not rec["calls"]

    task = asyncio.create_task(sender())
    try:
        await asyncio.wait_for(consume(), timeout_s)
    except asyncio.TimeoutError:
        rec["timed_out"] = True
    except Exception as e:  # noqa: BLE001  any API failure is a recorded error, never a crash
        rec["error"] = scrub(f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    end = marks.get("end", clock())
    rec["audio_in_s"] = (len(pcm) + silence_chunks * CHUNK) / 32000
    rec["audio_out_s"] = rec.pop("audio_out_bytes") / 48000          # 24 kHz mono PCM16
    rec["ttfa_s"] = None if rec["first_audio_t"] is None else max(0.0, rec["first_audio_t"] - end)
    rec["call_s"] = rec["calls"][0]["t"] - end if rec["calls"] else None
    rec["n_calls"] = len(rec["calls"])
    rec["wall_s"] = clock() - t_start
    for c in rec["calls"]:
        c.pop("t")
    rec.pop("first_audio_t")
    return rec


# --------------------------------------------------------------------------- the whole run

def _append(path: str, obj: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        f.flush()


def load_records(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


async def run_all(*, run_dir: str, sentences: list, audio: dict, live_factory: Callable, budget: Budget,
                  prices: dict, domains_dir: str = DOMAINS, repeats: int = 3, workers: int = 1,
                  pause_s: float = 1.0, limit: Optional[int] = None, pace_s: float = 0.1, silence_chunks: int = 25,
                  timeout_s: float = 40.0, grace_s: float = 2.0, warm: bool = True, log: Callable = print) -> dict:
    """Returns {"attempted": n, "stopped": reason or None}. Resumable: finished trials are skipped."""
    os.makedirs(run_dir, exist_ok=True)
    path = os.path.join(run_dir, "trials.jsonl")
    by_id = {s["id"]: s for s in sentences}
    done = budget.done_ids()              # trials that ended in an error are not done: a resume runs them again, once
    todo = [t for t in plan_trials(sentences, repeats) if t["trial_id"] not in done]
    if limit is not None:
        todo = todo[:limit]
    queue = list(todo)
    out = {"attempted": 0, "errors": 0, "stopped": None}
    if warm and todo:
        # Before the first trial, outside any running session: the engine start and first answers are slow once.
        w = warm_engine([s for s in sentences if s["id"] in {t["sentence_id"] for t in todo}], domains_dir)
        log(f"engine warmed: {w['sessions']} sentences in {w['seconds']} s")
    monitor = LoopMonitor()
    monitor.start()

    def build_engine(s, spec):
        e = EngineSession(domains_dir, s.get("setup"), session_id=spec["trial_id"])     # reads tools.yaml
        e.prime(s.get("prime"))
        return e

    async def worker():
        while queue and not out["stopped"]:
            spec = queue.pop(0)
            try:
                budget.reserve(spec["trial_id"])
            except BudgetExceeded as e:
                out["stopped"] = f"spend cap: {e}"
                return
            s = by_id[spec["sentence_id"]]
            live = None
            timing = {"connect_started_at": time.time(), "connect_s": None}
            t_conn = time.monotonic()
            try:
                try:
                    live = await live_factory(spec["config"], s, spec["repeat"])
                finally:
                    # connect start and finish are recorded, so a failed handshake can be told apart: our loop was
                    # frozen during it (connect_loop_stall_s large) or the server did not answer (small)
                    timing["connect_s"] = round(time.monotonic() - t_conn, 3)
                    timing["connect_loop_stall_s"] = round(monitor.max_since(t_conn), 3)
                engine = await asyncio.to_thread(build_engine, s, spec)
                rec = await run_trial(live, s, audio[s["id"]], engine, pace_s=pace_s, silence_chunks=silence_chunks,
                                      timeout_s=timeout_s, grace_s=grace_s)
            except Exception as e:  # noqa: BLE001  connection failures
                rec = {"error": scrub(f"{type(e).__name__}: {str(e)[:300]}"), "calls": [], "n_calls": 0,
                       "heard": "", "spoken": "", "usage": None, "usage_messages": [], "audio_in_s": 0.0, "audio_out_s": 0.0,
                       "ttfa_s": None, "call_s": None, "timed_out": False, "wall_s": 0.0}
            finally:
                if live is not None:
                    try:
                        await live.close()
                    except Exception:  # noqa: BLE001
                        pass
            cost = trial_cost(rec["usage"], rec["audio_in_s"], rec["audio_out_s"], prices)
            timing["max_loop_stall_s"] = round(monitor.max_since(t_conn), 3)         # longest stall from connect start to the end of the trial
            rec.update(spec, kind=s["kind"], cost_usd=round(cost, 6), **timing)
            _append(path, rec)
            budget.finish(spec["trial_id"], cost, error=bool(rec["error"]))
            out["attempted"] += 1
            out["errors"] += bool(rec["error"])
            log(f"{spec['trial_id']}: calls={rec['n_calls']} ttfa={rec['ttfa_s']} cost={cost:.4f} "
                f"spent={budget.spent():.4f}/{budget.cap:.2f}" + (f" ERROR {rec['error']}" if rec["error"] else ""))
            if out["attempted"] >= 10 and out["errors"] / out["attempted"] > 0.10:
                out["stopped"] = f"errors in {out['errors']} of {out['attempted']} trials (more than 10 percent)"
                return
            await asyncio.sleep(pause_s)

    try:
        await asyncio.gather(*[worker() for _ in range(max(1, workers))])
    finally:
        await monitor.stop()
    return out


# --------------------------------------------------------------------------- scoring

def make_route_of(domains_dir: str) -> Callable:
    cache: dict = {}

    def route_of(sentence: dict, text: str) -> dict:
        key = (sentence["id"], text)
        if key not in cache:
            e = EngineSession(domains_dir, sentence.get("setup"), session_id="ref")
            e.prime(sentence.get("prime"))
            cache[key] = e.ask(text)
        return cache[key]
    return route_of


def final_records(records: list):
    """One record per trial: the last one without an error, else the last one. Returns (finals, superseded) where
    `superseded` lists the earlier attempts that ended in an error, for the report."""
    by: dict = {}
    for r in records:
        by.setdefault(r["trial_id"], []).append(r)
    finals, superseded = [], []
    for tid, rs in by.items():
        ok = [r for r in rs if not r.get("error")]
        final = ok[-1] if ok else rs[-1]
        finals.append(final)
        superseded += [{"trial_id": tid, "error": r["error"]} for r in rs if r is not final and r.get("error")]
    return finals, superseded


def score_trial(rec: dict, sentence: dict, route_of: Callable) -> dict:
    out = {"trial_id": rec["trial_id"], "sentence_id": rec["sentence_id"], "config": rec["config"], "kind": sentence["kind"], "error": rec["error"],
           "n_calls": rec["n_calls"], "ttfa_s": rec["ttfa_s"], "cost_usd": rec["cost_usd"],
           "timed_out": bool(rec.get("timed_out")), "silent": rec["n_calls"] > 0 and rec["ttfa_s"] is None,
           "reference": sentence["text"], "argument": rec["calls"][0]["utterance"] if rec["calls"] else None,
           "heard": rec["heard"]}
    first = rec["calls"][0] if rec["calls"] else None
    out["called_in_time"] = bool(first) and rec["call_s"] is not None and rec["call_s"] <= CALL_WITHIN_S
    out["arg_cer"] = measure.cer(sentence["text"], first["utterance"]) if first else None
    out["heard_cer"] = measure.cer(sentence["text"], rec["heard"]) if rec["heard"] else None
    out["route_same"] = None
    if first:
        ref = route_of(sentence, sentence["text"])
        got = {k: first.get(k) for k in ("trace_rule", "flow_id", "node_id", "slots")}
        out["route_same"] = measure.same_route(ref, got)
    out["wording_changed"] = (bool(first) and not measure.wording_preserved(first["reply"], rec["spoken"])
                              if sentence["kind"] == "wording" else None)
    return out


def speech_end_summary(scored_trials: list, trail: dict, target_s: float) -> dict:
    """Time to first audio counted from the end of the speech (ttfa_s + the file's trailing silence), for the same trials G4 uses
    (valid, with a call, with a first audio). Shown next to G4; it changes no gate and no outcome."""
    vals = [t["ttfa_s"] + trail[t["sentence_id"]] for t in scored_trials
            if not t["error"] and t["n_calls"] > 0 and t["ttfa_s"] is not None and t["sentence_id"] in trail]
    if not vals:
        return {"n": 0}
    p50 = measure.percentile(vals, 50)
    return {"n": len(vals), "p50": p50, "p95": measure.percentile(vals, 95), "max": max(vals), "meets_target": p50 <= target_s}


def score_run(records: list, sentences: list, thresholds: dict, domains_dir: str = DOMAINS,
              audio_dir: Optional[str] = None) -> dict:
    by_id = {s["id"]: s for s in sentences}
    route_of = make_route_of(domains_dir)
    finals, superseded = final_records(records)
    scored = {c: [] for c in CONFIGS}
    for r in finals:
        scored[r["config"]].append(score_trial(r, by_id[r["sentence_id"]], route_of))
    per = {c: measure.score_config(t, thresholds) for c, t in scored.items() if t}
    trail = {}
    if audio_dir:
        trail = {s["id"]: trailing_silence_s(read_wav(os.path.join(audio_dir, f"{s['id']}.wav"))) for s in sentences
                 if os.path.exists(os.path.join(audio_dir, f"{s['id']}.wav"))}
    speech_end = {c: speech_end_summary(t, trail, thresholds["target_median_s"]) for c, t in scored.items() if t} if trail else {}
    return {"per_config": per, "speech_end": speech_end, "trailing_silence": trail, "chosen": measure.choose_configuration(per) if per else None,
            "scored": scored, "superseded_errors": superseded, "attempts": len(records), "trials": len(finals)}


# --------------------------------------------------------------------------- loop stalls

def stall_summary(records: list) -> dict:
    """Distribution of the longest event-loop stall per trial. Records written before the monitor existed have no figure."""
    vals = sorted(r["max_loop_stall_s"] for r in records if r.get("max_loop_stall_s") is not None)
    if not vals:
        return {"n": 0}
    over = [r for r in records if (r.get("max_loop_stall_s") or 0) > STALL_LIMIT_S]
    return {"n": len(vals), "p50": measure.percentile(vals, 50), "p95": measure.percentile(vals, 95), "max": vals[-1],
            "over_limit": len(over), "over_trials": [r["trial_id"] for r in over], "limit": STALL_LIMIT_S}


def _stall_lines(records: list) -> list:
    st = stall_summary(records)
    if not st["n"]:
        return ["- No loop-stall figures in these records (written before the monitor existed)."]
    out = [f"- Longest event-loop stall per trial, over {st['n']} trials: median {st['p50']:.3f} s, p95 {st['p95']:.3f} s, "
           f"max {st['max']:.3f} s. Limit {st['limit']} s: {st['over_limit']} trials above it."]
    return out


def render_stall_section(records: list) -> list:
    L = ["", "## Measurement environment (our own loop, not the model)", "",
         "`max_loop_stall_s` is the longest time our own event loop stood still between the start of the connection and the end "
         f"of the trial. A trial above {STALL_LIMIT_S} s is listed here as a measurement-environment problem: its timings "
         "(connection, first audio, time out) may be ours. No gate number or rule uses this figure.", ""]
    L += _stall_lines(records)
    flagged = [r for r in records if (r.get("max_loop_stall_s") or 0) > STALL_LIMIT_S]
    if flagged:
        L += ["", "| Trial | Max loop stall (s) | Connect (s) | Loop stall while connecting (s) | Time to first audio (s) | Timed out | Error |",
              "|---|---|---|---|---|---|---|"]
        for r in flagged:
            L.append(f"| {r['trial_id']} | {_f(r['max_loop_stall_s'], 3)} | {_f(r.get('connect_s'), 3)} | "
                     f"{_f(r.get('connect_loop_stall_s'), 3)} | {_f(r.get('ttfa_s'))} | {'yes' if r.get('timed_out') else ''} | {r.get('error') or ''} |")
    return L


# --------------------------------------------------------------------------- report

def _f(x, nd=2):
    return "-" if x is None else f"{x:.{nd}f}"


def render_report(result: dict, records: list, sentences: list, thresholds: dict, prices: dict, meta: dict) -> str:
    by_id = {s["id"]: s for s in sentences}
    L = ["# S2S-1 feasibility report", "",
         f"Model `{meta.get('model','')}`, `language_code` `{meta.get('language_code','')}`, run {meta.get('when','')}. "
         f"Thresholds: `data/s2s/s2s1_thresholds.yaml` (confirmed 2026-12-24). Prices: {prices['url']} read {prices['date']}.",
         "", f"**Outcome: {result['chosen']['outcome']}** (configuration {result['chosen']['configuration']}).", ""]
    warn = [(c, s["warnings"]) for c, s in result["per_config"].items() if s["warnings"]["timed_out"] or s["warnings"]["silent_after_call"]]
    if warn:
        L += ["> **WARNING: trials timed out or fell silent after a function call.** They are left out of G4 (time to first audio) "
              "and the outcome above does not count them. The owner decides whether they belong in the verdict.",
              *[f"> - Configuration {c}: timed out {len(w['timed_out'])} ({', '.join(w['timed_out']) or '-'}); "
                f"called but no audio {len(w['silent_after_call'])} ({', '.join(w['silent_after_call']) or '-'})" for c, w in warn], ""]
    spent = sum(r["cost_usd"] for r in records)
    L += [f"Spend (sum of the recorded attempts): {spent:.4f} USD of the cap {thresholds['max_usd']:.2f} USD; "
          f"{result['attempts']} attempts, {result['trials']} trials.", "",
          "| Gate | " + " | ".join(f"Config {c}" for c in result["per_config"]) + " |", "|---|" + "---|" * len(result["per_config"])]
    pc = result["per_config"]
    rows = [
        ("G1 missed calls (limit 6 of 60)", lambda s: f"{s['g1']['count']} of {s['g1']['n']} (allowed {s['g1']['allowed']}) {'pass' if s['g1']['pass'] else 'FAIL'}"),
        ("G2 changed wording (limit 1 of 15)", lambda s: f"{s['g2']['count']} of {s['g2']['n']} (allowed {s['g2']['allowed']}) {'pass' if s['g2']['pass'] else 'FAIL'}"),
        ("G3 mean CER of the call argument", lambda s: f"{_f(s['g3']['mean_cer'],3)} (median {_f(s['g3']['median_cer'],3)}, max {_f(s['g3']['max_cer'],3)})"),
        ("G3 same engine route", lambda s: f"{s['g3']['route_same']} of {s['g3']['route_n']} ({_f(s['g3']['route_rate'],2)}), status {s['g3']['status']}"),
        ("Input transcription, mean CER", lambda s: _f(s['g3']['heard_mean_cer'], 3)),
        ("G4 time to first audio p50 / p95 / max (s)", lambda s: f"{_f(s['g4']['p50'])} / {_f(s['g4']['p95'])} / {_f(s['g4']['max'])} {'pass' if s['g4']['pass'] else 'FAIL'}; target 1.5 s {'met' if s['g4']['meets_target'] else 'not met'}"),
        ("G4 counted from the end of the speech (adds the file's trailing silence): p50 / p95 / max (s)", None),
        ("1.5 s target, both ways", None),
        ("G5 duplicate calls (limit 3 of 60)", lambda s: f"{s['g5']['count']} of {s['g5']['n']} {'pass' if s['g5']['pass'] else 'FAIL'}"),
        ("Timed out / called but no audio", lambda s: f"{len(s['warnings']['timed_out'])} / {len(s['warnings']['silent_after_call'])}"),
        ("Errors", lambda s: str(len(s['errors']))),
        ("Outcome", lambda s: s['outcome']),
    ]
    se = result.get("speech_end") or {}
    for name, fn in rows:
        if fn is None and not se:
            continue
        if name.startswith("G4 counted"):
            cells = [f"{_f(se[c].get('p50'))} / {_f(se[c].get('p95'))} / {_f(se[c].get('max'))}" if se.get(c, {}).get("n") else "-" for c in pc]
        elif fn is None:
            cells = [("last chunk sent: " + ("met" if pc[c]["g4"]["meets_target"] else "not met") + "; end of speech: "
                      + ("met" if se.get(c, {}).get("meets_target") else "not met")) if se.get(c, {}).get("n") else "-" for c in pc]
        else:
            cells = [fn(pc[c]) for c in pc]
        L.append(f"| {name} | " + " | ".join(cells) + " |")
    if se:
        tr = result["trailing_silence"]
        L += ["", f"Trailing silence of the 20 audio files: {min(tr.values()):.2f} to {max(tr.values()):.2f} s (samples at or below "
              f"{int(SILENCE_FRAC * 100)} percent of each file's peak amplitude). `ttfa_s` is measured from the last chunk sent, "
              "so the time from the end of the speech is `ttfa_s` plus this silence. The gates (G4 included) use `ttfa_s` as defined, "
              "unchanged; the extra row is for reading the 1.5 s target against the moment the speech really ended."]
    L += ["", "## Findings (trials listed)", ""]
    for c, s in pc.items():
        L.append(f"### Configuration {c}")
        L.append(f"- Missed calls: {', '.join(s['g1']['trials']) or 'none'}")
        L.append(f"- Changed wording: {', '.join(s['g2']['trials']) or 'none'}")
        L.append(f"- Different engine route: {', '.join(s['g3']['different_route']) or 'none'}")
        L.append(f"- Duplicate calls: {', '.join(s['g5']['trials']) or 'none'}")
        L.append(f"- Timed out: {', '.join(s['warnings']['timed_out']) or 'none'}; called but no audio: {', '.join(s['warnings']['silent_after_call']) or 'none'}")
        L.append(f"- Errors (final record): {', '.join(s['errors']) or 'none'}")
    L += render_stall_section(records)
    if result["superseded_errors"]:
        L += ["", "Earlier attempts that ended in an error and were run again (their cost is in the spend):", ""]
        L += [f"- {e['trial_id']}: {e['error']}" for e in result["superseded_errors"]]
    L += ["", "## Argument differs from the reference (numerals, spacing and real errors alike)", "",
          "The CER normalisation is unchanged, so `50달러` for `오십 달러` counts as an error. This table lets the owner see which "
          "trials are spelling and which are misrecognition; the gates are not changed.", "",
          "| Trial | Digits instead of words | CER | Reference | Argument | Input transcription |", "|---|---|---|---|---|---|"]
    for c, rows in result["scored"].items():
        for t in rows:
            if t["argument"] is not None and t["arg_cer"]:
                digits = bool(re.search(r"\d", t["argument"])) and not re.search(r"\d", t["reference"])
                L.append(f"| {t['trial_id']} | {'yes' if digits else ''} | {t['arg_cer']:.2f} | {t['reference']} | {t['argument']} | {t['heard']} |")
    L += ["", "## Changed wording, both texts", "", "| Trial | Engine reply | Spoken (output transcription) |", "|---|---|---|"]
    for r in records:
        if by_id[r["sentence_id"]]["kind"] == "wording" and r["calls"] and \
                not measure.wording_preserved(r["calls"][0]["reply"], r["spoken"]):
            L.append(f"| {r['trial_id']} | {r['calls'][0]['reply']} | {r['spoken']} |")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- CLI

def preflight(sentences: list, audio_dir: str, need_package: bool = True) -> list:
    """Problems that would make a paid run fail at once, found before any trial is recorded or any money spent."""
    problems = []
    if need_package:
        try:
            import google.genai  # noqa: F401
        except ImportError:
            problems.append("the google-genai package is not installed (.venv/Scripts/python -m pip install -e .[gemini])")
        if not os.environ.get("GEMINI_API_KEY"):
            problems.append("GEMINI_API_KEY is not set")
    for s in sentences:
        path = os.path.join(audio_dir, f"{s['id']}.wav")
        if not os.path.exists(path):
            problems.append(f"missing audio file {path} (python -m voxstage.s2s.make_probe_audio)")
            continue
        try:
            read_wav(path)
        except Exception as e:  # noqa: BLE001
            problems.append(str(e))
    return problems


def _load_audio(sentences: list, audio_dir: str) -> dict:
    return {s["id"]: read_wav(os.path.join(audio_dir, f"{s['id']}.wav")) for s in sentences}


def _fake_factory(sentences: list):
    by = {s["id"]: s for s in sentences}

    async def factory(config, sentence, repeat):
        return FakeLive({"calls": [by[sentence["id"]]["text"]], "heard": sentence["text"], "delay_s": 0.0})
    return factory


def _gemini_factory(model: str, language_code: Optional[str]):
    with open(os.path.join(DATA, "s2s1_system.md"), encoding="utf-8") as f:
        system = f.read().strip()

    async def factory(config, sentence, repeat):
        return await GeminiLive.open(model, system, blocking=(config == "B"), language_code=language_code)
    return factory


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voxstage.s2s.feasibility")
    ap.add_argument("command", choices=["plan", "run", "report", "stalls"])
    ap.add_argument("--run-dir", default=os.path.join(ROOT, "runs", "s2s1"))
    ap.add_argument("--audio-dir", default=os.path.join(DATA, "s2s1_audio"))
    ap.add_argument("--max-usd", type=float)
    ap.add_argument("--model", default="gemini-live-1")
    ap.add_argument("--language-code", default="ko-KR")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--pause-s", type=float, default=1.0)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--fake", action="store_true", help="scripted model, no network, no key, no cost")
    ap.add_argument("--fake-real-pace", action="store_true",
                    help="with --fake: send audio at real speed (0.1 s per chunk, 2.5 s of silence) to measure loop stalls")
    ap.add_argument("--carry-spent-from", help="an earlier run directory: what it spent counts against this run's cap")
    ap.add_argument("--out")
    ap.add_argument("--paid", action="store_true", help="required for a real run: it spends money on the paid key")
    a = ap.parse_args(argv)

    sentences = load_sentences()
    thresholds = measure.load_thresholds(os.path.join(DATA, "s2s1_thresholds.yaml"))
    with open(os.path.join(DATA, "prices.yaml"), encoding="utf-8") as f:
        prices = yaml.safe_load(f)

    if a.command == "plan":
        trials = plan_trials(sentences, a.repeats)
        manifest = os.path.join(a.audio_dir, "manifest.json")
        speech = sum(json.load(open(manifest))["files"][s["id"]]["seconds"] for s in sentences) if os.path.exists(manifest) else None
        print(f"{len(trials)} trials ({len(sentences)} sentences x {a.repeats} repeats x {len(CONFIGS)} configurations)")
        if speech is not None:
            per = (speech * a.repeats * len(CONFIGS) + len(trials) * 2.5) / len(trials)
            print(f"speech audio {speech:.1f} s per pass; about {per + 8:.0f} s per trial with 2.5 s silence and a ~8 s reply")
        return 0

    if a.command == "stalls":
        st = stall_summary(load_records(os.path.join(a.run_dir, "trials.jsonl")))
        print(json.dumps(st, ensure_ascii=False))
        return 0

    if a.command == "report":
        records = load_records(os.path.join(a.run_dir, "trials.jsonl"))
        result = score_run(records, sentences, thresholds, audio_dir=a.audio_dir)
        text = render_report(result, records, sentences, thresholds, prices,
                             {"model": a.model, "language_code": a.language_code, "when": time.strftime("%Y-%m-%d")})
        if a.out:
            with open(a.out, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
        return 0

    # run
    if a.max_usd is None:
        ap.error("--max-usd is required")
    if a.max_usd > thresholds["max_usd"] + 1e-9:
        ap.error(f"--max-usd {a.max_usd} is above the S2S-1 cap of {thresholds['max_usd']} USD (decision S2S-D10)")
    if not a.fake and not a.paid:
        ap.error("a real run spends money: add --paid (or use --fake for a dry run)")
    problems = preflight(sentences, a.audio_dir, need_package=not a.fake)
    if problems:
        print("not started, nothing recorded:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 3
    audio = _load_audio(sentences, a.audio_dir)
    carried = Budget.spent_in(os.path.join(a.carry_spent_from, "budget.json")) if a.carry_spent_from else None
    budget = Budget(os.path.join(a.run_dir, "budget.json"), a.max_usd, carried_usd=carried, carried_from=a.carry_spent_from or "")
    if budget.spent() >= budget.cap:
        print(f"not started: {budget.spent():.4f} of {budget.cap:.2f} USD already spent", file=sys.stderr)
        return 3
    if not a.fake:
        get_client()            # built once, here, before the event loop exists (it runs a synchronous SSL setup)
    factory = _fake_factory(sentences) if a.fake else _gemini_factory(a.model, a.language_code)
    if a.fake and not a.fake_real_pace:
        kw = dict(pace_s=0.0, silence_chunks=3, pause_s=0.0)
    elif a.fake:
        kw = dict(pause_s=a.pause_s)
    else:
        kw = dict(pause_s=a.pause_s)
    res = asyncio.run(run_all(run_dir=a.run_dir, sentences=sentences, audio=audio, live_factory=factory, budget=budget,
                              prices=prices, repeats=a.repeats, workers=a.workers, limit=a.limit, **kw))
    print(f"attempted {res['attempted']} trials; stopped: {res['stopped'] or 'no, all done'}; "
          f"spent {budget.spent():.4f} of {budget.cap:.2f} USD")
    return 0 if not res["stopped"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
