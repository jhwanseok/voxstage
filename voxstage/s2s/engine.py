"""One bank-Korean engine session, driven turn by turn through `step()` (ADR 0002).

Used by the S2S-1 runner: `prime` turns reach the engine directly (never through the model), and `ask`
answers the model's `ask_engine` function call.
"""

from __future__ import annotations

import copy
import os
import threading
from typing import Optional

from ..dialogue import step
from ..events import EventLog
from ..tools import FakeApiExecutor
from ..turn import ButtonPress, Dtmf, Utterance

DOMAIN, LANG = "bank", "ko"
_BASE: dict = {}
_LOCK = threading.Lock()      # sessions are built in worker threads; the first build must happen once


def _manager(domains_dir: str, tools):
    """Building the manager takes about 0.6 s. A manager is stateless (ADR 0002) and holds only its tool executor,
    so one is built per directory and each session gets a shallow copy with its own executor."""
    from ..rules.interpreter import build_manager
    key = os.path.abspath(domains_dir)
    with _LOCK:
        if key not in _BASE:
            _BASE[key] = build_manager(domains_dir, DOMAIN, LANG, tools)
        base = _BASE[key]
    m = copy.copy(base)
    m.tools = tools
    return m


def to_input(spec: dict, source: str = "asr"):
    kind = spec["kind"]
    if kind == "utterance":
        return Utterance(spec["text"], source=source)
    if kind == "dtmf":
        return Dtmf(str(spec["digits"]))
    if kind == "button":
        return ButtonPress(spec["button_id"], spec.get("value"))
    raise ValueError(f"unknown turn kind: {kind}")


class EngineSession:
    def __init__(self, domains_dir: str, setup: Optional[dict] = None, session_id: str = "s2s1",
                 log: Optional[EventLog] = None):
        self.tools = FakeApiExecutor.from_yaml(os.path.join(domains_dir, DOMAIN, "tools.yaml"))
        self.manager = _manager(domains_dir, self.tools)
        self.log = log or EventLog()
        self.state = self.manager.initial_state(session_id, copy.deepcopy(setup or {}))
        self.closed = False

    def turn(self, turn_input) -> dict:
        result = step(self.manager, self.state, turn_input, log=self.log)
        self.state = result.state
        actions = [type(a).__name__ for a in result.actions]
        if actions:
            self.closed = True
        return {"reply": result.reply, "actions": actions, "flow_id": result.state.flow_id,
                "node_id": result.state.node_id, "slots": dict(result.state.slots),
                "trace_rule": _route_id(result.trace)}

    def prime(self, turns: list) -> None:
        for spec in turns or []:
            self.turn(to_input(spec))

    def ask(self, text: str) -> dict:
        return self.turn(Utterance(text, source="asr"))


def _route_id(trace: dict) -> str:
    """A short, stable name of the route the engine took (for the same-route check)."""
    for key in ("rule", "rule_id", "faq", "flow", "command"):
        if trace.get(key):
            return f"{key}:{trace[key]}"
    return ""


def warm(sentences: list, domains_dir: str) -> dict:
    """Run setup, prime and the sentence itself once for every sentence, in the calling thread, before any trial.

    The first engine start and the first `ask` are slow (seconds, and much more on a busy PC); done inside the event loop
    they froze every running Live session. Nothing of this stays: each session still gets its own state and its own
    `FakeApiExecutor`, and the cached manager is stateless (ADR 0002). Returns the time taken."""
    import time
    t0 = time.monotonic()
    for s in sentences:
        e = EngineSession(domains_dir, s.get("setup"), session_id=f"warm-{s['id']}")
        e.prime(s.get("prime"))
        e.ask(s["text"])
    return {"sessions": len(sentences), "seconds": round(time.monotonic() - t0, 2)}
