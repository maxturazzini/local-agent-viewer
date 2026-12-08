#!/usr/bin/env python3
"""
LocalAgentViewer MCP Server

FastMCP server exposing interaction search (SQL + Qdrant semantic),
knowledge base indexing, and sync trigger.

Tools (read):
  - get_interactions: list/search interactions (FTS SQLite)
  - get_interaction_details: full transcript by session_id
  - semantic_search: Qdrant vector search on indexed KB
  - kb_status: check if interaction is indexed

Tools (write, require LAV_API_KEY):
  - kb_index: index interaction into Qdrant (auto-tag via Haiku or pre-metadata)
  - kb_remove: remove interaction from Qdrant
  - kb_update_tags: update tags without re-embedding
  - sync: trigger data re-parse

Auth (LAV-103): the key travels in the HTTP `Authorization: Bearer <key>`
header. The `api_key` tool argument is kept for backward compatibility only.
Modes and the HTTP guard are documented in docs/remote-mcp-server.md.
"""

import hmac
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Optional

import lav  # noqa: F401 — triggers .env loading
from fastmcp import FastMCP
from lav import config
from lav.config import UNIFIED_DB_PATH, QDRANT_DATA_DIR, QDRANT_COLLECTION, QDRANT_URL

# Lazy imports to avoid loading heavy deps at startup.
# The lock guards cold-start initialization under the streamable-http transport,
# where concurrent requests can otherwise race on Qdrant file-mode file locks.
_kb_store = None
_kb_store_lock = threading.Lock()


