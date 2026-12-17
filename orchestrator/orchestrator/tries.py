"""Several attempts at one task, each in its own git worktree of the project as it is right now (your uncommitted
and untracked files included); the project's check picks the winner, whose changes are applied to the project.
Parallel attempts with tests choosing the winner is the best-supported way to beat one attempt: Anthropic's
SWE-bench Verified score went from 72-73% to 79-80% this way (anthropic.com/news/claude-4)."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

DEPS = ("node_modules", ".venv", "venv")  # linked into each copy so its tests can run without a fresh install
# ponytail: linked, not copied: an attempt that installs packages changes them for the project too
IDENTITY = {"GIT_AUTHOR_NAME": "orchestrate", "GIT_AUTHOR_EMAIL": "orchestrate@localhost",
            "GIT_COMMITTER_NAME": "orchestrate", "GIT_COMMITTER_EMAIL": "orchestrate@localhost"}
NOT_DEPS = [f":!{d}" for d in DEPS]


def _git(cwd: Path, *args: str, env: dict | None = None, strip: bool = True) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                         env={**os.environ, **(env or {})}).stdout
    return out.strip() if strip else out


def is_repo(workdir: Path) -> bool:
    try:
        return _git(workdir, "rev-parse", "--show-toplevel") == str(workdir.resolve())
    except (subprocess.CalledProcessError, OSError):
        return False


def snapshot(workdir: Path) -> str:
    """A commit of every file as it is now, untracked ones too (ignored ones not), leaving your index alone."""
    with tempfile.TemporaryDirectory() as tmp:
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(workdir, "add", "-A", "--", ".", *NOT_DEPS, env=index)
        tree = _git(workdir, "write-tree", env=index)
    try:
        parent = ["-p", _git(workdir, "rev-parse", "HEAD")]
    except subprocess.CalledProcessError:  # no commits yet
        parent = []
    return _git(workdir, "commit-tree", tree, *parent, "-m", "orchestrate: snapshot for parallel attempts", env=IDENTITY)


def open_copy(workdir: Path, snap: str, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(workdir, "worktree", "add", "--detach", str(path), snap)
    for d in DEPS:
        if (workdir / d).is_dir() and not (path / d).exists():
            (path / d).symlink_to(workdir / d)
    return path


def changes(copy: Path, snap: str) -> str:
    """What the attempt changed, as a binary diff against the snapshot."""
    _git(copy, "add", "-A", "--", ".", *NOT_DEPS)
    return _git(copy, "diff", "--binary", "--cached", snap, strip=False)


def apply(workdir: Path, diff: str) -> None:
    if diff.strip():
        subprocess.run(["git", "apply", "--binary", "--whitespace=nowarn", "-"], cwd=workdir, input=diff, text=True,
                       capture_output=True, check=True)


def close_copy(workdir: Path, copy: Path) -> None:
    subprocess.run(["git", "worktree", "remove", "--force", str(copy)], cwd=workdir, capture_output=True)


def check(cmd: str, cwd: Path, timeout_s: float) -> tuple[bool, str]:
    """Run the project's check (no shell). (passed, the end of its output)."""
    try:
        out = subprocess.run(shlex.split(cmd), cwd=cwd, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return out.returncode == 0, (out.stdout + out.stderr).strip()[-3000:]
