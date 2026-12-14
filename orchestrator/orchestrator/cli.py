"""orchestrate: plan a goal, route each task to the best-value model, run it."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .models import COMPLEXITIES
from .panes import in_rex
from .planner import build_plan
from .quota import QuotaStore
from .resume import follow_up_context, resume_context
from . import trust
from .ui import Dashboard, PlainLog, banner, console, rex_status, show_plan
from .router import Outcomes, TaskRouter, load_models
from .runner import run_plan

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "config" / "models.json"
STATE = ROOT / "state"
COMMANDS = {"run", "plan", "route", "quota", "models", "-h", "--help"}


def _router(refresh: bool = True) -> TaskRouter:
    import json
    limits = json.loads(MODELS.read_text()).get("limits", {})
    quota = QuotaStore(STATE / "quota.json", {k: float(v) for k, v in limits.items() if k in ("session", "weekly")})
    if refresh:
        quota.refresh_live()
    return TaskRouter(load_models(MODELS), quota, outcomes=Outcomes(STATE / "outcomes.json"))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in COMMANDS:
        argv = ["run", *argv]  # `orchestrate "goal"` is shorthand for `orchestrate run "goal"`
    ap = argparse.ArgumentParser(prog="orchestrate", description='In a project folder: orchestrate "goal", '
                                 'or just `orchestrate` to continue the last run (or find the next work in the repo).')
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "plan"):
        p = sub.add_parser(name)
        p.add_argument("goal", nargs="?", help="leave out to continue from the repo and the last run")
        p.add_argument("--workdir", type=Path, default=Path.cwd())
        p.add_argument("--plan-file", type=Path, help="use this JSON plan instead of asking a model")
        p.add_argument("--planner", choices=COMPLEXITIES, default="medium", help="complexity tier for planning")
        if name == "run":
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--yes", "-y", action="store_true", help="don't ask before running")
            p.add_argument("--workers", type=int, default=4, help="max agents at once")
            p.add_argument("--headless", action="store_true", help="run agents in the background, not in Rex panes")
            p.add_argument("--timeout", type=float, default=60, help="minutes per agent")
            p.add_argument("--ask", action="store_true", help="agents ask you before shell commands (default: each CLI's auto mode)")
            p.add_argument("--no-phone", action="store_true",
                           help="don't message your phone (the /notify Telegram bot) when an agent needs you")
            p.add_argument("--review", choices=("auto", "all", "off"), default="auto",
                           help="another vendor checks finished work: auto = medium+ tasks that change files")
    r = sub.add_parser("route")
    r.add_argument("skill")
    r.add_argument("complexity", choices=COMPLEXITIES)
    q = sub.add_parser("quota")
    q.add_argument("set", nargs="*", metavar="CLI PCT", help="e.g. `quota claude 10`")
    sub.add_parser("models")
    a = ap.parse_args(argv)

    if a.cmd == "models":
        for m in load_models(MODELS):
            top = sorted(m.skills.items(), key=lambda kv: -kv[1])[:4]
            print(f"{m.id:<22} {m.cli:<7} cost {m.cost}  " + ", ".join(f"{k} {v:g}" for k, v in top))
        o = Outcomes(STATE / "outcomes.json")
        if o.data:
            print("\nLearned from past runs (score nudge, results):")
            for key, e in sorted(o.data.items()):
                model_id, skill = key.split("|")
                print(f"  {model_id:<22} {skill:<10} {o.adjust(model_id, skill):+.2f}  ({e['n']})")
        return 0

    if a.cmd == "quota":
        router = _router()
        if a.set:
            router.quota.set(a.set[0], float(a.set[1]))
        _print_quota(router)
        return 0

    router = _router()
    if a.cmd == "route":
        for rt in router.route(a.skill, a.complexity):
            print(f"{rt.score:6.2f}  {rt.cli}/{rt.model} effort={rt.effort or '-'}")
        return 0

    workdir = a.workdir.resolve()
    if a.cmd == "plan" or not sys.stdin.isatty():  # scripts and `plan` run once
        return run_goal(a.goal or "", a, router, workdir)
    if a.goal or a.plan_file:
        try:
            run_goal(a.goal or "", a, router, workdir)
        except KeyboardInterrupt:
            print(STOPPED)
        a.plan_file = None  # later prompts are planned live
    return prompt_loop(a, workdir)


STOPPED = ("\nStopped watching. Agents still running keep going in their panes; "
           "press Enter at the prompt to pick up their results.")


def prompt_loop(a, workdir: Path) -> int:
    """A prompt you stay in after each run. Enter = continue the last run."""
    try:
        import readline  # arrow keys and history for input()
        hist = Path.home() / ".orchestrate_history"
        hist.touch()
        readline.read_history_file(hist)
    except (ImportError, OSError):
        readline = None
    from .resume import banner as last_run
    banner(last_run(workdir))
    while True:
        rex_status("idle")
        try:
            line = console.input("\n[bold #d97757]›[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if line in ("exit", "quit", "q"):
            break
        if readline and line:
            readline.append_history_file(1, hist)
        router = _router()  # fresh quota every turn
        if line == "quota":
            _print_quota(router)
            continue
        try:
            run_goal(line, a, router, workdir)
        except KeyboardInterrupt:
            print(STOPPED)
    return 0


def run_goal(goal: str, a, router: TaskRouter, workdir: Path) -> int:
    """Plan and run one goal. An empty goal continues the last run (or finds the next work)."""
    if a.plan_file and not goal:
        goal, context = f"Run the plan in {a.plan_file.name}", ""
    elif goal:
        context = follow_up_context(workdir)
    else:
        goal, context = resume_context(workdir)
        console.print(f"[grey50]Continuing:[/] {goal}")
    try:
        rex_status("working", "planning")
        with console.status(f"[grey62]Planning with the best-value model for {a.planner}-difficulty planning…[/]", spinner="dots"):
            plan = build_plan(goal, router, workdir, a.plan_file, a.planner, context)
    except (RuntimeError, ValueError) as exc:
        rex_status("error", "planning failed")
        console.print(f"[red]{exc}[/]")
        return 1
    show_plan(plan)
    if not plan.tasks:
        console.print("[green]Nothing left to do.[/]")
        return 0
    if a.cmd == "plan":
        return 0
    _warn_unrunnable(plan, router)
    if not (a.yes or a.dry_run):
        rex_status("blocked", f"{plan.name}: run this plan?", kind="question")
        if console.input("Run it? [bold][Y/n][/] ").strip().lower() not in ("", "y", "yes"):
            return 0
    run_dir = workdir / ".orchestrate" / datetime.now().strftime("%Y%m%d-%H%M%S")
    panes = in_rex() and not a.headless
    if panes and not a.dry_run:
        _offer_trust(plan, workdir)
    live = sys.stdout.isatty()
    with (Dashboard(plan, router.quota, router.usable, run_dir, notify=not getattr(a, "no_phone", False))
          if live else PlainLog()) as ui:
        results = run_plan(plan, router.quota, workdir, run_dir, dry_run=a.dry_run, max_workers=a.workers,
                           timeout_s=a.timeout * 60, use_panes=panes, auto=not a.ask, ui=ui,
                           router=router, review_mode=getattr(a, "review", "auto"))
    return 0 if all(x.status in ("success", "dry_run") for x in results.values()) else 1


def unrunnable(plan, quota) -> tuple[list[str], list[str]]:
    """Tasks no model can take right now (all at their stop limit), and the tasks that wait on them."""
    blocked = [t.id for t in plan.tasks if not any(quota.remaining(r.cli) > 0 for r in t.routes)]
    after, grew = set(blocked), True
    while grew:
        new = {t.id for t in plan.tasks if t.id not in after and after & set(t.depends_on)}
        after |= new
        grew = bool(new)
    return blocked, [t.id for t in plan.tasks if t.id in after and t.id not in blocked]


def _warn_unrunnable(plan, router: TaskRouter) -> None:
    blocked, skipped = unrunnable(plan, router.quota)
    if blocked:
        title = {t.id: t.title for t in plan.tasks}
        console.print(f"[yellow]⚠ No model can do {', '.join(title[t] for t in blocked)} right now "
                      f"(every capable tool is at its stop limit; see [bold]quota[/]).[/]")
        if skipped:
            console.print(f"[yellow]  {', '.join(title[t] for t in skipped)} would be skipped too, since they wait on it.[/]")


def _offer_trust(plan, workdir: Path) -> None:
    """Ask once here instead of a trust prompt in every Codex/Antigravity pane."""
    need = trust.untrusted({r.cli for t in plan.tasks for r in t.routes}, workdir)
    if not need:
        return
    names = " and ".join(trust.NAMES[c] for c in need)
    if not sys.stdin.isatty():
        print(f"Note: {names} will ask whether to trust {workdir} in their panes.")
        return
    rex_status("blocked", f"trust {workdir.name} for {names}?", kind="permission")
    if console.input(f"{names} haven't trusted [bold]{workdir}[/] yet. Trust it now? "
                     "[grey50](saved, same as their own prompt)[/] [bold][Y/n][/] ").strip().lower() in ("", "y", "yes"):
        trust.trust(need, workdir)


def _print_quota(router: TaskRouter) -> None:
    from .ui import quota_table
    console.print(quota_table(router.quota, router.usable))


if __name__ == "__main__":
    sys.exit(main())
