"""
Async helpers to proxy log requests from GCS to individual drones.

GCS is the single gateway — the UI never connects directly to drones.
Drone IPs are resolved from the fleet config (same as command.py).
Reference: docs/guides/logging-system.md
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from node_http import NodeHttpClient
from pydantic import ValidationError

from config import load_config
from mds_logging import get_logger
from mds_logging.api_schemas import OnboardUlogSummaryResponse
from mds_logging.ulog_analysis import (
    DEFAULT_ULOG_SUMMARY_MAX_BYTES,
    UlogSummaryError,
    summarize_ulog_file_with_timeout,
)
from src.drone_api_routes import (
    DRONE_ULOG_DOWNLOAD_CONTENT_ROUTE_TEMPLATE,
    DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE,
    DRONE_ULOG_ERASE_ALL_ROUTE,
    DRONE_ULOG_FILES_ROUTE,
    DRONE_ULOG_FILE_SUMMARY_ROUTE_TEMPLATE,
    DRONE_ULOG_FILE_DOWNLOAD_ROUTE_TEMPLATE,
    DRONE_ULOG_JOB_TOKEN_HEADER,
    DRONE_ULOG_POLICY_ROUTE,
)
from src.security.auth import (
    MACHINE_CREDENTIAL_HEADER,
    MachineCredentialUnavailable,
    ULOG_OP_DOWNLOAD_CONTENT,
    ULOG_OP_DOWNLOAD_CREATE,
    ULOG_OP_DOWNLOAD_DELETE,
    ULOG_OP_DOWNLOAD_STATUS,
    ULOG_OP_ERASE,
    ULOG_OP_FILES_READ,
    ULOG_OP_POLICY_READ,
    ULOG_OP_SUMMARY_READ,
    build_auth_service,
)
from src.ulog_proxy_policy import (
    DEFAULT_DRONE_ULOG_PROXY_TIMEOUT_SECONDS,
    DEFAULT_DRONE_ULOG_SUMMARY_TIMEOUT_SECONDS,
    drone_ulog_proxy_timeout_seconds,
    drone_ulog_summary_timeout_seconds,
)

__all__ = [
    "DEFAULT_DRONE_ULOG_PROXY_TIMEOUT_SECONDS",
    "DEFAULT_DRONE_ULOG_SUMMARY_TIMEOUT_SECONDS",
]

logger = get_logger("log_proxy")

def _drone_api_port() -> int:
    raw_value = os.getenv("MDS_DRONE_API_PORT", os.getenv("MDS_DEFAULT_DRONE_API_PORT", "7070"))
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        logger.warning("Invalid MDS_DRONE_API_PORT=%r; using 7070", raw_value)
        return 7070


_TIMEOUT = 5.0  # seconds
_ULOG_DOWNLOAD_POLL_INTERVAL_SECONDS = 0.25
_ULOG_STREAM_CHUNK_BYTES = 1024 * 1024
_ULOG_CLEANUP_TIMEOUT_SECONDS = 5.0
_RESOLVE_HARDWARE = object()


class DroneProxyRequestError(Exception):
    """Base error for proxied drone HTTP requests."""


class DroneProxyUnavailableError(DroneProxyRequestError):
    """Raised when the drone cannot be reached from GCS."""


class DroneProxyResponseError(DroneProxyRequestError):
    """Raised when the drone responds with a non-success HTTP status."""

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(_proxy_error_message(detail))
        self.status_code = int(status_code)
        self.detail = detail


class DroneProxyNotSubmittedError(DroneProxyResponseError):
    """A local pre-handoff failure: no HTTP create could have reached the node."""


def _proxy_error_message(detail: Any) -> str:
    """Return concise text while retaining a node's structured error payload."""

    if isinstance(detail, dict):
        for key in ("message", "detail", "error"):
            value = detail.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return json.dumps(detail, sort_keys=True, default=str)
    return str(detail or "Drone proxy request failed")


def _validate_ulog_summary_payload(payload: Any) -> dict[str, Any]:
    """Fail closed when a node or fallback parser violates the public schema."""

    try:
        validated = OnboardUlogSummaryResponse.model_validate(payload)
    except ValidationError as exc:
        raise DroneProxyResponseError(
            502,
            "Drone returned an invalid ULog summary response.",
        ) from exc
    return validated.model_dump(mode="json")


def _ulog_summary_max_bytes() -> int:
    raw_value = os.getenv("MDS_ULOG_SUMMARY_MAX_BYTES")
    try:
        value = int(raw_value) if raw_value is not None else DEFAULT_ULOG_SUMMARY_MAX_BYTES
    except (TypeError, ValueError):
        value = DEFAULT_ULOG_SUMMARY_MAX_BYTES
    return max(1, value)


