import json
import sqlite3


import pytest

from orchestrator import cli, runner, pipeline, film
from orchestrator.models import ExecutionResult
from orchestrator.router import TaskRouter, load_models
from orchestrator.quota import QuotaStore


def task(key, deps=()):
    return dict(id=key, prompt="Do the work", title=key, skill="coding", complexity="high",
                depends_on=list(deps), writes=[key], outputs=[key], provider="codex")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    q = QuotaStore(tmp_path / "quota.json")
    monkeypatch.setattr(q, "refresh_live", lambda *a: None)
    router = TaskRouter(load_models(cli.MODELS), q, usable=lambda cli: True)
    monkeypatch.setattr(cli, "_router", lambda **kw: router)
    monkeypatch.setattr(runner.tokens, "read", lambda *a: None)
    path = tmp_path / "tasks.json"
    (tmp_path / "spec").write_text("spec")
    path.write_text(json.dumps(dict(name="test", inputs=["spec"], tasks=[
        task("one"), task("two", ["one"]), task("three", ["two"]), task("other", ["one"])])))
    calls = []
    verdicts = {}

    def execute(key, provider, model, prompt, root, **kw):
        if key.endswith("-review"):
            verdict = verdicts.get(key[:-7], "pass")
            if verdict == "missing":
                verdict = "pass"
            output = json.dumps(dict(verdict=verdict, problems=["broken"] if verdict == "fail" else [], summary=""))
        else:
            assert provider == "codex"
            calls.append(key)
            if verdicts.get(key) != "missing":
                (root / key).write_text("data")
            output = "completed"
        return ExecutionResult(key, provider, model, "success", output=output)

    monkeypatch.setattr(runner, "execute", execute)
    return lambda *args: cli.main(["pipeline", str(path), "--workdir", str(tmp_path), *args]), calls, verdicts


def test_replay_and_invalidation(setup, tmp_path):
    run, calls, _ = setup
    assert run("--dry-run") == 0 and not calls and not (tmp_path / ".orchestrate").exists()
    assert run() == 0 and len(calls) == 4
    calls.clear()
    assert run() == 0 and not calls
    (tmp_path / "two").write_text("modified")
    assert run() == 0 and calls == ["two", "three"]
    calls.clear()
    assert run("--restart", "other") == 0 and calls == ["other"]
    calls.clear()
    (tmp_path / "spec").write_text("new spec")
    assert run() == 0 and len(calls) == 4
    assert run("--check", "/usr/bin/false") == 1


@pytest.mark.parametrize("verdict", ["fail", "unusable"])
def test_bad_review_halts_downstream(setup, verdict):
    run, calls, verdicts = setup
    verdicts["two"] = verdict
    assert run() == 1 and "three" not in calls
    assert calls.count("two") == (2 if verdict == "fail" else 1)
    calls.clear()
    verdicts.clear()
    assert run() == 0 and calls == ["two", "three"]


def test_missing_artifact(setup, monkeypatch, tmp_path):
    run, calls, verdicts = setup
    verdicts["one"] = "missing"
    # A reviewer passing the task cannot override a missing artifact.
    assert run() == 1 and calls == ["one", "one"]


def test_validation(tmp_path):
    router = TaskRouter(load_models(cli.MODELS), QuotaStore(tmp_path / "q"), usable=lambda c: True)
    for changes in ({"id": "../one"}, {"outputs": ["../escape"]}, {"depends_on": ["7/thing"]},
                    {"read_only": "true"}, {"writes": "file"}, {"outputs": [""]}):
        with pytest.raises(ValueError):
            pipeline.recipe({"tasks": [{**task("one"), **changes}]}, tmp_path, router)
    assert runner.overlaps(["Src/../Lib"], ["lib/x"])
    assert runner.overlaps(["src/*.py"], ["src/abc.py"])
    assert not runner.overlaps(["lib/ab"], ["lib/abc"])


def build_film(root):
    v = root / "videos/8"
    v.mkdir(parents=True)
    (v / "meta.json").write_text(json.dumps(dict(direction={"shots": [{}, {}]}, sections=[{}, {}])))
    f = film.Film(root, 8, root)
    for name in f.plan()["inputs"][1:]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    return f


def test_film_dry_run_and_ready_gate(tmp_path, setup, monkeypatch):
    f = build_film(tmp_path)
    monkeypatch.setenv("FYT_LOOP_HOME", str(tmp_path))
    args = ["film", "8", "--workdir", str(tmp_path)]
    assert cli.main(args + ["--dry-run"]) == 0
    f.db.parent.mkdir(parents=True)
    with sqlite3.connect(f.db) as conn:
        conn.execute("create table loop(video_id, state)")
        conn.execute("insert into loop values(8,'scripting')")
    assert cli.main(args) == 1
    assert cli.main(["film", "--dry-run"]) == 1
    with sqlite3.connect(f.db) as conn:
        conn.execute("UPDATE loop SET state='ready'")
    assert cli.main(["film", "--dry-run", "--workdir", str(tmp_path)]) == 0
    tasks = {t["id"]: t for t in f.plan()["tasks"]}
    assert all(t["provider"] == "codex" for t in tasks.values())
    assert tasks["export"]["depends_on"] == ["section-0", "section-1"]
    assert tasks["audit"]["depends_on"] == ["export", "covers"]
    assert not setup[1]


