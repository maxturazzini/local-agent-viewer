# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

LocalAgentViewer (LAV) — local long-term memory for AI agent interactions. Parses JSONL/JSON logs from Claude Code, Codex CLI, Claude Desktop, ChatGPT, and Anthropic claude.ai account exports into a single SQLite database with a web dashboard, AI classification, and optional vector search.

## Commands

```bash
# Install (zero dependencies for core, extras for optional features)
pip install -e .              # core only
pip install -e ".[all]"       # everything (qdrant, openai, fastmcp)

# Parse & serve
lav-parse                     # incremental parse from local JSONL
lav-parse --project myProject # parse one project
lav-parse --full              # full reparse
lav-parse --since 2026-06-01  # bounded re-read (additive, insert-only; excl. --full)
lav-parse-chatgpt             # parse ChatGPT export
lav-parse-claude-ai           # parse Anthropic claude.ai export folder (data-*-batch-0000)
lav-parse-cowork-remote --list    # cloud session ids Claude Desktop knows (LAV-94)
lav-parse-cowork-remote --fetch   # teleport pending, then stale ones (max 3, idle >30 min), then parse
lav-parse-cowork-remote --id session_01…   # (re-)fetch one session
lav-parse-cowork-remote --refetch-all --max-fetch -1   # manual brute force: re-fetch every fetched session
lav-parse-cowork-remote           # parse only: re-reads cowork-remote/sessions/ (every node)
lav-server                    # start server on :8764

# Unified CLI — query & KB management (zero extra deps)
lav search "query"            # FTS5 full-text search
lav search "query" --project miniMe --limit 5 --format brief
lav show <session_id>         # full interaction transcript
lav kb search "semantic query" # Qdrant vector search
lav kb status <session_id>    # check if indexed
lav kb index <session_id> --tags "tag1,tag2"
lav kb remove <session_id>
lav kb tags <session_id> --set "new,tags"
lav sync                      # trigger sync (needs LAV_API_KEY)
lav sync --scope project --project miniMe
lav reconcile --days 7        # LAV-98: on the collector, compare with the agents and copy what is missing
lav reconcile --days 30 --dry-run   # compare only (or --since <date>); exit 0 ok, 2 differences, 3 unreachable, 1 error
lav pricing list              # list active pricing
lav pricing add --model X --input 5.0 --output 25.0 --from-date 2026-01-01
lav backfill tool-outcomes    # stamp tool_call_id + outcome on historical tool rows
lav backfill tool-kind        # re-derive mcp_tool_calls.kind (--reclassify after a whitelist edit)
lav backfill claude-ai-outcomes  # recover claude.ai is_error from markers in messages (LAV-83)
lav backfill codex-titles     # rebuild Codex display/summary from state_<N>.sqlite (LAV-91)
lav backfill cache-ttl        # 1-hour cache-write split from transcripts (LAV-96; --dump-map / --map for the collector)
lav backfill codex-titles --state-db /tmp/agent_state_5.sqlite  # apply another node's titles

# Entity graph (LAV-93) — local DB only, run on the node that classifies
lav entities build --since 2026-09-14   # mentions from people/clients, involvement found in messages
lav entities import seed.json           # PRIVATE seed: roles, works_for, aliases (never commit it)
lav entities list --kind person --at 2026-09-15   # role at a date, counted once per root session
lav entities pending                    # proposals and mentioned entities with no role
lav entities confirm 42 --valid-from 2025-09-03   # or --reject / --valid-to to close a period

# Specialized CLIs (still available)
lav-classify                  # AI classification (needs OPENAI_API_KEY)
lav-index                     # Qdrant vector indexing
lav-mcp                       # MCP server (needs fastmcp)
lav-pricing list              # list model pricing (standalone)
lav-pricing add --model X ... # add/update pricing entry
lav-pricing seed              # insert default pricing data
```

Server at http://localhost:8764 — dashboard.html, interactions.html, tags.html.

**No unit test suite.** Manual testing via the running server and CLI commands. Classification model evals in `tests/evals/` (`eval_classify.py`), reports in `tests/evals/results/`.

### CLI output formats

`lav` defaults to JSON on stdout (for piping to `jq` or Claude Code Bash calls). Human-friendly alternatives:
- `--format table` — ASCII table
- `--format brief` — one line per result (session_id, project, summary)

### CLI auth

- **Read operations** (`search`, `show`, `kb search`, `kb status`, `pricing list`): require `LAV_READ_API_KEY` env var only if it's set on server side. If not set, access is open.
- **Write operations** (`sync`, `kb index`, `kb remove`, `kb tags`, `pricing add`): require `LAV_API_KEY` env var.

## Architecture

### Three-layer data pipeline

1. **Parse → SQLite** (`lav/parsers/`) — raw interactions, tokens, files, tools, costs
2. **Classify → `interaction_metadata`** (`lav/classifiers/`) — AI classification via configurable model (OpenAI, Ollama, vLLM, any OpenAI-compatible endpoint) (optional)
3. **Index → Qdrant** (`lav/qdrant/`) — vector embeddings for semantic search (optional)

Each layer is independent. The core works with just layer 1.

### Database