def _summary_deadline(timeout: float | None = None) -> float:
    raw_timeout = drone_ulog_summary_timeout_seconds() if timeout is None else timeout
    try:
        timeout_seconds = float(raw_timeout)
    except (TypeError, ValueError):
        timeout_seconds = drone_ulog_summary_timeout_seconds()
    if timeout_seconds <= 0:
        timeout_seconds = drone_ulog_summary_timeout_seconds()
    return time.monotonic() + timeout_seconds


def _remaining_summary_seconds(deadline: float, *, operation: str = "downloading ULog") -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DroneProxyResponseError(504, f"Timed out while {operation}")
    return remaining


def _bounded_proxy_timeout(deadline: float) -> float:
    return min(
        drone_ulog_proxy_timeout_seconds(),
        _remaining_summary_seconds(deadline),
    )


def _summary_log_id_from_path(path: str) -> int | None:
    prefix, suffix = DRONE_ULOG_FILE_SUMMARY_ROUTE_TEMPLATE.split("{log_id}", 1)
    normalized = str(path or "")
    if not normalized.startswith(prefix) or not normalized.endswith(suffix):
        return None
    raw_log_id = normalized[len(prefix):len(normalized) - len(suffix) if suffix else None]
    try:
        log_id = int(raw_log_id)
    except (TypeError, ValueError):
        return None
    return log_id if log_id >= 0 else None


def resolve_drone_ip(drone_id: int) -> Optional[str]:
    """Resolve a drone_id (hw_id as int) to its IP address from fleet config."""
    drones = load_config()
    for d in drones:
        hw = d.get("hw_id", "")
        try:
            if int(hw) == drone_id:
                return d.get("ip")
        except (ValueError, TypeError):
            continue
    return None


def _build_drone_url(drone_ip: str, path: str) -> str:
    return f"http://{drone_ip}:{_drone_api_port()}{path}"


def _path_matches_template(path: str, template: str) -> bool:
    if "{" not in template:
        return path == template
    prefix, remainder = template.split("{", 1)
    _, suffix = remainder.split("}", 1)
    if not path.startswith(prefix) or not path.endswith(suffix):
        return False
    end = len(path) - len(suffix) if suffix else len(path)
    value = path[len(prefix):end]
    return bool(value and "/" not in value)


def _ulog_operation(method: str, path: str) -> str | None:
    normalized_method = str(method or "").upper()
    if normalized_method == "GET" and path == DRONE_ULOG_POLICY_ROUTE:
        return ULOG_OP_POLICY_READ
    if normalized_method == "GET" and path == DRONE_ULOG_FILES_ROUTE:
        return ULOG_OP_FILES_READ
    if normalized_method == "GET" and _path_matches_template(
        path,
        DRONE_ULOG_FILE_SUMMARY_ROUTE_TEMPLATE,
    ):
        return ULOG_OP_SUMMARY_READ
    if normalized_method == "POST" and _path_matches_template(
        path,
        DRONE_ULOG_FILE_DOWNLOAD_ROUTE_TEMPLATE,
    ):
        return ULOG_OP_DOWNLOAD_CREATE
    if _path_matches_template(path, DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE):
        if normalized_method == "GET":
            return ULOG_OP_DOWNLOAD_STATUS
        if normalized_method == "DELETE":
            return ULOG_OP_DOWNLOAD_DELETE
    if normalized_method == "GET" and _path_matches_template(
        path,
        DRONE_ULOG_DOWNLOAD_CONTENT_ROUTE_TEMPLATE,
    ):
        return ULOG_OP_DOWNLOAD_CONTENT
    if normalized_method == "POST" and path == DRONE_ULOG_ERASE_ALL_ROUTE:
        return ULOG_OP_ERASE
    return None


def _configured_log_hardware(drone_ip: str) -> str | None:
    normalized_ip = str(drone_ip or "").strip()
    matches = {
        str(drone.get("hw_id") or "").strip()
        for drone in load_config()
        if str(drone.get("ip") or "").strip() == normalized_ip
        and str(drone.get("hw_id") or "").strip()
    }
    return matches.pop() if len(matches) == 1 else None


def _drone_machine_audience(drone_ip: str, *, hw_id=_RESOLVE_HARDWARE) -> str:
    if hw_id is _RESOLVE_HARDWARE:
        hw_id = _configured_log_hardware(drone_ip)
    if hw_id is None:
        raise DroneProxyResponseError(
            503,
            "Target node identity is not uniquely configured for ULog authentication.",
        )
    return f"mds-drone:{hw_id}"


def _node_client(client, drone_ip, *, expected_hw_id=_RESOLVE_HARDWARE):
    # Legacy log APIs carry the configured address. Resolve its existing unique
    # fleet identity before routing; never derive a recipient from a backup IP.
    hw_id = _configured_log_hardware(drone_ip)
    if expected_hw_id is not _RESOLVE_HARDWARE and hw_id != expected_hw_id:
        raise DroneProxyNotSubmittedError(409, "Configured ULog target changed before submission.")
    return NodeHttpClient(client).for_target(hw_id, drone_ip) if hw_id is not None else client


