import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
NODE_INSTALLER = REPO_ROOT / "tools" / "install_mds_node.sh"
GCS_INSTALLER = REPO_ROOT / "tools" / "install_gcs.sh"
COMMON_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "common.sh"
NETWORK_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "network.sh"
REPO_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "repo.sh"
GCS_COMMON_LIB = REPO_ROOT / "tools" / "mds_gcs_init_lib" / "gcs_common.sh"
GCS_REPO_LIB = REPO_ROOT / "tools" / "mds_gcs_init_lib" / "gcs_repo.sh"
MAVLINK_SETUP_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "mavlink_setup.sh"
MAVSDK_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "mavsdk.sh"
SERVICES_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "services.sh"
PYTHON_ENV_LIB = REPO_ROOT / "tools" / "mds_init_lib" / "python_env.sh"
GIT_SYNC_SCRIPT = REPO_ROOT / "tools" / "update_repo_ssh.sh"
RECONCILE_CONNECTIVITY_SCRIPT = REPO_ROOT / "tools" / "reconcile_connectivity.sh"
RECONCILE_MAVLINK_SCRIPT = REPO_ROOT / "tools" / "reconcile_mavlink_runtime.sh"


def run_bash(script: str) -> subprocess.CompletedProcess[str]:
    # Each shell fixture selects its own runtime mode. A validation runner's
    # SITL label must not skip the mocked companion/systemd path by accident.
    env = os.environ.copy()
    env.pop("MDS_MODE", None)
    return subprocess.run(
        ["bash", "-lc", script],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_gcs_network_preflight_accepts_https_without_icmp():
    result = run_bash("""
        source tools/mds_gcs_init_lib/gcs_prereqs.sh
        is_dry_run() { return 1; }
        log_step() { :; }
        log_success() { :; }
        log_error() { echo "$*" >&2; }
        ping() { return 1; }
        curl() { [[ "$*" == *https://* ]]; }
        check_network
    """)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("station_source", "internet", "station_http", "expected"), [
    ("explicit", True, 401, "PASS:Internet HTTPS OK, station reachable"),
    ("saved", False, 401, "WARN:Internet HTTPS inconclusive, station reachable"),
    ("host", True, 0, "WARN:Internet HTTPS OK, station check failed"),
    ("none", True, 0, "PASS:Internet HTTPS OK, no station configured"),
    ("host", False, 0, "WARN:Internet HTTPS inconclusive, station check failed"),
    ("none", False, 0, "WARN:Internet HTTPS inconclusive, no station configured"),
])
def test_node_network_verification_uses_https_and_configured_station(tmp_path, station_source, internet, station_http, expected):
    proxy = "https://station.example:5443/proxy"
    station_urls = {"explicit": proxy, "saved": proxy, "host": "http://[2001:db8::10]:5443"}
    station_url = station_urls.get(station_source, "")
    local_env = tmp_path / "local.env"
    local_env.write_text({
        "saved": f"MDS_GCS_API_BASE_URL='{proxy}/api/v1/'\n",
        "host": "MDS_GCS_IP=2001:db8::10\nMDS_GCS_API_PORT=5443\n",
    }.get(station_source, ""))
    explicit_url = f"{proxy}/api/v1/fleet/candidates/announce/" if station_source == "explicit" else ""
    probes = tmp_path / "probes"
    result = run_bash(f"""
        set -eu
        unset MDS_GCS_API_BASE_URL MDS_GCS_IP MDS_GCS_API_PORT GCS_IP
        MDS_LOCAL_ENV="{local_env}"
        GCS_API_URL="{explicit_url}"
        source tools/mds_init_lib/prereqs.sh
        source tools/mds_init_lib/verify.sh
        ping() {{ printf 'unexpected ICMP\\n' >> "{probes}"; return 1; }}
        curl() {{
            local url="${{@: -1}}" option
            printf '%s\\n' "$url" >> "{probes}"
            case "$url" in
                https://github.com/|https://pypi.org/simple/) {str(internet).lower()} ;;
                "{station_url}/api/v1/system/health")
                    [[ {station_http} != 0 ]] || return 7
                    for option; do
                        case "$option" in -f|--fail*) return 22 ;; esac
                    done
                    printf 'Unauthorized\\n'
                    ;;
                *) return 7 ;;
            esac
        }}
        result=0
        verify_network || result=$?
        printf '%s\\n' "$(verify_get_result network)"
        exit "$result"
    """)
    assert result.stdout.strip() == expected, result.stderr
    assert result.returncode == int(expected.startswith("FAIL:"))
    expected_probes = ["https://github.com/"]
    if not internet:
        expected_probes.append("https://pypi.org/simple/")
    if station_url:
        expected_probes.append(f"{station_url}/api/v1/system/health")
    assert probes.read_text().splitlines() == expected_probes


@pytest.mark.parametrize("drone_port_applied", [True, False])
def test_node_firewall_applies_and_verifies_ports_through_library_loader(tmp_path, drone_port_applied):
    rules = tmp_path / "rules"
    requests = tmp_path / "requests"
    rules.write_text("22/tcp ALLOW Anywhere\n")
    if not drone_port_applied:
        with rules.open("a") as fixture:
            fixture.write("17070/tcp ALLOW Anywhere\n7070/udp ALLOW Anywhere\n7070/tcp DENY Anywhere\n")

    node_init = (REPO_ROOT / "tools/mds_node_init.sh").read_text()
    source_library = node_init.split("# SOURCE LIBRARIES", 1)[1].split("# Source all libraries", 1)[0]
    result = run_bash(f"""
        set -euo pipefail
        IFS=$'\\n\\t'
        LIB_DIR=tools/mds_init_lib
        MDS_GCS_API_PORT=5030
        MDS_DRONE_API_PORT=7070
        {source_library}
        source_library firewall.sh
        NON_INTERACTIVE=true
        NC= DIM= BOLD= INFO= CHECK= CROSS=
        command_exists() {{ command -v "$1" >/dev/null; }}
        is_dry_run() {{ return 1; }}
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_debug() {{ :; }}
        log_success() {{ echo "$*"; }}
        log_warn() {{ echo "$*"; }}
        print_section() {{ :; }}
        print_phase_header() {{ :; }}
        ufw() {{
            case "$1" in
                status)
                    printf 'Status: active\\n\\nTo Action From\\n-- ------ ----\\n'
                    cat "{rules}"
                    ;;
                allow)
                    printf '%s\\n' "$2" >> "{requests}"
                    if [[ "$2" != 7070/tcp || {str(drone_port_applied).lower()} == true ]]; then
                        printf '%s ALLOW Anywhere\\n' "$2" >> "{rules}"
                    fi
                    ;;
                reload) : ;;
                *) return 2 ;;
            esac
        }}
        result=0
        run_firewall_phase || result=$?
        exit "$result"
    """)

    assert result.returncode == (0 if drone_port_applied else 1), result.stdout + result.stderr
    assert requests.exists(), result.stdout + result.stderr
    assert set(requests.read_text().splitlines()) == {
        "22/tcp", "5030/tcp", "7070/tcp", "14540/udp", "14550/udp",
        "14569/udp", "12550/udp", "24550/udp", "34550/udp",
    }
    assert ("Firewall rules verified" in result.stdout) == drone_port_applied
    assert ("Firewall configuration complete" in result.stdout) == drone_port_applied
    if not drone_port_applied:
        assert "Some ports may not be properly configured: 7070/tcp" in result.stdout


