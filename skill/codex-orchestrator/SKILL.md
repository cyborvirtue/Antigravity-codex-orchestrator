---
name: codex-orchestrator
description: >-
  Dispatches coding or research tasks to local OpenAI Codex CLI/App, monitors
  progress on a user-configurable interval (default 20 minutes) via native
  event-driven timers without polling, automatically receives completion
  results, reads existing codex://threads/<uuid> sessions, independently
  reviews diffs/tests, and manages bounded rework rounds. Use when the user
  asks to assign work to Codex, monitor a running Codex task, read a Codex
  thread link, review Codex output, or coordinate Antigravity/Gemini with Codex.
---

# Codex Orchestrator

Coordinate an orchestrator agent (planning, watchdog monitoring, independent review) with local OpenAI Codex (execution) using zero-polling event-driven wakeups.

- Helper script: [codex_orchestrator.py](./scripts/codex_orchestrator.py)
- Local web dashboard: [dashboard.py](./scripts/dashboard.py) & [dashboard.html](./resources/dashboard.html)
- Optional structured output schema: [result_schema.json](./resources/result_schema.json)
- Default state directory: `~/.gemini/antigravity/codex-runs/<task_id>/` (override via `CODEX_ORCH_STATE_DIR`; keeps target repositories git-clean).

Resolve the script path relative to this skill directory (e.g. `~/.gemini/config/skills/codex-orchestrator/scripts/codex_orchestrator.py` for global Antigravity installs, or `.agents/skills/codex-orchestrator/scripts/codex_orchestrator.py` for workspace installs).

---

## 1. Defaults & User-Configurable Options

Respect any preference the user states when dispatching. When omitted, apply these defaults without unnecessary back-and-forth:

| Option | Default | Notes |
| --- | --- | --- |
| `check_interval` | **20 minutes** (`1200s`) | Any user-requested interval (e.g., `10m`, `15m`, `30m`). |
| `notify_policy` | **User decides; default `always`** | `always` = concise 2-4 line progress check every interval; `only-on-issue` = stay silent while healthy and notify only on anomalies or completion. |
| `max_rounds` | **3** | Hard cap on automatic review -> rework iterations. |
| `on_stuck` | **`notify`** | Report stall/loop evidence and wait for user decision; switch to `auto-recover` only if the user explicitly opts in (max 1 automatic kill + corrective resume). |
| `mode` | **`exec`** | Use `queue` when the user wants live visibility inside **Codex Desktop App & Codex CLI** on an existing interactive thread. |
| `sandbox` | **`workspace-write`** | Use `read-only` for investigation-only tasks. |

---

## 2. Reading Threads & Choosing Execution Mode

All subcommands accept a bare thread UUID, a session name, or a Codex App deeplink (`codex://threads/<uuid>`).

### A. Quick-read an existing Codex thread (`read-thread`)
Whenever the user pastes a `codex://threads/<uuid>` link or thread ID and asks to read, summarize, inspect, or pick up from that session, prefer `--final-only` first to save context tokens:
```bash
python3 <SKILL_DIR>/scripts/codex_orchestrator.py read-thread "<thread_id_or_codex_url>" \
  --final-only --last-messages 8 --max-chars 800
```
Drop `--final-only` or increase `--last-messages 0 --max-chars 0` only when full mid-turn chatter is needed, and add `--include-tools` when tool-call traces matter.

### B. `exec` mode (default, highest reliability)
- Runs `codex exec` / `codex exec resume` via `exec-run`.
- Deterministic exit codes, guaranteed completion wakeup, optional `--worktree` isolation and `--schema` structured output.
- **Visibility**: Persisted under `~/.codex/sessions/`. Immediately visible and resumable in **Codex CLI** via `codex resume <thread_id>` or `codex resume --include-non-interactive`. Does not live-stream in the Codex Desktop App sidebar while running because `codex exec` runs outside the shared `app-server` daemon with `source=exec`.

