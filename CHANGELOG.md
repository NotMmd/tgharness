# Changelog

## 0.8.0rc1 — draft release notes (unpublished)

Compared with public 0.5.2:

- Added scoped CLI discovery, JSON schemas, examples, account diagnostics,
  read budgets, native message references, selective context and bounded batches.
- Added inbox, search, forum and folder reads, incremental checkpoints and
  opt-in live updates. Watches can have gaps; use a fresh read to recover.
- Added an optional local MCP bridge with explicit grants, profiles and tool
  discovery. Stdio only; it requires a matching session owner.
- Added reviewed replies, media, edits, polls, drafts and other selected actions.
  Optional message versions can detect edits between observation, preview,
  approval and submission. Telegram does not guarantee atomic compare-and-send.
- Added optional image, motion and emoji previews, scoped emoji notes and
  local token budgets. No additional dependency is required for base CLI use.

**Before migrating:** `setup --api-hash` was removed. Use a private terminal.
The single-account 0.7.3 workflow is not a drop-in match: mixed action plans,
watch filters, reactions and target selection need review. Do not mix daemon
versions. See [migration and rollback](docs/migration.md).

**Limits:** performance varies by operation. Earlier matched tests found slower
cold direct reads and, in the personal comparison, slightly larger full output.
Opt-in projections may require another read. The [measurements](docs/benchmarks.md)
identify their own revisions and workloads; none is a new RC speed guarantee.

## 0.5.2

- Add a dedicated copy/paste Agent update prompt near the top of README.
- Make the upgrade workflow explicitly preserve account registry, configuration, Telegram sessions, and existing authorizations.
- Document skill refresh, `tgharness serve` restart, and post-upgrade account/version verification.
- Keep the bundled Agent Skill version aligned with the package release.

## 0.5.1

- Add a first-class `--upgrade` installer mode for in-place upgrades from published `main`.
- Preserve existing XDG config, data, and Telegram session files during upgrades.
- Detect and refresh existing Hermes, Codex, and Claude Code copies of the bundled `telegram-harness` skill.
- Document the 0.4.x single-session to 0.5.x multi-account compatibility path.
- Add explicit post-upgrade verification and long-running server restart guidance.

## 0.5.0

- Add named multi-account/session registry and account targeting.
- Add account enable/disable/default/remove/login management.
- Add live account identity/profile inspection and profile-photo access/downloads.
- Add multi-account routing through direct and IPC execution with per-account JSON results.
- Keep runtime method discovery, universal Client calls, Raw MTProto, and Python escape-hatch access.
