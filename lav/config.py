"""
Configuration for LocalAgentViewer - multi-user, multi-host AI agent analytics.
"""
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from lav import PROJECT_ROOT

# ===========================================================================
# DATABASE
# ===========================================================================

# Keep using an existing checkout DB until a DB in the home directory is available.
LOCAL_DATA_DIR = Path.home() / ".local" / "share" / "local-agent-viewer"
_LOCAL_DB_PATH = LOCAL_DATA_DIR / "local_agent_viewer.db"
_LEGACY_DB_PATH = PROJECT_ROOT / "data" / "local_agent_viewer.db"
UNIFIED_DB_PATH = _LOCAL_DB_PATH
if not _LOCAL_DB_PATH.exists() and _LEGACY_DB_PATH.exists():
    UNIFIED_DB_PATH = _LEGACY_DB_PATH

# ===========================================================================
# SOURCE DIRECTORIES
# ===========================================================================

# Default source directory for Claude Code interactions (JSONL)
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"

# Additional Claude Desktop location (NOT JSONL, but useful as a discoverable hint/source)
CLAUDE_DESKTOP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "Claude"

# Source directory for Codex sessions
CODEX_HOME = Path.home() / ".codex"
CODEX_SESSIONS_DIR = CODEX_HOME / "sessions"

# Cowork / Claude Desktop sessions (JSONL audit logs)
# Pre-v1.1.4498: "local-agent-mode-sessions", post-v1.1.4498: "claude-code-sessions"
COWORK_SESSIONS_DIRS_DEFAULT = [
    CLAUDE_DESKTOP_SUPPORT_DIR / "local-agent-mode-sessions",
    CLAUDE_DESKTOP_SUPPORT_DIR / "claude-code-sessions",
]

# Claude Desktop logs: the only place cloud session ids show up besides
# remote-session-spaces.json (LAV-94). They rotate at ~10 MB (main.log, main1.log, ...).
CLAUDE_DESKTOP_LOGS_DIR = Path.home() / "Library" / "Logs" / "Claude"

# ===========================================================================
# TOOL CLASSIFICATION
# ===========================================================================

# Tools to track for file operations (native Claude tools)
FILE_OPERATION_TOOLS = ["Read", "Write", "Edit"]

# Tools to track for search operations
SEARCH_TOOLS = ["Glob", "Grep"]

# Bash commands mapped to file operation categories
BASH_READ_COMMANDS = ['cat', 'head', 'tail', 'less', 'more']
BASH_WRITE_COMMANDS = ['cp', 'mv', 'touch']
BASH_DELETE_COMMANDS = ['rm', 'mkdir']

# All bash commands that interact with files (for general tracking)
FILE_COMMANDS = [
    'cat', 'head', 'tail', 'less', 'more',
    'cp', 'mv', 'rm', 'mkdir', 'touch',
    'ls', 'find', 'tree',
    'chmod', 'chown',
    'tar', 'zip', 'unzip',
    'sed', 'awk', 'sort', 'wc',
    'diff', 'patch',
]

# ===========================================================================
# QDRANT KNOWLEDGE BASE
# ===========================================================================

QDRANT_DATA_DIR = Path.home() / ".local" / "share" / "local-agent-viewer" / "qdrant_data"
QDRANT_COLLECTION = "interactions"

# Optional: HTTP URL to a remote Qdrant server (e.g. "http://your-server:6333").
# When set, all Qdrant operations use HTTP instead of the local file path above.
QDRANT_URL = os.getenv("QDRANT_URL", "")

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_VECTOR_SIZE = 1536

TAGGING_MODEL = "claude-haiku-4-5-20251001"

# ===========================================================================
# CLASSIFICATION (configurable via .env)
# ===========================================================================

CLASSIFY_MODEL = os.getenv("LAV_CLASSIFY_MODEL", "gpt-4.1-mini")
CLASSIFY_BASE_URL = os.getenv("LAV_CLASSIFY_BASE_URL", "")

