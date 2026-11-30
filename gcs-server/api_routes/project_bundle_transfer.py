"""Admin-only transfer of saved project copies, never live setup."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from uuid import UUID

from anyio import CapacityLimiter, WouldBlock, fail_after, open_file
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from src.project_data.bundles import MAX_ASSET_BYTES, BundleSizeLimit, export_project, import_project, verify_project_bundle
from src.project_data.contracts import identifier


# Browser upload is deliberately smaller than the offline maintenance path.
BROWSER_BUNDLE_BYTES = MAX_ASSET_BYTES
UPLOAD_IDLE_SECONDS = 90
_READ_FAILURES = (OSError, RuntimeError, sqlite3.Error)
_NO_STORE = {"Cache-Control": "no-store"}


def _request_id(value: str) -> str:
    try:
        if str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise HTTPException(status_code=422, detail="Invalid import reference.")


def _report(receipt: dict) -> dict:
    return {
        "project": {key: receipt[key] for key in ("project_id", "name")},
        "operational_adoption": False,
    }


def _review_existing(current, project_id: str, expected: str) -> dict | None:
    receipt = current.catalog.bundle_import_receipt(project_id)
    if receipt is None:
        return None
    if receipt["source_snapshot_digest"] != expected:
        raise HTTPException(status_code=409, detail="This import reference is already in use.")
    return _report(receipt)


def _check_bundle_tag(request: Request, expected_digest: str):
    tag = request.headers.get("If-Match")
    if tag is not None and tag != f'"bundle:{expected_digest}"':
        raise HTTPException(409, "Backup contents changed. Review the file again.", headers=_NO_STORE)


async def _upload(request: Request, path: Path) -> None:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/zip", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="Choose an exported MDS project ZIP.")
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 10 or int(length) > BROWSER_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="Project file is too large.")
    size = 0
    try:
        async with await open_file(path, "xb") as output:
            incoming = request.stream()
            while True:
                with fail_after(UPLOAD_IDLE_SECONDS):
                    chunk = await anext(incoming, None)
                if chunk is None:
                    break
                size += len(chunk)
                if size > BROWSER_BUNDLE_BYTES:
                    raise HTTPException(status_code=413, detail="Project file is too large.")
                await output.write(chunk)
    except TimeoutError:
        raise HTTPException(status_code=408, detail="Project upload timed out.") from None
    if not size:
        raise HTTPException(status_code=422, detail="Choose an exported MDS project ZIP.")


def _export(service, project_id: str, output: Path) -> None:
    try:
        export_project(service, project_id, output, max_archive_bytes=BROWSER_BUNDLE_BYTES)
    except BundleSizeLimit:
        raise HTTPException(status_code=413, detail="Use maintenance export for larger projects.") from None
    except LookupError:
        raise HTTPException(status_code=404, detail="Saved project not found.") from None
    except _READ_FAILURES + (ValueError,):
        raise HTTPException(status_code=503, detail="Could not download this saved project.") from None


def add_bundle_transfer_routes(router: APIRouter, *, actor, service) -> None:
    uploads = CapacityLimiter(2)
    downloads = CapacityLimiter(2)

    async def download_file(project_id: str, request: Request):
        actor(request)
        try:
            identifier(project_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid saved project.") from None
        try:
            downloads.acquire_nowait()
        except WouldBlock:
            raise HTTPException(status_code=429, detail="Downloads are busy. Try again shortly.") from None
        try:
            current = await run_in_threadpool(service)
            if current is None:
                raise HTTPException(status_code=404, detail="Saved project not found.")
            with TemporaryDirectory(prefix="mds-bundle-download-") as staging:
                output = Path(staging) / "project.zip"
                await run_in_threadpool(_export, current, project_id, output)
                yield output
        finally:
            downloads.release()

    @router.get("/{project_id}/bundle", response_class=Response, responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
    })
    async def download_bundle(output: Path = Depends(download_file, scope="request")):
        # Keep the verified archive and its capacity slot until transmission ends.
        return FileResponse(output, media_type="application/zip", filename="mds-project.zip", headers=_NO_STORE)

    @router.post("/import-preview", openapi_extra={"requestBody": {"required": True, "content": {
        "application/zip": {"schema": {"type": "string", "format": "binary"}},
    }}})
    async def preview_import(request: Request, response: Response):
        actor(request)
        try:
            uploads.acquire_nowait()
        except WouldBlock:
            raise HTTPException(429, "Imports are busy. Try again shortly.") from None
        try:
            with TemporaryDirectory(prefix="mds-bundle-review-") as staging:
                source = Path(staging) / "project.zip"
                await _upload(request, source)
                result = await run_in_threadpool(verify_project_bundle, source, max_total_asset_bytes=BROWSER_BUNDLE_BYTES,
                                                 workspace_preview=True)
            response.headers.update(_NO_STORE)
            return result
        except BundleSizeLimit:
            raise HTTPException(413, "Expanded backup exceeds the browser transfer limit.") from None
        except ValueError:
            raise HTTPException(422, "Choose a valid MDS project backup with a fleet plan.") from None
        except _READ_FAILURES:
            raise HTTPException(503, "The backup could not be reviewed.") from None
        finally:
            uploads.release()

    @router.get("/imports/{import_id}")
    def get_import(import_id: str, request: Request, response: Response):
        actor(request)
        project_id = _request_id(import_id)
        try:
            current = service()
            receipt = current.catalog.bundle_import_receipt(project_id) if current is not None else None
        except _READ_FAILURES + (ValueError,):
            raise HTTPException(status_code=503, detail="Saved projects could not be checked.",
                                headers=_NO_STORE) from None
        if receipt is None:
            raise HTTPException(status_code=404, detail="No saved copy found.", headers=_NO_STORE)
        _check_bundle_tag(request, receipt["source_snapshot_digest"])
        response.headers.update(_NO_STORE)
        return _report(receipt)

    @router.post("/imports/{import_id}", status_code=201, openapi_extra={
        "requestBody": {"required": True, "content": {"application/zip": {
            "schema": {"type": "string", "format": "binary"},
        }}},
    })
    async def save_import(import_id: str, request: Request):
        user = actor(request)
        project_id = _request_id(import_id)
        try:
            uploads.acquire_nowait()
        except WouldBlock:
            raise HTTPException(status_code=429, detail="Imports are busy. Try again shortly.") from None
        try:
            with TemporaryDirectory(prefix="mds-bundle-upload-") as staging:
                source = Path(staging) / "project.zip"
                await _upload(request, source)
                try:
                    verified = await run_in_threadpool(
                        verify_project_bundle, source, max_total_asset_bytes=BROWSER_BUNDLE_BYTES,
                    )
                except BundleSizeLimit:
                    raise HTTPException(413, "Expanded backup exceeds the browser transfer limit.") from None
                except ValueError:
                    raise HTTPException(status_code=422, detail="Choose a valid MDS project export.") from None
                _check_bundle_tag(request, verified["source_snapshot_digest"])
                current = await run_in_threadpool(service, create=True)
                if current is None:
                    raise HTTPException(status_code=503, detail="Saved projects could not be opened.")
                expected = verified["source_snapshot_digest"]
                existing = await run_in_threadpool(_review_existing, current, project_id, expected)
                if existing is not None:
                    return existing
                try:
                    saved = await run_in_threadpool(
                        import_project, current, source, actor=user, expected_snapshot_digest=expected,
                        new_project_id=project_id,
                    )
                except sqlite3.IntegrityError as exc:
                    if getattr(exc, "sqlite_errorcode", None) not in {
                        sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY, sqlite3.SQLITE_CONSTRAINT_UNIQUE,
                    }:
                        raise
                    existing = await run_in_threadpool(_review_existing, current, project_id, expected)
                    if existing is not None:
                        return existing
                    raise HTTPException(status_code=409, detail="This import reference is already in use.") from None
                return _report(saved["project"])
        except _READ_FAILURES + (ValueError,):
            raise HTTPException(status_code=503, detail="Import could not be confirmed. Check saved projects.") from None
        finally:
            uploads.release()
