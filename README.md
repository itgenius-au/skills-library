# skills-library

Public [Claude Code](https://docs.claude.com/en/docs/claude-code) skills from
**[itGenius](https://itgenius.com)**.

One plugin, one `skills/` directory. It bundles the skills we use every day: the
full development process from idea to shipped change, a second opinion from other
frontier models, safe build and deploy gates, git hygiene, a clean session wrap,
executive summaries, checked PDFs, and a pass that strips the AI tells out of your writing.

## Install

```text
/plugin marketplace add itgenius-au/skills-library
/plugin install skills-library@skills-library
```

Restart Claude Code (or start a new session) so the skills load.

## Start here

Three common ways in:

- **Build a feature.** Describe your idea, then run `dev-brainstorming` to agree a design and
  `dev-writing-plans` to turn it into a plan. For one small change, go straight to
  `dev-quick-build`.
- **Get a second opinion.** Run `review-swarm` over a plan, a decision, or a code change. Add
  `quick` for a faster panel.
- **Run Claude Code on a VM.** Follow the [setup spec](./docs/claude-code-vm-setup-spec.md) to
  keep Claude Code running all the time and steer it from your phone.

## What's inside

### The dev process

An idea becomes an approved design, a design becomes a plan, a plan gets built
and verified behind real gates. Each skill hands off to the next.

| Skill | What it does |
|---|---|
| `dev-brainstorming` | Turn a vague idea into a concrete, approved design or spec through dialogue. Holds a hard "no build before approval" gate; can open a visual companion in a browser. |
| `dev-writing-plans` | Turn an approved spec into a granular, dependency-ordered implementation plan, hardened by a review-until-consensus loop before any build. |
| `dev-quick-build` | Build and ship ONE small feature end to end in a session: worktree, TDD, multi-model review, safe deploy, browser verification. |
| `dev-auto-build` | Drive a plan to a push-ready branch, unattended: build per phase, verify, review to clean, stop at the human gate. |
| `dev-qa-verify` | The verification-before-completion gate: an interactive browser or persona pass that proves a change works on the real surface, then triages defects by severity. |
| `dev-debugging` | Reproduce on demand, form one hypothesis, isolate the cause with evidence, fix the root cause, then lock it with a regression test. |
| `dev-deploy-safely` | Production deploy gates: build-then-deploy-by-digest, served-image integrity, ancestor gate, full traffic on the new revision, rollback pointer, deploy record. |

The method behind these skills is written up in
[docs/build-and-ship-playbook.md](./docs/build-and-ship-playbook.md).

### Multi-model review

A different model catches blind spots yours misses.

| Skill | What it does |
|---|---|
| `review-swarm` | Run four independent models over one subject in a single pass (Codex, Gemini, GLM, and an isolated deep-reasoning Claude pass), then reconcile into one severity-ranked, consensus-tagged report. Has a quick mode. The review gate inside the build skills. |
| `review-with-codex` | Run OpenAI's Codex CLI, read-only, as a second reviewer for code, plans, decisions, or a build. |
| `review-with-gemini` | Run Google's Gemini CLI as a second reviewer under a read-only tool policy. |
| `review-with-glm` | Call z.ai's GLM models over HTTP as a reviewer, or offload a coding task to GLM. |
| `review-with-claude` | Run a deep-reasoning Claude model headless and read-only via `claude -p`, isolated from your session, as an independent reviewer. |
| `review-debate` | Run a 3-round debate between Claude, Gemini, and Codex: independent review, challenge disputes, then synthesize to consensus. |

### Session and repo hygiene

Keep the repo, the machine, and the session clean.

| Skill | What it does |
|---|---|
| `session-wrap` | End or checkpoint a session with one of four intents (done, pause, pick up, skill sweep): summarize, capture docs, handle git state behind a clean-tree gate, leave a self-sufficient resume prompt. |
| `session-dsp` | Squash the session's per-turn `wip` commits into one clean commit and push. Ships the wip-commit hook it pairs with. |
| `session-status-sweep` | Read-only report on every other live Claude Code session: the ask, branch, what is done, what waits on you, what is stuck. |
| `repo-cleanup` | Audit and safely clean up branches, worktrees, wip commits, and diverged main, plus a stale-work archive mode. Nothing is destroyed without proof no work is lost. |
| `repo-health-sweep` | Run every repo's own gates, produce one health map, and optionally auto-fix the fixable into push-ready branches. |
| `repo-context-cleanup` | Audit and trim the context Claude Code loads every session: CLAUDE.md files and the auto-memory store. |
| `machine-move` | Sync every repo before you switch machines (no uncommitted or unpushed work left behind), then set up the new machine. |
| `dev-update-env` | Audit and update CLI tools, MCP servers, and system packages on macOS or Linux, with one summary table and confirmation before any update. |
| `session-recovery` | Find background Claude Code sessions that went offline, check what each one was doing, and wake the ones you choose on their own threads. |
| `claude-vm-ops` | Operate a Claude Code VM safely: diagnose slowness, a lost or expiring sign-in, a full disk, or servers on an old version. Changes nothing without your approval. |
| `plugin-fresh-install-test` | Test what a brand-new machine actually gets from a Claude Code plugin (skills, SessionStart context, guards), graded from events, not the model's self-report. |
| `session-vault-setup` | Opt-in, least-privilege session logging from Claude Code (plus optional Codex and Antigravity sync) to your own Google BigQuery dataset, with secret redaction and daily backfill. |
| `session-vault-search` | Read-only recall of past sessions and decisions from your BigQuery Session Vault (pairs with `session-vault-setup`). |
| `claude-session-rename` | Safely rename a Claude Code session and repair sessions disconnected after a UI rename. |

### Writing and daily

| Skill | What it does |
|---|---|
| `exec-summary` | Turn complex content into a short plain-language executive summary: key points, numbered decisions with recommendations, next steps, bottom line. |
| `copy-humanizer` | Strip AI fingerprints from copy, blog posts, and email so it reads like a person wrote it. |
| `document-pdf` | Make a checked PDF from one Markdown source (reports, letters, agreements, evidence bundles), with a verify gate before you send anything. |
| `morning-brief` | Build a daily brief HUD from your own sources. |
| `go-request` | Shape an approval ask for sensitive actions (send, money, delete, authz) so one reply (`go`) answers it cleanly. |

### Team tools

Write to the tools your team works in, with checks before each write.

| Skill | What it does |
|---|---|
| `google-chat-update` | Post, reply, react, search and read Google Chat threads as a bot or as yourself, with a dry run, a duplicate-post check, and real mentions. |
| `asana-update` | Write to Asana through checked scripts: comments (with an author line and real mentions), edits, attachments, task create with a duplicate check, field updates, completion, and time entries. |
| `gws-drive-public-link-audit` | Find Google Drive files shared with anyone who has the link or with a whole domain, flag sensitive-looking names, then remove direct links on the owner's go, with a dry run and an undo log. Finding is read-only and never opens file content. |
| `docs-tabs` | Create a multi-tab Google Doc or add real navigable tabs to an existing Doc via the Google Docs API. |

### Guides

| Guide | What it covers |
|---|---|
| [Claude Code on a VM](./docs/claude-code-vm-setup-spec.md) | Run Claude Code on an always-on Linux VM and drive it from your phone. A full setup spec: sizing, systemd units, sign-in, updates, multiple accounts, security, and troubleshooting. Not tied to one cloud provider. |

## Prerequisites

You only need the tools for the skills you use.

- **`review-with-codex`, `review-debate`**: the Codex CLI (`npm install -g @openai/codex`)
  signed in with `codex login`.
- **`review-with-gemini`, `review-debate`**: the Gemini CLI
  (`npm install -g @google/gemini-cli`) plus a Gemini API key from
  [Google AI Studio](https://aistudio.google.com/apikey) as `GEMINI_API_KEY`.
- **`review-with-glm`**: a z.ai API key (GLM Coding Plan or pay-as-you-go) as
  `ZAI_API_KEY`. See [z.ai/subscribe](https://z.ai/subscribe).
- **`review-with-claude`**: the Claude Code CLI itself (`claude`), which the skill runs
  in an isolated read-only process. Model choice is yours to configure.
- **`review-swarm`**: orchestrates the four review skills above, so it needs
  whatever subset of those tools you have. It degrades if a leg is missing.
- **`document-pdf`**: Python 3 plus WeasyPrint, or a headless Chrome or Chromium,
  to build. A Markdown converter: `pandoc`, or the `markdown` Python package. The
  verify gate needs poppler (`pdfinfo`, `pdftotext`, `pdftoppm`). Optional scanned-PDF
  shrinking (`shrink_scanned_pdf.py`) also uses `pillow` and `img2pdf`.
- **`repo-cleanup`** archive mode: the `gh` and `gcloud` CLIs and a private
  cloud-storage bucket. The rest of the skill needs only git. The stale-work
  inventory uses `gh` and `jq` for open-PR data and degrades to branches only
  without them. The tag-trigger check needs Python 3 with PyYAML (`pip install pyyaml`).
- **`dev-brainstorming`** visual companion: Node.js. The rest of the skill needs nothing.
- **`plugin-fresh-install-test`**: the `claude` CLI and `jq`.
- **`review-swarm`** post-panel check (`postpanel.sh`): the `gh` CLI.
- **`session-status-sweep`, `repo-health-sweep`, `session-dsp`**: Python 3.
- **`session-recovery`**: Python 3 and the `claude` CLI, on the machine that runs the sessions.
- **`claude-vm-ops`**: a systemd-based Linux VM, laid out as in the VM guide. SSH access, with
  passwordless `sudo` for the admin user, plus Python 3 and `jq` on the VM. The update path also
  uses `npm` and the `claude` CLI; `jobs_unpushed.py` and `worktrees_sweep.py` use `git` and `gh`.
  Its tests use `pytest`.
- **`dev-quick-build`** optional GCE harness runner (`harness-vm.sh`): the `gcloud` CLI.
- **`dev-deploy-safely`** gate scripts (`gate-merge.sh`, `pr-checks-green.sh`, `codex-pr-review-wait.sh`):
  the `gh` CLI, `jq`, and Python 3 (plus optional `crane` CLI for unlabelled container image checks).
- **`review-swarm`** private-repo export (`redacted_export.py`): Python 3.12 or later.
- **`google-chat-update`**: Python 3 with `google-auth`, the `gcloud` CLI, and service account
  keys stored in Google Secret Manager. Bot posts need a Google Chat app service account.
  Reading, search, member lists, posting as yourself and reactions need a Google Workspace
  admin service account with domain-wide delegation. Set it up in
  `~/.claude/google-chat-update.config.json` (see the skill's `templates/` folder).
  Its tests use `pytest`.
- **`asana-update`**: Python 3 and an Asana token: a personal access token or a service
  account token, as `ASANA_TOKEN` or in Google Secret Manager (then also the `gcloud` CLI).
  Set it up in `~/.claude/asana-update.config.json` (see the skill's `templates/` folder).
  Its tests use `pytest`.
- **`gws-drive-public-link-audit`**: Python 3.10 or later with `google-auth` and `requests`
  (`pip install google-auth requests`), and a Google Workspace service account with
  domain-wide delegation, named by `--key-file` or `GOOGLE_APPLICATION_CREDENTIALS`. A
  Workspace super admin authorizes the scopes once (see the skill's `references/setup.md`).
  Its tests use `pytest`.
- **`session-vault-setup`**: your own GCP project with BigQuery and Secret Manager enabled, the
  `gcloud` and `bq` CLIs, `jq`, and Python 3 (3.10+ recommended for `gcloud`). Set it up in
  `~/.claude/session-vault-setup.config.json` (see the skill's `templates/` folder). Its tests
  use `pytest`.
- **`session-vault-search`**: `session-vault-setup` configured (`~/.claude/session-vault-setup.config.json`),
  `gcloud`, `bq`, and Python 3 (`pytest` for tests).
- **`claude-session-rename`, `go-request`**: Python 3 (standard library only; `pytest` for tests).
- **`docs-tabs`**: Python 3 (standard library only; `pytest` for tests) and a Google Docs API client
  (examples use the `gws` CLI).
- **Build and deploy skills**: adapt the deploy examples (containers, static,
  file hosts) to your own stack. They call the review skills above for their
  review gates.

Keys come from your own env or secret manager. Nothing here hard-codes a key.

## A note on the build and deploy skills

`dev-quick-build`, `dev-auto-build`, and `dev-deploy-safely` encode a specific, opinionated method. The gate concepts are general: TDD, multi-model review,
build-by-digest, served-image integrity, an ancestor gate, a rollback pointer, a
deploy record. The deploy commands use one stack as the worked example. Treat
them as a template to adapt, not a turnkey pipeline for every environment.

## Credits

Several skills in the dev process are adapted from the **Superpowers** Claude Code
plugin by **Jesse Vincent** (https://github.com/obra/superpowers), which is MIT
licensed: `dev-brainstorming`, `dev-writing-plans`, `dev-qa-verify`, and
`dev-debugging`. The `repo-context-cleanup` skill's `claude-md` mode is adapted from
Anthropic's **claude-md-management** plugin
(https://github.com/anthropics/claude-plugins-official/tree/main/plugins/claude-md-management),
which is Apache-2.0 licensed, and bundles three reference files from it. Full
attribution and both license texts are in
[THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).

## Contributing

Issues and pull requests welcome. See [CONTRIBUTING.md](./CONTRIBUTING.md). To report a
security problem, see [SECURITY.md](./SECURITY.md).

## License

[MIT](./LICENSE) © itGenius, except the third-party material noted in
[THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md): Superpowers (MIT, Jesse Vincent)
and Anthropic's claude-md-management (Apache-2.0).
