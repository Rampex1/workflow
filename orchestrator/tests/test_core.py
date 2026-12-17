import json
import os
import time

import pytest

from orchestrator.cli import MODELS
from orchestrator.models import ModelProfile, TaskNode
from orchestrator.planner import parse_tasks, waves
from orchestrator.quota import QuotaStore
from orchestrator.router import TaskRouter, load_models

CHEAP = ModelProfile("cheap", "a", "cheap", cost=1, skills={"coding": 6})
PRICEY = ModelProfile("pricey", "b", "pricey", cost=5, skills={"coding": 9.5})


def router(tmp_path, *models):
    return TaskRouter(list(models), QuotaStore(tmp_path / "q.json"), usable=lambda cli: True)


def test_easy_work_goes_cheap_hard_work_goes_best(tmp_path):
    r = router(tmp_path, CHEAP, PRICEY)
    assert r.route("coding", "low")[0].model_id == "cheap"
    assert r.route("coding", "critical")[0].model_id == "pricey"
    assert [x.model_id for x in r.route("coding", "critical")] == ["pricey"]  # cheap is below the skill floor


def test_spent_quota_is_skipped_until_it_resets(tmp_path):
    r = router(tmp_path, CHEAP, PRICEY)
    r.quota.mark_exhausted("b", "usage limit reached")
    assert [x.model_id for x in r.route("coding", "high")] == []  # cheap (6) is under the high floor (7)
    r.quota.data["b"]["until"] = time.time() - 1
    assert r.route("coding", "high")[0].model_id == "pricey"


def test_stop_limits_pause_a_tool_until_its_window_resets(tmp_path):
    from orchestrator.quota import budget, codex_windows
    now, later = 1000.0, 9000.0
    limits = {"session": 80, "weekly": 90}
    # session 40% of an 80% stop -> half the budget left; weekly 45% of 90 -> half too
    assert budget([{"kind": "session", "used": 40, "resets_at": later}], limits, now)[0] == 50.0
    # weekly at 91% -> paused until the weekly reset, even though the session window is fine
    left, why, until = budget([{"kind": "session", "used": 10, "resets_at": later},
                               {"kind": "weekly", "used": 91, "resets_at": later + 1}], limits, now)
    assert (left, until) == (0.0, later + 1) and "weekly" in why
    # a window whose reset already passed counts as unused
    assert budget([{"kind": "session", "used": 99, "resets_at": 500}], limits, now)[0] == 100.0
    ev = {"payload": {"rate_limits": {"primary": {"used_percent": 85, "window_minutes": 300, "resets_at": 2000},
                                      "secondary": {"used_percent": 31, "window_minutes": 10080, "resets_at": 5000}}}}
    assert [w["kind"] for w in codex_windows(ev)] == ["session", "weekly"]
    q = QuotaStore(tmp_path / "q.json")
    q.data["codex"] = {"windows": codex_windows(ev)}
    assert q.remaining("codex", now) == 0.0  # session 85% >= 80% stop


def test_waves_and_plan_validation():
    t = lambda i, *d: TaskNode(i, i, "coding", "low", "p", list(d))
    assert waves([t("a"), t("b", "a"), t("c", "a"), t("d", "b", "c")]) == [["a"], ["b", "c"], ["d"]]
    with pytest.raises(ValueError):
        waves([t("a", "b"), t("b", "a")])
    with pytest.raises(ValueError):
        parse_tasks(json.dumps({"name": "x", "tasks": [{"id": "x", "title": "x", "skill": "nope", "complexity": "low", "prompt": "p"}]}), ["coding"])


def test_shipped_models_file_loads_and_every_skill_has_a_route():
    models = load_models(MODELS)
    skills = {s for m in models for s in m.skills}
    for s in skills:
        assert any(m.skills.get(s, 0) >= 8 for m in models), f"no strong model for {s}"


def test_resume_status_reads_reports_left_after_the_orchestrator_closed(tmp_path):
    from orchestrator.resume import resume_context, task_status
    run = tmp_path / ".orchestrate" / "20261214-120000"
    run.mkdir(parents=True)
    tasks = [{"id": i, "title": i.title()} for i in ("rules", "art", "cards")]
    (run / "plan.json").write_text(json.dumps({"goal": "make a board game", "tasks": tasks}))
    (run / "results.json").write_text(json.dumps({"art": {"status": "failed", "error": "cancelled: pane closed"}}))
    (run / "rules.md").write_text("Wrote RULES.md")  # finished after the orchestrator was closed
    assert task_status(run) == {"rules": ("done", "Wrote RULES.md"), "art": ("failed", "cancelled: pane closed"),
                                "cards": ("not finished", "the run was closed before this task finished")}
    goal, ctx = resume_context(tmp_path)
    assert goal == "make a board game" and "Plan ONLY the work that is still left" in ctx


def test_trust_is_saved_once_per_folder(tmp_path):
    from orchestrator import trust
    cfg, agy = tmp_path / "config.toml", tmp_path / "settings.json"
    cfg.write_text('model = "x"\n\n[projects."/Users/me/Code/Old"]\ntrust_level = "trusted"\n')
    agy.write_text(json.dumps({"trustedWorkspaces": ["/users/me/code/new"]}))  # Antigravity is case-sensitive
    folder = tmp_path.__class__("/Users/me/Code/New")
    assert trust.untrusted({"codex", "agy", "claude"}, folder, cfg, agy) == ["codex", "agy"]
    trust.trust(["codex", "agy"], folder, cfg, agy)
    assert trust.untrusted({"codex", "agy"}, folder, cfg, agy) == []
    assert 'model = "x"' in cfg.read_text()  # existing settings untouched


def test_dashboard_note_skips_markdown_headings():
    from orchestrator.ui import short_model, summary_line
    assert summary_line("# Haiku Task Report\n\n- Wrote haiku.txt with 3 lines.\n") == "Wrote haiku.txt with 3 lines."
    assert [short_model(m) for m in ("gpt-6.2-sol", "gemini-4-hydrogen", "haiku")] == ["6.2 Sol", "4 Hydrogen", "Haiku"]


def test_write_sets_overlap_by_file_and_folder():
    from orchestrator.runner import overlaps
    assert overlaps(["assets/"], ["./assets/thumb.png"])
    assert overlaps(["."], ["SCRIPT.md"])  # "." = whole project
    assert not overlaps(["SCRIPT.md"], ["assets/"])
    assert not overlaps([], ["."])  # read-only tasks write nothing
    assert not overlaps([".gitignore"], ["gitignore.md"])


