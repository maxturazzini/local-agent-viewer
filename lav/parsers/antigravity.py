#!/usr/bin/env python3
"""
Google Antigravity conversations (LAV-122), source `antigravity`.

Antigravity keeps one file per conversation in ~/.gemini/antigravity/conversations/.
Since 2026-05-21 it is `<id>.db`: SQLite, one row per step, blobs in plain protobuf,
with messages, thinking, tool calls with id and outcome, tokens per request, model,
workspace, parent conversation and turn boundaries.

Older conversations are `<id>.pb`, encrypted. They are left out on purpose: only
counted, neither decrypted nor rebuilt from the app's logs or search index. If the app
rewrites one as `.db`, the next run picks it up.

Every step becomes a Claude-Code-shaped record (text / thinking / tool_use /
tool_result blocks), so the transcript page, titles, outcomes and backfills work
without knowing the source.

FIELD NUMBERS below were read from the descriptors embedded in the `agy` binary
1.6.4 (`gemini_coder.Step`, `exa.cortex_pb.*`), not guessed. Protobuf never reuses
a number, so a new app version adds fields without moving these. Steps this module
does not know are counted in `skipped_steps`, never dropped in silence.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from lav import session_events, tool_outcomes
from lav.config import SOURCE_ANTIGRAVITY, get_antigravity_dirs, load_runtime_config
from lav.parsers.jsonl import (
    MESSAGE_TYPE_DEVELOPER,
    detect_host,
    detect_user_from_path,
    extract_project_name,
    get_or_create_host,
    get_or_create_project,
    get_or_create_user,
    get_parse_state,
    init_db,
    notify_collector,
    process_message_content,
    process_token_usage,
    process_tool_call,
    set_parse_state,
    update_interaction,
    upsert_session_source,
)

SESSION_PREFIX = "antigravity:"
DEFAULT_PROJECT = "antigravity_default"  # a conversation opened outside any folder

SIGNATURE_KEY = "antigravity_sig"
# A step still running is left for a later run. After this long without a write to
# the file it never will finish (app killed), and it is stored as it is.
IDLE_SECONDS = 6 * 3600

# ===========================================================================
# PROTOBUF (wire format only, stdlib)
# ===========================================================================


def _varint(buf: bytes, pos: int) -> tuple:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


class Msg:
    """One protobuf message, read by field number. Missing fields read as empty."""

    __slots__ = ("_fields",)

    def __init__(self, buf: Optional[bytes] = b""):
        self._fields: dict = {}
        pos, end = 0, len(buf or b"")
        while pos < end:
            try:
                key, pos = _varint(buf, pos)
                number, wire = key >> 3, key & 7
                if wire == 0:
                    value, pos = _varint(buf, pos)
                elif wire == 2:
                    size, pos = _varint(buf, pos)
                    value = bytes(buf[pos:pos + size])
                    pos += size
                elif wire in (1, 5):
                    size = 8 if wire == 1 else 4
                    value = bytes(buf[pos:pos + size])
                    pos += size
                else:
                    raise ValueError(f"wire type {wire}")
            except IndexError:
                raise ValueError("truncated message") from None
            if pos > end or number == 0:
                raise ValueError("truncated message")
            self._fields.setdefault(number, []).append(value)

    def has(self, number: int) -> bool:
        return number in self._fields

    def num(self, number: int) -> int:
        value = self._fields.get(number, [0])[-1]
        return value if isinstance(value, int) else 0

    def nums(self, number: int) -> list:
        """A repeated integer, packed or not."""
        out = []
        for value in self._fields.get(number, []):
            if isinstance(value, int):
                out.append(value)
                continue
            pos = 0
            while pos < len(value):
                item, pos = _varint(value, pos)
                out.append(item)
        return out

    def text(self, number: int) -> str:
        value = self._fields.get(number, [b""])[-1]
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""

    def texts(self, number: int) -> list:
        return [v.decode("utf-8", "replace") for v in self._fields.get(number, []) if isinstance(v, bytes)]

    def msg(self, *path: int) -> "Msg":
        current = self
        for number in path:
            value = current._fields.get(number, [b""])[-1]
            current = Msg(value if isinstance(value, bytes) else b"")
        return current

    def msgs(self, number: int) -> list:
        return [Msg(v) for v in self._fields.get(number, []) if isinstance(v, bytes)]

    def ns(self, number: int) -> int:
        """A google.protobuf.Timestamp in nanoseconds, 0 when absent."""
        ts = self.msg(number)
        return ts.num(1) * 1_000_000_000 + ts.num(2)

    def ms(self, number: int) -> int:
        return self.ns(number) // 1_000_000


# gemini_coder.Step
S_TYPE, S_STATUS, S_META = 1, 4, 5
S_CODE_ACTION, S_GREP, S_VIEW_FILE, S_LIST_DIR = 10, 13, 14, 15
S_USER, S_PLANNER, S_ERROR_MESSAGE, S_RUN_COMMAND, S_CHECKPOINT = 19, 20, 24, 28, 30
S_ERROR, S_SEARCH_WEB, S_MCP, S_SYSTEM, S_GENERIC, S_TASK = 31, 42, 47, 114, 140, 148

# CortexStepType
T_USER, T_PLANNER, T_ERROR, T_CHECKPOINT, T_HISTORY, T_SYSTEM = 14, 15, 17, 23, 98, 101
# CortexStepStatus
ST_DONE, ST_INVALID, ST_CLEARED, ST_CANCELED, ST_ERROR, ST_WAITING, ST_INTERRUPTED = 3, 4, 5, 6, 7, 9, 12
_SETTLED = frozenset({ST_DONE, ST_INVALID, ST_CLEARED, ST_CANCELED, ST_ERROR, ST_INTERRUPTED})
# ExecutorTerminationReason
_REASON_USER_CANCELED = 2
# CortexTrajectorySource, the ones worth a name: where the conversation was started
_TRAJECTORY_SOURCES = {1: "ide", 12: "interactive", 15: "sdk", 17: "cli", 18: "hub", 19: "agent-api",
                       22: "vscode", 23: "visual-studio"}
_APPROVAL = {1: "approved", 2: "changes requested"}

# ===========================================================================
# A CONVERSATION
# ===========================================================================


@dataclass
class Step:
    uid: str                      # what makes this step itself: seeds the message uuid
    role: str                     # user | assistant | tool | developer | usage
    at: int                       # when it was complete, epoch ms: the message's timestamp
    blocks: list = field(default_factory=list)
    call: Optional[dict] = None   # tool: {"id", "name", "args", "server"}
    call_at: int = 0              # tool: when the call was issued, epoch ms
    outcome: Optional[dict] = None
    cwd: str = ""
    usage: Optional[dict] = None
    model: str = ""
    api_id: str = ""
    turn: str = ""                # execution id: one per request the agent worked on
    human: bool = False           # typed by the person
    waits: list = field(default_factory=list)  # [(start ms, end ms)] on a permission


@dataclass
class Conversation:
    id: str
    steps: list
    cwd: str = ""
    branch: str = ""
    title: str = ""
    parent_id: str = ""
    role: str = ""                # subagent: the job its parent gave it
    agent_type: str = ""
    started_from: str = ""
    ends: dict = field(default_factory=dict)   # execution id -> termination reason
    open_steps: int = 0
    skipped: Counter = field(default_factory=Counter)


def _iso(ms: int) -> str:
    moment = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def _path(uri: str) -> str:
    return unquote(urlparse(uri).path) if uri.startswith("file://") else uri


def _json_dict(text: str) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _arg(args: dict, *names: str) -> str:
    for name in names:
        value = args.get(name)
        if isinstance(value, str) and value.strip():
            return value
    return ""


# ===========================================================================
# READING THE APP'S SQLITE FILES
# ===========================================================================

def _signature(path: Path) -> str:
    parts = []
    for candidate in (path, path.with_name(path.name + "-wal")):
        try:
            st = candidate.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


def _last_write(path: Path) -> float:
    """The WAL counts: an open conversation can go hours without touching its .db."""
    files = (path, path.with_name(path.name + "-wal"))
    return max((os.path.getmtime(f) for f in files if f.exists()), default=0.0)


@contextmanager
def _open_readonly(path: Path):
    """The app's database, without leaving anything in the app's folder.

    The files are in WAL mode, and a plain read-only open creates `-wal`/`-shm` next
    to a database that has none. So: no pending WAL -> `immutable`, which creates
    nothing and misses nothing (the caller compares _signature() before and after,
    in case the app wrote meanwhile); a pending WAL -> a private copy with its WAL.
    `immutable` with a pending WAL would silently skip the newest steps.
    """
    wal = path.with_name(path.name + "-wal")
    try:
        pending = wal.stat().st_size > 0
    except OSError:
        pending = False
    if not pending:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            yield conn
        finally:
            conn.close()
        return
    with tempfile.TemporaryDirectory(prefix="lav-antigravity-") as tmp:
        copy = Path(tmp) / path.name
        # WAL last: a checkpoint in between changes the main file, and the caller's
        # signature check discards the read.
        copy.write_bytes(path.read_bytes())
        copy.with_name(copy.name + "-wal").write_bytes(wal.read_bytes())
        conn = sqlite3.connect(str(copy))
        try:
            yield conn
        finally:
            conn.close()


def _load_titles(root: Path) -> dict:
    """conversation id -> the title the app shows. {} when its list is missing, busy or
    changed shape: a title is never worth losing a conversation for."""
    path = root / "conversation_summaries.db"
    if not path.is_file():
        return {}
    try:
        with _open_readonly(path) as conn:
            # The column is empty on older rows, whose title is only in the blob.
            return {cid: title or Msg(raw).text(1) for cid, title, raw in conn.execute(
                "SELECT conversation_id, title, raw_summary FROM conversation_summaries")}
    except (sqlite3.Error, ValueError, OSError) as e:
        print(f"  [warn] {path}: {e}")
        return {}


# ===========================================================================
# READING <id>.db
# ===========================================================================

def _error_text(error: Msg) -> str:
    return error.text(2) or error.text(1) or error.text(3)


def _result_text(step: Msg) -> str:
    """What the tool answered. Recent steps are all `generic`; before July 2026 each
    tool had its own message."""
    if step.has(S_GENERIC):
        return step.msg(S_GENERIC, 2).text(1)
    if step.has(S_RUN_COMMAND):
        out = step.msg(S_RUN_COMMAND, 21)
        return out.text(1) or out.text(2) or step.msg(S_RUN_COMMAND).text(4)
    if step.has(S_VIEW_FILE):
        return step.msg(S_VIEW_FILE).text(4) or step.msg(S_VIEW_FILE).text(9)
    if step.has(S_GREP):
        return step.msg(S_GREP).text(3) or step.msg(S_GREP).text(5)
    if step.has(S_LIST_DIR):
        return "\n".join(e.text(1) + ("/" if e.num(2) else "") for e in step.msg(S_LIST_DIR).msgs(3))
    if step.has(S_SEARCH_WEB):
        return step.msg(S_SEARCH_WEB).text(5)
    if step.has(S_MCP):
        return step.msg(S_MCP).text(3)
    if step.has(S_CODE_ACTION):
        signs = {1: "+", 2: "-"}
        return "\n".join(signs.get(line.num(2), " ") + line.text(1)
                         for line in step.msg(S_CODE_ACTION, 2, 1, 2, 3).msgs(3))
    return ""


def _exit_code_and_cwd(step: Msg) -> tuple:
    if step.has(S_RUN_COMMAND):
        run = step.msg(S_RUN_COMMAND)
        return run.num(6), run.text(2)
    result = step.msg(S_GENERIC, 2)
    for block in result.msg(3).msgs(10):
        if block.has(3):
            terminal = block.msg(3)
            return terminal.num(3), terminal.text(2)
    return 0, ""


def _signed(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


def _mcp_target(step: Msg) -> tuple:
    """(server, tool) when the call went to an MCP server, else ('', '')."""
    if step.has(S_MCP):
        mcp = step.msg(S_MCP)
        return mcp.text(1), mcp.msg(2).text(2)
    payload = step.msg(S_GENERIC, 2, 6)
    if payload.text(1).endswith(".McpTool"):
        mcp = payload.msg(2)
        return mcp.text(1), mcp.msg(2).text(2)
    return "", ""


def _tool_step(step: Msg, meta: Msg, uid: str, at: int) -> Step:
    tool_call, status = meta.msg(4), step.num(S_STATUS)
    task = step.msg(S_TASK)
    if status not in _SETTLED:  # the app died with the call running: no result, no outcome
        return Step(uid=uid, role="tool", at=at, call_at=meta.ms(7) or meta.ms(1),
                    call={"id": tool_call.text(1), "name": tool_call.text(2),
                          "args": _json_dict(tool_call.text(3)), "server": ""})
    text = _result_text(step)
    error = _error_text(step.msg(S_ERROR)) or _error_text(step.msg(S_ERROR_MESSAGE, 3))
    exit_code, cwd = _exit_code_and_cwd(step)
    exit_code = _signed(exit_code)
    server, mcp_tool = _mcp_target(step)

    failed = status in (ST_ERROR, ST_INVALID, ST_INTERRUPTED) or exit_code != 0
    if step.num(S_TYPE) == T_ERROR:  # the model wrote a call the app could not run
        failed = True
    elif status == ST_CANCELED:
        # A server is meant to run until someone stops it. Anything else was cut short.
        failed = not task.num(6)
    if failed and exit_code:
        # Claude Code's wording, which tool_outcomes.EXIT_CODE_RE reads back.
        text = f"Exit code {exit_code}\n{error or text}"
    elif failed:
        text = error or text or "Tool call canceled"
    elif not text and error:
        text = error

    block = {"type": "tool_result", "tool_use_id": tool_call.text(1), "content": text}
    if failed:
        block["is_error"] = True

    waits, since = [], 0
    for change in meta.msg(26).msgs(1):
        if change.num(1) == ST_WAITING:
            since = since or change.ms(2)
        elif since:
            waits.append((since, change.ms(2)))
            since = 0

    return Step(
        uid=uid, role="tool", at=at, blocks=[block],
        call={"id": tool_call.text(1), "name": mcp_tool or tool_call.text(2),
              "args": _json_dict(tool_call.text(3)), "server": server},
        # The call is issued when the model finished writing it, before any
        # permission wait: the instant Claude Code stamps on a tool_use.
        call_at=meta.ms(7) or meta.ms(6) or meta.ms(32) or meta.ms(1),
        outcome={"is_error": int(failed), "exit_code": exit_code if failed and exit_code else None,
                 "error_text": text if failed else ""},
        cwd=cwd, waits=waits)


def _usage(stats: Msg) -> Optional[dict]:
    usage = {"input_tokens": stats.num(2), "output_tokens": stats.num(3),  # output includes thinking
             "cache_creation_input_tokens": stats.num(4), "cache_read_input_tokens": stats.num(5)}
    return usage if any(usage.values()) else None


def _user_blocks(user: Msg) -> list:
    blocks = []
    text = user.text(2) or user.text(1) or "\n".join(i.text(1) for i in user.msgs(3) if i.text(1))
    if text.strip():
        blocks.append({"type": "text", "text": text})
    for comment in user.msgs(7):  # the person's review of a document the agent wrote
        name = _path(comment.text(1)).rsplit("/", 1)[-1] or "artifact"
        verdict = _APPROVAL.get(comment.num(7), "comment")
        blocks.append({"type": "text", "text": f"[{name}: {verdict}] {comment.text(4)}".strip()})
    for files, notes, words in ((user.msgs(11), 2, 1), (user.msgs(10), 3, 3)):  # on a file, on a diff
        for commented in files:
            name = _path(commented.text(1)).rsplit("/", 1)[-1]
            blocks += [{"type": "text", "text": f"[{name}: comment] {note.text(words)}"}
                       for note in commented.msgs(notes) if note.text(words)]
    for media in user.msgs(9):  # never the bytes, only where the app keeps the file
        blocks.append({"type": "image" if media.text(1).startswith("image/") else "file",
                       "source": {"type": "path", "media_type": media.text(1), "path": _path(media.text(5))}})
    for image in user.msgs(5):  # the older form of the same
        blocks.append({"type": "image", "source": {"type": "path", "media_type": image.text(2),
                                                   "path": _path(image.text(4))}})
    return blocks


def _step(payload: bytes, idx: int, conv: Conversation) -> Optional[Step]:
    step = Msg(payload)
    kind, meta = step.num(S_TYPE), step.msg(S_META)
    tool_call = meta.msg(4)
    done = meta.ms(8) or meta.ms(7) or meta.ms(1)
    # Creation time to the nanosecond, not the position: positions are reused when
    # the person rewinds the conversation and asks again.
    uid = f"{kind}:{meta.ns(1) or idx}:{tool_call.text(1)}"
    turn = meta.text(12)

    if tool_call.text(2):
        out = _tool_step(step, meta, uid, done)
    elif kind == T_USER:
        out = Step(uid=uid, role="user", at=meta.ms(1), blocks=_user_blocks(step.msg(S_USER)), human=True)
    elif kind == T_PLANNER:
        planner, blocks = step.msg(S_PLANNER), []
        if planner.text(3).strip():
            blocks.append({"type": "thinking", "thinking": planner.text(3)})
        answer = planner.text(8) or planner.text(1)  # 8: the text as shown, links resolved
        if answer.strip():
            blocks.append({"type": "text", "text": answer})
        for call in planner.msgs(7):
            blocks.append({"type": "tool_use", "id": call.text(1), "name": call.text(2),
                           "input": _json_dict(call.text(3))})
        out = Step(uid=uid, role="assistant", at=done, blocks=blocks)
    elif kind == T_SYSTEM:
        out = _system_step(step.msg(S_SYSTEM), uid, meta.ms(1), conv)
    elif kind == T_ERROR:
        text = _error_text(step.msg(S_ERROR_MESSAGE, 3))
        out = Step(uid=uid, role="developer", at=meta.ms(1), blocks=[{"type": "text", "text": text}] if text else [])
    elif kind == T_CHECKPOINT:
        # The summary that replaces old turns in the model's context, or just a title
        # being written: both are real requests, with tokens and no answer to show.
        text = step.msg(S_CHECKPOINT).text(5)
        out = Step(uid=uid, role="developer" if text else "usage", at=done,
                   blocks=[{"type": "text", "text": text}] if text else [])
    elif kind == T_HISTORY:
        return None  # the list of the person's other conversations, given as context
    else:
        conv.skipped[f"type {kind}"] += 1
        return None

    stats = meta.msg(9)
    out.usage, out.turn = _usage(stats), turn
    out.api_id = stats.text(11) or stats.text(7)
    return out


def _system_step(system: Msg, uid: str, at: int, conv: Conversation) -> Step:
    """What the app puts in the conversation: a background task ended, an agent wrote."""
    message = system.msg(4)
    text = message.text(4) or "\n\n".join(b.text(1) for b in system.msg(2).msgs(10) if b.text(1)) or system.text(1)
    # The brief a subagent gets from its parent opens its transcript as the request it
    # is, as in Claude Code. Everything else is type `developer`: nobody typed it.
    brief = system.text(3) == "agent_message" and conv.parent_id and message.text(3) == conv.parent_id
    return Step(uid=uid, role="user" if brief else "developer", at=at,
                blocks=[{"type": "text", "text": text}] if text else [])


def read_conversation(path: Path, cid: str, idle: bool) -> Conversation:
    conv = Conversation(id=cid, steps=[])
    with _open_readonly(path) as db:
        row = db.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
        meta = Msg(row[0] if row else b"")
        workspaces = meta.msgs(1)
        uris = meta.texts(7) or [w.text(1) for w in workspaces]
        conv.cwd = _path(uris[0]) if uris else ""
        conv.branch = workspaces[0].text(4) if workspaces else ""
        conv.parent_id = meta.text(5)
        conv.agent_type = meta.msg(8).text(1) or meta.msg(4).text(1)
        conv.role = meta.msg(8).text(2)
        row = db.execute("SELECT source FROM trajectory_meta LIMIT 1").fetchone()
        conv.started_from = _TRAJECTORY_SOURCES.get(row[0], str(row[0])) if row else ""

        # The step names the model by a placeholder (MODEL_PLACEHOLDER_M532); the
        # real name is only on the request that produced it.
        by_step, by_alias = {}, {}
        for (data,) in db.execute("SELECT data FROM gen_metadata ORDER BY idx"):
            request = Msg(data)
            chat = request.msg(1)
            if chat.text(19):
                by_alias[chat.num(3)] = chat.text(19)
                by_step.update((i, chat.text(19)) for i in request.nums(2))
        for (data,) in db.execute("SELECT data FROM executor_metadata ORDER BY idx"):
            execution = Msg(data)
            conv.ends[execution.text(9)] = execution.num(1)

        for idx, status, payload in db.execute("SELECT idx, status, step_payload FROM steps ORDER BY idx"):
            if status not in _SETTLED and not idle:
                conv.open_steps += 1
                continue
            try:
                step = _step(payload, idx, conv)
                if step is None:
                    continue
                if step.usage:
                    stats = Msg(payload).msg(S_META, 9)
                    step.model = by_step.get(idx) or by_alias.get(stats.num(1)) or ""
            except ValueError as e:
                conv.skipped[f"undecodable ({e})"] += 1
                continue
            conv.steps.append(step)
    return conv


# ===========================================================================
# STORING
# ===========================================================================

_SHELL = {"run_command"}
_READ = {"read_file", "view_file"}
_WRITE = {"write_file", "write_to_file"}
_EDIT = {"edit_file", "replace_file_content", "multi_replace_file_content"}
_GREP = {"grep_search"}
_GLOB = {"find_by_name"}
_SPAWN = {"invoke_subagent"}


def _as_lav_call(call: dict) -> dict:
    """The call under the name and arguments process_tool_call() files by. Anything
    with no table of its own goes to mcp_tool_calls under server `antigravity`, which
    tool_kind() reads as the host's own tool."""
    name, args = call["name"], call["args"]
    path = _path(_arg(args, "Path", "AbsolutePath", "TargetFile", "File"))
    if call["server"]:
        return {"name": f"mcp__{call['server']}__{name}", "input": args}
    if name in _SHELL:
        return {"name": "Bash", "input": {"command": _arg(args, "CommandLine"),
                                          "description": _arg(args, "toolSummary")}}
    if name in _READ and path:
        return {"name": "Read", "input": {"file_path": path}}
    if name in _WRITE and path:
        return {"name": "Write", "input": {"file_path": path}}
    if name in _EDIT and path:
        return {"name": "Edit", "input": {"file_path": path}}
    if name in _GREP and _arg(args, "Query"):
        return {"name": "Grep", "input": {"pattern": args["Query"], "path": _path(_arg(args, "SearchPath"))}}
    if name in _GLOB and _arg(args, "Pattern"):
        return {"name": "Glob", "input": {"pattern": args["Pattern"],
                                          "path": _path(_arg(args, "SearchDirectory"))}}
    return {"name": f"mcp__{tool_outcomes.ANTIGRAVITY_BUILTIN_SERVER}__{name}", "input": args}


