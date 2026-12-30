<div align="center">

<img src="assets/banner.jpg" alt="TGHarness" width="100%">

# TGHarness — Telegram CLI and MCP Server for AI Agents

Search Telegram chats, follow replies and review messages before sending them.

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](#quickstart)
[![MCP over stdio](https://img.shields.io/badge/MCP-stdio-267653?style=flat-square)](#connect-an-mcp-client)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-995019?style=flat-square)](LICENSE)

[Quickstart](#quickstart) · [CLI guide](docs/cli.md) · [MCP setup](docs/mcp.md) · [Benchmarks](docs/benchmarks.md#version-100) · [Release notes](docs/releases/1.0.0.md)

</div>

TGHarness connects Telegram user accounts and bots to your terminal or an AI agent. Use the **CLI** for interactive work and JSON scripts. Use the **local MCP server** to give an agent access to specific accounts, chats and tools.

For example, given a message link, `context LINK --focus reply` fetches the message and its parent without loading nearby conversation. If you want to reply, you can check the sender, destination and exact text in your terminal before approving the send.

## Quickstart

Use Python 3.10+ for the CLI or 3.11+ for MCP. The examples below use a POSIX shell and Python 3.12. Already running TGHarness? Read the [migration guide](docs/migration.md) before changing the CLI or daemon.

```sh
git clone https://github.com/NotMmd/tgharness.git
cd tgharness
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install '.[mcp]'
tgharness --version
tgharness help account login
tgharness --agent --compact examples history
```

For the CLI alone, use `python -m pip install .` instead. The last three commands need **no Telegram account**. `examples history` prints sample requests, not your messages. Run `tgharness` in a terminal for the command menu.

This installs the current checkout. If `account` is missing, run `type -a tgharness` and check `.venv/bin/tgharness --version` before signing in. For a pinned version, use the [1.0.0 wheel and checksums](docs/migration.md#install-into-a-fresh-directory).

## Connect an account

Run `tgharness setup` in a private terminal. Choose **User** or **Bot** first. Only bots need a protocol choice.

| Account | Sign-in | Best for |
|---|---|---|
| User · MTProto | [Telegram API ID and hash](https://my.telegram.org/apps), then phone or QR | Personal chats, history, search and replies |
| Bot · MTProto (recommended) | API ID, hash and bot token | Live events and client operations allowed for bots |
| Bot · HTTP Bot API | Bot token only | Identity, numeric chat checks and reviewed plain-text sends |

For first-time QR login, install `qrencode` and run `tgharness setup --qr` **instead** of `setup`. On your phone, open **Settings → Devices → Link Desktop Device**. QR replaces the phone code, not your app credentials.

> [!WARNING]
> Keep login codes, QR images, bot tokens, API hashes, passwords and session files out of chat and logs. Enter secrets only in the local wizard.

Use `tgharness account list` to find the account name. If you configure both protocols for one bot, give each route a separate alias. A failed send never switches to another protocol or to your personal account. [Account setup and proxies →](docs/cli.md#sender-identity-and-bot-protocols)

## Read a conversation

Replace `work`, `@example` and the message link with an authorized user account, chat and message. These commands read Telegram data.

```sh
tgharness --agent --account work --view brief history @example --limit 10
tgharness --agent --account work search @example "release date"
tgharness --agent --account work context https://t.me/example/7/42 --focus reply
```

Use `--view detail` when a short result omits evidence you need. For ongoing conversations, [read only changes](docs/cli.md#poll-only-new-messages) or [stream events](docs/cli.md#stream-live-events). Neither requires rereading the entire chat.

## Review a reply

This example replies to message `42` in forum topic `7`. Replace both IDs with the ones you verified. For a chat without topics, omit `--topic 7`.

```sh
tgharness --agent --account work send @example "Friday works for me." --topic 7 --reply-to 42 --dry-run
```

This resolves the target and saves a local plan. **It does not send the message.** Check the actual sender, chat and reply target. A human approves the plan in a trusted terminal; execution is a separate step. If the outcome is uncertain, check `tgharness --agent receipt PLAN_ID` rather than sending again. [Full approval flow →](docs/cli.md#reviewed-agent-writes)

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

## Documentation

- [CLI guide](docs/cli.md) — setup, accounts, media, folders, scheduled messages and troubleshooting
- [MCP permissions and configuration](docs/mcp.md) — grants, discovery, profiles and write controls
- [Agent Skill](skills/telegram-harness/SKILL.md) · [CLI and MCP recipes](skills/telegram-harness/references/RECIPES.md) · [JSON and error handling](skills/telegram-harness/references/JSON_PROTOCOL.md)
- [Performance and answer quality](docs/benchmarks.md#version-100) — offline measurements, earlier live checks and limitations
- [Upgrade and rollback](docs/migration.md) — for installer-managed copies, see [`./install.sh --upgrade`](docs/cli.md#upgrade-an-existing-installation)
- [Changelog](CHANGELOG.md) · [Release checklist](docs/release-checklist.md)

## License

[MITNC-1.0 (MIT + NO CLAUDE)](LICENSE) includes exclusions not found in the standard MIT license. Review the terms before using or redistributing TGHarness.

TGHarness is an unofficial Telegram client. Its MTProto support uses [PyroTGFork](https://telegramplayground.github.io/pyrogram/index.html), imported as `pyrogram`.
