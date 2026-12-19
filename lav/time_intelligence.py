"""Day View 2.0 — reconstruct turns before clipping them to a local day.

All internal boundaries are UTC epoch seconds. A root gets a union of its
own and its descendants' execution. A person contributes point events only.
"""
import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from operator import itemgetter
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lav.parsers.jsonl import strip_system_tags
from lav.queries import (
    _descendant_closure, _in_chunks, _join_session_sources, _origin_class_expr,
    _table_columns, get_day_bundle, run_query,
)


def _iso(t):
    if t is not None:
        return datetime.fromtimestamp(t, UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _seconds(value, *, legacy_local=False):
    try:
        dt = datetime.fromisoformat(value)
        return (dt if dt.tzinfo or legacy_local else dt.replace(tzinfo=UTC)).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _bounds(day, tz):
    try:
        zone = ZoneInfo(tz)
        d = date.fromisoformat(day)
        start = datetime.combine(d, time.min, zone)
        return start.timestamp(), (start + timedelta(days=1)).timestamp()
    except (OverflowError, ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Invalid calendar date or IANA timezone") from exc


def _union(intervals):
    merged = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(b, merged[-1][1])
        else:
            merged.append((a, b))
    return merged


def _duration(intervals):
    return round(sum(b - a for a, b in _union(intervals)), 3)


def _without(intervals, gaps):
    """Remove blocking waits. Work on another branch can still cover a wait."""
    result = []
    for a, b in _union(intervals):
        for x, y in _union(gaps):
            if y <= a or x >= b:
                continue
            if x > a:
                result.append((a, x))
            a = max(a, y)
        if b > a:
            result.append((a, b))
    return result


def _visible(content, human, evidence):
    """Keep only timing evidence from structured blocks, never their payloads."""
    if not isinstance(content, str) or not content:
        return False
    raw = content.strip()
    if raw in ('[]', 'null'):
        return False
    if raw.startswith(('[{', '"')):
        try:
            blocks = json.loads(raw)
        except (ValueError, RecursionError):
            blocks = raw
        if isinstance(blocks, list):
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use' and block.get('name') in ('AskUserQuestion', 'SubagentHandback'):
                    if isinstance(block.get('id'), str) and block['id']:
                        evidence.setdefault('calls', []).append((block['id'], block['name']))
                if block.get('type') == 'tool_result' and isinstance(block.get('tool_use_id'), str):
                    evidence.setdefault('results', []).append((block['tool_use_id'], bool(block.get('is_error'))))
            if human and any(isinstance(b, dict) and b.get('type') == 'image' for b in blocks):
                return True
            raw = ' '.join(b['text'] for b in blocks if isinstance(b, dict)
                           and b.get('type') in ('text', 'input_text', 'output_text')
                           and isinstance(b.get('text'), str))
        elif isinstance(blocks, str):
            raw = blocks
    if not human:
        return bool(raw.strip())
    if raw.lstrip().startswith(('Another Claude session sent a message:', '<agent-message', '<task-notification>')):
        evidence['notification'] = True
        return False
    if raw.lstrip().startswith(('[Request interrupted by user', '<teammate-message',
                                 '[Image: source:', '<task>',
                                 '<realtime_delegation', '<codex_delegation', '<scheduled-task',
                                 'This session is being continued from a previous conversation')):
        return False
    return bool(strip_system_tags(raw))


@dataclass(slots=True)
class Turn:
    start: float
    message_id: int | None
    human: bool = True
    response: float | None = None
    end: float | None = None
    recorded: bool = False
    aborted: bool = False
    waits: list = field(default_factory=list)
    open_waits: list = field(default_factory=list)
    children: list = field(default_factory=list)
    following: float | None = None
    following_human: bool = False
    # Boundary evidence is independent of the confidence of the whole turn.
    # In particular, a recorded human start can still have no known end.
    explicit_human: bool = False
    explicit_response: bool = False
    explicit_bounds: bool = False

    @property
    def execution(self):
        return _without([(self.start, self.end)], self.waits) if self.end is not None else []

    def group_timing(self):
        children = [(key, child) for key, child in self.children if child.end is not None]
        last_child = max((child.end for _, child in children), default=self.start)
        completion = max(self.end, last_child) if self.end is not None else None
        confidence = ('unknown' if self.end is None else 'recorded'
                      if self.recorded and last_child <= self.end else 'estimated')
        return children, completion, confidence

    def group_execution(self, children):
        return _union(self.execution + [iv for _, ch in children for iv in ch.execution])

    def autonomy_inputs(self, input_times):
        """One launch and subsequent inputs strictly inside the parent's turn."""
        if self.end is None or not self.human:
            return 0
        return 1 + max(0, bisect_left(input_times, self.end) - bisect_right(input_times, self.start))


def _transcript_signals(messages, events, child):
    """Recover matched blocking questions and child handbacks on pre-event DBs.

    A gap between messages alone is never evidence of waiting for a person.
    """
    calls = {}
    existing = {e['event_key'] for e in events}
    extra = []
    for msg in messages:
        for ref, name in msg.get('calls', ()):
            calls[ref] = (name, msg)
        for ref, failed in msg.get('results', ()):
            if ref not in calls:
                continue
            name, call = calls.pop(ref)
            if name == 'SubagentHandback':
                if child and not failed:
                    extra.append((msg, 'turn_complete', ref))
            elif not failed and 'wait_start:' + ref not in existing and 'wait_end:' + ref not in existing:
                extra.extend(((call, 'wait_start', ref), (msg, 'wait_end', ref)))
    return [dict(t=m['t'], event_type=kind, event_key=kind + ':' + ref,
                 message_uuid=m['uuid'], turn_id=None) for m, kind, ref in extra]


_TIME = itemgetter('t')


def _during(rows, start, stop):
    """Slice sorted evidence, without rescanning a long session for each turn."""
    if not rows:
        return []
    return rows[bisect_left(rows, start, key=_TIME):bisect_left(rows, stop, key=_TIME)]


def _turns(messages, events, child=False):
    """Prefer lifecycle events. Fallback uses the final visible text before
    the next prompt. A trailing tool call invalidates earlier progress text.
    """
    ids = {m['uuid']: m['id'] for m in messages if m['uuid']}
    prompts = [m for m in messages if m['type'] == 'user' and m['visible']]
    starts = {}
    groups = defaultdict(list)
    for event in events:
        tid = event['turn_id']
        if tid:
            groups[tid].append(event)
            if event['event_type'] in ('turn_start', 'human'):
                starts.setdefault(tid, event['t'])
    # A session can contain both fully instrumented and legacy turns after
    # partial backfill or sync. Pair by message identity before using proximity.
    anchors = []
    represented = {ids.get(e['message_uuid']) for e in events
                   if e['event_type'] in ('context', 'abort', 'wait_end')}
    for tid, t in starts.items():
        group = groups[tid]
        humans = [e for e in group if e['event_type'] == 'human']
        launch = humans[0] if humans else group[0]
        msg_id = ids.get(launch['message_uuid'])
        if msg_id is None:
            lo = bisect_left(prompts, launch['t'] - 1, key=_TIME)
            hi = bisect_right(prompts, launch['t'] + 1, key=_TIME)
            msg_id = next((p['id'] for p in prompts[lo:hi] if p['id'] not in represented), None)
        anchors.append((launch['t'] if humans else t, msg_id, tid, bool(humans or msg_id)))
        represented.add(msg_id)
        represented.update(ids.get(e['message_uuid']) for e in humans)
    for prompt in prompts:
        if prompt['id'] not in represented:
            anchors.append((prompt['t'], prompt['id'], None, True))
    # Claude can restart a finished exchange on receipt of another agent's
    # message. A notification with no ensuing assistant activity starts nothing.
    recovered = sorted(_transcript_signals(messages, events, child), key=_TIME)
    # A Cowork permission pair can arrive before an explicit prompt link.
    # Match that pair only inside a single, unambiguous turn window.
    unlinked = [e for e in events if not e['turn_id'] and e['event_type'] in ('wait_start', 'wait_end')]
    handbacks = {e['message_uuid'] for e in recovered if e['event_type'] == 'turn_complete'}
    anchored = {mid for _, mid, _, _ in anchors}
    previous_answer = False
    handed_back = False
    background = None
    for msg in messages:
        if msg['type'] == 'assistant':
            if background is not None:
                anchors.append((background['t'], background['id'], None, False))
                background = None
            previous_answer = msg['visible']
            handed_back = False
        elif msg['uuid'] in handbacks:
            handed_back = True
        elif ((msg.get('notification') and previous_answer) or (handed_back and msg['visible'])) and msg['id'] not in anchored:
            background = msg
        elif msg['visible']:
            previous_answer = False
            background = None
    anchors.sort(key=lambda item: item[0])
    turns, markers = [], []
    assistants = [m for m in messages if m['type'] == 'assistant']
    times = [m['t'] for m in assistants]
    for i, (start, mid, tid, human) in enumerate(anchors):
        following = anchors[i+1][0] if i+1 < len(anchors) else None
        limit = following if following is not None else float('inf')
        turn = Turn(start, mid, human, following=following,
                    following_human=following is not None and anchors[i+1][3],
                    explicit_human=bool(tid and any(e['event_type'] == 'human' for e in groups[tid])))
        turns.append(turn)
        if human:
            markers.append((start, mid, 'request'))
        signals = groups[tid] if tid else _during(events, start, limit)
        if tid and following is not None and (child or not turn.following_human):
            # Older parsers kept the original turn ID on notification replies.
            signals = [e for e in signals if e['t'] < limit]
        fallback = _during(recovered, start, limit)
        if tid and unlinked:
            within = _during(unlinked, start, limit)
            pairs = Counter(e['event_key'].partition(':')[2] for e in within)
            fallback.extend(e for e in within if pairs[e['event_key'].partition(':')[2]] == 2)
        if fallback:
            signals = sorted(signals + fallback, key=lambda e: e['t'])
        pending = {}
        for e in signals:
            t, kind = e['t'], e['event_type']
            if t < start:
                continue
            ref = e['event_key'].partition(':')[2]
            # Background notifications can cause additional end_turn blocks
            # hours later without a fresh human launch.
            if kind == 'response' and turn.response is None:
                turn.response = t
                turn.explicit_response = True
            elif kind in ('turn_complete', 'abort'):
                turn.end = t
                turn.aborted = kind == 'abort'
                if turn.aborted:
                    markers.append((t, ids.get(e['message_uuid']), 'interrupt'))
            elif kind == 'wait_start':
                pending[ref] = t
            elif kind == 'wait_end' and ref in pending:
                turn.waits.append((pending.pop(ref), t))
                if not turn.aborted:
                    markers.append((t, ids.get(e['message_uuid']), 'approval'))
            elif kind == 'human' and t > start:
                markers.append((t, ids.get(e['message_uuid']), 'request'))
        if turn.end is None:
            turn.end = turn.response
        turn.recorded = bool(tid and turn.end is not None and not fallback)
        # A recovered wait can lower confidence without invalidating the
        # explicit lifecycle boundaries on either side of it.
        turn.explicit_bounds = turn.recorded or bool(tid and turn.end is not None and any(
            e['t'] == turn.end and e['event_type'] in ('response', 'turn_complete', 'abort')
            for e in groups[tid]))
        # A later human request closes a partially instrumented turn. Never
        # promote the last progress message of an open live turn to a reply.
        if turn.end is None and (not tid or turn.following_human) and not pending:
            # Ties at millisecond resolution use insertion order.
            j = bisect_right(times, limit) - 1
            while j >= 0 and times[j] == limit and assistants[j]['id'] >= (anchors[i+1][1] or 0):
                j -= 1
            # A later background message must not silently extend an earlier
            # visible answer through a long period with no assistant activity.
            for idx in range(bisect_left(times, start), j):
                if (times[idx+1] - times[idx] > 600 and assistants[idx]['visible']
                        and not any(times[idx] <= a < times[idx+1] for a, _ in turn.waits)):
                    j = idx
                    break
            if j >= 0 and (times[j] > start or
                           (times[j] == start and assistants[j]['id'] > (mid or 0))):
                if assistants[j]['visible']:
                    turn.response = turn.end = times[j]
        if turn.end is not None:
            turn.waits.extend((a, turn.end) for a in pending.values() if a < turn.end)
            turn.waits = _union((a, min(b, turn.end)) for a, b in turn.waits)
        else:
            turn.open_waits = list(pending.values())
    return turns, markers


def _timing_content(conn):
    """Keep the block metadata used by _visible and skip large opaque payloads."""
    try:
        conn.execute("SELECT json_valid('[]'), json_remove('[]', '$[0].content')")
    except sqlite3.OperationalError:
        return 'content'  # SQLite build without JSON functions.
    # Claude usually writes a single block. Leave every additional block in
    # place, including a real user request alongside a tool result. Neither
    # ordinary text nor malformed legacy JSON goes through json_remove.
    return """CASE WHEN length(CAST(content AS BLOB)) > 4096
                    AND substr(content,1,2) = '[{' AND json_valid(content)
              THEN json_remove(content, '$[0].content', '$[0].input', '$[0].thinking',
                               '$[0].signature', '$[0].source')
              ELSE content END AS content"""


def _read_sessions(conn, lo, hi, user_id, *, extra_session_ids=()):
    """Find active conversations, then load their full boundaries by session.

    Period queries can have an open bound and include token-only sessions.
    Neighboring turns are needed even beyond the end of the last local day.
    """
    events_available = bool(_table_columns(conn, 'session_events'))
    bounds = [_iso(t)[:19] if t is not None else None for t in (lo, hi)]
    active = set(extra_session_ids)
    # Include the local-time edge of days with legacy ChatGPT imports.
    local = [datetime.fromtimestamp(t).isoformat(timespec='seconds') if t is not None else None
             for t in (lo, hi)]
    for table in (['messages', 'session_events'] if events_available else ['messages']):
        clauses, params = [], []
        if lo is not None:
            clauses.append('timestamp >= ?')
            params.append(min(bounds[0], local[0]) if table == 'messages' else bounds[0])
        if hi is not None:
            clauses.append('timestamp < ?')
            params.append(max(bounds[1], local[1]) if table == 'messages' else bounds[1])
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        active.update(r[0] for r in conn.execute(f'SELECT DISTINCT session_id FROM {table}{where}', params))
    # A recorded multi-day run can span an entire day without a message.
    if events_available and lo is not None and hi is not None:
        active.update(r[0] for r in conn.execute("""
            SELECT DISTINCT e.session_id FROM session_events e
            WHERE e.timestamp >= ? AND e.event_type IN ('turn_complete','abort','response')
              AND (julianday(e.timestamp)-e.duration_ms/86400000.0 < julianday(?)
                   OR EXISTS (SELECT 1 FROM session_events s WHERE s.session_id=e.session_id
                        AND s.project_id=e.project_id AND s.timestamp < ?
                        AND s.turn_id=e.turn_id AND s.event_type IN ('turn_start','human')))
            """, (bounds[1], bounds[0], bounds[0])))
    meta = {}
    def load(sids):
        for chunk in _in_chunks(sids):
            marks = ','.join('?' for _ in chunk)
            for row in run_query(conn, f"""
                SELECT c.session_id,c.project_id,c.user_id,c.host_id,c.parent_session_id,
                       c.display,c.summary,p.name project_name,ss.source,
                       {_origin_class_expr()} origin
                FROM interactions c {_join_session_sources('c')}
                LEFT JOIN projects p ON p.id=c.project_id
                WHERE c.session_id IN ({marks})""", chunk):
                if user_id is None or row['user_id'] == user_id:
                    meta[row['session_id'], row['project_id']] = row
    seen = set()
    while active:
        load(active)
        seen.update(active)
        active = {r['parent_session_id'] for r in meta.values() if r['parent_session_id']} - seen
    roots = {k for k, r in meta.items() if not r['parent_session_id'] or r['parent_session_id'] == k[0]}
    families = _descendant_closure(conn, roots) if roots else {}
    load({k[0] for children in families.values() for k in children} - seen)
    # Release the raw message and lifecycle rows after each batch, keeping
    # only reconstructed turns, point events and timestamps across batches.
    by_id = defaultdict(list)
    for key in meta:
        by_id[key[0]].append(key)
    data = {}
    content = _timing_content(conn)
    for chunk in _in_chunks(by_id):
        messages, events = defaultdict(list), defaultdict(list)
        marks = ','.join('?' for _ in chunk)
        for table, target, cols in (
            ('messages', messages, f'id,uuid,type,{content}'),
            ('session_events', events, 'event_key,event_type,turn_id,message_uuid'),
        ):
            if table == 'session_events' and not events_available:
                continue
            sql = f"SELECT session_id,project_id,timestamp,{cols} FROM {table} WHERE session_id IN ({marks})"
            if table == 'messages':
                sql += " AND type IN ('user','assistant')"
            cur = conn.execute(sql, chunk)
            names = [col[0] for col in cur.description[3:]]
            for values in cur:
                key = values[0], values[1]
                t = _seconds(values[2], legacy_local=table == 'messages'
                             and key in meta and meta[key]['source'] == 'chatgpt')
                if key in meta and t is not None:
                    item = dict(zip(names, values[3:]), t=t)
                    if table == 'messages':
                        # Do not retain large tool outputs or transcript bodies.
                        item['visible'] = _visible(item.pop('content'), item['type'] == 'user', item)
                    target[key].append(item)
        for sid in chunk:
            for key in by_id[sid]:
                msgs, signals = messages.pop(key, []), events.pop(key, [])
                msgs.sort(key=itemgetter('t', 'id'))
                signals.sort(key=lambda e: (e['t'], e['event_type'] == 'wait_end'))
                data[key] = _turns(msgs, signals, child=key not in roots)
                if lo is None or hi is None:
                    meta[key]['extent'] = [r['t'] for rows in (msgs, signals) if rows for r in (rows[0], rows[-1])]
                if any(t.end is not None and not t.explicit_bounds for t in data[key][0]):
                    meta[key]['evidence'] = sorted(r['t'] for rows in (msgs, signals) for r in rows)
    return meta, families, data


def _calendar_execution(turn, info, edges):
    """Keep estimated work only on local dates documented by that session.

    The full observation remains available for launch cohorts. Discovering a
    session via tokens, relatives or a larger window cannot fill silent days.
    """
    if turn.end is None or turn.end <= edges[0] or turn.start >= edges[-1]:
        return []
    if turn.explicit_bounds:
        return turn.execution
    evidence = info['evidence']
    result = []
    for a, b in turn.execution:
        a, b = max(a, edges[0]), min(b, edges[-1])
        i = bisect_right(edges, a) - 1
        while a < b:
            stop = min(b, edges[i + 1])
            j = bisect_left(evidence, edges[i])
            if j < len(evidence) and evidence[j] < edges[i + 1] and stop > a:
                result.append((a, stop))
            a = stop
            i += 1
    return result


def _curve(lo, hi, tracks):
    """Sweep simultaneous changes together. The level at t applies to [t, next)."""
    changes = defaultdict(Counter)
    changes[lo]
    changes[hi]
    for name, intervals in tracks.items():
        for a, b in intervals:
            if b > a:
                changes[a][name] += 1
                changes[b][name] -= 1
    levels = Counter(dict.fromkeys(tracks, 0))
    points, distribution = {}, Counter()
    waiting = work_during_wait = 0.0
    prev = lo
    for t, delta in sorted(changes.items()):
        elapsed = t - prev
        distribution[levels['groups']] += elapsed
        if levels['blocked']:
            waiting += elapsed
            if levels['groups']:
                work_during_wait += elapsed
        levels.update(delta)
        points[t] = dict(levels)
        prev = t
    peak_at = max(points, key=lambda x: points[x]['groups'])
    peak = points[peak_at]['groups']
    return points, {
        'peak': peak, 'peak_at': _iso(peak_at) if peak else None,
        # Each root's waits have already been merged and clipped to the local day.
        'agent_waiting_for_user_sec': round(waiting, 3),
        'wait_episodes': len(tracks['blocked']),
        'work_during_wait_sec': round(work_during_wait, 3),
        'parallel_execution_sec': round(sum(v for k, v in distribution.items() if k >= 2), 3),
        'concurrency_seconds': {str(k): round(v, 3) for k, v in distribution.items() if v},
    }


def _associate(turns, children, data):
    """Child linkage is session-level. Assign by start time once per root."""
    starts = [turn.start for turn in turns]
    for key in children:
        if key not in data:
            continue
        for child in data[key][0]:
            pos = bisect_right(starts, child.start) - 1
            if pos >= 0:
                turns[pos].children.append((key, child))


def _eligible_sessions(meta, project_id, host_id, client_source):
    return {k for k, info in meta.items()
            if (project_id is None or k[1] == project_id)
            and (host_id is None or info['host_id'] == host_id)
            and (not client_source or info['source'] == client_source)}


def _human_session(info):
    return info['origin'] not in ('automated', 'harness')


def _autonomy_times(markers):
    return sorted(t for t, _, kind in markers if kind != 'interrupt')


def _input_sequences(meta, data, roots, selected, lo, hi):
    """Keep off-filter inputs as context, grouped by the person acting."""
    by_user = defaultdict(list)
    selected_people = {meta[k]['user_id'] for k in selected}
    for k in sorted(roots):
        if meta[k]['user_id'] not in selected_people or not _human_session(meta[k]):
            continue
        for t, mid, kind in data[k][1]:
            if lo <= t < hi:
                by_user[meta[k]['user_id']].append((t, k, mid, kind))
    for sequence in by_user.values():
        sequence.sort(key=lambda x: (x[0], x[2] or 0))
    return by_user


def _markers(meta, data, roots, selected, lo, hi, points):
    by_user = _input_sequences(meta, data, roots, selected, lo, hi)
    times = list(points)
    interventions = []
    for sequence in by_user.values():
        prev = None
        for t, k, mid, kind in sequence:
            marker = dict(time=_iso(t), external=k not in selected)
            if k in selected:
                marker.update(session_id=k[0], project_id=k[1], message_id=mid,
                              active_groups=points[times[bisect_right(times, t)-1]]['groups'],
                              kind=kind, previous_sec=round(t-prev[0], 3) if prev else None,
                              session_switch=bool(prev and k != prev[1]),
                              project_switch=bool(prev and k[1] != prev[1][1]))
            interventions.append(marker)
            prev = (t, k)
    return sorted(interventions, key=lambda m: m['time']), by_user


def get_activity_day(conn, date_str, *, tz='UTC', project_id=None, user_id=None,
                     host_id=None, client_source=None):
    """Return a local-day view. No migration or writes on the read path."""
    lo, hi = _bounds(date_str, tz)
    bundle = get_day_bundle(conn, date_str, project_id, user_id, host_id, client_source,
                            utc_bounds=(_iso(lo)[:19], _iso(hi)[:19]))
    meta, families, data = _read_sessions(conn, lo, hi, user_id)
    rows = {(r['session_id'], r['project_id']): r for r in bundle['rows']}
    for row in rows.values():
        row.update(segments=[], title=row['summary'] or row['display'] or row['session_id'],
                   span_start=row['start'], span_end=row['end'])
    eligible = _eligible_sessions(meta, project_id, host_id, client_source)
    selected = eligible.intersection(families)
    tracks = {name: [] for name in ('groups', 'subagents', 'blocked', 'open')}
    coverage = dict(recorded=0, estimated=0, unknown=0)
    samples, completions, interruptions = [], 0, 0
    pending = []

    for k in selected:
        _associate(data[k][0], families[k], data)

    for k in sorted(eligible.union(rows)):
        if k not in data:
            continue
        root = k in selected
        info = meta[k]
        input_times = _autonomy_times(data[k][1]) if root and _human_session(info) else []
        if k in rows and root:
            rows[k]['is_subagent'] = False
        work, blocked = [], []
        if root:
            # A parent can be a metadata-only shell. Keep known descendant
            # execution in its group without inventing a parent prompt.
            work.extend((max(lo, a), min(hi, b)) for child in families[k] if child in data
                        for t in data[child][0] for a, b in _calendar_execution(t, meta[child], (lo, hi))
                        if a < hi and b > lo)
        for turn in data[k][0]:
            start, end = turn.start, turn.end
            children, completion, confidence = turn.group_timing()
            terminal_at = end if turn.aborted else completion
            open_waits = [t for t in turn.open_waits if lo <= t < hi]
            carry_return = (turn.response is not None and turn.following is not None
                            and lo < turn.following < hi and not turn.aborted)
            if start >= hi or ((completion or start) < lo and not carry_return and not open_waits):
                continue
            execution = turn.group_execution(children)
            if root and terminal_at is not None and lo <= terminal_at < hi:
                if turn.aborted:
                    interruptions += 1
                else:
                    completions += 1
            if root and ((completion or start) > lo or start == lo):
                coverage[confidence] += 1
                if lo <= start and _human_session(info) and (count := turn.autonomy_inputs(input_times)):
                    samples.append((_duration(execution), count))
            # A delayed return remains visible only within the session's active
            # day. No following request means no invented waiting interval.
            calendar = _calendar_execution(turn, info, (lo, hi))
            for child_key, child in children:
                calendar.extend(_calendar_execution(child, meta[child_key], (lo, hi)))
            spans = [(a, b, 'execution') for a, b in _union(calendar)]
            spans.extend((a, b, 'blocked') for a, b in turn.waits)
            spans.extend((a, a, 'blocked') for a in open_waits)
            if turn.response is not None and turn.following is not None and not turn.aborted:
                spans.append((turn.response, turn.following, 'return'))
            if not spans:
                spans.append((start, start, 'unknown' if end is None else 'execution'))
            follow = turn.following
            terminal = None if end is None else 'interrupted' if turn.aborted else 'completed'
            # Keep raw next-turn gaps for compatibility. Only a human request
            # returning to a top-level conversation qualifies as user response.
            human_return = (root and _human_session(info)
                            and turn.following_human and not turn.aborted
                            and turn.response is not None and follow >= turn.response)
            details = dict(confidence=confidence, message_id=turn.message_id, terminal_kind=terminal,
                           terminal_at=_iso(terminal_at),
                           human_start=root and turn.human and _human_session(info),
                           human_return=human_return,
                           turn_start=_iso(start), response=_iso(turn.response),
                           completion=_iso(completion),
                           lead_sec=round(completion-start, 3) if completion else None,
                           response_sec=round(turn.response-start, 3) if turn.response else None,
                           return_sec=round(follow-turn.response, 3)
                           if follow and turn.response and follow >= turn.response and not turn.aborted else None,
                           cycle_sec=round(follow-start, 3) if follow else None,
                           autonomy_sec=_duration(execution) if end is not None else None,
                           wait_sec=None if turn.open_waits else _duration(turn.waits),
                           subagents=len({key for key, _ in children}))
            for a, b, state in spans:
                if b < lo or a >= hi or b < a or b == lo and a < lo:
                    continue
                a, b = max(a, lo), min(b, hi)
                if state == 'execution':
                    work.append((a, b))
                elif state == 'blocked':
                    blocked.append((a, b))
                if k not in rows:
                    rows[k] = dict(session_id=k[0], project_id=k[1], project_name=info['project_name'],
                                   parent_session_id=info['parent_session_id'], source=info['source'],
                                   is_subagent=not root, summary=info['summary'], display=info['display'],
                                   title=info['summary'] or info['display'] or k[0],
                                   start=_iso(a), end=_iso(b), msg_count=0, user_msgs=0, assistant_msgs=0,
                                   duration_min=0, segments=[])
                    bundle['rows'].append(rows[k])
                row = rows[k]
                row['start'] = _iso(min(_seconds(row['start']), a))
                row['end'] = _iso(max(_seconds(row['end']), b))
                row['duration_min'] = (_seconds(row['end']) - _seconds(row['start'])) / 60
                segment = dict(details, state=state, start=_iso(a), end=_iso(b))
                row['segments'].append(segment)
                pending.append((k, a, b, segment))
        tracks['groups' if root else 'subagents'].extend(_union(work))
        if root:
            tracks['blocked'].extend(_union(blocked))
            if k in rows:
                tracks['open'].append((_seconds(rows[k].get('span_start', rows[k]['start'])),
                                       _seconds(rows[k].get('span_end', rows[k]['end']))))

    points, metrics = _curve(lo, hi, tracks)
    times = list(points)
    interventions, sequences = _markers(meta, data, families, selected, lo, hi, points)
    without_other_input = []
    with_other_input = []
    for k, a, b, segment in pending:
        others = [key for t, key, _, _ in sequences[meta[k]['user_id']] if a < t < b and key != k]
        window = times[bisect_right(times, a)-1:bisect_left(times, b)]
        segment.update(other_inputs=len(others), other_projects=len({key[1] for key in others} - {k[1]}),
                       peak=max((points[t]['groups'] for t in window), default=0))
        if k in selected and segment['state'] == 'execution':
            (with_other_input if others else without_other_input).append((a, b))
    inputs = [p for p in interventions if not p['external']]
    bundle['meta'].update(total_sessions=len(rows),
                          total_projects=len({r['project_id'] for r in rows.values()}),
                          subagent_sessions=sum(bool(r['is_subagent']) for r in rows.values()))
    wall = _duration(tracks['groups'])
    total = round(sum(b-a for a, b in tracks['groups']), 3)
    autonomy_work = round(sum(seconds for seconds, _ in samples), 3)
    autonomy_inputs = sum(count for _, count in samples)
    metrics.update(human_inputs=len(inputs), autonomy_inputs=autonomy_inputs,
                   autonomy_work_sec=autonomy_work,
                   execution_with_other_input_sec=_duration(with_other_input),
                   execution_without_other_input_sec=_duration(_without(without_other_input, with_other_input)),
                   autonomy_sec=round(autonomy_work / autonomy_inputs, 3) if autonomy_inputs else None,
                   agent_work_sec=total, agent_wallclock_sec=wall,
                   parallelism=round(total/wall, 3) if wall else None,
                   session_switches=sum(p['session_switch'] for p in inputs),
                   project_switches=sum(p['project_switch'] for p in inputs),
                   interruptions=interruptions, completions=completions,
                   subagent_work_sec=round(sum(b-a for a, b in tracks['subagents']), 3))
    bundle['analysis'] = dict(version=1, tz=tz, start=_iso(lo), end=_iso(hi),
                              coverage=coverage, metrics=metrics, interventions=interventions,
                              concurrency=[dict(t=_iso(t), **v) for t, v in points.items()])
    return bundle
