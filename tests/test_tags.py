"""LAV-113. Run with python -m unittest tests.test_tags on a synthetic in-memory DB."""
import json
import sqlite3
import unittest

from lav.queries import explore_tags


class TagsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE interactions(session_id, project_id, user_id, host_id,
                                      project, timestamp, parent_session_id, display);
            CREATE TABLE interaction_metadata(session_id, project_id, classification,
                                               data_sensitivity, topics, clients, people, process);
            CREATE TABLE session_sources(session_id, project_id, source, entrypoint, meta_json);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, project_id, timestamp);
            CREATE VIRTUAL TABLE messages_fts USING fts5(content);
            INSERT INTO interactions VALUES
                ('same',1,1,1,'A','2026-03-10T12:00:00.000Z',NULL,''),
                ('same',2,1,2,'B','2026-03-10T12:00:00.000Z',NULL,''),
                ('child',1,1,1,'A','2026-03-10T13:00:00.000Z','same',''),
                ('unknown',1,2,1,'A','2026-03-10T14:00:00.000Z',NULL,'');
            INSERT INTO session_sources VALUES
                ('same',1,'codex_cli','',''),('same',2,'claude_code','cli',''),
                ('child',1,'claude_code','sdk-cli','');
            INSERT INTO messages VALUES (1,'same',2,'2026-03-15T12:00:00.000Z');
            INSERT INTO messages_fts VALUES ('needle');
            INSERT INTO interaction_metadata VALUES
                ('same',2,'learning','internal','["beta"]','[]','[]','Course'),
                ('child',1,'learning','internal','["beta"]','[]','[]','Course');
        """)
        topics = [' beta ', 'beta'] + [f'topic-{i:03d}' for i in range(120)]
        self.db.execute("""INSERT INTO interaction_metadata VALUES
            ('same',1,'support','public',?,'broken','[null, 1, ""]',' Escalation ')""",
                        [json.dumps(topics)])

    def test_counts_and_navigation(self):
        data = explore_tags(self.db, size=10)
        self.assertEqual((data['total'], data['classified']), (4, 3))
        self.assertEqual(data['topics']['total'], 121)
        self.assertEqual(data['topics']['items'][0], {'name': 'beta', 'count': 3})
        self.assertEqual(data['clients']['total'] + data['people']['total'], 0)
        self.assertEqual(data['processes']['total'], 2)
        last = explore_tags(self.db, size=10, pages={'topics': 13})
        self.assertEqual(last['topics']['items'][0]['name'], 'topic-119')
        search = explore_tags(self.db, label_search='TOPIC-119')
        self.assertEqual(search['topics']['matched'], 1)
        self.assertEqual(search['topics']['total'], 121)
        self.assertEqual(search['classified'], 3)
        with self.assertRaises(ValueError):
            explore_tags(self.db, pages={'topics': 0})

    def test_scope_and_keys(self):
        data = explore_tags(self.db, project_id=1, host_id=1, user_id=1, client='codex_cli',
                            scope='roots', origin='interactive')
        self.assertEqual(data['total'], 1)
        self.assertEqual(explore_tags(self.db, origin='automated')['total'], 1)
        details = explore_tags(self.db, field='topics', label='beta', scope='roots')
        self.assertEqual({x['project_id'] for x in details['items']}, {1, 2})
        self.assertEqual(explore_tags(self.db, field='processes', label='Course')['matched'], 2)
        self.assertEqual(explore_tags(self.db, search='needle')['total'], 1)

    def test_dates(self):
        dates = dict(start='2026-03-14', end='2026-03-16')
        self.assertEqual(explore_tags(self.db, **dates)['total'], 0)
        self.assertEqual(explore_tags(self.db, period='active', **dates)['total'], 1)
        self.assertEqual(explore_tags(self.db, period='active', end='2026-03-12')['total'], 3)
        with self.assertRaises(ValueError):
            explore_tags(self.db, start='2026-03-19', end='2026-03-14')
