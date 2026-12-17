"""Local, replayable recipes. Only successful steps with intact artifacts are reusable."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shlex
from pathlib import Path
import sqlite3
import subprocess

from .models import ExecutionResult, TaskPlan
from .planner import parse_tasks, waves
from .runner import run_plan
from .storage import atomic_json, fingerprints, local


def recipe(data, root, router):
    name, tasks, later = parse_tasks(json.dumps(data), router.skills())
    if not tasks or later:
        raise ValueError("a pipeline needs a complete, nonempty plan")
    owners = set()
    for t, raw in zip(tasks, data["tasks"]):
        if any("/" in d for d in t.depends_on):
            raise ValueError("pipeline dependencies must be local")
        t.provider = raw.get("provider", "")
        outputs = raw.get("outputs", [])
        if not isinstance(outputs, list) or (t.read_only and outputs):
            raise ValueError(f"{t.id}: invalid outputs")
        t.outputs = outputs.copy()
        for filename in t.outputs:
            path = str(local(root, filename)).casefold()
            if path in owners:
                raise ValueError(f"multiple producers for {filename}")
            owners.add(path)
            if filename not in t.writes:
                t.writes.append(filename)
        tracked = raw.get("tracked", [])
        if not isinstance(tracked, list) or (tracked and not t.outputs):
            raise ValueError("tracked files need an output-producing step")
        for filename in tracked:
            local(root, filename)
        if t.outputs:
            t.prompt += "\nRequired nonempty artifacts: " + ", ".join(t.outputs)
        t.outputs.extend(tracked)
        t.routes = [r for r in router.route(t.skill, t.complexity) if not t.provider or r.cli == t.provider]
    return TaskPlan(name, name, "recipe", tasks)


def restore(plan, root, saved):
    valid = {}
    tasks = {t.id: t for t in plan.tasks}
    for layer in waves(plan.tasks):
        for key in layer:
            t = tasks[key]
            if not t.outputs or key not in saved or not all(d in valid for d in t.depends_on):
                continue
            try:
                entry = saved[key]
                if fingerprints(root, t.outputs) != entry["hashes"]:
                    continue
                res = ExecutionResult(**entry["result"])
                if res.task_id == key and res.status == "success" and res.review in ("passed", "fixed after review"):
                    valid[key] = res
            except (KeyError, TypeError, ValueError, OSError):
                continue
    return valid


def pause_for_quota(router, tasks):
    """Exit 75 tells an unattended caller to resume from checkpoints after reset."""
    import time
    now = time.time()
    resets = []
    for provider in {t.provider for t in tasks if t.provider}:
        left, _, reset = router.quota.status(provider)
        if left <= 0 and reset > now:
            resets.append(int(reset) + 60)
    if resets:
        print(f"ORCHESTRATE_RESUME_AT={max(resets)}")
        return True
    return False


def launch(a, root, data, router, new_dir, film=None):
    plan = recipe(data, root, router)
    inputs = data.get("inputs", [])
    if not isinstance(inputs, list):
        raise ValueError("inputs must be a list of relative filenames")
    sources = fingerprints(root, inputs)
    paths = {local(root, source) for source in inputs}
    if any(local(root, out) in paths for step in data["tasks"] for out in step.get("outputs", [])):
        raise ValueError("a pipeline input must not also be an output")
    if a.restart and a.restart not in {t.id for t in plan.tasks}:
        raise ValueError(f"unknown task: {a.restart}")
    directory = root / ".orchestrate"
    if directory.is_symlink():
        raise ValueError("expected a local .orchestrate directory")
    digest = hashlib.sha256(json.dumps([data, sources], sort_keys=True).encode()).hexdigest()
    cache = directory / f"{digest}.json"
    if a.dry_run:
        saved = json.loads(cache.read_text()) if cache.exists() and not a.fresh else {}
        saved.pop(a.restart, None)
        done = restore(plan, root, saved)
        for layer in waves(plan.tasks):
            print(" + ".join(f"{k} ({'cached' if k in done else 'run'})" for k in layer))
        return 0
    directory.mkdir(exist_ok=True)
    if not (directory / ".gitignore").exists():
        (directory / ".gitignore").write_text("*\n")
    with (directory / "pipeline.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("a pipeline is already running in this project") from None
        saved = json.loads(cache.read_text()) if cache.exists() and not a.fresh else {}
        saved.pop(a.restart, None)
        done = restore(plan, root, saved)
        saved = {k: saved[k] for k in done}
        blocked = [t.id for t in plan.tasks if t.id not in done and not t.routes]
        if blocked:
            if pause_for_quota(router, [t for t in plan.tasks if t.id in blocked]):
                return 75
            raise ValueError("no available model for " + ", ".join(blocked))
        if any(t.id not in done and not t.read_only and not any(
                r.cli != t.routes[0].cli or r.model != t.routes[0].model
                for r in router.route("review", t.complexity)) for t in plan.tasks):
            raise ValueError("no independent reviewer available")
        atomic_json(cache, saved)

        def record(node, result):
            if node.outputs:
                saved[node.id] = {"result": result.to_dict(), "hashes": fingerprints(root, node.outputs)}
                atomic_json(cache, saved)

        # A film first runs without its final screening; failing gates or must-fix review items rebuild the named
        # sections (and everything after them) through the same checkpoints, at most film.rounds times.
        held, rounds = set(film.final if film else ()), 0
        nodes = {t.id: t for t in plan.tasks}
        prompts = {k: t.prompt for k, t in nodes.items()}
        while True:
            run_dir = new_dir(root)
            print(f"Run: {run_dir} · {len(done)} verified checkpoints reused", flush=True)
            part = TaskPlan(plan.goal, plan.name, plan.planner, [t for t in plan.tasks if t.id not in held])
            results = run_plan(part, router.quota, root, run_dir, max_workers=a.workers, timeout_s=a.timeout * 60,
                               router=router, review_mode="strict",
                               restored={k: v for k, v in done.items() if k not in held}, checkpoint=record,
                               prepare=film.prepare if film else None)
            redo = film.rebuilds(results) if held else {}
            if redo and rounds == film.rounds:
                print(f"The master still fails after {rounds} rebuild rounds. Fix by hand, then repeat the "
                      "command or use --restart <task>:")
                for key, why in redo.items():
                    print(f"{key}:\n{why}")
                return 1
            if redo:
                rounds += 1
                print(f"Rebuild round {rounds} of {film.rounds}: {', '.join(redo)}", flush=True)
                for key, why in redo.items():
                    nodes[key].prompt = (prompts[key] + f"\nWhat to fix (rebuild round {rounds}; measured on the "
                                         "master by check.py or found by the independent 480p review; times are "
                                         f"film times):\n{why}\nKeep what works, re-render and re-check.")
                    saved.pop(key, None)
            elif held and all(r.status == "success" for r in results.values()):
                held = set()  # the master passed: now the screening
            else:
                break
            done = restore(plan, root, saved)
            for key in set(saved) - set(done):
                del saved[key]
            atomic_json(cache, saved)
        if any(r.status != "success" for r in results.values()):
            failed = [t for t in plan.tasks if getattr(results.get(t.id), "status", "") == "failed"]  # held tasks never ran
            if pause_for_quota(router, failed):
                return 75
            print("Incomplete. Resolve the reported issue and repeat the same command to resume.")
            return 1
        if fingerprints(root, inputs) != sources:
            raise ValueError("inputs changed during execution, run again")
        for t in plan.tasks:
            if t.outputs and fingerprints(root, t.outputs) != saved[t.id]["hashes"]:
                raise ValueError(f"{t.id}: output changed after review")
        if film:
            try:
                film.verify()
            except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
                print("Export verification failed. Use --restart export, covers or covers-alt after diagnosis.")
                raise
        if a.check:
            subprocess.run(shlex.split(a.check), cwd=root, check=True, timeout=a.timeout * 60)
        print(f"{plan.name} complete. Reports: {run_dir}")
        return 0


def main(argv, get_router, new_dir):
    mode = argv[0]
    parser = argparse.ArgumentParser(prog=f"orchestrate {mode}")
    if mode == "film":
        parser.add_argument("video", type=int, nargs="?", help="defaults to the only ready Friday brief")
    else:
        parser.add_argument("file", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--workers", type=int, default=2 if mode == "film" else 4)
    parser.add_argument("--timeout", type=float, default=180 if mode == "film" else 60, help="minutes per agent")
    parser.add_argument("--dry-run", action="store_true", help="show waves and checkpoint reuse, without launching agents")
    parser.add_argument("--fresh", action="store_true", help="ignore reviewed checkpoints")
    parser.add_argument("--restart", metavar="TASK", help="redo this task and all its dependents")
    parser.add_argument("--check", help="final local acceptance command, executed directly without a shell")
    a = parser.parse_args(argv[1:])
    if a.check is not None and not a.check.strip():
        parser.error("empty acceptance command")
    if a.workers < 1 or not 0 < a.timeout < float("inf"):
        parser.error("workers and timeout must be positive")
    try:
        film = None
        if mode == "film":
            from .film import Film
            home = Path(os.environ.get("FYT_LOOP_HOME", Path.home() / "fyt-loop"))
            if a.video is None:
                from .film import ready_video
                a.video = ready_video(home)
            root = (a.workdir or home / f"video-{a.video}").resolve()
            film = Film(root, a.video, home)
            data = film.plan()
            if not a.dry_run:
                film.ready()
        else:
            root = (a.workdir or Path.cwd()).resolve()
            data = json.loads(a.file.read_text())
        if not root.is_dir():
            raise ValueError(f"no project at {root}")
        return launch(a, root, data, get_router(refresh=not a.dry_run), new_dir, film)
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError, KeyError, TypeError) as exc:
        print(f"Cannot complete {mode}: {exc}")
        return 1
    except KeyboardInterrupt:
        print("Stopped. Repeat the command to resume verified work.")
        return 130
