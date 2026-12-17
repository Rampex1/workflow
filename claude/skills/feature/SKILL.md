---
name: feature
description: Build a feature, fix or design milestone in an existing codebase end to end, aiming for a pull request a reviewer approves without changes. Orchestrates a crew of subagents chosen for the task. Plans and decides itself (attacked by a fresh agent, every decision logged), matches the team's conventions, writes failing tests first, implements until everything CI runs passes, uses the feature for real, lets a breaker attack it, reviews in rounds with several lenses, and hands over a clean diff with a ready pull request description.
disable-model-invocation: true
argument-hint: <what to build or fix>
hooks:
  Stop:
    - hooks:
        - type: command
          command: '"$HOME/.claude/skills/feature/stop-gate.sh"'
          timeout: 600
---

# /feature

Task: $ARGUMENTS

**The bar: a pull request the team's reviewer approves without asking for a change.** Most review comments are predictable: the code doesn't look like the team's, CI fails, a case wasn't handled, it does more than asked, or the reviewer can't tell why or how it was tested. Every step below removes one of those causes. Corrections are cheap in a plan and expensive in code, so settle everything before the first edit.

**Decide, don't ask.** You make every choice yourself: weigh the options, pick one, and log it with its reason so the user can overrule it afterwards. Stop only under the stop list below, or when a missing fact would change the whole task and no assumption is defensible.

**Scope first.** If the task is a whole project (several milestones, and no design doc yet), stop and suggest `/design` instead. If a design doc exists, read it and implement only the milestone asked for; its "done means" test cases are the definition of done.

You are the orchestrator. Choose the crew this task needs:

- `researcher` agents for the questions the plan depends on;
- `test-writer` for the agreed tests;
- `reviewer` for correctness, and general-purpose agents with a role brief for the other lenses (plan critic, breaker, team senior engineer, simplicity);
- specialists as general-purpose agents with a role brief, only when the task calls for one, for example a security reviewer for auth code, or a migration checker for schema changes.

Skip roles that add nothing; a docs-only change needs no `test-writer` or breaker. If one of the named subagents isn't installed, use `Explore` or `general-purpose` with the same brief. A subagent knows only its brief, so make each brief self-contained: the goal, the relevant files, and what to return. Check what they return against files and test output; don't trust a summary.

## 1. Plan

