"""The S2S-2 spend cap, enforced in code (decision S2S-D12): 3 USD for the speak test, the paid replays and the owner's browser
calls together, kept in `runs/s2s/budget.json` so a restart keeps the total, apart from S2S-1's spend.

`SpendGuard` wraps `Budget` for one running call: `begin` refuses when the cap could be passed, `update` is called every second
or so with the cost so far (priced as in S2S-1: the larger of the token and the audio-minute estimate), writes it to disk every
few seconds, and says `near` or `stop` so the backend can tell the caller and hang up.
"""

from __future__ import annotations

import os
import time
from typing import Callable, Optional

from .budget import Budget, BudgetExceeded, trial_cost

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "runs", "s2s", "budget.json")
STOP_FRACTION = 0.97


class SpendGuard:
    def __init__(self, budget: Budget, prices: dict, near_fraction: float = 0.85, persist_every_s: float = 5.0,
                 clock: Callable = time.monotonic):
        self.budget, self.prices, self.near, self.persist_every, self.clock = budget, prices, near_fraction, persist_every_s, clock
        self._last_write: dict = {}

    @classmethod
    def open(cls, prices: dict, cap_usd: float, near_fraction: float = 0.85, path: Optional[str] = None) -> "SpendGuard":
        return cls(Budget(path or DEFAULT_PATH, cap_usd), prices, near_fraction)

    def begin(self, call_id: str) -> None:
        self.budget.reserve(call_id)                # raises BudgetExceeded before the call starts
        self._last_write[call_id] = self.clock()

    def cost(self, usage: Optional[dict], audio_in_s: float, audio_out_s: float) -> float:
        return trial_cost(usage, audio_in_s, audio_out_s, self.prices)

    def update(self, call_id: str, usage: Optional[dict], audio_in_s: float, audio_out_s: float) -> str:
        """'ok', 'near' (tell the caller and end the call) or 'stop' (end at once)."""
        cost = self.cost(usage, audio_in_s, audio_out_s)
        t = self.budget.data["trials"][call_id]
        others = self.budget.spent() - t["cost"] - t.get("prior", 0.0)
        total = others + t.get("prior", 0.0) + cost
        if self.clock() - self._last_write.get(call_id, 0) >= self.persist_every:
            self.budget.touch(call_id, cost)
            self._last_write[call_id] = self.clock()
        if total >= STOP_FRACTION * self.budget.cap:
            return "stop"
        if total >= self.near * self.budget.cap:
            return "near"
        return "ok"

    def finish(self, call_id: str, usage: Optional[dict], audio_in_s: float, audio_out_s: float, error: bool = False) -> float:
        cost = self.cost(usage, audio_in_s, audio_out_s)
        self.budget.finish(call_id, cost, error=error)
        return cost

    def spent(self) -> float:
        return self.budget.spent()
