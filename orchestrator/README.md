# orchestrator

Give it a goal; it splits the goal into tasks and hands each task to the best-value model across Claude Code, Codex and Antigravity: cheap models for easy work, strong ones where quality matters. Agents run side by side in Rex panes, another vendor reviews their work, and it learns which models do well.

## Install

```sh
# from this folder (needs uv); editable, so changes here apply right away
uv tool install --editable .
```

That puts `orchestrate` on your PATH (`orchestrate --help` lists every flag and prompt command). It drives the `claude`, `codex` and `agy` CLIs you're already logged into; any that's missing is skipped. Gemini CLI is used only if `GEMINI_API_KEY` is set.

## Use

In a project folder, in a Rex pane:

```sh
orchestrate                         # continue the last run, or find the next work in the repo
orchestrate "make a YouTube video about black holes: script, thumbnail, description"
orchestrate --max                   # quality first, usage no object (below)
```

You get a prompt, `›`, with a live board in a pane above it. Below it, each line says what it is: `›` is you, `●` is the orchestrator answering, a grey `⋯` is what it's doing right now, and `▶ 2 ·` / `✓ 2 ·` mark run 2 starting and ending. On start it shows the last run in one line and what Enter does. The prompt never waits on the work: each goal is planned and run in the background, so you can keep typing while agents work.

Anything you type is a message: a goal, a question or a reply. Commands start with `--`, so words like "max" or "stop" in a message are never taken as commands.

| At the prompt | Does |
|---|---|
| anything in plain words | a cheap model reads it in context (what's running, the last run's reports, your last few exchanges) and answers ("how's the script going?", "yes, looks good"), opens what you asked to see ("open the guide"), or turns it into a goal and plans it, side by side with what's running ("yes, add that" becomes the full request) |
| Enter | continues the last run (or finds the next work) |
| `--help` | lists these commands |
| `/design WHAT`, `/feature WHAT`, … | runs that skill of yours (from `../claude/skills/`) on WHAT with Claude Code, best Claude model, in its own Rex tab in this project. Skills and the film run only when you type them, never because a message sounds like one. `/notify` isn't one here: the orchestrator messages your phone itself, in its project's topic |
| `/film` or `/film 7` | builds the ready channel video (or video 7) in its own tab, same as `orchestrate film` |
| `/effort`, `/effort max`, `/effort normal` | like Claude Code's `/effort`: shows the mode, or switches it for the runs you start from then on (same as `--max` / `--normal`) |
| `--voice` or `-v` | push-to-talk: speak, press Enter, and what you said goes in as if typed; the answer is read aloud too |
| `--status` | the board, printed here |
| `--stop` / `--stop 2` | stops the newest run / run 2: closes its agents, skips what hasn't started |
| `--good` / `--bad` [run] [task] | rates finished work (`--bad 2 thumbnail`); routing learns from it |
| `--quota` | each tool's usage and how much is left before its stop limit |
| `--allow codex` | lets that tool (`codex`, `claude`, `antigravity`) go past its stop limit until you exit; its real limit still stops it. The orchestrator suggests it when a tool's limit holds work back |
| `--open FILE` or URL | opens it at once (code files in nvim in Rex) |
| `--max` / `--normal` | switches mode for the runs you start from then on |
| `--exit` | leaves (asks again if runs are still going); Ctrl-D too |

**Max mode** (`orchestrate --max`, or `--max` at the prompt) is for when usage doesn't matter and the result has to be production quality. Every task is routed like critical work (the best model for it, top effort, cost ignored), the best planner plans it with up to 10 tasks and full test suites, every task is reviewed and sent back for fixes up to 3 times, a final check builds and tests the whole result against the goal and fixes what it finds, and stop limits are off (real limits still apply). Expect runs to take several times longer and use far more. Normal mode also adds a final check, read-only, to plans with 3 or more tasks that change files.

Each tool gets its own tab, named after the plan ("YouTube Video (Codex)"), with one pane per agent; panes close as agents finish. A new goal is planned knowing what's already running: it won't redo that work, can wait for a running task it needs (say, the script before the thumbnail), and tasks from different runs never change the same files at once.

