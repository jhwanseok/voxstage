"""Spend cap enforced in code (decision S2S-D10), kept on disk so a restart keeps the total.

Every trial is `reserve`d before it starts (at the projected cost) and `finish`ed with its measured cost. A trial that
was started and never finished (a crash) keeps counting at its reservation, and a trial that ended in an API error keeps
counting at what it cost; both run again when the run is resumed, and the new attempt is added to the old one, so the
total can only be too high, never too low. A trial that finished without an error is never run again.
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
    """trials[id] = {"status": started | done | error, "cost": this attempt, "prior": earlier attempts of the same trial}.
    `done` is the only status that is never run again; `started` (a crash) and `error` (an API failure) run again when the
    owner resumes, and what they cost earlier stays in the total."""

    def __init__(self, path: str, cap_usd: float, default_estimate_usd: float = 0.05, safety: float = 1.5,
                 carried_usd: Optional[float] = None, carried_from: str = ""):
        self.path, self.cap, self.default, self.safety = path, float(cap_usd), default_estimate_usd, safety
        self.data = {"cap_usd": self.cap, "trials": {}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
            self.data["cap_usd"] = self.cap  # the cap of this run, never a larger one stored earlier
        # Money spent in an earlier run directory counts against this cap too (a fresh directory is not a fresh budget).
        # It is stored, so a resume needs no flag; a larger figure given later replaces a smaller stored one, never the reverse.
        if carried_usd is not None and carried_usd > self.data.get("carried_usd", 0.0):
            self.data["carried_usd"] = float(carried_usd)
            self.data["carried_from"] = carried_from
            self._save()

    # ------------------------------------------------------------ queries
    def done_ids(self) -> set:
        return {k for k, v in self.data["trials"].items() if v["status"] == "done"}

    def spent(self) -> float:
        return self.data.get("carried_usd", 0.0) + sum(v["cost"] + v.get("prior", 0.0) for v in self.data["trials"].values())

    def run_spent(self) -> float:
        """What this run directory itself spent, without the carried amount."""
        return self.spent() - self.data.get("carried_usd", 0.0)

    @classmethod
    def spent_in(cls, path: str) -> float:
        """The total of another run directory's budget file (0 if it does not exist)."""
        return cls(path, 1e9).spent() if os.path.exists(path) else 0.0

    def estimate(self) -> float:
        """Projected cost of the next trial: the largest finished attempt times a margin, never below the default."""
        done = [v["cost"] for v in self.data["trials"].values() if v["status"] in ("done", "error")]
        return max(self.default, self.safety * max(done)) if done else self.default

    # ------------------------------------------------------------ changes
    def reserve(self, trial_id: str) -> float:
        """Refuse before the trial starts if it could take the total past the cap. An earlier attempt of the same trial
        stays counted (as `prior`)."""
        est = self.estimate()
        if self.spent() + est > self.cap:
            raise BudgetExceeded(f"next trial may cost {est:.4f} USD; spent {self.spent():.4f} of {self.cap:.2f} USD")
        old = self.data["trials"].get(trial_id)
        prior = (old["cost"] + old.get("prior", 0.0)) if old else 0.0
        self.data["trials"][trial_id] = {"status": "started", "cost": est, "prior": prior, "reserved": est}
        self._save()
        return est

    def finish(self, trial_id: str, cost: float, error: bool = False) -> None:
        t = self.data["trials"][trial_id]
        self.data["trials"][trial_id] = {"status": "error" if error else "done", "cost": float(cost),
                                         "prior": t.get("prior", 0.0)}
        self._save()

    def touch(self, trial_id: str, cost: float) -> None:
        """Write the running cost of a call that has not finished (a long browser call), so a crash does not lose it.
        Never below the reservation: the figure only errs high until `finish` sets the measured cost."""
        t = self.data["trials"][trial_id]
        t["cost"] = max(float(cost), t.get("reserved", 0.0))
        self._save()

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
