# Remote MCP server

Reference for running `lav-mcp` over HTTP, so Claude Desktop / Claude Code on a different machine can use the LAV tools of the machine that holds the canonical database.

## Overview

`lav-mcp` ships two transports, selected at process start by an env var:

| Transport | Use when | Where the key travels |
|-----------|----------|------------|
| `stdio` (default) | Local-only client; the client launches the binary as a subprocess | `api_key` tool argument (legacy; there are no headers on stdio) |
| `streamable-http` | Long-running daemon, remote clients | `Authorization: Bearer <key>` HTTP header |

The transport choice does **not** change the tool surface: all 9 tools (`get_interactions`, `get_interaction_details`, `semantic_search`, `kb_status`, `sync`, `kb_index`, `kb_remove`, `kb_update_tags`, `manage_pricing`) work the same over both.

A machine with role `agent` holds only its own sessions and usually no classification or vector index. Point remote clients at the collector (role `both`), not at a local stdio server on an agent.

## Architecture

```
Client (Claude Code / Desktop)
   │  HTTP, Authorization: Bearer <key>
   ▼  http://<host>:<port>/mcp
┌──────────────────────────────┐
│ lav-mcp (FastMCP, streamable)│
│  _HttpGuard                  │  1. peer address in allowed_clients?  else 403
│                              │  2. bearer valid? (when reads need a key) else 401
│  tools                       │  3. read / write level per tool
└──────────────┬───────────────┘
               │ in-process calls
               ▼
  lav.queries  lav.pricing  lav.qdrant.store  lav.server.sync_data
               │
  ~/.local/share/local-agent-viewer/local_agent_viewer.db, Qdrant
```

The MCP tools are thin adapters over the same core modules used by the CLI (`lav`) and the HTTP server (`lav-server`). No business logic is duplicated.

## Configuration

| Env var | Default | Purpose |
|---------|---------|---------|
| `LAV_MCP_TRANSPORT` | `stdio` | `streamable-http` enables the HTTP server. `http` is accepted as alias. |
| `LAV_MCP_HOST` | `127.0.0.1` | Bind address. Use `0.0.0.0` to expose on LAN/VPN, together with `allowed_clients`. |
| `LAV_MCP_PORT` | `8765` | TCP port. Pick a free one: on the reference setup the collector uses `8768`. |
| `LAV_READ_API_KEY` | _(unset)_ | Unset: read tools are open. Set: every read needs this key (or the write key). |
| `LAV_API_KEY` | _(unset)_ | Unset: write tools are disabled. Set: every write needs this key. |

Keys come from the process environment or from `.env` in the repo root (loaded by `lav/__init__.py`; variables already in the environment win). Env vars are read at process start for the startup line, and per request for the checks; restart `lav-mcp` after changing them anyway.

`allowed_clients` is **not** an env var: it is the same list in `~/.local/share/local-agent-viewer/config.json` that `lav-server` uses, parsed by the same function (`config.parse_allowed_clients`).

## Authentication and access

Two independent controls, both optional, both on by configuration:

**1. Network: `allowed_clients`** (HTTP only). The socket peer must match an IP or CIDR in `config.json` or it receives `403 Client address not allowed`. An empty list permits any reachable client. Loopback always passes, and malformed entries are skipped with a warning. For Tailscale, list the IPv4 addresses of the devices that need access and restrict their access in the tailnet policy. [Tailscale access over LAV HTTP](../README.md#access-over-tailscale)

**2. Keys: two levels**, the same two env vars the `lav` CLI reads.

| `LAV_READ_API_KEY` | `LAV_API_KEY` | Read tools | Write tools |
|---|---|---|---|
| unset | unset | open | disabled |
| unset | set | open | write key required |
| set | unset | read key required | disabled |
| set | set | read key or write key | write key required |

The write key also grants read. Write tools are `sync`, `kb_index`, `kb_remove`, `kb_update_tags` and `manage_pricing` with `action="add"`; everything else is read.

**Where the key travels:**

1. **`Authorization: Bearer <key>` header** — the supported way on HTTP. The client sends it on every request, and the model never sees the key.
2. **`api_key` tool argument** — legacy, kept so existing callers do not break, and the only way on stdio. It puts the key in the model's hands and in every transcript LAV itself parses and indexes: new clients must not use it. Every tool still accepts it, optional and last.

When `LAV_READ_API_KEY` is set, the HTTP guard rejects every request without a valid bearer (read key or write key) with `401` and `WWW-Authenticate: Bearer`, before any tool runs. A write tool then still checks for the write key, in the header or in the legacy argument, and returns an error result if it is missing.

When `LAV_READ_API_KEY` is unset, the guard checks only the network; write tools check their key per call.

At startup `lav-mcp` prints one line to stderr with the bind address, the allowlist and the two levels (`read=OPEN|bearer required`, `write=disabled|bearer required`), and a warning when it listens beyond loopback with no allowlist and no read key.

## Deployment

### Manual (foreground)

```bash
LAV_MCP_TRANSPORT=streamable-http LAV_MCP_HOST=0.0.0.0 LAV_MCP_PORT=8768 lav-mcp
```

### macOS (launchd) / Linux (systemd)

Templates ship in [`utils/services/`](../utils/services/):

```bash
bash utils/services/install.sh --mcp-only
# macOS
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.aimax.lav-mcp.plist"
# Linux
systemctl --user daemon-reload
systemctl --user enable --now lav-mcp.service
```

The wrapper (`~/.local/bin/lav-mcp.sh`) defaults to loopback on port 8765. To expose it, set `LAV_MCP_HOST` and `LAV_MCP_PORT` in the LaunchAgent's `EnvironmentVariables` (or the systemd unit's `Environment=`) rather than editing the wrapper.

