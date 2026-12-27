#!/usr/bin/env python3
"""
LocalAgentViewer API Server

ThreadingHTTPServer with read-only connections for queries and
write connection for sync operations. Serves JSON data from
the unified SQLite database.
"""

import lav  # noqa: F401 — triggers .env loading

import getpass
import io
import json
import re
import socket
import sqlite3
import threading
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Optional
from urllib.parse import urlparse, parse_qs, quote, unquote

from lav import PACKAGE_DIR
from lav import config
from lav.config import (
    UNIFIED_DB_PATH,
    QDRANT_DATA_DIR,
    QDRANT_COLLECTION,
    QDRANT_URL,
    PORT,
    SOURCE_CLAUDE_CODE,
    SOURCE_CODEX_CLI,
    SOURCE_COWORK_DESKTOP,
    SOURCE_CHATGPT,
    SOURCE_COWORK_REMOTE,
    SOURCE_ANTIGRAVITY,
    CODEX_SOURCE_ALIASES,
    get_claude_projects_dirs,
    get_chatgpt_export_path,
    is_lav_internal_project_dir,
    load_runtime_config,
)
from lav.parsers.jsonl import (
    init_db,
    parse_project,
    parse_codex_sessions,
    parse_cowork_sessions,
    extract_project_name,
    parse_jsonl_file,
    process_message_content,
    update_interaction,
    get_or_create_project,
    get_or_create_user,
    get_or_create_host,
    detect_user_from_path,
    detect_host_from_path,
    _canonical_hostname,
    get_parse_state,
    set_parse_state,
    ingest_remote_sessions,
)
from lav.parsers.chatgpt import parse_chatgpt_export
from lav.parsers.antigravity import parse_antigravity_sessions
from lav.parsers.cowork_remote import parse_cowork_remote_sessions
from lav.queries import (
    run_query,
    build_filters,
    get_token_stats,
    get_files_stats,
    get_skills_stats,
    get_subagents_stats,
    get_mcp_stats,
    get_bash_stats,
    get_searches_stats,
    # LAV-85: Tools tab
    get_tools_overview,
    get_tools_leaderboard,
    get_mcp_hierarchy,
    get_bash_drilldown,
    get_tool_error_samples,
    DEFAULT_MIN_MEASURED,
    ERROR_CLASSES,
    ERROR_CLASSES_NEVER_EXECUTED,
    get_client_stats,
    get_timeline_stats,
    get_date_range,
    get_interactions_list,
    search_messages,
    get_interaction_detail,
    get_parent_interaction,
    get_users_list,
    get_hosts_list,
    get_projects_list,
    get_user_detail,
    export_sessions,
    export_session_keys,
    session_manifest,
    get_interaction_metadata,
    get_classification_stats,
    explore_tags,
    get_tagcloud_data,
    get_session_cost_profile,
    get_work_pattern_stats,
    get_task_type_costs,
    get_efficiency_metrics,
    generate_insights,
    get_day_bundle,
)

# Runtime config (agent/collector roles)
_runtime_config = load_runtime_config()
_server_start_time = datetime.now()

# Parsed form of config.json `allowed_clients`, built once on first use.
# None = not built yet; [] = no allowlist configured, i.e. open to anyone who
# can reach the port (the historical default — see _client_allowed).
_ALLOWED_NETWORKS = None


def _allowed_client_networks():
    """config.json `allowed_clients` -> list of ip_network, memoised.

    Parsing (and the warning on a malformed entry) lives in
    config.parse_allowed_clients(), shared with lav-mcp (LAV-103).
    """
    global _ALLOWED_NETWORKS
    if _ALLOWED_NETWORKS is None:
        _ALLOWED_NETWORKS = config.parse_allowed_clients(
            _runtime_config.get("allowed_clients"), who="server")
    return _ALLOWED_NETWORKS

# Lazy-loaded Qdrant components
_kb_store = None
_kb_indexer = None

# Sync lock for write operations
_sync_lock = threading.Lock()
_sync_status = {
    "running": False,
    "scope": None,
    "progress": None,
    "started": None,
    "last_completed": None,
}
def get_kb_store(require_openai: bool = True):
    """Get or create the KB vector store (HTTP or file mode)."""
    global _kb_store
    if _kb_store is None:
        import os
        if not require_openai and not os.getenv("OPENAI_API_KEY"):
            return None
        from lav.qdrant.store import InteractionVectorStore
        if QDRANT_URL:
            _kb_store = InteractionVectorStore(url=QDRANT_URL, collection=QDRANT_COLLECTION)
        else:
            QDRANT_DATA_DIR.mkdir(parents=True, exist_ok=True)
            _kb_store = InteractionVectorStore(data_path=QDRANT_DATA_DIR, collection=QDRANT_COLLECTION)
        _kb_store.ensure_collection()
    return _kb_store


def get_kb_indexer():
    """Get or create the KB indexer (lazy initialization)."""
    global _kb_indexer
    if _kb_indexer is None:
        from lav.qdrant.indexer import InteractionIndexer
        _kb_indexer = InteractionIndexer(get_kb_store())
    return _kb_indexer


# ===========================================================================
# DB CONNECTIONS
# ===========================================================================

def get_read_connection(*, read_only_file=False) -> Optional[sqlite3.Connection]:
    """Get a read-only connection to the unified DB."""
    if not UNIFIED_DB_PATH.exists():
        return None
    if read_only_file:
        # Also works on read-only historical snapshots. Never change their journal mode.
        conn = sqlite3.connect(UNIFIED_DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(str(UNIFIED_DB_PATH))
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def get_write_connection() -> sqlite3.Connection:
    """Get a write connection to the unified DB (creates if needed)."""
    conn = init_db(UNIFIED_DB_PATH)
    return conn


# ===========================================================================
# RESOLVE IDS from query params
# ===========================================================================

def resolve_ids(conn, params, *, strict=False, verify_ids=False):
    """Resolve project/user/host query params to integer IDs.

    Accepts both names (project=miniMe) and IDs (project_id=5).
    Returns dict with project_id, user_id, host_id (or None).
    """
    result = {}
    for name, table, column in (
        ("project", "projects", "name"),
        ("user", "users", "username"),
        ("host", "hosts", "hostname"),
    ):
        id_key = f"{name}_id"
        value = params.get(id_key, [None])[0]
        result[id_key] = None
        if value:
            if strict and not re.fullmatch(r"[0-9]{1,19}", value):
                raise ValueError(f"{id_key} must be a nonnegative integer")
            dimension_id = int(value)
            if strict and dimension_id >= 2**63:
                raise ValueError(f"{id_key} exceeds the supported range")
            if verify_ids and not conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (dimension_id,)).fetchone():
                raise ValueError(f"Unknown {id_key}")
            result[id_key] = dimension_id
        else:
            label = params.get(name, [None])[0]
            if label:
                rows = run_query(conn, f"SELECT id FROM {table} WHERE {column} = ?", [label])
                if rows:
                    result[id_key] = rows[0]["id"]
                elif strict:
                    raise ValueError(f"Unknown {name}: {label}")
    return result