def test_master_gate(tmp_path, monkeypatch):
    f = build_film(tmp_path)
    work = tmp_path / f.work
    work.mkdir(parents=True)
    (work / "words.json").write_text(json.dumps(dict(duration=60, words=[{}], sections=[{}, {}])))
    for letter in "ab":
        (tmp_path / f.video / f"thumb-{letter}.jpg").write_text(letter)
    streams = [dict(codec_type="video", width=1920, height=1080, duration=73),
               dict(codec_type="audio", duration=73)]
    monkeypatch.setattr(film, "streams", lambda p: streams if p.suffix == ".mp4" else
                        [dict(codec_name="mjpeg", width=1280, height=720)])
    stats = {"input_i": "-14", "input_tp": "-1.6"}
    monkeypatch.setattr(film.subprocess, "run", lambda *a, **kw: type("Result", (), {"stderr": json.dumps(stats)}))
    f.verify()
    stats["input_tp"] = "-0.1"
    with pytest.raises(ValueError, match="peak"):
        f.verify()
    streams[1]["duration"] = 4
    with pytest.raises(ValueError, match="length"):
        f.verify()


@pytest.mark.parametrize("limit,repeat,expected", [(1, False, 2), (2, False, 0), (2, True, 2)])
def test_bounded_goals(tmp_path, setup, monkeypatch, limit, repeat, expected):
    from orchestrator.models import TaskNode, TaskPlan
    contexts = []

    def plan(goal, router, root, file, level, context, **kw):
        contexts.append(context)
        key = "one" if repeat or len(contexts) == 1 else "two"
        t = TaskNode(key, key, "coding", "high", key,
                     routes=[r for r in router.route("coding", "high") if r.cli == "codex"])
        return TaskPlan(goal, "batch", "fixture", [t], "build two" if key == "one" else "")

    monkeypatch.setattr(cli, "build_plan", plan)
    monkeypatch.setattr(cli, "rex_status", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "follow_up_context", lambda root: "")
    code = cli.main(["run", "goal", "--headless", "-y", "--workdir", str(tmp_path), "--batches", str(limit)])
    assert code == expected
    assert setup[1] == (["one", "two"] if not expected else ["one"])
    if limit > 1:
        assert "build two" in contexts[-1]


def test_process_lock(setup, tmp_path):
    import fcntl
    folder = tmp_path / ".orchestrate"
    folder.mkdir()
    with (folder / "pipeline.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert setup[0]() == 1
        assert not setup[1]


def test_film_recipe_complete_replay(tmp_path, setup, monkeypatch):
    f = build_film(tmp_path)
    monkeypatch.setenv("FYT_LOOP_HOME", str(tmp_path))
    monkeypatch.setattr(film.Film, "ready", lambda self: None)
    audio = []
    monkeypatch.setattr(film.Film, "bridge", lambda self, op: audio.append(op))
    monkeypatch.setattr(film.Film, "verify", lambda self: None)
    tasks = {t["id"]: t for t in f.plan()["tasks"]}
    calls = []
    original = runner.execute

    def produce(key, provider, model, prompt, root, **kw):
        if key.endswith("-review"):
            return original(key, provider, model, prompt, root, **kw)
        assert provider == "codex"
        calls.append(key)
        for name in tasks[key]["outputs"] + tasks[key].get("tracked", []):
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fixture")
        return ExecutionResult(key, provider, model, "success", output="done")

    monkeypatch.setattr(runner, "execute", produce)
    args = ["film", "8", "--workdir", str(tmp_path)]
    assert cli.main(args) == 0 and set(calls) == set(tasks)
    calls.clear()
    assert cli.main(args) == 0 and not calls
    assert cli.main(args + ["--restart", "covers"]) == 0
    assert calls == ["covers", "audit"] and audio == ["audio"]


def test_atomic_on_failure(tmp_path):
    from orchestrator.storage import atomic_json
    path = tmp_path / "item.json"
    atomic_json(path, {"old": 1})
    with pytest.raises(TypeError):
        atomic_json(path, {"bad": object()})
    assert json.loads(path.read_text()) == {"old": 1}
    assert list(tmp_path.iterdir()) == [path]


def test_quota_pause_only_for_known_reset(setup, tmp_path, capsys):
    import time
    router = cli._router()
    reset = int(time.time()) + 600
    router.quota.data["codex"] = {"until": reset}
    assert setup[0]() == 75 and not setup[1]
    assert f"ORCHESTRATE_RESUME_AT={reset + 60}" in capsys.readouterr().out
    router.quota.data["codex"] = {"remaining_pct": 0}
    assert setup[0]() == 1 and not setup[1]
