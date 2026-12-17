"""LAV-115: sorting, cost filters and session-wide exclusions."""
import sqlite3
import unittest

from lav.queries import get_interactions_list, _split_interaction_search


class InteractionFilters(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE interactions(
                session_id TEXT, project_id INTEGER, user_id, host_id, timestamp,
                display, summary, project, model, total_tokens, message_count, tools_used,
                cwd, git_branch, parent_session_id, agent_id, PRIMARY KEY(session_id,project_id));
            CREATE TABLE session_sources(session_id, project_id, source, entrypoint, meta_json);
            CREATE TABLE projects(id, name);
            CREATE TABLE users(id, username);
            CREATE TABLE hosts(id, hostname);
            CREATE TABLE interaction_metadata(session_id, project_id, classification, data_sensitivity, summary);
            CREATE TABLE token_usage(session_id, project_id, timestamp, model,
                input_tokens,output_tokens,cache_creation_tokens,cache_creation_1h_tokens,cache_read_tokens);
            CREATE TABLE model_pricing(model, from_date, to_date, input_price_per_mtok,
                output_price_per_mtok, cache_write_price_per_mtok, cache_read_price_per_mtok,
                long_context_threshold, lc_input, lc_output, lc_cache_write, lc_cache_read);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, project_id, timestamp);
            CREATE VIRTUAL TABLE messages_fts USING fts5(content);
            INSERT INTO model_pricing VALUES ('test','2020',NULL,1,1,1,1,NULL,NULL,NULL,NULL,NULL);
            INSERT INTO projects VALUES (1,'A'),(2,'B');
            INSERT INTO users VALUES (1,'Ann'),(2,'Ben');
            INSERT INTO hosts VALUES (1,'First'),(2,'Second');
        """)
        for sid,pid,parent,tokens,display in [
            ('root',1,None,100000,'Zeta'), ('sub',2,'root',200000,'Child'),
            ('nested',2,'sub',900000,'Grandchild'), ('peer',1,None,700000,'Beta'),
            ('peer',2,None,1200000,'Alpha'), ('free',1,None,0,'Delta'),
            ('penny',2,None,5000,'Gamma'), ('orphan',1,'missing',4000,'Omega')
        ]:
            self.db.execute("""INSERT INTO interactions
                (session_id, project_id, user_id, host_id, timestamp, display, project,
                 total_tokens, message_count, parent_session_id)
                VALUES(?,?,?,?, '2026-02-01',?,?,?,1,?)""",
                (sid,pid,pid,pid,display,'AB'[pid-1],tokens,parent))
            if tokens:
                self.db.execute("""INSERT INTO token_usage VALUES
                    (?,?,'2026-02-01','test',?,0,0,0,0)""",(sid,pid,tokens))
        for sid,pid,msg in [('root',1,'workshop'), ('nested',2,'Codex only'),
                            ('peer',1,'workshop'), ('peer',1,'codex'), ('peer',2,'workshop'),
                            ('free',1,'workshop and unrelated'), ('orphan',1,'red fox')]:
            mid=self.db.execute("INSERT INTO messages(session_id,project_id) VALUES(?,?)",(sid,pid)).lastrowid
            self.db.execute("INSERT INTO messages_fts(rowid,content) VALUES(?,?)",(mid,msg))

    def query(self, **params):
        return get_interactions_list(self.db, **params)

    def keys(self, **params):
        return [(r['session_id'], r['project_id']) for r in self.query(**params)['interactions']]

    def test_inclusive_displayed_cents_and_rollup(self):
        self.assertEqual(self.query(cost_bounds=True)['cost_max_usd'],1.2)
        self.assertEqual(self.keys(cost_min=1.2,cost_max='1.20'),[('peer',2),('root',1)])
        self.assertEqual(self.keys(grouped=False,cost_min=1.2),[('peer',2)])
        self.assertEqual(self.keys(cost_max=0),[('free',1),('orphan',1)])
        self.assertEqual(self.keys(cost_min='.01',cost_max='.01'),[('penny',2)])
        self.assertEqual(self.keys(cost_min=.71,project_id=1),[('root',1)])
        self.assertEqual(self.query(cost_min=2)['total'],0)
        self.assertEqual(self.query(cost_bounds=True,project_id=3)['cost_max_usd'],0)
        root=self.query(sort='cost',limit=1,offset=1)['interactions'][0]
        self.assertEqual((root['session_id'],root['cost_usd'],root['derived_count'],root['total_tokens']),
                         ('root',1.2,2,1200000))

    def test_all_columns_global_stable_order(self):
        for grouped in (False,True):
            for sort in ('cost','tokens','messages','timestamp','source','summary',
                         'class','sens','project','host','user','session'):
                for direction in ('asc','desc'):
                    opts=dict(grouped=grouped,sort=sort,direction=direction,cost_min=.01)
                    expected=self.keys(**opts)
                    pages=[k for i in range(0,len(expected),2) for k in self.keys(**opts,limit=2,offset=i)]
                    self.assertEqual(pages,expected)
                    self.assertEqual(len(set(pages)),len(expected))
        self.assertEqual(self.keys(sort='summary',direction='asc')[0],('peer',2))
        self.assertEqual(self.keys(sort='cost',direction='asc')[0],('free',1))
        self.assertEqual(self.keys(sort='tokens',limit=2),[('peer',2),('root',1)])

    def test_exclude_whole_session_and_nested_descendants(self):
        self.assertEqual(self.keys(search='codex'),[('peer',1),('root',1)])
        self.assertEqual(self.keys(search='workshop -CODEX'),[('free',1),('peer',2)])
        self.assertEqual(self.keys(search='-codex -unrelated -"red fox"'),[('peer',2),('penny',2)])
        self.assertEqual(self.keys(search='workshop -codex',grouped=False),
                         [('free',1),('peer',2),('root',1)])
        data=self.query(search='-codex',cost_min=.1,sort='cost',limit=1)
        self.assertEqual((data['total'],data['interactions'][0]['project_id']),(1,2))
        self.assertEqual(_split_interaction_search('"foo -bar" -codex'),('"foo -bar"','"codex"'))
        self.assertEqual(_split_interaction_search('alpha-beta'),('alpha-beta',''))

    def test_input_validation(self):
        for opts in (dict(cost_min=-1),dict(cost_max='nan'),dict(cost_min='0.001'),
                     dict(cost_min=3,cost_max=2),dict(sort='timestamp;'),dict(direction='random')):
            with self.assertRaises(ValueError):
                self.query(**opts)