def _authenticated_ulog_headers(
    method: str,
    drone_ip: str,
    path: str,
    headers: dict[str, str] | None = None,
    *,
    hw_id=_RESOLVE_HARDWARE,
) -> dict[str, str] | None:
    operation = _ulog_operation(method, path)
    if operation is None:
        return dict(headers) if headers else None
    service = build_auth_service()
    try:
        credential = service.issue_machine_credential(
            audience=_drone_machine_audience(drone_ip, hw_id=hw_id),
            operation=operation,
            target_ip=drone_ip,
        )
    except (MachineCredentialUnavailable, OSError, ValueError) as exc:
        hardened_sitl = bool(
            os.environ.get("MDS_SITL_GCS_API_TOKEN_FILE", "").strip()
        )
        if not service.settings.api_auth_enabled and not hardened_sitl:
            return dict(headers) if headers else None
        raise DroneProxyResponseError(
            503,
            "GCS-to-node ULog machine authentication is not configured for this target.",
        ) from exc
    protected_headers = dict(headers or {})
    protected_headers[MACHINE_CREDENTIAL_HEADER] = credential
    return protected_headers


def _extract_error_detail(response: httpx.Response) -> Any:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = payload.get("detail")
            if isinstance(detail, str) and detail.strip():
                return detail
            if isinstance(detail, dict):
                return dict(detail)
    except Exception:
        pass
    text = (response.text or "").strip()
    return text or f"Drone proxy request failed with HTTP {response.status_code}"


def _checked_proxy_json(response: httpx.Response) -> dict:
    if response.status_code >= 400:
        raise DroneProxyResponseError(response.status_code, _extract_error_detail(response))
    payload = response.json()
    if not isinstance(payload, dict):
        raise DroneProxyResponseError(502, "Drone proxy returned non-object JSON")
    return payload


async def _request_json(
    method: str,
    drone_ip: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = _TIMEOUT,
) -> dict:
    try:
        hw_id = _configured_log_hardware(drone_ip)
        request_headers = _authenticated_ulog_headers(method, drone_ip, path, headers, hw_id=hw_id)
    except DroneProxyResponseError as exc:
        raise DroneProxyNotSubmittedError(exc.status_code, exc.detail) from exc
    except (OSError, ValueError) as exc:
        raise DroneProxyNotSubmittedError(503, "Configured ULog target could not be read.") from exc
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            body = {"json": json_body} if json_body is not None else {}
            resp = await _node_client(client, drone_ip, expected_hw_id=hw_id).request(
                method,
                _build_drone_url(drone_ip, path),
                params=params,
                headers=request_headers,
                **body,
            )
    except DroneProxyNotSubmittedError:
        raise
    except Exception as exc:
        raise DroneProxyUnavailableError(str(exc)) from exc

    return _checked_proxy_json(resp)


def _request_json_sync(
    method: str,
    drone_ip: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = _TIMEOUT,
) -> dict:
    binding = _node_client(None, drone_ip)
    if binding is not None:
        request_headers = _authenticated_ulog_headers(method, drone_ip, path, headers, hw_id=binding.policy.hw_id)
        async def read():
            async with httpx.AsyncClient(timeout=timeout) as client:
                node = NodeHttpClient(client, source=binding.source, port=binding.port,
                                      policy=binding.policy, paths=binding.paths)
                return await node.request(method, _build_drone_url(drone_ip, path),
                                          params=params, json=json_body, headers=request_headers)
        try:
            resp = asyncio.run(read())
        except Exception as exc:
            raise DroneProxyUnavailableError(str(exc)) from exc
        return _checked_proxy_json(resp)
    request_headers = _authenticated_ulog_headers(
        method,
        drone_ip,
        path,
        headers,
    )
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(
                method,
                _build_drone_url(drone_ip, path),
                params=params,
                json=json_body,
                headers=request_headers,
            )
    except Exception as exc:
        raise DroneProxyUnavailableError(str(exc)) from exc

    return _checked_proxy_json(resp)


def fetch_drone_json_sync(
    drone_ip: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: float | None = _TIMEOUT,
) -> dict:
    """Fetch a drone JSON endpoint through the GCS log-proxy boundary.

    This synchronous helper exists for Simurgh's local read-tool path, which is
    intentionally synchronous. Keep direct drone URL construction here so
    dashboard routes, MCP tools, and assistant reads share one proxy boundary.
    """

    log_id = _summary_log_id_from_path(path)
    if log_id is not None and not params:
        return fetch_drone_ulog_summary_sync(
            drone_ip,
            log_id,
            timeout=timeout,
        )
    return _request_json_sync(
        "GET",
        drone_ip,
        path,
        params=params,
        timeout=timeout,
    )


