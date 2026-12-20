#!/bin/bash
# LAV LaunchAgent / cron wrapper for local incremental parsing and collector pulls.
# The collector's scheduled pull catches updates whose notification was missed.
#
# Both roles then run the LAV-78 tool-outcome heal (step 3) — it is local-only
# and needs no server, no API key and no network.
#
# install.sh passes the CLI bin directory and checkout directory as arguments.
# Older LaunchAgents can still run the wrapper with no arguments.

BIN_DIR="${1:-${LAV_VENV:-${VIRTUAL_ENV:-$HOME/.local/lav-venv}}/bin}"
PROJECT_DIR="${2:-}"
LOG="$HOME/.local/logs/lav-parser.log"

log() { echo "$(date -Iseconds) $1" >> "$LOG"; }
mkdir -p "$(dirname "$LOG")" || exit 1

if [ ! -x "$BIN_DIR/lav-parse" ]; then
    log "ERROR: lav-parse not found in $BIN_DIR"
    exit 1
fi

# 1) Local incremental parse (always).
log "START incremental parse"
OUTPUT=$("$BIN_DIR/lav-parse" --include-cowork 2>&1)
EXIT_CODE=$?
if [ $EXIT_CODE -ne 0 ]; then
    log "ERROR (exit $EXIT_CODE): $OUTPUT"
    exit $EXIT_CODE
fi
SUMMARY=$(echo "$OUTPUT" | tail -5)
log "OK local parse: $SUMMARY"

# 2) Trigger pull from all configured remote agents via /api/sync scope=agent.
#    No-op on machines without configured agents (lav-server returns quickly).
#    An LAV_API_KEY in the checkout .env enables this legacy scheduled pull.
if [ -z "$PROJECT_DIR" ] && [ -x "$BIN_DIR/python" ]; then
    PROJECT_DIR=$("$BIN_DIR/python" -c 'from lav import PROJECT_ROOT; print(PROJECT_ROOT)' 2>/dev/null)
fi
ENV_FILE="$PROJECT_DIR/.env"
if [ -n "$PROJECT_DIR" ] && [ -f "$ENV_FILE" ]; then
    LAV_API_KEY=$(grep -E "^LAV_API_KEY=" "$ENV_FILE" | head -1 | cut -d= -f2-)
    if [ -n "$LAV_API_KEY" ]; then
        RESP=$(curl -s -m 240 -X POST \
            -H "Authorization: Bearer $LAV_API_KEY" \
            -H "Content-Type: application/json" \
            -d '{"scope":"agent"}' \
            http://127.0.0.1:8764/api/sync 2>&1)
        log "agent sync trigger: $RESP"
    else
        log "WARN: LAV_API_KEY not found in $ENV_FILE — skipping agent sync"
    fi
else
    log "INFO: checkout .env not found — skipping agent sync"
fi

# 3) Heal tool outcomes (LAV-78).
#    A tool_result that lands after its tool_use was already parsed leaves
#    is_error/duration_ms NULL on the row. The agent repairs its own row on a
#    later parse, but that repair never reaches the collector: /api/export pages
#    child rows by the tool call's OWN timestamp (already behind the cursor) and
#    the ingest is NOT EXISTS-guarded, so an existing row is never updated.
#    So each node heals itself from messages.content, which both already hold
#    verbatim — no reparse, no re-sync, no watermark touched.
#
#    Incremental on purpose: only sessions active in the lookback window. The
#    window must cover the worst realistic PULL LAG, not just this schedule
#    interval, because on the collector the timestamps are the agent's own
#    (when the work happened), not when it was ingested — rows that arrive late
#    still carry old timestamps. 72h covers a weekend of laptop sleep or a
#    collector outage. Widen it after a longer outage with
#    LAV_BACKFILL_LOOKBACK_HOURS, or run the command once without --since.
#
#    Never fatal: the parse and the sync above already succeeded and must stay
#    counted. Silently skipped on a node whose checkout predates the command,
#    so this file is safe to deploy on either node first.
BACKFILL_HOURS="${LAV_BACKFILL_LOOKBACK_HOURS:-72}"
if [ -x "$BIN_DIR/lav" ] && "$BIN_DIR/lav" backfill tool-outcomes --help > /dev/null 2>&1; then
    SINCE=$(date -u -v-"${BACKFILL_HOURS}"H +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
            || date -u -d "${BACKFILL_HOURS} hours ago" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
    if [ -z "$SINCE" ]; then
        log "WARN: could not compute a --since window — skipping tool-outcomes backfill"
    else
        BF_OUTPUT=$("$BIN_DIR/lav" backfill tool-outcomes \
            --since "$SINCE" --progress-every 0 --format brief 2>&1)
        BF_EXIT=$?
        if [ $BF_EXIT -ne 0 ]; then
            log "WARN tool-outcomes backfill failed (exit $BF_EXIT): $(echo "$BF_OUTPUT" | tail -3 | tr '\n' ' ')"
        else
            log "OK tool-outcomes backfill (since $SINCE): $(echo "$BF_OUTPUT" | grep -m1 '^APPLIED' || echo "$BF_OUTPUT" | tail -1)"
        fi
    fi
else
    log "INFO: lav backfill tool-outcomes unavailable in $VENV — skipping (pre-LAV-78 checkout)"
fi

# 4) Cloud sessions: Cowork remote / Claude Code cloud (LAV-94).
#    `--scheduled` teleports new sessions ONLY on the node whose config.json has
#    "cowork_remote_fetch": true (the one with Claude Desktop), at most 3 per run
#    and never one active in the last 30 min. Every node then re-parses whatever
#    sits in ~/.local/share/local-agent-viewer/cowork-remote/sessions/ — that
#    folder is copied over to the collector, because old sessions never travel
#    over sync. Exit 2 = another fetch holds the lock.
#
#    Never fatal, and skipped on a node whose checkout predates the command.
if [ -x "$BIN_DIR/lav-parse-cowork-remote" ]; then
    CR_OUTPUT=$("$BIN_DIR/lav-parse-cowork-remote" --scheduled --max-fetch 3 2>&1)
    CR_EXIT=$?
    if [ $CR_EXIT -ne 0 ]; then
        log "WARN cowork_remote (exit $CR_EXIT): $(echo "$CR_OUTPUT" | grep -E 'FAILED|error|running' | tail -3 | tr '\n' ' ')"
    else
        log "OK cowork_remote: $(echo "$CR_OUTPUT" | grep -m1 'Sessions:' || echo "$CR_OUTPUT" | tail -1)"
    fi
else
    log "INFO: lav-parse-cowork-remote unavailable in $VENV — skipping (pre-LAV-94 checkout)"
fi
