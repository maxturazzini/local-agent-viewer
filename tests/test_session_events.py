import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lav import backfill
from lav.parsers.jsonl import (
    _normalize_since,
    codex_message_uuid,
    ingest_remote_sessions,
    init_db,
    parse_codex_sessions,
    parse_cowork_sessions,
    parse_project,
)
from lav.queries import export_session_keys, export_sessions, session_manifest
from lav.reconcile import _compare_session


DATE = "2026-12-19"


def ts(second):
    return f"{DATE}T10:00:{second:02d}.000Z"


def write_rows(path, rows, mode="w"):
    with path.open(mode) as transcript:
        for row in rows:
            transcript.write(json.dumps(row) + "\n")


def claude(kind, second, uuid, content=None, **extra):
    row = {"type": kind, "timestamp": ts(second), "sessionId": "cc-session", "uuid": uuid}
    if content is not None:
        row["message"] = {"role": kind, "content": content}
    row.update(extra)
    return row


def codex(kind, second, **payload):
    return {"type": kind, "timestamp": ts(second), "payload": payload}


class SessionEventsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.agent_path = self.root / "agent.sqlite"
        self.agent = init_db(self.agent_path)
        self.addCleanup(self.agent.close)

    def event_rows(self):
        return self.agent.execute("""
            SELECT event_type, event_key, turn_id, message_uuid, duration_ms
            FROM session_events ORDER BY timestamp, event_type
        """).fetchall()

    def test_claude_text_chunks_tool_results_wait_interruption_and_duration(self):
        project = self.root / "demo"
        project.mkdir()
        transcript = project / "cc-session.jsonl"
        write_rows(transcript, [
            claude("user", 0, "wrapped", "<system-reminder>metadata</system-reminder>"),
            claude("user", 1, "human", "Private prompt"),
            claude("assistant", 2, "question", message={
                "role": "assistant", "id": "msg_question", "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "name": "AskUserQuestion", "id": "call_q",
                             "input": {"question": "Private question"}}],
            }),
            claude("user", 4, "tool-result", [
                {"type": "tool_result", "tool_use_id": "call_q", "content": "Private answer"},
            ]),
            claude("assistant", 5, "thinking", message={
                "role": "assistant", "id": "msg_final", "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": "Private reasoning"}],
            }),
            claude("assistant", 6, "final", message={
                "role": "assistant", "id": "msg_final", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Private response"}],
            }),
            claude("system", 7, "duration", subtype="turn_duration", durationMs=6000),
            claude("user", 9, "next", "Another prompt"),
            claude("user", 10, "interrupt", "[Request interrupted by user]", interruptedByCancel=True),
            claude("system", 11, "abort-duration", subtype="turn_duration", durationMs=2000),
        ])
        for _ in range(2):
            parse_project(project, self.agent, since=_normalize_since(DATE))

        self.assertEqual(self.event_rows(), [
            ("human", "human:human", "human", "human", None),
            ("turn_start", "turn_start:human", "human", "human", None),
            ("wait_start", "wait_start:call_q", "human", "question", None),
            ("wait_end", "wait_end:call_q", "human", "tool-result", None),
            ("response", "response:msg_final", "human", "final", None),
            ("turn_complete", "turn_complete:human", "human", None, 6000),
            ("human", "human:next", "next", "next", None),
            ("turn_start", "turn_start:next", "next", "next", None),
            ("abort", "abort:next", "next", "interrupt", None),
        ])
        self.assertNotIn("Private", repr(self.agent.execute("SELECT * FROM session_events").fetchall()))

    def test_internal_claude_messages_keep_negative_evidence(self):
        project = self.root / "internal"
        project.mkdir()
        write_rows(project / "cc-session.jsonl", [
            claude("user", 1, "hidden", "text", isVisibleInTranscriptOnly=True),
            claude("user", 2, "internal", "text", sourceToolAssistantUUID="x"),
        ])
        parse_project(project, self.agent)
        self.assertEqual([row[0] for row in self.event_rows()], ["context", "context"])

    def test_codex_event_only_late_completion_and_peer_round_trip(self):
        directory = self.root / "codex"
        directory.mkdir()
        rollout = directory / "rollout-synthetic.jsonl"
        final = codex("response_item", 8, type="message", role="assistant", phase="final_answer",
                      content=[{"type": "output_text", "text": "Final answer"}])
        user = codex("response_item", 2, type="message", role="user",
                     content=[{"type": "input_text", "text": "User prompt"}])
        write_rows(rollout, [
            codex("session_meta", 0, id="01900000-0000-7000-9000-000000000001",
                  cwd=str(self.root / "demo"), originator="codex_cli_rs"),
            codex("event_msg", 1, type="task_started", turn_id="turn-1"),
            codex("turn_context", 1, turn_id="turn-1"),
            user,
            codex("event_msg", 2, type="user_message", message="User prompt"),
            codex("response_item", 3, type="message", role="user",
                  content=[{"type": "input_text", "text": "<environment_context>Injected context</environment_context>"}]),
            codex("response_item", 4, type="message", role="assistant", phase="commentary",
                  content=[{"type": "output_text", "text": "Progress"}]),
            codex("response_item", 5, type="function_call", name="request_user_input", call_id="c1"),
            codex("response_item", 6, type="function_call_output", call_id="c1", output="Answer"),
            codex("response_item", 7, type="function_call", name="request_user_input_async", call_id="c2"),
            codex("response_item", 7, type="function_call_output", call_id="c2", output='{"accepted":true}'),
            final,
            # Move the project watermark ahead of an append with an earlier event timestamp.
            codex("event_msg", 10, type="thread_settings_applied"),
        ])
        with patch("lav.parsers.jsonl.load_codex_thread_titles", return_value={}):
            parse_codex_sessions(self.agent, codex_sessions_dirs=[directory])
            write_rows(rollout, [
                codex("event_msg", 9, type="task_complete", turn_id="turn-1", duration_ms=8000),
            ], "a")
            parse_codex_sessions(self.agent, codex_sessions_dirs=[directory])
            parse_codex_sessions(self.agent, codex_sessions_dirs=[directory])

        self.assertEqual(self.event_rows(), [
            ("turn_start", "turn_start:turn-1", "turn-1", None, None),
            ("human", "human:turn-1:" + ts(2), "turn-1",
             codex_message_uuid(ts(2), user["payload"]), None),
            ("wait_start", "wait_start:c1", "turn-1", None, None),
            ("wait_end", "wait_end:c1", "turn-1", None, None),
            ("response", "response:" + codex_message_uuid(ts(8), final["payload"]), "turn-1",
             codex_message_uuid(ts(8), final["payload"]), None),
            ("turn_complete", "turn_complete:turn-1", "turn-1", None, 8000),
        ])

        manifest = session_manifest(self.agent, since=ts(8), until=ts(9))
        self.assertEqual(len(manifest), 1)
        self.assertEqual(manifest[0]["last_activity"], ts(9))
        self.assertEqual(manifest[0]["tables"]["session_events"], {"count": 6, "max_ts": ts(9)})
        exported = export_sessions(self.agent, ts(8))
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["messages"], [])
        self.assertEqual([x["event_type"] for x in exported[0]["session_events"]], ["turn_complete"])

        collector = init_db(self.root / "collector.sqlite")
        self.addCleanup(collector.close)
        host = {"hostname": "agent-box"}
        user_info = {"username": "agent-user"}
        self.assertEqual(ingest_remote_sessions(collector, exported, host, user_info)["session_events"], 1)
        self.assertEqual(ingest_remote_sessions(collector, exported, host, user_info)["session_events"], 0)
        first = session_manifest(collector)[0]
        self.assertTrue(_compare_session(manifest[0], first, ts(9))["lost"])
        whole = export_session_keys(self.agent, [(first["session_id"], first["project_name"])])
        self.assertEqual(ingest_remote_sessions(collector, whole, host, user_info)["session_events"], 5)
        self.assertFalse(_compare_session(manifest[0], session_manifest(collector)[0], ts(9))["differs"])
        legacy = dict(whole[0])
        del legacy["session_events"]
        self.assertEqual(ingest_remote_sessions(collector, [legacy], host, user_info)["session_events"], 0)
        legacy_manifest = dict(manifest[0], tables={k: v for k, v in manifest[0]["tables"].items()
                                                   if k != "session_events"})
        del legacy_manifest["session_events_supported"]
        self.assertFalse(_compare_session(legacy_manifest, session_manifest(collector)[0], ts(9))["differs"])

        collector.execute("ATTACH DATABASE ? AS src", (str(self.agent_path),))
        self.assertEqual(backfill.select_active_sessions(collector, ts(8)),
                         [(manifest[0]["session_id"], whole[0]["interaction"]["project_id"])])
        self.assertEqual(backfill.advance_cursor(collector, "agent", ts(8)), ts(9))

    def test_codex_recovers_human_from_clean_older_rollout(self):
        directory = self.root / "older"
        directory.mkdir()
        user = codex("response_item", 3, type="message", role="user",
                     content=[{"type": "input_text", "text": "Actual prompt"}])
        write_rows(directory / "rollout-older.jsonl", [
            codex("session_meta", 0, id="01900000-0000-7000-9000-000000000002",
                  cwd=str(self.root / "demo"), originator="codex_cli_rs"),
            codex("event_msg", 1, type="task_started", turn_id="older-turn"),
            codex("response_item", 2, type="message", role="user",
                  content=[{"text": "<realtime_delegation>Internal task</realtime_delegation>"}]),
            user,
            codex("event_msg", 4, type="turn_aborted", turn_id="older-turn", duration_ms=3000),
        ])
        with patch("lav.parsers.jsonl.load_codex_thread_titles", return_value={}):
            parse_codex_sessions(self.agent, codex_sessions_dirs=[directory])
        self.assertEqual(self.event_rows(), [
            ("turn_start", "turn_start:older-turn", "older-turn", None, None),
            ("human", "human:older-turn:" + ts(3), "older-turn",
             codex_message_uuid(ts(3), user["payload"]), None),
            ("abort", "abort:older-turn", "older-turn", None, 3000),
        ])

    def test_cowork_matches_explicit_completion_and_permission_in_merged_audit(self):
        folder = self.root / "local_shell"
        folder.mkdir()
        audit = folder / "audit.jsonl"

        def row(kind, second, uuid, sid="inner", **fields):
            return {"type": kind, "_audit_timestamp": ts(second), "uuid": uuid,
                    "session_id": sid, **fields}

        prompt = {"role": "user", "content": "Human prompt"}
        write_rows(audit, [
            row("user", 1, "prompt", sid="shell", message=prompt),
            row("user", 2, "prompt", message=prompt, isReplay=True),
            row("system", 3, "ask", subtype="permission_request", tool_name="Bash"),
            row("system", 4, "auto", subtype="permission_auto_approved", tool_name="Read"),
            row("system", 5, "a1", subtype="permission_request", tool_name="Edit"),
            row("system", 6, "a2", subtype="permission_request", tool_name="Edit"),
            row("system", 7, "r1", subtype="permission_response", tool_name="Edit",
                decision="once", granted=True),
            row("system", 8, "r2", subtype="permission_response", tool_name="Edit",
                decision="once", granted=True),
        ])
        parse_cowork_sessions(self.agent, cowork_sessions_dirs=[self.root])
        self.assertEqual(self.event_rows(), [])
        write_rows(audit, [
            row("system", 9, "ask", subtype="permission_response", tool_name="Bash",
                decision="deny", granted=False),
            row("result", 10, "run-1", subtype="success", is_error=False, duration_ms=9000),
            row("result", 10, "run-1", subtype="success", is_error=False, duration_ms=9000),
            row("result", 12, "run-2", subtype="success", is_error=False, duration_ms=1000),
            row("result", 13, "failure", subtype="error_during_execution", is_error=True,
                duration_ms=1000),
        ], "a")
        for _ in range(2):
            parse_cowork_sessions(self.agent, cowork_sessions_dirs=[self.root])

        self.assertEqual(self.event_rows(), [
            ("human", "human:prompt", "prompt", "prompt", None),
            ("wait_start", "wait_start:ask", "prompt", None, None),
            ("wait_end", "wait_end:ask", "prompt", None, None),
            ("turn_complete", "turn_complete:run-1", "prompt", None, 9000),
            ("turn_complete", "turn_complete:run-2", None, None, 1000),
        ])
        self.assertEqual(self.agent.execute("SELECT DISTINCT session_id FROM session_events").fetchall(),
                         [("cowork:shell",)])

    def test_bounded_reparse_sees_context_without_writing_older_events(self):
        project = self.root / "bounded"
        project.mkdir()
        transcript = project / "cc-session.jsonl"
        write_rows(transcript, [
            claude("user", 1, "human", "Prompt before the boundary"),
            claude("assistant", 3, "final", message={
                "id": "msg_final", "stop_reason": "end_turn",
                "role": "assistant", "content": [{"type": "text", "text": "Response"}],
            }),
            claude("system", 4, "duration", subtype="turn_duration", durationMs=3000),
        ])
        bound = _normalize_since(ts(3))
        os.utime(transcript, (bound[2] + 1, bound[2] + 1))
        parse_project(project, self.agent, since=bound)
        self.assertEqual(self.event_rows(), [
            ("response", "response:msg_final", "human", "final", None),
            ("turn_complete", "turn_complete:human", "human", None, 3000),
        ])


if __name__ == "__main__":
    unittest.main()
