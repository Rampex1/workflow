"""Turn a goal into a DAG of skill-tagged tasks, planned by the cheapest capable model."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .adapters import execute
from .quota import is_rate_limit_error
from .models import COMPLEXITIES, TaskNode, TaskPlan
from .router import TaskRouter

MAX_TASKS = 5  # per plan: a big goal is done a slice at a time, so one prompt can't spend a whole week
MAX_MODE_TASKS = 10  # --max: usage doesn't matter, so a plan may take more of the goal at once
MAX_NOTE = """

## Max mode: quality over usage
The user has no usage limits for this and needs production-quality work. Use up to {max_tasks} tasks, and have
every task run the project's full test suite and build, verify its work end to end the way a user would,
and handle edge cases and errors, not just the happy path."""
FINAL_CHECK_MIN = 3  # normal mode adds a final check to plans with at least this many tasks that change files
FINAL_CHECK = """All the other tasks of this plan are done. Check the result as a whole against the goal below:
build it, run the full test suite, and try it the way the user would. Look for what checking each task on
its own misses: pieces that don't fit together, things the goal asks for that nothing did, regressions.
{fix}
Goal: {goal}"""

PLAN_PROMPT = """You are a planner. Quality comes first: the result must be better than one strong agent doing
the whole goal alone, so split work only where that helps.
- One owner per area: give each independent piece of work (a feature, a module, a document, an asset set) to ONE
  task with everything it needs. An agent that owns a whole feature beats several agents passing notes, so never
  split one feature, or work that shares files or design decisions, across agents. Run tasks side by side only
  when they are truly independent, and use read-only tasks for research that can go in parallel.
- Plan at most {max_tasks} tasks. If the goal needs more, plan only the first and most useful part now and
  describe the rest in "later" (one or two sentences); the user runs it next. Otherwise "later" is "".
- Spec first. If the goal is software work that adds or changes behaviour and nothing in the project specifies it
  yet (no SPEC.md or similar covering it), plan exactly one task now: write SPEC.md for the goal (requirements,
  each design decision with the option chosen and the alternatives, edge cases, acceptance criteria) and
  acceptance tests in the project's test framework that encode the criteria (failing for now). Its "For you"
  lists the decisions the user should confirm. Skill "planning" if available, else "coding"; complexity
  "critical"; writes SPEC.md and the test files. Put the implementation in "later", built on SPEC.md and its
  tests. Skip this for small fixes, non-software goals, or when a spec already covers the goal.
- When a spec exists, every task's prompt names it and its tests as the definition of done.
- Give each task observable acceptance criteria, relevant tests and an explicit failure case. Require the
  agent to report commands run, actual results and any checks it could not perform.
- For related changes, make integration verification depend on every producer. Include tests and shared
  configuration in write sets. Preserve existing user edits. Never assume permission to publish or deploy.
- "check": the command that runs this project's tests (and build, if separate) from its root, as the project
  documents it (README, package.json, pyproject.toml, Makefile), e.g. "uv run pytest -q" or "npm test". It runs
  without a shell, so no pipes, && or cd. "" if the project has none or the goal isn't software.
Each task gets one skill from: {skills}.
Complexity is about how hard the work is, not how big it is. Tag it honestly so cheap models get easy work:
- low: mechanical edits, boilerplate, formatting, simple lookups
- medium: normal feature work, writing, standard research
- high: tricky design, hard bugs, quality-critical creative work (e.g. a video thumbnail)
- critical: only if failure is costly and it needs the very best model
Each prompt must be self-contained: the agent sees only its prompt, the files, and outputs of its depends_on
tasks. Agents share one working directory; tell them which files to write and read.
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
                           "tasks": {"type": "array", "items": task},
                           "later": {"type": "string", "description": "what is left of the goal for a later run"},
                           "check": {"type": "string", "description": "the project's test command, or \"\""}},
            "required": ["name", "tasks", "later", "check"], "additionalProperties": False}


def waves(tasks: list[TaskNode]) -> list[list[str]]:
    """Topological layers; raises on duplicates, unknown deps and cycles."""
    for t in tasks:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", t.id):
            raise ValueError(f"unsafe task id: {t.id!r}")
    ids = {t.id.casefold() for t in tasks}
    if len(ids) != len(tasks):
        raise ValueError("duplicate task ids")
    ids = {t.id for t in tasks}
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


