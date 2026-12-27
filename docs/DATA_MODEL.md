# LAV — Conversation Data Model

> Reference document. Explains how LocalAgentViewer (LAV) represents
> conversations from various AI agents in a single database, why there are
> **two different conversation models**, and what the main queries return.
>
> All example numbers in this document are **real**, extracted from the test
> DB used during development of this feature.

---

## 1. The 6 sources and the 4 filter dimensions

LAV reads logs from different agents and normalizes them into **a single
SQLite database**. Every conversation is tagged with its source
(`session_sources.source`).

### The 7 sources

| Source (`source`) | Where from | `session_id` prefix |
|---|---|---|
| `claude_code` | Claude Code CLI (local JSONL) | bare UUID — e.g. `3e8d411d-4f4e-...` |
| `codex_cli` | Codex CLI (+ Desktop/VS Code/Work — see below) | `codex:` + uuid |
| `cowork_desktop` | Cowork (Claude Desktop app) | `cowork:` + uuid |
| `chatgpt` | ChatGPT export | `chatgpt:` + id |
| `claude_ai` | claude.ai account export | `claudeai:` + id |
| `cowork_remote` | Cowork / Claude Code sessions logged in the cloud, fetched with `claude --teleport` (LAV-94) | none — the real cloud id, e.g. `session_01X9Nuwi...` |
| `antigravity` | Google Antigravity app, IDE and CLI, local SQLite files (LAV-122) | `antigravity:` + uuid |

#### Codex surfaces (LAV-74)

All Codex rollouts share the `codex:` prefix and one local parser, but the
`source` is attributed from `session_meta.payload.originator` (the real surface —
**not** `payload.source`, which is just the editor host like `"vscode"`):

| `originator` | `source` |
|---|---|
| `codex_work_desktop` | `chatgpt_work_desktop` |
| `Codex Desktop` | `codex_desktop` |
| `codex_vscode` | `codex_vscode` |
| `codex_cli_rs`, `codex-tui`, `codex_exec`, CLI variants, or absent | `codex_cli` |
| anything else (unknown) | `codex_local` (raw originator kept in `meta_json`) |

`codex_cli` stays the **internal watermark key and sync alias** for every Codex
surface: incremental cursors are scoped by `codex_cli` regardless of the
attributed source, and a sync request on any Codex source runs the same local
parser. No schema change — `session_sources.source` and all filters are
value-dynamic (`SELECT DISTINCT source`). When the parser recognizes a surface
it upgrades a previously-stored generic `codex_cli` row in place (other parsers'
sources are never touched).

> Note on the test DB: it contains 4 of the 5 sources (missing `chatgpt`).
> Real interaction counts in the test DB:

| Source | Interactions |
|---|---|
| `claude_code` | 4144 |
| `claude_ai` | 1515 |
| `cowork_desktop` | 96 |
| `codex_cli` | 34 |
| **Total** | **5789** |

The `session_id` prefix is the fastest way to recognize the source at a
glance: `claude_code` uses the bare UUID, `cowork_remote` the bare cloud id
(`session_01…`, which is what `claude --teleport` and claude.ai URLs take), all
others are prefixed.

### The 4 filter dimensions

Every query (dashboard, API, CLI) can filter on 4 **independent** axes:

| Dimension | Table | Meaning | Examples in the test DB |
|---|---|---|---|
| **Project** | `projects` | which codebase / folder | `miniMe`, `viewer`, `outputs`, ... (106 projects) |
| **User** | `users` | which person | `alice` |
| **Host** | `hosts` | which machine | `dev-host`, `laptop`, `cloud` |
| **Source** | `session_sources` | which agent | `claude_code`, `cowork_desktop`, ... |

Filters combine freely (AND). An interaction's primary key is **composite**:
`interactions(session_id, project_id)`. The same `session_id` can therefore
appear under multiple projects (see §2.2).

---

## 2. The TWO conversation models (and why they differ)

Different agents log the same "conversation" in structurally different ways.
LAV reconciles them with **two strategies**:

