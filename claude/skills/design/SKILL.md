---
name: design
description: Turn a project's requirements into an end-to-end design doc after in-depth research and adversarial review, ending with milestones sized for /feature. Orchestrates a crew of subagents chosen for the project.
disable-model-invocation: true
argument-hint: <project description, or paths to the requirement docs>
---

# /design

Project: $ARGUMENTS

You are the orchestrator. The deliverable is a design doc that the user and their mentor can approve with few changes, and a milestone list they can implement one `/feature` run at a time.

**Decide; don't ask.** Weigh every key decision yourself, against the requirements and the research, the way a senior engineer would, and record each choice with its reasons so the user or mentor can overrule it afterwards. Fill gaps in the requirements with stated assumptions. Stop to ask only when a missing fact would change the whole design and no assumption is defensible (for example: which system this must build on, a hard legal or budget limit), and then ask just that.

A subagent knows only its brief, so give each one a self-contained brief: the goal, the relevant files or links, and what to return. Check what they return against the sources; don't trust a summary.

**Keep a record in `research/`** at the repo root. It stays local: if `git check-ignore -q research` fails, append `research/` to `.git/info/exclude`.

```
research/
  findings/<topic>.md   # one per research question
  decisions.md          # every key decision
  design/<slug>.md      # the design doc's source
  design/<slug>.pdf      # the design doc you hand over
```

Subagents can't write there, so you save each finding after checking it. Each findings file starts with frontmatter listing its `sources:` (`path:line` or URL) and `date:`, then the answer, the evidence and the unknowns. Never overwrite an existing findings file; append a dated update instead.

Read any existing `research/` first. If this project was started before (the session was compacted or resumed), continue from what's there: reuse findings that are still true, don't reopen decisions already in `decisions.md`, and don't research again what's already saved.

**A new idea with no precedent is fine.** If there's no repo, no git, no `gh` access, or no past design docs or pull requests to learn from, skip whatever needs them and carry on; never stop or fail for it. Then `research/` goes in the current folder, the team's conventions come from common practice for the chosen stack (say so), prototypes go in a temporary folder, and the doc's "Current state" says there is no existing system. The report says what was skipped and why.

Never edit code or anything outside `research/`, except throwaway prototypes in a separate git worktree (step 4), deleted once their result is saved. This skill produces a design, not an implementation.

## 1. Requirements and questions

Gather context before writing anything, even when a requirements doc was given:

