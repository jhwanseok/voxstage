"""The engine seen from a call: one dialogue manager, one fake API, one state, one event log (S2S-2, item 1).

A reply the model will speak comes from `step()` only. Rules kept here:
- a call id is answered once: a repeat returns the stored result without a second `step()`;
- a call cancelled by barge-in keeps its result, the state is not rolled back, and the log says it was not delivered;
- `HandOff` or `EndCall` closes the bridge, and nothing runs after it;
- the only function the model has is `ask_engine`; any other name is refused and logged;
- keypad digits stay inside: they are scrubbed from every log row, and a reply that contains digits keyed in this call is withheld.
"""

from __future__ import annotations

import os
import threading
from typing import Optional

from ..events import EventLog
from .engine import DOMAIN, EngineSession
from .privacy import CallLog, leaks, sensitive_names

ALLOWED_TOOL = "ask_engine"
WITHHELD = "죄송합니다, 지금은 답변드리기 어려워요."


class BridgeClosed(Exception):
    pass


class EngineBridge:
    def __init__(self, domains_dir: str, setup: Optional[dict] = None, session_id: str = "call",
                 log_path: Optional[str] = None, listener=None, log: Optional[EventLog] = None):
        self.keyed: set = set()
        self.log = log or CallLog(log_path, sensitive_names(domains_dir, DOMAIN), self.keyed, listener)
        self.engine = EngineSession(domains_dir, setup, session_id=session_id, log=self.log)
        self.session_id = session_id
        self.closed = False
        self.results: dict = {}        # call id -> stored result
        self._n = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ helpers
    def _emit(self, etype: str, **data) -> None:
        self.log.emit(self.session_id, self.engine.state.turn, etype, **data)

    def _next_id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def _run(self, call_id: str, turn_input, kind: str) -> dict:
        with self._lock:
            if call_id in self.results:
                r = dict(self.results[call_id])
                r["duplicate"] = True
                self._emit("s2s_call_repeat", call_id=call_id)
                return r
            if self.closed:
                raise BridgeClosed("the call is closed")
            res = self.engine.turn(turn_input)
            reply = res["reply"]
            bad = leaks(reply, self.keyed)
            if bad:
                self._emit("s2s_reply_withheld", call_id=call_id, reason="reply contains keyed digits")
                reply = WITHHELD
            if res["actions"]:
                self.closed = True
            out = {"call_id": call_id, "kind": kind, "reply": reply, "actions": res["actions"], "delivered": True,
                   "duplicate": False, "flow_id": res["flow_id"], "node_id": res["node_id"], "closed": self.closed}
            self.results[call_id] = out
            return dict(out)

    # ------------------------------------------------------------ the three inputs
    def utterance(self, text: str, call_id: Optional[str] = None) -> dict:
        from ..turn import Utterance
        call_id = call_id or self._next_id("u")
        return self._run(call_id, Utterance(text, source="asr"), "utterance")

    def dtmf(self, digits: str, call_id: Optional[str] = None) -> dict:
        from ..turn import Dtmf
        digits = str(digits)
        if not digits.isdigit():
            raise ValueError("keypad input must be digits")
        self.keyed.add(digits)
        call_id = call_id or self._next_id("k")
        return self._run(call_id, Dtmf(digits), "dtmf")

    def button(self, button_id: str, value=None, call_id: Optional[str] = None) -> dict:
        from ..turn import ButtonPress
        call_id = call_id or self._next_id("b")
        return self._run(call_id, ButtonPress(button_id, value), "button")

    # ------------------------------------------------------------ the model's side
    def tool(self, name: str, args: dict, call_id: str) -> dict:
        """A function call from the model. Only `ask_engine(utterance)` exists; anything else is refused."""
        if name != ALLOWED_TOOL:
            self._emit("s2s_tool_refused", call_id=call_id, name=name)
            return {"call_id": call_id, "refused": True, "reply": "", "actions": [], "delivered": False, "duplicate": False}
        self._emit("s2s_tool_call", call_id=call_id, utterance=str(args.get("utterance", "")))
        r = self.utterance(str(args.get("utterance", "")), call_id=call_id)
        self._emit("s2s_tool_response", call_id=call_id, reply=r["reply"], duplicate=r["duplicate"])
        return r

    def cancel(self, call_id: str) -> bool:
        """The customer barged in: the model's call is dropped by the vendor. The turn already ran and is kept."""
        with self._lock:
            r = self.results.get(call_id)
            if r is None:
                return False
            r["delivered"] = False
            self._emit("s2s_call_not_delivered", call_id=call_id, actions=r["actions"])
            return True

    def undelivered(self) -> list:
        return [k for k, v in self.results.items() if not v["delivered"]]
