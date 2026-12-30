# Agent instructions

This repository is `tgharness`, a multi-account Telegram Agent Harness built on PyroTGFork. Canonical repository: https://github.com/NotMmd/tgharness.

## Install

Install only when requested. Check `type -a tgharness` and the active `tgharness --version` first. If an installation already exists, confirm the target before replacing it.

For MCP, follow the [virtual environment instructions](README.md#cli-and-mcp-in-a-virtual-environment) with Python 3.11+ and the `mcp` extra. Use the same executable for the bridge and daemon. For a new CLI-only installation, use the repository installer:

```bash
./install.sh --no-setup
```

If you are Hermes Agent:

```bash
./install.sh --agent hermes-agent --no-setup
```

If you are Codex:

```bash
./install.sh --agent codex --no-setup
```

The reusable Agent Skill is `skills/telegram-harness/SKILL.md` and the repo-local Codex discovery path is `.agents/skills/telegram-harness/`.

## Upgrade

An update check is not permission to install. [Match the install method](README.md#upgrade) and coordinate downtime with the session owner. Keep pinned releases pinned and preserve the selected extras in a virtual environment. Only for an installer-managed checkout, after updating the source, use:

```bash
./install.sh --upgrade
```

For a bootstrap install tracking `main`, use the README's bootstrap upgrade command. Upgrade mode preserves configuration and Telegram sessions, refreshes detected skill copies and skips setup. A pip install does not refresh a separate skill. Verify the path, version, `tgharness help account login` and account aliases locally. If an alias is missing, check the config location before considering login. Restart only the services you coordinated with the owner. Never start a second daemon on an active session.

## Telegram API rule

Use only the PyroTGFork documentation for library behavior:

https://telegramplayground.github.io/pyrogram/index.html

The installed package is `pyrotgfork`; the Python import namespace remains `pyrogram`. Do not use upstream Pyrogram documentation as the contract for this repository.

## Credentials

Do not ask the user to paste login QR codes, login links, API hashes, confirmation codes, 2FA passwords, session strings, or session files into chat. If the owner explicitly delegated login, use `tg_login` or `tgharness --agent account login NAME` with the exact alias only. Otherwise have the user run authorization locally:

```bash
tgharness setup
tgharness account add NAME --login
tgharness account login NAME
```

The wizard requires a private local terminal. Do not display the Telegram 2FA hint or echo secret input. Use `doctor` and `account status NAME` for local diagnostics; only `--check` verifies authorization against Telegram.

After authorization, list aliases locally with `tgharness account list` and confirm the intended account. Only with permission, use `tgharness account info NAME` for an online identity check.

Use `--account NAME`, `--accounts NAME1,NAME2`, or `--all-accounts` deliberately. Do not assume a command should run from every enabled identity.

For repeated work, prefer `tgharness serve` so one process owns all enabled file-backed sessions.
