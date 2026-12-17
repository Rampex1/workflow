"""Run a TaskPlan.

- A task starts once its dependencies finish and no running task writes to the same files.
- Each task falls back across routes when a model fails or hits its limit.
- Finished work is checked by a reviewer from another vendor; on a fail, the agent gets one fix attempt.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import tokens, tries
from .storage import atomic_json
from .adapters import execute
from .models import ExecutionResult, Route, TaskNode, TaskPlan
from .panes import CANCELLED, LIMIT_STOP, RexPanes
from .planner import waves
from .quota import REFRESH_EVERY_S, QuotaStore, is_rate_limit_error

CONTEXT_CHARS = 1500  # per upstream task; the full report stays on disk for agents that need it
TRIES = 2  # vendors that each attempt a hard task when there's a test command to judge them
FIX_ROUNDS = 1  # after a failed review: one fix attempt, then a second review
MAX_FIX_ROUNDS = 3  # --max: keep fixing and re-reviewing up to this many times

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "problems": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["verdict", "problems", "summary"],
    "additionalProperties": False,
}

REVIEW_PROMPT = """You are reviewing work another AI agent just finished. Do not change any files.

## The task it was given
{task}

## Its report
{report}

Check the actual files in the working directory ({files}); don't trust the report. Fail the work only for
problems that matter: requirements missed, broken or wrong output, bugs, content that doesn't do what the
task asked. Not for style or taste. Each problem should say what is wrong and where, so it can be fixed.
Return verdict "pass" if the work is acceptable as it is."""

PARTWAY_NOTE = """

Another agent started this task and was stopped partway because its tool hit its usage limit. Its changes are
already in the files: check what it did and carry on from there rather than starting over."""

FAIL_NOTE = """

If you could not do this task (a tool errored, something is missing), begin your report or reply with
"FAILED:" and the reason, so the orchestrator can hand it to another model.
End your report or reply with a section headed "## For you": what the user has to check, try or decide by
hand before the next step, as a short numbered list, or "Nothing." if there is nothing."""

FIX_NOTE = """

## A reviewer checked an earlier attempt at this task and found problems
{problems}

The earlier attempt's files are already in place. Fix these problems; change only what's needed."""


def _context(node: TaskNode, results: dict[str, ExecutionResult], run_dir: Path, external: dict) -> str:
    blocks = []
    for dep in node.depends_on:
        out = (external[dep] if "/" in dep else results[dep]).output.strip()
        if len(out) > CONTEXT_CHARS:
            where = "its run's .orchestrate folder" if "/" in dep else run_dir / (dep + ".md")
            out = out[:CONTEXT_CHARS] + f"\n...[truncated; full report in {where}]"
        blocks.append(f"### Report from `{dep}`\n{out}")
    return "\n\n## Context from earlier tasks\n" + "\n\n".join(blocks) if blocks else ""


def _norm(path: str) -> str:
    p = os.path.normpath(path.strip()).casefold()
    if p.startswith(("/", "~", "../")) or p == ".." or any(x in p for x in "*?["):
        return ""  # conservative claim for patterns and paths outside the project
    while p.startswith("./"):
        p = p[2:]
    return "" if p in ("", ".", "*") else p.rstrip("/")


def overlaps(a: list[str], b: list[str]) -> bool:
    """Do two write sets touch the same files? "." (or "") means the whole project."""
    for x in map(_norm, a):
        for y in map(_norm, b):
            if not x or not y or x == y or x.startswith(y + "/") or y.startswith(x + "/"):
                return True
    return False


class Claims:
    """Files that running tasks are writing, shared by every run in this process, so two goals
    started side by side never have agents changing the same files at once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.held: dict[object, list[str]] = {}

    def take(self, key, writes: list[str]) -> bool:
        with self._lock:
            if any(overlaps(writes, w) for w in self.held.values()):
                return False
            self.held[key] = writes
            return True

    def release(self, key) -> None:
        with self._lock:
            self.held.pop(key, None)


def _files_note(node: TaskNode) -> str:
    if node.read_only or not node.writes or "" in map(_norm, node.writes):
        return ""
    return ("\n\nFiles you own in this task: " + ", ".join(node.writes) + ". Other agents may be working on "
            "other files at the same time, so change only these. If you must change another file, say so in your report.")


