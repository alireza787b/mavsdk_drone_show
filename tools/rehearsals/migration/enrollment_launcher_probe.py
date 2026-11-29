"""Run the documented production backend launcher and inspect its loopback API."""

import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time


PORT = 5030
CANDIDATES = "/api/v1/fleet/candidates"


def _request(method, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    body = json.dumps(payload) if payload is not None else None
    try:
        connection.request(method, path, body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read()
        assert response.status == 200, (method, path, response.status, raw)
        return json.loads(raw)
    finally:
        connection.close()


def _wait_for_health(server):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and server.poll() is None:
        try:
            health = _request("GET", "/api/v1/system/health")
        except OSError:
            time.sleep(0.1)
        else:
            assert health["status"] == "ok"
            return health
    raise AssertionError(f"GCS did not become healthy, launcher status: {server.poll()}")


def main():
    software, backing, phase, scratch, host_network, raw_payload = sys.argv[1:]
    software = Path(software)
    scratch = Path(scratch)
    runtime = software / "runtime_data"
    network = os.readlink("/proc/self/ns/net")
    interfaces = [name for _, name in socket.if_nameindex()]
    assert network != host_network and interfaces == ["lo"]
    assert os.statvfs(software).f_flag & os.ST_RDONLY
    assert not os.statvfs(runtime).f_flag & os.ST_RDONLY
    assert runtime.samefile(backing)
    assert not (software / ".git").exists()

    launcher = "gcs-server/start_gcs_server.sh"
    with (scratch / f"{phase}.log").open("w") as log:
        server = subprocess.Popen(
            ["/bin/bash", launcher, "production", str(PORT)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            health = _wait_for_health(server)
            result = _request("GET", f"{CANDIDATES}?include_inactive=true")
            assert result["runtime_mode_filter"] == "real"
            candidates = {entry["candidate_id"]: entry for entry in result["candidates"]}
            payload = json.loads(raw_payload)
            announced = _request("POST", f"{CANDIDATES}/announce", payload) if payload else None
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
    assert server.returncode == 0, server.returncode
    print(json.dumps({
        "launcher": f"{launcher} production {PORT}",
        "network_namespace": network,
        "interfaces": interfaces,
        "software_read_only": True,
        "runtime_writable": True,
        "bound_runtime": str(runtime),
        "backing_path": backing,
        "launcher_exit_status": server.returncode,
        "health": health,
        "candidates": candidates,
        "announced": announced,
    }))


if __name__ == "__main__":
    main()
