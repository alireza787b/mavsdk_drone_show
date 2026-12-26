#!/bin/bash
# =============================================================================
# MDS Initialization Library: Hardware Identity
# =============================================================================
# Version: Reads from VERSION file via common.sh
# Description: Hardware identity, node manifest, and local runtime configuration
# Author: MDS Team
# =============================================================================

# Prevent double-sourcing
[[ -n "${_MDS_IDENTITY_LOADED:-}" ]] && return 0
_MDS_IDENTITY_LOADED=1

# =============================================================================
# HARDWARE ID FUNCTIONS
# =============================================================================

get_existing_configured_hwid() {
    local configured_id=""

    configured_id=$(get_local_env_value "MDS_HW_ID" "")
    if validate_drone_id "$configured_id" >/dev/null 2>&1; then
        printf '%s\n' "$configured_id"
        return 0
    fi

    if [[ -f "${MDS_NODE_IDENTITY_FILE}" ]] && command -v jq &>/dev/null; then
        configured_id=$(jq -r '.hw_id // ""' "${MDS_NODE_IDENTITY_FILE}" 2>/dev/null || echo "")
        if validate_drone_id "$configured_id" >/dev/null 2>&1; then
            printf '%s\n' "$configured_id"
            return 0
        fi
    fi

    printf '\n'
}

run_repo_git_query() {
    git -c safe.directory="${MDS_INSTALL_DIR}" -C "${MDS_INSTALL_DIR}" "$@" 2>/dev/null || \
        sudo -u "${MDS_USER}" git -C "${MDS_INSTALL_DIR}" "$@" 2>/dev/null || true
}

get_repo_origin_url() {
    run_repo_git_query config --get remote.origin.url
}

get_repo_branch() {
    local branch=""
    branch=$(run_repo_git_query branch --show-current)
    if [[ -z "$branch" ]]; then
        branch=$(state_get_value "repo_branch" "")
    fi
    if [[ -z "$branch" ]]; then
        branch=$(get_local_env_value "MDS_BRANCH" "")
    fi
    echo "$branch"
}

get_repo_commit() {
    run_repo_git_query rev-parse --short HEAD
}

# =============================================================================
# HOSTNAME CONFIGURATION
# =============================================================================

# Save an explicit name before the reboot-capable setup phase. Never replay a
# completed name change just because the hardware slot or formation changed.
prepare_hostname_request() {
    if [[ "${HOSTNAME_SELECTION_EXPLICIT:-false}" != true && "${RESUME:-false}" == true ]]; then
        # Inspect JSON first: shell command substitution drops trailing newlines.
        if [[ -f "$MDS_STATE_FILE" ]] && jq -e '(.values.pending_hostname // "") | test("[\r\n]")' "$MDS_STATE_FILE" >/dev/null 2>&1; then
            log_error "Device name must be a single line. Retry with --hostname NAME."
            return 1
        fi
        NODE_HOSTNAME_REQUESTED=$(state_get_value pending_hostname "")
        [[ -z "$NODE_HOSTNAME_REQUESTED" ]] || HOSTNAME_SELECTION_EXPLICIT=true
    fi
    if [[ "${NODE_HOSTNAME_REQUESTED:-}" == *$'\n'* || "${NODE_HOSTNAME_REQUESTED:-}" == *$'\r'* ]]; then
        log_error "Device name must be a single line. Retry with --hostname NAME."
        return 1
    fi
    if [[ "${HOSTNAME_SELECTION_EXPLICIT:-false}" == true ]] && ! is_dry_run; then
        state_set_value pending_hostname "$NODE_HOSTNAME_REQUESTED" || return 1
    fi
}