| Model | Typical source | Relationship | `parent_session_id` |
|---|---|---|---|
| **MERGED** | `cowork_desktop`, `cowork_remote` | one conversation = one row | always `NULL` |
| **MASTER / DERIVED** | `claude_code`; Codex rollouts begun after the node's `codex:own_identity_since` (LAV-99); `antigravity` | one master + N subagents | children point to the master |

### 2.1 MERGED model — Cowork

**The problem.** Cowork logs **a single conversation across two layers**:

1. a "shell" identified by the folder-uuid, which contains the **human
   turns** (the dialogue visible to the user);
2. an **internal agent session** that contains the full execution and the
   **real tokens** (tool calls, thinking, responses).

They are the **same** dialogue, split across two files. Keeping them separate
would produce two incomplete rows: one with human prompts but no costs, one
with costs but no human context.

**The solution.** `parse_cowork_sessions` **merges** the two layers under the
folder-uuid (id prefixed `cowork:`):

- relabels every event to the master folder-uuid;
- **discards** the duplicate turns from the human shell;
- titles the row with the **first human prompt**;
- tokens and cost are the **real** ones from the internal session.

Result: **no parent/child relationship** for Cowork. One conversation = one
row, `parent_session_id = NULL`, the transcript contains the entire human +
assistant dialogue.

**Real example — `cowork:dc3b5fe9-d23d-4f6b-bb02-d417e1d8128f`**

| Field | Value |
|---|---|
| `session_id` | `cowork:dc3b5fe9-d23d-4f6b-bb02-d417e1d8128f` |
| `parent_session_id` | `NULL` |
| Title (`display`) | *"voglio usare pgvis"* (first human prompt) |
| Messages in transcript | **210** (78 user + 132 assistant) |
| `total_tokens` | **7,520,969** |
| Cost | **$5.1158** |
| `children` (in detail) | **0** |

Everything in **a single row**: the human dialogue and the agent's execution
are already merged.

### 2.2 MASTER / DERIVED model — Claude Code

**The case.** Claude Code launches **real subagents**: each lives in its own
`agent-*.jsonl` file. These are NOT duplicates to discard — they are distinct
units of work with their own tokens. They are already linked to the master via
`parent_session_id`.

**The solution.** LAV keeps them as separate rows but **groups** them under
the master:

- the **grouped list** shows **only masters** (`parent_session_id IS NULL`,
  or the self-parent case where the master points to itself);
- the master's cost and tokens are **rolled up** across the entire subagent
  tree (recursive, arbitrary depth);
- `derived_count` = number of descendants is added.

**Real example — master `3e8d411d-4f4e-417f-afff-4e03654b975a`** (project `id=1`)

| View | `total_tokens` | Cost | `derived_count` |
|---|---|---|---|
| **Flat** (master only, per-session) | 7,870,243 | $9.0065 | 0 |
| **Grouped** (master + entire tree) | **14,680,355** | **$21.102** | **40** |

In grouped mode the master "absorbs" the cost of its subagents: from $9.00
(alone) to $21.10 (itself + the 40 derived). The title stays the master's:
*"Claude CLI Update Lock Files Bug Fix"*.

> **Note on 40 vs 42.** `get_interaction_children` (see §4) is
> *project-agnostic* and returns **42** direct children, because the same
> subagent `session_id` can be materialized under **multiple projects**
> (composite primary key: here the subagent appears under `project_id=1` and
> `project_id=65`). The grouped list's roll-up, on the other hand, dedupes
> cross-project duplicates with a visited-set on `(session_id, project_id)`
> and counts each node **once**: hence `derived_count=40`. Both figures are
> correct — they answer different questions ("how many child rows exist" vs
> "how many unique subagents am I summing into the cost").

---

## 3. Grouped list vs flat list

`get_interactions_list(..., grouped=True|False)` has two modes:

| | `grouped=True` (default, dashboard) | `grouped=False` (flat) |
|---|---|---|
| Rows shown | only top-level masters | **every** session |
| Cost / tokens | rolled up across master + descendants | per-session |
| `derived_count` | number of descendants | always `0` |
| Parent filter | `parent_session_id IS NULL` or self-parent or promoted orphan | none |

