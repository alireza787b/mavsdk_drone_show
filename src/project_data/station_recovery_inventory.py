"""Resolve protected station inventory from the installed deployment bindings."""
from __future__ import annotations

from pathlib import Path

from src.security.auth import DEFAULT_CSRF_SECRET_FILE, DEFAULT_SESSION_SECRET_FILE, DEFAULT_TOKENS_FILE, DEFAULT_USERS_FILE
from src.settings.env_files import env_assignments, read_env_text

from .paths import ProjectPaths
from .station_recovery import InventoryItem, RecoveryError, spool_for

_EXTERNAL = (
    {"name": "software_image", "label": "Compatible software, systemd and runtime dependencies",
     "state": "separately_protected"},
    {"name": "transport", "label": "TLS, reverse proxy, VPN and other machine-bound connectivity",
     "state": "separately_protected"},
    {"name": "companions", "label": "Companion configurations, keys and separately retained aircraft logs",
     "state": "operator_supplied"},
)


def installation_inventory(code, config, *, environ=None, home=None):
    raw = read_env_text(config)
    if raw is None:
        raise RecoveryError("The installed GCS configuration could not be read.")
    env = env_assignments(raw)
    home = Path.home() if home is None else Path(home)
    if env.get("MDS_ACTIVE_CONFIG_BACKEND") != "sqlite" or not env.get("MDS_DATA_ROOT"):
        raise RecoveryError("Protected recovery requires installed managed station storage.")
    # External runtime overrides would otherwise evade the installed owner's
    # inventory. Bind them in the installed environment before capturing.
    live = environ or {}
    relevant = {"MDS_DATA_ROOT", "MDS_MODE", "MDS_GCS_API_PORT", "MDS_GCS_RUNTIME_DIR", "MDS_LOG_DIR",
        "MDS_GCS_COMMAND_STATE_DIR", "MDS_FLEET_SIDECAR_DIR", "MDS_DASHBOARD_ENV_FILE",
        "MDS_QUICKSCOUT_DB_PATH", "MDS_AGENT_ASSISTANT_HISTORY_FILE", "MDS_AGENT_ACTION_RUN_DB",
        "MDS_AUTH_USERS_FILE", "MDS_API_TOKENS_FILE", "MDS_AUTH_SESSION_SECRET_FILE",
        "MDS_AUTH_CSRF_SECRET_FILE", "MDS_GIT_AUTH_TOKEN_FILE", "MDS_GIT_SSH_KEY_FILE", "XDG_STATE_HOME"}
    if any(key in live and env.get(key) != live[key] for key in relevant):
        raise RecoveryError("Save the effective station path overrides in the installed configuration before recovery.")
    mode = env.get("MDS_MODE", "real")
    root = ProjectPaths.resolve(code_root=code, mode=mode, environ=env).root
    runtime = Path(env.get("MDS_GCS_RUNTIME_DIR", root / "runtime"))
    state_home = Path(env.get("XDG_STATE_HOME") or home / ".local/state")
    state_prefix = state_home / "mds/gcs-commands"
    port = env.get("MDS_GCS_API_PORT", "5030")
    if mode not in ("real", "sitl") or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise RecoveryError("The installed station mode or API port is invalid.")
    items = [
        InventoryItem("project_data", "Both project catalogs, rosters and retained objects", root),
        InventoryItem("runtime", "Enrollment, shared runtime, installed show and software receipts", runtime),
        InventoryItem("logs", "Session logs", Path(env.get("MDS_LOG_DIR", runtime / "logs/sessions")), False),
        InventoryItem("sidecars", "Managed Wi-Fi and MAVLink fleet profiles and policy", Path(env.get("MDS_FLEET_SIDECAR_DIR", root / "fleet-sidecars"))),
        InventoryItem("host_config", "Station settings and installation bindings", config),
        InventoryItem("dashboard", "Dashboard settings", Path(env.get("MDS_DASHBOARD_ENV_FILE", config.parent / "dashboard.env"))),
    ]
    # Archive identity follows the mode whose records are stored, even when the
    # receiving station runs in a different mode or uses different local paths.
    command_paths = {name: state_prefix / f"{name}-{port}" for name in ("real", "sitl")}
    command_paths[mode] = Path(env.get("MDS_GCS_COMMAND_STATE_DIR", command_paths[mode]))
    real_commands, sitl_commands = command_paths["real"], command_paths["sitl"]
    if real_commands.is_relative_to(sitl_commands) or sitl_commands.is_relative_to(real_commands):
        raise RecoveryError("REAL and SITL command storage must use separate directories.")
    for command_mode, path in command_paths.items():
        items.append(InventoryItem(f"commands_{command_mode}",
            f"{command_mode.upper()} commands, retained ULogs, patch jobs and download receipts", path, command_mode == mode))
    for name, label, key, fallback in (
        ("users", "Operator accounts", "MDS_AUTH_USERS_FILE", DEFAULT_USERS_FILE),
        ("api_tokens", "Machine access records", "MDS_API_TOKENS_FILE", DEFAULT_TOKENS_FILE),
        ("session_key", "Sign-in signing key", "MDS_AUTH_SESSION_SECRET_FILE", DEFAULT_SESSION_SECRET_FILE),
        ("csrf_key", "Request signing key", "MDS_AUTH_CSRF_SECRET_FILE", DEFAULT_CSRF_SECRET_FILE),
        ("quickscout", "QuickScout history", "MDS_QUICKSCOUT_DB_PATH", runtime / "quickscout/quickscout.sqlite3"),
        ("assistant", "Simurgh conversation history", "MDS_AGENT_ASSISTANT_HISTORY_FILE", runtime / "simurgh/assistant_turns.jsonl"),
        ("action_runs", "Simurgh action receipts", "MDS_AGENT_ACTION_RUN_DB", runtime / "simurgh/action_runs.sqlite3"),
    ):
        path = Path(env.get(key, fallback))
        items.append(InventoryItem(name, label, path, required=name in {"users", "session_key", "csrf_key"}))
        if path.suffix in {".sqlite", ".sqlite3", ".db"}:
            for suffix in ("wal", "shm", "journal"):
                items.append(InventoryItem(f"{name}_{suffix}", label + " SQLite companion file",
                                            path.with_name(path.name + "-" + suffix), False))
    for name, label, key in (
        ("git_token", "Configured Git token file", "MDS_GIT_AUTH_TOKEN_FILE"),
        ("git_key", "Configured Git private key file", "MDS_GIT_SSH_KEY_FILE"),
    ):
        if env.get(key):
            items.append(InventoryItem(name, label, Path(env[key])))
    spool = spool_for(config)
    for item in items:
        target = item.path
        if not target.is_absolute() or target == target.parent or spool.is_relative_to(target):
            raise RecoveryError(f"Recovery location is not dedicated: {item.label}.")
        if target != target.resolve() or target == home or code.is_relative_to(target) or target.is_relative_to(code):
            raise RecoveryError(f"Move {item.label.lower()} to its managed external binding before protected recovery.")
    return env, items, list(_EXTERNAL)
