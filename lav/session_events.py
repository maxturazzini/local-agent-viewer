"""Lifecycle signals from local agent transcripts, without transcript content."""

from datetime import datetime, timezone


EVENT_COLUMNS = (
    "session_id", "project_id", "user_id", "host_id", "timestamp",
    "event_type", "event_key", "turn_id", "message_uuid", "duration_ms",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS session_events (
    session_id TEXT NOT NULL,
    project_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    host_id INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'turn_start', 'turn_complete', 'abort', 'response', 'human', 'wait_start', 'wait_end', 'context'
    )),
    event_key TEXT NOT NULL,
    turn_id TEXT,
    message_uuid TEXT,
    duration_ms INTEGER CHECK (duration_ms >= 0),
    PRIMARY KEY (session_id, project_id, event_key)
);
CREATE INDEX IF NOT EXISTS idx_session_events_timestamp
    ON session_events(timestamp, session_id, project_id);
CREATE INDEX IF NOT EXISTS idx_session_events_session
    ON session_events(session_id, project_id, timestamp);
"""

_INSERT = (
    f"INSERT OR IGNORE INTO session_events ({', '.join(EVENT_COLUMNS)}) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def event_timestamp(value):
    """Use a sortable UTC timestamp with the same precision as the transcripts."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def insert_event(conn, identity, event):
    """Insert a local or exported event using the destination node's ID mapping."""
    timestamp = event_timestamp(event.get("timestamp"))
    key = event.get("event_key")
    if not timestamp or not isinstance(key, str) or not key or not identity[0]:
        return 0
    return conn.execute(_INSERT, (
        *identity, timestamp, event.get("event_type"), key,
        event.get("turn_id"), event.get("message_uuid"), _duration(event.get("duration_ms")),
    )).rowcount


def _duration(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _event(timestamp, kind, discriminator, turn_id=None, uuid=None, duration=None):
    if not discriminator:
        return None
    return {
        "timestamp": timestamp,
        "event_type": kind,
        "event_key": f"{kind}:{discriminator}",
        "turn_id": turn_id or None,
        "message_uuid": uuid or None,
        "duration_ms": duration,
    }


def _claude_user_input(record, blocks, strip_tags):
    if (record.get("promptSource") == "system" or record.get("rowSource") == "harness"
            or any(record.get(flag) for flag in (
                "isMeta", "isCompactSummary", "isVisibleInTranscriptOnly",
                "sourceToolAssistantUUID", "isSynthetic",
            ))):
        return False
    return any(
        b.get("type") == "image" or
        (b.get("type") == "text" and isinstance(b.get("text"), str)
         and strip_tags(b["text"]).strip())
        for b in blocks
    )


class ClaudeEvents:
    def __init__(self):
        self.turn_id = None
        self.responses = {}
        self.waits = {}
        self.aborted = False

    def observe(self, record, timestamp, strip_tags, ordinal):
        kind = record.get("type")
        uuid = record.get("uuid")
        message = record.get("message") or {}
        if not isinstance(message, dict):
            return
        content = message.get("content")
        blocks = ([{"type": "text", "text": content}] if isinstance(content, str)
                  else [b for b in content if isinstance(b, dict)] if isinstance(content, list)
                  else [])

        if (record.get("interruptedByCancel") or record.get("interruptedByShutdown")
                or record.get("interruptedMessageId") or record.get("isAbortedMidStream")
                or (kind == "user" and any(
                    b.get("text") in ("[Request interrupted by user]",
                                      "[Request interrupted by user for tool use]")
                    for b in blocks
                ))):
            self.aborted = True
            yield _event(timestamp, "abort", self.turn_id or uuid or timestamp, self.turn_id,
                         uuid if kind in ("user", "assistant") else None)
            for call_id in list(self.waits):
                yield _event(timestamp, "wait_end", call_id, self.waits.pop(call_id))
            return

        if kind == "user":
            if _claude_user_input(record, blocks, strip_tags):
                self.turn_id = uuid or record.get("promptId") or timestamp
                self.aborted = False
                yield _event(timestamp, "human", uuid or timestamp, self.turn_id, uuid)
                yield _event(timestamp, "turn_start", self.turn_id, self.turn_id, uuid)
            elif uuid and any(b.get('type') in ('text', 'image') for b in blocks) and (
                    record.get('promptSource') == 'system' or record.get('rowSource') == 'harness'
                    or record.get('isMeta') or record.get('isSynthetic') or record.get('isCompactSummary')):
                # The messages table loses these flags. Preserve negative evidence
                # so the legacy fallback cannot turn scheduled prompts into people.
                yield _event(timestamp, 'context', uuid, uuid=uuid)
            for block in blocks:
                call_id = block.get("tool_use_id")
                if block.get("type") == "tool_result" and call_id in self.waits:
                    yield _event(timestamp, "wait_end", call_id, self.waits.pop(call_id), uuid)

        elif kind == "assistant":
            for block in blocks:
                call_id = block.get("id")
                if block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion" and call_id:
                    self.waits[call_id] = self.turn_id
                    yield _event(timestamp, "wait_start", call_id, self.turn_id, uuid)
            if message.get("stop_reason") == "end_turn" and not self.aborted:
                api_id = message.get("id") or uuid or timestamp
                # One API message can be written as separate thinking and text blocks.
                # Prefer the visible text's UUID when both are available.
                has_text = any(b.get("type") == "text" and b.get("text") for b in blocks)
                previous = self.responses.get(api_id)
                if previous is None or (has_text and not previous[0]):
                    self.responses[api_id] = (
                        bool(has_text), _event(timestamp, "response", api_id, self.turn_id, uuid), ordinal,
                    )

        elif kind == "system" and record.get("subtype") == "turn_duration" and not self.aborted:
            yield _event(timestamp, "turn_complete", self.turn_id or uuid or timestamp, self.turn_id,
                         duration=record.get("durationMs"))


_CODEX_LIFECYCLE = {
    "task_started": "turn_start", "task_complete": "turn_complete", "turn_aborted": "abort",
}
_SYNC_USER_INPUT = {"request_user_input", "functions.request_user_input"}


def _codex_text(payload):
    blocks = payload.get("content")
    if isinstance(blocks, str):
        return blocks.strip()
    if not isinstance(blocks, list):
        return ""
    return "\n".join(
        block["text"] for block in blocks if isinstance(block, dict)
        and isinstance(block.get("text"), str)
    ).strip()


def _codex_delegation(text):
    return text.lstrip().startswith(("<realtime_delegation", "<codex_delegation", "<task>"))


def _codex_user_input(payload, text, strip_tags):
    if _codex_delegation(text):
        return False
    if strip_tags(text):
        return True
    content = payload.get("content")
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") in ("input_image", "input_audio")
        for block in content
    )


