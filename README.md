<p align="center">
  <h1 align="center">Local Agent Viewer</h1>
  <p align="center">
    <strong>Your local long-term memory for AI agent interactions.</strong>
    <br />
    Every interaction you have with Claude Code, Codex CLI, Google Antigravity, Claude Desktop, and ChatGPT — parsed, classified, searchable, and visualized. Across all your machines.
  </p>
</p>

<p align="center">
  <a href="https://github.com/maxturazzini/local-agent-viewer/actions/workflows/ci.yml"><img src="https://github.com/maxturazzini/local-agent-viewer/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/python-3.12+-3776AB.svg?logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/dependencies-zero_(stdlib_only)-brightgreen.svg" alt="Zero dependencies" />
  <img src="https://img.shields.io/badge/database-SQLite-003B57.svg?logo=sqlite&logoColor=white" alt="SQLite" />
</p>

---

## What's new in 0.4.0

**Google Antigravity** joins Claude Code, Codex, Claude Desktop and ChatGPT. `lav-parse` finds its conversations on its own and adds them to every view, with messages, tool calls, tokens, permission waits and subagents. Gemini models have prices, so you can compare what the work would cost at API rates across agents. Conversations from before 21 May 2026 are encrypted and stay out. [How it works](#parser-options) · [Changelog](docs/CHANGELOG.md#040--2026-12-27)

## What's new in 0.3.2

Interactions transcripts separate your requests, the agents' work and the answer. Agent activity runs on a thin timeline with groups such as **4 commands**, tool errors you can see at a glance and the original data one click away. Assistant answers render as Markdown, safely and offline. Token counts read 12k, 1,27m or 2,35M across Interactions and Dashboard, with the exact number on hover. [Interaction details](#interaction-details) · [Changelog](docs/CHANGELOG.md#032--2026-12-21)

## What's new in 0.3.1

Standalone servers listen on loopback by default. This patch also adds macOS LaunchAgents for the dashboard and scheduled parser and puts new databases in the home data directory. [Changelog](docs/CHANGELOG.md#031--2026-12-21)

## What's new in 0.3.0

How much agent work happens in parallel? Two independent agents running together for ten minutes add **20 minutes of work** in **10 minutes of elapsed time**. Use the two dashboard views together to see when that happens.

- **[Time Intelligence](#reading-time-intelligence)** compares periods, shows how much time the longest turns consume and breaks down token costs by project, main session and subagent. Pick a day in the trend to investigate it.
- **[Day View](#reading-day-view)** puts human inputs, replies, explicit waits and overlapping work on one timeline. Zoom in, expand subagents or switch back to the classic end-to-end bars.
- **[Interactions](#filtering-and-sorting-interactions) and [Tags](#tags--classification)** share date presets. Filter conversations by cost, exclude search terms, browse every matching label and mask names for screen sharing.
- **[Imports](#parser-options) and [multi-machine sync](#multi-machine-setup)** cover Codex tool calls, split ChatGPT exports, improved Cowork discovery and recovery of missing rows with `lav reconcile`.

**Upgrading from 0.2.0?** [Check the Python requirement and upgrade steps](#upgrading-from-020) or read the [full changelog](docs/CHANGELOG.md).

---

## Want to build your own AI agent?

If LocalAgentViewer sparked your curiosity about AI agents, you might want to go deeper.

**[AI, MAX Academy](https://academy.aimax.it)** offers practical AI training born from 200+ real-world workshops with 2000+ professionals. One of the flagship courses is:

### [Your AI assistant. On your computer.](https://academy.aimax.it/corsi/minime-corso-base/index.html)

A hands-on course that walks you through building a personal AI assistant that works on your own files, knows your work, and stays where it belongs — with you. No cloud dependency, no black boxes. You learn how to think *with* AI, not just how to click buttons.

> The course is currently in **Italian**, but an **English version is on the way**. First lesson is free.

---

## The problem

You talk to AI agents every day. You solve bugs, design systems, refactor codebases, debug deployments. But those interactions vanish into scattered JSONL files buried in `~/.claude/`, `~/.codex/`, and platform-specific directories. No search. No analytics. No memory.

**What if you could remember everything?**

## What LAV does

**LocalAgentViewer** turns your AI agent logs into a persistent, searchable knowledge base — entirely on your machine.

- **Parse** raw JSONL/JSON logs from multiple agents into a single SQLite database
- **Classify** interactions with AI (topics, sensitivity, people, clients, tags)
- **Search** by keyword (FTS5) or by meaning (Qdrant vector search)
- **Visualize** tokens, costs, tools, files, and activity patterns in a real-time dashboard
- **Distribute** across machines — each device parses locally, a central collector unifies everything

No cloud. No accounts. The core uses only the Python standard library.

## Supported Agents

| Agent | Source Format | Auto-detected |
|-------|--------------|---------------|
| **Claude Code** | JSONL | `~/.claude/projects/` |
| **Codex** (CLI, Desktop, VS Code, ChatGPT Work Desktop) | JSONL | `~/.codex/sessions/` |
| **Google Antigravity** (app, IDE, CLI), conversations since 21 May 2026 | SQLite | `~/.gemini/antigravity*/conversations/` |
| **Claude Desktop (Cowork)** | JSONL | `~/Library/Application Support/Claude/local-agent-mode-sessions/` |
| **ChatGPT** | JSON export | Manual (export folder with `conversations-NNN.json` files or a single `conversations.json`) |
| **Cowork remote / Claude Code cloud** | JSONL via `claude --teleport` | Session ids from Claude Desktop (`remote-session-spaces.json`, logs) |

> Codex rollouts are attributed to their real surface from
> `session_meta.payload.originator`: `codex_cli`, `codex_desktop`,
> `codex_vscode`, `chatgpt_work_desktop`, or `codex_local` (unknown). They all
> share one local parser and the `codex_cli` sync alias (LAV-74).

## Screenshots

<p align="center">
  <img src="docs/screenshots/lav1_redacted.png" width="80%" alt="Dashboard — overview with sessions, tokens, messages, and activity by project and model" />
</p>

<details>
<summary><strong>More screenshots</strong></summary>

<p align="center">
  <img src="docs/screenshots/lav4_redacted.png" width="80%" alt="Dashboard — files tab with sync panel and source filtering" />
</p>
<p align="center">
  <img src="docs/screenshots/lav2_redacted.png" width="80%" alt="Dashboard — subagent usage, MCP tool distribution" />
</p>
<p align="center">
  <img src="docs/screenshots/interactions.png" width="100%" alt="Interactions with sample data, project dots, sensitivity initials and the Restricted tooltip" />
</p>

</details>

## Installation

### 1. Clone and install

Use Python 3.12 or newer. This example installs LAV in a dedicated virtual environment.

```bash
git clone https://github.com/maxturazzini/local-agent-viewer.git
cd local-agent-viewer
python3 -m venv "$HOME/.local/lav-venv"
source "$HOME/.local/lav-venv/bin/activate"
python3 -m pip install -e .
```

This installs the core package (zero external dependencies — stdlib only). All CLI commands become available immediately.

### 2. (Optional) Install extras

```bash
python3 -m pip install -e ".[classifiers]"   # AI classification (openai)
python3 -m pip install -e ".[qdrant]"        # Semantic search (qdrant-client, openai, anthropic)
python3 -m pip install -e ".[mcp]"           # MCP server (fastmcp)
python3 -m pip install -e ".[codex]"         # Read compressed Codex history (zstandard)
python3 -m pip install -e ".[all]"           # Everything
```

### 3. (Optional) Configure environment

Copy the example and fill in what you need:

```bash
cp .env.example .env
```

```env
# Only needed for optional features — core works without any of these
OPENAI_API_KEY=sk-...            # AI classification (lav-classify) + embeddings (lav-index)
ANTHROPIC_API_KEY=sk-ant-...     # Qdrant KB auto-tagging via Haiku
QDRANT_URL=http://localhost:6333 # Remote Qdrant server (omit for local file storage)
CHATGPT_EXPORT_PATH=             # Path to a ChatGPT export folder or conversations.json
CLAUDE_AI_EXPORT_PATH=           # Folder of Anthropic claude.ai export (data-*-batch-0000)

# Auth for CLI (lav) and MCP server (lav-mcp)
# LAV_API_KEY=your-secret-key        # Required for write operations (sync, kb index, pricing add)
# LAV_READ_API_KEY=your-read-key     # Optional — if set, read operations require this key

# Classification config (optional — defaults work with OpenAI)
# LAV_CLASSIFY_MODEL=gpt-4.1-mini
# LAV_CLASSIFY_BASE_URL=http://localhost:11434/v1  # Ollama, vLLM, Azure, etc.
# LAV_CLASSIFY_SYSTEM_PROMPT=/path/to/prompt.txt   # or inline text
```

### Upgrading from 0.2.0

1. Use **Python 3.12 or newer** on each machine. If your virtual environment uses an older Python, create a new one and update any service paths.
2. From the updated checkout, run `python -m pip install -e .` in the environment that runs LAV. Include the same extras you use, for example `python -m pip install -e ".[all]"`. In a multi-machine setup, upgrade agents before the collector.
3. Restart the LAV services you run. Check **Settings → About** or `GET /api/health` for version `0.4.0`.

Existing databases work without a full reparse. For more precise historical timing, see [Reading Day View](#reading-day-view). Earlier Codex token totals can still be inflated. The per-request fix applies to newly parsed usage. See [LAV-99 in the changelog](docs/CHANGELOG.md) for details.

## Quick Start

Claude Code and Codex write their session logs locally. `lav-parse` reads those logs and imports them into the SQLite database that the dashboard uses.

```bash
# Parse interactions from this machine
lav-parse

# Start the server
lav-server
```

Open **http://127.0.0.1:8764**.

New databases are created at `~/.local/share/local-agent-viewer/local_agent_viewer.db`. If that file is absent and your checkout already has `data/local_agent_viewer.db`, LAV uses the existing database.

Run `lav-parse` regularly to import sessions before the source logs expire. Claude Code deletes older local transcripts after 30 days by default, with the window set by `cleanupPeriodDays`. On macOS, the [parser LaunchAgent](#running-as-a-service-macos) runs the import every 15 minutes. [Claude Code retention documentation](https://code.claude.com/docs/en/claude-directory#removed-by-the-retention-sweep)

> **Network access.** A standalone `lav-server` listens on `127.0.0.1` by default. The dashboard and its HTTP API have no authentication. To allow remote access on a trusted LAN or VPN, set `"listen_on_network": true` in the runtime config and set `allowed_clients` to the IP addresses or CIDRs that may connect. [Runtime configuration](#configuration) · [Tailscale setup](#access-over-tailscale)

### CLI Commands

| Command | Description | Requires |
|---------|-------------|----------|
| `lav` | **Unified CLI** — query, search, KB management, sync, pricing | — |
| `lav-parse` | Parse local interactions (Claude Code, Codex, Antigravity, Desktop) | — |
| `lav-parse-antigravity` | Parse only Google Antigravity (`--full` rebuilds its rows) | — |
| `lav-parse-chatgpt` | Parse ChatGPT export | `CHATGPT_EXPORT_PATH` |
| `lav-parse-claude-ai` | Parse Anthropic claude.ai account export | `CLAUDE_AI_EXPORT_PATH` (or `--folder`) |
| `lav-parse-cowork-remote` | Fetch (`--fetch`, via `claude --teleport`) and parse cloud Cowork / Claude Code sessions | `claude` CLI logged in to claude.ai (fetch only) |
| `lav-server` | Start the web server | — |
| `lav-classify` | Classify interactions via gpt-4.1-mini | `OPENAI_API_KEY` |
| `lav-index` | Index interactions into Qdrant | `qdrant-client`, `openai` |
| `lav-mcp` | Start MCP server | `fastmcp` |
| `lav-pricing` | Manage model pricing for cost tracking | — |

### Unified CLI (`lav`)

The `lav` command provides direct access to queries, KB management, sync, and pricing — no server or MCP required.

```bash
# Search interactions (SQLite FTS5)
lav search "newsletter pipeline"
lav search "newsletter" --project miniMe --limit 5 --start 2026-03-01
lav search --since 7d --origin interactive,relayed --format brief   # sessions active last week, people only
lav origins --since 30d --format brief    # interactive / relayed / automated / harness / unknown

# Show full transcript
lav show <session_id>

# Semantic search (Qdrant KB)
lav kb search "how does the blog publisher work"
lav kb search "debugging MCP" --classification development
lav kb search "pricing call" --since 2026-11-20 --until 2026-11-30   # only sessions active in the period

# KB management
lav kb status <session_id>
lav kb index <session_id> --tags "blog,newsletter"
lav kb remove <session_id>
lav kb tags <session_id> --set "new,tags"

# Day View — daily Gantt + honest worktime metrics
lav day 2026-05-12
lav day 2026-05-12 --project miniMe --format brief
lav day 2026-12-18 --analysis activity --tz Europe/Rome

# Sync & pricing
lav sync
lav sync --scope project --project miniMe --full
lav pricing list
lav pricing add --model gpt-5.4 --input 2.0 --output 8.0 --from-date 2026-04-01

# Collector: compare with the agents and copy what the sync missed
lav reconcile --days 7
lav reconcile --days 30 --dry-run   # compare only; or --since 2026-08-01

# Backfill tool outcomes (status / error / duration) on historical tool rows
lav backfill tool-outcomes

# Rebuild Codex titles (see "Codex titles" below)
lav backfill codex-titles
lav backfill codex-titles --state-db /tmp/agent_state_5.sqlite   # another node's titles
lav backfill titles                                  # titles still made of injected wrappers (each node)
lav backfill origin --dump-map /tmp/origin.json      # where sessions were started from; --map on the collector
lav backfill codex-roles --dump-map /tmp/roles.json  # Codex developer messages stored as user; --map on the collector
```

**Output formats**: JSON (default, for piping/scripting), `--format table` (human-readable), `--format brief` (one line per result).

**Auth**: write operations (`sync`, `kb index/remove/tags`, `pricing add`) require `LAV_API_KEY` env var. Read operations are open by default, or gated by `LAV_READ_API_KEY` if set.

### Parser options

```bash
lav-parse                        # incremental (default, fast) — includes Codex by default
lav-parse --project myProject    # parse one project only
lav-parse --full                 # force full reparse
lav-parse --exclude-codex        # skip Codex CLI sessions
lav-parse --exclude-antigravity  # skip Google Antigravity conversations
lav-parse --since 2026-06-01     # bounded re-read: widen the window, insert only

lav-parse-chatgpt               # parse ChatGPT export
lav-parse-chatgpt --file /path/to/export  # read numbered JSON files in order
lav-parse-chatgpt --full        # full reparse
```

**Codex titles.** Codex injects its context (permissions, skills, app-context) as messages
marked `role: "user"`, indistinguishable from a real one, so the "first user message" heuristic
titled 90% of Codex interactions with a wrapper like `<permissions instructions>`. The real
title is not in the rollout files at all — it lives in Codex's own state database,
`~/.codex/state_<N>.sqlite`, which is what the Codex app-server's `thread/list` method reads.
The parser now reads it from there (`name`, falling back to the always-present `preview`),
picking the **highest** `state_<N>` generation present; a missing or unreadable database costs
you the nicer title and nothing else.

`lav backfill codex-titles` repairs interactions parsed before this change, with no reparse:
it re-derives `display` from the stored messages and takes `summary` from the state database.

- **Run it on every machine**, like every other backfill.
- **The collector cannot do it alone.** Codex's state database never leaves the machine Codex
  runs on, so the collector can resolve none of the agent's threads. Copy the agent's
  `state_<N>.sqlite` across and point `--state-db` at the copy.
- **Check `injected_titles_after` in the output.** It is the residual — how many rows are still
  titled with an injected block. Anything above a handful means a wrapper is being missed.

**Codex code mode (LAV-109).** Since about 0.167 Codex runs its tools from a small JavaScript
program (`custom_tool_call` named `exec`: `await tools.exec_command({cmd: "…"})`). The parser reads
the calls from two places: the `item_completed` events Codex writes for every call that actually
ran (command, directory, exit code, MCP status and duration, changed files; Codex Desktop, `codex
exec` and the work desktop write them), and, where a turn has none (the VS Code extension), the
program itself. A command held in a variable (`cmds.map(cmd => tools.exec_command({cmd}))`) cannot
be read from the program: the parse output counts those. Codex's own tools (`web.run`,
`view_image`, `collaboration.*`...) land in `mcp_tool_calls` as `kind = 'builtin_host'`,
`spawn_agent`/`followup_task` in `subagent_invocations`. Messages with role `developer` (Codex's
instructions) are stored as type `developer`: they stay in the transcript, collapsed, and out of
titles, counts by role, classification, the entity graph and vector search.

Codex compresses rollouts older than about a week (`.jsonl.zst`). `--since`, `--full` and
`lav backfill codex-roles` read them with the `zstandard` module (`python3 -m pip install -e ".[codex]"`)
or the `zstd` command; without either they are skipped and counted.

**Google Antigravity (LAV-122).** `lav-parse` reads every conversation the app keeps as
`<id>.db`: messages, thinking, tool calls with their outcome, tokens per request, permission
waits and subagents, which appear under the conversation that started them. A conversation is
read again only when its file or its title changes. A step still running is left for the next
run. The project is the folder the conversation was opened in, `antigravity_default` when there
was none. Conversations from before 21 May 2026 are encrypted files (`<id>.pb`): LAV counts
them and leaves them out. LAV opens the app's files read-only and adds nothing to its folder.
Costs are API list prices, so they are an estimate on a Google AI plan, where usage is included
or paid in credits. To read other folders, set `sources.antigravity_dirs` in
`.claude/settings.local.json`.

**`--since <ISO>` — bounded re-read.** An incremental parse only reads what arrived after the
stored watermark. `--since` temporarily lowers that watermark so the parser re-reads a window
of history you already have on disk — the way to pick up rows a *new* parser feature would have
recorded but an older one did not (for example the shell commands recovered by the
`bash_commands` change, see *Database Schema*). Accepts `2026-06-01` or `2026-06-01T00:00:00Z`.

- **Additive**: it only inserts. Nothing is deleted, no row is rewritten, and every insert is
  duplicate-guarded, so re-running the same window is a no-op.
- **Never lowers a stored watermark**: the widened window is used for *reading* only; the
  watermark written back at the end is the usual high-water mark, and a `--since` newer than
  the stored value is ignored rather than narrowing the window. Interrupting a `--since` run
  cannot make a normal parse skip anything.
- **Mutually exclusive with `--full`**, which is the destructive full reparse and already
  ignores the watermark. `--project` composes normally.
- **Run it on every machine.** Recovered rows keep their original (old) timestamps, which sit
  behind the collector's pull cursor, so they do not travel over sync — same reason
  `lav backfill tool-outcomes` is run per node.

## Data Pipeline

Three layers turn raw agent logs into a searchable, classified knowledge base:

```
JSONL / JSON logs
    │
    ▼
┌─────────────────────────────────────────────────┐
│  1. PARSE → SQLite                              │
│  Raw interactions: sessions, messages, tokens,  │
│  file ops, tool calls, costs, models            │
│  ─ lav-parse / lav-parse-chatgpt                │
└─────────────────┬───────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────┐
│  2. CLASSIFY → interaction_metadata (optional)  │
│  AI classification via gpt-4.1-mini:            │
│  summary, topics, people, clients, sensitivity, │
│  process type, tags                             │
│  ─ lav-classify (or auto after sync)            │
└─────────────────┬───────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────┐
│  3. INDEX → Qdrant vector DB (optional)         │
│  Semantic embeddings for meaning-based search.  │
│  Reuses SQL metadata when available (no extra   │
│  LLM call). Enables KB search in dashboard.     │
│  ─ lav-index                                    │
└─────────────────────────────────────────────────┘
```

Each layer is independent — the core works with just layer 1. Classification adds structured metadata. Qdrant adds semantic search on top.

## Features

### Analytics Dashboard
- **Overview** — sessions, messages, tokens, costs across time
- **Tokens** — input/output/cache breakdown by model and day
- **Files** — most-modified files, operations heatmap
- **Tools** — tool call frequency and distribution
- **Timeline** — activity patterns and session duration
- **Users** — per-user drill-down with 7 views
- **Knowledge Base** — semantic search across interactions
- **Cost Intelligence** — work patterns, task-type costs, efficiency metrics
- **Time Intelligence** — compare periods, explore daily trends, and see how a few long turns affect time totals. Inspect switching at different concurrency levels and separate the cost of parent and child work.
- **Day View** — explore one local day of human inputs, agent turns, background work and session switches. Select a marker or interval to see the evidence and open its transcript. Drag across either chart to zoom both.

### Reading Time Intelligence

Choose a period and filters at the top of the dashboard. Bounded date ranges compare against the immediately preceding range of the same length in local calendar days. All-time and open-ended ranges omit the comparison. A day still in progress can change. Select a day in the trend to open the corresponding Day View, then return to the same period.

![Time Intelligence with sample data, showing a period comparison, daily trend and duration statistics](docs/screenshots/time-intelligence.png)

In this synthetic example, half the turns took at most **6 minutes** of agent work (the median, **P50**). At least nine in ten took **48 minutes** or less (**P90**). The longest 10% accounted for **47.4% of all work**. A few long turns can dominate the total even when the typical turn is short.

Switch the distribution between the share of observations and the share of total duration. Try **Recorded only** and **Exclude durations over 24 hours** to see how sensitive the distribution is to estimates and outliers. These controls leave the period totals intact.

For **autonomy per input**, divide eligible work by eligible inputs across the period. For **parallelism**, divide agent work by elapsed agent wall-clock time. Both ratios use totals. Time spent at each concurrency level provides the denominator for switches per hour. The results describe logged behavior. They cannot establish productivity, attention or human idle time.

**Reading the cost table.** LAV estimates API costs from token usage in the selected period using the existing model price list (`lav pricing list`), the rate in effect at the time of each call and applicable cache and long-context rates. Your actual bill can differ.

| Column | What it includes |
|---|---|
| Parent (USD) | The main sessions' own model calls, including sessions that ran without subagents. |
| Children (USD) | Calls made by their subagents at any depth, attributed to the main session's project. Ambiguous ownership appears under **Shared descendants**. |
| Total (USD) | The sum of both columns. Each usage record counts once. |
| Priced calls | Calls with a matching price out of all recorded calls. For example, 8 of 10 means the total covers eight calls. An unavailable price differs from a known zero cost. |

Known limitations include repeated history in forks (LAV-117), incomplete lifecycle records and possible automation in old user-role messages. Check sample sizes and timing coverage when comparing periods. [Measurement rules and acceptance cases](docs/TIME_INTELLIGENCE.md)

### Reading Day View

![Day View with sample data, showing the local day's work, overlapping sessions and explicit waits](docs/screenshots/day-view.png)

Opening **18 December** from the example above explains the tallest bar. Independent groups did **15 h 10 min** of work in **9 h 11 min** of agent wall-clock time, averaging **1.65 active groups** while any group was executing.

The strip below **Concurrency** covers the full local day and follows the selected filters. **Agent Waiting for User** counts the time when at least one parent agent was explicitly waiting for input. Two simultaneous waits of ten minutes count as ten minutes and two **Wait episodes**. **Work during waits** shows how much of that time included execution, even by a child. **Parallel execution** measures how long two or more independent groups worked at once.

**Privacy** next to **Show subagents** replaces activity and subagent titles with numbered labels throughout Day View. It starts on and remembers your preference in this browser. Project names remain visible. Opening a conversation in Interactions shows the original transcript.

Hover, focus or tap the **ⓘ** beside a metric or a timeline legend label for its definition. Press Escape or tap elsewhere to close the explanation.

Select a segment to see its duration separately from the whole turn. **Time to reply** includes waits before the agent answered. **Group elapsed time** runs through the last associated child. **Agent work** counts execution with known waits removed and overlapping children counted once. **Wait for input** shows the parent's logged waits. A child can run during a wait. The ⓘ beside each detail explains its scope. Estimated work can still include unrecorded delays.

Hover over a project or activity name, then select **↗** to open the filtered Interactions list or the conversation in a new tab. Only the arrow opens a tab. It also appears on keyboard focus and stays visible on touch devices. The separate **▸** expands subagents without leaving Day View.

Two independent groups running together for ten minutes contribute **10 minutes of Agent wall-clock** and **20 minutes of Agent work**. **Autonomy per input** divides the full work of measurable human-initiated turns started that day by their eligible inputs. Its tooltip shows both figures. Scheduled jobs count toward daily work only, and turns continuing after midnight contribute their full duration to the starting day's autonomy average.

**Activity** keeps a faint, continuous project bar behind the execution intervals. Yellow **User Response Time** runs from a terminal response to your next request in that conversation. A child can keep working during this time. Orange **Agent Waiting for User** marks explicit waits for a decision or answer. Expand a row or choose **Show subagents** to see individual workers. **End-to-end (classic)** shows continuous spans and the original statistics.

**Long pauses** sets a visual threshold of 5, 15, 30 or 60 minutes. The browser remembers the setting. The default of 15 minutes is a display choice. A dashed gray line marks a return at or beyond the threshold, even if a different session received input in the meantime. Below the threshold, pale yellow indicates another input from the same person elsewhere during the displayed day. Select a line for its full duration and the number of intervening inputs. **Off** restores uniform yellow for eligible returns. Changing the threshold leaves your metrics unchanged.

**Waiting** distinguishes execution intervals that contain an input from the same user in another session. Hollow markers show activity outside the selected project, host or source. Select one to widen those filters. A gap in LAV can include work elsewhere, reading, or time away. **Parallelism** shows how many independent agent groups were executing together. A parent and its overlapping children count as one group.

**Coverage and definitions** explains recorded, estimated and unresolved turns. Stripes identify estimates. Unresolved durations stay out of the averages. A local day can last 23 or 25 hours. The dashboard uses the browser time zone. The CLI and API default to UTC.

Existing transcripts work immediately. The next parser run creates the lifecycle table. To recover stronger evidence from retained logs, use `lav-parse --since YYYY-MM-DD` on each source node and reconcile the same period on the collector. See the [timing model](docs/DATA_MODEL.md#8-day-view-timing-lav-116) for limitations.

### 4D Filtering
Every query supports four independent dimensions:

| Dimension | What it filters |
|-----------|----------------|
| **Project** | Which codebase |
| **User** | Which person |
| **Host** | Which machine |
| **Source** | Which agent (claude_code, codex_cli, antigravity, cowork_desktop, cowork_remote, chatgpt, claude_ai) |

### Date ranges

Dashboard, Interactions and Tags share one date menu. Choose **Today**, **Last 7 days**, **Last 30 days**, **Last 90 days**, **This month**, **All time** or **Custom range**. Presets include today and use local calendar dates. For custom dates choose **Apply**. The initial ranges are seven days on Dashboard, thirty days on Interactions and all time on Tags. Day View has its own single-day control.

### Filtering and sorting Interactions

- Select a project name beside its colored dot to filter the list. **Columns** lets you hide individual fields. Your browser remembers the selection and any column widths you resize.
- **Sens** shows **P** (Public), **I** (Internal), **C** (Confidential) or **R** (Restricted). A dash means no rating is available. Hover, focus or tap an initial to see the full label. Press Escape or tap elsewhere to dismiss it. The transcript's classification panel keeps the full label.
- **Cost** opens a two-handle USD slider. Drag either handle or type exact amounts and choose **Apply**. Both limits include the displayed cents. Leave the maximum empty for no upper limit. **Any cost** removes only this filter.
- Select any column heading to sort the full result set. Select it again to reverse the order. On narrow screens use **Sort by**. **Clear** restores newest first and clears the cost and search filters.
- In **Search**, `workshop -codex` finds conversations with “workshop” and excludes those containing the word “codex” in any indexed message. Use `-codex` alone, combine exclusions like `-codex -chatgpt`, or exclude a phrase with `-"weekly report"`. To filter by the application that produced the session, use **Source**.
- **Grouped** includes nested subagents in the displayed cost and token totals. A matching message anywhere in the group can include or exclude the whole row. **Flat** filters each session separately. Limits, ordering and total counts apply before pagination.

### Interaction details

Select the bold summary in the blue panel above **Transcript** and **Cost** to expand the classification, tags and search-index snapshot. Press Enter or Space when the summary has focus. The panel starts collapsed to one line. The browser remembers its state across interactions, reloads and switches between the dock and the popup. **Compact** controls the transcript separately.

The transcript shows your requests on the right, in grey. The agents' work runs on a thin line below each request. A grey dot marks a progress note. A group such as **4 commands** or **2 tool calls** collects consecutive operations, and its dot turns green when every call in it has a recorded result; that does not mean the calls succeeded. Tool errors appear as their own entries, even while the group around them is closed. Select a group, or press Enter or Space, to list its calls, results and technical details, then open any of them to read the original data. The final answer follows the line, without a dot. **Compact** shortens requests, notes and answers to one line.

Your requests and the assistant's text are shown as Markdown. Commands and tool results stay literal. Only http and https links open, in a new tab. Images are never loaded and raw HTML is shown as text. Long sessions render 200 messages at a time: **Show more messages** adds the next block. A link with `message_id`, for example from Day View, loads what is needed and opens the group that holds the message.

Token counts use k for thousands, m for millions and M for billions, for example 12k, 1,27m and 2,35M, with your browser's decimal separator. Hover over a count for the exact number. A dash means the count is not available. Sorting and filters always use exact values.

### Tags & Classification

Open `/tags.html` to explore existing SQL classifications. Start with **All time** or choose a preset or custom date range. Project, user, host, source, origin, session scope and message search filter the whole page. Use **Apply** after entering a full-text query. **Clear** restores the all-time view.

- **Started in range** uses the Dashboard session-start filter (UTC). **Active in range** includes sessions with messages during the selected local calendar days. Sessions without messages use their start date.
- **Include subagents** counts each session and project pair separately. **Top-level only** excludes sessions with a parent. Coverage is the share of selected sessions with SQL metadata. The charts and labels describe those classified sessions.
- **Find labels** looks across every page of topics, clients, people and processes. It leaves coverage and charts unchanged. Each distinct trimmed label counts once per session and project pair. Process names are the classifier's exact strings. Similar spellings remain separate.
- **Top N** sets the page size from 10 to 250, initially 25. Each category shows its full distinct count and has independent paging and a page number box. Select any label to see matching sessions, then open a session in Interactions.
- **Privacy** starts on and replaces Clients and People names with numbered aliases in the tag lists and session dialog headings. Aliases stay consistent across filters and pages until reload. The browser remembers the switch setting for this site. This is a display preference. API data, search text, other categories and the original transcripts remain unchanged.

### Search
- **Full-text search** via SQLite FTS5 — fast, no external dependencies
- **Semantic search** via Qdrant vector DB (optional, layer 3)
- **Classification filters** — search by topic, sensitivity, process type (layer 2)

### AI Classification (optional)

```bash
# Requires OPENAI_API_KEY in .env
lav-classify              # classify unclassified interactions
lav-classify --full       # reclassify everything
lav-classify --dry-run    # preview
```

Also runs automatically after each sync when `OPENAI_API_KEY` is set.

**Configuration** — all optional, set in `.env`:

| Variable | Default | Description |
|----------|---------|-------------|
| `LAV_CLASSIFY_MODEL` | `gpt-4.1-mini` | Model name (any OpenAI-compatible model) |
| `LAV_CLASSIFY_BASE_URL` | *(OpenAI default)* | API endpoint — e.g. `http://localhost:11434/v1` for Ollama |
| `LAV_CLASSIFY_SYSTEM_PROMPT` | *(built-in)* | Custom system prompt: inline text or path to a `.txt` file |
| `LAV_CLASSIFY_MAX_CHARS` | `12000` | Max chars of interaction text sent to the model |
| `LAV_CLASSIFY_LANGUAGE` | `en` | Language for summary/abstract/process fields (enum fields stay English) |

The `--model` CLI flag overrides `LAV_CLASSIFY_MODEL` for a single run.

> **Note on small models:** The built-in prompt is optimized for small local models (phi4-mini, etc.). Avoid uppercase/NOT-heavy custom prompts — some small models enter degenerate repetition loops. See `tests/evals/` for model comparison reports.

### MCP Server
Expose your analytics to AI tools via the [Model Context Protocol](https://modelcontextprotocol.io). This lets Claude Code, Claude Desktop, or any MCP-compatible client query your interaction history, search the knowledge base, and trigger syncs — all through natural language.

```bash
python3 -m pip install -e ".[mcp]"
lav-mcp
```

**Available tools:**

| Tool | Auth | Description |
|------|------|-------------|
| `get_interactions` | `LAV_READ_API_KEY` | List/search interactions (FTS, filters by project/user/date) |
| `get_interaction_details` | `LAV_READ_API_KEY` | Full transcript by session ID |
| `semantic_search` | `LAV_READ_API_KEY` | Qdrant vector search with classification/tag/project filters |
| `kb_status` | `LAV_READ_API_KEY` | Check if an interaction is indexed |
| `sync` | `LAV_API_KEY` | Trigger data re-parse (all, by project, or by source) |
| `kb_index` | `LAV_API_KEY` | Index an interaction into Qdrant (auto-tag or pre-metadata) |
| `kb_remove` | `LAV_API_KEY` | Remove an interaction from Qdrant |
| `kb_update_tags` | `LAV_API_KEY` | Update tags without re-embedding |
| `manage_pricing` | `LAV_READ_API_KEY` / `LAV_API_KEY` | List, add, or lookup model pricing |

**Claude Code configuration** (`~/.claude/claude_code_config.json`):
```json
{
  "mcpServers": {
    "local-agent-viewer": {
      "command": "lav-mcp",
      "env": {
        "LAV_API_KEY": "your-write-api-key",
        "LAV_READ_API_KEY": "your-read-api-key"
      }
    }
  }
}
```

Write tools require `LAV_API_KEY`; with it unset they are disabled. Read tools require `LAV_READ_API_KEY` if set on the server (the write key works too); with it unset, read access is open. Over stdio the key travels in the `api_key` tool argument, a legacy path that hands the key to the model: for anything beyond a local, open setup prefer the HTTP transport below, where the key travels in a header.

#### Remote MCP server (HTTP transport)

By default `lav-mcp` runs in **stdio** mode (in-process, local clients only). To consume the same tools from a different machine, typically the collector's full database from an agent machine, switch to the **streamable-http** transport:

```bash
LAV_MCP_TRANSPORT=streamable-http LAV_MCP_HOST=0.0.0.0 LAV_MCP_PORT=8768 lav-mcp
# Default: http://127.0.0.1:8765/mcp (loopback only).
```

| Env var | Default | Purpose |
|---------|---------|---------|
| `LAV_MCP_TRANSPORT` | `stdio` | Set to `streamable-http` to enable the HTTP server |
| `LAV_MCP_HOST` | `127.0.0.1` | Bind address (use `0.0.0.0` for LAN/VPN, with `allowed_clients`) |
| `LAV_MCP_PORT` | `8765` | HTTP port |

**Access** is controlled in two layers, both optional:
- **Network**: the `allowed_clients` list in `config.json`, the same one `lav-server` uses (empty = open, loopback always allowed). Others get `403`.
- **Key**: the client sends `Authorization: Bearer <key>`. With `LAV_READ_API_KEY` set, a request without a valid key (read or write) gets `401`; write tools additionally need `LAV_API_KEY`. The `api_key` tool argument still works, for backward compatibility only.

**Client config** (Claude Code):

```bash
claude mcp add --scope user --transport http local-agent-viewer \
  http://<host>:8768/mcp --header 'Authorization: Bearer ${LAV_READ_API_KEY}'
```

The single quotes keep `${LAV_READ_API_KEY}` literal: Claude Code expands it from its environment at connect time, so the key never lands in the config file.

**Security**: the transport is plain HTTP (no TLS). Keep the port behind Tailscale or a trusted LAN, and when binding beyond loopback set `allowed_clients`, `LAV_READ_API_KEY`, or both.

For LaunchAgent / systemd templates and installation, see [utils/services/README.md](utils/services/README.md). Full reference: [docs/remote-mcp-server.md](docs/remote-mcp-server.md).

## Multi-Machine Setup

<details>
<summary><strong>Expand for distributed architecture details</strong></summary>

### Architecture

LocalAgentViewer supports a distributed agent/collector model. Each machine parses its own interactions locally. A central collector pulls from all agents into one unified database.

```
                  GET /api/export
┌──────────────┐◄──────────────────┌──────────────┐
│  Collector    │   (pull sessions) │  Agent       │
│  role: both   │                   │  role: agent │
│               │                   │              │
│  Dashboard    │                   │  Parse local │
│  Unified DB   │                   │  Local DB    │
│  All APIs     │                   │  Thin API    │
└──────────────┘                   └──────────────┘
```

### Roles

| Role | Function |
|------|----------|
| **agent** | Parses local interactions and exposes `/api/export` |
| **both** (default) | Parses locally, pulls from agents, and serves the dashboard |

### Configuration

Each machine has its own config at `~/.local/share/local-agent-viewer/config.json`.

Set `listen_on_network` to `true` for `0.0.0.0` or `false` for `127.0.0.1`. The default port is `8764`. Legacy configs without the setting keep network access in `agent` mode and in `both` mode with a nonempty `agents` list. Set `allowed_clients` to trusted peer IPs or CIDRs before allowing network access. An empty list permits any client that can reach the listener.

**Collector** (the machine with the dashboard) — see [`config.collector.example.json`](config.collector.example.json):
```json
{
  "role": "both",
  "port": 8764,
  "listen_on_network": true,
  "allowed_clients": ["192.0.2.10"],
  "agents": [
    {
      "name": "laptop",
      "url": "http://laptop.local:8764",
      "fallback_url": "http://10.0.0.5:8764",
      "timeout_seconds": 10
    }
  ]
}
```

**Agent** (each remote machine) — see [`config.agent.example.json`](config.agent.example.json):
```json
{
  "role": "agent",
  "port": 8764,
  "listen_on_network": true,
  "allowed_clients": ["192.0.2.20"],
  "collector_url": "http://collector.local:8764",
  "collector_url_fallback": "http://192.0.2.1:8764"
}
```

`collector_url_fallback` (optional) is tried when `collector_url` cannot be reached — e.g. an mDNS `.local` name while the agent is off the LAN and only on a VPN.

### Access over Tailscale

**Dashboard on a standalone host.** Keep LAV on loopback with `"listen_on_network": false` and run Tailscale Serve on the LAV host.

```bash
tailscale serve --bg http://127.0.0.1:8764
```

Open the HTTPS URL printed by Serve. Enable HTTPS in your tailnet if prompted. Serve reaches LAV from loopback, so use the tailnet policy to allow the intended users or devices to reach TCP `443` on that host. Review existing grants as their permissions are additive. [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) · [Tailscale grants](https://tailscale.com/docs/features/access-control/grants/grants-explained)

**Direct agent/collector sync.** Set `"listen_on_network": true` on the participating hosts. On the collector, add each agent's Tailscale IPv4 address to `allowed_clients`. On each agent, add the collector's address. Get the addresses with `tailscale ip -4` and use them or MagicDNS names in `collector_url` and `agents[].url`. Tailnet rules must allow TCP `8764` from agent to collector for notifications and from collector to agent for pulls. [Tailscale CLI](https://tailscale.com/docs/reference/tailscale-cli#ip) · [MagicDNS](https://tailscale.com/docs/features/magicdns)

### Data flow

```
Agent machine (every 15 min via LaunchAgent)
  → lav-parse parses local ~/.claude/projects
  → notify_collector() → POST http://collector:8764/api/sync
  → Collector pulls from agent via GET /api/export
  → Canonical DB updated
```

Pull is **on-demand** (triggered by the agent after each parse), not periodic polling.

The pull keeps the collector fresh during the day but can miss rows, because it follows a time cursor. `lav reconcile`, on the collector, compares per-session row counts with each agent and copies the sessions that differ: it is deterministic and safe to repeat. Schedule it with the `lav-reconcile` LaunchAgent (see [utils/services/README.md](utils/services/README.md)). The collector is complete up to the reconcile window (7 days every day, 30 days every week), not sooner.

### Setup

**On the agent:**
```bash
mkdir -p ~/.local/share/local-agent-viewer
cp config.agent.example.json ~/.local/share/local-agent-viewer/config.json
# Edit collector_url and allowed_clients for your collector machine

lav-parse
lav-server  # or install as a service (see below)
curl http://localhost:8764/api/health
```

**On the collector:**
```bash
mkdir -p ~/.local/share/local-agent-viewer
cp config.collector.example.json ~/.local/share/local-agent-viewer/config.json
# Edit agents and allowed_clients for your remote machines

lav-parse
lav-server
curl -X POST http://localhost:8764/api/sync -H "Content-Type: application/json" -d '{"scope":"all"}'
```

### What lives where

| What | Path | Synced? |
|------|------|---------|
| Code | `local-agent-viewer/` | Yes (git) |
| Runtime config | `~/.local/share/local-agent-viewer/config.json` | No (per-machine) |
| Database | `~/.local/share/local-agent-viewer/local_agent_viewer.db` or an existing checkout DB | No (per-machine) |
| Qdrant data | `~/.local/share/local-agent-viewer/qdrant_data/` | No (per-machine) |

</details>

## Running as a Service (macOS)

<details>
<summary><strong>Expand for LaunchAgent setup</strong></summary>

Install LAV first, then run the installer from the checkout with the LAV environment active. You can also pass `LAV_VENV=/path/to/venv` to select an environment explicitly. The installer records absolute executable and checkout paths in the LaunchAgents.

```bash
bash utils/services/install.sh

# Stop any manually started lav-server before activating the LaunchAgents.
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.aimax.lav-server.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.aimax.lav-parser.plist"

# Verify
launchctl list | grep com.aimax.lav
curl http://127.0.0.1:8764/api/health
```

The server starts at login and restarts if it exits. The parser runs incrementally at login and every 15 minutes, including Cowork logs where available.

Restart the server after changing the code or runtime config.
```bash
launchctl kickstart -k "gui/$(id -u)/com.aimax.lav-server"
```

If the checkout or Python environment moves, run the installer again. Unload the existing jobs with `launchctl bootout "gui/$(id -u)/com.aimax.lav-server"` and the corresponding command for `com.aimax.lav-parser`, then repeat the `bootstrap` commands above.

In `~/.local/logs/`, see `lav-server.log`, `lav-server-err.log`, `lav-parser.log`, and `lav-parser-err.log`.

The installer also provides the optional MCP LaunchAgent. See the [service templates](utils/services/README.md) for its setup.

</details>

## API Reference

<details>
<summary><strong>Expand for full API documentation</strong></summary>

### Universal endpoints (all roles)

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/health` | GET | Status, hostname, role, uptime |
| `/api/info` | GET | Sources, session count, DB size |
| `/api/export?since=T&limit=N` | GET | Telemetry package for collector pull |
| `/api/manifest?since=T&until=T` | GET | Per-session row counts and newest timestamp per table, for `lav reconcile` |
| `/api/export/sessions?keys=[[id,project],...]` | GET | The same package as `/api/export` for these sessions, whole |

### Dashboard endpoints (role: both)

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/data` | GET | Full analytics with 4D filters |
| `/api/day?date=2026-12-18` | GET | Daily UTC session spans and legacy worktime statistics |
| `/api/day?date=2026-12-18&analysis=activity&tz=Europe/Rome` | GET | Local day with turn segments, intervention markers, coverage, metrics and concurrency |
| `/api/time-intelligence?start=2026-12-01&end=2026-12-18&tz=Europe/Rome` | GET | Time Intelligence period totals, comparison, distributions, daily trend, switches and priced cost coverage |
| `/api/projects` | GET | Project list with stats |
| `/api/users` | GET | User list with stats |
| `/api/user/{username}` | GET | User detail |
| `/api/hosts` | GET | Host list |
| `/api/interactions` | GET | Interaction list (paginated) |
| `/api/interaction/{id}` | GET | Full interaction transcript |
| `/api/search?q=term` | GET | Full-text search |
| `/api/sync` | POST | Trigger sync |
| `/api/sync/status` | GET | Sync progress |
| `/api/classifications/stats` | GET | Classification aggregations |
| `/api/classifications/tagcloud` | GET | Legacy top 100 topics, people, clients and processes |
| `/api/classifications/explore` | POST | Read-only Tags snapshot or sessions for an exact label |
| `/api/interaction/{id}/metadata` | GET | Classification metadata |
| `/api/kb/*` | GET/POST | Qdrant knowledge base |

### Query filters

Dashboard GET filters use query parameters.

```
?project=myProject&user=john&host=laptop&client=claude_code&start=2026-01-01&end=2026-03-01
```

The Interactions list accepts `cost_min` and `cost_max` in USD, `direction=asc|desc` and a `sort` key of `timestamp`, `summary`, `project`, `user`, `host`, `source`, `class`, `sens`, `tokens`, `cost`, `messages` or `session`. Use `cost_bounds=1` for the maximum matching cost before cost filtering. The `search` parameter supports the exclusions described above.

The Tags explorer takes JSON to keep label names and search terms out of request URLs. All fields are optional. Use numeric `project_id`, `user_id`, `host_id`, and string `client`, `origin`, `start`, `end`, `period` (started or active), `scope` (all or roots), `search` (FTS5 messages) and `label_search` (case-insensitive substring). For example:

```json
{"scope":"roots","period":"active","start":"2026-03-01","size":50,"pages":{"topics":2}}
```

Set `field` to `topics`, `clients`, `people` or `processes` and supply the exact `label` for a session list using the same scope filters. Use `pages.sessions` to advance. Page numbers start at 1.

</details>

## Database Schema

<details>
<summary><strong>Expand for schema details</strong></summary>

Single SQLite database with composite primary keys and 4 independent filter dimensions:

| Table | Key | Contents |
|-------|-----|----------|
| `interactions` | `(session_id, project_id)` | Sessions with timestamps, cost, model |
| `messages` | `(session_id, project_id, uuid)` | Individual messages |
| `session_events` | `(session_id, project_id, event_key)` | Turn boundaries, replies, inputs and wait signals used by both timing views |
| `token_usage` | `(timestamp, session_id, project_id)` | Per-request token counts |
| `file_operations` | `(timestamp, session_id, project_id, tool, file_path)` | File reads/writes |
| `bash_commands` | | Shell commands — all of them, plus the derived `cmd_name` (see note below) |
| `search_operations` | | Grep/glob operations |
| `skill_invocations` | | Skill usage |
| `subagent_invocations` | | Sub-agent calls |
| `mcp_tool_calls` | | MCP tool invocations |
| `interaction_metadata` | | AI classification results |
| `parse_state` | `(key, project_id, source, host_id)` | Incremental parse cursors |

Reference tables: `projects`, `users`, `hosts`, `session_sources`.

**Tool outcomes**: the six tool tables (`file_operations`, `bash_commands`, `search_operations`, `skill_invocations`, `subagent_invocations`, `mcp_tool_calls`) also carry `tool_call_id`, `is_error` and `duration_ms`, plus `error_text` (`bash_commands`, `mcp_tool_calls`) and `exit_code` (`bash_commands`). `is_error` is `NULL` when no tool result was ever seen — that is *unknown*, not success, so error rates are computed over the measured rows only. Historical rows are filled in by `lav backfill tool-outcomes`, which works on the local database and must be run on every machine.

**`bash_commands` records every shell command.** Until LAV-80 a Bash call was stored only when its first word was one of the 24 in the `FILE_COMMANDS` whitelist, which kept **24.8%** of calls (15,872 of 63,982) and dropped the rest — `cd`, `grep`, `git`, `python3`, `ssh`, `curl`, and every compound command starting `cd … && …`. That gate is gone: the table now takes any non-empty command, **+47,316 rows (3.05×)** on a real database. The measured Bash error rate moves from the **4.99%** that was visible under the whitelist to the true **5.79%**, and per-program rates that could not be computed at all before now can be: `sshpass` 24.1%, `python` 16.6%, `node` 15.4%, `npx` 14.2%, `gh` 13.9%, `ssh` 10.8% — against `grep` 1.7%, `sed` 1.7%, `wc` 1.2%. `file_operations` is unchanged: it is still fed only by the file-related commands, byte for byte.

Two things to know before quoting a number from this table:

- **Removing the gate only affects newly parsed content.** Historical calls appear once you re-read the window that contains them with `lav-parse --since <ISO>` — on **every** machine, since recovered rows carry their original timestamps and do not travel over sync.
- **`cmd_name`** is the program the command actually runs, derived in Python and indexed: `cd /tmp && grep -r x .` → `grep`, `sudo -u root systemctl …` → `systemctl`, `FOO=1 python3 x.py` → `python3`. It is the column to group by; the raw first word is not (it is `cd` 17k times). Measured over 63,982 real commands: 303 distinct values, **99.86% usable**, `cd` = 0. `''` means "derived, undecidable" and is part of the 0.14% residual.

> **⚠ `is_error` coverage cap on `bash_commands`.** After a **full** `lav backfill tool-outcomes`, **26.1%** of `claude_code` `bash_commands` rows still have `is_error IS NULL`: 14,795 of them have no `tool_use` block in `messages` at all — append-only rows written by an earlier parser era, whose source blocks were never stored. Nothing can recover them; they are a permanent hole in the denominator, not an error. It is **symmetric between agent and collector** — both sides derive outcomes from the same `messages` content — so this is a coverage cap, **not** agent/collector drift. Separately, the scheduled outcome self-heal runs on a **bounded lookback window** (`LAV_BACKFILL_LOOKBACK_HOURS`, default 72h): a collector outage longer than the window leaves those rows NULL permanently until someone runs the backfill once without `--since`.

Anti-duplicate on pull: `INSERT OR IGNORE` on composite PKs ensures idempotent ingestion across machines.

</details>

## Project Structure

```
local-agent-viewer/
├── lav/                           # Main package
│   ├── __init__.py
│   ├── cli.py                     # Unified CLI (lav command)
│   ├── config.py                  # Paths, ports, runtime config
│   ├── queries.py                 # SQL queries with 4D filters
│   ├── session_events.py          # Transcript lifecycle events
│   ├── time_intelligence.py       # Shared timing model and Day View
│   ├── period_analysis.py         # Time Intelligence comparisons and distributions
│   ├── pricing.py                 # Model pricing management + lav-pricing CLI
│   ├── server.py                  # HTTP server with role-based gating
│   ├── mcp_server.py              # FastMCP server for AI tool integration
│   ├── parsers/
│   │   ├── jsonl.py               # JSONL parser (Claude Code, Codex, Desktop)
│   │   ├── chatgpt.py             # ChatGPT export parser
│   │   ├── claude_ai.py           # claude.ai account export parser
│   │   ├── antigravity.py         # Google Antigravity conversations (SQLite + protobuf)
│   │   └── cowork_remote.py       # Cloud sessions via claude --teleport
│   ├── classifiers/
│   │   ├── openai_classifier.py   # OpenAI Structured Outputs classifier
│   │   └── sql_classifier.py      # Batch CLI classifier (gpt-4.1-mini)
│   ├── qdrant/
│   │   ├── store.py               # Qdrant vector store client
│   │   ├── indexer.py              # Interaction indexer
│   │   └── kb_indexer.py           # CLI indexer (reuses SQL metadata)
│   └── static/                    # Frontend
│       ├── dashboard.html         # Analytics dashboard (Chart.js)
│       ├── format.js              # Token scale shared by every page
│       ├── markdown.js            # Safe Markdown for requests and answers
│       ├── vendor/marked.min.js   # Markdown lexer (MIT, served locally)
│       ├── day-view.js            # Daily timeline and concurrency
│       ├── time-intelligence.js   # Period analysis and navigation to Day View
│       ├── interactions.html      # Interaction browser
│       └── tags.html              # Tag cloud + stats
├── scripts/
│   └── migrate.py                 # Migration from claude-parser
├── tests/
│   └── evals/
│       ├── eval_classify.py       # Classification model eval (multi-model comparison)
│       └── results/               # Eval reports (markdown)
├── config.agent.example.json      # Example config for agent machines
├── config.collector.example.json  # Example config for collector machine
├── pyproject.toml                 # Package config + CLI entry points
├── utils/services/                # LaunchAgent plists + install script
└── docs/
    ├── CHANGELOG.md
    ├── DATA_MODEL.md
    └── TIME_INTELLIGENCE.md
```

## Requirements

- **Python 3.12+** — core functionality uses stdlib only
- **Optional:** `openai` for AI classification
- **Optional:** `qdrant-client` for semantic search
- **Optional:** `fastmcp` for MCP server

## Contributing

Contributions are welcome! Please open an issue first to discuss what you'd like to change.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes (`git commit -am 'Add my feature'`)
4. Push to the branch (`git push origin feature/my-feature`)
5. Open a Pull Request

## License

[MIT](LICENSE) — Max Turazzini
