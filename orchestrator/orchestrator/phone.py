"""Talk to your Mac from Telegram (the /notify bot): `orchestrate phone` is the one listener for the bot.

- A reply to one of its messages goes back where that message came from: a Claude Code session
  (/notify on), an agent pane that's waiting for you (typed in, then Enter), or an orchestrator's
  front desk.
- Each orchestrator posts in its own topic of the bot chat, named after its project folder. A new message in
  a topic goes to that project's orchestrator, and starts one there if none is running.
- The main chat keeps the rest: Claude Code sessions (/notify), the bridge's own notices, and new messages
  outside a topic, which go to the orchestrator you used last (started in the project you used last if none is
  running). `/new FOLDER [message]` there starts an orchestrator in another project.
- Voice notes are transcribed on this Mac (whisper.cpp, as for push-to-talk) and handled like text; the bot
  answers with what it heard.
Only messages from your own chat (TELEGRAM_CHAT_ID) count: what you send runs with the agents' access."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

D = Path.home() / ".claude" / "notify-phone.d"  # shared with the Stop hook (claude/hooks/notify-phone.sh)
ROUTES = D / "routes"  # <message id> -> "session <id>" | "pane <block>" | "orch <pid>"
ORCH = D / "orch"  # <pid>: a running orchestrator's project folder; <pid>.in/: messages for it; last: last folder
TOPICS = D / "topics.json"  # project folder -> its topic in the bot chat (message_thread_id)
PIDFILE = D / "bridge.pid"
TELEGRAM_ENV = Path.home() / ".claude" / "telegram.env"
START_WAIT_S = 40  # for an orchestrator started from the phone to come up
LABEL = "local.orchestrate-phone"
WORKDIR: Path | None = None  # the orchestrator's project folder, once it registers


def config() -> dict:
    cfg = {}
    for line in TELEGRAM_ENV.read_text().splitlines():
        key, _, val = line.removeprefix("export ").partition("=")
        cfg[key.strip()] = val.strip().strip("'\"")
    return cfg


def api(method: str, wait: float = 15, **params) -> dict:
    cfg = config()
    data = urllib.parse.urlencode({k: json.dumps(v) if isinstance(v, (dict, list)) else v
                                   for k, v in params.items()}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{cfg['TELEGRAM_TOKEN']}/{method}", data,
                                timeout=wait) as r:
        return json.load(r)


def where(block: str = "") -> str:
    """Where a message comes from: '📍 Youtube › YouTube Video (Codex) · faceless-yt', that is the Rex
    session › its tab (as Rex's sidebar shows it: its name, else the pane's title) · the project folder."""
    block = block or os.environ.get("REX_BLOCK", "")
    parts = []
    if block:
        try:
            run = lambda *argv: subprocess.run(["rex", *argv], capture_output=True, text=True, timeout=10).stdout
            win = json.loads(run("block", "inspect", block, "-s", block, "--json"))["block"]["window_id"]
            view = json.loads(run("api", "call", "-s", block, "session.view"))
            tab = next((w.get("label") or "" for w in view.get("windows", []) if w.get("window_id") == win), "")
            if not tab or re.fullmatch(r"Window [0-9a-f]+", tab):  # no name of its own: what the sidebar shows
                tab = json.loads(run("do", "com.superlogical.terminal.title", "-b", block, "-s", block, "--json") or "{}").get("title") or ""
            parts = [view.get("label") or "", tab]
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    place = " › ".join(p for p in parts if p)
    folder = (WORKDIR or Path.cwd()).name
    return f"📍 {place} · {folder}" if place else f"📍 {folder}"


def _topics() -> dict:
    try:
        return json.loads(TOPICS.read_text())
    except (OSError, ValueError):
        return {}


def topic(workdir: Path, fresh: bool = False) -> int | None:
    """The project's own topic in the bot chat, named after its folder and made on first use (fresh: make it
    again, as after you deleted it). None if the bot's topic mode is off: messages then go to the main chat."""
    known = _topics()
    if str(workdir) in known and not fresh:
        return known[str(workdir)]
    try:
        tid = api("createForumTopic", chat_id=config()["TELEGRAM_CHAT_ID"],
                  name=workdir.name[:128])["result"]["message_thread_id"]
    except (OSError, KeyError, ValueError):
        return None
    D.mkdir(parents=True, exist_ok=True)
    TOPICS.write_text(json.dumps({**_topics(), str(workdir): tid}, indent=1))
    return tid


