#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS=()
RUN_SETUP=1
UPGRADE=0

usage() {
  printf '%s\n' "Usage: ./install.sh [--agent NAME]... [--no-setup] [--upgrade]"
  printf '%s\n' "Agents: hermes-agent, codex, claude-code. Existing skill directories are backed up before replacement."
  printf '%s\n' "Examples:"
  printf '%s\n' "  ./install.sh"
  printf '%s\n' "  ./install.sh --agent hermes-agent"
  printf '%s\n' "  ./install.sh --agent hermes-agent --agent codex --no-setup"
  printf '%s\n' "  ./install.sh --upgrade"
}

add_agent() {
  local candidate="$1"
  local existing
  case "$candidate" in
    hermes|hermes-agent) candidate=hermes-agent ;;
    codex|agents) candidate=codex ;;
    claude|claude-code) candidate=claude-code ;;
    *) echo 'Use --agent hermes-agent, codex or claude-code. For other clients use their skill manager.' >&2; exit 2 ;;
  esac
  for existing in ${AGENTS[@]+"${AGENTS[@]}"}; do
    [[ "$existing" == "$candidate" ]] && return 0
  done
  AGENTS+=("$candidate")
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --agent)
      [[ $# -ge 2 ]] || { echo "--agent requires a value" >&2; exit 2; }
      add_agent "$2"
      shift 2
      ;;
    --no-setup)
      RUN_SETUP=0
      shift
      ;;
    --upgrade)
      UPGRADE=1
      RUN_SETUP=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

install_cli() {
  if command -v uv >/dev/null 2>&1; then
    uv tool install --force "$ROOT"
    return
  fi
  if command -v pipx >/dev/null 2>&1; then
    pipx install --force "$ROOT"
    return
  fi

  local data_home="${XDG_DATA_HOME:-$HOME/.local/share}/tgharness"
  local bin_home="${XDG_BIN_HOME:-$HOME/.local/bin}"
  local venv="$data_home/venv"
  python3 -m venv "$venv"
  "$venv/bin/python" -m pip install --upgrade pip
  "$venv/bin/pip" install --upgrade "$ROOT"
  mkdir -p "$bin_home"
  ln -sfn "$venv/bin/tgharness" "$bin_home/tgharness"
  printf 'Installed tgharness at %s\n' "$bin_home/tgharness"
  case ":$PATH:" in
    *":$bin_home:"*) ;;
    *) printf 'Add %s to PATH if tgharness is not found.\n' "$bin_home" ;;
  esac
}

skill_target() {
  local agent="$1"
  case "$agent" in
    hermes-agent|hermes)
      printf '%s\n' "${HERMES_HOME:-$HOME/.hermes}/skills/telegram-harness"
      ;;
    codex)
      printf '%s\n' "$HOME/.agents/skills/telegram-harness"
      ;;
    claude-code|claude)
      printf '%s\n' "$HOME/.claude/skills/telegram-harness"
      ;;
    *) return 2 ;;
  esac
}

check_skill_target() {
  local target="$1" parent="${1%/*}"
  local backups="${parent%/*}/tgharness-backups"
  if [[ -L "$target" || -L "$parent" || -L "$backups" ||
        ( -e "$target" && ! -d "$target" ) || ( -e "$backups" && ! -d "$backups" ) ]]; then
    printf 'Refusing to replace a linked or non-directory skill path: %s. Use its original manager.\n' "$target" >&2
    return 1
  fi
}

