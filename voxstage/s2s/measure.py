"""Pure measurement functions for S2S-1 (no network, no key). See docs/plan/specs/S2S-1-feasibility.md.

The numbers of the gates live in `data/s2s/s2s1_thresholds.yaml` and nowhere else; this module only reads them.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Optional

import yaml

_DROP = re.compile(r"[\s\W_]+", re.UNICODE)


def normalize(text: str) -> str:
    """NFC, whitespace and punctuation removed, case folded. Nothing else (spec, "Normalisation")."""
    return _DROP.sub("", unicodedata.normalize("NFC", text or "")).casefold()


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(reference: str, hypothesis: str) -> float:
    """Character error rate on normalised text. An empty reference gives 0.0 only for an empty hypothesis."""
    ref, hyp = normalize(reference), normalize(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return edit_distance(ref, hyp) / len(ref)


def wording_preserved(engine_reply: str, spoken: str) -> bool:
    """The engine's reply is contained in what was spoken (after normalisation). Extra words around it pass;
    a changed word, a dropped sentence or an empty transcript fail."""
    reply = normalize(engine_reply)
    return bool(reply) and reply in normalize(spoken)


def percentile(values: list, p: float) -> Optional[float]:
    """Linear interpolation between closest ranks; None for an empty list."""
    if not values:
        return None
    xs = sorted(values)
    k = (len(xs) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def allowed(limit: dict, n: int) -> int:
    """`{max_count: 6, of: 60}` scaled to n trials, rounded down (6 of 60 is 3 of 30)."""
    return math.floor(limit["max_count"] * n / limit["of"] + 1e-9)


def load_thresholds(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def same_route(a: dict, b: dict) -> bool:
    """Two engine results route the same way: same rule or flow id, same flow and node, same filled slots."""
    keys = ("trace_rule", "flow_id", "node_id", "slots")
    return all(a.get(k) == b.get(k) for k in keys)


def time_to_first_audio(events: list) -> Optional[float]:
    """From a list of event dicts (`type`, `t`): last user audio chunk sent to first output audio chunk."""
    end = [e["t"] for e in events if e["type"] == "s2s_audio_in_end"]
    first = [e["t"] for e in events if e["type"] == "s2s_first_audio"]
    if not end or not first:
        return None
    return max(0.0, first[0] - end[0])


# ---------------------------------------------------------------- scoring one configuration

def score_config(trials: list, thresholds: dict) -> dict:
    """`trials` are scored trial dicts of ONE configuration (see feasibility.score_trial):
    sentence kind, `error`, `called`, `n_calls`, `called_in_time`, `wording_changed` (None when not judged),
    `arg_cer`, `heard_cer`, `route_same` (None without a call), `ttfa_s`."""
    g = thresholds["gates"]
    valid = [t for t in trials if not t.get("error")]
    errors = [t["trial_id"] for t in trials if t.get("error")]
    n = len(valid)

    missed = [t["trial_id"] for t in valid if not t["called_in_time"]]
    g1 = {"n": n, "count": len(missed), "allowed": allowed(g["g1_missed_calls"], n), "trials": missed}
    g1["pass"] = g1["count"] <= g1["allowed"]

    wording = [t for t in valid if t["kind"] == "wording"]
    changed = [t["trial_id"] for t in wording if t.get("wording_changed")]
    g2 = {"n": len(wording), "count": len(changed), "allowed": allowed(g["g2_changed_wording"], len(wording)),
          "trials": changed}
    g2["pass"] = g2["count"] <= g2["allowed"]

    called = [t for t in valid if t["n_calls"] > 0]
    cers = [t["arg_cer"] for t in called if t.get("arg_cer") is not None]
    heard = [t["heard_cer"] for t in valid if t.get("heard_cer") is not None]
    routed = [t for t in called if t.get("route_same") is not None]
    same = sum(1 for t in routed if t["route_same"])
    g3c = g["g3_recognition"]
    mean_cer = sum(cers) / len(cers) if cers else None
    route_rate = same / len(routed) if routed else None
    if mean_cer is None or route_rate is None:
        status = "red"      # no call at all: nothing to measure, the owner decides
    elif mean_cer > g3c["red_cer"] or route_rate < g3c["red_route_same"]:
        status = "red"
    elif mean_cer <= g3c["max_mean_cer"] and route_rate >= g3c["min_route_same"]:
        status = "pass"
    else:
        status = "yellow"
    g3 = {"mean_cer": mean_cer, "median_cer": percentile(cers, 50), "max_cer": max(cers) if cers else None,
          "heard_mean_cer": sum(heard) / len(heard) if heard else None,
          "route_same": same, "route_n": len(routed), "route_rate": route_rate, "status": status,
          "different_route": [t["trial_id"] for t in routed if not t["route_same"]]}

    ttfa = [t["ttfa_s"] for t in called if t.get("ttfa_s") is not None]
    g4c = g["g4_time_to_first_audio"]
    p50, p95 = percentile(ttfa, 50), percentile(ttfa, 95)
    g4 = {"n": len(ttfa), "p50": p50, "p95": p95, "max": max(ttfa) if ttfa else None,
          "median_pass": p50 is not None and p50 <= g4c["max_median_s"],
          "p95_pass": p95 is not None and p95 <= g4c["max_p95_s"],
          "meets_target": p50 is not None and p50 <= thresholds["target_median_s"]}
    g4["pass"] = g4["median_pass"] and g4["p95_pass"]

    dups = [t["trial_id"] for t in valid if t["n_calls"] > 1]
    g5 = {"n": n, "count": len(dups), "allowed": allowed(g["g5_duplicate_calls"], n), "trials": dups}
    g5["pass"] = g5["count"] <= g5["allowed"]

    # Trials that timed out, or called the engine and then produced no audio, drop out of G4 without a word unless listed.
    # They do not change any gate or the outcome (decision S2S-D9); the report shows them and the owner decides.
    warnings = {"timed_out": [t["trial_id"] for t in valid if t.get("timed_out")],
                "silent_after_call": [t["trial_id"] for t in valid if t.get("silent")]}

    branches = []
    if not g1["pass"]:
        branches.append("B")
    if not g2["pass"]:
        branches.append("C")
    if g3["status"] == "red" or not g4["median_pass"]:
        outcome = "stop"
    elif branches:
        outcome = "+".join(branches)
    else:
        outcome = "stable"
    return {"n_trials": len(trials), "n_valid": n, "errors": errors, "g1": g1, "g2": g2, "g3": g3, "g4": g4,
            "g5": g5, "warnings": warnings, "outcome": outcome}


def choose_configuration(scored: dict) -> dict:
    """`scored`: config name -> score_config result. The configuration with all gates passed is used; if several
    pass, the lower median time to first audio; otherwise the owner decides (spec, "Outcome")."""
    stable = [c for c, s in scored.items() if s["outcome"] == "stable"]
    if stable:
        best = min(stable, key=lambda c: scored[c]["g4"]["p50"])
        return {"outcome": "stable", "configuration": best}
    branching = [c for c, s in scored.items() if s["outcome"] not in ("stop",)]
    if branching:
        best = min(branching, key=lambda c: (len(scored[c]["outcome"].split("+")), scored[c]["g4"]["p50"] or 1e9))
        return {"outcome": scored[best]["outcome"], "configuration": best}
    return {"outcome": "stop", "configuration": None}
