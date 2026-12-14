"""Headless invocations for agy, claude, codex and gemini, plus one shared executor."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .models import ExecutionResult


def _agy(prompt, model, effort, read_only, schema_file, out_file, workdir):
    # agy encodes effort in the model name: gemini-4-hydrogen-{low,medium,high,xhigh}
    # agy's "plan" mode writes a plan document and waits for approval, so read-only runs use its sandbox
    cmd = ["agy", "--model", f"{model}-{effort}" if effort else model, "--output-format", "json",
           *(["--sandbox"] if read_only else ["--mode", "accept-edits"])]
    if schema_file:
        cmd += ["--json-schema", str(schema_file)]
    return cmd + ["-p", prompt]  # agy's -p takes the prompt as its own value


def _claude(prompt, model, effort, read_only, schema_file, out_file, workdir):
    cmd = ["claude", "-p", "--model", model, "--output-format", "json",
           "--permission-mode", "plan" if read_only else "acceptEdits"]
    if effort:
        cmd += ["--effort", effort]
    if schema_file:
        cmd += ["--json-schema", schema_file.read_text()]
    return cmd + [prompt]


def _codex(prompt, model, effort, read_only, schema_file, out_file, workdir):
    cmd = ["codex", "exec", "-m", model, *(["-c", f"model_reasoning_effort={effort}"] if effort else []),
           "-C", str(workdir), "-s", "read-only" if read_only else "workspace-write",
           "--skip-git-repo-check", "-o", str(out_file)]
    if schema_file:
        cmd += ["--output-schema", str(schema_file)]
    return cmd + [prompt]


def _gemini(prompt, model, effort, read_only, schema_file, out_file, workdir):
    # Personal Google login was retired for Gemini CLI; it needs GEMINI_API_KEY. No effort flag.
    return ["gemini", "--skip-trust", "-m", model, "-o", "json",
            "--approval-mode", "plan" if read_only else "auto_edit", "-p", prompt]


BUILDERS = {"agy": _agy, "claude": _claude, "codex": _codex, "gemini": _gemini}


def extract_text(raw: str) -> str:
    """Pull the final answer out of a CLI's JSON envelope; fall back to raw text."""
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if isinstance(obj, dict):
        if isinstance(obj.get("structured_output"), (dict, list)):
            return json.dumps(obj["structured_output"])
        for key in ("result", "response", "text", "output"):
            if isinstance(obj.get(key), str):
                return obj[key]
    return raw


def execute(
    task_id: str, cli: str, model: str, prompt: str, workdir: Path, *, effort: str = "medium",
    read_only: bool = False, schema: dict[str, Any] | None = None, timeout_s: float = 900.0,
    dry_run: bool = False,
) -> ExecutionResult:
    with tempfile.TemporaryDirectory(prefix="orch_") as tmp:
        schema_file = None
        if schema is not None:
            schema_file = Path(tmp) / "schema.json"
            schema_file.write_text(json.dumps(schema))
        out_file = Path(tmp) / "last_message.txt"
        cmd = BUILDERS[cli](prompt, model, effort, read_only, schema_file, out_file, workdir)
        if dry_run:
            return ExecutionResult(task_id, cli, model, "dry_run", command=cmd)

        start = time.monotonic()
        try:
            proc = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True,
                                  timeout=timeout_s, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ExecutionResult(task_id, cli, model, "failed", error=str(exc), command=cmd)
        dur = round(time.monotonic() - start, 1)

        raw = out_file.read_text().strip() if out_file.exists() else proc.stdout.strip()
        if proc.returncode != 0 or '"is_error": true' in raw or '"is_error":true' in raw:
            err = (proc.stderr.strip() or raw or f"exit {proc.returncode}")[-2000:]
            return ExecutionResult(task_id, cli, model, "failed", error=err, duration_s=dur, command=cmd)
        return ExecutionResult(task_id, cli, model, "success", output=extract_text(raw), duration_s=dur, command=cmd)
