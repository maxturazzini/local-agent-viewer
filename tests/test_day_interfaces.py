"""Day View API, CLI and transcript identity with a synthetic database."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from lav import cli, server
from lav.parsers.jsonl import init_db


class DayInterfaces(unittest.TestCase):
    day = "2026-03-29"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "day.sqlite"
        with redirect_stdout(io.StringIO()):
            conn = init_db(path)
        try:
            conn.executescript("""
                INSERT INTO projects(id,name,first_seen,last_seen)
                VALUES (1,'One','2026','2026'),(2,'Two','2026','2026');
                INSERT INTO interactions(session_id,project_id,timestamp) VALUES
                ('peer',1,'2026-03-28T23:30:00.000Z'),
                ('peer',2,'2026-03-29T14:00:00.000Z');
                INSERT INTO messages(id,session_id,project_id,type,content,timestamp) VALUES
                (11,'peer',1,'user','First prompt','2026-03-28T23:30:00.000Z'),
                (22,'peer',2,'user','Other project','2026-03-29T14:00:00.000Z');
            """)
        finally:
            conn.close()
        for module in (cli, server):
            db_patch = patch.object(module, "UNIFIED_DB_PATH", path)
            db_patch.start()
            self.addCleanup(db_patch.stop)

    def api_request(self, path, role="both"):
        handler = object.__new__(server.APIHandler)
        handler.path = path
        handler.send_json = Mock()
        handler.send_error = Mock()
        with patch.dict(server._runtime_config, role=role):
            handler.do_GET()
        return handler

    def cli_request(self, *args):
        parsed = cli.build_parser().parse_args(["day", self.day, *args])
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            parsed.func(parsed)
        return json.loads(stdout.getvalue())

    def test_api_legacy_and_opt_in_local_day(self):
        path = f"/api/day?date={self.day}"
        legacy = self.api_request(path).send_json.call_args.args[0]
        self.assertNotIn("analysis", legacy)
        self.assertEqual([r["project_id"] for r in legacy["rows"]], [2])

        handler = self.api_request(path + "&analysis=activity&tz=Europe%2FRome&project=One")
        handler.send_error.assert_not_called()
        activity = handler.send_json.call_args.args[0]
        self.assertEqual(set(activity), set(legacy) | {"analysis"})
        self.assertEqual([r["project_id"] for r in activity["rows"]], [1])
        analysis = activity["analysis"]
        self.assertEqual(analysis["tz"], "Europe/Rome")
        self.assertEqual(analysis["metrics"]["human_inputs"], 1)

    def test_api_bad_parameters_and_role_gate(self):
        path = f"/api/day?date={self.day}&analysis=activity"
        for bad in ("tz=No%2FSuch_Zone", "project=Missing", "user=Missing",
                    "host=Missing", "project_id=abc", "project_id=9223372036854775808",
                    "proejct=One"):
            with self.subTest(bad=bad):
                result = self.api_request(path + "&" + bad)
                self.assertEqual(result.send_error.call_args.args[0], 400)
                result.send_json.assert_not_called()
        result = self.api_request("/api/day?date=2026-02-31&analysis=activity")
        self.assertEqual(result.send_error.call_args.args[0], 400)
        result = self.api_request(path, role="agent")
        self.assertEqual(result.send_error.call_args.args[0], 404)

    def test_cli_matches_api_and_rejects_bad_filters(self):
        path = f"/api/day?date={self.day}"
        self.assertEqual(self.cli_request(), self.api_request(path).send_json.call_args.args[0])
        args = ["--analysis", "activity", "--tz", "Europe/Rome", "--host", "unknown"]
        result = self.cli_request(*args)
        api = self.api_request(path + "&analysis=activity&tz=Europe%2FRome&host=unknown")
        self.assertEqual(result, json.loads(json.dumps(api.send_json.call_args.args[0])))
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
            self.cli_request(*args, "--project", "Missing")
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("Unknown project", stderr.getvalue())

    def test_transcript_exposes_message_id_for_exact_project(self):
        payload = self.api_request("/api/interaction/peer?project_id=1").send_json.call_args.args[0]
        self.assertEqual([m["id"] for m in payload["messages"]], [11])
        payload = self.api_request("/api/interaction/peer?project_id=2").send_json.call_args.args[0]
        self.assertEqual([m["id"] for m in payload["messages"]], [22])


class DayEventPull(unittest.TestCase):
    def test_cursor_tracks_lifecycle_events_and_accepts_legacy_exports(self):
        sessions = [
            {"interaction": {"timestamp": "2026-03-29T10:00:00"}},
            {"interaction": {"timestamp": "2026-03-29T11:00:00"},
             "messages": [{"timestamp": "2026-03-29T11:10:00"}],
             "session_events": [{"timestamp": "2026-03-29T12:00:00"}]},
        ]
        response = Mock()
        response.read.return_value = json.dumps({"sessions": sessions}).encode()
        with patch("urllib.request.urlopen", return_value=response), \
                patch.object(server, "get_parse_state", return_value=None), \
                patch.object(server, "set_parse_state") as cursor, \
                patch.object(server, "ingest_remote_sessions", return_value={}), \
                redirect_stdout(io.StringIO()):
            results = server.pull_from_agents(Mock(), [{"name": "test", "url": "http://agent"}])
        self.assertEqual(results["test"]["status"], "ok")
        self.assertEqual(cursor.call_args.args[2], "2026-03-29T12:00:00")


if __name__ == "__main__":
    unittest.main()