def _fake_run(monkeypatch, tmp_path, verdicts, tasks):
    """Run a plan headlessly with a fake `execute`: tasks sleep briefly, reviews pop `verdicts`."""
    import threading
    import time as _t
    from orchestrator import runner
    from orchestrator.models import ExecutionResult, Route, TaskPlan
    log, active, peak, lock = [], set(), [0], threading.Lock()

    def fake_execute(task_id, cli, model, prompt, workdir, **kw):
        if task_id.endswith("-review"):
            return ExecutionResult(task_id, cli, model, "success", output=json.dumps(verdicts.pop(0)))
        with lock:
            active.add(task_id); peak[0] = max(peak[0], len(active)); log.append((task_id, cli, prompt))
        _t.sleep(0.05)
        with lock:
            active.discard(task_id)
        return ExecutionResult(task_id, cli, model, "success", output=f"did {task_id}")

    from orchestrator.router import Outcomes

    class Router:
        quota = QuotaStore(tmp_path / "q.json")
        outcomes = Outcomes()
        def route(self, skill, complexity):
            return [Route("claude", "opus", "opus", "high", 9), Route("codex", "sol", "sol", "high", 8)]

    monkeypatch.setattr(runner, "execute", fake_execute)
    monkeypatch.setattr(Router.quota, "refresh_live", lambda *a, **k: None)  # never read the real accounts
    for t in tasks:
        t.routes = [Route("codex", "sol", "sol", "medium", 5)]
    res = runner.run_plan(TaskPlan("g", "n", "test", tasks), Router.quota, tmp_path, tmp_path / "run",
                          router=Router(), review_mode="auto")
    return res, log, peak[0]


def test_review_sends_work_back_once_then_passes(monkeypatch, tmp_path):
    task = TaskNode("script", "Write script", "writing", "high", "Write SCRIPT.md", writes=["SCRIPT.md"])
    verdicts = [{"verdict": "fail", "problems": ["intro is missing"], "summary": ""},
                {"verdict": "pass", "problems": [], "summary": ""}]
    res, log, _ = _fake_run(monkeypatch, tmp_path, verdicts, [task])
    assert res["script"].review == "fixed after review"
    assert len(log) == 2 and "intro is missing" in log[1][2]  # the fix attempt got the reviewer's notes
    assert (tmp_path / "run" / "script.review0.json").exists()
    assert (tmp_path / ".gitignore").read_text() == "*\n"  # run logs stay out of git


def test_tasks_writing_the_same_files_never_run_together(monkeypatch, tmp_path):
    t = lambda i, w: TaskNode(i, i, "coding", "low", "p", writes=w)
    _, _, peak = _fake_run(monkeypatch, tmp_path, [], [t("a", ["cards.html"]), t("b", ["cards.html"])])
    assert peak == 1
    _, _, peak = _fake_run(monkeypatch, tmp_path, [], [t("c", ["RULES.md"]), t("d", ["SPIRITS.md"])])
    assert peak == 2  # different files: parallel


def test_tasks_nobody_can_run_and_their_dependents(tmp_path):
    from orchestrator.cli import unrunnable
    from orchestrator.models import Route, TaskPlan
    q = QuotaStore(tmp_path / "q.json")
    q.set("codex", 0.0)
    q.set("claude", 50.0)
    t = lambda i, cli, deps=(): TaskNode(i, i, "coding", "low", "p", depends_on=list(deps),
                                          routes=[Route(cli, "m", "m", "low", 5)] if cli else [])
    plan = TaskPlan("g", "n", "test", [t("art", "codex"), t("sheet", "claude", ["art"]), t("pdf", "claude", ["sheet"]),
                                         t("rules", "claude"), t("voice", None)])
    assert unrunnable(plan, q) == (["art", "voice"], ["sheet", "pdf"])


def test_pane_reports_when_agent_waits_on_you(monkeypatch, tmp_path):
    from orchestrator import panes
    monkeypatch.setattr(panes, "POLL_S", 0)
    monkeypatch.setattr(panes, "STOP_GRACE_S", 0)
    report = tmp_path / "t.md"
    states = iter([{"state": "working"}, {"state": "blocked", "kind": "permission", "msg": "Run ls?"},
                   {"state": "working"}, {"state": "done"}, {"state": "working"}])

    def state(block):
        s = next(states, None)
        if s is None:
            report.write_text("Did it.")  # the agent finally writes its report
            return {"state": "working"}
        return s

    p = panes.RexPanes("t", tmp_path)
    for name, fn in {"open": lambda *a: "b1", "close": lambda *a: None, "alive": lambda b: True,
                     "tail": lambda b: "", "state": state}.items():
        monkeypatch.setattr(p, name, fn)
    seen = []
    res = p.execute("t", "claude", "haiku", "low", "do it", False, report, 60, on_wait=lambda reason, block: seen.append(reason))
    assert res.status == "success"
    assert seen == ["wants permission: Run ls?", None, "stopped without finishing; it may be asking you something", None]

    closed, checks = [], iter([None, None, "session 81% used, stops at 80%"])
    monkeypatch.setattr(p, "close", lambda cli, block: closed.append(block))
    res = p.execute("t2", "codex", "sol", "high", "port it", False, tmp_path / "t2.md", 60,
                    over_limit=lambda: next(checks))
    assert res.error == f"{panes.LIMIT_STOP}: session 81% used, stops at 80%" and closed == ["b1"]

    # a limit warning while the agent works is not the limit; the same text once it has stopped is
    states = iter([{"state": "working"}, {"state": "working"}, {"state": "idle"}])
    monkeypatch.setattr(p, "state", lambda b: next(states))
    monkeypatch.setattr(p, "tail", lambda b: "Approaching weekly limit · resets Dec 17 at 6am")
    res = p.execute("t3", "claude", "sonnet", "high", "go", False, tmp_path / "t3.md", 60)
    assert res.error.startswith("usage limit shown in pane") and next(states, "used up") == "used up"


def test_quota_spent_by_a_run(tmp_path):
    q = QuotaStore(tmp_path / "q.json")
    q.data = {"claude": {"windows": [{"kind": "session", "used": 20}, {"kind": "weekly", "used": 70}]},
              "codex": {"windows": [{"kind": "session", "used": 90}]}, "agy": {"remaining_pct": 50}}
    before = q.used()
    q.data["claude"]["windows"] = [{"kind": "session", "used": 23.5}, {"kind": "weekly", "used": 71}]
    q.data["codex"]["windows"] = [{"kind": "session", "used": 4}]  # the 5h window reset mid-run
    assert q.spent_since(before) == {"claude": {"session": 3.5, "weekly": 1.0}, "codex": {"session": 4.0}}
    assert q.spent_since(q.used()) == {}


def test_track_record_nudges_routing(tmp_path):
    from orchestrator.router import Outcomes
    o = Outcomes(tmp_path / "outcomes.json")
    assert o.adjust("m", "image") == 0
    for _ in range(3):
        o.record("m", "image", "failed")
    assert -2 <= o.adjust("m", "image") < -1  # 3 failures: a strong nudge down, not the full 2 yet
    for _ in range(50):
        o.record("m", "image", "passed")
    assert o.adjust("m", "image") == 2  # capped
    assert Outcomes(tmp_path / "outcomes.json").data == o.data  # saved