class _Store:
    """Writes one conversation. Each step is written once: message uuid, request id and
    call id say what is already there, so reading a file again adds only what is new."""

    def __init__(self, conn, conv: Conversation, project_id: int, user_id: int, host_id: int):
        self.conn, self.conv = conn, conv
        self.sid = SESSION_PREFIX + conv.id
        self.pid, self.uid, self.hid = project_id, user_id, host_id
        key = (self.sid, project_id)
        self.known = {r[0] for r in conn.execute(
            "SELECT uuid FROM messages WHERE session_id = ? AND project_id = ?", key)}
        self.usage_times = {r[0] for r in conn.execute(
            "SELECT timestamp FROM token_usage WHERE session_id = ? AND project_id = ?", key)}
        self.usage_ids = {r[0] for r in conn.execute(
            "SELECT api_message_id FROM token_usage WHERE session_id = ? AND project_id = ?", key)}
        self.call_times: set = set()
        self.stored_calls: set = set()
        for table in tool_outcomes.TOOL_TABLES:
            for at, call_id in conn.execute(
                    f"SELECT timestamp, tool_call_id FROM {table} WHERE session_id = ? AND project_id = ? "
                    "AND tool_call_id != ''", key):
                self.call_times.add(at)
                self.stored_calls.add(call_id)
        self.messages = self.calls = self.requests = 0

    @staticmethod
    def _free(ms: int, taken: set) -> str:
        """Parallel calls start in the same millisecond, and every table (and the
        collector's ingest) tells rows apart by timestamp: move on until it is free."""
        while _iso(ms) in taken:
            ms += 1
        taken.add(_iso(ms))
        return _iso(ms)

    def message_uuid(self, step: Step) -> str:
        digest = hashlib.sha1(f"{self.conv.id}|{step.uid}".encode()).hexdigest()
        return SESSION_PREFIX + digest

    def run(self) -> None:
        floor = 0  # a result never precedes the message that made the call
        previous = 0
        for step in self.conv.steps:
            step.at = previous = step.at or previous
            if step.role == "assistant":
                floor = step.at
            elif step.role == "tool":
                step.at = max(step.at, floor)
            uuid = self.message_uuid(step)
            if uuid not in self.known:
                self._write(step, uuid)
        self._events()

    def _write(self, step: Step, uuid: str) -> None:
        kind = {"assistant": "assistant", "developer": MESSAGE_TYPE_DEVELOPER}.get(step.role, "user")
        record = {"type": kind, "sessionId": self.sid, "uuid": uuid, "timestamp": _iso(step.at),
                  "cwd": self.conv.cwd, "message": {"content": step.blocks}}
        if step.usage:
            record["message"].update(usage=step.usage, model=step.model, id=step.api_id or uuid)
        if step.blocks:
            process_message_content(record, self.conn, self.pid, self.uid, self.hid)
            self.messages += 1
        if step.usage and record["message"]["id"] not in self.usage_ids:
            self.usage_ids.add(record["message"]["id"])
            process_token_usage({**record, "type": "assistant", "timestamp": self._free(step.at, self.usage_times)},
                                self.conn, self.pid, self.uid, self.hid)
            self.requests += 1
        if step.call:
            self._write_call(step)

    def _write_call(self, step: Step) -> None:
        call = step.call
        if call["id"] in self.stored_calls:
            # Stored by an earlier run while it had no result: only the outcome is new.
            tool_outcomes.apply_tool_outcome(self.conn, self.sid, self.pid, call["id"], step.outcome, _iso(step.at))
            return
        at, cwd = self._free(step.call_at or step.at, self.call_times), step.cwd or self.conv.cwd
        if call["name"] in _SPAWN and not call["server"]:
            args = call["args"]
            self.conn.execute(
                """INSERT OR IGNORE INTO subagent_invocations
                   (timestamp, session_id, project_id, user_id, host_id, subagent_type, description, prompt,
                    model, run_in_background, cwd, git_branch, tool_call_id, spawn_tool, workflow_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', 1, ?, ?, ?, ?, '')""",
                (at, self.sid, self.pid, self.uid, self.hid,
                 _arg(args, "TypeName") or tool_outcomes.SUBAGENT_TYPE_UNSPECIFIED,
                 _arg(args, "Role"), _arg(args, "Prompt"), cwd, self.conv.branch, call["id"], call["name"]))
        else:
            process_tool_call({**_as_lav_call(call), "id": call["id"]},
                              {"timestamp": at, "sessionId": self.sid, "cwd": cwd,
                               "gitBranch": self.conv.branch},
                              self.conn, self.pid, self.uid, self.hid)
        tool_outcomes.apply_tool_outcome(self.conn, self.sid, self.pid, call["id"], step.outcome, _iso(step.at))
        self.calls += 1

    def _event(self, kind: str, key: str, ms: int, turn: str = "", uuid: str = "") -> None:
        session_events.insert_event(self.conn, (self.sid, self.pid, self.uid, self.hid), {
            "timestamp": _iso(ms), "event_type": kind, "event_key": f"{kind}:{key}",
            "turn_id": turn or None, "message_uuid": uuid or None})

    def _events(self) -> None:
        """Turn boundaries and permission waits, which the app records explicitly.

        An execution is one turn. Its start names the message that opened it only when
        that is a request (or a subagent's brief): with no message, Day View reads the
        turn as an automatic restart, which is what a report or an ended task cause."""
        turns: dict = {}
        for step in self.conv.steps:
            if step.turn:
                turns.setdefault(step.turn, []).append(step)
        for turn, steps in turns.items():
            opened = steps[0].role == "user"
            self._event("turn_start", turn, steps[0].at, turn, self.message_uuid(steps[0]) if opened else "")
            for step in steps:
                if step.human:
                    uuid = self.message_uuid(step)
                    self._event("human", uuid, step.at, turn, uuid)
                for n, (start, end) in enumerate(step.waits):
                    key = f"{step.call['id']}:{n}"
                    self._event("wait_start", key, start, turn)
                    self._event("wait_end", key, end, turn)
            if turn not in self.conv.ends:
                continue
            if self.conv.ends[turn] == _REASON_USER_CANCELED:
                self._event("abort", turn, max(s.at for s in steps), turn)
                continue
            answers = [s for s in steps if s.role == "assistant"]
            if not answers:
                continue
            last = answers[-1]
            if any(b["type"] == "text" for b in last.blocks):
                self._event("response", turn, last.at, turn, self.message_uuid(last))
            self._event("turn_complete", turn, last.at, turn)


