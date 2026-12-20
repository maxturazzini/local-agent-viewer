# Service templates

Deployment templates for LAV components.

- **lav-server** — macOS LaunchAgent for the dashboard and HTTP API.
- **lav-mcp** — MCP server in `streamable-http` mode for remote consumption (port 8765 by default).
- **lav-parser** — scheduled incremental parse (+ remote-agent pull trigger on collector hosts).
- **lav-classify** — scheduled incremental classification (LAV-73). There is NO in-server auto-classification: this hourly job (or a manual `lav-classify`) is the only way rows get classified. Uses the backend configured in `.env` (`LAV_CLASSIFY_BACKEND` etc.); skips if another `lav-classify` is already running.
- **lav-reconcile** — collector only (LAV-98). Fires every hour; `lav reconcile --scheduled` does at most one completed run per day from 03:30 local, comparing 30 days from Sunday 03:30 and 7 otherwise, and exits silently otherwise. This, not the pull, is what guarantees that the collector has every row of the agent.

## Files

| File | Purpose |
|------|---------|
| `bin/lav-mcp.sh` | Wrapper script — sets `LAV_MCP_TRANSPORT`, exec the venv binary |
| `com.aimax.lav-mcp.plist` | macOS LaunchAgent template (placeholder `__HOME__`) |
| `lav-mcp.service` | Linux systemd `--user` unit |
| `com.aimax.lav-server.plist` | macOS LaunchAgent template for `lav-server`, with `KeepAlive` |
| `com.aimax.lav-parser.plist` | macOS LaunchAgent template for parsing at login and every 15 min |
| `lav-parser.sh` | Parse wrapper — incremental parse + agent-pull trigger, schedule every 15 min |
| `lav-classify.sh` | Classify wrapper — incremental `lav-classify --min-messages 2`, concurrency guard |
| `com.aimax.lav-classify.plist` | macOS LaunchAgent template for the classify job (hourly, placeholder `__HOME__`) |
| `lav-reconcile.sh` | Reconcile wrapper — `lav reconcile --scheduled`, one log line per real run |
| `com.aimax.lav-reconcile.plist` | macOS LaunchAgent template for the reconcile (hourly, placeholders `__HOME__` and `__NOTIFY_CMD__`) |
| `install.sh` | Detects platform, copies wrapper + service file, prints activation commands |

## lav-reconcile quick install (macOS, collector only)

```bash
cp utils/services/lav-reconcile.sh ~/.local/bin/lav-reconcile.sh && chmod +x ~/.local/bin/lav-reconcile.sh
sed -e "s|__HOME__|$HOME|g" -e "s|__NOTIFY_CMD__|/path/to/notify-command|g" \
  utils/services/com.aimax.lav-reconcile.plist > ~/Library/LaunchAgents/com.aimax.lav-reconcile.plist
launchctl load ~/Library/LaunchAgents/com.aimax.lav-reconcile.plist
# log: ~/.local/logs/lav-reconcile.log
```

## lav-classify quick install (macOS)

```bash
cp utils/services/lav-classify.sh ~/.local/bin/lav-classify.sh && chmod +x ~/.local/bin/lav-classify.sh
sed "s|__HOME__|$HOME|g" utils/services/com.aimax.lav-classify.plist > ~/Library/LaunchAgents/com.aimax.lav-classify.plist
launchctl load ~/Library/LaunchAgents/com.aimax.lav-classify.plist
# log: ~/.local/logs/lav-classify-cron.log
```

## Quick install

On macOS, install LAV and activate its environment before running the installer. It resolves `lav-server` and `lav-parse` using `LAV_VENV`, the active venv, or `PATH`, with `~/.local/lav-venv` as the fallback. It also records the checkout path for the parser's `.env`. Use the activation commands in the [macOS setup guide](../../README.md#running-as-a-service-macos).

```bash
bash utils/services/install.sh
# To select an environment explicitly, use this instead:
# LAV_VENV=/path/to/venv bash utils/services/install.sh
```

To install only the MCP service, use `bash utils/services/install.sh --mcp-only`. On Linux the installer provides the MCP systemd user unit and prints its activation commands.

## MCP defaults & customization

The wrapper defaults are chosen to be **safe** — bound to loopback only:

- `LAV_MCP_TRANSPORT=streamable-http`
- `LAV_MCP_HOST=127.0.0.1`
- `LAV_MCP_PORT=8765`

To expose on LAN/VPN, override before launching (e.g. in the LaunchAgent
`EnvironmentVariables` block, or by editing the wrapper):

```bash
LAV_MCP_HOST=0.0.0.0 LAV_MCP_PORT=8765 \
  ~/.local/bin/lav-mcp.sh
```

When binding to `0.0.0.0`, restrict who can get in: `allowed_clients` in
`config.json` (networks, not single hosts; the same list `lav-server` uses) and/or
`LAV_READ_API_KEY` in your `.env`, which clients then send as
`Authorization: Bearer <key>`. The startup line in `lav-mcp-err.log` shows which
is active. See [docs/remote-mcp-server.md](../../docs/remote-mcp-server.md).

## Logs

- macOS: `~/.local/logs/lav-mcp.log`, `~/.local/logs/lav-mcp-err.log`
- Linux: same files, plus `journalctl --user -u lav-mcp.service`

## MCP venv

The MCP wrapper defaults to `~/.local/lav-venv`. To use another venv, set `LAV_VENV` in the MCP LaunchAgent's `EnvironmentVariables` on macOS or the service unit's `Environment=` on Linux.
