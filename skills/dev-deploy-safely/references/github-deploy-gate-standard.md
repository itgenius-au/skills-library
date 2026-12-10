# GitHub deploy gate: repo tiers and the required-check gate

## Principle

- **Merging to the default branch is the deploy action.** No human holds production deploy rights. A CI identity deploys, and the only way to trigger it is to land code on the branch it is bound to. So branch protection is the production control.
- **At zero required approvals, the required status checks are the only gate.** They are mandatory, never an empty list, on any repo where a merge deploys. Engineers self-merge, and the automated gate replaces the human one.

## Repo tiers

Classify a repo before you apply the standard.

| Tier | Definition | What applies |
|---|---|---|
| A | A merge to the default branch deploys, and a real CI suite exists | The full deploy gate |
| B | A merge deploys through a build trigger, but there is no functional CI gate | The gate applies, and the CI gap must be closed first. This is the highest risk: no test gate and no second reviewer |
| C | A merge does not deploy (releases go through a skill or another platform) | Baseline hygiene only |
| D | Restricted circle: engineering has no write, or the content is confidential (HR or board material) | Never loosen. It may need stricter review than the default |

Re-verify a repo's tier from its workflows and cloud build triggers (see "Does merging this deploy?" in `SKILL.md`) before you rely on prior classifications.

## Deploy gate settings (tier A and B)

On the branch that triggers the production deploy:

- Pull request required. Required approvals 0. Code-owner review off (it recreates the queue).
- Required status checks: the full CI suite. Branch must be up to date (except on repos where rapid non-deploy doc merges make strict up-to-date checks impractical and another gate checks base health).
- Conversation resolution required. Stale approvals dismissed.
- No force pushes, no deletions. Admins are not enforced, to keep an emergency path.
- Confirm the exact check names that report before you require them, and send the FULL ruleset on a PUT: a partial PUT drops other fields.