# Copy the bundled skill ourselves. An external manager could overwrite a
# different destination before we have a chance to preserve it.
install_skill() (
  umask 077
  target="$(skill_target "$1")"
  parent="${target%/*}"
  backups="${parent%/*}/tgharness-backups"
  check_skill_target "$target"
  mkdir -p "$parent" "$backups"
  lock="$backups/.install-lock"
  mkdir "$lock" || { printf 'Skill installation locked: %s\n' "$lock" >&2; exit 1; }
  work=''
  cleanup() {
    if [[ -n "$work" ]]; then
      if [[ -d "$work/previous" && ! -e "$target" && ! -L "$target" ]]; then
        mv "$work/previous" "$target" || printf 'Restore the previous skill from %s/previous\n' "$work" >&2
      fi
      # Only remove our own staged copy, never the user's existing directory.
      rm -rf "$work/new"
      rmdir "$work" 2>/dev/null || :
    fi
    rmdir "$lock"
  }
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM
  work="$(mktemp -d "$backups/telegram-harness.XXXXXXXX")"
  cp -R "$ROOT/skills/telegram-harness" "$work/new"
  test -s "$work/new/SKILL.md"
  check_skill_target "$target"
  if [[ -d "$target" ]]; then
    mv "$target" "$work/previous"
  fi
  mv "$work/new" "$target"
  if [[ -d "$work/previous" ]]; then
    printf 'Previous skill saved at %s/previous\n' "$work"
  fi
  printf 'Installed telegram-harness skill for %s at %s\n' "$1" "$target"
)

# Existing copies count as an installation target during upgrades, even if the
# corresponding agent executable is not currently on PATH.
detect_existing_skill_targets() {
  [[ -d "${HERMES_HOME:-$HOME/.hermes}/skills/telegram-harness" ]] && add_agent "hermes-agent"
  [[ -d "$HOME/.agents/skills/telegram-harness" ]] && add_agent "codex"
  [[ -d "$HOME/.claude/skills/telegram-harness" ]] && add_agent "claude-code"
  return 0
}

detect_agent_commands() {
  command -v hermes >/dev/null 2>&1 && add_agent "hermes-agent"
  command -v codex >/dev/null 2>&1 && add_agent "codex"
  command -v claude >/dev/null 2>&1 && add_agent "claude-code"
  return 0
}

if [[ "$UPGRADE" -eq 1 ]]; then
  printf 'Upgrading tgharness from this checkout; existing config and Telegram session files are preserved.\n'
  detect_existing_skill_targets
fi

# If the caller did not specify an agent, discover installed runtimes. During
# upgrades we also retain any existing skill targets discovered above.
if [[ ${#AGENTS[@]} -eq 0 || "$UPGRADE" -eq 1 ]]; then
  detect_agent_commands
fi

for agent in ${AGENTS[@]+"${AGENTS[@]}"}; do
  check_skill_target "$(skill_target "$agent")"
done
install_cli

resolve_tgharness() {
  if command -v tgharness >/dev/null 2>&1; then
    command -v tgharness
    return
  fi
  if [[ -x "${XDG_BIN_HOME:-$HOME/.local/bin}/tgharness" ]]; then
    printf '%s\n' "${XDG_BIN_HOME:-$HOME/.local/bin}/tgharness"
    return
  fi
  if command -v uv >/dev/null 2>&1; then
    local uv_bin
    uv_bin="$(uv tool dir --bin 2>/dev/null || true)"
    if [[ -n "$uv_bin" && -x "$uv_bin/tgharness" ]]; then
      printf '%s\n' "$uv_bin/tgharness"
      return
    fi
  fi
  return 1
}

TGHARNESS_BIN="$(resolve_tgharness)" || {
  echo "tgharness was installed but its executable could not be located." >&2
  exit 1
}

for agent in ${AGENTS[@]+"${AGENTS[@]}"}; do
  install_skill "$agent"
done

printf '\n✓ %s installed\n' "$("$TGHARNESS_BIN" --version)"

if [[ "$UPGRADE" -eq 1 ]]; then
  printf '✓ Upgrade complete. Existing config/session data was not removed.\n'
  printf '  Verify with: %s account list\n' "$TGHARNESS_BIN"
  printf '  Restart any long-running `tgharness serve` process so it uses the new code.\n'
  exit 0
fi

if [[ "$RUN_SETUP" -eq 1 ]]; then
  if [[ -t 0 && -t 1 ]]; then
    exec "$TGHARNESS_BIN" setup
  fi
  printf 'Run `%s setup` in an interactive terminal to configure and log in.\n' "$TGHARNESS_BIN"
fi