Single SQLite DB at `~/.local/share/local-agent-viewer/local_agent_viewer.db`.

**4 independent filter dimensions** on every query:
- **Project** (`projects`) — which codebase
- **User** (`users`) — which person
- **Host** (`hosts`) — which machine
- **Source** (`session_sources`) — which agent (claude_code, codex_cli, cowork_desktop, cowork_remote, chatgpt, claude_ai)

Composite PK: `interactions(session_id, project_id)`. Append-only — records are never deleted.

**Tool outcomes** (LAV-78): the 6 tool tables (`file_operations`, `bash_commands`, `search_operations`, `skill_invocations`, `subagent_invocations`, `mcp_tool_calls`) carry `tool_call_id`/`is_error`/`duration_ms`; `bash_commands`+`mcp_tool_calls` also `error_text` (cap 2000), `bash_commands` also `exit_code`. `lav/tool_outcomes.py` is the single source of truth for those columns + index DDL (`OUTCOME_COLUMNS`/`OUTCOME_INDEX_SQL`, iterated by BOTH the SCHEMA literal and the migration), the `tool_use`→row routing, and the writers. Stdlib + `lav.config` only — `jsonl.py` imports it, so it must never import `jsonl` at module level. Backfill: `lav backfill tool-outcomes` — local DB only (no reparse, no watermark), so run it on **every node**; the sync ingest never updates an existing row.

**Error taxonomy** (LAV-85): `is_error = 1` ≠ "the tool ran and failed". **27,4%** of bash errors never executed — `denied` (permission/blocked), `sibling` (a parallel call in the same block failed), `interrupted`, `rejected` (malformed call). Real Bash rate **4,21%**, raw 5,71%. `queries._error_class_expr()` is the single classifier for all six tables; class names are Python constants that GENERATE the SQL so nothing can drift. `ERROR_CLASSES_NEVER_EXECUTED` must leave BOTH numerator and denominator — a call that never ran can neither succeed nor fail. All six tables now return `errors/measured/error_rate/never_executed/errors_unclassified`. **`errors_unclassified` is mandatory reading**: between the migration and `lav backfill tool-outcomes` the `error_text` column exists but is empty, so `never_executed` reads 0 when the truth is "not looked yet". Markers are TUNED against the corpus (filter class=`failed` AND `exit_code IS NULL` and read the residual — currently 0,8%), never guessed. `backfill.CHILD_TABLES` vs `OUTCOME_COLUMNS` is now enforced at import by `_assert_outcome_columns_shipped()`.

**Subagent spawning** (LAV-82): the spawn tool is `Task` (≤2026-02-27) **or** `Agent` (≥2026-03-01) **or** `Workflow` — matching only `"Task"` is what froze `subagent_invocations` in March. Never gate on `subagent_type`: 109/1.217 `Agent` calls and 100% of `Workflow` calls have none. `tool_outcomes.subagent_row_from_tool_input()` is the ONE ladder, called by both the parser and `tool_row_matches()` — a second copy makes `stamp_tool_call_id()` claim the wrong row. New columns `subagent_invocations.spawn_tool`/`.workflow_id` + `interactions.workflow_id`, all OUT of the UNIQUE key (attributes, not identity). `workflow_id` = the `wf_<id>` cohort: from the transcript path for child sessions (`<parent>/subagents/workflows/wf_<id>/agent-*.jsonl`, no `--since` needed — agent files bypass both watermark gates; LAV-102 skips one only when its own (mtime, size) signature is unchanged), and from the **tool_result** for the parent invocation (`Transcript dir: …`), recovered on both nodes by `lav backfill tool-outcomes` with no reparse. Cohorts are NOT inferable from timestamps: 21/43 parent sessions ran more than one workflow. `spawn_tool` seed is one-shot (`parse_state` flag + date guard `SPAWN_TOOL_RENAME_DATE`).

**Tool kind** (LAV-85): `mcp_tool_calls` is NOT "MCP calls" — it is the catch-all for tool calls with no dedicated table, so it also holds ChatGPT's and claude.ai's own **built-in** tools (38% of the rows on prod, all with `is_error` NULL by design: those exports carry no linkable `tool_result`). `kind TEXT DEFAULT ''` (`'mcp'` | `'builtin_host'`) + `idx_mcp_kind(kind, server_name)` separates them. Derived by `tool_outcomes.tool_kind(session_id, server_name, tool_name)`, which is **total** (never returns `''` — a `''` on a DB `init_db()` touched means the migration FAILED) and **conjunctive**: never classify by `server_name` alone. `server_name='claude_ai'` is a MIXED bucket (~1.100 real connector calls that lost their `integration_name`), and `claude_ai_Atlassian`/`claude_ai_ms365`/`claude_ai_Lovable` are REAL MCP servers seen from Claude Code — a `LIKE 'claude_ai%'` rule breaks in both directions. The whitelist `CLAUDE_AI_BUILTIN_TOOLS` is deliberately conservative: a tool that ALSO appears under an explicit server name is a connector tool (that is why `search_notes`/`read_notes` are OUT — they also show up under `mcp-obsidian`). Derived in-place by `_migrate_add_tool_kind` on every `init_db()`, so no per-node backfill is needed; `lav backfill tool-kind --reclassify` exists only to apply an EDITED whitelist to already-classified rows. Sync ingest RECOMPUTES it locally (same rule as `cmd_name`).

