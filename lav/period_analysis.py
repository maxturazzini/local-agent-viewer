"""LAV-118. Aggregate whole turns and calendar time from a single read snapshot."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from math import fsum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lav import time_intelligence as timing
from lav.queries import _COST, _PRICE_JOIN, _round_cost, _table_columns


_DAY = timedelta(days=1)
_LEVELS = ('0', '1', '2', '3', '4+')
_BANDS = ('<30s', '30s–2m', '2–5m', '5–15m', '15–30m', '30–60m', '1–24h', '>24h')
_CUTS = (30, 120, 300, 900, 1800, 3600)
_MEASURES = ('work', 'lead', 'reply', 'return', 'cycle')


def _ratio(n, d):
    return n / d if d else None


def _summary(values, candidates):
    """Sorted individual observations. The uppermost band is strictly over 24h."""
    n = len(values)
    total = round(fsum(values), 3)
    counts = [0] * len(_BANDS)
    seconds = [0.] * len(_BANDS)
    for value in values:
        band = 7 if value > 86400 else bisect_right(_CUTS, value)
        counts[band] += 1
        seconds[band] += value
    seconds = [round(s, 3) for s in seconds]
    bands = [dict(label=label, count=c, seconds=s, count_share=_ratio(c, n),
                  time_share=_ratio(s, total)) for label, c, s in zip(_BANDS, counts, seconds)]
    # Nearest rank uses ceil(n * p), with ranks starting at 1.
    return dict(count=n, excluded=candidates - n, total_sec=total,
                p50_sec=values[(n - 1) // 2] if n else None,
                p90_sec=values[(9 * n - 1) // 10] if n else None,
                top10_share=_ratio(round(fsum(values[n - (n + 9) // 10:]), 3), total),
                over24_count=counts[-1], over24_share=_ratio(seconds[-1], total), bands=bands)


def _variants(observations):
    values = sorted((s, recorded) for s, recorded in observations if s is not None)
    result = {}
    for key, bounded_key in (('all', 'bounded'), ('recorded', 'recorded_bounded')):
        sample = [s for s, explicit in values if key == 'all' or explicit]
        result[key] = _summary(sample, len(observations))
        result[bounded_key] = _summary(sample[:bisect_right(sample, 86400)], len(observations))
    return result


def _elapsed(a, b):
    return round(b - a, 3) if b is not None and b >= a else None


def _cohorts(turns, markers, human_session, edges, days, split, samples):
    """Visit each launch once. A later boundary may lie outside both periods."""
    input_times = timing._autonomy_times(markers)
    following = next_human = None
    for turn in reversed(turns):
        if turn.start < edges[0]:
            break
        human = human_session and turn.human
        if turn.start < edges[-1]:
            i = bisect_right(edges, turn.start) - 1
            day = days[i]
            children, completion, confidence = turn.group_timing()
            day['coverage'][confidence] += 1
            work = timing._duration(turn.group_execution(children)) if completion is not None else None
            if human and (inputs := turn.autonomy_inputs(input_times)):
                day['metrics']['autonomy_inputs'] += inputs
                day['metrics']['autonomy_work_sec'] += work
            if i >= split:
                recorded = confidence == 'recorded'
                samples['work'].append((work, recorded))
                samples['lead'].append((_elapsed(turn.start, completion), recorded))
                samples['reply'].append((_elapsed(turn.start, turn.response), recorded))
                if turn.response is not None and not turn.aborted:
                    # A human return needs the immediate next turn. Automatic
                    # restarts are skipped only for the human-to-human cycle.
                    resume = following if human_session and turn.following_human else None
                    samples['return'].append((
                        _elapsed(turn.response, resume.start) if resume else None,
                        bool(resume and turn.explicit_response and resume.explicit_human)))
                if human:
                    samples['cycle'].append((
                        _elapsed(turn.start, next_human.start) if next_human else None,
                        bool(next_human and turn.explicit_human and next_human.explicit_human)))
        following = turn
        if human:
            next_human = turn


def _usage(conn, lo, hi):
    """One indexed range scan. A session can carry usage without any turns."""
    columns = _table_columns(conn, 'token_usage')
    if not columns:
        return {}
    pricing = _table_columns(conn, 'model_pricing')
    if 'long_context_threshold' in pricing and 'cache_creation_1h_tokens' in columns:
        join = _PRICE_JOIN
        amounts = f'COUNT(mp.id), SUM(CASE WHEN mp.id IS NOT NULL THEN {_COST.total} END)'
    else:
        # A legacy snapshot without pricing support still has a call count.
        join, amounts = '', '0, NULL'
    conditions, params = [], []
    for op, bound in (('>=', lo), ('<', hi)):
        if bound is not None:
            conditions.append(f'tu.timestamp {op} ?')
            params.append(timing._iso(bound)[:19])
    where = 'WHERE ' + ' AND '.join(conditions) if conditions else ''
    rows = conn.execute(f"""
        SELECT tu.session_id, tu.project_id, MIN(tu.timestamp), MAX(tu.timestamp),
               COUNT(*), {amounts}
        FROM token_usage tu {join} {where}
        GROUP BY tu.session_id, tu.project_id""", params)
    return {(sid, pid): (first, last, calls, priced, usd)
            for sid, pid, first, last, calls, priced, usd in rows}


def _costs(usage, meta, families, selected):
    owners = defaultdict(set)
    for root in selected:
        for key in families[root]:
            if key in usage and key in meta:
                owners[key].add(root)

    def totals(rows):
        parent = [usd for child, _, _, usd in rows if not child and usd is not None]
        child = [usd for is_child, _, _, usd in rows if is_child and usd is not None]
        return dict(parent_usd=_round_cost(fsum(parent)) if parent else None,
                    child_usd=_round_cost(fsum(child)) if child else None,
                    total_usd=_round_cost(fsum(parent + child)) if parent or child else None,
                    calls=sum(r[1] for r in rows), priced_calls=sum(r[2] for r in rows))

    grouped = defaultdict(list)
    for key, (_, _, calls, priced, usd) in usage.items():
        if key in selected:
            root = key
        elif key in owners:
            roots = owners[key]
            if len(roots) == 1:
                root = next(iter(roots))
            else:
                matches = [r for r in roots if r[1] == key[1]]
                root = matches[0] if len(matches) == 1 else None
        else:
            continue
        project = (root[1], meta[root]['project_name']) if root else (None, 'Shared descendants')
        grouped[project].append((key != root, calls, priced, usd))
    result = totals([row for rows in grouped.values() for row in rows])
    result['projects'] = [dict(project_id=pid, project=name, **totals(rows))
                          for (pid, name), rows in grouped.items()]
    result['projects'].sort(key=lambda row: (-(row['total_usd'] or 0), row['project'] or '',
                                             row['project_id'] or 0))
    return result


def _spread(intervals, track, tracks, edges, split):
    """Split a root's union into dates, counting episodes before the split."""
    previous = current = 0
    for a, b in timing._union(intervals):
        a, b = max(a, edges[0]), min(b, edges[-1])
        if a >= b:
            continue
        previous += a < edges[split]
        current += b > edges[split]
        i = bisect_right(edges, a) - 1
        while a < b:
            stop = min(b, edges[i + 1])
            if stop > a:
                tracks[i][track].append((a, stop))
            a = stop
            i += 1
    return previous, current


