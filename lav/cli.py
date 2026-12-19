#!/usr/bin/env python3
"""LAV unified CLI — query and manage the LocalAgentViewer knowledge base."""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

import lav  # noqa: F401 — triggers .env loading
from lav.config import UNIFIED_DB_PATH, QDRANT_DATA_DIR, QDRANT_COLLECTION, QDRANT_URL
from lav.pricing import add_long_context_args, long_context_kwargs

_kb_store = None

# LAV-78 — sources that CANNOT be backfilled by `lav backfill tool-outcomes`.
# The backfill reconstructs tool outcomes from the raw JSON content blocks kept
# verbatim in messages.content. These two sources never store that:
#   claude_ai — claude_ai.py writes RENDERED TEXT, the tool_use/tool_result
#               blocks are already flattened away and unrecoverable.
#   chatgpt   — the ChatGPT export has no tool_result blocks at all.
# They are excluded from the session sweep and reported as an explicit skip
# line with their row counts, never silently ignored.
BACKFILL_UNSUPPORTED_SOURCES = ("claude_ai", "chatgpt")


# ── Connections ─────────────────────────────────────────────

def _get_read_connection() -> Optional[sqlite3.Connection]:
    """Read-only connection to the unified DB."""
    if not UNIFIED_DB_PATH.exists():
        return None
    conn = sqlite3.connect(str(UNIFIED_DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _get_write_connection() -> sqlite3.Connection:
    """Read-write connection to the unified DB."""
    conn = sqlite3.connect(str(UNIFIED_DB_PATH))
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _get_kb_store():
    """Lazy-init Qdrant vector store."""
    global _kb_store
    if _kb_store is None:
        from lav.qdrant.store import InteractionVectorStore
        if QDRANT_URL:
            _kb_store = InteractionVectorStore(url=QDRANT_URL, collection=QDRANT_COLLECTION)
        else:
            QDRANT_DATA_DIR.mkdir(parents=True, exist_ok=True)
            _kb_store = InteractionVectorStore(data_path=QDRANT_DATA_DIR, collection=QDRANT_COLLECTION)
        _kb_store.ensure_collection()
    return _kb_store


# ── Auth ────────────────────────────────────────────────────

def _check_write_auth():
    """Check LAV_API_KEY is set for write operations."""
    key = os.environ.get("LAV_API_KEY", "")
    if not key:
        _die("LAV_API_KEY not set. Required for write operations.")


def _check_read_auth():
    """Check LAV_READ_API_KEY if configured."""
    expected = os.environ.get("LAV_READ_API_KEY", "")
    if not expected:
        return  # open access
    # For CLI, the key is in the env — nothing to pass
    # This check is a guard for when READ key is set but env is misconfigured


# ── Output ──────────────────────────────────────────────────

def _output(data, fmt="json"):
    """Format output to stdout."""
    if fmt == "json":
        json.dump(data, sys.stdout, indent=2, ensure_ascii=False, default=str)
        sys.stdout.write("\n")
    elif fmt == "table":
        _print_table(data)
    elif fmt == "brief":
        _print_brief(data)


def _print_table(data):
    """Print data as ASCII table."""
    if isinstance(data, dict):
        # Single record — print key: value
        for k, v in data.items():
            if isinstance(v, (list, dict)):
                print(f"{k}:")
                _print_table(v)
            else:
                print(f"  {k}: {v}")
        return

    if not data:
        print("(no results)")
        return

    if not isinstance(data, list):
        print(data)
        return

    if not isinstance(data[0], dict):
        for item in data:
            print(item)
        return

    # List of dicts — tabular
    cols = list(data[0].keys())
    widths = {c: len(c) for c in cols}
    rows = []
    for row in data:
        formatted = {}
        for c in cols:
            v = row.get(c)
            s = "" if v is None else str(v)
            if len(s) > 60:
                s = s[:57] + "..."
            formatted[c] = s
            widths[c] = max(widths[c], len(s))
        rows.append(formatted)

    header = "  ".join(c.upper().ljust(widths[c]) for c in cols)
    print(header)
    print("-" * len(header))
    for row in rows:
        print("  ".join(row[c].ljust(widths[c]) for c in cols))


def _print_brief(data):
    """One line per result."""
    if isinstance(data, dict):
        # Extract list from known wrapper keys
        for key in ("interactions", "results"):
            if key in data and isinstance(data[key], list):
                data = data[key]
                break
        else:
            # Interaction detail: show messages as brief transcript
            if "messages" in data and isinstance(data["messages"], list):
                interaction = data.get("interaction", {})
                sid = interaction.get("session_id", "")
                proj = interaction.get("project_name", "")
                ts = interaction.get("timestamp", "")[:16]
                print(f"# {sid}  {proj}  {ts}")
                for m in data["messages"]:
                    role = m.get("type", "?")
                    content = (m.get("content") or "")[:120]
                    content = content.replace("\n", " ")
                    print(f"  [{role}] {content}")
                return
            data = [data]
    if not isinstance(data, list):
        print(data)
        return
    for item in data:
        if isinstance(item, dict):
            # `lav kb search` results carry their fields inside `payload` (LAV-104).
            if isinstance(item.get("payload"), dict):
                item = {**item["payload"], **{k: v for k, v in item.items() if k != "payload"}}
            sid = item.get("session_id", "")
            ts = (item.get("timestamp") or "")[:16]
            proj = item.get("project_name", item.get("project", ""))
            summary = item.get("meta_summary") or item.get("summary") or item.get("display", "")
            if summary and len(summary) > 80:
                summary = summary[:77] + "..."
            # Full id: a truncated one cannot be passed to `lav show`.
            print(f"{ts}  {sid}  {proj or '-':<20}  {summary}")
        else:
            print(item)


def _die(msg, code=1):
    """Print error to stderr and exit."""
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


# ── Helpers ─────────────────────────────────────────────────

def _nonneg_int(value):
    """argparse type for counts where 0 is meaningful and negatives are not.

    Guards the LAV-78 backfill args: a bare `int` would let `--limit -1` through,
    and SQLite reads a negative LIMIT as "no limit" — i.e. the exact opposite of
    what the user asked for, in write mode. Fail loudly instead.

    LAV-79 wires it to the read path too (`lav search --limit`, `lav kb search
    --limit`): same hazard, milder blast radius — `lav search --limit -1` used to
    dump the whole table instead of erroring.
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"'{value}' is not an integer")
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {n}")
    return n


def _period_args(args):
    """--since/--until (and the legacy --start/--end aliases) -> UTC bounds (LAV-104)."""
    from lav.queries import parse_period_bound
    try:
        return (parse_period_bound(getattr(args, "since", None) or getattr(args, "start", None)),
                parse_period_bound(getattr(args, "until", None) or getattr(args, "end", None), end=True))
    except ValueError as e:
        _die(str(e))


def _resolve_name_to_id(conn, table, column, value):
    """Resolve a name (project, user) to its integer ID."""
    from lav.queries import run_query
    rows = run_query(conn, f"SELECT id FROM {table} WHERE {column} = ?", [value])
    return rows[0]["id"] if rows else None


# ── Commands ────────────────────────────────────────────────

def cmd_search(args):
    """Search interactions (FTS5)."""
    conn = _get_read_connection()
    if not conn:
        _die("No database. Run lav-parse first.")

    from lav.queries import get_interactions_list, parse_period_bound

    try:
        since, until = _period_args(args)
        project_id = _resolve_name_to_id(conn, "projects", "name", args.project) if args.project else None
        user_id = _resolve_name_to_id(conn, "users", "username", args.user) if args.user else None

        data = get_interactions_list(
            conn,
            project_id=project_id,
            user_id=user_id,
            search=args.query,
            since=since,
            until=until,
            origins=[o.strip() for o in args.origin.split(",")] if getattr(args, "origin", None) else None,
            limit=args.limit,
            grouped=False,  # search must surface every session (incl. slaves), not collapse to masters
        )
        _output(data, args.format)
    finally:
        conn.close()


def cmd_show(args):
    """Show full interaction transcript."""
    conn = _get_read_connection()
    if not conn:
        _die("No database. Run lav-parse first.")

    from lav.queries import get_interaction_detail

    try:
        data = get_interaction_detail(conn, args.session_id)
        if not data:
            _die(f"Interaction '{args.session_id}' not found")
        _output(data, args.format)
    finally:
        conn.close()


def cmd_day(args):
    """Day View bundle: per-session Gantt + worktime metrics for a single day."""
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", args.date or ""):
        _die("date must be YYYY-MM-DD")

    conn = _get_read_connection()
    if not conn:
        _die("No database. Run lav-parse first.")

    from lav.queries import get_day_bundle

    try:
        activity = args.analysis == "activity"
        filters = {"client_source": args.source}
        for name, table, column in (
            ("project", "projects", "name"),
            ("user", "users", "username"),
            ("host", "hosts", "hostname"),
        ):
            value = getattr(args, name)
            if value is not None:
                dimension_id = _resolve_name_to_id(conn, table, column, value) if value else None
                if activity and dimension_id is None:
                    _die(f"Unknown {name}: {value}")
                filters[f"{name}_id"] = dimension_id
        if activity:
            from lav.time_intelligence import get_activity_day

            try:
                bundle = get_activity_day(conn, args.date, tz=args.tz, **filters)
            except (ValueError, OverflowError) as exc:
                _die(str(exc))
        else:
            bundle = get_day_bundle(conn, args.date, **filters)
        if args.format == "brief":
            def clock(ts):
                if not activity:
                    return ts[11:19]
                from datetime import datetime
                from zoneinfo import ZoneInfo
                return datetime.fromisoformat(ts).astimezone(ZoneInfo(args.tz)).strftime("%H:%M:%S")

            # One line per session — easy diff vs golden
            for r in bundle["rows"]:
                print(f"{clock(r['start'])}  {clock(r['end'])}  "
                      f"{r['project_name']:<20}  msg={r['msg_count']:<4}  "
                      f"dur={r['duration_min']:.1f}m  {r['session_id'][:8]}")
            w = bundle["worktime"]
            m = bundle["meta"]
            print(f"\n{m['total_sessions']} sessions · {m['total_projects']} projects · "
                  f"{m['total_messages']} msgs · peak {bundle['peak_concurrency']}")
            print(f"active_wallclock = {w['active_wallclock_sec']/3600:.2f}h · "
                  f"assistant_wallclock = {w['assistant_wallclock_sec']/3600:.2f}h")
            if activity:
                analysis = bundle["analysis"]
                metrics = analysis["metrics"]
                print(f"{analysis['tz']} · {metrics['human_inputs']} human inputs · "
                      f"{metrics['agent_wallclock_sec']/3600:.2f}h agent wall time · "
                      f"{metrics['completions']} completions · {metrics['interruptions']} interruptions")
        else:
            _output(bundle, args.format)
    finally:
        conn.close()


def cmd_kb_search(args):
    """Semantic search in Qdrant KB."""
    try:
        store = _get_kb_store()
    except Exception as e:
        _die(f"KB not available: {e}")

    filters = {}
    if args.classification:
        filters["classification"] = args.classification
    if args.tags:
        filters["tags"] = [t.strip() for t in args.tags.split(",")]
    if args.project:
        filters["project"] = args.project

    session_ids = None
    if args.since or args.until:
        from lav.queries import period_session_ids
        since, until = _period_args(args)
        conn = _get_read_connection()
        if not conn:
            _die("No database. Run lav-parse first.")
        try:
            session_ids = period_session_ids(conn, since, until)
        finally:
            conn.close()

    results = store.search(args.query, limit=args.limit, filters=filters if filters else None,
                           session_ids=session_ids)
    out = [
        {"session_id": r.session_id, "score": r.score, "payload": r.payload}
        for r in results
    ]
    _output(out, args.format)


def cmd_kb_status(args):
    """Check if interaction is indexed in KB."""
    try:
        store = _get_kb_store()
    except Exception as e:
        _die(f"KB not available: {e}")

    indexed = store.is_indexed(args.session_id)
    payload = store.get(args.session_id) if indexed else None
    _output({"session_id": args.session_id, "indexed": indexed, "payload": payload}, args.format)


def cmd_kb_index(args):
    """Index an interaction into Qdrant KB."""
    _check_write_auth()

    try:
        store = _get_kb_store()
    except Exception as e:
        _die(f"KB not available: {e}")

    conn = _get_read_connection()
    if not conn:
        _die("No database. Run lav-parse first.")

    from lav.queries import get_interaction_detail
    try:
        data = get_interaction_detail(conn, args.session_id)
    finally:
        conn.close()

    if not data:
        _die(f"Interaction '{args.session_id}' not found in SQLite")

    conv = data["interaction"]
    messages = data["messages"]

    tag_list = [t.strip() for t in args.tags.split(",")] if args.tags else []
    metadata = json.loads(args.pre_metadata) if args.pre_metadata else None

    from lav.qdrant.indexer import InteractionIndexer
    indexer = InteractionIndexer(store)

    try:
        payload = indexer.index(
            session_id=args.session_id,
            messages=messages,
            project=conv.get("project_name", ""),
            timestamp=conv.get("timestamp", ""),
            user=conv.get("username", ""),
            custom_tags=tag_list if tag_list else None,
            pre_metadata=metadata,
        )
    except Exception as e:
        _die(f"Indexing failed: {e}")

    _output({"status": "indexed", "session_id": args.session_id, "payload": payload}, args.format)


def cmd_kb_remove(args):
    """Remove interaction from Qdrant KB."""
    _check_write_auth()

    try:
        store = _get_kb_store()
    except Exception as e:
        _die(f"KB not available: {e}")

    store.delete(args.session_id)
    _output({"status": "removed", "session_id": args.session_id}, args.format)


def cmd_kb_tags(args):
    """Update tags on an indexed interaction."""
    _check_write_auth()

    try:
        store = _get_kb_store()
    except Exception as e:
        _die(f"KB not available: {e}")

    if not store.is_indexed(args.session_id):
        _die(f"Interaction '{args.session_id}' not indexed. Use 'lav kb index' first.")

    tag_list = [t.strip() for t in args.tags.split(",")]
    store.update_tags(args.session_id, tag_list)
    _output({"status": "updated", "session_id": args.session_id, "tags": tag_list}, args.format)


def cmd_sync(args):
    """Trigger data sync/reparse."""
    _check_write_auth()

    from lav.server import sync_data

    result = sync_data(
        scope=args.scope,
        project=args.project,
        source=args.source,
        full=args.full,
    )
    _output(result, args.format)


def cmd_pricing(args):
    """Manage model pricing."""
    if args.action == "list":
        conn = _get_read_connection()
        if not conn:
            _die("No database. Run lav-parse first.")
        try:
            from lav.pricing import get_pricing
            rows = get_pricing(conn, model=args.model)
            _output(rows, args.format)
        finally:
            conn.close()

    elif args.action == "add":
        _check_write_auth()
        if not args.model or args.input_price is None or args.output_price is None or not args.from_date:
            _die("--model, --input, --output, and --from-date are required for 'add'")
        conn = _get_write_connection()
        try:
            from lav.pricing import upsert_pricing
            upsert_pricing(
                conn, model=args.model, input_price=args.input_price,
                output_price=args.output_price, from_date=args.from_date,
                provider=args.provider,
                cache_write=args.cache_write or 0,
                cache_read=args.cache_read or 0,
                to_date=args.to_date, notes=args.notes,
                **long_context_kwargs(args),
            )
            _output({"status": "added", "model": args.model, "from_date": args.from_date}, args.format)
        finally:
            conn.close()

    else:
        _die(f"Unknown pricing action '{args.action}'. Use 'list' or 'add'.")


# ── backfill: tool outcomes (LAV-78) ────────────────────────
#
# Why this exists: on the collector, rows arrive through the sync ingest guarded
# by NOT EXISTS, so an EXISTING row is never updated. A reparse on the agent
# therefore cannot heal the collector. This command rebuilds the outcome purely
# from data already sitting in the LOCAL DB (messages.content is a verbatim JSON
# passthrough of the source), so it runs identically and independently on both
# nodes — no reparse, no re-sync, no watermark touched.
#
# Auth posture: same as lav-classify — it writes to the LOCAL SQLite DB directly
# rather than calling the API, so no LAV_API_KEY is required.

# Only messages that actually carry the block we're after are fetched. instr()
# is an exact substring test (unlike LIKE, where the `_` in "tool_use" would act
# as a single-char wildcard). Note `"tool_use"` — quotes included — cannot match
# inside `"tool_use_id"`, so the two passes never overlap.
_BF_TOOL_USE_SQL = (
    "SELECT timestamp, content FROM messages "
    "WHERE session_id = ? AND project_id = ? AND instr(content, '\"tool_use\"') > 0 "
    "ORDER BY id"
)
_BF_TOOL_RESULT_SQL = (
    "SELECT timestamp, content FROM messages "
    "WHERE session_id = ? AND project_id = ? AND instr(content, '\"tool_use_id\"') > 0 "
    "ORDER BY id"
)


def _bf_table_columns(conn, table):
    """Column names of `table`, empty set when the table does not exist."""
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _bf_missing_columns(conn):
    """List of '<table>.<column>' outcome columns not present in this DB."""
    from lav.tool_outcomes import OUTCOME_COLUMNS
    missing = []
    for table, cols in OUTCOME_COLUMNS.items():
        present = _bf_table_columns(conn, table)
        if not present:
            missing.append(f"{table} (table absent)")
            continue
        missing.extend(f"{table}.{col}" for col, _type in cols if col not in present)
    return missing


def _bf_session_query(since, project, source, limit):
    """Build (sql, params) for the session sweep.

    Sessions come from `interactions` (one row per session_id+project_id) rather
    than from a DISTINCT over 595k messages. Ordered most-recent-first so
    --limit N means "the N most recent sessions".
    """
    placeholders = ",".join("?" * len(BACKFILL_UNSUPPORTED_SOURCES))
    where = [f"COALESCE(ss.source, '') NOT IN ({placeholders})"]
    params = list(BACKFILL_UNSUPPORTED_SOURCES)

    # The MAX(message timestamp) join is only paid for when --since is used.
    # Same "active since" definition as lav/backfill.py select_active_sessions.
    msg_join = ""
    if since:
        msg_join = (
            "LEFT JOIN (SELECT session_id, project_id, MAX(timestamp) AS last_msg_ts "
            "           FROM messages GROUP BY session_id, project_id) m "
            "  ON m.session_id = i.session_id AND m.project_id = i.project_id "
        )
        where.append("COALESCE(m.last_msg_ts, i.timestamp) >= ?")
        params.append(since)
    if project:
        where.append("p.name = ?")
        params.append(project)
    if source:
        where.append("COALESCE(ss.source, '') = ?")
        params.append(source)

    sql = (
        "SELECT i.session_id, i.project_id "
        "FROM interactions i "
        "JOIN projects p ON p.id = i.project_id "
        "LEFT JOIN session_sources ss "
        "  ON ss.session_id = i.session_id AND ss.project_id = i.project_id "
        + msg_join +
        "WHERE " + " AND ".join(where) + " "
        "ORDER BY i.timestamp DESC"
    )
    # `is not None`, NOT truthiness: --limit 0 must mean literally zero sessions
    # (SQLite honours LIMIT 0), while an omitted --limit stays unbounded. The
    # truthy form made `--limit 0` a full write-mode sweep. Negative values are
    # rejected at parse time (_nonneg_int) because SQLite reads LIMIT -1 as
    # "no limit".
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return sql, params


def _bf_unsupported_counts(conn):
    """Sessions + messages held by the sources that cannot be backfilled."""
    marks = ",".join("?" * len(BACKFILL_UNSUPPORTED_SOURCES))
    params = list(BACKFILL_UNSUPPORTED_SOURCES)
    out = {s: {"source": s, "sessions": 0, "messages": 0} for s in BACKFILL_UNSUPPORTED_SOURCES}
    try:
        for src, n in conn.execute(
            "SELECT ss.source, COUNT(*) FROM interactions i "
            "JOIN session_sources ss ON ss.session_id = i.session_id "
            "                       AND ss.project_id = i.project_id "
            f"WHERE ss.source IN ({marks}) GROUP BY ss.source", params
        ):
            out.setdefault(src, {"source": src, "sessions": 0, "messages": 0})["sessions"] = n
        for src, n in conn.execute(
            "SELECT ss.source, COUNT(*) FROM messages m "
            "JOIN session_sources ss ON ss.session_id = m.session_id "
            "                       AND ss.project_id = m.project_id "
            f"WHERE ss.source IN ({marks}) GROUP BY ss.source", params
        ):
            out.setdefault(src, {"source": src, "sessions": 0, "messages": 0})["messages"] = n
    except sqlite3.Error as e:
        print(f"[backfill] could not count unsupported sources: {e}", file=sys.stderr)
    for row in out.values():
        row["reason"] = ("messages.content holds rendered text, not raw JSON blocks"
                         if row["source"] == "claude_ai"
                         else "export carries no tool_result blocks")
    return [row for row in out.values() if row["sessions"] or row["messages"]]


def _bf_breakdown(conn):
    """Per-table is_error breakdown: 1 / 0 / NULL, plus correlation coverage."""
    from lav.tool_outcomes import TOOL_TABLES
    out = {}
    for table in TOOL_TABLES:
        try:
            row = conn.execute(
                "SELECT COUNT(*), "
                "       SUM(CASE WHEN is_error = 1 THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN is_error = 0 THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN is_error IS NULL THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN tool_call_id IS NOT NULL AND tool_call_id != '' "
                "                THEN 1 ELSE 0 END) "
                f"FROM {table}"
            ).fetchone()
        except sqlite3.Error as e:
            out[table] = {"error": str(e)}
            continue
        total, err, ok, unknown, correlated = (row[0] or 0, row[1] or 0, row[2] or 0,
                                               row[3] or 0, row[4] or 0)
        known = err + ok
        out[table] = {
            "rows": total,
            "is_error_1": err,
            "is_error_0": ok,
            "is_error_null": unknown,
            "with_tool_call_id": correlated,
            # NULL is never "assumed success": it is excluded from the denominator.
            "error_rate_pct": round(100.0 * err / known, 2) if known else None,
        }
    return out


def cmd_backfill(args):
    """Dispatch `lav backfill <subcommand>`."""
    if args.backfill_command == "tool-outcomes":
        return cmd_backfill_tool_outcomes(args)
    if args.backfill_command == "tool-kind":
        return cmd_backfill_tool_kind(args)
    if args.backfill_command == "claude-ai-outcomes":
        return cmd_backfill_claude_ai_outcomes(args)
    if args.backfill_command == "codex-titles":
        return cmd_backfill_codex_titles(args)
    if args.backfill_command == "titles":
        return cmd_backfill_titles(args)
    if args.backfill_command == "origin":
        return cmd_backfill_origin(args)
    if args.backfill_command == "cache-ttl":
        return cmd_backfill_cache_ttl(args)
    if args.backfill_command == "codex-roles":
        return cmd_backfill_codex_roles(args)
    _die(f"Unknown backfill subcommand '{args.backfill_command}'.")


def cmd_backfill_codex_roles(args):
    """LAV-109: retype Codex "developer" messages stored as "user" before LAV-109.

    The role is not in the DB (content is text only), so this re-reads the rollouts
    still on disk, plain and zstd-compressed, recomputes each developer message's
    uuid (codex_message_uuid, the parser's own) and retypes the matching rows. The
    collector holds the agent's rows but not its rollouts: --dump-map on the agent,
    copy the file, --map on the collector. Then `lav backfill titles` re-derives the
    titles from the retyped messages, on every node.
    """
    from lav.config import get_codex_sessions_dirs
    from lav.parsers.jsonl import (MESSAGE_TYPE_DEVELOPER, codex_message_uuid, codex_rollout_files,
                                   init_db, iter_codex_rollout, zstd_unavailable_files)

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    t0 = time.time()
    files = codex_rollout_files(get_codex_sessions_dirs(), include_compressed=True)
    uuids = set()
    for path in files:
        for event in iter_codex_rollout(path):
            payload = event.get("payload")
            if (event.get("type") == "response_item" and isinstance(payload, dict)
                    and payload.get("type") == "message"
                    and payload.get("role") == MESSAGE_TYPE_DEVELOPER):
                uuids.add(codex_message_uuid(event.get("timestamp", ""), payload))
    from_rollouts = len(uuids)
    for path in args.map or []:
        uuids.update(json.loads(Path(path).expanduser().read_text()).get("developer_uuids") or [])
    if args.dump_map:
        Path(args.dump_map).expanduser().write_text(json.dumps({"developer_uuids": sorted(uuids)}))

    conn = init_db(db_path)
    try:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS lav109_dev (uuid TEXT PRIMARY KEY)")
        conn.execute("DELETE FROM lav109_dev")
        conn.executemany("INSERT OR IGNORE INTO lav109_dev (uuid) VALUES (?)", [(u,) for u in uuids])
        where = ("type = 'user' AND session_id LIKE 'codex:%' "
                 "AND uuid IN (SELECT uuid FROM lav109_dev)")
        todo_rows, todo_sessions = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT session_id) FROM messages WHERE {where}").fetchone()
        if not args.dry_run and todo_rows:
            conn.execute(f"UPDATE messages SET type = ? WHERE {where}", (MESSAGE_TYPE_DEVELOPER,))
        conn.commit()
        typed = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE type = ? AND session_id LIKE 'codex:%'",
            (MESSAGE_TYPE_DEVELOPER,)).fetchone()[0]
    finally:
        conn.close()
    result = {
        "status": "DRY-RUN" if args.dry_run else "APPLIED",
        "rollouts_read": len(files),
        "rollouts_skipped_no_zstd": zstd_unavailable_files(),
        "developer_messages_in_rollouts": from_rollouts,
        "developer_uuids_total": len(uuids),
        "rows_retyped": todo_rows,
        "sessions_touched": todo_sessions,
        "developer_rows_now": typed,
        "next": "lav backfill titles",
        "seconds": round(time.time() - t0, 1),
    }
    if args.format == "brief":
        print(" ".join(f"{k}={v}" for k, v in result.items()))
    else:
        _output(result, args.format)


# LAV-83. Contract with lav/parsers/claude_ai.py:_render_content_block, which
# writes exactly these two lines into messages.content:
#     \n--- tool_use: {name} ---\n{payload}\n
#     \n--- tool_result: {name} ({ok|error}) ---\n{body}\n
# If that renderer's format ever changes, this regex silently matches nothing and
# coverage drops to zero with no error — hence the `markers_seen` counter in the
# output, which is 0 exactly when the contract has broken. Anchored whole-line
# (MULTILINE) so a transcript pasted INTO a conversation cannot match mid-line.
_CLAUDE_AI_MARKER_RE = re.compile(
    r"^--- tool_(use|result): (.+?)(?: \((ok|error)\))? ---$", re.MULTILINE)


def _claude_ai_normalize_tool(name):
    """`<integration>:<tool>` -> `<tool>`.

    The claude.ai export renders result names qualified by their integration
    ('Control your Mac:osascript', 'playwright:playwright_console_logs',
    'wix:CallWixSiteAPI') while the tool_use side and the mcp_tool_calls row hold
    the bare name. Measured: without this, pairing drops from 6.921/6.921 to
    6.206/6.921.
    """
    return (name or "").split(":")[-1].strip()


def _claude_ai_pair_outcomes(rows):
    """Pair rendered tool_use/tool_result markers -> {(tool, rank): is_error}.

    `rows` is the session's messages.content in insertion order — which IS
    conversation order, because claude_ai.py walks chat_messages in order.

    A FIFO of open tool_use ranks PER NORMALISED NAME, popped oldest-first by
    each result. Counting results per name instead (the obvious approach) scores
    6.206/6.921; this scores 6.921/6.921 with zero orphans, because it survives
    interleaved calls of different tools.

    `rank` is the 0-based ordinal of that tool_use among calls of the same tool
    in this session, which is exactly how the rows were inserted.
    """
    open_calls = {}      # normalised tool -> [rank, ...] still awaiting a result
    next_rank = {}       # normalised tool -> next ordinal to hand out
    outcomes = {}
    markers = 0
    orphans = 0
    for content in rows:
        if not content:
            continue
        for kind, raw_name, status in _CLAUDE_AI_MARKER_RE.findall(content):
            name = _claude_ai_normalize_tool(raw_name)
            if not name:
                continue
            markers += 1
            if kind == "use":
                rank = next_rank.get(name, 0)
                next_rank[name] = rank + 1
                open_calls.setdefault(name, []).append(rank)
            else:
                queue = open_calls.get(name)
                if not queue:
                    orphans += 1
                    continue
                rank = queue.pop(0)
                # The renderer emits "(ok)" when the key is absent, which is the
                # LAV-78 rule: absence of is_error means success. So `error` ->
                # 1 and everything else -> 0; NEVER NULL here, a result WAS seen.
                outcomes[(name, rank)] = 1 if status == "error" else 0
    return outcomes, markers, orphans


def cmd_backfill_claude_ai_outcomes(args):
    """LAV-83: recover claude.ai is_error from the markers already in messages.

    lav/parsers/claude_ai.py reads `is_error` off every tool_result block and
    uses it ONLY to render "(ok)"/"(error)" into the message text; the
    mcp_tool_calls INSERT never stores it. So the outcome of every claude.ai tool
    call is sitting in the database as prose, in a column no query can aggregate.

    This reads it back out. No new export is needed — which matters, because the
    original data-*-batch-0000 folder no longer exists on either machine.

    Purely local, no watermark, no sync: run it on EACH node. Not suitable for
    utils/services/lav-parser.sh — it is a one-shot over a static export, not a
    per-cycle heal. Safe (and necessary) to re-run after
    `lav-parse-claude-ai --full`, which deletes and re-inserts the rows.
    """
    db_path = Path(args.db) if getattr(args, "db", None) else UNIFIED_DB_PATH
    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")

    dry_run = bool(getattr(args, "dry_run", False))
    limit = getattr(args, "limit", None)

    conn = sqlite3.connect(str(db_path))
    try:
        if "is_error" not in _bf_table_columns(conn, "mcp_tool_calls"):
            _die("mcp_tool_calls.is_error does not exist. Run lav-parse (or "
                 "lav-server) once so init_db() applies the LAV-78 migration.")

        sql = ("SELECT DISTINCT session_id, project_id FROM mcp_tool_calls "
               "WHERE session_id LIKE 'claudeai:%' ORDER BY session_id")
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        sessions = conn.execute(sql).fetchall()

        stats = {
            "sessions_scanned": 0,
            "markers_seen": 0,
            "results_orphaned": 0,
            "rows_stamped": 0,
            "errors_recovered": 0,
            "unmatched_rank": 0,
            "sessions_failed": 0,
        }
        mode = "DRY RUN (all changes rolled back)" if dry_run else "WRITING"
        print(f"[backfill] {mode} — {len(sessions)} claude.ai sessions on {db_path}",
              file=sys.stderr)

        for session_id, project_id in sessions:
            stats["sessions_scanned"] += 1
            try:
                contents = [r[0] for r in conn.execute(
                    "SELECT content FROM messages WHERE session_id = ? AND project_id = ? "
                    "ORDER BY id", (session_id, project_id))]
                outcomes, markers, orphans = _claude_ai_pair_outcomes(contents)
                stats["markers_seen"] += markers
                stats["results_orphaned"] += orphans
                if not outcomes:
                    continue

                # Row ids per tool, in insertion order — the same order the
                # renderer walked the content blocks, so ordinal N here is the
                # call the Nth marker described.
                ids_by_tool = {}
                for tool_name, row_id in conn.execute(
                        "SELECT tool_name, id FROM mcp_tool_calls "
                        "WHERE session_id = ? AND project_id = ? ORDER BY timestamp, id",
                        (session_id, project_id)):
                    ids_by_tool.setdefault(_claude_ai_normalize_tool(tool_name), []).append(row_id)

                for (tool, rank), is_error in outcomes.items():
                    ids = ids_by_tool.get(tool)
                    if not ids or rank >= len(ids):
                        # More markers than rows: a transcript quoted inside the
                        # conversation, or a call whose row was never written.
                        # Counted, never guessed at.
                        stats["unmatched_rank"] += 1
                        continue
                    n = conn.execute(
                        "UPDATE mcp_tool_calls SET is_error = ? "
                        "WHERE id = ? AND is_error IS NULL",
                        (is_error, ids[rank])).rowcount
                    stats["rows_stamped"] += n
                    if n and is_error:
                        stats["errors_recovered"] += n
            except Exception as e:
                stats["sessions_failed"] += 1
                print(f"[backfill] session {session_id} failed: {e}", file=sys.stderr)
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                continue

            if dry_run:
                conn.rollback()
            else:
                conn.commit()

        if stats["markers_seen"] == 0 and sessions:
            # The renderer contract broke (or these sessions predate it). Say so
            # loudly: silently stamping nothing looks identical to success.
            print("[backfill] WARNING: 0 markers found. The '--- tool_result: ...' "
                  "format in lav/parsers/claude_ai.py may have changed.", file=sys.stderr)

        remaining = conn.execute(
            "SELECT COUNT(*) FROM mcp_tool_calls "
            "WHERE session_id LIKE 'claudeai:%' AND is_error IS NULL").fetchone()[0]
    finally:
        conn.close()

    stats["still_unmeasured"] = remaining
    stats["dry_run"] = dry_run
    _output(stats, args.format)


def cmd_backfill_tool_kind(args):
    """LAV-85: (re)derive mcp_tool_calls.kind on the local DB.

    Normally redundant — _migrate_add_tool_kind() already derives `kind` for every
    row on every init_db(), i.e. on every parse and every server start, on every
    node. This command exists for the one case the migration deliberately cannot
    handle: the migration only ever FILLS BLANKS, so editing
    tool_outcomes.CLAUDE_AI_BUILTIN_TOOLS has no effect on rows already
    classified. `--reclassify` blanks the column first, which is the only way to
    apply an edited whitelist to history.
    """
    from lav.parsers.jsonl import init_db, _migrate_add_tool_kind
    from lav.tool_outcomes import TOOL_KIND_BUILTIN_HOST, TOOL_KIND_MCP

    db_path = Path(args.db) if getattr(args, "db", None) else UNIFIED_DB_PATH
    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")

    conn = sqlite3.connect(str(db_path))
    try:
        if "kind" not in _bf_table_columns(conn, "mcp_tool_calls"):
            # init_db() would add it, but silently doing schema work under a
            # command the user asked to *reclassify* would hide a half-migrated DB.
            _die("mcp_tool_calls.kind does not exist. Run lav-parse (or lav-server) "
                 "once so init_db() applies the LAV-85 migration, then re-run this.")

        before = dict(conn.execute(
            "SELECT COALESCE(kind, ''), COUNT(*) FROM mcp_tool_calls GROUP BY 1").fetchall())

        if getattr(args, "reclassify", False):
            if getattr(args, "dry_run", False):
                # No cheap way to preview without writing: the classification is a
                # Python function over 3 columns. Say so instead of pretending.
                _output({"dry_run": True, "reclassify": True,
                         "note": "--dry-run with --reclassify reports the current "
                                 "distribution only; re-run without --dry-run to apply.",
                         "before": before}, args.format)
                return
            conn.execute("UPDATE mcp_tool_calls SET kind = ''")
            conn.commit()

        _migrate_add_tool_kind(conn)

        after = dict(conn.execute(
            "SELECT COALESCE(kind, ''), COUNT(*) FROM mcp_tool_calls GROUP BY 1").fetchall())
    finally:
        conn.close()

    _output({
        "db": str(db_path),
        "reclassify": bool(getattr(args, "reclassify", False)),
        "before": before,
        "after": after,
        # tool_kind() is total, so anything left at '' means the derivation did not
        # finish — a real failure, not an "unknown" bucket.
        "unclassified": after.get("", 0),
        "kinds": [TOOL_KIND_MCP, TOOL_KIND_BUILTIN_HOST],
    }, args.format)


def _scan_cache_1h(roots) -> dict:
    """{api_message_id: 1-hour cache-write tokens} from every transcript under roots."""
    from lav.parsers.jsonl import cache_1h_tokens

    found = {}
    for root in roots:
        for dirpath, _, names in os.walk(root):
            for name in names:
                if not name.endswith(".jsonl"):
                    continue
                try:
                    fh = open(os.path.join(dirpath, name), encoding="utf-8", errors="replace")
                except OSError:
                    continue
                with fh:
                    for line in fh:
                        if '"ephemeral_1h_input_tokens"' not in line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
                        tokens = cache_1h_tokens(msg.get("usage") or {})
                        if tokens and msg.get("id"):
                            found[msg["id"]] = tokens
    return found


# ── LAV-104: titles, origin signals, origin counts ──────────

# Sources whose title comes from update_interaction(); chatgpt and claude_ai keep
# the title their export gives them.
_TITLE_BACKFILL_SOURCE_SQL = "COALESCE(ss.source, '') NOT IN ('chatgpt', 'claude_ai')"


def _looks_injected(text) -> bool:
    """A title that is still a wrapper. One predicate for before AND after."""
    from lav.parsers.jsonl import _INJECTED_TEXT_PREFIXES
    t = (text or "").lstrip()
    return bool(t) and (t.startswith("<") or t.startswith(_INJECTED_TEXT_PREFIXES))


def cmd_backfill_titles(args):
    """LAV-104: re-derive `display` from `messages` with the current wrapper rules.

    Local DB only and identical on every node: the title comes from the session's
    own messages, which both nodes hold. `summary` is rewritten only when it is
    itself a wrapper; a title from the transcript (ai-title, custom-title) stays.
    """
    from lav.parsers.jsonl import derive_display, init_db, smart_title

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    t0 = time.time()
    conn = init_db(db_path)
    try:
        rows = conn.execute(f"""
            SELECT c.session_id, c.project_id, c.display, c.summary
            FROM interactions c {_join_ss_sql()}
            WHERE {_TITLE_BACKFILL_SOURCE_SQL}
        """).fetchall()
        before = sum(1 for r in rows if _looks_injected(r[2]))
        updates = []
        for sid, pid, old_display, old_summary in rows:
            new_display = (derive_display(conn, sid, pid) or "")[:200]
            if not new_display or new_display == (old_display or ""):
                continue
            new_summary = smart_title(new_display) if _looks_injected(old_summary) or not old_summary else old_summary
            updates.append((new_display, new_summary, sid, pid))
        if not args.dry_run and updates:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("UPDATE interactions SET display = ?, summary = ? "
                             "WHERE session_id = ? AND project_id = ?", updates)
            conn.commit()
        after_rows = {(u[2], u[3]): u[0] for u in updates}
        after = sum(1 for sid, pid, d, _ in rows if _looks_injected(after_rows.get((sid, pid), d)))
    finally:
        conn.close()
    result = {
        "status": "DRY-RUN" if args.dry_run else "APPLIED",
        "sessions_checked": len(rows),
        "titles_changed": len(updates),
        "injected_titles_before": before,
        "injected_titles_after": after,
        "injected_pct_after": round(100.0 * after / len(rows), 2) if rows else 0.0,
        "seconds": round(time.time() - t0, 1),
    }
    if args.show and updates:
        result["sample"] = [u[0][:100] for u in updates[: args.show]]
    _output(result, args.format) if args.format != "brief" else print(
        " ".join(f"{k}={v}" for k, v in result.items() if k != "sample"))


def _join_ss_sql():
    return ("LEFT JOIN session_sources ss ON ss.session_id = c.session_id "
            "AND ss.project_id = c.project_id")


def _scan_entrypoints(roots):
    """{session_id: entrypoint} from Claude Code transcripts. Subagent files are
    keyed by the parser's synthetic id <parent>::agent-<agentId> (LAV-66)."""
    out = {}
    for root in roots:
        for path in Path(root).rglob("*.jsonl"):
            try:
                with open(path, errors="replace") as fh:
                    for line in fh:
                        if '"entrypoint"' not in line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        ep, sid = rec.get("entrypoint"), rec.get("sessionId")
                        if not ep or not sid:
                            continue
                        if path.name.startswith("agent-"):
                            agent = rec.get("agentId") or path.stem[len("agent-"):]
                            if agent and "::agent-" not in sid:
                                sid = f"{sid}::agent-{agent}"
                        out.setdefault(sid, ep)
                        break
            except OSError:
                continue
    return out


def cmd_backfill_origin(args):
    """LAV-104: fill session_sources.entrypoint (and Codex meta_json) on old rows.

    The entrypoint is only in the transcripts, which stay on the node where the
    session ran; the sync never updates an existing row. So: run it on each node,
    `--dump-map FILE` on the agent, copy the file, `--map FILE` on the collector.
    The map also carries meta_json (it marks Codex guardians), which the collector
    never received before LAV-104.
    """
    from lav.config import get_claude_projects_dirs
    from lav.parsers.jsonl import init_db
    from lav import queries

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    t0 = time.time()
    entry = _scan_entrypoints(get_claude_projects_dirs(include_desktop_hint=False))
    meta = {}
    for path in args.map or []:
        data = json.loads(Path(path).expanduser().read_text())
        for k, v in (data.get("entrypoint") or {}).items():
            entry.setdefault(k, v)
        for k, v in (data.get("meta_json") or {}).items():
            meta.setdefault(k, v)

    conn = init_db(db_path)  # adds the column
    try:
        if args.dump_map:
            local_meta = dict(conn.execute(
                "SELECT session_id, meta_json FROM session_sources WHERE meta_json IS NOT NULL"
            ).fetchall())
            local_entry = dict(conn.execute(
                "SELECT session_id, entrypoint FROM session_sources WHERE COALESCE(entrypoint, '') != ''"
            ).fetchall())
            Path(args.dump_map).expanduser().write_text(json.dumps(
                {"entrypoint": {**local_entry, **entry}, "meta_json": {**meta, **local_meta}}))
        todo_e = conn.execute("SELECT session_id, project_id FROM session_sources "
                              "WHERE COALESCE(entrypoint, '') = ''").fetchall()
        upd_e = [(entry[sid], sid, pid) for sid, pid in todo_e if sid in entry]
        todo_m = conn.execute("SELECT session_id, project_id FROM session_sources "
                              "WHERE meta_json IS NULL").fetchall()
        upd_m = [(meta[sid], sid, pid) for sid, pid in todo_m if sid in meta]
        if not args.dry_run and (upd_e or upd_m):
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("UPDATE session_sources SET entrypoint = ? "
                             "WHERE session_id = ? AND project_id = ? AND COALESCE(entrypoint, '') = ''", upd_e)
            conn.executemany("UPDATE session_sources SET meta_json = ? "
                             "WHERE session_id = ? AND project_id = ? AND meta_json IS NULL", upd_m)
            conn.commit()
        counts = queries.origin_counts(conn, queries.parse_period_bound("30d"), None)
    finally:
        conn.close()
    result = {
        "status": "DRY-RUN" if args.dry_run else "APPLIED",
        "transcripts_with_entrypoint": len(entry),
        "entrypoint_rows_updated": len(upd_e),
        "meta_json_rows_updated": len(upd_m),
        "origin_last_30d_top_level": counts["totals"],
        "seconds": round(time.time() - t0, 1),
    }
    if args.format == "brief":
        print(" ".join(f"{k}={v}" for k, v in result.items()))
    else:
        _output(result, args.format)


def cmd_origins(args):
    """LAV-104: sessions per origin class (and source) in a period."""
    from lav import queries
    conn = _get_read_connection()
    if not conn:
        _die("No database. Run lav-parse first.")
    try:
        since, until = _period_args(args)
        data = queries.origin_counts(conn, since, until, top_level=not args.all_sessions)
    finally:
        conn.close()
    if args.format == "brief":
        print("  ".join(f"{k}={v}" for k, v in sorted(data["totals"].items())) + f"  total={data['total']}")
    else:
        _output(data, args.format)


def cmd_backfill_cache_ttl(args):
    """LAV-96: fill token_usage.cache_creation_1h_tokens on rows parsed before it.

    The split lives only in the transcripts (usage.cache_creation), so this re-reads
    them: Claude Code projects, Cowork audit logs, cowork_remote sessions. Matched by
    api_message_id, only rows still at 0 are touched: idempotent.

    The collector holds the agent's rows but not its transcripts, and the sync never
    updates an existing row. So: `--dump-map FILE` on the agent, copy the file over,
    `--map FILE` on the collector (it also reads its own transcripts).
    """
    from lav.config import (COWORK_REMOTE_SESSIONS_DIR, get_claude_projects_dirs,
                            get_cowork_sessions_dirs)
    from lav.parsers.jsonl import init_db

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    roots = [*get_claude_projects_dirs(include_desktop_hint=False), *get_cowork_sessions_dirs()]
    if COWORK_REMOTE_SESSIONS_DIR.is_dir():
        roots.append(COWORK_REMOTE_SESSIONS_DIR)
    t0 = time.time()
    mapping = _scan_cache_1h(roots)
    for path in args.map or []:
        mapping.update({k: int(v) for k, v in json.loads(Path(path).expanduser().read_text()).items()})
    if args.dump_map:
        Path(args.dump_map).expanduser().write_text(json.dumps(mapping))

    conn = init_db(db_path)  # runs the column migration
    try:
        todo = conn.execute(
            "SELECT id, api_message_id FROM token_usage WHERE cache_creation_tokens > 0 "
            "AND COALESCE(cache_creation_1h_tokens, 0) = 0 AND api_message_id != ''"
        ).fetchall()
        updates = [(mapping[mid], rid) for rid, mid in todo if mid in mapping]
        if not args.dry_run:
            conn.executemany("UPDATE token_usage SET cache_creation_1h_tokens = ? WHERE id = ?", updates)
            conn.commit()
        left = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(cache_creation_tokens), 0) FROM token_usage "
            "WHERE cache_creation_tokens > 0 AND COALESCE(cache_creation_1h_tokens, 0) = 0"
        ).fetchone()
    finally:
        conn.close()
    result = {
        "status": "DRY-RUN" if args.dry_run else "APPLIED",
        "transcript_messages_with_1h": len(mapping),
        "rows_without_split": len(todo),
        "rows_updated": len(updates),
        # 5-minute writes, or rows whose transcript is gone: both stay at the 5m price.
        "rows_still_5m_priced": left[0],
        "cache_write_tokens_still_5m_priced": left[1],
        "seconds": round(time.time() - t0, 1),
    }
    if args.format == "brief":
        print(" ".join(f"{k}={v}" for k, v in result.items()))
    else:
        _output(result, args.format)


def cmd_backfill_codex_titles(args):
    """LAV-91: rewrite display/summary of past Codex interactions.

    Two independent repairs, both operating on rows already in the local DB —
    no reparse, no rollout file is read:

    1. `display` is re-derived from `messages`, now that strip_system_tags()
       knows Codex's injected wrappers. This works for EVERY Codex session,
       including those whose rollout file Codex has since deleted.
    2. `summary` is taken from Codex's own state DB when the thread is there.

    Local DB only, like every other backfill — run it on each node. And note the
    asymmetry that makes this command's --state-db necessary: Codex's state DB
    never leaves its host, so the collector cannot resolve the agent's threads
    on its own (0 of 235 macChia sessions resolve against miniMacs' state DB).
    Copy the agent's state_<N>.sqlite over and point --state-db at it.
    """
    from lav.parsers.jsonl import (
        init_db, update_interaction, load_codex_thread_titles, codex_title_for,
    )

    db_path = Path(args.db) if getattr(args, "db", None) else UNIFIED_DB_PATH
    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")

    # LAV-91: repeatable, because a collector needs the titles of EVERY node in
    # ONE pass. Two sequential runs do not compose: the second re-derives the
    # summary of every session its own state DB does not know, wiping the titles
    # the first run just wrote. Earlier paths win on conflict.
    state_dbs = getattr(args, "state_db", None) or [None]
    titles = {}
    for one in state_dbs:
        for k, v in load_codex_thread_titles(one).items():
            titles.setdefault(k, v)
    if not titles:
        # Not fatal: repair 1 still runs and fixes display for every row. But it
        # is the difference between "titles from Codex" and "titles guessed from
        # text", so it must not scroll by silently.
        print("[backfill] WARNING: no Codex thread titles loaded — summaries will be "
              "derived from message text only. Pass --state-db to point at a state_<N>.sqlite "
              "(including one copied from another machine).", file=sys.stderr)

    conn = sqlite3.connect(str(db_path))
    # The scheduled lav-parse holds a write lock for minutes at a time, and
    # update_interaction() SWALLOWS sqlite3.Error (it prints and moves on), so
    # without this every row silently no-ops and the run still reports failed=0.
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        # Claim the write lock UP FRONT rather than inferring the lock later from
        # "0 rows changed" — that inference cannot tell a locked DB from an
        # already-clean one, and got it wrong in both directions.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as e:
        conn.close()
        _die(f"{db_path} is locked by another process ({e}). The scheduled lav-parse "
             f"or lav-server holds it; re-run when it is idle. Nothing was written.")
    try:
        rows = conn.execute("""
            SELECT i.session_id, i.project_id, i.user_id, i.host_id,
                   COALESCE(NULLIF(i.project, ''), p.name, '') AS project_name,
                   i.display, i.summary, i.parent_session_id, i.agent_id
            FROM interactions i
            LEFT JOIN projects p ON p.id = i.project_id
            WHERE i.session_id LIKE 'codex:%'
            ORDER BY i.timestamp ASC
        """).fetchall()

        stats = {"scanned": 0, "titled_from_codex": 0, "changed": 0, "failed": 0}
        before_broken = 0
        samples = []

        for (session_id, project_id, user_id, host_id, project_name, old_display, old_summary,
             parent_session_id, agent_id) in rows:
            stats["scanned"] += 1
            if _bf_looks_injected(old_summary) or _bf_looks_injected(old_display):
                before_broken += 1
            title = codex_title_for(titles, session_id)
            if title:
                stats["titled_from_codex"] += 1
            try:
                # LAV-99: update_interaction() rewrites the whole row, so a Codex
                # subagent would lose its parent link, and its label, here.
                update_interaction(session_id, project_name, conn, project_id,
                                   user_id, host_id, summary=title or agent_id,
                                   parent_session_id=parent_session_id, agent_id=agent_id)
            except Exception as e:  # noqa: BLE001 - one bad row must not stop the pass
                stats["failed"] += 1
                print(f"[backfill] {session_id} failed: {e}", file=sys.stderr)
                continue
            new = conn.execute(
                "SELECT display, summary FROM interactions WHERE session_id = ? AND project_id = ?",
                (session_id, project_id)).fetchone()
            if new and (new[0] != old_display or new[1] != old_summary):
                stats["changed"] += 1
                if len(samples) < 5:
                    samples.append({"session_id": session_id,
                                    "before": (old_summary or "")[:60],
                                    "after": (new[1] or "")[:60]})

        after_broken = conn.execute("""
            SELECT COUNT(*) FROM interactions
            WHERE session_id LIKE 'codex:%' AND (
                TRIM(COALESCE(summary, '')) LIKE '<%' OR TRIM(COALESCE(display, '')) LIKE '<%')
        """).fetchone()[0]

        if getattr(args, "dry_run", False):
            conn.rollback()
        else:
            conn.commit()
    finally:
        conn.close()

    _output({
        "db": str(db_path),
        "state_db": [str(d) for d in state_dbs if d] or "(auto-discovered)",
        "dry_run": bool(getattr(args, "dry_run", False)),
        "codex_titles_loaded": len(titles),
        "sessions_scanned": stats["scanned"],
        "titled_from_codex": stats["titled_from_codex"],
        "rows_changed": stats["changed"],
        "failed": stats["failed"],
        "injected_titles_before": before_broken,
        # Read this one: it is the residual. Non-zero after a real (non-dry) run
        # means a wrapper is being missed and _CODEX_SYSTEM_TAG_NAMES needs it.
        "injected_titles_after": after_broken,
        "samples": samples,
    }, args.format)


def _bf_looks_injected(text) -> bool:
    """True when a stored title is one of Codex's injected blocks, not a message."""
    from lav.parsers.jsonl import _INJECTED_TEXT_PREFIXES
    t = (text or "").strip()
    return bool(t) and (t.startswith("<") or t.startswith(_INJECTED_TEXT_PREFIXES))


def cmd_backfill_tool_outcomes(args):
    """Reconstruct tool_call_id / is_error / duration_ms / error_text / exit_code
    from messages.content, in place, on the local DB."""
    from lav.tool_outcomes import (
        apply_tool_outcome,
        apply_workflow_id,
        iter_content_blocks,
        outcome_from_tool_result,
        stamp_tool_call_id,
        workflow_id_from_tool_result,
    )

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    dry_run = bool(args.dry_run)

    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")

    if dry_run:
        # Strictly no writes: skip init_db (which would apply DDL) and open a
        # plain connection whose transactions are always rolled back.
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA busy_timeout=5000")
    else:
        # init_db is idempotent and carries the LAV-78 migration; honouring --db
        # here is what makes the command runnable against a copy.
        from lav.parsers.jsonl import init_db
        conn = init_db(db_path)

    try:
        missing = _bf_missing_columns(conn)
        if missing:
            hint = ("run without --dry-run (init_db applies the migration) "
                    if dry_run else "the LAV-78 migration did not apply ")
            _die(f"outcome columns missing on {db_path}: {', '.join(missing)} — {hint}")

        skipped = _bf_unsupported_counts(conn)
        for row in skipped:
            print(f"[backfill] SKIP source={row['source']}: {row['sessions']} sessions / "
                  f"{row['messages']} messages cannot be backfilled "
                  f"({row['reason']})", file=sys.stderr)

        if args.source and args.source in BACKFILL_UNSUPPORTED_SOURCES:
            result = {
                "db": str(db_path), "dry_run": dry_run, "status": "nothing to do",
                "filters": {"since": args.since, "project": args.project,
                            "source": args.source, "limit": args.limit},
                "skipped_sources": skipped,
                "sessions_scanned": 0,
            }
            _output(result, args.format)
            return

        sql, params = _bf_session_query(args.since, args.project, args.source, args.limit)
        sessions = conn.execute(sql, params).fetchall()

        total_sessions = len(sessions)
        # Same `is not None` rule as --limit: --progress-every 0 means "no
        # progress lines" (the only sane reading of zero), not "fall back to
        # 200". Negatives are rejected at parse time by _nonneg_int.
        every = 200 if args.progress_every is None else args.progress_every
        mode = "DRY RUN (all changes rolled back)" if dry_run else "WRITING"
        print(f"[backfill] {mode} — {total_sessions} sessions on {db_path}", file=sys.stderr)

        stats = {
            "sessions_scanned": 0,
            "sessions_with_tool_calls": 0,
            "tool_use_blocks": 0,
            "rows_stamped": 0,
            "tool_result_blocks": 0,
            "outcome_rows_updated": 0,
            "tool_results_unmatched": 0,
            "workflow_ids_stamped": 0,   # LAV-82
            "sessions_failed": 0,
        }
        t0 = time.time()

        for session_id, project_id in sessions:
            stats["sessions_scanned"] += 1
            touched = 0
            try:
                # ── pass 1: tool_use -> stamp the correlation id ────────────
                # MUST fully precede pass 2 for this session, otherwise the
                # UPDATE in pass 2 has no tool_call_id to match on.
                for ts, content in conn.execute(_BF_TOOL_USE_SQL, (session_id, project_id)):
                    for block in iter_content_blocks(content):
                        if block.get("type") != "tool_use":
                            continue
                        # messages.content is a verbatim passthrough of the
                        # source: never assume a field has the expected type.
                        call_id = block.get("id")
                        name = block.get("name")
                        if not isinstance(call_id, str) or not call_id:
                            continue
                        if not isinstance(name, str) or not name:
                            continue
                        stats["tool_use_blocks"] += 1
                        n = stamp_tool_call_id(
                            conn, session_id, project_id, ts,
                            name, block.get("input") or {}, call_id,
                        )
                        stats["rows_stamped"] += n
                        touched += n

                # ── pass 2: tool_result -> write the outcome ────────────────
                for ts, content in conn.execute(_BF_TOOL_RESULT_SQL, (session_id, project_id)):
                    for block in iter_content_blocks(content):
                        if block.get("type") != "tool_result":
                            continue
                        call_id = block.get("tool_use_id")
                        if not isinstance(call_id, str) or not call_id:
                            continue
                        stats["tool_result_blocks"] += 1
                        n = apply_tool_outcome(
                            conn, session_id, project_id, call_id,
                            outcome_from_tool_result(block), ts,
                        )
                        stats["outcome_rows_updated"] += n
                        touched += n
                        # LAV-82: recover the wf_ cohort id from the Workflow
                        # tool_result. This is what makes history reconstructable
                        # on BOTH nodes with no reparse and no sync — the parent's
                        # tool_use never knew the id, but its result announces it
                        # ("Transcript dir: .../subagents/workflows/wf_<id>") and
                        # tool_call_id carries it home. Counted separately: it is
                        # not an outcome, and folding it into n would make an
                        # unmatched result look matched.
                        wf = workflow_id_from_tool_result(block)
                        if wf:
                            w = apply_workflow_id(conn, session_id, project_id, call_id, wf)
                            stats["workflow_ids_stamped"] += w
                            touched += w
                        if n == 0:
                            stats["tool_results_unmatched"] += 1
            except Exception as e:
                # One malformed session must never abort the sweep. Roll it back
                # whole, so pass-1 stamps are not left without their pass-2
                # outcomes. KeyboardInterrupt is not an Exception — it still exits.
                stats["sessions_failed"] += 1
                print(f"[backfill] session {session_id} failed: {e}", file=sys.stderr)
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                continue

            if touched:
                stats["sessions_with_tool_calls"] += 1
            # Commit per session — crash resilience, same convention as the
            # per-project commits in the parsers.
            if dry_run:
                conn.rollback()
            else:
                conn.commit()

            if every and stats["sessions_scanned"] % every == 0:
                print(f"[backfill] {stats['sessions_scanned']}/{total_sessions} sessions · "
                      f"{stats['rows_stamped']} ids stamped · "
                      f"{stats['outcome_rows_updated']} outcomes applied · "
                      f"{time.time() - t0:.1f}s", file=sys.stderr)

        if dry_run:
            conn.rollback()

        result = {
            "db": str(db_path),
            "dry_run": dry_run,
            "status": "dry-run: nothing written" if dry_run else "applied",
            "filters": {"since": args.since, "project": args.project,
                        "source": args.source, "limit": args.limit},
            "skipped_sources": skipped,
            "elapsed_sec": round(time.time() - t0, 1),
        }
        result.update(stats)
        result["is_error_breakdown"] = _bf_breakdown(conn)
        result["is_error_breakdown_scope"] = (
            "whole table, state BEFORE this dry run (every change was rolled back)"
            if dry_run else "whole table, state AFTER this run"
        )

        if args.format == "brief":
            print(f"{'DRY RUN' if dry_run else 'APPLIED'}  "
                  f"sessions={stats['sessions_scanned']}  "
                  f"stamped={stats['rows_stamped']}  "
                  f"outcomes={stats['outcome_rows_updated']}  "
                  f"unmatched={stats['tool_results_unmatched']}  "
                  f"{result['elapsed_sec']}s")
            for table, b in result["is_error_breakdown"].items():
                if "error" in b:
                    continue
                print(f"  {table:<22} err={b['is_error_1']:<7} ok={b['is_error_0']:<7} "
                      f"null={b['is_error_null']:<7} rate={b['error_rate_pct']}")
        else:
            _output(result, args.format)
    finally:
        conn.close()


# ── reconcile (LAV-98) ──────────────────────────────────────

def cmd_reconcile(args):
    """Compare with the remote agents and fetch what is missing.

    Writes the local DB only (like `lav backfill`, no API key). Exit codes: 0 ok,
    2 differences remain (or a dry run found some), 3 agent unreachable, 1 error.
    """
    from lav import reconcile as rec
    from lav.config import load_runtime_config

    if args.days is not None and args.since:
        _die("--days and --since are alternatives: pass one.")
    if args.scheduled and (args.days is not None or args.since or args.dry_run):
        _die("--scheduled picks its own window and writes its state: "
             "it takes neither --days, --since nor --dry-run.")

    db_path = Path(args.db).expanduser() if args.db else UNIFIED_DB_PATH
    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")

    agents = load_runtime_config().get("agents", [])
    if args.agent:
        agents = [a for a in agents if a["name"] == args.agent]
        if not agents:
            _die(f"No agent named '{args.agent}' in config.json.")
    if not agents:
        _die("No agents in config.json: nothing to reconcile.")

    conn = rec.open_db(db_path, busy_timeout=args.busy_timeout, read_only=args.dry_run)
    try:
        if args.scheduled:
            summaries = rec.run_scheduled(conn, agents, settle_minutes=args.settle_minutes)
            # A skipped tick stays silent: the LaunchAgent fires every hour.
            summaries_to_show = [s for s in summaries if s["status"] != rec.STATUS_SKIPPED]
        else:
            try:
                since, until = rec.window(days=args.days, since=args.since,
                                          settle_minutes=args.settle_minutes)
            except ValueError as e:
                _die(str(e))
            summaries = [
                rec.reconcile_agent(conn, agent, since, until, dry_run=args.dry_run,
                                    log=lambda message: print(f"[reconcile] {message}", file=sys.stderr))
                for agent in agents
            ]
            summaries_to_show = summaries
    finally:
        conn.close()

    if summaries_to_show:
        if args.format == "brief":
            for summary in summaries_to_show:
                print(rec.format_brief(summary))
        elif args.format == "table":
            for summary in summaries_to_show:
                _print_table(summary)
        else:
            _output(summaries_to_show, "json")
    sys.exit(rec.exit_code(summaries))


# ── Parser setup ────────────────────────────────────────────

def _add_common_args(parser):
    """Add common filter args to a subparser."""
    parser.add_argument("--project", help="Filter by project name")
    parser.add_argument("--user", help="Filter by username")
    parser.add_argument("--since", help="Sessions with activity from: YYYY-MM-DD, YYYY-MM, 7d, today, "
                                         "yesterday or ISO datetime (local time)")
    parser.add_argument("--until", help="Activity up to, same forms; a day or month is included whole")
    parser.add_argument("--start", help="Legacy alias of --since")
    parser.add_argument("--end", help="Legacy alias of --until")
    parser.add_argument("--limit", type=_nonneg_int, default=20, help="Max results (default: 20)")
    parser.add_argument("--format", choices=["json", "table", "brief"], default="json",
                        help="Output format (default: json)")


# ── Entities (LAV-93) ───────────────────────────────────────

def _entities_connection(args):
    db_path = Path(args.db) if getattr(args, "db", None) else UNIFIED_DB_PATH
    if not db_path.exists():
        _die(f"No database at {db_path}. Run lav-parse first.")
    conn = sqlite3.connect(str(db_path), timeout=60)
    # Background batch: the build commits once per interaction, so it asks for the write lock
    # again and again; wait for the parser or a pull (seconds) instead of aborting after 5 s.
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def cmd_entities(args):
    """Dispatch `lav entities <subcommand>`. Local DB only: run on the node that classifies."""
    from lav import entities as ent

    conn = _entities_connection(args)
    try:
        if args.entities_command == "build":
            data = ent.build_mentions(conn, since=args.since, until=args.until,
                                      project=args.project, dry_run=args.dry_run)
        elif args.entities_command == "import":
            with open(args.file, encoding="utf-8") as f:
                seed = json.load(f)
            data = ent.import_seed(conn, seed, source_label=Path(args.file).name)
        elif args.entities_command == "list":
            data = ent.list_entities(conn, kind=args.kind, at=args.at, since=args.since, until=args.until,
                                     all_involvements=args.all, role=args.role)
            if args.format == "brief":
                data = [{"session_id": f"{d['sessions']:>3}", "project": d["kind"],
                         "summary": f"{d['name']}  [{d['role'] or '-'}{' @ ' + d['organization'] if d['organization'] else ''}]"}
                        for d in data]
        elif args.entities_command == "pending":
            data = ent.pending(conn, limit=args.limit)
        elif args.entities_command == "confirm":
            data = ent.confirm_edge(conn, args.edge_id, valid_from=args.valid_from,
                                    valid_to=args.valid_to, reject=args.reject)
        else:
            _die(f"Unknown entities subcommand '{args.entities_command}'.")
    finally:
        conn.close()
    _output(data, args.format)


def _add_format_arg(parser):
    """Add just the --format arg."""
    parser.add_argument("--format", choices=["json", "table", "brief"], default="json",
                        help="Output format (default: json)")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="lav",
        description="LAV — query and manage the LocalAgentViewer knowledge base",
    )
    sub = parser.add_subparsers(dest="command")

    # ── search ──
    p_search = sub.add_parser("search", help="Full-text search in interactions")
    p_search.add_argument("query", nargs="?", default=None,
                          help="Search query (optional: without it, lists the period)")
    p_search.add_argument("--origin", help="Comma-separated origin classes to keep: "
                                           "interactive,relayed,automated,harness,unknown")
    _add_common_args(p_search)

    # origins (LAV-104)
    p_orig = sub.add_parser("origins", help="LAV-104: sessions per origin class in a period")
    p_orig.add_argument("--since", default="30d", help="Default: 30d")
    p_orig.add_argument("--until")
    p_orig.add_argument("--all-sessions", action="store_true",
                        help="Count subagent sessions too (default: top-level only)")
    _add_format_arg(p_orig)
    p_orig.set_defaults(func=cmd_origins)
    p_search.set_defaults(func=cmd_search)

    # ── show ──
    p_show = sub.add_parser("show", help="Show full interaction transcript")
    p_show.add_argument("session_id", help="Session UUID")
    _add_format_arg(p_show)
    p_show.set_defaults(func=cmd_show)

    # ── day ──
    p_day = sub.add_parser("day", help="Day View bundle: Gantt rows + worktime metrics for a day")
    p_day.add_argument("date", help="YYYY-MM-DD")
    p_day.add_argument("--project", help="Filter by project name")
    p_day.add_argument("--user", help="Filter by username")
    p_day.add_argument("--host", help="Filter by hostname")
    p_day.add_argument("--source", help="Filter by source (claude_code, codex_cli, ...)")
    p_day.add_argument("--analysis", choices=["activity"], help="Include Day View activity analysis")
    p_day.add_argument("--tz", default="UTC", help="IANA time zone for activity analysis (default: UTC)")
    p_day.add_argument("--format", choices=["json", "table", "brief"], default="json",
                       help="Output format (default: json)")
    p_day.set_defaults(func=cmd_day)

    # ── kb ── (sub-subcommands)
    p_kb = sub.add_parser("kb", help="Knowledge base operations (Qdrant)")
    kb_sub = p_kb.add_subparsers(dest="kb_command")

    # kb search
    p_kb_search = kb_sub.add_parser("search", help="Semantic search in KB")
    p_kb_search.add_argument("query", help="Natural language query")
    p_kb_search.add_argument("--classification", help="Filter by classification type")
    p_kb_search.add_argument("--tags", help="Comma-separated tags to filter by")
    p_kb_search.add_argument("--project", help="Filter by project name")
    p_kb_search.add_argument("--limit", type=_nonneg_int, default=10, help="Max results (default: 10)")
    p_kb_search.add_argument("--since", help="Only sessions with activity from (same forms as lav search)")
    p_kb_search.add_argument("--until", help="Only sessions with activity up to")
    _add_format_arg(p_kb_search)
    p_kb_search.set_defaults(func=cmd_kb_search)

    # kb status
    p_kb_status = kb_sub.add_parser("status", help="Check if interaction is indexed")
    p_kb_status.add_argument("session_id", help="Session UUID")
    _add_format_arg(p_kb_status)
    p_kb_status.set_defaults(func=cmd_kb_status)

    # kb index
    p_kb_index = kb_sub.add_parser("index", help="Index interaction into KB")
    p_kb_index.add_argument("session_id", help="Session UUID")
    p_kb_index.add_argument("--tags", help="Comma-separated tags")
    p_kb_index.add_argument("--pre-metadata", dest="pre_metadata",
                            help="JSON string with pre-computed metadata")
    _add_format_arg(p_kb_index)
    p_kb_index.set_defaults(func=cmd_kb_index)

    # kb remove
    p_kb_remove = kb_sub.add_parser("remove", help="Remove interaction from KB")
    p_kb_remove.add_argument("session_id", help="Session UUID")
    _add_format_arg(p_kb_remove)
    p_kb_remove.set_defaults(func=cmd_kb_remove)

    # kb tags
    p_kb_tags = kb_sub.add_parser("tags", help="Update tags on indexed interaction")
    p_kb_tags.add_argument("session_id", help="Session UUID")
    p_kb_tags.add_argument("--set", dest="tags", required=True, help="Comma-separated tags (replaces existing)")
    _add_format_arg(p_kb_tags)
    p_kb_tags.set_defaults(func=cmd_kb_tags)

    # ── sync ──
    p_sync = sub.add_parser("sync", help="Trigger data sync/reparse")
    p_sync.add_argument("--scope", choices=["all", "project", "source"], default="all",
                        help="Sync scope (default: all)")
    p_sync.add_argument("--project", help="Project name (when scope=project)")
    p_sync.add_argument("--source", help="Source type (when scope=source)")
    p_sync.add_argument("--full", action="store_true", help="Full reparse")
    _add_format_arg(p_sync)
    p_sync.set_defaults(func=cmd_sync)

    # ── pricing ──
    p_pricing = sub.add_parser("pricing", help="Manage model pricing")
    p_pricing.add_argument("action", choices=["list", "add"], help="Action to perform")
    p_pricing.add_argument("--model", help="Model name")
    p_pricing.add_argument("--provider", help="Provider name")
    p_pricing.add_argument("--input", type=float, dest="input_price",
                           help="Input price per 1M tokens")
    p_pricing.add_argument("--output", type=float, dest="output_price",
                           help="Output price per 1M tokens")
    p_pricing.add_argument("--from-date", dest="from_date", help="Start date (YYYY-MM-DD)")
    p_pricing.add_argument("--to-date", dest="to_date", help="End date (YYYY-MM-DD)")
    p_pricing.add_argument("--cache-write", type=float, dest="cache_write", help="Cache write price/Mtok")
    p_pricing.add_argument("--cache-read", type=float, dest="cache_read", help="Cache read price/Mtok")
    p_pricing.add_argument("--notes", help="Optional notes")
    add_long_context_args(p_pricing)
    _add_format_arg(p_pricing)
    p_pricing.set_defaults(func=cmd_pricing)

    # ── backfill ── (sub-subcommands)
    p_bf = sub.add_parser("backfill", help="One-shot repairs on the local DB")
    bf_sub = p_bf.add_subparsers(dest="backfill_command")

    # backfill tool-outcomes
    p_bf_to = bf_sub.add_parser(
        "tool-outcomes",
        help="LAV-78: rebuild tool_call_id / is_error / duration_ms from messages.content",
        description="Reconstruct the outcome of past tool calls from the raw JSON blocks "
                    "already stored in messages.content, and write it onto the six tool "
                    "tables. Runs entirely on the LOCAL DB — no reparse, no re-sync, no "
                    "parse_state watermark is touched — so it must be run on each node "
                    "(the collector's sync ingest is NOT EXISTS-guarded and never updates "
                    "an existing row). Sources claude_ai and chatgpt cannot be backfilled.",
    )
    p_bf_to.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_to.add_argument("--dry-run", action="store_true",
                         help="Count what would change, roll everything back, write nothing")
    p_bf_to.add_argument("--since", help="Only sessions active since this ISO timestamp")
    p_bf_to.add_argument("--project", help="Only this project name")
    p_bf_to.add_argument("--source", help="Only this session_sources.source (claude_code, "
                                          "codex_cli, cowork_desktop, ...)")
    p_bf_to.add_argument("--limit", type=_nonneg_int,
                         help="Process at most N sessions (most recent first). "
                              "0 = no sessions at all; omit for no limit")
    p_bf_to.add_argument("--progress-every", type=_nonneg_int, default=200, dest="progress_every",
                         help="Print a progress line every N sessions "
                              "(default: 200; 0 = no progress lines)")
    _add_format_arg(p_bf_to)
    p_bf_to.set_defaults(func=cmd_backfill)

    # backfill tool-kind
    p_bf_tk = bf_sub.add_parser(
        "tool-kind",
        help="LAV-85: (re)derive mcp_tool_calls.kind (mcp vs builtin_host)",
        description="mcp_tool_calls is the catch-all for tool calls with no dedicated "
                    "table, so it also holds ChatGPT's and claude.ai's own built-in "
                    "tools. `kind` separates the two. init_db() already derives it for "
                    "every row on every parse and every server start, so this command is "
                    "normally redundant — its reason to exist is --reclassify, the only "
                    "way to apply an edited CLAUDE_AI_BUILTIN_TOOLS whitelist to rows "
                    "that were already classified. Local DB only: run it on each node.",
    )
    p_bf_tk.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_tk.add_argument("--reclassify", action="store_true",
                         help="Blank kind on every row first, then re-derive. Needed after "
                              "editing the built-in tool whitelist; without it, only rows "
                              "with no kind yet are touched")
    p_bf_tk.add_argument("--dry-run", action="store_true",
                         help="Report the current distribution without writing")
    _add_format_arg(p_bf_tk)
    p_bf_tk.set_defaults(func=cmd_backfill)

    # backfill claude-ai-outcomes
    p_bf_ca = bf_sub.add_parser(
        "claude-ai-outcomes",
        help="LAV-83: recover claude.ai is_error from the markers already in messages",
        description="The claude.ai parser reads is_error off every tool_result block and "
                    "uses it only to render '(ok)'/'(error)' into the message text — it "
                    "never stores it, so all claude.ai rows sit at is_error IS NULL. This "
                    "reads it back out of messages.content. No new export needed. Local "
                    "DB only: run it on each node. Re-run after lav-parse-claude-ai --full.",
    )
    p_bf_ca.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_ca.add_argument("--dry-run", action="store_true",
                         help="Count what would change, roll everything back, write nothing")
    p_bf_ca.add_argument("--limit", type=_nonneg_int,
                         help="Process at most N sessions; 0 = none, omit for no limit")
    _add_format_arg(p_bf_ca)
    p_bf_ca.set_defaults(func=cmd_backfill)

    # backfill codex-titles
    p_bf_ct = bf_sub.add_parser(
        "codex-titles",
        help="LAV-91: rebuild Codex display/summary (injected wrappers -> real title)",
        description="Codex marks its injected context (permissions, skills, app-context) "
                    "as role:user, so the first-message heuristic titled 90% of Codex "
                    "interactions with a wrapper. This re-derives display from messages "
                    "with those wrappers stripped, and takes summary from Codex's own "
                    "state_<N>.sqlite when the thread is still there. Local DB only: run "
                    "it on each node. The collector cannot see the agent's state DB, so "
                    "copy the agent's state_<N>.sqlite over and pass --state-db.",
    )
    p_bf_ct.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_ct.add_argument("--state-db", dest="state_db", action="append",
                         help="Codex state_<N>.sqlite to read titles from. Default: highest "
                              "generation in ~/.codex/. Repeatable, and earlier paths win: a "
                              "collector needs every node's titles in ONE pass, since a second "
                              "run re-derives (and so wipes) titles the first one wrote.")
    p_bf_ct.add_argument("--dry-run", action="store_true",
                         help="Report what would change, roll everything back, write nothing")
    _add_format_arg(p_bf_ct)
    p_bf_ct.set_defaults(func=cmd_backfill)

    # backfill cache-ttl (LAV-96)
    p_bf_cc = bf_sub.add_parser(
        "cache-ttl",
        help="LAV-96: store the 1-hour cache-write tokens on rows parsed before the column",
        description="A 1-hour cache write costs 2x the input price, a 5-minute one 1.25x. "
                    "The split is only in the transcripts, so this re-reads them and fills "
                    "token_usage.cache_creation_1h_tokens by api_message_id. Local DB only: "
                    "run it on each node. The collector has no agent transcripts: run "
                    "--dump-map on the agent, copy the file, pass it with --map.",
    )
    p_bf_cc.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_cc.add_argument("--map", action="append",
                         help="JSON {api_message_id: tokens} from another node's --dump-map. Repeatable")
    p_bf_cc.add_argument("--dump-map", dest="dump_map",
                         help="Write this node's {api_message_id: tokens} map to FILE (for the collector)")
    p_bf_cc.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    _add_format_arg(p_bf_cc)
    p_bf_cc.set_defaults(func=cmd_backfill)

    p_bf_ti = bf_sub.add_parser(
        "titles",
        help="LAV-104: re-derive titles that are still injected wrappers",
        description="Re-derives interactions.display from messages with the current wrapper rules "
                    "(browser instructions, skill bodies, task notifications, scheduled tasks, "
                    "pastes, Codex base instructions). Local DB only, same result on every node.",
    )
    p_bf_ti.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_ti.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    p_bf_ti.add_argument("--show", type=_nonneg_int, default=0, help="Include N new titles in the report")
    _add_format_arg(p_bf_ti)
    p_bf_ti.set_defaults(func=cmd_backfill)

    p_bf_or = bf_sub.add_parser(
        "origin",
        help="LAV-104: fill session_sources.entrypoint / meta_json on rows parsed before",
        description="Reads `entrypoint` from this node's Claude Code transcripts. Run it on each "
                    "node; the collector has no agent transcripts: --dump-map on the agent, copy "
                    "the file, --map on the collector (it also carries Codex meta_json).",
    )
    p_bf_or.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_or.add_argument("--map", action="append", help="JSON from another node's --dump-map. Repeatable")
    p_bf_or.add_argument("--dump-map", dest="dump_map", help="Write this node's map to FILE")
    p_bf_or.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    _add_format_arg(p_bf_or)
    p_bf_or.set_defaults(func=cmd_backfill)

    p_bf_cr = bf_sub.add_parser(
        "codex-roles",
        help="LAV-109: retype Codex developer messages stored as user before LAV-109",
        description="Re-reads the Codex rollouts still on disk (plain and .jsonl.zst; a .zst "
                    "needs the zstandard module or the zstd command) and retypes their role "
                    "\"developer\" messages from user to developer. Run it on each node; the "
                    "collector has no agent rollouts: --dump-map on the agent, copy the file, "
                    "--map on the collector. Then run `lav backfill titles`.",
    )
    p_bf_cr.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_bf_cr.add_argument("--map", action="append", help="JSON from another node's --dump-map. Repeatable")
    p_bf_cr.add_argument("--dump-map", dest="dump_map", help="Write this node's developer uuids to FILE")
    p_bf_cr.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    _add_format_arg(p_bf_cr)
    p_bf_cr.set_defaults(func=cmd_backfill)

    # reconcile (LAV-98)
    p_rec = sub.add_parser(
        "reconcile",
        help="LAV-98: compare with the remote agents and fetch what is missing",
        description="Asks each agent in config.json for per-session row counts, compares them "
                    "with the local DB and copies the sessions that differ, whole. Deterministic "
                    "and idempotent. This replaces the pull cursor as the guarantee of completeness. "
                    "Writes the local DB only. Exit codes: 0 ok, 2 differences remain (or a dry run "
                    "found some), 3 agent unreachable, 1 error.",
    )
    p_rec.add_argument("--days", type=_nonneg_int,
                       help="Sessions active in the last N days (default: 7)")
    p_rec.add_argument("--since", help="Sessions active after this ISO date, instead of --days")
    p_rec.add_argument("--dry-run", action="store_true",
                       help="Compare only: opens the DB read-only, writes nothing")
    p_rec.add_argument("--agent", help="Only this agent (name in config.json)")
    p_rec.add_argument("--settle-minutes", dest="settle_minutes", type=_nonneg_int, default=60,
                       help="Ignore rows newer than this on both sides, or every live session "
                            "looks different (default: 60)")
    p_rec.add_argument("--scheduled", action="store_true",
                       help="For the hourly LaunchAgent: at most one completed run per day (from "
                            "03:30), 30 days once a week (from Sunday 03:30), 7 otherwise, "
                            "notifications through LAV_NOTIFY_CMD")
    p_rec.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_rec.add_argument("--busy-timeout", dest="busy_timeout", type=_nonneg_int, default=600,
                       help="Seconds to wait for the DB write lock (default: 600, "
                            "lav-parse can hold it for about 9 minutes)")
    _add_format_arg(p_rec)
    p_rec.set_defaults(func=cmd_reconcile)

    # entities (LAV-93)
    p_ent = sub.add_parser("entities", help="LAV-93: people/organizations graph with dated edges")
    ent_sub = p_ent.add_subparsers(dest="entities_command")

    p_ent_b = ent_sub.add_parser(
        "build", help="Derive entity mentions from classified interactions in a time window",
        description="Reads interaction_metadata.people/clients, creates the entities, and records "
                    "for each interaction HOW the entity was involved (conversation, data, listing, "
                    "instructions, tool_output, not_found), found deterministically in the messages. "
                    "Idempotent per interaction. Proposes alias_of edges for partial names "
                    "(confirmed = 0). Local DB only.")
    p_ent_b.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_ent_b.add_argument("--since", help="Interactions started at/after this ISO date")
    p_ent_b.add_argument("--until", help="Interactions started before this ISO date")
    p_ent_b.add_argument("--project", help="Only this project name")
    p_ent_b.add_argument("--dry-run", action="store_true", help="Compute and report, roll everything back")
    _add_format_arg(p_ent_b)
    p_ent_b.set_defaults(func=cmd_entities)

    p_ent_i = ent_sub.add_parser(
        "import", help="Load a private seed (entities, aliases, dated edges)",
        description="Seed format: docs/entities.seed.example.json. Keep real seeds OUT of the repo.")
    p_ent_i.add_argument("file", help="Seed JSON file")
    p_ent_i.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    _add_format_arg(p_ent_i)
    p_ent_i.set_defaults(func=cmd_entities)

    p_ent_l = ent_sub.add_parser(
        "list", help="Canonical entities, role at a date, sessions counted once per root session")
    p_ent_l.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_ent_l.add_argument("--kind", choices=["person", "organization"])
    p_ent_l.add_argument("--role", help="Only entities with this role (client, prospect, partner, supplier, own)")
    p_ent_l.add_argument("--at", help="Role valid at this ISO date (default: open edges)")
    p_ent_l.add_argument("--since", help="Mentions from this ISO date")
    p_ent_l.add_argument("--until", help="Mentions before this ISO date")
    p_ent_l.add_argument("--all", action="store_true",
                         help="Count every involvement (default: conversation/data, plus listing when the role is known)")
    _add_format_arg(p_ent_l)
    p_ent_l.set_defaults(func=cmd_entities)

    p_ent_p = ent_sub.add_parser("pending", help="Unconfirmed edges and mentioned entities with no role")
    p_ent_p.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_ent_p.add_argument("--limit", type=_nonneg_int, default=200)
    _add_format_arg(p_ent_p)
    p_ent_p.set_defaults(func=cmd_entities)

    p_ent_c = ent_sub.add_parser("confirm", help="Confirm (or reject) a proposed edge, optionally dating it")
    p_ent_c.add_argument("edge_id", type=int)
    p_ent_c.add_argument("--db", help=f"SQLite DB path (default: {UNIFIED_DB_PATH})")
    p_ent_c.add_argument("--valid-from", dest="valid_from")
    p_ent_c.add_argument("--valid-to", dest="valid_to")
    p_ent_c.add_argument("--reject", action="store_true", help="Delete an UNCONFIRMED edge")
    _add_format_arg(p_ent_c)
    p_ent_c.set_defaults(func=cmd_entities)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(2)

    # Handle kb with no subcommand
    if args.command == "kb" and not getattr(args, "kb_command", None):
        parser.parse_args(["kb", "--help"])
        sys.exit(2)

    # Handle backfill with no subcommand
    if args.command == "backfill" and not getattr(args, "backfill_command", None):
        parser.parse_args(["backfill", "--help"])
        sys.exit(2)

    if args.command == "entities" and not getattr(args, "entities_command", None):
        parser.parse_args(["entities", "--help"])
        sys.exit(2)

    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(2)

    try:
        args.func(args)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        _die(str(e))


if __name__ == "__main__":
    main()
