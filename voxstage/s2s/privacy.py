"""What may be written down about a call. Keypad digits (account last four, PIN, birth date, phone number) are never stored:
not in the event log, not in the transcript, not in the recording (the page makes its key tones itself, they never enter the
microphone path). Only the number of keys is kept.

`CallLog` is the `EventLog` of one call: every event passes through `scrub` before it is written to `events.jsonl`.
"""

from __future__ import annotations

import os
import re
from typing import Any, Optional

import yaml

from ..events import EventLog

# Slot names that hold keypad-only values, plus the account digits the identity check asks for.
ALWAYS_SENSITIVE = {"pin", "account_last4", "birth_date", "phone_number"}
MASK = "***"


def sensitive_names(domains_dir: str, domain: str = "bank") -> set:
    names = set(ALWAYS_SENSITIVE)
    path = os.path.join(domains_dir, domain, "sensitive_slots.yaml")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            names |= set((yaml.safe_load(f) or {}).get("sensitive_slots", []))
    return names


def scrub(obj: Any, names: set, keyed: set) -> Any:
    """A copy of `obj` with the values of sensitive keys masked, a keypad input reduced to its key count, and any string that
    contains a digit string keyed in this call masked. Strings the caller said aloud are not touched (they are the caller's voice)."""
    if isinstance(obj, dict):
        out = {}
        if obj.get("kind") == "dtmf" and "digits" in obj:
            out = {k: scrub(v, names, keyed) for k, v in obj.items() if k != "digits"}
            out["keys"] = len(str(obj["digits"]))
            return out
        for k, v in obj.items():
            out[k] = MASK if (k in names and v not in (None, "")) else scrub(v, names, keyed)
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub(v, names, keyed) for v in obj]
    if isinstance(obj, str) and keyed:
        for d in keyed:
            if d and d in obj:
                obj = obj.replace(d, MASK)
    return obj


class CallLog(EventLog):
    """`EventLog` that scrubs before it stores or writes, and tells a listener (the recorder's timeline) about each event."""

    def __init__(self, path: Optional[str], names: set, keyed: set, listener=None):
        super().__init__(path)
        self.names, self.keyed, self.listener = names, keyed, listener

    def emit(self, session_id: str, turn: int, etype: str, *, warmup: bool = False, t: Optional[float] = None, **data) -> dict:
        ev = super().emit(session_id, turn, etype, warmup=warmup, t=t, **scrub(data, self.names, self.keyed))
        if self.listener:
            self.listener(ev)
        return ev


def leaks(text: str, keyed: set) -> list:
    """Keyed digit strings found in a text that is about to go to the model."""
    return [d for d in keyed if d and d in text]