# Rebuilt from the file by --full, or when a conversation moves to another folder;
# the derived ones cost money or time, so they follow the session instead.
_REBUILT_TABLES = ("messages", "token_usage", "session_events", *tool_outcomes.TOOL_TABLES,
                   "interactions", "session_sources")
_MOVED_TABLES = ("interaction_metadata", "entity_mentions", "entity_sightings")


def _drop_stored(conn, sid: str, old: set, new_pid: int) -> None:
    for pid in old:
        for table in _REBUILT_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE session_id = ? AND project_id = ?", (sid, pid))
        if pid == new_pid:
            continue
        for table in _MOVED_TABLES:
            conn.execute(f"UPDATE OR IGNORE {table} SET project_id = ? WHERE session_id = ? AND project_id = ?",
                         (new_pid, sid, pid))
            conn.execute(f"DELETE FROM {table} WHERE session_id = ? AND project_id = ?", (sid, pid))


def _discover(roots: list) -> tuple:
    """({conversation id: (file, title)}, how many exist only encrypted)."""
    found: dict = {}
    encrypted: set = set()
    for root in roots:
        titles = _load_titles(root)
        for path in sorted((root / "conversations").iterdir()):
            if path.suffix == ".db":
                found.setdefault(path.stem, (path, titles.get(path.stem, "")))
            elif path.suffix == ".pb":
                encrypted.add(path.stem)
    return found, len(encrypted - found.keys())


