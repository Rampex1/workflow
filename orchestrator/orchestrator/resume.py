"""Project context for the planner: the last run's progress plus the repo's recent history."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

REPORT_CHARS = 600  # per task; the planner can open the full report file if it needs more

NEXT_WORK_GOAL = ("Find the next most valuable work in this repository (README, TODO/FIXME notes, "
                  "docs, recent commits, half-finished features) and do it.")


def _git(workdir: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=workdir, capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def _git_summary(workdir: Path) -> str:
    if not _git(workdir, "rev-parse", "--git-dir"):
        return "(not a git repository)"
    return (f"## git status\n{_git(workdir, 'status', '--short') or '(clean)'}\n\n"
            f"## Recent commits\n{_git(workdir, 'log', '--oneline', '-15') or '(none)'}")


def last_run(workdir: Path) -> Path | None:
    runs = sorted(p.parent for p in (workdir / ".orchestrate").glob("*/plan.json"))
    return runs[-1] if runs else None


def task_status(run_dir: Path) -> dict[str, tuple[str, str]]:
    """task id -> (status, report or error). A report file on disk wins: the agent may have finished
    after the orchestrator was closed."""
    plan = json.loads((run_dir / "plan.json").read_text())
    saved = json.loads((run_dir / "results.json").read_text()) if (run_dir / "results.json").exists() else {}
    out = {}
    for t in plan["tasks"]:
        report = run_dir / f"{t['id']}.md"
        res = saved.get(t["id"], {})
        if res.get("status") == "success" or (report.exists() and report.stat().st_size and not res):
            out[t["id"]] = ("done", report.read_text() if report.exists() else res.get("output", ""))
        elif res:
            out[t["id"]] = (res["status"], res.get("error", ""))
        else:
            out[t["id"]] = ("not finished", "the run was closed before this task finished")
    return out


def _task_lines(run: Path) -> tuple[dict, str]:
    plan = json.loads((run / "plan.json").read_text())
    titles = {t["id"]: t["title"] for t in plan["tasks"]}
    lines = []
    for tid, (status, text) in task_status(run).items():
        body = text.strip()[:REPORT_CHARS] + (" ..." if len(text.strip()) > REPORT_CHARS else "")
        lines.append(f"- {tid} ({titles[tid]}): {status}\n  {body}")
    return plan, "\n".join(lines)


def resume_context(workdir: Path) -> tuple[str, str]:
    """No goal given: (goal, context) to finish the last run, or to find the next work in the repo."""
    run = last_run(workdir)
    if run is None:
        return NEXT_WORK_GOAL, f"This is a fresh start in {workdir}. Read the repository to decide what to do.\n\n{_git_summary(workdir)}"
    plan, lines = _task_lines(run)
    return plan["goal"], f"""This continues an earlier run ({run.name}). Plan ONLY the work that is still left.
The status below may be out of date (the user may have changed things by hand): check the repository
before trusting it. Full reports are in {run}/<task id>.md. If everything is done, return an empty task list.

## Earlier tasks
{lines}
{f"{chr(10)}## Left for later last time{chr(10)}{plan['later']}{chr(10)}" if plan.get('later') else ""}
{_git_summary(workdir)}"""


def follow_up_context(workdir: Path) -> str:
    """A new goal: show earlier work so follow-ups like "make the cards bigger" make sense."""
    run = last_run(workdir)
    if run is None:
        return _git_summary(workdir)
    plan, lines = _task_lines(run)
    return f"""The goal may be a follow-up to earlier work in this project. Use the earlier work to understand
references like "the cards" or "make it bigger", but plan only what the goal asks for.
Full reports are in {run}/<task id>.md.

## Earlier goal: {plan['goal']}
{lines}

{_git_summary(workdir)}"""


def banner(workdir: Path) -> tuple[str, str, str]:
    """(last run in one short line, what's next or '', what Enter does): never the whole goal, which can
    be pages long."""
    run = last_run(workdir)
    if run is None:
        return "No runs here yet.", "", "finds the next work in the repo"
    plan = json.loads((run / "plan.json").read_text())
    status = task_status(run)
    done = sum(s == "done" for s, _ in status.values())
    name = textwrap.shorten(plan.get("name") or plan["goal"], 60, placeholder="…")
    last = f"Last run: {name} · {done}/{len(status)} tasks done"
    if done < len(status):
        return last, "", "finishes it"
    if plan.get("later"):
        return last, f"Next: {textwrap.shorten(plan['later'], 72, placeholder='…')}", "does that"
    return last, "", "finds the next work in the repo"
