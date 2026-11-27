#!/usr/bin/env python3
"""Unified Codex orchestrator wrapper for Antigravity and other coding agents.

Zero third-party dependencies (Python 3.9+ stdlib only).

Supports:
1. exec-run     (default, highest reliability): runs `codex exec` / `codex exec resume`
                with JSONL streaming, thread_id capture, and deterministic exit codes.
2. queue-run    (App + CLI live-visible): dispatches into an existing interactive
                Codex App/CLI thread via `codex queue` and watches its rollout JSONL
                via macOS kqueue (with portable fallback) until the dispatched turn's
                `task_complete` / abort, without relying on LLM-driven callback scripts.
3. read-thread  (instant context handoff): reads metadata and clean conversation turns
                from a thread UUID, session name, or `codex://threads/<uuid>` deeplink.
4. list-threads (read-only discovery): lists recent Codex App/CLI threads from local DB.
5. inspect      (watchdog health check): checks liveness, idle time, errors, and git diff.
6. dashboard    (visual UI): serves a lightweight 127.0.0.1 web dashboard.
7. list-runs    (history): lists recent orchestrated runs.
8. cleanup      (housekeeping): removes old run directories to prevent disk clutter.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import glob
import json
import os
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

DEFAULT_STATE_ROOT = Path(
    os.environ.get(
        "CODEX_ORCH_STATE_DIR",
        os.path.expanduser("~/.gemini/antigravity/codex-runs"),
    )
)
CODEX_HOME = Path(os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex")))
CODEX_SESSIONS_DIR = CODEX_HOME / "sessions"
CODEX_BIN = os.environ.get("CODEX_BIN", "codex")


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso_ts(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        cleaned = value.replace("Z", "+00:00")
        return dt.datetime.fromisoformat(cleaned).timestamp()
    except Exception:
        return None


def split_jsonl_lines(text: str) -> list[str]:
    """Split JSONL strictly on ASCII LF (never Unicode U+2028/U+2029 inside JSON strings)."""
    if not text:
        return []
    return [ln.rstrip("\r") for ln in text.split("\n") if ln.strip()]


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def acquire_run_lock(run_dir: Path, task_id: str) -> Iterator[None]:
    """Prevent concurrent exec-run/queue-run processes from clobbering the same task_id."""
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = run_dir / ".run.lock"
    if fcntl is None:
        yield
        return
    fh = lock_path.open("a+", encoding="utf-8")
    locked = False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            raise SystemExit(
                f"Error: task_id '{task_id}' is already locked by another active run. "
                "Wait for it to finish or use a distinct --task-id."
            )
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        yield
    finally:
        if locked:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def pid_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def ensure_codex_bin() -> str:
    resolved = shutil.which(CODEX_BIN)
    if not resolved:
        raise SystemExit(
            f"Error: Codex CLI binary '{CODEX_BIN}' not found in PATH. "
            "Install `@openai/codex` or set CODEX_BIN=/path/to/codex."
        )
    return resolved


def make_task_id(prefix: str = "codex") -> str:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    short = uuid.uuid4().hex[:6]
    return f"{prefix}-{stamp}-{short}"


def resolve_prompt(
    prompt: Optional[str],
    prompt_file: Optional[str],
    delete_prompt_file: bool = False,
) -> str:
    if prompt_file:
        p = Path(prompt_file).expanduser()
        text = p.read_text(encoding="utf-8")
        if delete_prompt_file:
            try:
                p.unlink()
            except OSError:
                pass
        return text
    if prompt is not None:
        return prompt
    if not sys.stdin.isatty():
        data = sys.stdin.read()
        if data.strip():
            return data
    raise SystemExit("Error: provide --prompt, --prompt-file, or stdin.")


def find_codex_state_db(codex_home: Optional[Path] = None) -> Optional[Path]:
    """Auto-discover the newest Codex SQLite state DB (e.g. state_5.sqlite)."""
    home = codex_home or CODEX_HOME
    candidates = sorted(
        home.glob("state_*.sqlite"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )
    if candidates:
        return candidates[0]
    fallback = home / "state.sqlite"
    return fallback if fallback.exists() else None


def open_codex_db_readonly(codex_home: Optional[Path] = None) -> Optional[sqlite3.Connection]:
    db_path = find_codex_state_db(codex_home)
    if db_path is None or not db_path.exists():
        return None
    try:
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
    except sqlite3.Error:
        return None


def normalize_thread_ref(ref: str) -> str:
    """Accept bare UUID, session name, or codex://threads/<uuid> deeplink."""
    s = (ref or "").strip()
    if not s:
        return s
    for prefix in ("codex://threads/", "codex://thread/"):
        if s.lower().startswith(prefix):
            s = s[len(prefix) :]
            break
    s = s.split("?", 1)[0].split("#", 1)[0].strip().strip("/")
    return s


def lookup_thread_in_db(thread_id: str, codex_home: Optional[Path] = None) -> Optional[dict[str, Any]]:
    thread_id = normalize_thread_ref(thread_id)
    conn = open_codex_db_readonly(codex_home)
    if conn is None:
        return None
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            """
            SELECT id, rollout_path, created_at, updated_at, source, cwd, title,
                   name, archived, model, reasoning_effort, sandbox_policy, approval_mode
            FROM threads
            WHERE id = ? OR name = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (thread_id, thread_id),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def find_rollout_path(thread_id: str, codex_home: Optional[Path] = None) -> Optional[Path]:
    home = codex_home or CODEX_HOME
    thread_id = normalize_thread_ref(thread_id)
    info = lookup_thread_in_db(thread_id, codex_home=home)
    if info and info.get("rollout_path"):
        p = Path(info["rollout_path"])
        if p.exists():
            return p
    sessions_dir = home / "sessions"
    matches = sorted(
        glob.glob(str(sessions_dir / "*" / "*" / "*" / f"*{thread_id}*.jsonl")),
        key=os.path.getmtime,
    )
    if matches:
        return Path(matches[-1])
    return None


def format_model_label(model: Optional[str], effort: Optional[str], fallback: str = "Codex") -> str:
    m = (model or "").strip()
    e = (effort or "").strip()
    if m and e:
        return f"{m} · {e}"
    if m:
        return m
    return fallback


def parse_codex_stderr_header(stderr_path: Path) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Extract (model, reasoning_effort, session_id) from codex exec stderr banner."""
    if not stderr_path.exists():
        return None, None, None
    model = None
    effort = None
    sid = None
    try:
        lines = stderr_path.read_text(encoding="utf-8", errors="replace").split("\n")[:40]
    except OSError:
        return None, None, None
    for ln in lines:
        low = ln.strip().lower()
        if low.startswith("model:"):
            model = ln.split(":", 1)[1].strip() or model
        elif low.startswith("reasoning effort:"):
            effort = ln.split(":", 1)[1].strip() or effort
        elif low.startswith("session id:"):
            sid = ln.split(":", 1)[1].strip() or sid
    return model, effort, sid