### C. `queue` mode (Codex App + CLI live visibility)
- Runs `codex queue --thread <thread_id> --message ... --resume` via `queue-run`, then blocks on macOS `kqueue` (with portable fallback) watching the thread's rollout JSONL until `event_msg: task_complete` — **zero polling and no reliance on LLM callback scripts**.
- **Visibility**: Runs inside a native `vscode`/`cli` thread on the shared daemon, so progress and history appear live in **both Codex Desktop App and Codex CLI** (`codex agents` / `codex resume`).
- **Requirement**: Needs an existing App/CLI `thread_id` (or `codex://threads/<uuid>`). If none is supplied, run `list-threads --cwd <repo>` and ask the user to pick or open a thread in Codex App/CLI.

### D. Lightweight Visual Dashboard (`dashboard`)
Whenever the user wants to visually browse live sub-process chat outputs, tool commands, thinking blocks, or recent Codex sessions in a browser (bound strictly to `127.0.0.1`, zero external dependencies), launch:
```bash
python3 <SKILL_DIR>/scripts/codex_orchestrator.py dashboard --port 8765 --open
```
Run as a daemon (`IsDaemon: true`) if the user wants the dashboard to stay open across tasks.

---

## 3. Token-Saving & Zero-Clutter Handoff Rules

To minimize handoff tokens and keep disk workspaces clean:
1. **No stray prompt files**: Prefer passing short prompts inline with `--prompt "..."` or piping via stdin. If you must create a temporary prompt file for a multi-paragraph brief, ALWAYS pass `--delete-prompt-file` so the script unlinks it immediately after reading. By default, the script stores a compact copy inside `meta.json` and does **not** leave extra `prompt_r*.md` files on disk.
2. **Pointer-first outbound prompts**: Give Codex file paths, line ranges, acceptance criteria, and exact verification commands — do NOT paste full file contents that Codex can read locally. On Round 2+ rework (`--thread-id`), send **only the delta feedback** (`file:line -> defect -> expected fix`), never repeat the full original spec.
3. **Concise inbound reports**: Ask Codex to end with a compact summary (`<= 15 lines`: changed files, verification pass/fail, blockers — no pasting code diffs already in git).
4. **Avoid double-reading on completion**: The wrapper stdout JSON includes `last_message` and `last_message_truncated`. When `last_message_truncated` is `false`, do **not** make an extra `read_file` call on `last_message_file`.
5. **Keep watchdog checks tiny**: `inspect` prints a 3-5 line summary by default; only pass `--json` if deeper diagnosis is needed. Periodically prune old runs with `codex_orchestrator.py cleanup --keep-days 7`.

---

## 4. Standard Orchestration Workflow

### Step 1: Prepare & Dispatch (Background, Zero-Polling)

1. Confirm target `<repo_dir>` (do not guess if ambiguous).
2. Draft a concise, pointer-first prompt containing:
   - Concrete objective and acceptance criteria
   - Allowed files/directories and explicit out-of-scope boundaries
   - Exact verification commands Codex must run before finishing
   - Concise report rule (`<= 15 lines`: changed files, test pass/fail, blockers; do not paste code already in git)
3. Launch the wrapper in the background via `run_command` with `WaitMsBeforeAsync: 500` (pass `--prompt "..."` inline, or `--prompt-file "<tmp>" --delete-prompt-file` so the temp file is auto-deleted immediately):

**`exec` mode:**
```bash
python3 <SKILL_DIR>/scripts/codex_orchestrator.py exec-run \
  --repo "<repo_dir>" \
  --prompt "<concise_prompt>" \
  --orchestrator-label "<Your Model Name · Tier>" \
  --check-interval <interval_min> \
  --notify-policy <always|only-on-issue> \
  --on-stuck <notify|auto-recover> \
  --max-rounds <max_rounds> \
  --sandbox <workspace-write|read-only>
```
*(Always pass `--orchestrator-label` with your human-readable model + effort tier, e.g. `"Gemini 4 Neon · High"`, so the dashboard displays exact model + tier labels on both sides. Add `--worktree` for Git worktree isolation, `--schema <SKILL_DIR>/resources/result_schema.json` for strict JSON output, or `--thread-id <id> --task-id <task_id>` for rework rounds.)*