def test_failed_report_falls_back_and_is_recorded(monkeypatch, tmp_path):
    from orchestrator import runner
    from orchestrator.models import ExecutionResult, Route, TaskPlan
    from orchestrator.router import Outcomes

    def fake_execute(task_id, cli, model, prompt, workdir, **kw):
        out = "FAILED: generate_image returned HTTP 500" if cli == "agy" else "Saved assets/leaf.png"
        return ExecutionResult(task_id, cli, model, "success", output=out)

    class Router:
        outcomes = Outcomes()
        def route(self, skill, complexity):
            return []

    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a, **k: None)
    monkeypatch.setattr(runner, "execute", fake_execute)
    task = TaskNode("leaf", "Leaf icon", "image", "low", "Draw a leaf", writes=["assets/"],
                    routes=[Route("agy", "gemini-4-hydrogen", "agy-image", "low", 2),
                            Route("codex", "gpt-6.2-sol", "codex-image", "low", 0)])
    res = runner.run_plan(TaskPlan("g", "n", "test", [task]), q, tmp_path, tmp_path / "run", router=Router())
    assert res["leaf"].status == "success" and res["leaf"].model_id == "codex-image"
    assert Router.outcomes.data == {"agy-image|image": {"n": 1, "sum": -1.0},
                                    "codex-image|image": {"n": 1, "sum": 0.3}}


def _slow_execute(log, active, peak, lock, delay=0.1):
    import time as _t
    from orchestrator.models import ExecutionResult

    def fake(task_id, cli, model, prompt, workdir, **kw):
        with lock:
            active.add(task_id); peak[0] = max(peak[0], len(active)); log.append(task_id)
        _t.sleep(delay)
        with lock:
            active.discard(task_id)
        return ExecutionResult(task_id, cli, model, "success", output=f"did {task_id}")
    return fake


def test_two_runs_at_once_share_file_claims(monkeypatch, tmp_path):
    import threading
    from orchestrator import runner
    from orchestrator.models import Route, TaskPlan
    log, active, peak, lock = [], set(), [0], threading.Lock()
    monkeypatch.setattr(runner, "execute", _slow_execute(log, active, peak, lock))
    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a, **k: None)
    claims = runner.Claims()

    def go(name, writes):
        t = TaskNode(name, name, "coding", "low", "p", writes=writes, routes=[Route("codex", "m", "m", "low", 5)])
        runner.run_plan(TaskPlan("g", name, "test", [t]), q, tmp_path, tmp_path / name, claims=claims)

    threads = [threading.Thread(target=go, args=(n, ["cards.html"])) for n in ("game", "character")]
    for th in threads: th.start()
    for th in threads: th.join()
    assert sorted(log) == ["character", "game"] and peak[0] == 1  # same file: one after the other
    assert claims.held == {}


def test_stop_skips_tasks_not_started(monkeypatch, tmp_path):
    import threading
    from orchestrator import runner
    from orchestrator.models import Route, TaskPlan
    log, active, peak, lock = [], set(), [0], threading.Lock()
    stop = threading.Event()
    fake = _slow_execute(log, active, peak, lock)

    def stopping(*a, **k):
        stop.set()  # you type `stop` while the first task runs
        return fake(*a, **k)

    monkeypatch.setattr(runner, "execute", stopping)
    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a, **k: None)
    r = [Route("codex", "m", "m", "low", 5)]
    plan = TaskPlan("g", "n", "test", [TaskNode("rules", "r", "writing", "low", "p", writes=["RULES.md"], routes=r),
                                       TaskNode("cards", "c", "coding", "low", "p", depends_on=["rules"],
                                                writes=["cards.html"], routes=r)])
    res = runner.run_plan(plan, q, tmp_path, tmp_path / "run", stop=stop)
    assert log == ["rules"] and res["cards"].status == "skipped" and res["cards"].error == "stopped by you"


def test_routers_in_one_session_share_quota_and_track_record():
    from orchestrator.cli import _router
    a, b = _router(refresh=False), _router(refresh=False)
    assert a.quota is b.quota and a.outcomes is b.outcomes


def test_stop_ends_a_headless_agent_and_what_it_started(monkeypatch, tmp_path):
    import threading
    import time as _t
    from orchestrator import adapters
    marker = tmp_path / "child-alive"
    # the "agent" starts a child that would write a file after 3s, then waits
    monkeypatch.setitem(adapters.BUILDERS, "codex", lambda *a: ["sh", "-c", f"(sleep 3; touch {marker}) & sleep 30"])
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    t0 = _t.monotonic()
    res = adapters.execute("t", "codex", "m", "p", tmp_path, stop=stop)
    assert res.status == "failed" and res.error.startswith("cancelled") and _t.monotonic() - t0 < 5
    _t.sleep(3.5)
    assert not marker.exists()  # the child went down with it


def test_task_waits_on_another_runs_task(monkeypatch, tmp_path):
    import threading
    import time as _t
    from orchestrator import runner
    from orchestrator.models import ExecutionResult, Route, TaskPlan
    prompts = {}

    def fake(task_id, cli, model, prompt, workdir, **kw):
        prompts[task_id] = (_t.monotonic(), prompt)
        return ExecutionResult(task_id, cli, model, "success", output="did it")

    monkeypatch.setattr(runner, "execute", fake)
    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a, **k: None)
    external = {}
    task = TaskNode("hero", "Hero", "writing", "low", "Write the hero", depends_on=["1/rules"],
                    writes=["HERO.md"], routes=[Route("codex", "m", "m", "low", 5)])

    def finish_rules():
        _t.sleep(1)
        external["1/rules"] = ExecutionResult("rules", "claude", "m", "success", output="Rules: draw 3 cards.")
    threading.Thread(target=finish_rules).start()
    t0 = _t.monotonic()
    res = runner.run_plan(TaskPlan("g", "n", "test", [task]), q, tmp_path, tmp_path / "run", external=external)
    started, prompt = prompts["hero"]
    assert res["hero"].status == "success" and started - t0 >= 0.9  # waited for run 1's rules
    assert "Rules: draw 3 cards." in prompt  # and got its report as context


def test_plan_validation_accepts_other_runs_tasks():
    from orchestrator.planner import waves
    assert waves([TaskNode("hero", "h", "writing", "low", "p", depends_on=["1/rules"])]) == [["hero"]]