# System prompt: empty = built-in default; file path = read from file; otherwise inline text
_classify_prompt_val = os.getenv("LAV_CLASSIFY_SYSTEM_PROMPT", "")
if _classify_prompt_val and os.path.isfile(_classify_prompt_val):
    with open(_classify_prompt_val, encoding="utf-8") as _f:
        CLASSIFY_SYSTEM_PROMPT = _f.read()
else:
    CLASSIFY_SYSTEM_PROMPT = _classify_prompt_val

CLASSIFY_BACKEND = os.getenv("LAV_CLASSIFY_BACKEND", "auto")  # auto, openai, ollama
CLASSIFY_MAX_CHARS = int(os.getenv("LAV_CLASSIFY_MAX_CHARS", "12000"))
CLASSIFY_LANGUAGE = os.getenv("LAV_CLASSIFY_LANGUAGE", "en")

# Taxonomy is centralized in lav/taxonomy.json (single source of truth, loaded
# with stdlib json — no new dependency). Descriptions for the classifier prompts
# live there too. See lav/taxonomy.py.
from lav.taxonomy import CLASSIFICATIONS, SENSITIVITIES, SENSITIVE_DATA_TYPES  # noqa: E402,F401


def get_openai_key() -> Optional[str]:
    """Get OpenAI API key for embeddings."""
    return os.getenv("OPENAI_API_KEY")


def get_anthropic_key() -> Optional[str]:
    """Get Anthropic API key for auto-tagging."""
    return os.getenv("ANTHROPIC_API_KEY")

# ===========================================================================
# RUNTIME CONFIG (agent/collector architecture)
# ===========================================================================

LAV_CONFIG_PATH = LOCAL_DATA_DIR / "config.json"

# LAV-94: cloud sessions (Cowork remote / Claude Code cloud) fetched with
# `claude --teleport`. Everything lives under one LAV-owned dir. The teleport cwd
# is NOT configurable: Claude Code writes the transcript into
# ~/.claude/projects/<slug-of-cwd>/, and is_lav_internal_project_dir() recognises
# that slug by its constant suffix so the claude_code parser never ingests it.
# Hyphens only: an underscore in the path would make the slug ambiguous.
COWORK_REMOTE_DIR = LOCAL_DATA_DIR / "cowork-remote"
COWORK_REMOTE_SESSIONS_DIR = COWORK_REMOTE_DIR / "sessions"
COWORK_REMOTE_TELEPORT_CWD = COWORK_REMOTE_DIR / "teleport-cwd"
_LAV_INTERNAL_SLUG_SUFFIX = "-cowork-remote-teleport-cwd"


def is_lav_internal_project_dir(project_dir: Path) -> bool:
    """True for the ~/.claude/projects/<slug> dir that `claude --teleport` writes
    into when LAV runs it (LAV-94). Every claude_code dir loop skips it."""
    return project_dir.name.endswith(_LAV_INTERNAL_SLUG_SUFFIX)


def load_runtime_config() -> dict:
    """Load runtime config. Standalone installs listen on loopback by default."""
    defaults = {"role": "both", "port": 8764, "agents": [], "allowed_clients": [],
                "cowork_remote_fetch": False, "listen_on_network": False}
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not LAV_CONFIG_PATH.exists():
        return defaults
    try:
        with open(LAV_CONFIG_PATH) as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            return defaults
        cfg.setdefault("role", "both")
        cfg.setdefault("port", 8764)
        cfg.setdefault("agents", [])
        # Client IP allowlist. EMPTY = open, which is the historical behaviour
        # and stays the default: this is a public repo and a shipped default of
        # "deny" would break every existing install on upgrade. Set it per
        # machine in config.json (untracked) — never in the repo.
        cfg.setdefault("allowed_clients", [])
        # LAV-94: per-machine switch for the scheduled `claude --teleport` fetch.
        # Off by default: only the node that owns Claude Desktop turns it on.
        cfg.setdefault("cowork_remote_fetch", False)
        if cfg["role"] not in ("agent", "collector", "both"):
            cfg["role"] = "both"
        # Older distributed configs relied on these roles to reach each other.
        cfg.setdefault("listen_on_network", cfg["role"] == "agent" or (
            cfg["role"] == "both" and isinstance(cfg["agents"], list) and bool(cfg["agents"])
        ))
        return cfg
    except (json.JSONDecodeError, OSError):
        return defaults


