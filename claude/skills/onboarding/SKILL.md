---
name: onboarding
description: Take the user from knowing nothing about a repository to understanding all of it. Builds a cited map of the whole codebase with Archify diagrams and a verified setup, then teaches it as a course of short, active lessons (predict, trace, explain back, change something small) ordered from the big picture to the details, with spaced quizzes and a mastery map, ending in a capstone and a first real contribution. /onboarding [area] builds or updates the course (the area goes first), /onboarding next runs the next lesson, /onboarding quiz quizzes what's due, /onboarding status shows the map.
disable-model-invocation: true
argument-hint: "[area to start with] | next | quiz | status"
---

# /onboarding

Request: $ARGUMENTS

**The goal: from zero to full understanding of this repository.** "Full" means the user can explain its architecture and why it is built that way, trace any main flow through the code, predict what a change or a failure does, find where any common change goes, and run, test and debug it alone. Reading a doc doesn't get there; practice does. So you build a map of the repo, then teach it as a course of short lessons in which the user does the thinking: predicting before reading, tracing, explaining back in their own words, and changing small things. Retrieval spread over days makes it stick.

**Decide, don't ask.** Choose the order, the depth and the exercises yourself. If the user named an area, it comes first; otherwise start where the code is most central and most changed.

Every claim about the code cites `path:line`; mark anything you couldn't confirm as unverified. Everything goes in `research/onboarding/` at the repo root, which stays local: if `git check-ignore -q research` fails, append `research/` to `.git/info/exclude`. Never edit the repo's code, except in the throwaway practice worktree below.

Pick the mode from the request: `next` → **Lesson**; `quiz` → **Quiz**; `status` → **Status**; anything else (empty or an area) → **Build**. If no course exists yet, every mode builds it first.

## Build

If `research/onboarding/course.md` already exists, update it instead: re-check only what changed since the commit stamped in it (`git diff <commit>..HEAD --stat`), and fix the map, lessons and diagrams those changes touch.

### 1. Map the whole repo

Read `CLAUDE.md`, `context/`, the README and any existing `research/`. If `graphify-out/graph.json` exists, query it first (`graphify query`, `path`, `explain`) and pass what you learn into the briefs; for a large repo with no graph, suggest the user run `/graphify` once. Then launch `researcher` agents in parallel, in one message, one narrow question each:

- the subsystems: each part of the repo, what it's for, and how the parts depend on each other;
- entry points and the main flows (a request, a job, a command), each traced end to end;
- the data model (tables, schemas, key types) and where data enters, changes and leaves;
- how to build, run, test and debug locally (exact commands);
- config, environments, deployment and observability (logs, metrics, alerts);
- conventions the code follows (structure, naming, error handling, testing style);
- **why it's built this way:** design docs, ADRs, and the history of the main parts (`git log` of the key files, and, if `gh` works here, the pull requests that shaped them), returning the key decisions with links.

Run yourself what researchers can't: the most-changed files (`git log --format= --name-only | sort | uniq -c | sort -rn | head -30`) and `CODEOWNERS`. Check what they return against the code before using it. Save each finding to `research/findings/<topic>.md` (frontmatter `sources:` and `date:`; never overwrite, append a dated update), so `/design` and `/feature` can reuse them.

### 2. Prove the setup

Run the build and the tests. Record what worked, what failed and how you fixed it (missing env vars, services to start, slow tests). If something can't run locally, say so. A setup step that hasn't been run is marked unverified.

### 3. Diagrams

With the `archify` skill, draw from the code (repository-backed): one architecture diagram of the whole repo, one per subsystem that has real internal structure, and a sequence diagram for each main flow. Save each as `research/onboarding/diagrams/<name>.html`, then export a PNG: run `node ~/.claude/skills/archify/bin/archify.mjs visual-check <name>.html --summary --out-dir <tmp>`, copy its `2048x1320.light.png` capture to `<name>.png` beside the HTML, and delete `<tmp>`. If `archify` isn't installed or the export fails, use Mermaid instead.

### 4. The map doc

Write `research/onboarding/map.md`: the whole repo on about three pages, for reference while learning. Start with `Built at <commit> on <date>`.

