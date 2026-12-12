"""Shared helpers for drone/SITL requests to an auth-protected GCS API."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote, urlsplit, urlunsplit

from src.network_address import host_address
from src.settings.runtime import preload_local_env

from mds_logging import get_logger

logger = get_logger("gcs_auth_client")

_TOKEN_READ_ERROR_LOGGED = False


def gcs_api_url(route: str, *, host: str | None = None, port: int | None = None) -> str:
    """Use the installed management endpoint, preserving a reverse-proxy prefix."""
    preload_local_env()
    if not isinstance(route, str) or not route.startswith("/") or route.startswith("//"):
        raise ValueError("Expected a station API route")
    base = os.environ.get("MDS_GCS_API_BASE_URL", "")
    if base:
        parsed = urlsplit(base)
        if (base != base.strip() or any(ord(char) < 33 or ord(char) == 127 for char in base)
                or parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None or "?" in base or "#" in base
                or parsed.port == 0 or "\\" in base
                or any(part in {".", ".."} for part in unquote(parsed.path).split("/"))):
            raise ValueError("Invalid installed GCS API URL")
        host_address(parsed.hostname)
        path = parsed.path.rstrip("/")
        # Match the bootstrap's accepted management-root shorthand.
        for suffix in ("/api/v1/fleet/candidates/announce", "/api/v1/fleet/node-boot-status", "/api/v1", "/api"):
            if path.endswith(suffix):
                path = path[:-len(suffix)]
                break
        return urlunsplit((parsed.scheme, parsed.netloc, path + route, "", ""))
    if host is None or port is None:
        from src.params import Params
        host = host if host is not None else Params.GCS_IP
        port = port if port is not None else Params.gcs_api_port
    address = host_address(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid GCS API port")
    return f'http://{"[" + address + "]" if ":" in address else address}:{port}{route}'


def read_gcs_api_token() -> str | None:
    """Return the configured GCS API bearer token, if one is available.

    MDS supports file-based bearer tokens only. Raw secret environment
    variables are intentionally not accepted because they leak too easily
    through process listings, shell history, and diagnostics.
    """
    global _TOKEN_READ_ERROR_LOGGED
    preload_local_env()

    token_file = os.environ.get("MDS_GCS_API_TOKEN_FILE", "").strip()
    if not token_file:
        return None

    try:
        token = Path(token_file).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        if not _TOKEN_READ_ERROR_LOGGED:
            _TOKEN_READ_ERROR_LOGGED = True
            logger.warning("GCS API token file is configured but unreadable: %s", exc)
        return None

    return token or None


def gcs_auth_headers(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return Authorization headers for GCS requests without logging secrets."""
    headers = dict(extra or {})
    token = read_gcs_api_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def preserve_machine_auth(request):
    """Prevent Requests' ambient netrc lookup replacing the explicit machine header."""
    return request