# ===========================================================================
# PULL FROM REMOTE AGENTS
# ===========================================================================

# How far behind the stored cursor a pull starts. The parser writes rows late (it
# runs every 15 minutes and commits per project, LAV-98), so a row can reach the
# agent's DB after the cursor has already passed its timestamp. The overlap saves
# those for the intra-day view; the guarantee of completeness is `lav reconcile`.
PULL_OVERLAP = timedelta(hours=1)


def _pull_start(cursor: str) -> str:
    """`cursor` minus PULL_OVERLAP, in the same shape. An unparsable cursor is used as is."""
    zulu = cursor.endswith("Z")
    try:
        parsed = datetime.fromisoformat(cursor[:-1] + "+00:00" if zulu else cursor)
    except ValueError:
        return cursor
    start = (parsed - PULL_OVERLAP).isoformat(timespec="milliseconds")
    return start[:-6] + "Z" if zulu else start


def pull_from_agents(conn, agents_config: list, agent_filter: str = None, full: bool = False) -> dict:
    """Pull data from configured remote agents via /api/export.

    Args:
        agent_filter: If set, only pull from the agent with this name.
        full: If True, pull all history (since=epoch) ignoring last_pull state.
    """
    import urllib.request
    results = {}
    for agent in agents_config:
        name = agent["name"]

        if agent_filter and name != agent_filter:
            continue

        last_pull = get_parse_state(conn, f"last_pull:{name}", project_id=-1, source="remote", host_id=-1)
        since = "1970-01-01T00:00:00" if full or not last_pull else _pull_start(last_pull)

        urls = [agent["url"]]
        if "fallback_url" in agent:
            urls.append(agent["fallback_url"])

        timeout = agent.get("timeout_seconds", 10)
        success = False
        print(f"[pull] Agent '{name}' — since={since}")
        for url in urls:
            try:
                export_url = f"{url}/api/export?since={quote(since)}"
                resp = urllib.request.urlopen(export_url, timeout=timeout)
                raw = resp.read()
                package = json.loads(raw)
                stats = ingest_remote_sessions(
                    conn,
                    package.get("sessions", []),
                    package.get("host", {}),
                    package.get("user", {}),
                )
                # Track the newest exported activity, including lifecycle events.
                # The interaction timestamp covers sessions with no child rows.
                imported_timestamps = []
                for s in package.get("sessions", []):
                    interaction_ts = s.get("interaction", {}).get("timestamp", "")
                    if interaction_ts:
                        imported_timestamps.append(interaction_ts)
                    for child_table in ("messages", "session_events"):
                        for row in s.get(child_table, []):
                            if row.get("timestamp"):
                                imported_timestamps.append(row["timestamp"])
                latest_ts = max(imported_timestamps, default=None)
                # Only advance cursor when sessions were actually imported.
                # When nothing arrives, keep the cursor where it was so the
                # next pull retries from the same point (avoids skipping sessions
                # that arrive on the agent after the pull window opens).
                # Never backwards: the overlap brings back rows older than the
                # stored cursor, and a pull can hold nothing else.
                if latest_ts:
                    set_parse_state(conn, f"last_pull:{name}",
                                    max(latest_ts, last_pull or ""),
                                    project_id=-1, source="remote", host_id=-1)
                conn.commit()
                print(f"[pull] Agent '{name}' OK — {stats}")
                results[name] = {"status": "ok", "url": url, "since": since, **stats}
                success = True
                break
            except Exception as e:
                print(f"[pull] Agent '{name}' ERROR at {url}: {e}")
                conn.rollback()
                results[name] = {"status": "error", "url": url, "error": str(e)}
                continue
        if not success:
            print(f"[pull] Failed to reach agent '{name}' at any URL")
    return results


# ===========================================================================
# SYNC ENGINE
# ===========================================================================

