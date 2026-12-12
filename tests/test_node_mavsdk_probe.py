"""MAVSDK installer probes must not start a vehicle connection or hang."""

import hashlib
import subprocess
from pathlib import Path

import pytest


LIBS = Path(__file__).resolve().parents[1] / "tools/mds_init_lib"


def run_probe(tmp_path, executable, check, *, version="", recorded_hash=""):
    binary = tmp_path / "mavsdk_server"
    binary.write_text("#!/bin/bash\n" + executable)
    binary.chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f"""
set -euo pipefail
MDS_INSTALL_DIR='{tmp_path}'
source '{LIBS / "mavsdk.sh"}'
source '{LIBS / "verify.sh"}'
log_step() {{ :; }}
log_success() {{ :; }}
log_error() {{ :; }}
state_get_value() {{
    case "$1" in
        mavsdk_version) printf '%s' '{version}';;
        mavsdk_sha256) printf '%s' '{recorded_hash}';;
    esac
}}
{check}
"""],
        capture_output=True, text=True, timeout=10, check=False,
    )


def test_help_probe_does_not_invoke_unsupported_version_or_open_transport(tmp_path):
    result = run_probe(tmp_path,
        '[[ "$#" == 1 && "$1" == --help ]] || exit 99\nexit 0\n',
        'verify_mavsdk_binary\nverify_mavsdk\n[[ "$(verify_get_result mavsdk)" == "PASS:CLI verified; version unrecorded" ]]')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("body", ['echo "loader error"; exit 1\n', 'sleep 20\n'])
def test_failure_or_hanging_probe_is_not_a_success(tmp_path, body):
    result = run_probe(tmp_path, body,
        'if verify_mavsdk; then exit 99; fi\n[[ "$(verify_get_result mavsdk)" == "FAIL:Executable CLI check failed" ]]')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("matches", [False, True])
def test_installed_version_is_reported_only_for_matching_binary_hash(tmp_path, matches):
    body = 'exit 99\n'  # A version lookup must not execute the binary at all.
    digest = hashlib.sha256(("#!/bin/bash\n" + body).encode()).hexdigest()
    expected = "v3.15.0" if matches else ""
    result = run_probe(tmp_path, body,
        f'[[ "$(get_installed_version)" == "{expected}" ]]',
        version="v3.15.0", recorded_hash=digest if matches else "wrong-hash")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("download_fails", [False, True])
def test_privileged_provisioning_inherits_readonly_dir_and_drops_only_probe(tmp_path, download_fails):
    install = tmp_path / "companion install"
    tools = install / "tools"
    tools.mkdir(parents=True)
    downloader = tools / "download_mavsdk_server.sh"
    downloader.write_text('''#!/bin/bash
set -euo pipefail
[[ -n "${MDS_INSTALL_DIR:-}" ]]
printf '%s\\n' "$@" > "$MDS_INSTALL_DIR/download-args"
printf '%s\\n' "${MDS_MAVSDK_PROBE_USER:-}" > "$MDS_INSTALL_DIR/probe-user"
''' + ("exit 47\n" if download_fails else '''mkdir -p "$MDS_INSTALL_DIR/runtime_data/mavsdk"
printf '%s\\n' '{"verified_server_version":"v3.15.0","compatibility":"pinned"}' > "$MDS_INSTALL_DIR/runtime_data/mavsdk/provenance.json"
printf 'binary fixture' > "$MDS_INSTALL_DIR/mavsdk_server"
'''))
    state = install / "state"
    result = subprocess.run(["bash", "-c", f'''
set -euo pipefail
readonly MDS_INSTALL_DIR='{install}'
source '{LIBS / "mavsdk.sh"}'
MDS_USER=fixture
sudo() {{
    [[ "$1" == -u && "$2" == fixture ]] || return 99
    shift 2
    printf '%s\\n' "$@" > '{install / "provision-user-args"}'
    "$@"
}}
install() {{ mkdir -p '{install / "runtime_data/mavsdk"}'; }}
MAVSDK_VERSION=v3.15.0
print_phase_header() {{ :; }}
log_success() {{ :; }}
is_dry_run() {{ return 1; }}
chown() {{
    [[ ! -e '{install / "probe-user"}' ]] || printf 'after-download\\n' >> '{install / "ownership-repair"}'
}}
state_set_value() {{ printf '%s=%s\\n' "$1" "$2" >> '{state}'; }}
run_mavsdk_phase
'''], capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == (1 if download_fails else 0), result.stderr
    assert not (install / "provision-user-args").exists()
    assert (install / "probe-user").read_text().strip() == "fixture"
    assert "after-download" in (install / "ownership-repair").read_text().splitlines()
    assert (install / "download-args").read_text().splitlines() == ["--version", "v3.15.0"]
    if download_fails:
        assert not state.exists()
        assert not (install / "mavsdk_server").exists()
    else:
        assert "mavsdk_compatibility=pinned\n" in state.read_text()


@pytest.mark.parametrize("linked_path", ["runtime_data", "runtime_data/mavsdk"])
def test_provisioning_does_not_change_redirected_runtime_storage(tmp_path, linked_path):
    install = tmp_path / "companion"
    target = tmp_path / "unrelated"
    install.mkdir()
    target.mkdir()
    protected = target / "keep"
    protected.write_text("unrelated data\n")
    link = install / linked_path
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    result = subprocess.run(["bash", "-c", f'''
set -euo pipefail
readonly MDS_INSTALL_DIR='{install}'
source '{LIBS / "mavsdk.sh"}'
MDS_USER=fixture
print_phase_header() {{ :; }}
log_error() {{ :; }}
is_dry_run() {{ return 1; }}
install() {{ echo unexpected-directory-change >&2; return 99; }}
run_mavsdk_phase
'''], capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 1, result.stderr
    assert "unexpected-directory-change" not in result.stderr
    assert link.is_symlink()
    assert protected.read_text() == "unrelated data\n"



def test_root_verification_runs_server_cli_as_companion_user(tmp_path):
    binary = tmp_path / "mavsdk_server"
    binary.write_text('#!/bin/bash\n[[ "$1" == --help ]]\n')
    binary.chmod(0o755)
    record = tmp_path / "probe"
    result = subprocess.run(["bash", "-c", f'''
set -euo pipefail
MDS_INSTALL_DIR='{tmp_path}'
MDS_USER=fixture
source '{LIBS / "mavsdk.sh"}'
id() {{ printf '0\\n'; }}
sudo() {{
    printf '%s\\n' "$@" > '{record}'
    [[ "$1" == -u && "$2" == fixture ]] || return 99
    shift 2
    "$@"
}}
verify_mavsdk_binary
'''], capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
    assert record.read_text().splitlines()[:3] == ["-u", "fixture", "timeout"]
