"""LAV-116. Event and transcript reconstruction, without touching the user's DB."""
import json
from datetime import datetime, timedelta, UTC
from pathlib import Path
import unittest

from lav.parsers.jsonl import init_db
from lav.time_intelligence import get_activity_day


DAY = '2026-12-18'


def stamp(minute):
    t = datetime.fromisoformat(DAY).replace(tzinfo=UTC) + timedelta(minutes=minute)
    return t.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class Activity(unittest.TestCase):
    def setUp(self):
        self.db = init_db(Path(':memory:'))
        self.addCleanup(self.db.close)
        self.db.executescript("""
            INSERT INTO projects(id,name,first_seen,last_seen) VALUES
                (1,'Atlas','2026','2026'),(2,'Private','2026','2026');
        """)

    def session(self, sid, project=1, user=1, parent=None, host=1):
        self.db.execute("""INSERT INTO interactions
            (session_id,project_id,user_id,host_id,timestamp,parent_session_id,summary)
            VALUES(?,?,?,?,?,?,?)""", (sid, project, user, host, stamp(0), parent, sid))

    def msg(self, sid, minute, role='user', text='hello'):
        self.db.execute("""INSERT INTO messages
            (session_id,project_id,user_id,host_id,timestamp,type,content,uuid)
            SELECT session_id,project_id,user_id,host_id,?,?,?,? FROM interactions WHERE session_id=?""",
                        (stamp(minute), role, text, f'{sid}-{minute}', sid))

    def event(self, sid, minute, kind, turn='turn', ref=None):
        self.db.execute("""INSERT INTO session_events
            (session_id,project_id,user_id,host_id,timestamp,event_type,event_key,turn_id,message_uuid)
            SELECT session_id,project_id,user_id,host_id,?,?,?,?,? FROM interactions WHERE session_id=?""",
                        (stamp(minute), kind, kind+':'+(ref or turn), turn, f'{sid}-{minute}', sid))

    def run_turn(self, sid, start, end, recorded=False):
        self.msg(sid, start)
        self.msg(sid, end, 'assistant')
        if recorded:
            self.event(sid, start, 'human')
            self.event(sid, start, 'turn_start')
            self.event(sid, end, 'response')

    def day(self, **kw):
        return get_activity_day(self.db, DAY, **kw)

    def test_autonomy_uses_work_across_groups_and_skips_scheduled_jobs(self):
        for sid in ('A', 'B', 'scheduled'):
            self.session(sid)
            self.run_turn(sid, 540, 550)
        self.db.execute("""INSERT INTO session_sources(session_id,project_id,source,entrypoint)
                           VALUES('scheduled',1,'claude_code','sdk-cli')""")
        metrics = self.day()['analysis']['metrics']
        self.assertEqual(metrics['agent_wallclock_sec'], 600)
        self.assertEqual(metrics['agent_work_sec'], 1800)
        self.assertEqual(metrics['autonomy_work_sec'], 1200)
        self.assertEqual(metrics['autonomy_inputs'], 2)
        self.assertEqual(metrics['autonomy_sec'], 600)

    def test_overlap_and_external_markers(self):
        self.session('A')
        self.session('secret', project=2, host=2)
        self.run_turn('A', 540, 550)
        self.run_turn('secret', 545, 555)
        m = self.day()['analysis']['metrics']
        self.assertEqual((m['agent_work_sec'], m['agent_wallclock_sec'], m['peak']), (1200, 900, 2))
        self.assertEqual(m['concurrency_seconds']['2'], 300)
        self.assertEqual(m['execution_with_other_input_sec'], 600)
        self.assertEqual(m['execution_without_other_input_sec'], 300)
        self.assertEqual((m['human_inputs'], m['autonomy_sec'], m['project_switches']), (2, 600, 1))
        for opts in ({'project_id': 1}, {'host_id': 1}):
            day = self.day(**opts)
            self.assertNotIn('secret', json.dumps(day))
            self.assertNotIn('Private', json.dumps(day))
            self.assertEqual(day['analysis']['metrics']['agent_work_sec'], 600)
            self.assertEqual(day['rows'][0]['segments'][0]['other_inputs'], 1)
            marker = day['analysis']['interventions'][1]
            self.assertTrue(marker['external'])
            self.assertFalse({'project_id', 'session_id', 'message_id', 'user_id'} & marker.keys())

    def test_nested_children_continue_after_response(self):
        self.session('root')
        self.session('child', parent='root')
        self.session('nested', project=2, parent='child')
        self.run_turn('root', 540, 550, True)
        self.run_turn('child', 541, 549)
        self.run_turn('nested', 543, 555)
        self.msg('root', 560)
        day = self.day()
        metrics = day['analysis']['metrics']
        self.assertEqual((metrics['peak'], metrics['agent_work_sec'], metrics['human_inputs']), (1, 900, 2))
        self.assertEqual(metrics['subagent_work_sec'], 1200)
        s = day['rows'][0]['segments'][0]
        self.assertEqual((s['subagents'], s['response_sec'], s['lead_sec']), (2, 600, 900))
        self.assertEqual((s['return_sec'], s['cycle_sec']), (600, 1200))
        self.assertEqual(s['confidence'], 'estimated')
        self.assertEqual(self.day(project_id=1)['analysis']['metrics']['agent_work_sec'], 900)

    def test_wait_and_abort(self):
        self.session('A')
        self.run_turn('A', 540, 550, True)
        self.event('A', 543, 'wait_start')
        self.event('A', 546, 'wait_end')
        self.event('A', 550, 'turn_start', 'next')
        self.event('A', 551, 'abort', 'next')
        day = self.day()
        self.assertEqual(day['analysis']['coverage']['recorded'], 2)
        m = day['analysis']['metrics']
        self.assertEqual((m['agent_wallclock_sec'], m['interruptions'], m['peak']), (480, 1, 1))
        self.assertTrue(any(p['blocked'] == 1 for p in day['analysis']['concurrency']))
        self.assertIn('approval', [i['kind'] for i in day['analysis']['interventions']])

    def test_day_totals_merge_simultaneous_waits_across_groups(self):
        for sid in ('A', 'B'):
            self.session(sid)
            self.run_turn(sid, 540, 560, True)
            self.event(sid, 545, 'wait_start')
            self.event(sid, 555, 'wait_end')
        self.session('child', parent='A')
        self.run_turn('child', 547, 549)
        self.session('C', project=2)
        self.run_turn('C', 548, 552)
        totals = self.day()['analysis']['metrics']
        self.assertEqual(totals['agent_waiting_for_user_sec'], 600)
        self.assertEqual(totals['wait_episodes'], 2)
        self.assertEqual(totals['work_during_wait_sec'], 300)
        self.assertEqual(totals['parallel_execution_sec'], 660)
        only_a_b = self.day(project_id=1)['analysis']['metrics']
        self.assertEqual(only_a_b['work_during_wait_sec'], 120)
        self.assertEqual(only_a_b['parallel_execution_sec'], 600)

    def test_day_totals_clip_waits_and_ignore_response_gaps(self):
        self.session('A')
        self.run_turn('A', -10, 10, True)
        self.event('A', -5, 'wait_start')
        self.event('A', 3, 'wait_end')
        self.msg('A', 45)
        totals = self.day()['analysis']['metrics']
        self.assertEqual(totals['agent_waiting_for_user_sec'], 180)
        self.assertEqual(totals['wait_episodes'], 1)
        self.assertEqual(totals['work_during_wait_sec'], 0)
        self.assertEqual(totals['parallel_execution_sec'], 0)
        empty = self.day(project_id=2)['analysis']['metrics']
        self.assertEqual(empty['agent_waiting_for_user_sec'], 0)
        self.assertEqual(empty['wait_episodes'], 0)

    def test_legacy_partial_turn_and_injections(self):
        self.db.execute('DROP TABLE session_events')
        self.session('A')
        self.msg('A', 539, text='<environment_context>metadata</environment_context>')
        self.msg('A', 540)
        self.msg('A', 541, 'assistant', 'progress')
        self.msg('A', 542, 'assistant', '[{"type":"tool_use","id":"a"}]')
        self.msg('A', 543, text='[{"type":"tool_result","content":"test"}]')
        self.msg('A', 544, 'assistant', 'done')
        self.msg('A', 547)
        self.msg('A', 548, 'assistant', '[{"type":"thinking"}]')
        day = self.day()
        self.assertEqual(day['analysis']['coverage'], dict(estimated=1, recorded=0, unknown=1))
        self.assertEqual(day['analysis']['metrics']['human_inputs'], 2)
        self.assertEqual(day['analysis']['metrics']['agent_work_sec'], 240)
        self.assertIsNone(day['rows'][0]['segments'][-1]['return_sec'])

    def test_midnight_and_dst(self):
        self.session('A')
        self.run_turn('A', -65, -55)
        self.assertEqual(self.day(tz='Europe/Rome')['analysis']['metrics']['agent_work_sec'], 300)
        prev = get_activity_day(self.db, '2026-12-17', tz='Europe/Rome')
        self.assertEqual(prev['analysis']['metrics']['agent_wallclock_sec'], 300)
        self.assertEqual(prev['rows'][0]['segments'][0]['lead_sec'], 600)
        for day, hours in [('2026-03-29', 23), ('2026-10-25', 25)]:
            view = get_activity_day(self.db, day, tz='Europe/Rome')['analysis']
            self.assertEqual(view['metrics']['concurrency_seconds']['0'], hours*3600)
            self.assertIsNone(view['metrics']['parallelism'])

    def test_no_switch_between_people_and_touching_runs(self):
        self.session('A')
        self.session('B', user=2)
        self.run_turn('A', 540, 550)
        self.run_turn('B', 550, 560)
        m = self.day()['analysis']['metrics']
        self.assertEqual((m['peak'], m['parallelism'], m['session_switches']), (1, 1, 0))

    def test_background_response_does_not_extend_completed_turn(self):
        self.session('A')
        self.run_turn('A', 540, 542, True)
        self.event('A', 990, 'response', ref='async')
        self.assertEqual(self.day()['analysis']['metrics']['agent_work_sec'], 120)

    def test_background_question_and_handback_in_legacy_and_recorded_history(self):
        self.session('parent')
        self.session('worker', parent='parent')
        self.run_turn('parent', 540, 541)
        self.msg('parent', 543, text='Another Claude session sent a message: job ready')
        self.msg('parent', 544, 'assistant', 'Which one?')
        self.msg('parent', 545, 'assistant', '[{"type":"tool_use","id":"q","name":"AskUserQuestion"}]')
        self.msg('parent', 587, text='[{"type":"tool_result","tool_use_id":"q"}]')
        self.msg('parent', 589, 'assistant', 'Done')
        self.msg('parent', 591, text='Another Claude session sent a message: confirmation')
        self.msg('parent', 592, 'assistant', 'Received')
        self.msg('parent', 610)
        for start, finish, ref in [(540.5, 542, 'one'), (588, 590, 'two')]:
            self.msg('worker', start)
            self.msg('worker', finish - 0.1, 'assistant', json.dumps([
                dict(type='tool_use', name='SubagentHandback', id=ref)]))
            self.msg('worker', finish, text=json.dumps([dict(type='tool_result', tool_use_id=ref)]))
        for recorded in (False, True):
            if recorded:
                # The logger retained the same turn ID for later notification replies.
                self.event('parent', 540, 'human')
                self.event('parent', 541, 'response')
                self.event('parent', 545, 'wait_start', ref='q')
                self.event('parent', 587, 'wait_end', ref='q')
                self.event('parent', 589, 'response', ref='background')
                self.event('parent', 592, 'response', ref='confirmation')
                self.event('worker', 540.5, 'human')
                self.event('worker', 588, 'context', turn=None, ref='resume')
            day = self.day()
            spans = next(r['segments'] for r in day['rows'] if r['session_id'] == 'parent')
            work = [s for s in spans if s['state'] == 'execution']
            self.assertEqual([s['response_sec'] for s in work], [60, 2760, 2760, 60])
            self.assertEqual([s['autonomy_sec'] for s in work], [120, 300, 300, 60])
            waits = [s for s in spans if s['state'] == 'blocked']
            self.assertEqual([s['wait_sec'] for s in waits], [2520])
            self.assertEqual(day['analysis']['metrics']['agent_work_sec'], 480)
            self.assertEqual(day['analysis']['metrics']['human_inputs'], 3)

    def test_unrelated_results_do_not_create_user_waits(self):
        self.session('A')
        self.msg('A', 500)
        self.msg('A', 501, 'assistant', '[{"type":"tool_use","id":"x","name":"AskUserQuestion"}]')
        self.msg('A', 511, text='[{"type":"tool_result","tool_use_id":"other"}]')
        self.msg('A', 512, 'assistant', 'Reply')
        self.assertEqual(self.day()['rows'][0]['segments'][0]['wait_sec'], 0)

    def test_explicit_context_and_automation(self):
        self.session('A')
        self.msg('A', 510, text='injected by the system')
        self.event('A', 510, 'context', turn=None, ref='context')
        self.run_turn('A', 520, 525, True)
        self.session('bot')
        self.db.execute("""INSERT INTO session_sources(session_id,project_id,source,entrypoint)
                           VALUES('bot',1,'claude_code','sdk-cli')""")
        self.run_turn('bot', 522, 527, True)
        analysis = self.day()['analysis']
        self.assertEqual(analysis['metrics']['human_inputs'], 1)
        self.assertEqual(analysis['metrics']['autonomy_sec'], 300)
        self.assertEqual(analysis['metrics']['peak'], 2)

    def test_open_task_progress_is_not_a_terminal_answer(self):
        self.session('A')
        self.msg('A', 510)
        self.event('A', 510, 'turn_start')
        self.msg('A', 511, 'assistant', 'I will now check')
        analysis = self.day()['analysis']
        self.assertEqual(analysis['coverage']['unknown'], 1)
        self.assertEqual(analysis['metrics']['agent_wallclock_sec'], 0)
        self.assertIsNone(analysis['metrics']['autonomy_sec'])

    def test_partial_turn_falls_back_only_after_next_human_request(self):
        self.session('A')
        self.run_turn('A', 510, 515)
        self.event('A', 510, 'human')
        self.msg('A', 530)
        segment = self.day()['rows'][0]['segments'][0]
        self.assertEqual((segment['confidence'], segment['response_sec']), ('estimated', 300))

    def test_untagged_wait_pair_and_unresolved_wait(self):
        self.session('A')
        self.run_turn('A', 510, 530, True)
        self.event('A', 511, 'wait_start', turn=None, ref='ask')
        self.event('A', 521, 'wait_end', turn=None, ref='ask')
        self.event('A', 540, 'human', 'next')
        self.event('A', 545, 'wait_start', 'next')
        day = self.day()
        self.assertEqual(day['analysis']['metrics']['agent_waiting_for_user_sec'], 600)
        waits = [s for s in day['rows'][0]['segments'] if s['state'] == 'blocked']
        self.assertEqual([s['wait_sec'] for s in waits], [600, None])
        self.assertEqual(waits[1]['start'], stamp(545))

    def test_abort_day_precedes_group_completion(self):
        self.session('A')
        self.session('child', parent='A')
        self.event('A', 1420, 'human')
        self.event('A', 1435, 'abort')
        self.run_turn('child', 1430, 1450)
        day = self.day()
        self.assertEqual(day['analysis']['metrics']['interruptions'], 1)
        parent = next(r for r in day['rows'] if r['session_id'] == 'A')
        self.assertEqual(parent['segments'][0]['terminal_at'], stamp(1435))
        self.assertEqual(parent['segments'][0]['completion'], stamp(1450))
        next_day = get_activity_day(self.db, '2026-12-19')
        self.assertEqual(next_day['analysis']['metrics']['interruptions'], 0)

    def test_multiday_child_without_parent_prompt(self):
        self.session('A')
        self.session('child', parent='A')
        self.run_turn('child', -5, 1445, True)
        day = self.day()
        totals = day['analysis']['metrics']
        self.assertEqual((totals['agent_work_sec'], totals['subagent_work_sec']), (86400, 86400))
        self.assertEqual(totals['human_inputs'], 0)
        self.assertIsNone(totals['autonomy_sec'])

    def test_chatgpt_legacy_local_day_and_new_utc(self):
        import os
        import time
        from unittest.mock import patch
        from lav.parsers.chatgpt import epoch_to_iso
        self.session('A')
        self.db.execute("INSERT INTO session_sources(session_id,project_id,source) VALUES('A',1,'chatgpt')")
        try:
            with patch.dict(os.environ, TZ='Europe/Rome'):
                time.tzset()
                self.run_turn('A', 1438, 1439)
                self.db.execute("UPDATE messages SET timestamp=rtrim(timestamp,'Z')")
                day = self.day(tz='Europe/Rome')
                self.assertEqual(day['rows'][0]['start'], stamp(1378))
                self.assertEqual(day['analysis']['interventions'][0]['time'], stamp(1378))
                self.assertEqual(epoch_to_iso(datetime.fromisoformat(stamp(1378)).timestamp()), stamp(1378))
        finally:
            time.tzset()

    def test_multi_day_recorded_turn_without_messages_inside_window(self):
        self.session('A')
        self.run_turn('A', -5, 1445, True)
        analysis = self.day()['analysis']
        self.assertEqual(analysis['metrics']['agent_wallclock_sec'], 86400)
        self.assertEqual(analysis['metrics']['human_inputs'], 0)
        self.assertEqual(analysis['metrics']['completions'], 0)

    def test_return_has_its_own_cross_session_context(self):
        self.session('A')
        self.run_turn('A', 540, 550)
        self.msg('A', 580)
        self.session('B', project=2)
        self.run_turn('B', 560, 570)
        segments = self.day(project_id=1)['rows'][0]['segments']
        self.assertEqual([(s['state'], s['other_inputs']) for s in segments],
                         [('execution', 0), ('return', 1), ('unknown', 0)])
        self.assertTrue(segments[1]['human_return'])
        self.assertEqual(segments[1]['return_sec'], 1800)

    def test_return_across_midnight_preserves_full_duration(self):
        self.session('A')
        self.run_turn('A', -12, -10, True)
        self.msg('A', 5)
        gap = next(s for s in self.day()['rows'][0]['segments'] if s['state'] == 'return')
        self.assertEqual((gap['start'], gap['end']), (stamp(0), stamp(5)))
        self.assertTrue(gap['human_return'])
        self.assertEqual(gap['return_sec'], 900)

    def test_automatic_restarts_and_children_are_not_human_returns(self):
        self.session('job')
        self.db.execute("""INSERT INTO session_sources(session_id,project_id,source,entrypoint)
                           VALUES('job',1,'claude_code','sdk-cli')""")
        self.session('A')
        self.session('child', parent='A')
        for sid in ('job', 'A', 'child'):
            self.run_turn(sid, 510, 515, True)
            if sid == 'A':
                self.event(sid, 540, 'turn_start', 'automatic')
            else:
                self.msg(sid, 540)
        gaps = [s for row in self.day()['rows'] for s in row['segments'] if s['state'] == 'return']
        self.assertEqual(len(gaps), 3)
        self.assertTrue(all(not s['human_return'] and s['return_sec'] == 1500 for s in gaps))

if __name__ == '__main__':
    unittest.main()
