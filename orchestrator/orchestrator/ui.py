"""What you see in the orchestrator's pane: plan table, live run dashboard, prompt banner, Rex tab status."""

from __future__ import annotations

import base64
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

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
TELEGRAM_ENV = Path.home() / ".claude" / "telegram.env"  # the /notify skill's bot
PHONE_AFTER_S = 300  # message the end of a run only if it ran this long (you've probably walked away)


def phone(text: str) -> None:
    """Message your phone through the /notify Telegram bot, in the background. Silent if it isn't set up."""
    def send():
        try:
            cfg = {}
            for line in TELEGRAM_ENV.read_text().splitlines():
                key, _, val = line.removeprefix("export ").partition("=")
                cfg[key.strip()] = val.strip().strip("'\"")
            data = urllib.parse.urlencode({"chat_id": cfg["TELEGRAM_CHAT_ID"], "text": text}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{cfg['TELEGRAM_TOKEN']}/sendMessage", data, timeout=10)
        except (OSError, KeyError, ValueError):
            pass
    threading.Thread(target=send, daemon=True).start()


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
    t = Table(box=None, padding=(0, 1), show_edge=False, header_style="grey50")
    for col, width in (("", 2), ("task", 14), ("kind", 8), ("goes to", 14), ("after", 5)):
        t.add_column(col, no_wrap=True, overflow="ellipsis", min_width=width)
    num = {task.id: str(i) for i, task in enumerate(plan.tasks, 1)}
    for task in plan.tasks:
        r = task.routes[0] if task.routes else None
        kind = Text(f"{task.skill} ", style="grey62").append(task.complexity, style=DIFFICULTY[task.complexity])
        changes = ("read-only" if task.read_only else
                   "may change anything (runs alone)" if task.writes in ([], ["."]) else "→ " + ", ".join(task.writes))
        title = Text(task.title, style="bold").append(f"\n{changes}", style="grey42")
        t.add_row(Text(num[task.id], style="grey50"), title, kind,
                  who(r.cli, r.model, r.effort) if r else Text("no model available", style="red"),
                  Text(", ".join(num[d] for d in task.depends_on), style="grey50"))
    console.print(Panel(t, title=f"[bold]{plan.name}[/]", title_align="left", border_style="grey35",
                        subtitle=f"[grey50]{len(plan.tasks)} tasks · planned by {plan.planner.split('/')[-1] if plan.planner.startswith('file:') else plan.planner}[/]",
                        subtitle_align="right", padding=(1, 2)))


def banner(text: str) -> None:
    console.print(Panel(Text.from_markup(f"{text}\n[grey50]Type a goal · Enter to continue · "
                                         "[bold]quota[/] · [bold]exit[/] · Ctrl-C stops watching a run[/]"),
                        title="[bold]orchestrate[/]", title_align="left", border_style="grey35", padding=(0, 2)))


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


def spent_line(spent: dict[str, dict[str, float]]) -> Text:
    """'this run used  Claude 3% of session · 1% of week   Codex …' (blank if nothing yet)."""
    if not spent:
        return Text("")
    line = Text("this run used  ", style="grey50")
    for cli, windows in spent.items():
        line.append(CLI[cli][0], style=CLI[cli][1]).append(" " + " · ".join(
            f"{v:g}% of {'session' if k == 'session' else 'week'}" for k, v in windows.items() if v) + "   ", style="grey62")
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

    def __init__(self, plan: TaskPlan, quota, usable: dict[str, bool], run_dir, notify: bool = True) -> None:
        self.plan, self.quota, self.usable, self.run_dir, self.notify = plan, quota, usable, run_dir, notify
        self.before = quota.used()
        self.rows = {t.id: {"status": "waiting", "route": None, "reviewer": None, "start": 0.0, "end": 0.0, "note": ""}
                     for t in plan.tasks}
        self.spinners = {t.id: Spinner("dots", style="cyan") for t in plan.tasks}
        self.events: deque[Text] = deque(maxlen=5)
        self.t0 = time.monotonic()
        self.live = Live(self, console=console, refresh_per_second=8, transient=False)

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

    def waiting(self, tid: str, reason: str | None) -> None:
        row = self.rows[tid]
        if reason:
            title = next(t.title for t in self.plan.tasks if t.id == tid)
            row.update(status="needs you", note=reason)
            self.note(Text.assemble((tid, "bold"), (f" {reason}", "bold yellow"), (" · switch to its pane", "grey50")))
            if self.notify:
                phone(f"🙋 {self.plan.name}: \"{title}\" {reason}. Switch to its pane in Rex.")
        elif row["status"] == "needs you":
            row.update(status="running", note="")
            self.note(Text.assemble((tid, "bold"), (" is working again", "grey50")))
        self._report()

    def reviewed(self, tid: str, review: str) -> None:
        color = "green" if review in ("passed", "fixed after review") else "yellow"
        self.note(Text.assemble((tid, "bold"), (f" review: {review}", color)))

    def finished(self, res: ExecutionResult) -> None:
        row = self.rows[res.task_id]
        cancelled = res.error.startswith("cancelled")
        status = "cancelled" if cancelled else "done" if res.status == "success" else res.status
        if status == "done" and res.review.startswith("issues"):
            status = "issues"
        row.update(status=status, end=time.monotonic())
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
        done = sum(r["status"] not in ("waiting", *ACTIVE) for r in self.rows.values())
        running = [tid for tid, r in self.rows.items() if r["status"] in ACTIVE]
        stuck = [tid for tid, r in self.rows.items() if r["status"] == "needs you"]
        if stuck:
            return rex_status("blocked", f"{self.plan.name}: {', '.join(stuck)} {self.rows[stuck[0]]['note']}", kind="question")
        rex_status("working", f"{self.plan.name}: {done}/{len(self.rows)} done" + (f", running {', '.join(running)}" if running else ""),
                   progress=round(100 * done / len(self.rows)))

    # rendering
    def __rich__(self) -> Group:
        now = time.monotonic()
        done = sum(r["status"] == "done" for r in self.rows.values())
        ended = sum(r["status"] not in ("waiting", *ACTIVE) for r in self.rows.values())
        t = Table(box=None, padding=(0, 2), show_edge=False, show_header=False, expand=True)
        t.add_column(width=2)
        t.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        t.add_column(min_width=22, no_wrap=True, overflow="ellipsis")
        t.add_column(justify="right", width=5)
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
                    waiting_on = [d for d in task.depends_on if self.rows[d]["status"] != "done"]
                    note = Text(f"waiting on {', '.join(waiting_on)}" if waiting_on else "queued", style="grey42")
                else:
                    note = Text(r["note"], style={"done": "grey62", "issues": "yellow"}.get(r["status"], "red"))
            title_style = "grey50" if r["status"] in ("waiting", "skipped") else "bold"
            t.add_row(icon, Text(task.title, style=title_style),
                      who(route.cli, route.model) if route else Text("no model", style="red"),
                      Text(timer, style="grey62"), note)
        head = Table.grid(expand=True)
        head.add_column()
        head.add_column(justify="right")
        head.add_row(Text(self.plan.goal, style="grey62", overflow="ellipsis", no_wrap=True),
                     Text(f"{ended}/{len(self.rows)} · {_clock(now - self.t0)}", style="bold"))
        bar = ProgressBar(total=len(self.rows), completed=ended, complete_style="green" if done == ended else "yellow",
                          finished_style="green")
        body = Group(head, bar, Text(""), t, Text(""), quota_bars(self.quota, self.usable),
                     spent_line(self.quota.spent_since(self.before)))
        log = Group(*self.events) if self.events else Text("")
        return Group(Panel(body, title=f"[bold]{self.plan.name}[/]", title_align="left", border_style="grey35",
                           padding=(1, 2)), log)

    def __enter__(self):
        self._report()
        self.live.__enter__()
        return self

    def __exit__(self, *exc):
        self.live.__exit__(*exc)
        failed = [tid for tid, r in self.rows.items() if r["status"] in ("failed", "cancelled", "skipped")]
        console.print(spent_line(self.quota.spent_since(self.before)))
        console.print(f"[grey50]Reports: {self.run_dir}[/]")
        if exc[0] is KeyboardInterrupt:
            rex_status("idle")
        elif failed:
            msg = f"{self.plan.name}: {len(failed)} of {len(self.rows)} task(s) did not finish"
            rex_status("error", msg)
        else:
            msg = f"{self.plan.name}: all {len(self.rows)} tasks done"
            rex_status("done", msg)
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

    def waiting(self, tid, reason):
        print(f"{time.strftime('%H:%M:%S')} {tid} {reason or 'is working again'}", flush=True)

    def reviewing(self, tid, route):
        print(f"{time.strftime('%H:%M:%S')} reviewing {tid} on {route.cli}/{route.model}", flush=True)

    def reviewed(self, tid, review):
        print(f"{time.strftime('%H:%M:%S')} {tid} review: {review}", flush=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