def send(text: str, route: str = "", block: str = "", buttons=()) -> int | None:
    """Message your phone, headed with where it comes from (block: the pane it's about, default this one);
    a reply to it goes to `route`, and so does a tapped button's text (buttons: (label, text) pairs).
    An orchestrator's messages go to its project's topic. Returns the message id, None if not set up."""
    try:
        text = f"{where(block)}\n{text}"
        extra = {"reply_markup": {"inline_keyboard": [[{"text": label, "callback_data": data[:64]}]
                                                      for label, data in buttons]}} if buttons else {}
        post = lambda thread: api("sendMessage", chat_id=config()["TELEGRAM_CHAT_ID"], text=text[:4000], **extra,
                                  **({"message_thread_id": thread} if thread else {}))["result"]["message_id"]
        thread = topic(WORKDIR) if WORKDIR else None
        try:
            msg = post(thread)
        except urllib.error.HTTPError:
            if not thread:
                raise
            msg = post(topic(WORKDIR, fresh=True))  # its topic was deleted: make it again
    except (OSError, KeyError, ValueError):
        return None
    if route:
        ROUTES.mkdir(parents=True, exist_ok=True)
        (ROUTES / str(msg)).write_text(route)
    return msg


def running() -> bool:
    return _alive(PIDFILE)


