"""Spend cap enforced in code (decision S2S-D10), kept on disk so a restart keeps the total.

Every trial is `reserve`d before it starts (at the projected cost) and `finish`ed with its measured cost. A trial that
was started and never finished (a crash, a stop) keeps counting at its reservation and is run again, so the total
can only be too high, never too low. A finished trial is never run again.
"""

from __future__ import annotations

import json
import os
from typing import Optional


class BudgetExceeded(Exception):
    pass


def trial_cost(usage: Optional[dict], audio_in_s: float, audio_out_s: float, prices: dict) -> float:
    """The larger of two estimates, so the figure errs high: tokens (every prompt token priced as audio input)
    and audio minutes. `usage` is {"prompt": int, "response": int} from the response's usage metadata."""
    by_minutes = audio_in_s / 60 * prices["audio_in_usd_per_min"] + audio_out_s / 60 * prices["audio_out_usd_per_min"]
    by_tokens = 0.0
    if usage:
        by_tokens = ((usage.get("prompt") or 0) * prices["audio_in_usd_per_mtok"]
                     + (usage.get("response") or 0) * prices["audio_out_usd_per_mtok"]) / 1e6
    return max(by_minutes, by_tokens)


class Budget:
    def __init__(self, path: str, cap_usd: float, default_estimate_usd: float = 0.05, safety: float = 1.5):
        self.path, self.cap, self.default, self.safety = path, float(cap_usd), default_estimate_usd, safety
        self.data = {"cap_usd": self.cap, "trials": {}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
            self.data["cap_usd"] = self.cap  # the cap of this run, never a larger one stored earlier

    # ------------------------------------------------------------ queries
    def done_ids(self) -> set:
        return {k for k, v in self.data["trials"].items() if v["status"] == "done"}

    def spent(self) -> float:
        return sum(v["cost"] for v in self.data["trials"].values())

    def estimate(self) -> float:
        """Projected cost of the next trial: the largest finished trial times a margin, never below the default."""
        done = [v["cost"] for v in self.data["trials"].values() if v["status"] == "done"]
        return max(self.default, self.safety * max(done)) if done else self.default

    # ------------------------------------------------------------ changes
    def reserve(self, trial_id: str) -> float:
        """Refuse before the trial starts if it could take the total past the cap."""
        est = self.estimate()
        if self.spent() - self._pending(trial_id) + est > self.cap:
            raise BudgetExceeded(f"next trial may cost {est:.4f} USD; spent {self.spent():.4f} of {self.cap:.2f} USD")
        self.data["trials"][trial_id] = {"status": "started", "cost": est}
        self._save()
        return est

    def finish(self, trial_id: str, cost: float) -> None:
        self.data["trials"][trial_id] = {"status": "done", "cost": float(cost)}
        self._save()

    def _pending(self, trial_id: str) -> float:
        t = self.data["trials"].get(trial_id)
        return t["cost"] if t and t["status"] == "started" else 0.0

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
