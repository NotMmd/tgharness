# Changelog

## 1.0.1 — Direct file transfers

- Stream uploads from the original file. Drop the 16 MiB upload and 32 MiB album caps and fixed CLI download budgets.
- Restore [trusted local scripts](docs/cli.md#trusted-local-scripts), including paths, mixed batches and native media for MTProto users and bots.
- [Release notes](docs/releases/1.0.1.md) · [Upgrade guide](docs/migration.md)

## 1.0.0 — Telegram CLI and MCP Server for AI Agents

[Release notes](docs/releases/1.0.0.md) · [Detailed changes](docs/releases/1.0.0-details.md#what-changed) · [Reproducible measurements](docs/benchmarks.md#version-100) · [Migration and rollback](docs/migration.md)

- Back up existing agent skills before replacing them. The bundled guide now covers QR sign-in, bot protocols, proxy settings and recovery.
- Run one reviewed Mini App interaction with sandboxed Chromium. Draft a Gram transfer offline, then connect separately in a private terminal for wallet approval.
- Inspect [Mini App links and public TON addresses](docs/public-tools.md) offline. Request bot metadata over MTProto or opt into TON Center balance and transaction lookups.
- Find a Telegram message by link, sender, file type or topic. Follow the reply, inspect a quote, or load only new messages after a checkpoint.
- [Delegate actions and login](docs/cli.md#delegate-an-account) per verified account. Use `account permissions NAME --full` for unattended setup or `--off` to revoke it. This build [replaces the first 1.0.0 artifacts](docs/migration.md#replacing-the-original-100-build).
- Connect an agent over local MCP with explicit chat grants, optional discovery, media previews and individually reviewed actions.
- Review the sender, destination, message version and staged attachments. Recover an uncertain result by receipt rather than resubmission.
- In offline full-history reads vs v0.5.2, median latency with the daemon fell from 922.29 to 168.653 ms (81.71% lower). Cold direct reads were 5.20% slower. On 1.0.0, brief history used 78.97% fewer output tokens than full, omitting some metadata.
- The repeated caption task improved evidence and call-budget compliance, not factual accuracy. See the [scores and limitations](docs/releases/1.0.0-details.md#did-answers-get-more-accurate).
- Before upgrading, review the change from MIT to [MITNC-1.0](LICENSE), the removal of `setup --api-hash` and the requirement for matching CLI, daemon and bridge builds.
- Link personal accounts by phone or terminal QR. Pin the sender ID, configure an optional per-account proxy and choose MTProto or HTTP Bot API for a bot. A failed request never changes protocols or senders automatically.
- Use `help account login` for a specific command, or read the agent's structured error hints. Check storage locally and opt into GitHub release checks.

`0.8.0rc1` below was an internal milestone, not an intervening public release.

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
