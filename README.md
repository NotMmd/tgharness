<div align="center">

<img src="assets/banner.jpg" alt="TGHarness" width="100%">

# TGHarness — Telegram CLI and MCP Server for AI Agents

*Search Telegram chats, follow replies and review messages before sending them.*

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](#quickstart)
[![MCP over stdio](https://img.shields.io/badge/MCP-stdio-267653?style=flat-square)](#connect-an-mcp-client)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-995019?style=flat-square)](LICENSE)

[Quickstart](#quickstart) · [Upgrade](#upgrade) · [Agent prompts](#give-this-to-your-agent) · [CLI guide](docs/cli.md) · [MCP setup](docs/mcp.md) · [Benchmarks](docs/benchmarks.md#version-100) · [Release notes](docs/releases/1.0.1.md)

</div>

TGHarness connects Telegram user accounts and bots to your terminal or an AI agent. Use the **CLI** for interactive work and JSON scripts. Use the **local MCP server** to give an agent access to specific accounts, chats and tools.

[Follow a reply](#read-a-conversation) from a message link, [send without terminal approval](#let-an-agent-act-without-a-terminal), [preview a response](#review-a-reply) or [give an agent read access to one chat](#connect-an-mcp-client).

> [!IMPORTANT]
> **PyroTGFork, not upstream Pyrogram.** TGHarness installs `pyrotgfork` for MTProto. Its Python import is `pyrogram`. Don't install both packages in the same environment or copy signatures from upstream Pyrogram. Use the [fork documentation](https://telegramplayground.github.io/pyrogram/index.html) and the [agent reference](skills/telegram-harness/references/PYROTGFORK.md).

## Quickstart

Choose **one** installation method. The CLI needs Python 3.10+; MCP needs Python 3.11+ and the `mcp` extra. Already installed? [Upgrade your existing copy](#upgrade) instead.

### CLI and agent skill

Review [bootstrap.sh](bootstrap.sh) and [install.sh](install.sh) before running them. This installs the CLI from the default branch, detects supported agent runtimes and leaves Telegram login to you.

```sh
curl -fsSL https://raw.githubusercontent.com/NotMmd/tgharness/main/bootstrap.sh | bash -s -- --no-setup
```

To select a skill destination, add `--agent hermes-agent` or `--agent codex` after `--no-setup`. See [skill installation](docs/cli.md#hermes-agent) for other options.

### CLI and MCP in a virtual environment

```sh
git clone https://github.com/NotMmd/tgharness.git
cd tgharness
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install '.[mcp]'
```

Use `.` instead of `'.[mcp]'` for an isolated CLI without MCP. To install a specific release instead of following `main`, use the [wheel and checksums](docs/migration.md#install-into-a-fresh-directory).

### Verify without logging in

```sh
tgharness --version
tgharness help account login
tgharness --agent --compact examples history
```

Run `tgharness` in a terminal for the menu. `examples history` prints example requests, not your messages. If `account` is an invalid command, run `type -a tgharness` and compare the versions at the listed paths. For the checkout above, try `.venv/bin/tgharness --version`. Starting a new shell won't upgrade an older binary.

## Connect an account

Run `tgharness setup` in a private terminal. Choose **User** or **Bot** first. Only bots need a protocol choice.

| Account | Sign-in | Best for |
|---|---|---|
| User · MTProto | [Telegram API ID and hash](https://my.telegram.org/apps), then phone or QR | Personal chats, history, search and replies |
| Bot · MTProto (recommended) | API ID, hash and bot token | Live events and client operations allowed for bots |
| Bot · HTTP Bot API | Bot token only | Identity, numeric chat checks and reviewed plain-text sends |

For first-time QR login, install `qrencode` and run `tgharness setup --qr` **instead** of `setup`. On your phone, open **Settings → Devices → Link Desktop Device**. QR replaces the phone code, not your app credentials.

> [!WARNING]
> Keep login codes, QR images, bot tokens, API hashes, passwords and session files out of chat and logs. Use the private wizard or an owner-controlled login helper.

Use `tgharness account list` to find the account name. If you configure both protocols for one bot, give each route a separate alias. A failed send never switches to another protocol or to your personal account. [Account setup and proxies →](docs/cli.md#sender-identity-and-bot-protocols)

## Read a conversation

Replace `work`, `@example` and the message link with an authorized user account, chat and message. These commands read Telegram data.

```sh
tgharness --agent --account work --view brief history @example --limit 10
tgharness --agent --account work search @example "release date"
tgharness --agent --account work context https://t.me/example/7/42 --focus reply
```

Use `--view detail` when a short result omits evidence you need. For ongoing conversations, [read only changes](docs/cli.md#poll-only-new-messages) or [stream events](docs/cli.md#stream-live-events). Neither requires rereading the entire chat.

## Let an agent act without a terminal

A trusted agent with operator shell access can set up one account when you ask it to. For an existing session, it can run `tgharness account permissions work --full` once. This verifies the sender, enables immediate actions and helper login, and returns MCP settings for **all chats on that account**. Use `--off` to revoke automation without signing out.

For narrower access, [delegate writes or login separately](docs/cli.md#delegate-an-account) and [limit MCP to specific chats](docs/mcp.md#delegate-actions). Once enabled, a reply takes one call:

```bash
tgharness --agent --account work send -1001234567890 "On my way" --reply-to 42
```

**This sends immediately on a delegated account.** Replace the example IDs with your own. Add `--dry-run` to preview instead. First login still needs Telegram’s authentication factors through a [private helper](docs/cli.md#delegate-login). Never send them to the model.

## Review a reply

This example replies to message `42` in forum topic `7`. Replace both IDs with the ones you verified. For a chat without topics, omit `--topic 7`.

```sh
tgharness --agent --account work send @example "Friday works for me." --topic 7 --reply-to 42 --dry-run
```

This resolves the target and saves a local plan. **It does not send the message.** Check the actual sender, chat and reply target. In the default review flow, a human approves the plan in a trusted terminal; execution is a separate step. If the outcome is uncertain, check `tgharness --agent receipt PLAN_ID` rather than sending again. [Full approval flow →](docs/cli.md#reviewed-agent-writes)

## Connect an MCP client

Start `tgharness serve` in a separate terminal using the same environment. It owns the enabled Telegram sessions. Do not start a second daemon over the same sessions.

For a client that accepts `mcpServers`, replace the executable with the output of `command -v tgharness` and substitute your alias and numeric chat ID. This example grants three read tools for **one chat**, with no sends or downloads.

```json
{
  "mcpServers": {
    "telegram": {
      "command": "/absolute/path/to/.venv/bin/tgharness",
      "args": [
        "mcp", "--allow", "work:-1001234567890",
        "--tools", "tg_history,tg_search,tg_context"
      ]
    }
  }
}
```

The bridge communicates over stdio. Without chat grants, the default tools are `tg_status` and `tg_accounts`. A tool profile can narrow permissions, never expand them. For a scoped agent, keep shell access, session files and the daemon socket out of reach. `--agent` alone is not a sandbox.

## Upgrade

Check which copy you're using **before** you update it:

```sh
type -a tgharness
tgharness --version
```

To check GitHub for a stable release, run `tgharness doctor --check-updates`. This is opt-in and doesn't install anything. For MCP, start the bridge with `--check-updates` and ask for `tg_status` if your tool profile allows it. [Check behavior and cache lifetime](docs/cli.md#check-for-a-release-or-inspect-local-storage)

Read the [migration and rollback guide](docs/migration.md) first. Coordinate stopping any active `tgharness serve` owner and MCP bridge before replacing their environment. **Use the method you installed with:**

**Bootstrap installer** — update from `main` and refresh detected skill copies. `--upgrade` skips setup and preserves your configuration and sessions. The installer prints a [backup path](docs/cli.md#back-up-and-restore-a-skill) for each skill it replaces. Custom files stay in that backup.

```sh
curl -fsSL https://raw.githubusercontent.com/NotMmd/tgharness/main/bootstrap.sh | bash -s -- --upgrade
```

If you used `install.sh` from a clean checkout on `main`, run `git pull --ff-only && ./install.sh --upgrade` there instead.

**Virtual environment from a checkout** — from the same clean checkout on `main`, keep the extras you installed:

```sh
git pull --ff-only && .venv/bin/python -m pip install --upgrade '.[mcp]'
. .venv/bin/activate
```

**Pinned wheel** — [verify the new release assets](docs/migration.md#install-into-a-fresh-directory) and try them in a separate environment before switching. Neither `pip` method updates a separately installed [agent skill](skills/telegram-harness/SKILL.md).

After the upgrade, verify the selected executable locally:

```sh
tgharness --version
tgharness help account login
tgharness account list
```

If an alias is missing, check the binary and config location before logging in again. Restart only the services you stopped, using the same build for the CLI, daemon and MCP bridge. Update any absolute executable path in your MCP client.

## Give this to your agent

These prompts are for a trusted installation assistant with shell access. For chat access alone, use [scoped MCP](#connect-an-mcp-client). See [AGENTS.md](https://github.com/NotMmd/tgharness/blob/main/AGENTS.md) for the repository rules.

<details>
<summary>Install and verify TGHarness</summary>

```text
Install TGHarness from https://github.com/NotMmd/tgharness. Read README.md,
AGENTS.md and the bundled telegram-harness skill. Check for an existing install
first. If you find one, stop and show me its path and version.

For CLI only, use the installer with --no-setup and the skill for your runtime.
For MCP, use the documented isolated environment with the mcp extra. Verify the
executable, --version and --agent examples history. Give me the local setup
command; never collect my Telegram credentials, session or QR code.

The MTProto dependency is PyroTGFork (package pyrotgfork, import pyrogram),
not upstream Pyrogram. Use the fork docs and installed signatures. Stay within
my account and chat grants. Don't send a test message or bypass a denied tool.
```

</details>

<details>
<summary>Upgrade an existing installation</summary>

```text
Upgrade my existing TGHarness installation using the README and migration guide
at https://github.com/NotMmd/tgharness. Identify the executable, version, install
method, extras and active session owner first. If the target or version is
ambiguous, ask me. Don't switch a pinned release to main.

Keep my config, data, accounts and sessions in place. Never read credentials or
copy session files. Keep PyroTGFork (import pyrogram), not upstream Pyrogram.
Refresh the matching skill if installed. Coordinate any daemon or MCP restart
with me; never start a second session owner. Verify the path, version and help.
Report any migration issues. Don't log in again or send a test message.
```

</details>

For CLI discovery, use `tgharness --agent commands`, then `tgharness --agent schema history` or `tgharness --agent examples history`. On a CLI argument error, check `error.next_action` in agent mode. For a library method, a trusted operator with a configured account can use `tgharness methods QUERY` and `tgharness describe METHOD` to check the installed fork. These aren't permission overrides for an MCP agent.

## Mini Apps and Telegram Money

- **Mini Apps:** `tgharness miniapp 'https://t.me/SampleBot/Store'` reads the link offline. Use `profile BOT --miniapp Store` with MTProto to check the app's title and permission requests. To run JavaScript, fill a text field, click a button or check visible text, use `miniapp-run` with a separate, one-time review.
- **Telegram Money:** `tgharness wallet ADDRESS` checks a public TON address offline. Add `--lookup balance` or `--lookup transactions` to share it with TON Center and read public mainnet data. The CLI and MCP can draft a Gram transfer. Only the private `money` command pairs via TON Connect; you sign in Telegram Money.

[CLI examples, MCP grants and privacy](docs/public-tools.md)

## Documentation

- [CLI guide](docs/cli.md) — setup, accounts, media, folders, scheduled messages and troubleshooting
- [MCP permissions and configuration](docs/mcp.md) — grants, discovery, profiles and write controls
- [Agent Skill](skills/telegram-harness/SKILL.md) · [CLI and MCP recipes](skills/telegram-harness/references/RECIPES.md) · [JSON and error handling](skills/telegram-harness/references/JSON_PROTOCOL.md)
- [Performance and answer quality](docs/benchmarks.md#version-100) — offline measurements, earlier live checks and limitations
- [Upgrade and rollback](docs/migration.md) — for installer-managed copies, see [`./install.sh --upgrade`](docs/cli.md#upgrade-an-existing-installation)
- [Changelog](CHANGELOG.md) · [Release checklist](docs/release-checklist.md)

## License

[MITNC-1.0 (MIT + NO CLAUDE)](LICENSE) includes exclusions not found in the standard MIT license. Review the terms before using or redistributing TGHarness.

TGHarness is an unofficial Telegram client.
