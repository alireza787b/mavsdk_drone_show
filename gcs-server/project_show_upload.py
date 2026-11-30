"""Bound the SQLite show uploads before FastAPI validates their form fields."""

import threading

from anyio import CancelScope, fail_after
from fastapi import HTTPException
from fastapi.routing import APIRoute
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from project_show import project_show_actor, uses_project_shows


_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_UPLOAD_IDLE_SECONDS = 90
# One admitted body across both show routes, including the spooled multipart
# file and the request worker's staged copy. File-backed routes retain their parser.
_PROJECT_SHOW_UPLOAD = threading.Lock()


def _check_content_length(request, maximum):
    lengths = request.headers.getlist("content-length")
    if not lengths:
        return
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
        raise HTTPException(400, "Invalid show upload Content-Length.")
    length = lengths[0].lstrip("0") or "0"
    if len(length) > len(str(maximum)) or int(length) > maximum:
        raise HTTPException(413, "The show upload exceeds the request size limit.")


async def _bounded_stream(request, maximum):
    incoming = request.stream()
    size = 0
    while True:
        try:
            with fail_after(_UPLOAD_IDLE_SECONDS):
                chunk = await anext(incoming, None)
        except TimeoutError:
            raise HTTPException(408, "The show upload timed out.") from None
        if chunk is None:
            return
        size += len(chunk)
        if size > maximum:
            raise HTTPException(413, "The show upload exceeds the request size limit.")
        yield chunk


async def _read_form(request, maximum):
    media_type, _ = parse_options_header(request.headers.get("content-type"))
    if media_type != b"multipart/form-data":
        raise HTTPException(415, "Choose a show file using multipart/form-data.")
    parser = MultiPartParser(
        request.headers, _bounded_stream(request, maximum),
        max_files=1, max_fields=3, max_part_size=_MULTIPART_OVERHEAD_BYTES,
    )
    parsed = False
    try:
        form = await parser.parse()
        parsed = True
        return form
    except (MultiPartException, FormParserError):
        raise HTTPException(400, "Invalid show upload form.") from None
    except ClientDisconnect:
        raise HTTPException(400, "The show upload was interrupted.") from None
    finally:
        if not parsed:
            # Starlette 1.3.1 only closes these files for its own multipart
            # errors and OSError, so also handle byte limits and cancellation.
            for spool in parser._files_to_close_on_error:
                if not spool.closed:
                    spool.close()


def project_show_upload_route(deps, *, max_file_bytes, require_design_view=False):
    """Create a route override with the ordinary FastAPI multipart contract."""
    maximum = max_file_bytes + _MULTIPART_OVERHEAD_BYTES

    class ProjectShowUploadRoute(APIRoute):
        def get_route_handler(self):
            handle = super().get_route_handler()

            async def upload(request):
                if not uses_project_shows(deps):
                    return await handle(request)
                project_show_actor(request)
                if require_design_view and request.query_params.get("view", "station") == "station":
                    raise HTTPException(428, "Review the current project Custom Show before importing.")
                _check_content_length(request, maximum)
                if not _PROJECT_SHOW_UPLOAD.acquire(blocking=False):
                    raise HTTPException(429, "Another show upload is in progress. Try again shortly.")
                form = None
                try:
                    # Seed Starlette's form cache. FastAPI validates the same
                    # file/field values as an ordinary multipart request.
                    form = await _read_form(request, maximum)
                    request._form = form
                    return await handle(request)
                finally:
                    try:
                        if form is not None:
                            with CancelScope(shield=True):
                                await form.close()
                    finally:
                        _PROJECT_SHOW_UPLOAD.release()

            return upload

    return ProjectShowUploadRoute