def load_or_init_meta(
    run_dir: Path,
    *,
    task_id: str,
    mode: str,
    repo: str,
    max_rounds: int,
    check_interval_min: int,
    notify_policy: str,
    on_stuck: str,
    prompt_text: str,
    sandbox: Optional[str] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    orchestrator_label: Optional[str] = None,
    worktree: bool = False,
    thread_id: Optional[str] = None,
    explicit_round: Optional[int] = None,
) -> tuple[dict[str, Any], int]:
    meta_path = run_dir / "meta.json"
    if meta_path.exists():
        meta = read_json(meta_path)
        prev_round = int(meta.get("round", 0))
        round_num = explicit_round if explicit_round is not None else prev_round + 1
    else:
        meta = {
            "task_id": task_id,
            "created_at": utc_now_iso(),
            "rounds": [],
            "round_prompts": {},
        }
        round_num = explicit_round if explicit_round is not None else 1

    round_prompts = meta.get("round_prompts")
    if not isinstance(round_prompts, dict):
        round_prompts = {}
    # Keep a compact inline copy in meta.json (avoids generating stray prompt_r*.md files)
    round_prompts[str(round_num)] = prompt_text[:4000]
    preview = prompt_text.strip().replace("\n", " ")[:160]

    meta.update(
        {
            "task_id": task_id,
            "run_dir": str(run_dir),
            "mode": mode,
            "repo": repo,
            "round": round_num,
            "max_rounds": max_rounds,
            "check_interval_min": check_interval_min,
            "notify_policy": notify_policy,
            "on_stuck": on_stuck,
            "sandbox": sandbox or meta.get("sandbox"),
            "model": model or meta.get("model"),
            "reasoning_effort": reasoning_effort or meta.get("reasoning_effort"),
            "orchestrator_label": (
                orchestrator_label
                or meta.get("orchestrator_label")
                or os.environ.get("CODEX_ORCH_CALLER_LABEL")
                or "Gemini"
            ),
            "worktree": worktree or bool(meta.get("worktree", False)),
            "thread_id": thread_id or meta.get("thread_id"),
            "prompt_preview": meta.get("prompt_preview") or preview,
            "round_prompts": round_prompts,
            "status": "starting",
            "wrapper_pid": os.getpid(),
            "child_pid": None,
            "updated_at": utc_now_iso(),
            "last_event_at": utc_now_iso(),
            "exit_code": None,
        }
    )
    atomic_write_json(meta_path, meta)
    return meta, round_num


def extract_thread_id_from_event(obj: dict[str, Any]) -> Optional[str]:
    if not isinstance(obj, dict):
        return None
    if obj.get("type") == "thread.started" and obj.get("thread_id"):
        return str(obj["thread_id"])
    if obj.get("thread_id"):
        return str(obj["thread_id"])
    payload = obj.get("payload")
    if isinstance(payload, dict) and payload.get("thread_id"):
        return str(payload["thread_id"])
    return None


def summarize_event_line(raw: str) -> Optional[dict[str, Any]]:
    raw = raw.strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return {"ts": None, "kind": "raw", "summary": raw[:200], "is_error": "error" in raw.lower()}

    ts = obj.get("timestamp") or obj.get("ts")
    top_type = obj.get("type", "unknown")

    # Format A: `codex exec --json` events
    if top_type in (
        "thread.started",
        "turn.started",
        "turn.completed",
        "turn.failed",
        "item.started",
        "item.updated",
        "item.completed",
        "error",
    ):
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        item_type = item.get("type")
        is_error = top_type in ("turn.failed", "error")
        detail = ""
        if top_type == "thread.started":
            detail = f"thread_id={obj.get('thread_id')}"
        elif top_type == "turn.failed":
            detail = str(obj.get("error"))[:200]
        elif top_type == "error":
            detail = str(obj.get("message") or obj.get("error") or "")[:200]
        elif item_type == "command_execution":
            cmd = item.get("command", "")
            rc = item.get("exit_code")
            st = item.get("status", "")
            if rc not in (None, 0):
                is_error = True
            detail = f"cmd={cmd[:120]} status={st} rc={rc}"
        elif item_type == "file_change":
            changes = item.get("changes") or []
            detail = f"file_changes={len(changes)}"
        elif item_type == "agent_message":
            txt = str(item.get("text", "")).replace("\n", " ")
            detail = f"msg={txt[:140]}"
        elif item_type:
            detail = f"item={item_type}"
        return {
            "ts": ts,
            "kind": f"{top_type}:{item_type}" if item_type else top_type,
            "summary": detail,
            "is_error": is_error,
        }

    # Format B: Codex rollout JSONL events (used in queue mode)
    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    ptype = payload.get("type")
    if top_type == "event_msg":
        is_error = ptype in ("error", "turn_aborted", "task_aborted", "turn_failed")
        detail = ""
        if ptype == "task_started":
            detail = f"turn_id={payload.get('turn_id')}"
        elif ptype == "task_complete":
            msg = str(payload.get("last_agent_message", "")).replace("\n", " ")
            detail = f"duration_ms={payload.get('duration_ms')} msg={msg[:120]}"
        elif ptype == "item_completed":
            item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
            detail = f"item={item.get('type', 'unknown')}"
        elif is_error:
            detail = str(payload.get("message") or payload.get("reason") or payload)[:200]
        return {
            "ts": ts,
            "kind": f"event_msg:{ptype}",
            "summary": detail,
            "is_error": is_error,
        }
    if top_type == "response_item":
        name = payload.get("name", "")
        detail = f"tool={name}" if name else str(ptype or "")
        return {
            "ts": ts,
            "kind": f"response_item:{ptype}",
            "summary": detail,
            "is_error": False,
        }
    return {"ts": ts, "kind": str(top_type), "summary": "", "is_error": False}