**Codex titles** (LAV-91): Codex injects its context as `role: "user"` messages, so the first-message heuristic titled **90%** of Codex interactions with a wrapper (`<permissions instructions>` alone was 190 of 249 rows). The title is **NOT in the rollout JSONL** — every event type was checked. It lives in `~/.codex/state_<N>.sqlite`, table `threads`, the same store the app-server's official `thread/list` reads. Canonical column order is `name` (the real title, has a `thread/setName` method, but OPTIONAL — 11/290 threads) then `preview` (declared `required` in the protocol, always present, first user message already cleaned). The table's own `title` column is NOT read: it is not in the protocol and duplicates `preview`. `config.get_codex_state_db()` globs `state_*.sqlite` and takes the **highest generation** — the `<N>` is the file generation, not a revision counter (`state_5` carries 52 rows in its own `_sqlx_migrations`; `state_1..4` are deleted), so a hardcoded number silently reads a stale DB after an upgrade. Read the FILE, not the app-server: on prod-host the `codex` command does not exist (Desktop only). Every failure path (missing, locked, restructured) warns and returns `{}` → titles fall back to message text; never `immutable=1`, which would skip the `-wal` Codex is still writing. `_CODEX_SYSTEM_TAG_NAMES` is **tuned against the corpus, never guessed**: `collaboration_mode`/`apps_instructions`/`plugins_instructions` are invisible until the tag before them is removed from the same message, and skipping that iteration leaves 148/235 rows dirty instead of 1. `lav backfill codex-titles` reports the residual as `injected_titles_after` — mandatory reading after any edit to the list. Two blocks (`# AGENTS.md instructions`, `Thread coordination:`) carry no tag and are matched by prefix BEFORE the `"<" not in text` fast path. Codex titles that are themselves wrapped (`<task>`, `<realtime_delegation>`: sub-agent delegations) are **unwrapped, not stripped** — the useful text is inside. **Run the backfill on every node**, and note the asymmetry: Codex's state DB never leaves its host, so 0 of 235 agent sessions resolve against the collector's copy — copy the agent's `state_<N>.sqlite` over and pass `--state-db`. Unrelated but visible in the data: 48/235 Codex "conversations" are automatic permission checks, marked by Codex in `threads.source` as `{"subagent":{"other":"guardian"}}`.

**Codex token rows** (LAV-99, for the future only): one row per request, from `last_token_usage`. `total_token_usage` is the thread's running total and in a fork it already includes the parent's, so it never becomes a row; it stays only to spot a repeated event, and `_codex_request_usage()` runs on EVERY token event of a file, also those behind the watermark, or the first one past it could not tell a repeat from a request. The FIRST `session_meta` of a rollout is its identity. A forked subagent's file continues with a second `session_meta`, its parent's, and the parent's history replayed up to `subagent_history_start_ordinal`, with timestamps rewritten to the moment of the fork: that history is not the child's, and the child gets its own session linked by `parent_session_id` from `source.subagent.thread_spawn.parent_thread_id`. Guardians (`{"other":"guardian"}`) and forks (`forked_from_id`) stay top-level. **The past is not rewritten**: the rows of an old subagent rollout sit on its parent's id, and re-reading the file under its own id would count them twice. So `parse_state` key `codex:own_identity_since`, written once per node by the first parse with this code (never a fixed date, the nodes deploy at different moments), keeps every rollout that began earlier on the old rule (last `session_meta` wins, no link); it still gets per-request rows from then on. A re-read inserts nothing because the old rows hold the same timestamps. Codex costs up to the deploy stay inflated (about 6× on the 95 sessions measured). `--full` is the one path that rewrites them, on that node only, and reconcile does not see it: it compares counts, not values. On the dev node the stamp was set by hand to 2026-11-04T23:00Z and that day's rows were rebuilt (CHANGELOG). Compaction requests appear only in `token_usage_record`, not in `token_count`, so they are still not counted (2 of them, $1.07, in the 109 rollouts on the dev node).

**Entity graph** (LAV-93): `interaction_metadata.people/clients` are per-interaction tags; `lav/entities.py` turns them into three tables created by `init_db()` on every node — `entities` (person | organization | self, `name_key` merges spellings), `entity_edges` (**always dated**: `valid_from` NULL = start unknown, `valid_to` NULL = still valid; `alias_of`, `works_for`, and the roles `client|prospect|partner|supplier|own|role_unknown` pointing at `self`), `entity_mentions` (entity → interaction, dated by first/last message, with `root_session_id` and `involvement`). **Roles are never asked to the model**: they come from a private seed (`lav entities import`, format `docs/entities.seed.example.json`) or `lav entities confirm`; rules only propose (`confirmed = 0`), only confirmed `alias_of` merges names and only confirmed role edges give a role (`works_for` may stay a proposal). **Involvement is deterministic**, found in the messages via `classifiers/sources.segments()`: `conversation` > `data` (communication tool results) > `listing` (automated runs, taxonomy `entities.automated_prompt_prefixes`) > `instructions` (skill body only) > `tool_output` > `not_found`. `lav entities list` counts ROOT sessions (subagents once) and by default only `conversation`/`data`, plus `listing` for entities with a known role. Derived from `interaction_metadata`, never synced: build it where classification runs, and rebuild after a reclassification (idempotent per interaction). Details: `docs/DATA_MODEL.md` §7.

