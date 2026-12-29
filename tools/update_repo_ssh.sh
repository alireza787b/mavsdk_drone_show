#!/bin/bash
#
# update_repo_ssh.sh - SSH-based Git Sync for MDS Drone Fleet
#
# This script ensures that the drone's software repository (MDS) is
# up-to-date before operations start. Enhanced for production swarm deployments.
#
# Author: MAVSDK Drone Show Team
# Date: 2025-07-14
#

set -euo pipefail

SCRIPT_DIR="$(dirname "$(readlink -f -- "${BASH_SOURCE[0]}")")"
MDS_REPO_ROOT="${MDS_REPO_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
DEPLOYMENT_PROFILE_LOADER="${MDS_REPO_ROOT}/tools/load_deployment_profile.sh"
if [[ -f "${DEPLOYMENT_PROFILE_LOADER}" ]]; then
    # shellcheck disable=SC1090
    source "${DEPLOYMENT_PROFILE_LOADER}"
fi
# shellcheck source=tools/mds_init_lib/gcs_api.sh
source "${SCRIPT_DIR}/mds_init_lib/gcs_api.sh"
source "${SCRIPT_DIR}/mds_init_lib/platform.sh"
if [[ -f "${SCRIPT_DIR}/git_sync_mds/sdk_runtime_guard.sh" ]]; then
    # shellcheck source=git_sync_mds/sdk_runtime_guard.sh
    source "${SCRIPT_DIR}/git_sync_mds/sdk_runtime_guard.sh"
fi

# ----------------------------------
# Configuration and Default Settings (Built-in Defaults)
# ----------------------------------
readonly SCRIPT_VERSION="2.3.0"
readonly SCRIPT_NAME="git-sync"
readonly MAX_GIT_SYNC_SELF_REEXECS=1

declare -a ORIGINAL_ARGV=("$@")
readonly -a GIT_SYNC_RUNTIME_ARTIFACTS=(mavsdk_server venv .venv logs runtime_data)

# Use dynamic variables for user and home directory
RESOLVED_USER="${USER:-$(whoami 2>/dev/null || echo root)}"
RESOLVED_HOME="${HOME:-/root}"
REPO_USER="${REPO_USER:-$RESOLVED_USER}"
REPO_DIR="${REPO_DIR:-$MDS_REPO_ROOT}"

# Default values - can be overridden by environment variables
MAX_RETRIES="${MAX_RETRIES:-10}"
INITIAL_DELAY="${INITIAL_DELAY:-1}"
MAX_DELAY="${MAX_DELAY:-60}"
REPAIR_TIMEOUT="${REPAIR_TIMEOUT:-120}"
FETCH_TIMEOUT="${FETCH_TIMEOUT:-300}"
NETWORK_TIMEOUT="${NETWORK_TIMEOUT:-30}"


# Branch configuration
SITL_BRANCH="${SITL_BRANCH:-docker-sitl-2}"
REAL_BRANCH="${REAL_BRANCH:-${MDS_DEFAULT_BRANCH:-main}}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:-${MDS_DEFAULT_BRANCH:-main}}"

# Repository URLs
DEFAULT_SSH_GIT_URL="${DEFAULT_SSH_GIT_URL:-${MDS_DEFAULT_REPO_URL_SSH:-git@github.com:alireza787b/mavsdk_drone_show.git}}"
DEFAULT_HTTPS_GIT_URL="${DEFAULT_HTTPS_GIT_URL:-${MDS_DEFAULT_REPO_URL_HTTPS:-https://github.com/alireza787b/mavsdk_drone_show.git}}"
GIT_AUTH_TOKEN_FILE="${MDS_GIT_AUTH_TOKEN_FILE:-}"
GIT_AUTH_USERNAME="${MDS_GIT_AUTH_USERNAME:-x-access-token}"
GIT_SSH_KEY_FILE="${MDS_GIT_SSH_KEY_FILE:-}"

# Recovery strategy: "graceful" or "aggressive"
RECOVERY_STRATEGY="${RECOVERY_STRATEGY:-graceful}"

# Swarm behavior settings
ENABLE_JITTER="${ENABLE_JITTER:-true}"
MAX_JITTER_SECONDS="${MAX_JITTER_SECONDS:-30}"
SWARM_OPERATION="${SWARM_OPERATION:-true}"

# Drone identification
DRONE_ID="${DRONE_ID:-$(hostname)}"
ENVIRONMENT="${ENVIRONMENT:-production}"

# Paths and commands
LED_CMD="${REPO_DIR}/venv/bin/python ${REPO_DIR}/led_indicator.py"
LOG_FILE="$RESOLVED_HOME/logs/drone_git_sync.log"
LOCK_FILE="${MDS_GIT_SYNC_LOCK_FILE:-/tmp/git_sync_${REPO_USER}.lock}"
GCS_ENV_FILE="${MDS_GCS_ENV_FILE:-/etc/mds/gcs.env}"
LOCAL_ENV_FILE="${MDS_LOCAL_ENV_FILE:-/etc/mds/local.env}"
USER_ENV_FILE="${MDS_USER_ENV_FILE:-$RESOLVED_HOME/.config/mds/env}"
SYSTEMD_DIR="${MDS_SYSTEMD_DIR:-/etc/systemd/system}"
RUNTIME_RESTART_DELAY_SECONDS="${RUNTIME_RESTART_DELAY_SECONDS:-10}"
RESTART_COORDINATOR_ON_REPO_UPDATE="${MDS_RESTART_COORDINATOR_ON_REPO_UPDATE:-true}"
COORDINATOR_RESTART_FALLBACK_ENABLED="${MDS_COORDINATOR_RESTART_FALLBACK_ENABLED:-true}"
COORDINATOR_RESTART_FALLBACK_SIGNAL="${MDS_COORDINATOR_RESTART_FALLBACK_SIGNAL:-KILL}"
KILL_CMD="${MDS_KILL_CMD:-kill}"
GIT_SYNC_STATE_DIR="${MDS_GIT_SYNC_STATE_DIR:-${RESOLVED_HOME}/.local/state/mds/git-sync}"
GIT_SYNC_STATE_FILE="${MDS_GIT_SYNC_STATE_FILE:-${GIT_SYNC_STATE_DIR}/last_result.env}"
GIT_SYNC_RECOVERY_BACKUP_DIR="${MDS_GIT_SYNC_RECOVERY_BACKUP_DIR:-${GIT_SYNC_STATE_DIR}/recovered-repos}"
GIT_STALE_LOCK_MAX_AGE_SECONDS="${MDS_GIT_STALE_LOCK_MAX_AGE_SECONDS:-900}"
GIT_SYNC_MIN_FREE_KB="${MDS_GIT_SYNC_MIN_FREE_KB:-262144}"
GIT_SYNC_SELF_REEXEC_COUNT="${MDS_GIT_SYNC_REEXEC_COUNT:-0}"

SERVICE_RELOAD_REQUIRED=false
SERVICE_RELOAD_STATUS="not_required"
SERVICE_RELOAD_MESSAGE=""
COORDINATOR_RESTART_NEEDED=false
COORDINATOR_RESTART_SCHEDULED=false
CONNECTIVITY_RECONCILE_STATUS="not_required"
MAVLINK_RUNTIME_RECONCILE_STATUS="not_required"
MAVSDK_RUNTIME_STATUS="not_checked"
REQUIREMENTS_UPDATE_STATUS="unchanged"
GIT_SYNC_LOCK_MODE="none"
GIT_SYNC_RECOVERY_ACTION="${MDS_GIT_SYNC_RECOVERY_ACTION:-none}"
GIT_SYNC_RECOVERY_BACKUP_PATH="${MDS_GIT_SYNC_RECOVERY_BACKUP_PATH:-}"
GIT_LOCKS_PRESENT=false
GIT_SYNC_PHASE="unknown"
GIT_SYNC_PHASE_MESSAGE=""
declare -a COORDINATOR_RESTART_REASONS=()
declare -a UPDATED_SYSTEMD_UNITS=()
declare -a DEFERRED_UNIT_ACTIONS=()

# ----------------------------------
# Enhanced Logging System (FIXED - No variable corruption)
# ----------------------------------
log() {
    local level="$1"
    local component="$2"
    local message="$3"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    
    # Structured logging format - write to stderr to avoid variable corruption
    local log_entry="[$timestamp] [$level] [$SCRIPT_NAME] [$component] [drone:$DRONE_ID] $message"
    
    # Write to log file if possible, suppress errors to avoid corruption
    echo "$log_entry" >> "$LOG_FILE" 2>/dev/null || true
    
    # Write to stderr (not stdout) to avoid variable corruption
    echo "$log_entry" >&2
    
    # Send to syslog for centralized collection, suppress errors
    logger -t "$SCRIPT_NAME" -p "user.$level" "$component: $message" 2>/dev/null || true
}

log_info() { log "info" "$@"; }
log_warn() { log "warn" "$@"; }
log_error() { log "error" "$@"; }
log_debug() { [[ "${DEBUG:-0}" == "1" ]] && log "debug" "$@" || true; }

is_effective_root() {
    [[ "${EUID:-$(id -u)}" -eq 0 ]]
}

run_privileged() {
    if is_effective_root; then
        "$@"
        return $?
    fi
    if command -v sudo >/dev/null 2>&1; then
        sudo -n "$@"
        return $?
    fi
    return 127
}

emit_structured_failure_result() {
    local component="$1"
    local message="$2"

    local error_json
    error_json=$(echo "$message" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr -d '\n\r')
    echo "GIT_SYNC_RESULT={\"success\":false,\"branch\":\"${BRANCH_NAME:-unknown}\",\"error\":\"$component\",\"message\":\"$error_json\"}"
}

exit_with_failure_result() {
    local component="$1"
    local message="$2"
    local exit_code="${3:-1}"
    local led_state="${4:-ERROR_CRITICAL}"

    log_error "$component" "$message"
    set_led_status "$led_state"
    report_git_sync_phase "error" "${component}: ${message}" "error"
    persist_git_sync_state "error" "${component}: ${message}"
    emit_structured_failure_result "$component" "$message"
    cleanup_on_exit
    exit "$exit_code"
}

log_error_and_exit() {
    exit_with_failure_result "$1" "$2" "${3:-1}" "ERROR_CRITICAL"
}

join_by_comma() {
    local IFS=","
    printf '%s' "$*"
}

sanitize_state_value() {
    printf '%s' "${1:-}" | tr '\n\r' ' ' | sed 's/[[:space:]]\+/ /g; s/^ //; s/ $//'
}

persist_git_sync_state() {
    local sync_status="$1"
    local message="$2"
    local state_file="${GIT_SYNC_STATE_FILE}"
    local state_dir
    local state_tmp=""
    local commit_hash=""
    local timestamp_ms=""
    local updated_units_csv=""
    local restart_reasons_csv=""
    local deferred_unit_actions_csv=""
    local disk_free_kb=""
    local disk_available_status="unknown"

    state_dir="$(dirname "${state_file}")"
    mkdir -p "${state_dir}" 2>/dev/null || return 0
    state_tmp=$(mktemp "${state_dir}/last_result.env.XXXXXX") || return 0
    commit_hash=$(git -C "${REPO_DIR}" rev-parse --short HEAD 2>/dev/null || true)
    timestamp_ms=$(date +%s%3N 2>/dev/null || echo "")
    updated_units_csv=$(join_by_comma "${UPDATED_SYSTEMD_UNITS[@]}")
    restart_reasons_csv=$(join_by_comma "${COORDINATOR_RESTART_REASONS[@]}")
    deferred_unit_actions_csv=$(join_by_comma "${DEFERRED_UNIT_ACTIONS[@]}")
    disk_free_kb=$(df -Pk "${REPO_DIR}" 2>/dev/null | awk 'NR == 2 {print $4}' || true)
    if [[ -n "${disk_free_kb}" ]]; then
        disk_available_status="ok"
        if [[ "$disk_free_kb" =~ ^[0-9]+$ && "$disk_free_kb" -lt "$GIT_SYNC_MIN_FREE_KB" ]]; then
            disk_available_status="low"
        fi
    fi

    {
        printf 'status=%s\n' "$(sanitize_state_value "${sync_status}")"
        printf 'phase=%s\n' "$(sanitize_state_value "${GIT_SYNC_PHASE:-unknown}")"
        printf 'phase_message=%s\n' "$(sanitize_state_value "${GIT_SYNC_PHASE_MESSAGE:-}")"
        printf 'branch=%s\n' "$(sanitize_state_value "${BRANCH_NAME:-unknown}")"
        printf 'commit=%s\n' "$(sanitize_state_value "${commit_hash}")"
        printf 'timestamp_ms=%s\n' "$(sanitize_state_value "${timestamp_ms}")"
        printf 'message=%s\n' "$(sanitize_state_value "${message}")"
        printf 'updated_units=%s\n' "$(sanitize_state_value "${updated_units_csv}")"
        printf 'service_reload_status=%s\n' "$(sanitize_state_value "${SERVICE_RELOAD_STATUS}")"
        printf 'service_reload_message=%s\n' "$(sanitize_state_value "${SERVICE_RELOAD_MESSAGE}")"
        printf 'deferred_unit_actions=%s\n' "$(sanitize_state_value "${deferred_unit_actions_csv}")"
        printf 'coordinator_restart_scheduled=%s\n' "$(sanitize_state_value "${COORDINATOR_RESTART_SCHEDULED}")"
        printf 'coordinator_restart_reasons=%s\n' "$(sanitize_state_value "${restart_reasons_csv}")"
        printf 'connectivity_reconcile_status=%s\n' "$(sanitize_state_value "${CONNECTIVITY_RECONCILE_STATUS}")"
        printf 'mavlink_runtime_reconcile_status=%s\n' "$(sanitize_state_value "${MAVLINK_RUNTIME_RECONCILE_STATUS}")"
        printf 'mavsdk_runtime_status=%s\n' "$(sanitize_state_value "${MAVSDK_RUNTIME_STATUS}")"
        printf 'requirements_update_status=%s\n' "$(sanitize_state_value "${REQUIREMENTS_UPDATE_STATUS}")"
        printf 'recovery_action=%s\n' "$(sanitize_state_value "${GIT_SYNC_RECOVERY_ACTION}")"
        printf 'recovery_backup_path=%s\n' "$(sanitize_state_value "${GIT_SYNC_RECOVERY_BACKUP_PATH}")"
        printf 'disk_available_status=%s\n' "$(sanitize_state_value "${disk_available_status}")"
        printf 'disk_free_kb=%s\n' "$(sanitize_state_value "${disk_free_kb}")"
    } > "${state_tmp}"

    mv "${state_tmp}" "${state_file}" 2>/dev/null || rm -f "${state_tmp}"
}

