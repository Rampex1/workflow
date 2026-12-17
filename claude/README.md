# claude

My Claude Code skills and subagents.

## Install

```sh
# from this folder: symlink, so edits here apply right away
mkdir -p ~/.claude/skills ~/.claude/agents
for d in skills/*/; do [ "$d" = skills/external/ ] || ln -sfn "$PWD/$d" ~/.claude/skills/$(basename "$d"); done
for f in agents/*.md; do ln -sf "$PWD/$f" ~/.claude/agents/; done
```

Start a new Claude Code session to pick them up. Rerun only when you add a new skill or subagent.

### Share skills with Codex and Antigravity

Both read `~/.agents/skills/<name>/SKILL.md`, and follow folder symlinks. `notify` stays Claude-only: it switches a Claude Code hook.

```sh
# from this folder
mkdir -p ~/.agents/skills
for d in design feature onboarding; do ln -sfn "$PWD/skills/$d" ~/.agents/skills/$d; done
for d in archify graphify; do ln -sfn ~/.claude/skills/$d ~/.agents/skills/$d; done   # installed separately
```

Check with `/skills` in Antigravity or `$` in Codex. A skill whose frontmatter isn't valid YAML is skipped there without a word (Claude Code is more forgiving): quote values that start with `[`, like `argument-hint: "[area] | quiz"`.

## Phone notifications

Per session and off by default. When on, a Telegram bot messages you "Claude finished: <project>" plus the tail of Claude's last message each time Claude finishes a task. While notifications are on, Claude ends a reply with `⏭ more to do` when work is left; then the message starts with ⏸ and has a **Continue** button: tap it (within an hour) and that session picks up again as if you'd typed "continue". The paused message also shows your plan usage (`Session 23% (resets 17:00) · Week 41%`) so you can decide whether to spend more. Otherwise it starts with ✅, with no button. To give a session any other prompt, reply to its message in Telegram (swipe left on it, type, send); the session picks up your reply as its next prompt and 👍 marks it received. Works on both kinds of message within an hour; only replies from your own chat count. In a long session, if Claude seems to have forgotten the marker, run `/notify on` again. Needs `jq`.

One-time setup: install the `/notify` skill (the Install loop above), symlink the hook and add it to `~/.claude/settings.json`:

```sh
mkdir -p ~/.claude/hooks && ln -sf "$PWD/hooks/notify-phone.sh" ~/.claude/hooks/
```

```json
"hooks": {
  "Stop": [{ "hooks": [{ "type": "command", "command": "\"$HOME/.claude/hooks/notify-phone.sh\"", "asyncRewake": true, "timeout": 3700 }] }]
}
```

Usage comes from the status line (hooks don't receive it), so also symlink `hooks/statusline.sh` the same way and add `"statusLine": { "type": "command", "command": "\"$HOME/.claude/hooks/statusline.sh\"" }`. It shows the same usage line at the bottom of the terminal.

Turn it on:

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token it gives you.
2. Send your new bot any message, then get your chat id from `curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"` (the `"chat":{"id":...}` number).
3. Save both once, in `~/.claude/telegram.env` (outside every repo; the token is a secret, so keep it private):

```sh
printf 'TELEGRAM_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\n' '<TOKEN>' '<CHAT_ID>' > ~/.claude/telegram.env && chmod 600 ~/.claude/telegram.env
```

Then, in any session, type `/notify on`, `/notify on <name>` (titles that session's messages, e.g. `/notify on auth refactor`, so you can tell sessions apart; default is the project folder name) or `/notify off`. It applies to that session only; new sessions start off.

With the orchestrator's phone listener running (`orchestrate phone --install`, see [orchestrator](../orchestrator/README.md)), replies work past the hour too (typed into the session's Rex pane), and a session waiting on a permission prompt messages you with the prompt: reply with the option's number. That needs the hook on `Notification` as well:

```json
"Notification": [{ "hooks": [{ "type": "command", "command": "\"$HOME/.claude/hooks/notify-phone.sh\"", "timeout": 30 }] }]
```

## External

Skills and plugins by others that I've installed: one folder each in [`skills/external/`](skills/external/), with source, install command and usage (archify, graphify, i-have-adhd, impeccable, ponytail).

## Context

Put anything that isn't in the codebase (a mentor's requirements doc, meeting notes, Slack threads, API specs) in `context/` at the root of the repo you're working in. Both skills read it, along with the codebase, before asking anything. Keep it out of git without touching the team's `.gitignore`:

```sh
mkdir -p context && echo "context/" >> .git/info/exclude
```

## Research

The skills keep a record of their work in `research/` at the repo root: `findings/` (one cited file per research question), `decisions.md`, `design/<slug>.md` and its PDF (from `/design`), `plans/<slug>.md` (from `/feature`) and `onboarding/` (from `/onboarding`: the map, the course and your quiz log). It stays local: the skills add it to `.git/info/exclude`, and later runs reuse it.

## Skills

- `/design <project or requirement docs>`: requirements with stated assumptions, research by a crew chosen for the project (including your team's conventions from past docs and review comments), two independent design sketches (Claude and Codex), key decisions it makes itself, with throwaway prototypes for anything uncertain and a devil's advocate for hard-to-undo ones, then a cited design doc, handed over as a PDF and checked by a pre-mortem and reviewers (one as your team's senior engineer), ending with milestones sized for `/feature` whose "done" is concrete test cases. It asks you only for a fact that would change the whole design; the report lists every decision and assumption for you or your mentor to overrule.
- `/feature <task or milestone>`: runs a change end to end, aiming for a pull request the team approves without changes, orchestrating a crew it picks from the subagents below. It plans and decides itself: `researcher` agents find where the change belongs, what CI runs and how your team writes and reviews code (from past pull request review comments), then a fresh agent attacks the plan as a rejected pull request would. Without check-ins, on a local `feature/<slug>` branch (never pushed): a baseline run, failing tests first (`test-writer`), implementation, real use of the feature (screenshots, requests or output as evidence), a breaker agent that tries to make it fail, a clean-diff pass, and review in rounds by several lenses (`reviewer`, your team's senior engineer, simplicity, Codex if installed) until none raises a blocker. A Progress log survives compaction, and every judgment call is logged as a ruling. A Stop hook (`stop-gate.sh`) blocks it from finishing while anything CI would check fails. Ends with a ready pull request description and a report: commits, decisions and rulings, and proposed lessons for `CLAUDE.md`.
- `/onboarding [area] | next | quiz | status`: takes you from knowing nothing about a repo to understanding all of it. It maps the whole codebase (subsystems, main flows, data, setup verified by running it, conventions, and why it's built this way from its history), draws Archify diagrams, and writes a short cited map. Then it teaches the repo as a course of 20–30 minute lessons, big picture first, then each part (the area you name first): you predict before it explains, trace flows, change small things in a throwaway worktree and explain back in your own words. Strict grading, spaced quizzes and a mastery map track you, ending in a capstone and a guided first contribution.

## Subagents

Claude delegates to these on its own when a task matches, or ask by name ("have the reviewer check this diff").

- `researcher`: read-only; answers one focused question with cited evidence, options and unknowns.
- `test-writer`: writes tests in the codebase's style and runs them; never changes the code under test.
- `reviewer`: harsh, independent review of a diff against its goal; reports findings with severity, never edits.
