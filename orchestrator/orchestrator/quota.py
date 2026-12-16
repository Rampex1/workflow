"""Quota tracking with stop limits.

Each CLI reports usage windows: a short "session" window (Claude and Codex: 5 hours) and a "weekly" one.
A CLI is paused once any window reaches its stop limit (default: session 80%, weekly 90%), until that
window resets. What's left above the limit stays free for you to use by hand.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .storage import atomic_json

RATE_LIMIT_MARKERS = (
    "rate limit", "rate_limit", "too many requests", "quota exceeded", "usage limit",
    "limit reached", "credit balance is too low", "insufficient_quota", "resource_exhausted",
    "weekly limit", "hit your limit",
)
DEFAULT_BACKOFF_S = 3600  # when a CLI errors on quota but doesn't say when it resets
DEFAULT_LIMITS = {"session": 80.0, "weekly": 90.0}  # % used at which a CLI is paused
REFRESH_EVERY_S = 30  # live readers run at most this often (each task start asks)


def is_rate_limit_error(text: str) -> bool:
    lowered = text.lower()
    return any(m in lowered for m in RATE_LIMIT_MARKERS)


def _kind(window_minutes: float | None) -> str:
    return "session" if window_minutes and window_minutes <= 24 * 60 else "weekly"


def read_agy() -> list[dict] | None:
    """`agy usage` lines like 'Gemini Models\tWeekly Limit Remaining\t94%\t2026-12-21T18:15:40Z'."""
    try:
        out = subprocess.run(["agy", "usage"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    windows = []
    for label, left, reset in re.findall(r"(\S[^\t\n]*?) Limit Remaining\s+(\d+(?:\.\d+)?)%\s+(\S+)", out):
        windows.append({"kind": "weekly" if "week" in label.lower() else "session", "used": 100.0 - float(left),
                        "resets_at": datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()})
    return windows or None


def read_codex(sessions: Path = Path.home() / ".codex" / "sessions") -> list[dict] | None:
    """Newest `rate_limits` event with numbers in it. Some (limit_id "premium") have none; skip those."""
    files = sorted(sessions.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if sessions.exists() else []
    for f in files[:5]:
        for line in reversed(f.read_text(encoding="utf-8", errors="ignore").splitlines()):
            if '"rate_limits"' in line:
                try:
                    windows = codex_windows(json.loads(line))
                except (ValueError, TypeError):
                    continue  # live session logs may end with an incomplete write
                if windows:
                    return windows
    return None


def codex_windows(event: dict) -> list[dict] | None:
    """Find rate_limits anywhere in the event: primary (5h) and secondary (weekly) windows."""
    stack, limits = [event], None
    while stack and limits is None:
        cur = stack.pop()
        if isinstance(cur, dict):
            limits = cur.get("rate_limits") if isinstance(cur.get("rate_limits"), dict) else None
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(cur)
    if not limits:
        return None
    return [{"kind": _kind(w.get("window_minutes")), "used": float(w.get("used_percent", 0)),
             "resets_at": float(w.get("resets_at") or 0)}
            for w in (limits.get("primary"), limits.get("secondary")) if isinstance(w, dict)]


def read_claude(path: Path = Path.home() / ".claude" / "notify-phone.d" / "rate_limits.json") -> list[dict] | None:
    """Claude's status line saves its rate_limits here (see ~/.claude/hooks/statusline.sh)."""
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    return [{"kind": "session" if key == "five_hour" else "weekly", "used": float(w.get("used_percentage", 0)),
             "resets_at": float(w.get("resets_at") or 0)}
            for key, w in data.items() if isinstance(w, dict)] or None


LIVE_READERS = {"agy": read_agy, "codex": read_codex, "claude": read_claude}