async def fetch_drone_sessions(drone_ip: str) -> Optional[dict]:
    """Fetch session list from a drone. Returns None if unreachable."""
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            node = _node_client(client, drone_ip)
            async with node.stream("GET", _build_drone_url(drone_ip, "/api/logs/sessions")) as resp:
                resp.raise_for_status()
                body = bytearray()
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > 1024 * 1024:
                        raise ValueError("Companion session inventory exceeds 1 MiB")
                    body.extend(chunk)
                return json.loads(body)
    except Exception as e:
        logger.warning(f"Drone at {drone_ip} unreachable: {e}")
        return None


async def fetch_drone_session_content(
    drone_ip: str,
    session_id: str,
    level: str | None = None,
    component: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    since: str | None = None,
    until: str | None = None,
    search: str | None = None,
    cursor: str | None = None,
) -> Optional[dict]:
    """Bounded page read; preserve native conflicts and missing-session errors."""
    from mds_logging.session_query import normalize_query
    from urllib.parse import quote
    normalize_query(level=level, component=component, search=search, since=since, until=until)
    params: dict = {}
    if level:
        params["level"] = level
    if component:
        params["component"] = component
    params["limit"] = limit if limit is not None else 500
    if offset:
        params["offset"] = offset
    if since:
        params["since"] = since
    if until:
        params["until"] = until
    if search:
        params["search"] = search
    if cursor:
        params["cursor"] = cursor
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            node = _node_client(client, drone_ip)
            async with node.stream("GET", _build_drone_url(drone_ip,
                    f"/api/logs/sessions/{quote(session_id, safe='')}"), params=params) as resp:
                if resp.status_code >= 400:
                    # Bound an error body too; do not mask 404/409 as offline.
                    detail = bytearray()
                    async for chunk in resp.aiter_bytes():
                        detail.extend(chunk[:max(0, 8192 - len(detail))])
                        if len(detail) >= 8192:
                            break
                    try:
                        message = json.loads(detail).get("detail", "Log source rejected the request")
                    except (ValueError, AttributeError):
                        message = "Log source rejected the request"
                    raise DroneProxyResponseError(resp.status_code, message)
                content = bytearray()
                async for chunk in resp.aiter_bytes():
                    if len(content) + len(chunk) > 4 * 1024 * 1024:
                        raise DroneProxyResponseError(413, "Log page exceeds the transfer limit; update the companion and retry with a smaller page.")
                    content.extend(chunk)
                payload = json.loads(content)
                if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
                    raise DroneProxyResponseError(502, "Log source returned an invalid page")
                if len(payload["lines"]) > params["limit"]:
                    raise DroneProxyResponseError(502, "Log source ignored the bounded page limit; update the companion.")
                if (cursor or search or until) and payload.get("schema_version") != "1.1":
                    raise DroneProxyResponseError(409, "The companion needs an update for paged search/time filtering.")
                return payload
    except DroneProxyResponseError:
        raise
    except Exception as e:
        logger.warning(f"Drone at {drone_ip} unreachable for session {session_id}: {e}")
        return None


async def fetch_drone_ulog_policy(drone_ip: str) -> dict:
    return await _request_json("GET", drone_ip, DRONE_ULOG_POLICY_ROUTE, timeout=drone_ulog_proxy_timeout_seconds())


async def fetch_drone_ulog_files(drone_ip: str) -> dict:
    return await _request_json("GET", drone_ip, DRONE_ULOG_FILES_ROUTE, timeout=drone_ulog_proxy_timeout_seconds())


async def fetch_drone_ulog_summary(drone_ip: str, log_id: int) -> dict:
    timeout_seconds = drone_ulog_summary_timeout_seconds()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                fetch_drone_ulog_summary_sync,
                drone_ip,
                int(log_id),
                timeout=timeout_seconds,
            ),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError as exc:
        raise DroneProxyResponseError(
            504,
            f"Timed out after {timeout_seconds:g} second(s) while summarizing ULog"
        ) from exc


def fetch_drone_ulog_summary_sync(
    drone_ip: str,
    log_id: int,
    *,
    timeout: float | None = None,
) -> dict:
    """Return a direct or backward-compatible derived ULog summary."""

    deadline = _summary_deadline(timeout)
    try:
        return _validate_ulog_summary_payload(
            _request_json_sync(
                "GET",
                drone_ip,
                DRONE_ULOG_FILE_SUMMARY_ROUTE_TEMPLATE.format(log_id=int(log_id)),
                timeout=_remaining_summary_seconds(deadline),
            )
        )
    except DroneProxyResponseError as exc:
        if exc.status_code != 404:
            raise
    return _fetch_drone_ulog_summary_fallback(
        drone_ip,
        int(log_id),
        deadline=deadline,
    )


async def create_drone_ulog_download_job(
    drone_ip: str,
    log_id: int,
    *,
    pos_id: int | None = None,
    access_token: str,
    request_id: str | None = None,
) -> dict:
    payload: dict[str, Any] = {}
    if pos_id is not None:
        payload["pos_id"] = int(pos_id)
    if request_id is not None:
        payload["request_id"] = request_id
    return await _request_json(
        "POST",
        drone_ip,
        DRONE_ULOG_FILE_DOWNLOAD_ROUTE_TEMPLATE.format(log_id=int(log_id)),
        json_body=payload,
        headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
        timeout=drone_ulog_proxy_timeout_seconds(),
    )


