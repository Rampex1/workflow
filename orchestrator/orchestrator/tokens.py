"""Tokens one agent used, read afterwards from each CLI's own logs.

Every agent's prompt carries a unique tag; the log that contains it is that agent's. Counts are
{"input": new input, "cached": input read from cache (much cheaper), "output": output incl. thinking}.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

HOME = Path.home()
CLAUDE_LOGS = HOME / ".claude" / "projects"  # <project>/<session>.jsonl
CODEX_LOGS = HOME / ".codex" / "sessions"  # YYYY/MM/DD/rollout-*.jsonl
AGY_LOGS = HOME / ".gemini" / "antigravity-cli" / "conversations"  # <conversation>.db
SLACK_S = 5  # a log may have been created a moment before we noted the start time


def new_tag() -> str:
    return f"orchestrate-{uuid.uuid4().hex[:12]}"


def tag_line(tag: str) -> str:
    return f"\n\n(Task tag for the orchestrator's records: {tag}. Ignore it; don't repeat it.)"


def _recent(files, since: float, tag: str) -> list[Path]:
    """Logs changed since the agent started that mention its tag, oldest first: if the tag got passed
    on (say, in a report another agent read), the agent's own log is still the first one created."""
    hits = []
    for f in files:
        try:
            if f.stat().st_mtime >= since - SLACK_S and tag.encode() in f.read_bytes():
                hits.append(f)
        except OSError:
            continue
    return sorted(hits, key=lambda f: getattr(f.stat(), "st_birthtime", f.stat().st_mtime))


def claude(tag: str, since: float, root: Path = CLAUDE_LOGS) -> dict | None:
    for f in _recent(root.glob("*/*.jsonl"), since, tag):
        usage = {}  # by message id: streamed messages repeat, the last copy is complete
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            m = e.get("message") or {}
            if e.get("type") == "assistant" and m.get("usage"):
                usage[m.get("id")] = m["usage"]
        if usage:
            u = usage.values()
            return {"input": sum(x.get("input_tokens", 0) + x.get("cache_creation_input_tokens", 0) for x in u),
                    "cached": sum(x.get("cache_read_input_tokens", 0) for x in u),
                    "output": sum(x.get("output_tokens", 0) for x in u)}
    return None


def codex(tag: str, since: float, root: Path = CODEX_LOGS) -> dict | None:
    for f in _recent(root.glob("*/*/*/*.jsonl"), since, tag):
        total = None
        for line in f.read_text().splitlines():
            if '"token_count"' in line:
                try:
                    total = json.loads(line)["payload"]["info"]["total_token_usage"] or total
                except (ValueError, KeyError, TypeError):
                    continue
        if total:
            cached = total.get("cached_input_tokens", 0)
            return {"input": total.get("input_tokens", 0) - cached, "cached": cached,
                    "output": total.get("output_tokens", 0)}
    return None


def _varints(buf: bytes, path: str = ""):
    """(field path, value) for every integer in a protobuf message, without its schema."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        field, wire = key >> 3, key & 7
        if field == 0:
            raise ValueError("not protobuf")
        if wire == 0:
            value, i = _varint(buf, i)
            yield f"{path}/{field}", value
        elif wire == 2:
            n, i = _varint(buf, i)
            try:
                yield from _varints(buf[i:i + n], f"{path}/{field}")
            except (ValueError, IndexError):
                pass  # a string or bytes, not a message
            i += n
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        else:
            raise ValueError("not protobuf")


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        shift += 7
        if b < 0x80:
            return value, i


# Antigravity's per-generation usage, gen_metadata.data field 1.4 (matched against its own JSON totals)
AGY_FIELDS = {"/1/4/2": "input", "/1/4/5": "cached", "/1/4/3": "output"}


def agy(tag: str, since: float, root: Path = AGY_LOGS) -> dict | None:
    for f in root.glob("*.db"):
        try:
            if f.stat().st_mtime < since - SLACK_S:
                continue
            with sqlite3.connect(f"file:{f}?mode=ro", uri=True) as db:
                if not db.execute("select 1 from steps where instr(step_payload, ?) > 0 limit 1",
                                  (tag.encode(),)).fetchone():
                    continue
                out = {"input": 0, "cached": 0, "output": 0}
                for (data,) in db.execute("select data from gen_metadata"):
                    for path, value in _varints(data or b""):
                        if path in AGY_FIELDS:
                            out[AGY_FIELDS[path]] += value
                return out
        except (sqlite3.Error, OSError, ValueError, IndexError):
            continue
    return None


READERS = {"claude": claude, "codex": codex, "agy": agy}


def read(cli: str, tag: str, since: float) -> dict | None:
    reader = READERS.get(cli)
    return reader(tag, since) if reader else None


def add(total: dict | None, more: dict | None) -> dict:
    """Merge per-CLI counts: {"claude": {"input": .., "cached": .., "output": ..}, "codex": {..}}."""
    out = {cli: dict(c) for cli, c in (total or {}).items()}
    for cli, c in (more or {}).items():
        mine = out.setdefault(cli, {"input": 0, "cached": 0, "output": 0})
        for k in mine:
            mine[k] += c.get(k, 0)
    return out


def count(t: dict | None, cli: str | None = None) -> int:
    """New input + output (cache reads cost far less and are left out), for one CLI or all."""
    return sum(c["input"] + c["output"] for k, c in (t or {}).items() if cli in (None, k))


def short(n: int) -> str:
    return "" if not n else f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)
