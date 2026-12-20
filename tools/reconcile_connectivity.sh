#!/bin/bash
#
# Reconcile optional connectivity backends for an MDS node.
#
# This script is intentionally standalone so bootstrap, git_sync_mds, and
# recovery tooling can all reuse the same connectivity-apply logic.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOCAL_ENV_FILE="${MDS_LOCAL_ENV_FILE:-/etc/mds/local.env}"
STATE_DIR="/var/lib/mds/connectivity"
STATE_DIR="${MDS_CONNECTIVITY_STATE_DIR:-${STATE_DIR}}"
STATE_FILE="${STATE_DIR}/smart_wifi_manager_profile.sha256"
QUIET=false
FORCE=false

log() {
    local level="$1"
    local message="$2"
    if [[ "${QUIET}" != "true" ]]; then
        printf '[%s] %s\n' "$level" "$message"
    fi
}

load_runtime_env() {
    local deployment_loader="${REPO_DIR}/tools/load_deployment_profile.sh"
    if [[ -f "${deployment_loader}" ]]; then
        export MDS_REPO_ROOT="${REPO_DIR}"
        # shellcheck source=/dev/null
        source "${deployment_loader}"
    fi

    if [[ -f "${LOCAL_ENV_FILE}" ]]; then
        set -a
        # shellcheck source=/dev/null
        source "${LOCAL_ENV_FILE}"
        set +a
    fi
}

normalize_backend() {
    case "${1:-none}" in
        none|manual|"")
            printf 'none\n'
            ;;
        smart-wifi-manager|smart_wifi_manager|smartwifi|wifi)
            printf 'smart-wifi-manager\n'
            ;;
        *)
            return 1
            ;;
    esac
}

normalize_smart_wifi_mode() {
    case "${1:-fleet-merge}" in
        observe|local|fleet-merge|fleet-strict)
            printf '%s\n' "$1"
            ;;
        manage|managed)
            printf 'fleet-merge\n'
            ;;
        manual)
            printf 'local\n'
            ;;
        disabled|none)
            printf 'observe\n'
            ;;
        "")
            printf 'fleet-merge\n'
            ;;
        *)
            return 1
            ;;
    esac
}

smart_wifi_service_mode() {
    case "${1:-fleet-merge}" in
        observe)
            printf 'observe\n'
            ;;
        local|fleet-merge|fleet-strict|manage|managed|"")
            printf 'manage\n'
            ;;
        disabled|none)
            printf 'disabled\n'
            ;;
        *)
            return 1
            ;;
    esac
}

