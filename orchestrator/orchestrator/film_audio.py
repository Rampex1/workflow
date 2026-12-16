"""Executed via stdin in the film worktree's Python environment."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys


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


if __name__ == "__main__":
    main()
