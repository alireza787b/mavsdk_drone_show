#!/bin/bash
# =============================================================================
# MDS GCS Initialization Library: Environment Configuration
# =============================================================================
# Version: 1.0.0
# Description: Configure .env files for GCS operation
# Author: MDS Team
# =============================================================================

# Prevent double-sourcing
[[ -n "${_MDS_GCS_ENV_CONFIG_LOADED:-}" ]] && return 0
_MDS_GCS_ENV_CONFIG_LOADED=1

get_existing_gcs_env_value() {
    local key="$1"
    local env_file="${2:-$GCS_CONFIG_FILE}"

    if [[ ! -f "$env_file" ]]; then
        return 1
    fi

    awk -v target="$key" '{
        sub(/^[[:space:]]*/, ""); sub(/^export[[:space:]]+/, "")
        if (index($0, target "=") == 1) { value=substr($0, length(target) + 2); found=1 }
    } END { if (!found) exit 1; print value }' "$env_file"
}

# Keep ordinary paths readable. Quote paths with shell metacharacters for
# both consumers of gcs.env (bash and systemd's EnvironmentFile).
gcs_env_literal() {
    if [[ "$1" =~ ^[a-zA-Z0-9_./:+@=-]+$ || -z "$1" ]]; then
        printf '%s' "$1"
    else
        printf '"%s"' "$(printf '%s' "$1" | sed 's/[\\"$`]/\\&/g')"
    fi
}

# Environment/CLI overrides take precedence. Keep an installed path or CIDR
# as its original shell literal, including quoting. Never evaluate it as root.
gcs_setting_literal() {
    local key="$1" fallback="$2"
    if [[ -v "$key" && ( -n "${!key}" || -z "$fallback" ) ]]; then
        local value="${!key}"
        if [[ "$value" == *$'\n'* || "$value" == *$'\r'* ]]; then
            log_error "$key must fit on one line." >&2
            return 1
        fi
        gcs_env_literal "$value"
    elif ! get_existing_gcs_env_value "$key"; then
        gcs_env_literal "$fallback"
    fi
}

# These installer options accept single-word booleans or numbers. Read the
# installed value before prompting, and fail closed on unsupported expressions.
gcs_scalar_option() {
    local key="$1" requested="$2" fallback="$3" installed
    local syntax="^[[:blank:]]*(\"([[:alnum:]]+)\"|'([[:alnum:]]+)'|([[:alnum:]]+))([[:blank:]]+#.*|[[:blank:]]*)$"
    if [[ -z "$requested" ]]; then
        requested="$fallback"
        if installed=$(get_existing_gcs_env_value "$key"); then
            if [[ ! "$installed" =~ $syntax ]]; then
                log_error "Review the installed $key or supply an explicit installer value." >&2
                return 1
            fi
            requested="${BASH_REMATCH[2]}${BASH_REMATCH[3]}${BASH_REMATCH[4]}"
        fi
    fi
    if [[ "$key" == MDS_AUTH_SESSION_TTL_HOURS ]]; then
        clamp_auth_ttl_hours "$requested"
    else
        normalize_env_bool "$requested" "$key"
    fi
}

normalize_env_bool() {
    local value="${1:-}"
    case "${value,,}" in
        1|true|yes|on|enabled) echo "true" ;;
        0|false|no|off|disabled) echo "false" ;;
        *) log_error "Invalid boolean for $2. Use true or false." >&2; return 1 ;;
    esac
}

clamp_auth_ttl_hours() {
    local ttl="${1:-12}"
    if [[ ! "$ttl" =~ ^[0-9]+$ ]]; then
        echo "12"
        return 0
    fi
    # Normalize decimal text before arithmetic to avoid octal and overflow.
    ttl="${ttl#"${ttl%%[!0]*}"}"
    ttl="${ttl:-0}"
    if (( ${#ttl} > 3 )) || (( ttl > 720 )); then
        echo "720"
    elif (( ttl < 1 )); then
        echo "1"
    else
        echo "$ttl"
    fi
}

gcs_auth_python_bin() {
    local install_dir="$1"
    if [[ -x "${install_dir}/venv/bin/python" ]]; then
        echo "${install_dir}/venv/bin/python"
    elif [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/python" ]]; then
        echo "${VIRTUAL_ENV}/bin/python"
    else
        echo "python3"
    fi
}

configure_gcs_initial_admin_user() {
    local auth_enabled="$1"
    local install_dir="$2"
    local admin_user="$3"
    local password_file="$4"
    local prompted_password="${5:-}"
    local api_auth_enabled="${6:-false}"

    if [[ "$auth_enabled" != "true" && "$api_auth_enabled" != "true" ]]; then
        return 0
    fi

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would ensure first auth admin user exists${NC}"
        return 0
    fi

    local auth_tool="${install_dir}/tools/mds_auth_admin.py"
    if [[ ! -f "$auth_tool" ]]; then
        log_error "Auth admin helper not found at ${auth_tool}. Repair the installation before enabling login."
        return 1
    fi

    local python_bin
    python_bin=$(gcs_auth_python_bin "$install_dir")

    # The default secret directory is beneath a system-owned directory. Only
    # provision it when absent; never recursively change restored ownership.
    local key owner
    for key in MDS_AUTH_USERS_FILE MDS_API_TOKENS_FILE MDS_AUTH_SESSION_SECRET_FILE MDS_AUTH_CSRF_SECRET_FILE; do
        if [[ "$(get_existing_gcs_env_value "$key")" == /etc/mds/auth/* && ! -e /etc/mds/auth && ! -L /etc/mds/auth ]]; then
            if [[ "$(find /etc/mds -maxdepth 0 -type d -uid 0 ! -perm /022 -print)" != /etc/mds ]]; then
                log_error "Cannot prepare default auth storage in an untrusted /etc/mds directory."
                return 1
            fi
            owner=$(get_existing_gcs_env_value MDS_GCS_RUNTIME_USER || true)
            owner="${owner:-$(gcs_git_sync_service_user)}"
            install -d -m 0700 -o "$owner" /etc/mds/auth || return 1
        fi
    done
    local -a auth_command=(run_as_gcs_dashboard_user env MDS_GCS_SYSTEM_CONFIG="$GCS_CONFIG_FILE" "$python_bin" "$auth_tool")
    if ! "${auth_command[@]}" prepare-storage; then
        log_error "Auth storage must be readable and writable by the configured GCS runtime account."
        return 1
    fi
    if [[ "$auth_enabled" != "true" ]]; then
        return 0
    fi

    # Check installed accounts as the service user before accepting any new
    # credential. Repair must never reset a restored or existing account.
    local auth_status setup_required
    auth_status=$("${auth_command[@]}" status) || {
        log_error "Cannot inspect dashboard accounts. Repair auth storage before continuing."
        return 1
    }
    setup_required=$(printf '%s' "$auth_status" | "$python_bin" -c 'import json,sys; print(str(json.load(sys.stdin)["setup_required"]).lower())') || return 1
    if [[ "$setup_required" == false ]]; then
        log_info "Existing dashboard accounts preserved. Sign in with your current account."
        return 0
    fi
    [[ "$setup_required" == true ]] || return 1

    if [[ -z "$password_file" && -z "$prompted_password" ]] && can_prompt; then
        printf '\nDashboard login: %s\n' "$admin_user"
        prompt_input "Choose dashboard password" "" prompted_password true || return 1
    fi
    if [[ -n "$password_file" ]]; then
        if [[ ! -r "$password_file" ]]; then
            log_error "Auth admin password file is not readable: ${password_file}"
            return 1
        fi
        if ! "${auth_command[@]}" add-user "$admin_user" --role admin --password-stdin < "$password_file" >/dev/null; then
            log_error "Failed to configure dashboard auth admin user. Check ${auth_tool} dependencies and ${GCS_CONFIG_FILE}."
            return 1
        fi
        log_success "Dashboard auth admin user is configured: ${admin_user}"
        return 0
    fi

    if [[ -n "$prompted_password" ]]; then
        if ! printf '%s\n' "$prompted_password" | "${auth_command[@]}" add-user "$admin_user" --role admin --password-stdin >/dev/null; then
            log_error "Failed to configure dashboard auth admin user. Check ${auth_tool} dependencies and ${GCS_CONFIG_FILE}."
            return 1
        fi
        log_success "Dashboard auth admin user is configured: ${admin_user}"
        return 0
    fi

    log_error "Dashboard password is required. Rerun interactively or supply --auth-admin-password-file for automation."
    return 1
}

# =============================================================================
# DASHBOARD HOST SETTINGS
# =============================================================================

# Resolve the installed binding using the same account and environment as the service.
get_dashboard_env_path() {
    if get_existing_gcs_env_value MDS_DASHBOARD_ENV_FILE >/dev/null; then
        run_as_gcs_dashboard_user bash -eu -c '
            unset MDS_DASHBOARD_ENV_FILE
            source "$1"
            printf "%s\n" "${MDS_DASHBOARD_ENV_FILE:?missing dashboard settings path}"
        ' -- "$GCS_CONFIG_FILE"
    else
        printf '%s\n' "${MDS_DASHBOARD_ENV_FILE:-$(dirname -- "$GCS_CONFIG_FILE")/dashboard/dashboard.env}"
    fi
}

prepare_dashboard_settings_directory() (
    local directory="$1" owner uid stage
    owner=$(get_existing_gcs_env_value MDS_GCS_RUNTIME_USER || true)
    owner="${owner:-$(gcs_git_sync_service_user)}"
    uid=$(id -u "$owner") || return 1
    if [[ ! -e "$directory" && ! -L "$directory" ]]; then
        local parent
        parent=$(dirname -- "$directory")
        mkdir -m 0755 -p -- "$parent" || return 1
        [[ "$(find "$parent" -maxdepth 0 -type d -uid "$EUID" ! -perm /022 -print)" == "$parent" ]] || {
            log_error "The dashboard settings directory needs a trusted GCS configuration parent."
            return 1
        }
        stage=$(mktemp -d -- "${directory}.XXXXXX") || return 1
        trap 'rmdir -- "$stage" 2>/dev/null || true' EXIT
        chmod 0700 -- "$stage" && chown "$owner:$(id -gn "$owner")" -- "$stage" &&
            mv -nT -- "$stage" "$directory" || return 1
    fi
    [[ "$(find "$directory" -maxdepth 0 -type d -uid "$uid" -perm 0700 -print)" == "$directory" ]] || {
        log_error "The managed dashboard settings directory requires service ownership and mode 0700."
        return 1
    }
)

configure_dashboard_env() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    local settings token="" existing=false migrate=false legacy_path="" default_path prior_path
    settings=$(get_dashboard_env_path) || return 1
    prior_path="$(dirname -- "$GCS_CONFIG_FILE")/dashboard.env"
    default_path="$(dirname -- "$GCS_CONFIG_FILE")/dashboard/dashboard.env"
    if get_existing_gcs_env_value MDS_DASHBOARD_ENV_FILE >/dev/null; then
        existing=true
    fi
    if [[ "$settings" == "$prior_path" && "$existing" == true && -f "$prior_path" && ! -L "$prior_path" ]] &&
        ! run_as_gcs_dashboard_user bash -c '[[ -O "$1" && -w "$1" && -w "$(dirname -- "$1")" ]]' -- "$prior_path"; then
        settings="$default_path"
        legacy_path="$prior_path"
        migrate=true
        existing=false
    elif [[ "$settings" == "$default_path" && "$existing" == false && -f "$prior_path" && ! -L "$prior_path" ]]; then
        legacy_path="$prior_path"
    fi
    [[ "$settings" == /* && "$settings" != *$'\n'* && "$settings" != *$'\r'* ]] || {
        log_error "Dashboard settings require an absolute, single-line path"
        return 1
    }
    GCS_DASHBOARD_BINDING=$(gcs_env_literal "$settings") || return 1
    if is_dry_run; then
        log_info "Would prepare dashboard host settings at $settings"
        return 0
    fi
    if [[ "$existing" == false && -z "$legacy_path" && ! -e "$settings" && "${NON_INTERACTIVE:-false}" != true ]]; then
        prompt_input "Public Mapbox token (leave empty to keep the current map)" "" token || return 1
    fi
    local -a options=() runner=()
    if [[ "$existing" == true ]]; then options+=(--already-bound); fi
    if [[ -n "$legacy_path" ]]; then options+=(--legacy-settings "$legacy_path"); fi
    if [[ "$settings" == "$default_path" ]]; then
        prepare_dashboard_settings_directory "$(dirname -- "$settings")" || return 1
        runner=(run_as_gcs_dashboard_user)
    fi
    printf '%s' "$token" | "${runner[@]}" python3 -B "${GCS_SCRIPT_DIR}/../install_dashboard_settings.py" \
        --checkout "$install_dir" --system-env "$GCS_CONFIG_FILE" --settings "$settings" "${options[@]}" || return 1
    run_as_gcs_dashboard_user test -r "$settings" || {
        log_error "The dashboard service account cannot read $settings"
        return 1
    }
    if [[ "$migrate" == true ]]; then
        activate_dashboard_binding || return 1
        log_success "Migrated dashboard settings; the original is retained at $legacy_path"
    fi
    log_success "Dashboard settings ready at $settings"
}

# Adopt dashboard settings without reconfiguring an already installed backend.
# The installer lock is held during publication.
activate_missing_dashboard_binding() (
    if get_existing_gcs_env_value MDS_DASHBOARD_ENV_FILE >/dev/null || is_dry_run; then return 0; fi
    activate_dashboard_binding
)

activate_dashboard_binding() (
    local target staged
    backup_file "$GCS_CONFIG_FILE" || return 1
    target=$(realpath -e -- "$GCS_CONFIG_FILE") || return 1
    staged=$(mktemp -- "${target}.XXXXXX") || return 1
    trap 'rm -f -- "$staged"' EXIT
    cat -- "$target" > "$staged" &&
        printf '\nMDS_DASHBOARD_ENV_FILE=%s\n' "${GCS_DASHBOARD_BINDING:?missing dashboard binding}" >> "$staged" &&
        chown --reference="$target" "$staged" && chmod --reference="$target" "$staged" &&
        mv -fT -- "$staged" "$target"
)

# =============================================================================
# SYSTEM .env CONFIGURATION
# =============================================================================

# Configure GCS system environment file
configure_gcs_env() {
    log_step "Configuring system GCS environment..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would configure: ${GCS_CONFIG_FILE}${NC}"
        return 0
    fi

    if [[ -e "$GCS_CONFIG_FILE" && ! -r "$GCS_CONFIG_FILE" ]]; then
        log_error "Cannot read the installed GCS configuration."
        return 1
    fi
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    local repo_url repo_branch
    local gcs_api_port="${MDS_GCS_API_PORT:-${MDS_DEFAULT_GCS_API_PORT:-5030}}"
    local dashboard_port="${MDS_DASHBOARD_PORT:-${MDS_DEFAULT_DASHBOARD_PORT:-3030}}"
    local git_auth_token_file git_ssh_key_file
    git_auth_token_file=$(gcs_setting_literal MDS_GIT_AUTH_TOKEN_FILE "") || return 1
    git_ssh_key_file=$(gcs_setting_literal MDS_GIT_SSH_KEY_FILE "") || return 1
    local auth_enabled api_auth_enabled auth_session_ttl_hours auth_secure_cookies auth_csrf_enabled
    auth_enabled=$(gcs_scalar_option MDS_AUTH_ENABLED "${AUTH_ENABLED:-${MDS_AUTH_ENABLED:-}}" false) || return 1
    api_auth_enabled=$(gcs_scalar_option MDS_API_AUTH_ENABLED "${API_AUTH_ENABLED:-${MDS_API_AUTH_ENABLED:-}}" false) || return 1
    auth_session_ttl_hours=$(gcs_scalar_option MDS_AUTH_SESSION_TTL_HOURS "${AUTH_SESSION_TTL_HOURS:-${MDS_AUTH_SESSION_TTL_HOURS:-}}" 12) || return 1
    auth_secure_cookies=$(gcs_scalar_option MDS_AUTH_SECURE_COOKIES "${AUTH_SECURE_COOKIES:-${MDS_AUTH_SECURE_COOKIES:-}}" false) || return 1
    auth_csrf_enabled=$(gcs_scalar_option MDS_AUTH_CSRF_ENABLED "${MDS_AUTH_CSRF_ENABLED:-}" true) || return 1
    local auth_admin_user="${AUTH_ADMIN_USER:-${MDS_AUTH_ADMIN_USER:-admin}}"
    local auth_admin_password_file="${AUTH_ADMIN_PASSWORD_FILE:-${MDS_AUTH_ADMIN_PASSWORD_FILE:-}}"
    local prompted_auth_password=""
    local git_auto_push=false

    # Fresh terminal installs ask for one browser password. Explicit no-auth,
    # installed settings and unattended trusted-lab defaults remain authoritative.
    if [[ ! -f "$GCS_CONFIG_FILE" && -z "${AUTH_ENABLED:-${MDS_AUTH_ENABLED:-}}" ]] && can_prompt; then
        auth_enabled=true
    fi
    if [[ "$auth_enabled" != true && ( ! -f "$GCS_CONFIG_FILE" || -n "${AUTH_ENABLED:-${MDS_AUTH_ENABLED:-}}" ) ]]; then
        api_auth_enabled=false
    fi

    local auth_config auth_key auth_value stored_literal auth_matches=true
    auth_config=$(
        printf 'MDS_AUTH_ENABLED=%s\nMDS_API_AUTH_ENABLED=%s\n' "$auth_enabled" "$api_auth_enabled"
        printf 'MDS_AUTH_SESSION_TTL_HOURS=%s\nMDS_AUTH_SECURE_COOKIES=%s\n' "$auth_session_ttl_hours" "$auth_secure_cookies"
        printf 'MDS_AUTH_CSRF_ENABLED=%s\n' "$auth_csrf_enabled"
        local key fallback literal
        while IFS='=' read -r key fallback; do
            literal=$(gcs_setting_literal "$key" "$fallback") || exit 1
            printf '%s=%s\n' "$key" "$literal"
        done <<'DEFAULTS'
MDS_AUTH_USERS_FILE=/etc/mds/auth/users.json
MDS_API_TOKENS_FILE=/etc/mds/auth/api_tokens.json
MDS_AUTH_SESSION_SECRET_FILE=/etc/mds/auth/session_secret
MDS_AUTH_CSRF_SECRET_FILE=/etc/mds/auth/csrf_secret
MDS_AUTH_ALLOWED_CIDRS=
MDS_AUTH_TRUSTED_PROXY_CIDRS=
DEFAULTS
    ) || return 1

    # Create /etc/mds directory if needed
    mkdir -p "$(dirname "$GCS_CONFIG_FILE")"

    local existing_repo_url existing_repo_branch
    existing_repo_url=$(get_existing_gcs_env_value MDS_REPO_URL || true)
    existing_repo_branch=$(get_existing_gcs_env_value MDS_BRANCH || true)
    repo_url=$(gcs_state_get_value repo_url "${REPO_URL:-${existing_repo_url:-$GCS_DEFAULT_REPO}}")
    repo_branch=$(gcs_state_get_value repo_branch "${BRANCH:-${existing_repo_branch:-$GCS_DEFAULT_BRANCH}}")
    local existing_git_auto_push=""
    local existing_git_auth_token_file=""
    local existing_git_ssh_key_file=""
    local existing_install_dir=""
    local existing_mode=""
    local station_env="${GCS_STATION_ENV:-}"
    local runtime_mode="${GCS_INITIAL_MODE:-real}"
    local existing_gcs_api_port=""
    local existing_dashboard_port=""
    local existing_venv_path=""
    local retired_keys_present="false"
    local config_matches="false"
    local dashboard_binding="${GCS_DASHBOARD_BINDING:-}"
    local existing_dashboard_binding=""

    if [[ -f "$GCS_CONFIG_FILE" ]]; then
        if grep -Eq '^(GCS_PORT|DASHBOARD_PORT|GCS_BACKEND|VENV_PATH)=' "$GCS_CONFIG_FILE"; then
            retired_keys_present="true"
        fi
        existing_git_auto_push=$(get_existing_gcs_env_value "MDS_GIT_AUTO_PUSH" "$GCS_CONFIG_FILE" || true)
        existing_git_auth_token_file=$(get_existing_gcs_env_value "MDS_GIT_AUTH_TOKEN_FILE" "$GCS_CONFIG_FILE" || true)
        existing_git_ssh_key_file=$(get_existing_gcs_env_value "MDS_GIT_SSH_KEY_FILE" "$GCS_CONFIG_FILE" || true)
        existing_install_dir=$(get_existing_gcs_env_value "MDS_INSTALL_DIR" "$GCS_CONFIG_FILE" || true)
        existing_mode=$(get_existing_gcs_env_value "MDS_MODE" "$GCS_CONFIG_FILE" || true)
        runtime_mode="${existing_mode:-real}"
        station_env=""  # Existing storage bindings are copied with the other host-managed keys.
        git_auto_push="${existing_git_auto_push:-false}"
        existing_gcs_api_port=$(get_existing_gcs_env_value "MDS_GCS_API_PORT" "$GCS_CONFIG_FILE" || true)
        existing_dashboard_port=$(get_existing_gcs_env_value "MDS_DASHBOARD_PORT" "$GCS_CONFIG_FILE" || true)
        gcs_api_port="${MDS_GCS_API_PORT:-${existing_gcs_api_port:-$gcs_api_port}}"
        dashboard_port="${MDS_DASHBOARD_PORT:-${existing_dashboard_port:-$dashboard_port}}"
        existing_dashboard_binding=$(get_existing_gcs_env_value MDS_DASHBOARD_ENV_FILE || true)
        dashboard_binding="${dashboard_binding:-$existing_dashboard_binding}"
        existing_venv_path=$(get_existing_gcs_env_value "MDS_VENV_PATH" "$GCS_CONFIG_FILE" || true)

        while IFS='=' read -r auth_key auth_value; do
            if ! stored_literal=$(get_existing_gcs_env_value "$auth_key") || [[ "$stored_literal" != "$auth_value" ]]; then
                auth_matches=false
                break
            fi
        done <<< "$auth_config"

        if [[ "$existing_repo_url" == "$repo_url" ]] && \
           [[ "$existing_repo_branch" == "$repo_branch" ]] && \
           [[ "$existing_git_auto_push" == "$git_auto_push" ]] && \
           [[ "$existing_git_auth_token_file" == "$git_auth_token_file" ]] && \
           [[ "$existing_git_ssh_key_file" == "$git_ssh_key_file" ]] && \
           [[ "$existing_install_dir" == "$(gcs_env_literal "$install_dir")" ]] && \
           [[ "$existing_gcs_api_port" == "$gcs_api_port" ]] && \
           [[ "$existing_dashboard_port" == "$dashboard_port" ]] && \
           [[ "$existing_dashboard_binding" == "$dashboard_binding" ]] && \
           [[ "${existing_venv_path:-$(gcs_env_literal "$install_dir/venv")}" == "$(gcs_env_literal "$install_dir/venv")" ]] && \
           [[ "$retired_keys_present" == "false" ]] && \
           [[ "$existing_mode" == "$runtime_mode" ]] && \
           [[ "$auth_matches" == true ]]; then
            config_matches="true"
        fi
    fi

    # Check if file exists
    if [[ -f "$GCS_CONFIG_FILE" ]]; then
        if [[ "$config_matches" == "true" ]]; then
            log_info "GCS configuration already matches requested repo, branch, ports, and runtime mode"
            configure_gcs_initial_admin_user "$auth_enabled" "$install_dir" "$auth_admin_user" "$auth_admin_password_file" "$prompted_auth_password" "$api_auth_enabled" || return 1
            return 0
        fi

        if [[ "${NON_INTERACTIVE:-false}" != "true" ]]; then
            if ! confirm "Reconfigure ${GCS_CONFIG_FILE}?" "n"; then
                if [[ -n "$dashboard_binding" && -z "$existing_dashboard_binding" ]]; then
                    activate_missing_dashboard_binding || return 1
                fi
                log_info "Keeping existing GCS configuration"
                return 0
            fi
            backup_file "$GCS_CONFIG_FILE" || return 1
        else
            backup_file "$GCS_CONFIG_FILE" || return 1
            log_info "Updating existing GCS configuration to match requested repo and branch"
        fi
    fi

    # Create GCS config file
    local staged_env destination
    destination=$(realpath -m -- "$GCS_CONFIG_FILE") || return 1
    staged_env=$(mktemp "${destination}.XXXXXX") || return 1
    if ! cat > "$staged_env" << EOF
# MDS GCS Configuration
# Generated by mds_gcs_init.sh on $(date -Iseconds)

# GCS Server Settings
MDS_GCS_API_PORT=${gcs_api_port}
MDS_MODE=${runtime_mode}
${station_env}

# Repository Settings
MDS_REPO_URL=${repo_url}
MDS_BRANCH=${repo_branch}
MDS_GIT_AUTO_PUSH=${git_auto_push}
MDS_GIT_AUTH_TOKEN_FILE=${git_auth_token_file}
MDS_GIT_SSH_KEY_FILE=${git_ssh_key_file}
MDS_INSTALL_DIR=$(gcs_env_literal "$install_dir")

# Dashboard Settings
MDS_DASHBOARD_PORT=${dashboard_port}
${dashboard_binding:+MDS_DASHBOARD_ENV_FILE=$dashboard_binding}

# Optional Dashboard/API Auth
${auth_config}

# Virtual Environment
MDS_VENV_PATH=$(gcs_env_literal "$install_dir/venv")
EOF

    then
        rm -f -- "$staged_env"
        return 1
    fi
    if [[ -f "$GCS_CONFIG_FILE" ]]; then
        # Retain operator-managed environment keys when regenerating the
        # installer-owned settings. Retired launcher aliases must stay retired.
        if ! awk -F= '
            NR==FNR {managed[$1]=1; next}
            {key=$1; sub(/^[[:space:]]*/, "", key); sub(/^export[[:space:]]+/, "", key)}
            NF>1 && key ~ /^[A-Za-z_][A-Za-z_0-9]*$/ && !(key in managed) && key !~ /^(GCS_PORT|DASHBOARD_PORT|GCS_BACKEND|VENV_PATH)$/ {print}
        ' "$staged_env" "$GCS_CONFIG_FILE" >> "$staged_env" ||
           ! chown --reference="$GCS_CONFIG_FILE" "$staged_env" ||
           ! chmod --reference="$GCS_CONFIG_FILE" "$staged_env"; then
            rm -f -- "$staged_env"
            return 1
        fi
    elif ! chmod 644 "$staged_env"; then
        rm -f -- "$staged_env"
        return 1
    fi
    if ! mv -fT "$staged_env" "$destination"; then
        rm -f -- "$staged_env"
        return 1
    fi
    log_success "GCS system configuration created: ${GCS_CONFIG_FILE}"
    configure_gcs_initial_admin_user "$auth_enabled" "$install_dir" "$auth_admin_user" "$auth_admin_password_file" "$prompted_auth_password" "$api_auth_enabled" || return 1
    log_info "Project saves use station storage."

    return 0
}

# =============================================================================
# MAIN PHASE RUNNER
# =============================================================================

run_env_config_phase() {
    print_gcs_phase_header "8" "Environment Configuration"

    # Check skip flag
    if [[ "${SKIP_ENV_CONFIG:-false}" == "true" ]]; then
        log_info "Skipping environment configuration (--skip-env-config)"
        return 0
    fi

    local GCS_DASHBOARD_BINDING=""
    print_section "Dashboard Configuration"
    configure_dashboard_env || return 1

    print_section "Station data"
    local GCS_STATION_ENV=""
    prepare_gcs_station_data || return 1

    print_section "System Configuration"
    configure_gcs_env || return 1
    verify_first_station_config || { log_error "Could not reopen the configured GCS project as its runtime user."; return 1; }

    echo ""
    log_success "Environment configuration phase completed"
    return 0
}
