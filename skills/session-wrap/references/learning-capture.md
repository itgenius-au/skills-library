# Step 4: learning capture (every intent except dcp; pause reads it without the scan and the deep pass)

`CLAUDE_SKILL_DIR` is this skill's folder; if you read this file from disk, put that folder in its place.

## Contents

- [Where lessons go](#where-lessons-go)
- [Checklist](#checklist)
- [Improvement decision](#improvement-decision)
- [Recommendations block](#recommendations-block)

## Where lessons go

Depth goes in project docs (`{child}/docs/*.md`). Memory and CLAUDE.md hold tight one-line pointers and routing, never doc-level prose, because the memory index loads into every session. Extend the project's existing doc before creating a new parent-level memory entry, and follow the store's own write conventions (a tiered store puts a cross-project domain fact in its bundle sub-index).

**Routing test before any `feedback` or `reference` memory:** would a teammate's agent hit this lesson? If so write it to a shared home (the skill it belongs to, a shared gotchas/reference doc, or the project's docs), not memory. Memory keeps only what is private to the person.

| Priority | Target | What belongs there |
|---|---|---|
| 1 | Child `docs/architecture.md`, `docs/deployment.md`, topic docs | System shape, deploy commands and verification, integration behavior |
| 2 | Child `docs/gotchas.md`, `.claude/CLAUDE.md` or `AGENTS.md` | Project footguns; routing pointers to new docs |
| 3 | Parent orchestrator docs | Cross-project patterns only |

## Checklist

- Architecture, infrastructure, environment or deployment process changed; a deploy or rollback happened; external service behavior learned; new credentials, services, webhooks or scheduled jobs introduced.
- Project instructions or routing became stale. Any doc created or substantially extended gets a CLAUDE.md routing line, and the CLAUDE.md lines for this feature area still tell the truth.
- A gotcha was discovered. A transferable rule stuck in a dated doc (plan, deploy record, audit) is promoted to `gotchas.md` or the evergreen doc; if this session restated such a rule, the promotion is overdue.
- A process or standard that your team documents changed: update that team doc or list updating it as a Pending item (Step 2) with what changed and a **Recommend:** line.
- Child core docs exist and are accurate (`docs/gotchas.md` always; `architecture.md` and `deployment.md` where something deploys). A child `AGENTS.md` that duplicates CLAUDE.md and drifted becomes a symlink to `.claude/CLAUDE.md`.

## Improvement decision

On every done wrap ask: did a reusable procedure, workflow or rule emerge? Judge it yourself; the scan's `EVIDENCE` and `INFERRED` lines only supplement it. A clearly reusable procedure or rule counts at n=1. An explicit user directive counts at n=1 ("from now on", "update the skill", "why isn't this a skill", "make this a hook", "I didn't ask for that"); assistant prose such as "I've updated the skill" is not one. A weak signal (a bare repeated correction or redo, a recurring tool error) counts only at n>=2.

| Signal | Target | Handling |
|---|---|---|
| A rule that was wrong or restated | `CLAUDE.md` or `gotchas.md` | apply now |
| A lesson or corrected fact for an existing skill | that skill's notes | apply now |
| A reusable procedure, a re-typed prompt, a rule that must happen every time, a lesson a second repo needs | new skill, skill change, hook or plugin | ship without asking |

Held for a go, whatever the target: deleting or retiring a skill, hook or text; loosening a guard on sends to customers or vendors or on authz to another person's access. A new always/never rule, gate or guard names the old rule it retires.

## Recommendations block

Only held items go in it; ship-without-asking items are listed under "Applied doc updates" with their PR links. One numbered item per candidate: a bold one-sentence lead naming the target and the change, then **Evidence:** (the quote or what happened, with links), **Next step:** (the ship path and who approves), **Recommend:** (approve, decline or defer, with a few words of why; in a done wrap never defer). Show it with [`go-request`](../../go-request/SKILL.md) (decisions, at most 5 items) ending `Reply "go" to accept every recommendation, or tell me what to change.` Everything ships at Step 7, not here.