json_string() {
    local raw="${1:-}"
    if command -v python3 >/dev/null 2>&1; then
        python3 -c "import json, sys; print(json.dumps(sys.argv[1]))" "$raw" 2>/dev/null && return 0
    fi
    printf '"%s"' "$raw"
}

resolve_gcs_boot_status_url() {
    local base_url
    base_url="$(resolve_gcs_api_base_url "" "$LOCAL_ENV_FILE")" || return 1
    printf '%s/api/v1/fleet/node-boot-status\n' "$base_url"
}

post_node_boot_status() {
    local phase="$1"
    local message="$2"
    local status_text="${3:-running}"
    local hw_id="${MDS_HW_ID:-${HW_ID:-}}"
    local pos_id="${MDS_POS_ID:-}"
    local runtime_mode="${MDS_MODE:-}"
    local token=""
    local url=""
    local timestamp_ms=""
    local payload=""
    local -a curl_args=(-fsS --max-time 2 -H "Content-Type: application/json")

    [[ -n "$hw_id" ]] || return 0
    url="$(resolve_gcs_boot_status_url 2>/dev/null || true)"
    [[ -n "$url" ]] || return 0
    command -v curl >/dev/null 2>&1 || return 0

    token="$(read_gcs_api_token "$LOCAL_ENV_FILE" 2>/dev/null || true)"
    if [[ -n "$token" ]]; then
        curl_args+=(-H "Authorization: Bearer ${token}")
    fi

    timestamp_ms=$(date +%s%3N 2>/dev/null || echo "")
    if [[ ! "$pos_id" =~ ^[0-9]+$ ]]; then
        pos_id="null"
    fi
    payload="{\"hw_id\":$(json_string "$hw_id"),\"pos_id\":${pos_id},\"runtime_mode\":$(json_string "$runtime_mode"),\"phase\":$(json_string "$phase"),\"status\":$(json_string "$status_text"),\"message\":$(json_string "$message"),\"source\":\"git-sync\",\"timestamp\":${timestamp_ms:-null}}"
    curl "${curl_args[@]}" -X POST -d "$payload" "$url" >/dev/null 2>&1 || true
}

report_git_sync_phase() {
    local phase="$1"
    local message="$2"
    local status_text="${3:-running}"

    GIT_SYNC_PHASE="$phase"
    GIT_SYNC_PHASE_MESSAGE="$message"
    persist_git_sync_state "$status_text" "$message"
    post_node_boot_status "$phase" "$message" "$status_text"
}

