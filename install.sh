#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SRC="$REPO_DIR/skill/codex-orchestrator"
SKILL_NAME="codex-orchestrator"

MODE="global"
WORKSPACE_DIR=""
USE_SYMLINK="false"
UNINSTALL="false"

usage() {
  cat <<'EOF'
Install or uninstall the codex-orchestrator skill.

Usage:
  ./install.sh [OPTIONS]

Options:
  --global              Install globally for Antigravity (~/.gemini/config/skills/codex-orchestrator) [default]
  --workspace <DIR>     Install into a specific project (<DIR>/.agents/skills/codex-orchestrator)
  --claude              Install globally for Claude Code (~/.claude/skills/codex-orchestrator)
  --symlink             Symlink instead of copying (useful for local development)
  --uninstall           Remove the installed skill from the selected target
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --global)
      MODE="global"
      shift
      ;;
    --workspace)
      MODE="workspace"
      WORKSPACE_DIR="${2:-}"
      if [[ -z "$WORKSPACE_DIR" ]]; then
        echo "Error: --workspace requires a directory path." >&2
        exit 2
      fi
      shift 2
      ;;
    --claude)
      MODE="claude"
      shift
      ;;
    --symlink)
      USE_SYMLINK="true"
      shift
      ;;
    --uninstall)
      UNINSTALL="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown option '$1'" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$MODE" in
  global)
    TARGET_BASE="$HOME/.gemini/config/skills"
    ;;
  workspace)
    TARGET_BASE="$(cd "$WORKSPACE_DIR" && pwd)/.agents/skills"
    ;;
  claude)
    TARGET_BASE="$HOME/.claude/skills"
    ;;
esac

TARGET_DIR="$TARGET_BASE/$SKILL_NAME"

if [[ "$UNINSTALL" == "true" ]]; then
  if [[ -e "$TARGET_DIR" || -L "$TARGET_DIR" ]]; then
    rm -rf "$TARGET_DIR"
    echo "Removed $TARGET_DIR"
  else
    echo "Nothing to remove at $TARGET_DIR"
  fi
  exit 0
fi

# Environment checks
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 (>= 3.9) is required." >&2
  exit 1
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "Error: Python >= 3.9 is required (found $PY_VER)." >&2
  exit 1
fi

mkdir -p "$TARGET_BASE"
rm -rf "$TARGET_DIR"

if [[ "$USE_SYMLINK" == "true" ]]; then
  ln -s "$SKILL_SRC" "$TARGET_DIR"
  echo "Symlinked $TARGET_DIR -> $SKILL_SRC"
else
  cp -R "$SKILL_SRC" "$TARGET_DIR"
  chmod +x "$TARGET_DIR/scripts/codex_orchestrator.py" "$TARGET_DIR/scripts/dashboard.py"
  echo "Installed $SKILL_NAME to $TARGET_DIR"
fi

echo ""
echo "Environment check:"
echo "  python3 : $PY_VER"
if command -v codex >/dev/null 2>&1; then
  echo "  codex   : $(codex --version 2>/dev/null || echo 'found')"
else
  echo "  codex   : NOT FOUND in PATH (install OpenAI Codex CLI before running)"
fi

echo ""
echo "Quick test:"
echo "  python3 \"$TARGET_DIR/scripts/codex_orchestrator.py\" --help"
echo "  python3 \"$TARGET_DIR/scripts/codex_orchestrator.py\" list-threads --limit 5"
echo "  python3 \"$TARGET_DIR/scripts/codex_orchestrator.py\" dashboard --open"
echo ""
echo "Restart or open a new agent session so the newly installed skill is discovered."