class _Run:
    def __init__(self, quota, workdir, run_dir, dry_run, timeout_s, panes, ui, router, review_mode, stop, external):
        self.stop, self.external = stop, external
        self.quota, self.workdir, self.run_dir = quota, workdir, run_dir
        self.dry_run, self.timeout_s, self.panes, self.ui = dry_run, timeout_s, panes, ui
        self.router, self.review_mode = router, review_mode
        self.check = ""  # the project's test command: when set, hard tasks get parallel attempts it judges

    def over_limit(self, cli: str) -> str | None:
        """Why `cli` must stop now (it crossed its stop limit), checked live at most every REFRESH_EVERY_S."""
        self.quota.refresh_live(REFRESH_EVERY_S)
        left, why, _ = self.quota.status(cli)
        return (why or "out of quota") if left <= 0 else None

    def attempt(self, node: TaskNode, routes: list[Route], prompt: str, workdir: Path | None = None,
                report: Path | None = None) -> ExecutionResult:
        """Try routes in order until one succeeds, in the project (or `workdir`, a copy of it)."""
        workdir, report = workdir or self.workdir, report or self.run_dir / f"{node.id}.md"
        errors, used = [], {}
        for r in routes:
            if self.stop.is_set():
                return ExecutionResult(node.id, "none", "none", "failed", error=CANCELLED, tokens=used)
            if not self.dry_run and self.quota.remaining(r.cli) <= 0:
                continue  # at its stop limit (or out): leave the rest for the user
            self.ui.started(node.id, r)
            tag, since = tokens.new_tag(), time.time()
            full = r.prompt_prefix + prompt + tokens.tag_line(tag)
            if self.panes and not self.dry_run:
                res = self.panes.execute(node.id, r.cli, r.model, r.effort, full, node.read_only,
                                         report, self.timeout_s,
                                         on_wait=lambda reason, block=None: self.ui.waiting(node.id, reason, block),
                                         over_limit=lambda: self.over_limit(r.cli), workdir=workdir)
            else:
                res = execute(node.id, r.cli, r.model, full, workdir, effort=r.effort,
                              read_only=node.read_only, timeout_s=self.timeout_s, dry_run=self.dry_run, stop=self.stop,
                              over_limit=None if self.dry_run else lambda: self.over_limit(r.cli))
                if res.status == "success":
                    report.write_text(res.output)
            spent = None if self.dry_run else tokens.read(r.cli, tag, since)
            if spent:
                used = tokens.add(used, {r.cli: spent})
            res.model_id, res.tokens = r.model_id, used
            first = res.output.lstrip().splitlines()[0] if res.output.strip() else ""
            if res.status == "success" and first.upper().startswith("FAILED"):
                res.status, res.error = "failed", first
            if res.status == "success" and not res.output.strip():
                res.status, res.error = "failed", "agent returned an empty report"
            if res.status != "failed":
                return res
            if res.error.startswith(LIMIT_STOP):  # the next model finds its half-done changes in the files
                prompt += PARTWAY_NOTE
            if (self.router and not res.error.startswith((CANCELLED, LIMIT_STOP))
                    and not is_rate_limit_error(res.error)):
                self.router.outcomes.record(r.model_id, node.skill, "failed")
            errors.append(f"{r.cli}/{r.model}: {res.error[:300]}")
            self.ui.note(f"{node.id} failed on {r.cli}/{r.model}: {res.error.splitlines()[0][:120] if res.error else ''}")
            if res.error.startswith(CANCELLED):
                return res
            if is_rate_limit_error(res.error) and not res.error.startswith(LIMIT_STOP):  # a real limit, not ours
                self.quota.mark_exhausted(r.cli, res.error)
        return ExecutionResult(node.id, "none", "none", "failed", tokens=used,
                               error="\n".join(errors) or "no route available (quota spent or no capable model)")

    def wants_tries(self, node: TaskNode) -> bool:
        """Hard work that changes files, in a git project with a test command: worth two vendors' attempts."""
        hard = node.complexity in ("high", "critical") or getattr(self.router, "max_mode", False)
        return bool(self.check and hard and not node.read_only and not self.dry_run and self.router
                    and len({r.cli for r in node.routes}) >= TRIES and tries.is_repo(self.workdir))

    def tries(self, node: TaskNode, prompt: str) -> ExecutionResult | None:
        """The best route of each of TRIES vendors does the task in its own git worktree of the project as it is
        now; the first, in route order, whose copy passes the check wins, and its changes are applied here.
        None if it couldn't be set up, or nothing came back (the caller then runs the task normally)."""
        picks = []
        for r in node.routes:
            if r.cli not in {p.cli for p in picks} and self.quota.remaining(r.cli) > 0:
                picks.append(r)
        picks = picks[:TRIES]
        if len(picks) < TRIES:
            return None
        try:
            snap = tries.snapshot(self.workdir)
        except (OSError, subprocess.CalledProcessError):
            return None
        done: dict[str, tuple] = {}

        def one(r: Route) -> None:
            copy = self.run_dir / "tries" / f"{node.id}-{r.cli}"
            try:
                tries.open_copy(self.workdir, snap, copy)
                res = self.attempt(node, [r], prompt, workdir=copy, report=self.run_dir / f"{node.id}.{r.cli}.md")
                passed, log = tries.check(self.check, copy, self.timeout_s) if res.status == "success" else (False, "")
                diff = tries.changes(copy, snap) if res.status == "success" else ""
                (self.run_dir / f"{node.id}.{r.cli}.diff").write_text(diff)
                done[r.cli] = (res, passed, log, diff)
            except (OSError, subprocess.CalledProcessError) as exc:
                self.ui.note(f"{node.id}: {r.cli}'s attempt couldn't run in its copy ({str(exc)[:120]})")
            finally:
                tries.close_copy(self.workdir, copy)

        self.ui.note(f"{node.id}: {' and '.join(r.model_id for r in picks)} each try it; `{self.check}` picks")
        threads = [threading.Thread(target=one, args=(r,), daemon=True) for r in picks]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ok = [r.cli for r in picks if r.cli in done and done[r.cli][0].status == "success"]
        if not ok:
            return next((done[r.cli][0] for r in picks if r.cli in done), None)
        winner = next((c for c in ok if done[c][1]), ok[0])
        res, passed, log, diff = done[winner]
        for c in ok:
            if c != winner and passed and not done[c][1] and self.router:  # it failed where the winner passed
                self.router.outcomes.record(done[c][0].model_id, node.skill, "issues left")
        try:
            tries.apply(self.workdir, diff)
        except subprocess.CalledProcessError as exc:
            self.ui.note(f"{node.id}: couldn't apply {winner}'s changes ({exc.stderr.strip()[:120]}); running it here")
            return None
        for c, (other, *_ ) in done.items():
            if c != winner:
                res.tokens = tokens.add(res.tokens, other.tokens)
        (self.run_dir / f"{node.id}.md").write_text(res.output)
        verdict = "passed the check" if passed else f"(neither passed `{self.check}`: {log.splitlines()[-1][:100] if log else ''})"
        self.ui.note(f"{node.id}: using {winner}'s attempt {verdict}")
        if not passed:
            res.output += f"\n\nThe project's check `{self.check}` still fails:\n{log[-1500:]}"
        return res

    def wants_review(self, node: TaskNode, res: ExecutionResult) -> bool:
        if self.router is None or self.dry_run or res.status != "success" or node.read_only:
            return False
        return self.review_mode in ("all", "strict") or (self.review_mode == "auto" and node.complexity != "low")

    def review(self, node: TaskNode, res: ExecutionResult, round_: int) -> dict | None:
        """Ask a reviewer at least as strong as the writer: another vendor's if one is, else a fresh session of a
        strong enough model (even the writer's own). A weaker reviewer makes good work worse: Codex reviewing
        Claude's code took it from 91% to 83% correct (arXiv 2607.21656). None = nobody could review."""
        ranked = self.router.route("review", node.complexity)
        skill = {m.id: m.skills for m in getattr(self.router, "models", [])}
        need = skill.get(res.model_id, {}).get(node.skill, 0.0)
        strong = [r for r in ranked if skill.get(r.model_id, {}).get("review", 0.0) >= need]
        routes = ([r for r in strong if r.cli != res.cli] or strong
                  or [r for r in ranked if r.cli != res.cli] or [r for r in ranked if r.model != res.model])
        prompt = REVIEW_PROMPT.format(task=node.prompt, report=res.output.strip()[:4000],
                                      files=", ".join(node.writes) if node.writes != ["."] else "anything it changed")
        for r in routes[:2]:
            if self.stop.is_set():
                break
            if self.quota.remaining(r.cli) <= 0:
                continue
            self.ui.reviewing(node.id, r)
            tag, since = tokens.new_tag(), time.time()
            out = execute(f"{node.id}-review", r.cli, r.model, prompt + tokens.tag_line(tag), self.workdir,
                          effort=r.effort, read_only=True, schema=REVIEW_SCHEMA, timeout_s=min(self.timeout_s, 900),
                          stop=self.stop, over_limit=lambda: self.over_limit(r.cli))
            spent = tokens.read(r.cli, tag, since)
            if spent:
                res.tokens = tokens.add(res.tokens, {r.cli: spent})
            if out.status != "success":
                if is_rate_limit_error(out.error):
                    self.quota.mark_exhausted(r.cli, out.error)
                continue
            try:
                verdict = json.loads(re.search(r"\{.*\}", out.output, re.DOTALL).group(0))
            except (AttributeError, json.JSONDecodeError):
                continue
            problems = verdict.get("problems")
            if (verdict.get("verdict") not in ("pass", "fail") or not isinstance(problems, list)
                    or not all(isinstance(p, str) and p.strip() for p in problems)
                    or (verdict["verdict"] == "pass") != (len(problems) == 0)):
                continue
            verdict["reviewer"] = f"{r.cli}/{r.model}"
            atomic_json(self.run_dir / f"{node.id}.review{round_}.json", verdict)
            return verdict
        return None

    def run_node(self, node: TaskNode, results: dict[str, ExecutionResult]) -> ExecutionResult:
        res = self._run_node(node, results)
        if self.router and res.status == "success" and res.model_id:
            outcome = ("passed" if res.review == "passed" else "fixed after review" if res.review == "fixed after review"
                       else "issues left" if res.review.startswith("issues") else "unreviewed")
            self.router.outcomes.record(res.model_id, node.skill, outcome)
        if res.status == "success" and (res.review.startswith("issues") or
                (self.review_mode in ("all", "strict") and res.review.startswith("not reviewed"))):
            res.status, res.error = "failed", res.review
        return res

    def _run_node(self, node: TaskNode, results: dict[str, ExecutionResult]) -> ExecutionResult:
        if not self.dry_run:
            self.quota.refresh_live(REFRESH_EVERY_S)  # a tool may have crossed its stop limit since the run began
        prompt = node.prompt + _files_note(node) + FAIL_NOTE + _context(node, results, self.run_dir, self.external)
        res = self.tries(node, prompt) if self.wants_tries(node) else None
        res = res or self.attempt(node, node.routes, prompt)
        if not self.wants_review(node, res):
            return res
        rounds = MAX_FIX_ROUNDS if getattr(self.router, "max_mode", False) else FIX_ROUNDS
        for round_ in range(rounds + 1):
            verdict = self.review(node, res, round_)
            if verdict is None:
                res.review = ("issues left: fix was not verified" if round_ else
                              "not reviewed: no valid independent verdict")
                break
            problems = [p for p in verdict.get("problems", []) if p.strip()]
            if node.outputs:
                from .storage import fingerprints
                try:
                    fingerprints(self.workdir, node.outputs)
                except (OSError, ValueError) as exc:
                    problems.append(str(exc))
            if verdict.get("verdict") == "pass" and not problems:
                res.review = "passed" if round_ == 0 else "fixed after review"
                break
            if round_ == rounds:
                res.review = f"issues left: {'; '.join(problems)[:300]}"
                break
            self.ui.note(f"{node.id}: reviewer found {len(problems)} problem(s); sending it back for a fix")
            same = sorted(node.routes, key=lambda r: r.model_id != res.model_id)
            fixed = self.attempt(node, same or node.routes,
                                 prompt + FIX_NOTE.format(problems="\n".join(f"- {p}" for p in problems)))
            res.tokens = tokens.add(res.tokens, fixed.tokens)
            if fixed.status != "success":
                res.review = f"issues left (fix attempt failed): {'; '.join(problems)[:250]}"
                break
            fixed.tokens = res.tokens
            res = fixed
        self.ui.reviewed(node.id, res.review)
        return res