def sync_data(scope: str, project: str = None, user: str = None,
              host: str = None, source: str = None, full: bool = False,
              agent: str = None) -> dict:
    """Execute granular sync."""
    global _sync_status

    if _sync_status["running"]:
        return {"error": "Sync already in progress", "status": _sync_status}

    with _sync_lock:
        _sync_status["running"] = True
        _sync_status["scope"] = scope
        _sync_status["started"] = datetime.now().isoformat()
        _sync_status["progress"] = "starting..."

        try:
            conn = get_write_connection()
            results = []

            # Pull from remote agents first (if configured)
            agents = _runtime_config.get("agents", [])
            pull_results = {}
            if agents and scope in ("all", "source", "agent"):
                agent_label = f" (agent: {agent})" if agent else ""
                _sync_status["progress"] = f"Pulling from remote agents{agent_label}..."
                pull_results = pull_from_agents(conn, agents, agent_filter=agent, full=full)

            if scope == "all":
                _sync_status["progress"] = "Parsing all projects..."
                claude_roots = get_claude_projects_dirs(include_desktop_hint=False)
                for root in claude_roots:
                    for project_dir in sorted(root.iterdir()):
                        if project_dir.is_dir() and not is_lav_internal_project_dir(project_dir):
                            _sync_status["progress"] = f"Parsing {extract_project_name(project_dir)}..."
                            stats = parse_project(project_dir, conn, full)
                            results.append(stats)

                _sync_status["progress"] = "Parsing Codex sessions..."
                codex_stats = parse_codex_sessions(conn, full)
                results.extend(codex_stats)

                _sync_status["progress"] = "Parsing Cowork sessions..."
                cowork_stats = parse_cowork_sessions(conn, full)
                results.extend(cowork_stats)

                try:
                    chatgpt_path = get_chatgpt_export_path()
                    if chatgpt_path:
                        _sync_status["progress"] = "Parsing ChatGPT export..."
                        chatgpt_stats = parse_chatgpt_export(chatgpt_path, conn, full=full)
                        results.append(chatgpt_stats)
                except Exception as e:
                    print(f"[sync] ChatGPT parse failed (non-fatal): {e}")

            elif scope == "project" and project:
                _sync_status["progress"] = f"Parsing project {project}..."
                claude_roots = get_claude_projects_dirs(include_desktop_hint=False)
                found = False
                for root in claude_roots:
                    for project_dir in root.iterdir():
                        if (project_dir.is_dir() and not is_lav_internal_project_dir(project_dir)
                                and extract_project_name(project_dir) == project):
                            stats = parse_project(project_dir, conn, full)
                            results.append(stats)
                            found = True
                            break
                    if found:
                        break
                if not found:
                    return {"error": f"Project '{project}' not found"}

            elif scope == "agent":
                # Pull-only: no local parse, just fetch from remote agent(s)
                # pull_from_agents already called above
                pass

            elif scope == "source" and source:
                _sync_status["progress"] = f"Parsing source {source}..."
                if source == SOURCE_CLAUDE_CODE:
                    claude_roots = get_claude_projects_dirs(include_desktop_hint=False)
                    for root in claude_roots:
                        for project_dir in sorted(root.iterdir()):
                            if project_dir.is_dir() and not is_lav_internal_project_dir(project_dir):
                                stats = parse_project(project_dir, conn, full)
                                results.append(stats)
                elif source in CODEX_SOURCE_ALIASES:
                    # LAV-74: every Codex surface (codex_cli/chatgpt_work_desktop/
                    # codex_desktop/codex_vscode/codex_local) runs the same local
                    # parser; codex_cli stays the alias for backward compatibility.
                    codex_stats = parse_codex_sessions(conn, full)
                    results.extend(codex_stats)
                elif source == SOURCE_COWORK_DESKTOP:
                    cowork_stats = parse_cowork_sessions(conn, full)
                    results.extend(cowork_stats)
                elif source == SOURCE_CHATGPT:
                    try:
                        chatgpt_path = get_chatgpt_export_path()
                        if chatgpt_path:
                            chatgpt_stats = parse_chatgpt_export(chatgpt_path, conn, full=full)
                            results.append(chatgpt_stats)
                    except Exception as e:
                        print(f"[sync] ChatGPT parse failed (non-fatal): {e}")
                elif source == SOURCE_COWORK_REMOTE:
                    # LAV-94: parse-only. The `claude --teleport` fetch never runs
                    # from the server: it is lav-parse-cowork-remote's job.
                    results.extend(parse_cowork_remote_sessions(conn))
                elif source == SOURCE_ANTIGRAVITY:
                    results.extend(parse_antigravity_sessions(conn, full))

            conn.close()

            _sync_status["running"] = False
            _sync_status["progress"] = "completed"
            _sync_status["last_completed"] = datetime.now().isoformat()

            # No auto-classification here: classification runs are explicit
            # (`lav-classify`, incremental/resumable) — see LAV-73.
            response = {
                "success": True,
                "scope": scope,
                "results": results,
            }
            if pull_results:
                response["pull"] = pull_results

            return response

        except Exception as e:
            _sync_status["running"] = False
            _sync_status["progress"] = f"error: {str(e)}"
            return {"error": str(e)}