**`queue` mode (App + CLI live-visible):**
```bash
python3 <SKILL_DIR>/scripts/codex_orchestrator.py queue-run \
  --thread-id "<thread_id_or_codex_url>" \
  --repo "<repo_dir>" \
  --prompt "<concise_prompt>" \
  --orchestrator-label "<Your Model Name · Tier>" \
  --check-interval <interval_min> \
  --notify-policy <always|only-on-issue> \
  --on-stuck <notify|auto-recover> \
  --max-rounds <max_rounds>
```

4. Capture the returned background `TaskId` and immediately arm a one-shot watchdog timer via `schedule`:
   - `DurationSeconds`: `<interval_min * 60>` (default `1200`)
   - `TimerCondition`: `"<background_task_id>"` (auto-cancels immediately if Codex finishes early)
   - `Prompt`: `"Codex watchdog check for task <orch_task_id> (background task <background_task_id>). Run codex_orchestrator.py inspect --task-id <orch_task_id>, evaluate health, and follow codex-orchestrator rules."`
5. Inform the user concisely that the task was dispatched (mode, repo, `check_interval`, `notify_policy`) and **stop calling tools** to wait reactively. Never run `sleep` loops.

---

### Step 2: Periodic Watchdog Inspection (When Timer Fires)

When the `schedule` timer wakes you:

1. Run:
   ```bash
   python3 <SKILL_DIR>/scripts/codex_orchestrator.py inspect --task-id "<orch_task_id>"
   ```
2. Act on `health`:
   - **`HEALTHY` or `LONG_RUNNING`**:
     - Re-arm the next one-shot timer via `schedule` (`DurationSeconds: <interval_min * 60>`, `TimerCondition: "<background_task_id>"`).
     - If `notify_policy == always`: send a 2-4 line progress update (round, latest action, changed file count, next check time) and stop calling tools.
     - If `notify_policy == only-on-issue`: keep output minimal and stop calling tools.
   - **`STUCK_OR_IDLE`, `LOOPING_ERROR`, `DEAD_PROCESS`, or `WATCHER_STOPPED`**:
     - Check recent events and git status (note if Codex may be waiting on a manual approval prompt in `queue` mode).
     - If `on_stuck == notify` (default): report concrete evidence and ask the user whether to wait, kill & resume with corrective guidance, or abort.
     - If `on_stuck == auto-recover` (max 1 automatic recovery per round): terminate the stalled background task via `manage_task(kill)`, diagnose from logs, launch one corrective follow-up round with `--thread-id <thread_id>`, and re-arm the watchdog. Escalate to the user if it stalls again.

---

### Step 3: Auto-Receive & Independent Review (When Background Task Exits)

When the background `run_command` exits, the system wakes you automatically:

1. Check `manage_task(list)` and cancel any stray timer if one remains.
2. Read the JSON summary printed by `codex_orchestrator.py`. Only read `last_message_file` if `last_message_truncated` is `true`.
3. Perform **independent verification** — never rely solely on Codex's self-report:
   - Inspect `git -C "<repo_dir>" diff` for correctness, readability, scope discipline, and edge cases.
   - Re-run key tests, linters, or build checks when practical.
4. Decide the next action:
   - **Pass**: Deliver a concise review report (summary of changes, verified checks, remaining caveats, and `codex resume <thread_id>` for manual takeover).
   - **Needs fixes and `round < max_rounds`**: Write targeted, actionable feedback (files, concrete defects, expected behavior, required checks), launch the next round (`--task-id <orch_task_id> --thread-id <thread_id>`), and re-arm the watchdog.
   - **Reached `max_rounds` or requirement ambiguity**: Stop the loop and hand off the diff, test status, and decision points to the user.
