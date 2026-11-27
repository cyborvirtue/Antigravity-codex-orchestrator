# codex-orchestrator

> Reliable, zero-polling orchestration for **Antigravity / Gemini** (or any planner agent) driving local **OpenAI Codex CLI / Codex App** — with automatic completion wakeup, user-configurable watchdog monitoring, independent diff review, and instant `codex://threads/<uuid>` context reading.

[中文文档](./README.md) | [Prompt Examples](./prompts/dispatch-examples.md) | [Standalone System Prompt](./prompts/standalone-system-prompt.md)

---

## Why This Exists

Ad-hoc "let two AIs write a local socket script + `codex queue`" setups break frequently in practice:
- **LLM callback fragility**: If Codex forgets to call the callback script, errors out, or pauses on an approval dialog, the orchestrator hangs forever.
- **Silent `codex queue --resume` warnings**: Resume failures can emit a warning while still exiting `0`.
- **IPC races & sandbox blocks**: Local sockets/ports/FIFOs fail across sandboxes or race when the worker responds before the listener starts.
- **Unbounded review loops**: Without a round cap and watchdog, two models can loop indefinitely.

`codex-orchestrator` packages a **zero-dependency Python CLI + standard Agent Skill + reusable prompt templates**:
- **Two zero-polling execution engines**:
  - `exec-run` (default, most reliable): wraps `codex exec` / `codex exec resume` with JSONL streaming, `--worktree`, `--output-schema`, and deterministic exit codes.
  - `queue-run` (live in both Codex App & CLI): dispatches via `codex queue`, checks stderr for silent resume warnings, and watches the thread's rollout JSONL via OS file events (`kqueue` on macOS, portable fallback on Linux) until Codex writes system-level `event_msg: task_complete` — **no LLM callback scripts required**.
- **Configurable Watchdog**: defaults to **20 minutes** (override per task, e.g. `10m`/`15m`) with selectable reporting (`always` brief update vs `only-on-issue` silent monitoring).
- **Instant `codex://threads/<uuid>` reading**: paste a Codex App deeplink to inspect recent turns, tool usage, and live running state in under a second.
- **Built-in lightweight visual dashboard (`dashboard`)**: zero-dependency local web UI (`127.0.0.1`) to click into every Codex sub-process and read its live chat output, collapsible reasoning/tool commands, multi-round history, and `git diff`.
- **Token-efficient & clutter-free handoff**: inline prompt storage (no stray `prompt_r*.md` files), `--delete-prompt-file` auto-cleanup for temp files, `read-thread --final-only` to strip mid-turn chatter, compact watchdog output, and `cleanup --keep-days 7`.
- **Git-clean workspaces**: orchestration state lives in `~/.gemini/antigravity/codex-runs/<task_id>/` by default.

---

## Quick Install

Requirements: Python >= 3.9 (stdlib only) and local [OpenAI Codex CLI](https://github.com/openai/codex).

```bash
git clone <your-repo-url> codex-orchestrator
cd codex-orchestrator

# Global install for Antigravity (all workspaces)
./install.sh --global

# Or project-scoped install
./install.sh --workspace /path/to/your-repo

# Or global install for Claude Code
./install.sh --claude
```

For agents that do not load Skills automatically, copy [prompts/standalone-system-prompt.md](./prompts/standalone-system-prompt.md).

---

## CLI Quick Reference

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

python3 "$SCRIPT" list-threads --cwd /path/to/repo
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --last-messages 12 --include-tools
python3 "$SCRIPT" exec-run --repo /path/to/repo --prompt "Implement feature X and run pytest"
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "Add regression tests"
python3 "$SCRIPT" inspect --task-id <task_id>
python3 "$SCRIPT" dashboard --open
python3 "$SCRIPT" list-runs
```

---

## Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT](./LICENSE)