**Voice.** Speak instead of typing: `-v` records with your Mac's mic until you press Enter and [whisper.cpp](https://github.com/ggml-org/whisper.cpp) transcribes on this Mac, nothing goes to the cloud. One-time setup: `brew install whisper-cpp` and the model (`-v` tells you the exact command if it's missing); macOS asks once to let Rex use the microphone. `ORCHESTRATE_MIC=1` picks another input (numbers from `ffmpeg -f avfoundation -list_devices true -i ""`). macOS Dictation (fn twice) works at the prompt too.

What you ask with `-v` is answered aloud as well as on screen, with your Mac's `say` (typed messages stay silent). Starting the next `-v` stops the reading. `ORCHESTRATE_VOICE=Samantha` picks the voice (names from `say -v '?'`; more in System Settings → Accessibility → Spoken Content); unset, it's your Mac's system voice.

**While it plans or answers**, a grey line says which model is working, when one hits its limit and the next takes over, and every 30 seconds that it's still going.

**When an agent needs you** (a permission, a question, a login, or it stopped without finishing), its task shows `?` with what it asked, the orchestrator's tab turns to waiting in Rex's sidebar, and your phone gets a message through the [`/notify`](../claude/README.md#phone-notifications) Telegram bot (`--no-phone` to turn off). Runs of 5+ minutes also message when they end.

**From your phone.** `orchestrate phone --install` (once) keeps a listener for that bot running on your Mac (a launchd agent; it starts at login). Then, in Telegram:
- Every message starts with where it comes from: `📍 Youtube › YouTube Video (Codex) · faceless-yt` (Rex session › tab, as your sidebar shows it · project folder).
- **Reply** to any message from the bot and your reply goes back where it came from: to an agent waiting in a pane (typed in, then Enter; for a menu, send the option's number), to the orchestrator (a run's end, an answer), or to a Claude Code session with `/notify on`.
- **Buttons:** when a run stops because a tool hit its stop limit, its message has an **Allow Codex and continue** button: tap it and the run goes on past that limit. Commands work typed too: send `--allow codex`, `--status`, `--stop 2`, `--max`…
- **Send a new message**, or a **voice note** (transcribed on this Mac; the bot shows what it heard), and the orchestrator's front desk reads it as if you'd typed it: it answers you there, or starts the work and messages you when it's done, with anything it needs from you. If no orchestrator is running, it starts one in a new Rex session named after the project, in the project you used last.
- **One topic per project.** Each orchestrator posts in its own topic of the bot chat, named after its project folder, so you can tell at a glance where a message comes from. Write in a topic to talk to that project's orchestrator (it starts one there if none is running). The main chat keeps the rest: your Claude Code sessions (`/notify`), the bridge's own notices, and new messages outside a topic, which go to the orchestrator you used last. `/new FOLDER [message]` in the main chat starts an orchestrator in another project (a folder one has run in, or one beside the last). `--install` turns the bot's topics on; delete a topic and the next message makes it again.

The Mac has to be awake. Only your own chat counts, and what you send runs with the agents' access, as if typed at the Mac. Log: `~/.claude/notify-phone.d/bridge.log`. To turn it off: `launchctl bootout gui/$(id -u)/local.orchestrate-phone`.

Other commands: `orchestrate plan "goal"` (plan only), `orchestrate quota`, `orchestrate models` (the scores, plus what it has learned), `orchestrate route coding high` (which model would get it). Run `orchestrate run --help` for options: `--review auto|all|off`, `--ask` (agents ask before shell commands), `--headless` (no panes, for scripts), `--workers`, `--timeout`, `--plan-file`, `--dry-run`.

## One-command runs

For a software goal, launch once from the project root. Replace the test command with your project's own.

```sh
orchestrate run "Fix the CSV import bug and add a regression test" -y --headless --review all --batches 3 --check "python -m pytest -q"
```

`--once` exits after one run even in a terminal. `--batches N` implies it and continues while the planner records remaining work. Each batch waits for review. Repeated plans, a handoff requiring your input, or reaching the limit with work remaining stop with exit code 2. A task failure returns 1. Use `--check` for a local command, passed as arguments without shell expansion. It runs after the goal completes; while it fails, its output goes back to the agents as a new goal ("make this pass; fix the code, not the check"), for up to 2 fix rounds, and it returns 1 if it still fails. The default interactive prompt is unchanged.

### Is it worth it? Compare with one session

```sh
orchestrate compare "Fix the CSV import bug and add a regression test" --check "python -m pytest -q"
```

Does the same goal twice from the current commit, each in its own git worktree under `.orchestrate/compare-<time>/`: once with the orchestrator (headless) and once with a single `claude -p` session (`--model`, default opus). Both get the same check-and-fix rounds. It prints a table of check pass/fail, minutes, tokens and lines changed, and saves `result.json`. The worktrees stay so you can read both results and judge; how much you'd still fix by hand is the number that matters. Each comparison spends real usage on both sides, so try it on two or three real goals, not dozens.

### Repeatable software pipelines

For a job with known steps, save this example as `release.json` in a trusted checkout. Adjust the prompts and file paths for your project.

```json
{
  "name": "Release notes",
  "inputs": ["CHANGELOG.md"],
  "tasks": [
    {"id":"draft","title":"Draft notes","skill":"writing","complexity":"high",
     "prompt":"Summarize the newest changelog section for users in notes.md. Preserve version numbers and breaking changes.",
     "writes":["notes.md"],"outputs":["notes.md"]},
    {"id":"audit","title":"Verify notes","skill":"review","complexity":"high",
     "prompt":"Compare notes.md with CHANGELOG.md. Document supporting lines in audit.md. Start FAILED: for any unsupported claim.",
     "depends_on":["draft"],"writes":["audit.md"],"outputs":["audit.md"]}
  ]
}
```

```sh
orchestrate pipeline release.json --dry-run
orchestrate pipeline release.json --check "git diff --check"
```

The pipeline runs immediately, headlessly, without a planning call. Only use recipes you trust. File claims coordinate agents and do not sandbox them. Keep inputs separate from outputs. Declare every required file and all upstream dependencies. Optional `provider` pins the builder to a CLI. A different vendor or model checks every writing task. Missing files or a failed review get one correction round. Persistent issues or unavailable reviewers block downstream work.

Repeat the command to resume. SHA-256 checks cover declared inputs, reviewed output files and the recipe. Unchanged branches are reused. Outputless steps always rerun. Use `--restart draft` for a targeted redo or `--fresh` for a full pass. One pipeline at a time runs per project. Reports and checkpoints live in `.orchestrate/`. A final check runs again on every invocation. If it fails, diagnose and restart the affected producer. Interruptions can leave partial edits, so steps must tolerate retries.

### Not to Scale

```sh
orchestrate film --dry-run
orchestrate film
```

Uses the single ready Friday script in `$FYT_LOOP_HOME` (default `~/fyt-loop`). Specify a number if needed, e.g. `orchestrate film 8`. The weekly clone and video worktree must include the preproduction upgrade that saves `meta.direction` and sets the loop state to `ready`. A dry run lists dependency waves and cached steps. Live execution additionally checks the video branch, claim table and toolkit. Run only against your trusted film checkout.

A live run uses model allowances and the channel's approved ElevenLabs voice and music budget. The channel's own Python environment handles cached voice parts, the credit reserve and music cap. A quick film reuses its flagship's music. Codex creates the identity, timed storyboard, kit, sections, full master and screening report. Thumbnails come from two vendors: Codex draws `thumb-1/2.jpg` from the direction's concepts, Claude draws `thumb-3/4.jpg` with different ones, and the screening ranks all four and copies its pick to `thumb-a/b.jpg`. Reviewers can be other providers. The default is two concurrent builders. Use `--restart section-2` to rebuild one section and its dependents, or `--restart covers` (or `covers-alt`) for packaging and screening only.

After export, two gates run before the screening. The film's own `check.py` measures each section's span of the master (from `work/N/words.json`): at least 50 % of 5 s steps must change a lot, the median frame at most 60 % empty, and no frame over 0.01 % near-black. Claude watches the 480p draft as an independent reviewer and writes `notes/review-480p.md` and its must-fix items per section in `review-480p.json`. Failing or must-fix sections rebuild automatically with the problems in their prompt, then the film re-exports and is checked again, at most twice. Should-fix items and nits never rebuild. If the master still fails, the command lists why and exits 1.

Inspect `work/N/long.mp4`, `videos/N/thumb-{1,2,3,4,a,b}.jpg` and `experiments/fullanim/vN/notes/screening.md`. Automated checks inspect streams, duration, the full decode, loudness, peak and thumbnail files. The owner still judges the creative result. The command leaves files local and the loop in ready. It does not trigger Shorts, send previews, create a PR, upload, schedule or publish. Do not run the legacy animation pipeline in parallel.

## How it decides

- **Planning.** Quality comes first: each independent area of work (a feature, a module, a document) goes to one agent with everything it needs, since one owner beats several agents passing notes; tasks run side by side only when they're truly independent. At most 5 tasks a plan (10 with `--max`); a bigger goal gets its first part now and the rest as "left for later" (Enter does it). The plan also names the project's test command (`--check` overrides it), shown under the plan.
- **Two attempts, the tests pick.** A hard task (high or critical, or any in `--max`) that changes files, in a git project with a test command, is done twice: the best model of two vendors each work in their own git worktree of the project as it is (uncommitted files included; `node_modules`/`.venv` are linked in). The first in route order whose copy passes the tests wins, and its changes are applied to the project; the other's diff stays in the run folder (`<task>.<tool>.diff`). Parallel attempts with tests choosing is the best-supported way to beat a single attempt; it costs about twice the usage for those tasks.
- **Routing.** `config/models.json` scores each model 0-10 per kind of work (planning, research, writing, coding, frontend, debugging, review, data, image), from public benchmarks where they exist and judgment where they don't (each entry cites its sources), plus a cost from 1 to 5 (how fast it uses up your plan, not just its price: Antigravity is 4 because its weekly allowance is small). Easy tasks weigh cost heavily and stop rewarding skill past "good enough"; hard ones still weigh it, so they go to Sonnet or sol before astra, Opus or Fable; only critical tasks ignore cost.
- **Quota.** Live usage comes from each tool (Codex's session logs, `agy usage`, Claude's status line). A tool is paused at 80% of its 5-hour window or 90% of its week, so the rest stays yours; change that under `limits` in `models.json`. Usage is checked every 30 seconds while agents work: one that crosses the limit is stopped, and the next model carries on from the changes it left in the files. Below 25% left, a tool is scored down for anything but critical work.
- **Review.** Medium-or-harder tasks that change files are checked by a reviewer at least as strong as the model that did the work (its review score at least the writer's score for that kind of work): another vendor's if one is strong enough, else a fresh session of a strong model from the same vendor, since a weaker reviewer makes good work worse. It reads the files, not the agent's report. On a fail, the agent gets the problems and one fix attempt. `--review all` reviews easy tasks too.
- **Learning.** Each finished task adds to its model's track record for that kind of work: passed review +1, unreviewed +0.3, fixed after review −0.5, issues left −1, failed −1, your `--good` +1 and `--bad` −1.5. That nudges routing by up to ±2, gently until there are a few results. It's kept in `state/outcomes.json`; delete the file to start over.
- **Cost.** Each task's tokens come from the agent's own log (found by a tag in its prompt) and show per task, per run and per tool. The quota bars show the whole accounts, so they also count your own use.

## Files

- In each project, `.orchestrate/<time>/` holds a run: `plan.json`, each task's report (`<task>.md`), reviews, `results.json` and `spent.json`. It ignores itself in git, and it's how `orchestrate` with no goal knows where to pick up.
- `config/models.json`: models, scores, sources, stop limits. Edit it when a model surprises you.
- `state/`: quota snapshot and track record (not in git).

## Develop

```sh
uv run --with pytest python -m pytest -q
```
