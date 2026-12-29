"""Local MAVSDK server custody for mission and node API processes."""

import asyncio
from dataclasses import astuple, dataclass, field, replace
import errno
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import threading
import time

import psutil

from src.async_stream_utils import managed_async_stream
from src.mavsdk_runtime import matches_udp_listener, udp_listen_url
from src.mavsdk_server_logging import drain_mavsdk_output


class MotionControlLease:
    """Exclusive movement ownership in the vehicle's network namespace."""

    def __init__(self, claim):
        self._claim = claim

    @classmethod
    def acquire(cls, grpc_port):
        claim = socket.socket(socket.AF_UNIX)
        try:
            claim.bind(f"\0mds-mavsdk-motion-{int(grpc_port)}")
        except OSError as exc:
            claim.close()
            if exc.errno == errno.EADDRINUSE:
                return None
            raise
        return cls(claim)

    def release(self):
        self._claim.close()


class MavsdkOwnershipLost(RuntimeError):
    """The originally verified SDK service can no longer be used."""


class MavsdkServerBusy(RuntimeError):
    """The configured SDK connection is already owned or cannot be verified."""


def _server_endpoints(grpc_port, udp_port):
    endpoints = (("tcp", int(grpc_port)), ("udp", int(udp_port)))
    if any(not 1 <= port <= 65535 for _, port in endpoints):
        raise ValueError("MAVSDK TCP and UDP ports must be in 1..65535")
    return endpoints


def _endpoint_inodes(protocol, port, *, verify_bind=False):
    """Inspect IPv4 and IPv6 sockets in this network namespace across users."""
    inodes = set()
    for filename in (protocol, protocol + "6"):
        try:
            lines = (Path("/proc/net") / filename).read_text().splitlines()
        except FileNotFoundError:
            if filename.endswith("6"):
                continue
            raise
        for line in lines[1:]:
            fields = line.split()
            host, local_port = fields[1].rsplit(":", 1)
            if int(local_port, 16) != port or (protocol == "tcp" and fields[3] != "0A"):
                continue
            if verify_bind and protocol == "udp":
                # udp_listen_url declares an unconnected IPv4 wildcard socket.
                if filename != "udp" or host != "00000000" or fields[2] != "00000000:0000":
                    continue
            if verify_bind and protocol == "tcp" and host not in {
                "00000000", "0100007F", "00000000000000000000000000000000",
                "0000000000000000FFFF00000100007F",
            }:
                continue
            inodes.add(fields[9])
    return inodes


def _process_socket_inodes(pid):
    inodes = set()
    for fd in (Path("/proc") / str(pid) / "fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            inodes.add(target[8:-1])
    return inodes


def _socket_ownership_ready(pid, endpoints):
    sockets = [_endpoint_inodes(*endpoint) for endpoint in endpoints]
    owned = _process_socket_inodes(pid)
    if any(inodes - owned for inodes in sockets):
        raise MavsdkServerBusy("MAVSDK listener in use by another process")
    return all(sockets) and all(_endpoint_inodes(*endpoint, verify_bind=True) & owned for endpoint in endpoints)


def _file_identity(path):
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino


def _start_ticks(pid):
    # The comm field in this Linux proc record can contain spaces and parentheses.
    stat = (Path("/proc") / str(pid) / "stat").read_text()
    return int(stat.rsplit(")", 1)[1].split()[19])


class OwnedMavsdkServer:
    """Keep the original child and its two namespace-scoped port claims until reaped."""

    def __init__(self, process, endpoints, claims, executable):
        self.process = process
        self.endpoints = endpoints
        self._claims = claims
        self._executable = executable
        self._stop_lock = threading.Lock()

    @property
    def pid(self):
        return self.process.pid

    def poll(self):
        return self.process.poll()

    def ready(self):
        if self.poll() is not None:
            raise RuntimeError("MAVSDK server exited before its listeners could be verified")
        if _file_identity(f"/proc/{self.pid}/exe") != self._executable:
            raise RuntimeError("MAVSDK child executable does not match the selected server")
        return _socket_ownership_ready(self.pid, self.endpoints)

    def require_ready(self):
        try:
            if self.ready():
                return
        except (RuntimeError, OSError) as exc:
            raise MavsdkOwnershipLost("The owned MAVSDK server is unavailable") from exc
        raise MavsdkOwnershipLost("MAVSDK server lost its TCP or UDP listener")

    def close(self, timeout=5.0):
        with self._stop_lock:
            if self.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=timeout)
            if self.poll() is not None:
                for claim in self._claims:
                    claim.close()
                self._claims.clear()