# The native OS owner validates and persists an explicitly selected name.
record_hostname() {
    local current_hostname previous_hostname requested_name="${NODE_HOSTNAME_REQUESTED:-}" choice
    current_hostname=$(hostname) || return 1
    previous_hostname="$current_hostname"

    local name_default=1
    if [[ "${identity_is_fresh:-false}" == true ]]; then
        name_default=2
        if [[ "${HOSTNAME_SELECTION_EXPLICIT:-false}" != true ]]; then
            requested_name="drone${DRONE_ID}"
        fi
    fi
    if [[ "${HOSTNAME_SELECTION_EXPLICIT:-false}" != true ]] && can_prompt; then
        printf '\nDevice name\n  [1] Keep %s\n  [2] Use drone%s\n\n' "$current_hostname" "$DRONE_ID"
        prompt_input "Device name" "$name_default" choice || return 1
        case "$choice" in
            1) requested_name="" ;;
            2) requested_name="drone${DRONE_ID}" ;;
            *) log_error "Choose 1 or 2."; return 1 ;;
        esac
    fi

    if [[ -n "$requested_name" ]]; then
        if is_dry_run; then
            log_step "[DRY-RUN] Would set OS hostname: $current_hostname -> $requested_name"
        else
            state_set_value pending_hostname "$requested_name" || return 1
            if ! hostnamectl --static set-hostname -- "$requested_name"; then
                log_error "Hostname update failed. Check hostnamectl before retrying setup."
                return 1
            fi
            state_set_value hostname_before "$current_hostname" || return 1
            current_hostname=$(hostname) || return 1
        fi
    fi
    if ! is_dry_run; then
        state_set_value pending_hostname "" || return 1
    fi
    if [[ -n "$requested_name" ]] && ! is_dry_run; then
        log_success "Device name: $previous_hostname -> $current_hostname"
    else
        log_step "Device name: $current_hostname"
    fi
    state_set_value "hostname" "$current_hostname"
}

# =============================================================================
# ENVIRONMENT CONFIGURATION
# =============================================================================

