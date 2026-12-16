"""Compare Git repositories without passing a remote URL or credentials to a node."""

import os
import re
import subprocess
from urllib.parse import urlsplit


def repository_identity(remote: str) -> str | None:
    if any(char.isspace() or ord(char) < 32 for char in remote):
        return None
    try:
        if "://" in remote:
            url = urlsplit(remote)
            if url.scheme not in {"https", "http", "ssh"} or url.query or url.fragment:
                return None
            host, path, port = url.hostname, url.path.lstrip("/"), url.port
            if port == {"https": 443, "http": 80, "ssh": 22}[url.scheme]:
                port = None
        else:
            match = re.fullmatch(r"(?:[\w.-]+@)?([\w.-]+):([^:]+)", remote)
            if not match:
                return None
            host, path = match.groups()
            port = None
    except ValueError:
        return None
    path = path.rstrip("/").removesuffix(".git")
    if (not host or not re.fullmatch(r"[a-zA-Z0-9._-]+", host)
            or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", path, re.ASCII)
            or any(part in {".", ".."} for part in path.split("/"))):
        return None
    host = host.lower()
    if host == "github.com":
        path = path.lower()
    return f"{host}:{port}/{path}" if port else f"{host}/{path}"


def git_read(code_root, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=code_root, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        text=True, errors="replace", timeout=4, stderr=subprocess.DEVNULL,
    ).strip()


def checkout_state(code_root) -> tuple[str | None, str | None, bool | None]:
    try:
        rows = git_read(code_root, "status", "--porcelain=v2", "--branch", "--untracked-files=no")
    except (OSError, subprocess.SubprocessError):
        return None, None, None
    commit = branch = None
    dirty = False
    for line in rows.splitlines():
        if line.startswith("# branch.oid "):
            value = line.removeprefix("# branch.oid ")
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
                commit = value
        elif line.startswith("# branch.head "):
            value = line.removeprefix("# branch.head ")
            branch = None if value == "(detached)" else value
        elif not line.startswith("# "):
            dirty = True
    return commit, branch, dirty if commit else None
