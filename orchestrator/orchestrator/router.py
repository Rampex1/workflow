"""Pick (cli, model, effort) per task: best skill fit, cheaper models for easier work, skip spent quota."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .models import Complexity, ModelProfile, Route
from .quota import QuotaStore

# How hard to penalize quota burn, and the minimum skill score allowed, per complexity.
COST_WEIGHT = {"low": 2.0, "medium": 1.0, "high": 0.3, "critical": 0.0}
MIN_SKILL = {"low": 3, "medium": 5, "high": 7, "critical": 8}
GOOD_ENOUGH = {"low": 6, "medium": 8, "high": 10, "critical": 10}  # skill above this earns nothing extra
EFFORT = {"low": "low", "medium": "medium", "high": "high", "critical": "xhigh"}
LOW_QUOTA_PCT = 25.0  # below this, only critical work may use the CLI without penalty


def load_models(path: Path) -> list[ModelProfile]:
    raw = json.loads(path.read_text())
    return [ModelProfile(**{k: v for k, v in m.items() if k in ModelProfile.__slots__}) for m in raw["models"]]


def cli_usable(cli: str) -> bool:
    if not shutil.which(cli):
        return False
    return cli != "gemini" or bool(os.environ.get("GEMINI_API_KEY"))


class TaskRouter:
    def __init__(self, models: list[ModelProfile], quota: QuotaStore, usable=cli_usable) -> None:
        self.models = models
        self.quota = quota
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
            score = min(fit, GOOD_ENOUGH[complexity]) - COST_WEIGHT[complexity] * m.cost
            if left < LOW_QUOTA_PCT and complexity != "critical":
                score -= 3.0
            effort = EFFORT[complexity] if m.efforts else ""
            routes.append(Route(m.cli, m.arg, m.id, effort, round(score, 2), m.prompt_prefix))
        return sorted(routes, key=lambda r: r.score, reverse=True)