# Managed assignments are read as shell, systemd EnvironmentFile, and plain key/value text.
format_bootstrap_env_assignment() {
    local key="$1" value="$2"
    if [[ "$value" =~ ^[][[:alnum:]_.:/@%+=,-]+$ ]]; then
        printf '%s=%s\n' "$key" "$value"
    elif [[ "$value" == *$'\n'* || "$value" == *$'\r'* ]]; then
        return 1
    elif [[ "$value" != *"'"* ]]; then
        printf "%s='%s'\n" "$key" "$value"
    elif [[ "$value" != *[\"\\\$\`]* ]]; then
        printf '%s="%s"\n' "$key" "$value"
    else
        return 1
    fi
}

render_bootstrap_env() {
    local file="$1"
    shift
    local assignment key line value
    local -a keys=()
    local -A updates=()
    for assignment in "$@"; do
        key="${assignment%%=*}"
        value="${assignment#*=}"
        [[ -n "$value" ]] || continue
        if ! updates[$key]="$(format_bootstrap_env_assignment "$key" "$value")"; then
            log_warn "Unsupported characters in ${key}"
            return 1
        fi
        keys+=("$key")
    done

    if [[ -f "$file" ]]; then
        while IFS= read -r line || [[ -n "$line" ]]; do
            if [[ "$line" =~ ^[[:blank:]]*([A-Z_][A-Z0-9_]*)= ]] &&
                [[ -v "updates[${BASH_REMATCH[1]}]" ]]; then
                key="${BASH_REMATCH[1]}"
                if [[ -n "${updates[$key]}" ]]; then
                    printf '%s\n' "${updates[$key]}" || return 1
                    updates[$key]=""
                fi
            else
                printf '%s\n' "$line" || return 1
            fi
        done < "$file" || return 1
    else
        printf '# MDS Local Configuration\n# Generated by mds_node_init.sh v%s\n\n' "${MDS_VERSION}" || return 1
    fi

    for key in "${keys[@]}"; do
        if [[ -n "${updates[$key]}" ]]; then
            printf '%s\n' "${updates[$key]}" || return 1
        fi
    done
}

install_bootstrap_env() {
    local tmp_file="$1" env_file="$2"
    if [[ -f "$env_file" ]]; then
        if cmp -s -- "$tmp_file" "$env_file"; then
            rm -f -- "$tmp_file"
            return
        fi
        chown --reference="$env_file" -- "$tmp_file" &&
            chmod --reference="$env_file" -- "$tmp_file" || return 1
    else
        chmod 644 -- "$tmp_file" || return 1
    fi
    mv -T -- "$tmp_file" "$env_file"
}

persist_bootstrap_env() {
    local gcs_ip="$1" gcs_api_url="$2"
    shift 2
    local env_file="${MDS_LOCAL_ENV}" tmp_file
    local -a settings=(
        "$@"
        "MDS_GCS_IP=${gcs_ip:-${MDS_GCS_IP:-}}"
        "MDS_GCS_API_BASE_URL=${gcs_api_url:-${MDS_GCS_API_BASE_URL:-}}"
        "MDS_GCS_API_PORT=${MDS_GCS_API_PORT:-}"
        "MDS_GCS_API_TOKEN_FILE=${GCS_API_TOKEN_FILE:-${MDS_GCS_API_TOKEN_FILE:-}}"
    )

    if [[ -L "$env_file" ]]; then
        env_file="$(readlink -m -- "$env_file")" || return 1
    fi
    mkdir -p -m 755 -- "$(dirname -- "$env_file")" || return 1
    tmp_file="$(mktemp "${env_file}.XXXXXX")" || return 1
    if ! render_bootstrap_env "$env_file" "${settings[@]}" > "$tmp_file" ||
        ! install_bootstrap_env "$tmp_file" "$env_file"; then
        rm -f -- "$tmp_file"
        return 1
    fi
}

# Apply supplied station settings when resuming after the identity checkpoint.
refresh_bootstrap_gcs_env() {
    if is_dry_run || [[ -z "${GCS_IP:-}${MDS_GCS_IP:-}${GCS_API_URL:-}${MDS_GCS_API_BASE_URL:-}${MDS_GCS_API_PORT:-}${GCS_API_TOKEN_FILE:-}${MDS_GCS_API_TOKEN_FILE:-}" ]]; then
        return 0
    fi
    if [[ ! -f "${MDS_LOCAL_ENV}" ]]; then
        local hw_id
        hw_id="$(state_get_value hw_id "")"
        validate_drone_id "$hw_id" || return 1
        setup_local_env "$hw_id" "${GCS_IP:-}" "${REPO_URL:-}" "${BRANCH:-}" "${GCS_API_URL:-}"
    else
        persist_bootstrap_env "${GCS_IP:-}" "${GCS_API_URL:-}"
    fi
}

setup_local_env() {
    local drone_id="$1"
    local gcs_ip="${2:-}" repo_url="${3:-}" branch="${4:-}" gcs_api_url="${5:-}"
    local gcs_api_token_file="${GCS_API_TOKEN_FILE:-${MDS_GCS_API_TOKEN_FILE:-}}"
    local mavlink_management_mode="${MAVLINK_MANAGEMENT_MODE:-${MDS_MAVLINK_MANAGEMENT_MODE:-${MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE:-local}}}"

    log_step "Setting up local environment configuration..."
    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would configure: ${MDS_LOCAL_ENV}${NC}"
        return 0
    fi

    [[ -z "$repo_url" ]] && repo_url="$(get_repo_origin_url)"
    [[ -z "$branch" ]] && branch="$(get_repo_branch)"
    local -a settings=(
        "MDS_HW_ID=$drone_id" "MDS_MODE=real"
        "MDS_REPO_URL=$repo_url" "MDS_BRANCH=$branch"
        "MDS_GIT_AUTH_TOKEN_FILE=${GIT_AUTH_TOKEN_FILE:-${MDS_GIT_AUTH_TOKEN_FILE:-}}"
        "MDS_GIT_SSH_KEY_FILE=${GIT_SSH_KEY_FILE:-${MDS_GIT_SSH_KEY_FILE:-}}"
    )

    if [[ "${CONNECTIVITY_SELECTION_EXPLICIT:-false}" == "true" || -z "$(get_local_env_value MDS_CONNECTIVITY_BACKEND)" ]]; then
        settings+=("MDS_CONNECTIVITY_BACKEND=${MDS_CONNECTIVITY_BACKEND:-${MDS_DEFAULT_CONNECTIVITY_BACKEND:-none}}")
    fi
    local saved_mavlink_mode
    saved_mavlink_mode="$(get_local_env_value MDS_MAVLINK_MANAGEMENT_MODE)"
    if [[ -z "$saved_mavlink_mode" || "${MAVLINK_MANAGEMENT_SELECTION_EXPLICIT:-false}" == "true" ]]; then
        case "$mavlink_management_mode" in
            observe|local|fleet-merge|fleet-strict) ;;
            managed) mavlink_management_mode="fleet-merge" ;;
            *) mavlink_management_mode="local" ;;
        esac
        settings+=("MDS_MAVLINK_MANAGEMENT_MODE=$mavlink_management_mode")
        if [[ "$mavlink_management_mode" == fleet-merge || "$mavlink_management_mode" == fleet-strict ]]; then
            settings+=(
                "MDS_MAVLINK_ANYWHERE_INSTALL_DIR=${MAVLINK_ANYWHERE_DIR:-${MDS_MAVLINK_ANYWHERE_INSTALL_DIR:-${MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR:-/opt/mavlink-anywhere}}}"
                "MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=${MAVLINK_ANYWHERE_DASHBOARD_LISTEN:-${MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN:-${MDS_DEFAULT_MAVLINK_ANYWHERE_DASHBOARD_LISTEN:-127.0.0.1:9070}}}"
                "MDS_MAVLINK_ANYWHERE_SKIP_DASHBOARD=${MAVLINK_ANYWHERE_SKIP_DASHBOARD:-${MDS_MAVLINK_ANYWHERE_SKIP_DASHBOARD:-false}}"
            )
        fi
    else
        mavlink_management_mode="$saved_mavlink_mode"
    fi
    if [[ "$mavlink_management_mode" == fleet-merge || "$mavlink_management_mode" == fleet-strict ]]; then
        if [[ "${MAVLINK_ANYWHERE_REPO_URL_EXPLICIT:-false}" == "true" ]]; then
            settings+=("MDS_MAVLINK_ANYWHERE_REPO_URL=${MAVLINK_ANYWHERE_REPO_URL:-${MDS_MAVLINK_ANYWHERE_REPO_URL:-}}")
        fi
        if [[ "${MAVLINK_ANYWHERE_REF_EXPLICIT:-false}" == "true" ]]; then
            settings+=("MDS_MAVLINK_ANYWHERE_REF=${MAVLINK_ANYWHERE_REF:-${MDS_MAVLINK_ANYWHERE_REF:-}}")
        fi
    fi

    if [[ -n "$gcs_api_token_file" && ! -r "$gcs_api_token_file" ]]; then
        log_warn "GCS API token file configured but not readable yet: ${gcs_api_token_file}"
    fi
    persist_bootstrap_env "$gcs_ip" "$gcs_api_url" "${settings[@]}" || return 1
    log_success "Local environment configured: ${MDS_LOCAL_ENV}"
}