def _alive(pidfile: Path) -> bool:
    try:
        os.kill(int(pidfile.read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


# --- an orchestrator's side: register, read what the phone sent ------------------------------------

def register(workdir: Path) -> Path:
    """Called by a starting orchestrator: new phone messages come to it. Returns its inbox."""
    global WORKDIR
    WORKDIR = workdir
    ORCH.mkdir(parents=True, exist_ok=True)
    (ORCH / str(os.getpid())).write_text(str(workdir))
    (ORCH / "last").write_text(str(workdir))
    inbox = ORCH / f"{os.getpid()}.in"
    inbox.mkdir(exist_ok=True)
    return inbox


def unregister() -> None:
    (ORCH / str(os.getpid())).unlink(missing_ok=True)
    shutil.rmtree(ORCH / f"{os.getpid()}.in", ignore_errors=True)


def take(inbox: Path) -> list[str]:
    """Messages waiting in an orchestrator's inbox, oldest first; each is removed as it's read."""
    out = []
    for f in sorted(inbox.glob("*.txt")):
        out.append(f.read_text())
        f.unlink()
    return out


def _put(pid: str, text: str) -> None:
    inbox = ORCH / f"{pid}.in"
    tmp = inbox / f".{time.time_ns()}"
    tmp.write_text(text)
    tmp.rename(tmp.with_suffix(".txt"))  # whole messages only


def _orchestrators(folder: str = "") -> list[str]:
    """Live orchestrators (in `folder`, if given), newest first."""
    pids = [f for f in ORCH.glob("[0-9]*") if f.is_file()] if ORCH.exists() else []
    live = []
    for f in sorted(pids, key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            os.kill(int(f.name), 0)
            if not folder or Path(f.read_text().strip()) == Path(folder):
                live.append(f.name)
        except OSError:
            f.unlink(missing_ok=True)
    return live


# --- the listener -------------------------------------------------------------------------------------

def hear(msg: dict) -> str:
    """The text of a message: typed, or a voice note / audio file transcribed here."""
    if msg.get("text"):
        return msg["text"]
    media = msg.get("voice") or msg.get("audio")
    if not media:
        return ""
    from . import voice
    if (why := voice.missing()):
        raise RuntimeError(f"can't transcribe voice notes: {why}")
    path = api("getFile", file_id=media["file_id"])["result"]["file_path"]
    with tempfile.TemporaryDirectory(prefix="orch_phone_") as tmp:
        src, wav = Path(tmp) / "note", Path(tmp) / "note.wav"
        urllib.request.urlretrieve(f"https://api.telegram.org/file/bot{config()['TELEGRAM_TOKEN']}/{path}", src)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000",
                        "-y", str(wav)], check=True, capture_output=True, timeout=120)
        return voice.transcribe(wav)


def deliver(route: str, text: str, button: bool = False, folder: str = "") -> str:
    """Send text where route points (a new message: to `folder`'s orchestrator, a topic's project, if given).
    Returns what to tell the phone ('' = just 👍), raises if it can't."""
    kind, _, target = route.partition(" ")
    if kind == "session":  # "session <id> [<pane>]": a Claude Code session (/notify on)
        sid, _, block = target.partition(" ")
        if _alive(D / f"{sid}.pid"):  # its Stop hook is still waiting (up to an hour): it reads this file
            f = D / f"{sid}.reply"
            tmp = f.with_suffix(".tmp")
            tmp.write_text(("go\n" if button else "text\n") + text)
            tmp.rename(f)
            return ""
        if block:  # later: type it into the session's pane, as if at the keyboard
            return deliver(f"pane {block}", text)
        raise RuntimeError("that session stopped listening (an hour after its message) and isn't in Rex")
    if kind == "pane":
        if subprocess.run(["rex", "block", "inspect", target, "-s", target, "--json"], capture_output=True).returncode:
            raise RuntimeError("that pane is gone")
        subprocess.run(["rex", "send", "-b", target, "-s", target, text], check=True, capture_output=True, timeout=15)
        time.sleep(0.3)
        subprocess.run(["rex", "send-key", "-b", target, "-s", target, "enter"], check=True, capture_output=True, timeout=15)
        return ""
    if kind == "orch":
        if target not in _orchestrators():
            return deliver("new", text)  # that orchestrator has exited: hand it to the current front desk
        _put(target, text)
        return ""
    # a new message: that project's (or else the newest) orchestrator's front desk, or start one
    if (live := _orchestrators(folder)):
        _put(live[0], text)
        return ""
    last = ORCH / "last"
    if not folder and not last.exists():
        raise RuntimeError("no orchestrator has run on this Mac yet: start `orchestrate` in a project once")
    workdir = folder or last.read_text().strip()
    name = Path(workdir).name
    subprocess.run(["rex", "new", name, "-c", workdir, "--", shutil.which("orchestrate") or "orchestrate"],
                   check=True, capture_output=True, timeout=30)
    end = time.monotonic() + START_WAIT_S
    while time.monotonic() < end:
        if (live := _orchestrators(workdir)):
            _put(live[0], text)
            return f"Started orchestrate in {name} (Rex session \"{name}\"): it answers in its topic."
        time.sleep(1)
    raise RuntimeError(f"started orchestrate in {workdir} but it didn't come up; check the Rex session \"{name}\"")


def project(name: str) -> str:
    """A project folder by its name: one an orchestrator has run in, or a folder beside the last one."""
    known = [*_topics(), *(f.read_text().strip() for f in ORCH.glob("*") if f.is_file())] if ORCH.exists() else [*_topics()]
    for path in known:
        if Path(path).name.lower() == name.lower():
            return path
    last = ORCH / "last"
    near = Path(last.read_text().strip()).parent / name if last.exists() else None
    if near and near.is_dir():
        return str(near)
    raise RuntimeError(f"no project folder named {name}")


def handle(update: dict, chat: str) -> None:
    if (cq := update.get("callback_query")):  # a button: Continue on a paused Claude session, or an orchestrator's
        msg = cq.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != chat:
            return
        route, data = _route(msg.get("message_id")), cq.get("data") or ""
        api("answerCallbackQuery", callback_query_id=cq["id"],
            text=("Continuing" if data == "go" else "Sent") if route else "Too late")
        if route:
            api("editMessageReplyMarkup", chat_id=chat, message_id=msg["message_id"])  # one tap only
            try:
                deliver(route, "continue" if data == "go" else data, button=data == "go")
            except Exception as exc:
                api("sendMessage", chat_id=chat, text=f"⚠ Didn't get through: {exc}"[:4000], **_in_topic(msg))
        return
    msg = update.get("message") or {}
    if str(msg.get("chat", {}).get("id")) != chat:
        return  # only your own chat: a message becomes a prompt with the agents' access
    here = _in_topic(msg)  # the bridge answers in the topic you wrote in
    try:
        text = hear(msg).strip()
        if not text:
            return
        if not msg.get("text"):
            api("sendMessage", chat_id=chat, text=f"🎙 {text}", reply_to_message_id=msg["message_id"], **here)
        replied = (msg.get("reply_to_message") or {}).get("message_id")
        folder = next((f for f, t in _topics().items() if here and t == here["message_thread_id"]), "")
        if not here and (m := re.fullmatch(r"/new\s+(\S+)\s*(.*)", text, re.S)):
            note = deliver("new", m[2] or "What's next here?", folder=project(m[1]))
        else:
            note = deliver(_route(replied) or "new", text, folder=folder)
        api("setMessageReaction", chat_id=chat, message_id=msg["message_id"],
            reaction=[{"type": "emoji", "emoji": "👍"}])
        if note:
            api("sendMessage", chat_id=chat, text=note, **here)
    except Exception as exc:  # keep listening whatever one message does
        api("sendMessage", chat_id=chat, text=f"⚠ Didn't get through: {exc}"[:4000], **here)


def _in_topic(msg: dict) -> dict:
    """{message_thread_id: …} for a message in a topic of the bot chat, else {} (the main chat)."""
    return {"message_thread_id": msg["message_thread_id"]} if msg.get("is_topic_message") else {}


def _route(message_id) -> str:
    f = ROUTES / str(message_id)
    return f.read_text().strip() if message_id and f.exists() else ""


def listen() -> int:
    """Run the listener (launchd keeps it up). Exits if another one is already running."""
    D.mkdir(parents=True, exist_ok=True)
    if running():
        print("already listening", file=sys.stderr)
        return 0
    PIDFILE.write_text(str(os.getpid()))
    chat = config()["TELEGRAM_CHAT_ID"]
    offset = None
    try:
        while True:
            try:
                res = api("getUpdates", wait=70, timeout=50, offset=offset or 0,
                          allowed_updates=["message", "callback_query"]).get("result", [])
            except (OSError, ValueError) as exc:
                print(f"poll failed: {exc}", file=sys.stderr, flush=True)
                time.sleep(10)
                continue
            for update in res:
                offset = update["update_id"] + 1
                handle(update, chat)
    finally:
        if PIDFILE.exists() and PIDFILE.read_text() == str(os.getpid()):
            PIDFILE.unlink()


def install() -> int:
    """Keep the listener running: a launchd agent that starts at login and restarts if it stops."""
    exe = shutil.which("orchestrate")
    if not exe:
        print("orchestrate isn't on PATH: run `uv tool install --editable .` in the orchestrator folder first")
        return 1
    tools = {Path(shutil.which(t)).parent for t in ("rex", "ffmpeg", "whisper-cli") if shutil.which(t)}
    path = ":".join([*sorted(map(str, tools)), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    log = D / "bridge.log"
    plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{exe}</string><string>phone</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict></plist>
""")
    try:  # one topic per project in the bot chat
        api("setMySettings", has_topics_enabled=True)
    except (OSError, KeyError, ValueError) as exc:
        print(f"Couldn't turn on topics in the bot chat ({exc}): messages stay in the main chat.")
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], check=True)
    print(f"Listening for Telegram messages (log: {log}). Undo: launchctl bootout gui/{uid}/{LABEL}; rm {plist}")
    return 0
