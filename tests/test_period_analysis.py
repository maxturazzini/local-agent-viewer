"""LAV-118. Synthetic lifecycle, transcript and usage rows only."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from lav.parsers.jsonl import init_db
from lav.period_analysis import get_period_analysis
from lav.time_intelligence import get_activity_day


DAY = '2026-12-18'
NEXT = '2026-12-19'


def stamp(seconds):
    dt = datetime(2026, 12, 18, tzinfo=UTC) + timedelta(seconds=seconds)
    return dt.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class PeriodAnalysis(unittest.TestCase):
    def setUp(self):
        self.db = init_db(Path(':memory:'))
        self.addCleanup(self.db.close)
        self.db.executescript("""
            INSERT INTO projects(id,name,first_seen,last_seen) VALUES
                (1,'One','2026','2026'),(2,'Two','2026','2026'),(3,'Three','2026','2026');
            INSERT INTO model_pricing(model,input_price_per_mtok,output_price_per_mtok,from_date)
                VALUES ('unit',1,1,'2026-01-01'),('free',0,0,'2026-01-01');
        """)

    def session(self, sid, project=1, *, parent=None, user=1, automated=False):
        key = sid, project
        self.db.execute("""INSERT INTO interactions
            (session_id,project_id,user_id,timestamp,parent_session_id) VALUES(?,?,?,?,?)""",
                        (*key, user, stamp(0), parent))
        if automated:
            self.db.execute("""INSERT INTO session_sources(session_id,project_id,source,entrypoint)
                               VALUES(?,?,'claude_code','sdk-cli')""", key)
        return key

    def event(self, key, t, kind, turn):
        self.db.execute("""INSERT INTO session_events
            (session_id,project_id,user_id,host_id,timestamp,event_type,event_key,turn_id)
            VALUES(?,?,1,1,?,?,?,?)""", (*key, stamp(t), kind, f'{kind}:{turn}', str(turn)))

    def turn(self, key, start, end=None, *, human=True, stop='response', wait=None):
        self.event(key, start, 'human' if human else 'turn_start', start)
        if wait:
            self.event(key, wait[0], 'wait_start', start)
            self.event(key, wait[1], 'wait_end', start)
        if end is not None:
            self.event(key, end, stop, start)

    def message(self, key, t, role):
        self.db.execute("""INSERT INTO messages(session_id,project_id,type,content,timestamp)
                           VALUES(?,?,?,'Visible text',?)""", (*key, role, stamp(t)))

    def usage(self, key, t, model='unit'):
        self.db.execute("""INSERT INTO token_usage(session_id,project_id,timestamp,model,input_tokens)
                           VALUES(?,?,?,?,1000000)""", (*key, stamp(t), model))

    def current(self, start=DAY, end=DAY, **filters):
        return get_period_analysis(self.db, start, end, **filters)['current']

    def test_midnight_wait_and_launch_cohort(self):
        midnight = 23 * 3600  # Rome in December
        self.turn(self.session('A'), midnight - 300, midnight + 300,
                  wait=(midnight - 120, midnight + 60))
        period = self.current(end=NEXT, tz='Europe/Rome')
        before, after = period['daily']
        self.assertEqual([x['metrics']['agent_work_sec'] for x in period['daily']], [180, 240])
        self.assertEqual([x['metrics']['agent_waiting_for_user_sec'] for x in period['daily']], [120, 60])
        self.assertEqual((before['coverage']['recorded'], after['coverage']['recorded']), (1, 0))
        self.assertEqual(before['metrics']['autonomy_sec'], 210)
        self.assertIsNone(after['metrics']['autonomy_sec'])
        m = period['metrics']
        self.assertEqual((m['agent_work_sec'], m['wait_episodes'], m['agent_waiting_for_user_sec']),
                         (420, 1, 180))
        self.assertEqual((m['autonomy_inputs'], m['autonomy_work_sec'], m['autonomy_sec']), (2, 420, 210))
        self.assertEqual(period['distributions']['work']['recorded']['count'], 1)
        self.assertEqual(period['distributions']['lead']['all']['p50_sec'], 600)
        self.assertEqual(self.current(tz='Europe/Rome')['metrics']['autonomy_sec'], 210)
        # A wait spanning the comparison boundary is present in both periods.
        pair = get_period_analysis(self.db, NEXT, NEXT, tz='Europe/Rome')
        self.assertEqual([pair[p]['metrics']['wait_episodes'] for p in ('previous', 'current')], [1, 1])

    def test_human_cycle_skips_automatic_restart_and_internal_approval(self):
        a = self.session('A')
        t = 9 * 3600
        self.turn(a, t, t + 300, wait=(t + 20, t + 30))
        self.turn(a, t + 600, t + 720, human=False)
        self.turn(a, t + 1800)  # Its start is recorded, its end is unknown.
        period = self.current()
        self.assertEqual(period['coverage'], dict(recorded=2, estimated=0, unknown=1))
        self.assertEqual(period['metrics']['autonomy_inputs'], 2)
        distributions = period['distributions']
        for key, expected in (('cycle', 1800), ('return', 1080)):
            sample = distributions[key]['recorded']
            self.assertEqual((sample['count'], sample['excluded'], sample['p50_sec']), (1, 1, expected))
        segments = get_activity_day(self.db, DAY)['rows'][0]['segments']
        self.assertEqual({s['cycle_sec'] for s in segments}, {600, 1200, None})

    def test_boundary_evidence_is_independent_of_turn_completion(self):
        a = self.session('A')
        self.turn(a, 86300, 86350)
        self.turn(a, 86500)
        self.turn(self.session('child', parent='A'), 86310, 86360)
        b = self.session('B')
        self.message(b, 86300, 'user')
        self.message(b, 86350, 'assistant')
        self.message(b, 86500, 'user')
        period = self.current()
        self.assertEqual(period['coverage']['estimated'], 2)
        dist = period['distributions']
        self.assertEqual(dist['work']['recorded']['count'], 0)
        for key, seconds in (('cycle', 200), ('return', 150)):
            self.assertEqual(dist[key]['all']['count'], 2)
            sample = dist[key]['recorded']
            self.assertEqual((sample['p50_sec'], sample['count'], sample['excluded']), (seconds, 1, 1))

    def test_weighted_ratios_and_nearest_rank_on_individual_turns(self):
        for name in ('A', 'B'):
            self.turn(self.session(name), 0, 60)
        self.turn(self.session('C'), 86400, 86940)
        period = self.current(end=NEXT)
        m = period['metrics']
        self.assertEqual((m['agent_work_sec'], m['agent_wallclock_sec']), (660, 600))
        self.assertEqual((m['parallelism'], m['autonomy_sec'], m['parallel_execution_sec']), (1.1, 220, 60))
        self.assertEqual(m['session_switches'], 1)
        sample = period['distributions']['work']['all']
        self.assertEqual((sample['p50_sec'], sample['p90_sec']), (60, 540))
        self.assertAlmostEqual(sample['top10_share'], 540 / 660)
        self.assertEqual(period['concurrency'][2]['inputs'], 2)

    def test_automatic_work_unknown_turns_and_interruptions(self):
        self.turn(self.session('scheduler', automated=True), 0, 100)
        self.turn(self.session('aborted'), 10, 20, stop='abort')
        self.turn(self.session('open'), 30)
        period = self.current()
        m = period['metrics']
        self.assertEqual((m['human_inputs'], m['autonomy_inputs'], m['autonomy_sec']), (3, 1, 10))
        self.assertEqual(m['agent_work_sec'], 110)
        for key, count in (('work', 2), ('lead', 2), ('reply', 1)):
            sample = period['distributions'][key]['all']
            self.assertEqual((sample['count'], sample['excluded']), (count, 3 - count))
        self.assertEqual(period['distributions']['return']['all']['excluded'], 1)

    def test_child_covers_part_of_wait_and_can_outlive_its_parent(self):
        self.turn(self.session('A'), 0, 100, wait=(20, 70))
        self.turn(self.session('child', 2, parent='A'), 10, 40)
        self.turn(self.session('grandchild', 3, parent='child'), 50, 130)
        period = self.current(project_id=1)
        m = period['metrics']
        self.assertEqual((m['agent_work_sec'], m['agent_wallclock_sec'], m['agent_waiting_for_user_sec']),
                         (120, 120, 50))
        self.assertEqual(period['coverage']['estimated'], 1)
        for key, value in (('work', 120), ('lead', 130), ('reply', 100)):
            self.assertEqual(period['distributions'][key]['all']['p50_sec'], value)

    def test_switches_use_person_and_off_filter_context_until_midnight(self):
        self.turn(self.session('external', 2), 10, 20)
        self.turn(self.session('A'), 20, 30)
        self.turn(self.session('B', user=2), 25, 30)
        self.turn(self.session('C'), 86400, 86430)
        period = self.current(end=NEXT, project_id=1)
        m = period['metrics']
        self.assertEqual((m['human_inputs'], m['session_switches'], m['project_switches']), (3, 1, 1))
        self.assertEqual(period['concurrency'][1]['project_switches'], 1)
        self.assertEqual(period['concurrency'][2]['inputs'], 1)
        self.assertEqual(sum(r['inputs'] for r in period['concurrency']), 3)

    def test_simultaneous_stops_and_starts_include_all_levels(self):
        self.turn(self.session('old'), 0, 10)
        for i in range(5):
            self.turn(self.session(f'new{i}'), 10, 20)
        self.turn(self.session('unresolved'), 20)
        levels = self.current()['concurrency']
        self.assertEqual([row['seconds'] for row in levels], [86380, 10, 0, 0, 10])
        self.assertEqual([row['inputs'] for row in levels], [1, 1, 0, 0, 5])

    def test_empty_dates_and_real_dst_exposure(self):
        empty = self.current(None, None)
        self.assertEqual(empty['daily'], [])
        self.assertIsNone(empty['start'])
        for d, hours in (('2026-03-29', 23), ('2026-10-25', 25)):
            period = self.current(d, d, tz='Europe/Rome')
            self.assertEqual(period['concurrency'][0]['seconds'], hours * 3600)
            self.assertIsNone(period['metrics']['parallelism'])
            self.assertIsNone(period['metrics']['autonomy_sec'])
            sample = period['distributions']['work']['all']
            for key in ('p50_sec', 'p90_sec', 'top10_share', 'over24_share'):
                self.assertIsNone(sample[key])

    def test_bands_ties_long_tail_and_constant_denominator(self):
        durations = [0, 29.999, 30, 120, 300, 900, 1800, 3600, 86400, 86400, 86400.001]
        for i, duration in enumerate(durations):
            self.turn(self.session(str(i)), 1, 1 + duration)
        self.turn(self.session('open'), 1)
        variants = self.current()['distributions']['work']
        all_values = variants['all']
        self.assertEqual([b['count'] for b in all_values['bands']], [2, 1, 1, 1, 1, 1, 3, 1])
        self.assertEqual((all_values['p50_sec'], all_values['p90_sec']), (900, 86400))
        self.assertAlmostEqual(all_values['top10_share'], sum(durations[-2:]) / sum(durations))
        self.assertAlmostEqual(all_values['over24_share'], durations[-1] / sum(durations))
        self.assertAlmostEqual(sum(b['time_share'] for b in all_values['bands']), 1)
        self.assertAlmostEqual(sum(b['count_share'] for b in all_values['bands']), 1)
        for name, sample in variants.items():
            self.assertEqual(sample['count'] + sample['excluded'], 12)
            self.assertEqual(sample['count'], 10 if 'bounded' in name else 11)

    def test_calendar_skips_undocumented_dates_but_keeps_full_samples(self):
        a = self.session('A')
        self.message(a, 10 * 3600, 'user')
        self.message(a, 82 * 3600, 'assistant')
        self.usage(a, 90000)
        # A child with a documented start also brings its parent into Day View.
        self.turn(self.session('child', 2, parent='A'), 100000, 100060)
        period = self.current(end='2026-12-21', project_id=1, tz='Europe/Rome')
        seconds = [day['metrics']['agent_work_sec'] for day in period['daily']]
        self.assertEqual(seconds, [13 * 3600, 60, 0, 11 * 3600])
        m = period['metrics']
        self.assertEqual((m['autonomy_sec'], m['agent_work_sec']), (72 * 3600, 86460))
        work = period['distributions']['work']
        self.assertEqual((work['all']['over24_count'], work['all']['p50_sec']), (1, 72 * 3600))
        self.assertEqual((work['bounded']['count'], work['recorded']['count']), (0, 0))
        for day in period['daily']:
            view = get_activity_day(self.db, day['date'], project_id=1, tz='Europe/Rome')
            self.assertEqual(day['metrics']['agent_work_sec'], view['analysis']['metrics']['agent_work_sec'])

    def test_explicit_multiday_work_survives_silence_and_a_partial_window(self):
        self.turn(self.session('A'), -3 * 86400, 2 * 86400)
        result = get_period_analysis(self.db, DAY, DAY)
        for key in ('current', 'previous'):
            period = result[key]
            self.assertEqual(period['metrics']['agent_work_sec'], 86400)
            self.assertEqual(period['coverage']['recorded'], 0)
            self.assertIsNone(period['metrics']['autonomy_sec'])
        self.assertEqual(result['current']['distributions']['work']['all']['count'], 0)

    def test_legacy_read_only_database_without_events(self):
        a = self.session('A')
        self.message(a, 10, 'user')
        self.message(a, 20, 'assistant')
        self.db.execute('DROP TABLE session_events')
        self.db.commit()
        self.db.execute('PRAGMA query_only=ON')
        period = self.current()
        self.assertEqual(period['metrics']['autonomy_sec'], 10)
        self.assertEqual(period['coverage']['estimated'], 1)
        self.assertFalse(self.db.in_transaction)
        self.assertFalse(self.db.execute("PRAGMA table_info(session_events)").fetchall())

    def test_large_tool_blocks_keep_waits_images_and_mixed_text(self):
        a = self.session('A')
        self.message(a, 0, 'user')
        payload = 'opaque ' * 2000
        rows = [
            (10, 'assistant', [dict(type='tool_use', name='AskUserQuestion', id='q', input=payload)]),
            (20, 'user', [dict(type='tool_result', tool_use_id='q', content=payload)]),
            (30, 'assistant', [dict(type='thinking', thinking=payload), dict(type='text', text='done')]),
            (40, 'user', [dict(type='tool_result', tool_use_id='other', content=payload),
                          dict(type='text', text='new request')]),
            (45, 'assistant', [dict(type='text', text=payload)]),
            (60, 'user', [dict(type='image', source=payload)]),
        ]
        self.db.executemany("""INSERT INTO messages(session_id,project_id,type,content,timestamp)
                               VALUES(?,?,?,?,?)""",
                            [(*a, role, json.dumps(content), stamp(t)) for t, role, content in rows])
        with patch('lav.time_intelligence._timing_content', return_value='content'):
            full = self.current()
        self.assertEqual(full, self.current())
        m = full['metrics']
        self.assertEqual((m['human_inputs'], m['agent_work_sec'], m['agent_waiting_for_user_sec']),
                         (4, 25, 10))

    def test_7_30_90_days_match_independent_totals_across_batches(self):
        # 540 roots exercise the session batching boundary. Per date A and B
        # overlap for 30s. C touches B, then works alone for another 120s.
        for day in range(180):
            for name, start, end in (('A', 0, 60), ('B', 30, 90), ('C', 90, 210)):
                key = self.session(f'{name}-{day}')
                self.turn(key, start - day * 86400, end - day * 86400)
        for n in (7, 30, 90):
            response = get_period_analysis(self.db, stamp((1 - n) * 86400)[:10], DAY)
            for period in (response['current'], response['previous']):
                m = period['metrics']
                self.assertEqual(period['coverage']['recorded'], n * 3)
                self.assertEqual(m['agent_work_sec'], 240 * n)
                self.assertEqual(m['agent_wallclock_sec'], 210 * n)
                self.assertEqual(m['parallel_execution_sec'], 30 * n)
                self.assertEqual(m['session_switches'], 2 * n)
                self.assertEqual(m['autonomy_sec'], 80)

    def test_costs_no_usage_unknown_prices_zero_and_partial_pricing(self):
        a = self.session('A')
        b = self.session('B', 2, parent='A')
        costs = self.current()['costs']
        self.assertEqual(costs['calls'], 0)
        self.assertIsNone(costs['total_usd'])
        self.usage(a, 10, 'unpriced')
        costs = self.current()['costs']
        self.assertEqual((costs['calls'], costs['priced_calls']), (1, 0))
        self.assertIsNone(costs['total_usd'])
        self.usage(b, 20, 'free')
        costs = self.current()['costs']
        self.assertEqual((costs['parent_usd'], costs['child_usd'], costs['total_usd']), (None, 0, 0))
        self.usage(a, 30)
        self.usage(self.session('C', 3, parent='B'), 40)
        self.usage(a, 86400)  # Next date, excluded.
        costs = self.current(project_id=1)['costs']
        self.assertEqual((costs['calls'], costs['priced_calls']), (4, 3))
        self.assertEqual((costs['parent_usd'], costs['child_usd'], costs['total_usd']), (1, 1, 2))
        self.assertEqual([r['project'] for r in costs['projects']], ['One'])
        self.assertEqual(self.current(project_id=2)['costs']['calls'], 0)

    def test_duplicate_roots_charge_each_child_once(self):
        self.usage(self.session('root', 1), 0)
        self.usage(self.session('root', 2), 0)
        self.usage(self.session('local', 2, parent='root'), 1)
        self.usage(self.session('shared', 3, parent='root'), 1)
        costs = self.current()['costs']
        self.assertEqual((costs['calls'], costs['priced_calls'], costs['total_usd']), (4, 4, 4))
        projects = {p['project_id']: p for p in costs['projects']}
        self.assertIsNone(projects[1]['child_usd'])
        self.assertEqual(projects[2]['child_usd'], 1)
        self.assertEqual(projects[None]['project'], 'Shared descendants')
        self.assertEqual(projects[None]['child_usd'], 1)
        scoped = self.current(project_id=1)['costs']
        self.assertEqual((scoped['calls'], scoped['child_usd'], len(scoped['projects'])), (3, 2, 1))

    def test_cost_uses_effective_date_cache_and_long_context_rates(self):
        self.db.executescript("""
            INSERT INTO model_pricing
                (model,from_date,to_date,input_price_per_mtok,output_price_per_mtok,
                 long_context_threshold,lc_input,lc_output,lc_cache_write,lc_cache_read)
            VALUES ('tier','2026-01-01','2026-12-19',1,2,1000000,4,8,5,0.5),
                   ('tier','2026-12-19',NULL,3,6,NULL,NULL,NULL,NULL,NULL);
        """)
        key = self.session('A')
        self.usage(key, 0, 'tier')  # Exactly the threshold, $1.
        self.usage(key, 86400, 'tier')  # New effective price, $3.
        self.db.execute("""INSERT INTO token_usage
            (session_id,project_id,timestamp,model,input_tokens,output_tokens,
             cache_creation_tokens,cache_creation_1h_tokens,cache_read_tokens)
            VALUES('A',1,?,'tier',500000,100000,400000,100000,200000)""", (stamp(10),))
        # $2 input, $0.80 output, $1.50 short writes, $0.80 long writes, $0.10 reads.
        costs = self.current(end=NEXT)['costs']
        self.assertEqual((costs['priced_calls'], costs['total_usd']), (3, 9.2))
