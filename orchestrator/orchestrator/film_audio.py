"""Executed via stdin in the film worktree's Python environment."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import math
import shutil
import subprocess
import sys

NEAR_BLACK = 0.0001  # docs/full-animation.md acceptance: near-black coverage at most 0.01 % of a frame


def main():
    from fyt.__main__ import load_env
    from fyt.content import direction
    from fyt.core import db
    from fyt.loop import RESERVE
    from fyt.media import music, voice

    _, operation, number, database = sys.argv
    n = int(number)
    v, w = Path("videos") / number, Path("work") / number
    meta = json.loads((v / "meta.json").read_text())
    table = json.loads((v / "factcheck.json").read_text())
    issues = direction.failures(meta, meta.get("direction"), table)
    if table != meta.get("factcheck") or issues:
        raise SystemExit("Invalid Friday handoff: " + ("; ".join(issues) or "claim table changed"))
    if operation == "check":
        return
    load_env(Path(".env"))
    conn = db.Reopening(Path(database))
    try:
        if conn.execute("SELECT state FROM loop WHERE video_id=?", (n,)).fetchone()[0] != "ready":
            raise SystemExit("film is no longer ready")
        el = voice.ElevenLabs(os.environ["ELEVENLABS_API_KEY"])
        backup = v / "voice"
        if backup.is_dir():
            for part in backup.iterdir():
                if part.is_file() and part.name not in ("README.md", "words.json") and not (w / "parts" / part.name).exists():
                    (w / "parts").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(part, w / "parts")
        chosen, model = voice.video_voice(conn, Path.cwd(), n, w)
        required = voice.pending_chars(meta, w, chosen, model)
        bed = v / "music"
        quick = meta.get("kind") == "quick"
        if not quick:
            brief = json.loads((bed / "brief.json").read_text())
            music._check_brief(brief)
            if (bed / "bed.mp3").exists():
                if json.loads((bed / "prompt.json").read_text())["brief"] != brief:
                    raise SystemExit("Purchased music brief changed. Resolve before proceeding.")
            else:
                required += music.credits(music.BED_S)
        sub = el.subscription()
        if sub["character_limit"] - sub["character_count"] < required + RESERVE:
            raise SystemExit("Insufficient ElevenLabs credits after the channel reserve")
        now = datetime.now(timezone.utc)
        voice.voice_stage(conn, n, w, Path.cwd(), el, now, alert=print)
        shutil.copytree(w / "parts", backup, dirs_exist_ok=True)
        shutil.copy2(w / "words.json", backup)
        if not quick and not (bed / "bed.mp3").exists():
            music.make_bed(conn, el, n, brief, bed, now)
    finally:
        conn.close()


def spans(sections, lead):
    """Each section's [start, end) on the film's clock, as section.section_plan cuts them: from its voice start + lead
    (section 0 from 0) to the next section's; the last ends with its voice, leaving out the named end screen."""
    cuts = [0.0] + [s["start"] + lead for s in sections[1:]]
    return list(zip(cuts, cuts[1:] + [sections[-1]["end"] + lead]))


def gates(number):
    """Print, as one JSON line, check.py's pace and fill per section of the master, and its near-black measure."""
    sys.path[:0] = [str(Path("experiments/fullanim").resolve())]
    import numpy as np
    import check

    video = f"work/{number}/long.mp4"
    sections = json.loads(Path(f"work/{number}/words.json").read_text())["sections"]
    decode = lambda vf: subprocess.Popen(["ffmpeg", "-v", "error", "-i", video, "-vf", vf, "-f", "rawvideo",
                                          "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    # check.main's near-black: share of r+g+b < 30, every 0.5 s at 480x270, streamed to keep memory flat
    proc, black = decode("fps=2,scale=480:270"), []
    while len(chunk := proc.stdout.read(480 * 270 * 3)) == 480 * 270 * 3:
        frame = np.frombuffer(chunk, np.uint8).reshape(270, 480, 3).astype(np.float32)
        black.append(float((frame.sum(-1) < 30).mean()))
    first = proc.wait()
    # check.motion's frames: one a second at 320x180, the caption band dropped
    proc = decode("fps=1,scale=320:180")
    fs = np.frombuffer(proc.stdout.read(), np.uint8).reshape(-1, 180, 320, 3)[:, :153]
    if first or proc.wait() or not len(fs) or not black:
        raise SystemExit("could not decode " + video)
    out, parts = [], spans(sections, check.section.FILM_LEAD)
    for i, (a, b) in enumerate(parts):
        m = check.pace_and_fill(list(fs[math.ceil(a):int(b)].astype(np.float32))) if b - a > 6 else None
        dark = black[int(a * 2):None if i == len(parts) - 1 else int(b * 2)] or [0.0]  # the end screen counts
        worst = max(range(len(dark)), key=dark.__getitem__)
        out.append({"span": [a, b], "change": m and m["change"], "empty": m and m["empty"], "black": dark[worst],
                    "black_at": int(a * 2) / 2 + worst / 2})
    print(json.dumps({"sections": out, "targets": {"change": check.TARGET_CHANGE, "empty": check.TARGET_EMPTY,
                                                   "black": NEAR_BLACK}}))


if __name__ == "__main__":
    gates(sys.argv[2]) if sys.argv[1] == "gates" else main()
