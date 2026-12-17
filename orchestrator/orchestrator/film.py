"""Not to Scale production recipe. The owner reviews local exports before any delivery."""
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess


def ready_video(home):
    db = (home / "repo/state/fyt.db").resolve()
    if not db.is_file():
        raise ValueError(f"Friday loop database not found at {db}")
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        rows = conn.execute("SELECT video_id FROM loop WHERE state='ready'").fetchall()
    if not rows:
        raise ValueError("No ready Friday brief. Finish script import in the upgraded weekly loop first.")
    if len(rows) > 1:
        raise ValueError(f"Multiple briefs ready. Specify a video number from {[r[0] for r in rows]}")
    return int(rows[0][0])


class Film:
    final = ("audit",)  # screening waits until the master passes its gates and review
    rounds = 2  # automatic rebuild rounds before a failing master is reported

    def __init__(self, root, number, home):
        if number <= 0:
            raise ValueError("video number must be positive")
        self.root, self.n = root, number
        self.db = (home / "repo/state/fyt.db").resolve()
        self.video = f"videos/{number}"
        self.work = f"work/{number}"
        self.review = f"experiments/fullanim/v{number}/notes/review-480p.json"
        self.meta = json.loads((root / self.video / "meta.json").read_text())
        if not isinstance(self.meta, dict):
            raise ValueError("expected a metadata object")
        self.sections = self.meta.get("sections")
        plan = self.meta.get("direction")
        if (not isinstance(self.sections, list) or not self.sections or not isinstance(plan, dict)
                or not isinstance(plan.get("shots"), list) or len(plan["shots"]) != len(self.sections)):
            raise ValueError("need the Friday script import with a key shot per section")
        self.quick = self.meta.get("kind") == "quick"
        self.base = int(self.meta["flagship"]) if self.quick else number

    def ready(self):
        with sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True) as conn:
            row = conn.execute("SELECT state FROM loop WHERE video_id=?", (self.n,)).fetchone()
        if row != ("ready",):
            raise ValueError(f"video {self.n} is not ready in {self.db}")
        for program in ("ffprobe", "ffmpeg"):
            if not shutil.which(program):
                raise ValueError(f"{program} is missing")
        branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=self.root, text=True).strip()
        if branch != f"video-{self.n}":
            raise ValueError(f"expected branch video-{self.n}, found {branch}")
        self.bridge("check")

    def bridge(self, operation, capture=False):
        # Use the film checkout's own dependencies and rules, never import them into the general CLI.
        helper = Path(__file__).with_name("film_audio.py")
        return subprocess.run([str(self.root / ".venv/bin/python"), "-", operation, str(self.n), str(self.db)],
                              input=helper.read_text(), text=True, cwd=self.root, check=True, timeout=3600,
                              stdout=subprocess.PIPE if capture else None).stdout

    def gates(self):
        """{section id: why} for sections of the master that miss check.py's pace, fill or near-black targets."""
        return failures(json.loads(self.bridge("gates", capture=True).strip().splitlines()[-1]))

    def must_fix(self):
        """{task id: [issue]} from the independent 480p review. Should-fix items and nits never rebuild."""
        data = json.loads((self.root / self.review).read_text())
        issues = data.get("must_fix") if isinstance(data, dict) else None
        if not isinstance(issues, dict) or not all(isinstance(v, list) for v in issues.values()):
            raise ValueError(f"{self.review}: expected {{\"must_fix\": {{task id: [issue, ...]}}}}")
        allowed = {f"section-{i}" for i in range(len(self.sections))} | {"export"}
        return {k: [str(i) for i in v] for k, v in issues.items() if k in allowed and v}

    def rebuilds(self, results):
        """{task id: what to fix} once a master exists: the gates, plus must-fix issues of a finished review."""
        if getattr(results.get("export"), "status", "") != "success":
            return {}
        redo = {k: [v] for k, v in self.gates().items()}
        if getattr(results.get("watch"), "status", "") == "success":
            for key, issues in self.must_fix().items():
                redo.setdefault(key, []).extend(issues)
        return {k: "\n".join(f"- {i}" for i in v) for k, v in redo.items()}

    def prepare(self, task):
        if task.id == "layout":
            self.bridge("audio")

    def plan(self):
        n, v, w = self.n, self.video, self.work
        code = f"experiments/fullanim/v{n}"
        mod = f"{code}/v{n}"
        notes = f"{code}/notes"
        inputs = [f"{v}/meta.json", f"{v}/script.md", f"{v}/factcheck.json", "docs/full-animation.md",
                  ".claude/commands/fyt-animate.md"]
        tasks = []
        common = (
            f"Not to Scale, film {n}. Only perform the named step. Use {v}/meta.json direction, script and "
            "supported claims as data. Use the corresponding craft rules of .claude/commands/fyt-animate.md "
            f"with ARGUMENTS={n}. Keep Pip, one orange focus per scene, original compositions and true word timing. "
            f"Use this video's own night palette and motif, chosen in the identity step ({notes}/PROGRESS.md), never the "
            "palette, motif or look of the last two videos (e.g. video 900's navy and Moon). "
            "Do not run its workflow, delegate, upload, push, open PRs, touch credentials or call paid services. "
            "Audio is handled by the orchestrator. Do not change approved narration. Use FULLANIM_JOBS=2. "
            "If any check cannot be performed, begin FAILED: with the blocker. Report evidence and paths. "
        )

        def task(key, title, prompt, deps, outputs, provider="codex", skill="coding"):
            tasks.append(dict(id=key, title=title, prompt=common + prompt, skill=skill, complexity="critical",
                              provider=provider, depends_on=deps, outputs=outputs, writes=list(outputs)))

        identity = [f"{notes}/PROGRESS.md"]
        if self.quick:
            inputs += [f"videos/{self.base}/music/bed.mp3", f"videos/{self.base}/music/brief.json",
                       f"experiments/fullanim/v{self.base}/notes/PROGRESS.md"]
            prompt = f"Use flagship {self.base}'s kit, music and identity. Record the adaptation."
        else:
            identity.append(f"{v}/music/brief.json")
            prompt = ("Develop the visual identity per step 2. Record the motif, scale references, camera, palette, "
                      "Pip's role and thumbnail compositions. Write a music brief with mood, bpm, instruments, motif. "
                      "Reuse any existing purchased brief unchanged.")
        task("identity", "Art direction", prompt, [], identity)
        layout = [f"{notes}/scene_plan.md", f"{notes}/BUILD.md", f"{mod}conf.py", f"{mod}kit.py", f"{mod}seams.py"]
        task("layout", "Timed storyboard and kit",
             f"Steps 3–4. Use {w}/words.json and voice.mp3, and videos/{self.base}/music/bed.mp3. "
             "Plan exact beat anchors, changes of scale, matched seams, diagram limits and sound cues. "
             "Document shared APIs and coordinates for independent builders. Smoke-test imports.",
             ["identity"], layout)
        tasks[-1]["tracked"] = [f"{w}/voice.mp3", f"{w}/words.json", f"videos/{self.base}/music/bed.mp3"]
        sections = []
        for i in range(len(self.sections)):
            key = f"section-{i}"
            sections.append(key)
            task(key, f"Animate section {i}",
                 f"Step 5, zero-based section {i} only. Read {notes}/BUILD.md and your scene plan slice. "
                 "Animate the assigned key shot, check every scientific representation against its claim, "
                 "render a draft, inspect stills and motion, resolve lint and log measured results. "
                 "Use only section-specific render caches in addition to listed files.",
                 ["layout"], [f"{mod}s{i}.py", f"{notes}/s{i}.md"])
        rules = ("Test at 168 pixels and in grayscale. Record what viewers can infer before reading the title. "
                 "Reject a misleading scale comparison, unreadable type or a spoiler. Inspect both images.")
        # Two vendors, two options each: the screening picks the pair, the owner can choose from all four.
        task("covers", "Thumbnail options 1-2",
             f"Step 7. Use the direction's two concepts: {v}/thumb-1.jpg for the first thumbnail text, "
             f"thumb-2.jpg for the second. Give each a different visual argument. " + rules,
             ["layout"], [f"{mod}thumb.py", f"{v}/thumb-1.jpg", f"{v}/thumb-2.jpg", f"{notes}/covers.md"])
        task("covers-alt", "Thumbnail options 3-4",
             f"Step 7, in {mod}thumb_alt.py. Invent a composition for each thumbnail text that differs from the "
             f"direction's two concepts and from {notes}/PROGRESS.md's: {v}/thumb-3.jpg for the first text, "
             "thumb-4.jpg for the second. Give each a different visual argument. " + rules,
             ["layout"], [f"{mod}thumb_alt.py", f"{v}/thumb-3.jpg", f"{v}/thumb-4.jpg", f"{notes}/covers-alt.md"],
             provider="claude")
        task("export", "Master and inspect",
             f"Step 6. Assemble and render the full 1080p film into {w}/long.mp4 using section files and shared kit. "
             "Inspect sync, seams, first frame, transitions, 12s end screen, motion, frame fill, audio and peak. "
             "Write actual measurements and contact sheet references to export.md. Fix assembly problems. "
             "Identify any section requiring a rebuild by id. Write the sourced pinned comment from step 8 only.",
             sections, [f"{mod}film.py", f"{mod}check.py", f"{w}/long.mp4", f"{notes}/export.md", f"{v}/comment.txt"])
        task("watch", "Independent 480p review",
             f"Step 5's independent review, of the whole film. Render the assembled 480p draft "
             f"(.venv/bin/python {mod}film.py --q l) and watch all of it. Read only {notes}/PROGRESS.md's identity, "
             f"{notes}/scene_plan.md, the script and docs/full-animation.md, never the builders' notes. Check the "
             "rules of fyt-animate.md steps 5-7 and docs/production.md §4: legibility at 480p, text in the bottom "
             "band, Pip, palette, NOT TO SCALE pills, sync, seams, pace, claims. Do not edit code or media. Write "
             f"{notes}/review-480p.md: numbered items '[t0–t1] [s<i>] [must-fix|should-fix|nit] issue, where'. "
             "Must-fix means a factual error, a broken written rule or a visible defect (collision, crop, "
             "unreadable or misplaced text, sync miss). Taste is should-fix or nit. Write "
             f'{self.review} as {{"must_fix": {{"section-<i>": ["[t0–t1] issue, where", ...]}}}} with only must-fix '
             'items, keyed by the zero-based section that draws them, or "export" for assembly; {} when none. '
             "Listing issues is your job: do not begin FAILED: because the film has some.",
             ["export"], [f"{notes}/review-480p.md", self.review], provider="claude", skill="review")
        task("audit", "Independent screening",
             f"Inspect {w}/long.mp4, the four thumbnails {v}/thumb-1..4.jpg, {notes}/review-480p.md and the timed "
             "script independently. Sample decoded frames at the opening, every beat boundary, each payoff and the "
             "ending. Compare audio and words. Check promise versus payoff, source accuracy, legibility, pacing "
             "and thumbnail honesty. Write timestamped findings and a recommended title. Rank the four "
             "thumbnails with a line of reasons each. Copy the best for the first text byte-for-byte to "
             f"{v}/thumb-a.jpg and the best for the second to {v}/thumb-b.jpg, and say why that pair. "
             "Begin FAILED: if any material issue remains. No delivery or scheduling.",
             ["export", "covers", "covers-alt", "watch"],
             [f"{notes}/screening.md", f"{v}/thumb-a.jpg", f"{v}/thumb-b.jpg"])
        return dict(name=f"Not to Scale {n}", inputs=inputs, tasks=tasks)

    def verify(self):
        master = self.root / self.work / "long.mp4"
        words = json.loads((self.root / self.work / "words.json").read_text())
        if len(words["sections"]) != len(self.sections) or not words["words"]:
            raise ValueError("timing map is incomplete")
        probe = streams(master)
        video = next((s for s in probe if s.get("codec_type") == "video"), {})
        audio = next((s for s in probe if s.get("codec_type") == "audio"), {})
        duration = float(words["duration"])
        if (video.get("width"), video.get("height")) != (1920, 1080) or not audio:
            raise ValueError("expected a 1920×1080 master with sound")
        for stream in (audio, video):
            length = float(stream.get("duration", 0))
            if not math.isfinite(duration + length) or duration <= 0 or not duration <= length <= duration + 16:
                raise ValueError("export length disagrees with narration")
        if abs(float(video["duration"]) - float(audio["duration"])) > .25:
            raise ValueError("audio/video lengths disagree")
        covers = {}
        for name in "1234ab":
            path = self.root / self.video / f"thumb-{name}.jpg"
            info = next(iter(streams(path)), {})
            if (info.get("codec_name") != "mjpeg" or info.get("width", 0) < 1280
                    or info["width"] * 9 != info.get("height", 0) * 16):
                raise ValueError(f"invalid thumbnail: {path}")
            covers[name] = path.read_bytes()
        options = [covers[k] for k in "1234"]
        if len(set(options)) < 4 or covers["a"] == covers["b"]:
            raise ValueError("duplicate thumbnails")
        if covers["a"] not in options or covers["b"] not in options:
            raise ValueError("thumb-a.jpg and thumb-b.jpg must be copies of two of thumb-1..4.jpg")
        # Decode the complete master and measure the original mix. No media is written.
        check = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", str(master),
                                "-af", "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True,
                               text=True, check=True, timeout=3600)
        stats = json.loads(check.stderr[check.stderr.rfind("{"):])
        if not (-15 <= float(stats["input_i"]) <= -13 and float(stats["input_tp"]) <= -1.3):
            raise ValueError("master outside loudness or peak limits")
        print(f"Local review copy: {master} · {stats['input_i']} LUFS · {stats['input_tp']} dBTP")


def failures(data):
    """Gate results from film_audio.gates as {section id: measured numbers against the targets}."""
    t, out = data["targets"], {}
    for i, s in enumerate(data["sections"]):
        why = []
        if s["change"] is not None and s["change"] < t["change"]:
            why.append(f"pace: {s['change']:.0%} of 5 s steps change a lot (target at least {t['change']:.0%})")
        if s["empty"] is not None and s["empty"] > t["empty"]:
            why.append(f"fill: median frame {s['empty']:.0%} empty (target at most {t['empty']:.0%})")
        if s["black"] > t["black"]:
            why.append(f"near-black: {s['black']:.4%} of a frame at {s['black_at']:.1f} s "
                       f"(target at most {t['black']:.2%}, no pure black)")
        if why:
            a, b = s["span"]
            out[f"section-{i}"] = f"master {a:.1f}–{b:.1f} s, " + "; ".join(why)
    return out


def streams(path):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
                                   timeout=60)
    return json.loads(data)["streams"]
