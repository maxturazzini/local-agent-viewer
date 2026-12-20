#!/bin/bash
# Install macOS LaunchAgents or the Linux user service for lav-mcp.
set -euo pipefail

if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--mcp-only" ]; }; then
    echo "Usage: $0 [--mcp-only]" >&2
    exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLATFORM="$(uname -s)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

if [ "$PLATFORM" != "Darwin" ] && [ "$PLATFORM" != "Linux" ]; then
    echo "ERROR: unsupported platform '$PLATFORM' (need Darwin or Linux)" >&2
    exit 1
fi

CORE_BIN_DIR=""
if [ "$PLATFORM" = "Darwin" ] && [ "${1:-}" != "--mcp-only" ]; then
    venv="${LAV_VENV:-${VIRTUAL_ENV:-}}"
    if [ -n "$venv" ]; then
        CORE_BIN_DIR="$venv/bin"
    elif server_bin=$(type -P lav-server); then
        CORE_BIN_DIR="$(dirname "$server_bin")"
    else
        CORE_BIN_DIR="$HOME/.local/lav-venv/bin"
    fi
    if [ ! -x "$CORE_BIN_DIR/lav-server" ] || [ ! -x "$CORE_BIN_DIR/lav-parse" ]; then
        echo "ERROR: lav-server and lav-parse must both be installed in $CORE_BIN_DIR" >&2
        echo "Install LAV in that environment or set LAV_VENV to the venv that contains LAV." >&2
        exit 1
    fi
    CORE_BIN_DIR="$(cd -- "$CORE_BIN_DIR" && pwd -P)"
fi

# Escape XML text first, then characters special in a sed replacement.
escape_plist_value() {
    printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/[\\&|]/\\&/g'
}

install_launch_agent() (
    label="com.aimax.$1"
    plist="$LA_DIR/$label.plist"
    temp_plist=$(mktemp "$LA_DIR/.$label.XXXXXX")
    trap 'rm -f "$temp_plist"' EXIT
    sed -e "s|__HOME__|$PLIST_HOME|g" \
        -e "s|__LAV_BIN_DIR__|$PLIST_BIN_DIR|g" \
        -e "s|__LAV_PROJECT_DIR__|$PLIST_PROJECT_DIR|g" \
        "$SCRIPT_DIR/$label.plist" > "$temp_plist"
    plutil -lint "$temp_plist" > /dev/null
    mv -f "$temp_plist" "$plist"
    echo "  installed plist:   $plist"
)

mkdir -p "$HOME/.local/bin" "$HOME/.local/logs"

# Wrapper script
install -m 755 "$SCRIPT_DIR/bin/lav-mcp.sh" "$HOME/.local/bin/lav-mcp.sh"
echo "  installed wrapper: $HOME/.local/bin/lav-mcp.sh"

if [ "$PLATFORM" = "Darwin" ]; then
    LA_DIR="$HOME/Library/LaunchAgents"
    mkdir -p "$LA_DIR"
    PLIST_HOME=$(escape_plist_value "$HOME")
    PLIST_BIN_DIR=$(escape_plist_value "$CORE_BIN_DIR")
    PLIST_PROJECT_DIR=$(escape_plist_value "$PROJECT_DIR")
    install_launch_agent lav-mcp

    account_id=$(id -u)
    if [ -n "$CORE_BIN_DIR" ]; then
        install -m 755 "$SCRIPT_DIR/lav-parser.sh" "$HOME/.local/bin/lav-parser.sh"
        echo "  installed wrapper: $HOME/.local/bin/lav-parser.sh"
        install_launch_agent lav-server
        install_launch_agent lav-parser
        printf '\nActivate server and parser:\n'
        printf '  launchctl bootstrap gui/%s %q\n' "$account_id" "$LA_DIR/com.aimax.lav-server.plist"
        printf '  launchctl bootstrap gui/%s %q\n' "$account_id" "$LA_DIR/com.aimax.lav-parser.plist"
    fi
    printf '\nActivate MCP (requires the mcp extra):\n'
    printf '  launchctl bootstrap gui/%s %q\n' "$account_id" "$LA_DIR/com.aimax.lav-mcp.plist"
    echo "Verify: launchctl list | grep com.aimax.lav"
else
    UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$UNIT_DIR"
    install -m 644 "$SCRIPT_DIR/lav-mcp.service" "$UNIT_DIR/lav-mcp.service"
    echo "  installed unit:    $UNIT_DIR/lav-mcp.service"
    echo
    echo "Activate:"
    echo "  systemctl --user daemon-reload"
    echo "  systemctl --user enable --now lav-mcp.service"
    echo "Verify:"
    echo "  systemctl --user status lav-mcp.service"
fi