def parse_allowed_clients(entries, who: str = "server") -> list:
    """config.json `allowed_clients` -> list of ip_network.

    Shared by lav-server and lav-mcp (LAV-103), so the two listeners can never
    read the same list two different ways.

    Accepts bare addresses such as "192.0.2.27" and CIDRs such as "198.51.100.0/24".
    A bare address matches a single host.

    A malformed entry is SKIPPED WITH A WARNING rather than ignored silently or
    treated as deny-all: a typo must not quietly widen access, and it must not
    lock the machine out either. If every entry is malformed the list ends up
    empty, which means open — so the warning is the only thing standing between
    a typo and an unrestricted listener.
    """
    import ipaddress
    nets = []
    for entry in entries or []:
        try:
            nets.append(ipaddress.ip_network(str(entry).strip(), strict=False))
        except ValueError:
            print(f"[{who}] WARNING: allowed_clients entry {entry!r} is not a "
                  f"valid IP or CIDR — IGNORED")
    return nets


def client_allowed(peer: str, networks: list) -> bool:
    """Peer-address check against parse_allowed_clients() output.

    Empty list = open (the historical default). Loopback is ALWAYS allowed and
    not configurable, so a typo in config.json can never lock a machine out of
    its own listener. An unparseable peer fails closed. `peer` must be the
    SOCKET peer address, never a header: X-Forwarded-For is attacker-controlled
    and there is no reverse proxy in front of LAV to make it trustworthy.
    """
    if not networks:
        return True
    import ipaddress
    try:
        addr = ipaddress.ip_address(peer)
    except (ValueError, TypeError):
        return False
    if addr.is_loopback:
        return True
    return any(addr in net for net in networks)


# ===========================================================================
# SERVER
# ===========================================================================

PORT = 8764

# ===========================================================================
# SOURCE TYPES
# ===========================================================================

SOURCE_CLAUDE_CODE = "claude_code"
SOURCE_CODEX_CLI = "codex_cli"
SOURCE_COWORK_DESKTOP = "cowork_desktop"
SOURCE_CHATGPT = "chatgpt"
SOURCE_CLAUDE_AI = "claude_ai"
SOURCE_COWORK_REMOTE = "cowork_remote"  # LAV-94: cloud sessions fetched via teleport
SOURCE_ANTIGRAVITY = "antigravity"      # LAV-122: Google Antigravity (app, IDE, CLI)

# Codex surfaces derived from session_meta.payload.originator (LAV-74).
# codex_cli stays the internal watermark key and sync alias for all Codex
# surfaces; these are the distinct source labels attributed to sessions.
SOURCE_CHATGPT_WORK_DESKTOP = "chatgpt_work_desktop"  # originator: codex_work_desktop
SOURCE_CODEX_DESKTOP = "codex_desktop"                # originator: Codex Desktop
SOURCE_CODEX_VSCODE = "codex_vscode"                  # originator: codex_vscode
SOURCE_CODEX_LOCAL = "codex_local"                    # unrecognized originator (raw kept in meta)

# All source labels the local Codex parser can emit — used by server sync
# routing so a sync request on any of these triggers the same local parser.
CODEX_SOURCE_ALIASES = frozenset({
    SOURCE_CODEX_CLI,
    SOURCE_CHATGPT_WORK_DESKTOP,
    SOURCE_CODEX_DESKTOP,
    SOURCE_CODEX_VSCODE,
    SOURCE_CODEX_LOCAL,
})

# ===========================================================================
# CHATGPT EXPORT
# ===========================================================================

_chatgpt_env = os.environ.get("CHATGPT_EXPORT_PATH")
CHATGPT_EXPORT_PATH = Path(_chatgpt_env) if _chatgpt_env else None

# ===========================================================================
# CLAUDE.AI EXPORT (Anthropic on-demand account export folder)
# ===========================================================================

