"""Authenticated station recovery requests for the fixed installed worker."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from anyio import fail_after, open_file
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from api_routes.project_request_body import parse_project_json
from auth_runtime import require_admin_request
from src.gcs_api_routes import GCS_STATION_RECOVERY_ROUTE
from src.project_data import station_recovery as recovery
from src.project_data.station_files import sync_directory
from src.project_data.station_recovery_inventory import installation_inventory


class _RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BackupRequest(_RecoveryRequest):
    recipient: str | None = Field(default=None, max_length=80)
    request_id: str | None = Field(default=None, max_length=36)


class VerifyRequest(_RecoveryRequest):
    identity: str = Field(max_length=2048, repr=False)
    sha256: str = Field(max_length=64)


class ApplyRequest(_RecoveryRequest):
    confirmed: bool


def _admin(request):
    auth = require_admin_request(request, detail="Admin access is required for protected station recovery.")
    if auth.get("kind") not in {"session", "bearer"}:
        raise HTTPException(403, "Sign in as an administrator to use protected station recovery.")


def _problem(exc, *, status=409):
    if isinstance(exc, recovery.RecoveryError):
        return HTTPException(status, str(exc), headers={"Cache-Control": "no-store"})
    return HTTPException(503, "Protected station recovery storage is unavailable.", headers={"Cache-Control": "no-store"})


def _systemd_active(unit):
    try:
        return subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", unit],
                              timeout=1, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _worker_ready():
    return _systemd_active("mds-station-recovery.path")


def create_station_recovery_router(*, code_root=None, config_path=None, worker_ready=None):
    router = APIRouter(prefix=GCS_STATION_RECOVERY_ROUTE, tags=["Station recovery"])
    code = Path(code_root or Path(__file__).resolve().parents[2]).resolve()
    check_installed_bundle = worker_ready is None
    installed_path_ready = worker_ready or _worker_ready
    expected_bundle = None
    if check_installed_bundle:
        try:
            expected_bundle = recovery.bundle_fingerprint(code)
        except (OSError, ValueError):
            pass

    def worker_problem():
        if check_installed_bundle and (expected_bundle is None or not recovery.installed_bundle_matches(expected_bundle)):
            return "Run the GCS installer to update the protected station recovery worker."
        if not installed_path_ready():
            return "Enable the installed systemd station recovery path."
        return None

    def require_worker():
        if problem := worker_problem():
            raise recovery.RecoveryError(problem)

    def config():
        return Path(config_path or os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env")).resolve()

    def mailbox():
        return recovery.RecoveryMailbox(recovery.spool_for(config()))

    def setup():
        return installation_inventory(code, config(), environ=os.environ)

    @router.get("")
    def status(request: Request, response: Response, request_id: str | None = None):
        auth = getattr(request.state, "mds_auth_context", None) or {}
        if auth.get("kind") == "disabled":
            response.headers["Cache-Control"] = "no-store"
            return {"available": False, "reason": "Sign in with dashboard authentication to use protected station recovery.",
                    "inventory": [], "operation": None}
        _admin(request)
        response.headers["Cache-Control"] = "no-store"
        box = mailbox()
        try:
            if request_id is not None:
                recovery.operation_id(request_id)
            _, items, external = setup()
            inventory = [item.view() for item in items] + external
            invalid = any(item["state"] in {"missing", "unsupported", "unavailable"} for item in inventory)
            problem = worker_problem()
            mailbox_available = box.available
            available = mailbox_available and problem is None
            if not mailbox_available:
                problem = problem or "The installed station recovery mailbox is unavailable."
            if invalid:
                problem = problem or "Check the listed inventory before capturing a backup."
            operation = box.state(request_id)
            if operation and operation["phase"] in {"preparing", "queued", "running", "uploading"}:
                age = time.time_ns() // 1_000_000 - operation["updated_at"]
                if (operation["phase"] in {"queued", "running"} and age > 30000 and not available
                        and not _systemd_active("mds-station-recovery.service")):
                    operation = {**operation, "phase": "failed", "detail": "The installed recovery worker is inactive. Check the systemd recovery path."}
                elif operation["phase"] in {"preparing", "uploading"} and age > 120000:
                    try:
                        with box.locked():
                            actual = box.state()
                            if actual and actual["id"] == operation["id"] and actual["phase"] == operation["phase"]:
                                if actual["phase"] == "uploading":
                                    for partial in box.path.glob(f'.upload-{recovery.operation_id(actual["id"])}-*'):
                                        partial.unlink(missing_ok=True)
                                operation = box.update("failed", detail="The station recovery request was interrupted.")
                    except recovery.RecoveryError:
                        pass
            return {"available": available, "inventory": inventory, "operation": operation, "reason": problem}
        except (OSError, ValueError) as exc:
            detail = str(exc) if isinstance(exc, recovery.RecoveryError) else "Read the installed station recovery settings."
            return {"available": False, "inventory": [], "operation": None, "reason": detail}

    @router.post("/backup")
    def start_backup(data: BackupRequest, request: Request):
        _admin(request)
        box = mailbox()
        try:
            with box.locked():
                if data.request_id is not None and (current := box.state(recovery.operation_id(data.request_id))):
                    if current["kind"] != "backup":
                        raise recovery.RecoveryError("Recovery request ID is already in use.")
                    if current["phase"] != "preparing" or box.queue.exists():
                        return current
                else:
                    current = None
                _, items, _ = setup()
                require_worker()
                recovery.inventory_roots(items, capture=True)
                if data.recipient is not None:
                    recovery.recipient_key(data.recipient)
                state = current or box.new("backup", "preparing", data.request_id)
                try:
                    return box.enqueue(state["id"], "capture", recipient=data.recipient)
                except (OSError, ValueError):
                    if not box.queue.exists():
                        box.update("failed", detail="The installed backup worker could not be queued.")
                    raise
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.get("/{ident}/archive")
    def get_archive(ident: str, request: Request):
        _admin(request)
        box = mailbox()
        try:
            state = box.state(recovery.operation_id(ident))
            if not state or state["kind"] != "backup" or state["phase"] != "ready":
                raise recovery.RecoveryError("The protected backup is not ready.")
            path = box.artifact(ident)
            if not path.is_file() or path.is_symlink():
                raise recovery.RecoveryError("The protected backup file is unavailable.")
            return FileResponse(path, filename=f"mds-station-{ident}.tar.age", media_type="application/octet-stream",
                                headers={"Cache-Control": "no-store", "X-MDS-Archive-SHA256": state["sha256"]})
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.post("/{ident}/key")
    def get_key(ident: str, request: Request):
        _admin(request)
        box = mailbox()
        try:
            with box.locked():
                state = box.state(recovery.operation_id(ident))
                if not state or state["kind"] != "backup" or state["phase"] != "ready":
                    raise recovery.RecoveryError("The protected backup is not ready.")
                key = box.key(ident)
                if not key.is_file() or key.is_symlink() or key.stat().st_mode & 0o077:
                    raise recovery.RecoveryError("No generated recovery key is available. Use the separately kept identity.")
                with key.open("rb") as stream:
                    value = stream.read(2049).decode("ascii")
                recovery.private_identity(value)
                value = value.rstrip() + "\n# MDS archive SHA256: " + recovery.archive_digest(state["sha256"]) + "\n"
            return Response(value, media_type="application/octet-stream", headers={"Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="mds-station-{ident}.age-key.txt"'})
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.post("/restore")
    async def upload_restore(request: Request):
        _admin(request)
        box = mailbox()
        ident = request.headers.get("X-MDS-Request-ID")
        length = request.headers.get("content-length")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
            raise HTTPException(415, "Choose an encrypted station recovery archive.")
        if length and (not length.isascii() or not length.isdecimal() or len(length) > 12
                       or not 0 < int(length) <= recovery.MAX_ARCHIVE_BYTES):
            raise HTTPException(413, "The encrypted station recovery file exceeds the transfer limit.")
        try:
            with box.locked():
                if ident is not None and (current := box.state(recovery.operation_id(ident))):
                    if current["kind"] != "restore":
                        raise recovery.RecoveryError("Recovery request ID is already in use.")
                    return current
                if length and shutil.disk_usage(box.path).free < int(length):
                    raise HTTPException(507, "Insufficient space for the encrypted station archive.")
                require_worker()
                state = box.new("restore", "uploading", ident)
                fd, name = tempfile.mkstemp(prefix=f'.upload-{state["id"]}-', dir=box.path)
                os.close(fd)
                stage = Path(name)
                try:
                    size = 0
                    incoming = request.stream()
                    async with await open_file(stage, "wb") as stream:
                        while True:
                            with fail_after(90):
                                chunk = await anext(incoming, None)
                            if chunk is None:
                                break
                            size += len(chunk)
                            if size > recovery.MAX_ARCHIVE_BYTES:
                                raise HTTPException(413, "The encrypted station recovery file exceeds the transfer limit.")
                            await stream.write(chunk)
                    if not size or (length and size != int(length)):
                        raise HTTPException(422, "The encrypted station upload is incomplete.")
                    with stage.open("rb") as stream:
                        if stream.read(22) != b"age-encryption.org/v1\n":
                            raise HTTPException(422, "Choose an MDS age-encrypted station recovery archive.")
                        os.fsync(stream.fileno())
                    os.replace(stage, box.artifact(state["id"]))
                    sync_directory(box.path)
                    return box.update("uploaded", bytes_received=size, detail="Encrypted station archive received.")
                except BaseException:
                    box.update("failed", detail="Encrypted station upload did not finish.")
                    raise
                finally:
                    stage.unlink(missing_ok=True)
        except TimeoutError:
            raise HTTPException(408, "The encrypted station upload timed out.") from None
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.post("/{ident}/verify")
    async def verify_archive(ident: str, request: Request):
        _admin(request)
        box = mailbox()
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(413, "Recovery verification request is too large.")
            body.extend(chunk)
        data = parse_project_json(body, VerifyRequest, lambda _: HTTPException(422, "Enter the recovery key and trusted checksum."))
        try:
            with box.locked():
                state = box.state(recovery.operation_id(ident))
                if state and state.get("action") in {"verify", "apply"} and state["phase"] in {
                        "queued", "running", "verified", "restored"}:
                    return state
                retry_verify = state and state.get("action") == "verify" and state["phase"] == "failed"
                if (not state or box.state()["id"] != ident or state["kind"] != "restore"
                        or not (state["phase"] == "uploaded" or retry_verify)):
                    raise recovery.RecoveryError("Upload an encrypted station backup before verifying it.")
                require_worker()
                digest = recovery.archive_digest(data.sha256)
                stated = recovery.identity_digest(data.identity)
                if stated is not None and stated != digest:
                    raise recovery.RecoveryError("The checksum does not match the saved recovery key.")
                recovery.atomic_bytes(box.key(ident), recovery.private_identity(data.identity))
                try:
                    return box.enqueue(ident, "verify", digest=digest)
                except (OSError, ValueError):
                    if not box.queue.exists():
                        box.key(ident).unlink(missing_ok=True)
                    raise
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.post("/{ident}/apply")
    def apply_archive(ident: str, data: ApplyRequest, request: Request):
        _admin(request)
        box = mailbox()
        try:
            with box.locked():
                state = box.state(recovery.operation_id(ident))
                if state and state.get("action") == "apply" and state["phase"] in {"queued", "running", "restored", "failed"}:
                    return state
                if not data.confirmed or not state or box.state()["id"] != ident or state["phase"] != "verified":
                    raise recovery.RecoveryError("Verify the uploaded backup and confirm isolated station replacement.")
                require_worker()
                return box.enqueue(ident, "apply")
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    @router.post("/{ident}/discard")
    def discard_restore(ident: str, request: Request):
        _admin(request)
        box = mailbox()
        try:
            with box.locked():
                state = box.state()
                if not state or state["id"] != recovery.operation_id(ident) or state["kind"] != "restore":
                    raise recovery.RecoveryError("The station restore request changed.")
                if state["phase"] == "discarded" or state.get("action") == "discard" and state["phase"] in {"queued", "running"}:
                    return state
                if state["phase"] not in {"uploaded", "verified", "failed"} or box.queue.exists():
                    raise recovery.RecoveryError("Only a stopped, unapplied restore can be discarded.")
                if state["phase"] != "uploaded":
                    require_worker()
                    return box.enqueue(ident, "discard")
                box.artifact(ident).unlink(missing_ok=True)
                box.key(ident).unlink(missing_ok=True)
                return box.update("discarded", stage=None, detail="The unapplied recovery files were removed.")
        except (OSError, ValueError) as exc:
            raise _problem(exc) from None

    return router
