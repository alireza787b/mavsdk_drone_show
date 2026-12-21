"""
GCS Log API Router — REST + SSE endpoints for log access.

Endpoints:
  GET  /api/logs/sources                  — registered components
  GET  /api/logs/sessions                 — list GCS sessions
  GET  /api/logs/sessions/{session_id}    — retrieve session content
  GET  /api/logs/stream                   — real-time SSE stream
  POST /api/logs/frontend                 — receive frontend error reports

Reference: docs/guides/logging-system.md
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, HTTPException, Path as ApiPath, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from mds_logging.api_schemas import (
    FrontendLogReportRequest,
    LogConfigUpdateRequest,
    LogExportRequest,
    LogSessionContentResponse,
    LogSessionsResponse,
    LogSourcesResponse,
    LogStatusResponse,
    OnboardUlogDownloadJobResponse,
    OnboardUlogDownloadRequest,
    OnboardUlogEraseAllResponse,
    OnboardUlogJobDeleteResponse,
    OnboardUlogListResponse,
    OnboardUlogPolicyResponse,
    OnboardUlogSummaryResponse,
    RetainedUlogSummaryResponse,
)
from mds_logging.registry import get_registry
from mds_logging.session import list_sessions
from mds_logging.session_query import LogQueryError, read_session_page
from mds_logging.watcher import get_watcher, LogWatcher
from mds_logging.constants import get_log_dir
from mds_logging import get_logger
from ulog_download_requests import (
    UlogDownloadCreateResponse, UlogDownloadRequestReceipt, get_ulog_download_requests,
)
from src.ulog_request_receipts import UlogRequestConflict, UlogRequestStorageError

logger = get_logger("log_api")

DEFAULT_ULOG_UPLOAD_SUMMARY_MAX_BYTES = 64 * 1024 * 1024


def _actor_ulog_copy(request: Request, drone_id: int, job_id: str):
    from ulog_copies import get_ulog_copies
    from ulog_job_handles import require_raw_ulog_actor, resolve_ulog_job_handle

    copies = get_ulog_copies()
    if job_id.startswith("copy-"):
        owner = require_raw_ulog_actor(request, account_scope=True)
        key, metadata = copies.owned_copy(job_id, owner, drone_id)
        return copies, key, metadata["expires_at"]
    owner = require_raw_ulog_actor(request)
    resolved = resolve_ulog_job_handle(job_id, drone_id=drone_id, owner_fingerprint=owner)
    return copies, copies.key(owner, drone_id, resolved.node_job_id), resolved.expires_at_ms


def create_log_router(
    log_dir: str | None = None,
    watcher: LogWatcher | None = None,
    puller=None,
) -> APIRouter:
    """Create the log API router. Accepts overrides for testing."""

    _log_dir = log_dir or get_log_dir()
    _watcher = watcher or get_watcher()
    _puller = puller  # BackgroundLogPuller instance (injected from app_fastapi)

    router = APIRouter(prefix="/api/logs", tags=["Logs"])

    def _ulog_upload_summary_max_bytes() -> int:
        raw = os.getenv("MDS_ULOG_UPLOAD_SUMMARY_MAX_BYTES")
        try:
            value = int(raw) if raw is not None else DEFAULT_ULOG_UPLOAD_SUMMARY_MAX_BYTES
        except (TypeError, ValueError):
            value = DEFAULT_ULOG_UPLOAD_SUMMARY_MAX_BYTES
        return max(1, value)

    @router.get("/sources", response_model=LogSourcesResponse)
    async def get_sources():
        """List all registered log source components."""
        return {"components": get_registry()}

    @router.get("/sessions", response_model=LogSessionsResponse)
    async def get_sessions():
        """List GCS log sessions, newest first."""
        sessions = await asyncio.to_thread(list_sessions, _log_dir)
        return {"sessions": sessions}

    @router.get("/sessions/{session_id}", response_model=LogSessionContentResponse)
    async def get_session(
        session_id: str,
        level: Optional[str] = None,
        component: Optional[str] = None,
        limit: int = Query(500, ge=1, le=2000),
        offset: int = Query(0, ge=0, le=100000),
        since: Optional[str] = None,
        until: Optional[str] = None,
        search: Optional[str] = Query(None, max_length=256),
        cursor: Optional[str] = Query(None, max_length=4096),
    ):
        """Retrieve filtered JSONL content from a GCS log session."""
        try:
            page = await asyncio.to_thread(read_session_page, _log_dir, session_id,
                level=level, component=component, limit=limit, offset=offset,
                since=since, until=until, search=search, cursor=cursor)
        except LogQueryError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        if page is None:
            raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
        return page

    @router.get("/stream")
    async def stream_logs(
        request: Request,
        level: Optional[str] = None,
        component: Optional[str] = None,
        source: Optional[str] = None,
        drone_id: Optional[int] = None,
    ):
        """Stream GCS logs in real-time via SSE."""
        from mds_logging.streaming import sse_log_stream
        return StreamingResponse(
            sse_log_stream(_watcher, last_event_id=request.headers.get("last-event-id"),
                           level=level, component=component, source=source, drone_id=drone_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/frontend", response_model=LogStatusResponse)
    async def receive_frontend_report(report: FrontendLogReportRequest):
        """Receive error/log reports from the React frontend."""
        level = report.level.upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise HTTPException(status_code=400, detail=f"Invalid log level: '{level}'")
        component = report.component or "frontend"
        msg = report.msg
        extra = report.extra
        fe_logger = get_logger(component)
        log_level = getattr(logging, level)
        fe_logger.log(log_level, msg, extra={"mds_extra": extra})
        return {"status": "received"}

    # --- Export endpoint ---

    @router.post("/export")
    async def export_sessions(request: LogExportRequest):
        """Export one or more sessions as JSONL or ZIP."""
        from log_exports import create_log_export
        return await create_log_export(request, log_dir=_log_dir)

    # --- Drone proxy endpoints ---

    @router.post("/drone/{drone_id}/export")
    async def export_drone_sessions(drone_id: int, request: LogExportRequest):
        """Export one or more sessions from a specific drone as JSONL or ZIP."""
        from log_exports import create_log_export
        from log_proxy import DroneProxyResponseError, resolve_drone_ip, fetch_drone_session_content
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        async def remote_page(session_id, **query):
            return await fetch_drone_session_content(ip, session_id, **query)
        try:
            return await create_log_export(request, drone_id=drone_id, remote_page=remote_page)
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/drone/{drone_id}/sessions", response_model=LogSessionsResponse)
    async def get_drone_sessions(drone_id: int):
        """List log sessions on a specific drone (proxied)."""
        from log_proxy import resolve_drone_ip, fetch_drone_sessions
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        result = await fetch_drone_sessions(ip)
        if result is None:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable")
        return result

    @router.get("/drone/{drone_id}/sessions/{session_id}", response_model=LogSessionContentResponse)
    async def get_drone_session(
        drone_id: int,
        session_id: str,
        level: Optional[str] = None,
        component: Optional[str] = None,
        limit: int = Query(500, ge=1, le=2000),
        offset: int = Query(0, ge=0, le=100000),
        since: Optional[str] = None,
        until: Optional[str] = None,
        search: Optional[str] = Query(None, max_length=256),
        cursor: Optional[str] = Query(None, max_length=4096),
    ):
        """Retrieve session content from a specific drone (proxied)."""
        from log_proxy import resolve_drone_ip, fetch_drone_session_content
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        from log_proxy import DroneProxyResponseError
        try:
            result = await fetch_drone_session_content(
                ip, session_id, level=level, component=component, limit=limit, offset=offset,
                since=since, until=until, search=search, cursor=cursor,
            )
        except LogQueryError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if result is None:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable")
        return result

    @router.get("/drone/{drone_id}/stream")
    async def stream_drone(
        request: Request,
        drone_id: int,
        level: Optional[str] = None,
        component: Optional[str] = None,
        source: Optional[str] = None,
    ):
        """Proxy real-time log stream from a specific drone via SSE."""
        from log_proxy import resolve_drone_ip, stream_drone_logs
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        return StreamingResponse(
            stream_drone_logs(ip, drone_id=drone_id, level=level, component=component,
                              source=source, last_event_id=request.headers.get("last-event-id")),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/drone/{drone_id}/ulog/policy", response_model=OnboardUlogPolicyResponse)
    async def get_drone_ulog_policy(drone_id: int):
        """Return the onboard ULog maintenance policy for a specific drone."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            fetch_drone_ulog_policy,
            resolve_drone_ip,
        )

        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            return await fetch_drone_ulog_policy(ip)
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/drone/{drone_id}/ulog/files", response_model=OnboardUlogListResponse)
    async def list_drone_ulog_files(drone_id: int):
        """List onboard PX4 ULog files for a specific drone."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            fetch_drone_ulog_files,
            resolve_drone_ip,
        )

        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            return await fetch_drone_ulog_files(ip)
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get(
        "/drone/{drone_id}/ulog/files/{log_id}/summary",
        response_model=OnboardUlogSummaryResponse,
    )
    async def summarize_drone_ulog_file_route(drone_id: int, log_id: int):
        """Return a derived, GCS-local summary for one onboard PX4 ULog."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            fetch_drone_ulog_summary,
            resolve_drone_ip,
        )

        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            return await fetch_drone_ulog_summary(ip, int(log_id))
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/ulog/summary", response_model=OnboardUlogSummaryResponse)
    async def summarize_uploaded_ulog_file_route(file: UploadFile = File(...)):
        """Return a derived local summary for an uploaded PX4 ULog file."""
        from mds_logging.ulog_analysis import (
            UlogSummaryError,
            summarize_ulog_file_async,
        )
        from src.ulog_proxy_policy import drone_ulog_summary_timeout_seconds

        filename = str(file.filename or "").strip()
        if filename and not filename.lower().endswith(".ulg"):
            raise HTTPException(status_code=400, detail="Only .ulg PX4 ULog files are accepted")

        max_bytes = _ulog_upload_summary_max_bytes()
        total_bytes = 0
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(prefix="mds-uploaded-ulog-summary-", suffix=".ulg", delete=False) as handle:
                temp_path = Path(handle.name)
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Uploaded ULog exceeds MDS_ULOG_UPLOAD_SUMMARY_MAX_BYTES ({max_bytes} bytes)",
                        )
                    handle.write(chunk)
            if total_bytes <= 0:
                raise HTTPException(status_code=400, detail="Uploaded ULog is empty")
            try:
                summary = await summarize_ulog_file_async(
                    temp_path,
                    source_metadata={
                        "log_id": 0,
                        "source_kind": "uploaded_file",
                        "size_bytes": total_bytes,
                    },
                    max_bytes=max_bytes,
                    timeout_seconds=drone_ulog_summary_timeout_seconds(),
                )
            except TimeoutError as exc:
                raise HTTPException(status_code=504, detail=str(exc)) from exc
            except UlogSummaryError as exc:
                raise HTTPException(
                    status_code=exc.http_status,
                    detail={"error": exc.code, "message": str(exc)},
                ) from exc
            summary.pop("raw_content_included", None)
            return OnboardUlogSummaryResponse(
                hw_id="uploaded",
                pos_id=None,
                log_id=0,
                staged_job_deleted=True,
                raw_content_included=False,
                timestamp=int(time.time() * 1000),
                **summary,
            )
        finally:
            await file.close()
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    @router.post(
        "/drone/{drone_id}/ulog/files/{log_id}/download",
        response_model=UlogDownloadCreateResponse,
    )
    async def create_drone_ulog_download_job_route(
        request: Request, drone_id: int = ApiPath(..., ge=0), log_id: int = ApiPath(..., ge=0),
        download_request: OnboardUlogDownloadRequest | None = None,
        gcs_copy: bool = False, expected_size: int | None = Query(None, ge=1),
        expected_date: str | None = Query(None, max_length=128),
    ):
        """Accept one actor-bound create attempt before any native staging."""
        from log_proxy import resolve_drone_ip
        from ulog_job_handles import require_raw_ulog_actor

        owner = require_raw_ulog_actor(request)
        body = download_request or OnboardUlogDownloadRequest()
        if body.request_id is None:
            body = body.model_copy(update={"request_id": uuid.uuid4().hex})
        ip = resolve_drone_ip(drone_id)
        try:
            service = await asyncio.to_thread(get_ulog_download_requests)
            return await service.create(
                owner, drone_id, log_id, ip, body, gcs_copy=gcs_copy,
                expected_size=expected_size, expected_date=expected_date,
                copy_owner=require_raw_ulog_actor(request, account_scope=True) if gcs_copy else None,
            )
        except UlogRequestConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except UlogRequestStorageError as exc:
            raise HTTPException(status_code=503, detail={
                "request_id": body.request_id, "creation_status": "unknown", "message": str(exc),
            }) from exc

    @router.get("/ulog/copies", response_model=list[UlogDownloadCreateResponse])
    async def list_verified_ulog_copies(request: Request, response: Response):
        """List retained GCS copies owned by the signed-in operator."""
        from ulog_copies import get_ulog_copies
        from ulog_job_handles import require_raw_ulog_actor

        response.headers["Cache-Control"] = "private, no-store"
        return get_ulog_copies().list_owner(require_raw_ulog_actor(request, account_scope=True))

    @router.get(
        "/drone/{drone_id}/ulog/download-requests/{request_id}",
        response_model=UlogDownloadRequestReceipt,
    )
    async def get_drone_ulog_download_request(
        request: Request, drone_id: int = ApiPath(..., ge=0),
        request_id: str = ApiPath(..., min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"),
    ):
        """Recover request metadata using native status lookup, never create replay."""
        from log_proxy import resolve_drone_ip
        from ulog_job_handles import require_raw_ulog_actor

        owner = require_raw_ulog_actor(request)
        try:
            service = await asyncio.to_thread(get_ulog_download_requests)
            receipt = await service.lookup(owner, drone_id, request_id, resolve_drone_ip(drone_id))
        except UlogRequestStorageError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if receipt is None:
            raise HTTPException(status_code=404, detail="ULog download request not found for this actor and aircraft")
        return receipt

    @router.get(
        "/drone/{drone_id}/ulog/downloads/{job_id}",
        response_model=OnboardUlogDownloadJobResponse,
    )
    async def get_drone_ulog_download_job(request: Request, drone_id: int, job_id: str, gcs_copy: bool = False):
        """Fetch status for a staged onboard ULog download job."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            fetch_drone_ulog_download_job,
            resolve_drone_ip,
        )
        from ulog_job_handles import (
            protect_ulog_job_payload,
            require_raw_ulog_actor,
            resolve_ulog_job_handle,
        )

        if gcs_copy:
            copies, key, _ = _actor_ulog_copy(request, drone_id, job_id)
            return {"job": copies.status(key), "timestamp": int(time.time() * 1000)}
        owner = require_raw_ulog_actor(request)
        resolved = resolve_ulog_job_handle(
            job_id,
            drone_id=drone_id,
            owner_fingerprint=owner,
        )
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            payload = await fetch_drone_ulog_download_job(
                ip,
                resolved.node_job_id,
                access_token=resolved.access_token,
            )
            return protect_ulog_job_payload(payload, handle=job_id)
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.delete(
        "/drone/{drone_id}/ulog/downloads/{job_id}",
        response_model=OnboardUlogJobDeleteResponse,
    )
    async def delete_drone_ulog_download_job_route(request: Request, drone_id: int, job_id: str, gcs_copy: bool = False):
        """Delete a staged onboard ULog download job and staged file."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            delete_drone_ulog_download_job as delete_job,
            resolve_drone_ip,
        )
        from ulog_job_handles import require_raw_ulog_actor, resolve_ulog_job_handle

        if gcs_copy:
            copies, key, expires_at = _actor_ulog_copy(request, drone_id, job_id)
            copies.delete(key, expires_at)
            return {"status": "deleted", "job_id": job_id, "timestamp": int(time.time() * 1000)}
        owner = require_raw_ulog_actor(request)
        resolved = resolve_ulog_job_handle(
            job_id,
            drone_id=drone_id,
            owner_fingerprint=owner,
        )
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            payload = await delete_job(
                ip,
                resolved.node_job_id,
                access_token=resolved.access_token,
            )
            return {**payload, "job_id": job_id}
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.api_route("/drone/{drone_id}/ulog/downloads/{job_id}/content", methods=["HEAD"], include_in_schema=False)
    @router.get("/drone/{drone_id}/ulog/downloads/{job_id}/content")
    async def download_drone_ulog_content(request: Request, drone_id: int, job_id: str, gcs_copy: bool = False):
        """Proxy staged onboard ULog file bytes from drone to browser."""
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            open_drone_ulog_download_stream,
            resolve_drone_ip,
        )
        from src.ulog_transfer_policy import (
            ulog_download_max_bytes,
            ulog_download_timeout_seconds,
        )
        from ulog_job_handles import require_raw_ulog_actor, resolve_ulog_job_handle

        if gcs_copy:
            from ulog_copies import VerifiedUlogResponse

            copies, key, _ = _actor_ulog_copy(request, drone_id, job_id)
            return VerifiedUlogResponse(copies.lease(key))
        owner = require_raw_ulog_actor(request)
        resolved = resolve_ulog_job_handle(
            job_id,
            drone_id=drone_id,
            owner_fingerprint=owner,
        )
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")

        try:
            client, upstream = await open_drone_ulog_download_stream(
                ip,
                resolved.node_job_id,
                access_token=resolved.access_token,
            )
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

        max_bytes = ulog_download_max_bytes()
        content_length = upstream.headers.get("content-length")
        if content_length:
            try:
                declared_size = int(content_length)
            except (TypeError, ValueError):
                declared_size = -1
            if declared_size < 0 or declared_size > max_bytes:
                await upstream.aclose()
                await client.aclose()
                raise HTTPException(
                    status_code=413,
                    detail=f"ULog content exceeds MDS_ULOG_DOWNLOAD_MAX_BYTES ({max_bytes} bytes)",
                )

        async def iter_content():
            total_bytes = 0
            deadline = time.monotonic() + ulog_download_timeout_seconds()
            try:
                async for chunk in upstream.aiter_bytes():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("ULog browser transfer exceeded its total deadline")
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise RuntimeError(
                            "ULog browser transfer exceeded MDS_ULOG_DOWNLOAD_MAX_BYTES"
                        )
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        response_headers = {}
        content_disposition = upstream.headers.get("content-disposition")
        if content_disposition:
            response_headers["Content-Disposition"] = content_disposition
        if content_length:
            response_headers["Content-Length"] = content_length

        return StreamingResponse(
            iter_content(),
            media_type=upstream.headers.get("content-type", "application/octet-stream"),
            headers=response_headers,
        )

    @router.get(
        "/drone/{drone_id}/ulog/downloads/{job_id}/summary",
        response_model=RetainedUlogSummaryResponse,
    )
    async def summarize_verified_ulog(request: Request, response: Response, drone_id: int, job_id: str):
        from log_proxy import _ulog_summary_max_bytes
        from mds_logging.ulog_analysis import UlogSummaryError, UlogSummaryTimeoutError, summarize_ulog_file_async
        from src.ulog_proxy_policy import drone_ulog_summary_timeout_seconds

        copies, key, _ = _actor_ulog_copy(request, drone_id, job_id)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            with copies.lease(key) as (path, meta):
                summary = await summarize_ulog_file_async(
                    path, max_bytes=_ulog_summary_max_bytes(), include_timeline=True,
                    timeout_seconds=drone_ulog_summary_timeout_seconds(),
                    source_metadata={"log_id": meta["log_id"], "date_utc": meta["date_utc"], "size_bytes": meta["size"]},
                )
                summary["companion_evidence"] = copies.evidence(key)
        except UlogSummaryError as exc:
            raise HTTPException(exc.http_status, str(exc)) from exc
        except UlogSummaryTimeoutError as exc:
            raise HTTPException(504, str(exc)) from exc
        return {
            **summary, "hw_id": str(drone_id), "pos_id": meta["pos_id"],
            "log_id": meta["log_id"], "timestamp": int(time.time() * 1000),
        }

    @router.post("/drone/{drone_id}/ulog/erase-all", response_model=OnboardUlogEraseAllResponse)
    async def erase_all_drone_ulogs_route(request: Request, drone_id: int):
        """Erase all onboard PX4 ULogs on a specific drone."""
        from auth_runtime import require_admin_request
        from log_proxy import (
            DroneProxyResponseError,
            DroneProxyUnavailableError,
            erase_all_drone_ulogs as erase_all,
            resolve_drone_ip,
        )

        require_admin_request(request)
        ip = resolve_drone_ip(drone_id)
        if ip is None:
            raise HTTPException(status_code=404, detail=f"Drone {drone_id} not found in config")
        try:
            return await erase_all(ip)
        except DroneProxyUnavailableError as exc:
            raise HTTPException(status_code=502, detail=f"Drone {drone_id} unreachable: {exc}") from exc
        except DroneProxyResponseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    # --- Runtime config toggle ---

    @router.post("/config", response_model=LogStatusResponse)
    async def update_log_config(config: LogConfigUpdateRequest):
        """Update runtime log configuration (e.g., background pull toggle)."""
        if _puller is not None and config.background_pull is not None:
            _puller.set_enabled(config.background_pull)
        return {"status": "updated"}

    return router
