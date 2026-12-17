"""Core data models for the multi-AI orchestrator."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Complexity = Literal["low", "medium", "high", "critical"]
COMPLEXITIES: tuple[Complexity, ...] = ("low", "medium", "high", "critical")


@dataclass(slots=True)
class ModelProfile:
    id: str
    cli: str
    arg: str
    cost: int  # relative quota burn per task, 1 (cheap) .. 5 (expensive)
    skills: dict[str, float]  # skill -> 0..10
    efforts: bool = True  # CLI accepts an effort level for this model
    prompt_prefix: str = ""
    notes: str = ""
    sources: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Route:
    cli: str
    model: str
    model_id: str
    effort: str
    score: float
    prompt_prefix: str = ""


@dataclass(slots=True)
class TaskNode:
    id: str
    title: str
    skill: str
    complexity: Complexity
    prompt: str
    depends_on: list[str] = field(default_factory=list)
    read_only: bool = False
    writes: list[str] = field(default_factory=lambda: ["."])  # files/folders it may change; "." = anything
    routes: list[Route] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    provider: str = ""


@dataclass(slots=True)
class TaskPlan:
    goal: str
    name: str  # short title for the Rex tabs, e.g. "Design Lab"
    planner: str
    tasks: list[TaskNode] = field(default_factory=list)
    later: str = ""  # the rest of a big goal, left for the next run (Enter continues it)
    check: str = ""  # the project's test command: picks the winner of parallel attempts

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ExecutionResult:
    task_id: str
    cli: str
    model: str
    status: Literal["success", "failed", "dry_run", "skipped"]
    output: str = ""
    error: str = ""
    duration_s: float = 0.0
    command: list[str] = field(default_factory=list)
    review: str = ""  # "", "passed", "fixed after review", "issues left: ...", "not reviewed: ..."
    model_id: str = ""  # the models.json entry that did it (several can share a CLI model)
    tokens: dict = field(default_factory=dict)  # {cli: {input, cached, output}}, retries/review/fix included

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