def test_rating_a_run_feeds_the_track_record(monkeypatch, tmp_path):
    from orchestrator.cli import _rate
    from orchestrator.models import ExecutionResult, TaskPlan
    from orchestrator.router import Outcomes
    from orchestrator.ui import Board
    import orchestrator.cli as cli
    said = []
    monkeypatch.setattr(cli, "say", said.append)
    q = QuotaStore(tmp_path / "q.json")
    board = Board(q, {})
    plan = TaskPlan("g", "Cards", "t", [TaskNode("rules", "r", "writing", "low", "p"),
                                        TaskNode("art", "a", "image", "low", "p")])

    class Dash:
        pass
    d = Dash(); d.plan = plan
    job = board.add("g"); job["dash"] = d
    job["results"] = {"rules": ExecutionResult("rules", "claude", "sonnet", "success", model_id="claude-sonnet-5-5"),
                      "art": ExecutionResult("art", "codex", "sol", "success", model_id="codex-image")}

    class R:
        outcomes = Outcomes()
    _rate("bad 1 art", board, R)
    assert R.outcomes.data == {"codex-image|image": {"n": 1, "sum": -1.5}}
    _rate("good", board, R)
    assert R.outcomes.data["claude-sonnet-5-5|writing"] == {"n": 1, "sum": 1.0}
    _rate("good 7", board, R)
    assert "No finished run to rate with number 7" in said[-1]


def test_token_readers_find_the_tagged_log(tmp_path):
    import sqlite3
    import time as _t
    from orchestrator import tokens
    tag, since = tokens.new_tag(), _t.time()
    # Claude: a streamed message appears twice; count it once
    (tmp_path / "claude" / "proj").mkdir(parents=True)
    msg = lambda mid, i, o: json.dumps({"type": "assistant", "message": {"id": mid, "usage": {
        "input_tokens": i, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 500, "output_tokens": o}}})
    (tmp_path / "claude" / "proj" / "s.jsonl").write_text("\n".join([
        json.dumps({"type": "user", "message": {"content": f"do it {tag}"}}), msg("a", 5, 1), msg("a", 5, 40), msg("b", 7, 60)]))
    (tmp_path / "claude" / "proj" / "other.jsonl").write_text(msg("z", 999, 999))
    assert tokens.claude(tag, since, tmp_path / "claude") == {"input": 32, "cached": 1000, "output": 100}
    # Codex: the last running total counts
    (tmp_path / "codex" / "2026" / "12" / "14").mkdir(parents=True)
    tc = lambda i, c, o: json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": {"input_tokens": i, "cached_input_tokens": c, "output_tokens": o}}}})
    (tmp_path / "codex" / "2026" / "12" / "14" / "r.jsonl").write_text("\n".join([tag, tc(100, 60, 5), tc(300, 200, 30)]))
    assert tokens.codex(tag, since, tmp_path / "codex") == {"input": 100, "cached": 200, "output": 30}
    # Antigravity: protobuf usage per generation, field 1.4
    def pb(field, payload):  # length-delimited field
        return bytes([field << 3 | 2, len(payload)]) + payload
    def vi(field, v):  # varint field (values < 16384 here)
        return bytes([field << 3]) + (bytes([v]) if v < 128 else bytes([v & 0x7F | 0x80, v >> 7]))
    gen = lambda i, c, o: pb(1, pb(4, vi(2, i) + vi(5, c) + vi(3, o)))
    (tmp_path / "agy").mkdir()
    db = sqlite3.connect(tmp_path / "agy" / "c.db")
    db.execute("create table steps (step_payload blob)")
    db.execute("create table gen_metadata (data blob)")
    db.execute("insert into steps values (?)", (f"prompt {tag}".encode(),))
    db.executemany("insert into gen_metadata values (?)", [(gen(1000, 300, 20),), (gen(200, 900, 7),)])
    db.commit(); db.close()
    assert tokens.agy(tag, since, tmp_path / "agy") == {"input": 1200, "cached": 1200, "output": 27}
    assert tokens.agy("orchestrate-nope", since, tmp_path / "agy") is None
    total = tokens.add({"claude": {"input": 32, "cached": 1000, "output": 100}}, {"codex": {"input": 100, "cached": 0, "output": 30}})
    assert tokens.count(total) == 262 and tokens.count(total, "codex") == 130 and tokens.short(15600) == "15.6k"


def test_voice_drops_whisper_noise_markers(monkeypatch, tmp_path):
    import subprocess
    from orchestrator import voice
    out = subprocess.CompletedProcess([], 0, stdout=" [BLANK_AUDIO]\n Make the thumbnail red. (music)\n", stderr="")
    monkeypatch.setattr(voice.subprocess, "run", lambda *a, **k: out)
    assert voice.transcribe(tmp_path / "x.wav") == "Make the thumbnail red."
    monkeypatch.setattr(voice, "MODEL", tmp_path / "none.bin")
    monkeypatch.setattr(voice.shutil, "which", lambda c: "/bin/" + c)
    assert "speech model" in voice.missing()


def test_planning_says_which_model_and_why_it_moved_on(monkeypatch, tmp_path):
    from orchestrator import planner
    from orchestrator.models import ExecutionResult
    r = router(tmp_path, CHEAP, PRICEY)
    plan = json.dumps({"name": "n", "tasks": [{"id": "a", "title": "A", "prompt": "do a", "skill": "coding",
                                                "complexity": "low", "depends_on": [], "writes": []}]})
    replies = [ExecutionResult("plan", "a", "cheap", "failed", error="usage limit reached"),
               ExecutionResult("plan", "b", "pricey", "success", output=plan)]
    monkeypatch.setattr(planner, "execute", lambda *a, **k: replies.pop(0))
    heard = []
    r.models[0].skills["planning"] = r.models[1].skills["planning"] = 8
    p = planner.build_plan("goal", r, tmp_path, progress=heard.append)
    assert [t.id for t in p.tasks] == ["a"]
    assert heard[0].startswith("planning with ") and "hit its limit" in heard[1] and heard[2].startswith("planning with ")


def test_codex_usage_skips_limit_records_without_numbers(tmp_path):
    from orchestrator.quota import read_codex
    day = tmp_path / "2026" / "12" / "14"; day.mkdir(parents=True)
    ev = lambda rl: json.dumps({"payload": {"type": "token_count", "rate_limits": rl}})
    (day / "rollout.jsonl").write_text("\n".join([
        ev({"limit_id": "codex", "primary": {"used_percent": 94.0, "window_minutes": 300, "resets_at": 1},
            "secondary": {"used_percent": 48.0, "window_minutes": 10080, "resets_at": 2}}),
        ev({"limit_id": "premium", "primary": None, "secondary": None})]))  # newest, but no numbers
    assert [(w["kind"], w["used"]) for w in read_codex(tmp_path)] == [("session", 94.0), ("weekly", 48.0)]


