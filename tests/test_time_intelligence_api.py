"""LAV-118. Exercise the period API offline against a synthetic SQLite database."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from lav import server, time_intelligence
from lav.parsers.jsonl import init_db


class TimeIntelligenceAPI(unittest.TestCase):
    day = "start=2026-03-29&end=2026-03-29"
    local = day + "&tz=Europe%2FRome"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "period.sqlite"
        self.enterContext(patch.object(server, "UNIFIED_DB_PATH", self.path))
        with closing(init_db(self.path)) as db:
            db.executescript("""
                INSERT INTO projects(id,name,first_seen,last_seen) VALUES
                    (1,'One','2026','2026'),(2,'Two','2026','2026');
                INSERT INTO users(id,username,first_seen,last_seen)
                    VALUES (2,'private-user','2026','2026');
                INSERT INTO hosts(id,hostname,first_seen,last_seen)
                    VALUES (3,'private-host','2026','2026');
                INSERT INTO interactions(session_id,project_id,user_id,host_id,timestamp,summary) VALUES
                    ('private-a',1,2,3,'2026-03-28T23:30:00.000Z','private-title'),
                    ('private-b',2,2,1,'2026-03-29T16:00:00.000Z',NULL),
                    ('private-c',2,1,3,'2026-03-29T18:00:00.000Z',NULL),
                    ('private-d',1,2,3,'2026-03-29T09:00:00.000Z',NULL);
                INSERT INTO session_sources(session_id,project_id,source) VALUES
                    ('private-a',1,'claude_code'),('private-b',2,'codex_cli'),
                    ('private-c',2,'claude_code'),('private-d',1,'claude_code');
                INSERT INTO messages(session_id,project_id,user_id,host_id,type,content,timestamp) VALUES
                    ('private-a',1,2,3,'user','private-prompt','2026-03-28T23:30:00.000Z'),
                    ('private-a',1,2,3,'assistant','private-answer','2026-03-28T23:31:00.000Z'),
                    ('private-a',1,2,3,'user','private-more','2026-03-29T08:40:00.000Z'),
                    ('private-a',1,2,3,'assistant','private-answer','2026-03-29T08:42:00.000Z'),
                    ('private-b',2,2,1,'user','private-prompt','2026-03-29T16:00:00.000Z'),
                    ('private-b',2,2,1,'assistant','private-answer','2026-03-29T16:03:00.000Z'),
                    ('private-c',2,1,3,'user','private-prompt','2026-03-29T18:00:00.000Z'),
                    ('private-c',2,1,3,'assistant','private-answer','2026-03-29T18:04:00.000Z');
                INSERT INTO model_pricing(model,input_price_per_mtok,output_price_per_mtok,from_date)
                    VALUES ('synthetic',2,4,'2026-01-01');
                INSERT INTO token_usage
                    (session_id,project_id,user_id,host_id,model,input_tokens,timestamp)
                VALUES ('private-d',1,2,3,'synthetic',500000,'2026-03-30T22:00:00.000Z');
            """)

    def request(self, query="", *, role="both", status=200):
        handler = object.__new__(server.APIHandler)
        handler.path = "/api/time-intelligence?" + query
        handler.send_json = Mock()
        handler.send_error = Mock()
        with patch.dict(server._runtime_config, role=role):
            handler.do_GET()
        if status != 200:
            handler.send_json.assert_not_called()
            handler.send_error.assert_called_once()
            self.assertEqual(handler.send_error.call_args.args[0], status)
            return
        handler.send_error.assert_not_called()
        handler.send_json.assert_called_once()
        encoded = json.dumps(handler.send_json.call_args.args[0], allow_nan=False)
        self.assertNotIn("private-", encoded)
        self.assertNotRegex(encoded, r'"(?:session_id|message_id|turn_id|user_id|host_id|content)"\s*:')
        return json.loads(encoded)

    def test_aggregate_contract_and_variants(self):
        response = self.request(self.local, role="collector")
        self.assertEqual(response["tz"], "Europe/Rome")
        current = response["current"]
        metrics = {
            "human_inputs", "autonomy_work_sec", "autonomy_inputs", "autonomy_sec",
            "agent_work_sec", "agent_wallclock_sec", "parallelism", "session_switches",
            "project_switches", "agent_waiting_for_user_sec", "wait_episodes", "parallel_execution_sec",
        }
        for item in (current, response["previous"], *current["daily"]):
            self.assertLessEqual(metrics, item["metrics"].keys())
            self.assertEqual(set(item["coverage"]), {"recorded", "estimated", "unknown"})
        levels = current["concurrency"]
        self.assertEqual([row["level"] for row in levels], ["0", "1", "2", "3", "4+"])
        for row in levels:
            self.assertEqual(set(row), {
                "level", "seconds", "inputs", "session_switches", "project_switches",
            })
        self.assertEqual(sum(row["seconds"] for row in levels), 23 * 3600)
        distributions = current["distributions"]
        self.assertEqual(set(distributions), {"work", "lead", "reply", "return", "cycle"})
        for metric, variants in distributions.items():
            with self.subTest(metric=metric):
                self.assertEqual(set(variants), {"all", "recorded", "bounded", "recorded_bounded"})
                candidates = {v["count"] + v["excluded"] for v in variants.values()}
                # Four human starts, each with a visible answer, all estimated.
                self.assertEqual(candidates, {4})
                self.assertEqual(variants["recorded"]["count"], 0)
                for variant in variants.values():
                    self.assertEqual(set(variant), {
                        "count", "excluded", "p50_sec", "p90_sec", "total_sec",
                        "top10_share", "over24_count", "over24_share", "bands",
                    })
                    self.assertEqual(len(variant["bands"]), 8)
                    for band in variant["bands"]:
                        self.assertEqual(set(band), {
                            "label", "count", "seconds", "count_share", "time_share",
                        })

    def test_comparison_uses_adjacent_local_dates(self):
        utc = self.request(self.day)
        self.assertEqual(utc["tz"], "UTC")
        self.assertEqual(utc["current"]["metrics"]["agent_work_sec"], 540)
        self.assertEqual(utc["previous"]["metrics"]["agent_work_sec"], 60)
        local = self.request(self.local)
        self.assertEqual(local["current"]["metrics"]["agent_work_sec"], 600)
        previous = local["previous"]
        self.assertEqual((previous["start"], previous["end"]), ("2026-03-28", "2026-03-28"))
        self.assertEqual(previous["metrics"]["agent_work_sec"], 0)
        self.assertIsNone(previous["metrics"]["parallelism"])

    def test_silent_day_is_independent_of_comparison_window_and_token_rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                INSERT INTO projects(id,name,first_seen,last_seen) VALUES (3,'Gap','2026','2026');
                INSERT INTO interactions(session_id,project_id,timestamp)
                    VALUES ('private-gap',3,'2026-03-26T10:00:00.000Z');
                INSERT INTO messages(session_id,project_id,type,content,timestamp) VALUES
                    ('private-gap',3,'user','private-prompt','2026-03-26T10:00:00.000Z'),
                    ('private-gap',3,'assistant','private-answer','2026-03-29T10:00:00.000Z');
            """)
            for usage in (False, True):
                if usage:
                    db.executescript("""
                        INSERT INTO token_usage(session_id,project_id,model,input_tokens,timestamp)
                            VALUES ('private-gap',3,'synthetic',1,'2026-03-28T10:10:00.000Z');
                    """)
                # The launch is outside both periods, in the comparison, or in the current period.
                for start, end in (("28", "28"), ("27", "28"), ("26", "29")):
                    with self.subTest(usage=usage, start=start, end=end):
                        query = f"project=Gap&start=2026-03-{start}&end=2026-03-{end}"
                        daily = self.request(query)["current"]["daily"]
                        day = next(row for row in daily if row["date"] == "2026-03-28")
                        self.assertEqual(day["metrics"]["agent_work_sec"], 0)

    def test_names_ids_and_dashboard_source_filter(self):
        for name, ids, seconds in (
            ("project=One", "project_id=1", 180),
            ("user=private-user", "user_id=2", 360),
            ("host=private-host", "host_id=3", 420),
        ):
            with self.subTest(name=name):
                by_name = self.request(self.local + "&" + name)
                self.assertEqual(by_name, self.request(self.local + "&" + ids))
                self.assertEqual(by_name["current"]["metrics"]["agent_work_sec"], seconds)
        query = self.local + "&client=codex_cli"
        self.assertEqual(self.request(query)["current"]["metrics"]["human_inputs"], 1)
        self.assertEqual(self.request(query + "&project=One")["current"]["metrics"]["human_inputs"], 0)

    def test_open_bounds_include_cost_only_session_at_local_midnight(self):
        for query, dates in (
            ("", ["2026-03-29", "2026-03-30", "2026-03-31"]),
            ("start=2026-03-30", ["2026-03-30", "2026-03-31"]),
            ("end=2026-03-30", ["2026-03-29", "2026-03-30"]),
        ):
            with self.subTest(query=query):
                response = self.request("tz=Europe%2FRome&" + query)
                self.assertIsNone(response["previous"])
                current = response["current"]
                self.assertEqual((current["start"], current["end"]), (dates[0], dates[-1]))
                self.assertEqual([row["date"] for row in current["daily"]], dates)
                self.assertEqual(current["costs"]["calls"], int("2026-03-31" in dates))
        query = "start=2026-03-31&end=2026-03-31&tz=Europe%2FRome"
        current = self.request(query)["current"]
        self.assertEqual(current["metrics"]["human_inputs"], 0)
        amounts = dict(parent_usd=1, child_usd=None, total_usd=1, priced_calls=1, calls=1)
        project = dict(amounts, project="One", project_id=1)
        self.assertEqual(current["costs"], dict(amounts, projects=[project]))
        self.assertEqual(self.request(query + "&client=codex_cli")["current"]["costs"]["calls"], 0)

    def test_all_time_bounds_exclude_other_sessions_and_their_costs(self):
        response = self.request("client=codex_cli")
        self.assertIsNone(response["previous"])
        current = response["current"]
        self.assertEqual((current["start"], current["end"]), ("2026-03-29", "2026-03-29"))
        self.assertEqual([row["date"] for row in current["daily"]], ["2026-03-29"])
        self.assertEqual(current["metrics"]["agent_work_sec"], 180)
        self.assertEqual(current["costs"]["projects"], [])
        self.assertNotIn("One", json.dumps(response))

    def test_single_read_snapshot_and_one_reconstruction_per_session(self):
        conn = server.get_read_connection(read_only_file=True)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
        reads = []

        def trace(sql):
            if sql.strip().upper().startswith("SELECT"):
                reads.append(conn.in_transaction)

        conn.set_trace_callback(trace)
        with patch.object(server, "get_read_connection", return_value=conn) as connect, \
                patch.object(time_intelligence, "_turns", wraps=time_intelligence._turns) as turns:
            self.request(self.day + "&user=private-user")
        connect.assert_called_once_with(read_only_file=True)
        self.assertTrue(reads and all(reads))
        # A spans the previous and current periods. Its four messages enter the engine once.
        sizes = sorted(len(call.args[0]) for call in turns.call_args_list if call.args[0])
        self.assertEqual(sizes, [2, 4])

    def test_invalid_queries_and_agent_role(self):
        for query in (
            "start=2026-02-29", "end=2026-3-29", "start=2026-03-29&end=2026-03-28",
            "tz=No%2FSuch_Zone", "project=Missing", "user=Missing", "host=Missing",
            "project_id=abc", "user_id=-1", "host_id=9223372036854775808", "client=Missing",
            "project_id=7", "user_id=7", "host_id=7", "start=", "client=%20", "project=",
            "host=unknown&host_id=3", "project=One&project_id=1", "user=unknown&user_id=2",
            "proejct=One", "analysis=activity", "date=2026-03-29", "tz=UTC&tz=UTC",
            "start=2026-03-28&start=2026-03-29", "project=One&project=Two",
        ):
            with self.subTest(query=query):
                self.request(query, status=400)
        with patch.object(server, "get_read_connection") as connect:
            self.request(self.local, role="agent", status=404)
            connect.assert_not_called()