_claudeai_env = os.environ.get("CLAUDE_AI_EXPORT_PATH")
CLAUDE_AI_EXPORT_PATH = Path(_claudeai_env) if _claudeai_env else None

# ===========================================================================
# LOCAL SETTINGS (optional manifest)
# ===========================================================================

LOCAL_SETTINGS_PATH = PROJECT_ROOT / ".claude" / "settings.local.json"


def _expand_path(value: str) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(value))
    return Path(expanded)


def load_local_settings(path: Path = LOCAL_SETTINGS_PATH) -> Dict[str, Any]:
    """Load optional local settings JSON."""
    try:
        if not path.exists():
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _coerce_path_list(value: Any) -> List[Path]:
    if not value:
        return []
    if isinstance(value, str):
        return [_expand_path(value)]
    if isinstance(value, list):
        out: List[Path] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                out.append(_expand_path(item))
        return out
    return []


def get_claude_projects_dirs(
    overrides: Optional[List[str]] = None,
    include_desktop_hint: bool = True,
) -> List[Path]:
    """Resolve Claude projects dirs (JSONL roots).

    Precedence:
    1) CLI overrides (if provided)
    2) settings.local.json sources.claude_projects_dirs
    3) default ~/.claude/projects
    """
    if overrides:
        dirs = [_expand_path(p) for p in overrides if p and str(p).strip()]
    else:
        settings = load_local_settings()
        dirs = _coerce_path_list(
            (settings.get("sources") or {}).get("claude_projects_dirs")
        )
        if not dirs:
            dirs = [CLAUDE_PROJECTS_DIR]

    existing = [d for d in dirs if d.exists() and d.is_dir()]

    if (
        include_desktop_hint
        and CLAUDE_DESKTOP_SUPPORT_DIR.exists()
        and CLAUDE_DESKTOP_SUPPORT_DIR.is_dir()
    ):
        if CLAUDE_DESKTOP_SUPPORT_DIR not in existing:
            existing.append(CLAUDE_DESKTOP_SUPPORT_DIR)

    return existing


def get_codex_sessions_dirs(
    overrides: Optional[List[str]] = None,
) -> List[Path]:
    """Resolve Codex sessions dirs (JSONL roots)."""
    if overrides:
        dirs = [_expand_path(p) for p in overrides if p and str(p).strip()]
    else:
        settings = load_local_settings()
        dirs = _coerce_path_list(
            (settings.get("sources") or {}).get("codex_sessions_dirs")
        )
        if not dirs:
            dirs = [CODEX_SESSIONS_DIR]

    return [d for d in dirs if d.exists() and d.is_dir()]


def get_codex_state_db(override: Optional[str] = None) -> Optional[Path]:
    """Resolve Codex's state DB — the ONLY place a thread title is stored (LAV-91).

    Rollout JSONL carries no title of any kind: every event type was checked.
    The title lives in ``~/.codex/state_<N>.sqlite``, table ``threads``, which
    is what the app-server's official ``thread/list`` method reads.

    The ``<N>`` is the file GENERATION, not a revision counter: compatible
    changes are applied in place (``state_5.sqlite`` already carries 52 rows in
    its own ``_sqlx_migrations``), and the number only moves when Codex starts
    over from an empty file — at which point the old one is deleted. So the
    newest generation is the highest number present, and hardcoding one is how
    this silently reads a stale DB after an upgrade.

    Precedence: explicit override -> settings.local.json -> highest generation.
    Returns None when nothing is found; the caller degrades to titles derived
    from message text.
    """
    if override:
        p = _expand_path(override)
        return p if p.exists() else None

    settings = load_local_settings()
    configured = (settings.get("sources") or {}).get("codex_state_db")
    if configured:
        p = _expand_path(configured)
        return p if p.exists() else None

    best: Optional[Path] = None
    best_gen = -1
    for path in CODEX_HOME.glob("state_*.sqlite"):
        stem = path.stem[len("state_"):]
        if not stem.isdigit():
            continue
        gen = int(stem)
        if gen > best_gen:
            best, best_gen = path, gen
    return best


