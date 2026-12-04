#!/usr/bin/env python3
"""CLI recovery/admin helper for optional MDS auth."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import pwd
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
for candidate in [REPO_ROOT, REPO_ROOT / "src"]:
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from src.security.auth import AuthService, AuthSettings  # noqa: E402
from src.settings.env_files import env_assignments  # noqa: E402


def _load_gcs_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    return env_assignments(path.read_text(encoding="utf-8"), strict=False)


def _write_gcs_env(path: Path, updates: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else [
        "# MDS GCS Configuration",
        "# Updated by mds_auth_admin.py",
    ]
    seen: set[str] = set()
    rendered: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in updates:
                rendered.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        rendered.append(line)
    for key, value in updates.items():
        if key not in seen:
            rendered.append(f"{key}={value}")
    path.write_text("\n".join(rendered).rstrip() + "\n", encoding="utf-8")


def _settings() -> AuthSettings:
    env_path = Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env"))
    for key, value in _load_gcs_env(env_path).items():
        os.environ.setdefault(key, value)
    return AuthSettings.from_env()


def _service() -> AuthService:
    return AuthService(_settings())


def _read_password(args) -> str:
    if hasattr(args, "_password"):
        return args._password
    if args.password_file:
        return Path(args.password_file).read_text(encoding="utf-8").strip()
    if args.password_stdin:
        return sys.stdin.read().strip()
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise SystemExit("Passwords do not match")
    return first


def cmd_status(args) -> int:
    service = _service()
    _check_storage(service.settings.users_file, "read")
    _check_storage(service.settings.tokens_file, "read")
    payload = {
        "dashboard_auth_enabled": service.settings.dashboard_auth_enabled,
        "api_auth_enabled": service.settings.api_auth_enabled,
        "setup_required": service.setup_required(),
        "users_file": str(service.settings.users_file),
        "tokens_file": str(service.settings.tokens_file),
        "users": [service.store.sanitize_user(user) for user in service.store.list_users()],
        "tokens": service.store.list_tokens(),
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def cmd_prepare_storage(args) -> int:
    """Validate the installed storage as the service account, without changing records."""
    config = Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env"))
    if not config.is_file() or not os.access(config, os.R_OK):
        raise SystemExit(f"Cannot read auth settings: {config}")
    settings = _settings()
    for path in (settings.users_file, settings.tokens_file):
        _check_storage(path, "atomic")
    for path in (settings.session_secret_file, settings.csrf_secret_file):
        _check_storage(path, "secret")
    return 0


def _check_storage(path: Path, access: str) -> None:
    try:
        try:
            if not stat.S_ISREG(path.stat().st_mode) or not os.access(path, os.R_OK):
                raise PermissionError(path)
            exists = True
        except FileNotFoundError:
            if path.is_symlink():
                raise PermissionError(path)
            exists = False
        if access == "read":
            return
        if exists and access != "atomic":
            # A nonempty externally provisioned signing key is read-only input.
            if access == "secret" and path.read_text(encoding="utf-8").strip():
                return
            if not os.access(path, os.W_OK):
                raise PermissionError(path)
            return
        # JSON writers replace the entire file; they need access to the parent,
        # not write permission on an existing readable record.
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not os.access(path.parent, os.W_OK | os.X_OK):
            raise PermissionError(path.parent)
    except OSError as exc:
        raise SystemExit(f"Auth storage is inaccessible to service account: {path}: {exc}") from exc


def cmd_enable_disable(args) -> int:
    env_path = Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env"))
    updates: dict[str, str] = {}
    if args.target in {"dashboard", "both"}:
        updates["MDS_AUTH_ENABLED"] = "true" if args.enable else "false"
    if args.target in {"api", "both"}:
        updates["MDS_API_AUTH_ENABLED"] = "true" if args.enable else "false"
    _write_gcs_env(env_path, updates)
    print(json.dumps({"updated": updates, "env_file": str(env_path)}, indent=2, sort_keys=True))
    return 0


def cmd_add_user(args) -> int:
    service = _service()
    _check_storage(service.settings.users_file, "atomic")
    password = _read_password(args)
    user = service.store.upsert_user(
        args.username,
        password=password,
        role=args.role,
        disabled=False,
        force_password_change=args.force_password_change,
    )
    print(json.dumps({"user": user, "message": "User saved"}, indent=2, sort_keys=True))
    return 0


def cmd_set_password(args) -> int:
    service = _service()
    _check_storage(service.settings.users_file, "atomic")
    password = _read_password(args)
    user = service.store.set_password(args.username, password, force_password_change=args.force_password_change)
    print(json.dumps({"user": user, "message": "Password updated"}, indent=2, sort_keys=True))
    return 0


def cmd_create_token(args) -> int:
    service = _service()
    _check_storage(service.settings.tokens_file, "atomic")
    ttl_seconds = args.ttl_hours * 3600 if args.ttl_hours else None
    token = service.store.create_token(
        args.name,
        scopes=args.scope,
        ttl_seconds=ttl_seconds,
        created_by=args.created_by,
        notes=args.notes,
    )
    print(json.dumps({"token": token, "message": "Copy token now; plaintext is shown only once."}, indent=2, sort_keys=True))
    return 0


def cmd_revoke_token(args) -> int:
    service = _service()
    _check_storage(service.settings.tokens_file, "atomic")
    token = service.store.revoke_token(args.token_id)
    print(json.dumps({"token": token, "message": "Token revoked"}, indent=2, sort_keys=True))
    return 0


def cmd_rotate_session_secret(args) -> int:
    service = _service()
    secret_path = service.settings.session_secret_file
    backup_path = secret_path.with_suffix(f"{secret_path.suffix}.bak")
    _check_storage(secret_path, "write")
    _check_storage(service.settings.csrf_secret_file, "secret")
    if secret_path.exists():
        _check_storage(backup_path, "write")
        backup_path.write_text(secret_path.read_text(encoding="utf-8"), encoding="utf-8")
    secret_path.write_text("", encoding="utf-8")
    service = AuthService(_settings())
    service.create_session({"username": "rotation-check", "role": "admin"})
    print(json.dumps({"message": "Session secret rotated; existing browser sessions are invalid.", "backup": str(backup_path)}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MDS auth admin/recovery helper")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status")
    status.set_defaults(func=cmd_status)

    prepare = sub.add_parser("prepare-storage")
    prepare.set_defaults(func=cmd_prepare_storage)

    for name, enable in [("enable-dashboard", True), ("disable-dashboard", False), ("enable-api", True), ("disable-api", False)]:
        command = sub.add_parser(name)
        command.set_defaults(func=cmd_enable_disable, enable=enable, target="dashboard" if "dashboard" in name else "api")

    add_user = sub.add_parser("add-user")
    add_user.add_argument("username")
    add_user.add_argument("--role", default="admin", choices=["admin", "operator", "viewer"])
    add_user.add_argument("--password-file")
    add_user.add_argument("--password-stdin", action="store_true")
    add_user.add_argument("--force-password-change", action="store_true")
    add_user.set_defaults(func=cmd_add_user)

    set_password = sub.add_parser("set-password")
    set_password.add_argument("username")
    set_password.add_argument("--password-file")
    set_password.add_argument("--password-stdin", action="store_true")
    set_password.add_argument("--force-password-change", action="store_true")
    set_password.set_defaults(func=cmd_set_password)

    create_token = sub.add_parser("create-token")
    create_token.add_argument("--name", required=True)
    create_token.add_argument("--scope", action="append", default=[])
    create_token.add_argument("--ttl-hours", type=int)
    create_token.add_argument("--created-by", default="cli")
    create_token.add_argument("--notes", default="")
    create_token.set_defaults(func=cmd_create_token)

    revoke_token = sub.add_parser("revoke-token")
    revoke_token.add_argument("token_id")
    revoke_token.set_defaults(func=cmd_revoke_token)

    rotate = sub.add_parser("rotate-session-secret")
    rotate.set_defaults(func=cmd_rotate_session_secret)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.func is not cmd_enable_disable:
        config = Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env"))
        runtime_user = _load_gcs_env(config).get("MDS_GCS_RUNTIME_USER")
        if runtime_user:
            try:
                account = pwd.getpwnam(runtime_user)
            except KeyError as exc:
                raise SystemExit(f"Unknown GCS runtime account: {runtime_user}") from exc
            if os.geteuid() == 0 and account.pw_uid != 0:
                if args.func in (cmd_add_user, cmd_set_password):
                    # Read the explicitly supplied credential before dropping access
                    # to a root-only file or the caller's terminal.
                    args._password = _read_password(args)
                os.initgroups(account.pw_name, account.pw_gid)
                os.setgid(account.pw_gid)
                os.setuid(account.pw_uid)
                os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
            elif os.geteuid() != account.pw_uid:
                raise SystemExit(f"Run auth store commands as the configured GCS runtime account: {runtime_user}")
            if not os.access(config, os.R_OK):
                raise SystemExit(f"Cannot read auth settings as the service account: {config}")
        os.umask(0o077)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
