#!/usr/bin/env python3
"""Lightweight zero-dependency local web dashboard for codex-orchestrator.

Serves a single-page UI bound strictly to 127.0.0.1 for inspecting:
- Orchestrated Codex sub-processes (exec-run & queue-run) with live chat/tool timelines
- Recent Codex CLI / App threads (read-only from ~/.codex/state_*.sqlite)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sqlite3
import subprocess
import sys
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DASHBOARD_HTML = SKILL_ROOT / "resources" / "dashboard.html"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import codex_orchestrator as co  # noqa: E402


def parse_round_timeline(run_dir: Path, round_num: int) -> dict[str, Any]:
    """Parse prompt, events JSONL (exec or queue rollout), stderr, and last_msg into chat items."""
    prompt_path = run_dir / f"prompt_r{round_num}.md"
    events_path = run_dir / f"events_r{round_num}.jsonl"
    last_msg_path = run_dir / f"last_msg_r{round_num}.md"
    stderr_path = run_dir / f"stderr_r{round_num}.log"

    items: list[dict[str, Any]] = []
    if prompt_path.exists():
        prompt_text = prompt_path.read_text(encoding="utf-8", errors="replace").strip()
        if prompt_text:
            items.append(
                {
                    "kind": "user_prompt",
                    "title": f"Orchestrator Prompt (Round {round_num})",
                    "text": prompt_text,
                    "timestamp": None,
                }
            )

    raw_tail: list[str] = []
    if events_path.exists():
        lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        raw_tail = lines[-80:]
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                items.append({"kind": "raw", "title": "Output", "text": line, "timestamp": None})
                continue

            ts = obj.get("timestamp") or obj.get("ts")
            top_type = obj.get("type", "")

            # Format A: `codex exec --json`
            if top_type == "thread.started":
                items.append(
                    {
                        "kind": "system",
                        "title": "Thread Started",
                        "text": f"thread_id: {obj.get('thread_id')}",
                        "timestamp": ts,
                    }
                )
                continue
            if top_type in ("turn.failed", "error"):
                err = obj.get("error") or obj.get("message") or obj
                items.append(
                    {
                        "kind": "error",
                        "title": top_type,
                        "text": err if isinstance(err, str) else json.dumps(err, ensure_ascii=False, indent=2),
                        "timestamp": ts,
                    }
                )
                continue
            if top_type == "item.completed" and isinstance(obj.get("item"), dict):
                item = obj["item"]
                itype = item.get("type", "")
                if itype == "agent_message":
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        items.append({"kind": "assistant", "title": "Codex", "text": txt, "timestamp": ts})
                elif itype == "reasoning":
                    txt = str(item.get("text") or item.get("summary") or "").strip()
                    if txt:
                        items.append({"kind": "reasoning", "title": "Reasoning", "text": txt, "timestamp": ts})
                elif itype == "command_execution":
                    cmd = str(item.get("command") or "")
                    out = str(item.get("aggregated_output") or item.get("output") or "")
                    rc = item.get("exit_code")
                    items.append(
                        {
                            "kind": "command",
                            "title": cmd[:140] or "Command",
                            "command": cmd,
                            "output": out[:8000],
                            "exit_code": rc,
                            "status": item.get("status"),
                            "timestamp": ts,
                        }
                    )
                elif itype == "file_change":
                    changes = item.get("changes") or []
                    lines_desc = []
                    for ch in changes:
                        if isinstance(ch, dict):
                            lines_desc.append(f"{ch.get('kind', 'edit')}: {ch.get('path', '')}")
                        else:
                            lines_desc.append(str(ch))
                    items.append(
                        {
                            "kind": "file_change",
                            "title": f"File Changes ({len(changes)})",
                            "text": "\n".join(lines_desc),
                            "timestamp": ts,
                        }
                    )
                continue

            # Format B: Codex rollout JSONL (`queue-run`)
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            ptype = payload.get("type")
            if top_type == "response_item":
                if ptype == "message":
                    role = payload.get("role")
                    txt = co.extract_message_text(payload.get("content"))
                    if not txt:
                        continue
                    if role == "assistant":
                        items.append({"kind": "assistant", "title": "Codex", "text": txt, "timestamp": ts})
                    elif role == "user" and not co.is_injected_boilerplate(txt):
                        items.append({"kind": "user_prompt", "title": "User", "text": txt, "timestamp": ts})
                elif ptype == "reasoning":
                    summary = payload.get("summary") or []
                    parts = [
                        s.get("text", "")
                        for s in summary
                        if isinstance(s, dict) and s.get("text")
                    ]
                    if parts:
                        items.append(
                            {
                                "kind": "reasoning",
                                "title": "Reasoning",
                                "text": "\n".join(parts),
                                "timestamp": ts,
                            }
                        )
                elif ptype in ("custom_tool_call", "function_call"):
                    tname = str(payload.get("name") or ptype)
                    inp = payload.get("input") or payload.get("arguments") or ""
                    if not isinstance(inp, str):
                        inp = json.dumps(inp, ensure_ascii=False, indent=2)
                    items.append(
                        {
                            "kind": "command",
                            "title": f"tool: {tname}",
                            "command": f"{tname} {inp[:300]}".strip(),
                            "output": "",
                            "exit_code": None,
                            "status": "called",
                            "timestamp": ts,
                        }
                    )
                elif ptype in ("custom_tool_call_output", "function_call_output"):
                    out = payload.get("output") or ""
                    if not isinstance(out, str):
                        out = json.dumps(out, ensure_ascii=False, indent=2)
                    if items and items[-1].get("kind") == "command" and not items[-1].get("output"):
                        items[-1]["output"] = out[:8000]
                        items[-1]["status"] = "completed"
                    else:
                        items.append(
                            {
                                "kind": "command",
                                "title": "Tool Output",
                                "command": "",
                                "output": out[:8000],
                                "exit_code": None,
                                "status": "completed",
                                "timestamp": ts,
                            }
                        )
            elif top_type == "event_msg":
                if ptype == "task_complete":
                    msg = str(payload.get("last_agent_message") or "").strip()
                    dur = payload.get("duration_ms")
                    items.append(
                        {
                            "kind": "system",
                            "title": "Turn Complete",
                            "text": f"duration: {dur}ms" if dur is not None else "completed",
                            "timestamp": ts,
                        }
                    )
                    if msg and not any(it.get("kind") == "assistant" and it.get("text") == msg for it in items[-3:]):
                        items.append({"kind": "assistant", "title": "Codex (Final)", "text": msg, "timestamp": ts})
                elif ptype in ("turn_aborted", "task_aborted", "turn_failed", "error"):
                    items.append(
                        {
                            "kind": "error",
                            "title": f"event_msg:{ptype}",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2),
                            "timestamp": ts,
                        }
                    )

    last_msg = last_msg_path.read_text(encoding="utf-8", errors="replace").strip() if last_msg_path.exists() else ""
    structured_last_msg = None
    if last_msg.startswith("{"):
        try:
            parsed_lm = json.loads(last_msg)
            if isinstance(parsed_lm, dict) and "summary" in parsed_lm:
                structured_last_msg = parsed_lm
        except json.JSONDecodeError:
            pass

    stderr_tail = ""
    if stderr_path.exists():
        stderr_lines = stderr_path.read_text(encoding="utf-8", errors="replace").splitlines()
        stderr_tail = "\n".join(stderr_lines[-40:])

    return {
        "round": round_num,
        "items": items,
        "last_message": last_msg,
        "structured_last_message": structured_last_msg,
        "stderr_tail": stderr_tail,
        "raw_tail": "\n".join(raw_tail),
    }


def list_runs_payload(state_root: Path, limit: int = 50) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    if state_root.exists():
        for meta_path in state_root.glob("*/meta.json"):
            run_dir = meta_path.parent
            try:
                meta = co.read_json(meta_path)
            except Exception:
                continue
            # Compute live health quickly (skip expensive git call in list view)
            events_file = Path(meta["events_file"]) if meta.get("events_file") else None
            last_ts = co.parse_iso_ts(meta.get("last_event_at")) or co.parse_iso_ts(meta.get("updated_at"))
            if events_file and events_file.exists():
                last_ts = max(last_ts or 0.0, events_file.stat().st_mtime)
            idle_sec = int(max(0, dt.datetime.now().timestamp() - last_ts)) if last_ts else None
            wrapper_alive = co.pid_alive(meta.get("wrapper_pid"))
            child_alive = co.pid_alive(meta.get("child_pid"))
            status = meta.get("status", "unknown")
            stuck_min = int(meta.get("check_interval_min") or 20)
            if status in ("completed", "failed", "terminated", "timeout"):
                health = status.upper()
            elif meta.get("mode") == "exec" and not (wrapper_alive or child_alive):
                health = "DEAD_PROCESS"
            elif meta.get("mode") == "queue" and not wrapper_alive:
                health = "WATCHER_STOPPED"
            elif idle_sec is not None and idle_sec >= stuck_min * 60:
                health = "STUCK_OR_IDLE"
            elif idle_sec is not None and idle_sec >= 180:
                health = "LONG_RUNNING"
            else:
                health = "HEALTHY"

            prompt_preview = ""
            p1 = run_dir / "prompt_r1.md"
            if p1.exists():
                prompt_preview = p1.read_text(encoding="utf-8", errors="replace").strip().replace("\n", " ")[:120]

            runs.append(
                {
                    "task_id": meta.get("task_id", run_dir.name),
                    "mode": meta.get("mode", "exec"),
                    "status": status,
                    "health": health,
                    "round": meta.get("round", 1),
                    "max_rounds": meta.get("max_rounds", 3),
                    "check_interval_min": meta.get("check_interval_min", 20),
                    "thread_id": meta.get("thread_id"),
                    "repo": meta.get("repo", ""),
                    "repo_name": Path(meta.get("repo", "")).name if meta.get("repo") else "",
                    "updated_at": meta.get("updated_at"),
                    "idle_seconds": idle_sec,
                    "prompt_preview": prompt_preview,
                }
            )
    runs.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return {"runs": runs[:limit], "state_root": str(state_root)}


def run_detail_payload(state_root: Path, task_id: str, requested_round: Optional[int] = None) -> Optional[dict[str, Any]]:
    # Guard against path traversal
    if "/" in task_id or "\\" in task_id or task_id in (".", ".."):
        return None
    run_dir = state_root / task_id
    meta_path = run_dir / "meta.json"
    if not meta_path.exists():
        return None
    meta = co.read_json(meta_path)

    # Discover available rounds from files + meta
    round_nums: set[int] = set()
    for p in run_dir.glob("events_r*.jsonl"):
        try:
            round_nums.add(int(p.stem.split("_r", 1)[1]))
        except ValueError:
            pass
    for p in run_dir.glob("prompt_r*.md"):
        try:
            round_nums.add(int(p.stem.split("_r", 1)[1]))
        except ValueError:
            pass
    if meta.get("round"):
        round_nums.add(int(meta["round"]))
    available_rounds = sorted(round_nums) or [1]
    selected_round = requested_round if requested_round in available_rounds else available_rounds[-1]

    timeline = parse_round_timeline(run_dir, selected_round)
    git_snap = co.git_readonly_snapshot(meta.get("repo", ""))

    # Quick git diff preview (truncated)
    git_diff_text = ""
    repo = meta.get("repo", "")
    if git_snap.get("is_git") and repo:
        try:
            d = subprocess.run(
                ["git", "-C", repo, "diff", "--no-color"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if d.returncode == 0:
                git_diff_text = d.stdout[:30000]
        except Exception:
            pass

    wrapper_alive = co.pid_alive(meta.get("wrapper_pid"))
    child_alive = co.pid_alive(meta.get("child_pid"))
    tid = meta.get("thread_id")

    return {
        "meta": meta,
        "available_rounds": available_rounds,
        "selected_round": selected_round,
        "timeline": timeline,
        "git": git_snap,
        "git_diff": git_diff_text,
        "wrapper_pid_alive": wrapper_alive,
        "child_pid_alive": child_alive,
        "resume_cli_cmd": f"codex resume {tid}" if tid else None,
        "deeplink": f"codex://threads/{tid}" if tid else None,
    }


def list_threads_payload(limit: int = 30, include_exec: bool = True) -> dict[str, Any]:
    conn = co.open_codex_db_readonly()
    if conn is None:
        return {"threads": [], "error": "Codex state DB not found."}
    try:
        conn.row_factory = sqlite3.Row
        sources = ("vscode", "cli", "exec") if include_exec else ("vscode", "cli")
        placeholders = ",".join("?" for _ in sources)
        rows = conn.execute(
            f"""
            SELECT id, source, updated_at, cwd, title, name, model
            FROM threads
            WHERE archived = 0 AND source IN ({placeholders})
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (*sources, limit),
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
                "cwd_name": Path(r["cwd"]).name if r["cwd"] else "",
                "title": (r["name"] or r["title"] or "").replace("\n", " ")[:100],
                "model": r["model"],
            }
        )
    return {"threads": items}