async def fetch_drone_ulog_download_job(
    drone_ip: str,
    job_id: str,
    *,
    access_token: str,
) -> dict:
    return await _request_json(
        "GET",
        drone_ip,
        DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE.format(job_id=job_id),
        headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
        timeout=drone_ulog_proxy_timeout_seconds(),
    )


async def delete_drone_ulog_download_job(
    drone_ip: str,
    job_id: str,
    *,
    access_token: str,
) -> dict:
    return await _request_json(
        "DELETE",
        drone_ip,
        DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE.format(job_id=job_id),
        headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
        timeout=drone_ulog_proxy_timeout_seconds(),
    )


async def erase_all_drone_ulogs(drone_ip: str) -> dict:
    return await _request_json(
        "POST",
        drone_ip,
        DRONE_ULOG_ERASE_ALL_ROUTE,
        timeout=drone_ulog_proxy_timeout_seconds(),
    )


async def _bounded_stream_error_detail(response: httpx.Response) -> str:
    fallback = f"Aircraft log request failed with HTTP {response.status_code}"
    try:
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=4096):
            body.extend(chunk)
            if len(body) > 8192:
                return fallback
        detail = json.loads(body).get("detail")
        return detail[:2048] if isinstance(detail, str) else fallback
    except (ValueError, AttributeError, httpx.HTTPError):
        return fallback