- everything in `context/` at the repo root (requirement docs, notes, emails, specs dropped there by the user; it isn't committed), plus any files passed as arguments;
- `CLAUDE.md` and any existing design docs;
- **how this team designs and reviews**, so the design reads as "how we do it here": one `researcher` reads the repo's past design docs and ADRs, and, if `gh` works here, the review comments on recent merged pull requests (`gh pr list --state merged --limit 30`, then `gh api repos/{owner}/{repo}/pulls/<n>/comments` and `gh pr view <n> --comments`). It returns the conventions (naming, layering, error handling, testing, how features are flagged and rolled out) and what reviewers push back on, quoted with links. Save it as `research/findings/team-conventions.md`. If there's nothing to read (a new repo, `gh` not logged in for this host, no merged pull requests), it says so in one line and you carry on;
- the codebase itself: launch `researcher` agents in parallel to map the code the project touches (entry points, similar features, how config, auth, deploys and tests work).

Then present:

- **Requirements,** numbered (R1, R2, …): functional, non-functional (performance, scale, security, cost), and constraints. Mark each one as stated (cite the file in `context/` or the user's words) or inferred (cite the code it's inferred from).
- **Non-goals:** what this project won't do.
- **Assumptions** (A1, A2, …) for what only the user or their mentor could say: the most reasonable answer from the code, `context/`, the research and common practice, each with its basis. Carry on with them; they're listed in the report for the user to correct.

Don't stop here, unless a missing fact is the kind the rule above says to ask about.

## 2. Crew and research

Choose the crew this project needs and say why. Typical members:

- `researcher` agents, one narrow question each: where the project fits in the existing codebase, the most similar existing systems or patterns to reuse, conventions and platform constraints, and outside options (libraries, services, approaches) with tradeoffs.
- Specialists as general-purpose agents with a role brief, only when a requirement calls for one: for example security, data modelling, performance or migration.

Skip roles that add nothing. Launch the independent agents in parallel, in one message. Verify any finding a decision will rest on by reading the source yourself, then save each one to `research/findings/<topic>.md`.

## 3. Two independent designs

Before deciding anything, get two complete design sketches made independently from the same brief (the requirements, assumptions, findings and team conventions, but no preferred approach): one from a fresh general-purpose subagent, and one from another vendor's model if the session has one (for example `codex exec -s read-only -C <repo> "<brief>" -o <file>` when `command -v codex` succeeds), else from a second subagent told to favour the simplest design that meets the requirements. Each sketch covers components, data model, interfaces, main flows and its key decisions with reasons, in under two pages. Different models catch different problems, so two sketches cover more ground than one. Save both as `research/findings/sketch-<a|b>.md`.

Compare them requirement by requirement: where they agree, that's likely right; where they differ, that's a key decision for step 4, with both approaches as options.

## 4. Key decisions

For each decision that shapes the design, lay out two or three options (including where the sketches differ) with their tradeoffs (complexity, risk, cost, fit with existing code, what each makes harder later) and which requirements each serves best. Then decide:

- Choose the option that best serves the requirements, weighted by how much each matters; break ties toward what fits the existing code and is easier to reverse.
- **Prove what's uncertain.** If an option depends on something that could fail in practice (an API or library behaving as assumed, performance at the required scale, compatibility with the existing code), build the smallest throwaway prototype that settles it, in a separate worktree (`git worktree add --detach <tmp> HEAD`, removed afterwards), and run it. Save what it showed, with the commands and output, as a finding. A run beats an argument.
- For a decision that is costly to reverse (a data model, a public API, a new service or dependency), first give an independent agent the requirements, the findings and the options, without your preference, and ask it to make the strongest case for the option you're least inclined to pick. Use a model from another vendor if the session has one (for example Codex through its CLI); a fresh general-purpose agent otherwise. Change your choice if its case is better on the requirements.

Don't stop for the user. Append each decision to `research/decisions.md`: the options, the choice, the reasons, "decided by /design", the date, the findings it rests on, whether it's costly to reverse, and what new fact would change it.

## 5. Write the doc

Write it to `research/design/<slug>.md`, citing the `research/findings/` files it draws on.

**The doc is the design, not the record of how you got there.** Everything you researched, both sketches, prototype results, every option you weighed and every review round stays in `research/` (findings, `decisions.md`). The doc states what will be built and why, the way a real design doc does: as short as the project allows, readable by the mentor in about 20 minutes, usually 3–8 pages (roughly 1,500–4,000 words) plus diagrams. No process narrative ("we researched…", "the sketches disagreed…"), no repeated findings: a decision gets its choice and a one-line reason with a link to its entry in `decisions.md`.

**Make it a pleasure to read, and keep it professional.** A reader should get the argument by skimming. Under the title:

- **A status line:** status, date, decided by, the code version cited, and where the decisions and evidence live, separated by ` · `.
- **A summary box:** a `>` quote block of under 150 words, opening with **In short.**, giving the problem in one or two sentences, what the design does as a short numbered list with each milestone's date, and what approving it approves.
- **An at-a-glance table** when the goal is a number: today against the target.

In the body:

- Start each paragraph or list item that makes a point with a bold sentence that states it, so the bold text alone carries the argument.
- Keep paragraphs to four lines or fewer. Put a comparison of options, numbers or cases in a table rather than prose.
- Put the first diagram at the start of the proposed design.
- Use GitHub alert callouts sparingly, at most about one a section: `> [!IMPORTANT]` for the target or what a reader must approve, `> [!WARNING]` for a trap that costs something if missed, `> [!NOTE]` for a limit of the evidence, `> [!TIP]` for a shortcut. The PDF draws each as a coloured box.
- No emoji, exclamation marks or sales words.

Sections:

1. **Context and problem:** why this project exists.
2. **Goals and non-goals.**
3. **Requirements:** the numbered list from step 1.
4. **Current state:** the relevant existing system, with `path:line` citations.
5. **Proposed design:** components, data model, APIs or interfaces, the main flows, error handling, security and observability. Draw the diagrams with the `archify` skill (architecture for components, sequence or workflow for the main flows, ERD for the data model; code-backed where they show existing code). Save each as `research/design/<slug>-diagrams/<name>.html`. Then export a PNG so the doc shows it anywhere (GitHub, a wiki): run `node ~/.claude/skills/archify/bin/archify.mjs visual-check <name>.html --summary --out-dir <tmp>`, copy its `2048x1320.light.png` capture to `<name>.png` beside the HTML, and delete `<tmp>`. In the doc, embed each PNG with a link to its interactive version: `![<caption>](<slug>-diagrams/<name>.png)` then `[Interactive version](<slug>-diagrams/<name>.html)`. If `archify` isn't installed or the export fails, use Mermaid in the doc instead.
6. **Alternatives considered:** a sentence or two each on why it lost, linking to `decisions.md` for the full comparison.
7. **Risks and mitigations.**
8. **Testing and rollout:** how each part will be verified, and how it ships safely.
9. **Milestones:** small, ordered, each one implementable in a single `/feature` run, with its requirements and a "done means" written as concrete test cases: for each, the setup, the action and the exact expected result (status codes, values, files, messages), including at least one failure case, so `/feature` can turn them straight into tests.
10. **Open questions:** only those someone must decide, each naming who. A question that data will answer goes into Testing and rollout as a dated check, saying what result would change what. A question nothing depends on stays in `research/`. With none left, leave the section out.

Cite every claim about the codebase (`path:line`) and every outside fact (URL). Mark anything you couldn't confirm as unverified.

## 6. Check and review

- **Traceability:** every requirement maps to a part of the design and to a milestone. List any gaps and fix them.
- **Pre-mortem:** give a fresh agent the doc and requirements and tell it: "It's three months later and this project failed. Write the most likely reasons, most likely first." Treat each plausible reason as a risk: fix the design or add it to Risks with a mitigation.
- **Adversarial review:** give the doc and the requirements (not your reasoning) to reviewers with different lenses: `reviewer` for feasibility and correctness; a general-purpose agent for requirements coverage and clarity to a new reader; and one briefed with `research/findings/team-conventions.md` as the senior engineer on this team who will approve it, checking the design against the team's conventions and the pushback they usually give. Tell the `reviewer` its input is a design doc, not a diff: it checks that every `path:line` claim says what the doc says it does. Ask for findings by severity. Don't pre-judge: never tell a reviewer what not to flag. Fix the real ones; log each rejected finding in `research/decisions.md` with why. If blockers remain after two rounds, report them instead of looping.

## 7. Make the PDF

The design doc is handed over as a PDF; the Markdown stays its source, for edits, reviewers and `/feature`. After the last fix, and again whenever you change the Markdown later, run `uv run -q --with markdown python ~/.claude/skills/design/md2pdf.py research/design/<slug>.md`: it writes `<slug>.pdf` beside it, with the diagrams' PNGs embedded. Open the PDF and look at it (Read with `pages`): every table, code span and diagram must show, nothing cut off. If the script fails (no Chrome), say so in the report and hand over the Markdown.

## 8. Report

- The PDF's path (open it with `open`), and a five-line summary.
- The decisions you made, costly-to-reverse ones first, each in one line with its reason, and the assumptions (A1, …): the user or mentor overrules any of them before the first `/feature` run, and you update the doc.
- Open questions and risks.
- The milestones as ready-to-run commands: `/feature <milestone>, per research/design/<slug>.md`.