# Read value from local.env
get_local_env_value() {
    local key="$1"
    local default="${2:-}"

    if [[ -f "${MDS_LOCAL_ENV}" ]]; then
        local value
        value=$(grep "^${key}=" "${MDS_LOCAL_ENV}" 2>/dev/null | cut -d= -f2- | tr -d '"'"'" || echo "")
        [[ -n "$value" ]] && echo "$value" || echo "$default"
    else
        echo "$default"
    fi
}

# Update a value in local.env
update_local_env_value() {
    local key="$1"
    local value="$2"
    local env_file
    env_file="$(readlink -m -- "${MDS_LOCAL_ENV}")" || return 1

    if [[ ! -f "$env_file" ]]; then
        echo "${key}=${value}" > "$env_file"
        return 0
    fi

    if grep -q "^${key}=" "$env_file"; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$env_file"
    else
        echo "${key}=${value}" >> "$env_file"
    fi
}

remove_local_env_value() {
    local key="$1"
    local env_file
    env_file="$(readlink -m -- "${MDS_LOCAL_ENV}")" || return 1

    if [[ ! -f "$env_file" ]]; then
        return 0
    fi

    local tmp_file
    tmp_file=$(mktemp "${env_file}.XXXXXX") || return 1
    if ! awk -v key="$key" 'index($0, key "=") != 1' "$env_file" > "$tmp_file" ||
        ! chmod --reference="$env_file" "$tmp_file" ||
        ! chown --reference="$env_file" "$tmp_file" ||
        ! mv "$tmp_file" "$env_file"; then
        rm -f "$tmp_file"
        return 1
    fi
}

