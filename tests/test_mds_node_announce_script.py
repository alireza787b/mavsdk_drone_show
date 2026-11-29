import json
import os
import socketserver
import subprocess
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "tools" / "mds_node_announce.sh"
GIT_SYNC_SCRIPT = REPO_ROOT / "tools" / "update_repo_ssh.sh"


def write_identity_file(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "node_uuid": "node-abc",
                "runtime_mode": "real",
                "hw_id": 12,
                "hostname": "mds-drone-012",
                "role_hint": "spare",
                "repo_url": "https://github.com/example/customer-mds.git",
                "branch": "main-candidate",
                "bootstrap_version": "4.5.0",
                "bootstrap_status": "completed",
                "network_mode": "netbird",
                "primary_control_ip": "192.0.2.12",
                "mavlink_routing_mode": "mavlink_anywhere_managed",
                "mavlink_input_type": "uart",
                "mavlink_input_device": "/dev/ttyAMA0",
            }
        ),
        encoding="utf-8",
    )


def write_local_env(path: Path, *, gcs_api_url: str | None = None, gcs_ip: str | None = None) -> None:
    lines = ["MDS_HW_ID=12"]
    if gcs_api_url:
        lines.append(f"MDS_GCS_API_BASE_URL={gcs_api_url}")
    if gcs_ip:
        lines.append(f"MDS_GCS_IP={gcs_ip}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class AnnounceRequestHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        self.server.calls.append({
            "path": self.path, "body": json.loads(body), "authorization": self.headers.get("Authorization"),
        })
        payload = {
            "status": "ok",
            "message": "Candidate recorded",
            "candidate": {
                "candidate_id": "node-abc",
                "registration_state": "pending_operator_review",
            },
        }
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format, *args):  # pragma: no cover - test server noise
        return


class AnnounceTestServer(socketserver.TCPServer):
    allow_reuse_address = True


def run_server():
    server = AnnounceTestServer(("127.0.0.1", 0), AnnounceRequestHandler)
    server.calls = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def run_server_with_handler(handler_cls):
    server = AnnounceTestServer(("127.0.0.1", 0), handler_cls)
    server.calls = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def station_env(tmp_path, **overrides):
    env = os.environ.copy()
    for key in ("MDS_GCS_API_BASE_URL", "MDS_GCS_IP", "GCS_IP", "MDS_GCS_API_PORT", "MDS_GCS_API_TOKEN_FILE"):
        env.pop(key, None)
    return env | {
        "MDS_LOCAL_ENV_FILE": str(tmp_path / "local.env"),
        "MDS_GCS_ENV_FILE": str(tmp_path / "gcs.env"),
        "MDS_USER_ENV_FILE": str(tmp_path / "user.env"),
    } | overrides


