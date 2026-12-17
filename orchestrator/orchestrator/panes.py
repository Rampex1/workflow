"""Run each agent as a live interactive session in a Rex pane, one tab per CLI.

An agent is done when it writes its report file. The pane then closes; Rex closes a tab with its last pane.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from .models import ExecutionResult
from .quota import is_rate_limit_error

TAB_NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "gemini": "Gemini"}
POLL_S = 3.0
STOP_GRACE_S = 30.0  # an agent idle this long without its report has probably asked you something
WAIT_REASON = {"permission": "wants permission", "question": "has a question", "auth": "needs you to log in"}
CANCELLED = "cancelled"  # you closed the pane: stop this task, don't retry it on another model
LIMIT_STOP = "stop limit reached partway"  # its tool crossed its stop limit; the next model carries on
LIMIT_TAIL_LINES = 12  # only the bottom of the screen, so code that mentions "rate limit" doesn't trip it

REPORT_INSTRUCTIONS = """

---
You are one agent in a team run by an orchestrator. Do only the task above.{read_only}
When you are completely finished, write a short report to {report}. Its first line is a one-sentence
summary (no heading); then what you did, the files you created or changed, and anything the next agent
needs to know (including the "## For you" section asked for above). Write that file as your very last
step: as soon as it appears, the orchestrator closes this session."""


def interactive_command(cli: str, model: str, effort: str, prompt: str, workdir: Path, auto: bool = True) -> list[str]:
    """Interactive TUI with an initial prompt.

    auto: each CLI's own automatic reviewer approves actions (Claude auto mode, Codex --approve-for-me in its
    sandbox, Antigravity auto mode). Otherwise edits are approved and shell commands ask you in the pane.
    """
    if cli == "claude":
        return ["claude", "--model", model, *(["--effort", effort] if effort else []),
                "--permission-mode", "auto" if auto else "acceptEdits", prompt]
    if cli == "codex":
        approval = ["--approve-for-me"] if auto else ["-s", "workspace-write", "-a", "on-request"]
        return ["codex", "-m", model, *(["-c", f"model_reasoning_effort={effort}"] if effort else []),
                *approval, "--search", "-C", str(workdir), prompt]
    if cli == "agy":
        return ["agy", "--model", f"{model}-{effort}" if effort else model,
                "--mode", "auto" if auto else "accept-edits", "-i", prompt]
    if cli == "gemini":
        return ["gemini", "--skip-trust", "-m", model, "--approval-mode", "auto_edit", "-i", prompt]
    raise ValueError(f"unknown cli {cli}")


def in_rex() -> bool:
    return bool(os.environ.get("REX_BLOCK"))


def _rex(*args: str) -> dict:
    """Run a rex command with --json placed before any `--` (everything after `--` is the pane's command)."""
    cut = args.index("--") if "--" in args else len(args)
    out = subprocess.run(["rex", *args[:cut], "--json", *args[cut:]], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(f"rex {' '.join(args[:2])}: {out.stderr.strip()}")
    return json.loads(out.stdout or "null")


class RexPanes:
    """Tracks one tab per CLI in the orchestrator's own Rex session."""

    def __init__(self, title: str, workdir: Path, auto: bool = True) -> None:
        self.title = title
        self.workdir = workdir
        self.auto = auto
        self.live: dict[str, list[str]] = {}  # cli -> live block ids in its tab
        self.lock = threading.Lock()

    def open(self, cli: str, label: str, argv: list[str], workdir: Path | None = None) -> str:
        cwd = str(workdir or self.workdir)
        with self.lock:
            blocks = self.live.setdefault(cli, [])
            if blocks:  # stack top to bottom, halving the tallest pane so they stay close to even
                res = _rex("split", "-b", max(blocks, key=self.rows), "--split", "below", "--label", label,
                           "--focus=false", "-c", cwd, "--", *argv)
            else:
                res = _rex("window", "new", f"{self.title} ({TAB_NAMES.get(cli, cli)})", "--focus=false",
                           "-c", cwd, "--", *argv)
            block = res["block_ids"][0]
            blocks.append(block)
            return block

    def close(self, cli: str, block: str) -> None:
        with self.lock:
            subprocess.run(["rex", "block", "close", block], capture_output=True)
            if block in self.live.get(cli, []):
                self.live[cli].remove(block)

    def close_all(self) -> None:
        """Close every agent pane of this run (its tasks then end as cancelled)."""
        for cli, blocks in list(self.live.items()):
            for block in list(blocks):
                self.close(cli, block)

    @staticmethod
    def alive(block: str) -> bool:
        return subprocess.run(["rex", "block", "inspect", block, "--json"], capture_output=True).returncode == 0

    @staticmethod
    def tail(block: str) -> str:
        out = subprocess.run(["rex", "capture", "-b", block, "--trim"], capture_output=True, text=True).stdout
        return "\n".join(out.splitlines()[-LIMIT_TAIL_LINES:])

    @staticmethod
    def rows(block: str) -> int:
        out = subprocess.run(["rex", "do", "com.superlogical.terminal.size", "-b", block, "--json"],
                             capture_output=True, text=True)
        try:
            return json.loads(out.stdout)["rows"]
        except (ValueError, KeyError):
            return 0

    @staticmethod
    def state(block: str) -> dict:
        """What the agent reports to Rex (OSC 7501): working, blocked (+ kind), done or idle."""
        out = subprocess.run(["rex", "do", "com.superlogical.terminal.program_status", "-b", block, "--json"],
                             capture_output=True, text=True)
        try:
            records = json.loads(out.stdout)["records"]
        except (ValueError, KeyError):
            return {}
        return records[0] if records else {}

    def execute(self, task_id: str, cli: str, model: str, effort: str, prompt: str, read_only: bool,
                report: Path, timeout_s: float, on_wait=None, over_limit=None,
                workdir: Path | None = None) -> ExecutionResult:
        """Run one agent in a pane until it writes its report. on_wait(reason) fires when it starts
        waiting for you, and on_wait(None) when it gets going again. over_limit() returning a reason
        (its tool crossed its stop limit) closes the pane."""
        report.unlink(missing_ok=True)
        note = " Do not change any project files; only read, then write the report." if read_only else ""
        full = prompt + REPORT_INSTRUCTIONS.format(read_only=note, report=report)
        argv = interactive_command(cli, model, effort, full, workdir or self.workdir, self.auto)
        start = time.monotonic()
        try:
            block = self.open(cli, task_id, argv, workdir)
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            return ExecutionResult(task_id, cli, model, "failed", error=str(exc), command=argv)

        def result(status: str, output: str = "", error: str = "") -> ExecutionResult:
            return ExecutionResult(task_id, cli, model, status, output=output, error=error,
                                   duration_s=round(time.monotonic() - start, 1), command=argv)

        worked, stopped_at, waiting = False, None, None
        while time.monotonic() - start < timeout_s:
            time.sleep(POLL_S)
            if report.exists() and report.stat().st_size:
                time.sleep(POLL_S)  # let the agent finish writing
                self.close(cli, block)
                return result("success", output=report.read_text())
            if not self.alive(block):
                self.close(cli, block)
                return result("failed", error=f"{CANCELLED}: pane closed before the agent wrote its report")
            limit = over_limit() if over_limit else None
            if limit:
                self.close(cli, block)
                return result("failed", error=f"{LIMIT_STOP}: {limit}")
            st = self.state(block)
            # Limit text only counts once the agent has stopped: a working agent may just be showing a
            # warning ("approaching your Sonnet limit") or reading code that mentions rate limits.
            screen = self.tail(block) if st.get("state") != "working" else ""
            if is_rate_limit_error(screen):
                self.close(cli, block)
                return result("failed", error=f"usage limit shown in pane: {screen[-300:]}")
            now, reason = time.monotonic(), None
            if st.get("state") == "blocked":
                reason = WAIT_REASON.get(st.get("kind"), "is waiting for you") + (f": {st['msg']}" if st.get("msg") else "")
            elif st.get("state") in ("done", "idle") and worked:
                stopped_at = stopped_at or now
                if now - stopped_at >= STOP_GRACE_S:
                    reason = "stopped without finishing; it may be asking you something"
            else:
                worked, stopped_at = worked or st.get("state") == "working", None
            if reason != waiting:
                waiting = reason
                if on_wait:
                    on_wait(reason, block)
        return result("failed", error=f"timed out after {timeout_s:.0f}s; pane left open for you to check")