def _get_read_connection() -> Optional[sqlite3.Connection]:
    """Read-only connection to the unified DB."""
    if not UNIFIED_DB_PATH.exists():
        return None
    conn = sqlite3.connect(str(UNIFIED_DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _get_kb_store():
    """Lazy-init Qdrant vector store (HTTP or file mode), thread-safe."""
    global _kb_store
    if _kb_store is not None:
        return _kb_store
    with _kb_store_lock:
        if _kb_store is None:
            from lav.qdrant.store import InteractionVectorStore
            if QDRANT_URL:
                _kb_store = InteractionVectorStore(url=QDRANT_URL, collection=QDRANT_COLLECTION)
            else:
                QDRANT_DATA_DIR.mkdir(parents=True, exist_ok=True)
                _kb_store = InteractionVectorStore(data_path=QDRANT_DATA_DIR, collection=QDRANT_COLLECTION)
            _kb_store.ensure_collection()
    return _kb_store


# ── Auth (LAV-103) ──────────────────────────────────────────
#
# Two levels, two env vars, the same ones the `lav` CLI reads:
#   LAV_READ_API_KEY  unset = read tools open; set = a key is required
#   LAV_API_KEY       unset = write tools disabled; set = this key is required
# The write key also grants read: whoever may write may read.
#
# Where the key comes from, in order:
#   1. HTTP `Authorization: Bearer <key>` — the supported way. The client
#      sends it on every request; the model never sees it.
#   2. the `api_key` tool argument — LEGACY, kept so existing callers do not
#      break. It puts the key in the model's hands and in every transcript
#      LAV itself indexes, so new clients must not use it.
# On stdio there are no headers, so only (2) applies, exactly as before.

def _bearer_token() -> str:
    """Bearer token of the current HTTP request; '' on stdio or with no header."""
    from fastmcp.server.dependencies import get_http_headers
    header = get_http_headers(include={"authorization"}).get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _key_matches(candidate: Optional[str], expected: str) -> bool:
    """Constant-time comparison; an empty candidate or expected never matches."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode(), expected.encode())


def _check_api_key(api_key: Optional[str] = None) -> bool:
    """Write level: bearer or legacy api_key must equal LAV_API_KEY.

    LAV_API_KEY unset = write tools disabled (unchanged since the first version).
    """
    expected = os.environ.get("LAV_API_KEY", "")
    return any(_key_matches(c, expected) for c in (_bearer_token(), api_key))


def _check_read_api_key(api_key: Optional[str] = None) -> bool:
    """Read level: open when LAV_READ_API_KEY is unset (backwards compatible),
    otherwise bearer or legacy api_key must equal the read key or the write key.
    """
    read_key = os.environ.get("LAV_READ_API_KEY", "")
    if not read_key:
        return True
    write_key = os.environ.get("LAV_API_KEY", "")
    return any(_key_matches(c, k)
               for c in (_bearer_token(), api_key)
               for k in (read_key, write_key))


_READ_DENIED = {"error": "Invalid or missing key (LAV_READ_API_KEY): send it as "
                         "'Authorization: Bearer <key>' (HTTP) or api_key (stdio, legacy)"}
_WRITE_DENIED = {"error": "Invalid or missing key (LAV_API_KEY): send it as "
                          "'Authorization: Bearer <key>' (HTTP) or api_key (stdio, legacy)"}

class _HttpGuard:
    """ASGI guard in front of the streamable-http app (LAV-103).

    1. Peer allowlist: config.json `allowed_clients`, the same list and the
       same rule as lav-server (config.client_allowed: empty = open, loopback
       always passes). Not allowed -> 403.
    2. Bearer: only when LAV_READ_API_KEY is set, i.e. when reads are not open.
       Every request must carry the read key or the write key -> else 401.
       With LAV_READ_API_KEY unset nothing is checked here, and write tools
       still check their key per call.

    Checks the SOCKET peer (ASGI scope["client"]), never a forwarded header.
    """

    def __init__(self, app, networks):
        self.app = app
        self.networks = networks

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        peer = (scope.get("client") or ("",))[0]
        if not config.client_allowed(peer, self.networks):
            print(f"[lav-mcp] denied {peer} (not in allowed_clients)", file=sys.stderr)
            return await self._reply(send, 403, b"Client address not allowed")
        read_key = os.environ.get("LAV_READ_API_KEY", "")
        if read_key:
            header = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
            scheme, _, token = header.partition(" ")
            token = token.strip() if scheme.lower() == "bearer" else ""
            write_key = os.environ.get("LAV_API_KEY", "")
            if not (_key_matches(token, read_key) or _key_matches(token, write_key)):
                return await self._reply(send, 401, b"Missing or invalid bearer token",
                                         [(b"www-authenticate", b'Bearer realm="lav-mcp"')])
        return await self.app(scope, receive, send)

    @staticmethod
    async def _reply(send, status, body, extra_headers=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode()),
                                *extra_headers]})
        await send({"type": "http.response.body", "body": body})


# ── MCP Server ──────────────────────────────────────────────

mcp = FastMCP(
    "local-agent-viewer",
    instructions=(
        "Search and explore Claude Code interaction history. "
        "Supports SQL full-text search, Qdrant semantic search, "
        "and data sync triggers."
    ),
)


@mcp.tool()
def get_interactions(
    search: Optional[str] = None,
    project: Optional[str] = None,
    user: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    limit: int = 20,
    api_key: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    origin: Optional[str] = None,
) -> dict:
    """List interactions with optional filters.

    Args:
        search: Full-text search in message content
        project: Filter by project name
        user: Filter by username
        start: Legacy alias of since
        end: Legacy alias of until
        limit: Max results (default 20)
        since: Sessions with activity from this point: YYYY-MM-DD, YYYY-MM, 7d,
            today, yesterday or an ISO datetime (local time)
        until: Activity up to this point, same forms; a day or month is included whole
        origin: Comma-separated origin classes to keep: interactive, relayed,
            automated, harness, unknown. Every row carries its `origin`.
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_read_api_key(api_key):
        return _READ_DENIED

    from lav.queries import get_interactions_list, run_query, parse_period_bound

    try:
        since_b = parse_period_bound(since or start)
        until_b = parse_period_bound(until or end, end=True)
    except ValueError as e:
        return {"error": str(e)}
    origins = [o.strip() for o in origin.split(",")] if origin else None

    conn = _get_read_connection()
    if not conn:
        return {"error": "No database. Run sync first."}

    try:
        # Resolve names to IDs
        project_id = None
        user_id = None
        if project:
            row = run_query(conn, "SELECT id FROM projects WHERE name = ?", [project])
            if row:
                project_id = row[0]["id"]
        if user:
            row = run_query(conn, "SELECT id FROM users WHERE username = ?", [user])
            if row:
                user_id = row[0]["id"]

        data = get_interactions_list(
            conn,
            project_id=project_id,
            user_id=user_id,
            search=search,
            since=since_b,
            until=until_b,
            origins=origins,
            limit=limit,
            grouped=False,  # search must surface every session (incl. slaves), not collapse to masters
        )
        return data
    finally:
        conn.close()


@mcp.tool()
def get_interaction_details(session_id: str, api_key: Optional[str] = None) -> dict:
    """Get full interaction transcript by session ID.

    Args:
        session_id: The interaction session UUID
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_read_api_key(api_key):
        return _READ_DENIED

    from lav.queries import get_interaction_detail

    conn = _get_read_connection()
    if not conn:
        return {"error": "No database. Run sync first."}

    try:
        data = get_interaction_detail(conn, session_id)
        if not data:
            return {"error": f"Interaction '{session_id}' not found"}
        return data
    finally:
        conn.close()


@mcp.tool()
def semantic_search(
    query: str,
    limit: int = 10,
    classification: Optional[str] = None,
    tags: Optional[str] = None,
    project: Optional[str] = None,
    api_key: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> dict:
    """Semantic search in the indexed knowledge base (Qdrant).

    Args:
        query: Natural language search query
        limit: Max results (default 10)
        classification: Filter by type (development, meeting, analysis, brainstorm, support, learning)
        tags: Comma-separated tags to filter by
        project: Filter by project name
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
        since: Only sessions with activity from this point (same forms as get_interactions)
        until: Only sessions with activity up to this point
    """
    if not _check_read_api_key(api_key):
        return _READ_DENIED

    session_ids = None
    if since or until:
        from lav.queries import parse_period_bound, period_session_ids
        try:
            since_b = parse_period_bound(since)
            until_b = parse_period_bound(until, end=True)
        except ValueError as e:
            return {"error": str(e)}
        conn = _get_read_connection()
        if not conn:
            return {"error": "No database. Run sync first."}
        try:
            session_ids = period_session_ids(conn, since_b, until_b)
        finally:
            conn.close()

    try:
        store = _get_kb_store()
    except Exception as e:
        return {"error": f"KB not available: {e}"}

    filters = {}
    if classification:
        filters["classification"] = classification
    if tags:
        filters["tags"] = [t.strip() for t in tags.split(",")]
    if project:
        filters["project"] = project

    results = store.search(query, limit=limit, filters=filters if filters else None,
                           session_ids=session_ids)
    return {
        "query": query,
        "results": [
            {"session_id": r.session_id, "score": r.score, "payload": r.payload}
            for r in results
        ],
        "total": len(results),
    }


@mcp.tool()
def sync(
    scope: str = "all",
    project: Optional[str] = None,
    source: Optional[str] = None,
    full_reparse: bool = False,
    api_key: Optional[str] = None,
) -> dict:
    """Trigger data sync/re-parse. Requires API key.

    Args:
        scope: Sync scope - "all", "project", or "source"
        project: Project name (required when scope="project")
        source: Source type (required when scope="source"): claude_code, codex_cli, cowork_desktop
        full_reparse: If true, re-parse all files (not just new ones)
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_api_key(api_key):
        return _WRITE_DENIED

    # Import sync_data from server module
    from lav.server import sync_data

    result = sync_data(
        scope=scope,
        project=project,
        source=source,
        full=full_reparse,
    )
    return result


@mcp.tool()
def kb_index(
    session_id: str,
    tags: Optional[str] = None,
    pre_metadata: Optional[str] = None,
    api_key: Optional[str] = None,
) -> dict:
    """Index an interaction into the semantic knowledge base (Qdrant).

    Retrieves the interaction from SQLite, generates metadata via Haiku
    (or uses pre-computed metadata), embeds the content, and stores in Qdrant.

    Args:
        session_id: The interaction session UUID to index
        tags: Optional comma-separated tags (e.g. "importante,cliente-coop")
        pre_metadata: Optional JSON string with pre-computed metadata
            (keys: summary, classification, topics, people, clients).
            If provided, skips Haiku auto-tagging.
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_api_key(api_key):
        return _WRITE_DENIED

    try:
        store = _get_kb_store()
    except Exception as e:
        return {"error": f"KB not available: {e}"}

    # Get interaction from SQLite
    from lav.queries import get_interaction_detail
    conn = _get_read_connection()
    if not conn:
        return {"error": "No database. Run sync first."}

    try:
        data = get_interaction_detail(conn, session_id)
    finally:
        conn.close()

    if not data:
        return {"error": f"Interaction '{session_id}' not found in SQLite"}

    conv = data["interaction"]
    messages = data["messages"]

    # Parse optional inputs
    tag_list = [t.strip() for t in tags.split(",")] if tags else []
    metadata = json.loads(pre_metadata) if pre_metadata else None

    # Index via InteractionIndexer
    from lav.qdrant.indexer import InteractionIndexer
    indexer = InteractionIndexer(store)

    try:
        payload = indexer.index(
            session_id=session_id,
            messages=messages,
            project=conv.get("project_name", ""),
            timestamp=conv.get("timestamp", ""),
            user=conv.get("username", ""),
            custom_tags=tag_list if tag_list else None,
            pre_metadata=metadata,
        )
    except Exception as e:
        return {"error": f"Indexing failed: {e}"}

    return {
        "status": "indexed",
        "session_id": session_id,
        "payload": payload,
    }


@mcp.tool()
def kb_remove(
    session_id: str,
    api_key: Optional[str] = None,
) -> dict:
    """Remove an interaction from the semantic knowledge base (Qdrant).

    Args:
        session_id: The interaction session UUID to remove
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_api_key(api_key):
        return _WRITE_DENIED

    try:
        store = _get_kb_store()
    except Exception as e:
        return {"error": f"KB not available: {e}"}

    store.delete(session_id)
    return {"status": "removed", "session_id": session_id}


@mcp.tool()
def kb_status(
    session_id: str,
    api_key: Optional[str] = None,
) -> dict:
    """Check if an interaction is indexed in the knowledge base.

    Args:
        session_id: The interaction session UUID to check
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_read_api_key(api_key):
        return _READ_DENIED

    try:
        store = _get_kb_store()
    except Exception as e:
        return {"error": f"KB not available: {e}"}

    indexed = store.is_indexed(session_id)
    payload = store.get(session_id) if indexed else None

    return {
        "session_id": session_id,
        "indexed": indexed,
        "payload": payload,
    }


@mcp.tool()
def kb_update_tags(
    session_id: str,
    tags: str,
    api_key: Optional[str] = None,
) -> dict:
    """Update tags on an indexed interaction without re-embedding.

    Args:
        session_id: The interaction session UUID
        tags: Comma-separated tags (replaces existing tags)
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
    """
    if not _check_api_key(api_key):
        return _WRITE_DENIED

    try:
        store = _get_kb_store()
    except Exception as e:
        return {"error": f"KB not available: {e}"}

    if not store.is_indexed(session_id):
        return {"error": f"Interaction '{session_id}' not indexed. Use kb_index first."}

    tag_list = [t.strip() for t in tags.split(",")]
    store.update_tags(session_id, tag_list)

    return {
        "status": "updated",
        "session_id": session_id,
        "tags": tag_list,
    }


@mcp.tool()
def manage_pricing(
    action: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    input_price_per_mtok: Optional[float] = None,
    output_price_per_mtok: Optional[float] = None,
    cache_write_price_per_mtok: float = 0,
    cache_read_price_per_mtok: float = 0,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    notes: Optional[str] = None,
    long_context_threshold: Optional[int] = None,
    lc_input: Optional[float] = None,
    lc_output: Optional[float] = None,
    lc_cache_write: Optional[float] = None,
    lc_cache_read: Optional[float] = None,
) -> dict:
    """Manage model pricing data for cost tracking.

    Args:
        action: "list" (read), "add" (write), or "lookup" (returns prompt for web search)
        api_key: LEGACY, stdio only. Over HTTP leave it empty: the client sends the key in the Authorization header.
        model: Model name (required for add and lookup)
        provider: Provider name (anthropic, openai, etc.)
        input_price_per_mtok: Input price per 1M tokens (required for add)
        output_price_per_mtok: Output price per 1M tokens (required for add)
        cache_write_price_per_mtok: Cache write price per 1M tokens (default 0)
        cache_read_price_per_mtok: Cache read price per 1M tokens (default 0)
        from_date: Start date YYYY-MM-DD (required for add)
        to_date: End date YYYY-MM-DD, exclusive (optional, NULL = current)
        notes: Optional notes
        long_context_threshold: Prompt tokens (input + cache read + cache write) above
            which a single request pays the lc_* prices. Tier fields left out are
            inherited from the row this add closes or replaces.
        lc_input: Input price per 1M tokens over the threshold
        lc_output: Output price per 1M tokens over the threshold
        lc_cache_write: 5-minute cache write price per 1M tokens over the threshold
        lc_cache_read: Cache read price per 1M tokens over the threshold
    """
    if action == "list":
        if not _check_read_api_key(api_key):
            return _READ_DENIED
        conn = _get_read_connection()
        if not conn:
            return {"error": "No database. Run sync first."}
        try:
            from lav.pricing import get_pricing
            return {"pricing": get_pricing(conn, model=model)}
        finally:
            conn.close()

    elif action == "add":
        if not _check_api_key(api_key):
            return _WRITE_DENIED
        if not model or input_price_per_mtok is None or output_price_per_mtok is None or not from_date:
            return {"error": "model, input_price_per_mtok, output_price_per_mtok, and from_date are required"}
        conn = sqlite3.connect(str(UNIFIED_DB_PATH))
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            from lav.pricing import upsert_pricing
            upsert_pricing(
                conn, model=model, input_price=input_price_per_mtok,
                output_price=output_price_per_mtok, from_date=from_date,
                provider=provider, cache_write=cache_write_price_per_mtok,
                cache_read=cache_read_price_per_mtok, to_date=to_date,
                notes=notes, long_context_threshold=long_context_threshold,
                lc_input=lc_input, lc_output=lc_output,
                lc_cache_write=lc_cache_write, lc_cache_read=lc_cache_read,
            )
            return {"status": "added", "model": model, "from_date": from_date}
        finally:
            conn.close()

    elif action == "lookup":
        if not _check_read_api_key(api_key):
            return _READ_DENIED
        if not model:
            return {"error": "model is required for lookup"}
        provider_str = f" ({provider})" if provider else ""
        prompt = (
            f'Search the web for the current API pricing of model "{model}"{provider_str}.\n'
            f"Find the official pricing page for the provider.\n"
            f"Extract these values in USD per million tokens:\n"
            f"- Input token price\n"
            f"- Output token price\n"
            f"- Cached input price (if available, otherwise 0)\n"
            f"- Cache write price (if available, otherwise 0)\n"
            f"- Long-context tier, if the price list charges more above a prompt "
            f"length: the threshold in tokens and the prices above it (otherwise null)\n\n"
            f"Return ONLY a JSON object:\n"
            f'{{"input_price_per_mtok": X, "output_price_per_mtok": X, '
            f'"cache_write_price_per_mtok": X, "cache_read_price_per_mtok": X, '
            f'"long_context_threshold": X, "lc_input": X, "lc_output": X, '
            f'"lc_cache_write": X, "lc_cache_read": X}}\n\n'
            f"Provider pricing pages:\n"
            f"- Anthropic: https://docs.anthropic.com/en/docs/about-claude/pricing\n"
            f"- OpenAI: https://platform.openai.com/docs/pricing"
        )
        return {"lookup_prompt": prompt, "model": model, "provider": provider}

    else:
        return {"error": f"Unknown action '{action}'. Use 'list', 'add', or 'lookup'."}


def main():
    transport = os.getenv("LAV_MCP_TRANSPORT", "stdio").lower()
    if transport in ("streamable-http", "http"):
        from starlette.middleware import Middleware
        host = os.getenv("LAV_MCP_HOST", "127.0.0.1")
        port = int(os.getenv("LAV_MCP_PORT", "8765"))
        networks = config.parse_allowed_clients(
            config.load_runtime_config().get("allowed_clients"), who="lav-mcp")
        read_auth = bool(os.environ.get("LAV_READ_API_KEY"))
        write_on = bool(os.environ.get("LAV_API_KEY"))
        # One line at startup saying who can get in: the guard is the only
        # control on this port, and an open mode must never be a surprise.
        print(f"[lav-mcp] http://{host}:{port}/mcp  "
              f"allowed_clients={[str(n) for n in networks] or 'ANY'} (+loopback)  "
              f"read={'bearer required' if read_auth else 'OPEN'}  "
              f"write={'bearer required' if write_on else 'disabled'}",
              file=sys.stderr)
        if host not in ("127.0.0.1", "localhost", "::1") and not networks and not read_auth:
            print("[lav-mcp] WARNING: listening beyond loopback with no allowed_clients "
                  "and no LAV_READ_API_KEY: every interaction is readable by anyone "
                  "who can reach this port", file=sys.stderr)
        mcp.run(transport="streamable-http", host=host, port=port,
                middleware=[Middleware(_HttpGuard, networks=networks)])
    else:
        mcp.run()


if __name__ == "__main__":
    main()