def spawn_mavsdk_server(binary, grpc_port, udp_port, *, logger=None, before_spawn=None):
    """Claim the connection before spawning and leave foreign listeners intact."""
    loop = asyncio.get_running_loop() if logger is not None else None
    endpoints = _server_endpoints(grpc_port, udp_port)
    claims = []
    try:
        # Abstract UNIX socket names are scoped by network namespace, across
        # service accounts. Closing the owner releases the claim after a crash.
        # Actual TCP/UDP inspection still catches services outside this contract.
        for protocol, port in endpoints:
            claim = socket.socket(socket.AF_UNIX)
            claims.append(claim)
            try:
                claim.bind(f"\0mds-mavsdk-{protocol}-{port}")
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    raise MavsdkServerBusy(f"MAVSDK {protocol.upper()} port {port} is in use") from exc
                raise
            if _endpoint_inodes(protocol, port):
                raise MavsdkServerBusy(f"MAVSDK {protocol.upper()} port {port} is in use")
        path = Path(binary).resolve(strict=True)
        executable = _file_identity(path)
        output = subprocess.PIPE if logger is not None else subprocess.DEVNULL
        if before_spawn is not None:
            before_spawn()
        process = subprocess.Popen(
            [str(path), "-p", str(grpc_port), udp_listen_url(udp_port)],
            stdout=output, stderr=output,
        )
    except BaseException:
        for claim in claims:
            claim.close()
        raise
    server = OwnedMavsdkServer(process, endpoints, claims, executable)
    if loop is not None:
        drain = drain_mavsdk_output(process, logger)
        try:
            loop.create_task(drain)
        except BaseException:
            drain.close()
            server.close()
            raise
    return server


async def launch_mission_mavsdk_server(binary, grpc_port, udp_port, *, timeout, logger):
    server = spawn_mavsdk_server(binary, grpc_port, udp_port, logger=logger)
    try:
        deadline = time.monotonic() + timeout
        while not server.ready():
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out verifying the local MAVSDK server listeners")
            await asyncio.sleep(0.05)
    except BaseException:
        server.close()
        raise
    return server


BORROW_SERVER_ENV = "MDS_BORROW_MAVSDK_SERVER_FD"


def _holds_claims(pid, endpoints):
    sockets = _process_socket_inodes(pid)
    claimed = set()
    names = {f"@mds-mavsdk-{protocol}-{port}" for protocol, port in endpoints}
    for line in Path("/proc/net/unix").read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) == 8 and fields[6] in sockets:
            claimed.add(fields[7])
    return names <= claimed


@dataclass(frozen=True)
class LeaderServerGrant:
    scheduler: int
    scheduler_birth: int
    controller: int
    controller_birth: int
    server: int
    server_birth: int

    def to_fd(self):
        """Pass a one-shot descriptor from the supervising scheduler."""
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, json.dumps(astuple(self)).encode())
        except BaseException:
            os.close(read_fd)
            raise
        finally:
            os.close(write_fd)
        return read_fd

    @classmethod
    def from_env(cls):
        inherited = os.environ.get(BORROW_SERVER_ENV)
        if inherited is None:
            return None
        try:
            fd = int(inherited)
            if fd < 3 or not stat.S_ISFIFO(os.fstat(fd).st_mode):
                raise ValueError("invalid leader descriptor")
            os.set_blocking(fd, False)
            try:
                payload = os.read(fd, 256)
            finally:
                os.close(fd)
            values = json.loads(payload)
            if not isinstance(values, list) or len(values) != 6 or any(type(v) is not int or v < 1 for v in values):
                raise ValueError("invalid leader descriptor")
            grant = cls(*values)
            if grant.scheduler != os.getppid():
                raise ValueError("leader grant is from a different scheduler")
            return grant
        except (OSError, ValueError, TypeError) as exc:
            raise MavsdkOwnershipLost("The approved leader MAVSDK server descriptor is invalid") from exc


def leader_server_grant(pid, grpc_port, udp_port, binary):
    """Authorize only the live controller's exact verified SDK child."""
    scheduler = os.getpid()
    try:
        controller = psutil.Process(pid)
        if controller.ppid() != scheduler or os.getsid(pid) != pid or os.getpgid(pid) != pid:
            raise MavsdkOwnershipLost("The MAVSDK leader controller does not belong to this scheduler")
        endpoints = _server_endpoints(grpc_port, udp_port)
        executable = _file_identity(binary)
        matches = []
        for child in controller.children():
            try:
                args = child.cmdline()
                if not matches_udp_listener(args, udp_port):
                    continue
                if not any(args[i:i + 2] == ["-p", str(grpc_port)] for i in range(len(args) - 1)):
                    continue
                grant = LeaderServerGrant(scheduler, _start_ticks(scheduler), pid, _start_ticks(pid),
                                          child.pid, _start_ticks(child.pid))
                BorrowedMavsdkServer(child.pid, grant=grant, endpoints=endpoints, executable=executable).require_ready()
                matches.append(grant)
            except (FileNotFoundError, ProcessLookupError, psutil.NoSuchProcess):
                continue
        if len(matches) == 1:
            return matches[0]
    except (OSError, ValueError, psutil.Error) as exc:
        raise MavsdkOwnershipLost("The approved leader MAVSDK server is unavailable") from exc
    raise MavsdkOwnershipLost("Could not verify the approved leader MAVSDK server")