def _calendar(tracks, edges, days, split, sequences, selected):
    """Sweep execution once per day, resetting each person's sequence at midnight."""
    levels = [dict(level=label, seconds=0, inputs=0, session_switches=0, project_switches=0)
              for label in _LEVELS]
    arrivals = defaultdict(list)
    for sequence in sequences.values():
        prev, prev_day = None, None
        for t, key, _, _ in sequence:
            i = bisect_right(edges, t) - 1
            if key in selected:
                switch = prev_day == i and prev != key
                project = prev_day == i and prev[1] != key[1]
                arrivals[i].append((t, switch, project))
            prev, prev_day = key, i

    for i, day in enumerate(days):
        points, curve = timing._curve(edges[i], edges[i + 1], tracks[i])
        metrics = day['metrics']
        for key in ('wait_episodes', 'parallel_execution_sec', 'agent_waiting_for_user_sec'):
            metrics[key] = curve[key]
        for level, seconds in curve['concurrency_seconds'].items():
            active = int(level)
            if active:
                metrics['agent_work_sec'] += active * seconds
                metrics['agent_wallclock_sec'] += seconds
            if i >= split:
                levels[min(active, 4)]['seconds'] += seconds
        times = list(points)
        for t, switch, project in arrivals[i]:
            metrics['human_inputs'] += 1
            metrics['session_switches'] += switch
            metrics['project_switches'] += project
            if i >= split:
                # The step starting at t already reflects all simultaneous starts and stops.
                active = points[times[bisect_right(times, t) - 1]]['groups']
                level = levels[min(active, 4)]
                level['inputs'] += 1
                level['session_switches'] += switch
                level['project_switches'] += project
        _finish(metrics)
    for level in levels:
        level['seconds'] = round(level['seconds'], 3)
    return levels


def _metrics():
    return dict(human_inputs=0, autonomy_work_sec=0, autonomy_inputs=0,
                agent_work_sec=0, agent_wallclock_sec=0, session_switches=0,
                project_switches=0, agent_waiting_for_user_sec=0, wait_episodes=0,
                parallel_execution_sec=0)