def thread_detail_payload(thread_ref: str, last_messages: int = 40) -> Optional[dict[str, Any]]:
    tid = co.normalize_thread_ref(thread_ref)
    info = co.lookup_thread_in_db(tid)
    if info:
        tid = info["id"]
    rollout_path = co.find_rollout_path(tid)
    if rollout_path is None:
        return None

    items: list[dict[str, Any]] = []
    turns_started = 0
    turns_completed = 0
    last_event_ts: Optional[str] = None

    with rollout_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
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
            if top_type == "event_msg":
                if ptype == "task_started":
                    turns_started += 1
                elif ptype == "task_complete":
                    turns_completed += 1
            elif top_type == "response_item":
                if ptype == "message":
                    role = payload.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    txt = co.extract_message_text(payload.get("content"))
                    if not txt:
                        continue
                    if role == "user" and co.is_injected_boilerplate(txt):
                        continue
                    items.append(
                        {
                            "kind": "user_prompt" if role == "user" else "assistant",
                            "title": "User" if role == "user" else "Codex",
                            "text": txt,
                            "timestamp": ts,
                        }
                    )
                elif ptype == "reasoning":
                    summary = payload.get("summary") or []
                    parts = [s.get("text", "") for s in summary if isinstance(s, dict) and s.get("text")]
                    if parts:
                        items.append(
                            {"kind": "reasoning", "title": "Reasoning", "text": "\n".join(parts), "timestamp": ts}
                        )
                elif ptype in ("custom_tool_call", "function_call"):
                    tname = str(payload.get("name") or ptype)
                    inp = payload.get("input") or payload.get("arguments") or ""
                    if not isinstance(inp, str):
                        inp = json.dumps(inp, ensure_ascii=False, indent=2)
                    items.append(
                        {
                            "kind": "command",
                            "title": f"tool: {tname}",
                            "command": f"{tname} {inp[:260]}".strip(),
                            "output": "",
                            "exit_code": None,
                            "status": "called",
                            "timestamp": ts,
                        }
                    )
                elif ptype in ("custom_tool_call_output", "function_call_output"):
                    out = payload.get("output") or ""
                    if not isinstance(out, str):
                        out = json.dumps(out, ensure_ascii=False, indent=2)
                    if items and items[-1].get("kind") == "command" and not items[-1].get("output"):
                        items[-1]["output"] = out[:6000]
                        items[-1]["status"] = "completed"

    if last_messages > 0 and len(items) > last_messages:
        items = items[-last_messages:]

    updated_iso = ""
    if info and info.get("updated_at"):
        updated_iso = (
            dt.datetime.fromtimestamp(info["updated_at"], tz=dt.timezone.utc)
            .astimezone()
            .strftime("%Y-%m-%d %H:%M:%S")
        )
    return {
        "thread_id": tid,
        "deeplink": f"codex://threads/{tid}",
        "resume_cli_cmd": f"codex resume {tid}",
        "source": info.get("source") if info else "unknown",
        "cwd": info.get("cwd") if info else "",
        "model": info.get("model") if info else "",
        "title": ((info.get("name") or info.get("title") or "").replace("\n", " ")[:120]) if info else tid,
        "updated_at": updated_iso,
        "turn_state": "running" if turns_started > turns_completed else "idle",
        "turns_started": turns_started,
        "turns_completed": turns_completed,
        "last_event_at": last_event_ts,
        "items": items,
    }