# ===========================================================================
# THREADING HTTP SERVER
# ===========================================================================

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Thread-per-request HTTP server."""
    allow_reuse_address = True
    daemon_threads = True


class APIHandler(SimpleHTTPRequestHandler):
    """HTTP handler for API endpoints and static files."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("directory", str(PACKAGE_DIR / "static"))
        super().__init__(*args, **kwargs)

    # Endpoints allowed in agent-only mode
    _AGENT_PATHS = {"/api/health", "/api/info", "/api/export",
                    "/api/manifest", "/api/export/sessions"}

    def _client_allowed(self) -> bool:
        """Peer-IP allowlist. Empty allowlist = open (historical behaviour).

        This server has NO authentication of any kind: `LAV_API_KEY` and
        `LAV_READ_API_KEY` are read by lav/cli.py and lav/mcp_server.py only,
        never here. When listening on the network, configure an allowlist to
        restrict access to conversation data and operations like POST /api/sync.

        Checked against the SOCKET PEER address, never a header:
        X-Forwarded-For is attacker-controlled and there is no reverse proxy in
        front of this server to make it trustworthy.

        Loopback is ALWAYS allowed and is not configurable — the local CLI, the
        parser's notify hook and a local browser must never be able to lock
        themselves out of their own machine by a typo in config.json.
        """
        try:
            peer = self.client_address[0]
        except (IndexError, TypeError):
            peer = ""           # unparseable peer: client_allowed fails closed
        return config.client_allowed(peer, _allowed_client_networks())

    def _reject_client(self):
        # 403 rather than a silent socket close: this is a private tool on a
        # private network, and a debuggable refusal is worth more than hiding
        # the service from someone who already reached the port.
        print(f"[server] denied {self.client_address[0]} (not in allowed_clients)")
        self.send_error(403, "Client address not allowed")

    def parse_request(self):
        """Single choke point for the allowlist — every method, no exceptions.

        Gating each do_* individually is whack-a-mole and it already failed
        once: do_HEAD is inherited from SimpleHTTPRequestHandler and do_DELETE
        (which drops a session from the vector store) and do_OPTIONS are defined
        below — all three bypassed a per-method check. The next person to add
        do_PATCH would have reintroduced the same hole.

        BaseHTTPRequestHandler.handle_one_request() calls this BEFORE dispatch
        and, on False, exits without invoking any handler ("An error code has
        been sent, just exit"). Headers are not written yet, so send_error()
        here produces a well-formed 403.
        """
        if not super().parse_request():
            return False
        if not self._client_allowed():
            self._reject_client()
            return False
        return True

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        # Role gating: agent mode only serves thin endpoints
        if _runtime_config["role"] == "agent" and path.startswith("/api/") and path not in self._AGENT_PATHS:
            self.send_error(404, f"Endpoint not available in agent mode")
            return

        # ==== DIMENSION LISTINGS ====

        if path == "/api/projects":
            conn = get_read_connection()
            if not conn:
                self.send_json({"projects": [], "note": "No database yet"})
                return
            try:
                ids = resolve_ids(conn, params)
                data = get_projects_list(conn, user_id=ids["user_id"], host_id=ids["host_id"])
                self.send_json(data)
            finally:
                conn.close()
            return

        if path == "/api/users":
            conn = get_read_connection()
            if not conn:
                self.send_json([])
                return
            try:
                data = get_users_list(conn)
                self.send_json(data)
            finally:
                conn.close()
            return

        if path.startswith("/api/user/"):
            username = path.split("/api/user/")[1]
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                data = get_user_detail(conn, username)
                if not data:
                    self.send_error(404, f"User '{username}' not found")
                    return
                self.send_json(data)
            finally:
                conn.close()
            return

        if path == "/api/hosts":
            conn = get_read_connection()
            if not conn:
                self.send_json([])
                return
            try:
                data = get_hosts_list(conn)
                self.send_json(data)
            finally:
                conn.close()
            return

        # ==== MAIN DATA ENDPOINT ====

        if path == "/api/data":
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database yet. Run parser first.")
                return

            try:
                ids = resolve_ids(conn, params)
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                client_source = params.get("client", [None])[0]

                filter_kwargs = {
                    "project_id": ids["project_id"],
                    "user_id": ids["user_id"],
                    "host_id": ids["host_id"],
                    "start_date": start_date,
                    "end_date": end_date,
                    "client_source": client_source,
                }

                tokens_data = get_token_stats(conn, **filter_kwargs)
                files_data = get_files_stats(conn, **filter_kwargs)
                bash_data = get_bash_stats(conn, **filter_kwargs)
                searches_data = get_searches_stats(conn, **filter_kwargs)
                skills_data = get_skills_stats(conn, **filter_kwargs)
                subagents_data = get_subagents_stats(conn, **filter_kwargs)
                mcp_data = get_mcp_stats(conn, **filter_kwargs)

                # Top-level summaries for frontend overview cards
                token_totals = tokens_data.get("totals", {})
                total_tokens = ((token_totals.get("input_tokens") or 0) +
                                (token_totals.get("output_tokens") or 0) +
                                (token_totals.get("cache_creation") or 0) +
                                (token_totals.get("cache_read") or 0))

                # Interaction + message counts (with client/source filter)
                where_c, params_c = build_filters(ids["project_id"], ids["user_id"], ids["host_id"],
                                                   start_date, end_date, client_source, 'interactions')
                ss_join_c = " LEFT JOIN session_sources ss ON ss.session_id = interactions.session_id AND ss.project_id = interactions.project_id" if client_source else ""
                conv_row = conn.execute("SELECT COUNT(*) FROM interactions" + ss_join_c + where_c, params_c).fetchone()

                where_m, params_m = build_filters(ids["project_id"], ids["user_id"], ids["host_id"],
                                                   start_date, end_date, client_source, 'messages')
                ss_join_m = " LEFT JOIN session_sources ss ON ss.session_id = messages.session_id AND ss.project_id = messages.project_id" if client_source else ""
                msg_row = conn.execute("SELECT COUNT(*) FROM messages" + ss_join_m + where_m, params_m).fetchone()

                # By-project, by-user, by-model breakdowns (with client/source filter)
                where_bp, params_bp = build_filters(ids["project_id"], ids["user_id"], ids["host_id"],
                                                     start_date, end_date, client_source, 'c')
                ss_join = "LEFT JOIN session_sources ss ON ss.session_id = c.session_id AND ss.project_id = c.project_id" if client_source else ""

                by_project = conn.execute(
                    f"""SELECT p.name, COUNT(DISTINCT c.session_id) as sessions,
                              SUM(c.total_tokens) as tokens
                       FROM interactions c
                       JOIN projects p ON c.project_id = p.id
                       {ss_join}""" +
                    where_bp + " GROUP BY p.name ORDER BY sessions DESC", params_bp
                ).fetchall()

                by_user = conn.execute(
                    f"""SELECT u.username, COUNT(DISTINCT c.session_id) as sessions,
                              SUM(c.total_tokens) as tokens
                       FROM interactions c
                       JOIN users u ON c.user_id = u.id
                       {ss_join}""" +
                    where_bp + " GROUP BY u.username ORDER BY sessions DESC", params_bp
                ).fetchall()

                by_model = conn.execute(
                    f"""SELECT COALESCE(NULLIF(c.model, ''), 'unknown') as model,
                              COUNT(DISTINCT c.session_id) as sessions
                       FROM interactions c
                       {ss_join}""" +
                    where_bp + " GROUP BY model ORDER BY sessions DESC", params_bp
                ).fetchall()

                # Flatten tokens for frontend compatibility
                tokens_flat = {
                    "input": token_totals.get("input_tokens", 0),
                    "output": token_totals.get("output_tokens", 0),
                    "cache_creation": token_totals.get("cache_creation", 0),
                    "cache_read": token_totals.get("cache_read", 0),
                    "total": total_tokens,
                    "cost_usd": token_totals.get("cost_usd") or 0,
                    "by_model": tokens_data.get("by_model", []),
                    "daily": tokens_data.get("daily", []),
                    "by_source": tokens_data.get("by_source", []),
                    "qa": tokens_data.get("qa", {}),
                    "totals": token_totals,
                }

                data = {
                    "filters": {
                        "project_id": ids["project_id"],
                        "user_id": ids["user_id"],
                        "host_id": ids["host_id"],
                        "start": start_date,
                        "end": end_date,
                        "client": client_source,
                    },
                    # Top-level summaries
                    "total_interactions": conv_row[0] if conv_row else 0,
                    "total_tokens": total_tokens,
                    "total_cost": token_totals.get("cost_usd") or 0,
                    "total_messages": msg_row[0] if msg_row else 0,
                    "total_file_ops": files_data.get("totals", {}).get("total_ops", 0),
                    "total_bash": bash_data.get("totals", {}).get("total_commands", 0),
                    "by_project": [{"name": r[0], "sessions": r[1], "tokens": r[2] or 0} for r in by_project],
                    "by_user": [{"username": r[0], "sessions": r[1], "tokens": r[2] or 0} for r in by_user],
                    "by_model": [{"model": r[0], "sessions": r[1]} for r in by_model],
                    # Nested data
                    "date_range": get_date_range(conn, **{k: v for k, v in filter_kwargs.items() if k != "start_date" and k != "end_date"}),
                    "tokens": tokens_flat,
                    "skills": skills_data,
                    "subagents": subagents_data,
                    "mcp": mcp_data,
                    "timeline": get_timeline_stats(conn, **filter_kwargs),
                    "files": files_data,
                    "bash": bash_data,
                    "searches": searches_data,
                    "clients": get_client_stats(conn, **filter_kwargs),
                }
                self.send_json(data)
            finally:
                conn.close()
            return

        # ==== COST INTELLIGENCE ====

        if path == "/api/cost-intelligence":
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                ids = resolve_ids(conn, params)
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                client_source = params.get("client", [None])[0]
                filter_kwargs = {
                    "project_id": ids["project_id"],
                    "user_id": ids["user_id"],
                    "host_id": ids["host_id"],
                    "start_date": start_date,
                    "end_date": end_date,
                    "client_source": client_source,
                }
                work_patterns = get_work_pattern_stats(conn, **filter_kwargs)
                task_types = get_task_type_costs(conn, **filter_kwargs)
                eff = get_efficiency_metrics(conn, **filter_kwargs)
                insights = generate_insights(work_patterns, task_types, eff)
                self.send_json({
                    "work_patterns": work_patterns,
                    "task_type_costs": task_types,
                    "efficiency": eff,
                    "insights": insights,
                    "alpha": True,
                })
            finally:
                conn.close()
            return

        # ==== TOOLS TAB (LAV-85) ====
        #
        # Three lazy per-tab endpoints, modelled on /api/cost-intelligence above.
        # Deliberately NOT folded into /api/data: that response is awaited before
        # any tab paints and re-fetched on every filter change, while this data
        # is only needed when the Tools tab is open. They are also NOT in
        # _AGENT_PATHS — an agent-role node serves no dashboard.

        if path.startswith("/api/tools"):
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                ids = resolve_ids(conn, params)
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                filter_kwargs = {
                    "project_id": ids["project_id"],
                    "user_id": ids["user_id"],
                    "host_id": ids["host_id"],
                    "start_date": start_date,
                    "end_date": end_date,
                    "client_source": params.get("client", [None])[0],
                }

                if path == "/api/tools/bash":
                    cmd = params.get("cmd", [None])[0]
                    if not cmd:
                        self.send_error(400, "cmd is required")
                        return
                    # `other` is a Python-side roll-up label invented by
                    # _fold_bash_by_type; it has no SQL counterpart, so drilling
                    # into it is a client bug, not an empty result.
                    if cmd == "other":
                        self.send_error(400, "'other' is a roll-up label, not a command")
                        return
                    self.send_json(get_bash_drilldown(conn, cmd, **filter_kwargs))
                    return

                if path == "/api/tools/errors":
                    family = params.get("family", [None])[0]
                    name = params.get("name", [None])[0]
                    if not family or not name:
                        self.send_error(400, "family and name are required")
                        return
                    self.send_json(
                        get_tool_error_samples(conn, family, name, **filter_kwargs))
                    return

                if path != "/api/tools":
                    self.send_error(404, "Unknown tools endpoint")
                    return

                try:
                    min_measured = int(params.get("min_measured", [DEFAULT_MIN_MEASURED])[0])
                except (TypeError, ValueError):
                    min_measured = DEFAULT_MIN_MEASURED
                # SQLite reads a negative LIMIT/threshold as "no bound"; clamp
                # rather than trust the query string (same rule as _nonneg_int).
                min_measured = max(0, min(min_measured, 100000))

                overview = get_tools_overview(conn, **filter_kwargs)
                self.send_json({
                    "filters": {**filter_kwargs, "min_measured": min_measured},
                    "totals": overview["totals"],
                    "mix": overview["mix"],
                    "daily": overview["daily"],
                    "leaderboard": get_tools_leaderboard(
                        conn, min_measured=min_measured, **filter_kwargs),
                    "mcp": get_mcp_hierarchy(conn, **filter_kwargs),
                    "bash": get_bash_stats(conn, **filter_kwargs),
                    "subagents": get_subagents_stats(conn, **filter_kwargs),
                    "skills": get_skills_stats(conn, **filter_kwargs),
                    "error_classes": list(ERROR_CLASSES),
                    "never_executed_classes": list(ERROR_CLASSES_NEVER_EXECUTED),
                })
            finally:
                conn.close()
            return

        # ==== TIME INTELLIGENCE ====

        if path == "/api/time-intelligence":
            from lav.period_analysis import get_period_analysis

            params = parse_qs(parsed.query, keep_blank_values=True)
            allowed = {"start", "end", "tz", "client", "project", "project_id",
                       "user", "user_id", "host", "host_id"}
            if (params.keys() - allowed or any(len(v) != 1 or not v[0].strip() for v in params.values())
                    or any(k in params and k + "_id" in params for k in ("project", "host", "user"))):
                self.send_error(400, "Invalid or repeated Time Intelligence parameters")
                return
            conn = get_read_connection(read_only_file=True)
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                conn.execute("BEGIN")
                ids = resolve_ids(conn, params, strict=True, verify_ids=True)
                source = params.get("client", [None])[0]
                if source and not conn.execute(
                        "SELECT 1 FROM session_sources WHERE source=? LIMIT 1", (source,)).fetchone():
                    raise ValueError("Unknown client")
                result = get_period_analysis(
                    conn, params.get("start", [None])[0], params.get("end", [None])[0],
                    tz=params.get("tz", ["UTC"])[0], client_source=source, **ids)
            except (ValueError, OverflowError) as exc:
                self.send_error(400, explain=str(exc))
                return
            finally:
                conn.close()
            self.send_json(result)
            return

        # ==== DAY VIEW ====

        if path == "/api/day":
            date = params.get("date", [None])[0]
            analysis = params.get("analysis", [None])[0]
            if analysis is not None and analysis != "activity":
                self.send_error(400, "analysis must be activity")
                return
            if not date or not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                self.send_error(400, "date param required as YYYY-MM-DD")
                return
            if analysis == "activity":
                params = parse_qs(parsed.query, keep_blank_values=True)
                allowed = {"date", "analysis", "tz", "client", "project", "project_id",
                           "user", "user_id", "host", "host_id"}
                if params.keys() - allowed or any(len(values) != 1 for values in params.values()):
                    self.send_error(400, "Unknown or repeated Day View parameters")
                    return
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                client_source = params.get("client", [None])[0]
                if analysis == "activity":
                    from lav.time_intelligence import get_activity_day

                    try:
                        ids = resolve_ids(conn, params, strict=True)
                        bundle = get_activity_day(conn, date, tz=params.get("tz", ["UTC"])[0],
                                                  client_source=client_source, **ids)
                    except (ValueError, OverflowError) as exc:
                        self.send_error(400, explain=str(exc))
                        return
                else:
                    ids = resolve_ids(conn, params)
                    bundle = get_day_bundle(conn, date, client_source=client_source, **ids)
                self.send_json(bundle)
            finally:
                conn.close()
            return

        # ==== PRICING ====

        if path == "/api/pricing":
            conn = get_read_connection()
            if not conn:
                self.send_json([])
                return
            try:
                from lav.pricing import get_pricing
                model = params.get("model", [None])[0]
                show_all = params.get("all", ["0"])[0] == "1"
                data = get_pricing(conn, model=model, active_only=not show_all)
                self.send_json(data)
            finally:
                conn.close()
            return

        # ==== INTERACTIONS ====

        if path == "/api/interactions":
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            search = None
            try:
                # The candidate set, rolled-up costs and page need one snapshot.
                conn.execute("BEGIN")
                ids = resolve_ids(conn, params)
                search = params.get("search", [None])[0]
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                client_source = params.get("client", [None])[0]
                classification = params.get("classification", [None])[0]
                sensitivity = params.get("sensitivity", [None])[0]
                limit = int(params.get("limit", [50])[0])
                offset = int(params.get("offset", [0])[0])
                grouped = params.get("grouped", ["true"])[0].lower() not in ("false", "0")
                if offset < 0:
                    raise ValueError("Invalid offset")

                data = get_interactions_list(
                    conn,
                    project_id=ids["project_id"],
                    user_id=ids["user_id"],
                    host_id=ids["host_id"],
                    search=search,
                    start_date=start_date,
                    end_date=end_date,
                    limit=limit,
                    offset=offset,
                    client_source=client_source,
                    classification=classification,
                    sensitivity=sensitivity,
                    grouped=grouped,
                    sort=params.get("sort", ["timestamp"])[0],
                    direction=params.get("direction", ["desc"])[0],
                    cost_min=params.get("cost_min", [None])[0],
                    cost_max=params.get("cost_max", [None])[0],
                    cost_bounds=params.get("cost_bounds", ["0"])[0] == "1",
                )
                self.send_json(data)
            except (ValueError, OverflowError):
                self.send_error(400, "Invalid cost range, search, sort or page")
            except sqlite3.OperationalError as exc:
                if search and any(s in str(exc).lower() for s in
                                  ("fts5", "unterminated string", "no such column", "malformed match")):
                    self.send_error(400, "Invalid full-text query")
                else:
                    raise
            finally:
                conn.close()
            return

        if path.startswith("/api/interaction/") and path.endswith("/metadata"):
            session_id = unquote(path.split("/api/interaction/")[1].split("/")[0])
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                ids = resolve_ids(conn, params)
                data = get_interaction_metadata(conn, session_id, project_id=ids.get("project_id"))
                if not data:
                    self.send_json({"classified": False, "session_id": session_id})
                    return
                self.send_json({"classified": True, "metadata": data})
            finally:
                conn.close()
            return

        if path.startswith("/api/interaction/"):
            session_id = unquote(path.split("/api/interaction/")[1].split("/")[0])
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                ids = resolve_ids(conn, params)
                data = get_interaction_detail(conn, session_id, project_id=ids["project_id"])
                if not data:
                    self.send_error(404, f"Interaction '{session_id}' not found")
                    return
                interaction = data["interaction"]
                if interaction.get("parent_session_id"):
                    interaction["parent_interaction"] = get_parent_interaction(conn, interaction)
                # The copy of the session shown above: without ?project_id a session
                # under two projects would add up both, unlike its row in the list.
                data["cost_profile"] = get_session_cost_profile(
                    conn, session_id, project_id=interaction["project_id"])
                self.send_json(data)
            finally:
                conn.close()
            return

        # ==== CLASSIFICATION STATS ====

        if path == "/api/classifications/tagcloud":
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                ids = resolve_ids(conn, params)
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                client_source = params.get("client", [None])[0]
                data = get_tagcloud_data(
                    conn,
                    project_id=ids["project_id"],
                    user_id=ids["user_id"],
                    host_id=ids["host_id"],
                    start_date=start_date,
                    end_date=end_date,
                    client_source=client_source,
                )
                self.send_json(data)
            finally:
                conn.close()
            return

        if path == "/api/classifications/stats":
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                ids = resolve_ids(conn, params)
                start_date = params.get("start", [None])[0]
                end_date = params.get("end", [None])[0]
                client_source = params.get("client", [None])[0]

                data = get_classification_stats(
                    conn,
                    project_id=ids["project_id"],
                    user_id=ids["user_id"],
                    host_id=ids["host_id"],
                    start_date=start_date,
                    end_date=end_date,
                    client_source=client_source,
                )
                self.send_json(data)
            finally:
                conn.close()
            return

        # ==== AGENT ENDPOINTS (health, info, export) ====

        if path == "/api/health":
            from lav import __version__
            uptime = (datetime.now() - _server_start_time).total_seconds()
            qdrant_status = "not configured"
            if QDRANT_URL:
                try:
                    import urllib.request
                    req = urllib.request.urlopen(f"{QDRANT_URL}/collections/{QDRANT_COLLECTION}", timeout=2)
                    qdrant_status = "connected"
                except Exception:
                    qdrant_status = "unreachable"
            self.send_json({
                "status": "ok",
                "hostname": socket.gethostname(),
                "role": _runtime_config["role"],
                "uptime": round(uptime, 1),
                "version": __version__,
                "db_path": str(UNIFIED_DB_PATH),
                "db_size_bytes": UNIFIED_DB_PATH.stat().st_size if UNIFIED_DB_PATH.exists() else 0,
                "qdrant_url": QDRANT_URL or None,
                "qdrant_status": qdrant_status,
            })
            return

        if path == "/api/info":
            import platform as _platform
            conn = get_read_connection()
            info = {
                "hostname": socket.gethostname(),
                "os": _platform.system(),
                "role": _runtime_config["role"],
            }
            if conn:
                try:
                    sources = run_query(conn, "SELECT DISTINCT source FROM session_sources")
                    sessions_count = run_query(conn, "SELECT COUNT(*) as c FROM interactions")[0]["c"]
                    last_parse = run_query(conn, "SELECT MAX(value) as v FROM parse_state WHERE key LIKE 'last_%'")
                    info["sources"] = [s["source"] for s in sources]
                    info["sessions_count"] = sessions_count
                    info["last_parse"] = last_parse[0]["v"] if last_parse else None
                finally:
                    conn.close()
            if UNIFIED_DB_PATH.exists():
                info["db_size_bytes"] = UNIFIED_DB_PATH.stat().st_size
            agents = _runtime_config.get("agents", [])
            info["agents"] = [a["name"] for a in agents]
            self.send_json(info)
            return

        if path == "/api/export":
            since = params.get("since", ["1970-01-01T00:00:00"])[0]
            limit = int(params.get("limit", [1000])[0])
            self._send_export(lambda conn: export_sessions(conn, since, limit))
            return

        # LAV-98: GET on purpose, an agent-role node has no POST endpoints. The keys
        # travel in the URL, which http.server caps at 64 KB: lav/reconcile.py splits
        # its requests accordingly.
        if path == "/api/export/sessions":
            try:
                keys = [(str(sid), str(name))
                        for sid, name in json.loads(params.get("keys", ["[]"])[0])]
            except (ValueError, TypeError):
                self.send_error(400, "keys must be a JSON list of [session_id, project_name]")
                return
            self._send_export(lambda conn: export_session_keys(conn, keys))
            return

        if path == "/api/manifest":
            since = params.get("since", [None])[0]
            until = params.get("until", [None])[0]
            conn = get_read_connection()
            if not conn:
                self.send_json({"schema_version": 1, "since": since, "until": until, "sessions": []})
                return
            try:
                self.send_json({
                    "schema_version": 1,
                    "since": since,
                    "until": until,
                    "sessions": session_manifest(conn, since=since, until=until),
                })
            except sqlite3.Error as e:
                self.send_error(500, f"Manifest error: {e}")
            finally:
                conn.close()
            return

        # ==== SYNC STATUS ====

        if path == "/api/sync/status":
            self.send_json(_sync_status)
            return

        # ==== SEARCH ====

        if path == "/api/search":
            query = params.get("q", [None])[0]
            if not query:
                self.send_error(400, "q (query) required")
                return

            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                ids = resolve_ids(conn, params)
                limit = int(params.get("limit", [20])[0])
                client_source = params.get("client", [None])[0]
                classification = params.get("classification", [None])[0]
                sensitivity = params.get("sensitivity", [None])[0]
                topic = params.get("topic", [None])[0]
                results = search_messages(
                    conn, query, limit,
                    project_id=ids["project_id"],
                    user_id=ids["user_id"],
                    host_id=ids["host_id"],
                    client_source=client_source,
                    classification=classification,
                    sensitivity=sensitivity,
                    topic=topic,
                )
                self.send_json({
                    "query": query,
                    "results": results,
                    "total": len(results),
                })
            except Exception as e:
                self.send_error(500, f"Search error: {str(e)}")
            finally:
                conn.close()
            return

        # ==== KB ENDPOINTS ====

        if path == "/api/kb/status":
            session_id = params.get("session_id", [None])[0]
            if not session_id:
                self.send_error(400, "session_id required")
                return
            try:
                store = get_kb_store()
                payload = store.get(session_id)
                self.send_json({
                    "indexed": bool(payload),
                    "payload": payload,
                    "session_id": session_id,
                })
            except Exception as e:
                self.send_error(500, f"KB status error: {str(e)}")
            return

        if path == "/api/kb/search":
            query = params.get("q", [None])[0]
            if not query:
                self.send_error(400, "q (query) required")
                return
            limit = int(params.get("limit", [10])[0])
            filters = {}
            if "classification" in params:
                filters["classification"] = params["classification"][0]
            if "tags" in params:
                filters["tags"] = params["tags"][0].split(",")
            if "project" in params:
                filters["project"] = params["project"][0]
            if "user" in params:
                filters["user"] = params["user"][0]
            try:
                store = get_kb_store()
                results = store.search(query, limit=limit, filters=filters if filters else None)
                self.send_json({
                    "query": query,
                    "results": [
                        {"session_id": r.session_id, "score": r.score, "payload": r.payload}
                        for r in results
                    ],
                    "total": len(results),
                })
            except Exception as e:
                self.send_error(500, f"KB search error: {str(e)}")
            return

        if path == "/api/kb/tags":
            try:
                store = get_kb_store(require_openai=False)
                if store is None:
                    self.send_json({"tags": {}, "note": "KB not initialized"})
                    return
                tag_counts = store.list_all_tags()
                self.send_json({"tags": tag_counts})
            except Exception as e:
                self.send_error(500, f"KB tags error: {str(e)}")
            return

        if path == "/api/kb/count":
            try:
                store = get_kb_store(require_openai=False)
                if store is None:
                    self.send_json({"count": 0, "note": "KB not initialized"})
                    return
                self.send_json({"count": store.count()})
            except Exception as e:
                self.send_error(500, f"KB count error: {str(e)}")
            return

        # ==== RETENTION / SETTINGS ====

        if path == "/api/retention/status":
            conn = get_read_connection()
            if not conn:
                self.send_json({"error": "No database"})
                return
            try:
                db_size = UNIFIED_DB_PATH.stat().st_size if UNIFIED_DB_PATH.exists() else 0
                tables = run_query(conn, """
                    SELECT name FROM sqlite_master WHERE type='table'
                    AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts%'
                """)
                table_counts = {}
                for t in tables:
                    try:
                        count = run_query(conn, f"SELECT COUNT(*) as c FROM [{t['name']}]")[0]['c']
                        table_counts[t['name']] = count
                    except:
                        table_counts[t['name']] = -1

                self.send_json({
                    "db_path": str(UNIFIED_DB_PATH),
                    "db_size_bytes": db_size,
                    "db_size_mb": round(db_size / (1024 * 1024), 2),
                    "tables": table_counts,
                })
            finally:
                conn.close()
            return

        # ==== STATIC FILES ====
        if path == "/" or path == "":
            self.path = "/dashboard.html"

        return super().do_GET()

    def do_POST(self):
        """Handle POST requests."""
        # Allowlist is enforced in parse_request(), before any do_* runs.
        parsed = urlparse(self.path)
        path = parsed.path

        # Role gating: agent mode has no POST endpoints
        if _runtime_config["role"] == "agent":
            self.send_error(404, "Endpoint not available in agent mode")
            return

        content_length = int(self.headers.get('Content-Length', 0))
        body = {}
        if content_length > 0:
            raw_body = self.rfile.read(content_length)
            try:
                body = json.loads(raw_body.decode('utf-8'))
            except json.JSONDecodeError:
                self.send_error(400, "Invalid JSON body")
                return

        # LAV-113. A read-only POST keeps names and search terms out of URL logs.
        if path == "/api/classifications/explore":
            text_fields = {"client", "start", "end", "period", "scope", "origin",
                           "search", "label_search", "field", "label"}
            int_fields = {"project_id", "user_id", "host_id", "size"}
            if (not isinstance(body, dict)
                    or body.keys() - text_fields - int_fields - {"pages"}
                    or any(not isinstance(body[k], str) for k in text_fields & body.keys())
                    or any(type(body[k]) is not int for k in int_fields & body.keys())):
                self.send_error(400, "Invalid Tags filters")
                return
            conn = get_read_connection()
            if not conn:
                self.send_error(404, "No database")
                return
            try:
                self.send_json(explore_tags(conn, **body))
            except (ValueError, OverflowError):
                self.send_error(400, "Invalid Tags filters")
            except sqlite3.OperationalError:
                self.send_error(400 if body.get("search") else 500, "Tags query failed")
            finally:
                conn.close()
            return

        # ==== SYNC ====

        if path == "/api/sync":
            scope = body.get("scope", "all")
            project = body.get("project")
            user = body.get("user")
            host = body.get("host")
            source = body.get("source")
            agent = body.get("agent")
            full = body.get("full_reparse", False)

            # Run sync in background thread
            def do_sync():
                sync_data(scope, project=project, user=user, host=host, source=source, full=full, agent=agent)

            thread = threading.Thread(target=do_sync, daemon=True)
            thread.start()

            self.send_json({
                "started": True,
                "scope": scope,
                "message": "Sync started in background. Check /api/sync/status for progress.",
            })
            return

        # ==== KB INDEX ====

        if path == "/api/kb/index":
            session_id = body.get("session_id")
            project = body.get("project")
            user = body.get("user")
            tags = body.get("tags", [])
            pre_metadata = body.get("metadata")

            if not session_id:
                self.send_error(400, "session_id required")
                return

            try:
                conn = get_read_connection()
                if not conn:
                    self.send_error(404, "No database")
                    return

                conv_data = get_interaction_detail(conn, session_id)
                conn.close()

                if not conv_data:
                    self.send_error(404, f"Interaction '{session_id}' not found")
                    return

                indexer = get_kb_indexer()
                payload = indexer.index(
                    session_id=session_id,
                    messages=conv_data["messages"],
                    project=project or conv_data["interaction"].get("project", ""),
                    timestamp=conv_data["interaction"].get("timestamp", ""),
                    user=user or conv_data["interaction"].get("username", ""),
                    custom_tags=tags,
                    pre_metadata=pre_metadata,
                )

                self.send_json({
                    "success": True,
                    "session_id": session_id,
                    "payload": payload,
                })
            except Exception as e:
                self.send_error(500, f"KB index error: {str(e)}")
            return

        self.send_error(404, "Not found")

    def do_DELETE(self):
        """Handle DELETE requests."""
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/api/kb/index":
            session_id = params.get("session_id", [None])[0]
            if not session_id:
                self.send_error(400, "session_id required")
                return
            try:
                store = get_kb_store()
                store.delete(session_id)
                self.send_json({"success": True, "session_id": session_id})
            except Exception as e:
                self.send_error(500, f"KB delete error: {str(e)}")
            return

        self.send_error(404, "Not found")

    def do_OPTIONS(self):
        """Handle CORS preflight requests."""
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _send_export(self, load_sessions):
        """The package ingest_remote_sessions() reads, for /api/export and /api/export/sessions."""
        conn = get_read_connection()
        if not conn:
            self.send_json({
                "schema_version": 1,
                "host": {"hostname": _canonical_hostname()},
                "user": {},
                "exported_at": datetime.now().isoformat(),
                "sessions": [],
            })
            return
        try:
            import platform as _platform
            sessions = load_sessions(conn)
            package = {
                "schema_version": 1,
                "host": {
                    "hostname": _canonical_hostname(),
                    "os_type": _platform.system(),
                    "home_dir": str(Path.home()),
                },
                "user": {
                    "username": getpass.getuser(),
                },
                "exported_at": datetime.now().isoformat(),
                "sessions": sessions,
            }
            self.send_json(package)
        except sqlite3.Error as e:
            # An answer, not a dropped connection: the reconcile reads that as "unreachable".
            self.send_error(500, f"Export error: {e}")
        finally:
            conn.close()

    def send_json(self, data):
        """Send JSON response."""
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, format, *args):
        """Custom log format."""
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {args[0]}")


