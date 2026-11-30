"""Guard SQLite show uploads before FastAPI can spool their multipart bodies."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette import formparsers

from api_routes import show_management


_STANDARD = "/api/v1/shows/skybrush/import"
_CUSTOM = "/api/v1/shows/custom/import?view=design"
_HEADERS = [(b"content-type", b"multipart/form-data; boundary=guarded")]
_PART = (
    b'--guarded\r\nContent-Disposition: form-data; name="file"; filename="show.csv"\r\n'
    b'Content-Type: text/csv\r\n\r\n' + b"x" * 128
)
_COMPLETE = _PART + b"\r\n--guarded--\r\n"


@pytest.fixture
def upload_app(monkeypatch):
    spools = []
    original_spool = formparsers.SpooledTemporaryFile

    def tracked_spool(*args, **kwargs):
        spool = original_spool(*args, **kwargs)
        spools.append(spool)
        return spool

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", tracked_spool)
    monkeypatch.setattr(formparsers.MultiPartParser, "spool_max_size", 32)
    monkeypatch.setattr("project_show_upload._MULTIPART_OVERHEAD_BYTES", 512)
    monkeypatch.setattr(show_management, "MAX_SHOW_ASSET_BYTES", 4096)
    monkeypatch.setattr(show_management, "MAX_CUSTOM_SHOW_BYTES", 2048)
    app = FastAPI()
    app.include_router(show_management.create_show_management_router(SimpleNamespace(active_station_store=object)))
    return app, spools


def _body_chunk(contents, *, more_body=False):
    return {"type": "http.request", "body": contents, "more_body": more_body}


async def _submit(app, target, receive, *, role="admin", headers=()):
    path, _, query = target.partition("?")
    messages = []

    async def send(message):
        messages.append(message)

    await app({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
        "headers": [*_HEADERS, *headers], "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 80),
        "state": {"mds_auth_context": {"role": role, "username": "test-upload"}},
    }, receive, send)
    return next(message["status"] for message in messages if message["type"] == "http.response.start")


async def _unexpected_read():
    pytest.fail("The upload request body was read before admission")


@pytest.mark.parametrize(("target", "limit"), ((_STANDARD, 4608), (_CUSTOM, 2560)))
async def test_project_upload_role_and_declared_size_are_checked_before_body(upload_app, target, limit):
    app, spools = upload_app
    oversized = [(b"content-length", str(limit + 1).encode())]
    assert await _submit(app, target, _unexpected_read, role="operator", headers=oversized) == 403
    assert await _submit(app, target, _unexpected_read, headers=oversized) == 413
    assert not spools


async def test_unscoped_custom_request_does_not_read_multipart(upload_app):
    app, spools = upload_app
    assert await _submit(app, _CUSTOM.partition("?")[0], _unexpected_read) == 428
    assert not spools


@pytest.mark.parametrize(("target", "limit"), ((_STANDARD, 4608), (_CUSTOM, 2560)))
@pytest.mark.parametrize("declared", (None, b"1024"))
async def test_stream_limit_closes_partial_spool_even_with_missing_or_short_length(upload_app, target, limit, declared):
    app, spools = upload_app
    chunks = iter([_body_chunk(_PART, more_body=True), _body_chunk(b"x" * limit)])

    async def receive():
        return next(chunks)

    headers = [] if declared is None else [(b"content-length", declared)]
    assert await _submit(app, target, receive, headers=headers) == 413
    assert len(spools) == 1 and spools[0]._rolled and spools[0].closed

    async def valid_form():
        return _body_chunk(_COMPLETE)

    assert await _submit(app, target, valid_form) == 428
    assert len(spools) == 2 and spools[-1].closed


@pytest.mark.parametrize("interruption", ("disconnect", "cancel", "timeout"))
async def test_project_upload_releases_partial_files_on_interruption(upload_app, monkeypatch, interruption):
    app, spools = upload_app
    monkeypatch.setattr("project_show_upload._UPLOAD_IDLE_SECONDS", 0.05)
    first, parser_waiting, finish = True, asyncio.Event(), asyncio.Event()

    async def interrupted_body():
        nonlocal first
        if first:
            first = False
            return _body_chunk(_PART, more_body=True)
        parser_waiting.set()
        await finish.wait()
        return {"type": "http.disconnect"}

    request = asyncio.create_task(_submit(app, _CUSTOM, interrupted_body))
    try:
        await asyncio.wait_for(parser_waiting.wait(), timeout=5)
        assert len(spools) == 1 and spools[0]._rolled and not spools[0].closed
        assert await _submit(app, _STANDARD, _unexpected_read) == 429
        if interruption == "disconnect":
            finish.set()
            assert await request == 400
        elif interruption == "cancel":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            assert await request == 408
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
    assert spools[0].closed

    async def valid_form():
        return _body_chunk(_COMPLETE)

    assert await _submit(app, _CUSTOM, valid_form) == 428
    assert spools[-1].closed