async def open_drone_ulog_download_stream(
    drone_ip: str,
    job_id: str,
    *,
    access_token: str,
) -> tuple[httpx.AsyncClient, httpx.Response]:
    path = DRONE_ULOG_DOWNLOAD_CONTENT_ROUTE_TEMPLATE.format(job_id=job_id)
    try:
        hw_id = _configured_log_hardware(drone_ip)
        headers = _authenticated_ulog_headers("GET", drone_ip, path, {DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
                                              hw_id=hw_id)
    except (OSError, ValueError) as exc:
        raise DroneProxyNotSubmittedError(503, "Configured ULog target could not be read.") from exc
    client = httpx.AsyncClient(timeout=drone_ulog_proxy_timeout_seconds())
    try:
        node = _node_client(client, drone_ip, expected_hw_id=hw_id)
        request = client.build_request("GET", _build_drone_url(drone_ip, path), headers=headers)
        response = await node.send(request, stream=True)
    except (asyncio.CancelledError, DroneProxyNotSubmittedError):
        await client.aclose()
        raise
    except Exception as exc:
        await client.aclose()
        raise DroneProxyUnavailableError(str(exc)) from exc

    if response.status_code >= 400:
        try:
            # Error streams have not been read yet. Preserve the status even if
            # the node disconnects while sending its error body.
            detail = await _bounded_stream_error_detail(response)
        finally:
            try:
                await response.aclose()
            finally:
                await client.aclose()
        raise DroneProxyResponseError(response.status_code, detail)

    return client, response


def _download_job(payload: dict, *, expected_job_id: str | None = None) -> dict[str, Any]:
    raw_job = payload.get("job")
    if not isinstance(raw_job, dict):
        raise DroneProxyResponseError(502, "Drone returned an invalid ULog download job")
    job = dict(raw_job)
    job_id = str(job.get("job_id") or "").strip()
    if not job_id or not str(job.get("status") or "").strip():
        raise DroneProxyResponseError(502, "Drone returned an incomplete ULog download job")
    if expected_job_id is not None and job_id != expected_job_id:
        raise DroneProxyResponseError(502, "Drone returned a mismatched ULog download job")
    return job


def _enforce_ulog_size(size_value: Any, max_bytes: int) -> int:
    try:
        size_bytes = int(size_value or 0)
    except (TypeError, ValueError) as exc:
        raise DroneProxyResponseError(502, "Drone returned an invalid ULog size") from exc
    if size_bytes < 0:
        raise DroneProxyResponseError(502, "Drone returned an invalid ULog size")
    if size_bytes > max_bytes:
        raise DroneProxyResponseError(
            413,
            f"ULog exceeds MDS_ULOG_SUMMARY_MAX_BYTES ({max_bytes} bytes)",
        )
    return size_bytes


def _wait_for_download_job(
    drone_ip: str,
    job: dict[str, Any],
    *,
    deadline: float,
    max_bytes: int,
    access_token: str,
) -> dict[str, Any]:
    current = dict(job)
    job_id = str(current["job_id"])
    while True:
        _enforce_ulog_size(current.get("size_bytes"), max_bytes)
        status = str(current.get("status") or "").strip().lower()
        if status == "ready":
            return current
        if status not in {"queued", "downloading"}:
            detail = str(
                current.get("error")
                or f"ULog download job ended with status {status or 'unknown'}"
            )
            raise DroneProxyResponseError(502, detail)
        time.sleep(
            min(
                _ULOG_DOWNLOAD_POLL_INTERVAL_SECONDS,
                _remaining_summary_seconds(deadline),
            )
        )
        current = _download_job(
            _request_json_sync(
                "GET",
                drone_ip,
                DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE.format(job_id=job_id),
                headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
                timeout=_bounded_proxy_timeout(deadline),
            ),
            expected_job_id=job_id,
        )


async def _stream_reviewed_download_to_temp(binding, drone_ip, job_id, *, deadline, max_bytes, access_token):
    path = DRONE_ULOG_DOWNLOAD_CONTENT_ROUTE_TEMPLATE.format(job_id=job_id)
    headers = _authenticated_ulog_headers('GET', drone_ip, path,
        {DRONE_ULOG_JOB_TOKEN_HEADER: access_token}, hw_id=binding.policy.hw_id)
    temporary = None
    total = 0
    complete = False
    try:
        async with asyncio.timeout(_remaining_summary_seconds(deadline)):
            with tempfile.NamedTemporaryFile(prefix='mds-proxied-ulog-summary-', suffix='.ulg', delete=False) as handle:
                temporary = Path(handle.name)
                async with httpx.AsyncClient(timeout=_bounded_proxy_timeout(deadline)) as client:
                    node = NodeHttpClient(client, source=binding.source, port=binding.port,
                                          policy=binding.policy, paths=binding.paths)
                    async with node.stream('GET', _build_drone_url(drone_ip, path), headers=headers) as response:
                        if response.status_code >= 400:
                            raise DroneProxyResponseError(response.status_code,
                                f'ULog content download failed with HTTP {response.status_code}')
                        if response.headers.get('content-length'):
                            _enforce_ulog_size(response.headers['content-length'], max_bytes)
                        async for chunk in response.aiter_bytes():
                            _remaining_summary_seconds(deadline)
                            total += len(chunk)
                            _enforce_ulog_size(total, max_bytes)
                            handle.write(chunk)
        if total <= 0:
            raise DroneProxyResponseError(502, 'Drone returned an empty ULog download')
        complete = True
        return temporary, total
    except TimeoutError as exc:
        raise DroneProxyResponseError(504, "Timed out while downloading ULog") from exc
    finally:
        if temporary is not None and not complete:
            temporary.unlink(missing_ok=True)


def _stream_download_to_temp(
    drone_ip: str,
    job_id: str,
    *,
    deadline: float,
    max_bytes: int,
    access_token: str,
) -> tuple[Path, int]:
    binding = _node_client(None, drone_ip)
    if binding is not None:
        try:
            return asyncio.run(_stream_reviewed_download_to_temp(binding, drone_ip, job_id,
                deadline=deadline, max_bytes=max_bytes, access_token=access_token))
        except DroneProxyRequestError:
            raise
        except Exception as exc:
            raise DroneProxyUnavailableError(str(exc)) from exc
    temp_path: Path | None = None
    total_bytes = 0
    try:
        with tempfile.NamedTemporaryFile(
            prefix="mds-proxied-ulog-summary-",
            suffix=".ulg",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            with httpx.Client(timeout=_bounded_proxy_timeout(deadline)) as client:
                path = DRONE_ULOG_DOWNLOAD_CONTENT_ROUTE_TEMPLATE.format(
                    job_id=job_id
                )
                with client.stream(
                    "GET",
                    _build_drone_url(drone_ip, path),
                    headers=_authenticated_ulog_headers(
                        "GET",
                        drone_ip,
                        path,
                        {DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
                    ),
                ) as response:
                    if response.status_code >= 400:
                        raise DroneProxyResponseError(
                            response.status_code,
                            f"ULog content download failed with HTTP {response.status_code}",
                        )
                    content_length = response.headers.get("content-length")
                    if content_length:
                        _enforce_ulog_size(content_length, max_bytes)
                    for chunk in response.iter_bytes(chunk_size=_ULOG_STREAM_CHUNK_BYTES):
                        _remaining_summary_seconds(deadline)
                        total_bytes += len(chunk)
                        _enforce_ulog_size(total_bytes, max_bytes)
                        handle.write(chunk)
        if total_bytes <= 0:
            raise DroneProxyResponseError(502, "Drone returned an empty ULog download")
        return temp_path, total_bytes
    except DroneProxyRequestError:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise DroneProxyUnavailableError(str(exc)) from exc


def _delete_download_job_after_fallback(
    drone_ip: str,
    job_id: str,
    *,
    access_token: str,
) -> bool:
    try:
        _request_json_sync(
            "DELETE",
            drone_ip,
            DRONE_ULOG_DOWNLOAD_JOB_ROUTE_TEMPLATE.format(job_id=job_id),
            headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
            timeout=min(drone_ulog_proxy_timeout_seconds(), _ULOG_CLEANUP_TIMEOUT_SECONDS),
        )
        return True
    except DroneProxyResponseError as exc:
        if exc.status_code == 404:
            return True
        logger.warning("Failed to delete staged ULog job %s on %s: %s", job_id, drone_ip, exc)
    except DroneProxyRequestError as exc:
        logger.warning("Failed to delete staged ULog job %s on %s: %s", job_id, drone_ip, exc)
    return False


def _build_fallback_summary(
    parsed: dict[str, Any],
    *,
    job: dict[str, Any],
    log_id: int,
    staged_job_deleted: bool,
) -> dict[str, Any]:
    summary = dict(parsed)
    source = dict(summary.get("source") or {})
    source.update(
        source_kind="drone_staged_download_fallback",
        log_id=int(log_id),
        date_utc=job.get("date_utc"),
        size_bytes=int(job.get("size_bytes") or 0),
    )
    correlation = dict(summary.get("correlation") or {})
    evidence = dict(correlation.get("evidence") or {})
    evidence["target_drone_id"] = str(job.get("hw_id") or "") or None
    correlation["evidence"] = evidence
    summary.update(
        source=source,
        correlation=correlation,
        hw_id=str(job.get("hw_id") or ""),
        pos_id=job.get("pos_id"),
        log_id=int(log_id),
        staged_job_deleted=bool(staged_job_deleted),
        raw_content_included=False,
        timestamp=int(time.time() * 1000),
    )
    return summary


def _fetch_drone_ulog_summary_fallback(
    drone_ip: str,
    log_id: int,
    *,
    deadline: float,
) -> dict:
    max_bytes = _ulog_summary_max_bytes()
    job_id: str | None = None
    temp_path: Path | None = None
    summary: dict[str, Any] | None = None
    ready_job: dict[str, Any] | None = None
    deleted = False
    access_token = secrets.token_urlsafe(32)
    try:
        queued_job = _download_job(
            _request_json_sync(
                "POST",
                drone_ip,
                DRONE_ULOG_FILE_DOWNLOAD_ROUTE_TEMPLATE.format(log_id=int(log_id)),
                json_body={},
                headers={DRONE_ULOG_JOB_TOKEN_HEADER: access_token},
                timeout=_bounded_proxy_timeout(deadline),
            )
        )
        job_id = str(queued_job["job_id"])
        ready_job = _wait_for_download_job(
            drone_ip,
            queued_job,
            deadline=deadline,
            max_bytes=max_bytes,
            access_token=access_token,
        )
        temp_path, downloaded_bytes = _stream_download_to_temp(
            drone_ip,
            job_id,
            deadline=deadline,
            max_bytes=max_bytes,
            access_token=access_token,
        )
        ready_job["size_bytes"] = downloaded_bytes
        _remaining_summary_seconds(deadline, operation="starting ULog parser")
        try:
            summary = summarize_ulog_file_with_timeout(
                temp_path,
                source_metadata={
                    "source_kind": "drone_staged_download_fallback",
                    "log_id": int(log_id),
                    "date_utc": ready_job.get("date_utc"),
                    "size_bytes": downloaded_bytes,
                },
                max_bytes=max_bytes,
                timeout_seconds=_remaining_summary_seconds(
                    deadline,
                    operation="starting ULog parser",
                ),
            )
        except TimeoutError as exc:
            raise DroneProxyResponseError(504, str(exc)) from exc
        except UlogSummaryError as exc:
            raise DroneProxyResponseError(exc.http_status, str(exc)) from exc
        _remaining_summary_seconds(deadline, operation="parsing ULog")
        if not isinstance(summary, dict):
            raise DroneProxyResponseError(502, "ULog parser returned an invalid summary")
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        if job_id is not None:
            deleted = _delete_download_job_after_fallback(
                drone_ip,
                job_id,
                access_token=access_token,
            )

    if summary is None or ready_job is None:
        raise DroneProxyResponseError(502, "ULog fallback did not produce a summary")
    return _validate_ulog_summary_payload(
        _build_fallback_summary(
            summary,
            job=ready_job,
            log_id=int(log_id),
            staged_job_deleted=deleted,
        )
    )


class _LogFrames:
    MAX_BYTES = 1024 * 1024

    def __init__(self):
        self.lines, self.size = [], 0
        self.pending = bytearray()
        self.after_cr = False

    def append(self, line):
        if isinstance(line, bytes):
            line = line.decode('utf-8', errors='replace')
        if not line:
            value = '\n'.join(self.lines) + '\n\n' if self.lines else None
            self.lines, self.size = [], 0
            return value
        self.size += len(line.encode('utf-8')) + 1
        if self.size > self.MAX_BYTES:
            raise ValueError('Upstream log stream event exceeds the 1 MiB frame limit')
        self.lines.append(line)
        return None

    def feed(self, chunk):
        # Check unfinished lines as bytes arrive. aiter_lines buffers an entire
        # line first, which lets an unterminated frame grow beyond the limit.
        if self.after_cr and chunk.startswith(b'\n'):
            chunk = chunk[1:]
        if not chunk:
            return
        self.after_cr = chunk.endswith(b'\r')
        for line in chunk.splitlines(keepends=True):
            complete = line.endswith((b'\r', b'\n'))
            content = line.removesuffix(b'\n').removesuffix(b'\r') if complete else line
            if self.size + len(self.pending) + len(content) > self.MAX_BYTES:
                raise ValueError('Upstream log stream event exceeds the 1 MiB frame limit')
            self.pending.extend(content)
            if complete:
                frame = self.append(bytes(self.pending))
                self.pending.clear()
                if frame:
                    yield frame


def _log_stream_status(drone_id, frames, error=None):
    from mds_logging.streaming import encode_sse_event
    from mds_logging.watcher import LogStreamEvent
    if error is None:
        detail = {'reason': 'upstream_truncated' if frames.lines or frames.pending else 'upstream_closed',
                  'message': 'Selected log stream ended; reconnect to recover retained entries.'}
    else:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
        detail = {'reason': 'authorization_required' if status in {401, 403} else 'upstream_unavailable',
                  'status_code': status, 'message': str(error)[:512] or type(error).__name__}
    return encode_sse_event(LogStreamEvent('status', {'state': 'unavailable', 'coverage': 'unknown',
        'history_complete': False, 'drone_id': drone_id, **detail}))


def stream_drone_logs(drone_ip, drone_id, level=None, component=None, source=None, *, last_event_id=None):
    binding = _node_client(None, drone_ip)
    if binding is None:
        return _stream_drone_logs_primary(drone_ip, drone_id, level, component, source, last_event_id=last_event_id)

    async def stream():
        frames = _LogFrames()
        try:
            params = {name: value for name, value in (('level', level), ('component', component), ('source', source)) if value}
            headers = {'Accept-Encoding': 'identity'}
            if last_event_id:
                if len(last_event_id) > 128 or any(c in last_event_id for c in '\r\n\x00'):
                    raise ValueError('Invalid log stream replay cursor')
                headers['Last-Event-ID'] = last_event_id
            timeout = httpx.Timeout(connect=_TIMEOUT, read=30.0, write=_TIMEOUT, pool=_TIMEOUT)
            async with httpx.AsyncClient(timeout=timeout) as client:
                node = NodeHttpClient(client, source=binding.source, port=binding.port,
                                      policy=binding.policy, paths=binding.paths)
                async with node.stream('GET', _build_drone_url(drone_ip, '/api/logs/stream'),
                                       params=params, headers=headers) as response:
                    response.raise_for_status()
                    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                        raise ValueError('Upstream log stream must use identity encoding')
                    async for chunk in response.aiter_raw():
                        for frame in frames.feed(chunk):
                            yield frame
            yield _log_stream_status(drone_id, frames)
        except (GeneratorExit, asyncio.CancelledError):
            return
        except Exception as exc:
            yield _log_stream_status(drone_id, frames, exc)
    return stream()


def _stream_drone_logs_primary(
    drone_ip: str,
    drone_id: int,
    level: str | None = None,
    component: str | None = None,
    source: str | None = None,
    *,
    last_event_id: str | None = None,
):
    """Forward complete SSE frames, including identity and named coverage events.

    Read timeout bounds cancellation on older quiet peers; current nodes send
    transport heartbeats every 15 seconds. Proxy failures are stream status,
    never fabricated aircraft WARNING records.
    """
    from mds_logging.streaming import encode_sse_event
    from mds_logging.watcher import LogStreamEvent

    params: dict = {}
    if level:
        params["level"] = level
    if component:
        params["component"] = component
    if source:
        params["source"] = source
    try:
        request_options = {}
        if last_event_id:
            if len(last_event_id) > 128 or any(char in last_event_id for char in "\r\n\x00"):
                raise ValueError("Invalid log stream replay cursor")
            request_options["headers"] = {"Last-Event-ID": last_event_id}
        with httpx.Client(timeout=httpx.Timeout(connect=_TIMEOUT, read=30.0, write=_TIMEOUT, pool=_TIMEOUT)) as client:
            with client.stream(
                "GET",
                _build_drone_url(drone_ip, "/api/logs/stream"),
                params=params,
                **request_options,
            ) as resp:
                resp.raise_for_status()
                frames = _LogFrames()
                for line in resp.iter_lines():
                    frame = frames.append(line)
                    if frame:
                        yield frame
                yield _log_stream_status(drone_id, frames)
    except (GeneratorExit, asyncio.CancelledError):
        return
    except Exception as e:
        status_code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
        yield encode_sse_event(LogStreamEvent("status", {
            "state": "unavailable", "coverage": "unknown", "history_complete": False,
            "reason": "authorization_required" if status_code in {401, 403} else "upstream_unavailable",
            "drone_id": drone_id, "status_code": status_code,
            "message": str(e)[:512] or type(e).__name__,
        }))
