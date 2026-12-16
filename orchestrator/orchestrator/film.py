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
    def __init__(self, root, number, home):
        if number <= 0:
            raise ValueError("video number must be positive")
        self.root, self.n = root, number
        self.db = (home / "repo/state/fyt.db").resolve()
        self.video = f"videos/{number}"
        self.work = f"work/{number}"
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

    def bridge(self, operation):
        # Use the film checkout's own dependencies and rules, never import them into the general CLI.
        helper = Path(__file__).with_name("film_audio.py")
        subprocess.run([str(self.root / ".venv/bin/python"), "-", operation, str(self.n), str(self.db)],
                       input=helper.read_text(), text=True, cwd=self.root, check=True, timeout=3600)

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
            f"with ARGUMENTS={n}. Keep Pip, deep navy, one orange focus, original compositions, true word timing. "
            "Do not run its workflow, delegate, upload, push, open PRs, touch credentials or call paid services. "
            "Audio is handled by the orchestrator. Do not change approved narration. Use FULLANIM_JOBS=2. "
            "If any check cannot be performed, begin FAILED: with the blocker. Report evidence and paths. "
        )

        def task(key, title, prompt, deps, outputs):
            tasks.append(dict(id=key, title=title, prompt=common + prompt, skill="coding", complexity="critical",
                              provider="codex", depends_on=deps, outputs=outputs, writes=list(outputs)))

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
        task("covers", "Thumbnail A/B",
             "Step 7. Use the two direction concepts and assigned texts. Give each a different visual argument. "
             "Test at 168 pixels and in grayscale. Record what viewers can infer before reading the title. "
             "Reject a misleading scale comparison, unreadable type or a spoiler. Inspect both images.",
             ["layout"], [f"{mod}thumb.py", f"{v}/thumb-a.jpg", f"{v}/thumb-b.jpg", f"{notes}/covers.md"])
        task("export", "Master and inspect",
             f"Step 6. Assemble and render the full 1080p film into {w}/long.mp4 using section files and shared kit. "
             "Inspect sync, seams, first frame, transitions, 12s end screen, motion, frame fill, audio and peak. "
             "Write actual measurements and contact sheet references to export.md. Fix assembly problems. "
             "Identify any section requiring a rebuild by id. Write the sourced pinned comment from step 8 only.",
             sections, [f"{mod}film.py", f"{mod}check.py", f"{w}/long.mp4", f"{notes}/export.md", f"{v}/comment.txt"])
        task("audit", "Independent screening",
             f"Inspect {w}/long.mp4, both thumbnails and the timed script independently. Sample decoded frames "
             "at the opening, every beat boundary, each payoff and the ending. Compare audio and words. "
             "Check promise versus payoff, source accuracy, legibility, pacing and thumbnail honesty. "
             "Write timestamped findings, a recommended title and thumbnail pairing and reasons. "
             "Begin FAILED: if any material issue remains. No delivery or scheduling.",
             ["export", "covers"], [f"{notes}/screening.md"])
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
        covers = []
        for letter in "ab":
            path = self.root / self.video / f"thumb-{letter}.jpg"
            info = next(iter(streams(path)), {})
            if (info.get("codec_name") != "mjpeg" or info.get("width", 0) < 1280
                    or info["width"] * 9 != info.get("height", 0) * 16):
                raise ValueError(f"invalid thumbnail: {path}")
            covers.append(path.read_bytes())
        if covers[0] == covers[1]:
            raise ValueError("duplicate thumbnails")
        # Decode the complete master and measure the original mix. No media is written.
        check = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", str(master),
                                "-af", "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True,
                               text=True, check=True, timeout=3600)
        stats = json.loads(check.stderr[check.stderr.rfind("{"):])
        if not (-15 <= float(stats["input_i"]) <= -13 and float(stats["input_tp"]) <= -1.3):
            raise ValueError("master outside loudness or peak limits")
        print(f"Local review copy: {master} · {stats['input_i']} LUFS · {stats['input_tp']} dBTP")


def streams(path):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
                                   timeout=60)
    return json.loads(data)["streams"]