resolve_profile_path() {
    [[ "${1:-}" == "observe" ]] && return 0
    local source="${MDS_SMART_WIFI_MANAGER_PROFILE_SOURCE:-}"
    local default_relative="${MDS_DEFAULT_SMART_WIFI_MANAGER_PROFILE_PATH:-deployment/connectivity/smart-wifi-manager/profile.json}"

    if [[ -z "${source}" && -f "${REPO_DIR}/${default_relative}" ]]; then
        source="repo:${default_relative}"
    fi

    case "${source}" in
        repo:*)
            printf '%s\n' "${REPO_DIR}/${source#repo:}"
            ;;
        file:*)
            printf '%s\n' "${source#file:}"
            ;;
        /*)
            printf '%s\n' "${source}"
            ;;
        "")
            printf '\n'
            ;;
        *)
            printf '%s\n' "${source}"
            ;;
    esac
}

smart_wifi_unit_config_path() {
    local unit="$1" command
    command="$(systemctl show --property=ExecStart --value "$unit" 2>/dev/null)" || return 1
    [[ "$command" =~ [[:space:]]--config[[:space:]]([^[:space:]]+)[[:space:]] ]] || return 1
    printf '%s\n' "${BASH_REMATCH[1]}"
}

smart_wifi_unit_paths_match() {
    local config_path="$1"
    [[ "$(smart_wifi_unit_config_path smart-wifi-manager.service)" == "$config_path" ]] || return 1
    [[ "${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}" == "true" ]] ||
        [[ "$(smart_wifi_unit_config_path smart-wifi-manager-dashboard.service)" == "$config_path" ]]
}

smart_wifi_read_config_mode() {
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("mode", "unknown"))' "$1" 2>/dev/null
}

prepare_smart_wifi_observe_config() {
    # The native installer starts the service before returning. Publish only
    # the policy change before it can load a managed config or its template.
    python3 - "$1" <<'PY'
import json
import os
import sys
import tempfile
from pathlib import Path

path = Path(sys.argv[1]).resolve()
try:
    with path.open(encoding="utf-8") as source:
        config = json.load(source)
        metadata = os.fstat(source.fileno())
except FileNotFoundError:
    config = {"version": 1, "profiles": []}
    metadata = None

if not isinstance(config, dict):
    sys.exit("Smart Wi-Fi Manager configuration must be a JSON object")
if config.get("mode") == "observe":
    if metadata.st_mode & 0o077:
        path.chmod(0o600)
    sys.exit(0)

config["mode"] = "observe"
path.parent.mkdir(parents=True, exist_ok=True)
with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as target:
    try:
        if metadata is not None:
            os.fchown(target.fileno(), metadata.st_uid, metadata.st_gid)
        json.dump(config, target, indent=2)
        target.write("\n")
        target.close()
        os.replace(target.name, path)
    finally:
        Path(target.name).unlink(missing_ok=True)
PY
}

resolve_smart_wifi_repo_url() {
    if [[ -n "${MDS_SMART_WIFI_MANAGER_REPO_URL:-}" ]]; then
        printf '%s\n' "${MDS_SMART_WIFI_MANAGER_REPO_URL}"
        return 0
    fi

    if [[ -n "${MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS:-}" ]]; then
        printf '%s\n' "${MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS}"
        return 0
    fi

    local slug="${MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_SLUG:-alireza787b/smart-wifi-manager}"
    printf 'https://github.com/%s.git\n' "${slug}"
}

resolve_smart_wifi_ref() {
    printf '%s\n' "${MDS_SMART_WIFI_MANAGER_REF:-${MDS_DEFAULT_SMART_WIFI_MANAGER_REF:-v2.4.2}}"
}

smart_wifi_git() {
    local install_dir="${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
    git -c "safe.directory=${install_dir}" -C "${install_dir}" "$@"
}

smart_wifi_profile_hash() {
    local profile_path="$1"
    if [[ -z "${profile_path}" || ! -f "${profile_path}" ]]; then
        printf '\n'
        return 0
    fi
    python3 - "${profile_path}" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    sys.exit(1)
if not isinstance(payload, dict):
    sys.exit(1)

def as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}

def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

def normalize_mode(value):
    normalized = str(value or "").strip().lower()
    aliases = {
        "manage": "fleet-merge",
        "managed": "fleet-merge",
        "manual": "local",
        "none": "observe",
        "disabled": "observe",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in {"observe", "local", "fleet-merge", "fleet-strict"} else "fleet-merge"

def secret_status(profile):
    explicit = str(profile.get("secret_status") or "").strip().lower()
    if explicit in {"stored", "missing", "external file", "redacted"}:
        return explicit
    if any(str(profile.get(key) or "").strip() for key in ("password_file", "passphrase_file", "psk_file", "secret_file")):
        return "external file"
    if any(str(profile.get(key) or "").strip() for key in ("password", "passphrase", "psk", "secret")):
        return "stored"
    return "missing"

profiles = []
for profile in payload.get("profiles") or []:
    if not isinstance(profile, dict):
        continue
    profiles.append({
        "id": str(profile.get("id") or profile.get("ssid") or "").strip(),
        "ssid": str(profile.get("ssid") or "").strip(),
        "priority": as_int(profile.get("priority"), 0),
        "connection_name": str(profile.get("connection_name") or "").strip(),
        "autoconnect": as_bool(profile.get("autoconnect"), True),
        "disabled": as_bool(profile.get("disabled"), False),
        "notes": str(profile.get("notes") or "").strip(),
        "secret_status": secret_status(profile),
    })
profiles.sort(key=lambda item: (item["id"].lower(), item["ssid"].lower()))

canonical = {
    "version": as_int(payload.get("version"), 1),
    "mode": normalize_mode(payload.get("mode")),
    "interface": str(payload.get("interface") or "").strip(),
    "scan_interval_sec": as_int(payload.get("scan_interval_sec"), 0),
    "signal_switch_threshold": as_int(payload.get("signal_switch_threshold"), 0),
    "connect_timeout_sec": as_int(payload.get("connect_timeout_sec"), 0),
    "cooldown_sec": as_int(payload.get("cooldown_sec"), 0),
    "allow_open_networks": as_bool(payload.get("allow_open_networks"), False),
    "profiles": profiles,
}
blob = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
print(hashlib.sha256(blob).hexdigest())
PY
}

smart_wifi_hash_input() {
    local profile_path="$1"
    local config_path="$2"
    local install_dir="${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
    local mode
    local import_mode="${MDS_SMART_WIFI_MANAGER_IMPORT_MODE:-merge}"
    local dashboard_listen="${MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN:-127.0.0.1:9080}"
    local repo_url repo_ref skip_dashboard
    mode="$(normalize_smart_wifi_mode "${MDS_SMART_WIFI_MANAGER_MODE:-${MDS_DEFAULT_SMART_WIFI_MANAGER_MODE:-fleet-merge}}")" || return 1
    repo_url="$(resolve_smart_wifi_repo_url)"
    repo_ref="$(resolve_smart_wifi_ref)"
    skip_dashboard="${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}"
    local payload
    payload="mode=${mode};import_mode=${import_mode};install_dir=${install_dir};config=${config_path};dashboard=${dashboard_listen};repo=${repo_url};ref=${repo_ref};skip_dashboard=${skip_dashboard}"

    if [[ -n "${profile_path}" && -f "${profile_path}" ]]; then
        local profile_hash
        profile_hash="$(smart_wifi_profile_hash "${profile_path}")" || return 1
        payload="${payload};profile=${profile_hash}"
    else
        payload="${payload};profile=none"
    fi

    printf '%s' "${payload}" | sha256sum | awk '{print $1}'
}

smart_wifi_service_profile_path() {
    local profile_path="$1"
    local config_path="$2"
    local policy="$3"
    local temp_path
    if [[ -z "${profile_path}" || ! -f "${profile_path}" ]]; then
        printf '\n'
        return 0
    fi
    temp_path="$(mktemp "${TMPDIR:-/tmp}/mds-smart-wifi-profile.XXXXXX.json")" || return 1
    if ! python3 - "${profile_path}" "${temp_path}" "${config_path}" "${policy}" <<'PY'
import json
import sys
from pathlib import Path

source = Path(sys.argv[1])
target = Path(sys.argv[2])
payload = json.loads(source.read_text(encoding="utf-8"))
if isinstance(payload, dict):
    if sys.argv[4] in {"fleet-merge", "fleet-strict"}:
        # The same adapter must survive both native merge and full replace imports.
        try:
            local_config = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
        except FileNotFoundError:
            local_config = {}
        payload["interface"] = local_config.get("interface", "")
    mode = str(payload.get("mode") or "").strip().lower()
    if mode in {"local", "fleet-merge", "fleet-strict", "manage", "managed"}:
        payload["mode"] = "manage"
    elif mode == "observe":
        payload["mode"] = "observe"
    elif mode in {"disabled", "none"}:
        payload["mode"] = "disabled"
target.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
PY
    then
        rm -f "${temp_path}"
        return 1
    fi
    printf '%s\n' "${temp_path}"
}

smart_wifi_dashboard_version_matches() {
    local install_dir="${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
    local checker="${install_dir}/scripts/check_dashboard_version.sh"
    local listen="${MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN:-127.0.0.1:9080}"
    [[ "${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}" == "true" ]] && return 0
    # Older/custom sidecars without this capability keep their existing path.
    [[ -x "${checker}" ]] || return 0
    local ref
    ref="$(resolve_smart_wifi_ref)"
    python3 "${SCRIPT_DIR}/manager_dashboard_version.py" "$listen" /api/meta \
        "${install_dir}/build/smart-wifi-manager-dashboard" "$ref" >/dev/null || return 1
    SMART_WIFI_MANAGER_DASHBOARD_URL="http://127.0.0.1:${listen##*:}/api/meta" \
        SMART_WIFI_MANAGER_DASHBOARD_BINARY="${install_dir}/build/smart-wifi-manager-dashboard" \
        "${checker}" >/dev/null 2>&1
}

ensure_smart_wifi_manager_runtime() {
    local config_path="$1"
    local paths_match="$2"
    local install_dir="${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
    local dashboard_listen="${MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN:-127.0.0.1:9080}"
    local skip_dashboard="${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}"
    local repo_url repo_ref install_args

    repo_url="$(resolve_smart_wifi_repo_url)"
    repo_ref="$(resolve_smart_wifi_ref)"

    if [[ -d "${install_dir}/.git" ]]; then
        local current_ref
        current_ref="$(smart_wifi_git describe --tags --exact-match HEAD 2>/dev/null || true)"
        if [[ -x "${install_dir}/configure_smart_wifi_manager.sh" && "${current_ref}" == "${repo_ref}" ]] && smart_wifi_dashboard_version_matches; then
            if [[ "$paths_match" == "true" ]]; then
                return 0
            fi
            log INFO "Updating the service configuration path"
        else
            log INFO "Syncing Smart Wi-Fi Manager runtime (${repo_ref})"
            smart_wifi_git remote set-url origin "${repo_url}" >/dev/null 2>&1
            if smart_wifi_git fetch --depth 1 --tags origin "${repo_ref}" >/dev/null 2>&1; then
                smart_wifi_git checkout -f FETCH_HEAD >/dev/null 2>&1 || return 1
            elif [[ "$current_ref" == "$repo_ref" && "$paths_match" == "true" ]] && smart_wifi_dashboard_version_matches; then
                return 0
            else
                return 1
            fi
        fi
    else
        if [[ -e "${install_dir}" && ! -d "${install_dir}/.git" ]]; then
            log WARN "Replacing non-git Smart Wi-Fi Manager install at ${install_dir}"
            rm -rf "${install_dir}"
        fi
        log INFO "Installing Smart Wi-Fi Manager runtime (${repo_ref})"
        git clone --depth 1 --branch "${repo_ref}" "${repo_url}" "${install_dir}" >/dev/null 2>&1 || return 1
    fi

    install_args=("--config" "${config_path}")
    if [[ "${skip_dashboard}" == "true" ]]; then
        install_args+=("--skip-dashboard")
    else
        install_args+=("--dashboard-listen" "${dashboard_listen}" "--dashboard-version" "${repo_ref}")
    fi

    (cd "${install_dir}" && bash ./install.sh "${install_args[@]}" >/dev/null 2>&1) || return 1
    local attempt
    for attempt in 1 2 3 4 5; do
        smart_wifi_dashboard_version_matches && return 0
        [[ "$attempt" == 5 ]] || sleep 0.25
    done
    log ERROR "Smart Wi-Fi dashboard version is not verified after installation"
    return 1
}

apply_smart_wifi_manager() {
    local install_dir="${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
    local configure_script="${install_dir}/configure_smart_wifi_manager.sh"
    local config_path="${MDS_SMART_WIFI_MANAGER_CONFIG_FILE:-/etc/smart-wifi-manager/config.json}"
    local mode service_mode
    local import_mode="${MDS_SMART_WIFI_MANAGER_IMPORT_MODE:-merge}"
    local profile_path=""
    local import_profile_path=""
    local new_hash=""
    local old_hash=""
    local runtime_present="false"
    local paths_match="false"

    if ! mode="$(normalize_smart_wifi_mode "${MDS_SMART_WIFI_MANAGER_MODE:-${MDS_DEFAULT_SMART_WIFI_MANAGER_MODE:-fleet-merge}}")"; then
        log ERROR "Unsupported Smart Wi-Fi Manager mode: ${MDS_SMART_WIFI_MANAGER_MODE:-}"
        return 1
    fi
    if ! service_mode="$(smart_wifi_service_mode "${mode}")"; then
        log ERROR "Unsupported Smart Wi-Fi Manager service mode for policy: ${mode}"
        return 1
    fi

    if [[ "$config_path" != /* || "$config_path" =~ [[:space:]] ]]; then
        log ERROR "Smart Wi-Fi Manager config path must be absolute and contain no whitespace"
        return 1
    fi

    profile_path="$(resolve_profile_path "$mode")"
    new_hash="$(smart_wifi_hash_input "${profile_path}" "${config_path}")" || return 1

    if [[ -f "${STATE_FILE}" ]]; then
        old_hash="$(tr -d '\r\n' < "${STATE_FILE}")"
    fi

    if [[ -x "${configure_script}" && -d "${install_dir}/.git" ]]; then
        runtime_present="true"
    fi

    if smart_wifi_unit_paths_match "$config_path"; then
        paths_match="true"
    fi

    local previous_mode
    previous_mode="$(smart_wifi_read_config_mode "$config_path" || true)"
    if [[ "$mode" == "observe" ]]; then
        # Repair permissions even on an otherwise unchanged installation.
        prepare_smart_wifi_observe_config "$config_path" || return 1
    fi

    if [[ "${FORCE}" != "true" && "${old_hash}" == "${new_hash}" && "${runtime_present}" == "true" && "$paths_match" == "true" ]] &&
        [[ "$previous_mode" == "$service_mode" ]] && smart_wifi_dashboard_version_matches; then
        log INFO "Connectivity profile unchanged; skipping Smart Wi-Fi Manager reconcile"
        return 0
    fi

    local previous_invocation current_invocation
    if [[ "$mode" == "observe" ]]; then
        previous_invocation="$(systemctl show -p InvocationID --value smart-wifi-manager.service 2>/dev/null || true)"
    fi
    ensure_smart_wifi_manager_runtime "$config_path" "$paths_match" || {
        log ERROR "Failed to install or update Smart Wi-Fi Manager runtime"
        return 1
    }

    if [[ "$mode" == "observe" ]]; then
        # The native installer restarts the core with the prepared Observe configuration.
        current_invocation="$(systemctl show -p InvocationID --value smart-wifi-manager.service 2>/dev/null || true)"
        if [[ -z "$current_invocation" || "$current_invocation" == "$previous_invocation" ]] ||
            ! systemctl is-active --quiet smart-wifi-manager.service; then
            systemctl restart smart-wifi-manager.service || return 1
        fi
    elif [[ ! -x "${configure_script}" ]]; then
        log ERROR "Smart Wi-Fi Manager config helper not found at ${configure_script}"
        return 1
    else
        local cmd=("${configure_script}" --headless --config "${config_path}" --mode "${service_mode}")
        if [[ -n "${profile_path}" ]]; then
            if [[ ! -f "${profile_path}" ]]; then
                log ERROR "Configured Smart Wi-Fi Manager profile not found: ${profile_path}"
                return 1
            fi
            import_profile_path="$(smart_wifi_service_profile_path "${profile_path}" "${config_path}" "${mode}")" || return 1
            cmd+=(--import "${import_profile_path}" --import-mode "${import_mode}")
        fi

        local result=0
        log INFO "Applying Smart Wi-Fi Manager configuration"
        (umask 077; "${cmd[@]}") || result=$?
        if [[ -n "${import_profile_path}" && "${import_profile_path}" != "${profile_path}" ]]; then
            rm -f "${import_profile_path}"
        fi
        [[ "$result" == "0" ]] || return "$result"
    fi

    mkdir -p "${STATE_DIR}"
    printf '%s\n' "${new_hash}" > "${STATE_FILE}"
    return 0
}

show_status() {
    local backend profile_path desired_hash applied_hash="" profile_hash="" mode=""
    local config_path="${MDS_SMART_WIFI_MANAGER_CONFIG_FILE:-/etc/smart-wifi-manager/config.json}"
    local service_config_path=""
    backend="$(normalize_backend "${MDS_CONNECTIVITY_BACKEND:-none}" || echo "unknown")"
    echo "backend=${backend}"
    if [[ "${backend}" == "smart-wifi-manager" ]]; then
        mode="$(normalize_smart_wifi_mode "${MDS_SMART_WIFI_MANAGER_MODE:-${MDS_DEFAULT_SMART_WIFI_MANAGER_MODE:-fleet-merge}}" || echo "unknown")"
        profile_path="$(resolve_profile_path "$mode")"
        desired_hash="$(smart_wifi_hash_input "${profile_path}" "${config_path}")"
        service_config_path="$(smart_wifi_unit_config_path smart-wifi-manager.service || true)"
        if [[ -f "${STATE_FILE}" ]]; then
            applied_hash="$(tr -d '\r\n' < "${STATE_FILE}")"
        fi
        if [[ -n "${profile_path}" && -f "${profile_path}" ]]; then
            profile_hash="$(smart_wifi_profile_hash "${profile_path}")"
        fi

        echo "repo_url=$(resolve_smart_wifi_repo_url)"
        echo "ref=$(resolve_smart_wifi_ref)"
        if [[ -d "${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}/.git" ]]; then
            echo "installed_ref=$(smart_wifi_git describe --tags --exact-match HEAD 2>/dev/null || smart_wifi_git rev-parse --short HEAD 2>/dev/null)"
            if [[ "${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}" != "true" ]]; then
                echo "dashboard_version=$(python3 "${SCRIPT_DIR}/manager_dashboard_version.py" "${MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN:-127.0.0.1:9080}" /api/meta || true)"
            fi
        fi
        echo "install_dir=${MDS_SMART_WIFI_MANAGER_INSTALL_DIR:-/opt/smart-wifi-manager}"
        echo "mode=${mode}"
        echo "config_path=${config_path}"
        echo "service_config_path=${service_config_path}"
        echo "service_config_mode=$(smart_wifi_read_config_mode "$service_config_path" || echo "unknown")"
        echo "import_mode=${MDS_SMART_WIFI_MANAGER_IMPORT_MODE:-merge}"
        echo "profile_path=${profile_path}"
        echo "profile_hash=${profile_hash:-unknown}"
        echo "desired_config_hash=${desired_hash}"
        echo "applied_config_hash=${applied_hash:-unknown}"
        if [[ -n "${applied_hash}" && "${applied_hash}" == "${desired_hash}" ]]; then
            echo "config_hash_match=true"
        else
            echo "config_hash_match=false"
        fi
        echo "dashboard_listen=${MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN:-127.0.0.1:9080}"
        echo "skip_dashboard=${MDS_SMART_WIFI_MANAGER_SKIP_DASHBOARD:-false}"
        if systemctl is-active --quiet smart-wifi-manager.service 2>/dev/null; then
            echo "service_status=active"
        elif systemctl is-enabled --quiet smart-wifi-manager.service 2>/dev/null; then
            echo "service_status=enabled"
        else
            echo "service_status=absent"
        fi
    fi
}

usage() {
    cat <<EOF
Usage: $0 <apply|status> [--force] [--quiet]
EOF
}

main() {
    local command="${1:-status}"
    shift || true

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --force) FORCE=true; shift ;;
            --quiet) QUIET=true; shift ;;
            -h|--help) usage; exit 0 ;;
            *) log ERROR "Unknown option: $1"; usage; exit 1 ;;
        esac
    done

    load_runtime_env

    local backend
    backend="$(normalize_backend "${MDS_CONNECTIVITY_BACKEND:-none}" || echo "unknown")"

    case "${command}" in
        status)
            show_status
            ;;
        apply)
            case "${backend}" in
                none)
                    log INFO "Connectivity backend is manual/none; nothing to apply"
                    ;;
                smart-wifi-manager)
                    apply_smart_wifi_manager
                    ;;
                *)
                    log ERROR "Unsupported connectivity backend: ${backend}"
                    exit 1
                    ;;
            esac
            ;;
        *)
            log ERROR "Unknown command: ${command}"
            usage
            exit 1
            ;;
    esac
}

main "$@"