def _migrate_pricing_columns():
    """LAV-98: every cost query reads the long-context columns of model_pricing, and
    the server's connections are read-only. Without this, a restart after a pull breaks
    the cost pages until the next lav-parse runs init_db(). Never fatal: that parse
    still heals it.
    """
    from lav.pricing import apply_long_context_tiers, migrate_long_context_columns
    if not UNIFIED_DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(str(UNIFIED_DB_PATH), timeout=30)
        try:
            migrate_long_context_columns(conn)
            apply_long_context_tiers(conn)
            # LAV-104: the interactions list reads session_sources.entrypoint
            # (origin class); same reason, same healing by the next parse.
            from lav.parsers.jsonl import _migrate_add_session_entrypoint
            _migrate_add_session_entrypoint(conn)
            # A collector may receive events before the first local parser run.
            from lav import session_events
            conn.executescript(session_events.SCHEMA)
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"[server] startup migration skipped: {e}")


def main():
    _migrate_pricing_columns()
    role = _runtime_config["role"]
    port = _runtime_config.get("port", PORT)
    bind_addr = "0.0.0.0" if _runtime_config.get("listen_on_network") is True else "127.0.0.1"

    server = ThreadingHTTPServer((bind_addr, port), APIHandler)
    print(f"LocalAgentViewer Server")
    print(f"  Role: {role}")
    print(f"  Bind: {bind_addr}:{port}")
    if role != "agent":
        print(f"  Dashboard: http://127.0.0.1:{port}")
        print(f"  API: http://127.0.0.1:{port}/api/data")
    else:
        print(f"  Export: http://127.0.0.1:{port}/api/export")
    print(f"  Database: {UNIFIED_DB_PATH}")
    agents = _runtime_config.get("agents", [])
    if agents:
        print(f"  Remote agents: {', '.join(a['name'] for a in agents)}")
    print(f"  Press Ctrl+C to stop\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped")


if __name__ == "__main__":
    main()