class CodexEvents:
    def __init__(self):
        self.turn_id = None
        self.humans = []
        self.pending_user_message = None
        self.sync_waits = {}

    def observe(self, event_type, payload, timestamp, current_turn, strip_tags, ordinal, uuid=None):
        metadata = payload.get("internal_chat_message_metadata_passthrough")
        metadata_turn = metadata.get("turn_id") if isinstance(metadata, dict) else None
        turn_id = payload.get("turn_id") or metadata_turn or self.turn_id or current_turn
        kind = payload.get("type")
        if event_type == "event_msg":
            if kind in _CODEX_LIFECYCLE:
                if kind == "task_started":
                    self.turn_id = turn_id
                yield _event(timestamp, _CODEX_LIFECYCLE[kind], turn_id or timestamp, turn_id,
                             duration=payload.get("duration_ms"))
                if kind == "turn_aborted":
                    for call_id, waiting_turn in list(self.sync_waits.items()):
                        if waiting_turn == turn_id:
                            yield _event(timestamp, "wait_end", call_id, self.sync_waits.pop(call_id))
            elif kind == "user_message":
                message = payload.get("message")
                text = message.strip() if isinstance(message, str) else ""
                if not _codex_delegation(text):
                    self._human(timestamp, turn_id, strip_tags(text), ordinal, None, explicit=True)
            return
        if event_type != "response_item":
            return

        if kind == "message":
            if payload.get("role") == "user":
                text = _codex_text(payload)
                if _codex_user_input(payload, text, strip_tags):
                    self._human(timestamp, turn_id, strip_tags(text), ordinal, uuid)
            elif payload.get("role") == "assistant" and payload.get("phase") == "final_answer":
                yield _event(timestamp, "response", payload.get("id") or uuid or timestamp, turn_id, uuid)
            return

        call_id = payload.get("call_id")
        if not call_id:
            return
        if kind == "function_call":
            name = payload.get("name")
            if name in _SYNC_USER_INPUT:
                self.sync_waits[call_id] = turn_id
                yield _event(timestamp, "wait_start", call_id, turn_id)
        elif kind == "function_call_output":
            if call_id in self.sync_waits:
                yield _event(timestamp, "wait_end", call_id, self.sync_waits.pop(call_id))

    def _human(self, timestamp, turn_id, text, ordinal, uuid, explicit=False):
        previous = self.pending_user_message
        if previous is not None:
            event, prev_text, prev_ordinal, prev_explicit = previous
            elapsed = datetime.fromisoformat(timestamp) - datetime.fromisoformat(event["timestamp"])
            if (explicit != prev_explicit and event["turn_id"] == turn_id
                    and text == prev_text and abs(elapsed.total_seconds()) <= 1):
                if uuid:
                    event["message_uuid"] = uuid
                self.humans.append((event, prev_ordinal))
                self.pending_user_message = None
                return
            self.humans.append((event, prev_ordinal))
        key = f"{turn_id or ''}:{timestamp}"
        self.pending_user_message = (_event(timestamp, "human", key, turn_id, uuid),
                                     text, ordinal, explicit)

    def human_events(self):
        yield from self.humans
        if self.pending_user_message:
            event, _, ordinal, _ = self.pending_user_message
            yield event, ordinal


