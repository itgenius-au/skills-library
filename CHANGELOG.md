# Changelog

This project uses semantic versions. A new or renamed skill is a minor bump. A fix or a docs
change is a patch.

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