def cmd_list_threads(args: argparse.Namespace) -> int:
    conn = open_codex_db_readonly()
    if conn is None:
        print(json.dumps({"error": f"No Codex state DB found under {CODEX_HOME}"}, ensure_ascii=False))
        return 1
    try:
        conn.row_factory = sqlite3.Row
        clauses = ["archived = 0"]
        params: list[Any] = []
        if not args.all_sources:
            sources = [s.strip() for s in args.sources.split(",") if s.strip()]
            placeholders = ",".join("?" for _ in sources)
            clauses.append(f"source IN ({placeholders})")
            params.extend(sources)
        if args.cwd:
            cwd_abs = str(Path(args.cwd).expanduser().resolve())
            clauses.append("(cwd = ? OR cwd LIKE ?)")
            params.extend([cwd_abs, cwd_abs + "/%"])
        where_sql = " AND ".join(clauses)
        params.append(args.limit)
        rows = conn.execute(
            f"""
            SELECT id, source, updated_at, cwd, title, name, model, sandbox_policy, approval_mode, rollout_path
            FROM threads
            WHERE {where_sql}
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    finally:
        conn.close()

    items = []
    for r in rows:
        updated_iso = (
            dt.datetime.fromtimestamp(r["updated_at"], tz=dt.timezone.utc)
            .astimezone()
            .strftime("%Y-%m-%d %H:%M:%S")
            if r["updated_at"]
            else ""
        )
        items.append(
            {
                "id": r["id"],
                "deeplink": f"codex://threads/{r['id']}",
                "source": r["source"],
                "updated_at": updated_iso,
                "cwd": r["cwd"],
                "title": (r["name"] or r["title"] or "").replace("\n", " ")[:80],
                "model": r["model"],
                "rollout_exists": bool(r["rollout_path"] and Path(r["rollout_path"]).exists()),
            }
        )

    if args.json:
        print(json.dumps({"threads": items}, ensure_ascii=False, indent=2))
    else:
        if not items:
            print("No matching Codex threads found.")
            return 0
        for it in items:
            print(
                f"{it['id']} | {it['source']:6s} | {it['updated_at']} | {it['cwd']} | {it['title']}"
            )
    return 0


def build_exec_command(
    *,
    codex_bin: str,
    repo: str,
    sandbox: str,
    last_msg_path: Path,
    effective_thread_id: Optional[str],
    model: Optional[str] = None,
    worktree: bool = False,
    approve_for_me: bool = False,
    skip_git_repo_check: bool = False,
    schema: Optional[str] = None,
    extra_arg: Optional[list[str]] = None,
) -> list[str]:
    """Construct `codex exec` or `codex exec resume` preserving sandbox policy in both paths."""
    if effective_thread_id:
        cmd = [codex_bin, "exec", "resume", "-c", f'sandbox_mode="{sandbox}"']
        if model:
            cmd.extend(["-m", model])
        if worktree:
            cmd.append("--worktree")
        if skip_git_repo_check:
            cmd.append("--skip-git-repo-check")
        if schema:
            cmd.extend(["--output-schema", str(Path(schema).expanduser().resolve())])
        if extra_arg:
            cmd.extend(extra_arg)
        cmd.extend(["--json", "-o", str(last_msg_path), effective_thread_id, "-"])
    else:
        cmd = [codex_bin, "exec", "-C", repo, "-s", sandbox]
        if model:
            cmd.extend(["-m", model])
        if worktree:
            cmd.append("--worktree")
        if approve_for_me:
            cmd.append("--approve-for-me")
        if skip_git_repo_check:
            cmd.append("--skip-git-repo-check")
        if schema:
            cmd.extend(["--output-schema", str(Path(schema).expanduser().resolve())])
        if extra_arg:
            cmd.extend(extra_arg)
        cmd.extend(["--json", "-o", str(last_msg_path), "-"])
    return cmd


def cmd_exec_run(args: argparse.Namespace) -> int:
    codex_bin = ensure_codex_bin()
    repo = str(Path(args.repo).expanduser().resolve())
    if not Path(repo).is_dir():
        print(f"Error: repo directory does not exist: {repo}", file=sys.stderr)
        return 2

    prompt_text = resolve_prompt(args.prompt, args.prompt_file, delete_prompt_file=args.delete_prompt_file)
    state_root = Path(args.state_root).expanduser().resolve()
    task_id = args.task_id or make_task_id("exec")
    run_dir = state_root / task_id

    with acquire_run_lock(run_dir, task_id):
        normalized_tid = normalize_thread_ref(args.thread_id) if args.thread_id else None
        meta, round_num = load_or_init_meta(
            run_dir,
            task_id=task_id,
            mode="exec",
            repo=repo,
            max_rounds=args.max_rounds,
            check_interval_min=args.check_interval,
            notify_policy=args.notify_policy,
            on_stuck=args.on_stuck,
            prompt_text=prompt_text,
            sandbox=args.sandbox,
            model=args.model,
            orchestrator_label=args.orchestrator_label,
            worktree=args.worktree,
            thread_id=normalized_tid,
            explicit_round=args.round,
        )

        events_path = run_dir / f"events_r{round_num}.jsonl"
        stderr_path = run_dir / f"stderr_r{round_num}.log"
        last_msg_path = run_dir / f"last_msg_r{round_num}.md"
        if args.keep_prompt:
            (run_dir / f"prompt_r{round_num}.md").write_text(prompt_text, encoding="utf-8")

        effective_thread_id = normalized_tid or meta.get("thread_id")
        cmd = build_exec_command(
            codex_bin=codex_bin,
            repo=repo,
            sandbox=args.sandbox,
            last_msg_path=last_msg_path,
            effective_thread_id=effective_thread_id,
            model=args.model,
            worktree=args.worktree,
            approve_for_me=args.approve_for_me,
            skip_git_repo_check=args.skip_git_repo_check,
            schema=args.schema,
            extra_arg=args.extra_arg,
        )

        proc: Optional[subprocess.Popen[str]] = None
        terminated = False

        def handle_signal(signum: int, _frame: Any) -> None:
            nonlocal terminated
            terminated = True
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

        signal.signal(signal.SIGTERM, handle_signal)
        signal.signal(signal.SIGINT, handle_signal)

        started_at = utc_now_iso()
        with stderr_path.open("w", encoding="utf-8") as stderr_fh, events_path.open(
            "w", encoding="utf-8"
        ) as events_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=repo,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_fh,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            meta["status"] = "running"
            meta["child_pid"] = proc.pid
            meta["command"] = cmd
            meta["events_file"] = str(events_path)
            meta["last_message_file"] = str(last_msg_path)
            meta["stderr_file"] = str(stderr_path)
            meta["updated_at"] = started_at
            atomic_write_json(run_dir / "meta.json", meta)

            assert proc.stdin is not None
            assert proc.stdout is not None
            try:
                proc.stdin.write(prompt_text)
                proc.stdin.close()
            except BrokenPipeError:
                pass

            for line in proc.stdout:
                events_fh.write(line)
                events_fh.flush()
                now_iso = utc_now_iso()
                meta["last_event_at"] = now_iso
                meta["updated_at"] = now_iso
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    ev = None
                if isinstance(ev, dict):
                    tid = extract_thread_id_from_event(ev)
                    if tid and not meta.get("thread_id"):
                        meta["thread_id"] = tid
                        atomic_write_json(run_dir / "meta.json", meta)

            rc = proc.wait()

        finished_at = utc_now_iso()
        hdr_model, hdr_effort, hdr_sid = parse_codex_stderr_header(stderr_path)
        if not meta.get("thread_id") and hdr_sid:
            meta["thread_id"] = hdr_sid
        if hdr_model and not meta.get("model"):
            meta["model"] = hdr_model
        if hdr_effort and not meta.get("reasoning_effort"):
            meta["reasoning_effort"] = hdr_effort
        if meta.get("thread_id") and (not meta.get("model") or not meta.get("reasoning_effort")):
            tinfo = lookup_thread_in_db(str(meta["thread_id"]))
            if tinfo:
                meta["model"] = meta.get("model") or tinfo.get("model")
                meta["reasoning_effort"] = meta.get("reasoning_effort") or tinfo.get("reasoning_effort")

        status = "terminated" if terminated else ("completed" if rc == 0 else "failed")
        last_msg = last_msg_path.read_text(encoding="utf-8", errors="replace") if last_msg_path.exists() else ""
        meta["status"] = status
        meta["exit_code"] = rc
        meta["finished_at"] = finished_at
        meta["updated_at"] = finished_at
        meta["child_pid"] = None
        rounds = meta.setdefault("rounds", [])
        rounds.append(
            {
                "round": round_num,
                "started_at": started_at,
                "finished_at": finished_at,
                "status": status,
                "exit_code": rc,
                "events_file": str(events_path),
                "last_message_file": str(last_msg_path),
                "stderr_file": str(stderr_path),
            }
        )
        atomic_write_json(run_dir / "meta.json", meta)

        tid = meta.get("thread_id")
        git_snap = git_readonly_snapshot(repo)
        preview_limit = args.preview_chars
        truncated = len(last_msg) > preview_limit > 0
        summary = {
            "task_id": task_id,
            "mode": "exec",
            "status": status,
            "round": round_num,
            "max_rounds": args.max_rounds,
            "exit_code": rc,
            "thread_id": tid,
            "repo": repo,
            "git_changed_files": git_snap.get("changed_count", 0) if git_snap.get("is_git") else None,
            "last_message_file": str(last_msg_path),
            "last_message_chars": len(last_msg),
            "last_message_truncated": truncated,
            "resume_cli_cmd": f"codex resume {tid}" if tid else None,
            "last_message": last_msg[:preview_limit] if truncated else last_msg,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return rc


def read_new_rollout_lines(path: Path, offset: int) -> tuple[list[str], int]:
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return [], offset
    if size < offset:
        offset = 0
    if size == offset:
        return [], offset
    with path.open("rb") as fh:
        fh.seek(offset)
        chunk = fh.read()
    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        return [], offset
    complete = chunk[: last_nl + 1]
    new_offset = offset + len(complete)
    # Split strictly on LF so Unicode U+2028/U+2029 inside JSON strings never corrupts JSONL
    lines = split_jsonl_lines(complete.decode("utf-8", errors="replace"))
    return lines, new_offset


def wait_for_file_change(path: Path, timeout_sec: float = 5.0) -> None:
    """Block on macOS/BSD kqueue VNODE events (zero busy-wait), portable fallback elsewhere."""
    timeout_sec = max(0.05, float(timeout_sec))
    if not hasattr(select, "kqueue"):
        time.sleep(min(timeout_sec, 0.5))
        return
    fd = -1
    kq = None
    try:
        fd = os.open(str(path), os.O_RDONLY)
        kq = select.kqueue()
        ev = select.kevent(
            fd,
            filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
            fflags=(
                select.KQ_NOTE_WRITE
                | select.KQ_NOTE_EXTEND
                | select.KQ_NOTE_ATTRIB
                | select.KQ_NOTE_RENAME
                | select.KQ_NOTE_DELETE
            ),
        )
        kq.control([ev], 1, timeout_sec)
    except OSError as exc:
        if exc.errno != errno.EINTR:
            time.sleep(min(timeout_sec, 0.5))
    finally:
        if kq is not None:
            try:
                kq.close()
            except OSError:
                pass
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def watch_rollout_for_turn(
    rollout_path: Path,
    start_offset: int,
    events_fh: Any,
    *,
    max_wait_seconds: int = 0,
    is_terminated: Any = lambda: False,
    on_turn_started: Any = None,
    on_event: Any = None,
) -> tuple[str, int, str, Optional[str]]:
    """Watch rollout JSONL from `start_offset` until a NEW turn started after `start_offset` completes.

    Ignores completion/abort events from earlier turns that began before `start_offset`.
    Enforces `max_wait_seconds` strictly without overshooting by 5s.
    """
    offset = start_offset
    start_mono = time.monotonic()
    saw_task_started = False
    active_turn_id: Optional[str] = None
    fallback_agent_msg = ""

    while not is_terminated():
        if max_wait_seconds > 0 and (time.monotonic() - start_mono) >= max_wait_seconds:
            return (
                "timeout",
                124,
                f"Timed out after {max_wait_seconds}s waiting for task_complete.",
                active_turn_id,
            )

        lines, offset = read_new_rollout_lines(rollout_path, offset)
        for line in lines:
            events_fh.write(line + "\n")
            events_fh.flush()
            if on_event:
                on_event()
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            top_type = obj.get("type")
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            ptype = payload.get("type")

            if (
                saw_task_started
                and top_type == "response_item"
                and ptype == "message"
                and payload.get("role") == "assistant"
            ):
                txt = extract_message_text(payload.get("content"))
                if txt:
                    fallback_agent_msg = txt

            if top_type == "event_msg":
                if ptype == "task_started":
                    if not saw_task_started:
                        saw_task_started = True
                        active_turn_id = payload.get("turn_id")
                        if on_turn_started:
                            on_turn_started(active_turn_id)
                elif ptype == "task_complete":
                    ev_turn = payload.get("turn_id")
                    if not saw_task_started:
                        # Earlier turn that started before our `codex queue` call finished; ignore it.
                        continue
                    if active_turn_id and ev_turn and ev_turn != active_turn_id:
                        continue
                    final_message = str(payload.get("last_agent_message") or fallback_agent_msg)
                    return ("completed", 0, final_message, active_turn_id)
                elif ptype in ("turn_aborted", "task_aborted", "turn_failed"):
                    ev_turn = payload.get("turn_id")
                    if not saw_task_started:
                        continue
                    if active_turn_id and ev_turn and ev_turn != active_turn_id:
                        continue
                    return ("failed", 2, json.dumps(payload, ensure_ascii=False, indent=2), active_turn_id)

        if max_wait_seconds > 0:
            remaining = max_wait_seconds - (time.monotonic() - start_mono)
            if remaining <= 0:
                return (
                    "timeout",
                    124,
                    f"Timed out after {max_wait_seconds}s waiting for task_complete.",
                    active_turn_id,
                )
            wait_sec = min(5.0, remaining)
        else:
            wait_sec = 5.0

        wait_for_file_change(rollout_path, timeout_sec=wait_sec)

    return ("terminated", 143, "", active_turn_id)


def cmd_queue_run(args: argparse.Namespace) -> int:
    codex_bin = ensure_codex_bin()
    thread_id = normalize_thread_ref(args.thread_id)
    thread_info = lookup_thread_in_db(thread_id)
    if thread_info:
        thread_id = thread_info["id"]

    rollout_path = find_rollout_path(thread_id)
    if rollout_path is None:
        print(
            json.dumps(
                {
                    "error": f"Could not locate rollout file for thread '{thread_id}'. "
                    "Make sure the thread exists in Codex App/CLI and has at least one recorded turn.",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2

    repo_raw = args.repo or (thread_info.get("cwd") if thread_info else None) or os.getcwd()
    repo = str(Path(repo_raw).expanduser().resolve())
    prompt_text = resolve_prompt(args.prompt, args.prompt_file, delete_prompt_file=args.delete_prompt_file)
    state_root = Path(args.state_root).expanduser().resolve()
    task_id = args.task_id or make_task_id("queue")
    run_dir = state_root / task_id

    with acquire_run_lock(run_dir, task_id):
        meta, round_num = load_or_init_meta(
            run_dir,
            task_id=task_id,
            mode="queue",
            repo=repo,
            max_rounds=args.max_rounds,
            check_interval_min=args.check_interval,
            notify_policy=args.notify_policy,
            on_stuck=args.on_stuck,
            prompt_text=prompt_text,
            model=thread_info.get("model") if thread_info else None,
            reasoning_effort=thread_info.get("reasoning_effort") if thread_info else None,
            orchestrator_label=args.orchestrator_label,
            thread_id=thread_id,
            explicit_round=args.round,
        )

        events_path = run_dir / f"events_r{round_num}.jsonl"
        last_msg_path = run_dir / f"last_msg_r{round_num}.md"
        queue_log_path = run_dir / f"queue_r{round_num}.log"
        if args.keep_prompt:
            (run_dir / f"prompt_r{round_num}.md").write_text(prompt_text, encoding="utf-8")

        # Record rollout byte offset BEFORE sending `codex queue` to eliminate race conditions.
        offset = rollout_path.stat().st_size if rollout_path.exists() else 0

        cmd = [codex_bin, "queue", "--thread", thread_id, "--message", prompt_text]
        if not args.no_resume:
            cmd.append("--resume")
        if args.repo:
            cmd.extend(["-C", repo])

        q_res = subprocess.run(
            cmd,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        combined_out = (q_res.stdout or "") + ("\n" + q_res.stderr if q_res.stderr else "")
        queue_log_path.write_text(combined_out, encoding="utf-8")

        lower_out = combined_out.lower()
        resume_warn = (
            ("warning" in lower_out and "resume" in lower_out)
            or "failed to connect" in lower_out
            or "failed to resume" in lower_out
        )
        if q_res.returncode != 0 or (resume_warn and not args.allow_resume_warning):
            meta["status"] = "failed"
            meta["exit_code"] = q_res.returncode or 3
            meta["updated_at"] = utc_now_iso()
            atomic_write_json(run_dir / "meta.json", meta)
            print(
                json.dumps(
                    {
                        "task_id": task_id,
                        "mode": "queue",
                        "status": "failed",
                        "reason": "codex queue failed or produced a resume warning",
                        "returncode": q_res.returncode,
                        "output": combined_out.strip(),
                        "run_dir": str(run_dir),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )
            return q_res.returncode or 3

        started_at = utc_now_iso()
        meta["status"] = "running"
        meta["rollout_path"] = str(rollout_path)
        meta["events_file"] = str(events_path)
        meta["last_message_file"] = str(last_msg_path)
        meta["queue_log_file"] = str(queue_log_path)
        meta["updated_at"] = started_at
        atomic_write_json(run_dir / "meta.json", meta)

        terminated = False

        def handle_signal(signum: int, _frame: Any) -> None:
            nonlocal terminated
            terminated = True

        signal.signal(signal.SIGTERM, handle_signal)
        signal.signal(signal.SIGINT, handle_signal)

        def on_started(tid_val: Optional[str]) -> None:
            meta["active_turn_id"] = tid_val
            atomic_write_json(run_dir / "meta.json", meta)

        def on_ev() -> None:
            now_iso = utc_now_iso()
            meta["last_event_at"] = now_iso
            meta["updated_at"] = now_iso

        with events_path.open("w", encoding="utf-8") as events_fh:
            final_status, exit_code, final_message, active_turn_id = watch_rollout_for_turn(
                rollout_path,
                offset,
                events_fh,
                max_wait_seconds=args.max_wait_seconds,
                is_terminated=lambda: terminated,
                on_turn_started=on_started,
                on_event=on_ev,
            )

        finished_at = utc_now_iso()
        last_msg_path.write_text(final_message, encoding="utf-8")
        meta["status"] = final_status
        meta["exit_code"] = exit_code
        meta["finished_at"] = finished_at
        meta["updated_at"] = finished_at
        rounds = meta.setdefault("rounds", [])
        rounds.append(
            {
                "round": round_num,
                "started_at": started_at,
                "finished_at": finished_at,
                "status": final_status,
                "exit_code": exit_code,
                "turn_id": active_turn_id,
                "events_file": str(events_path),
                "last_message_file": str(last_msg_path),
            }
        )
        atomic_write_json(run_dir / "meta.json", meta)

        git_snap = git_readonly_snapshot(repo)
        preview_limit = args.preview_chars
        truncated = len(final_message) > preview_limit > 0
        summary = {
            "task_id": task_id,
            "mode": "queue",
            "status": final_status,
            "round": round_num,
            "max_rounds": args.max_rounds,
            "exit_code": exit_code,
            "thread_id": thread_id,
            "deeplink": f"codex://threads/{thread_id}",
            "turn_id": active_turn_id,
            "repo": repo,
            "git_changed_files": git_snap.get("changed_count", 0) if git_snap.get("is_git") else None,
            "last_message_file": str(last_msg_path),
            "last_message_chars": len(final_message),
            "last_message_truncated": truncated,
            "resume_cli_cmd": f"codex resume {thread_id}",
            "last_message": final_message[:preview_limit] if truncated else final_message,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return exit_code


def git_readonly_snapshot(repo: str) -> dict[str, Any]:
    if not Path(repo).is_dir():
        return {"is_git": False}
    try:
        st = subprocess.run(
            ["git", "-C", repo, "status", "--short"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if st.returncode != 0:
            return {"is_git": False}
        diff = subprocess.run(
            ["git", "-C", repo, "diff", "--stat"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        status_lines = [ln for ln in st.stdout.split("\n") if ln.strip()]
        diff_lines = [ln for ln in diff.stdout.split("\n") if ln.strip()]
        return {
            "is_git": True,
            "changed_count": len(status_lines),
            "status_preview": status_lines[:15],
            "diff_stat_tail": diff_lines[-10:],
        }
    except Exception as exc:
        return {"is_git": False, "error": str(exc)}


def cmd_inspect(args: argparse.Namespace) -> int:
    state_root = Path(args.state_root).expanduser().resolve()
    if args.run_dir:
        run_dir = Path(args.run_dir).expanduser().resolve()
    elif args.task_id:
        run_dir = state_root / args.task_id
    else:
        raise SystemExit("Error: provide --task-id or --run-dir.")

    meta_path = run_dir / "meta.json"
    if not meta_path.exists():
        print(json.dumps({"error": f"meta.json not found in {run_dir}"}, ensure_ascii=False))
        return 1

    meta = read_json(meta_path)
    events_file = Path(meta["events_file"]) if meta.get("events_file") else None
    recent_events: list[dict[str, Any]] = []
    recent_error_count = 0
    last_event_ts: Optional[float] = None
    total_events = 0

    if events_file and events_file.exists():
        lines = split_jsonl_lines(events_file.read_text(encoding="utf-8", errors="replace"))
        total_events = len(lines)
        tail = lines[-25:]
        parsed = [s for s in (summarize_event_line(ln) for ln in tail) if s is not None]
        recent_events = parsed[-8:]
        recent_error_count = sum(1 for item in parsed[-10:] if item.get("is_error"))
        for item in reversed(parsed):
            ts_val = parse_iso_ts(item.get("ts"))
            if ts_val is not None:
                last_event_ts = ts_val
                break
        if last_event_ts is None:
            last_event_ts = events_file.stat().st_mtime

    if last_event_ts is None:
        last_event_ts = parse_iso_ts(meta.get("last_event_at")) or parse_iso_ts(meta.get("updated_at"))

    now_ts = time.time()
    seconds_since_last = int(max(0, now_ts - last_event_ts)) if last_event_ts else None

    wrapper_alive = pid_alive(meta.get("wrapper_pid"))
    child_alive = pid_alive(meta.get("child_pid"))
    stuck_minutes = args.stuck_minutes or int(meta.get("check_interval_min") or 20)
    status = meta.get("status", "unknown")

    if status in ("completed", "failed", "terminated", "timeout"):
        health = status.upper()
    elif meta.get("mode") == "exec" and not (wrapper_alive or child_alive):
        health = "DEAD_PROCESS"
    elif meta.get("mode") == "queue" and not wrapper_alive:
        health = "WATCHER_STOPPED"
    elif recent_error_count >= 3:
        health = "LOOPING_ERROR"
    elif seconds_since_last is not None and seconds_since_last >= stuck_minutes * 60:
        health = "STUCK_OR_IDLE"
    elif seconds_since_last is not None and seconds_since_last >= 180:
        health = "LONG_RUNNING"
    else:
        health = "HEALTHY"

    report = {
        "task_id": meta.get("task_id"),
        "mode": meta.get("mode"),
        "health": health,
        "status": status,
        "round": meta.get("round"),
        "max_rounds": meta.get("max_rounds"),
        "check_interval_min": meta.get("check_interval_min"),
        "notify_policy": meta.get("notify_policy"),
        "on_stuck": meta.get("on_stuck"),
        "thread_id": meta.get("thread_id"),
        "repo": meta.get("repo"),
        "wrapper_pid_alive": wrapper_alive,
        "child_pid_alive": child_alive,
        "total_events": total_events,
        "seconds_since_last_event": seconds_since_last,
        "recent_error_count": recent_error_count,
        "recent_events": recent_events,
        "git": git_readonly_snapshot(meta.get("repo", "")),
        "resume_cli_cmd": f"codex resume {meta['thread_id']}" if meta.get("thread_id") else None,
        "run_dir": str(run_dir),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        git_info = report["git"]
        git_part = f"git_changed={git_info.get('changed_count')}" if git_info.get("is_git") else "git=no"
        print(
            f"[{report['health']}] {report['task_id']} ({report['mode']} r{report['round']}/{report['max_rounds']}) "
            f"| events={total_events} | idle={seconds_since_last}s | err={recent_error_count} | {git_part}"
        )
        if recent_events:
            for ev in recent_events[-3:]:
                flag = " [ERR]" if ev.get("is_error") else ""
                print(f"  - {ev.get('kind')}{flag}: {ev.get('summary')}")
    return 0


def extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            ctype = item.get("type", "")
            if ctype in ("input_text", "output_text", "text") and item.get("text"):
                parts.append(str(item["text"]))
            elif ctype in ("input_image", "image"):
                parts.append("[image]")
    return "\n".join(parts).strip()


def is_injected_boilerplate(text: str) -> bool:
    stripped = text.lstrip()
    prefixes = (
        "<environment_context>",
        "<permissions instructions>",
        "<INSTRUCTIONS>",
        "# AGENTS.md instructions",
        "<collaboration_mode>",
        "<turn_aborted>",
    )
    return any(stripped.startswith(p) for p in prefixes)


def cmd_read_thread(args: argparse.Namespace) -> int:
    raw_ref = args.thread
    thread_id = normalize_thread_ref(raw_ref)
    info = lookup_thread_in_db(thread_id)
    if info:
        thread_id = info["id"]

    rollout_path = find_rollout_path(thread_id)
    if rollout_path is None:
        print(
            json.dumps(
                {"error": f"Thread or rollout file not found for '{raw_ref}' (normalized: '{thread_id}')"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1

    messages: list[dict[str, Any]] = []
    turns_started = 0
    turns_completed = 0
    last_event_ts: Optional[str] = None
    last_event_kind: Optional[str] = None
    last_task_complete_msg: Optional[str] = None
    pending_tools: list[str] = []
    turn_assistant_buf: Optional[dict[str, Any]] = None

    raw_text = rollout_path.read_text(encoding="utf-8", errors="replace")
    for line in split_jsonl_lines(raw_text):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = obj.get("timestamp")
        if ts:
            last_event_ts = ts
        top_type = obj.get("type")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        ptype = payload.get("type")
        last_event_kind = f"{top_type}:{ptype}" if ptype else str(top_type)

        if top_type == "event_msg":
            if ptype == "task_started":
                turns_started += 1
                turn_assistant_buf = None
            elif ptype == "task_complete":
                turns_completed += 1
                msg = payload.get("last_agent_message")
                if msg:
                    last_task_complete_msg = str(msg)
                if args.final_only:
                    final_txt = str(msg) if msg else (turn_assistant_buf["text"] if turn_assistant_buf else "")
                    if final_txt:
                        entry: dict[str, Any] = {"role": "assistant", "timestamp": ts, "text": final_txt}
                        if pending_tools:
                            entry["tools_before"] = pending_tools[:]
                            pending_tools.clear()
                        messages.append(entry)
                    turn_assistant_buf = None
        elif top_type == "response_item":
            if ptype in ("custom_tool_call", "function_call") and args.include_tools:
                tname = payload.get("name") or ptype
                pending_tools.append(str(tname))
            elif ptype == "message":
                role = payload.get("role")
                if role not in ("user", "assistant"):
                    continue
                text = extract_message_text(payload.get("content"))
                if not text:
                    continue
                if role == "user" and not args.include_env and is_injected_boilerplate(text):
                    continue
                if args.final_only and role == "assistant":
                    turn_assistant_buf = {"role": "assistant", "timestamp": ts, "text": text}
                    continue
                entry = {"role": role, "timestamp": ts, "text": text}
                if role == "assistant" and pending_tools:
                    entry["tools_before"] = pending_tools[:]
                    pending_tools.clear()
                messages.append(entry)

    # Flush in-progress assistant message if turn hasn't finished yet in --final-only mode
    if args.final_only and turn_assistant_buf:
        messages.append(turn_assistant_buf)

    total_messages = len(messages)
    shown = messages[-args.last_messages :] if args.last_messages > 0 else messages
    if args.max_chars > 0:
        formatted_shown = []
        for m in shown:
            copy_m = dict(m)
            t = copy_m["text"]
            if len(t) > args.max_chars:
                copy_m["text"] = t[: args.max_chars] + f"\n... [truncated, total {len(t)} chars]"
            formatted_shown.append(copy_m)
    else:
        formatted_shown = shown

    updated_iso = ""
    if info and info.get("updated_at"):
        updated_iso = (
            dt.datetime.fromtimestamp(info["updated_at"], tz=dt.timezone.utc)
            .astimezone()
            .strftime("%Y-%m-%d %H:%M:%S")
        )

    state_guess = "running_or_incomplete" if turns_started > turns_completed else "idle"
    result = {
        "thread_id": thread_id,
        "deeplink": f"codex://threads/{thread_id}",
        "source": info.get("source") if info else None,
        "cwd": info.get("cwd") if info else None,
        "model": info.get("model") if info else None,
        "title": ((info.get("name") or info.get("title") or "").replace("\n", " ")[:120]) if info else None,
        "updated_at": updated_iso,
        "rollout_path": str(rollout_path),
        "turns_started": turns_started,
        "turns_completed": turns_completed,
        "turn_state": state_guess,
        "last_event_at": last_event_ts,
        "last_event_kind": last_event_kind,
        "total_messages": total_messages,
        "shown_messages": len(formatted_shown),
        "messages": formatted_shown,
        "last_task_complete_preview": (last_task_complete_msg or "")[:1000],
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"Thread: {result['thread_id']} ({result['source']}) | "
            f"State: {result['turn_state']} ({turns_completed}/{turns_started} turns)"
        )
        print(f"CWD:    {result['cwd']} | Model: {result['model']} | Updated: {result['updated_at']}")
        print(f"Title:  {result['title']}")
        print(
            f"Events: last={last_event_kind} @ {last_event_ts} | "
            f"Messages: showing {len(formatted_shown)}/{total_messages}"
        )
        print("=" * 72)
        for idx, m in enumerate(formatted_shown, 1):
            role = m["role"].upper()
            ts_str = m.get("timestamp") or ""
            tools_str = f" [tools: {', '.join(m['tools_before'][-6:])}]" if m.get("tools_before") else ""
            print(f"\n[{idx}] {role} ({ts_str}){tools_str}:")
            print(m["text"])
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    script_dir = Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    import dashboard  # noqa: E402

    return dashboard.serve_dashboard(
        state_root=Path(args.state_root).expanduser().resolve(),
        port=args.port,
        open_browser=args.open,
    )


def cmd_cleanup(args: argparse.Namespace) -> int:
    state_root = Path(args.state_root).expanduser().resolve()
    if not state_root.exists():
        print("State root does not exist; nothing to clean.")
        return 0
    removed: list[str] = []
    if args.task_id:
        target = state_root / args.task_id
        if target.exists() and target.is_dir():
            shutil.rmtree(target)
            removed.append(args.task_id)
    else:
        cutoff = time.time() - args.keep_days * 86400
        for p in state_root.iterdir():
            if not p.is_dir():
                continue
            meta_p = p / "meta.json"
            mtime = meta_p.stat().st_mtime if meta_p.exists() else p.stat().st_mtime
            if mtime < cutoff:
                shutil.rmtree(p)
                removed.append(p.name)
    print(json.dumps({"removed": removed, "count": len(removed)}, ensure_ascii=False))
    return 0


def cmd_list_runs(args: argparse.Namespace) -> int:
    state_root = Path(args.state_root).expanduser().resolve()
    if not state_root.exists():
        print("No orchestrated Codex runs found.")
        return 0
    metas = []
    for p in state_root.glob("*/meta.json"):
        try:
            metas.append(read_json(p))
        except Exception:
            continue
    metas.sort(key=lambda m: m.get("updated_at") or "", reverse=True)
    metas = metas[: args.limit]
    if args.json:
        print(json.dumps({"runs": metas}, ensure_ascii=False, indent=2))
    else:
        if not metas:
            print("No orchestrated Codex runs found.")
            return 0
        for m in metas:
            print(
                f"{m.get('task_id')} | {m.get('mode', '?'):5s} | {m.get('status', '?'):10s} | "
                f"r{m.get('round', '?')}/{m.get('max_rounds', '?')} | {m.get('thread_id') or '-'} | {m.get('repo')}"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Codex orchestrator helper for Antigravity and AI agents.")
    parser.add_argument(
        "--state-root",
        default=str(DEFAULT_STATE_ROOT),
        help="Root directory for orchestration state and logs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_lt = sub.add_parser("list-threads", help="List recent Codex App/CLI threads from local state DB (read-only).")
    p_lt.add_argument("--cwd", help="Filter threads under this directory.")
    p_lt.add_argument("--sources", default="vscode,cli", help="Comma-separated thread sources (default: vscode,cli).")
    p_lt.add_argument("--all-sources", action="store_true", help="Include exec and subagent sources.")
    p_lt.add_argument("--limit", type=int, default=15)
    p_lt.add_argument("--json", action="store_true")
    p_lt.set_defaults(func=cmd_list_threads)

    p_ex = sub.add_parser("exec-run", help="Run or resume a Codex task via `codex exec` (most reliable).")
    p_ex.add_argument("--repo", required=True, help="Target repository/working directory.")
    p_ex.add_argument("--prompt", help="Prompt text.")
    p_ex.add_argument("--prompt-file", help="Path to prompt markdown/text file.")
    p_ex.add_argument(
        "--delete-prompt-file",
        action="store_true",
        help="Delete --prompt-file immediately after reading so no temporary prompt files remain.",
    )
    p_ex.add_argument(
        "--keep-prompt",
        action="store_true",
        help="Also write prompt_r<N>.md inside run_dir (default: store inline in meta.json only).",
    )
    p_ex.add_argument("--task-id", help="Existing or custom orchestration task ID.")
    p_ex.add_argument("--thread-id", help="Resume an existing Codex thread ID or codex://threads/<uuid> link.")
    p_ex.add_argument("--round", type=int, help="Explicit round number (defaults to auto-increment).")
    p_ex.add_argument("--max-rounds", type=int, default=3)
    p_ex.add_argument("--check-interval", type=int, default=20, help="Watchdog interval in minutes (default: 20).")
    p_ex.add_argument("--notify-policy", choices=["always", "only-on-issue"], default="always")
    p_ex.add_argument("--on-stuck", choices=["notify", "auto-recover"], default="notify")
    p_ex.add_argument(
        "--sandbox",
        choices=["read-only", "workspace-write", "danger-full-access"],
        default="workspace-write",
    )
    p_ex.add_argument("--model", help="Optional model override.")
    p_ex.add_argument(
        "--orchestrator-label",
        help="Human-readable caller model + tier shown in dashboard (e.g. 'Gemini 4 Neon · High').",
    )
    p_ex.add_argument("--worktree", action="store_true", help="Run in a managed Git worktree.")
    p_ex.add_argument("--approve-for-me", action="store_true")
    p_ex.add_argument("--skip-git-repo-check", action="store_true")
    p_ex.add_argument("--schema", help="Path to JSON Schema for --output-schema.")
    p_ex.add_argument("--preview-chars", type=int, default=1600, help="Max chars of final reply in stdout summary.")
    p_ex.add_argument("--extra-arg", action="append", default=[], help="Extra flag passed to codex exec.")
    p_ex.set_defaults(func=cmd_exec_run)

    p_q = sub.add_parser(
        "queue-run",
        help="Dispatch into an existing Codex App/CLI thread via `codex queue` + kqueue rollout watch.",
    )
    p_q.add_argument("--thread-id", required=True, help="Target Codex thread UUID, name, or codex://threads/<uuid>.")
    p_q.add_argument("--repo", help="Target repo path (auto-detected from Codex state DB if omitted).")
    p_q.add_argument("--prompt", help="Prompt text.")
    p_q.add_argument("--prompt-file", help="Path to prompt markdown/text file.")
    p_q.add_argument("--delete-prompt-file", action="store_true", help="Delete --prompt-file right after reading.")
    p_q.add_argument("--keep-prompt", action="store_true", help="Also write prompt_r<N>.md inside run_dir.")
    p_q.add_argument("--task-id", help="Existing or custom orchestration task ID.")
    p_q.add_argument("--round", type=int)
    p_q.add_argument("--max-rounds", type=int, default=3)
    p_q.add_argument("--check-interval", type=int, default=20)
    p_q.add_argument("--notify-policy", choices=["always", "only-on-issue"], default="always")
    p_q.add_argument("--on-stuck", choices=["notify", "auto-recover"], default="notify")
    p_q.add_argument(
        "--orchestrator-label",
        help="Human-readable caller model + tier shown in dashboard (e.g. 'Gemini 4 Neon · High').",
    )
    p_q.add_argument("--no-resume", action="store_true", help="Do not pass --resume to `codex queue`.")
    p_q.add_argument("--allow-resume-warning", action="store_true")
    p_q.add_argument("--preview-chars", type=int, default=1600)
    p_q.add_argument("--max-wait-seconds", type=int, default=0, help="0 means wait until task_complete or termination.")
    p_q.set_defaults(func=cmd_queue_run)

    p_in = sub.add_parser("inspect", help="Inspect health, latest events, and git diff of an orchestrated Codex run.")
    p_in.add_argument("--task-id", help="Orchestration task ID.")
    p_in.add_argument("--run-dir", help="Path to run directory.")
    p_in.add_argument("--stuck-minutes", type=int, help="Idle threshold in minutes to flag STUCK_OR_IDLE.")
    p_in.add_argument("--json", action="store_true")
    p_in.set_defaults(func=cmd_inspect)

    p_rt = sub.add_parser(
        "read-thread",
        help="Read conversation transcript & status for a Codex thread UUID, name, or codex://threads/<uuid> link.",
    )
    p_rt.add_argument("thread", help="Thread UUID, session name, or codex://threads/<uuid> deeplink.")
    p_rt.add_argument(
        "--last-messages",
        type=int,
        default=8,
        help="Show the last N user/assistant messages (0 for all, default: 8).",
    )
    p_rt.add_argument(
        "--max-chars",
        type=int,
        default=800,
        help="Truncate each message to N chars (0 for full text, default: 800).",
    )
    p_rt.add_argument(
        "--final-only",
        action="store_true",
        help="Token-saver: keep only user prompts and each turn's final assistant answer (skip mid-turn chatter).",
    )
    p_rt.add_argument("--include-tools", action="store_true", help="Annotate assistant turns with tool names called.")
    p_rt.add_argument("--include-env", action="store_true", help="Include injected <environment_context> / AGENTS boilerplate.")
    p_rt.add_argument("--json", action="store_true")
    p_rt.set_defaults(func=cmd_read_thread)

    p_db = sub.add_parser("dashboard", help="Launch the lightweight local web dashboard to view sub-process chats live.")
    p_db.add_argument("--port", type=int, default=8765, help="Localhost port (0 for OS-assigned, default: 8765).")
    p_db.add_argument("--open", action="store_true", help="Automatically open the dashboard in your default browser.")
    p_db.set_defaults(func=cmd_dashboard)

    p_cl = sub.add_parser("cleanup", help="Remove a specific run or runs older than N days.")
    p_cl.add_argument("--task-id", help="Delete a specific task run directory.")
    p_cl.add_argument("--keep-days", type=int, default=7, help="Delete runs older than N days (default: 7).")
    p_cl.set_defaults(func=cmd_cleanup)

    p_lr = sub.add_parser("list-runs", help="List recent orchestrated Codex runs.")
    p_lr.add_argument("--limit", type=int, default=15)
    p_lr.add_argument("--json", action="store_true")
    p_lr.set_defaults(func=cmd_list_runs)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