_COWORK_PERMISSION_DECISIONS = {"once": True, "always": True, "deny": False}


class CoworkEvents:
    """Pair documented audit markers inside one original Cowork session."""

    def __init__(self, shell_sid=None):
        self.shell_sid = shell_sid
        self.prompts = {}
        self.echoes = {}
        self.pending = {}
        self.waits = {}
        self.seen = set()

    def observe(self, record, sid, timestamp, ordinal, strip_tags):
        uuid = record.get("uuid")
        if not isinstance(uuid, str) or not uuid:
            return
        kind = record.get("type")
        subtype = record.get("subtype")
        if kind == "user":
            self._prompt(record, sid, timestamp, uuid, strip_tags)
            return
        key = (kind, subtype, uuid)
        if key in self.seen:
            return
        self.seen.add(key)
        if kind == "system" and subtype in ("permission_request", "permission_response"):
            self._permission(record, sid, timestamp, ordinal, uuid)
        elif kind == "result":
            yield from self._result(record, sid, timestamp, ordinal, uuid)

    def _prompt(self, record, sid, timestamp, uuid, strip_tags):
        # The shell and execution session can log the same user UUID. Process
        # echoes independently of the UUID deduplication used for audit markers.
        if self.shell_sid and sid != self.shell_sid:
            if uuid in self.prompts:
                self.echoes.setdefault(sid, set()).add(uuid)
            return
        if record.get("isReplay") or record.get("parent_tool_use_id"):
            return
        msg = record.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else None
        blocks = ([{"type": "text", "text": content}] if isinstance(content, str)
                  else [block for block in content if isinstance(block, dict)]
                  if isinstance(content, list) else [])
        if _claude_user_input(record, blocks, strip_tags):
            self.prompts.setdefault(uuid, timestamp)
            if not self.shell_sid:
                self.echoes.setdefault(sid, set()).add(uuid)

    def _permission(self, record, sid, timestamp, ordinal, uuid):
        tool = record.get("tool_name")
        if not isinstance(tool, str) or not tool:
            return
        # Cowork gives both legs of a decision the same audit UUID.
        key = (sid, uuid, tool)
        if record["subtype"] == "permission_request":
            self.pending[key] = timestamp
        elif key in self.pending:
            request_ts = self.pending.pop(key)
            decision = record.get("decision")
            grant = record.get("granted")
            if (isinstance(decision, str) and grant is not None
                    and _COWORK_PERMISSION_DECISIONS.get(decision) is grant
                    and timestamp >= request_ts):
                self.waits.setdefault(sid, []).append((uuid, request_ts, timestamp, ordinal))

    def _turn(self, sid, explicit_uuid=None):
        if isinstance(explicit_uuid, str) and explicit_uuid in self.prompts:
            return explicit_uuid
        echoes = self.echoes.get(sid, set())
        if len(echoes) == 1:
            return next(iter(echoes))
        return None

    def _anchor(self, turn_id, evidence_line):
        if turn_id:
            yield _event(self.prompts[turn_id], "human", turn_id, turn_id, turn_id), evidence_line

    def _result(self, record, sid, timestamp, ordinal, uuid):
        if not isinstance(record.get("subtype"), str):
            return
        turn_id = self._turn(sid, record.get("user_message_uuid"))
        yield from self._anchor(turn_id, ordinal)
        yield from self._waits(sid, turn_id)
        duration = _duration(record.get("duration_ms"))
        if record["subtype"] == "success" and record.get("is_error") is not True:
            yield _event(timestamp, "turn_complete", uuid, turn_id, duration=duration), ordinal
        self.echoes.pop(sid, None)
        for key in list(self.pending):
            if key[0] == sid:
                del self.pending[key]

    def _waits(self, sid, turn_id):
        for request_id, request_ts, response_ts, response_line in self.waits.pop(sid, []):
            yield _event(request_ts, "wait_start", request_id, turn_id), response_line
            yield _event(response_ts, "wait_end", request_id, turn_id), response_line

    def remaining_waits(self):
        for sid in list(self.waits):
            turn_id = self._turn(sid)
            yield from self._anchor(turn_id, self.waits[sid][-1][3])
            yield from self._waits(sid, turn_id)
