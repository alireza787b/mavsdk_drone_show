"""Exercise local camera exchange without installed services or a flight process."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import struct
from uuid import uuid4

import pytest

from src import pixeagle_local as transport


pytestmark = pytest.mark.skipif(
    not hasattr(socket, "SO_PEERCRED") or os.getuid() == 0,
    reason="Linux non-root service credentials",
)


@pytest.fixture
def local_peer(monkeypatch):
    address = f"\0mds-pixeagle-test-{uuid4().hex}"
    monkeypatch.setattr(transport, "_SOCKET_ADDRESS", address)
    group = Path("/proc/self/cgroup").read_text().strip().removeprefix("0::")
    monkeypatch.setattr(
        transport, "_unit_snapshot",
        lambda *_: (os.getuid(), os.getpid() + 1, group, "1" * 32),
    )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.settimeout(2)
        server.bind(address)
        server.listen(1)
        yield server


def _reply(server, response):
    with server.accept()[0] as peer:
        peer.settimeout(2)
        with peer.makefile("rb") as stream:
            size, = struct.unpack("!I", stream.read(4))
            request = json.loads(stream.read(size))
            assert stream.read() == b""
        peer.sendall(response)
        return request


def _frame(body):
    return struct.pack("!I", len(body)) + body


def test_exchange_uses_one_request_and_response(local_peer):
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(_reply, local_peer, _frame(b'{"status":"pending"}'))
        assert transport.exchange({"operation": "describe"}) == {"status": "pending"}
        assert sent.result() == {"operation": "describe"}


@pytest.mark.parametrize("reply", [
    b"\x00\x00\x10\x01", _frame(b'{"status":1,"status":2}'),
    _frame(b'{"status":1e999}'), _frame(b'[]'), _frame(b'{"status":"ok"}') + b"x",
])
def test_exchange_rejects_malformed_or_extra_response(local_peer, reply):
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(_reply, local_peer, reply)
        with pytest.raises(transport.CameraLocalError):
            transport.exchange({"operation": "describe"})
        assert sent.result() == {"operation": "describe"}


def test_wrong_kernel_cgroup_receives_no_request(local_peer, monkeypatch):
    monkeypatch.setattr(
        transport, "_unit_snapshot",
        lambda *_: (os.getuid(), os.getpid(), "/system.slice/pixeagle.service", "1" * 32),
    )
    with pytest.raises(transport.CameraLocalError, match="Unexpected local camera pairing peer"):
        transport.exchange({"operation": "describe"})
    with local_peer.accept()[0] as peer:
        assert peer.recv(1) == b""


def test_stale_invocation_cannot_supply_a_result(local_peer, monkeypatch):
    group = Path("/proc/self/cgroup").read_text().strip().removeprefix("0::")
    snapshots = iter(
        (os.getuid(), os.getpid(), group, value * 32) for value in ("1", "2")
    )
    monkeypatch.setattr(transport, "_unit_snapshot", lambda *_: next(snapshots))
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(_reply, local_peer, _frame(b'{"status":"approved"}'))
        with pytest.raises(transport.CameraLocalError, match="Unexpected local camera pairing peer"):
            transport.exchange({"operation": "describe"})
        assert sent.result() == {"operation": "describe"}


def test_exchange_times_out_without_a_response(local_peer, monkeypatch):
    monkeypatch.setattr(transport, "_EXCHANGE_SECONDS", 0.1)
    with pytest.raises(transport.CameraLocalError):
        transport.exchange({"operation": "describe"})
    with local_peer.accept()[0] as peer:
        assert b'"operation":"describe"' in peer.recv(4096)


def test_unit_snapshot_checks_fixed_service_properties(monkeypatch):
    command_log = []

    def command(args, _deadline):
        command_log.append(args)
        return "\n".join((
            "Id=pixeagle.service", "LoadState=loaded", "ActiveState=active", "SubState=running",
            "User=1000", "MainPID=20", "ControlGroup=/system.slice/pixeagle.service",
            f"InvocationID={'a' * 32}",
        ))

    monkeypatch.setattr(transport, "_bounded_command", command)
    assert transport._unit_snapshot("pixeagle.service", 0) == (1000, 20, "/system.slice/pixeagle.service", "a" * 32)
    assert command_log[0][-2:] == ["--", "pixeagle.service"]
    assert command_log[0][:3] == ["/usr/bin/systemctl", "--system", "--no-pager"]
    with pytest.raises(transport.CameraLocalError):
        transport._unit_snapshot("coordinator.service", 0)