def budget(windows: list[dict], limits: dict[str, float], now: float) -> tuple[float, str, float]:
    """(% of budget left before the tightest stop limit, why it's tight, epoch when it frees up).

    A window whose reset has passed counts as unused. 0% means paused until the returned time.
    """
    best = (100.0, "", 0.0)
    for w in windows:
        if w["resets_at"] and w["resets_at"] <= now:
            continue
        limit = limits.get(w["kind"], 100.0)
        left = max(0.0, (limit - w["used"]) / limit * 100.0)
        if left < best[0]:
            best = (left, f"{w['kind']} {w['used']:.0f}% used, stops at {limit:.0f}%", w["resets_at"])
    return best


class QuotaStore:
    """{cli: {windows, until, remaining_pct, note}} persisted as JSON. `until` = epoch when an error block lifts."""

    def __init__(self, path: Path, limits: dict[str, float] | None = None) -> None:
        self.path = path
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        self._lock = threading.Lock()
        self._refreshed = 0.0
        self.data: dict[str, dict] = json.loads(path.read_text()) if path.exists() else {}
        self.allowed: set[str] = set()  # you let these go past their stop limit (until the orchestrator exits)

    def allow(self, cli: str) -> None:
        """Let `cli` use its whole allowance, not just up to its stop limit. Its real limit still stops it."""
        self.allowed.add(cli)

    def held_back(self) -> list[str]:
        """Tools paused only by their stop limit, which `allow` would let go on."""
        now = time.time()
        return [cli for cli, q in self.data.items()
                if cli not in self.allowed and q.get("until", 0) <= now and "windows" in q
                and budget(q["windows"], self.limits, now)[0] <= 0
                and budget(q["windows"], {"session": 100.0, "weekly": 100.0}, now)[0] > 0]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, self.data)

    def refresh_live(self, max_age_s: float = 0) -> None:
        with self._lock:
            if time.time() - self._refreshed < max_age_s:
                return
            self._refreshed = time.time()
        for cli, reader in LIVE_READERS.items():
            windows = reader()
            if windows:
                old = self.data.get(cli, {})
                keep = {"until": old["until"], "note": old.get("note", "")} if old.get("until", 0) > time.time() else {"note": "live"}
                self.data[cli] = {"windows": windows, **keep}
        with self._lock:
            self._save()

    def status(self, cli: str, now: float | None = None) -> tuple[float, str, float]:
        """(budget % left before the stop limit, reason, epoch it frees up)."""
        q = self.data.get(cli, {})
        now = time.time() if now is None else now
        if q.get("until", 0) > now:
            return 0.0, q.get("note", "hit its limit"), q["until"]
        if "windows" in q:
            return budget(q["windows"], {"session": 100.0, "weekly": 100.0} if cli in self.allowed else self.limits, now)
        if q.get("until", 0):
            return 100.0, "", 0.0  # an error block that has expired: assume reset
        return float(q.get("remaining_pct", 100.0)), q.get("note", "unknown"), 0.0

    def used(self) -> dict[str, dict[str, float]]:
        """Snapshot: {cli: {"session"|"weekly": % used}} from the live readers."""
        return {cli: {w["kind"]: float(w["used"]) for w in q["windows"]}
                for cli, q in self.data.items() if q.get("windows")}

    def spent_since(self, before: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        """Quota % each tool used since `before`. A window that reset in between counts from zero.
        It includes anything you ran by hand meanwhile: the tools only report totals."""
        out = {}
        for cli, now in self.used().items():
            delta = {k: round(v - before.get(cli, {}).get(k, 0.0) if v >= before.get(cli, {}).get(k, 0.0) else v, 1)
                     for k, v in now.items()}
            if any(delta.values()):
                out[cli] = delta
        return out

    def remaining(self, cli: str, now: float | None = None) -> float:
        return self.status(cli, now)[0]

    def set(self, cli: str, pct: float, note: str = "manual") -> None:
        with self._lock:
            self.data[cli] = {"remaining_pct": max(0.0, min(100.0, pct)), "note": note}
            self._save()

    def mark_exhausted(self, cli: str, reason: str) -> None:
        with self._lock:
            old = self.data.get(cli, {})
            self.data[cli] = {**old, "until": time.time() + DEFAULT_BACKOFF_S, "note": reason[:200]}
            self._save()