Logs land in `~/.local/logs/lav-mcp.log` (and `-err.log`, which holds the startup line).

## Client setup

### Claude Code

```bash
claude mcp add --scope user --transport http local-agent-viewer \
  http://<host>:<port>/mcp \
  --header 'Authorization: Bearer ${LAV_READ_API_KEY}'
```

Single quotes keep `${LAV_READ_API_KEY}` literal in `~/.claude.json`: Claude Code expands it from its own environment when it connects, so the key is never written to the config file. The variable must be visible to the process that runs Claude Code: on macOS an app opened from the Dock does not read `~/.zshenv`, so export it to the GUI session too (`launchctl setenv`), otherwise the header goes out empty and the server answers 401.

Use `${LAV_API_KEY}` instead to also get the write tools.

### Claude Desktop

Claude Desktop reaches HTTP servers through `mcp-remote`, which can forward a header:

```json
{
  "mcpServers": {
    "local-agent-viewer": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://<host>:<port>/mcp",
               "--allow-http",
               "--header", "Authorization: Bearer ${LAV_READ_API_KEY}"],
      "env": {"LAV_READ_API_KEY": "<key>"}
    }
  }
}
```

### Verify

```bash
# no token: 401 when LAV_READ_API_KEY is set on the server
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://<host>:<port>/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

The same request with `-H "Authorization: Bearer $LAV_READ_API_KEY"` answers 200. In Claude Code, `/mcp` lists the server as connected with its 9 tools.

## Security

- **No TLS.** The connection is plain HTTP, and the bearer travels in clear. Run it only inside a trusted network (loopback, Tailscale, internal LAN). On Tailscale the traffic between nodes is encrypted by WireGuard.
- **No rate limiting.**
- **Static keys.** No expiry, no per-client tokens. Rotate by changing the value on the server and on every client, then restarting `lav-mcp` (and the GUI env export on macOS clients).
- **Exposed beyond loopback with no allowlist and no read key**, every interaction is readable by anyone who can reach the port. The startup warning says so.

## Troubleshooting

**`curl` returns 406 Not Acceptable**
Streamable-http requires `Accept: application/json, text/event-stream`. MCP clients set it; add it when testing by hand.

**401 from a client that has the key**
The header went out empty: the variable is not in the environment of the client process. On macOS check `launchctl getenv LAV_READ_API_KEY` for apps opened from the Dock.

**403 Client address not allowed**
The client's address is not in `allowed_clients`. The server logs `[lav-mcp] denied <ip>` to stderr. Add the network, not the host, and restart `lav-mcp` (the list is read at start).

**Port not reachable from another machine**
- `LAV_MCP_HOST=127.0.0.1` (the default) listens on loopback only.
- `lsof -iTCP:<port> -sTCP:LISTEN` shows who holds the port: another service may already be on it.
- The macOS firewall may prompt the first time the binary listens on a public interface.

**`lav-mcp` exits immediately under launchd**
Check `~/.local/logs/lav-mcp-err.log`. Usual culprits: venv missing (`LAV_VENV` or the default `~/.local/lav-venv`), `fastmcp` not installed (`pip install -e ".[mcp]"`), port already in use.

**Write tool returns `Invalid or missing key (LAV_API_KEY)`**
The client sent the read key, or `LAV_API_KEY` is not set on the server (write tools are then disabled).

## Limitations

- Single process, no horizontal scaling.
- No TLS, no rate limiting, static keys only. FastMCP supports JWT and OAuth providers; LAV does not wire them yet.
- Some tool payloads include `Decimal` or `datetime` (e.g. `manage_pricing list`); FastMCP serializes them through Pydantic, so clients should accept string-typed numbers.

## Related files

- [`lav/mcp_server.py`](../lav/mcp_server.py): `_HttpGuard`, `_check_read_api_key` / `_check_api_key`, transport selector in `main()`.
- [`lav/config.py`](../lav/config.py): `parse_allowed_clients`, `client_allowed` (shared with `lav-server`).
- [`utils/services/`](../utils/services/): LaunchAgent and systemd templates, `install.sh`.
- [`README.md`](../README.md#remote-mcp-server-http-transport): quickstart section.