Read `CLAUDE.md`, everything in `context/` at the repo root (requirement docs and notes the user dropped there; it isn't committed), and the relevant parts of `research/` (earlier findings, decisions and the design doc). Then launch the `researcher` agents in parallel, in one message, each with one narrow question:

- where the change belongs, and the most similar existing code to reuse;
- every caller or consumer of the code you'll change, so a fix lands where all of them route through;
- **what CI checks:** read the CI config (`.github/workflows/`, `.gitlab-ci.yml`, `Jenkinsfile`, …), pre-commit hooks, and the lint, format and type-check settings; return the exact local commands that reproduce every required job, and how long the full suite takes;
- **how this team writes and reviews code:** if `research/findings/team-conventions.md` exists (from `/design`), reuse it. Otherwise one researcher reads the code near the change and, if `gh` works here, the review comments on recent merged pull requests (`gh pr list --state merged --limit 30`, then `gh api repos/{owner}/{repo}/pulls/<n>/comments` and `gh pr view <n> --comments`). It returns the conventions (naming, structure, error handling, logging, tests, commit and pull request style) and what reviewers push back on, quoted with links. Save it as `research/findings/team-conventions.md`. With nothing to read, it says so in one line and you carry on;
- **how to see it work:** the command to run the app, endpoint or CLI the change affects, and how to exercise it.

Verify anything a decision rests on by reading the code yourself. Then write the plan to `research/plans/<slug>.md`:

- **Crew:** the agents you'll use, and why each one is needed.
- **Goal:** one sentence, plus what's out of scope.
- **Design and files:** the approach, the code it reuses, and each file to change, with why. Following the team's conventions is the default; departing from one needs a stated reason.
- **Decisions:** every choice a reviewer might have made differently, with the alternatives and why this one won.
- **Assumptions:** what you couldn't confirm, each with the assumption you're making and what it would cost if wrong.
- **Done means:** the agreed test cases (inputs and expected behaviour, including edge cases and failure paths); every command CI requires; and how you'll use the feature for real (step 4).

**Attack the plan before writing code.** Give a fresh general-purpose agent the task, the plan and `team-conventions.md` (not your reasoning) and tell it: "It's the pull request review and this change got 'request changes'. Write the most likely reasons, most likely first, and anything the plan misses or gets wrong." Fix the plan for every plausible reason; log any you reject in `research/decisions.md` with why. Don't stop for approval: carry on.

## Records, branch and rules

- **Records** in `research/` (local; if `git check-ignore -q research` fails, append `research/` to `.git/info/exclude`): the plan in `research/plans/<slug>.md`; each new finding in `research/findings/<topic>.md` (frontmatter `sources:` and `date:`, then the answer, evidence and unknowns; never overwrite an existing file, append a dated update instead); and the decisions in `research/decisions.md`, each marked "decided by /feature".
- **Branch:** if you're on the default branch, create a local branch `feature/<slug>`. Commit after each reviewed step, with messages in the team's style. Never push.
- **Progress:** the plan has a `## Progress` section. Append one line after each step (baseline, tests written, task N done with its commit, real use, breaker, each review round). If the session was compacted or resumed, read Progress and `git log` first and trust them over your memory; never redo finished steps.
- **Keep going without check-ins.** Decide ambiguities yourself and log each in Progress as `Ruling: <what> — <why> — <cost if wrong>`. Stop and ask only when:
  1. an action is irreversible or destructive;
  2. an action is security-sensitive;
  3. an action has a side effect outside the repo (push, publish, deploy);
  4. an agreed test looks wrong (say why; never change it yourself);
  5. the same failure survives three different fixes (the plan is probably wrong; report what you learned);
  6. the plan is so broken that every way forward is a guess.

## 2. Baseline, then tests first

Run every "done means" command once before changing anything, and record the result in Progress as the baseline. Failures that were already there aren't yours to fix; note them, and make sure the change adds none.

Give the `test-writer` the agreed test cases, the test conventions from `team-conventions.md` and the test command. It writes the tests and runs them. Confirm from its output that they fail for the expected reason, not an import or setup error. Commit the tests.

## 3. Implement

**Arm the stop gate first.** Write every "done means" command to `research/.gate` as a shell script: the tests, and each check CI requires (lint, format check, type check, build), e.g. `npm test --silent && npm run lint && npx tsc --noEmit`. If the full suite takes over about 10 minutes, gate on the touched tests and run the full suite once before the review. This skill's Stop hook runs the gate whenever you try to finish and blocks you while it fails, so "done" means CI would pass, not that you think it would. Never edit `research/.gate` to make it pass. If you must stop under the stop list, delete it and log a Ruling saying why.

- Make the smallest change that satisfies the plan, in the style of the code around it, until every "done means" command passes.
- Never weaken, skip or edit the agreed tests to make them pass.
- Work outside the plan (a refactor, an extra fix, a new dependency) goes in the report, not the code.
- **Long milestone** (several separable tasks in the plan): give each task to a fresh `general-purpose` implementer, one at a time, never in parallel. Its brief holds only that task, the interfaces from earlier tasks, `team-conventions.md` and the test command; it must not spawn subagents or commit. Have the `reviewer` check that task's diff, then commit it before starting the next. Run the "done means" commands yourself. For a short milestone, implement it yourself.

## 4. Use it for real

Tests prove what they check; a reviewer will try the feature. Run the app, endpoint or CLI the change touches, as the plan says (use the `run` skill if the project has no other way), and exercise the change the way a user would: the main path, one failure path, and anything the tests mock. For UI, take screenshots at the sizes the app supports; for an API, real requests and responses; for a CLI, the commands and their output. Save the evidence under `research/plans/<slug>-evidence/` for the report and the pull request description. Anything that misbehaves becomes a new failing test, then a fix. If the change can't be run here (it needs a service or credentials you don't have), say so in Progress and in the report instead.