def test_agent_is_stopped_at_the_limit_and_the_next_model_carries_on(monkeypatch, tmp_path):
    from orchestrator import adapters, runner
    from orchestrator.models import ExecutionResult, Route, TaskPlan
    from orchestrator.panes import LIMIT_STOP
    from orchestrator.router import Outcomes

    monkeypatch.setitem(adapters.BUILDERS, "codex", lambda *a: ["sleep", "30"])
    t0 = time.monotonic()
    res = adapters.execute("t", "codex", "sol", "p", tmp_path, over_limit=lambda: "session 81% used, stops at 80%")
    assert res.error.startswith(LIMIT_STOP) and time.monotonic() - t0 < 10  # killed, not waited out

    prompts = []

    def fake_execute(task_id, cli, model, prompt, workdir, **kw):
        prompts.append(prompt)
        if cli == "codex":
            return ExecutionResult(task_id, cli, model, "failed", error=f"{LIMIT_STOP}: session 81% used")
        return ExecutionResult(task_id, cli, model, "success", output="carried on")

    class Router:
        outcomes = Outcomes()
        def route(self, skill, complexity):
            return []

    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a, **k: None)
    monkeypatch.setattr(runner, "execute", fake_execute)
    task = TaskNode("port", "Port D3", "coding", "medium", "Port D3", writes=["scripts/"],
                    routes=[Route("codex", "sol", "gpt-6.2-sol", "medium", 6), Route("claude", "sonnet", "sonnet", "medium", 5)])
    out = runner.run_plan(TaskPlan("g", "n", "test", [task]), q, tmp_path, tmp_path / "run", router=Router())
    assert out["port"].status == "success" and runner.PARTWAY_NOTE in prompts[1] and runner.PARTWAY_NOTE not in prompts[0]
    assert "gpt-6.2-sol|coding" not in Router.outcomes.data  # running out isn't the model's fault


def test_a_big_goal_keeps_the_rest_for_later():
    from orchestrator.planner import parse_tasks
    task = {"id": "d3", "title": "Port D3", "skill": "coding", "complexity": "medium", "prompt": "p",
            "depends_on": [], "read_only": False, "writes": ["scripts/"]}
    assert parse_tasks(json.dumps({"name": "x", "tasks": [task], "later": "D4 and D5. "}), ["coding"])[2] == "D4 and D5."


def test_a_finished_run_shrinks_to_one_line_and_its_clock_stops(tmp_path):
    from rich.console import Console
    from orchestrator.models import ExecutionResult, Route, TaskPlan
    from orchestrator.ui import Board, Dashboard
    board = Board(QuotaStore(tmp_path / "q.json"), {})
    plan = TaskPlan("g", "New game option", "t", [TaskNode("menu", "Menu", "coding", "low", "p",
                                                           routes=[Route("claude", "sonnet", "s", "low", 1)])])
    dash = Dashboard(plan, board.quota, {}, tmp_path, notify=False, board=board, title="1 · x", ref="1")
    dash.started("menu", plan.tasks[0].routes[0])
    dash.finished(ExecutionResult("menu", "claude", "sonnet", "success", output="Done."))
    took = dash.elapsed()
    time.sleep(0.05)
    assert dash.elapsed() == took  # stopped counting
    job = board.add("g"); job.update(dash=dash, state="done")
    board.add("broken goal")["state"] = "failed"  # planning failed: no dashboard
    out = Console(width=100, record=True)
    out.print(board)
    text = out.export_text()
    assert "✓ 1 · New game option: all 1 tasks done · 0s" in text and "⚠ 2 · broken goal · didn't start" in text
    assert "Menu" not in text  # no full panel for finished runs


def test_a_reply_is_answered_and_only_real_work_is_planned(monkeypatch, tmp_path):
    import orchestrator.cli as cli
    from orchestrator.models import ExecutionResult, Route
    from orchestrator.ui import Board
    said, started, prompts = [], [], []
    monkeypatch.setattr(cli, "say", said.append)
    monkeypatch.setattr(cli, "_start", lambda goal, *a, label="", from_phone=False: started.append((goal, label)))
    monkeypatch.setattr(cli, "follow_up_context", lambda w: "")

    class R:
        quota = QuotaStore(tmp_path / "q.json")
        def route(self, skill, complexity):
            return [Route("claude", "haiku", "claude-haiku-5-5", "low", 5)]
    monkeypatch.setattr(cli, "_router", lambda **k: R())
    replies = iter([{"action": "reply", "reply": "Great, nothing to change.", "goal": ""},
                    {"action": "plan", "reply": "", "goal": "Add a confirm dialog before New game discards the save.",
                     "label": "Confirm before New game"},
                    {"action": "reply", "reply": "Two runs going.", "goal": ""}])

    def fake_execute(task_id, cli_, model, prompt, workdir, **kw):
        prompts.append(prompt)
        return ExecutionResult(task_id, cli_, model, "success", output=json.dumps(next(replies)))
    monkeypatch.setattr(cli, "execute", fake_execute)
    spoken = []
    monkeypatch.setattr(cli.voice, "speak", spoken.append)
    board = Board(R.quota, {})
    board.said("Orchestrator", "run 1 ended: should New game ask before discarding the save?")
    for line in ("yes looks good", "yes, do the confirm thing"):
        board.said("You", line)
        cli._triage(line, None, tmp_path, board, None)
    assert started == [("Add a confirm dialog before New game discards the save.", "Confirm before New game")]
    assert "should New game ask" in prompts[1] and "You: yes looks good" in prompts[1]
    assert "Orchestrator: Great, nothing to change." in board.chat
    assert not spoken  # typed messages get written answers only
    cli._triage("how's it going?", None, tmp_path, board, None, spoken=True)  # asked with -v: read aloud too
    assert spoken == ["Two runs going."]


def test_a_finished_run_says_what_it_needs_from_you_and_whats_next():
    from orchestrator.cli import wrap_up
    from orchestrator.models import ExecutionResult, TaskPlan
    plan = TaskPlan("g", "Title check", "t", [TaskNode("title", "Review title screen", "review", "medium", "p")],
                    later="Menu layout and keyboard focus.")
    report = "No defects in the recorded frames.\n\nDetails…\n\n## For you\n1. Is the orbit smooth?\n2. Any black flash?\n"
    text = wrap_up(plan, {"title": ExecutionResult("title", "claude", "sonnet", "success", output=report)})
    assert "**Review title screen**: No defects in the recorded frames." in text
    assert "1. Is the orbit smooth?" in text and "**Next:** Menu layout" in text and "looks good, next" in text
    quiet = wrap_up(TaskPlan("g", "n", "t", plan.tasks), {"title": ExecutionResult(
        "title", "claude", "sonnet", "success", output="Done.\n## For you\nNothing.")})
    assert quiet == "- **Review title screen**: Done."


def test_pasted_images_show_as_numbers_and_reach_agents_as_paths(monkeypatch, tmp_path):
    from orchestrator import ui
    monkeypatch.setattr(ui, "images", [])
    shot = tmp_path / "rex clip.png"; shot.write_bytes(b"")
    escaped = str(shot).replace(" ", "\\ ")
    line = ui.name_images(f"does this look right {escaped} and '{shot}' vs logo.png /no/such.png")
    assert line.count(f"[Image #1: {shot}]") == 2  # same file, same number
    assert ui.hide_paths(line) == "does this look right [Image #1] and [Image #1] vs logo.png /no/such.png"


