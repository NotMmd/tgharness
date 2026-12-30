# Installation

Only install or upgrade when requested. Coordinate any restart with the session owner. Never start another client against an active session.

Check `type -a tgharness` and the selected `tgharness --version` first. If an existing copy is found, confirm which installation to update. Use **PyroTGFork** (package `pyrotgfork`, import `pyrogram`), not upstream Pyrogram. See the [fork reference](PYROTGFORK.md).

## CLI and MCP in a virtual environment

MCP requires Python 3.11+ and the `mcp` extra. From a fresh checkout:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install '.[mcp]'
tgharness --version
tgharness help account login
tgharness --agent --compact examples history
```

The checks above need no Telegram login. Use the absolute executable path from `command -v tgharness` in the MCP client. Install the skill separately if needed; do not install another CLI just to get the skill.

## Repository installer

For a CLI install with automatic skill detection but no Telegram login:

```bash
./install.sh --no-setup
```

The installer uses, in order:

1. `uv tool install --force <repo>`
2. `pipx install --force <repo>`
3. an isolated venv under `${XDG_DATA_HOME:-~/.local/share}/tgharness/venv`

Use `--no-setup` when an agent is performing the package installation and the human will authorize later.

`--agent hermes-agent`, `--agent codex` and `--agent claude-code` choose explicit skill destinations. For other clients, use their own skill manager. The checkout installer copies bundled files directly, without running `npx`.

## Skill backups and recovery

Before replacing a skill directory, `install.sh` stages the new copy and moves the entire old directory, including hidden files, to a private directory outside `skills/`. This applies to `--upgrade` and reinstalls. The installer prints the exact `Previous skill saved at` path. The default roots are `~/.hermes`, `~/.agents` and `~/.claude`; a custom `HERMES_HOME` takes precedence. Each backup is under `tgharness-backups/telegram-harness.XXXXXXXX/previous` within that root.

The new copy does **not** merge custom files. Review local changes before bringing them forward. To restore the old skill, stop the client, move the current `skills/telegram-harness` aside, and move `previous` back as `skills/telegram-harness`. Restart the client and check the skill version against the selected CLI. This does not downgrade the CLI. Keep backups private and prune obsolete ones manually. Linked destinations are refused; use the manager that owns the link. Standalone manager updates do not use this backup mechanism.

## Remote bootstrap

```bash
curl -fsSL https://raw.githubusercontent.com/NotMmd/tgharness/main/bootstrap.sh | bash -s -- --no-setup
```

## Upgrade an existing installation

`tgharness doctor --check-updates` checks GitHub on request. Report the result; do not upgrade automatically. Preserve the user's configuration, sessions and data. Coordinate stopping the active daemon and MCP bridge before changing their environment. The README contains a copy/paste upgrade prompt.

- **Pinned wheel:** verify the chosen release assets and try them in a separate environment. Do not switch to `main`.
- **Virtual environment:** from the same clean checkout on `main`, run `git pull --ff-only && .venv/bin/python -m pip install --upgrade '.[mcp]'`, adjusting the extras to match the original install. A pip install does not refresh a separately installed skill.
- **Installer from a checkout:** on a clean `main` branch, run `git pull --ff-only && ./install.sh --upgrade`.
- **Remote bootstrap tracking `main`:** use the command below.

```bash
curl -fsSL https://raw.githubusercontent.com/NotMmd/tgharness/main/bootstrap.sh | bash -s -- --upgrade
```

Upgrade mode force-reinstalls the current package from the fetched checkout, skips interactive Telegram setup, preserves the user's config and `.session` files, and refreshes detected existing `telegram-harness` skill copies. It also detects Hermes, Codex, and Claude Code runtimes on PATH.

For a pre-0.5 installation, the old single-session config is intentionally accepted as the `default` account. Do not delete or rename the old session as part of an upgrade. Verify with:

```bash
tgharness --version
tgharness account list
```

If an alias is missing, verify the executable and config location before considering login. Restart only the services you stopped, with the same build for `tgharness serve` and the MCP bridge. Update the MCP executable path if it changed.

If the skill was installed through an update-aware manager rather than this installer, its native update flow can also be used. Current Skills CLI supports `npx skills update telegram-harness -g -y`; current Hermes skill installs can be checked/updated with `hermes skills check` and `hermes skills update`.

## Hermes Agent

```bash
./install.sh --agent hermes-agent --no-setup
```

From a published Git repository:

```bash
npx skills add https://github.com/NotMmd/tgharness --skill telegram-harness -g -a hermes-agent -y --copy
```

Hermes native location:

```text
~/.hermes/skills/telegram-harness/
```

Hermes can also install a public GitHub skill path directly:

```bash
hermes skills install NotMmd/tgharness/skills/telegram-harness
```

Verify:

```bash
hermes skills list
```

If the skill was installed during an already-running Hermes session and is not visible yet, start a new session or use Hermes' current skill refresh/reset mechanism.

## Codex

```bash
npx skills add https://github.com/NotMmd/tgharness --skill telegram-harness -g -a codex -y --copy
```

The repository also includes `.agents/skills/telegram-harness/` for repo-local discovery.

## Claude Code

```bash
npx skills add https://github.com/NotMmd/tgharness --skill telegram-harness -g -a claude-code -y --copy
```

## Agent-led installation

An agent may install the CLI and Skill, verify binaries, and inspect non-secret configuration. It must hand off interactive authorization to the user rather than requesting login codes, API hashes, 2FA passwords, session strings, or session files in chat.

Recommended sequence:

```text
install package -> install skill -> verify tgharness --version -> ask user to run tgharness setup -> run tgharness --agent doctor -> confirm the selected alias -> with permission verify tgharness --agent account status NAME --check
```