**Cloud sessions** (LAV-94): since 2026-07-31 Cowork is logged in the cloud (the Mac's VM runs the commands, transcript and usage stay with Anthropic), so `cowork_desktop` stops there. `lav/parsers/cowork_remote.py` brings them back as source **`cowork_remote`**, `session_id` = the bare cloud id `session_01…` (`cse_X`, `session_X` and the VM user `rcw-x` are the SAME session; `rcw-` is lowercased and only resolves case-insensitively against an id seen in its real form). Three steps kept apart: **discover** (spaces file `local-agent-mode-sessions/*/*/remote-session-spaces.json` + `~/Library/Logs/Claude/{main,claude.ai-web}*.log`; ids tagged `remote-control` in the logs or listed in `bridgeSessionIds` of `claude-code-sessions/*/*/local_*.json` are LOCAL sessions mirrored to claude.ai, already in LAV as claude_code → excluded), **fetch** (`claude --teleport <id> -p "/cost"` writes the transcript WITHOUT a model call; the only step that runs an external program), **parse** (no watermark: every run re-reads all of `~/.local/share/local-agent-viewer/cowork-remote/sessions/`, inserts are duplicate-guarded). The teleported file lies three ways — NEW local `sessionId`, `cwd` rewritten to the teleport dir on every line, the teleport's own lines mixed in — so the parser keeps **only `remoteSourced: true` records** and takes the id and the folders from the `<id>.meta.json` sidecar written at fetch time (the remote id is NOT reliably in the file). **Isolation**: the teleport always runs from `cowork-remote/teleport-cwd/` (not configurable, never git), and `config.is_lav_internal_project_dir()` makes every claude_code dir loop (`jsonl.main`, `server.sync_data`) skip its slug `…-cowork-remote-teleport-cwd`; the fetch then moves the file out of `~/.claude/projects` and quarantines anything else it finds there. The subprocess env drops `CLAUDECODE`/`CLAUDE_CODE_*`/`ANTHROPIC_*` (nested-session markers; an API key would replace the claude.ai login teleport needs) and prepends `~/.local/bin` to `PATH`. **Scheduled** in `lav-parser.sh` as `--scheduled --max-fetch 3`: it fetches only where `config.json` has `"cowork_remote_fetch": true` (the node with Claude Desktop) and never a session seen in the logs in the last 30 min; never-fetched sessions go first, then **`stale`** ones — Desktop logged activity after the sidecar's `last_attempt_at` — which are **re-fetched**. Activity comes from id-bearing log lines AND from `remote_cowork.*` lines in `claude.ai-web.log`, which name the session only as `sessionIdDigest = sha256(lower("cse_" + suffix))` (`session_digest()`): a session resumed through the `remote-devices` tools leaves NO other trace. Digests matching no known id are listed by `--list` as active-but-unfetchable. A third id source is Desktop's web-view cache (Chromium LevelDB under `Local Storage`/`IndexedDB`/`Session Storage`, mostly snappy-compressed: `web_storage_ids()` is a stdlib table + snappy reader). It found 18 ids the logs never show, but on its own it cannot tell a Cowork session from a Remote Control mirror of a local one, so a web-only id is fetched ONLY when its digest appears in a `remote_cowork` line (family `cowork`); otherwise family `unknown`, excluded, `--id` only. **None of the local sources is complete**: on 2026-10-25 claude.ai listed 54 Cowork sessions since 07-14 and the Mac knew 21. The complete list is only on claude.ai, readable from a logged-in browser: `/v1/code/sessions?tags=cowork-remote` (headers `x-organization-uuid` + `anthropic-version`) up to 10-05, then — Cowork merged into chats — `chat_conversations[].workspace_session_id` (`cse_…`). The CLI's OAuth `/v1/code/sessions` does NOT return the merged ones (0 of 27). Feed it as `--cloud-list FILE` (JSON `[{id,title,created_at,project}]`): ids + the claude.ai project name, which wins over the folder rule. A session's rows FOLLOW its sidecar `project` (`_follow_sidecar_project`: rebuilt tables re-inserted by the parse, classification/entities moved), so fixing a project = edit the sidecar, rsync, parse on each node. Re-fetching everything is a manual brute-force option (`--refetch-all`), never scheduled. cloud lines keep their `uuid` across teleports (verified), so the duplicate-guarded parse adds only the new turns; the new file replaces the stored one only if it contains ALL its cloud uuids (otherwise it is quarantined and the attempt recorded, so it is not retried until new activity). Project = the `cowork_desktop` rule (`resolve_project()`: granted folders → paths in the cloud tool calls, incl. `remote-devices` `path`/`command` → `cowork_default`), resolved at the first fetch and frozen in the sidecar with the folders (a new project would create a second `interactions` row). First-fetch failures go to `<id>.failed.json`. `claude -p --teleport` exits 1 with EMPTY stdout/stderr: the reason is read from its `--debug-file` (`[ERROR] Teleport …`). Permanent, never retried (only `--id` forces): `Session not found` (deleted), `no cloud transcript` (teleport works but the cloud copy is empty: Desktop Code-tab and Dispatch sessions run on the Mac, their transcript is local), repo-bound Code cloud sessions (`from a checkout of <org>/<repo>`). First real run on the dev node: 52 ids → 20 fetched, 15 no cloud transcript, 9 not found, 8 repo-bound. `/mnt/user-data` is the cloud VM's output mount: generic, in `_COWORK_GENERIC_SEGMENTS`. Turns sent locally AFTER a teleport stay local: they do not reach the cloud copy. **Old sessions never travel over sync** (old timestamps, behind the export cursor): copy `sessions/` to the collector and run `lav-parse-cowork-remote` there — host and user come from the sidecar, so rows are identical. Subagent transcripts, if a teleport produces them, are counted and NOT parsed yet. The server only parses (`sync_data` scope=source), it never runs `claude`.

**Cost tracking**: `model_pricing` table stores per-model prices with temporal validity (`from_date`/`to_date`). Costs are calculated at query time via LEFT JOIN — never materialized. Table is seeded automatically by `init_db()`. CLI: `lav-pricing`. MCP tool: `manage_pricing`. API: `/api/pricing`. **Cache writes are priced in two parts** (LAV-96): `token_usage.cache_creation_1h_tokens` (the part of `cache_creation_tokens` written to the 1-hour cache, from `usage.cache_creation.ephemeral_1h_input_tokens`) at **2× input**, the rest at `cache_write_price_per_mtok` (the 5-minute rate, 1.25× input). No pricing column: 2× input is Anthropic's rule. Claude Code moved from 5m to 1h between Jan and Apr 2026 (10%→98% per month) and is 100% 1h since May, so a per-model price could never be right. History: `lav backfill cache-ttl` re-reads the transcripts on each node; the collector has no agent transcripts, so `--dump-map` on the agent and `--map` on the collector. **Long-context tiers** (LAV-98): `model_pricing.long_context_threshold` + `lc_input`/`lc_output`/`lc_cache_write`/`lc_cache_read`. A single request whose prompt (input + cache read + cache write) is strictly over the threshold pays the `lc_*` prices on all of it, cache hits included, and the 1-hour write at 2× the input price of the tier applied. `queries._cost_exprs()` is the **only** place that prices a row (the formula used to be copied in 16 lines): a second copy means two pages showing two numbers. `pricing.LONG_CONTEXT_TIERS` holds only Haiku 5.5; it is applied by `init_db()`, `lav-pricing` and the server at start, only where the threshold is NULL, so a value set by hand is never overwritten, and `upsert_pricing()` inherits the tier of the row it closes. The server's connections are read-only and the cost queries need these columns, hence `_migrate_pricing_columns()` in `server.main()`. OpenAI's tier over 272K is deliberately NOT loaded (LAV-100): Codex rows hold cumulative totals that are not single requests (LAV-99, fixed for the future only), so it must start from a `from_date`, never on existing rows. **List and detail** (LAV-98): `queries._descendant_closure()` is the one walk of the session tree, project-agnostic on the parent link, used by the grouped list and by `get_session_cost_profile()`. Costs add up unrounded and `_round_cost()` rounds once at the end, because float noise decides exact ties and the two add the same rows in different orders. The profile returns `total`/`own`/`subagents`; duration is the main session's. A child's page (the list's rule, `_TOP_LEVEL_SQL`) counts only its own rows. `token_usage` has an index on (session_id, project_id) only since LAV-102 (a node on older code lacks it), so never run one per-session subquery per descendant: `_sessions_cost()` is one scan for all. Known: a session id under two projects counts its children on both copies, and 52 old masters with no token rows overstate tokens in the list.

