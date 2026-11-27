# Antigravity-codex-orchestrator

> Zero-polling orchestration for **Antigravity / Gemini** (or any planner agent) driving local **OpenAI Codex CLI / App** — with automatic completion wakeup, configurable watchdog monitoring, independent diff review, a lightweight local visual dashboard, and instant `codex://threads/<uuid>` context handoff.

[中文文档（默认）](./README.md) | [Prompt Examples](./prompts/dispatch-examples.md) | [Standalone System Prompt](./prompts/standalone-system-prompt.md)

---

## Highlights

- **Zero-polling event-driven execution**: no `sleep` loops and no fragile LLM-driven callback scripts.
- **Dual execution modes**:
  - `exec-run` (default, highest reliability): wraps `codex exec` / `codex exec resume` (preserving `--sandbox` on resume via `-c sandbox_mode=...`), with `--worktree`, `--output-schema`, and per-task `fcntl.flock` locking.
  - `queue-run` (live in existing Codex App/CLI threads): dispatches via `codex queue`, checks stderr for silent resume warnings, and watches the thread's rollout JSONL via macOS `kqueue` (portable fallback on Linux) until the matching `turn_id` emits `task_complete`.
- **Lightweight local visual dashboard (`dashboard`)**: zero-dependency `127.0.0.1` web UI (`Antigravity-codex orchestrator`) showing exact model + reasoning tier labels for both sides (e.g. `Gemini 4 Neon · High → gpt-6.2-sol · xhigh`), clear expanded chain-of-thought, compact collapsed tool groups, Markdown tables, and live `git diff`.
- **Token-efficient & clutter-free**: `--delete-prompt-file` removes temp prompt files right after reading, no stray `prompt_r*.md` files by default, `read-thread --final-only` strips mid-turn chatter, compact 3-line `inspect` watchdog output, and `cleanup --keep-days 7`.
- **Zero external dependencies**: Python 3.9+ standard library only.

---

## Quick Install

Requirements: Python >= 3.9 and local [OpenAI Codex CLI](https://github.com/openai/codex).

```bash
git clone https://github.com/cyborvirtue/Antigravity-codex-orchestrator.git
cd Antigravity-codex-orchestrator

# Global install for Antigravity (all workspaces)
./install.sh --global

# Project-scoped install
./install.sh --workspace /path/to/your-repo

# Global install for Claude Code
./install.sh --claude
```

For non-Skill agent setups, copy [prompts/standalone-system-prompt.md](./prompts/standalone-system-prompt.md).

---

## CLI Quick Reference

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

python3 "$SCRIPT" exec-run --repo /path/to/repo --prompt "Implement feature X and run pytest" --orchestrator-label "Gemini 4 Neon · High"
python3 "$SCRIPT" list-threads --cwd /path/to/repo
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --final-only --last-messages 8
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "Add regression tests"
python3 "$SCRIPT" inspect --task-id <task_id>
python3 "$SCRIPT" dashboard --open
python3 "$SCRIPT" cleanup --keep-days 7
```

---

## Offline Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT](./LICENSE)
