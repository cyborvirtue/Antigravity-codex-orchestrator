#!/usr/bin/env python3
"""Offline unit tests for codex_orchestrator.py (no network, no Codex API calls)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "skill" / "codex-orchestrator" / "scripts" / "codex_orchestrator.py"
DASHBOARD_PATH = REPO_ROOT / "skill" / "codex-orchestrator" / "scripts" / "dashboard.py"
SCHEMA_PATH = REPO_ROOT / "skill" / "codex-orchestrator" / "resources" / "result_schema.json"

spec = importlib.util.spec_from_file_location("codex_orchestrator", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
co = importlib.util.module_from_spec(spec)
spec.loader.exec_module(co)

d_spec = importlib.util.spec_from_file_location("dashboard", DASHBOARD_PATH)
assert d_spec is not None and d_spec.loader is not None
dash = importlib.util.module_from_spec(d_spec)
d_spec.loader.exec_module(dash)


class TestCodexOrchestrator(unittest.TestCase):
    def test_schema_is_valid_json(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        for key in ("status", "summary", "changed_files", "verification", "blockers"):
            self.assertIn(key, schema["required"])

    def test_normalize_thread_ref(self) -> None:
        uid = "019a0000-1111-2222-3333-444455556666"
        self.assertEqual(co.normalize_thread_ref(uid), uid)
        self.assertEqual(co.normalize_thread_ref(f"codex://threads/{uid}"), uid)
        self.assertEqual(co.normalize_thread_ref(f"codex://thread/{uid}/?foo=bar#baz"), uid)
        self.assertEqual(co.normalize_thread_ref("  my-session-name  "), "my-session-name")

    def test_kqueue_or_portable_watcher_wakes_on_append(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rollout = Path(td) / "rollout.jsonl"
            rollout.write_text(
                json.dumps({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}}) + "\n",
                encoding="utf-8",
            )
            offset = rollout.stat().st_size

            def writer() -> None:
                time.sleep(0.15)
                with rollout.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "type": "event_msg",
                                "payload": {
                                    "type": "task_complete",
                                    "last_agent_message": "done ok",
                                    "duration_ms": 150,
                                },
                            }
                        )
                        + "\n"
                    )

            th = threading.Thread(target=writer)
            th.start()
            t0 = time.monotonic()
            co.wait_for_file_change(rollout, timeout_sec=3.0)
            elapsed = time.monotonic() - t0
            th.join()

            lines, new_off = co.read_new_rollout_lines(rollout, offset)
            self.assertLess(elapsed, 2.0)
            self.assertGreater(new_off, offset)
            self.assertEqual(len(lines), 1)
            self.assertIn("task_complete", lines[0])

    def test_inspect_healthy_and_looping_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            run_dir = td_path / "exec-smoke-1"
            run_dir.mkdir()
            ev = run_dir / "events_r1.jsonl"
            ev.write_text(
                json.dumps({"type": "thread.started", "thread_id": "tid-1"}) + "\n"
                + json.dumps(
                    {
                        "type": "item.completed",
                        "item": {
                            "type": "command_execution",
                            "command": "pytest",
                            "status": "completed",
                            "exit_code": 0,
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            meta = {
                "task_id": "exec-smoke-1",
                "mode": "exec",
                "status": "running",
                "round": 1,
                "max_rounds": 3,
                "check_interval_min": 20,
                "notify_policy": "always",
                "on_stuck": "notify",
                "thread_id": "tid-1",
                "repo": str(td_path),
                "wrapper_pid": os.getpid(),
                "child_pid": os.getpid(),
                "events_file": str(ev),
                "last_event_at": co.utc_now_iso(),
                "updated_at": co.utc_now_iso(),
            }
            co.atomic_write_json(run_dir / "meta.json", meta)

            args = co.build_parser().parse_args(
                ["--state-root", str(td_path), "inspect", "--task-id", "exec-smoke-1", "--json"]
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = co.cmd_inspect(args)
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["health"], "HEALTHY")
            self.assertEqual(report["thread_id"], "tid-1")

            # Append 3 errors -> LOOPING_ERROR
            with ev.open("a", encoding="utf-8") as fh:
                for i in range(3):
                    fh.write(json.dumps({"type": "error", "message": f"boom {i}"}) + "\n")
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = co.cmd_inspect(args)
            self.assertEqual(rc2, 0)
            report2 = json.loads(buf2.getvalue())
            self.assertEqual(report2["health"], "LOOPING_ERROR")

    def test_read_thread_filters_boilerplate_and_detects_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            rollout = fake_home / "sessions" / "2026" / "11" / "26" / "rollout-tid-abc.jsonl"
            rollout.parent.mkdir(parents=True)
            lines = [
                {"timestamp": "2026-11-26T10:00:00Z", "type": "event_msg", "payload": {"type": "task_started"}},
                {
                    "timestamp": "2026-11-26T10:00:01Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "<environment_context>cwd=/tmp</environment_context>"}],
                    },
                },
                {
                    "timestamp": "2026-11-26T10:00:02Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Fix the bug in app.py"}],
                    },
                },
                {
                    "timestamp": "2026-11-26T10:00:03Z",
                    "type": "response_item",
                    "payload": {"type": "custom_tool_call", "name": "exec"},
                },
                {
                    "timestamp": "2026-11-26T10:00:05Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Fixed app.py and tests pass."}],
                    },
                },
                {
                    "timestamp": "2026-11-26T10:00:06Z",
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "last_agent_message": "Fixed app.py and tests pass."},
                },
            ]
            rollout.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

            db_path = fake_home / "state_5.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE threads (
                    id TEXT PRIMARY KEY,
                    rollout_path TEXT,
                    created_at INTEGER,
                    updated_at INTEGER,
                    source TEXT,
                    cwd TEXT,
                    title TEXT,
                    name TEXT,
                    archived INTEGER,
                    model TEXT,
                    reasoning_effort TEXT,
                    sandbox_policy TEXT,
                    approval_mode TEXT
                )
                """
            )
            conn.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("tid-abc", str(rollout), 1700000000, 1700000010, "vscode", "/tmp/demo", "Demo", None, 0, "gpt-6.2-sol", "xhigh", "workspace-write", "on-request"),
            )
            conn.commit()
            conn.close()

            orig_home = co.CODEX_HOME
            orig_sessions = co.CODEX_SESSIONS_DIR
            try:
                co.CODEX_HOME = fake_home
                co.CODEX_SESSIONS_DIR = fake_home / "sessions"
                args = co.build_parser().parse_args(
                    ["read-thread", "codex://threads/tid-abc", "--include-tools", "--json"]
                )
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = co.cmd_read_thread(args)
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertEqual(out["thread_id"], "tid-abc")
                self.assertEqual(out["turn_state"], "idle")
                self.assertEqual(out["total_messages"], 2)  # boilerplate filtered out
                self.assertEqual(out["messages"][0]["role"], "user")
                self.assertEqual(out["messages"][1]["tools_before"], ["exec"])
            finally:
                co.CODEX_HOME = orig_home
                co.CODEX_SESSIONS_DIR = orig_sessions

    def test_dashboard_http_api_and_timeline_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            run_dir = td_path / "exec-ui-1"
            run_dir.mkdir()
            (run_dir / "prompt_r1.md").write_text("Refactor parser and run tests", encoding="utf-8")
            (run_dir / "events_r1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "thread.started", "thread_id": "tid-ui-1"}),
                        json.dumps(
                            {
                                "type": "item.completed",
                                "item": {
                                    "type": "command_execution",
                                    "command": "pytest -q",
                                    "aggregated_output": "3 passed",
                                    "exit_code": 0,
                                    "status": "completed",
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "item.completed",
                                "item": {
                                    "type": "agent_message",
                                    "text": "Completed refactor; all 3 tests pass.",
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (run_dir / "last_msg_r1.md").write_text("Completed refactor; all 3 tests pass.", encoding="utf-8")
            co.atomic_write_json(
                run_dir / "meta.json",
                {
                    "task_id": "exec-ui-1",
                    "mode": "exec",
                    "status": "completed",
                    "round": 1,
                    "max_rounds": 3,
                    "check_interval_min": 20,
                    "thread_id": "tid-ui-1",
                    "model": "gpt-6.2-sol",
                    "reasoning_effort": "xhigh",
                    "orchestrator_label": "Gemini 4 Neon · High",
                    "repo": str(td_path),
                    "events_file": str(run_dir / "events_r1.jsonl"),
                    "updated_at": co.utc_now_iso(),
                },
            )

            server = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler(td_path))
            port = server.server_address[1]
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                    html = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("Antigravity-codex orchestrator", html)

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs") as resp:
                    runs = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(runs["runs"]), 1)
                    self.assertEqual(runs["runs"][0]["task_id"], "exec-ui-1")
                    self.assertEqual(runs["runs"][0]["codex_label"], "gpt-6.2-sol · xhigh")
                    self.assertEqual(runs["runs"][0]["orchestrator_label"], "Gemini 4 Neon · High")

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs/exec-ui-1") as resp:
                    detail = json.loads(resp.read().decode("utf-8"))
                    kinds = [it["kind"] for it in detail["timeline"]["items"]]
                    self.assertIn("user_prompt", kinds)
                    self.assertIn("command", kinds)
                    self.assertIn("assistant", kinds)
                    self.assertEqual(detail["codex_label"], "gpt-6.2-sol · xhigh")
                    self.assertEqual(detail["orchestrator_label"], "Gemini 4 Neon · High")
                    asst = [it for it in detail["timeline"]["items"] if it["kind"] == "assistant"][0]
                    self.assertEqual(asst["title"], "gpt-6.2-sol · xhigh")
            finally:
                server.shutdown()
                server.server_close()

    def test_build_exec_command_preserves_sandbox_on_resume(self) -> None:
        cmd = co.build_exec_command(
            codex_bin="codex",
            repo="/tmp/demo",
            sandbox="read-only",
            last_msg_path=Path("/tmp/last.md"),
            effective_thread_id="tid-resume-1",
        )
        self.assertEqual(cmd[:3], ["codex", "exec", "resume"])
        self.assertIn("-c", cmd)
        self.assertIn('sandbox_mode="read-only"', cmd)

    def test_queue_watcher_ignores_earlier_turn_and_enforces_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rollout = Path(td) / "rollout.jsonl"
            events_out = Path(td) / "events.jsonl"
            rollout.write_text(
                json.dumps({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "old-turn"}}) + "\n",
                encoding="utf-8",
            )
            offset = rollout.stat().st_size

            # Simulate earlier turn finishing AFTER offset, then new turn starting and finishing
            def writer() -> None:
                time.sleep(0.08)
                with rollout.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "type": "event_msg",
                                "payload": {
                                    "type": "task_complete",
                                    "turn_id": "old-turn",
                                    "last_agent_message": "STALE OLD RESULT",
                                },
                            }
                        )
                        + "\n"
                    )
                time.sleep(0.08)
                with rollout.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "new-turn"}})
                        + "\n"
                    )
                    fh.write(
                        json.dumps(
                            {
                                "type": "event_msg",
                                "payload": {
                                    "type": "task_complete",
                                    "turn_id": "new-turn",
                                    "last_agent_message": "FRESH NEW RESULT",
                                },
                            }
                        )
                        + "\n"
                    )

            th = threading.Thread(target=writer)
            th.start()
            with events_out.open("w", encoding="utf-8") as efh:
                status, rc, msg, turn_id = co.watch_rollout_for_turn(rollout, offset, efh, max_wait_seconds=4)
            th.join()
            self.assertEqual((status, rc, msg, turn_id), ("completed", 0, "FRESH NEW RESULT", "new-turn"))

            # Verify max_wait_seconds does not overshoot to 5s
            t0 = time.monotonic()
            with events_out.open("w", encoding="utf-8") as efh:
                status2, rc2, _, _ = co.watch_rollout_for_turn(
                    rollout, rollout.stat().st_size, efh, max_wait_seconds=1
                )
            elapsed = time.monotonic() - t0
            self.assertEqual((status2, rc2), ("timeout", 124))
            self.assertLess(elapsed, 2.5)

    def test_run_lock_blocks_concurrent_same_task_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "same-task"
            with co.acquire_run_lock(run_dir, "same-task"):
                with self.assertRaises(SystemExit) as ctx:
                    with co.acquire_run_lock(run_dir, "same-task"):
                        pass
                self.assertIn("already locked", str(ctx.exception))

    def test_unicode_line_separator_and_parallel_call_id_matching(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-u2028"
            run_dir.mkdir()
            # JSON string containing U+2028 (LINE SEPARATOR) + out-of-order parallel tool outputs
            lines = [
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "custom_tool_call", "name": "toolA", "call_id": "c1", "input": "a"},
                    }
                ),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "custom_tool_call", "name": "toolB", "call_id": "c2", "input": "b"},
                    }
                ),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "custom_tool_call_output", "call_id": "c1", "output": "out-for-A"},
                    }
                ),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "custom_tool_call_output", "call_id": "c2", "output": "out-for-B"},
                    }
                ),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"type": "agent_message", "text": "hello\u2028world"},
                    },
                    ensure_ascii=False,
                ),
            ]
            (run_dir / "events_r1.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            tl = dash.parse_round_timeline(run_dir, 1, meta={"round_prompts": {"1": "Inline prompt"}})
            cmds = [it for it in tl["items"] if it["kind"] == "command"]
            msgs = [it for it in tl["items"] if it["kind"] == "assistant"]
            prompts = [it for it in tl["items"] if it["kind"] == "user_prompt"]
            self.assertEqual(len(cmds), 2)
            self.assertEqual(cmds[0]["output"], "out-for-A")
            self.assertEqual(cmds[1]["output"], "out-for-B")
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["text"], "hello\u2028world")
            self.assertEqual(prompts[0]["text"], "Inline prompt")

    def test_delete_prompt_file_and_final_only_read_thread(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pfile = Path(td) / "tmp_prompt.md"
            pfile.write_text("temporary brief", encoding="utf-8")
            txt = co.resolve_prompt(None, str(pfile), delete_prompt_file=True)
            self.assertEqual(txt, "temporary brief")
            self.assertFalse(pfile.exists())

            # Test --final-only collapses mid-turn assistant chatter
            fake_home = Path(td) / "codex_home"
            rollout = fake_home / "sessions" / "2026" / "11" / "27" / "rollout-tid-fo.jsonl"
            rollout.parent.mkdir(parents=True)
            ev = [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
                {
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Do X"}]},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Working on step 1..."}],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Working on step 2..."}],
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "Final answer X"},
                },
            ]
            rollout.write_text("\n".join(json.dumps(x) for x in ev) + "\n", encoding="utf-8")
            orig_home = co.CODEX_HOME
            try:
                co.CODEX_HOME = fake_home
                args = co.build_parser().parse_args(["read-thread", "tid-fo", "--final-only", "--json"])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = co.cmd_read_thread(args)
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertEqual(out["total_messages"], 2)  # 1 user + 1 final assistant
                self.assertEqual(out["messages"][1]["text"], "Final answer X")
            finally:
                co.CODEX_HOME = orig_home

    def test_bind_dashboard_server_port_zero_assigns_real_port(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = dash.bind_dashboard_server("127.0.0.1", 0, Path(td))
            try:
                self.assertGreater(srv.server_address[1], 0)
            finally:
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