def test_node_sdk_phase_keeps_dispatch_and_resume_identity():
    node_init = (REPO_ROOT / "tools/mds_node_init.sh").read_text()
    phase_code = node_init.split("# Phase definitions", 1)[1].split("# Run all phases", 1)[0]
    result = run_bash(
        "set -e\n"
        "RESUME=false\n"
        "state_set_phase() { :; }\n"
        "log_error() { echo \"$*\" >&2; }\n"
        "sdk_phase_called=false\n"
        "run_mavsdk_phase() { sdk_phase_called=true; }\n"
        f"{phase_code}\n"
        '[[ "${PHASES[7]}" == mavsdk ]]\n'
        'run_phase "${PHASES[7]}"\n'
        '[[ "$sdk_phase_called" == true ]]\n'
    )
    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_can_be_sourced_and_resolves_repo_urls():
    result = run_bash(
        f"""
        source "{NODE_INSTALLER}"
        [[ "$(resolve_target_repo_url '' 'demo/customer-mds' false)" == "git@github.com:demo/customer-mds.git" ]]
        [[ "$(resolve_target_repo_url '' 'demo/customer-mds' true)" == "https://github.com/demo/customer-mds.git" ]]
        [[ "$(resolve_target_repo_url 'git@github.com:demo/explicit.git' '' false)" == "git@github.com:demo/explicit.git" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_bootstrap_wrapper_can_be_sourced_and_resolves_repo_urls():
    result = run_bash(
        f"""
        source "{GCS_INSTALLER}"
        [[ "$(resolve_target_repo_url '' 'demo/customer-mds' false)" == "git@github.com:demo/customer-mds.git" ]]
        [[ "$(resolve_target_repo_url '' 'demo/customer-mds' true)" == "https://github.com/demo/customer-mds.git" ]]
        [[ "$(resolve_target_repo_url 'git@github.com:demo/explicit.git' '' false)" == "git@github.com:demo/explicit.git" ]]
        [[ "$(resolve_target_repo_url 'git@github.com:demo/explicit.git' '' true)" == "https://github.com/demo/explicit.git" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_bootstrap_and_init_help_resolve_unset_home_without_assigning_it():
    result = run_bash(
        f"""
        set -e
        unset HOME MDS_USER_HOME
        source "{GCS_INSTALLER}"
        expected_home="$(getent passwd "$(id -u)" | cut -d: -f6)"
        [[ "$DEFAULT_GCS_SSH_KEY_PATH" == "$expected_home/.ssh/mds_gcs_deploy_key" ]]
        [[ -z "${{HOME+x}}" ]]
        cat "{GCS_INSTALLER}" | bash -s -- --help | grep -q "MDS GCS Bootstrap Installer"
        bash "{REPO_ROOT / 'tools/mds_gcs_init.sh'}" --help | grep -q -- "--skip-services"
        [[ -z "${{HOME+x}}" ]]
        """
    )
    assert result.returncode == 0, result.stderr


def test_gcs_ssh_support_paths_honor_home_override_when_home_is_unset(tmp_path):
    result = run_bash(
        f"""
        set -e
        unset HOME
        export MDS_USER_HOME="{tmp_path}"
        source "{COMMON_LIB}"
        source "{GCS_REPO_LIB}"
        ssh-keyscan() {{ printf '%s\\n' 'github.com fixture-host-key'; }}
        prepare_gcs_ssh_runtime
        [[ "$GCS_SSH_KEY_PATH" == "$MDS_USER_HOME/.ssh/mds_gcs_deploy_key" ]]
        [[ "$(gcs_git_askpass_path)" == "$MDS_USER_HOME/.cache/mds-runtime/mds_gcs_git_askpass_runtime.sh" ]]
        grep -q fixture-host-key "$MDS_USER_HOME/.ssh/known_hosts"
        [[ -z "${{HOME+x}}" ]]
        """
    )
    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_uses_local_deployment_profile_defaults_when_available():
    result = run_bash(
        f"""
        profile_file="$(mktemp)"
        cat >"$profile_file" <<'EOF'
MDS_DEFAULT_REPO_SLUG=demo/customer-mds
MDS_DEFAULT_REPO_URL_HTTPS=https://github.com/demo/customer-mds.git
MDS_DEFAULT_REPO_URL_SSH=git@github.com:demo/customer-mds.git
MDS_DEFAULT_BRANCH=release-candidate
EOF
        export MDS_DEPLOYMENT_PROFILE_FILE="$profile_file"
        source "{NODE_INSTALLER}"
        [[ "$REPO_URL" == "https://github.com/demo/customer-mds.git" ]]
        [[ "$BRANCH" == "release-candidate" ]]
        [[ "$INSTALL_DIR" == "/home/droneshow/customer-mds" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_help_displays_only_checkout_software_version(tmp_path):
    standalone = tmp_path / NODE_INSTALLER.name
    shutil.copyfile(NODE_INSTALLER, standalone)
    version = (REPO_ROOT / "VERSION").read_text().strip()
    heading = "MDS Companion Node Bootstrap Installer"
    env = {**os.environ, "MDS_VERSION": "not-the-checkout-version"}

    for path, expected in ((NODE_INSTALLER, f"{heading} (v{version})"), (standalone, heading)):
        result = subprocess.run(
            ["bash", str(path), "--help"],
            env=env,
            check=True,
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert result.stdout.splitlines()[0] == expected


def test_gcs_bootstrap_wrapper_uses_local_deployment_profile_defaults_when_available():
    result = run_bash(
        f"""
        profile_file="$(mktemp)"
        cat >"$profile_file" <<'EOF'
MDS_DEFAULT_REPO_SLUG=demo/customer-mds
MDS_DEFAULT_REPO_URL_HTTPS=https://github.com/demo/customer-mds.git
MDS_DEFAULT_REPO_URL_SSH=git@github.com:demo/customer-mds.git
MDS_DEFAULT_BRANCH=release-candidate
EOF
        export MDS_DEPLOYMENT_PROFILE_FILE="$profile_file"
        source "{GCS_INSTALLER}"
        [[ "$REPO_URL" == "https://github.com/demo/customer-mds.git" ]]
        [[ "$BRANCH" == "release-candidate" ]]
        [[ "$INSTALL_DIR" == "$(gcs_wrapper_home)/customer-mds" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_respects_runtime_user_and_install_dir_env_overrides():
    result = run_bash(
        f"""
        profile_file="$(mktemp)"
        cat >"$profile_file" <<'EOF'
MDS_DEFAULT_REPO_SLUG=demo/customer-mds
MDS_DEFAULT_REPO_URL_HTTPS=https://github.com/demo/customer-mds.git
MDS_DEFAULT_REPO_URL_SSH=git@github.com:demo/customer-mds.git
MDS_DEFAULT_BRANCH=release-candidate
EOF
        export MDS_DEPLOYMENT_PROFILE_FILE="$profile_file"
        export MDS_USER="companion"
        export MDS_INSTALL_DIR="/srv/customer-stack"
        source "{NODE_INSTALLER}"
        [[ "$INSTALL_DIR" == "/srv/customer-stack" ]]
        grep -q "MDS_USER            Runtime user created for the companion node (default: companion)" <(show_help)
        grep -q "MDS_INSTALL_DIR     Installation directory for the repo checkout (default: /srv/customer-stack)" <(show_help)
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_supports_piped_help_execution():
    result = run_bash(
        f"""
        cat "{NODE_INSTALLER}" | bash -s -- --help >/tmp/node_wrapper_help.txt
        grep -q "Companion Node Bootstrap Installer" /tmp/node_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_bootstrap_wrapper_supports_piped_help_execution():
    result = run_bash(
        f"""
        cat "{GCS_INSTALLER}" | bash -s -- --help >/tmp/gcs_wrapper_help.txt
        grep -q "MDS GCS Bootstrap Installer" /tmp/gcs_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_bootstrap_wrapper_help_mentions_private_https_token_file():
    result = run_bash(
        f"""
        cat "{GCS_INSTALLER}" | bash -s -- --help >/tmp/gcs_wrapper_help.txt
        grep -q -- "--git-auth-token-file" /tmp/gcs_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_bootstrap_wrapper_help_mentions_private_ssh_key_file():
    result = run_bash(
        f"""
        cat "{GCS_INSTALLER}" | bash -s -- --help >/tmp/gcs_wrapper_help.txt
        grep -q -- "--git-ssh-key-file" /tmp/gcs_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_help_mentions_private_https_token_file():
    result = run_bash(
        f"""
        cat "{NODE_INSTALLER}" | bash -s -- --help >/tmp/node_wrapper_help.txt
        grep -q -- "--git-auth-token-file" /tmp/node_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_wrapper_help_mentions_private_ssh_key_file():
    result = run_bash(
        f"""
        cat "{NODE_INSTALLER}" | bash -s -- --help >/tmp/node_wrapper_help.txt
        grep -q -- "--git-ssh-key-file" /tmp/node_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_uses_configured_ssh_key_for_private_repo_fetches():
    result = run_bash(
        f"""
        temp_dir="$(mktemp -d)"
        fake_bin="$temp_dir/bin"
        mkdir -p "$fake_bin"
        key_file="$temp_dir/customer_read_key"
        output_file="$temp_dir/git_env.txt"
        printf 'test-key\\n' > "$key_file"
        chmod 600 "$key_file"
        cat >"$fake_bin/git" <<'EOF'
#!/bin/sh
printf '%s\\n' "$GIT_SSH_COMMAND" > "$GIT_SYNC_TEST_OUTPUT"
exit 0
EOF
        chmod +x "$fake_bin/git"
        export PATH="$fake_bin:$PATH"
        export HOME="$temp_dir/home"
        export MDS_GIT_SSH_KEY_FILE="$key_file"
        export GIT_SYNC_TEST_OUTPUT="$output_file"
        source "{GIT_SYNC_SCRIPT}"
        configure_git_ssh_auth "git@github.com:demo/private.git"
        run_git_command "git@github.com:demo/private.git" fetch --all --prune
        grep -q -- "-i $key_file" "$output_file"
        grep -q -- "IdentitiesOnly=yes" "$output_file"
        grep -q -- "BatchMode=yes" "$output_file"
        """
    )

    assert result.returncode == 0, result.stderr


def test_identity_setup_local_env_persists_node_git_auth_file_paths():
    identity_lib = REPO_ROOT / "tools" / "mds_init_lib" / "identity.sh"

    result = run_bash(
        f"""
        source "{identity_lib}"
        log_step() {{ :; }}
        log_success() {{ :; }}
        log_info() {{ :; }}
        is_dry_run() {{ return 1; }}
        get_repo_origin_url() {{ printf '%s\\n' 'https://github.com/demo/private.git'; }}
        get_repo_branch() {{ printf '%s\\n' 'main'; }}
        MDS_VERSION="test"
        MDS_CONNECTIVITY_BACKEND="none"
        MDS_DEFAULT_CONNECTIVITY_BACKEND="none"
        MDS_CONFIG_DIR="$(mktemp -d)"
        MDS_LOCAL_ENV="$MDS_CONFIG_DIR/local.env"
        GIT_AUTH_TOKEN_FILE="/home/droneshow/.mds_git_read_token"
        GIT_SSH_KEY_FILE="/home/droneshow/.ssh/customer_read_key"
        setup_local_env 2 "198.51.100.10" "https://github.com/example-org/private-mds.git" "main" "http://198.51.100.10:5030"
        grep -q '^MDS_GIT_AUTH_TOKEN_FILE=/home/droneshow/.mds_git_read_token$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_GIT_SSH_KEY_FILE=/home/droneshow/.ssh/customer_read_key$' "$MDS_LOCAL_ENV"
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_bootstrap_help_mentions_connectivity_backend_options():
    result = run_bash(
        f"""
        cat "{NODE_INSTALLER}" | bash -s -- --help >/tmp/node_wrapper_help.txt
        grep -q -- "--connectivity-backend" /tmp/node_wrapper_help.txt
        grep -q -- "--smart-wifi-mode" /tmp/node_wrapper_help.txt
        grep -q -- "--smart-wifi-config" /tmp/node_wrapper_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_wrapper_private_https_auth_uses_askpass_token_file():
    result = run_bash(
        f"""
        source "{GCS_INSTALLER}"
        fakebin="$(mktemp -d)"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s|%s|%s\\n' "$GIT_ASKPASS" "$GIT_TERMINAL_PROMPT" "$MDS_GIT_AUTH_TOKEN_FILE"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        GIT_AUTH_TOKEN_FILE="$token_file"
        run_git_as_root "https://github.com/demo/private.git" status >/tmp/gcs_wrapper_auth.txt
        grep -Eq '.*/\\.cache/mds-runtime/mds_gcs_git_askpass\\.sh\\|0\\|' /tmp/gcs_wrapper_auth.txt
        grep -q "$token_file" /tmp/gcs_wrapper_auth.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_wrapper_private_ssh_auth_uses_configured_key_file():
    result = run_bash(
        f"""
        source "{GCS_INSTALLER}"
        fakebin="$(mktemp -d)"
        GIT_SSH_KEY_FILE="/tmp/customer_gcs_key"
        set_wrapper_ssh_key_path
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s\n' "$GIT_SSH_COMMAND"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        run_git_as_root "git@github.com:demo/private.git" status >/tmp/gcs_wrapper_ssh.txt
        grep -q '/tmp/customer_gcs_key' /tmp/gcs_wrapper_ssh.txt
        """
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("interactive", [True, False])
def test_gcs_repository_phase_uses_public_https_without_a_key(tmp_path, interactive):
    result = run_bash(
        f"""
        set -eu
        source "{GCS_COMMON_LIB}"
        source "{GCS_REPO_LIB}"
        GCS_INSTALL_DIR="{tmp_path}"
        unset REPO_URL MDS_GIT_AUTH_TOKEN_FILE MDS_GIT_SSH_KEY_FILE
        USE_HTTPS=false
        can_prompt() {{ {'return 0' if interactive else 'return 1'}; }}
        confirm() {{ echo "unexpected repository prompt" >&2; exit 1; }}
        print_phase_header() {{ :; }}
        print_section() {{ :; }}
        gcs_state_set_value() {{ :; }}
        log_success() {{ :; }}
        log_info() {{ :; }}
        generate_ssh_key() {{ echo "unexpected SSH setup" >&2; return 1; }}
        clone_or_update_repo() {{ [[ "$(get_repo_url)" == "$GCS_DEFAULT_REPO" ]]; }}
        run_repository_phase
        """
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("entry", ["wrapper", "initializer"])
def test_gcs_update_preserves_software_source_and_local_commits(tmp_path, entry):
    source = tmp_path / "source"
    station = tmp_path / "station"
    remote = "https://github.com/example/private-software.git"

    def git(directory, *args):
        return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()

    source.mkdir()
    git(source, "init", "-q", "-b", "site-release")
    commit = ("-c", "user.name=Test", "-c", "user.email=t@example.invalid",
              "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m")
    git(source, *commit, "baseline")
    git(tmp_path, "clone", "-q", str(source), str(station))
    git(station, "remote", "set-url", "origin", remote)
    git(source, *commit, "published update")
    # Git reads the synthetic upstream from disk while the saved origin retains its HTTPS identity.
    preamble = f"""
        set -eu
        unset MDS_REPO_URL MDS_BRANCH REPO_URL BRANCH SUDO_USER
        export GIT_CONFIG_COUNT=1
        export GIT_CONFIG_KEY_0=url.file://{source}.insteadOf
        export GIT_CONFIG_VALUE_0={remote}
    """
    if entry == "wrapper":
        command = f"""
            source "{GCS_INSTALLER}"
            check_root() {{ :; }}
            install_git() {{ :; }}
            ensure_wrapper_repo_access() {{ :; }}
            print_banner() {{ :; }}
            run_init_script() {{ :; }}
            main --install-dir "{station}" --yes
        """
    else:
        command = f"""
            GCS_LOG_FILE="{tmp_path}/gcs.log"
            source "{GCS_COMMON_LIB}"
            source "{GCS_REPO_LIB}"
            GCS_INSTALL_DIR="{station}"
            can_prompt() {{ return 1; }}
            start_progress() {{ :; }}
            stop_progress() {{ :; }}
            gcs_state_set_value() {{ :; }}
            run_repository_phase
        """
    result = run_bash(preamble + command)
    assert result.returncode == 0, result.stderr
    assert git(station, "rev-parse", "HEAD") == git(source, "rev-parse", "HEAD")
    assert git(station, "branch", "--show-current") == "site-release"
    assert git(station, "config", "remote.origin.url") == remote

    git(station, *commit, "local edit")
    local_head = git(station, "rev-parse", "HEAD")
    result = run_bash(preamble + command)
    assert result.returncode != 0
    assert "local commits" in result.stdout + result.stderr
    assert git(station, "rev-parse", "HEAD") == local_head

    source.rename(tmp_path / "unavailable")
    result = run_bash(preamble + command)
    assert result.returncode != 0
    assert "Repository updated" not in result.stdout
    assert git(station, "rev-parse", "HEAD") == local_head


def test_gcs_repo_phase_prefers_https_for_noninteractive_private_https_repo_with_token_file():
    result = run_bash(
        f"""
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_repo.sh'}"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        REPO_URL="https://github.com/demo/private.git"
        USE_HTTPS="false"
        MDS_GIT_AUTH_TOKEN_FILE="$token_file"
        gcs_should_use_https_access "$REPO_URL"
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_repo_phase_keeps_ssh_for_noninteractive_explicit_ssh_repo():
    result = run_bash(
        f"""
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_repo.sh'}"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        REPO_URL="git@github.com:demo/private.git"
        USE_HTTPS="false"
        MDS_GIT_AUTH_TOKEN_FILE="$token_file"
        ! gcs_should_use_https_access "$REPO_URL"
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_repo_phase_uses_configured_ssh_key_file_for_runtime_git_commands():
    result = run_bash(
        f"""
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_repo.sh'}"
        fakebin="$(mktemp -d)"
        MDS_GIT_SSH_KEY_FILE="/tmp/customer_gcs_runtime_key"
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s\n' "$GIT_SSH_COMMAND"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        run_gcs_git_command "git@github.com:demo/private.git" status >/tmp/gcs_repo_runtime_ssh.txt
        grep -q '/tmp/customer_gcs_runtime_key' /tmp/gcs_repo_runtime_ssh.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_wrapper_private_https_auth_uses_askpass_token_file():
    result = run_bash(
        f"""
        test_home="$(mktemp -d)"
        MDS_USER="$(id -un)"
        source "{NODE_INSTALLER}"
        wrapper_mds_user_home() {{
            printf '%s\n' "$test_home"
        }}
        sudo() {{
            if [[ "$1" == "-u" ]]; then
                shift 2
            fi
            "$@"
        }}
        fakebin="$(mktemp -d)"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s|%s|%s\\n' "$GIT_ASKPASS" "$GIT_TERMINAL_PROMPT" "$MDS_GIT_AUTH_TOKEN_FILE"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        GIT_AUTH_TOKEN_FILE="$token_file"
        run_git_as_mds_user "https://github.com/demo/private.git" status >/tmp/node_wrapper_auth.txt
        grep -Eq '.*/\\.cache/mds-runtime/mds_node_git_askpass\\.sh\\|0\\|' /tmp/node_wrapper_auth.txt
        grep -q "$token_file" /tmp/node_wrapper_auth.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_wrapper_private_ssh_auth_uses_configured_key_file():
    result = run_bash(
        f"""
        source "{NODE_INSTALLER}"
        sudo() {{
            if [[ "$1" == "-u" ]]; then
                shift 2
            fi
            "$@"
        }}
        fakebin="$(mktemp -d)"
        GIT_SSH_KEY_FILE="/tmp/customer_node_key"
        set_wrapper_ssh_key_path
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s\n' "$GIT_SSH_COMMAND"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        run_git_as_mds_user "git@github.com:demo/private.git" status >/tmp/node_wrapper_ssh.txt
        grep -q '/tmp/customer_node_key' /tmp/node_wrapper_ssh.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_runtime_git_sync_prefers_explicit_https_repo_when_token_file_is_present():
    result = run_bash(
        f"""
        source "{GIT_SYNC_SCRIPT}"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        MDS_GIT_AUTH_TOKEN_FILE="$token_file"
        [[ "$(determine_git_url "https://github.com/demo/private.git")" == "https://github.com/demo/private.git" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_runtime_git_sync_keeps_private_ssh_transport_during_boot_network_failure():
    result = run_bash(
        f'''
        source "{GIT_SYNC_SCRIPT}"
        run_git_command() {{ return 128; }}
        git_ssh_auth_enabled() {{ return 0; }}
        [[ "$(determine_git_url "git@github.com:demo/private.git")" == "git@github.com:demo/private.git" ]]
        '''
    )
    assert result.returncode == 0, result.stderr


def test_runtime_git_sync_https_auth_uses_askpass_token_file():
    result = run_bash(
        f"""
        source "{GIT_SYNC_SCRIPT}"
        fakebin="$(mktemp -d)"
        token_file="$(mktemp)"
        printf 'demo-token' > "$token_file"
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s|%s|%s\\n' "$GIT_ASKPASS" "$GIT_TERMINAL_PROMPT" "$MDS_GIT_AUTH_TOKEN_FILE"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        MDS_GIT_AUTH_TOKEN_FILE="$token_file"
        run_git_command "https://github.com/demo/private.git" status >/tmp/runtime_git_sync_auth.txt
        grep -Eq '.*/\\.cache/mds-runtime/mds_git_sync_askpass\\.sh\\|0\\|' /tmp/runtime_git_sync_auth.txt
        grep -q "$token_file" /tmp/runtime_git_sync_auth.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_uses_canonical_runtime_mode_and_health_path():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"
    verify_script = REPO_ROOT / "tools" / "mds_gcs_init_lib" / "gcs_verify.sh"

    start_text = start_script.read_text(encoding="utf-8")
    verify_text = verify_script.read_text(encoding="utf-8")

    assert '--status) STATUS_ONLY=true; shift ;;' in start_text
    assert "resolve_current_runtime_mode() {" in start_text
    assert "persist_runtime_mode_in_gcs_config() {" in start_text
    assert "Mode Source:" in start_text
    assert "Configured Repo:" in start_text
    assert "Origin Remote:" in start_text
    assert "Repo Authority:" in start_text
    assert "Repo Access:" in start_text
    assert "Git Auto Push:" not in start_text
    assert "repo_authority_status() {" in start_text
    assert "get_repo_access_mode() {" in start_text
    assert 'get_react_build_marker() {' in start_text
    assert '$BUILD_DIR/asset-manifest.json' in start_text
    assert 'Build marker is up-to-date. Skipping rebuild.' in start_text
    assert "sync_runtime_compatibility_marker" not in start_text
    assert start_text.index("load_gcs_system_config") < start_text.index('if [[ "$STATUS_ONLY" == "true" ]]')
    assert "/api/v1/system/health" in start_text
    assert "set -a" in start_text
    assert "new runtime/security settings" in start_text
    assert "/api/v1/system/health" in verify_text
    assert "Configured Repo:" in verify_text
    assert "Origin Remote:" in verify_text
    assert "Repo Authority:" in verify_text
    assert "MDS_DOCKER_IMAGE" in start_text
    assert "MDS_SITL_GIT_SYNC" in start_text
    assert "MDS_SITL_REQUIREMENTS_SYNC" in start_text
    assert "MDS_AUTH_ENABLED" in start_text
    assert "MDS_API_AUTH_ENABLED" in start_text
    assert "MDS_AUTH_USERS_FILE" in start_text
    assert "sync_tmux_session_environment() {" in start_text
    assert "build_tmux_runtime_env_prefix() {" in start_text
    assert 'tmux set-environment -t "$session" "$var_name" "${!var_name}"' in start_text
    assert '${tmux_env_prefix}clear && echo ' in start_text
    assert 'ci --include=dev --no-audit --no-fund' in start_text
    assert 'install --include=dev --no-audit --no-fund' in start_text
    assert '--require-prebuilt-dashboard) REQUIRE_PREBUILT_DASHBOARD=true; shift ;;' in start_text
    assert "Verify an exact CI-built dashboard and refuse local npm/build work" in start_text
    assert "validate_prebuilt_dashboard_manifest() {" in start_text
    assert "--require-prebuilt-dashboard is valid only with --prod." in start_text
    assert "--require-prebuilt-dashboard cannot be combined with --rebuild." in start_text
    assert "--require-prebuilt-dashboard cannot be combined with --overwrite-ip." in start_text
    assert "Build Manifest:" in start_text
    assert "Prebuilt Policy:" in start_text
    assert "Prebuilt Dashboard Required:" in start_text
    main_text = start_text.rsplit("# MAIN EXECUTION", 1)[-1]
    assert main_text.index("validate_prebuilt_dashboard_options") < main_text.index(
        "configure_react_version_env"
    )
    assert main_text.index("prepare_react_runtime") < main_text.index("PORT MANAGEMENT")
    assert main_text.index("prepare_react_runtime") < main_text.index("check_and_kill_port")
    assert main_text.index("prepare_react_runtime") < main_text.index("start_services_in_tmux")


def test_gcs_launcher_port_cleanup_excludes_ssh_tunnel_clients():
    launcher = (REPO_ROOT / "app/linux_dashboard_start.sh").read_text()
    helpers = launcher.split("listening_pids() {", 1)[1].split("load_virtualenv() {", 1)[0]
    result = run_bash(f'''
        set -eu
        listening_pids() {{{helpers}
        lsof() {{
            [[ "$*" == "-nP -t -iTCP:5030 -sTCP:LISTEN" ]] || {{ printf '%s\\n' 111 222; return; }}
            printf '%s\\n' 111
        }}
        [[ "$(listening_pids 5030)" == "111" ]]
    ''')
    assert result.returncode == 0, result.stderr


def test_release_workflow_retains_exact_dashboard_build_artifact():
    workflow_text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    quality_gates = (REPO_ROOT / ".github" / "actions" / "quality-gates" / "action.yml").read_text(
        encoding="utf-8"
    )

    assert "uses: actions/upload-artifact@v7" in workflow_text
    assert "uses: actions/download-artifact@v8" in workflow_text
    assert "name: dashboard-build-${{ github.sha }}" in workflow_text
    assert "retention-days: 7" in workflow_text
    assert workflow_text.count("python3 tools/dashboard_build_artifact.py package") == 2
    assert workflow_text.count("python3 tools/dashboard_build_artifact.py verify") == 2
    assert "Package stable dashboard deployment artifact" in workflow_text
    assert "name: dashboard-build-${{ steps.release_commit.outputs.sha }}" in workflow_text
    assert "MDS_ARTIFACT_COMMIT: ${{ steps.release_commit.outputs.sha }}" in workflow_text
    assert "files: ${{ runner.temp }}/mds-dashboard-release-assets/*" in workflow_text
    assert "fail_on_unmatched_files: true" in workflow_text
    assert workflow_text.count(
        "REACT_APP_GCS_PORT: ${{ env.DASHBOARD_BUILD_GCS_PORT }}"
    ) == 2
    assert workflow_text.count(
        "REACT_APP_DRONE_PORT: ${{ env.DASHBOARD_BUILD_DRONE_PORT }}"
    ) == 2
    assert workflow_text.count(
        "REACT_APP_MDS_SERVER_URL: ${{ env.DASHBOARD_BUILD_SERVER_URL }}"
    ) == 2
    assert workflow_text.count(
        "REACT_APP_MAPBOX_ACCESS_TOKEN: ${{ env.DASHBOARD_BUILD_MAPBOX_ACCESS_TOKEN }}"
    ) == 2
    assert workflow_text.count(
        "GENERATE_SOURCEMAP: ${{ env.DASHBOARD_BUILD_SOURCE_MAPS }}"
    ) == 2
    assert "app/dashboard/drone-dashboard/.env" not in workflow_text
    assert "DASHBOARD_BUILD_SERVER_URL: ''" in workflow_text
    assert "DASHBOARD_BUILD_MAPBOX_ACCESS_TOKEN: ''" in workflow_text
    assert "DASHBOARD_BUILD_MAPBOX_TOKEN: ''" in workflow_text
    assert "DASHBOARD_BUILD_MAP_TOKEN: ''" in workflow_text
    assert "npm run build:release" in quality_gates
    assert workflow_text.index("uses: ./.github/actions/quality-gates") < workflow_text.index(
        "Package dashboard deployment artifact"
    )


def test_version_bump_synchronizes_two_part_lockfile_without_dependency_changes(tmp_path):
    app = Path("app/dashboard/drone-dashboard")
    for path in (Path("tools/bump_version.py"), Path("tools/version_sync.py"), Path("VERSION"),
                 Path("CHANGELOG.md"), Path("src/__init__.py"), app / "package.json",
                 app / "package-lock.json", app / "src/version.js"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / path, tmp_path / path)
    (tmp_path / "VERSION").write_text("5.5\n")
    lockfile = tmp_path / app / "package-lock.json"
    expected = json.loads(lockfile.read_text())
    expected["version"] = expected["packages"][""]["version"] = "6.0"
    subprocess.run([sys.executable, "tools/bump_version.py", "--manual", "6.0"],
                   cwd=tmp_path, check=True, capture_output=True)
    assert (tmp_path / "VERSION").read_text().strip() == "6.0"
    assert json.loads((tmp_path / app / "package.json").read_text())["version"] == "6.0"
    assert json.loads(lockfile.read_text()) == expected


@pytest.mark.parametrize(("commit", "version", "beta", "bump", "result"), [
    ("HEAD", "6.0", "", "auto", ("true", "false", "v6.0")),
    ("a" * 40, "6.0", "", "auto", None),
    ("HEAD", "6.1", "", "auto", None),
    ("HEAD", "6.0", "v6.0.1-beta", "auto", None),
    ("HEAD", "6.0", "", "major", None),
    ("", "6.0", "", "auto", ("false", "false", "v6.0")),
    ("", "", "v6.0.1-beta", "auto", ("true", "true", "v6.0.1-beta")),
])
def test_prepared_release_requires_exact_version_and_commit(tmp_path, commit, version, beta, bump, result):
    import yaml

    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/release.yml").read_text())
    steps = {step["id"]: step["run"] for step in workflow["jobs"]["release"]["steps"] if "id" in step}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "VERSION").write_text("6.0\n")
    # The normal same-version dispatch exercises the existing bumper's no-op.
    (tmp_path / "tools").mkdir()
    shutil.copyfile(REPO_ROOT / "tools/bump_version.py", tmp_path / "tools/bump_version.py")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "prepared"], cwd=tmp_path, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    output = tmp_path / ".git/output"
    env = {**os.environ, "GITHUB_OUTPUT": str(output), "VERSION_INPUT": version, "BUMP_TYPE_INPUT": bump,
           "PRERELEASE_TAG_INPUT": beta, "PREPARED_COMMIT": head if commit == "HEAD" else commit}
    decision = subprocess.run(["bash", "-eu", "-c", steps["bump_version"]],
                              cwd=tmp_path, env=env, capture_output=True)
    if result is None:
        assert decision.returncode != 0
        assert not output.exists()
    else:
        assert decision.returncode == 0, decision.stderr
        assert output.read_text() == "version=6.0\n"
        subprocess.run(["bash", "-eu", "-c", steps["version_check"]], cwd=tmp_path,
                       env={**env, "OLD_VERSION": "6.0", "NEW_VERSION": "6.0"}, check=True)
        changed, prerelease, tag = result
        assert output.read_text().splitlines()[1:] == [
            f"changed={changed}", f"prerelease={prerelease}", f"tag={tag}"]
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=tmp_path) == b""


def test_dashboard_build_artifact_packager_binds_complete_tree(tmp_path):
    build_dir = tmp_path / "dashboard" / "build"
    static_dir = build_dir / "static" / "js"
    static_dir.mkdir(parents=True)
    (build_dir / "asset-manifest.json").write_text('{"files":{}}\n', encoding="utf-8")
    (build_dir / "index.html").write_text("<!doctype html><title>MDS</title>\n", encoding="utf-8")
    (static_dir / "main.js").write_text("console.log('MDS');\n", encoding="utf-8")
    package_lock = tmp_path / "dashboard" / "package-lock.json"
    package_lock.write_text('{"lockfileVersion":3}\n', encoding="utf-8")
    version_file = tmp_path / "VERSION"
    version_file.write_text("5.5\n", encoding="utf-8")
    output_dir = tmp_path / "artifact"
    commit = "a" * 40

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "dashboard_build_artifact.py"),
            "package",
            "--build-dir",
            str(build_dir),
            "--package-lock",
            str(package_lock),
            "--version-file",
            str(version_file),
            "--repository",
            "demo/private",
            "--commit",
            commit,
            "--ref",
            "refs/heads/main",
            "--ref-name",
            "main",
            "--display-ref",
            "main",
            "--run-id",
            "123",
            "--run-attempt",
            "1",
            "--provider",
            "hetzner",
            "--output-dir",
            str(output_dir),
        ],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "DASHBOARD_BUILD_GCS_PORT": "5040",
            "DASHBOARD_BUILD_DRONE_PORT": "7080",
            "DASHBOARD_BUILD_SERVER_URL": "https://gcs.example.invalid",
            "DASHBOARD_BUILD_MAPBOX_ACCESS_TOKEN": "public-test-token",
            "DASHBOARD_BUILD_MAPBOX_TOKEN": "",
            "DASHBOARD_BUILD_MAP_TOKEN": "",
            "DASHBOARD_BUILD_SOURCE_MAPS": "true",
        },
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    manifest_path = build_dir / "mds-dashboard-build-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["source"]["repository"] == "demo/private"
    assert manifest["source"]["commit"] == commit
    assert manifest["ci"]["provider"] == "hetzner"
    assert manifest["build"]["file_count"] == 3
    assert len(manifest["build"]["tree_sha256"]) == 64
    assert manifest["build"]["compile_inputs"] == {
        "gcs_port": "5040",
        "drone_port": "7080",
        "server_url_mode": "explicit",
        "mapbox_access_token_embedded": True,
        "source_maps": True,
    }
    assert "public-test-token" not in manifest_path.read_text(encoding="utf-8")

    archive = Path(report["archive"])
    checksum_line = (output_dir / "SHA256SUMS").read_text(encoding="utf-8").strip()
    assert checksum_line == f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}"
    with tarfile.open(archive, "r:gz") as bundle:
        names = set(bundle.getnames())
        assert "build/mds-dashboard-build-manifest.json" in names
        assert "build/static/js/main.js" in names
        assert all(member.uid == 0 and member.gid == 0 for member in bundle.getmembers())
        assert all(member.mtime == 0 for member in bundle.getmembers())


def test_dashboard_start_reinstalls_production_pruned_node_modules():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app/dashboard/drone-dashboard/node_modules/.bin" \
                 "$tmpdir/gcs-server"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        touch "$tmpdir/app/dashboard/drone-dashboard/package.json"
        touch "$tmpdir/app/dashboard/drone-dashboard/package-lock.json"
        source "$tmpdir/app/linux_dashboard_start.sh"
        REACT_APP_DIR="$tmpdir/app/dashboard/drone-dashboard"
        dashboard_dependencies_need_install
        touch "$REACT_APP_DIR/node_modules/.bin/react-scripts"
        chmod +x "$REACT_APP_DIR/node_modules/.bin/react-scripts"
        touch "$REACT_APP_DIR/node_modules"
        ! dashboard_dependencies_need_install
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_build_check_skips_rebuild_when_marker_is_newer_than_sources():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app/dashboard/drone-dashboard/src" \
                 "$tmpdir/app/dashboard/drone-dashboard/build" \
                 "$tmpdir/gcs-server"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        cat >"$tmpdir/app/dashboard/drone-dashboard/package.json" <<'EOF'
{{"name":"demo-dashboard","version":"1.0.0"}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/src/App.js" <<'EOF'
console.log('demo');
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/asset-manifest.json" <<'EOF'
{{"files":{{}}}}
EOF
        python3 - <<'PY' "$tmpdir"
from pathlib import Path
import os
import sys
import time

tmpdir = Path(sys.argv[1])
older = time.time() - 120
newer = time.time()
for relative in (
    "app/dashboard/drone-dashboard/package.json",
    "app/dashboard/drone-dashboard/src/App.js",
):
    path = tmpdir / relative
    os.utime(path, (older, older))
marker = tmpdir / "app/dashboard/drone-dashboard/build/asset-manifest.json"
os.utime(marker, (newer, newer))
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        if check_build_needed; then
            echo "unexpected rebuild"
            exit 1
        fi
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_syncs_runtime_env_into_tmux_session():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app" "$tmpdir/gcs-server" "$tmpdir/app/dashboard/drone-dashboard"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        tmux() {{
            printf '%s\\n' "$*" >> "$tmpdir/tmux.log"
        }}
        SESSION_NAME="MDS-GCS"
        MDS_MODE="real"
        MDS_DATA_ROOT="$tmpdir/external data"
        MDS_ACTIVE_CONFIG_BACKEND=sqlite
        MDS_REPO_URL="git@github.com:demo/private.git"
        MDS_AUTH_ENABLED="true"
        MDS_API_AUTH_ENABLED="false"
        MDS_SITL_GCS_API_TOKEN_FILE="/run/secrets/sitl_gcs_api_token"
        GCS_ENV="production"
        unset MDS_GIT_AUTH_TOKEN_FILE
        sync_tmux_session_environment "$SESSION_NAME"
        tmux_prefix="$(build_tmux_runtime_env_prefix)"
        grep -q 'set-environment -t MDS-GCS MDS_MODE real' "$tmpdir/tmux.log"
        grep -Fxq "set-environment -t MDS-GCS MDS_DATA_ROOT $MDS_DATA_ROOT" "$tmpdir/tmux.log"
        grep -Fxq "set-environment -t MDS-GCS MDS_ACTIVE_CONFIG_BACKEND sqlite" "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS MDS_REPO_URL git@github.com:demo/private.git' "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS MDS_AUTH_ENABLED true' "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS MDS_API_AUTH_ENABLED false' "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS MDS_SITL_GCS_API_TOKEN_FILE /run/secrets/sitl_gcs_api_token' "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS GCS_ENV production' "$tmpdir/tmux.log"
        grep -q 'set-environment -t MDS-GCS -u MDS_GIT_AUTH_TOKEN_FILE' "$tmpdir/tmux.log"
        grep -q 'export MDS_MODE=real;' <<<"$tmux_prefix"
        unset MDS_DATA_ROOT MDS_ACTIVE_CONFIG_BACKEND
        eval "$tmux_prefix"
        test "$MDS_DATA_ROOT" = "$tmpdir/external data"
        test "$MDS_ACTIVE_CONFIG_BACKEND" = sqlite
        unset MDS_ACTIVE_CONFIG_BACKEND
        sync_tmux_session_environment "$SESSION_NAME"
        grep -Fxq "set-environment -t MDS-GCS -u MDS_ACTIVE_CONFIG_BACKEND" "$tmpdir/tmux.log"
        grep -q 'export MDS_REPO_URL=git@github.com:demo/private.git;' <<<"$tmux_prefix"
        grep -q 'export MDS_AUTH_ENABLED=true;' <<<"$tmux_prefix"
        grep -q 'export MDS_API_AUTH_ENABLED=false;' <<<"$tmux_prefix"
        grep -q 'export MDS_SITL_GCS_API_TOKEN_FILE=/run/secrets/sitl_gcs_api_token;' <<<"$tmux_prefix"
        grep -q 'export GCS_ENV=production;' <<<"$tmux_prefix"
        grep -q 'unset MDS_GIT_AUTH_TOKEN_FILE;' <<<"$tmux_prefix"
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_existing_tmux_server_passes_external_data_root_to_gcs_pane(tmp_path):
    if shutil.which("tmux") is None:
        pytest.skip("tmux is needed to check the child pane's actual environment")
    start = REPO_ROOT / "app" / "linux_dashboard_start.sh"
    fixture = tmp_path / "app" / start.name
    fixture.parent.mkdir()
    (tmp_path / "gcs-server").mkdir()
    fixture.write_text(start.read_text().split("# MAIN EXECUTION", 1)[0])

    result = subprocess.run(
        ["bash", "-s", "--", str(fixture), str(tmp_path)],
        input=r"""
set -euo pipefail
source "$1"
scratch="$2"
socket="$scratch/tmux.sock"
unset TMUX
export SHELL=/bin/bash TERM=xterm MDS_DATA_ROOT="$scratch/stale data"

tmux() { command tmux -f /dev/null -S "$socket" "$@"; }
trap 'tmux kill-server >/dev/null 2>&1 || true' EXIT
tmux new-session -d -s existing 'sleep 10'

export MDS_DATA_ROOT="$scratch/current data"
DEPLOYMENT_MODE=production
RUN_GUI_APP=false
get_gcs_server_command() {
    printf 'printf "%%s\\n" "$MDS_DATA_ROOT" > %q' "$scratch/pane-data-root"
}
start_services_in_tmux
for ((attempt=0; attempt<30; attempt++)); do
    if [[ -s "$scratch/pane-data-root" ]]; then
        break
    fi
    sleep 0.1
done
pane_data_root="$(cat "$scratch/pane-data-root")"
if [[ "$pane_data_root" != "$MDS_DATA_ROOT" ]]; then
    printf 'GCS pane received %q, expected %q\n' "$pane_data_root" "$MDS_DATA_ROOT" >&2
    exit 1
fi
test "$(tmux show-environment -t "$SESSION_NAME" MDS_DATA_ROOT)" = "MDS_DATA_ROOT=$MDS_DATA_ROOT"
""",
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_dashboard_start_tmux_launch_waits_for_panes_before_sending_commands():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app" "$tmpdir/gcs-server" "$tmpdir/app/dashboard/drone-dashboard/build"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        tmux() {{
            printf '%s\\n' "$*" >> "$tmpdir/tmux.log"
        }}
        sleep() {{
            printf 'sleep %s\\n' "$1" >> "$tmpdir/tmux.log"
        }}
        prepare_react_runtime() {{ :; }}
        sync_tmux_session_environment() {{ :; }}
        show_tmux_instructions() {{ :; }}
        get_gcs_server_command() {{ echo "echo gcs"; }}
        get_react_command() {{ echo "echo react"; }}
        SESSION_NAME="MDS-GCS"
        DEPLOYMENT_MODE="production"
        RUN_GCS_SERVER="true"
        RUN_GUI_APP="true"
        COMBINED_VIEW="true"
        start_services_in_tmux
        grep -q 'new-session -d -s MDS-GCS' "$tmpdir/tmux.log"
        grep -q 'sleep 0.2' "$tmpdir/tmux.log"
        grep -q 'split-window -t MDS-GCS:Services -h' "$tmpdir/tmux.log"
        grep -q "send-keys -t MDS-GCS:Services.0 .*Starting GCS server" "$tmpdir/tmux.log"
        grep -q "send-keys -t MDS-GCS:Services.1 .*Starting React app" "$tmpdir/tmux.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_build_check_detects_newer_source_than_marker():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app/dashboard/drone-dashboard/src" \
                 "$tmpdir/app/dashboard/drone-dashboard/build" \
                 "$tmpdir/gcs-server"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        cat >"$tmpdir/app/dashboard/drone-dashboard/package.json" <<'EOF'
{{"name":"demo-dashboard","version":"1.0.0"}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/src/App.js" <<'EOF'
console.log('demo');
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/asset-manifest.json" <<'EOF'
{{"files":{{}}}}
EOF
        python3 - <<'PY' "$tmpdir"
from pathlib import Path
import os
import sys
import time

tmpdir = Path(sys.argv[1])
older = time.time() - 120
newer = time.time()
marker = tmpdir / "app/dashboard/drone-dashboard/build/asset-manifest.json"
os.utime(marker, (older, older))
for relative in (
    "app/dashboard/drone-dashboard/package.json",
    "app/dashboard/drone-dashboard/src/App.js",
):
    path = tmpdir / relative
    os.utime(path, (newer, newer))
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        check_build_needed
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_start_prebuilt_policy_accepts_exact_current_artifact_without_node_or_build():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app/dashboard/drone-dashboard/src" \
                 "$tmpdir/app/dashboard/drone-dashboard/build" \
                 "$tmpdir/app/dashboard/drone-dashboard/build/static/js" \
                 "$tmpdir/gcs-server" \
                 "$tmpdir/tools"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        touch "$tmpdir/tools/spa_static_server.py"
        cp "{REPO_ROOT / 'tools' / 'dashboard_build_artifact.py'}" \
           "$tmpdir/tools/dashboard_build_artifact.py"
        cat >"$tmpdir/VERSION" <<'EOF'
5.5
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/package.json" <<'EOF'
{{"name":"demo-dashboard","version":"5.5"}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/package-lock.json" <<'EOF'
{{"name":"demo-dashboard","version":"5.5","lockfileVersion":3}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/src/App.js" <<'EOF'
console.log('demo');
EOF
        git -C "$tmpdir" init -q -b main
        git -C "$tmpdir" config user.name "MDS Test"
        git -C "$tmpdir" config user.email "mds-test@example.invalid"
        git -C "$tmpdir" remote add origin git@github.com:demo/private.git
        git -C "$tmpdir" add VERSION app
        git -C "$tmpdir" commit -qm "test fixture"
        commit="$(git -C "$tmpdir" rev-parse HEAD)"

        cat >"$tmpdir/app/dashboard/drone-dashboard/build/asset-manifest.json" <<'EOF'
{{"files":{{}}}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/index.html" <<'EOF'
<!doctype html><title>MDS</title>
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/static/js/main.js" <<'EOF'
console.log('built dashboard');
EOF
        DASHBOARD_BUILD_GCS_PORT=5030 \
        DASHBOARD_BUILD_DRONE_PORT=7070 \
        DASHBOARD_BUILD_SERVER_URL= \
        DASHBOARD_BUILD_MAPBOX_ACCESS_TOKEN= \
        DASHBOARD_BUILD_MAPBOX_TOKEN= \
        DASHBOARD_BUILD_MAP_TOKEN= \
        DASHBOARD_BUILD_SOURCE_MAPS=false \
          python3 "$tmpdir/tools/dashboard_build_artifact.py" package \
            --build-dir "$tmpdir/app/dashboard/drone-dashboard/build" \
            --package-lock "$tmpdir/app/dashboard/drone-dashboard/package-lock.json" \
            --version-file "$tmpdir/VERSION" \
            --repository demo/private \
            --commit "$commit" \
            --ref refs/heads/main \
            --ref-name main \
            --display-ref main \
            --run-id 123 \
            --run-attempt 1 \
            --output-dir "$tmpdir/artifact" >/dev/null
        python3 - <<'PY' "$tmpdir"
import os
import sys
import time
from pathlib import Path

# A valid archive may have been built before the production checkout occurred.
# Source mtimes therefore cannot be the authority for a prebuilt artifact.
root = Path(sys.argv[1])
future = time.time() + 120
os.utime(root / "app/dashboard/drone-dashboard/src/App.js", (future, future))
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        parse_arguments --prod --require-prebuilt-dashboard
        [[ "$DEPLOYMENT_MODE" == "production" ]]
        [[ "$REQUIRE_PREBUILT_DASHBOARD" == "true" ]]
        RUN_GUI_APP="true"
        build_react_app() {{ printf 'build\n' >>"$tmpdir/calls"; return 90; }}
        ensure_nodejs_in_path() {{ printf 'node\n' >>"$tmpdir/calls"; return 91; }}
        prepare_react_runtime
        get_react_command >/dev/null
        [[ ! -e "$tmpdir/calls" ]]
        DEV_GCS_PORT=5040
        if prepare_react_runtime; then
            echo "unexpected acceptance for incompatible dashboard API port" >&2
            exit 1
        fi
        DEV_GCS_PORT=5030
        [[ ! -e "$tmpdir/calls" ]]
        printf 'tampered' >>"$tmpdir/app/dashboard/drone-dashboard/build/index.html"
        if prepare_react_runtime; then
            echo "unexpected acceptance of altered prebuilt dashboard" >&2
            exit 1
        fi
        [[ ! -e "$tmpdir/calls" ]]
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/index.html" <<'EOF'
<!doctype html><title>MDS</title>
EOF
        printf 'tampered' >>"$tmpdir/app/dashboard/drone-dashboard/build/static/js/main.js"
        if prepare_react_runtime; then
            echo "unexpected acceptance of altered dashboard asset" >&2
            exit 1
        fi
        [[ ! -e "$tmpdir/calls" ]]
        """
    )

    assert result.returncode == 0, result.stderr
    assert "Verified prebuilt dashboard" in result.stdout
    assert "no local npm/install/build work was run" in result.stdout
    assert "dashboard compile-input profile mismatch" in result.stderr
    assert "index_sha256 mismatch" in result.stderr
    assert "tree_sha256 mismatch" in result.stderr


def test_dashboard_start_prebuilt_policy_fails_closed_before_build_when_stale():
    start_script = REPO_ROOT / "app" / "linux_dashboard_start.sh"

    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/app/dashboard/drone-dashboard/src" \
                 "$tmpdir/app/dashboard/drone-dashboard/build" \
                 "$tmpdir/gcs-server"
        python3 - <<'PY' "$tmpdir" "{start_script}"
from pathlib import Path
import sys

tmpdir = Path(sys.argv[1])
start_script = Path(sys.argv[2])
script_text = start_script.read_text(encoding="utf-8")
prefix = script_text.split("# MAIN EXECUTION", 1)[0]
(tmpdir / "app" / "linux_dashboard_start.sh").write_text(prefix, encoding="utf-8")
PY
        cat >"$tmpdir/VERSION" <<'EOF'
5.5
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/package.json" <<'EOF'
{{"name":"demo-dashboard","version":"5.5"}}
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/src/App.js" <<'EOF'
console.log('new source');
EOF
        cat >"$tmpdir/app/dashboard/drone-dashboard/build/asset-manifest.json" <<'EOF'
{{"files":{{}}}}
EOF
        python3 - <<'PY' "$tmpdir"
from pathlib import Path
import os
import sys
import time

root = Path(sys.argv[1])
older = time.time() - 120
newer = time.time()
marker = root / "app/dashboard/drone-dashboard/build/asset-manifest.json"
source = root / "app/dashboard/drone-dashboard/src/App.js"
os.utime(marker, (older, older))
os.utime(source, (newer, newer))
PY
        source "$tmpdir/app/linux_dashboard_start.sh"
        DEPLOYMENT_MODE="production"
        RUN_GUI_APP="true"
        REQUIRE_PREBUILT_DASHBOARD="true"
        FORCE_REBUILD="false"
        build_react_app() {{ printf 'build\n' >>"$tmpdir/calls"; return 90; }}
        ensure_nodejs_in_path() {{ printf 'node\n' >>"$tmpdir/calls"; return 91; }}
        if prepare_react_runtime; then
            echo "unexpected prebuilt acceptance" >&2
            exit 1
        fi
        [[ ! -e "$tmpdir/calls" ]]
        """
    )

    assert result.returncode == 0, result.stderr
    assert "refusing npm/install/build work on this host" in result.stderr


def test_gcs_server_launcher_exports_sitl_runtime_env_from_system_config():
    launcher_script = REPO_ROOT / "gcs-server" / "start_gcs_server.sh"
    launcher_text = launcher_script.read_text(encoding="utf-8")

    assert "set -a" in launcher_text
    assert "MDS_MODE" in launcher_text
    assert "MDS_DOCKER_IMAGE" in launcher_text
    assert "MDS_SITL_GIT_SYNC" in launcher_text
    assert "MDS_SITL_REQUIREMENTS_SYNC" in launcher_text
    assert "new runtime/security settings" in launcher_text


def test_netbird_detail_parsers_extract_primary_identity_fields():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{NETWORK_LIB}"
        get_netbird_detail_output() {{
            cat <<'EOF'
Management: Connected to https://api.netbird.io:443
FQDN: node-101.netbird.example
NetBird IP: 192.0.2.101/16
EOF
        }}
        [[ "$(get_netbird_primary_ip)" == "192.0.2.101" ]]
        [[ "$(get_netbird_management_url)" == "https://api.netbird.io:443" ]]
        [[ "$(get_netbird_fqdn)" == "node-101.netbird.example" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_repo_structure_validation_accepts_current_led_indicator_layout():
    result = run_bash(
        f"""
        MDS_INSTALL_DIR="{REPO_ROOT}"
        MDS_USER="droneshow"
        log_step() {{ :; }}
        log_error() {{ :; }}
        is_dry_run() {{ return 1; }}
        source "{REPO_LIB}"
        validate_repo_structure
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_setup_phase_returns_auto_config_status_in_non_interactive_mode():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        print_phase_header() {{ :; }}
        print_section() {{ :; }}
        set_led_state() {{ :; }}
        display_mavlink_status() {{ :; }}
        check_mavlink_router_installed() {{ return 1; }}
        check_mavlink_router_running() {{ return 1; }}
        run_mavlink_auto_config() {{ return 7; }}
        NON_INTERACTIVE=true
        MAVLINK_SKIP=false
        MAVLINK_AUTO=false
        MAVLINK_UART=""
        MAVLINK_ENDPOINTS=""
        run_mavlink_setup_phase
        [[ "$?" -eq 7 ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_auto_config_applies_serial_fix_on_raspberry_pi():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        log_step() {{ :; }}
        log_info() {{ echo "$1"; }}
        log_success() {{ :; }}
        is_raspberry_pi() {{ return 0; }}
        check_serial_console_enabled() {{ return 0; }}
        check_uart_enabled() {{ return 1; }}
        auto_fix_uart_config() {{ echo "serial-fix"; return 0; }}
        check_mavlink_router_installed() {{ return 0; }}
        detect_uart_device() {{ echo "/dev/ttyS0"; }}
        run_mavlink_configure_headless() {{ return 0; }}
        verify_mavlink_service() {{ return 0; }}
        GCS_IP="192.0.2.10"
        run_mavlink_auto_config >/tmp/mavlink_auto_fix_output.txt
        grep -q "serial-fix" /tmp/mavlink_auto_fix_output.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_auto_config_does_not_derive_push_from_gcs_ip():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        capture_file="$(mktemp)"
        trap 'rm -f "$capture_file"' EXIT
        is_raspberry_pi() {{ return 1; }}
        clone_mavlink_anywhere() {{ return 0; }}
        check_mavlink_router_installed() {{ return 0; }}
        detect_uart_device() {{ echo "/dev/ttyS0"; }}
        run_mavlink_configure_headless() {{ printf '%s\n' "$3" >"$capture_file"; }}
        verify_mavlink_service() {{ return 0; }}
        GCS_IP="192.0.2.10"
        MAVLINK_PUSH_ENDPOINT=""
        run_mavlink_auto_config >/dev/null
        [[ "$(cat "$capture_file")" == "$MDS_DEFAULT_ENDPOINTS" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_auto_config_adds_only_explicit_push_endpoint():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        capture_file="$(mktemp)"
        trap 'rm -f "$capture_file"' EXIT
        is_raspberry_pi() {{ return 1; }}
        clone_mavlink_anywhere() {{ return 0; }}
        check_mavlink_router_installed() {{ return 0; }}
        detect_uart_device() {{ echo "/dev/ttyS0"; }}
        run_mavlink_configure_headless() {{ printf '%s\n' "$3" >"$capture_file"; }}
        verify_mavlink_service() {{ return 0; }}
        GCS_IP="192.0.2.10"
        MAVLINK_PUSH_ENDPOINT="gcs.example:24550"
        run_mavlink_auto_config >/dev/null
        [[ "$(cat "$capture_file")" == "$MDS_DEFAULT_ENDPOINTS,gcs.example:24550" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_headless_options_preserve_endpoint_list_and_honor_explicit_push():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        capture_file="$(mktemp)"
        trap 'rm -f "$capture_file"' EXIT
        print_phase_header() {{ :; }}
        set_led_state() {{ :; }}
        state_get_value() {{ :; }}
        display_mavlink_status() {{ :; }}
        check_mavlink_router_installed() {{ return 0; }}
        check_mavlink_router_running() {{ return 0; }}
        clone_mavlink_anywhere() {{ return 0; }}
        detect_uart_device() {{ echo "/dev/ttyS0"; }}
        run_mavlink_configure_headless() {{ printf '%s\n' "$3" >"$capture_file"; }}
        verify_mavlink_service() {{ return 0; }}
        NON_INTERACTIVE=true
        MAVLINK_SKIP=false
        MAVLINK_AUTO=false
        MAVLINK_UART=""
        MAVLINK_ENDPOINTS="127.0.0.1:14540,127.0.0.1:12550,192.0.2.77:24550"
        MAVLINK_PUSH_ENDPOINT="192.0.2.77:24550"
        GCS_IP="192.0.2.10"
        run_mavlink_setup_phase >/dev/null
        [[ "$(cat "$capture_file")" == "127.0.0.1:14540,127.0.0.1:12550,192.0.2.77:24550" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_push_endpoint_rejects_ambiguous_or_invalid_values():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        ! validate_mavlink_push_endpoint "192.0.2.10"
        ! validate_mavlink_push_endpoint "192.0.2.10:0"
        ! validate_mavlink_push_endpoint "192.0.2.10:65536"
        ! validate_mavlink_push_endpoint "one.example:24550,two.example:24550"
        ! validate_mavlink_push_endpoint "bad host:24550"
        ! validate_mavlink_push_endpoint "[2001:db8::1]:24550"
        validate_mavlink_push_endpoint "gcs.example:24550"
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_auto_config_rejects_malformed_push_before_install_work():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        clone_mavlink_anywhere() {{ echo unexpected-clone; return 0; }}
        MAVLINK_PUSH_ENDPOINT="bad endpoint:24550"
        output="$(run_mavlink_auto_config 2>&1)" && exit 1
        [[ "$output" != *unexpected-clone* ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_push_endpoint_alone_does_not_overwrite_existing_configuration():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVLINK_SETUP_LIB}"
        print_phase_header() {{ :; }}
        set_led_state() {{ :; }}
        state_get_value() {{ :; }}
        display_mavlink_status() {{ :; }}
        clone_mavlink_anywhere() {{ echo unexpected-clone; return 0; }}
        NON_INTERACTIVE=true
        MAVLINK_SKIP=false
        MAVLINK_AUTO=false
        MAVLINK_UART=""
        MAVLINK_ENDPOINTS=""
        MAVLINK_PUSH_ENDPOINT="192.0.2.77:24550"
        output="$(run_mavlink_setup_phase 2>&1)" && exit 1
        [[ "$output" == *"requires --mavlink-auto or an explicit --mavlink-endpoints"* ]]
        [[ "$output" != *unexpected-clone* ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavsdk_binary_name_resolution_supports_arm64_without_array_errors():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVSDK_LIB}"
        get_architecture() {{ echo arm64; }}
        [[ "$(get_mavsdk_binary_name)" == "mavsdk_server_linux-arm64-musl" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_legacy_latest_helper_uses_reviewed_manifest_not_network():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{MAVSDK_LIB}"
        log_step() {{ echo "$1" >&2; }}
        log_success() {{ echo "$1" >&2; }}
        log_warn() {{ echo "$1" >&2; }}
        curl() {{ exit 99; }}
        [[ "$(fetch_latest_version)" == "v4.0.5" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_service_source_path_maps_known_units_without_associative_array_lookup():
    result = run_bash(
        f"""
        source "{COMMON_LIB}"
        source "{SERVICES_LIB}"
        [[ "$(service_source_path led_indicator.service)" == "tools/led_indicator/led_indicator.service" ]]
        [[ "$(service_source_path coordinator.service)" == "tools/coordinator.service" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_self_heals_missing_mavsdk_server_runtime_artifact(tmp_path):
    repo_dir = tmp_path / "repo"
    tools_dir = repo_dir / "tools"
    tools_dir.mkdir(parents=True)
    downloader = tools_dir / "download_mavsdk_server.sh"
    downloader.write_text(
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        "printf 'binary' >\"${MDS_INSTALL_DIR}/mavsdk_server\"\n",
        encoding="utf-8",
    )
    downloader.chmod(0o755)

    result = run_bash(
        f"""
        source "{GIT_SYNC_SCRIPT}"
        log_info() {{ :; }}
        log_warn() {{ :; }}
        log_debug() {{ :; }}
        export MDS_INSTALL_DIR="{repo_dir}"
        REPO_DIR="{repo_dir}"
        ensure_mavsdk_runtime_artifact
        [[ "$MAVSDK_RUNTIME_STATUS" == "provisioned" ]]
        [[ -x "{repo_dir}/mavsdk_server" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_common_lib_respects_runtime_user_and_install_dir_overrides():
    result = run_bash(
        f"""
        MDS_USER="skyfleet"
        MDS_HOME="/srv/skyfleet"
        MDS_INSTALL_DIR="/srv/skyfleet/mds"
        source "{COMMON_LIB}"
        [[ "$MDS_USER" == "skyfleet" ]]
        [[ "$MDS_HOME" == "/srv/skyfleet" ]]
        [[ "$MDS_INSTALL_DIR" == "/srv/skyfleet/mds" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_common_lib_loads_git_tracked_deployment_profile_defaults():
    common_text = COMMON_LIB.read_text()
    loader_text = (REPO_ROOT / "tools" / "load_deployment_profile.sh").read_text()

    assert 'DEPLOYMENT_PROFILE_LOADER="${MDS_REPO_ROOT}/tools/load_deployment_profile.sh"' in common_text
    assert 'source "${MDS_DEPLOYMENT_PROFILE_FILE}"' in loader_text
    assert 'MDS_DEFAULT_REPO_URL_HTTPS' in loader_text
    assert 'MDS_DEFAULT_REPO_URL_SSH' in loader_text
    assert 'MDS_DEFAULT_BRANCH' in loader_text
    assert 'MDS_DEFAULT_CONNECTIVITY_BACKEND' in loader_text
    assert 'MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS' in loader_text
    assert 'MDS_DEFAULT_SMART_WIFI_MANAGER_REF' in loader_text
    assert 'MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE' in loader_text
    assert 'MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS' in loader_text
    assert 'MDS_DEFAULT_MAVLINK_ANYWHERE_REF' in loader_text


def test_node_repo_reconcile_updates_remote_to_requested_runtime_repo():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        git init -q "$repo_dir"
        git -C "$repo_dir" remote add origin git@github.com:demo/old-mds.git
        sudo() {{
            if [[ "$1" == "-u" ]]; then
                shift 2
            fi
            "$@"
        }}
        log_info() {{ :; }}
        log_error() {{ echo "$1" >&2; }}
        MDS_USER="$(whoami)"
        MDS_HOME="$tmpdir/home"
        MDS_INSTALL_DIR="$repo_dir"
        MDS_DEFAULT_REPO_SLUG="demo/customer-mds"
        MDS_DEFAULT_REPO_URL_SSH="git@github.com:demo/customer-mds.git"
        MDS_DEFAULT_REPO_URL_HTTPS="https://github.com/demo/customer-mds.git"
        MDS_DEFAULT_BRANCH="main"
        source "{COMMON_LIB}"
        source "{REPO_LIB}"
        reconcile_repo_checkout_remote "https://github.com/demo/customer-mds.git"
        [[ "$(git -C "$repo_dir" remote get-url origin)" == "https://github.com/demo/customer-mds.git" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_node_repo_runtime_uses_configured_ssh_key_file():
    result = run_bash(
        f"""
        sudo() {{
            if [[ "$1" == "-u" ]]; then
                shift 2
            fi
            "$@"
        }}
        fakebin="$(mktemp -d)"
        cat >"$fakebin/git" <<'EOF'
#!/bin/sh
printf '%s\n' "$GIT_SSH_COMMAND"
EOF
        chmod +x "$fakebin/git"
        PATH="$fakebin:$PATH"
        MDS_USER="$(whoami)"
        MDS_HOME="$(mktemp -d)"
        MDS_INSTALL_DIR="$MDS_HOME/repo"
        MDS_DEFAULT_REPO_SLUG="demo/customer-mds"
        MDS_DEFAULT_REPO_URL_SSH="git@github.com:demo/customer-mds.git"
        MDS_DEFAULT_REPO_URL_HTTPS="https://github.com/demo/customer-mds.git"
        MDS_DEFAULT_BRANCH="main"
        MDS_GIT_SSH_KEY_FILE="/tmp/customer_node_runtime_key"
        source "{COMMON_LIB}"
        source "{REPO_LIB}"
        run_git_as_mds_user_for_repo "git@github.com:demo/private.git" status >/tmp/node_repo_runtime_ssh.txt
        grep -q '/tmp/customer_node_runtime_key' /tmp/node_repo_runtime_ssh.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_repo_reconcile_updates_remote_to_requested_runtime_repo():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        home_dir="$tmpdir/home"
        mkdir -p "$home_dir"
        git init -q "$repo_dir"
        git -C "$repo_dir" remote add origin git@github.com:demo/old-mds.git
        HOME="$home_dir"
        log_info() {{ :; }}
        log_error() {{ echo "$1" >&2; }}
        log_success() {{ :; }}
        MDS_DEFAULT_REPO_SLUG="demo/customer-mds"
        MDS_DEFAULT_REPO_URL_HTTPS="https://github.com/demo/customer-mds.git"
        MDS_DEFAULT_REPO_URL_SSH="git@github.com:demo/customer-mds.git"
        MDS_DEFAULT_BRANCH="main"
        source "{GCS_COMMON_LIB}"
        source "{GCS_REPO_LIB}"
        reconcile_gcs_repo_checkout_remote "$repo_dir" "https://github.com/demo/customer-mds.git"
        [[ "$(git -C "$repo_dir" remote get-url origin)" == "https://github.com/demo/customer-mds.git" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_install_service_renders_runtime_user_and_install_dir():
    result = run_bash(
        f"""
        set -e
        tmpdir="$(mktemp -d)"
        MDS_USER="skyfleet"
        MDS_HOME="/srv/skyfleet"
        MDS_INSTALL_DIR="{REPO_ROOT}"
        MDS_SYSTEMD_DIR="$tmpdir/systemd"
        MDS_LOCAL_ENV_FILE="$tmpdir/local.env"
        mkdir -p "$MDS_SYSTEMD_DIR"
        source "{COMMON_LIB}"
        source "{SERVICES_LIB}"
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_warn() {{ echo "$1" >&2; }}
        log_success() {{ :; }}
        backup_file() {{ :; }}
        chown() {{ :; }}
        python3() {{ "{sys.executable}" "$@"; }}
        is_dry_run() {{ return 1; }}
        install_service coordinator.service tools/coordinator.service
        service_file="$MDS_SYSTEMD_DIR/coordinator.service"
        test -f "$service_file"
        grep -q '^User=skyfleet$' "$service_file"
        grep -q '^Group=skyfleet$' "$service_file"
        grep -q '^WorkingDirectory={REPO_ROOT}$' "$service_file"
        grep -q '__MDS_' "$service_file" && exit 1 || true
        """
    )

    assert result.returncode == 0, result.stderr


def test_repo_verification_uses_deployment_profile_defaults_not_params_file():
    gcs_repo_text = (REPO_ROOT / "tools" / "mds_gcs_init_lib" / "gcs_repo.sh").read_text()
    node_repo_text = REPO_LIB.read_text()

    assert "deployment/defaults.env is the repo-owned default layer" in gcs_repo_text
    assert "src/params.py fallback repo settings" not in gcs_repo_text
    assert "deployment/defaults.env repo URL" in node_repo_text
    assert "params.py GIT_REPO_URL" not in node_repo_text


def test_run_services_phase_reconciles_runtime_services_after_enable():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        MDS_USER="$(id -un)"
        MDS_HOME="$tmpdir/home"
        MDS_INSTALL_DIR="$tmpdir/repo"
        mkdir -p "$MDS_HOME" "$MDS_INSTALL_DIR"
        source "{COMMON_LIB}"
        source "{SERVICES_LIB}"
        SKIP_SERVICES="false"
        print_phase_header() {{ :; }}
        print_section() {{ :; }}
        set_led_state() {{ :; }}
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_warn() {{ :; }}
        log_success() {{ :; }}
        is_dry_run() {{ return 1; }}
        configure_sudoers() {{ :; }}
        configure_polkit() {{ :; }}
        configure_gpio_access() {{ :; }}
        install_all_services() {{ echo install; }}
        reload_systemd() {{ echo reload; }}
        enable_all_services() {{ echo enable; }}
        reconcile_runtime_services() {{ echo reconcile; }}
        verify_services() {{ echo verify; }}
        run_services_phase
        """
    )

    assert result.returncode == 0, result.stderr
    assert "install" in result.stdout
    assert "reload" in result.stdout
    assert "enable" in result.stdout
    assert "reconcile" in result.stdout
    assert "verify" in result.stdout


# The shell fixture runs sudo as the test user. Still require the real file mode.
MOCK_UNIT_OWNER = 'unit_metadata_matches() { [[ -f "$1" && $(stat -c %a "$1") == 644 ]]; };'


def test_git_sync_service_updates_reenable_previously_enabled_units():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools/git_sync_mds" "$repo_dir/tools/led_indicator" "$systemd_dir" "$bin_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$repo_dir/tools/git_sync_mds/git_sync_mds.service"
        cp "{REPO_ROOT / 'tools' / 'led_indicator' / 'led_indicator.service'}" "$repo_dir/tools/led_indicator/led_indicator.service"

        cat > "$systemd_dir/coordinator.service" <<'EOF'
[Service]
ExecStart=/old/path/coordinator.py
EOF

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
[[ "$1" != -n ]] || shift
exec "$@"
EOF
        cat > "$bin_dir/systemd-analyze" <<'EOF'
#!/bin/bash
[[ "$1" == "verify" ]] || exit 1
[[ "$2" == *.service ]] || exit 1
exit 0
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-enabled --quiet coordinator.service") exit 0 ;;
  "daemon-reload") exit 0 ;;
  "reenable coordinator.service") exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemd-analyze" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; {MOCK_UNIT_OWNER} check_service_updates; service_file="$MDS_SYSTEMD_DIR/coordinator.service"; grep -q "^User=companion$" "$service_file"; grep -q "^WorkingDirectory=$REPO_DIR$" "$service_file"; grep -q "^ExecStart=$REPO_DIR/venv/bin/python $REPO_DIR/coordinator.py$" "$service_file"; printf "%s\\n" "${{UPDATED_SYSTEMD_UNITS[@]}}" | grep -qx "coordinator.service"'

        grep -q "^daemon-reload$" "$tmpdir/systemctl.log"
        grep -q "^reenable coordinator.service$" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_service_updates_skip_systemd_reconcile_for_sitl_runtime():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools" "$systemd_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"

        cat > "$systemd_dir/coordinator.service" <<'EOF'
[Service]
ExecStart=/old/path/coordinator.py
EOF

        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        MDS_MODE="sitl" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; {MOCK_UNIT_OWNER} check_service_updates; [[ "$SERVICE_RELOAD_STATUS" == "skipped" ]]; grep -q "^ExecStart=/old/path/coordinator.py$" "$MDS_SYSTEMD_DIR/coordinator.service"; [[ "${{#UPDATED_SYSTEMD_UNITS[@]}}" -eq 0 ]]'
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_service_updates_restore_previous_units_when_daemon_reload_fails():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools/git_sync_mds" "$repo_dir/tools/led_indicator" "$systemd_dir" "$bin_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$repo_dir/tools/git_sync_mds/git_sync_mds.service"
        cp "{REPO_ROOT / 'tools' / 'led_indicator' / 'led_indicator.service'}" "$repo_dir/tools/led_indicator/led_indicator.service"

        cat > "$systemd_dir/coordinator.service" <<'EOF'
[Service]
ExecStart=/old/path/coordinator.py
EOF

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
[[ "$1" != -n ]] || shift
exec "$@"
EOF
        cat > "$bin_dir/systemd-analyze" <<'EOF'
#!/bin/bash
[[ "$1" == "verify" ]] || exit 1
[[ "$2" == *.service ]] || exit 1
exit 0
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-enabled --quiet coordinator.service")
    exit 0
    ;;
  "daemon-reload")
    count=0
    if [[ -f "$TMPDIR/daemon-reload.count" ]]; then
      count=$(cat "$TMPDIR/daemon-reload.count")
    fi
    count=$((count + 1))
    printf '%s\\n' "$count" > "$TMPDIR/daemon-reload.count"
    if [[ "$count" -eq 1 ]]; then
      exit 1
    fi
    exit 0
    ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemd-analyze" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; {MOCK_UNIT_OWNER} check_service_updates; service_file="$MDS_SYSTEMD_DIR/coordinator.service"; grep -q "^ExecStart=/old/path/coordinator.py$" "$service_file"; [[ "${{#UPDATED_SYSTEMD_UNITS[@]}}" -eq 0 ]]'

        [[ "$(grep -c "^daemon-reload$" "$tmpdir/systemctl.log")" -eq 2 ]]
        ! grep -q "^reenable coordinator.service$" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_service_update_permission_failure_is_reported_as_deferred_action():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools/git_sync_mds" "$repo_dir/tools/led_indicator" "$systemd_dir" "$bin_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$repo_dir/tools/git_sync_mds/git_sync_mds.service"
        cp "{REPO_ROOT / 'tools' / 'led_indicator' / 'led_indicator.service'}" "$repo_dir/tools/led_indicator/led_indicator.service"

        cat > "$systemd_dir/git_sync_mds.service" <<'EOF'
[Service]
ExecStart=/old/path/update_repo_ssh.sh
EOF

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
[[ "$1" != -n ]] || shift
if [[ "$1" == "mv" ]]; then
  exit 1
fi
exec "$@"
EOF
        cat > "$bin_dir/systemd-analyze" <<'EOF'
#!/bin/bash
[[ "$1" == "verify" ]] || exit 1
[[ "$2" == *.service ]] || exit 1
exit 0
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemd-analyze"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; {MOCK_UNIT_OWNER} check_service_updates; [[ "$SERVICE_RELOAD_STATUS" == "warning" ]]; [[ "$SERVICE_RELOAD_MESSAGE" == *"could not be applied"* ]]; printf "%s\\n" "${{DEFERRED_UNIT_ACTIONS[@]}}" | grep -qx "git_sync_mds.service:manual_unit_update_required"'
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_service_unit_updates_do_not_restart_running_sync():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools/git_sync_mds" "$systemd_dir" "$bin_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$repo_dir/tools/git_sync_mds/git_sync_mds.service"

        cat > "$systemd_dir/git_sync_mds.service" <<'EOF'
[Service]
ExecStart=/old/path/update_repo_ssh.sh
EOF

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
[[ "$1" != -n ]] || shift
exec "$@"
EOF
        cat > "$bin_dir/systemd-analyze" <<'EOF'
#!/bin/bash
[[ "$1" == "verify" ]] || exit 1
[[ "$2" == *.service ]] || exit 1
exit 0
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-enabled --quiet git_sync_mds.service") exit 0 ;;
  "daemon-reload") exit 0 ;;
  "reenable git_sync_mds.service") exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemd-analyze" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; {MOCK_UNIT_OWNER} check_service_updates; service_file="$MDS_SYSTEMD_DIR/git_sync_mds.service"; grep -q "^User=companion$" "$service_file"; grep -q "^WorkingDirectory=$REPO_DIR$" "$service_file"; grep -q "^ExecStart=$REPO_DIR/tools/update_repo_ssh.sh$" "$service_file"; printf "%s\\n" "${{UPDATED_SYSTEMD_UNITS[@]}}" | grep -qx "git_sync_mds.service"'

        grep -q "^daemon-reload$" "$tmpdir/systemctl.log"
        grep -q "^reenable git_sync_mds.service$" "$tmpdir/systemctl.log"
        ! grep -q "restart git_sync_mds.service" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_runtime_restart_schedules_coordinator_when_active():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir" "$bin_dir" "$home_dir/logs"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
if [[ "$1" == "-n" && "$2" == "-l" ]]; then
  shift 2
  printf '%s\n' "$*"
  exit 0
fi
if [[ "$1" == "-n" ]]; then
  shift
fi
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-active --quiet coordinator.service") exit 0 ;;
  "is-failed --quiet coordinator.service") exit 1 ;;
  "restart coordinator") exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_SYSTEMCTL_CMD="$bin_dir/systemctl" \
        RUNTIME_RESTART_DELAY_SECONDS=0 \
        bash --noprofile --norc -c 'source "{GIT_SYNC_SCRIPT}"; is_effective_root() {{ return 1; }}; mark_coordinator_restart_needed "runtime files changed"; apply_post_sync_service_actions; wait'

        grep -q "is-active --quiet coordinator.service" "$tmpdir/systemctl.log"
        grep -q "restart coordinator" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_runtime_restart_runs_directly_for_root_without_sudo():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/root"
        mkdir -p "$repo_dir" "$bin_dir" "$home_dir/logs"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
exit 127
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-active --quiet coordinator.service") exit 0 ;;
  "is-failed --quiet coordinator.service") exit 1 ;;
  "restart coordinator") exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:/usr/bin:/bin" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="root" \
        REPO_USER="root" \
        REPO_DIR="$repo_dir" \
        MDS_SYSTEMCTL_CMD="$bin_dir/systemctl" \
        RUNTIME_RESTART_DELAY_SECONDS=0 \
        bash --noprofile --norc -c 'source "{GIT_SYNC_SCRIPT}"; is_effective_root() {{ return 0; }}; mark_coordinator_restart_needed "runtime files changed"; apply_post_sync_service_actions; wait'

        grep -q "restart coordinator" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_runtime_restart_falls_back_to_main_pid_signal_when_sudo_restart_fails():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir" "$bin_dir" "$home_dir/logs"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
if [[ "$1" == "-n" ]]; then
  shift
fi
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-active --quiet coordinator.service") exit 0 ;;
  "is-failed --quiet coordinator.service") exit 1 ;;
  "show --property MainPID --value coordinator.service") printf '4242\\n'; exit 0 ;;
  "restart coordinator"|"restart coordinator.service") exit 1 ;;
esac
exit 1
EOF
        cat > "$bin_dir/kill" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/kill.log"
exit 0
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl" "$bin_dir/kill"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_SYSTEMCTL_CMD="$bin_dir/systemctl" \
        MDS_KILL_CMD="$bin_dir/kill" \
        RUNTIME_RESTART_DELAY_SECONDS=0 \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; mark_coordinator_restart_needed "repository revision changed"; apply_post_sync_service_actions'

        for _ in $(seq 1 20); do
          if grep -q -- "-KILL 4242" "$tmpdir/kill.log"; then
            exit 0
          fi
          sleep 0.1
        done
        exit 1
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_runtime_restart_keeps_inactive_coordinator_stopped():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir" "$bin_dir" "$home_dir/logs"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
if [[ "$1" == "-n" && "$2" == "-l" ]]; then
  exit 1
fi
if [[ "$1" == "-n" ]]; then
  shift
fi
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "is-active --quiet coordinator.service") exit 1 ;;
  "is-failed --quiet coordinator.service") exit 1 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_SYSTEMCTL_CMD="$bin_dir/systemctl" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; mark_coordinator_restart_needed "runtime files changed"; apply_post_sync_service_actions; ! grep -q "restart coordinator" "$TMPDIR/systemctl.log"'

        grep -q "is-active --quiet coordinator.service" "$tmpdir/systemctl.log"
        grep -q "is-failed --quiet coordinator.service" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_service_actions_record_deferred_unit_apply_paths():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir" "$bin_dir" "$home_dir/logs"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
case "$*" in
  "is-active --quiet coordinator.service") exit 1 ;;
  "is-failed --quiet coordinator.service") exit 1 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_SYSTEMCTL_CMD="$bin_dir/systemctl" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; SERVICE_RELOAD_REQUIRED=true; UPDATED_SYSTEMD_UNITS=("git_sync_mds.service" "led_indicator.service"); mark_coordinator_restart_needed "runtime files changed"; apply_post_sync_service_actions; printf "%s\\n" "${{DEFERRED_UNIT_ACTIONS[@]}}" | grep -qx "git_sync_mds.service:next_invocation"; printf "%s\\n" "${{DEFERRED_UNIT_ACTIONS[@]}}" | grep -qx "led_indicator.service:next_boot"; printf "%s\\n" "${{DEFERRED_UNIT_ACTIONS[@]}}" | grep -qx "coordinator.service:inactive_left_stopped"'
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_repo_revision_change_marks_coordinator_restart_by_default():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir" "$home_dir/logs"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name Test
        printf "one\\n" > "$repo_dir/runtime.txt"
        git -C "$repo_dir" add runtime.txt
        git -C "$repo_dir" commit -q -m initial
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        printf "two\\n" > "$repo_dir/runtime.txt"
        git -C "$repo_dir" add runtime.txt
        git -C "$repo_dir" commit -q -m update
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"

        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        OLD_HEAD="$old_head" \
        NEW_HEAD="$new_head" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; check_repo_update_restart_policy "$OLD_HEAD" "$NEW_HEAD"; [[ "$COORDINATOR_RESTART_NEEDED" == "true" ]]; printf "%s\\n" "${{COORDINATOR_RESTART_REASONS[@]}}" | grep -qx "repository revision changed"'
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_runtime_state_persists_post_sync_summary():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/home/logs" "$tmpdir/repo/.git"
        HOME="$tmpdir/home"
        REPO_DIR="$tmpdir/repo"
        MDS_GIT_SYNC_STATE_FILE="$tmpdir/last_result.env"
        BRANCH_NAME="fleet-test"
        source "{GIT_SYNC_SCRIPT}"
        UPDATED_SYSTEMD_UNITS=("coordinator.service" "git_sync_mds.service")
        DEFERRED_UNIT_ACTIONS=("git_sync_mds.service:next_invocation")
        SERVICE_RELOAD_STATUS="updated"
        SERVICE_RELOAD_MESSAGE="Systemd unit updates were applied successfully."
        COORDINATOR_RESTART_REASONS=("runtime files changed")
        COORDINATOR_RESTART_SCHEDULED=true
        CONNECTIVITY_RECONCILE_STATUS="success"
        MAVLINK_RUNTIME_RECONCILE_STATUS="warning"
        MAVSDK_RUNTIME_STATUS="provisioned"
        REQUIREMENTS_UPDATE_STATUS="updated"
        persist_git_sync_state "success" "Git synchronization completed successfully"
        grep -q '^status=success$' "$tmpdir/last_result.env"
        grep -q '^updated_units=coordinator.service,git_sync_mds.service$' "$tmpdir/last_result.env"
        grep -q '^service_reload_status=updated$' "$tmpdir/last_result.env"
        grep -q '^service_reload_message=Systemd unit updates were applied successfully.$' "$tmpdir/last_result.env"
        grep -q '^deferred_unit_actions=git_sync_mds.service:next_invocation$' "$tmpdir/last_result.env"
        grep -q '^coordinator_restart_scheduled=true$' "$tmpdir/last_result.env"
        grep -q '^connectivity_reconcile_status=success$' "$tmpdir/last_result.env"
        grep -q '^mavlink_runtime_reconcile_status=warning$' "$tmpdir/last_result.env"
        grep -q '^mavsdk_runtime_status=provisioned$' "$tmpdir/last_result.env"
        grep -q '^requirements_update_status=updated$' "$tmpdir/last_result.env"
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_runtime_state_defaults_to_user_home_state_dir():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/home/logs" "$tmpdir/repo/.git"
        HOME="$tmpdir/home"
        REPO_DIR="$tmpdir/repo"
        BRANCH_NAME="fleet-test"
        source "{GIT_SYNC_SCRIPT}"
        persist_git_sync_state "success" "ok"
        test -f "$tmpdir/home/.local/state/mds/git-sync/last_result.env"
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_service_template_omits_no_new_privileges():
    service_text = (REPO_ROOT / "tools" / "git_sync_mds" / "git_sync_mds.service").read_text(encoding="utf-8")

    assert "NoNewPrivileges=yes" not in service_text


def test_git_sync_service_template_sources_gcs_env_before_local_env():
    service_text = (REPO_ROOT / "tools" / "git_sync_mds" / "git_sync_mds.service").read_text(encoding="utf-8")

    assert "EnvironmentFile=-/etc/mds/gcs.env" in service_text
    assert service_text.index("EnvironmentFile=-/etc/mds/gcs.env") < service_text.index("EnvironmentFile=-/etc/mds/local.env")


def test_git_sync_service_template_validation_uses_service_suffix():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        bin_dir="$tmpdir/bin"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools/git_sync_mds" "$bin_dir" "$home_dir/logs"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$repo_dir/tools/git_sync_mds/git_sync_mds.service"

        cat > "$bin_dir/systemd-analyze" <<'EOF'
#!/bin/bash
[[ "$1" == "verify" ]] || exit 1
[[ "$2" == *.service ]] || exit 1
exit 0
EOF
        chmod +x "$bin_dir/systemd-analyze"

        PATH="$bin_dir:$PATH" \
        HOME="$home_dir" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_USER="companion" \
        MDS_HOME="$home_dir" \
        MDS_INSTALL_DIR="$repo_dir" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; validate_post_sync_service_template "tools/git_sync_mds/git_sync_mds.service"'
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_runtime_env_prefers_local_over_gcs_and_user_env():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        config_dir="$tmpdir/config"
        user_env_dir="$tmpdir/home/.config/mds"
        mkdir -p "$repo_dir/.git" "$config_dir" "$user_env_dir" "$tmpdir/home/logs"

        cat > "$config_dir/gcs.env" <<'EOF'
MDS_REPO_URL=git@github.com:example-org/gcs.git
MDS_BRANCH=ops
MDS_INSTALL_DIR=/srv/gcs
EOF

        cat > "$config_dir/local.env" <<'EOF'
MDS_REPO_URL=git@github.com:example-org/node.git
MDS_BRANCH=field
EOF

        cat > "$user_env_dir/env" <<'EOF'
MDS_BRANCH=user
MDS_GIT_AUTO_PUSH=false
EOF

        HOME="$tmpdir/home" \
        USER="companion" \
        REPO_USER="companion" \
        REPO_DIR="$repo_dir" \
        MDS_GCS_ENV_FILE="$config_dir/gcs.env" \
        MDS_LOCAL_ENV_FILE="$config_dir/local.env" \
        MDS_USER_ENV_FILE="$user_env_dir/env" \
        bash -lc 'source "{GIT_SYNC_SCRIPT}"; load_runtime_env_files; refresh_derived_runtime_paths; [[ "$MDS_REPO_URL" == "git@github.com:example-org/node.git" ]]; [[ "$MDS_BRANCH" == "user" ]]; [[ "$MDS_INSTALL_DIR" == "/srv/gcs" ]]; [[ "$MDS_GIT_AUTO_PUSH" == "false" ]]; [[ "$REPO_DIR" == "/srv/gcs" ]]; [[ "$LED_CMD" == "/srv/gcs/venv/bin/python /srv/gcs/led_indicator.py" ]]'
        """
    )

    assert result.returncode == 0, result.stderr


def test_python_env_prefers_node_requirements_when_present():
    result = run_bash(
        f"""
        MDS_INSTALL_DIR="{REPO_ROOT}"
        MDS_USER="droneshow"
        log_step() {{ :; }}
        log_info() {{ echo "$1"; }}
        log_error() {{ echo "$1" >&2; }}
        is_dry_run() {{ return 0; }}
        source "{PYTHON_ENV_LIB}"
        install_requirements
        """
    )

    assert result.returncode == 0, result.stderr
    assert "requirements-node.txt" in result.stdout


def test_setup_local_env_writes_clean_override_lines():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        MDS_CONFIG_DIR="$tmpdir"
        MDS_LOCAL_ENV="$tmpdir/local.env"
        MDS_VERSION="4.5.0"
        MDS_GIT_AUTH_TOKEN_FILE="/home/droneshow/.mds_git_read_token"
        MDS_GIT_SSH_KEY_FILE="/home/droneshow/.ssh/customer_git_read_key"
        log_step() {{ :; }}
        log_success() {{ :; }}
        is_dry_run() {{ return 1; }}
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'identity.sh'}"
        setup_local_env 101 192.0.2.10 git@github.com:example-org/private-mds.git main http://192.0.2.10:5030
        grep -q '^MDS_HW_ID=101$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_CONNECTIVITY_BACKEND=none$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_MAVLINK_ANYWHERE_INSTALL_DIR=/opt/mavlink-anywhere$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=127.0.0.1:9070$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_MAVLINK_ANYWHERE_SKIP_DASHBOARD=false$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_GCS_IP=192.0.2.10$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_GCS_API_BASE_URL=http://192.0.2.10:5030$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_REPO_URL=git@github.com:example-org/private-mds.git$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_BRANCH=main$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_GIT_AUTH_TOKEN_FILE=/home/droneshow/.mds_git_read_token$' "$MDS_LOCAL_ENV"
        grep -q '^MDS_GIT_SSH_KEY_FILE=/home/droneshow/.ssh/customer_git_read_key$' "$MDS_LOCAL_ENV"
        ! grep -q '^MDS_HW_ID=.*#' "$MDS_LOCAL_ENV"
        """
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("policy,import_mode", [("fleet-merge", "merge"), ("fleet-strict", "replace")])
def test_reconcile_connectivity_keeps_node_wifi_interface_when_importing_repo_profile(policy, import_mode):
    result = run_bash(
        f"""
        set -e
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/deployment/connectivity/smart-wifi-manager"
        mkdir -p "$repo_dir/tools"
        cp "{RECONCILE_CONNECTIVITY_SCRIPT}" "$repo_dir/tools/reconcile_connectivity.sh"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment/defaults.env" <<'EOF'
MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS=https://github.com/demo/smart-wifi-manager.git
MDS_DEFAULT_SMART_WIFI_MANAGER_REF=v9.9.9
EOF
        cat > "$repo_dir/deployment/connectivity/smart-wifi-manager/profile.json" <<'EOF'
{{"mode":"{policy}","interface":"wlan-fleet","profiles":[]}}
EOF
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        printf '%s\n' '{{"interface":"wlan-local"}}' > "$config_dir/wifi.json"
        cat > "$config_dir/local.env" <<'EOF'
MDS_CONNECTIVITY_BACKEND=smart-wifi-manager
MDS_SMART_WIFI_MANAGER_INSTALL_DIR=TMPDIR_REPLACE/swm
MDS_SMART_WIFI_MANAGER_CONFIG_FILE=TMPDIR_REPLACE/etc-mds/wifi.json
MDS_SMART_WIFI_MANAGER_MODE={policy}
MDS_SMART_WIFI_MANAGER_IMPORT_MODE={import_mode}
MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN=0.0.0.0:9080
EOF
        sed -i "s|TMPDIR_REPLACE|$tmpdir|g" "$config_dir/local.env"
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$TMPDIR/git_args.txt"
if [[ "$1" == "clone" ]]; then
    target="${{@: -1}}"
    mkdir -p "$target/.git"
    cat > "$target/install.sh" <<'EOS'
#!/bin/bash
printf '%s\n' "$*" > "$TMPDIR/install_args.txt"
EOS
    chmod +x "$target/install.sh"
    cat > "$target/configure_smart_wifi_manager.sh" <<'EOS'
#!/bin/bash
printf '%s\n' "$*" > "$TMPDIR/configure_args.txt"
previous=""
for arg in "$@"; do
    if [[ "$previous" == "--import" ]]; then
        cp "$arg" "$TMPDIR/import_payload.json"
    fi
    previous="$arg"
done
EOS
    chmod +x "$target/configure_smart_wifi_manager.sh"
fi
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/systemctl"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_CONNECTIVITY_STATE_DIR="$tmpdir/state" MDS_LOCAL_ENV_FILE="$config_dir/local.env" bash "$repo_dir/tools/reconcile_connectivity.sh" apply --force
        grep -q -- 'clone --depth 1 --branch v9.9.9 https://github.com/demo/smart-wifi-manager.git' "$tmpdir/git_args.txt"
        grep -q -- '--dashboard-version v9.9.9' "$tmpdir/install_args.txt"
        if grep -q -- '--import '"$repo_dir"'/deployment/connectivity/smart-wifi-manager/profile.json' "$tmpdir/configure_args.txt"; then exit 1; fi
        grep -q '"mode":"manage"' "$tmpdir/import_payload.json"
        grep -q '"interface":"wlan-local"' "$tmpdir/import_payload.json"
        grep -q -- '--import-mode {import_mode}' "$tmpdir/configure_args.txt"
        grep -q -- '--mode manage' "$tmpdir/configure_args.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_reconcile_connectivity_updates_existing_runtime_with_safe_directory():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        install_dir="$tmpdir/swm"
        mkdir -p "$repo_dir/deployment/connectivity/smart-wifi-manager" "$repo_dir/tools" "$install_dir/.git"
        cp "{RECONCILE_CONNECTIVITY_SCRIPT}" "$repo_dir/tools/reconcile_connectivity.sh"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment/defaults.env" <<'EOF'
MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS=https://github.com/demo/smart-wifi-manager.git
MDS_DEFAULT_SMART_WIFI_MANAGER_REF=v9.9.9
EOF
        cat > "$repo_dir/deployment/connectivity/smart-wifi-manager/profile.json" <<'EOF'
{{"mode":"fleet-merge","profiles":[]}}
EOF
        cat > "$install_dir/install.sh" <<'EOF'
#!/bin/bash
:
EOF
        chmod +x "$install_dir/install.sh"
        cat > "$install_dir/configure_smart_wifi_manager.sh" <<'EOF'
#!/bin/bash
:
EOF
        chmod +x "$install_dir/configure_smart_wifi_manager.sh"
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        cat > "$config_dir/local.env" <<EOF
MDS_CONNECTIVITY_BACKEND=smart-wifi-manager
MDS_SMART_WIFI_MANAGER_INSTALL_DIR=$install_dir
EOF
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$TMPDIR/git_args.txt"
if [[ "$*" == *"describe --tags --exact-match HEAD"* ]]; then
    printf 'v9.9.9\n'
fi
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 1
EOF
        chmod +x "$fakebin/systemctl"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_CONNECTIVITY_STATE_DIR="$tmpdir/state" MDS_LOCAL_ENV_FILE="$config_dir/local.env" bash "$repo_dir/tools/reconcile_connectivity.sh" apply --force
        grep -q -- "-c safe.directory=$install_dir -C $install_dir describe --tags --exact-match HEAD" "$tmpdir/git_args.txt"
        ! grep -q -- "fetch --depth 1 origin v9.9.9" "$tmpdir/git_args.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_reconcile_connectivity_continues_when_existing_runtime_fetch_is_unavailable():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        install_dir="$tmpdir/swm"
        mkdir -p "$repo_dir/deployment/connectivity/smart-wifi-manager" "$repo_dir/tools" "$install_dir/.git"
        cp "{RECONCILE_CONNECTIVITY_SCRIPT}" "$repo_dir/tools/reconcile_connectivity.sh"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment/defaults.env" <<'EOF'
MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS=https://github.com/demo/smart-wifi-manager.git
MDS_DEFAULT_SMART_WIFI_MANAGER_REF=v9.9.9
EOF
        cat > "$repo_dir/deployment/connectivity/smart-wifi-manager/profile.json" <<'EOF'
{{"mode":"fleet-merge","profiles":[]}}
EOF
        cat > "$install_dir/install.sh" <<'EOF'
#!/bin/bash
:
EOF
        chmod +x "$install_dir/install.sh"
        cat > "$install_dir/configure_smart_wifi_manager.sh" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" > "$TMPDIR/configure_args.txt"
EOF
        chmod +x "$install_dir/configure_smart_wifi_manager.sh"
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        cat > "$config_dir/local.env" <<EOF
MDS_CONNECTIVITY_BACKEND=smart-wifi-manager
MDS_SMART_WIFI_MANAGER_INSTALL_DIR=$install_dir
MDS_SMART_WIFI_MANAGER_MODE=fleet-merge
EOF
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$TMPDIR/git_args.txt"
if [[ "$*" == *"describe --tags --exact-match HEAD"* ]]; then
    exit 1
fi
if [[ "$*" == *"fetch --depth 1 --tags origin v9.9.9"* ]]; then
    exit 1
fi
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 1
EOF
        chmod +x "$fakebin/systemctl"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_CONNECTIVITY_STATE_DIR="$tmpdir/state" MDS_LOCAL_ENV_FILE="$config_dir/local.env" bash "$repo_dir/tools/reconcile_connectivity.sh" apply --force
        grep -q -- '--mode manage' "$tmpdir/configure_args.txt"
        grep -q -- "fetch --depth 1 --tags origin v9.9.9" "$tmpdir/git_args.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_connectivity_bootstrap_preserves_installed_choices_and_environment_override(tmp_path):
    settings = tmp_path / "local.env"
    settings.write_text(
        "MDS_CONNECTIVITY_BACKEND=smart-wifi-manager\n"
        "MDS_SMART_WIFI_MANAGER_MODE=observe\n"
        "MDS_SMART_WIFI_MANAGER_CONFIG_FILE=/etc/station/wifi.json\n"
        "MDS_SMART_WIFI_MANAGER_REF=private-tag\n"
    )
    result = run_bash(f"""
        set -eu
        unset MDS_CONNECTIVITY_BACKEND MDS_SMART_WIFI_MANAGER_REF MDS_SMART_WIFI_MANAGER_CONFIG_FILE
        MDS_LOCAL_ENV="{settings}"
        MDS_SMART_WIFI_MANAGER_MODE=local
        source "{REPO_ROOT}/tools/mds_init_lib/identity.sh"
        source "{REPO_ROOT}/tools/mds_init_lib/connectivity.sh"
        [[ "$MDS_CONNECTIVITY_BACKEND" == smart-wifi-manager ]]
        [[ "$SMART_WIFI_MANAGER_MODE" == local ]]
        [[ "$SMART_WIFI_MANAGER_CONFIG_FILE" == /etc/station/wifi.json ]]
        [[ "$SMART_WIFI_MANAGER_REF" == private-tag && "$SMART_WIFI_MANAGER_REF_EXPLICIT" == true ]]
    """)
    assert result.returncode == 0, result.stderr


def test_connectivity_persistence_keeps_repo_ref_in_defaults_layer_unless_explicit():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        MDS_DEFAULT_CONNECTIVITY_BACKEND=none
        MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS=https://github.com/demo/smart-wifi-manager.git
        MDS_DEFAULT_SMART_WIFI_MANAGER_REF=v9.9.9
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'connectivity.sh'}"
        update_local_env_value() {{ printf 'set:%s=%s\\n' "$1" "$2" >> "$tmpdir/out.txt"; }}
        remove_local_env_value() {{ printf 'remove:%s\\n' "$1" >> "$tmpdir/out.txt"; }}
        MDS_CONNECTIVITY_BACKEND="smart-wifi-manager"
        SMART_WIFI_MANAGER_MODE="observe"
        SMART_WIFI_MANAGER_IMPORT_MODE="replace"
        SMART_WIFI_MANAGER_REPO_URL_EXPLICIT="false"
        SMART_WIFI_MANAGER_REF_EXPLICIT="false"
        persist_connectivity_local_env
        grep -q '^remove:MDS_SMART_WIFI_MANAGER_REPO_URL$' "$tmpdir/out.txt"
        grep -q '^remove:MDS_SMART_WIFI_MANAGER_REF$' "$tmpdir/out.txt"
        ! grep -q '^set:MDS_SMART_WIFI_MANAGER_REPO_URL=' "$tmpdir/out.txt"
        ! grep -q '^set:MDS_SMART_WIFI_MANAGER_REF=' "$tmpdir/out.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_mavlink_persistence_keeps_repo_ref_in_defaults_layer_unless_explicit():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        source "{COMMON_LIB}"
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'identity.sh'}"
        source "{MAVLINK_SETUP_LIB}"
        update_local_env_value() {{ printf 'set:%s=%s\\n' "$1" "$2" >> "$tmpdir/out.txt"; }}
        remove_local_env_value() {{ printf 'remove:%s\\n' "$1" >> "$tmpdir/out.txt"; }}
        MAVLINK_MANAGEMENT_MODE="fleet-merge"
        MAVLINK_ANYWHERE_REPO_URL="https://github.com/demo/mavlink-anywhere.git"
        MAVLINK_ANYWHERE_REF="v9.9.9"
        MAVLINK_ANYWHERE_DIR="/opt/demo-mavlink"
        MAVLINK_ANYWHERE_DASHBOARD_LISTEN="127.0.0.1:9070"
        MAVLINK_ANYWHERE_SKIP_DASHBOARD="false"
        MAVLINK_ANYWHERE_REPO_URL_EXPLICIT="false"
        MAVLINK_ANYWHERE_REF_EXPLICIT="false"
        persist_mavlink_local_env
        grep -q '^set:MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge$' "$tmpdir/out.txt"
        grep -q '^remove:MDS_MAVLINK_ANYWHERE_REPO_URL$' "$tmpdir/out.txt"
        grep -q '^remove:MDS_MAVLINK_ANYWHERE_REF$' "$tmpdir/out.txt"
        grep -q '^set:MDS_MAVLINK_ANYWHERE_INSTALL_DIR=/opt/demo-mavlink$' "$tmpdir/out.txt"
        grep -q '^set:MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=127.0.0.1:9070$' "$tmpdir/out.txt"
        grep -q '^set:MDS_MAVLINK_ANYWHERE_SKIP_DASHBOARD=false$' "$tmpdir/out.txt"
        ! grep -q '^set:MDS_MAVLINK_ANYWHERE_REPO_URL=' "$tmpdir/out.txt"
        ! grep -q '^set:MDS_MAVLINK_ANYWHERE_REF=' "$tmpdir/out.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_reconcile_mavlink_runtime_uses_repo_ref_when_managed():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools"
        cp "{RECONCILE_MAVLINK_SCRIPT}" "$repo_dir/tools/reconcile_mavlink_runtime.sh"
        mkdir -p "$repo_dir/tools/mds_init_lib"
        cp "{REPO_ROOT / 'tools/mds_init_lib/manager_dashboard.sh'}" "$repo_dir/tools/mds_init_lib/"
        cp "{REPO_ROOT / 'tools/mds_init_lib/companion_install_guard.py'}" "$repo_dir/tools/mds_init_lib/"
        # These fixtures mock the installer and systemd. The VM covers the live HTTP readback.
        printf '%s\n' 'print("v9.9.9")' > "$repo_dir/tools/manager_dashboard_version.py"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment.defaults" <<'EOF'
MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE=fleet-merge
MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS=https://github.com/demo/mavlink-anywhere.git
MDS_DEFAULT_MAVLINK_ANYWHERE_REF=v9.9.9
MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR=TMPDIR_REPLACE/ma
MDS_DEFAULT_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=0.0.0.0:9070
MDS_DEFAULT_MAVLINK_ANYWHERE_SKIP_DASHBOARD=false
EOF
        sed -i "s|TMPDIR_REPLACE|$tmpdir|g" "$repo_dir/deployment.defaults"
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        cat > "$config_dir/local.env" <<'EOF'
MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge
EOF
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$TMPDIR/git_args.txt"
if [[ "$1" == "clone" ]]; then
    target="${{@: -1}}"
    mkdir -p "$target/.git" "$target/lib"
    cat > "$target/install_mavlink_router.sh" <<'EOS'
#!/bin/bash
printf '%s\n' "$*" > "$TMPDIR/install_args.txt"
EOS
    chmod +x "$target/install_mavlink_router.sh"
    cat > "$target/configure_mavlink_router.sh" <<'EOS'
#!/bin/bash
printf '%s\n' "$*" > "$TMPDIR/configure_args.txt"
EOS
    chmod +x "$target/configure_mavlink_router.sh"
    cat > "$target/lib/dashboard.sh" <<'EOS'
#!/bin/bash
install_dashboard_binary() {{
    printf '%s\n' "$1" > "$TMPDIR/dashboard_version.txt"
}}
setup_dashboard_service() {{
    printf '%s\n' "$1" > "$TMPDIR/dashboard_listen.txt"
}}
EOS
fi
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/systemctl"
        cat > "$fakebin/mavlink-routerd" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/mavlink-routerd"
        mkdir -p "$tmpdir/etc/mavlink-router"
        : > "$tmpdir/etc/mavlink-router/main.conf"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_DEPLOYMENT_PROFILE_FILE="$repo_dir/deployment.defaults" MDS_LOCAL_ENV_FILE="$config_dir/local.env" MAVLINK_ROUTER_CONFIG="$tmpdir/etc/mavlink-router/main.conf" MDS_MAVLINK_STATE_DIR="$tmpdir/state" bash "$repo_dir/tools/reconcile_mavlink_runtime.sh" apply --force
        grep -q -- 'clone --depth 1 --branch v9.9.9 https://github.com/demo/mavlink-anywhere.git' "$tmpdir/git_args.txt"
        grep -q '^v9.9.9$' "$tmpdir/dashboard_version.txt"
        grep -q '^0.0.0.0:9070$' "$tmpdir/dashboard_listen.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_reconcile_mavlink_runtime_updates_existing_runtime_with_safe_directory():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        install_dir="$tmpdir/ma"
        mkdir -p "$repo_dir/tools" "$install_dir/.git" "$install_dir/lib"
        cp "{RECONCILE_MAVLINK_SCRIPT}" "$repo_dir/tools/reconcile_mavlink_runtime.sh"
        mkdir -p "$repo_dir/tools/mds_init_lib"
        cp "{REPO_ROOT / 'tools/mds_init_lib/manager_dashboard.sh'}" "$repo_dir/tools/mds_init_lib/"
        cp "{REPO_ROOT / 'tools/mds_init_lib/companion_install_guard.py'}" "$repo_dir/tools/mds_init_lib/"
        # These fixtures mock the installer and systemd. The VM covers the live HTTP readback.
        printf '%s\n' 'print("v9.9.9")' > "$repo_dir/tools/manager_dashboard_version.py"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment.defaults" <<EOF
MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE=fleet-merge
MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS=https://github.com/demo/mavlink-anywhere.git
MDS_DEFAULT_MAVLINK_ANYWHERE_REF=v9.9.9
MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR=$install_dir
MDS_DEFAULT_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=0.0.0.0:9070
MDS_DEFAULT_MAVLINK_ANYWHERE_SKIP_DASHBOARD=false
EOF
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        cat > "$config_dir/local.env" <<'EOF'
MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge
EOF
        cat > "$install_dir/lib/dashboard.sh" <<'EOF'
#!/bin/bash
install_dashboard_binary() {{ :; }}
setup_dashboard_service() {{ :; }}
EOF
        chmod +x "$install_dir/lib/dashboard.sh"
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
printf '%s\n' "$*" >> "$TMPDIR/git_args.txt"
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/systemctl"
        cat > "$fakebin/mavlink-routerd" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/mavlink-routerd"
        mkdir -p "$tmpdir/etc/mavlink-router"
        : > "$tmpdir/etc/mavlink-router/main.conf"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_DEPLOYMENT_PROFILE_FILE="$repo_dir/deployment.defaults" MDS_LOCAL_ENV_FILE="$config_dir/local.env" MAVLINK_ROUTER_CONFIG="$tmpdir/etc/mavlink-router/main.conf" MDS_MAVLINK_STATE_DIR="$tmpdir/state" bash "$repo_dir/tools/reconcile_mavlink_runtime.sh" apply --force
        grep -q -- "-c safe.directory=$install_dir -C $install_dir fetch --depth 1 origin v9.9.9" "$tmpdir/git_args.txt"
        """
    )

    assert result.returncode == 0, result.stderr


def test_reconcile_mavlink_runtime_warns_but_succeeds_without_router_config():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools"
        cp "{RECONCILE_MAVLINK_SCRIPT}" "$repo_dir/tools/reconcile_mavlink_runtime.sh"
        mkdir -p "$repo_dir/tools/mds_init_lib"
        cp "{REPO_ROOT / 'tools/mds_init_lib/manager_dashboard.sh'}" "$repo_dir/tools/mds_init_lib/"
        cp "{REPO_ROOT / 'tools/mds_init_lib/companion_install_guard.py'}" "$repo_dir/tools/mds_init_lib/"
        # These fixtures mock the installer and systemd. The VM covers the live HTTP readback.
        printf '%s\n' 'print("v9.9.9")' > "$repo_dir/tools/manager_dashboard_version.py"
        cp "{REPO_ROOT / 'tools' / 'load_deployment_profile.sh'}" "$repo_dir/tools/load_deployment_profile.sh"
        cat > "$repo_dir/deployment.defaults" <<'EOF'
MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE=fleet-merge
MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS=https://github.com/demo/mavlink-anywhere.git
MDS_DEFAULT_MAVLINK_ANYWHERE_REF=v9.9.9
MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR=TMPDIR_REPLACE/ma
MDS_DEFAULT_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=127.0.0.1:9070
MDS_DEFAULT_MAVLINK_ANYWHERE_SKIP_DASHBOARD=false
EOF
        sed -i "s|TMPDIR_REPLACE|$tmpdir|g" "$repo_dir/deployment.defaults"
        config_dir="$tmpdir/etc-mds"
        mkdir -p "$config_dir"
        cat > "$config_dir/local.env" <<'EOF'
MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge
EOF
        fakebin="$tmpdir/fakebin"
        mkdir -p "$fakebin"
        cat > "$fakebin/git" <<'EOF'
#!/bin/bash
if [[ "$1" == "clone" ]]; then
    target="${{@: -1}}"
    mkdir -p "$target/.git" "$target/lib"
    cat > "$target/lib/dashboard.sh" <<'EOS'
#!/bin/bash
install_dashboard_binary() {{ :; }}
setup_dashboard_service() {{ :; }}
EOS
    chmod +x "$target/lib/dashboard.sh"
fi
exit 0
EOF
        chmod +x "$fakebin/git"
        cat > "$fakebin/systemctl" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/systemctl"
        cat > "$fakebin/mavlink-routerd" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "$fakebin/mavlink-routerd"
        TMPDIR="$tmpdir" PATH="$fakebin:$PATH" MDS_DEPLOYMENT_PROFILE_FILE="$repo_dir/deployment.defaults" MDS_LOCAL_ENV_FILE="$config_dir/local.env" MAVLINK_ROUTER_CONFIG="$tmpdir/etc/mavlink-router/main.conf" MDS_MAVLINK_STATE_DIR="$tmpdir/state" bash "$repo_dir/tools/reconcile_mavlink_runtime.sh" apply --force >/tmp/reconcile.out 2>/tmp/reconcile.err
        grep -q 'missing' /tmp/reconcile.err
        test -f "$tmpdir/state/mavlink_anywhere_runtime.sha256"
        """
    )

    assert result.returncode == 0, result.stderr


def test_runtime_git_sync_reconciles_optional_connectivity_backend():
    git_sync_text = GIT_SYNC_SCRIPT.read_text(encoding="utf-8")

    assert "check_connectivity_updates()" in git_sync_text
    assert 'run_privileged "${reconcile_script}" apply --quiet' in git_sync_text
    assert '"wifi-manager"' not in git_sync_text


def test_runtime_git_sync_reconciles_managed_mavlink_runtime():
    git_sync_text = GIT_SYNC_SCRIPT.read_text(encoding="utf-8")

    assert "check_mavlink_runtime_updates()" in git_sync_text
    assert '/tools/reconcile_mavlink_runtime.sh' in git_sync_text
    assert "MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE" in git_sync_text
    assert "mavlink_runtime_currently_healthy" in git_sync_text


def test_git_sync_accepts_healthy_mavlink_runtime_after_reconcile_warning():
    result = run_bash(
        f"""
        source "{GIT_SYNC_SCRIPT}"
        sudo() {{
            if [[ "$2" == "status" ]]; then
                cat <<'EOF'
mode=fleet-merge
config_hash_match=true
runtime_present=true
router_binary=present
router_service=active
dashboard_service=active
ref=v3.1.1
dashboard_version=v3.1.1
skip_dashboard=false
EOF
                return 0
            fi
            return 1
        }}
        mavlink_runtime_currently_healthy /tmp/reconcile_mavlink_runtime.sh
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_warning_cannot_be_promoted_by_a_stale_or_unconfirmed_dashboard():
    result = run_bash(
        f'''source "{GIT_SYNC_SCRIPT}"
        base=$'ref=v3.1.1\nconfig_hash_match=true\nskip_dashboard=false'
        ! managed_dashboard_report_matches "$base" || exit 1
        ! managed_dashboard_report_matches "$base"$'\ndashboard_version=v3.0.10' || exit 1
        managed_dashboard_report_matches "$base"$'\ndashboard_version=v3.1.1'
        '''
    )
    assert result.returncode == 0, result.stderr


def test_git_sync_status_health_falls_back_to_unprivileged_status():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        reconcile="$tmpdir/reconcile_mavlink_runtime.sh"
        cat > "$reconcile" <<'EOF'
#!/bin/bash
if [[ "$1" == "status" ]]; then
    cat <<'EOS'
mode=fleet-merge
config_hash_match=true
runtime_present=true
router_binary=present
router_service=active
dashboard_service=active
ref=v3.1.1
dashboard_version=v3.1.1
skip_dashboard=false
EOS
fi
EOF
        chmod +x "$reconcile"
        source "{GIT_SYNC_SCRIPT}"
        sudo() {{
            return 1
        }}
        mavlink_runtime_currently_healthy "$reconcile"
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_rejects_unhealthy_mavlink_runtime_after_reconcile_warning():
    result = run_bash(
        f"""
        source "{GIT_SYNC_SCRIPT}"
        sudo() {{
            if [[ "$2" == "status" ]]; then
                cat <<'EOF'
mode=fleet-merge
config_hash_match=false
runtime_present=true
router_binary=present
router_service=active
dashboard_service=active
ref=v3.1.1
dashboard_version=v3.1.1
skip_dashboard=false
EOF
                return 0
            fi
            return 1
        }}
        if mavlink_runtime_currently_healthy /tmp/reconcile_mavlink_runtime.sh; then
            exit 1
        fi
        """
    )

    assert result.returncode == 0, result.stderr


def test_git_sync_reexecs_updated_sync_script_once_to_apply_new_logic():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools" "$home_dir/logs"

        cat > "$repo_dir/tools/update_repo_ssh.sh" <<'EOF'
#!/bin/bash
printf 'reexec_count=%s\\n' "${{MDS_GIT_SYNC_REEXEC_COUNT:-}}"
printf 'previous_head=%s\\n' "${{MDS_GIT_SYNC_PREVIOUS_HEAD:-}}"
EOF
        chmod +x "$repo_dir/tools/update_repo_ssh.sh"

        export HOME="$home_dir"
        export USER="companion"
        export REPO_USER="companion"
        export REPO_DIR="$repo_dir"

        source "{GIT_SYNC_SCRIPT}"
        git() {{
            if [[ "$1" == "-C" && "$2" == "$REPO_DIR" && "$3" == "diff" && "$4" == "--name-only" ]]; then
                printf 'tools/update_repo_ssh.sh\\n'
                return 0
            fi
            command git "$@"
        }}
        maybe_reexec_updated_sync_script "old123" "new456"
        """
    )

    assert result.returncode == 0, result.stderr
    assert "reexec_count=1" in result.stdout
    assert "previous_head=old123" in result.stdout


def test_git_sync_self_reexec_records_next_invocation_after_max_attempt():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        home_dir="$tmpdir/home/companion"
        mkdir -p "$repo_dir/tools" "$home_dir/logs"

        cat > "$repo_dir/tools/update_repo_ssh.sh" <<'EOF'
#!/bin/bash
touch "$REEXEC_MARKER"
EOF
        chmod +x "$repo_dir/tools/update_repo_ssh.sh"

        export HOME="$home_dir"
        export USER="companion"
        export REPO_USER="companion"
        export REPO_DIR="$repo_dir"
        export REEXEC_MARKER="$tmpdir/reexec-marker"
        export MDS_GIT_SYNC_REEXEC_COUNT=1

        source "{GIT_SYNC_SCRIPT}"
        git() {{
            if [[ "$1" == "-C" && "$2" == "$REPO_DIR" && "$3" == "diff" && "$4" == "--name-only" ]]; then
                printf 'tools/update_repo_ssh.sh\\n'
                return 0
            fi
            command git "$@"
        }}
        maybe_reexec_updated_sync_script "old123" "new456"
        [[ ! -f "$REEXEC_MARKER" ]]
        printf '%s\\n' "${{DEFERRED_UNIT_ACTIONS[@]}}" | grep -qx 'git_sync_mds.service:next_invocation'
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_validation_rejects_invalid_shell_helper_and_rolls_back():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools" "$tmpdir/home/logs"
        cp "{GIT_SYNC_SCRIPT}" "$repo_dir/tools/update_repo_ssh.sh"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name test
        cat > "$repo_dir/tools/reconcile_mavlink_runtime.sh" <<'EOF'
#!/bin/bash
echo ok
EOF
        chmod +x "$repo_dir/tools/reconcile_mavlink_runtime.sh"
        git -C "$repo_dir" add tools/reconcile_mavlink_runtime.sh
        git -C "$repo_dir" commit -q -m "baseline"
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        cat > "$repo_dir/tools/reconcile_mavlink_runtime.sh" <<'EOF'
#!/bin/bash
if then
EOF
        git -C "$repo_dir" add tools/reconcile_mavlink_runtime.sh
        git -C "$repo_dir" commit -q -m "broken helper"
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        ! preflight_validate_post_sync_runtime_changes "$old_head" "$new_head"
        git -C "$repo_dir" reset --hard "$new_head" >/dev/null
        rollback_repository_to_previous_head "$old_head" test
        [[ "$(git -C "$repo_dir" rev-parse HEAD)" == "$old_head" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_validation_rejects_invalid_runtime_python_file():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/src" "$tmpdir/home/logs"
        cp "{GIT_SYNC_SCRIPT}" "$repo_dir/tools_update_repo_ssh.sh"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name test
        cat > "$repo_dir/src/runtime_check.py" <<'EOF'
value = 1
EOF
        git -C "$repo_dir" add src/runtime_check.py
        git -C "$repo_dir" commit -q -m "baseline"
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        cat > "$repo_dir/src/runtime_check.py" <<'EOF'
def broken(:
    pass
EOF
        git -C "$repo_dir" add src/runtime_check.py
        git -C "$repo_dir" commit -q -m "broken python"
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        ! preflight_validate_post_sync_runtime_changes "$old_head" "$new_head"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_validation_allows_deleted_runtime_python_files():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools" "$tmpdir/home/logs"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name test
        cat > "$repo_dir/tools/retired_runtime.py" <<'EOF'
value = 1
EOF
        git -C "$repo_dir" add tools/retired_runtime.py
        git -C "$repo_dir" commit -q -m "baseline"
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        git -C "$repo_dir" rm -q tools/retired_runtime.py
        git -C "$repo_dir" commit -q -m "retire runtime helper"
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        preflight_validate_post_sync_runtime_changes "$old_head" "$new_head"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_validation_checks_renamed_python_path_with_newline():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools" "$tmpdir/home/logs"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name test
        old_path=$'tools/runtime helper.py'
        new_path=$'tools/renamed\\nruntime.py'
        printf 'value = 1\\n' > "$repo_dir/$old_path"
        git -C "$repo_dir" add "$old_path"
        git -C "$repo_dir" commit -q -m "baseline"
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        git -C "$repo_dir" mv "$old_path" "$new_path"
        printf 'def broken(:\\n    pass\\n' > "$repo_dir/$new_path"
        git -C "$repo_dir" add "$new_path"
        git -C "$repo_dir" commit -q -m "rename to unusual invalid path"
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        ! preflight_validate_post_sync_runtime_changes "$old_head" "$new_head"
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_python_validation_does_not_write_bytecode():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/src" "$tmpdir/home/logs"
        cat > "$repo_dir/src/runtime_check.py" <<'EOF'
value = 1
EOF
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        validate_post_sync_python_file "src/runtime_check.py"
        [[ ! -d "$repo_dir/src/__pycache__" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_post_sync_validation_rejects_invalid_rendered_service_template():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        mkdir -p "$repo_dir/tools" "$tmpdir/home/logs"
        cp "{GIT_SYNC_SCRIPT}" "$repo_dir/tools/update_repo_ssh.sh"
        git -C "$repo_dir" init -q
        git -C "$repo_dir" config user.email test@example.com
        git -C "$repo_dir" config user.name test
        cat > "$repo_dir/tools/coordinator.service" <<'EOF'
[Unit]
Description=Coordinator
[Service]
ExecStart=python3 coordinator.py
EOF
        git -C "$repo_dir" add tools/coordinator.service
        git -C "$repo_dir" commit -q -m "baseline"
        old_head="$(git -C "$repo_dir" rev-parse HEAD)"
        cat > "$repo_dir/tools/coordinator.service" <<'EOF'
[Unit]
Description=Coordinator
[Service]
ExecStart=
EOF
        git -C "$repo_dir" add tools/coordinator.service
        git -C "$repo_dir" commit -q -m "broken service"
        new_head="$(git -C "$repo_dir" rev-parse HEAD)"
        HOME="$tmpdir/home"
        REPO_DIR="$repo_dir"
        MDS_USER=droneshow
        MDS_HOME="$tmpdir/home"
        MDS_INSTALL_DIR="$repo_dir"
        source "{GIT_SYNC_SCRIPT}"
        ! preflight_validate_post_sync_runtime_changes "$old_head" "$new_head"
        """
    )

    assert result.returncode == 0, result.stderr


def test_exit_with_failure_result_can_preserve_noncritical_led_state():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        mkdir -p "$tmpdir/home/logs" "$tmpdir/repo/.git"
        HOME="$tmpdir/home"
        REPO_DIR="$tmpdir/repo"
        source "{GIT_SYNC_SCRIPT}"
        set_led_status() {{
            printf '%s\\n' "$1" > "$tmpdir/led_state"
        }}
        cleanup_on_exit() {{
            :
        }}
        set +e
        output="$(
            exit_with_failure_result "POST-SYNC-VALIDATION" "rolled back safely" 1 "GIT_FAILED_CONTINUING"
        )"
        status=$?
        [[ $status -eq 1 ]]
        grep -qx "GIT_FAILED_CONTINUING" "$tmpdir/led_state"
        grep -q '"success":false' <<<"$output"
        grep -q '"error":"POST-SYNC-VALIDATION"' <<<"$output"
        grep -q '"message":"rolled back safely"' <<<"$output"
        """
    )

    assert result.returncode == 0, result.stderr


def test_services_lib_core_service_order_excludes_embedded_wifi_manager():
    services_text = SERVICES_LIB.read_text(encoding="utf-8")

    assert '"wifi-manager.service"' not in services_text
    assert '/bin/systemctl restart smart-wifi-manager' in services_text
    assert '/bin/systemctl daemon-reload' in services_text
    assert '/bin/systemctl reenable git_sync_mds.service' in services_text
    assert '/usr/bin/systemctl daemon-reload' in services_text
    assert '/usr/bin/systemctl reenable git_sync_mds.service' in services_text
    assert '/etc/systemd/system/*.service' not in services_text
    assert '/usr/bin/install -m 0644 %s %s' in services_text
    assert '/dev/stdin' not in services_text
    assert '/tools/reconcile_connectivity.sh' in services_text
    assert '/tools/reconcile_mavlink_runtime.sh' in services_text


def test_configure_gcs_env_persists_private_https_token_file():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        GCS_CONFIG_FILE="$tmpdir/gcs.env"
        GCS_INSTALL_DIR="/opt/mds"
        GCS_DEFAULT_REPO_SSH="git@github.com:alireza787b/mavsdk_drone_show.git"
        GCS_DEFAULT_BRANCH="main"
        MDS_GIT_AUTH_TOKEN_FILE="/root/.mds_git_read_token"
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_success() {{ :; }}
        backup_file() {{ :; }}
        confirm() {{ return 1; }}
        is_dry_run() {{ return 1; }}
        gcs_state_get_value() {{
            case "$1" in
                repo_url) echo "https://github.com/example-org/private-mds.git" ;;
                repo_branch) echo "customer-demo" ;;
                access_method) echo "https" ;;
                *) echo "$2" ;;
            esac
        }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_env_config.sh'}"
        configure_gcs_env
        grep -q '^MDS_REPO_URL=https://github.com/example-org/private-mds.git$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_BRANCH=customer-demo$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_GIT_AUTO_PUSH=false$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_GIT_AUTH_TOKEN_FILE=/root/.mds_git_read_token$' "$GCS_CONFIG_FILE"
        """
    )

    assert result.returncode == 0, result.stderr


def test_configure_gcs_env_persists_private_ssh_key_file():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        GCS_CONFIG_FILE="$tmpdir/gcs.env"
        GCS_INSTALL_DIR="/opt/mds"
        GCS_DEFAULT_REPO_SSH="git@github.com:alireza787b/mavsdk_drone_show.git"
        GCS_DEFAULT_BRANCH="main"
        MDS_GIT_SSH_KEY_FILE="/root/.ssh/customer_gcs_write_key"
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_success() {{ :; }}
        backup_file() {{ :; }}
        confirm() {{ return 1; }}
        is_dry_run() {{ return 1; }}
        gcs_state_get_value() {{
            case "$1" in
                repo_url) echo "git@github.com:example-org/private-mds.git" ;;
                repo_branch) echo "customer-demo" ;;
                access_method) echo "ssh" ;;
                *) echo "$2" ;;
            esac
        }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_env_config.sh'}"
        configure_gcs_env
        grep -q '^MDS_REPO_URL=git@github.com:example-org/private-mds.git$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_BRANCH=customer-demo$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_GIT_AUTO_PUSH=false$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_GIT_SSH_KEY_FILE=/root/.ssh/customer_gcs_write_key$' "$GCS_CONFIG_FILE"
        """
    )

    assert result.returncode == 0, result.stderr


def test_configure_gcs_env_rewrites_stale_ports():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        GCS_CONFIG_FILE="$tmpdir/gcs.env"
        cat > "$GCS_CONFIG_FILE" <<'EOF'
MDS_MODE=real
MDS_REPO_URL=git@github.com:example-org/private-mds.git
MDS_BRANCH=customer-demo
MDS_GIT_AUTO_PUSH=true
MDS_GIT_AUTH_TOKEN_FILE=
MDS_GIT_SSH_KEY_FILE=/root/.ssh/customer_gcs_write_key
MDS_INSTALL_DIR=/opt/mds
MDS_VENV_PATH=/opt/mds/venv
EOF
        GCS_INSTALL_DIR="/opt/mds"
        GCS_DEFAULT_REPO_SSH="git@github.com:example-org/private-mds.git"
        GCS_DEFAULT_BRANCH="customer-demo"
        MDS_GIT_SSH_KEY_FILE="/root/.ssh/customer_gcs_write_key"
        MDS_DEFAULT_GCS_API_PORT=5030
        MDS_DEFAULT_DASHBOARD_PORT=3030
        NON_INTERACTIVE=true
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_success() {{ :; }}
        backup_file() {{ :; }}
        confirm() {{ return 1; }}
        is_dry_run() {{ return 1; }}
        gcs_state_get_value() {{
            case "$1" in
                repo_url) echo "git@github.com:example-org/private-mds.git" ;;
                repo_branch) echo "customer-demo" ;;
                access_method) echo "ssh" ;;
                *) echo "$2" ;;
            esac
        }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_env_config.sh'}"
        configure_gcs_env
        grep -q '^MDS_GCS_API_PORT=5030$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_DASHBOARD_PORT=3030$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_VENV_PATH=/opt/mds/venv$' "$GCS_CONFIG_FILE"
        ! grep -q '^GCS_PORT=' "$GCS_CONFIG_FILE"
        ! grep -q '^DASHBOARD_PORT=' "$GCS_CONFIG_FILE"
        ! grep -q '^GCS_BACKEND=' "$GCS_CONFIG_FILE"
        ! grep -q '^VENV_PATH=' "$GCS_CONFIG_FILE"
        """
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("raw", "expected"), [
    ("", "12"), ("bad", "12"), ("0", "1"), ("1", "1"), ("7", "7"),
    ("008", "8"), ("720", "720"), ("721", "720"), ("18446744073709551616", "720"),
])
def test_gcs_installer_sign_in_duration(raw, expected):
    result = run_bash(f"""
        source "{REPO_ROOT / 'tools/mds_gcs_init_lib/gcs_env_config.sh'}"
        clamp_auth_ttl_hours '{raw}'
    """)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout.strip() == expected


def test_configure_gcs_env_persists_optional_auth_and_first_admin():
    result = run_bash(
        f"""
        set -e
        tmpdir="$(mktemp -d)"
        GCS_CONFIG_FILE="$tmpdir/gcs.env"
        GCS_INSTALL_DIR="{REPO_ROOT}"
        GCS_DEFAULT_REPO_SSH="git@github.com:example-org/private-mds.git"
        GCS_DEFAULT_BRANCH="main"
        MDS_AUTH_ENABLED=true
        MDS_API_AUTH_ENABLED=false
        AUTH_ADMIN_USER="admin"
        AUTH_ADMIN_PASSWORD_FILE="$tmpdir/admin-password"
        MDS_AUTH_USERS_FILE="$tmpdir/users.json"
        MDS_API_TOKENS_FILE="$tmpdir/api_tokens.json"
        MDS_AUTH_SESSION_SECRET_FILE="$tmpdir/session_secret"
        MDS_AUTH_CSRF_SECRET_FILE="$tmpdir/csrf_secret"
        printf 'test-password\\n' > "$AUTH_ADMIN_PASSWORD_FILE"
        NON_INTERACTIVE=true
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_success() {{ :; }}
        backup_file() {{ :; }}
        confirm() {{ return 1; }}
        is_dry_run() {{ return 1; }}
        gcs_state_get_value() {{
            case "$1" in
                repo_url) echo "git@github.com:example-org/private-mds.git" ;;
                repo_branch) echo "main" ;;
                access_method) echo "ssh" ;;
                *) echo "$2" ;;
            esac
        }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_env_config.sh'}"
        # The root-only input file must be opened before crossing the runtime
        # privilege boundary, rather than passed as an argument to the helper.
        chmod 600 "$AUTH_ADMIN_PASSWORD_FILE"
        run_as_gcs_dashboard_user() {{
            [[ " $* " != *" --password-file "* ]] || return 92
            printf '%s\\n' "$*" >> "$tmpdir/runtime-invocations"
            "$@"
        }}
        configure_gcs_env
        grep -q 'prepare-storage' "$tmpdir/runtime-invocations"
        grep -q 'add-user admin --role admin --password-stdin' "$tmpdir/runtime-invocations"
        grep -q '^MDS_AUTH_ENABLED=true$' "$GCS_CONFIG_FILE"
        grep -q '^MDS_API_AUTH_ENABLED=false$' "$GCS_CONFIG_FILE"
        grep -q "^MDS_AUTH_USERS_FILE=$tmpdir/users.json$" "$GCS_CONFIG_FILE"
        python3 - "$tmpdir/users.json" <<'PY'
import json
import sys
users = json.load(open(sys.argv[1], encoding="utf-8"))["users"]
assert users[0]["username"] == "admin"
assert users[0]["role"] == "admin"
assert "password_hash" in users[0]
PY
        cp "$tmpdir/users.json" "$tmpdir/expected-users.json"
        unset AUTH_ADMIN_PASSWORD_FILE
        configure_gcs_env
        cmp "$tmpdir/users.json" "$tmpdir/expected-users.json"
        """
    )

    assert result.returncode == 0, result.stderr


def test_dashboard_launcher_rewrites_stale_react_env_ports():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        REACT_APP_DIR="$tmpdir/dashboard"
        ENV_FILE_PATH="$REACT_APP_DIR/.env"
        mkdir -p "$REACT_APP_DIR"
        cat > "$ENV_FILE_PATH" <<'EOF'
REACT_APP_GCS_PORT=5000
REACT_APP_DRONE_PORT=7070
PORT=3030
GENERATE_SOURCEMAP=true
SKIP_PREFLIGHT_CHECK=false
REACT_APP_SERVER_URL=http://example.invalid
# REACT_APP_GCS_PORT=5000
EOF
        DEV_GCS_PORT=5030
        DEV_REACT_PORT=3030
        MDS_DEFAULT_DRONE_API_PORT=7070
        OVERWRITE_IP=""
        log_info() {{ :; }}
        log_success() {{ :; }}
        log_warn() {{ :; }}
        eval "$(awk '/^handle_env_file\\(\\)/,/^check_build_needed\\(\\)/ {{ if ($0 !~ /^check_build_needed\\(\\)/) print }}' "{REPO_ROOT / 'app' / 'linux_dashboard_start.sh'}")"
        handle_env_file
        grep -q '^REACT_APP_GCS_PORT=5030$' "$ENV_FILE_PATH"
        grep -q '^REACT_APP_DRONE_PORT=7070$' "$ENV_FILE_PATH"
        grep -q '^PORT=3030$' "$ENV_FILE_PATH"
        grep -q '^GENERATE_SOURCEMAP=false$' "$ENV_FILE_PATH"
        grep -q '^SKIP_PREFLIGHT_CHECK=true$' "$ENV_FILE_PATH"
        grep -q '^REACT_APP_MDS_SERVER_URL=http://example.invalid$' "$ENV_FILE_PATH"
        ! grep -q '^REACT_APP_SERVER_URL=' "$ENV_FILE_PATH"
        grep -q '^# REACT_APP_GCS_PORT=5030$' "$ENV_FILE_PATH"
        """
    )

    assert result.returncode == 0, result.stderr


def test_gcs_common_phase_list_includes_services_before_verify():
    common_text = (REPO_ROOT / "tools" / "mds_gcs_init_lib" / "gcs_common.sh").read_text(encoding="utf-8")

    services_index = common_text.index('"services"')
    verify_index = common_text.index('"verify"')

    assert services_index < verify_index


def test_gcs_init_help_mentions_services_phase_and_skip_flag():
    result = run_bash(
        f"""
        bash "{REPO_ROOT / 'tools' / 'mds_gcs_init.sh'}" --help > /tmp/gcs_init_help.txt
        grep -q -- "--skip-services" /tmp/gcs_init_help.txt
        grep -q "services     - git_sync_mds.service reconciliation" /tmp/gcs_init_help.txt
        """
    )

    assert result.returncode == 0, result.stderr


def test_managed_gcs_bootstrap_leaves_absent_companion_sync_service_uninstalled():
    result = run_bash('''
        source tools/mds_gcs_init_lib/gcs_services.sh
        source tools/mds_gcs_init_lib/gcs_verify.sh
        get_existing_gcs_env_value() { printf '%s\n' sqlite; }
        systemctl() { printf '%s\n' not-found; }
        log_info() { :; }
        log_step() { :; }
        print_phase_header() { :; }
        is_dry_run() { return 1; }
        install_gcs_git_sync_service() { return 13; }
        run_services_phase && verify_git_sync_service
    ''')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("autostart", ["", "true", "false"])
def test_loaded_gcs_installer_refreshes_recovery_independent_of_boot_choice(tmp_path, autostart):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "install_gcs_service.sh").write_text(
        'printf "%s\\n%s\\n" "$1" "$MDS_GCS_SYSTEM_CONFIG" >> "$RESULT"\n'
    )
    receipt = tmp_path / "recovery-refresh"
    boot = tmp_path / "boot-policy"
    result = run_bash(f'''
        set -e
        source tools/mds_gcs_init_lib/gcs_services.sh
        export RESULT="{receipt}"
        GCS_INSTALL_DIR="{tmp_path}"
        GCS_CONFIG_FILE="{tmp_path / 'gcs.env'}"
        GCS_AUTOSTART="{autostart}"
        NON_INTERACTIVE=true
        command() {{ return 0; }}
        get_existing_gcs_env_value() {{ printf '%s\\n' sqlite; }}
        systemctl() {{
            case "$*" in
                'show --property=LoadState --value git_sync_mds.service') printf '%s\\n' not-found ;;
                'show --property=LoadState --value mds-gcs.service'|\
                'show --property=LoadState --value mds-station-recovery.path') printf '%s\\n' loaded ;;
                'enable mds-gcs.service'|'disable mds-gcs.service') printf '%s\\n' "$*" >> "{boot}" ;;
                *) return 1 ;;
            esac
        }}
        log_info() {{ :; }}
        print_gcs_phase_header() {{ :; }}
        is_dry_run() {{ return 1; }}
        run_services_phase
        configure_gcs_autostart
    ''')
    assert result.returncode == 0, result.stderr
    assert receipt.read_text().splitlines() == ["--recovery-only", str(tmp_path / "gcs.env")]
    if autostart:
        action = "enable" if autostart == "true" else "disable"
        assert boot.read_text().splitlines() == [f"{action} mds-gcs.service"]
    else:
        assert not boot.exists()


def test_run_gcs_services_phase_installs_git_sync_service_with_runtime_paths():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        install_dir="$tmpdir/mds"
        mkdir -p "$install_dir/tools/git_sync_mds"
        cat > "$install_dir/tools/git_sync_mds/install_git_sync_mds.sh" <<'EOF'
#!/bin/bash
printf 'user=%s\\n' "$1" > "$TMPDIR/install.out"
printf 'MDS_USER=%s\\n' "${{MDS_USER}}" >> "$TMPDIR/install.out"
printf 'MDS_HOME=%s\\n' "${{MDS_HOME}}" >> "$TMPDIR/install.out"
printf 'MDS_INSTALL_DIR=%s\\n' "${{MDS_INSTALL_DIR}}" >> "$TMPDIR/install.out"
EOF
        chmod +x "$install_dir/tools/git_sync_mds/install_git_sync_mds.sh"
        export TMPDIR="$tmpdir"
        GCS_INSTALL_DIR="$install_dir"
        MDS_GCS_RUNTIME_USER="root"
        MDS_GCS_RUNTIME_HOME="/root"
        SKIP_SERVICES="false"
        log_step() {{ :; }}
        log_info() {{ :; }}
        log_success() {{ :; }}
        log_error() {{ echo "$1" >&2; }}
        is_dry_run() {{ return 1; }}
        print_phase_header() {{ :; }}
        print_section() {{ :; }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_services.sh'}"
        run_services_phase
        grep -q '^user=root$' "$tmpdir/install.out"
        grep -q '^MDS_USER=root$' "$tmpdir/install.out"
        grep -q '^MDS_HOME=/root$' "$tmpdir/install.out"
        grep -q "^MDS_INSTALL_DIR=$install_dir$" "$tmpdir/install.out"
        """
    )

    assert result.returncode == 0, result.stderr


def test_verify_gcs_git_sync_service_reports_enabled_and_active():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        bin_dir="$tmpdir/bin"
        mkdir -p "$bin_dir"
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
case "$*" in
  "is-enabled --quiet git_sync_mds.service") exit 0 ;;
  "is-active git_sync_mds.service") printf 'active\\n'; exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/systemctl"
        PATH="$bin_dir:$PATH"
        SKIP_SERVICES="false"
        log_step() {{ :; }}
        log_warn() {{ :; }}
        log_success() {{ :; }}
        is_dry_run() {{ return 1; }}
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_common.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_services.sh'}"
        source "{REPO_ROOT / 'tools' / 'mds_gcs_init_lib' / 'gcs_verify.sh'}"
        verify_git_sync_service > "$tmpdir/verify.out"
        grep -q '^    Enabled: ' "$tmpdir/verify.out"
        grep -q '^    Active:  ' "$tmpdir/verify.out"
        grep -q 'enabled' "$tmpdir/verify.out"
        grep -q 'active' "$tmpdir/verify.out"
        """
    )

    assert result.returncode == 0, result.stderr


def test_install_git_sync_service_restarts_active_oneshot_unit():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        install_dir="$tmpdir/mds"
        bin_dir="$tmpdir/bin"
        systemd_dir="$tmpdir/systemd"
        mkdir -p "$install_dir/tools/git_sync_mds" "$install_dir/tools" "$bin_dir" "$systemd_dir"
        cp "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'git_sync_mds.service'}" "$install_dir/tools/git_sync_mds/git_sync_mds.service"
        printf '#!/bin/bash\\nexit 0\\n' > "$install_dir/tools/update_repo_ssh.sh"
        chmod +x "$install_dir/tools/update_repo_ssh.sh"

        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
case "$*" in
  "daemon-reload") exit 0 ;;
  "enable git_sync_mds.service") exit 0 ;;
  "restart git_sync_mds.service") exit 0 ;;
  "status git_sync_mds.service --no-pager") exit 0 ;;
esac
exit 1
EOF
        chmod +x "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        MDS_HOME="/root" \
        MDS_INSTALL_DIR="$install_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash "{REPO_ROOT / 'tools' / 'git_sync_mds' / 'install_git_sync_mds.sh'}" root

        grep -q '^daemon-reload$' "$tmpdir/systemctl.log"
        grep -q '^enable git_sync_mds.service$' "$tmpdir/systemctl.log"
        grep -q '^restart git_sync_mds.service$' "$tmpdir/systemctl.log"
        ! grep -q '^start git_sync_mds.service$' "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_identity_manifest_uses_live_netbird_probe_when_state_is_empty():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        MDS_CONFIG_DIR="$tmpdir"
        MDS_LOCAL_ENV="$tmpdir/local.env"
        MDS_NODE_IDENTITY_FILE="$tmpdir/node_identity.json"
        MDS_VERSION="4.5.0"
        DRONE_ID=101
        REPO_URL="git@github.com:example-org/private-mds.git"
        BRANCH="field-test"
        MAVLINK_INPUT_TYPE="uart"
        log_warn() {{ :; }}
        log_success() {{ :; }}
        is_dry_run() {{ return 1; }}
        state_get_value() {{ echo ""; }}
        state_set_value() {{ :; }}
        get_or_create_node_uuid() {{ echo "uuid-101"; }}
        get_local_env_value() {{ echo ""; }}
        get_netbird_primary_ip() {{ echo "192.0.2.101"; }}
        detect_network_interface() {{ echo ""; }}
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'identity.sh'}"
        write_node_identity_manifest 101 identity_configured
        jq -e '.netbird_enabled == true and .network_mode == "netbird" and .primary_control_ip == "192.0.2.101"' "$MDS_NODE_IDENTITY_FILE" >/dev/null
        """
    )

    assert result.returncode == 0, result.stderr


def test_verify_hw_id_stays_safe_under_nounset():
    result = run_bash(
        f"""
        set -u
        tmpdir="$(mktemp -d)"
        MDS_CONFIG_DIR="$tmpdir/etc-mds"
        MDS_LOCAL_ENV="$tmpdir/etc-mds/local.env"
        DRONE_ID=101
        mkdir -p "$MDS_CONFIG_DIR"
        printf 'MDS_HW_ID=101\\n' > "$MDS_LOCAL_ENV"
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'verify.sh'}"
        verify_hw_id
        [[ "$(verify_get_result hw_id)" == "PASS:Drone 101" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_sitl_launchers_use_canonical_mds_hw_id_without_runtime_hwid_files():
    create_text = (REPO_ROOT / "multiple_sitl" / "create_dockers.sh").read_text(encoding="utf-8")
    startup_text = (REPO_ROOT / "multiple_sitl" / "startup_sitl.sh").read_text(encoding="utf-8")

    # Actual SDK options, credential mounts and identity overrides are exercised
    # by test_sitl_launch_options/test_sitl_creation and the real shell boundary.
    assert 'tools/create_sitl_instance.py' in create_text
    assert '--hw-id "$drone_id"' in create_text
    assert 'USE_HOST_STARTUP_SCRIPT_SOURCE="auto:mutable_git_sync"' in create_text
    assert "resolve_runtime_hw_id()" in startup_text
    assert "MDS_HW_ID is required for SITL container startup." in startup_text
    assert "MDS_HWID" not in startup_text
    assert "HWID_DIR" not in startup_text
    assert "wait_for_hwid()" not in startup_text
    assert "cp '$RUNTIME_FILES_CONTAINER'/*.hwID" not in create_text


def test_sitl_launcher_resolves_image_before_replacing_containers():
    create_text = (REPO_ROOT / "multiple_sitl" / "create_dockers.sh").read_text(encoding="utf-8")
    main_body = create_text.split("main() {", 1)[1].split("# Ensure the startup script exists", 1)[0]

    assert "ensure_docker_image_available()" in create_text
    assert "docker image inspect \"$TEMPLATE_IMAGE\"" in create_text
    assert "docker pull \"$TEMPLATE_IMAGE\"" in create_text
    assert (
        main_body.index("ensure_docker_image_available")
        < main_body.index("setup_docker_network")
        < main_body.index('create_instance "$i"')
    )


def test_verify_netbird_parses_detail_output_and_extracts_primary_ip():
    result = run_bash(
        f"""
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'verify.sh'}"
        command_exists() {{ [[ "$1" == "netbird" ]]; }}
        netbird() {{
            cat <<'EOF'
Management: Connected to https://api.netbird.io:443
FQDN: node-101.netbird.example
NetBird IP: 192.0.2.101/16
EOF
        }}
        verify_netbird
        [[ "$(verify_get_result netbird)" == "PASS:Connected (192.0.2.101)" ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_generate_summary_report_lists_component_rows():
    result = run_bash(
        f"""
        IFS=$'\\n\\t'
        source "{REPO_ROOT / 'tools' / 'mds_init_lib' / 'verify.sh'}"
        MDS_VERSION="4.5.0"
        verify_set_result hw_id "PASS:Drone 101"
        output="$(generate_summary_report)"
        [[ "$output" == *"hw_id"* ]]
        [[ "$output" == *"Drone 101"* ]]
        """
    )

    assert result.returncode == 0, result.stderr


def test_update_service_renders_coordinator_template_for_custom_runtime_paths():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        mkdir -p "$repo_dir/tools" "$systemd_dir" "$bin_dir" "$tmpdir/home/companion"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        MDS_USER="companion" \
        MDS_HOME="$tmpdir/home/companion" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash "{REPO_ROOT / 'tools' / 'update_service.sh'}"

        service_file="$systemd_dir/coordinator.service"
        [[ -f "$service_file" ]]
        grep -q "^User=companion$" "$service_file"
        grep -q "^Group=companion$" "$service_file"
        grep -q "^WorkingDirectory=$repo_dir$" "$service_file"
        grep -q "^ExecStart=$repo_dir/venv/bin/python $repo_dir/coordinator.py$" "$service_file"
        ! grep -q "__MDS_" "$service_file"
        grep -q "daemon-reload" "$tmpdir/systemctl.log"
        grep -q "restart coordinator.service" "$tmpdir/systemctl.log"
        """
    )

    assert result.returncode == 0, result.stderr


def test_check_and_update_service_wraps_safe_renderer():
    result = run_bash(
        f"""
        tmpdir="$(mktemp -d)"
        repo_dir="$tmpdir/repo"
        systemd_dir="$tmpdir/systemd"
        bin_dir="$tmpdir/bin"
        mkdir -p "$repo_dir/tools" "$systemd_dir" "$bin_dir" "$tmpdir/home/companion"
        cp "{REPO_ROOT / 'tools' / 'coordinator.service'}" "$repo_dir/tools/coordinator.service"

        cat > "$bin_dir/sudo" <<'EOF'
#!/bin/bash
exec "$@"
EOF
        cat > "$bin_dir/systemctl" <<'EOF'
#!/bin/bash
printf '%s\\n' "$*" >> "$TMPDIR/systemctl.log"
EOF
        chmod +x "$bin_dir/sudo" "$bin_dir/systemctl"

        PATH="$bin_dir:$PATH" \
        TMPDIR="$tmpdir" \
        MDS_USER="companion" \
        MDS_HOME="$tmpdir/home/companion" \
        MDS_INSTALL_DIR="$repo_dir" \
        MDS_SYSTEMD_DIR="$systemd_dir" \
        bash "{REPO_ROOT / 'tools' / 'check_and_update_service.sh'}"

        service_file="$systemd_dir/coordinator.service"
        [[ -f "$service_file" ]]
        grep -q "^User=companion$" "$service_file"
        ! grep -q "__MDS_" "$service_file"
        """
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("terminal,attached", [("dumb", False), ("xterm", True)])
def test_dashboard_does_not_attach_an_unsupported_terminal(tmp_path, terminal, attached):
    import pty

    fixture = tmp_path / "app" / "linux_dashboard_start.sh"
    fixture.parent.mkdir()
    (tmp_path / "gcs-server").mkdir()
    fixture.write_text((REPO_ROOT / "app/linux_dashboard_start.sh").read_text().split("# MAIN EXECUTION", 1)[0])
    calls = tmp_path / "tmux-calls"
    slave_master, slave = pty.openpty()
    try:
        result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{fixture}'
export TERM={terminal}
RUN_GCS_SERVER=false
RUN_GUI_APP=false
DEPLOYMENT_MODE=production
tmux() {{
    [[ "$1" != has-session ]] || return 1
    printf '%s\\n' "$1" >> '{calls}'
}}
sleep() {{ :; }}
tmux_wait_for_pane_ready() {{ :; }}
start_services_in_tmux
"""], stdin=slave, stdout=slave, stderr=slave, timeout=5, cwd=REPO_ROOT,
            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, check=False)
    finally:
        os.close(slave)
        os.close(slave_master)
    assert result.returncode == 0
    assert ("attach-session" in calls.read_text().splitlines()) == attached


def test_installer_repairs_matching_unit_with_incorrect_permissions():
    result = run_bash(f"""
        set -eu
        tmpdir=$(mktemp -d)
        export MDS_INSTALL_DIR="$tmpdir" MDS_SYSTEMD_DIR="$tmpdir/systemd" MDS_USER=companion
        mkdir "$MDS_SYSTEMD_DIR"
        unit="$MDS_SYSTEMD_DIR/git_sync_mds.service"
        echo unchanged > "$tmpdir/template"
        cp "$tmpdir/template" "$unit"
        chmod 600 "$unit"
        source "{SERVICES_LIB}"
        log_step() {{ :; }}
        log_success() {{ :; }}
        log_info() {{ :; }}
        is_dry_run() {{ return 1; }}
        render_service_template() {{ cat "$1" > "$2"; }}
        backup_file() {{ :; }}
        chown() {{ echo "$1" > "$tmpdir/owner"; }}
        install_service git_sync_mds.service template
        [[ $(stat -c %a "$unit") == 644 ]]
        [[ $(cat "$tmpdir/owner") == root:root ]]
        cmp "$unit" "$tmpdir/template"
        cmp "$unit" "$MDS_SYSTEMD_DIR/.git_sync_mds.service.mds-approved"
    """)
    assert result.returncode == 0, result.stderr