def test_you_can_let_a_tool_past_its_stop_limit(tmp_path):
    q = QuotaStore(tmp_path / "q.json")
    later = time.time() + 3600
    q.data = {"codex": {"windows": [{"kind": "session", "used": 85.0, "resets_at": later}], "note": "live"},
              "agy": {"windows": [{"kind": "weekly", "used": 100.0, "resets_at": later}], "note": "live"}}
    assert q.remaining("codex") == 0 and q.held_back() == ["codex"]  # agy is really out: allow can't help it
    q.allow("codex")
    assert q.remaining("codex") == 15.0 and q.held_back() == []
    q.allow("agy")
    assert q.remaining("agy") == 0


def test_opening_a_file_needs_no_agent(monkeypatch, tmp_path):
    import orchestrator.cli as cli
    from orchestrator.models import ExecutionResult, Route
    from orchestrator.ui import Board
    (tmp_path / "docs").mkdir(); (tmp_path / "docs" / "production.md").write_text("# guide")
    said, started, opened = [], [], []
    monkeypatch.setattr(cli, "say", said.append)
    monkeypatch.setattr(cli, "_start", lambda *a, **k: started.append(a))
    monkeypatch.setattr(cli, "follow_up_context", lambda w: "")
    monkeypatch.setattr(cli.subprocess, "run", lambda argv, **k: opened.append(argv))

    class R:
        quota = QuotaStore(tmp_path / "q.json")
        def route(self, skill, complexity):
            return [Route("codex", "gpt-6-luna", "gpt-6-luna", "low", 5)]
    monkeypatch.setattr(cli, "_router", lambda **k: R())
    monkeypatch.setattr(cli, "execute", lambda *a, **k: ExecutionResult("triage", "codex", "luna", "success", output=json.dumps(
        {"action": "open", "reply": "", "goal": "", "label": "", "open": ["docs/production.md", "nope.md"]})))
    cli._triage("open the file", None, tmp_path, Board(R.quota, {}), None)
    assert opened == [["open", str(tmp_path / "docs" / "production.md")]] and not started
    assert any("couldn't find nope.md" in str(s) for s in said)


def test_max_mode_picks_the_best_model_at_top_effort(tmp_path):
    r = router(tmp_path, CHEAP, PRICEY)
    assert r.route("coding", "low")[0].model_id == "cheap"
    r.max_mode = True
    best = r.route("coding", "low")[0]
    assert best.model_id == "pricey" and best.effort == "xhigh"


def test_final_check_waits_on_the_whole_plan():
    from orchestrator.planner import final_check
    t = lambda i, ro=False, deps=(): TaskNode(i, i, "coding", "medium", "p", depends_on=list(deps), read_only=ro)
    assert final_check([t("a"), t("b")], "g", max_mode=False) is None  # too small for normal mode
    check = final_check([t("a"), t("b"), t("c")], "g", max_mode=False)
    assert check.depends_on == ["a", "b", "c"] and check.read_only and "Don't change anything" in check.prompt
    fixer = final_check([t("a")], "g", max_mode=True)
    assert not fixer.read_only and fixer.writes == ["."] and "Fix the problems" in fixer.prompt
    assert final_check([t("a"), t("b"), t("c"), t("it", deps="abc")], "g", max_mode=True) is None  # already has one
    assert final_check([t("r", ro=True)], "g", max_mode=True) is None  # nothing changed files


def test_commands_start_with_dashes_so_words_stay_messages(monkeypatch, tmp_path):
    import argparse
    import orchestrator.cli as cli
    from orchestrator.ui import Board
    said, opened = [], []
    monkeypatch.setattr(cli, "say", said.append)
    monkeypatch.setattr(cli, "_open", lambda targets, w: opened.append(targets))
    q = QuotaStore(tmp_path / "q.json")

    class R:
        quota = q
    a = argparse.Namespace(max=False)
    board = Board(q, {})
    cli._command("--max", a, tmp_path, board, R)
    assert a.max and "Max mode" in str(said[-1])
    q.allow("codex")
    cli._command("--normal", a, tmp_path, board, R)
    assert not a.max and not q.allowed
    cli._command('--open "docs/my guide.md" https://x.io', a, tmp_path, board, R)
    assert opened == [["docs/my guide.md", "https://x.io"]]
    cli._command("--nope", a, tmp_path, board, R)
    assert "No command --nope" in str(said[-1])


def test_phone_messages_go_where_they_belong(monkeypatch, tmp_path):
    from orchestrator import phone
    monkeypatch.setattr(phone, "D", tmp_path)
    monkeypatch.setattr(phone, "ORCH", tmp_path / "orch")
    monkeypatch.setattr(phone, "ROUTES", tmp_path / "routes")
    typed = []
    monkeypatch.setattr(phone.subprocess, "run", lambda argv, **k: typed.append(argv) or type("R", (), {"returncode": 0})())
    # a reply to a Claude session's message: its Stop hook reads the reply file
    (tmp_path / "abc.pid").write_text(str(os.getpid()))  # its hook is waiting
    phone.deliver("session abc", "use the blue one")
    assert (tmp_path / "abc.reply").read_text() == "text\nuse the blue one"
    phone.deliver("session abc", "continue", button=True)
    assert (tmp_path / "abc.reply").read_text().startswith("go\n")
    (tmp_path / "abc.pid").unlink()  # no longer waiting: typed into its pane, or an error if none
    phone.deliver("session abc b9", "go on")
    assert ["rex", "send", "-b", "b9", "-s", "b9", "go on"] in typed
    with pytest.raises(RuntimeError):
        phone.deliver("session abc", "go on")
    # a reply to an agent waiting in a pane: typed in, then Enter
    phone.deliver("pane b1", "2")
    assert ["rex", "send", "-b", "b1", "-s", "b1", "2"] in typed and ["rex", "send-key", "-b", "b1", "-s", "b1", "enter"] in typed
    # a new message: the running orchestrator's front desk (this test process stands in for it)
    inbox = phone.register(tmp_path / "proj")
    assert phone.deliver("new", "make the logo bigger") == ""
    assert phone.deliver("orch 999999", "and darker") == ""  # that one exited: the live one gets it
    assert phone.take(inbox) == ["make the logo bigger", "and darker"] and phone.take(inbox) == []
    phone.unregister()
    assert (tmp_path / "orch" / "last").read_text() == str(tmp_path / "proj")