### Server auth — there is none (LAV-86)

`lav/server.py` has **no authentication**. `LAV_API_KEY` / `LAV_READ_API_KEY` are read by `lav/cli.py` and `lav/mcp_server.py` **only** — they never reach the HTTP server, so setting them does nothing for `:8764` (`lav-mcp` over HTTP does check them, as a bearer: LAV-103). The server binds `0.0.0.0` for every role except `collector`, and `POST /api/sync` is an unauthenticated write. The only control is the optional `allowed_clients` list in `config.json` (per-machine, untracked): IPs or CIDRs matched against the **socket peer address**, on both GET and POST. **Empty = open**, which is the default and must stay that way (a shipped "deny" would break every existing install). Loopback is always allowed and not configurable. A malformed entry is skipped with a warning — and since an all-malformed list ends up empty, i.e. open, that warning is the only guard against a typo. Real addresses live in `config.json` and `internal_docs/`, **never** in the repo: the example configs use RFC 5737 placeholders.

### Server (`lav/server.py`)

ThreadingHTTPServer with role gating:
- **agent**: thin server — only `/api/health`, `/api/info`, `/api/export`, `/api/manifest`, `/api/export/sessions`
- **both** (default): full dashboard + API + sync + MCP
- **collector**: pulls from remote agents, no local parse