1. **What it is:** one paragraph, then the architecture diagram (`![Architecture](diagrams/architecture.png)` and `[Interactive version](diagrams/architecture.html)`).
2. **Subsystems:** a table: each part, what it's for, its entry point (`path:line`), what it depends on, and its owner.
3. **Main flows:** each as numbered steps with `path:line`, with its sequence diagram.
4. **Run, test, debug:** the commands from step 2, and the gotchas you hit.
5. **Where changes go:** "To add X, edit Y" for the most common changes.
6. **Conventions:** the rules a reviewer would flag.
7. **Why it's this way:** the key decisions and their reasons, with links.
8. **Glossary:** domain terms and abbreviations, one line each.
9. **Questions for your mentor:** what the code and its history don't answer.

### 5. The course

Write `research/onboarding/course.md`: the lessons, in order, from the big picture to the details. Each lesson takes 20–30 minutes and covers one thing the user should be able to do afterwards. The order:

1. **Run it:** clone to green tests, then use the product once as a user would.
2. **The big picture:** the subsystems and how one main flow crosses them.
3. **One lesson per subsystem,** the named area first, then by how central and how often changed: its job, its main files, its data, its flow, and how it fails.
4. **Cross-cutting:** config and environments, testing, deployment, observability, security.
5. **Why it's this way:** the key decisions, and what would break if they were reversed.
6. **Capstone:** explain the whole architecture back, unprompted, and trace a flow chosen at random.
7. **First contribution:** a real, small change (an open good-first-issue, or a small gap you found), made by the user with you as a guide.

For each lesson write: the goal ("After this you can…"), the files to read, in order, and the exercises below. Add a `## Progress` table with one row per lesson (status: not started, in progress, passed, with the date and the evidence). Then report where the map and the course are, and offer the first lesson.

## Lesson

Read `course.md`, `map.md` and `research/onboarding/quiz-log.md`. If any quiz questions are due, start with up to three of them (as in **Quiz**). Then teach the first lesson not yet passed:

1. **Predict first.** Before showing anything, ask what the user expects: "How do you think an upload gets from the API to storage?" Their guess makes the explanation stick, and shows you what they already have wrong.
2. **Explain briefly,** in a few paragraphs, with the lesson's diagram and the files in reading order. Point at the code (`path:line`); don't paste it.
3. **Exercises,** one at a time, waiting for each answer:
   - **trace:** follow one input through the code, naming each file and function in order;
   - **predict:** what happens if X fails or Y changes; if it can be run, have them run it and paste the output;
   - **locate:** where would you make a given change;
   - **hands-on:** a small change in a throwaway worktree (`git worktree add ../<repo>-practice`), such as adding a log line and seeing it, breaking a test on purpose and reading the failure, or setting a breakpoint in the flow; remove the worktree at the end of the lesson;
   - **explain back:** the user explains what they learned in their own words, as if to a new teammate.
4. **Grade strictly** (as in **Quiz**). The lesson passes when the explanation covers its goal and most exercises are right; otherwise mark it in progress, note the gap, and start the next lesson there.

Update the lesson's row in `## Progress` with the date and the evidence, add its key questions to `quiz-log.md` (due in 1 day), and end with what's next.

## Quiz

Read `map.md`, `course.md` and `quiz-log.md` (create it if missing). Ask five questions, **one at a time**, waiting for each answer. Start with those that are due, then add new ones from passed lessons, mixing:

- **recall:** "Where is auth checked?"
- **trace:** "A request hits `/upload`. Which files does it pass through, in order?"
- **predict:** "What happens if Redis is down?" Have the user guess first. If it can be run, have them run it and paste the output; otherwise check the code together.
- **locate:** "Where would you add a new field to the user profile?"
- **why:** "Why does the worker retry instead of the API?"
- **spot the flaw:** "Someone says uploads are retried by the worker. What's wrong with that?" Use a plausible claim that is false in this code.

Ground every question in the code, not just the docs. Don't give hints before the user answers. Grade strictly: right means the user stated the key point themselves; a vague or incomplete answer is partly right; never credit them with an insight they didn't express.

- **Wrong or partly right:** don't reveal the answer yet. Ask one narrower question that exposes the gap ("Then where does it get the user from?"), and let them try again. The logged result stays the first grade. If the user says "just tell me", skip the follow-up.
- **Right:** about once a quiz, push back ("Are you sure? What about X?") and make them defend it.

Then show the correct answer with `path:line` and one line of why it matters.

Append each question to `quiz-log.md` with the date, its lesson, the result and when it's next due: wrong → next session, partly right → in 3 days, right → in 10 days, right a second time in a row → retired. End with the score and the one topic to reread.

## Status

Show the mastery map: each lesson with its status and evidence, the quiz score per lesson over the last few quizzes, what's due, and how far the user is from full understanding (lessons passed of all, and the capstone). Name the next lesson.