# =============================================================================
# NODE IDENTITY MANIFEST
# =============================================================================

get_or_create_node_uuid() {
    local existing=""

    existing=$(state_get_value "node_uuid" "")
    if [[ -z "$existing" ]] && [[ -f "${MDS_NODE_IDENTITY_FILE}" ]] && command -v jq &>/dev/null; then
        existing=$(jq -r '.node_uuid // ""' "${MDS_NODE_IDENTITY_FILE}" 2>/dev/null || echo "")
    fi

    if [[ -n "$existing" ]]; then
        echo "$existing"
        return 0
    fi

    if command -v uuidgen &>/dev/null; then
        uuidgen | tr '[:upper:]' '[:lower:]'
        return 0
    fi

    if [[ -r /proc/sys/kernel/random/uuid ]]; then
        tr '[:upper:]' '[:lower:]' < /proc/sys/kernel/random/uuid
        return 0
    fi

    echo "mds-node-$(date +%s)-$$"
}

detect_network_mode() {
    local netbird_ip
    netbird_ip=$(get_effective_netbird_ip)

    if [[ -n "$netbird_ip" ]] && [[ -n "${STATIC_IP:-}" ]]; then
        echo "netbird_static_ip"
        return 0
    fi

    if [[ -n "$netbird_ip" ]]; then
        echo "netbird"
        return 0
    fi

    if [[ -n "${STATIC_IP:-}" ]]; then
        echo "static_ip"
        return 0
    fi

    echo "dhcp"
}

get_primary_control_ip() {
    local netbird_ip
    netbird_ip=$(get_effective_netbird_ip)
    if [[ -n "$netbird_ip" ]]; then
        echo "$netbird_ip"
        return 0
    fi

    local iface=""
    iface=$(detect_network_interface 2>/dev/null || echo "")
    if [[ -z "$iface" ]]; then
        echo ""
        return 0
    fi

    ip -4 addr show "$iface" 2>/dev/null | grep -oP 'inet \K[\d.]+' | head -1
}

get_effective_netbird_ip() {
    local netbird_ip
    netbird_ip=$(state_get_value "netbird_ip" "")

    if [[ -z "$netbird_ip" ]] && declare -F get_netbird_primary_ip >/dev/null 2>&1; then
        netbird_ip=$(get_netbird_primary_ip 2>/dev/null || echo "")
    fi

    if [[ -n "$netbird_ip" ]]; then
        state_set_value "netbird_ip" "$netbird_ip"
    fi

    echo "$netbird_ip"
}

detect_mavlink_routing_mode() {
    if [[ "${MAVLINK_SKIP:-false}" == "true" ]]; then
        echo "manual_external"
        return 0
    fi

    if [[ -d "${MAVLINK_ANYWHERE_DIR:-/opt/mavlink-anywhere}" ]]; then
        echo "mavlink_anywhere"
        return 0
    fi

    if [[ -f /etc/systemd/system/mavlink-router.service ]] || [[ -f /lib/systemd/system/mavlink-router.service ]]; then
        echo "mavlink_anywhere"
        return 0
    fi

    echo "manual_external"
}

detect_mavlink_input_device() {
    [[ "${MAVLINK_SKIP:-false}" == true ]] && return 0
    if [[ "${MAVLINK_INPUT_TYPE:-uart}" == "udp" ]]; then
        echo "udp:${MAVLINK_INPUT_PORT:-14550}"
        return 0
    fi

    if [[ -n "${MAVLINK_UART:-}" ]]; then
        echo "${MAVLINK_UART}"
        return 0
    fi

    # Device discovery is not evidence of an existing router's configured input.
    printf '\n'
}