**What counts as "top-level" in grouped mode:** a row is top-level if
`parent_session_id IS NULL`, **or** if it points to itself (self-parent),
**or** if its parent doesn't exist anywhere (*orphan promotion* — so no row
disappears). The parent lookup is **project-agnostic**: it matches only on
`session_id` (globally unique UUID), because a Cowork master lives in one
project while its events may end up under different inferred projects.

For Cowork, the grouped/flat distinction is nearly irrelevant: having no
children, a Cowork conversation is already a single top-level row in both
modes.

**Important — search / CLI / MCP remain FLAT.** Text search (`lav search`),
the CLI, and the MCP tools always work in flat mode: every session is its own
result, with its own per-session cost. Grouping is a **presentation** feature
of the dashboard list, not a way of indexing the data.

---

## 4. What the main queries return

### `get_interactions_list(...)`

Returns `{ interactions, total, limit, offset }`. Each element of
`interactions` includes, besides the base fields (`session_id`, `project_id`,
`model`, `message_count`, `display`, `summary`, ...):

- `client_source` — the source (`claude_code`, `cowork_desktop`, `cowork_remote`, ...);
- `cost_usd` — cost calculated at query-time via LEFT JOIN on
  `model_pricing` (never materialized), including the long-context tier of each
  request where the model has one; in grouped mode, already rolled up across the tree;
- `total_tokens` — in grouped mode, already rolled up across the tree;
- **`derived_count`** — how many subagents/descendants were summed
  (`0` in flat mode, or when the master has no children).

### `get_session_cost_profile(conn, session_id, project_id=None)`

The Cost tab of a session (LAV-98). It uses the walk and the rounding of the grouped
list (`_descendant_closure`, `_round_cost`), so a master's page and its row show one
total. Returns `None` when there is no token row at all, otherwise:

- `total`, `own` — `{cost_usd, api_calls, models, tokens, cost}`; `subagents` — the same
  plus `count`, the descendant sessions including those with no token rows;
- `duration_minutes` — from the main session's rows only: subagents run in parallel;
- `is_subagent` — true on a child's page, which counts only its own rows, by the same
  rule that hides it from the grouped list;
- `timeline` — one row per call in time order, with `session_id`, `agent_id`,
  `is_subagent`, `agent_label`, `cumulative_cost`, `cumulative_own`,
  `cumulative_subagents`; `phases` — cost by thirds of the timeline.

### `get_interaction_children(conn, session_id, project_id=None)`

Returns the **direct children** (one level) of a master, ordered
oldest-first. Each child has: `session_id`, `project_id`, `summary`,
`display`, `agent_id`, `timestamp`, `total_tokens`, `message_count`,
`cost_usd` (per-session).

It is **project-agnostic**: it matches only on `parent_session_id`, so it can
return children that live in different projects than the master (see the 40
vs 42 note in §2.2). The `project_id` parameter is accepted for compatibility
but **not** used as a filter.

### `get_interaction_detail(conn, session_id, project_id)`

Returns the full transcript (`messages`), plus:

- `interaction.children` = output of `get_interaction_children` (the
  derived subagents);
- `interaction.parent_interaction` if the row has a parent;
- `interaction.cost_usd` per-session.

For Cowork: `children` is empty and the transcript **already** contains the
entire human + assistant dialogue (210 messages in the example). For a Claude
Code master: `children` lists the derived subagents to expand in the detail
view.

`messages.type` is `user`, `assistant` or, for Codex only (LAV-109),
`developer`: the instructions Codex sends with role developer (base prompt,
app context, multi-agent role). They belong to the session but nobody said
them, so every reader that means "the conversation" filters on `user` /
`assistant` (title, counts by role, classifier, entity involvement, Qdrant
text) and the transcript shows them collapsed. `message_count` still counts
every row.

---

## 5. One-sentence summary

- **Cowork = merged**: one `audit.jsonl` = one conversation = one row
  (`parent=NULL`), real tokens and cost, title from the first human prompt.
- **Claude Code = master/derived**: subagents remain separate rows but the
  grouped list shows only the master with cost/tokens rolled up across the
  entire tree and a `derived_count`; the detail view expands the derived
  subagents.
- **search / CLI / MCP** always remain flat (one session = one result).

---