def parse_tasks(raw: str, skills: list[str]) -> tuple[str, list[TaskNode], str]:
    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    payload = json.loads(m.group(0) if m else raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        raise ValueError("expected a tasks array")
    items = payload["tasks"]
    tasks = []
    for it in items:
        if not isinstance(it, dict) or any(not isinstance(it.get(k), str) or not it[k].strip()
                                            for k in ("id", "title", "skill", "complexity", "prompt")):
            raise ValueError("each task needs an id, title, skill, complexity and prompt")
        if not isinstance(it.get("read_only", False), bool):
            raise ValueError("read_only must be boolean")
        for field in ("depends_on", "writes"):
            values = it.get(field, [])
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError(f"{field} must be a list of strings")
        if it["skill"] not in skills or it["complexity"] not in COMPLEXITIES:
            raise ValueError(f"bad skill/complexity in task {it.get('id')}")
        tasks.append(TaskNode(id=str(it["id"]), title=it["title"], skill=it["skill"],
                              complexity=it["complexity"], prompt=it["prompt"],
                              depends_on=[str(d) for d in it.get("depends_on", [])],
                              read_only=bool(it.get("read_only", False)),
                              writes=[] if it.get("read_only") else [str(w) for w in it.get("writes") or ["."]]))
    waves(tasks)
    # an empty list means nothing left to do; "later" is what a big goal leaves for the next run
    return str(payload.get("name") or "Orchestrate")[:30], tasks, str(payload.get("later") or "").strip()


def build_plan(goal: str, router: TaskRouter, workdir: Path, plan_file: Path | None = None,
               planner_complexity: str = "medium", context: str = "", progress=lambda msg: None,
               max_mode: bool = False) -> TaskPlan:
    """progress(msg) hears each step: which model is planning, and why it moved on to the next."""
    skills = router.skills()
    if plan_file:
        raw = plan_file.read_text()
        (name, tasks, later), planner = parse_tasks(raw, skills), f"file:{plan_file}"
    else:
        routes = router.route("planning", planner_complexity)  # type: ignore[arg-type]
        errors = []
        tasks = None
        for r in routes[:3]:
            progress(f"planning with {r.model_id}")
            prompt = PLAN_PROMPT.format(skills=", ".join(skills), goal=goal, context=context, max_tasks=MAX_TASKS)
            if max_mode:
                prompt += MAX_NOTE.format(max_tasks=MAX_MODE_TASKS)
            res = execute("plan", r.cli, r.model, prompt,
                          workdir, effort=r.effort, read_only=True, schema=plan_schema(skills), timeout_s=600)
            if res.status != "success":
                errors.append(f"{r.cli}/{r.model}: {res.error[:300]}")
                limit = is_rate_limit_error(res.error)
                if limit:
                    router.quota.mark_exhausted(r.cli, res.error)
                progress(f"{r.model_id} " + ("hit its limit" if limit else "failed: " + (res.error.strip().splitlines() or ["no reply"])[0][:120]))
                continue
            try:
                (name, tasks, later), planner = parse_tasks(res.output, skills), f"{r.cli}/{r.model}"
                raw = res.output
                break
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                errors.append(f"{r.cli}/{r.model}: unusable plan ({exc})")
                progress(f"{r.model_id} gave an unusable plan")
        if tasks is None:
            raise RuntimeError("No model could plan this goal.\n" + "\n".join(errors or ["no route for 'planning' (all quotas spent?)"]))
    check = final_check(tasks, goal, max_mode)
    if check:
        tasks.append(check)
    for t in tasks:
        t.routes = router.route(t.skill, t.complexity)
    return TaskPlan(goal=goal, name=name, planner=planner, tasks=tasks, later=later, check=plan_check(raw))


def plan_check(raw: str) -> str:
    """The plan's test command: one line, no shell syntax (it runs without a shell), else ''."""
    try:
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        cmd = json.loads(m.group(0) if m else raw).get("check") or ""
    except (ValueError, AttributeError):
        return ""
    cmd = cmd.strip() if isinstance(cmd, str) else ""
    return "" if "\n" in cmd or re.search(r"[|;&<>`$]", cmd) else cmd


def final_check(tasks: list[TaskNode], goal: str, max_mode: bool) -> TaskNode | None:
    """A last task that checks the whole result, since reviews only see one task at a time. Always in max
    mode (and it may fix what it finds); in normal mode only for plans of FINAL_CHECK_MIN+ tasks that change
    files, and read-only. None if the plan already ends in a task that waits on all the others."""
    writers = [t for t in tasks if not t.read_only]
    if not writers or (not max_mode and len(writers) < FINAL_CHECK_MIN):
        return None
    ids = {t.id for t in tasks}
    if any(ids - {t.id} <= set(t.depends_on) for t in tasks if len(tasks) > 1):
        return None
    fix = ("Fix the problems you find (it's your job to leave it working), then list anything you couldn't fix "
           "under \"For you\"." if max_mode else
           "Don't change anything: list each problem, with where it is, under \"For you\".")
    return TaskNode(id="final-check" if "final-check" not in ids else "final-check-2", title="Check the whole result",
                    skill="debugging", complexity="high", prompt=FINAL_CHECK.format(fix=fix, goal=goal),
                    depends_on=sorted(ids), read_only=not max_mode, writes=["."] if max_mode else [])