write_node_identity_manifest() {
    local drone_id="${1:-${DRONE_ID:-}}"
    local bootstrap_status="${2:-identity_configured}"

    if [[ -z "$drone_id" ]]; then
        drone_id=$(state_get_value "hw_id" "")
    fi

    if [[ -z "$drone_id" ]]; then
        log_warn "Skipping node identity manifest update: hardware ID is not set yet"
        return 0
    fi

    local node_uuid hostname repo_url branch commit network_mode primary_control_ip netbird_ip
    local mavlink_routing_mode mavlink_input_type mavlink_input_device role_hint runtime_mode
    local connectivity_backend smart_wifi_manager_mode smart_wifi_profile_source
    local smart_wifi_manager_repo_url smart_wifi_manager_ref
    local netbird_enabled generated_at created_at

    node_uuid=$(get_or_create_node_uuid)
    hostname=$(hostname 2>/dev/null || echo "unknown")
    repo_url="${REPO_URL:-$(state_get_value repo_url "")}"
    [[ -z "$repo_url" ]] && repo_url="$(get_local_env_value "MDS_REPO_URL" "")"
    [[ -z "$repo_url" ]] && repo_url="$(get_repo_origin_url)"

    branch="${BRANCH:-$(state_get_value repo_branch "")}"
    [[ -z "$branch" ]] && branch="$(get_local_env_value "MDS_BRANCH" "")"
    [[ -z "$branch" ]] && branch="$(get_repo_branch)"

    commit="$(get_repo_commit)"
    netbird_ip=$(get_effective_netbird_ip)
    network_mode=$(detect_network_mode)
    primary_control_ip=$(get_primary_control_ip)
    mavlink_routing_mode=$(detect_mavlink_routing_mode)
    mavlink_input_type="${MAVLINK_INPUT_TYPE:-uart}"
    mavlink_input_device=$(detect_mavlink_input_device)
    role_hint=$(get_local_env_value "MDS_ROLE_HINT" "")
    runtime_mode=$(get_local_env_value "MDS_MODE" "real")
    connectivity_backend=$(get_local_env_value "MDS_CONNECTIVITY_BACKEND" "none")
    smart_wifi_manager_mode=$(get_local_env_value "MDS_SMART_WIFI_MANAGER_MODE" "")
    smart_wifi_manager_repo_url=$(get_local_env_value "MDS_SMART_WIFI_MANAGER_REPO_URL" "")
    smart_wifi_manager_ref=$(get_local_env_value "MDS_SMART_WIFI_MANAGER_REF" "")
    smart_wifi_profile_source=$(get_local_env_value "MDS_SMART_WIFI_MANAGER_PROFILE_SOURCE" "")
    generated_at=$(date -Iseconds)
    created_at=""

    if [[ -f "${MDS_NODE_IDENTITY_FILE}" ]] && command -v jq &>/dev/null; then
        created_at=$(jq -r '.created_at // .updated_at // ""' "${MDS_NODE_IDENTITY_FILE}" 2>/dev/null || echo "")
    fi
    [[ -z "$created_at" || "$created_at" == "null" ]] && created_at="$generated_at"

    if [[ -n "$netbird_ip" ]]; then
        netbird_enabled="true"
    else
        netbird_enabled="false"
    fi

    state_set_value "node_uuid" "$node_uuid"
    state_set_value "primary_control_ip" "$primary_control_ip"
    state_set_value "network_mode" "$network_mode"
    state_set_value "mavlink_routing_mode" "$mavlink_routing_mode"

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would write: ${MDS_NODE_IDENTITY_FILE}${NC}"
        return 0
    fi

    mkdir -p "${MDS_CONFIG_DIR}"

    local tmp_file="${MDS_NODE_IDENTITY_FILE}.tmp"
    jq -n \
        --arg node_uuid "$node_uuid" \
        --arg hostname "$hostname" \
        --arg role_hint "$role_hint" \
        --arg repo_url "$repo_url" \
        --arg branch "$branch" \
        --arg commit "$commit" \
        --arg bootstrap_version "$MDS_VERSION" \
        --arg bootstrap_status "$bootstrap_status" \
        --arg network_mode "$network_mode" \
        --arg primary_control_ip "$primary_control_ip" \
        --arg mavlink_routing_mode "$mavlink_routing_mode" \
        --arg mavlink_input_type "$mavlink_input_type" \
        --arg mavlink_input_device "$mavlink_input_device" \
        --arg runtime_mode "$runtime_mode" \
        --arg connectivity_backend "$connectivity_backend" \
        --arg smart_wifi_manager_mode "$smart_wifi_manager_mode" \
        --arg smart_wifi_manager_repo_url "$smart_wifi_manager_repo_url" \
        --arg smart_wifi_manager_ref "$smart_wifi_manager_ref" \
        --arg smart_wifi_profile_source "$smart_wifi_profile_source" \
        --arg created_at "$created_at" \
        --arg generated_at "$generated_at" \
        --arg local_env_file "$MDS_LOCAL_ENV" \
        --arg node_identity_file "$MDS_NODE_IDENTITY_FILE" \
        --argjson hw_id "$drone_id" \
        --argjson netbird_enabled "$netbird_enabled" \
        '{
            node_uuid: $node_uuid,
            hw_id: $hw_id,
            runtime_mode: $runtime_mode,
            connectivity_backend: $connectivity_backend,
            smart_wifi_manager_mode: (if $smart_wifi_manager_mode == "" then null else $smart_wifi_manager_mode end),
            smart_wifi_manager_repo_url: (if $smart_wifi_manager_repo_url == "" then null else $smart_wifi_manager_repo_url end),
            smart_wifi_manager_ref: (if $smart_wifi_manager_ref == "" then null else $smart_wifi_manager_ref end),
            smart_wifi_profile_source: (if $smart_wifi_profile_source == "" then null else $smart_wifi_profile_source end),
            hostname: $hostname,
            role_hint: (if $role_hint == "" then null else $role_hint end),
            repo_url: (if $repo_url == "" then null else $repo_url end),
            branch: (if $branch == "" then null else $branch end),
            commit: (if $commit == "" then null else $commit end),
            bootstrap_version: $bootstrap_version,
            bootstrap_status: $bootstrap_status,
            created_at: $created_at,
            last_bootstrap_at: $generated_at,
            network_mode: $network_mode,
            primary_control_ip: (if $primary_control_ip == "" then null else $primary_control_ip end),
            netbird_enabled: $netbird_enabled,
            mavlink_routing_mode: $mavlink_routing_mode,
            mavlink_input_type: (if $mavlink_input_device == "" then null else $mavlink_input_type end),
            mavlink_input_device: (if $mavlink_input_device == "" then null else $mavlink_input_device end),
            local_env_file: $local_env_file,
            node_identity_file: $node_identity_file,
            updated_at: $generated_at
        }' > "${tmp_file}" && mv "${tmp_file}" "${MDS_NODE_IDENTITY_FILE}"

    chmod 644 "${MDS_NODE_IDENTITY_FILE}"
    log_success "Node identity manifest updated: ${MDS_NODE_IDENTITY_FILE}"
    return 0
}