def parse_antigravity_sessions(conn, full: bool = False, *, reread: bool = False,
                               project_filter: Optional[str] = None,
                               roots: Optional[list] = None) -> list:
    """Parse every Antigravity conversation of this machine.

    A conversation whose file (and title) did not change is skipped. `reread` reads
    them all again and still only adds; `full` rebuilds their rows from the files,
    for a parser change."""
    roots = [Path(r) for r in roots] if roots else get_antigravity_dirs()
    stats = {"source": SOURCE_ANTIGRAVITY, "sessions": 0, "unchanged": 0, "encrypted": 0, "unreadable": 0,
             "messages_processed": 0, "tool_calls_processed": 0, "requests": 0, "open_steps": 0,
             "skipped_steps": {}}
    if not roots:
        return [stats]
    print("\nParsing Antigravity conversations from:")
    for root in roots:
        print(f"  - {root}")

    user_id = get_or_create_user(conn, detect_user_from_path(roots[0]))
    hostname, os_type, home_dir = detect_host()
    host_id = get_or_create_host(conn, hostname, os_type, home_dir)
    skipped: Counter = Counter()

    conversations, stats["encrypted"] = _discover(roots)
    for cid, (path, title) in sorted(conversations.items()):
        sid, state_source = SESSION_PREFIX + cid, f"{SOURCE_ANTIGRAVITY}:{cid}"
        before = _signature(path)
        signature = f"{before}|{title}"
        if not (full or reread) and get_parse_state(
                conn, SIGNATURE_KEY, source=state_source, host_id=host_id) == signature:
            stats["unchanged"] += 1
            continue

        try:
            idle = time.time() - _last_write(path) > IDLE_SECONDS
            conv = read_conversation(path, cid, idle)
        except (sqlite3.Error, ValueError, OSError) as e:
            print(f"  [warn] {cid}: {e}")
            stats["unreadable"] += 1
            continue
        if _signature(path) != before:
            print(f"  {cid}: the app wrote while reading, left for the next run")
            stats["open_steps"] += 1
            continue
        conv.title = title or conv.role
        skipped.update(conv.skipped)
        if not conv.steps:
            continue

        # The app's own scratch folders are not a project.
        inside_app = any(Path(conv.cwd).is_relative_to(root) for root in roots) if conv.cwd else True
        project = DEFAULT_PROJECT if inside_app else extract_project_name(Path(conv.cwd))
        if project_filter and project != project_filter:
            continue
        project_id = get_or_create_project(conn, project)

        stored = {r[0] for r in conn.execute(
            "SELECT project_id FROM session_sources WHERE session_id = ?", (sid,))}
        if stored and (full or stored != {project_id}):
            _drop_stored(conn, sid, stored, project_id)

        upsert_session_source(
            conn, sid, project_id, SOURCE_ANTIGRAVITY,
            entrypoint=f"antigravity-{conv.started_from}" if conv.started_from else "",
            meta={k: v for k, v in (("conversation_id", cid),
                                    ("agent_type", conv.agent_type if conv.parent_id else ""),
                                    ("role", conv.role)) if v})
        store = _Store(conn, conv, project_id, user_id, host_id)
        store.run()
        update_interaction(sid, project, conn, project_id, user_id, host_id,
                           summary=" ".join(conv.title.split()) or None,
                           parent_session_id=SESSION_PREFIX + conv.parent_id if conv.parent_id else None,
                           agent_id=(conv.agent_type or cid) if conv.parent_id else None, workflow_id="",
                           cwd=conv.cwd, git_branch=conv.branch)
        if conv.open_steps:
            stats["open_steps"] += conv.open_steps  # no signature: read again next run
        else:
            set_parse_state(conn, SIGNATURE_KEY, signature, source=state_source, host_id=host_id)
        conn.commit()
        stats["sessions"] += 1
        stats["messages_processed"] += store.messages
        stats["tool_calls_processed"] += store.calls
        stats["requests"] += store.requests

    conn.commit()
    stats["skipped_steps"] = dict(skipped)
    print(f"  Conversations: {stats['sessions']} read, {stats['unchanged']} unchanged, "
          f"{stats['unreadable']} unreadable, {stats['encrypted']} encrypted (left out)")
    print(f"  New: {stats['messages_processed']} messages, {stats['tool_calls_processed']} tool calls, "
          f"{stats['requests']} requests; {stats['open_steps']} steps still running")
    if skipped:
        print(f"  [warn] steps not understood: {dict(skipped)}")
    return [stats]


def main() -> int:
    ap = argparse.ArgumentParser(description="Parse Google Antigravity conversations (LAV-122). "
                                             "lav-parse already does it on every run.")
    ap.add_argument("--full", "-f", action="store_true",
                    help="Rebuild the rows of every conversation on disk (after a parser change)")
    ap.add_argument("--dir", action="append", default=None,
                    help="App data folder holding conversations/ (default: ~/.gemini/antigravity*)")
    args = ap.parse_args()
    conn = init_db()
    try:
        parse_antigravity_sessions(conn, full=args.full, roots=args.dir)
    finally:
        conn.close()
    notify_collector(load_runtime_config())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
