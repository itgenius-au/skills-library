# Changelog

This project uses semantic versions. A new or renamed skill is a minor bump. A fix or a docs
change is a patch.

## 1.7.2 - 2026-12-17

- Add the display name "itGenius Skills Library", so Claude apps show a friendly name instead of
  `skills-library`. The plugin ID and install command do not change.

## 1.7.1 - 2026-12-12

- `asana-update`: resolve `--assignee <email>` in the target task's own workspace when alternate
  credentials (`--token-secret`) or an empty default `workspace_gid` are used, sharing the token
  and workspace read with `--add-follower`.

## 1.7.0 - 2026-12-10

- Refreshed 26 public skills and `docs/build-and-ship-playbook.md` to current versions:
  - Review family: `review-swarm` (added `quick_swarm.py`, `review_budget.py`, `new-run-dir.sh`),
    `review-with-claude` (`recover_report.py`, docs-vs-code loop), `review-with-codex`,
    `review-with-gemini` (fast-model default, `--deep` flag), `review-with-glm`, `review-debate`.
  - Dev process: `dev-brainstorming` (`go-table.md`), `dev-writing-plans` (`plan_growth_check.py`),
    `dev-quick-build` (optional `harness-vm.sh`), `dev-auto-build`, `dev-qa-verify`, `dev-debugging`,
    `dev-deploy-safely` (`codex-pr-review-wait.sh`, `first-deploy-cloud-run.md`,
    `github-deploy-gate-standard.md`), and `docs/build-and-ship-playbook.md`.
  - Session, VM & repo hygiene: `claude-vm-ops`, `session-wrap`, `session-recovery` (added
    `session_pin.py` and `~/.claude/session-recovery.config.json`), `session-dsp`,
    `session-status-sweep`, `repo-cleanup`, `repo-context-cleanup`, `plugin-fresh-install-test`,
    `machine-move`.
  - Team tools & writing: `asana-update`, `google-chat-update`, `document-pdf` (added
    `shrink_scanned_pdf.py`), `exec-summary`.
- Added 4 new skills:
  - `session-vault-search`: read-only recall of past sessions from your BigQuery Session Vault
    (pairs with `session-vault-setup`, sharing `~/.claude/session-vault-setup.config.json`).
  - `claude-session-rename`: safely rename Claude Code sessions and repair orphan title stubs.
  - `docs-tabs`: create multi-tab Google Docs or add tabs to an existing Doc via the Docs API.
  - `go-request`: shape approval asks for sensitive actions so one reply (`go`) answers cleanly.

## 1.6.0 - 2026-12-10

- Added `session-vault-setup`: opt-in session logging from Claude Code (plus optional Codex
  Desktop and Antigravity sync) to your own Google BigQuery dataset using a least-privilege
  service account in an isolated `gcloud` config, with secret redaction on by default and
  daily backfill. Reads `~/.claude/session-vault-setup.config.json` (template in
  `skills/session-vault-setup/templates/session-vault-setup.config.example.json`).

## 1.5.0 - 2026-11-30

- Added `gws-drive-public-link-audit`: find Google Drive files shared with anyone who has the link
  or with a whole domain, then remove the direct links on the owner's go, with a dry run and an
  undo log. It reads a service-account key you name with `--key-file` or
  `GOOGLE_APPLICATION_CREDENTIALS`. Needs Python 3.10 or later and `pip install google-auth requests`.
- Retired the nine expired rename aliases: `ai-debate`, `cleanup-git`, `codex-review`,
  `deploy-safely`, `fable-review`, `gemini-review`, `quad-review`, `triple-review` and
  `zai-review`. Use `review-debate`, `repo-cleanup`, `review-with-codex`, `dev-deploy-safely`,
  `review-with-claude`, `review-with-gemini`, `review-swarm` (for both `quad-review` and
  `triple-review`) and `review-with-glm`. The README "Renamed skills" table is gone.

## 1.4.0 - 2026-11-05

- Added two team-tool skills: `google-chat-update` (post, reply, react, search and read
  Google Chat) and `asana-update` (checked Asana writes: comments, edits, attachments,
  tasks, fields and time). Each reads its own config file under `~/.claude/`.

## 1.3.1 - 2026-10-30

- Fixed `redact_doc.py --check`: it no longer prints a sensitive value found in a file name.

## 1.3.0 - 2026-10-30

- Added two skills for VM operators: `claude-vm-ops` and `session-recovery`.
- Added a secret scanner to `session-dsp`. `session-wrap` runs it before each push.
- Refreshed the review and dev skills, `session-wrap`, and `exec-summary` to the current versions.
- Split `review-swarm`, `dev-quick-build`, and `session-wrap` into a short `SKILL.md` plus
  reference files.
- Moved model names out of skill text, into each skill's wrapper script or one reference file.
- Added repo and install check scripts, plus `CONTRIBUTING.md`, `SECURITY.md`, and this changelog.

## 1.2.1 - 2026-10-30

- Added the [Claude Code on a VM](./docs/claude-code-vm-setup-spec.md) setup guide.

## 1.2.0 - 2026-10-22

- Fixed the plugin load failure by removing the `skills` list from `marketplace.json`.
- Refreshed 18 skills to the current versions.
- Renamed 8 skills. The old names stay as aliases until 2026-11-21.
- Added 7 skills.

## 1.1.0 - 2026-09-16

- Published the full dev process: the `dev-*` skills and the build and ship playbook.

## 1.0.0 - 2026-09-04

- First single-plugin release.
