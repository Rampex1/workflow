"""What you see in the orchestrator's pane: plan table, live run dashboard, prompt banner, Rex tab status."""

from __future__ import annotations

import base64
import io
import os
import sys
import threading
import re
import time
from collections import deque
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from . import tokens
from .models import ExecutionResult, Route, TaskPlan
from .panes import in_rex

console = Console(highlight=False)

CLI = {  # display name, color (each vendor's brand-ish hue)
    "claude": ("Claude", "#d97757"),
    "codex": ("Codex", "#10a37f"),
    "agy": ("Antigravity", "#4f8df5"),
    "gemini": ("Gemini", "#a87ffb"),
    "none": ("—", "grey50"),
}
DIFFICULTY = {"low": "green", "medium": "yellow", "high": "dark_orange", "critical": "red"}
ICON = {"waiting": ("○", "grey50"), "done": ("✓", "green"), "failed": ("✗", "red"),
        "skipped": ("–", "grey50"), "cancelled": ("■", "yellow"), "dry_run": ("·", "cyan"),
        "issues": ("⚠", "yellow"), "needs you": ("?", "bold yellow")}
ACTIVE = ("running", "reviewing", "needs you")
PHONE_AFTER_S = 300  # message the end of a run only if it ran this long (you've probably walked away)


def phone(text: str, route: str = "", block: str = "", buttons=()) -> None:
    """Message your phone through the /notify Telegram bot, in the background. Silent if it isn't set up.
    With the phone listener on (`orchestrate phone`), a reply to it goes to `route` (see phone.py). block: the
    pane it's about, for the "where" line (default: this one)."""
    from .phone import send
    threading.Thread(target=send, args=(text.replace("**", ""), route, block or "", buttons), daemon=True).start()


def short_model(model: str) -> str:
    """gpt-6.2-sol -> 6.2 Sol, gemini-4-hydrogen -> 4 Hydrogen, haiku -> Haiku."""
    parts = [p for p in model.split("-") if p not in ("gpt", "gemini", "claude")]
    return " ".join(p if p[:1].isdigit() else p.title() for p in parts)


def summary_line(report: str) -> str:
    """First real sentence of a report: skip markdown headings and list/quote markers."""
    for line in report.splitlines():
        line = line.strip().lstrip("-*>` ").strip()
        if line and not line.startswith("#"):
            return line
    return ""