def _finish(metrics):
    for key in metrics:
        if key.endswith('_sec'):
            metrics[key] = round(metrics[key], 3)
    inputs = metrics['autonomy_inputs']
    wall = metrics['agent_wallclock_sec']
    metrics['autonomy_sec'] = round(metrics['autonomy_work_sec'] / inputs, 3) if inputs else None
    metrics['parallelism'] = round(metrics['agent_work_sec'] / wall, 3) if wall else None


def _coverage():
    return dict(recorded=0, estimated=0, unknown=0)


def _period(days, episodes):
    metrics, coverage = _metrics(), _coverage()
    for day in days:
        for key in metrics:
            metrics[key] += day['metrics'][key]
        for key in coverage:
            coverage[key] += day['coverage'][key]
    metrics['wait_episodes'] = episodes
    _finish(metrics)
    return dict(start=days[0]['date'] if days else None, end=days[-1]['date'] if days else None,
                metrics=metrics, coverage=coverage)


def _aggregate(dates, edges, split, meta, families, data, selected, usage):
    days = [dict(date=d.isoformat(), metrics=_metrics(), coverage=_coverage()) for d in dates]
    tracks = [dict(groups=[], blocked=[]) for _ in dates]
    samples = {key: [] for key in _MEASURES}
    previous_waits = current_waits = 0
    sequences = {}
    if days:
        sequences = timing._input_sequences(meta, data, families, selected, edges[0], edges[-1])
        for key in sorted(selected):
            turns, markers = data[key]
            timing._associate(turns, families[key], data)
            _cohorts(turns, markers, timing._human_session(meta[key]), edges, days, split, samples)
            # Include known descendant execution even if the parent is just a metadata shell.
            intervals = (iv for k in (key, *families[key]) if k in data
                         for turn in data[k][0] for iv in timing._calendar_execution(turn, meta[k], edges))
            _spread(intervals, 'groups', tracks, edges, split)
            waits = (iv for turn in turns for iv in turn.waits)
            before, after = _spread(waits, 'blocked', tracks, edges, split)
            previous_waits += before
            current_waits += after
    levels = _calendar(tracks, edges, days, split, sequences, selected)
    current = _period(days[split:], current_waits)
    current.update(daily=days[split:], concurrency=levels,
                   distributions={k: _variants(values) for k, values in samples.items()},
                   costs=_costs(usage, meta, families, selected))
    return current, _period(days[:split], previous_waits) if split else None


def _date(value):
    if value is None:
        return None
    d = date.fromisoformat(value)
    if value != d.isoformat():
        raise ValueError('Use YYYY-MM-DD for start and end')
    return d


def _extent(meta, families, selected, usage, zone):
    """Infer open bounds only from matching sessions and their descendants."""
    keys = set(selected)
    for root in selected:
        keys.update(families[root])
    times = []
    for key in keys.intersection(meta):
        times.extend(meta[key]['extent'])
        if key in usage:
            times.extend(timing._seconds(s) for s in usage[key][:2] if s)
    valid = [t for t in times if t is not None]
    if not valid:
        return None, None
    return (datetime.fromtimestamp(min(valid), zone).date(),
            datetime.fromtimestamp(max(valid), zone).date())


def get_period_analysis(conn, start=None, end=None, *, tz='UTC', project_id=None, user_id=None,
                        host_id=None, client_source=None):
    """Inclusive local dates. Respect a caller's existing snapshot or open our own."""
    try:
        zone = ZoneInfo(tz)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise ValueError('Invalid IANA timezone') from exc

    def midnight(d):
        return datetime.combine(d, time.min, zone).timestamp()

    start, end = _date(start), _date(end)
    if start and end and start > end:
        raise ValueError('start must not be after end')
    split = (end - start).days + 1 if start and end else 0
    first = start - split * _DAY if start else None
    hi = midnight(end + _DAY) if end else None
    own_snapshot = not conn.in_transaction
    if own_snapshot:
        conn.execute('BEGIN')
    try:
        usage = _usage(conn, midnight(start) if start else None, hi)
        meta, families, data = timing._read_sessions(
            conn, midnight(first) if first else None, hi, user_id,
            extra_session_ids=(sid for sid, _ in usage))
    finally:
        if own_snapshot:
            conn.rollback()

    selected = timing._eligible_sessions(meta, project_id, host_id, client_source).intersection(families)
    if not split:
        earliest, latest = _extent(meta, families, selected, usage, zone)
        first, end = first or earliest, end or latest
    length = max(0, (end - first).days + 1) if first and end else 0
    dates = [first + i * _DAY for i in range(length)]
    edges = [midnight(d) for d in dates] + ([midnight(end + _DAY)] if dates else [])
    current, previous = _aggregate(dates, edges, split, meta, families, data, selected, usage)
    return dict(tz=tz, current=current, previous=previous)
