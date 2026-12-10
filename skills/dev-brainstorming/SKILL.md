---
name: dev-brainstorming
description: "Turn an idea into a design (and a spec when large) through collaborative dialogue that ends in ONE go for the whole build. Classifies the request first (spike / bounded / architectural), holds a hard approval gate before implementation, runs divergent options -> design -> spec grounded in real research, can show mockups in a browser companion, and hands off to dev-quick-build or dev-writing-plans. Triggers on: brainstorm, brainstorming, explore ideas, design session, scope this."
argument-hint: "[topic or problem statement]"
---

# dev-brainstorming: idea, design, one go

Turn an idea into a design through short collaborative dialogue, then ask for ONE go that covers the rest of
the run: spec, plan, build, and (only if the owner granted it) deploy. Classify first, say the classification
out loud so the owner can override it, then take the path.

Write everything the owner reads in their output style. With none set: lead with the answer, short sentences,
plain words.

> **Credit.** The spike/bounded/architectural tiering, the hard approval gate, the
> visual-companion concept, and the collaborative dialogue structure below are
> adapted, in places near-verbatim, from **`superpowers:brainstorming`** by
> **Jesse Vincent** (https://github.com/obra/superpowers), which is MIT-licensed.
> See [`../../THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md) for the full
> license text and attribution. The divergent-options research flow, the spec
> template, and the one-go approval table are original to this repository.
> Upstream is a reference only; this file is the source of truth for how the skill
> behaves here.

<HARD-GATE>
Do NOT invoke any implementation skill, write any code, scaffold any project, or take any implementation action until you have told your human partner what you intend and they have approved it (via the go table for anything that ships). This applies to EVERY path below - the ceremony scales with the task; the approval gate never does.
</HARD-GATE>

## Classify first: three paths

- **Spike**: a feasibility question ("can we...", "quick and dirty is fine") whose output is an answer, not
  code you keep. Say what you will try in 2 to 3 sentences, then find out as cheaply as correctness allows. No spec, no
  plan, no go table (nothing ships). Report a recommendation; anything built stays labelled throwaway. Any decision the
  owner makes on the findings is recorded in a dated note at wrap (`session-wrap`).
- **Bounded**: a well-scoped change to a flow that already exists in this repo (a flag, a small endpoint, a
  one-file fix). If there is no existing flow to read, it is not bounded. Ask the questions that matter,
  design in chat, show the go table, then build with `dev-quick-build`. No spec file, no plan document.
- **Architectural**: a new project or subsystem, or a change to interfaces others depend on. Research,
  options, design, a written spec, then `dev-writing-plans`.

When in doubt take the heavier path; a label chosen to skip work is itself the doubt. Hidden complexity found
mid-task upgrades the path (never the reverse): say so and step up.

A new skill or plugin feature: first ask whether it is a mode of an existing skill (the same job at another
moment); if so, design it as `references/<mode>.md` in that skill. Size it by simplicity before the design:
skill text by default, a script only for a step where a mistake costs money, data, or trust. A clearly one-off
operator run (a batch backfill, a data fix for a deadline): build the smallest scoped script, run it with checks,
capture the procedure as a checklist skill, and keep to one light review.

## Bounded path

1. Read the files, docs, and recent commits for the flow you are changing.
2. Ask only the questions that matter, one at a time. If the change touches who runs a tool or its safety
   controls, settle "who runs it" first (`references/go-table.md`).
3. Design in chat: approach, files touched, how it is tested.
4. Show the go table (`references/go-table.md`). After the go, pass the approval and each approved design decision
   to `dev-quick-build` (its runbook's Decisions section is their one home).

## Architectural path

### Phase 1: Diverge

Find the real options, then lead with a recommendation. Diverge in your own thinking and present a short ranked list.

1. **Clarify** the outcome (not the solution), who benefits, constraints, and why now. Several independent
   subsystems: decompose into sub-projects first, each with its own spec, plan, and build.
2. **Research before ideating**, delegating the reading to parallel reader subagents on a cheaper model that return
   summaries, not file dumps: existing code patterns, related issues/tasks in your task tracker, past conversation
   history (e.g. `session-vault-search` if configured), and prior recorded decisions (ADRs or decision logs in your
   repo).
   Demand analysis ("what should we build next?"): prioritize sources in order: customer actions in the product,
   direct customer support requests, existing usage, and AI chat/session history last (it measures asks to the
   assistant, not customers).
   A rule that applies across teams or repos (a time zone, a naming scheme, a currency): search for the standard
   already decided (merged PRs, design docs, decision records, project notes) and plan only its gaps.
3. **Options**: the 2 to 4 approaches the space really has, each with its tradeoff and a rough effort (S/M/L/XL).
   Settle cross-cutting axes first, each as its own question. Recommend ONE with a one-line why, through
   `AskUserQuestion` (recommended option first, marked "(Recommended)"). Names are the exception: ask about a
   name or slug in chat, each candidate as exact text in a code span, because the pop-up shortens names. Ask only real
   ambiguity, each with a default, and offer "accept all remaining recommendations".
4. **Visual companion**: offer it only when a question is clearer shown than told (a mockup, layout, or
   diagram), as its own message; if accepted, read `visual-companion.md` (uses `<project>/.brainstorm/`). When the
   ask IS the exact UI, propose an interactive mockup (an Artifact, CodePen, or shareable-by-URL canvas) and iterate
   until "lock this in"; its URL then goes into the spec, plan, PR, and deploy record.

### Phase 2: Converge

Lock the chosen approach in one sentence, then design it in sections scaled to their difficulty (architecture,
data flow, user experience, integration points, data model, edge cases, out of scope, dependencies), in units
with one clear purpose each. List unknowns, blockers apart from nice-to-knows.

### Phase 3: Spec, then the go

1. Write `docs/plans/YYYY-MM-DD-<topic>-spec.md` (date from the environment, never from memory). Sections: Problem,
   Solution, Architecture, Scope (in and out), Data Model, Integration Points, User Experience, Decisions (one tagged
   block per decision, `status=proposed`), Open Questions, Success Criteria. Commit it, with any keeper mockups.
2. Self-review the spec (placeholders, contradictions, scope too broad for one plan, ambiguity), then one
   spec-reviewer subagent pass with `spec-reviewer-prompt.md` (Approved or Issues Found). Fix and continue; this
   is a check, not a go.
3. Show the go table ([`references/go-table.md`](references/go-table.md)): the design in a few lines, the build size
   (`go = build N tasks, up to M review rounds`, N your estimate before the plan exists), each hard-list row, and the
   deploy line (default `push-ready, no deploy`). The spec is linked once, never something to read. On the go: accept
   the decision blocks and hand off to `dev-writing-plans`. A "change X" reply is applied and re-checked, and the
   table is shown again only if the change added scope.

## Rules

- The go table is the only approval on this chain: spec, plan, and build do not ask again unless the go is
  reopened (the three cases in `references/go-table.md`).
- Follow the project's existing patterns and read the current structure before proposing changes; propose no
  unrelated refactoring.
- Moving a live workload: measure whether it is live first, and propose the cheapest in-place option first.
- Plan on your strongest available model (raise effort before switching models), run reader subagents on a cheaper
  one, and build in a fresh session.