Read-only connections for queries (`PRAGMA query_only=ON`), WAL mode, busy_timeout 5000ms.

### Agent/Collector distributed model

Code is shared (git). Runtime config is per-machine at `~/.local/share/local-agent-viewer/config.json` (not tracked). Example configs in repo: `config.agent.example.json`, `config.collector.example.json`.

**Data flow**: agent parses locally → notifies collector via POST → collector pulls via `/api/export`. Push-triggered pull, NOT periodic polling. This is for freshness only: **the sync is consistent up to the reconcile window, not sooner**.

**Reconcile** (LAV-98): the pull cursor cannot guarantee completeness. `last_pull:<agent>` advances to the newest timestamp received from any session and child rows are filtered on the time of the EVENT, while a row reaches the agent's DB when the parser WRITES it, up to 15 minutes later: a late row never shipped and nothing logged it (5.502 calls, about $850, between August and November 2026). The cursor stays for intra-day freshness, starting one hour back (`PULL_OVERLAP`, it never moves backwards). Completeness is `lav reconcile` (`lav/reconcile.py`), on the collector: `GET /api/manifest?since&until` → `queries.session_manifest()` on both sides → `GET /api/export/sessions?keys=` for the sessions that differ, whole, with no timestamp filter → `ingest_remote_sessions()` → totals recomputed in the same transaction → recount. Python and SQL only; idempotent because the inserts are guarded. Identity across nodes is (session_id, project NAME). Rows newer than `until` (now − 60 minutes, `--settle-minutes`) are ignored on both sides, or every live session looks different. A session the collector holds under ANOTHER project is reported in `other_project` and never ingested: a second copy would double its costs (`pull_from_agents` has no such guard). The comparison is count + max timestamp per table, so rows only on the collector are reported and are not a failure (those sessions are re-exported on every run), and a same-count swap with the same newest row goes unseen. Recovered rows take the agent's host, like every pull. `ingest_remote_sessions` no longer swallows `OperationalError`: a locked DB used to lose rows silently while the cursor advanced. `--scheduled` is the hourly LaunchAgent `com.aimax.lav-reconcile`, collector only: at most one completed run per day (from 03:30 local, it retries every hour because the laptop agent is asleep about one night in four), 30 days from Sunday 03:30 and 7 otherwise, state in `parse_state` (`reconcile_ok:<agent>:<days>`). Notifications through `LAV_NOTIFY_CMD`: rows found missing, an error (once per day), 48 hours with no completed run (once per outage); a clean run says nothing. It writes the local DB only, like `lav backfill`: no API key. Deploy the agent first: a 404 on `/api/manifest` is an error.

### Unified CLI (`lav/cli.py`)

argparse-based CLI (zero deps) exposing the same operations as the MCP server: `search`, `show`, `kb {search,status,index,remove,tags}`, `sync`, `pricing {list,add}`. Reuses `queries.py`, `pricing.py`, `qdrant/store.py`, `qdrant/indexer.py`, `server.sync_data()`. Copies DB connection and lazy Qdrant init patterns from `mcp_server.py`.

### MCP Server (`lav/mcp_server.py`)

FastMCP server with 9 tools (8 original + `manage_pricing`). Read tools use `LAV_READ_API_KEY` (optional; the write key also grants read). Write tools require `LAV_API_KEY` (unset = disabled). The `lav` CLI is a faster alternative for terminal/Bash usage (no JSON-RPC overhead).

**Auth over HTTP** (LAV-103): the key travels in `Authorization: Bearer <key>`, read per call by `_bearer_token()`; the `api_key` tool argument is LEGACY (optional, last, still accepted, the only path on stdio) because it hands the key to the model and into the transcripts LAV indexes. `_HttpGuard` (ASGI, streamable-http only) checks first the socket peer against `config.json` `allowed_clients` (403), then, only when `LAV_READ_API_KEY` is set, the bearer (401). `allowed_clients` is parsed by `config.parse_allowed_clients()` / `config.client_allowed()`, shared with `lav-server`: one rule for both listeners. On prod-host `lav-mcp` runs as LaunchAgent `com.aimax.lav-mcp` on port **8768** (8765 belongs to another service there); agent nodes point their client at it instead of a local stdio server, which would read the agent's partial DB. Full reference: [docs/remote-mcp-server.md](docs/remote-mcp-server.md).

### Frontend (`lav/static/`)

Vanilla HTML/JS/CSS + Chart.js CDN. Three pages: dashboard (6 sub-tabs), interactions list, tags. Filters auto-disable when only one value exists.

### Environment & config

- `.env` in project root — loaded by `lav/__init__.py` via `os.environ.setdefault`
- `lav/config.py` — reads all config from env vars at import time
- `lav/__init__.py` must be imported before `lav.config` (enforced by import order in server.py)
- Version lives in `pyproject.toml` only, read via `importlib.metadata` in `lav/__init__.__version__`