def test_allow_button_on_the_phone_allows_and_continues(monkeypatch, tmp_path):
    import argparse
    import orchestrator.cli as cli
    from orchestrator import phone
    from orchestrator.ui import Board
    monkeypatch.setattr(phone, "ORCH", tmp_path / "orch")
    monkeypatch.setattr(phone, "ROUTES", tmp_path / "routes")
    monkeypatch.setattr(phone, "config", lambda: {"TELEGRAM_CHAT_ID": "7", "TELEGRAM_TOKEN": "t"})
    monkeypatch.setattr(phone, "where", lambda block="": "📍 here")
    calls = []
    monkeypatch.setattr(phone, "api", lambda method, **p: calls.append((method, p)) or {"result": {"message_id": 41}})
    q = QuotaStore(tmp_path / "q.json")
    monkeypatch.setattr(q, "held_back", lambda: ["codex"])
    # the run's end message carries the button, routed back to this orchestrator
    inbox = phone.register(tmp_path)
    phone.send("⚠ 1 · README: stopped", f"orch {os.getpid()}", buttons=cli._allow_buttons(q))
    keyboard = calls[-1][1]["reply_markup"]["inline_keyboard"]
    assert keyboard == [[{"text": "Allow Codex and continue", "callback_data": "--allow codex"}]]
    # the tap reaches the listener, which hands it to this orchestrator's inbox
    phone.handle({"callback_query": {"id": "c", "data": "--allow codex",
                                     "message": {"message_id": 41, "chat": {"id": 7}}}}, "7")
    assert phone.take(inbox) == ["--allow codex"]
    phone.unregister()
    # the orchestrator allows Codex and continues the last run
    started, sent = [], []
    monkeypatch.setattr(cli, "_router", lambda refresh=True: type("R", (), {"quota": q})())
    monkeypatch.setattr(cli, "say", lambda *x: None)
    monkeypatch.setattr(cli, "_start", lambda goal, *x, **k: started.append((goal, k)))
    monkeypatch.setattr(cli, "_to_phone", lambda text, buttons=(): sent.append(text))
    cli._phone_command("--allow codex", argparse.Namespace(max=False), tmp_path, Board(q, {}), None)
    assert "codex" in q.allowed and started == [("", {"from_phone": True})] and "Continuing" in sent[0]


def test_failing_check_goes_back_to_agents_until_it_passes(monkeypatch, tmp_path):
    import argparse
    from orchestrator import cli
    goals = []
    def fake_run_goal(goal, a, router, workdir):
        goals.append(goal)
        (workdir / "fixed").write_text("")
        return 0
    monkeypatch.setattr(cli, "run_goal", fake_run_goal)
    a = argparse.Namespace(check="test -f fixed", timeout=1, plan_file=None, batches=1)
    assert cli.check_and_fix(a, None, tmp_path) == 0
    assert len(goals) == 1 and "`test -f fixed`" in goals[0] and "don't delete, skip or weaken" in goals[0]
    goals.clear()
    a.check = "false"
    assert cli.check_and_fix(a, None, tmp_path) == 1 and len(goals) == cli.CHECK_FIXES


def test_compare_resumes_the_single_session_until_the_check_passes(monkeypatch, tmp_path):
    import subprocess
    from orchestrator import compare
    repo, bin_ = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir(), bin_.mkdir()
    for cmd in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *cmd], cwd=repo, check=True)
    fake = bin_ / "claude"  # makes the fix only when resumed, so the check has to send it back once
    fake.write_text('#!/bin/sh\ncase "$*" in *--resume*) touch ok;; esac\necho \'{"session_id": "s1"}\'\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setattr(compare, "orchestrated", lambda goal, cmd, wt, t: {"check": False, "tokens": {}})
    assert compare.main(["goal", "--check", "test -f ok", "--workdir", str(repo)]) == 0
    result = json.loads(next((repo / ".orchestrate").glob("compare-*/result.json")).read_text())
    assert result["single"]["check"] is True and "1 file changed" in result["single"]["changes"]
    assert result["orchestrator"]["check"] is False


def test_startup_shows_the_last_run_in_a_line_not_its_whole_goal(tmp_path):
    from orchestrator.resume import banner
    assert banner(tmp_path) == ("No runs here yet.", "", "finds the next work in the repo")
    run = tmp_path / ".orchestrate" / "20261216-120000"
    run.mkdir(parents=True)
    (run / "plan.json").write_text(json.dumps({"name": "Draft follow-up", "goal": "word " * 400, "later": "more " * 100,
                                               "tasks": [{"id": "a", "title": "A"}]}))
    (run / "a.md").write_text("done")
    last, next_, enter = banner(tmp_path)
    assert last == "Last run: Draft follow-up · 1/1 tasks done" and next_.startswith("Next: more") and enter == "does that"
    assert len(next_) < 80


def test_reviewer_is_never_weaker_than_the_writer(monkeypatch, tmp_path):
    import threading
    from orchestrator import runner
    from orchestrator.models import ExecutionResult
    from orchestrator.ui import PlainLog
    writer = ModelProfile("opus", "claude", "opus", cost=4, skills={"coding": 9.5, "review": 9.5})
    weak = ModelProfile("sol", "codex", "sol", cost=2, skills={"coding": 9, "review": 8})
    strong = ModelProfile("astra", "codex", "astra", cost=5, skills={"coding": 9.5, "review": 9.5})
    verdict = '{"verdict": "pass", "problems": [], "summary": ""}'
    monkeypatch.setattr(runner, "execute", lambda tid, cli, model, *a, **k:
                        ExecutionResult(tid, cli, model, "success", output=verdict))
    monkeypatch.setattr(runner.tokens, "read", lambda *a: None)
    node = TaskNode("t", "T", "coding", "high", "p")
    done = ExecutionResult("t", "claude", "opus", "success", output="did it", model_id="opus")
    for models, expect in (([writer, weak, strong], "codex/astra"),  # the strong other vendor
                           ([writer, weak], "claude/opus")):  # none: a fresh session of an equal model, not sol
        r = router(tmp_path, *models)
        run = runner._Run(r.quota, tmp_path, tmp_path, False, 60, None, PlainLog(), r, "auto", threading.Event(), {})
        assert run.review(node, done, 0)["reviewer"] == expect


def test_two_vendors_try_and_the_check_picks_the_winner(monkeypatch, tmp_path):
    import subprocess
    import threading
    from orchestrator import runner
    from orchestrator.models import ExecutionResult, Route
    from orchestrator.ui import PlainLog
    proj = tmp_path / "proj"
    proj.mkdir()
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=proj, check=True,
                                    capture_output=True)
    git("init", "-q"); (proj / "README").write_text("hi\n"); git("add", "."); git("commit", "-qm", "start")
    (proj / "notes.txt").write_text("uncommitted\n")  # an attempt must see your uncommitted work too
    seen = []
    def fake_execute(tid, cli, model, prompt, workdir, **kw):
        seen.append((cli, (workdir / "notes.txt").read_text()))
        (workdir / "answer.txt").write_text("42\n" if cli == "claude" else "41\n")
        return ExecutionResult(tid, cli, model, "success", output=f"{cli} did it")
    monkeypatch.setattr(runner, "execute", fake_execute)
    monkeypatch.setattr(runner.tokens, "read", lambda *a: None)
    r = router(tmp_path, ModelProfile("sol", "codex", "sol", cost=2, skills={"coding": 9}),
               ModelProfile("opus", "claude", "opus", cost=4, skills={"coding": 9}))
    run = runner._Run(r.quota, proj, proj / ".orchestrate" / "run", False, 60, None, PlainLog(), r, "auto",
                      threading.Event(), {})
    run.run_dir.mkdir(parents=True)
    run.check = "grep -q 42 answer.txt"
    node = TaskNode("t", "T", "coding", "high", "p", writes=["answer.txt"])
    node.routes = [Route("codex", "sol", "sol", "high", 9), Route("claude", "opus", "opus", "high", 8)]
    assert run.wants_tries(node)
    res = run.tries(node, "p")
    assert res.cli == "claude" and (proj / "answer.txt").read_text() == "42\n"  # codex ranked first but failed
    assert sorted(seen) == [("claude", "uncommitted\n"), ("codex", "uncommitted\n")]
    assert not list((proj / ".orchestrate" / "run" / "tries").glob("*/answer.txt"))  # copies cleaned up
    assert "orchestrate" not in subprocess.run(["git", "worktree", "list"], cwd=proj, capture_output=True,
                                               text=True).stdout.split("\n", 1)[-1]
    run.check = ""
    assert not run.wants_tries(node)  # no test command: one attempt as before