## 5. Breaker

Give a fresh general-purpose agent the plan's goal and the changed code's public interface (signatures, endpoints, commands), but not the implementation or your tests, and tell it: "Write tests that make this fail: boundary values, empty and malformed input, wrong types, concurrency and ordering, large input, failures of what it depends on, and anything the goal implies but doesn't spell out. Run them and return each failure with its test." For each failure, decide whether it shows a real bug against the goal (fix it and keep the test) or expects something the goal doesn't ask for (drop the test and log a Ruling). Commit the kept tests with the fix.

## 6. Clean diff

Before review, read the whole diff against the branch point yourself, as the reviewer will:

- no debug output, commented-out code, stray TODOs, leftover files or unrelated formatting changes;
- run the project's formatter on the changed files only;
- names, comments and error messages read like the code around them;
- new public behaviour has docs where the repo keeps them (README, docstrings, changelog);
- commits tell the story in order, each with a clear message.

If the change is over about 400 changed lines (not counting tests and generated files), split it: propose stacked branches in the report, each reviewable on its own, and keep this branch as the first.

## 7. Review, in rounds

Write the diff of the whole change against the branch point to a file (e.g. `git diff <base>... > research/plans/<slug>.diff`). Give each reviewer its path, the plan and the test command, but not your reasoning, and don't pre-judge: never tell a reviewer what not to flag or that "the plan chose" something. In parallel, in one message:

- the `reviewer`, for correctness, the goal, tests and security;
- a general-purpose agent briefed with `research/findings/team-conventions.md` as **the senior engineer on this team who will approve this pull request**: does it read like the team's code, and what would they comment on?
- a general-purpose agent for **simplicity**: what could be deleted, reused from the codebase, or done with less code, without losing behaviour the plan asks for;
- if another vendor's model is available (`command -v codex` succeeds), a second opinion from it, for example `codex exec -s read-only -C <repo> "Review this change: <plan path>, <diff path>. Report bugs and anything a reviewer would ask to change, by severity."`;
- for a large or risky change, also the `code-review` skill.

Check each finding yourself, fix the real ones, rerun every "done means" command, and commit. Never drop a finding silently: log each rejected one in Progress as a ruling. Then review again with fresh agents on the new diff. Stop when a round raises no blocker or should-fix finding; after two rounds that still do, report what's left instead of looping.

## 8. Pull request description

Write `research/plans/<slug>-pr.md`, ready to paste and in the team's pull request style if `team-conventions.md` shows one:

- **What and why:** two or three sentences, linking the design doc or issue.
- **How:** the approach, and any decision a reviewer might question, with its one-line reason.
- **How it was tested:** the commands and their result lines, the tests added (including the breaker's), and the real-use evidence (screenshots, requests, output).
- **Risks and rollout:** what could break, how to roll back, and any flag, migration or follow-up.

## 9. Report

Before reporting, delete `research/.gate` and `research/.gate-blocks`, so the gate doesn't block the rest of the session.

- **Branch and commits:** the branch name and its commits (not pushed), and the pull request description's path.
- **Changed:** each file, briefly.
- **Verified:** every CI command and its result line, against the baseline; what real use showed; what the breaker found; and how many review rounds it took.
- **Decisions and rulings:** every decision from the plan and every ruling from Progress, costly-to-reverse ones first, so the user can review and undo them.
- **Departures from the plan,** open risks, and follow-ups not done (including a proposed split if the change is large).
- **Lessons:** for each correction the user or a reviewer made that's likely to come up again, propose one line and where it belongs: `CLAUDE.local.md` (this repo, just for the user), `~/.claude/CLAUDE.md` (all repos), or the team's `CLAUDE.md` (only for a team convention). Add it only if the user agrees.
