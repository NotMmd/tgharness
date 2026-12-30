# Migration to 1.0.0

Use a separate environment to try 1.0.0 without replacing an existing CLI or
daemon. This guide distinguishes the public v0.5.2 release from a separate
single-account 0.7.3 build. Review [command compatibility](#command-compatibility)
before switching.

## Replacing the original 1.0.0 build

The `v1.0.0` tag moved from `3d20b48`. Existing installations will not detect a version increase. Download all three replacement assets into an empty directory and verify them as shown below. For an existing wheel install, activate the original environment and run `python -m pip install --force-reinstall --no-deps ./tgharness-1.0.0-py3-none-any.whl`. Refresh the [bundled skill](../skills/telegram-harness/SKILL.md) separately. For a Git checkout, review local changes and fetch the replacement tag explicitly with `git fetch origin +refs/tags/v1.0.0:refs/tags/v1.0.0` before upgrading the checkout. Restart the daemon and bridge together. Verify `tgharness account permissions --help`; the old build lacks that command.

## Install into a fresh directory

From [v1.0.0 release assets](https://github.com/NotMmd/tgharness/releases/tag/v1.0.0), download
`tgharness-1.0.0-py3-none-any.whl`, `tgharness-1.0.0.tar.gz` and `SHA256SUMS`
into one directory. Use the package archive, not GitHub's automatic source
snapshot. Run `sha256sum -c SHA256SUMS` there (macOS: `shasum -a 256 -c SHA256SUMS`).
Checksums detect corruption but do not prove authorship. The bootstrap script
tracks `main`; use the wheel below for the pinned version.

```sh
umask 077
python3.12 -m venv ./tg-env
./tg-env/bin/python -m pip install ./tgharness-1.0.0-py3-none-any.whl
./tg-env/bin/tgharness --version
./tg-env/bin/tgharness help account login
./tg-env/bin/tgharness --agent --compact examples history
```

If `account` is an invalid command, check `type -a tgharness` and compare
`--version` with the explicit path above. Starting a new shell does not
upgrade the executable. For personal QR login, install `qrencode`, then use
`./tg-env/bin/tgharness account login work --qr` for an existing alias or
`./tg-env/bin/tgharness account add work --login --qr` for a new one.
Use a private terminal and do not share the QR code.

The wheel contains the CLI and library, not their dependencies. Installation
requires an index or a compatible pre-populated wheelhouse. No login or session
is needed for these local checks. For reproducible dependencies use the included
source archive, extract it, then run `uv sync --locked --compile-bytecode --no-editable --python 3.12`
from the directory with `uv.lock`. Use a fresh environment, not the one that
runs your current CLI. The optional agent guide is in `skills/telegram-harness/`
in the source archive. Review before copying it; the wheel does not update skills.

- Base CLI: Python 3.10+, PyroTGFork `>=2.2.24,<3`. The test matrix targets 3.10–3.12.
- MCP: Python 3.11+ and `mcp` extra (SDK `>=2.4.1,<2.5`). On 3.10 the dependency
  marker skips the SDK even if requested. The CLI remains usable.
- Optional `tokens` needs local vocabularies; `preview` needs Pillow; `frames`
  adds PyAV and rlottie for motion. Install the selected extras on the executing
  daemon, not just the bridge. Native wheel availability depends on the platform.
  For example, with Python 3.12 and the wheel in the current directory:

```sh
./tg-env/bin/python -m pip install './tgharness-1.0.0-py3-none-any.whl[mcp,tokens,preview,frames]'
./tg-env/bin/tgharness mcp --help
```

See [token preparation](cli.md#optional-token-budget-for-history) and
[MCP configuration](mcp.md). Preparing the vocabularies is a separate download.

## Command compatibility

Counts are unique top-level argparse names including aliases, not numbers of
MCP tools or guarantees about behavior. They exclude nested subcommands.

| Source | Names | Same names in 1.0.0 | New in 1.0.0 vs source |
|---|---:|---:|---:|
| GitHub `v0.5.2` | 27 | 27 | 67 |
| Single-account installation 0.7.3 | 36 | 31 | 63 |
| TGHarness 1.0.0 | 94 | 94 | 0 |

The public tag `v0.5.2` (`5da5c7c`) and the pre-release `main` snapshot (`a51d992`) differ in packaging, license
and presentation, not CLI code. All public global flags remain. The public
`setup --api-hash` flag is intentionally gone. No public account subcommand
was removed. Use `account status NAME` for a local check. For the older
single-account installation, the five missing names are the first five rows
below. Use an explicit `--account NAME` **before** the command.

| Old invocation | Migration and limits |
|---|---|
| `act` | Split into independent reads and individually authorized actions. Use `batch` for reads only. Replies use `send --reply-to`; reactions use `react`. No mixed action replay or continue-on-error switch. |
| `member` | `members CHAT --limit 5` pages visible members. For an exact user, an authorized operator can use `call get_chat_member` with `chat_id,user_id`. A missing page entry is not absence. |
| `read` | This **marks messages as seen**. It was not a history fetch. Use Telegram manually or an expressly authorized operator's `call read_chat_history` with `chat_id,max_id`. `history` for passive reads. |
| `resolve-chat` | Use `dialogs --limit 20` and its cursor, match the requested title or username locally, confirm the ID with `get-chat`. Ask on ambiguity. No implicit fuzzy pick. `resolve` is for t.me message links. |
| `typing` | This sends a chat action. Operator-only `call send_chat_action` uses `chat_id`, `action` (e.g. `{"$enum":"ChatAction.TYPING"}`) and optional `message_thread_id`. Not a read. |
| `setup` | Enter credentials privately in the interactive wizard. Do not supply the hash on argv, send it to an agent or rerun setup on a working session. |
| `capabilities` | For local discovery use `--agent commands`. For a specific account use `capabilities --chat CHAT --local`. Omitting `--local` can make online checks. |
| `context` | Replace `CHAT --focus ID` with `context LINK --focus auto` using a message link or complete native ref. `quote` targets the row containing the quote. For a recent window use bounded `history`; old truncation and exclusion flags are not accepted. |
| `batch` | Pipe a JSON object with `requests` (1–8 independent reads). See `--agent examples batch`. Check each result; no `--operations` array or mixed writes. |
| `watch` | Requires an events-enabled owner. Use `--new`, `--edits`, `--reactions`, `--deletes` and `--limit` instead of `--types` and `--count`. Filter incoming messages downstream only when `outgoing` is explicitly false. No membership-update stream or exact `--incoming-only` parity. |
| `send` | `--thread` becomes `--topic`; use `--dry-run` to preview. Reviewed mode needs approval. [Delegated mode](cli.md#delegate-an-account) sends immediately by default. |
| `search` | `--topic` replaces `--thread`. Use a bounded view and pagination instead of `--max-text`; no identical character cutoff. |
| `react` | Use `set`, `add` or `remove` and the specific reaction. Inspect your current choices before removing one. No reviewed `--big` or blanket `--clear`. |

`call`, `raw`, `python` and `exec` are unrestricted operator interfaces, **not**
agent tools, permission upgrades or fallbacks after denial. Do not automate
those substitutions. Retain a legacy workflow separately if it requires the
exact behavior, without opening a second owner of the same session. For
reviewed edits, deletions and transfers use the explicit `*-message` commands,
not the similarly named unrestricted legacy CLI commands. A successful preview
does not mean delivery. Check receipts after ambiguous outcomes; never replay.

## Cutover and rollback checklist

- [ ] Record old executable, interpreter, matched daemon and bridge commands,
  skill version, grants, config and data locations. Keep the old environment.
  Avoid putting account details, sessions or secrets in a distribution.
- [ ] Verify the new installation offline first. Audit aliases and write boundaries, test
  scripts against the new grammar, and explicitly approve any real cutover.
- [ ] At an authorized maintenance window, stop new requests and resolve pending
  receipts. Stop the old owner cleanly before any new one opens the session.
  Back up closed local state privately. Never run `setup` to fix IPC mismatch.
- [ ] Switch CLI, `serve`, and MCP as a unit. Scoped IPC uses `scoped.v4.` plus
  feature-specific prefixes, not a universal version handshake. `DAEMON_OUTDATED`
  means stop and match versions, not retry with a weaker request. No fallback to
  direct execution to evade ownership. Reauthorize events and write scopes separately.
- [ ] Verify local `doctor` and `account status NAME` before a separately allowed
  read-only identity check. Verify the expected account, peer and matching IPC.
  Restart watches with a fresh cursor and backfill gaps; do not reuse approvals.
- [ ] To roll back, quiesce the new owner, reconcile receipts and stop it.
  Restore the previous executables, matching daemon, bridge, guide and settings.
  Do not overwrite newer session files or replay uncertain writes. If local state
  is incompatible, isolate it for operator review before reopening any account.
  If only evaluating offline, discard the isolated environment; no live changes
  need undoing.