# ----------------------------------
# Runtime Environment Loading
# ----------------------------------
load_runtime_env_files() {
    local env_file key
    local loaded_files=()
    local -A station_overrides=()

    for key in MDS_GCS_API_BASE_URL MDS_GCS_IP GCS_IP MDS_GCS_API_PORT MDS_GCS_API_TOKEN_FILE MDS_SOFTWARE_UPDATE_POLICY; do
        station_overrides[$key]="${!key:-}"
    done

    for env_file in "$GCS_ENV_FILE" "$LOCAL_ENV_FILE" "$USER_ENV_FILE"; do
        if [[ -f "$env_file" ]]; then
            log_debug "ENV" "Loading environment overrides from $env_file"
            set -a
            # shellcheck source=/dev/null
            source "$env_file"
            set +a
            loaded_files+=("$env_file")
        fi
    done

    # Station API and startup policy preserve explicit process overrides.
    for key in "${!station_overrides[@]}"; do
        if [[ -n "${station_overrides[$key]}" ]]; then
            export "$key=${station_overrides[$key]}"
        fi
    done

    if [[ ${#loaded_files[@]} -gt 0 ]]; then
        log_info "ENV" "Loaded environment overrides from ${loaded_files[*]}"
    else
        log_debug "ENV" "No runtime environment override files found"
    fi
}

refresh_derived_runtime_paths() {
    if [[ -n "${MDS_USER:-}" ]]; then
        REPO_USER="${MDS_USER}"
    fi

    if [[ -n "${MDS_HOME:-}" ]]; then
        RESOLVED_HOME="${MDS_HOME}"
    fi

    if [[ -n "${MDS_INSTALL_DIR:-}" ]]; then
        REPO_DIR="${MDS_INSTALL_DIR}"
    else
        REPO_DIR="${REPO_DIR:-$MDS_REPO_ROOT}"
    fi

    LED_CMD="${REPO_DIR}/venv/bin/python ${REPO_DIR}/led_indicator.py"
    LOG_FILE="${MDS_LOG_FILE:-${RESOLVED_HOME}/logs/drone_git_sync.log}"
    LOCK_FILE="${MDS_GIT_SYNC_LOCK_FILE:-/tmp/git_sync_${REPO_USER}.lock}"
    USER_ENV_FILE="${MDS_USER_ENV_FILE:-${RESOLVED_HOME}/.config/mds/env}"
    GIT_SYNC_STATE_DIR="${MDS_GIT_SYNC_STATE_DIR:-${RESOLVED_HOME}/.local/state/mds/git-sync}"
    GIT_SYNC_STATE_FILE="${MDS_GIT_SYNC_STATE_FILE:-${GIT_SYNC_STATE_DIR}/last_result.env}"
    GIT_SYNC_RECOVERY_BACKUP_DIR="${MDS_GIT_SYNC_RECOVERY_BACKUP_DIR:-${GIT_SYNC_STATE_DIR}/recovered-repos}"
    GIT_SYNC_MIN_FREE_KB="${MDS_GIT_SYNC_MIN_FREE_KB:-262144}"
}

# ----------------------------------
# Status and Notification Functions
# ----------------------------------
set_led_status() {
    local color_or_state="$1"
    if [[ "${LED_ENABLED:-true}" == "true" ]]; then
        # Try --state first (for semantic states), fallback to --color
        $LED_CMD --state "$color_or_state" 2>/dev/null || \
        $LED_CMD --color "$color_or_state" 2>/dev/null || true
    fi
}

remember_updated_unit() {
    local unit_name="$1"
    local existing=""
    for existing in "${UPDATED_SYSTEMD_UNITS[@]}"; do
        [[ "$existing" == "$unit_name" ]] && return 0
    done
    UPDATED_SYSTEMD_UNITS+=("$unit_name")
}

record_deferred_unit_action() {
    local action_name="$1"
    local existing=""

    [[ -n "$action_name" ]] || return 0

    for existing in "${DEFERRED_UNIT_ACTIONS[@]}"; do
        [[ "$existing" == "$action_name" ]] && return 0
    done

    DEFERRED_UNIT_ACTIONS+=("$action_name")
}

cleanup_staged_unit_backup_entries() {
    local entry=""
    local backup_path=""

    for entry in "$@"; do
        IFS='|' read -r _ backup_path _ <<< "$entry"
        if [[ -n "$backup_path" ]]; then
            rm -f "$backup_path" || return 1
        fi
    done
    return 0
}

unit_metadata_matches() {
    [[ -f "$1" && ! -L "$1" && $(stat -c '%u:%g:%a:%h' "$1") == 0:0:644:1 ]]
}

publish_service_unit() {
    local source="$1" destination="$2"
    local stage="${destination%/*}/.${destination##*/}.mds-new"
    local approved="${destination%/*}/.${destination##*/}.mds-approved"
    if [[ -e "$approved" || -L "$approved" ]]; then
        unit_metadata_matches "$approved" && cmp -s "$source" "$approved" || return 1
        source="$approved"
    fi
    # Moving a user-owned mktemp file with sudo preserves its owner. Create
    # a new inode under the privileged account, then publish by same-dir rename.
    if sudo -n install -m 0644 "$source" "$stage" &&
        unit_metadata_matches "$stage" && cmp -s "$source" "$stage" &&
        sudo -n mv -fT "$stage" "$destination"; then
        return 0
    fi
    sudo -n rm -f "$stage" 2>/dev/null || true
    return 1
}

repair_sync_unit_owner() {
    local unit="$SYSTEMD_DIR/git_sync_mds.service"
    local approved="$SYSTEMD_DIR/.git_sync_mds.service.mds-approved"
    [[ -f "$unit" && ! -L "$unit" ]] || return 0
    unit_metadata_matches "$unit" && return 0

    # A missed first approval must not strand the subsequent idle retry.
    # Only replace an unchanged unit from the installer's protected copy.
    if unit_metadata_matches "$approved" && cmp -s "$unit" "$approved" &&
        publish_service_unit "$approved" "$unit"; then
        log_info "SERVICE-UPDATE" "Restored installed updater ownership and permissions"
    else
        log_warn "SERVICE-UPDATE" "Check git_sync_mds.service ownership with the node installer"
        record_deferred_unit_action "git_sync_mds.service:manual_unit_update_required"
    fi
}

restore_staged_unit_backup_entries() {
    local component="${1:-SERVICE-UPDATE}"
    shift || true

    local entry=""
    local unit_path=""
    local backup_path=""
    local existed_before=""
    local restore_failed=0

    for entry in "$@"; do
        IFS='|' read -r unit_path backup_path existed_before <<< "$entry"

        if [[ "$existed_before" == "true" ]]; then
            if [[ -z "$backup_path" || ! -f "$backup_path" ]]; then
                log_error "$component" "Missing staged backup while restoring ${unit_path}"
                restore_failed=1
            elif ! publish_service_unit "$backup_path" "$unit_path"; then
                log_error "$component" "Failed to restore previous unit file for ${unit_path}"
                restore_failed=1
            fi
        elif ! sudo rm -f "$unit_path" 2>/dev/null; then
            log_error "$component" "Failed to remove staged unit ${unit_path} during rollback"
            restore_failed=1
        fi

        [[ -n "$backup_path" ]] && rm -f "$backup_path"
    done

    if [[ "$restore_failed" -ne 0 ]]; then
        return 1
    fi

    if sudo systemctl daemon-reload 2>/dev/null; then
        log_warn "$component" "Restored previous unit files after daemon-reload failure"
        return 0
    fi

    log_error "$component" "Restored previous unit files, but systemd daemon-reload still failed"
    return 1
}

reapply_updated_unit_enablement() {
    local component="${1:-SERVICE-UPDATE}"
    shift || true

    local unit_name=""
    local failures=0

    if [[ $# -eq 0 ]]; then
        return 0
    fi

    for unit_name in "$@"; do
        if sudo systemctl reenable "$unit_name" >/dev/null 2>&1; then
            log_info "$component" "Refreshed enablement links for ${unit_name}"
        else
            log_warn "$component" "Failed to refresh enablement links for ${unit_name}"
            ((failures++))
        fi
    done

    [[ "$failures" -eq 0 ]]
}

mark_coordinator_restart_needed() {
    local reason="$1"
    local existing=""
    COORDINATOR_RESTART_NEEDED=true
    for existing in "${COORDINATOR_RESTART_REASONS[@]}"; do
        [[ "$existing" == "$reason" ]] && return 0
    done
    COORDINATOR_RESTART_REASONS+=("$reason")
}

validate_rendered_unit_file() {
    local unit_path="$1"
    local component="${2:-SERVICE-UPDATE}"

    if ! command -v systemd-analyze >/dev/null 2>&1; then
        log_debug "$component" "systemd-analyze not available; skipping unit verification for $unit_path"
        return 0
    fi

    if systemd-analyze verify "$unit_path" >/dev/null 2>&1; then
        return 0
    fi

    log_error "$component" "Rendered unit validation failed for $unit_path"
    return 1
}

render_service_template_for_validation() {
    local repo_relative_path="$1"
    local output_path="$2"
    local mds_user="${MDS_USER:-$REPO_USER}"
    local mds_home="${MDS_HOME:-$RESOLVED_HOME}"
    local mds_install_dir="${MDS_INSTALL_DIR:-$REPO_DIR}"

    if [[ ( "${repo_relative_path}" == "tools/coordinator.service" || "${repo_relative_path}" == "tools/git_sync_mds/git_sync_mds.service" ) \
          && -f "${REPO_DIR}/src/project_data/coordinator_service.py" ]]; then
        local python_cmd="${REPO_DIR}/venv/bin/python"
        [[ -x "$python_cmd" ]] || python_cmd="$(command -v python3)"
        "$python_cmd" "${REPO_DIR}/tools/render_companion_service.py" render \
            --template "${REPO_DIR}/${repo_relative_path}" --output "${output_path}" \
            --user "$mds_user" --home "$mds_home" --code "$mds_install_dir" \
            --environment-file "${LOCAL_ENV_FILE:-/etc/mds/local.env}" \
            --installed-unit "${SYSTEMD_DIR}/${repo_relative_path##*/}"
    else
        sed \
            -e "s|__MDS_USER__|${mds_user}|g" \
            -e "s|__MDS_HOME__|${mds_home}|g" \
            -e "s|__MDS_INSTALL_DIR__|${mds_install_dir}|g" \
            "${REPO_DIR}/${repo_relative_path}" > "${output_path}"
    fi
}

validate_post_sync_shell_script() {
    local repo_relative_path="$1"
    local component="${2:-POST-SYNC-VALIDATION}"

    if ! command -v bash >/dev/null 2>&1; then
        log_warn "$component" "bash is unavailable; skipping syntax validation for ${repo_relative_path}"
        return 0
    fi

    if bash -n "${REPO_DIR}/${repo_relative_path}" >/dev/null 2>&1; then
        return 0
    fi

    log_error "$component" "Shell syntax validation failed for ${repo_relative_path}"
    return 1
}

validate_post_sync_python_file() {
    local repo_relative_path="$1"
    local component="${2:-POST-SYNC-VALIDATION}"
    local python_cmd=""

    if [[ -x "${REPO_DIR}/venv/bin/python" ]]; then
        python_cmd="${REPO_DIR}/venv/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        python_cmd="python3"
    else
        log_warn "$component" "No Python interpreter is available; skipping syntax validation for ${repo_relative_path}"
        return 0
    fi

    if "$python_cmd" -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"), filename=sys.argv[1])' "${REPO_DIR}/${repo_relative_path}" >/dev/null 2>&1; then
        return 0
    fi

    log_error "$component" "Python syntax validation failed for ${repo_relative_path} using ${python_cmd}"
    return 1
}

validate_post_sync_service_template() {
    local repo_relative_path="$1"
    local component="${2:-POST-SYNC-VALIDATION}"
    local temp_file=""

    temp_file=$(mktemp --suffix=.service) || {
        log_error "$component" "Failed to allocate temp file for ${repo_relative_path}"
        return 1
    }

    if ! render_service_template_for_validation "$repo_relative_path" "$temp_file"; then
        log_error "$component" "Failed to render service template ${repo_relative_path}"
        rm -f "$temp_file"
        return 1
    fi

    if ! validate_rendered_unit_file "$temp_file" "$component"; then
        log_error "$component" "Service template validation failed for ${repo_relative_path}"
        rm -f "$temp_file"
        return 1
    fi

    rm -f "$temp_file"
    return 0
}

validate_post_sync_changed_path() {
    local changed_path="$1"
    local component="${2:-POST-SYNC-VALIDATION}"

    case "$changed_path" in
        docs/*|tests/*|.github/*|README.md|CHANGELOG.md|LICENSE|*.md)
            return 0
            ;;
        gcs-server/*|app/dashboard/*|multiple_sitl/*)
            return 0
            ;;
        tools/coordinator.service|tools/git_sync_mds/git_sync_mds.service|tools/led_indicator/led_indicator.service)
            validate_post_sync_service_template "$changed_path" "$component"
            return $?
            ;;
        *.sh)
            validate_post_sync_shell_script "$changed_path" "$component"
            return $?
            ;;
        *.py)
            validate_post_sync_python_file "$changed_path" "$component"
            return $?
            ;;
    esac

    return 0
}

preflight_validate_post_sync_runtime_changes() {
    local old_head="${1:-}"
    local new_head="${2:-}"
    local component="POST-SYNC-VALIDATION"
    local changed_path=""
    local failures=0

    if [[ -z "$old_head" || -z "$new_head" || "$old_head" == "$new_head" ]]; then
        log_debug "$component" "No revision delta to validate"
        return 0
    fi

    # Validate only paths that exist in the target revision.  Deleted runtime
    # files are a valid release operation and cannot be syntax-checked after
    # the worktree has moved to new_head.  NUL delimiters also keep unusual
    # (for example, whitespace-containing) repository paths unambiguous.
    while IFS= read -r -d '' changed_path; do
        if ! validate_post_sync_changed_path "$changed_path" "$component"; then
            ((failures++))
        fi
    done < <(
        git -C "$REPO_DIR" diff \
            --name-only \
            --diff-filter=ACMRTUXB \
            -z \
            "$old_head" \
            "$new_head" \
            2>/dev/null || true
    )

    if [[ $failures -gt 0 ]]; then
        log_error "$component" "Post-sync runtime validation failed for ${failures} path(s)"
        return 1
    fi

    return 0
}

rollback_repository_to_previous_head() {
    local target_head="$1"
    local component="${2:-ROLLBACK}"

    if [[ -z "$target_head" ]]; then
        log_error "$component" "Cannot roll back without a previous commit"
        return 1
    fi

    if ! git -C "$REPO_DIR" rev-parse --verify "$target_head" >/dev/null 2>&1; then
        log_error "$component" "Rollback target is not a valid commit: ${target_head}"
        return 1
    fi

    if git -C "$REPO_DIR" reset --hard "$target_head" >/dev/null 2>&1; then
        SERVICE_RELOAD_REQUIRED=false
        SERVICE_RELOAD_STATUS="not_required"
        SERVICE_RELOAD_MESSAGE=""
        COORDINATOR_RESTART_NEEDED=false
        COORDINATOR_RESTART_REASONS=()
        UPDATED_SYSTEMD_UNITS=()
        DEFERRED_UNIT_ACTIONS=()
        log_warn "$component" "Rolled back runtime repository to ${target_head}"
        return 0
    fi

    log_error "$component" "Failed to roll back runtime repository to ${target_head}"
    return 1
}

path_requires_coordinator_restart() {
    local changed_path="$1"

    case "$changed_path" in
        docs/*|tests/*|.github/*|README.md|CHANGELOG.md|LICENSE|*.md)
            return 1
            ;;
        gcs-server/*|app/dashboard/*|app/linux_dashboard_start.sh|multiple_sitl/*)
            return 1
            ;;
        deployment/connectivity/smart-wifi-manager/profile.json|deployment/mavlink-anywhere/profile.json|config/fleet-profiles/*|fleet_profiles/*|deployment/defaults.env)
            return 1
            ;;
        tools/install_gcs.sh|tools/mds_gcs_init.sh|tools/mds_gcs_init_lib/*|tools/mds_init_lib/*|tools/install_companion.sh|tools/install_mds_node.sh)
            return 1
            ;;
        tools/build_custom_image.sh|tools/package_sitl_image.sh|tools/release_sitl_image.sh|tools/docker_sitl_image_lib.sh|tools/sitl_*|tools/run_sitl_*|tools/mds_git_access_check.sh)
            return 1
            ;;
        tools/update_repo_ssh.sh|tools/git_sync_mds/*|tools/led_indicator/*|tools/local.env.template|tools/reconcile_connectivity.sh|tools/reconcile_mavlink_runtime.sh)
            return 1
            ;;
        *)
            return 0
            ;;
    esac
}

check_runtime_process_updates() {
    local old_head="${1:-}"
    local new_head="${2:-}"
    local component="RUNTIME-RESTART"
    local changed_path=""
    local -a relevant_paths=()

    if [[ -z "$old_head" || -z "$new_head" || "$old_head" == "$new_head" ]]; then
        log_debug "$component" "No revision delta to inspect for runtime restart"
        return 0
    fi

    while IFS= read -r changed_path; do
        [[ -z "$changed_path" ]] && continue
        if path_requires_coordinator_restart "$changed_path"; then
            relevant_paths+=("$changed_path")
        fi
    done < <(git -C "$REPO_DIR" diff --name-only "$old_head" "$new_head" 2>/dev/null || true)

    if [[ ${#relevant_paths[@]} -eq 0 ]]; then
        log_debug "$component" "No coordinator-affecting paths changed between ${old_head} and ${new_head}"
        return 0
    fi

    mark_coordinator_restart_needed "runtime files changed"
    log_info "$component" "Coordinator restart required due to runtime file changes: ${relevant_paths[*]}"
}

check_repo_update_restart_policy() {
    local old_head="${1:-}"
    local new_head="${2:-}"
    local component="RUNTIME-RESTART"

    if [[ "${RESTART_COORDINATOR_ON_REPO_UPDATE}" != "true" ]]; then
        log_debug "$component" "Repo-update coordinator restart policy disabled"
        return 0
    fi

    if [[ -z "$old_head" || -z "$new_head" || "$old_head" == "$new_head" ]]; then
        log_debug "$component" "No repository revision change for coordinator restart policy"
        return 0
    fi

    mark_coordinator_restart_needed "repository revision changed"
    log_info "$component" "Coordinator restart required because repository revision changed from ${old_head:0:8} to ${new_head:0:8}"
}

restart_service_main_pid_fallback() {
    local service_name="$1"
    local systemctl_cmd="$2"
    local component="RUNTIME-RESTART"
    local main_pid=""

    if [[ "${COORDINATOR_RESTART_FALLBACK_ENABLED}" != "true" ]]; then
        return 1
    fi

    main_pid=$("$systemctl_cmd" show --property MainPID --value "$service_name" 2>/dev/null || true)
    if [[ -z "$main_pid" || "$main_pid" == "0" || ! "$main_pid" =~ ^[0-9]+$ ]]; then
        logger -t "$SCRIPT_NAME" -p user.warn "$component: cannot resolve MainPID for ${service_name}; fallback restart unavailable"
        return 1
    fi

    if "$KILL_CMD" "-${COORDINATOR_RESTART_FALLBACK_SIGNAL}" "$main_pid" >/dev/null 2>&1; then
        logger -t "$SCRIPT_NAME" -p user.info "$component: sent ${COORDINATOR_RESTART_FALLBACK_SIGNAL} to ${service_name} MainPID ${main_pid}; systemd restart policy should recover it"
        return 0
    fi

    logger -t "$SCRIPT_NAME" -p user.warn "$component: failed to signal ${service_name} MainPID ${main_pid}"
    return 1
}

sync_logic_changed_between_heads() {
    local old_head="${1:-}"
    local new_head="${2:-}"
    local changed_path=""

    if [[ -z "$old_head" || -z "$new_head" || "$old_head" == "$new_head" ]]; then
        return 1
    fi

    while IFS= read -r changed_path; do
        case "$changed_path" in
            tools/update_repo_ssh.sh|tools/load_deployment_profile.sh|tools/mds_init_lib/gcs_api.sh|tools/mds_init_lib/platform.sh)
                return 0
                ;;
        esac
    done < <(git -C "$REPO_DIR" diff --name-only "$old_head" "$new_head" 2>/dev/null || true)

    return 1
}

maybe_reexec_updated_sync_script() {
    local old_head="${1:-}"
    local new_head="${2:-}"
    local component="SELF-REEXEC"
    local next_count=0
    local sync_script="${REPO_DIR}/tools/update_repo_ssh.sh"

    if ! sync_logic_changed_between_heads "$old_head" "$new_head"; then
        return 0
    fi

    if [[ "${GIT_SYNC_SELF_REEXEC_COUNT}" -ge "${MAX_GIT_SYNC_SELF_REEXECS}" ]]; then
        log_warn "$component" "Git sync logic changed, but self re-exec has already been attempted; continuing with current process"
        record_deferred_unit_action "git_sync_mds.service:next_invocation"
        return 0
    fi

    if [[ ! -f "$sync_script" ]]; then
        log_warn "$component" "Updated git sync script not found at ${sync_script}; continuing with current process"
        record_deferred_unit_action "git_sync_mds.service:next_invocation"
        return 0
    fi

    next_count=$((GIT_SYNC_SELF_REEXEC_COUNT + 1))
    log_info "$component" "Re-executing updated git sync runtime so newly pulled sync logic applies in this invocation"
    exec env \
        MDS_GIT_SYNC_REEXEC_COUNT="${next_count}" \
        MDS_GIT_SYNC_PREVIOUS_HEAD="${old_head}" \
        MDS_GIT_SYNC_RECOVERY_ACTION="${GIT_SYNC_RECOVERY_ACTION}" \
        MDS_GIT_SYNC_RECOVERY_BACKUP_PATH="${GIT_SYNC_RECOVERY_BACKUP_PATH}" \
        bash "${sync_script}" "${ORIGINAL_ARGV[@]}"
}

schedule_systemd_restart() {
    local service_name="$1"
    local action="${2:-restart}"
    local delay_seconds="${3:-$RUNTIME_RESTART_DELAY_SECONDS}"
    local component="RUNTIME-RESTART"
    local systemctl_cmd="${MDS_SYSTEMCTL_CMD:-/bin/systemctl}"
    local service_alias="${service_name%.service}"
    local restart_target="$service_alias"
    local fallback_target="$service_name"

    if [[ ! -x "$systemctl_cmd" ]]; then
        systemctl_cmd="$(command -v systemctl 2>/dev/null || true)"
    fi
    if [[ -z "$systemctl_cmd" ]]; then
        log_warn "$component" "systemctl is unavailable; cannot schedule ${action} for ${service_name}"
        return 1
    fi

    (
        sleep "$delay_seconds"
        if run_privileged "$systemctl_cmd" "$action" "$restart_target" >/dev/null 2>&1; then
            logger -t "$SCRIPT_NAME" -p user.info "$component: ${action} ${restart_target} completed"
        elif [[ "$fallback_target" != "$restart_target" ]] && run_privileged "$systemctl_cmd" "$action" "$fallback_target" >/dev/null 2>&1; then
            logger -t "$SCRIPT_NAME" -p user.info "$component: ${action} ${fallback_target} completed"
        elif [[ "$service_name" == "coordinator.service" ]] && restart_service_main_pid_fallback "$service_name" "$systemctl_cmd"; then
            :
        else
            logger -t "$SCRIPT_NAME" -p user.warn "$component: privileged ${action} ${service_name} failed after scheduled restart"
        fi
    ) &
    log_info "$component" "Scheduled '${action}' for ${restart_target} in ${delay_seconds}s via ${systemctl_cmd}"
    return 0
}

uses_installed_companion() {
    grep -Fq 'tools/run_companion.py' "${SYSTEMD_DIR}/coordinator.service" 2>/dev/null
}

apply_post_sync_service_actions() {
    local component="RUNTIME-RESTART"
    local restart_action=""

    if [[ "$SERVICE_RELOAD_REQUIRED" == "true" ]]; then
        log_info "$component" "Updated systemd units: ${UPDATED_SYSTEMD_UNITS[*]}"
        if printf '%s\n' "${UPDATED_SYSTEMD_UNITS[@]}" | grep -qx 'git_sync_mds.service'; then
            log_info "$component" "git_sync_mds.service changes will apply on the next service invocation"
            record_deferred_unit_action "git_sync_mds.service:next_invocation"
        fi
        if printf '%s\n' "${UPDATED_SYSTEMD_UNITS[@]}" | grep -qx 'led_indicator.service'; then
            log_info "$component" "led_indicator.service changes will apply on the next boot"
            record_deferred_unit_action "led_indicator.service:next_boot"
        fi
    fi

    if [[ "$COORDINATOR_RESTART_NEEDED" != "true" ]]; then
        log_debug "$component" "No coordinator restart required after sync"
        return 0
    fi

    local systemctl_cmd="${MDS_SYSTEMCTL_CMD:-systemctl}"

    if "$systemctl_cmd" is-active --quiet coordinator.service; then
        restart_action="restart"
    elif "$systemctl_cmd" is-failed --quiet coordinator.service; then
        restart_action="restart"
    else
        log_info "$component" "Coordinator is inactive; leaving it stopped. Restart reasons: ${COORDINATOR_RESTART_REASONS[*]}"
        record_deferred_unit_action "coordinator.service:inactive_left_stopped"
        return 0
    fi

    if uses_installed_companion; then
        log_info "$component" "Converted coordinator update awaits explicit stopped maintenance"
        record_deferred_unit_action "coordinator.service:stopped_maintenance_required"
        return 0
    fi

    log_info "$component" "Coordinator restart requested: ${COORDINATOR_RESTART_REASONS[*]}"
    if schedule_systemd_restart "coordinator.service" "$restart_action" "$RUNTIME_RESTART_DELAY_SECONDS"; then
        COORDINATOR_RESTART_SCHEDULED=true
    else
        record_deferred_unit_action "coordinator.service:manual_restart_required"
    fi
}

# ----------------------------------
# Service Update Detection (runs after git pull)
# ----------------------------------
check_service_updates() {
    local component="SERVICE-UPDATE"
    local changed=false
    local services=("coordinator" "git_sync_mds" "led_indicator")
    local -a staged_updated_units=()
    local -a staged_reenable_units=()
    local -a staged_restore_entries=()

    log_info "$component" "Checking for service file changes..."
    SERVICE_RELOAD_STATUS="not_required"
    SERVICE_RELOAD_MESSAGE=""

    if [[ "${MDS_SKIP_SYSTEMD_RECONCILE:-false}" == "true" ]] \
        || [[ "${MDS_MODE:-}" == "sitl" ]] \
        || ! command -v systemctl >/dev/null 2>&1; then
        SERVICE_RELOAD_STATUS="skipped"
        SERVICE_RELOAD_MESSAGE="Systemd unit reconcile skipped for this runtime; SITL/non-systemd nodes do not manage MDS units through git sync."
        log_info "$component" "$SERVICE_RELOAD_MESSAGE"
        return 0
    fi

    for service in "${services[@]}"; do
        # Match the installer's optional hardware policy. Leave any existing
        # non-Pi unit untouched; software sync must not create GPIO services.
        if [[ "$service" == led_indicator ]] && ! is_raspberry_pi; then
            continue
        fi
        local src_file="${SYSTEMD_DIR}/${service}.service" repo_relative_path
        case $service in
            coordinator)
                repo_relative_path="tools/coordinator.service"
                ;;
            git_sync_mds)
                repo_relative_path="tools/git_sync_mds/git_sync_mds.service"
                ;;
            led_indicator)
                repo_relative_path="tools/led_indicator/led_indicator.service"
                ;;
        esac

        if [[ -f "${REPO_DIR}/${repo_relative_path}" ]]; then
            local temp_file
            local previous_file=""
            local existed_before="false"
            local was_enabled="false"
            temp_file=$(mktemp --suffix=.service) || continue
            if ! render_service_template_for_validation "$repo_relative_path" "$temp_file"; then
                log_warn "$component" "Skipping ${service} unit update because its template could not be rendered"
                rm -f "$temp_file"
                continue
            fi

            local approved="$SYSTEMD_DIR/.${service}.service.mds-approved"
            if [[ -e "$approved" || -L "$approved" ]] &&
                { ! unit_metadata_matches "$approved" || [[ -L "$src_file" ]] || ! cmp -s "$approved" "$src_file"; }; then
                log_warn "$component" "Installed ${service}.service differs from the installer copy"
                SERVICE_RELOAD_STATUS="warning"
                SERVICE_RELOAD_MESSAGE="Review installed systemd units with the node installer."
                record_deferred_unit_action "${service}.service:manual_unit_update_required"
                rm -f "$temp_file"
                continue
            fi
            if ! unit_metadata_matches "$src_file" || ! cmp -s "$src_file" "$temp_file" 2>/dev/null; then
                log_info "$component" "Service file changed: $service"
                if ! validate_rendered_unit_file "$temp_file" "$component"; then
                    log_warn "$component" "Skipping invalid ${service} unit update"
                    rm -f "$temp_file"
                    continue
                fi

                if sudo systemctl is-enabled --quiet "${service}.service" 2>/dev/null; then
                    was_enabled="true"
                fi

                if [[ -f "$src_file" ]]; then
                    previous_file=$(mktemp) || {
                        log_warn "$component" "Failed to allocate rollback backup for ${service}"
                        rm -f "$temp_file"
                        continue
                    }
                    if ! cp "$src_file" "$previous_file" 2>/dev/null; then
                        log_warn "$component" "Failed to capture previous unit file for ${service}"
                        rm -f "$temp_file" "$previous_file"
                        continue
                    fi
                    existed_before="true"
                fi

                if publish_service_unit "$temp_file" "$src_file"; then
                    rm -f "$temp_file"
                    log_info "$component" "Updated $service service file"
                    changed=true
                    staged_updated_units+=("${service}.service")
                    staged_restore_entries+=("${src_file}|${previous_file}|${existed_before}")
                    if [[ "$was_enabled" == "true" ]]; then
                        staged_reenable_units+=("${service}.service")
                    fi
                else
                    log_warn "$component" "Failed to update $service service file (sudo may not be available)"
                    SERVICE_RELOAD_STATUS="warning"
                    SERVICE_RELOAD_MESSAGE="One or more systemd unit updates could not be applied; rerun the node installer or update controlled sudoers."
                    record_deferred_unit_action "${service}.service:manual_unit_update_required"
                    rm -f "$temp_file" "$previous_file"
                fi
            else
                rm -f "$temp_file"
            fi
        fi
    done

    if $changed; then
        log_info "$component" "Reloading systemd daemon..."
        if sudo systemctl daemon-reload 2>/dev/null; then
            SERVICE_RELOAD_REQUIRED=true
            if [[ "$SERVICE_RELOAD_STATUS" != warning ]]; then
                SERVICE_RELOAD_STATUS="updated"
                SERVICE_RELOAD_MESSAGE="Systemd unit updates were applied successfully."
            fi
            UPDATED_SYSTEMD_UNITS=("${staged_updated_units[@]}")
            if [[ ${#staged_reenable_units[@]} -gt 0 ]]; then
                reapply_updated_unit_enablement "$component" "${staged_reenable_units[@]}" || true
            fi
            if printf '%s\n' "${UPDATED_SYSTEMD_UNITS[@]}" | grep -qx 'coordinator.service'; then
                mark_coordinator_restart_needed "coordinator unit updated"
            fi
            cleanup_staged_unit_backup_entries "${staged_restore_entries[@]}"
        else
            log_warn "$component" "Failed to reload systemd daemon after unit updates; restoring previous units"
            SERVICE_RELOAD_STATUS="rolled_back"
            SERVICE_RELOAD_MESSAGE="Systemd unit updates failed daemon-reload and were rolled back."
            UPDATED_SYSTEMD_UNITS=()
            if ! restore_staged_unit_backup_entries "$component" "${staged_restore_entries[@]}"; then
                SERVICE_RELOAD_STATUS="error"
                SERVICE_RELOAD_MESSAGE="Systemd unit rollback failed after daemon-reload failure."
                log_error "$component" "Unit rollback failed after daemon-reload failure"
                return 1
            fi
        fi
    fi
}

check_connectivity_updates() {
    local component="CONNECTIVITY"
    if uses_installed_companion; then
        CONNECTIVITY_RECONCILE_STATUS="not_required"
        log_info "$component" "Installed Smart Wi-Fi profile retained"
        return 0
    fi
    local backend="${MDS_CONNECTIVITY_BACKEND:-none}"
    local reconcile_script="${REPO_DIR}/tools/reconcile_connectivity.sh"

    case "$backend" in
        smart-wifi-manager|smart_wifi_manager|smartwifi|wifi)
            ;;
        *)
            CONNECTIVITY_RECONCILE_STATUS="not_required"
            log_debug "$component" "Connectivity backend is '${backend}', nothing to reconcile"
            return 0
            ;;
    esac

    if [[ ! -x "${reconcile_script}" ]]; then
        CONNECTIVITY_RECONCILE_STATUS="missing_helper"
        log_warn "$component" "Connectivity reconcile helper is missing: ${reconcile_script}"
        return 0
    fi

    log_info "$component" "Reapplying connectivity backend configuration..."
    if run_privileged "${reconcile_script}" apply --quiet; then
        CONNECTIVITY_RECONCILE_STATUS="success"
        log_info "$component" "Connectivity backend reconciled"
    elif connectivity_runtime_currently_healthy "${reconcile_script}"; then
        CONNECTIVITY_RECONCILE_STATUS="success"
        log_warn "$component" "Connectivity reconcile returned a warning, but current runtime status matches the desired profile"
    else
        CONNECTIVITY_RECONCILE_STATUS="warning"
        log_warn "$component" "Connectivity reconcile did not complete cleanly"
    fi
}

status_value() {
    local status_text="$1"
    local key="$2"
    awk -F= -v target="${key}" '$1 == target {print substr($0, index($0, "=") + 1); exit}' <<< "${status_text}"
}

runtime_status_output() {
    local reconcile_script="$1"
    sudo "${reconcile_script}" status 2>/dev/null || "${reconcile_script}" status 2>/dev/null || true
}

managed_dashboard_report_matches() {
    local status_text="$1" requested running
    [[ "$(status_value "$status_text" skip_dashboard)" == "true" ]] && return 0
    requested="$(status_value "$status_text" ref)"
    running="$(status_value "$status_text" dashboard_version)"
    [[ -n "$requested" && -n "$running" ]] || return 1
    [[ ! "$requested" =~ ^v?[0-9]+\.[0-9]+\. || "${requested#v}" == "${running#v}" ]]
}

connectivity_runtime_currently_healthy() {
    local reconcile_script="$1"
    local status_text backend config_match service_status

    status_text="$(runtime_status_output "${reconcile_script}")"
    backend="$(status_value "${status_text}" "backend")"

    case "${backend}" in
        smart-wifi-manager)
            config_match="$(status_value "${status_text}" "config_hash_match")"
            service_status="$(status_value "${status_text}" "service_status")"
            managed_dashboard_report_matches "$status_text" &&
                [[ "${config_match}" == "true" && ( "${service_status}" == "active" || "${service_status}" == "enabled" ) ]]
            ;;
        none|manual)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

mavlink_runtime_currently_healthy() {
    local reconcile_script="$1"
    local status_text mode config_match runtime_present router_binary router_service dashboard_service skip_dashboard

    status_text="$(runtime_status_output "${reconcile_script}")"
    mode="$(status_value "${status_text}" "mode")"
    config_match="$(status_value "${status_text}" "config_hash_match")"
    runtime_present="$(status_value "${status_text}" "runtime_present")"
    router_binary="$(status_value "${status_text}" "router_binary")"
    router_service="$(status_value "${status_text}" "router_service")"
    dashboard_service="$(status_value "${status_text}" "dashboard_service")"
    skip_dashboard="$(status_value "${status_text}" "skip_dashboard")"

    case "${mode}" in
        fleet-merge|fleet-strict|managed)
            ;;
        *)
            return 1
            ;;
    esac
    [[ "${config_match}" == "true" ]] || return 1
    [[ "${runtime_present}" == "true" ]] || return 1
    [[ "${router_binary}" == "present" ]] || return 1
    [[ "${router_service}" == "active" || "${router_service}" == "enabled" ]] || return 1

    if [[ "${skip_dashboard}" == "true" ]]; then
        return 0
    fi

    [[ "${dashboard_service}" == "active" ]] && managed_dashboard_report_matches "$status_text"
}

check_mavlink_runtime_updates() {
    local component="MAVLINK-RUNTIME"
    if uses_installed_companion; then
        MAVLINK_RUNTIME_RECONCILE_STATUS="not_required"
        log_info "$component" "Installed MAVLink profile retained"
        return 0
    fi
    local management_mode="${MDS_MAVLINK_MANAGEMENT_MODE:-${MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE:-local}}"
    local reconcile_script="${REPO_DIR}/tools/reconcile_mavlink_runtime.sh"

    case "$management_mode" in
        fleet-merge|fleet-strict)
            ;;
        managed)
            management_mode="fleet-merge"
            ;;
        *)
            MAVLINK_RUNTIME_RECONCILE_STATUS="not_required"
            log_debug "$component" "MAVLink runtime ownership is '${management_mode}', nothing to reconcile"
            return 0
            ;;
    esac

    if [[ ! -x "${reconcile_script}" ]]; then
        MAVLINK_RUNTIME_RECONCILE_STATUS="missing_helper"
        log_warn "$component" "MAVLink runtime reconcile helper is missing: ${reconcile_script}"
        return 0
    fi

    log_info "$component" "Reapplying managed mavlink-anywhere runtime..."
    if run_privileged "${reconcile_script}" apply --quiet; then
        MAVLINK_RUNTIME_RECONCILE_STATUS="success"
        log_info "$component" "Managed mavlink-anywhere runtime reconciled"
    elif mavlink_runtime_currently_healthy "${reconcile_script}"; then
        MAVLINK_RUNTIME_RECONCILE_STATUS="success"
        log_warn "$component" "Managed mavlink-anywhere reconcile returned a warning, but current runtime status matches the desired profile"
    else
        MAVLINK_RUNTIME_RECONCILE_STATUS="warning"
        log_warn "$component" "Managed mavlink-anywhere reconcile did not complete cleanly"
    fi
}

ensure_mavsdk_runtime_artifact() {
    local component="MAVSDK-RUNTIME"
    local downloader="${REPO_DIR}/tools/download_mavsdk_server.sh"
    local version_args=()

    if [[ "${MDS_SKIP_MAVSDK_RUNTIME_REPAIR:-false}" == "true" ]]; then
        MAVSDK_RUNTIME_STATUS="skipped"
        log_info "$component" "Skipping mavsdk_server runtime repair because MDS_SKIP_MAVSDK_RUNTIME_REPAIR=true"
        return 0
    fi

    if [[ ! -f "$downloader" ]]; then
        MAVSDK_RUNTIME_STATUS="missing_downloader"
        log_warn "$component" "mavsdk_server is missing and downloader is unavailable at ${downloader}"
        return 1
    fi

    if [[ -n "${MDS_MAVSDK_VERSION:-}" ]]; then
        version_args=(--version "${MDS_MAVSDK_VERSION}")
    fi

    log_info "$component" "Verifying/provisioning the manifest-bound MAVSDK server"
    if MDS_INSTALL_DIR="${REPO_DIR}" bash "$downloader" "${version_args[@]}"; then
        chmod +x "${REPO_DIR}/mavsdk_server" 2>/dev/null || true
        if [[ -x "${REPO_DIR}/mavsdk_server" ]]; then
            MAVSDK_RUNTIME_STATUS="provisioned"
            log_info "$component" "Provisioned mavsdk_server runtime artifact"
            return 0
        fi
    fi

    MAVSDK_RUNTIME_STATUS="warning"
    log_warn "$component" "MAVSDK pair not activated; old artifact preserved. Stop grounded runtime and inspect provisioning evidence before retrying."
    return 1
}

# ----------------------------------
# Requirements Update Check (runs after git pull)
# ----------------------------------
check_requirements_update() {
    local component="PIP-UPDATE"
    local mds_dir="${RESOLVED_HOME}/.mds"
    local req_hash_file="${mds_dir}/requirements.sha256"

    # Ensure .mds directory exists
    mkdir -p "$mds_dir" 2>/dev/null || true

    if [[ ! -f "$REPO_DIR/requirements.txt" ]]; then
        REQUIREMENTS_UPDATE_STATUS="not_required"
        log_debug "$component" "No requirements.txt found, skipping"
        return 0
    fi

    local runtime_python=""
    if ! preflight_validate_mavsdk_sync_environment; then
        REQUIREMENTS_UPDATE_STATUS="maintenance_required"
        return 1
    fi
    if ! runtime_python=$(resolve_sdk_sync_python); then
        REQUIREMENTS_UPDATE_STATUS="bootstrap_pending"
        return 0
    fi

    local current_hash
    current_hash=$(sha256sum "$REPO_DIR/requirements.txt" 2>/dev/null | cut -d' ' -f1)

    if [[ -f "$req_hash_file" ]]; then
        local stored_hash
        stored_hash=$(cat "$req_hash_file" 2>/dev/null || true)

        if [[ "$current_hash" != "$stored_hash" ]]; then
            log_info "$component" "requirements.txt changed, updating venv..."
            set_led_status "SERVICES_UPDATING"

            if "$runtime_python" -m pip --version >/dev/null 2>&1; then
                if [[ -f "$REPO_DIR/tools/mavsdk_runtime.py" ]] && \
                    ! "$runtime_python" "$REPO_DIR/tools/mavsdk_runtime.py" python-platform; then
                    REQUIREMENTS_UPDATE_STATUS="warning"
                    return 1
                fi
                if "$runtime_python" -m pip install -r "$REPO_DIR/requirements.txt" --quiet 2>/dev/null && \
                    { [[ ! -f "$REPO_DIR/tools/mavsdk_runtime.py" ]] || \
                      "$runtime_python" "$REPO_DIR/tools/mavsdk_runtime.py" python-check; }; then
                    log_info "$component" "Python requirements updated successfully"
                    echo "$current_hash" > "$req_hash_file"
                    REQUIREMENTS_UPDATE_STATUS="updated"
                    mark_coordinator_restart_needed "python requirements updated"
                else
                    REQUIREMENTS_UPDATE_STATUS="warning"
                    log_warn "$component" "Failed to update Python requirements"
                    return 1
                fi
            else
                REQUIREMENTS_UPDATE_STATUS="warning"
                log_warn "$component" "pip is unavailable in the selected runtime Python: $runtime_python"
                return 1
            fi
        else
            REQUIREMENTS_UPDATE_STATUS="unchanged"
            log_debug "$component" "requirements.txt unchanged"
        fi
    else
        # First run - store current hash
        log_info "$component" "Storing initial requirements hash"
        echo "$current_hash" > "$req_hash_file"
        REQUIREMENTS_UPDATE_STATUS="initialized"
    fi
}

# ----------------------------------
# Lock Management for Concurrent Operations
# ----------------------------------
acquire_lock() {
    local timeout="${1:-60}"
    local count=0

    if command -v flock >/dev/null 2>&1; then
        mkdir -p "$(dirname "$LOCK_FILE")" 2>/dev/null || true
        exec 200>"$LOCK_FILE"
        if ! flock -w "$timeout" 200; then
            log_error_and_exit "LOCK" "Failed to acquire flock after ${timeout}s"
        fi
        printf '%s\n' "$$" 1>&200 || true
        GIT_SYNC_LOCK_MODE="flock"
        log_debug "LOCK" "Scoped flock acquired (PID $$)"
        return 0
    fi

    GIT_SYNC_LOCK_MODE="fallback"
    while ! (set -C; echo $$ > "$LOCK_FILE") 2>/dev/null; do
        if [[ -f "$LOCK_FILE" ]]; then
            local lock_pid=$(cat "$LOCK_FILE" 2>/dev/null || echo "unknown")
            if [[ "$lock_pid" == "$$" ]]; then
                log_debug "LOCK" "Lock already held by current process after self re-exec (PID $$)"
                return 0
            fi
            if ! kill -0 "$lock_pid" 2>/dev/null; then
                log_warn "LOCK" "Removing stale lock file (PID $lock_pid no longer exists)"
                rm -f "$LOCK_FILE"
                continue
            fi
        fi
        
        count=$((count + 1))
        if [[ $count -ge $timeout ]]; then
            log_error_and_exit "LOCK" "Failed to acquire lock after ${timeout}s"
        fi
        
        log_info "LOCK" "Waiting for lock... (attempt $count/$timeout)"
        sleep 1
    done
    
    log_debug "LOCK" "Lock acquired (PID $$)"
}

release_lock() {
    if [[ "${GIT_SYNC_LOCK_MODE}" == "flock" ]]; then
        flock -u 200 2>/dev/null || true
        exec 200>&- 2>/dev/null || true
        GIT_SYNC_LOCK_MODE="none"
        log_debug "LOCK" "Scoped flock released"
        return 0
    fi

    if [[ "${GIT_SYNC_LOCK_MODE}" == "fallback" && -f "$LOCK_FILE" ]]; then
        local lock_pid
        lock_pid=$(cat "$LOCK_FILE" 2>/dev/null || echo "")
        if [[ "$lock_pid" == "$$" ]]; then
            rm -f "$LOCK_FILE"
            log_debug "LOCK" "Fallback lock released"
        fi
        GIT_SYNC_LOCK_MODE="none"
    fi
}

git_https_auth_enabled() {
    [[ -n "${MDS_GIT_AUTH_TOKEN_FILE:-}" && -r "${MDS_GIT_AUTH_TOKEN_FILE}" ]]
}

git_ssh_auth_enabled() {
    [[ -n "${MDS_GIT_SSH_KEY_FILE:-}" && -r "${MDS_GIT_SSH_KEY_FILE}" ]]
}

git_ssh_command() {
    local runtime_home
    runtime_home="$(git_runtime_home)"
    printf 'ssh -i %q -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=%q/.ssh/known_hosts' \
        "${MDS_GIT_SSH_KEY_FILE}" \
        "${runtime_home}"
}

git_runtime_home() {
    printf '%s\n' "${HOME:-/root}"
}

configure_git_ssh_auth() {
    local repo_url="${1:-}"
    local runtime_home

    GIT_SSH_KEY_FILE="${MDS_GIT_SSH_KEY_FILE:-$GIT_SSH_KEY_FILE}"

    if [[ "$repo_url" != git@* ]]; then
        return 0
    fi

    if [[ -z "$GIT_SSH_KEY_FILE" ]]; then
        log_debug "GIT-SSH" "No MDS_GIT_SSH_KEY_FILE configured; relying on default SSH agent/config."
        return 0
    fi

    if [[ ! -r "$GIT_SSH_KEY_FILE" ]]; then
        log_error_and_exit "GIT-SSH" "Configured MDS_GIT_SSH_KEY_FILE is not readable: $GIT_SSH_KEY_FILE"
    fi

    runtime_home="$(git_runtime_home)"
    mkdir -p "${runtime_home}/.ssh"
    chmod 700 "${runtime_home}/.ssh" 2>/dev/null || true
    export MDS_GIT_SSH_KEY_FILE="$GIT_SSH_KEY_FILE"
    export GIT_SSH_COMMAND
    GIT_SSH_COMMAND="$(git_ssh_command)"
    log_info "GIT-SSH" "Using configured SSH key for private git access."
}

git_askpass_path() {
    local runtime_home
    runtime_home="$(git_runtime_home)"
    printf '%s\n' "${runtime_home}/.cache/mds-runtime/mds_git_sync_askpass.sh"
}

prepare_git_askpass() {
    local askpass_path
    local askpass_dir
    askpass_path="$(git_askpass_path)"
    askpass_dir="$(dirname "$askpass_path")"

    if [[ -x "$askpass_path" ]]; then
        return 0
    fi

    mkdir -p "$askpass_dir"
    chmod 700 "$(dirname "$askpass_dir")" "$askpass_dir" 2>/dev/null || true

    cat >"$askpass_path" <<'EOF'
#!/bin/sh
prompt="${1:-}"
if printf '%s' "$prompt" | grep -qi 'username'; then
    printf '%s\n' "${MDS_GIT_AUTH_USERNAME:-x-access-token}"
    exit 0
fi
if [ -n "${MDS_GIT_AUTH_TOKEN_FILE:-}" ] && [ -r "${MDS_GIT_AUTH_TOKEN_FILE}" ]; then
    tr -d '\r\n' < "${MDS_GIT_AUTH_TOKEN_FILE}"
    exit 0
fi
exit 1
EOF

    chmod 700 "$askpass_path"
}

run_git_command() {
    local repo_url="${1:-}"
    shift

    if [[ "$repo_url" == https://* ]] && git_https_auth_enabled; then
        prepare_git_askpass
        env \
            GIT_TERMINAL_PROMPT=0 \
            GIT_ASKPASS_REQUIRE=force \
            GIT_ASKPASS="$(git_askpass_path)" \
            MDS_GIT_AUTH_USERNAME="${MDS_GIT_AUTH_USERNAME:-$GIT_AUTH_USERNAME}" \
            MDS_GIT_AUTH_TOKEN_FILE="${MDS_GIT_AUTH_TOKEN_FILE:-}" \
            git -c credential.username="${MDS_GIT_AUTH_USERNAME:-$GIT_AUTH_USERNAME}" "$@"
    elif [[ "$repo_url" == git@* ]] && git_ssh_auth_enabled; then
        env GIT_SSH_COMMAND="$(git_ssh_command)" git "$@"
    else
        git "$@"
    fi
}

# ----------------------------------
# Cleanup and Signal Handling
# ----------------------------------
cleanup_on_exit() {
    local exit_code=$?
    release_lock
    
    if [[ $exit_code -ne 0 ]]; then
        log_error "CLEANUP" "Script exiting with code $exit_code"
    fi
    
    return $exit_code
}

# Set up signal handlers
trap cleanup_on_exit EXIT
trap 'log_warn "SIGNAL" "Received interrupt signal"; exit 130' INT TERM

# ----------------------------------
# Enhanced Retry Function with Exponential Backoff
# ----------------------------------
retry_with_backoff() {
    local retries="$1"
    local component="$2"
    shift 2
    local count=0
    local delay="$INITIAL_DELAY"
    
    until "$@"; do
        local exit_code=$?
        count=$((count + 1))
        
        if [[ $count -lt $retries ]]; then
            log_warn "$component" "Command failed with exit code $exit_code (attempt $count/$retries). Retrying in ${delay}s..."
            sleep "$delay"
            
            # Exponential backoff with jitter
            delay=$((delay * 2))
            if [[ $delay -gt $MAX_DELAY ]]; then
                delay=$MAX_DELAY
            fi
            
            # Add jitter to prevent thundering herd in swarm operations
            if [[ "$ENABLE_JITTER" == "true" ]]; then
                # Use /dev/urandom for better randomness across 1000s of drones
                local jitter=$(( $(od -An -N2 -tu2 /dev/urandom 2>/dev/null || echo $RANDOM) % MAX_JITTER_SECONDS ))
                delay=$((delay + jitter))
            fi
        else
            log_error "$component" "Command failed after $count attempts"
            return $exit_code
        fi
    done
    
    if [[ $count -gt 1 ]]; then
        log_info "$component" "Command succeeded after $count attempts"
    fi
    return 0
}

# ----------------------------------
# Network Connectivity Check with Swarm Awareness
# ----------------------------------
probe_network_endpoint() {
    local endpoint="$1"
    local port="${2:-443}"

    if command -v ping >/dev/null 2>&1; then
        if ping -c 1 -W "$NETWORK_TIMEOUT" "$endpoint" >/dev/null 2>&1; then
            return 0
        fi
    fi

    if command -v timeout >/dev/null 2>&1 && command -v bash >/dev/null 2>&1; then
        if timeout "$NETWORK_TIMEOUT" bash -lc "</dev/tcp/${endpoint}/${port}" >/dev/null 2>&1; then
            return 0
        fi
    fi

    return 1
}

check_network_connectivity() {
    local component="NETWORK"
    log_info "$component" "Checking network connectivity..."
    
    # Add jitter for swarm operations to prevent simultaneous network tests
    if [[ "$SWARM_OPERATION" == "true" && "$ENABLE_JITTER" == "true" ]]; then
        # Use /dev/urandom for better randomness across 1000s of drones
        local jitter=$(( $(od -An -N2 -tu2 /dev/urandom 2>/dev/null || echo $RANDOM) % MAX_JITTER_SECONDS ))
        log_debug "$component" "Adding ${jitter}s jitter for swarm operation"
        sleep "$jitter"
    fi
    
    # Test multiple endpoints for redundancy. This is advisory only; the
    # subsequent git fetch is the authoritative connectivity test.
    local endpoints=("github.com:443" "github.com:22" "8.8.8.8:443" "1.1.1.1:443")
    local success=false
    
    for endpoint_spec in "${endpoints[@]}"; do
        local endpoint="${endpoint_spec%%:*}"
        local port="${endpoint_spec##*:}"
        if probe_network_endpoint "$endpoint" "$port"; then
            log_info "$component" "Network connectivity confirmed via ${endpoint}:${port}"
            success=true
            break
        fi
    done
    
    if [[ "$success" != "true" ]]; then
        log_warn "$component" "Connectivity probe failed (${endpoints[*]}). Proceeding to git fetch for definitive verification."
    fi
}

# ----------------------------------
# Git Repository Operations
# ----------------------------------
cleanup_git_locks() {
    local component="GIT-LOCK"
    local repo_dir="$1"
    local lock_files=(".git/index.lock" ".git/refs/heads/*.lock" ".git/packed-refs.lock")
    local found_lock=false
    
    for pattern in "${lock_files[@]}"; do
        # Note: glob expansion needs unquoted pattern but quoted base path
        for lock_file in "$repo_dir"/$pattern; do
            if [[ -f "$lock_file" ]]; then
                found_lock=true
                local age_seconds="unknown"
                local now_ts
                local lock_ts
                now_ts=$(date +%s)
                lock_ts=$(stat -c %Y "$lock_file" 2>/dev/null || echo "")
                if [[ -n "$lock_ts" ]]; then
                    age_seconds=$((now_ts - lock_ts))
                fi

                if pgrep -f "git" >/dev/null 2>&1; then
                    log_warn "$component" "Git lock present while git process exists; not removing: $lock_file"
                    continue
                fi

                if [[ "$age_seconds" != "unknown" && "$age_seconds" -ge "$GIT_STALE_LOCK_MAX_AGE_SECONDS" ]]; then
                    log_warn "$component" "Stale git lock detected (${age_seconds}s), leaving in place for safe reclone recovery: $lock_file"
                else
                    log_warn "$component" "Git lock detected, leaving in place to avoid deleting an active writer lock: $lock_file"
                fi
            fi
        done
    done

    GIT_LOCKS_PRESENT="$found_lock"
    return 0
}

check_git_integrity() {
    local component="GIT-INTEGRITY"
    log_info "$component" "Performing repository integrity check..."
    
    local fsck_output
    if ! fsck_output=$(timeout 60 git fsck --full 2>&1); then
        log_error "$component" "Git fsck command failed or timed out"
        return 1
    fi
    
    # Filter out benign warnings
    local filtered_output
    filtered_output=$(echo "$fsck_output" | grep -v -E "(dangling commit|dangling blob|dangling tree)" || true)
    
    if [[ -n "$filtered_output" ]]; then
        log_warn "$component" "Repository integrity issues detected:"
        echo "$filtered_output" | while read -r line; do
            log_warn "$component" "  $line"
        done
        return 1
    fi
    
    log_info "$component" "Repository integrity check passed"
    return 0
}

repair_git_repository() {
    local component="GIT-REPAIR"
    log_warn "$component" "Attempting repository repair..."
    set_led_status "ERROR_RECOVERABLE"
    
    # First, try to fix common issues
    if git stash clear 2>/dev/null; then
        log_info "$component" "Cleared git stash"
    fi
    
    if [[ -f ".git/logs/refs/stash" ]]; then
        rm -f ".git/logs/refs/stash"
        log_info "$component" "Removed corrupted stash reflog"
    fi
    
    # Run git-repair if available. Do not run git-gc as a normal field repair:
    # killed or interrupted gc is one of the common sources of object-store damage.
    if command -v git-repair >/dev/null; then
        log_info "$component" "Running git-repair (timeout: ${REPAIR_TIMEOUT}s)..."
        if timeout "$REPAIR_TIMEOUT" git-repair >> "$LOG_FILE" 2>&1; then
            log_info "$component" "Git repair completed successfully"
            
            # Clean up repair artifacts
            [[ -f ".git/gc.log" ]] && rm -f ".git/gc.log"
            
            return 0
        else
            log_error "$component" "Git repair failed or timed out"
        fi
    else
        log_warn "$component" "git-repair not available; clean reclone recovery will be attempted"
    fi
    
    return 1
}

preserve_runtime_artifacts_from_backup() {
    local component="GIT-RECOVERY"
    local backup_dir="$1"
    local target_dir="$2"
    local artifact
    for artifact in "${GIT_SYNC_RUNTIME_ARTIFACTS[@]}"; do
        if [[ -e "${backup_dir}/${artifact}" && ! -e "${target_dir}/${artifact}" ]]; then
            cp -a "${backup_dir}/${artifact}" "${target_dir}/${artifact}" 2>/dev/null || {
                log_warn "$component" "Failed to preserve runtime artifact: ${artifact}"
                continue
            }
            log_info "$component" "Preserved runtime artifact: ${artifact}"
        fi
    done
}

clean_reclone_repository() {
    local component="GIT-RECOVERY"
    local git_url="$1"
    local timestamp
    local parent_dir
    local repo_basename
    local backup_dir
    local clone_tmp

    timestamp=$(date -u '+%Y%m%dT%H%M%SZ')
    parent_dir="$(dirname "$REPO_DIR")"
    repo_basename="$(basename "$REPO_DIR")"
    backup_dir="${GIT_SYNC_RECOVERY_BACKUP_DIR}/${repo_basename}.${timestamp}"
    clone_tmp="${parent_dir}/${repo_basename}.reclone.${timestamp}.$$"

    log_warn "$component" "Attempting clean reclone recovery for ${REPO_DIR}"
    mkdir -p "$GIT_SYNC_RECOVERY_BACKUP_DIR"
    cd "$parent_dir" || return 1

    if [[ -e "$REPO_DIR" ]]; then
        if ! mv "$REPO_DIR" "$backup_dir"; then
            log_error "$component" "Failed to move corrupted repository to backup: $backup_dir"
            return 1
        fi
        GIT_SYNC_RECOVERY_BACKUP_PATH="$backup_dir"
    fi

    if ! run_git_command "$git_url" clone --branch "$BRANCH_NAME" --single-branch "$git_url" "$clone_tmp"; then
        log_error "$component" "Clean clone failed; restoring previous repository from backup"
        rm -rf "$clone_tmp" 2>/dev/null || true
        if [[ -d "$backup_dir" && ! -e "$REPO_DIR" ]]; then
            mv "$backup_dir" "$REPO_DIR" 2>/dev/null || true
        fi
        GIT_SYNC_RECOVERY_ACTION="reclone_failed_restored_backup"
        return 1
    fi

    if ! git -C "$clone_tmp" rev-parse --verify HEAD >/dev/null 2>&1; then
        log_error "$component" "Fresh clone failed HEAD verification; restoring backup"
        rm -rf "$clone_tmp" 2>/dev/null || true
        if [[ -d "$backup_dir" && ! -e "$REPO_DIR" ]]; then
            mv "$backup_dir" "$REPO_DIR" 2>/dev/null || true
        fi
        GIT_SYNC_RECOVERY_ACTION="reclone_failed_restored_backup"
        return 1
    fi

    if [[ -d "$backup_dir" ]]; then
        preserve_runtime_artifacts_from_backup "$backup_dir" "$clone_tmp"
    fi

    if ! mv "$clone_tmp" "$REPO_DIR"; then
        log_error "$component" "Failed to move fresh clone into place; restoring backup"
        rm -rf "$clone_tmp" 2>/dev/null || true
        if [[ -d "$backup_dir" && ! -e "$REPO_DIR" ]]; then
            mv "$backup_dir" "$REPO_DIR" 2>/dev/null || true
        fi
        GIT_SYNC_RECOVERY_ACTION="reclone_failed_restored_backup"
        return 1
    fi
    cd "$REPO_DIR" || return 1
    GIT_SYNC_RECOVERY_ACTION="clean_reclone"
    persist_git_sync_state "recovered" "Repository corruption recovered by clean reclone"
    log_info "$component" "Clean reclone recovery completed; backup retained at ${backup_dir}"
    return 0
}

handle_repository_corruption() {
    local component="GIT-CORRUPTION"
    
    if repair_git_repository; then
        log_info "$component" "Repository repair successful"
        return 0
    fi
    
    # Apply recovery strategy
    case "$RECOVERY_STRATEGY" in
        "aggressive")
            # WARNING: Aggressive strategy removed for fleet safety
            # Rebooting 1000s of drones due to git issues could be catastrophic
            # Instead, we log the error and continue with cached code
            log_error "$component" "Repository corruption could not be repaired in place"
            log_warn "$component" "Aggressive reboot disabled for fleet safety; clean reclone recovery is required"
            set_led_status "ERROR_RECOVERABLE"
            return 1
            ;;
        "graceful")
            log_error "$component" "Repository corruption could not be repaired in place"
            log_warn "$component" "Clean reclone recovery should be attempted before continuing with cached code"
            return 1
            ;;
        *)
            log_error_and_exit "$component" "Unknown recovery strategy: $RECOVERY_STRATEGY"
            ;;
    esac
}

# ----------------------------------
# FIXED: Git URL Determination (No variable corruption)
# ----------------------------------
determine_git_url() {
    local repo_url="$1"
    local git_url=""
    
    # FIXED: Capture output properly without mixing with logs
    if [[ "$repo_url" == git@* ]]; then
        # Try SSH first - capture result in variable without logging interference
        if run_git_command "$repo_url" ls-remote "$repo_url" -q >/dev/null 2>&1; then
            log_info "GIT-URL" "SSH connection successful"
            git_url="$repo_url"
        elif git_ssh_auth_enabled || [[ "$repo_url" != git@github.com:* ]]; then
            # A boot-time DNS/router interruption is not evidence that a
            # private SSH repository became anonymously readable over HTTPS.
            # Keep its configured transport for the bounded fetch retries.
            log_warn "GIT-URL" "SSH probe unavailable; retaining configured SSH transport for retries"
            git_url="$repo_url"
        else
            log_warn "GIT-URL" "SSH connection failed, falling back to HTTPS"
            git_url="https://github.com/${repo_url#git@github.com:}"
            git_url="${git_url%.git}.git"
        fi
    elif [[ "$repo_url" == https://* ]]; then
        if git_https_auth_enabled; then
            log_info "GIT-URL" "Using authenticated HTTPS connection"
            git_url="$repo_url"
        else
            log_info "GIT-URL" "Using HTTPS connection"
            git_url="$repo_url"
        fi
    else
        log_error_and_exit "GIT-URL" "Invalid repository URL format: $repo_url"
    fi
    
    # FIXED: Return the URL cleanly without any logging interference
    echo "$git_url"
}

# ----------------------------------
# Git Operations with Enhanced Error Handling
# ----------------------------------
perform_git_fetch() {
    local component="GIT-FETCH"
    local git_url="$1"
    local fetch_args=(fetch --all --prune)
    if [[ -n "${TARGET_COMMIT:-}" ]]; then
        fetch_args=(fetch --no-tags origin "+$SOURCE_REF:refs/remotes/origin/${SOURCE_REF#refs/heads/}")
    fi
    
    log_info "$component" "Fetching updates from $git_url..."
    
    # Set git configuration for better network handling
    run_git_command "$git_url" config http.timeout "$FETCH_TIMEOUT"
    run_git_command "$git_url" config http.lowSpeedLimit 1000
    run_git_command "$git_url" config http.lowSpeedTime 30
    
    if [[ "$git_url" == https://* ]] && git_https_auth_enabled; then
        prepare_git_askpass
        if retry_with_backoff \
            "$MAX_RETRIES" \
            "$component" \
            env \
                GIT_TERMINAL_PROMPT=0 \
                GIT_ASKPASS_REQUIRE=force \
                GIT_ASKPASS="$(git_askpass_path)" \
                MDS_GIT_AUTH_USERNAME="${MDS_GIT_AUTH_USERNAME:-$GIT_AUTH_USERNAME}" \
                MDS_GIT_AUTH_TOKEN_FILE="${MDS_GIT_AUTH_TOKEN_FILE:-}" \
                timeout "$FETCH_TIMEOUT" \
                git -c credential.username="${MDS_GIT_AUTH_USERNAME:-$GIT_AUTH_USERNAME}" "${fetch_args[@]}"; then
            log_info "$component" "Fetch completed successfully"
            return 0
        fi
    elif retry_with_backoff "$MAX_RETRIES" "$component" timeout "$FETCH_TIMEOUT" git "${fetch_args[@]}"; then
        log_info "$component" "Fetch completed successfully"
        return 0
    fi

    log_error "$component" "Fetch failed after retries"
    # A branch-tip recovery checkout could replace the running installation with an unapproved revision.
    if [[ -n "${TARGET_COMMIT:-}" ]]; then
        return 1
    fi

    # Check for repository corruption
    if ! check_git_integrity; then
        log_warn "$component" "Repository corruption detected during fetch failure"
        if handle_repository_corruption; then
            return 0
        fi
        clean_reclone_repository "$git_url"
        return $?
    fi

    if [[ "$GIT_LOCKS_PRESENT" == "true" ]]; then
        log_warn "$component" "Fetch failed while git lock files are present; attempting clean reclone recovery"
        clean_reclone_repository "$git_url"
        return $?
    fi

    return 1
}

check_approved_repository() {
    python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from src.software_source import repository_identity
identity = repository_identity(sys.stdin.read().removesuffix("\n"))
sys.exit(0 if identity is not None and identity == sys.argv[2] else 1)
' "$MDS_REPO_ROOT" "$2" <<<"$1"
}

checkout_approved_commit() {
    local ref="refs/remotes/origin/${SOURCE_REF#refs/heads/}"
    local python stash stash_status artifact
    local -a protected_paths=("$GCS_ENV_FILE" "$LOCAL_ENV_FILE" "$USER_ENV_FILE")
    if ! git merge-base --is-ancestor "$TARGET_COMMIT" "$ref"; then
        log_error "GIT-EXACT" "Approved commit is outside the fetched source branch."
        return 1
    fi
    for artifact in "${GIT_SYNC_RUNTIME_ARTIFACTS[@]}"; do
        protected_paths+=("$REPO_DIR/$artifact")
    done
    python=$(resolve_sdk_sync_python) || return 1
    report_git_sync_phase "stash" "Checking and preserving local software changes" "running"
    stash_status=0
    stash=$("$python" -c '
import sys
sys.path.insert(0, sys.argv[1])
from src.companion_software import preserve_update_changes
try:
    status, saved = preserve_update_changes(sys.argv[2], sys.argv[3], sys.argv[5:], float(sys.argv[4]))
except (OSError, ValueError) as exc:
    raise SystemExit(str(exc))
print(saved)
raise SystemExit(status)
' "$MDS_REPO_ROOT" "$REPO_DIR" "$TARGET_COMMIT" "$REPAIR_TIMEOUT" "${protected_paths[@]}") || stash_status=$?
    if [[ -n "$stash" ]]; then
        GIT_SYNC_RECOVERY_ACTION="stashed_local_changes"
        GIT_SYNC_RECOVERY_BACKUP_PATH="git-stash:$stash"
        report_git_sync_phase "stash" "Local changes saved" "running"
    fi
    [[ "$stash_status" == 0 ]] || return 1
    report_git_sync_phase "checkout" "Applying approved software" "running"
    git checkout --no-overwrite-ignore -B "$BRANCH_NAME" "$TARGET_COMMIT" &&
        [[ "$(git rev-parse --verify HEAD)" == "$TARGET_COMMIT" ]]
}

# ----------------------------------
# Argument Parsing
# ----------------------------------
parse_arguments() {
    local branch_name=""
    local repo_url=""
    local repo_dir=""
    
    local parsed_options
    TARGET_COMMIT=""
    if ! parsed_options=$(getopt -n "$0" -o b:hvd --long branch:,commit:,source-ref:,expected-repository:,station-approved,sitl,real,repo-url:,repo-dir:,help,version,debug -- "$@"); then
        echo "Error parsing options." >&2
        exit 1
    fi
    
    eval set -- "$parsed_options"
    while true; do
        case "$1" in
            -b|--branch)
                branch_name="$2"
                shift 2
                ;;
            --commit)
                TARGET_COMMIT="$2"
                if [[ ! "$TARGET_COMMIT" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
                    echo "An exact update requires a full Git commit." >&2
                    exit 1
                fi
                shift 2
                ;;
            --station-approved)
                STATION_APPROVED=true
                shift
                ;;
            --source-ref)
                SOURCE_REF="$2"
                shift 2
                ;;
            --expected-repository)
                EXPECTED_REPOSITORY="$2"
                shift 2
                ;;
            --sitl)
                branch_name="$SITL_BRANCH"
                shift
                ;;
            --real)
                branch_name="$REAL_BRANCH"
                shift
                ;;
            --repo-url)
                repo_url="$2"
                shift 2
                ;;
            --repo-dir)
                repo_dir="$2"
                shift 2
                ;;
            -d|--debug)
                DEBUG=1
                shift
                ;;
            -v|--version)
                echo "Git Sync Script version $SCRIPT_VERSION"
                exit 0
                ;;
            -h|--help)
                show_help
                exit 0
                ;;
            --)
                shift
                break
                ;;
            *)
                echo "Unknown option: $1" >&2
                exit 1
                ;;
        esac
    done
    
    # Set values with precedence: CLI args > canonical env vars > defaults
    BRANCH_NAME="${branch_name:-${MDS_BRANCH:-$DEFAULT_BRANCH}}"
    if [[ "${STATION_APPROVED:-false}" == "true" && -n "$branch_name$repo_url$TARGET_COMMIT$SOURCE_REF$EXPECTED_REPOSITORY" ]]; then
        echo "Station startup approval cannot be combined with a source override." >&2
        exit 1
    fi
    if [[ -n "$TARGET_COMMIT" ]]; then
        SOURCE_REF="${SOURCE_REF:-refs/heads/$BRANCH_NAME}"
        if [[ "$BRANCH_NAME" == -* || "$SOURCE_REF" != refs/heads/* ]] ||
            ! git check-ref-format "refs/heads/$BRANCH_NAME" || ! git check-ref-format "$SOURCE_REF"; then
            echo "An exact update requires valid local and source branches." >&2
            exit 1
        fi
    elif [[ -n "$SOURCE_REF" || -n "$EXPECTED_REPOSITORY" ]]; then
        echo "Source ref and repository checks require an exact commit." >&2
        exit 1
    fi
    REPO_URL="${repo_url:-${MDS_REPO_URL:-$DEFAULT_SSH_GIT_URL}}"
    REPO_DIR="${repo_dir:-$REPO_DIR}"
    
    export BRANCH_NAME REPO_URL REPO_DIR
}

show_help() {
    cat << EOF
Git Sync Script for Drone Swarm - Version $SCRIPT_VERSION

Usage: $0 [OPTIONS]

OPTIONS:
    -b, --branch BRANCH     Use specific branch
    --commit COMMIT         Apply a full commit from the installed origin and selected branch
    --source-ref REF        Use a specific origin refs/heads ref for an exact update
    --expected-repository  Verify the installed origin identity for an exact update
    --station-approved     Read the confirmed station target for managed startup
    --sitl                  Use SITL branch ($SITL_BRANCH)
    --real                  Use production branch ($REAL_BRANCH)
    --repo-url URL          Override repository URL
    --repo-dir DIR          Override repository directory
    -d, --debug             Enable debug logging
    -v, --version           Show version information
    -h, --help              Show this help message

ENVIRONMENT VARIABLES:
    MDS_REPO_URL           Repository URL override (preferred single source of truth)
    MDS_BRANCH             Branch override (preferred single source of truth)
    MDS_GCS_ENV_FILE       Alternate /etc/mds/gcs.env path for testing
    MDS_LOCAL_ENV_FILE     Alternate /etc/mds/local.env path for testing
    MDS_USER_ENV_FILE      Alternate user env path for testing
    DEFAULT_SSH_GIT_URL    Legacy repository URL fallback
    RECOVERY_STRATEGY       'graceful' or 'aggressive' (default: graceful)
    ENABLE_JITTER          Add random delays for swarm operations (default: true)
    MAX_RETRIES            Maximum retry attempts (default: 10)
    DRONE_ID               Unique drone identifier (default: hostname)
    
EXAMPLES:
    $0                      # Use default branch
    $0 --sitl               # Use SITL branch
    $0 --branch develop     # Use specific branch
    $0 --debug              # Enable debug output

EOF
}

# ----------------------------------
# Main Execution Function
# ----------------------------------
main() {
    local start_time=$(date +%s)
    local previous_head="${MDS_GIT_SYNC_PREVIOUS_HEAD:-}"
    local TARGET_COMMIT=""
    local SOURCE_REF=""
    local EXPECTED_REPOSITORY=""
    local STATION_APPROVED=false
    
    # Initialize logging
    mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
    touch "$LOG_FILE" 2>/dev/null || true
    
    log_info "INIT" "=========================================="
    log_info "INIT" "Git Sync Script Starting (v$SCRIPT_VERSION)"
    log_info "INIT" "Hostname: $(hostname)"
    log_info "INIT" "User: $(whoami)"
    log_info "INIT" "PID: $$"
    log_info "INIT" "=========================================="

    load_runtime_env_files
    refresh_derived_runtime_paths
    mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
    touch "$LOG_FILE" 2>/dev/null || true
    
    # Parse arguments
    parse_arguments "$@"
    
    log_info "CONFIG" "Branch: $BRANCH_NAME"
    log_info "CONFIG" "Repository: $REPO_URL"
    log_info "CONFIG" "Directory: $REPO_DIR"
    log_info "CONFIG" "Recovery Strategy: $RECOVERY_STRATEGY"
    log_info "CONFIG" "Environment: $ENVIRONMENT"
    if [[ -z "$TARGET_COMMIT" && "$STATION_APPROVED" != true ]]; then
        configure_git_ssh_auth "$REPO_URL"
    fi
    report_git_sync_phase "starting" "Git sync service started for ${BRANCH_NAME}" "running"
    
    # Acquire exclusive lock
    acquire_lock 60
    report_git_sync_phase "locked" "Git sync lock acquired" "running"

    if [[ "$STATION_APPROVED" == true ]]; then
        if [[ "${MDS_MODE:-}" != sitl && "${MDS_SKIP_SYSTEMD_RECONCILE:-false}" != true ]]; then
            repair_sync_unit_owner
        fi
        local python target
        local -a approval
        report_git_sync_phase "station_approval" "Reading station software version" "running"
        if ! python=$(resolve_sdk_sync_python) ||
            ! target=$(cd "$REPO_DIR" && timeout 10 "$python" -m src.companion_software); then
            report_git_sync_phase "station_pending" "Station version unavailable; keeping installed software" "warning"
            return 0
        fi
        mapfile -t approval <<<"$target"
        if [[ "${approval[0]}" == manual ]]; then
            report_git_sync_phase "manual" "Automatic software updates disabled" "skipped"
            return 0
        fi
        if [[ "${#approval[@]}" != 5 || "${approval[0]}" != approved ]]; then
            report_git_sync_phase "station_pending" "Station version unconfirmed; keeping installed software" "warning"
            return 0
        fi
        BRANCH_NAME="${approval[1]}"
        TARGET_COMMIT="${approval[2]}"
        SOURCE_REF="${approval[3]}"
        EXPECTED_REPOSITORY="${approval[4]}"
        # The next updater invocation keeps this approval even if the station advances.
        ORIGINAL_ARGV=(--branch "$BRANCH_NAME" --commit "$TARGET_COMMIT"
            --source-ref "$SOURCE_REF" --expected-repository "$EXPECTED_REPOSITORY" --repo-dir "$REPO_DIR")
    fi
    
    # Set initial status - GIT_SYNCING (cyan)
    set_led_status "GIT_SYNCING"
    
    # Validate repository directory
    report_git_sync_phase "validation" "Validating local repository" "running"
    if [[ ! -d "$REPO_DIR" ]]; then
        log_error_and_exit "VALIDATION" "Repository directory does not exist: $REPO_DIR"
    fi
    
    if ! git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        log_error_and_exit "VALIDATION" "Not a git repository: $REPO_DIR"
    fi
    
    cd "$REPO_DIR" || log_error_and_exit "VALIDATION" "Failed to cd into $REPO_DIR"
    if [[ -z "$previous_head" ]]; then
        previous_head=$(git rev-parse HEAD 2>/dev/null || echo "")
    fi
    
    # Clean up any stale git locks
    cleanup_git_locks "$REPO_DIR"
    
    # Check network connectivity
    report_git_sync_phase "network" "Checking network before git fetch" "running"
    check_network_connectivity
    
    # FIXED: Determine optimal git URL without variable corruption
    local git_url
    report_git_sync_phase "git_url" "Resolving repository access" "running"
    local current_remote_url
    current_remote_url=$(git remote get-url origin 2>/dev/null || echo "")
    if [[ -n "$TARGET_COMMIT" ]]; then
        [[ -n "$current_remote_url" ]] || log_error_and_exit "GIT-EXACT" "The installed origin is unavailable."
        if [[ -n "$EXPECTED_REPOSITORY" ]]; then
            check_approved_repository "$current_remote_url" "$EXPECTED_REPOSITORY" ||
                log_error_and_exit "GIT-EXACT" "The installed origin does not match the approved station repository."
        fi
        git_url="$current_remote_url"
        configure_git_ssh_auth "$git_url"
    else
        git_url=$(determine_git_url "$REPO_URL")
        if [[ "$current_remote_url" != "$git_url" ]]; then
            log_info "GIT-REMOTE" "Updating remote URL from '$current_remote_url' to '$git_url'"
            run_git_command "$git_url" remote set-url origin "$git_url" || log_error_and_exit "GIT-REMOTE" "Failed to set remote URL"
        fi
    fi
    
    # Stash local changes
    if [[ -z "$TARGET_COMMIT" ]] && git status --porcelain | grep -q .; then
        report_git_sync_phase "stash" "Stashing local repository changes before sync" "running"
        log_info "GIT-STASH" "Stashing local changes..."
        git stash push --include-untracked -m "Auto-stash before sync at $(date)" || \
            log_error_and_exit "GIT-STASH" "Failed to stash local changes"
    fi
    
    # Perform git fetch with retry logic
    report_git_sync_phase "fetch" "Fetching repository updates" "running"
    if ! perform_git_fetch "$git_url"; then
        if [[ -n "$TARGET_COMMIT" ]]; then
            log_error_and_exit "GIT-EXACT" "Could not fetch the approved commit. Existing checkout retained."
        elif [[ "$RECOVERY_STRATEGY" == "graceful" ]]; then
            log_warn "GIT-FETCH" "Fetch failed, continuing with existing repository state"
            set_led_status "GIT_FAILED_CONTINUING"  # Yellow - indicates cached code being used
            report_git_sync_phase "fetch_failed_cached" "Fetch failed; continuing with cached repository state" "warning"
            persist_git_sync_state "warning" "Fetch failed, continuing with cached repository state"
            echo "GIT_SYNC_RESULT={\"success\":false,\"branch\":\"$BRANCH_NAME\",\"error\":\"fetch_failed_graceful\",\"message\":\"Fetch failed, using cached code\"}"
            exit 0
        else
            log_error_and_exit "GIT-FETCH" "Git fetch failed and recovery strategy is aggressive"
        fi
    fi
    
    # Clean up any locks that might have been created during fetch
    cleanup_git_locks "$REPO_DIR"
    
    if [[ -n "$TARGET_COMMIT" ]]; then
        report_git_sync_phase "checkout" "Applying approved revision $TARGET_COMMIT" "running"
        checkout_approved_commit || log_error_and_exit "GIT-EXACT" "Could not apply the approved revision."
    else
        # Switch to target branch
        local current_branch
        local detached_target=false
        current_branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
        if [[ "$current_branch" != "$BRANCH_NAME" ]]; then
            report_git_sync_phase "checkout" "Switching repository to ${BRANCH_NAME}" "running"
            log_info "GIT-BRANCH" "Switching from '$current_branch' to '$BRANCH_NAME'"
            if ! git checkout "$BRANCH_NAME"; then
                log_warn "GIT-BRANCH" "Local branch checkout failed; attempting detached origin/$BRANCH_NAME checkout (worktree-safe)"
                if git checkout --detach "origin/$BRANCH_NAME"; then
                    detached_target=true
                else
                    log_error_and_exit "GIT-BRANCH" "Failed to checkout branch '$BRANCH_NAME'"
                fi
            fi
        fi

        # Reset to match origin
        report_git_sync_phase "reset" "Resetting runtime repository to origin/${BRANCH_NAME}" "running"
        log_info "GIT-RESET" "Resetting $BRANCH_NAME to origin/$BRANCH_NAME"
        if ! retry_with_backoff "$MAX_RETRIES" "GIT-RESET" git reset --hard "origin/$BRANCH_NAME"; then
            log_error_and_exit "GIT-RESET" "Failed to reset branch $BRANCH_NAME"
        fi

        # No final `git pull` is needed here.
        # The runtime already fetched origin/$BRANCH_NAME and hard-reset to that exact tip.
        # Skipping pull avoids false failures on custom branches without a configured upstream.
        log_info "GIT-PULL" "Skipping final git pull; fetch + reset already pinned runtime to origin/$BRANCH_NAME"
    fi

    # Post-sync checks: service files and requirements
    local current_head
    current_head=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo "")
    check_runtime_process_updates "$previous_head" "$current_head"
    check_repo_update_restart_policy "$previous_head" "$current_head"
    report_git_sync_phase "validate" "Validating pulled runtime changes" "running"
    if ! preflight_validate_post_sync_runtime_changes "$previous_head" "$current_head"; then
        set_led_status "GIT_FAILED_CONTINUING"
        if rollback_repository_to_previous_head "$previous_head" "POST-SYNC-ROLLBACK"; then
            exit_with_failure_result "POST-SYNC-VALIDATION" "Pulled runtime changes failed validation and were rolled back to the previous commit" 1 "GIT_FAILED_CONTINUING"
        fi
        log_error_and_exit "POST-SYNC-VALIDATION" "Pulled runtime changes failed validation and rollback did not succeed"
    fi
    # Admit the complete SDK source/environment contract before changing any
    # updater process, server binary, requirements, units or connectivity sidecars.
    if ! source "${REPO_DIR}/tools/git_sync_mds/sdk_runtime_guard.sh" ||
       ! preflight_validate_mavsdk_sync_environment; then
        if rollback_repository_to_previous_head "$previous_head" "SDK-MAINTENANCE"; then
            exit_with_failure_result "SDK-MAINTENANCE" "SDK migration requires a staged compatible environment; source rolled back and existing runtime preserved" 1 "GIT_FAILED_CONTINUING"
        fi
        log_error_and_exit "SDK-MAINTENANCE" "SDK admission failed and source rollback did not succeed"
    fi
    maybe_reexec_updated_sync_script "$previous_head" "$current_head"
    report_git_sync_phase "service_reconcile" "Reconciling systemd service templates" "running"
    if ! check_service_updates; then
        exit_with_failure_result "SERVICE-UPDATE" "Post-sync systemd unit reconcile failed and requires manual recovery" 1 "GIT_FAILED_CONTINUING"
    fi
    report_git_sync_phase "runtime_reconcile" "Reconciling MAVSDK, connectivity, MAVLink, and Python runtime" "running"
    if ! ensure_mavsdk_runtime_artifact; then
        exit_with_failure_result "MAVSDK-RUNTIME" "SDK pair activation refused; Python requirements were not changed" 1 "GIT_FAILED_CONTINUING"
    fi
    check_connectivity_updates
    check_mavlink_runtime_updates
    if ! check_requirements_update; then
        exit_with_failure_result "MAVSDK-RUNTIME" "SDK client activation refused; stop grounded runtime and inspect evidence" 1 "GIT_FAILED_CONTINUING"
    fi
    report_git_sync_phase "restart" "Applying post-sync service actions" "running"
    apply_post_sync_service_actions
    set_led_status "GIT_SUCCESS"

    # Get commit information for logging
    local commit_hash
    local commit_message
    commit_hash=$(git rev-parse --short HEAD)
    commit_message=$(git log -1 --pretty=format:"%s" 2>/dev/null || echo "unknown")
    
    # Calculate execution time
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    
    # Final cleanup
    cleanup_git_locks "$REPO_DIR"
    
    log_info "SUCCESS" "=========================================="
    log_info "SUCCESS" "Git synchronization completed successfully"
    log_info "SUCCESS" "Repository: $git_url"
    log_info "SUCCESS" "Branch: $BRANCH_NAME"
    log_info "SUCCESS" "Commit: $commit_hash - $commit_message"
    log_info "SUCCESS" "Duration: ${duration}s"
    log_info "SUCCESS" "=========================================="
    report_git_sync_phase "success" "Git synchronization completed successfully" "success"

    # Structured result for machine parsing (used by actions.py)
    # Escape quotes/backslashes in commit message for valid JSON
    local commit_message_json
    commit_message_json=$(echo "$commit_message" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr -d '\n\r')
    echo "GIT_SYNC_RESULT={\"success\":true,\"branch\":\"$BRANCH_NAME\",\"commit\":\"$commit_hash\",\"message\":\"$commit_message_json\",\"duration\":$duration}"

    # Final LED state: Startup complete (white flash), then coordinator will take over
    set_led_status "STARTUP_COMPLETE"

    exit 0
}

# Execute main function if script is run directly
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
