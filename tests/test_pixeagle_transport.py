"""Use a disposable local certificate and actual sockets for camera HTTPS proof."""

import asyncio
import json
import socket
import ssl
import subprocess
from http import HTTPStatus
from uuid import uuid4

import pytest
import pytest_asyncio
from websockets.asyncio.server import serve

from pixeagle_transport import (
    CameraEndpoint, PixEagleUnavailable, camera_preview_socket, read_camera_context, read_camera_jpeg_config,
)


@pytest.fixture
def certificates(tmp_path):
    key = tmp_path / "key.pem"
    cert = tmp_path / "camera.pem"
    subprocess.run(
        ["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
         "-days", "1", "-subj", "/CN=camera.test", "-addext", "subjectAltName=DNS:camera.test",
         "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert, key)
    return server_tls, ssl.create_default_context(cafile=str(cert))


@pytest_asyncio.fixture
async def approved_dns(monkeypatch):
    loop = asyncio.get_running_loop()
    resolve = loop.getaddrinfo

    async def getaddrinfo(host, port, **kwargs):
        if host in {"camera.test", "wrong.test"}:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        return await resolve(host, port, **kwargs)

    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "valid", "address", "name", "untrusted", "redirect", "wrong_device", "oversize", "duplicate", "nil_runtime",
])
async def test_context_is_required_from_the_approved_tls_peer(case, certificates, approved_dns):
    server_tls, client_tls = certificates
    expected = uuid4()
    served_requests = []
    data = {"instance_id": str(uuid4() if case == "wrong_device" else expected),
            "runtime_id": str(uuid4()) if case != "nil_runtime" else "00000000-0000-0000-0000-000000000000",
            "capability": "camera.preview.v1"}

    async def serve(reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            served_requests.append(request)
            body = json.dumps(data).encode() if case != "oversize" else b" " * 16_385
            if case == "duplicate":
                body = b'{"instance_id": "unexpected", ' + body[1:]
            status = b"302 Found\r\nLocation: https://unapproved.test/other" if case == "redirect" else b"200 OK"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\nConnection: close\r\n"
                         + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0, ssl=server_tls) as server:
        port = server.sockets[0].getsockname()[1]
        endpoint = CameraEndpoint(
            "wrong.test" if case == "name" else "camera.test",
            port,
            ("192.0.2.3",) if case == "address" else ("127.0.0.1",),
        )
        options = {"instance_id": expected, "bearer": "test-preview-only",
                   "ssl_context": ssl.create_default_context() if case == "untrusted" else client_tls}
        if case == "valid":
            context = await read_camera_context(endpoint, **options)
            assert context.instance_id == expected
        else:
            with pytest.raises(PixEagleUnavailable):
                await read_camera_context(endpoint, **options)
    if case in {"address", "name", "untrusted"}:
        assert not served_requests
    else:
        assert len(served_requests) == 1
        request = served_requests[0].lower()
        assert request.startswith(b"get /pixeagle-api/api/v1/integration/context ")
        assert f"\r\nhost: camera.test:{port}\r\n".encode() in request
        assert b"\r\nauthorization: bearer test-preview-only\r\n" in request


@pytest.mark.asyncio
@pytest.mark.parametrize("rtc", [False, True])
@pytest.mark.parametrize("recording", [False, True])
async def test_preview_opts_into_optional_metadata_and_supports_legacy_responses(certificates, approved_dns, rtc, recording):
    tls, client_tls = certificates
    instance = uuid4()
    payload = {
        "capability": "camera.jpeg.v1", "instance_id": str(instance), "runtime_id": str(uuid4()),
        "video": {key: str(uuid4()) for key in ("stream_id", "stream_epoch", "source_epoch")},
    }
    requests = []

    async def serve_config(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        opt_in = b"\r\nx-pixeagle-preview-rtc: 1\r\n" in request.lower()
        source_opt_in = b"\r\nx-pixeagle-preview-source: 1\r\n" in request.lower()
        requests.append((opt_in, source_opt_in))
        response = dict(payload)
        if opt_in:
            response["rtc_codecs"] = ["vp8"]
        if recording:
            response["source_kind"] = "recording"
        body = json.dumps(response).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                     + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(serve_config, "127.0.0.1", 0, ssl=tls) as server:
        endpoint = CameraEndpoint("camera.test", server.sockets[0].getsockname()[1], ("127.0.0.1",))
        config = await read_camera_jpeg_config(endpoint, instance_id=instance, bearer="local-only", ssl_context=client_tls, rtc=rtc)
    assert requests == [(rtc, True)]
    assert config.rtc_codecs == (("vp8",) if rtc else ())
    assert config.source_kind == ("recording" if recording else None)
    assert "source_kind" not in config.frame_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [False, True])
@pytest.mark.parametrize("rtc", [False, True])
async def test_camera_websocket_does_not_redirect_with_a_preview_credential(certificates, approved_dns, redirect, rtc):
    tls, client_tls = certificates
    requests = []

    def handshake(connection, request):
        requests.append((request.path, request.headers["Authorization"], request.headers["Origin"]))
        if redirect:
            response = connection.respond(HTTPStatus.FOUND, "Different endpoint")
            response.headers["Location"] = "/another-camera"
            return response
        return None

    async def stream(connection):
        await connection.send("bound camera")

    async with serve(stream, "127.0.0.1", 0, ssl=tls, process_request=handshake) as server:
        port = server.sockets[0].getsockname()[1]
        endpoint = CameraEndpoint("camera.test", port, ("127.0.0.1",))
        origin = f"https://camera.test:{port}"
        options = {"bearer": "local-only", "origin": origin, "ssl_context": client_tls, "rtc": rtc}
        if redirect:
            with pytest.raises(PixEagleUnavailable):
                async with camera_preview_socket(endpoint, **options):
                    pytest.fail("A redirect opened an unreviewed route")
        else:
            async with camera_preview_socket(endpoint, **options) as camera:
                assert await camera.recv() == "bound camera"
        path = "/pixeagle-api/ws/webrtc_signaling" if rtc else "/pixeagle-api/ws/video_feed"
        assert requests == [(path, "Bearer local-only", origin)]
