# Antigravity-codex-orchestrator

<p align="center">
  <strong>Let Antigravity plan and review; let local Codex write code and run tests.</strong><br />
  A lightweight, reliable multi-model workflow with automatic handoff, scheduled check-ins, and a live local dashboard.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero-10B981" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-111827" alt="macOS | Linux" />
  <img src="https://img.shields.io/badge/License-MIT-6366F1" alt="MIT License" />
  <a href="./README.md"><img src="https://img.shields.io/badge/中文-README-gray" alt="中文 README" /></a>
</p>

<p align="center">
  <img src="./docs/dashboard-preview.png" alt="Antigravity-codex orchestrator live dashboard preview" width="100%" />
</p>

---

## Overview

Complex engineering work naturally splits into two roles:
- **Antigravity (Gemini)**: breaks down goals, defines scope, tracks progress, reviews diffs, and verifies results.
- **Local Codex (GPT)**: edits files directly in your repository, runs commands, and iterates until tests pass.

**Antigravity-codex-orchestrator** connects both into a clean, dependable loop — dispatch a task once, let Codex work in the background, inspect progress on your chosen interval, automatically hand results back for review, and browse every run in a lightweight local web dashboard.

---

## Key Features

- **Automatic Handoff & Scheduled Check-Ins**: Background Codex runs notify the orchestrator immediately upon completion. Long-running tasks are checked on a configurable interval (default **20 minutes**, with brief updates or quiet-unless-blocked reporting), with bounded rework rounds (default max **3**).
- **Lightweight Live Dashboard (`127.0.0.1`)**: View every orchestrated sub-process and local Codex session in your browser — exact model + reasoning tier labels for both sides (e.g. `Gemini 4 Neon · High → gpt-6.2-sol · xhigh`), clear expanded chain-of-thought, compact collapsed tool groups, Markdown tables, multi-round switcher, and live `git diff`.
- **Seamless Existing-Thread Continuity**: Paste a `codex://threads/<uuid>` link to read recent context (`--final-only` strips mid-turn chatter), or dispatch follow-up work into an active session via `queue-run`.
- **Zero Dependencies & Clean Workspaces**: Pure Python 3.9+ standard library. State and logs live outside your git repo, temporary prompt files can be auto-deleted on read (`--delete-prompt-file`), and old runs prune cleanly with `cleanup`.

---

## Quick Start

Requirements: Python >= 3.9 and local [OpenAI Codex CLI](https://github.com/openai/codex).

```bash
git clone https://github.com/cyborvirtue/Antigravity-codex-orchestrator.git
cd Antigravity-codex-orchestrator

# Global install for Antigravity (all workspaces)
./install.sh --global

# Or install into a single repository
./install.sh --workspace /path/to/your-project
```

Open a new Antigravity conversation and start dispatching in natural language (see [prompts/dispatch-examples.md](./prompts/dispatch-examples.md)).

---

## CLI Quick Reference

```bash
SCRIPT="$HOME/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py"

python3 "$SCRIPT" exec-run --repo /path/to/repo --prompt "Implement feature X and run pytest" --orchestrator-label "Gemini 4 Neon · High"
python3 "$SCRIPT" list-threads --cwd /path/to/repo
python3 "$SCRIPT" queue-run --thread-id "codex://threads/<uuid>" --prompt "Add regression tests"
python3 "$SCRIPT" read-thread "codex://threads/<uuid>" --final-only --last-messages 8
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
