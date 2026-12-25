"""Numbers of a recorded call from its event log (latency comes from the log, as everywhere else).

    .venv/Scripts/python -m voxstage.s2s.report runs/s2s/<session> [more sessions ...]

Time to first audio per turn: `since_s` of each `s2s_first_audio`, counted from the end of the customer's speech (`ref: voice`, the last
voiced chunk, so it includes the model's own wait for the end of the turn) or from the moment the backend sent text to be spoken
(`ref: greeting | dtmf | button`). Also: interruptions, calls delivered and not delivered, and the cost.
"""

from __future__ import annotations

import json
import os
import sys

from ..events import read_events
from . import measure


def summarize(events: list) -> dict:
    firsts = [e for e in events if e["type"] == "s2s_first_audio"]
    by_ref: dict = {}
    for e in firsts:
        by_ref.setdefault(e["data"].get("ref", "?"), []).append(e["data"]["since_s"])
    calls = [e for e in events if e["type"] == "s2s_tool_call"]
    undelivered = [e for e in events if e["type"] == "s2s_call_not_delivered"]
    end = next((e for e in events if e["type"] == "s2s_call_end"), None)
    return {
        "turns": [{"turn": e["turn"], "ref": e["data"].get("ref", "?"), "since_s": e["data"]["since_s"]} for e in firsts],
        "by_ref": {k: {"n": len(v), "p50": measure.percentile(v, 50), "max": max(v)} for k, v in by_ref.items()},
        "interruptions": len([e for e in events if e["type"] == "s2s_interrupted"]),
        "model_calls": len(calls), "not_delivered": len(undelivered), "delivered": len(calls) - len(undelivered),
        "handoff": any(e["type"] == "s2s_handoff" for e in events),
        "dropped_bot_s": sum(e["data"].get("seconds", 0) for e in events if e["type"] == "s2s_bot_audio_dropped"),
        "reason": end["data"].get("reason") if end else None, "cost_usd": end["data"].get("cost_usd") if end else None,
        "ended": end is not None,
    }


def render(session: str, s: dict) -> str:
    L = [f"## {session}", ""]
    if not s["ended"]:
        L.append("The call did not end normally (no `s2s_call_end` event); the numbers cover what was recorded.")
    L.append(f"Ended: {s['reason']}; cost {s['cost_usd']} USD; hand-off {'yes' if s['handoff'] else 'no'}; interruptions {s['interruptions']}; "
             f"model function calls {s['model_calls']} (delivered {s['delivered']}, not delivered {s['not_delivered']}); "
             f"bot audio dropped {s['dropped_bot_s']:.2f} s.")
    L += ["", "| Turn | Counted from | Time to first audio (s) |", "|---|---|---|"]
    L += [f"| {t['turn']} | {t['ref']} | {t['since_s']:.2f} |" for t in s["turns"]]
    L += ["", "| Counted from | n | median | max |", "|---|---|---|---|"]
    L += [f"| {k} | {v['n']} | {v['p50']:.2f} | {v['max']:.2f} |" for k, v in s["by_ref"].items()]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    paths = (argv if argv is not None else sys.argv[1:])
    if not paths:
        print(__doc__)
        return 2
    for p in paths:
        ev = os.path.join(p, "events.jsonl")
        if not os.path.exists(ev):
            print(f"{p}: no events.jsonl", file=sys.stderr)
            continue
        print(render(os.path.basename(os.path.normpath(p)), summarize(read_events(ev))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
