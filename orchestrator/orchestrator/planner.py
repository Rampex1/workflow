"""Turn a goal into a DAG of skill-tagged tasks, planned by the cheapest capable model."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .adapters import execute
from .quota import is_rate_limit_error
from .models import COMPLEXITIES, TaskNode, TaskPlan
from .router import TaskRouter

PLAN_PROMPT = """You are a planner. Split the goal into the FEWEST tasks that can run on separate AI agents.
Each task gets one skill from: {skills}.
Tag complexity honestly so cheap models get easy work:
- low: mechanical edits, boilerplate, formatting, simple lookups
- medium: normal feature work, writing, standard research
- high: tricky design, hard bugs, quality-critical creative work (e.g. a video thumbnail)
- critical: only if failure is costly and it needs the very best model
Each prompt must be self-contained: the agent sees only its prompt plus outputs of its depends_on tasks.
Agents share one working directory; tell them which files to write and read.
Mark read_only true for tasks that must not change files (research, review).
List in "writes" every file or folder each task will create or change (e.g. "SCRIPT.md", "assets/"), so
tasks that touch the same files never run at the same time. Use ["."] only if you truly can't tell;
read-only tasks write [].

Goal: {goal}
{context}"""


def plan_schema(skills: list[str]) -> dict:
    task = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "title": {"type": "string"},
            "skill": {"type": "string", "enum": skills},
            "complexity": {"type": "string", "enum": list(COMPLEXITIES)},
            "prompt": {"type": "string"},
            "depends_on": {"type": "array", "items": {"type": "string"}},
            "read_only": {"type": "boolean"},
            "writes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["id", "title", "skill", "complexity", "prompt", "depends_on", "read_only", "writes"],
        "additionalProperties": False,
    }
    return {"type": "object",
            "properties": {"name": {"type": "string", "description": "2-3 word title for this job"},
                           "tasks": {"type": "array", "items": task}},
            "required": ["name", "tasks"], "additionalProperties": False}


def waves(tasks: list[TaskNode]) -> list[list[str]]:
    """Topological layers; raises on duplicates, unknown deps and cycles."""
    ids = {t.id for t in tasks}
    if len(ids) != len(tasks):
        raise ValueError("duplicate task ids")
    # "1/rules" = task rules of run 1, already going in this session: the runner waits on it, not the plan
    remaining = {t.id: {d for d in t.depends_on if "/" not in d} for t in tasks}
    for tid, deps in remaining.items():
        if deps - ids:
            raise ValueError(f"{tid} depends on unknown {sorted(deps - ids)}")
    out = []
    while remaining:
        ready = sorted(t for t, d in remaining.items() if not d)
        if not ready:
            raise ValueError(f"cycle among {sorted(remaining)}")
        out.append(ready)
        for t in ready:
            del remaining[t]
        for d in remaining.values():
            d.difference_update(ready)
    return out


def parse_tasks(raw: str, skills: list[str]) -> tuple[str, list[TaskNode]]:
    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    payload = json.loads(m.group(0) if m else raw)
    items = payload["tasks"]
    tasks = []
    for it in items:
        if it["skill"] not in skills or it["complexity"] not in COMPLEXITIES:
            raise ValueError(f"bad skill/complexity in task {it.get('id')}")
        tasks.append(TaskNode(id=str(it["id"]), title=it["title"], skill=it["skill"],
                              complexity=it["complexity"], prompt=it["prompt"],
                              depends_on=[str(d) for d in it.get("depends_on", [])],
                              read_only=bool(it.get("read_only", False)),
                              writes=[] if it.get("read_only") else [str(w) for w in it.get("writes") or ["."]]))
    waves(tasks)
    return str(payload.get("name") or "Orchestrate")[:30], tasks  # an empty list means nothing left to do


def build_plan(goal: str, router: TaskRouter, workdir: Path, plan_file: Path | None = None,
               planner_complexity: str = "medium", context: str = "", progress=lambda msg: None) -> TaskPlan:
    """progress(msg) hears each step: which model is planning, and why it moved on to the next."""
    skills = router.skills()
    if plan_file:
        (name, tasks), planner = parse_tasks(plan_file.read_text(), skills), f"file:{plan_file}"
    else:
        routes = router.route("planning", planner_complexity)  # type: ignore[arg-type]
        errors = []
        tasks = None
        for r in routes[:3]:
            progress(f"planning with {r.model_id}")
            res = execute("plan", r.cli, r.model, PLAN_PROMPT.format(skills=", ".join(skills), goal=goal, context=context),
                          workdir, effort=r.effort, read_only=True, schema=plan_schema(skills), timeout_s=600)
            if res.status != "success":
                errors.append(f"{r.cli}/{r.model}: {res.error[:300]}")
                limit = is_rate_limit_error(res.error)
                if limit:
                    router.quota.mark_exhausted(r.cli, res.error)
                progress(f"{r.model_id} " + ("hit its limit" if limit else "failed: " + (res.error.strip().splitlines() or ["no reply"])[0][:120]))
                continue
            try:
                (name, tasks), planner = parse_tasks(res.output, skills), f"{r.cli}/{r.model}"
                break
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                errors.append(f"{r.cli}/{r.model}: unusable plan ({exc})")
                progress(f"{r.model_id} gave an unusable plan")
        if tasks is None:
            raise RuntimeError("No model could plan this goal.\n" + "\n".join(errors or ["no route for 'planning' (all quotas spent?)"]))
    for t in tasks:
        t.routes = router.route(t.skill, t.complexity)
    return TaskPlan(goal=goal, name=name, planner=planner, tasks=tasks)