**Classification env vars** (all optional, in `.env`):
- `LAV_CLASSIFY_BACKEND` — `auto` (default), `openai`, `ollama`, `foundry` (opt-in only, never auto-selected). Auto: openai when no BASE_URL, ollama otherwise.
- `LAV_CLASSIFY_MODEL` — model name (default: `gpt-4.1-mini`; prod runs `deepseek-v4-flash` on foundry)
- `LAV_CLASSIFY_BASE_URL` — OpenAI-compatible endpoint for Ollama/vLLM (empty = OpenAI default; foundry uses `LAV_FOUNDRY_*` instead)
- `LAV_CLASSIFY_SYSTEM_PROMPT` — custom prompt: inline text or file path (empty = built-in)
- `LAV_CLASSIFY_MAX_CHARS` — max chars of interaction text sent to the model (default: `12000`; prod `50000`, keep it under ~70000: the Foundry deployment rejects single requests above ~22k tokens, LAV-92)
- `LAV_CLASSIFY_LANGUAGE` — language for summary/abstract/process output (default: `en`)
- `LAV_SENSITIVITY_FLOOR` — `1` enables the deterministic minimum-sensitivity floor (regex + entity detectors; can only raise the model's guess)
- `LAV_FOUNDRY_ENDPOINT` / `LAV_FOUNDRY_KEY` / `LAV_FOUNDRY_API_VERSION` — Azure AI Foundry endpoint config (per-deployment overrides: suffix the uppercased deployment name)
- `LAV_FOUNDRY_TEMPERATURE` — float, sent on every Foundry attempt when set (unset = endpoint default). Prod: `0`: without it the same input gave different people/clients on 7 of 29 sessions (LAV-92)
- `LAV_FOUNDRY_TIMEOUT` / `LAV_FOUNDRY_MAX_RETRIES` — per-request deadline in seconds (default `40`) and SDK retries (default `3`)
- **No auto-classification in the code**: the parse-time hook (`jsonl.py`) is disabled and the post-sync path (`_auto_classify_new` in server.py) was removed entirely (LAV-73 — it used to classify on every agent pull AND sweep the whole unclassified backlog). Classification runs are always explicit via `lav-classify` (incremental by default; `--meta-since`/`--meta-model` for surgical reclassification of already-classified rows). Scheduled classification = the hourly `com.aimax.lav-classify` LaunchAgent (templates in `utils/services/`), which just runs `lav-classify` with a concurrency guard.

### Key conventions

- **Two-environment awareness — ALWAYS run `hostname` first** before anything that touches "prod" or a running server. Two machines: **`dev-host`** (`role: agent`, **no dashboard** — `:8764` serves only `/api/health|info|export`; to test UI, spin up a temp `lav-server` with role `both` on `:8765` via monkey-patched `lav.server._runtime_config`) and **`prod-host`** (`role: both`, full dashboard on `:8764`). `dev-host`/`prod-host` are placeholders — full infra, roles and deploy detail: [docs/infrastructure.md](docs/infrastructure.md); real host names, ssh targets and copy-paste runbook: `internal_docs/infra.md` (gitignored).
- **Development workflow** — mandatory even for one-line changes:
  1. Pick (or create) Jira ticket → transition to **In Progress**
  2. **Plan**: propose approach and ask user for approval before coding
  3. Develop → test e2e (manual — no test suite). For UI: use the temp `lav-server` on dev-host.
  4. Update docs: CLAUDE.md (if env/architecture changed) → README (if user-facing) → .env.example (if new env vars) → `docs/CHANGELOG.md` (**always** — entry under `## Unreleased` with `LAV-XX:` prefix)
  5. Ask user about commit → commit with ticket ref (e.g. `LAV-32: ...`). Multiple tickets in one commit is OK if the changes are coupled (e.g. `LAV-43, LAV-44: ...`)
  6. Push to `origin/main`
  7. **Deploy on prod-host** (see decision tree below)
  8. Add Jira comment per ticket: commit hash, test method (mention dev-host temp server if UI), deploy notes
  9. Transition to **Done** (only after deploy verified)
- **Deploy decision tree** — branch on what changed in the diff (full table with commands: [docs/infrastructure.md](docs/infrastructure.md#deploy-decision-tree)): static-only → `git pull` + browser refresh, no restart; `pyproject.toml` → also `pip install -e .`; any `lav/*.py` → also restart the server python process, and **verify the pid actually changed** (`ps -o pid,lstart -p <pid>`): the two nodes launch it differently, so a single pgrep pattern silently misses one of them and you believe you restarted when you did not. Match on `lav-venv/bin/lav-server` for a console-script launch and on `python.*-m lav.server` for the wrapper-script launch — check both; `lav/mcp_server.py` → also restart `lav-mcp` (drops live MCP clients); version bump → tag the release.
- **`internal_docs/`** is gitignored — private notes, not shipped
- **Jira project `LAV`** on aimaxplayground.atlassian.net tracks all TODO/backlog (epics + tasks). No local TODO files — use Jira as single source of truth
- **Sentinel values**: `parse_state` uses `project_id=-1` and `source=''` (never NULL)
- **`is_error` semantics** (LAV-78): `NULL` = no `tool_result` ever seen (truncated transcript, or a parser that reads none — claude_ai/chatgpt/codex are all NULL), `0` = ok (a result exists and the `is_error` key is ABSENT — absence means success), `1` = error. NULL is never "assumed success": every rate query must exclude NULL from the DENOMINATOR. `duration_ms` is wall clock `tool_use`→`tool_result`, so it INCLUDES permission-prompt wait and background time (p99 157s, max 76min observed) — not a latency metric, and not clamped
- **`bash_commands` IS all Bash** (LAV-80 — the old "24,8% only, never call it the Bash error rate" caveat is RETIRED): the `is_file_related_bash` gate is gone, any non-empty command is stored (+47.316 rows, 3,05x). True Bash error rate **5,79%** (was 4,99% visible). `file_operations` unchanged — still fed only by file-related commands, proven byte-identical. New `cmd_name TEXT DEFAULT ''` + `idx_bash_cmd_name`: the program actually run (`cd /tmp && grep …`→`grep`, `sudo -u x systemctl`→`systemctl`, `FOO=1 python3`→`python3`), 303 buckets, `cd`=0, 99,86% usable (`''` = derived-undecidable, part of the 0,14% residual). **GROUP BY `cmd_name`, never the first word.** Gate removal only affects NEWLY parsed content — history needs `lav-parse --since <ISO>` **per node**
- **Agent-file signature** (LAV-102): `agent-*.jsonl` files bypass the project watermark (their timestamps predate the parent's), so they used to be re-read whole on EVERY run: 9.6k files, ~10k `update_interaction` calls, 9-14 min per run. Now each one's `"<mtime_ns>:<size>"`, taken BEFORE reading, is stored in `parse_state` (key `agent_file_sig`, `source` = absolute path, host-scoped, written in the same transaction as the rows): unchanged → skipped, changed → re-read whole. `--full` and `--since` ignore it and re-read every agent file. Consequence: a parser-logic change no longer reaches old agent sessions by itself; use `--since`/`--full`/`lav backfill`, as for regular session files. `update_interaction` reads token_usage/file_operations/skill_invocations/subagent_invocations by (session_id, project_id): those four indexes (`idx_*_session`) are what keeps it at ~0.1 ms instead of a project scan. `resolve_agent_parents` returns at once when the project has no agent row without a parent
- **`--since` semantics** (LAV-80): temporarily LOWERS the read watermark, insert-only, all inserts duplicate-guarded → idempotent. Never lowers a persisted watermark (write-back is seeded from the STORED value, and `min()` means a `--since` newer than stored is ignored). Rejected together with `--full`. Recovered rows keep their OLD timestamps, so they sit behind the collector's export cursor and do NOT propagate over sync — run it on every node (`notify_collector` still fires; harmless, achieves nothing)
- **`is_error` NULL is a coverage CAP, not drift** (LAV-80): after a FULL `lav backfill tool-outcomes`, **26,1%** of claude_code `bash_commands` rows are still `is_error IS NULL` — 14.795 of them have NO `tool_use` block in `messages` at all (append-only rows from an earlier parser era, unrecoverable). It is SYMMETRIC between agent and collector (both derive from their own `messages`), so it is not agent/collector divergence. Separately: the scheduled self-heal in `lav-parser.sh` uses a BOUNDED lookback (`LAV_BACKFILL_LOOKBACK_HOURS`, default 72h) — an outage longer than the window leaves those rows NULL forever until someone runs the backfill once without `--since`
- **Outcome drift → backfill on every node** (LAV-78): `export_sessions()` filters CHILD rows by the tool call's OWN timestamp, so an outcome stamped in a later run sits behind the export cursor and never re-ships (and the collector's `NOT EXISTS` ingest would skip it anyway). The scheduled parser (`utils/services/lav-parser.sh`) therefore runs `lav backfill tool-outcomes` after each parse on BOTH nodes — the collector re-derives outcomes locally instead of receiving them
- **Canonical hostname** (LAV-68): `socket.gethostname()` is volatile on macOS (transiently `Mac`/mojibake), so host identity comes from `_canonical_hostname()` in `jsonl.py` — precedence `LAV_HOSTNAME` env → `config.json` `"hostname"` key → validated socket name → `unknown`. **Set a stable `"hostname"` in each node's `config.json`** (dev machine → `dev-host`, prod machine → `prod-host`) or new host rows split one machine's sessions. Corrupted/generic names are rejected by `_is_valid_hostname()` and never inserted.
- **Synthetic subagent session ids**: Claude Code agent files (`subagents/**/agent-*.jsonl`) reuse the parent's `sessionId`; the parser rekeys them as `<parent_session_id>::agent-<agentId>` (LAV-66). A `session_id` containing `::agent-` is a subagent child conversation, linked via `parent_session_id`.
- **Per-project commits** in parsers for crash resilience
- **`conversation_id`** in `chatgpt.py` is OpenAI's external field name — not a bug, don't rename
- Migration code referencing old `conversations` table in `jsonl.py` and `qdrant/store.py` is intentional

### Production deployment

Machine layout (venv, LaunchAgents, wrapper scripts), roles and the deploy decision tree: [docs/infrastructure.md](docs/infrastructure.md). Real host names, ssh targets and copy-paste deploy commands: `internal_docs/infra.md` (gitignored).