def make_handler(state_root: Path) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Suppress noisy per-poll access logs
            return

        def send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                if not DASHBOARD_HTML.exists():
                    self.send_json({"error": f"Missing UI file: {DASHBOARD_HTML}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                    return
                body = DASHBOARD_HTML.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/runs":
                self.send_json(list_runs_payload(state_root))
                return

            if path.startswith("/api/runs/"):
                task_id = urllib.parse.unquote(path[len("/api/runs/") :]).strip("/")
                req_round = None
                if "round" in qs:
                    try:
                        req_round = int(qs["round"][0])
                    except ValueError:
                        pass
                data = run_detail_payload(state_root, task_id, requested_round=req_round)
                if data is None:
                    self.send_json({"error": f"Run not found: {task_id}"}, HTTPStatus.NOT_FOUND)
                else:
                    self.send_json(data)
                return

            if path == "/api/threads":
                self.send_json(list_threads_payload())
                return

            if path.startswith("/api/threads/"):
                tid = urllib.parse.unquote(path[len("/api/threads/") :]).strip("/")
                last_n = 60
                if "last" in qs:
                    try:
                        last_n = int(qs["last"][0])
                    except ValueError:
                        pass
                data = thread_detail_payload(tid, last_messages=last_n)
                if data is None:
                    self.send_json({"error": f"Thread not found: {tid}"}, HTTPStatus.NOT_FOUND)
                else:
                    self.send_json(data)
                return

            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return DashboardHandler


def pick_port(host: str, preferred: int) -> int:
    for p in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def serve_dashboard(
    state_root: Path = co.DEFAULT_STATE_ROOT,
    port: int = 8765,
    open_browser: bool = False,
) -> int:
    host = "127.0.0.1"
    actual_port = pick_port(host, port)
    server = ThreadingHTTPServer((host, actual_port), make_handler(state_root))
    url = f"http://{host}:{actual_port}"
    print(f"Codex Orchestrator Dashboard running at {url}")
    print(f"State root: {state_root}")
    print("Press Ctrl+C to stop.")
    sys.stdout.flush()
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Start the local Codex Orchestrator web dashboard.")
    parser.add_argument("--state-root", default=str(co.DEFAULT_STATE_ROOT))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open the dashboard in the default browser.")
    args = parser.parse_args()
    return serve_dashboard(
        state_root=Path(args.state_root).expanduser().resolve(),
        port=args.port,
        open_browser=args.open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