def run_script(*args, env=None):
    return subprocess.run(
        ["bash", str(SCRIPT_PATH), *args],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_node_announce_dry_run_writes_report_and_derives_payload(tmp_path):
    identity_file = tmp_path / "node_identity.json"
    report_file = tmp_path / "announce_report.json"
    write_identity_file(identity_file)

    result = run_script(
        "--identity-file",
        str(identity_file),
        "--gcs-api-url",
        "http://127.0.0.1:5030",
        "--dry-run",
        "--report-json",
        str(report_file),
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["status"] == "dry_run"
    assert report["gcs_api_url"] == "http://127.0.0.1:5030"
    assert report["endpoint"].endswith("/api/v1/fleet/candidates/announce")
    assert report["payload"]["node_uuid"] == "node-abc"
    assert report["payload"]["runtime_mode"] == "real"
    assert report["payload"]["hw_id"] == 12
    assert "timestamp" in report["payload"]


def test_node_announce_posts_to_gcs_and_records_response(tmp_path):
    identity_file = tmp_path / "node_identity.json"
    report_file = tmp_path / "announce_report.json"
    write_identity_file(identity_file)
    server, thread = run_server()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        result = run_script(
            "--identity-file",
            str(identity_file),
            "--gcs-api-url",
            base_url,
            "--report-json",
            str(report_file),
        )
        assert result.returncode == 0, result.stderr
        assert len(server.calls) == 1
        assert server.calls[0]["path"] == "/api/v1/fleet/candidates/announce"
        assert server.calls[0]["body"]["hw_id"] == 12
        assert server.calls[0]["body"]["runtime_mode"] == "real"

        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert report["status"] == "ok"
        assert report["candidate_id"] == "node-abc"
        assert report["registration_state"] == "pending_operator_review"
        assert report["message"] == "Candidate recorded"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_node_announce_uses_local_env_api_url_when_not_passed(tmp_path):
    identity_file = tmp_path / "node_identity.json"
    local_env_file = tmp_path / "local.env"
    report_file = tmp_path / "announce_report.json"
    write_identity_file(identity_file)
    write_local_env(local_env_file, gcs_api_url="http://127.0.0.1:5999/api/v1")

    result = run_script(
        "--identity-file",
        str(identity_file),
        "--local-env",
        str(local_env_file),
        "--dry-run",
        "--report-json",
        str(report_file),
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["status"] == "dry_run"
    assert report["gcs_api_url"] == "http://127.0.0.1:5999"


@pytest.mark.parametrize(("file_contents", "env_values", "expected_base"), [
    (
        "MDS_GCS_API_BASE_URL='https://station.example/prefix/api/'\nMDS_GCS_IP=2001:db8::55\n",
        {"MDS_GCS_IP": "192.0.2.20"},
        "https://station.example/prefix",
    ),
    (
        "MDS_GCS_API_BASE_URL=https://old.example/api/v1\nMDS_GCS_IP=2001:db8::55\n",
        {"MDS_GCS_API_BASE_URL": "https://station.example/api/v1/"},
        "https://station.example",
    ),
    (
        "MDS_GCS_IP='2001:db8::55'\nMDS_GCS_API_PORT=5443\n",
        {},
        "http://[2001:db8::55]:5443",
    ),
    (
        "MDS_GCS_IP='[2001:db8::55]'\nMDS_GCS_API_PORT=5443\n",
        {"MDS_GCS_API_PORT": "6443"},
        "http://[2001:db8::55]:6443",
    ),
])
def test_candidate_announce_and_boot_status_share_station_url_precedence(tmp_path, file_contents, env_values, expected_base):
    identity = tmp_path / "node_identity.json"
    report = tmp_path / "announce_report.json"
    local_env = tmp_path / "local.env"
    write_identity_file(identity)
    local_env.write_text(file_contents)
    env = station_env(tmp_path, **env_values)

    announce = run_script(
        "--identity-file", str(identity), "--local-env", str(local_env), "--dry-run", "--report-json", str(report), env=env,
    )
    boot = subprocess.run(
        ["bash", "-c", 'source "$1"; LOG_FILE=/dev/null; load_runtime_env_files; resolve_gcs_boot_status_url',
         "bash", str(GIT_SYNC_SCRIPT)],
        env=env, text=True, capture_output=True, check=False,
    )

    assert announce.returncode == 0, announce.stderr
    assert boot.returncode == 0, boot.stderr
    assert json.loads(report.read_text())["endpoint"] == expected_base + "/api/v1/fleet/candidates/announce"
    assert boot.stdout.strip() == expected_base + "/api/v1/fleet/node-boot-status"


@pytest.mark.parametrize("use_process_overrides", [False, True])
def test_candidate_announce_and_boot_status_read_token_file_from_station_settings(tmp_path, use_process_overrides):
    identity = tmp_path / "node_identity.json"
    local_env = tmp_path / "local.env"
    token_file = tmp_path / "station token"
    token_file.write_text("test-bearer-token\r\n")
    sync_link = tmp_path / GIT_SYNC_SCRIPT.name
    sync_link.symlink_to(GIT_SYNC_SCRIPT)
    write_identity_file(identity)
    server, thread = run_server()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        local_env.write_text(f"MDS_HW_ID=12\nMDS_GCS_API_BASE_URL={base}/api/v1\nMDS_GCS_API_TOKEN_FILE='{token_file}'\n")
        env = station_env(tmp_path)
        expected_prefix = ""
        expected_token = "test-bearer-token"
        if use_process_overrides:
            expected_prefix = "/process"
            expected_token = "process-bearer-token"
            override_token_file = tmp_path / "process token"
            override_token_file.write_text(expected_token)
            env.update(
                MDS_GCS_API_BASE_URL=f"{base}{expected_prefix}/api/",
                MDS_GCS_API_TOKEN_FILE=str(override_token_file),
            )
        announce = run_script("--identity-file", str(identity), "--local-env", str(local_env), env=env)
        boot = subprocess.run(
            ["bash", "-c", 'source "$1"; LOG_FILE=/dev/null; load_runtime_env_files; post_node_boot_status starting test',
             "bash", str(sync_link)],
            env=env, text=True, capture_output=True, check=False,
        )

        assert announce.returncode == 0, announce.stderr
        assert boot.returncode == 0, boot.stderr
        assert [call["path"] for call in server.calls] == [
            f"{expected_prefix}/api/v1/fleet/candidates/announce", f"{expected_prefix}/api/v1/fleet/node-boot-status",
        ]
        assert [call["authorization"] for call in server.calls] == [f"Bearer {expected_token}"] * 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class DirectCandidateResponseHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        self.server.calls.append({"path": self.path, "body": json.loads(body)})
        payload = {
            "candidate_id": "node-abc",
            "registration_state": "pending_operator_review",
            "hw_id": "12",
        }
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format, *args):  # pragma: no cover - test server noise
        return


def test_node_announce_parses_direct_candidate_response_shape(tmp_path):
    identity_file = tmp_path / "node_identity.json"
    report_file = tmp_path / "announce_report.json"
    write_identity_file(identity_file)
    server, thread = run_server_with_handler(DirectCandidateResponseHandler)
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        result = run_script(
            "--identity-file",
            str(identity_file),
            "--gcs-api-url",
            base_url,
            "--report-json",
            str(report_file),
        )
        assert result.returncode == 0, result.stderr
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert report["status"] == "ok"
        assert report["candidate_id"] == "node-abc"
        assert report["registration_state"] == "pending_operator_review"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
