"""Pick (cli, model, effort) per task: best skill fit, cheaper models for easier work, skip spent quota."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

from .storage import atomic_json

from .models import Complexity, ModelProfile, Route
from .quota import QuotaStore

# How hard to penalize quota burn, and the minimum skill score allowed, per complexity.
COST_WEIGHT = {"low": 2.0, "medium": 1.0, "high": 0.8, "critical": 0.0}  # high: one astra task took 80% of a Plus 5-hour window
MIN_SKILL = {"low": 3, "medium": 5, "high": 7, "critical": 8}
GOOD_ENOUGH = {"low": 6, "medium": 8, "high": 10, "critical": 10}  # skill above this earns nothing extra
EFFORT = {"low": "low", "medium": "medium", "high": "high", "critical": "xhigh"}
MAX_LEARN_SHARE = 0.5  # --max: the track record comes mostly from easy work cheap models were given, so it only
#                        tips close calls instead of outweighing skill
LOW_QUOTA_PCT = 25.0  # below this, only critical work may use the CLI without penalty
LEARN_MAX = 2.0  # most a model's track record can move its score, either way
LEARN_PRIOR = 5  # results it takes before the track record counts half
# How much each result says about a model's fit for a skill (+ good, - bad)
OUTCOME = {"passed": 1.0, "unreviewed": 0.3, "fixed after review": -0.5, "issues left": -1.0, "failed": -1.0,
           "good": 1.0, "bad": -1.5}  # good/bad: your own rating, which outweighs a reviewer's


class Outcomes:
    """Each model's track record per skill, from finished tasks: {"model_id|skill": {"n": runs, "sum": points}}."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.data: dict[str, dict] = json.loads(path.read_text()) if path and path.exists() else {}

    def record(self, model_id: str, skill: str, outcome: str) -> None:
        with self._lock:
            e = self.data.setdefault(f"{model_id}|{skill}", {"n": 0, "sum": 0.0})
            e["n"] += 1
            e["sum"] = round(e["sum"] + OUTCOME[outcome], 2)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(self.path, self.data)

    def adjust(self, model_id: str, skill: str) -> float:
        """Score nudge from the track record: up to ±LEARN_MAX, small until there are a few results."""
        e = self.data.get(f"{model_id}|{skill}")
        if not e:
            return 0.0
        return round(max(-LEARN_MAX, min(LEARN_MAX, 2 * LEARN_MAX * e["sum"] / (e["n"] + LEARN_PRIOR))), 2)


def load_models(path: Path) -> list[ModelProfile]:
    raw = json.loads(path.read_text())
    return [ModelProfile(**{k: v for k, v in m.items() if k in ModelProfile.__slots__}) for m in raw["models"]]


def cli_usable(cli: str) -> bool:
    if not shutil.which(cli):
        return False
    return cli != "gemini" or bool(os.environ.get("GEMINI_API_KEY"))


class TaskRouter:
    def __init__(self, models: list[ModelProfile], quota: QuotaStore, usable=cli_usable,
                 outcomes: Outcomes | None = None) -> None:
        self.models = models
        self.quota = quota
        self.outcomes = outcomes or Outcomes()
        self.max_mode = False  # --max: every task routed and run like critical work (best model, top effort)
        self.usable = {cli: usable(cli) for cli in {m.cli for m in models}}

    def skills(self) -> list[str]:
        return sorted({s for m in self.models for s in m.skills})

    def route(self, skill: str, complexity: Complexity) -> list[Route]:
        """All viable routes, best first. Empty list = nothing can do it right now."""
        routes = []
        for m in self.models:
            fit = m.skills.get(skill, 0.0)
            left = self.quota.remaining(m.cli)
            if not self.usable[m.cli] or fit < MIN_SKILL[complexity] or left <= 0:
                continue
            w = "critical" if self.max_mode else complexity  # weights and effort; the skill floor stays
            score = (min(fit, GOOD_ENOUGH[w]) - COST_WEIGHT[w] * m.cost
                     + self.outcomes.adjust(m.id, skill) * (MAX_LEARN_SHARE if self.max_mode else 1))
            if left < LOW_QUOTA_PCT and w != "critical":
                score -= 3.0
            effort = EFFORT[w] if m.efforts else ""
            routes.append(Route(m.cli, m.arg, m.id, effort, round(score, 2), m.prompt_prefix))
        return sorted(routes, key=lambda r: r.score, reverse=True)