def get_chatgpt_export_path(override: Optional[str] = None) -> Optional[Path]:
    """Resolve ChatGPT export path.

    Precedence:
    1) CLI override
    2) settings.local.json sources.chatgpt_export_path
    3) default CHATGPT_EXPORT_PATH
    """
    if override:
        p = _expand_path(override)
        return p if p.exists() else None

    settings = load_local_settings()
    configured = (settings.get("sources") or {}).get("chatgpt_export_path")
    if configured:
        p = _expand_path(configured)
        return p if p.exists() else None

    if CHATGPT_EXPORT_PATH is None:
        return None
    return CHATGPT_EXPORT_PATH if CHATGPT_EXPORT_PATH.exists() else None


def get_claudeai_export_folder(override: Optional[str] = None) -> Optional[Path]:
    """Resolve claude.ai export folder (Anthropic account export).

    Precedence:
    1) CLI override
    2) settings.local.json sources.claude_ai_export_path
    3) CLAUDE_AI_EXPORT_PATH env var
    4) auto-discover most recent ~/Downloads/data-*-batch-0000/

    Returns a directory containing conversations.json, or None.
    """
    candidate: Optional[Path] = None
    if override:
        candidate = _expand_path(override)
    else:
        settings = load_local_settings()
        configured = (settings.get("sources") or {}).get("claude_ai_export_path")
        if configured:
            candidate = _expand_path(configured)
        elif CLAUDE_AI_EXPORT_PATH is not None:
            candidate = CLAUDE_AI_EXPORT_PATH

    if candidate is not None:
        return candidate if candidate.exists() and candidate.is_dir() else None

    downloads = Path.home() / "Downloads"
    if not downloads.is_dir():
        return None
    matches = sorted(
        (p for p in downloads.glob("data-*-batch-0000") if (p / "conversations.json").exists()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def get_cowork_sessions_dirs(
    overrides: Optional[List[str]] = None,
) -> List[Path]:
    """Resolve Cowork/Claude Desktop session dirs (audit JSONL roots)."""
    if overrides:
        dirs = [_expand_path(p) for p in overrides if p and str(p).strip()]
    else:
        settings = load_local_settings()
        dirs = _coerce_path_list(
            (settings.get("sources") or {}).get("cowork_sessions_dirs")
        )
        if not dirs:
            dirs = list(COWORK_SESSIONS_DIRS_DEFAULT)

    return [d for d in dirs if d.exists() and d.is_dir()]


def get_antigravity_dirs(
    overrides: Optional[List[str]] = None,
) -> List[Path]:
    """Google Antigravity's data folders that hold conversations (LAV-122).

    The app, its standalone IDE and its CLI each have one, with the same layout; the
    app's comes first and wins when a conversation is in more than one. The setting
    `sources.antigravity_dirs` replaces the list. `antigravity-backup` is the app's
    own copy from its May 2026 migration and is left out.
    """
    if overrides:
        dirs = [_expand_path(p) for p in overrides if p and str(p).strip()]
    else:
        dirs = _coerce_path_list((load_local_settings().get("sources") or {}).get("antigravity_dirs"))
        if not dirs:
            home = Path.home() / ".gemini"
            dirs = [home / name for name in ("antigravity", "antigravity-ide", "antigravity-cli")]
    return [d for d in dirs if (d / "conversations").is_dir()]


def get_cowork_remote_spaces_files(
    overrides: Optional[List[str]] = None,
) -> List[Path]:
    """Resolve Claude Desktop's remote-session-spaces.json files (LAV-94).

    One per <account>/<org> under local-agent-mode-sessions. No settings key:
    the default is the same on every Mac, and the CLI flag covers the rest.
    """
    if overrides:
        files = [_expand_path(p) for p in overrides if p and str(p).strip()]
    else:
        files = sorted((CLAUDE_DESKTOP_SUPPORT_DIR / "local-agent-mode-sessions")
                       .glob("*/*/remote-session-spaces.json"))
    return [f for f in files if f.exists() and f.is_file()]
