"""Run a TaskPlan: each task starts as soon as its dependencies finish, falling back across routes."""

from __future__ import annotations

import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from .adapters import execute
from .models import ExecutionResult, TaskNode, TaskPlan
from .panes import CANCELLED, RexPanes
from .planner import waves
from .quota import REFRESH_EVERY_S, QuotaStore, is_rate_limit_error

CONTEXT_CHARS = 1500  # per upstream task; the full report stays on disk for agents that need it


def _context(node: TaskNode, results: dict[str, ExecutionResult], run_dir: Path) -> str:
    blocks = []
    for dep in node.depends_on:
        out = results[dep].output.strip()
        if len(out) > CONTEXT_CHARS:
            out = out[:CONTEXT_CHARS] + f"\n...[truncated; full report in {run_dir / (dep + '.md')}]"
        blocks.append(f"### Report from `{dep}`\n{out}")
    return "\n\n## Context from earlier tasks\n" + "\n\n".join(blocks) if blocks else ""


def _run_node(node, results, quota: QuotaStore, workdir, run_dir, dry_run, timeout_s, panes, ui) -> ExecutionResult:
    errors = []
    if not dry_run:
        quota.refresh_live(REFRESH_EVERY_S)  # a tool may have crossed its stop limit since the run began
    for r in node.routes:
        if not dry_run and quota.remaining(r.cli) <= 0:
            continue  # at its stop limit (or out): leave the rest for the user
        prompt = r.prompt_prefix + node.prompt + _context(node, results, run_dir)
        ui.started(node.id, r)
        if panes and not dry_run:
            res = panes.execute(node.id, r.cli, r.model, r.effort, prompt, node.read_only,
                                run_dir / f"{node.id}.md", timeout_s)
        else:
            res = execute(node.id, r.cli, r.model, prompt, workdir, effort=r.effort,
                          read_only=node.read_only, timeout_s=timeout_s, dry_run=dry_run)
            if res.status == "success":
                (run_dir / f"{node.id}.md").write_text(res.output)
        if res.status != "failed":
            return res
        errors.append(f"{r.cli}/{r.model}: {res.error[:300]}")
        ui.note(f"{node.id} failed on {r.cli}/{r.model}: {res.error.splitlines()[0][:120] if res.error else ''}")
        if res.error.startswith(CANCELLED):
            return res
        if is_rate_limit_error(res.error):
            quota.mark_exhausted(r.cli, res.error)
    return ExecutionResult(node.id, "none", "none", "failed",
                           error="\n".join(errors) or "no route available (quota spent or no capable model)")


def run_plan(plan: TaskPlan, quota: QuotaStore, workdir: Path, run_dir: Path, *, dry_run=False,
             max_workers=4, timeout_s=3600.0, use_panes=False, auto=True, ui=None) -> dict[str, ExecutionResult]:
    from .ui import PlainLog
    ui = ui or PlainLog()
    waves(plan.tasks)  # validate
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "plan.json").write_text(json.dumps(plan.to_dict(), indent=2))
    panes = RexPanes(plan.name, workdir, auto) if use_panes else None
    pending = {t.id: t for t in plan.tasks}
    results: dict[str, ExecutionResult] = {}
    running = {}
    # Not a `with` block: on Ctrl-C we return at once and let the watcher threads finish closing panes.
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        while pending or running:
            for tid, node in list(pending.items()):
                if len(running) >= max_workers:
                    break
                deps = [results.get(d) for d in node.depends_on]
                if any(d and d.status in ("failed", "skipped") for d in deps):
                    results[tid] = ExecutionResult(tid, "none", "none", "skipped", error="an upstream task failed")
                    ui.finished(results[tid])
                    del pending[tid]
                elif all(deps):
                    running[pool.submit(_run_node, node, results, quota, workdir, run_dir,
                                        dry_run, timeout_s, panes, ui)] = tid
                    del pending[tid]
            if not running:
                continue  # everything left was just skipped
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in done:
                tid = running.pop(fut)
                try:
                    res = fut.result()
                except Exception as exc:  # a crashed worker fails its task, not the whole run
                    res = ExecutionResult(tid, "none", "none", "failed", error=f"orchestrator error: {exc!r}")
                results[tid] = res
                _save(run_dir, results)  # after every task, so a closed run can be resumed
                ui.finished(res)
    except KeyboardInterrupt:
        pool.shutdown(wait=False, cancel_futures=True)
        _save(run_dir, results)
        raise
    pool.shutdown(wait=False)
    _save(run_dir, results)
    return results


def _save(run_dir: Path, results: dict[str, ExecutionResult]) -> None:
    (run_dir / "results.json").write_text(json.dumps({k: v.to_dict() for k, v in results.items()}, indent=2))