## 6. See also — schema evolution study (parked)

[`docs/otel-gap/`](otel-gap/) holds a full study (2026-07-24/25) of the current schema
against the **OpenTelemetry GenAI semantic conventions** and against what the 5 source
formats actually contain — based on an integral scan of every log file on disk
(claude_code alone: 12.933 files, 4,87 GB, 799.367 records).

The redesign it proposes is **parked** — but three parts are useful right now, independently:

| Doc | Why it matters today |
|---|---|
| [otel-gap/06-findings-operativi.md](otel-gap/06-findings-operativi.md) | Bugs, an **unauthenticated-endpoint vulnerability**, and schema debts, each fixable on its own |
| [otel-gap/05-censimento.md](otel-gap/05-censimento.md) | Measured field presence per grain and per format vintage — the data needed for any NOT NULL decision |
| [otel-gap/07-numeri-e-insidie.md](otel-gap/07-numeri-e-insidie.md) | Quantified data losses in the current parsers (e.g. the ChatGPT 2023-05 export is skipped **entirely**, 154/154 conversations) |

Entry point: [otel-gap/00-stato-e-decisioni.md](otel-gap/00-stato-e-decisioni.md).

---

## 7. Entity graph (LAV-93)

`interaction_metadata.people` / `.clients` are per-interaction tags written by the classifier. The entity graph turns them into things that can be counted, merged and dated. Three tables, created by `init_db()` on every node, filled only where `lav entities` runs (the node that classifies):

| Table | One row per | Key columns |
|---|---|---|
| `entities` | name of a person, an organization, or `self` (the user) | `kind`, `name`, `name_key` (accent/space/punctuation-insensitive) |
| `entity_edges` | relationship between two entities, **always dated** | `src_id`, `relation`, `dst_id`, `valid_from`, `valid_to`, `date_basis`, `source`, `confirmed` |
| `entity_mentions` | entity named in one interaction | `entity_id`, `session_id`, `project_id`, `root_session_id`, `involvement`, `valid_from`/`valid_to` (first/last message) |

**Edges.** `alias_of` (variant → canonical), `works_for` (person → organization), and the roles `client | prospect | partner | supplier | own | role_unknown` (organization or person → `self`). `valid_from` NULL = start unknown, `valid_to` NULL = still valid. A new period of the same relationship is a new row, so history is never overwritten. `date_basis` says what the start date rests on (`invoice`, `folder`, `session`, `manual`...): most dates imported from records are evidence, not the true start.

**Confirmation.** Rules and imports can propose (`confirmed = 0`); only confirmed `alias_of` edges merge names, and only confirmed role edges give a role. `works_for` may stay a proposal and still carry the organization's role. `lav entities pending` lists what needs a human; `lav entities confirm <id> [--valid-from] [--valid-to] [--reject]` settles it.

**Involvement** is found deterministically in the messages, never asked to the model (`lav/classifiers/sources.py` segments the session):

| Value | The name occurs in |
|---|---|
| `conversation` | user or assistant text |
| `data` | results of a communication tool (taxonomy `entities.communication_tools`) |
| `listing` | any of the above, in an automated run (taxonomy `entities.automated_prompt_prefixes`) |
| `instructions` | only a loaded skill body |
| `tool_output` | only another tool's result |
| `not_found` | nowhere: the model rewrote or invented it |

**Counting.** `lav entities list` counts ROOT sessions (`<root>::agent-<id>` → `<root>`), so a workflow's subagents count once. By default only `conversation` and `data` count, plus `listing` for entities whose role is known: a daily digest keeps clients and team and drops strangers. `--all` counts everything, `--at DATE` evaluates roles at a date.

**Relations from email addresses.** `entity_sightings` stores every address seen in an interaction (messages and tool results), with the display name when the same record carries one (chat members, attendees). `derive_relations()` matches them to people (display name, or the name inside the address) and proposes `works_for` the organization owning the domain (`entity_domains` from the seed, else an organization whose name is the domain label, else a new organization named after the domain). Dated by the first sighting; an address-only match needs two sessions. Free-mail and technical domains are ignored.