def for_you(report: str) -> str:
    """The report's "## For you" section (what the user should check or decide), '' if none or "Nothing"."""
    m = re.search(r"^#+\s*For you\s*:?\s*$(.*?)(?=^#+\s|\Z)", report, flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
    text = m.group(1).strip() if m else ""
    return "" if re.fullmatch(r"(?i)nothing\.?|none\.?|n/a", text) else text


def who(cli: str, model: str, effort: str = "") -> Text:
    name, color = CLI.get(cli, (cli, "white"))
    t = Text(name, style=f"bold {color}")
    t.append(f" {short_model(model)}", style=color)
    if effort:
        t.append(f" · {effort}", style="grey50")
    return t


def _clock(s: float) -> str:
    s = int(s)
    return f"{s // 60}:{s % 60:02d}" if s >= 60 else f"{s}s"


def rex_status(state: str, msg: str = "", progress: int | None = None, kind: str = "") -> None:
    """Rex Program Status Protocol (OSC 7501): spinner / done / waiting marks on this tab in the sidebar."""
    if not (in_rex() and sys.stdout.isatty()):
        return
    pairs = [f"state={state}", "app=orchestrate"]
    if msg:
        pairs.append("msg=" + base64.b64encode(msg[:120].encode()).decode())
    if progress is not None:
        pairs.append(f"progress={max(0, min(100, progress))}")
    if kind:
        pairs.append(f"kind={kind}")
    sys.stdout.write(f"\x1b]7501;{':'.join(pairs)}\x1b\\")
    sys.stdout.flush()


def show_plan(plan: TaskPlan) -> None:
    # Fixed widths for the short columns; the task title wraps, its list of files is cut with "…".
    t = Table(box=None, padding=(0, 1), show_edge=False, header_style="grey50", expand=True)
    t.add_column("", width=2, no_wrap=True)
    t.add_column("task", ratio=1)
    for col, width in (("kind", 18), ("goes to", 20), ("after", 7)):
        t.add_column(col, width=width, no_wrap=True, overflow="ellipsis")
    num = {task.id: str(i) for i, task in enumerate(plan.tasks, 1)}
    for task in plan.tasks:
        r = task.routes[0] if task.routes else None
        kind = Text(f"{task.skill} ", style="grey62").append(task.complexity, style=DIFFICULTY[task.complexity])
        changes = ("read-only" if task.read_only else
                   "may change anything (runs alone)" if task.writes in ([], ["."]) else "→ " + ", ".join(task.writes))
        title = Group(Text(task.title, style="bold"), Text(changes, style="grey42", no_wrap=True, overflow="ellipsis"))
        t.add_row(Text(num[task.id], style="grey50"), title, kind,
                  who(r.cli, r.model, r.effort) if r else Text("no model available", style="red"),
                  Text(", ".join(num.get(d, d) for d in task.depends_on), style="grey50"))  # "1/rules": another run's
    console.print(Panel(t, title=f"[bold]{plan.name}[/]", title_align="left", border_style="grey35",
                        subtitle=f"[grey50]{len(plan.tasks)} tasks · planned by {plan.planner.split('/')[-1] if plan.planner.startswith('file:') else plan.planner}"
                                 + (f" · tests: {escape(plan.check)}" if plan.check else "") + "[/]",
                        subtitle_align="right", padding=(0, 1)))


def banner(project: str, last: str, next_: str, enter: str) -> None:
    print(flowed(Text.assemble(("orchestrate", "bold #d97757"), (f" · {project}\n", "grey62"), (last + "\n", "grey62"),
                               (next_ + "\n" if next_ else "", "grey62"),
                               ("Enter", "bold"), (f" {enter} · or type a goal or question · ", "grey50"),
                               ("-v", "bold"), (" talk · ", "grey50"), ("--help", "bold"), (" commands", "grey50"))))


def _when(epoch: float) -> str:
    if not epoch:
        return "later"
    t = time.localtime(epoch)
    return time.strftime("%H:%M" if time.strftime("%j", t) == time.strftime("%j") else "%a %H:%M", t)


def quota_table(quota, usable: dict[str, bool]) -> Table:
    """For `quota`: real usage per window, the stop limit, and whether the tool is paused."""
    t = Table(box=None, padding=(0, 2), show_edge=False, header_style="grey50")
    for col, width in (("tool", 11), ("budget before stop", 18), ("session", 17), ("weekly", 17)):
        t.add_column(col, no_wrap=True, min_width=width)
    t.add_column("")
    for cli in sorted(usable):
        name = Text(CLI[cli][0], style=f"bold {CLI[cli][1]}")
        if not usable[cli]:
            t.add_row(name, Text("not set up", style="grey50"), "", "", "")
            continue
        left, why, until = quota.status(cli)
        windows = {w["kind"]: w for w in quota.data.get(cli, {}).get("windows", [])
                   if not (w["resets_at"] and w["resets_at"] <= time.time())}
        cols = [Text(f"{windows[k]['used']:.0f}% / stop {quota.limits[k]:.0f}%", style="grey62") if k in windows
                else Text("—", style="grey42") for k in ("session", "weekly")]
        state = (Text(f"paused until {_when(until)} ({why})", style="red") if left <= 0 else
                 Text("ok", style="green") if left > 25 else Text("low", style="yellow"))
        t.add_row(name, _bar(left), *cols, state)
    return t


def _bar(left: float) -> Text:
    color = "green" if left > 50 else "yellow" if left > 25 else "red"
    filled = round(left / 10)
    return Text("█" * filled, style=color).append("░" * (10 - filled), style="grey30").append(f" {left:3.0f}%", style="grey62")


def spent_line(spent: dict[str, dict[str, float]], label: str = "this run used") -> Text:
    """'this run used  Claude 3% of session · 1% of week   Codex …' (blank if nothing yet)."""
    if not spent:
        return Text("")
    line = Text(f"{label}  ", style="grey50")
    for cli, windows in spent.items():
        line.append(CLI[cli][0], style=CLI[cli][1]).append(" " + " · ".join(
            f"{v:g}% of {'session' if k == 'session' else 'week'}" for k, v in windows.items() if v) + "   ", style="grey62")
    return line


def tokens_line(used: dict) -> Text:
    """'tokens 48.2k · Claude 30.1k · Codex 18.1k' (new input + output; blank if none yet)."""
    if not tokens.count(used):
        return Text("")
    line = Text("tokens ", style="grey50").append(tokens.short(tokens.count(used)), style="bold")
    for cli in used:
        line.append(" · ", style="grey42").append(CLI[cli][0], style=CLI[cli][1]).append(
            " " + tokens.short(tokens.count(used, cli)), style="grey62")
    return line


def quota_bars(quota, usable: dict[str, bool]) -> Table:
    t = Table.grid(padding=(0, 1))
    row = []
    for cli in sorted(c for c, ok in usable.items() if ok):
        left = quota.remaining(cli)
        cell = Text(CLI[cli][0] + " ", style=CLI[cli][1])
        cell.append_text(_bar(left) if left > 0 else Text("paused", style="red")).append("  ")
        row.append(cell)
    t.add_row(*row)
    return t


class Dashboard:
    """Live view of a run. The runner calls started/finished/note from worker threads."""

    def __init__(self, plan: TaskPlan, quota, usable: dict[str, bool], run_dir, notify: bool = True,
                 board: "Board | None" = None, title: str = "", ref: str = "") -> None:
        self.plan, self.quota, self.usable, self.run_dir, self.notify = plan, quota, usable, run_dir, notify
        self.board, self.title, self.ref = board, title or plan.name, ref  # ref: run number on the board
        self.before = quota.used()
        self.rows = {t.id: {"status": "waiting", "route": None, "reviewer": None, "start": 0.0, "end": 0.0, "note": "",
                            "tokens": {}} for t in plan.tasks}
        self.spinners = {t.id: Spinner("dots", style="cyan") for t in plan.tasks}
        self.events: deque[Text] = board.events if board else deque(maxlen=5)
        self.t0 = time.monotonic()
        self.live = None if board else Live(self, console=console, refresh_per_second=8, transient=False)

    # runner callbacks
    def started(self, tid: str, route: Route) -> None:
        row = self.rows[tid]
        verb = "fixing " if row["status"] == "reviewing" else "retrying " if row["route"] is not None else "started "
        row.update(status="running", route=route, start=row["start"] or time.monotonic(), note="")
        self.note(Text.assemble((verb, "grey50"), (tid, "bold"), " on ", who(route.cli, route.model)))
        self._report()

    def reviewing(self, tid: str, route: Route) -> None:
        self.rows[tid].update(status="reviewing", reviewer=route)
        self.note(Text.assemble(("reviewing ", "grey50"), (tid, "bold"), " on ", who(route.cli, route.model)))
        self._report()

    def waiting(self, tid: str, reason: str | None, block: str | None = None) -> None:
        row = self.rows[tid]
        if reason:
            title = next(t.title for t in self.plan.tasks if t.id == tid)
            row.update(status="needs you", note=reason)
            line = Text.assemble((tid, "bold"), (f" {reason}", "bold yellow"), (" · switch to its pane", "grey50"))
            self.note(line)
            if self.board:
                say(Text.assemble(("? ", "bold yellow"), (f"{self.title}: ", "bold"), line))
            if self.notify:
                from .panes import RexPanes
                from .phone import running
                screen = RexPanes.tail(block).strip() if block else ""
                answer = ("Reply to this to answer it: your reply is typed into its pane, then Enter (for a menu, "
                          "send the option's number)." if block and running() else "Switch to its pane in Rex.")
                phone(f"🙋 {self.plan.name}: \"{title}\" {reason}.\n\n" + (f"{screen[-1500:]}\n\n" if screen else "")
                      + answer, f"pane {block}" if block else "", block)
        elif row["status"] == "needs you":
            row.update(status="running", note="")
            self.note(Text.assemble((tid, "bold"), (" is working again", "grey50")))
        self._report()

    def reviewed(self, tid: str, review: str) -> None:
        color = "green" if review in ("passed", "fixed after review") else "yellow"
        self.note(Text.assemble((tid, "bold"), (f" review: {review}", color)))

    def finished(self, res: ExecutionResult) -> None:
        if self.board:
            self.board.results[f"{self.ref}/{res.task_id}"] = res  # for other runs' tasks waiting on it
        row = self.rows[res.task_id]
        cancelled = res.error.startswith("cancelled")
        status = "cancelled" if cancelled else "done" if res.status == "success" else res.status
        if status == "done" and res.review.startswith("issues"):
            status = "issues"
        row.update(status=status, end=time.monotonic(), tokens=res.tokens)
        if status == "issues":
            row["note"] = res.review
        elif res.status == "success":
            row["note"] = ("✓ reviewed · " if res.review in ("passed", "fixed after review") else "") + summary_line(res.output)
        else:
            row["note"] = res.error.splitlines()[0] if res.error else ""
        icon, color = ICON[row["status"]]
        self.note(Text.assemble((f"{icon} ", color), (res.task_id, "bold"), (f" {row['status']}", color)))
        self._report()

    def note(self, text: Text | str) -> None:
        line = Text(time.strftime("%H:%M:%S "), style="grey42")
        self.events.append(line.append_text(text if isinstance(text, Text) else Text(text, style="grey62")))

    def _report(self) -> None:
        if self.board:
            return self.board.report()
        done = sum(r["status"] not in ("waiting", *ACTIVE) for r in self.rows.values())
        running = [tid for tid, r in self.rows.items() if r["status"] in ACTIVE]
        stuck = [tid for tid, r in self.rows.items() if r["status"] == "needs you"]
        if stuck:
            return rex_status("blocked", f"{self.plan.name}: {', '.join(stuck)} {self.rows[stuck[0]]['note']}", kind="question")
        rex_status("working", f"{self.plan.name}: {done}/{len(self.rows)} done" + (f", running {', '.join(running)}" if running else ""),
                   progress=round(100 * done / len(self.rows)))

    # rendering
    def __rich__(self) -> Group:
        log = Group(*self.events) if self.events else Text("")
        return Group(self.panel(quota=True), log)

    def panel(self, quota: bool = False) -> Panel:
        now = time.monotonic()
        done = sum(r["status"] == "done" for r in self.rows.values())
        ended = sum(r["status"] not in ("waiting", *ACTIVE) for r in self.rows.values())
        t = Table(box=None, padding=(0, 2), show_edge=False, show_header=False, expand=True)
        t.add_column(width=2)
        t.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        t.add_column(min_width=22, no_wrap=True, overflow="ellipsis")
        t.add_column(justify="right", width=5)
        t.add_column(justify="right", width=6)
        t.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        for task in self.plan.tasks:
            r = self.rows[task.id]
            route = r["route"] or (task.routes[0] if task.routes else None)
            if r["status"] in ACTIVE:
                icon = self.spinners[task.id]
                timer = _clock(now - r["start"])
                if r["status"] == "needs you":
                    icon = Text("?", style="bold yellow")
                    note = Text(r["note"], style="bold yellow")
                elif r["status"] == "reviewing":
                    note = Text("reviewing on ", style="grey50").append_text(who(r["reviewer"].cli, r["reviewer"].model))
                else:
                    note = Text(f"in the {CLI[route.cli][0]} tab", style="grey50")
            else:
                sym, color = ICON[r["status"]]
                icon = Text(sym, style=color)
                timer = _clock(r["end"] - r["start"]) if r["end"] else ""
                if r["status"] == "waiting":
                    waiting_on = [d for d in task.depends_on if (self.board.results.get(d) is None if "/" in d
                                                                 else self.rows[d]["status"] != "done")]
                    note = Text(f"waiting on {', '.join(waiting_on)}" if waiting_on else "queued", style="grey42")
                else:
                    note = Text(r["note"], style={"done": "grey62", "issues": "yellow"}.get(r["status"], "red"))
            title_style = "grey50" if r["status"] in ("waiting", "skipped") else "bold"
            t.add_row(icon, Text(task.title, style=title_style),
                      who(route.cli, route.model) if route else Text("no model", style="red"),
                      Text(timer, style="grey62"), Text(tokens.short(tokens.count(r["tokens"])), style="grey50"), note)
        head = Table.grid(expand=True)
        head.add_column()
        head.add_column(justify="right")
        head.add_row(Text(self.plan.goal, style="grey62", overflow="ellipsis", no_wrap=True),
                     Text(f"{ended}/{len(self.rows)} · {_clock(self.elapsed())}", style="bold"))
        bar = ProgressBar(total=len(self.rows), completed=ended, complete_style="green" if done == ended else "yellow",
                          finished_style="green")
        parts = [head, bar, Text(""), t]
        if tokens.count(self.used()):
            parts += [Text(""), tokens_line(self.used())]
        if quota:
            parts += [Text(""), quota_bars(self.quota, self.usable), spent_line(self.quota.spent_since(self.before))]
        return Panel(Group(*parts), title=f"[bold]{self.title}[/]", title_align="left", border_style="grey35",
                     padding=(1, 2) if quota else (0, 1))

    def used(self) -> dict:
        """Tokens this run's finished tasks used, per CLI."""
        total = {}
        for r in self.rows.values():
            total = tokens.add(total, r["tokens"])
        return total

    def elapsed(self) -> float:
        """Seconds the run took: it stops counting once every task has ended."""
        ends = [r["end"] for r in self.rows.values() if r["end"]]
        over = all(r["status"] not in ("waiting", *ACTIVE) for r in self.rows.values())
        return (max(ends) if over and ends else time.monotonic()) - self.t0

    def outcome(self) -> tuple[list[str], str]:
        """(tasks that didn't finish, one-line summary)."""
        failed = [tid for tid, r in self.rows.items() if r["status"] in ("failed", "cancelled", "skipped")]
        if failed:
            return failed, f"{self.plan.name}: {len(failed)} of {len(self.rows)} task(s) did not finish"
        return failed, f"{self.plan.name}: all {len(self.rows)} tasks done"

    def __enter__(self):
        self._report()
        self.live.__enter__()
        return self

    def __exit__(self, *exc):
        self.live.__exit__(*exc)
        failed, msg = self.outcome()
        console.print(tokens_line(self.used()))
        console.print(spent_line(self.quota.spent_since(self.before)))
        console.print(f"[grey50]Reports: {self.run_dir}[/]")
        if exc[0] is KeyboardInterrupt:
            rex_status("idle")
        else:
            rex_status("error" if failed else "done", msg)
        if exc[0] is not KeyboardInterrupt and self.notify and time.monotonic() - self.t0 >= PHONE_AFTER_S:
            phone(("⚠ " if failed else "✅ ") + msg)
        return False


class PlainLog:
    """Same callbacks as Dashboard, as plain lines (scripts, logs, no terminal)."""

    def __init__(self, *_):
        self.t0 = time.monotonic()

    def started(self, tid, route):
        print(f"{time.strftime('%H:%M:%S')} ▶ {tid}: {route.cli}/{route.model} {route.effort}", flush=True)

    def finished(self, res):
        print(f"{time.strftime('%H:%M:%S')} {res.status} {res.task_id} via {res.cli}/{res.model} in {res.duration_s}s"
              + (f": {res.error.splitlines()[0][:120]}" if res.error else ""), flush=True)

    def note(self, text):
        print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)

    def waiting(self, tid, reason, block=None):
        print(f"{time.strftime('%H:%M:%S')} {tid} {reason or 'is working again'}", flush=True)

    def reviewing(self, tid, route):
        print(f"{time.strftime('%H:%M:%S')} reviewing {tid} on {route.cli}/{route.model}", flush=True)

    def reviewed(self, tid, review):
        print(f"{time.strftime('%H:%M:%S')} {tid} review: {review}", flush=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# --- Several runs at once, with the prompt free -------------------------------------------------

# A pasted image arrives as its file path (maybe quoted, spaces escaped). The agents get it as
# "[Image #1: /path.png]" so they can open it; you only see "[Image #1]", like in Claude Code.
_EXT = r"\.(?:png|jpe?g|gif|webp|heic|tiff?|bmp)"
IMAGE_PATH = re.compile(rf"""(['"])((?:~|/)[^'"\n]+?{_EXT})\1|((?:~|/)(?:\\.|[^\s'"\\])+?{_EXT})(?=\s|$)""",
                        re.IGNORECASE)  # quoted (spaces allowed), or bare with spaces escaped
IMAGE_TAG = re.compile(r"\[Image #(\d+): [^\]]+\]")
images: list[str] = []  # pasted paths this session; [Image #n] is images[n - 1]


def name_images(line: str) -> str:
    """Pasted image paths in `line` become "[Image #n: path]" (numbered once per path)."""
    def tag(m: re.Match) -> str:
        path = os.path.expanduser(m.group(2) or re.sub(r"\\(.)", r"\1", m.group(3)))
        if not os.path.isfile(path):
            return m.group(0)  # just text that looks like a path
        if path not in images:
            images.append(path)
        return f"[Image #{images.index(path) + 1}: {path}]"
    return IMAGE_PATH.sub(tag, line)


def hide_paths(text: str) -> str:
    """What you see of a line: "[Image #1]" without the path."""
    return IMAGE_TAG.sub(r"[Image #\1]", text)


PROMPT = "\001\x1b[1;38;2;217;119;87m\002›\001\x1b[0m\002 "  # \001 \002: zero-width for readline
_PROMPT_SEEN = PROMPT.replace("\001", "").replace("\002", "")
_OUT = threading.Lock()
prompt_active = threading.Event()  # set while input() waits, so say() can redraw the half-typed line
last_line = [""]  # what you last submitted: libedit keeps returning it as the buffer until you type again


FLOW_WIDTH = 1000  # render this wide, so each paragraph is one line the terminal wraps (and re-wraps on resize)
_TRAILING = re.compile(r"(?:[ \t]|\x1b\[[0-9;]*m)+$")


def flowed(renderable) -> str:
    """`renderable` as text that follows the pane's width when you resize it, instead of keeping the width it
    was printed at: no boxes, no line breaks of ours inside a paragraph."""
    if isinstance(renderable, Markdown):  # wide headings would be centered 1000 columns out: make them bold lines
        renderable = Markdown(re.sub(r"(?m)^#+\s+(.+)$", r"**\1**", renderable.markup))
    wide = Console(width=FLOW_WIDTH, color_system=console.color_system, force_terminal=console.is_terminal,
                   highlight=False)
    with wide.capture() as cap:
        wide.print(renderable)
    return "\n".join(_TRAILING.sub(lambda m: re.sub(r"[ \t]", "", m.group(0)), line)
                     for line in cap.get().rstrip("\n").split("\n"))


def say(text) -> None:
    """Print above the prompt from any thread, keeping what you've typed so far."""
    with _OUT:
        buf = ""
        if prompt_active.is_set():
            try:
                import readline
                buf = readline.get_line_buffer()
                # ponytail: retyping exactly your last line won't be redrawn here (it's still in the buffer)
                buf = "" if buf.strip() == last_line[0] else buf
            except ImportError:
                pass
            sys.stdout.write("\r\x1b[K")
        sys.stdout.write(flowed(text) + "\n")
        if prompt_active.is_set():
            sys.stdout.write(_PROMPT_SEEN + buf)
        sys.stdout.flush()


LABEL_CHARS = 80  # a goal shown to you is cut to this; the planner still gets all of it
CHAT_KEEP, CHAT_CHARS = 12, 1500  # the last exchanges the front desk sees, each cut to this length


class Board:
    """Every run going on in this session: rendered into a Rex pane above the prompt (path set),
    printed by `status`, and summed up for the planner and for questions."""

    KEEP_FINISHED = 5  # finished runs listed on the board, one line each

    def __init__(self, quota, usable: dict[str, bool], path: Path | None = None, notify: bool = True) -> None:
        self.quota, self.usable, self.path, self.notify = quota, usable, path, notify
        self.jobs: list[dict] = []  # {n, goal, state: planning|running|done|failed|stopped, dash, stop}
        self.results: dict = {}  # "1/rules" -> ExecutionResult, as each run's tasks finish
        self.events: deque[Text] = deque(maxlen=6)
        self.chat: deque[str] = deque(maxlen=CHAT_KEEP)  # "You: yes", "Orchestrator: …", for reading replies
        self.before = quota.used()
        self.spin = Spinner("dots", style="cyan")
        self._lock = threading.Lock()
        if path:
            threading.Thread(target=self._paint, daemon=True).start()

    def said(self, who: str, text: str) -> None:
        self.chat.append(f"{who}: {text[:CHAT_CHARS]}")

    def add(self, goal: str, label: str = "") -> dict:
        """goal: the full request the planner gets; label: the few words you see (the goal, cut short)."""
        seen = hide_paths(goal)
        label = label or (seen if len(seen) <= LABEL_CHARS else seen[:LABEL_CHARS - 1].rstrip() + "…")
        with self._lock:
            job = {"n": len(self.jobs) + 1, "goal": goal, "label": label, "state": "planning", "dash": None,
                   "stop": threading.Event(), "t0": time.monotonic()}
            self.jobs.append(job)
        self.report()
        return job

    def active(self) -> list[dict]:
        return [j for j in self.jobs if j["state"] in ("planning", "running")]

    def note(self, text) -> None:
        line = Text(time.strftime("%H:%M:%S "), style="grey42")
        self.events.append(line.append_text(text if isinstance(text, Text) else Text(text, style="grey62")))

    def report(self) -> None:
        """One Rex status for the whole session: waiting on you > working > idle."""
        dashes = [j["dash"] for j in self.active() if j["dash"]]
        stuck = [(d, tid) for d in dashes for tid, r in d.rows.items() if r["status"] == "needs you"]
        if stuck:
            d, tid = stuck[0]
            return rex_status("blocked", f"{d.plan.name}: {tid} {d.rows[tid]['note']}", kind="question")
        if self.active():
            names = ", ".join(j["dash"].plan.name if j["dash"] else "planning" for j in self.active())
            return rex_status("working", f"{len(self.active())} running: {names}")
        rex_status("idle")

    def summary(self) -> str:
        """Plain text of what's going on, for the planner and for answering questions."""
        lines = []
        for j in self.jobs:
            d = j["dash"]
            lines.append(f"Run {j['n']} ({j['state']}): {j['goal']}")
            for t in d.plan.tasks if d else []:
                r = d.rows[t.id]
                files = "read-only" if t.read_only else ", ".join(t.writes)
                lines.append(f"  - {j['n']}/{t.id} [{r['status']}] {t.title} (writes {files})"
                             f"{': ' + r['note'] if r['note'] else ''}")
        return "\n".join(lines) or "Nothing has run yet in this session."

    @staticmethod
    def finished_line(j: dict) -> Text:
        """A finished run, shrunk to one line: ✓ 1 · New game option: all 1 tasks done · 14:07 · 108.7k tokens."""
        sym, color = {"done": ("✓", "green"), "failed": ("⚠", "yellow")}.get(j["state"], ("■", "grey50"))
        d = j["dash"]
        if d is None:  # it never got past planning
            what, extra = j["label"], " · didn't start"
        else:
            used = tokens.short(tokens.count(d.used()))
            what, extra = d.outcome()[1], f" · {_clock(d.elapsed())}" + (f" · {used} tokens" if used else "")
        return Text.assemble((f"{sym} ", color), (f"{j['n']} · ", "grey50"), (what, "grey62"), (extra, "grey50"),
                             no_wrap=True, overflow="ellipsis")

    def __rich__(self) -> Group:
        shown = sorted(self.active(), key=lambda j: j["n"])
        finished = [j for j in self.jobs if j not in shown][-self.KEEP_FINISHED:]
        parts = []
        for j in shown:
            if j["dash"]:
                parts.append(j["dash"].panel())
            else:
                parts.append(Panel(Text.assemble(("planning ", "grey62"), (j["label"], "bold")), border_style="grey35",
                                   title=f"[bold]{j['n']} · planning[/]", title_align="left", padding=(0, 1),
                                   subtitle=f"[grey50]{_clock(time.monotonic() - j['t0'])}[/]", subtitle_align="right"))
        if not parts:
            parts.append(Text("Nothing running. Type a goal below; you can add more while it works.", style="grey50"))
        if finished:
            parts += [Text(""), *map(self.finished_line, finished)]
        parts += [Text(""), quota_bars(self.quota, self.usable),
                  spent_line(self.quota.spent_since(self.before), "this session used")]
        if self.events:
            parts += [Text(""), *self.events]
        return Group(*parts)

    def _paint(self) -> None:
        """Render to the file the board pane shows, a few times a second."""
        size = self.path.with_suffix(".size")
        while True:
            try:
                width = int(size.read_text().split()[0]) - 1  # a full-width line would wrap or lose its last cell
            except (OSError, ValueError, IndexError):
                time.sleep(0.1)  # the pane hasn't said how wide it is yet: a guess would wrap into its scrollback
                continue
            buf = io.StringIO()
            Console(file=buf, width=width, force_terminal=True, color_system="truecolor").print(self)
            try:
                self.path.write_text(buf.getvalue())
            except OSError:
                pass
            time.sleep(0.15)


def board_view(path: Path) -> None:
    """`orchestrate board FILE`: the pane above the prompt. Shows FILE, which the session keeps rendering."""
    size = path.with_suffix(".size")
    sys.stdout.write("\x1b[?25l")  # hide the cursor
    last = None
    try:
        while True:
            cols, rows = os.get_terminal_size()
            size.write_text(f"{cols} {rows}")
            text = path.read_text() if path.exists() else ""
            frame = "\x1b[H" + "\x1b[K\n".join(text.splitlines()[:rows - 1]) + "\x1b[K\x1b[J"  # never scroll
            if frame != last:  # (the session renders one column narrower than the pane, so no line wraps)
                sys.stdout.write(frame)
                sys.stdout.flush()
                last = frame
            time.sleep(0.1)
    except (KeyboardInterrupt, OSError):
        pass
    finally:
        sys.stdout.write("\x1b[?25h")
