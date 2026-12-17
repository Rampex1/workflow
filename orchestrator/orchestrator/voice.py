"""Push-to-talk at the prompt: `v`, speak, Enter. ffmpeg records the mic, whisper.cpp (on this Mac, no
cloud) turns it into text, which goes in as if you'd typed it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

MODEL = Path(os.environ.get("ORCHESTRATE_WHISPER_MODEL",
                            Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo-q5_0.bin"))
MIC = os.environ.get("ORCHESTRATE_MIC", "default")  # a number from `ffmpeg -f avfoundation -list_devices true -i ""`
VOICE = os.environ.get("ORCHESTRATE_VOICE", "")  # a name from `say -v '?'`; empty: your Mac's system voice
NOISE = re.compile(r"\[[A-Z _]+\]|\([a-z ]+\)")  # whisper's [BLANK_AUDIO], (music) and the like


def missing() -> str | None:
    """What's not set up yet, as advice; None when push-to-talk is ready."""
    if not shutil.which("ffmpeg"):
        return "needs ffmpeg: brew install ffmpeg"
    if not shutil.which("whisper-cli"):
        return "needs whisper.cpp: brew install whisper-cpp"
    if not MODEL.exists():
        return (f"needs the speech model at {MODEL}: curl -L -o {MODEL} "
                f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{MODEL.name}")
    return None


def listen(stopped=lambda: None) -> str:
    """Record until Enter (Ctrl-C cancels), then transcribe. Returns the words, or '' for nothing heard.
    `stopped` is called when recording ends, before the (few seconds of) transcribing."""
    hush()  # don't record the last reply being read out
    with tempfile.TemporaryDirectory(prefix="orch_voice_") as tmp:
        wav = Path(tmp) / "speech.wav"
        rec = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "avfoundation",
                                "-i", f":{MIC}", "-ac", "1", "-ar", "16000", "-y", str(wav)],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            input()
        except (KeyboardInterrupt, EOFError):
            rec.kill()
            rec.wait()
            return ""
        _, err = rec.communicate(b"q", timeout=10)  # q = ffmpeg's own "stop and finish the file"
        if not wav.exists() or wav.stat().st_size < 8000:  # under ~0.25s of audio
            raise RuntimeError(err.decode(errors="replace").strip() or "nothing was recorded")
        stopped()
        return transcribe(wav)


def transcribe(wav: Path) -> str:
    out = subprocess.run(["whisper-cli", "-m", str(MODEL), "-f", str(wav), "-nt", "-np", "-l", "auto"],
                         capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[-300:] or f"whisper-cli exited {out.returncode}")
    return " ".join(NOISE.sub("", out.stdout).split())



_speaking: subprocess.Popen | None = None


def speak(text: str) -> None:
    """Read a reply aloud with macOS `say`, in the background; a newer reply cuts off the one before."""
    global _speaking
    if not shutil.which("say") or not text.strip():
        return
    hush()
    _speaking = subprocess.Popen(["say", *(["-v", VOICE] if VOICE else [])], stdin=subprocess.PIPE, text=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _speaking.stdin.write(re.sub(r"[*_`#>|]", "", text))  # markdown marks would be read out
    _speaking.stdin.close()


def hush() -> None:
    if _speaking and _speaking.poll() is None:
        _speaking.terminate()
