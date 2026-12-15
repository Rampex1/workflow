# orchestrator

Give it a goal; it splits the goal into tasks and hands each task to the best-value model across Claude Code, Codex and Antigravity: cheap models for easy work, strong ones where quality matters. Agents run side by side in Rex panes, another vendor reviews their work, and it learns which models do well.

## Install

```sh
# from this folder (needs uv); editable, so changes here apply right away
uv tool install --editable .
```

That puts `orchestrate` (and `orchestrator`, same thing) on your PATH. It drives the `claude`, `codex` and `agy` CLIs you're already logged into; any that's missing is skipped. Gemini CLI is used only if `GEMINI_API_KEY` is set.

## Use

In a project folder, in a Rex pane:

```sh
orchestrate                         # continue the last run, or find the next work in the repo
orchestrate "make a YouTube video about black holes: script, thumbnail, description"
```

You get a prompt, `›`, with a live board in a pane above it. The prompt never waits on the work: each goal is planned and run in the background, so you can keep typing while agents work.

| At the prompt | Does |
|---|---|
| anything in plain words | a cheap model reads it in context (what's running, the last run's reports, your last few exchanges) and either answers ("how's the script going?", "yes, looks good") or turns it into a goal and plans it, side by side with what's running ("yes, add that" becomes the full request) |
| Enter | continues the last run (or finds the next work) |
| `v` | push-to-talk: speak, press Enter, and what you said goes in as if typed (a goal, a question, `stop`…) |
| `status` | the board, printed here |
| `stop` / `stop 2` | stops the newest run / run 2: closes its agents, skips what hasn't started |
| `good` / `bad` [run] [task] | rates finished work (`bad 2 thumbnail`); routing learns from it |
| `quota` | each tool's usage and how much is left before its stop limit |
| `allow codex` | lets that tool (`codex`, `claude`, `antigravity`) go past its stop limit until you exit; its real limit still stops it. The orchestrator suggests it when a tool's limit holds work back |
| `exit` | leaves (asks again if runs are still going) |

Each tool gets its own tab, named after the plan ("YouTube Video (Codex)"), with one pane per agent; panes close as agents finish. A new goal is planned knowing what's already running: it won't redo that work, can wait for a running task it needs (say, the script before the thumbnail), and tasks from different runs never change the same files at once.

**Voice.** Speak instead of typing: `v` records with your Mac's mic until you press Enter and [whisper.cpp](https://github.com/ggml-org/whisper.cpp) transcribes on this Mac, nothing goes to the cloud. One-time setup: `brew install whisper-cpp` and the model (`v` tells you the exact command if it's missing); macOS asks once to let Rex use the microphone. `ORCHESTRATE_MIC=1` picks another input (numbers from `ffmpeg -f avfoundation -list_devices true -i ""`). macOS Dictation (fn twice) works at the prompt too.

**While it plans or answers**, a grey line says which model is working, when one hits its limit and the next takes over, and every 30 seconds that it's still going.

**When an agent needs you** (a permission, a question, a login, or it stopped without finishing), its task shows `?` with what it asked, the orchestrator's tab turns to waiting in Rex's sidebar, and your phone gets a message through the [`/notify`](../claude/README.md#phone-notifications) Telegram bot (`--no-phone` to turn off). Runs of 5+ minutes also message when they end.

Other commands: `orchestrate plan "goal"` (plan only), `orchestrate quota`, `orchestrate models` (the scores, plus what it has learned), `orchestrate route coding high` (which model would get it). Run `orchestrate run --help` for options: `--review auto|all|off`, `--ask` (agents ask before shell commands), `--headless` (no panes, for scripts), `--workers`, `--timeout`, `--plan-file`, `--dry-run`.

## How it decides

- **Planning.** A goal becomes at most 5 small tasks of about 15 minutes each. A bigger goal ("finish the milestone") gets its first part done now and the rest shown as "left for later"; press Enter when it's done to plan the next part. One long task on an expensive model can use up a whole 5-hour window.
- **Routing.** `config/models.json` scores each model 0-10 per kind of work (planning, research, writing, coding, frontend, debugging, review, data, image), from public benchmarks where they exist and judgment where they don't (each entry cites its sources), plus a cost from 1 to 5 (how fast it uses up your plan, not just its price: Antigravity is 4 because its weekly allowance is small). Easy tasks weigh cost heavily and stop rewarding skill past "good enough"; hard ones still weigh it, so they go to Sonnet or sol before astra, Opus or Fable; only critical tasks ignore cost.
- **Quota.** Live usage comes from each tool (Codex's session logs, `agy usage`, Claude's status line). A tool is paused at 80% of its 5-hour window or 90% of its week, so the rest stays yours; change that under `limits` in `models.json`. Usage is checked every 30 seconds while agents work: one that crosses the limit is stopped, and the next model carries on from the changes it left in the files. Below 25% left, a tool is scored down for anything but critical work.
- **Review.** Medium-or-harder tasks that change files are checked by a model from another vendor, which reads the files, not the agent's report. On a fail, the agent gets the problems and one fix attempt. `--review all` reviews easy tasks too.
- **Learning.** Each finished task adds to its model's track record for that kind of work: passed review +1, unreviewed +0.3, fixed after review −0.5, issues left −1, failed −1, your `good` +1 and `bad` −1.5. That nudges routing by up to ±2, gently until there are a few results. It's kept in `state/outcomes.json`; delete the file to start over.
- **Cost.** Each task's tokens come from the agent's own log (found by a tag in its prompt) and show per task, per run and per tool. The quota bars show the whole accounts, so they also count your own use.

## Files

- In each project, `.orchestrate/<time>/` holds a run: `plan.json`, each task's report (`<task>.md`), reviews, `results.json` and `spent.json`. It ignores itself in git, and it's how `orchestrate` with no goal knows where to pick up.
- `config/models.json`: models, scores, sources, stop limits. Edit it when a model surprises you.
- `state/`: quota snapshot and track record (not in git).

## Develop

```sh
uv run --with pytest python -m pytest -q
```