def test_planner_test_command_must_run_without_a_shell():
    from orchestrator.planner import plan_check
    assert plan_check('{"check": "uv run pytest -q"}') == "uv run pytest -q"
    assert plan_check('{"check": "cd app && npm test"}') == ""
    assert plan_check('{"tasks": []}') == ""


def test_slash_runs_your_skill_or_the_film_only_when_typed(monkeypatch, tmp_path):
    import orchestrator.cli as cli
    from orchestrator.models import Route
    from orchestrator.ui import Board
    (tmp_path / "skills" / "design").mkdir(parents=True)
    (tmp_path / "skills" / "design" / "SKILL.md").write_text("---\nname: design\n---\n")
    monkeypatch.setattr(cli, "SKILLS", tmp_path / "skills")
    monkeypatch.setattr(cli, "say", lambda *a: None)
    monkeypatch.setattr(cli, "in_rex", lambda: True)
    opened = []
    monkeypatch.setattr(cli, "_rex", lambda *args: opened.append(args))
    monkeypatch.setattr(cli.sys, "argv", ["/bin/orchestrate"])

    class R:
        quota = QuotaStore(tmp_path / "q.json")
        def route(self, skill, complexity):
            return [Route("codex", "astra", "astra", "xhigh", 9), Route("claude", "fable", "fable", "xhigh", 8)]
    monkeypatch.setattr(cli, "_router", lambda **k: R())
    board = Board(R.quota, {})
    assert "running in its own tab" in cli._skill("/design a load balancer", tmp_path, board)
    title, argv = opened[-1][2], opened[-1][opened[-1].index("--") + 1:]
    assert title == "/design" and argv[0] == "claude" and "fable" in argv and argv[-1] == "/design a load balancer"
    assert "No skill /deploy" in cli._skill("/deploy now", tmp_path, board) and len(opened) == 1
    (tmp_path / "skills" / "notify").mkdir()
    (tmp_path / "skills" / "notify" / "SKILL.md").write_text("---\nname: notify\n---\n")
    assert "messages your phone itself" in cli._skill("/notify on", tmp_path, board) and len(opened) == 1
    assert "/notify" not in cli._skill("/deploy now", tmp_path, board)  # not offered here
    cli._skill("/film 7", tmp_path, board)
    assert opened[-1][2] == "/film" and opened[-1][-3:] == ("/bin/orchestrate", "film", "7")
    assert "/film 7 builds video 7" in cli._skill("/film next one", tmp_path, board) and len(opened) == 2
    assert not cli.SKILL_CALL.match("/tmp/shot.png what is this") and not cli.SKILL_CALL.match("/Users/me/a.png")
    from orchestrator.planner import PLAN_PROMPT
    assert "Spec first" not in PLAN_PROMPT  # design is /design's job, run only when you type it


def test_effort_switches_mode_like_claude_code(monkeypatch):
    import argparse
    import orchestrator.cli as cli
    monkeypatch.setattr(cli, "say", lambda *a: None)
    a, ran = argparse.Namespace(max=False), []
    assert "Effort: normal" in cli._effort("/effort", a, ran.append) and not ran
    assert cli._effort("/effort max", a, ran.append) == "Effort: max, for runs you start from now on."
    assert ran == ["--max"] and cli.SKILL_CALL.match("/effort max").group(1) == "effort"


def test_each_orchestrator_has_its_own_topic(monkeypatch, tmp_path):
    import urllib.error
    from orchestrator import phone
    for name, val in [("D", tmp_path), ("ORCH", tmp_path / "orch"), ("ROUTES", tmp_path / "routes"),
                      ("TOPICS", tmp_path / "topics.json")]:
        monkeypatch.setattr(phone, name, val)
    monkeypatch.setattr(phone, "config", lambda: {"TELEGRAM_CHAT_ID": "7", "TELEGRAM_TOKEN": "x"})
    monkeypatch.setattr(phone, "where", lambda block="": "📍 here")
    calls, gone = [], set()

    def api(method, **p):
        calls.append((method, p))
        if method == "createForumTopic":
            return {"result": {"message_thread_id": 40 + len([c for c in calls if c[0] == method])}}
        if p.get("message_thread_id") in gone:
            raise urllib.error.HTTPError("u", 400, "message thread not found", {}, None)
        return {"result": {"message_id": len(calls)}}
    monkeypatch.setattr(phone, "api", api)
    proj = tmp_path / "faceless-yt"
    inbox = phone.register(proj)
    phone.send("planning"); phone.send("done")
    made = [p for m, p in calls if m == "createForumTopic"]
    assert made == [{"chat_id": "7", "name": "faceless-yt"}]  # made once, named after the folder
    assert [p.get("message_thread_id") for m, p in calls if m == "sendMessage"] == [41, 41]
    gone.add(41); phone.send("again")  # you deleted the topic: it's made again
    assert calls[-1][1]["message_thread_id"] == 42 and phone._topics() == {str(proj): 42}

    calls.clear()  # you write in that topic: it goes to that project's orchestrator, answered in the topic
    phone.handle({"message": {"chat": {"id": 7}, "message_id": 5, "text": "make it shorter",
                              "is_topic_message": True, "message_thread_id": 42}}, "7")
    assert phone.take(inbox) == ["make it shorter"] and calls[-1][0] == "setMessageReaction"
    phone.handle({"message": {"chat": {"id": 7}, "message_id": 6, "text": "/new nowhere hi"}}, "7")
    assert "no project folder named nowhere" in calls[-1][1]["text"] and "message_thread_id" not in calls[-1][1]
    phone.WORKDIR = None
    phone.unregister()