def run_plan(plan: TaskPlan, quota: QuotaStore, workdir: Path, run_dir: Path, *, dry_run=False,
             max_workers=4, timeout_s=3600.0, use_panes=False, auto=True, ui=None, router=None,
             review_mode="auto", claims: Claims | None = None, stop: threading.Event | None = None,
             external: dict | None = None, restored=None, checkpoint=None, prepare=None) -> dict[str, ExecutionResult]:
    """Run every task of `plan`. `claims` is shared between runs going at once; setting `stop`
    skips the tasks not started yet and closes the agents' panes. `external` holds the results of
    other runs' tasks as "1/rules", filled in as they finish, for tasks that depend on them."""
    from .ui import PlainLog
    ui = ui or PlainLog()
    waves(plan.tasks)  # validate
    if external is None and any("/" in d for t in plan.tasks for d in t.depends_on):
        raise ValueError("cross-run dependencies require a live session")
    if max_workers < 1 or not 0 < timeout_s < float("inf"):
        raise ValueError("workers and timeout must be positive")
    run_dir.mkdir(parents=True, exist_ok=True)
    ignore = run_dir.parent / ".gitignore"  # keep run logs out of the project's git, without touching its .gitignore
    if not ignore.exists():
        ignore.write_text("*\n")
    atomic_json(run_dir / "plan.json", plan.to_dict())
    if not dry_run:
        quota.refresh_live()
    before = quota.used()
    claims = claims or Claims()
    stop = stop or threading.Event()
    run = _Run(quota, workdir, run_dir, dry_run, timeout_s,
               RexPanes(plan.name, workdir, auto) if use_panes else None, ui, router, review_mode, stop,
               external if external is not None else {})
    run.check = plan.check
    results: dict[str, ExecutionResult] = dict(restored or {})
    pending = {t.id: t for t in plan.tasks if t.id not in results}
    for res in results.values():
        ui.finished(res)
    running: dict = {}  # future -> task
    # Not a `with` block: on Ctrl-C we return at once and let the watcher threads finish closing panes.
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        while pending or running:
            if stop.is_set():
                for tid in list(pending):
                    results[tid] = ExecutionResult(tid, "none", "none", "skipped", error="stopped by you")
                    ui.finished(results[tid])
                    del pending[tid]
                if run.panes:
                    run.panes.close_all()
            for tid, node in list(pending.items()):
                if len(running) >= max_workers:
                    break
                deps = [run.external.get(d) if "/" in d else results.get(d) for d in node.depends_on]
                if any(d and d.status in ("failed", "skipped") for d in deps):
                    results[tid] = ExecutionResult(tid, "none", "none", "skipped", error="an upstream task failed")
                    ui.finished(results[tid])
                    del pending[tid]
                elif all(deps) and claims.take((id(plan), tid), node.writes):
                    try:
                        if prepare and not dry_run:
                            prepare(node)
                        running[pool.submit(run.run_node, node, results)] = node
                    except BaseException:
                        claims.release((id(plan), tid))
                        raise
                    del pending[tid]
            if not running:
                if pending:
                    time.sleep(1)  # another run holds the files these need
                continue
            # wake every few seconds too: another run may have freed files, or you may have said stop
            done, _ = wait(running, timeout=2, return_when=FIRST_COMPLETED)
            for fut in done:
                node = running.pop(fut)
                claims.release((id(plan), node.id))
                try:
                    res = fut.result()
                except Exception as exc:  # a crashed worker fails its task, not the whole run
                    res = ExecutionResult(node.id, "none", "none", "failed", error=f"orchestrator error: {exc!r}")
                if checkpoint and res.status == "success":
                    checkpoint(node, res)
                results[node.id] = res
                _save(run_dir, results)  # after every task, so a closed run can be resumed
                ui.finished(res)
    except BaseException:
        stop.set()
        if run.panes:
            run.panes.close_all()
        _save(run_dir, results)
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        for node in running.values():
            claims.release((id(plan), node.id))
    _save(run_dir, results)
    if not dry_run:
        quota.refresh_live()
        used = {}
        for key, res in results.items():
            if key in (restored or {}):
                continue
            used = tokens.add(used, res.tokens)
        atomic_json(run_dir / "spent.json", {
            "tokens": used,  # this run's agents only, from their own logs
            "quota_pct": quota.spent_since(before),  # whole accounts: includes other runs and your own use meanwhile
        })
    return results


def _save(run_dir: Path, results: dict[str, ExecutionResult]) -> None:
    atomic_json(run_dir / "results.json", {k: v.to_dict() for k, v in results.items()})