write_bootstrap_report() {
    local exit_code="${1:-0}"
    local report_path="${REPORT_JSON:-}"

    if [[ -z "$report_path" ]]; then
        return 0
    fi

    local status="failed"
    [[ "$exit_code" -eq 0 ]] && status="ok"
    if [[ "$exit_code" -eq 0 && "${COMPANION_ACTIVATION:-standalone}" == "pending_pixeagle" ]]; then
        status="pending_pixeagle"
    fi

    local report_repo_url report_branch report_commit
    report_repo_url="${REPO_URL:-$(state_get_value repo_url "")}"
    [[ -z "$report_repo_url" ]] && report_repo_url="$(get_local_env_value "MDS_REPO_URL" "")"
    [[ -z "$report_repo_url" ]] && report_repo_url="$(get_repo_origin_url)"

    report_branch="${BRANCH:-$(state_get_value repo_branch "")}"
    [[ -z "$report_branch" ]] && report_branch="$(get_local_env_value "MDS_BRANCH" "")"
    [[ -z "$report_branch" ]] && report_branch="$(get_repo_branch)"

    report_commit="$(get_repo_commit)"

    local report_json
    report_json=$(jq -n \
        --arg status "$status" \
        --arg generated_at "$(date -Iseconds)" \
        --arg script_version "$MDS_VERSION" \
        --arg drone_id "${DRONE_ID:-$(state_get_value hw_id "")}" \
        --arg hostname "$(hostname 2>/dev/null || echo unknown)" \
        --arg repo_url "$report_repo_url" \
        --arg branch "$report_branch" \
        --arg commit "$report_commit" \
        --arg node_uuid "$(state_get_value node_uuid "")" \
        --arg gcs_api_url "${GCS_API_URL:-$(state_get_value announce_url "")}" \
        --arg announce_status "$(state_get_value announce_status "")" \
        --arg announce_http_status "$(state_get_value announce_http_status "")" \
        --arg announce_candidate_id "$(state_get_value announce_candidate_id "")" \
        --arg announce_registration_state "$(state_get_value announce_registration_state "")" \
        --arg announce_message "$(state_get_value announce_message "")" \
        --arg state_file "$MDS_STATE_FILE" \
        --arg local_env_file "$MDS_LOCAL_ENV" \
        --arg node_identity_file "$MDS_NODE_IDENTITY_FILE" \
        --argjson exit_code "$exit_code" \
        '{
            status: $status,
            exit_code: $exit_code,
            generated_at: $generated_at,
            script_version: $script_version,
            drone_id: (if $drone_id == "" then null else $drone_id end),
            hostname: $hostname,
            repo_url: (if $repo_url == "" then null else $repo_url end),
            branch: (if $branch == "" then null else $branch end),
            commit: (if $commit == "" then null else $commit end),
            node_uuid: (if $node_uuid == "" then null else $node_uuid end),
            gcs_api_url: (if $gcs_api_url == "" then null else $gcs_api_url end),
            announce_status: (if $announce_status == "" then null else $announce_status end),
            announce_http_status: (if $announce_http_status == "" then null else ($announce_http_status | tonumber) end),
            announce_candidate_id: (if $announce_candidate_id == "" then null else $announce_candidate_id end),
            announce_registration_state: (if $announce_registration_state == "" then null else $announce_registration_state end),
            announce_message: (if $announce_message == "" then null else $announce_message end),
            state_file: $state_file,
            local_env_file: $local_env_file,
            node_identity_file: $node_identity_file
        }'
    )

    if [[ "$report_path" == "-" ]]; then
        printf '%s\n' "$report_json"
        return 0
    fi

    mkdir -p "$(dirname "$report_path")"
    printf '%s\n' "$report_json" > "$report_path"
    chmod 644 "$report_path" 2>/dev/null || true
    log_success "Bootstrap report written: ${report_path}"
    return 0
}