@dataclass(frozen=True)
class BorrowedMavsdkServer:
    pid: int
    motion_lease: MotionControlLease | None = field(default=None, compare=False)
    grant: LeaderServerGrant | None = None
    endpoints: tuple = ()
    executable: tuple | None = None

    def require_ready(self):
        grant = self.grant
        try:
            if (grant is not None and _start_ticks(grant.scheduler) == grant.scheduler_birth
                    and _start_ticks(grant.controller) == grant.controller_birth
                    and psutil.Process(grant.controller).ppid() == grant.scheduler
                    and psutil.Process(self.pid).ppid() == grant.controller
                    and _start_ticks(self.pid) == grant.server_birth
                    and os.getpgid(self.pid) == grant.controller
                    and _file_identity(f"/proc/{self.pid}/exe") == self.executable
                    and _holds_claims(grant.controller, self.endpoints)
                    and _socket_ownership_ready(self.pid, self.endpoints)):
                return
        except (OSError, ValueError, RuntimeError, psutil.Error):
            pass
        raise MavsdkOwnershipLost("The approved leader MAVSDK server is unavailable")

    def release(self):
        if self.motion_lease is not None:
            self.motion_lease.release()


def borrow_mavsdk_server(grpc_port, udp_port, *, binary, grant=None, read_only=False):
    if grant is None:
        grant = LeaderServerGrant.from_env()
    if grant is None:
        return None

    if grant.scheduler != (os.getpid() if read_only else os.getppid()):
        raise MavsdkOwnershipLost("The approved leader MAVSDK server belongs to a different scheduler")
    executable = _file_identity(binary)
    match = BorrowedMavsdkServer(
        grant.server, grant=grant, endpoints=_server_endpoints(grpc_port, udp_port), executable=executable,
    )
    match.require_ready()
    if read_only:
        return match
    lease = MotionControlLease.acquire(grpc_port)
    if lease is None:
        raise MavsdkServerBusy("Another controller owns vehicle movement")
    try:
        match.require_ready()
    except BaseException:
        lease.release()
        raise
    return replace(match, motion_lease=lease)


def stop_mavsdk_server(server, timeout_sec=5.0):
    if isinstance(server, BorrowedMavsdkServer):
        server.release()
    elif server is not None:
        server.close(timeout=max(0.01, float(timeout_sec)))

async def verify_configured_sdk_vehicle(drone, config, *, timeout):
    """Compare explicit MAVLink source configuration with a passive SDK observation."""
    if not isinstance(config, dict) or "mav_sys_id" not in config:
        return
    value = config["mav_sys_id"]
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise MavsdkOwnershipLost("The configured MAVLink system ID is invalid")
    try:
        expected = int(value)
    except ValueError as exc:
        raise MavsdkOwnershipLost("The configured MAVLink system ID is invalid") from exc
    if not 1 <= expected <= 255:
        raise MavsdkOwnershipLost("The configured MAVLink system ID is invalid")
    try:
        async with asyncio.timeout(timeout), managed_async_stream(
            lambda: drone.mavlink_direct.message("HEARTBEAT"),
        ) as messages:
            async for message in messages:
                fields = json.loads(message.fields_json)
                # The PX4 output is component 1. Ignore client and payload
                # heartbeats even if they reuse the configured system ID.
                if message.component_id != 1 or fields.get("autopilot") != 12:
                    continue
                if message.system_id == expected:
                    return
                raise MavsdkOwnershipLost("MAVSDK observed a different PX4 system than configured")
    except TimeoutError as exc:
        raise MavsdkOwnershipLost("MAVSDK did not observe the configured PX4 system") from exc
    raise MavsdkOwnershipLost("MAVSDK closed the configured PX4 identity observation")

async def connect_to_owned_vehicle(drone, server, udp_port, config, *, timeout):
    """Bound gRPC setup and the first vehicle observation under the same deadline."""
    server.require_ready()
    async with asyncio.timeout(timeout):
        await drone.connect(system_address=udp_listen_url(udp_port))
        async with managed_async_stream(drone.core.connection_state) as states:
            async for state in states:
                if state.is_connected:
                    break
            else:
                raise RuntimeError("MAVSDK connection ended before PX4 was observed")
        await verify_configured_sdk_vehicle(drone, config, timeout=timeout)
    server.require_ready()