**Seeds.** Roles are facts about relationships, so they come from the user's records, not from the classifier: `lav entities import seed.json` (format: `docs/entities.seed.example.json`). Real seeds contain third-party names and must never be committed.

## 8. Day View timing (LAV-116)

New ChatGPT imports use UTC. Early ChatGPT exports were imported as local clock times without an offset. Day View assumes the server shares the importing machine's time zone for those entries. Their original offset cannot be recovered from the database alone.

An interruption belongs to the day the parent stopped, even if a child continued into the next day. Known execution contributes to group totals when a parent's prompt is missing. Incomplete waits have a start point and no elapsed duration. A partially instrumented turn can use an estimated reply once a later human request establishes a boundary.

The parser creates `session_events` on writable initialization. Each event stores the four dimension IDs, timestamp, event type and key, optional turn ID, message UUID and duration in milliseconds. The primary key is `(session_id, project_id, event_key)`. Events contain no prompt bodies. Message links use the local database's numeric message ID, which can differ between machines.

Claude Code and Codex emit different lifecycle signals. Keep requests, visible responses, completion, interruptions and paired synchronous waits distinct. Claude Code can repeat an API message across content blocks and send later notifications after the terminal answer. Prefer the visible block and the first terminal answer for a turn. Context markers preserve source flags that would otherwise be lost when messages are normalized. Acknowledging an asynchronous question does not establish a blocking wait.

Older logs and chat exports may only have messages. In those cases the engine estimates an interval from eligible user content to the last visible assistant response before the next request. A visible answer followed by an assistant gap longer than ten minutes ends that estimate before later background output. Tool-only, developer, thinking and injected records cannot close a turn. Incomplete evidence may leave an unresolved point. Past automation lacking source flags can still resemble human requests.

The read path also recognizes Claude notifications that restart activity after a reply. These background turns do not count as new human requests. Successful tool results matched by call ID recover explicit `AskUserQuestion` waits and child `SubagentHandback` endings from historical transcripts. The latter supplies an estimated child endpoint without inventing a visible answer. The segment field `wait_sec` measures the parent's waits and `human_start` distinguishes human-initiated turns. The existing `autonomy_sec` field on a segment is labeled **Agent work** and measures execution for the whole turn. The daily metric of the same name is a per-input average.

Resolve descendants across projects using the existing session tree. A child's starting time associates it with the most recent parent turn. If that association extends group completion beyond the response, label the group duration estimated. Count overlapping execution once per group. Explicit waits leave the parent's execution and can overlap child work. Sum group seconds for agent work, merge them for agent wall-clock, and divide work by wall-clock for parallelism. At a shared boundary the old interval ends before the new interval starts.

Autonomy uses the full execution of eligible bounded turns launched on that day divided by their initiating inputs and in-turn requests or approvals. Scheduled and harness sessions do not contribute human inputs. Wall-clock statistics measure the portion inside the local day. For execution with activity elsewhere, merge intervals containing another same-user session input. Assign the remaining wall-clock seconds to the complementary bucket. Neither bucket measures human idle time.

Switches follow each user's chronological sequence on the day, counting transitions arriving inside the selected filters. Other projects, hosts and sources provide anonymous time markers without identifiers. Selecting a project scopes root groups, while nested execution still contributes to its parent.

The opt-in API adds `rows[].segments` and `analysis` with local-day UTC boundaries, IANA zone, metrics, coverage, interventions and concurrency levels. `analysis.concurrency` is a step series. Each sample applies up to the following sample. Legacy `worktime` uses the existing five-minute message gap and ten-minute assistant cap. Session span counts include gaps.

The raw gap to the next turn remains in `return_sec`. The client shows a user response band when `human_return` identifies a subsequent human request in a top-level session outside known harness and automated origins. The threshold compares the full gap with the selected minutes before clipping for midnight or zoom. A long pause takes visual precedence over intervening inputs. The detail panel reports those inputs within the displayed day, including anonymous off-filter activity. This is a local display convention. It establishes neither time spent away nor human effort.

Incremental export and the reconciliation manifest include lifecycle-only activity. A consumer can still read older snapshots and packages without the table. Use a bounded parse and reconciliation to recover past evidence from available files. The read path never modifies historical data.