# =============================================================================
# MAIN IDENTITY RUNNER
# =============================================================================

run_identity_phase() {
    local drone_id="${DRONE_ID:-}"

    print_phase_header "4" "Hardware Identity"

    # Check for existing canonical hardware ID
    local existing_id
    existing_id=$(get_existing_configured_hwid)

    local identity_is_fresh=false
    [[ -n "$existing_id" ]] || identity_is_fresh=true
    if [[ -z "$drone_id" ]]; then
        if [[ "${NON_INTERACTIVE:-false}" == true ]]; then
            if [[ -z "$existing_id" ]]; then
                log_error "Drone ID is required in non-interactive mode (use -d or --drone-id)"
                return 1
            fi
            drone_id="$existing_id"
        else
            prompt_input "Enter drone ID (1-999)" "${existing_id:-1}" drone_id || return 1
        fi
    fi

    # Validate drone ID
    if ! validate_drone_id "$drone_id"; then
        log_error "Invalid drone ID: $drone_id (must be 1-999)"
        return 1
    fi

    # Store in global for other phases
    DRONE_ID="$drone_id"
    export DRONE_ID

    # Update state
    state_set_drone_id "$drone_id"
    state_set_value "hw_id" "$drone_id"

    record_hostname || return 1

    print_section "Environment Configuration"

    # Setup local.env
    setup_local_env "$drone_id" "${GCS_IP:-}" "${REPO_URL:-}" "${BRANCH:-}" "${GCS_API_URL:-}" || return 1
    write_node_identity_manifest "$drone_id" "identity_configured" || return 1

    echo ""
    log_success "Hardware identity configured for Drone $drone_id"
    return 0
}
