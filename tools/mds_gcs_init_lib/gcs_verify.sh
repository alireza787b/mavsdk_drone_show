#!/bin/bash
# =============================================================================
# MDS GCS Initialization Library: Verification
# =============================================================================
# Version: 4.4.0
# Description: Final verification and next steps
# Author: MDS Team
# =============================================================================

# Prevent double-sourcing
[[ -n "${_MDS_GCS_VERIFY_LOADED:-}" ]] && return 0
_MDS_GCS_VERIFY_LOADED=1

normalize_repo_url_for_compare() {
    local repo_url="${1:-}"

    repo_url="${repo_url%.git}"
    repo_url="${repo_url#git@github.com:}"
    repo_url="${repo_url#https://github.com/}"
    repo_url="${repo_url#github.com/}"
    printf '%s\n' "$repo_url"
}

get_gcs_origin_remote_url() {
    local install_dir="${1:-${GCS_INSTALL_DIR:-$(pwd)}}"
    git -C "$install_dir" remote get-url origin 2>/dev/null || echo "UNAVAILABLE"
}

get_gcs_repo_access_mode() {
    local repo_url="${1:-${MDS_REPO_URL:-}}"

    if [[ "$repo_url" == git@github.com:* ]]; then
        echo "SSH deploy key"
    elif [[ "$repo_url" == https://github.com/* ]] && [[ -n "${MDS_GIT_AUTH_TOKEN_FILE:-}" ]]; then
        echo "HTTPS token file"
    elif [[ "$repo_url" == https://github.com/* ]]; then
        echo "HTTPS public/read-only"
    else
        echo "CUSTOM/UNKNOWN"
    fi
}

# =============================================================================
# VERIFICATION CHECKS
# =============================================================================

# Verify repository status
verify_repository() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"

    log_step "Verifying repository..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would verify repository${NC}"
        return 0
    fi

    if [[ ! -d "${install_dir}/.git" ]]; then
        log_error "Repository not found at: $install_dir"
        return 1
    fi

    cd "$install_dir" || return 1

    local branch
    branch=$(git branch --show-current 2>/dev/null)
    local commit
    commit=$(git rev-parse --short HEAD 2>/dev/null)
    local configured_repo_url
    configured_repo_url=$(get_existing_gcs_env_value MDS_REPO_URL || true)
    configured_repo_url="${configured_repo_url:-${MDS_REPO_URL:-UNSET}}"
    local origin_remote
    origin_remote=$(get_gcs_origin_remote_url "$install_dir")
    local status
    status=$(git status --porcelain 2>/dev/null | wc -l)
    local repo_authority="MATCH"

    if [[ "$configured_repo_url" == "UNSET" ]]; then
        repo_authority="NO CONFIGURED REPO"
    elif [[ "$origin_remote" == "UNAVAILABLE" ]]; then
        repo_authority="NO GIT REMOTE"
    elif [[ "$(normalize_repo_url_for_compare "$configured_repo_url")" != "$(normalize_repo_url_for_compare "$origin_remote")" ]]; then
        repo_authority="MISMATCH"
    fi

    echo -e "    Branch: ${GREEN}${branch}${NC}"
    echo -e "    Commit: ${GREEN}${commit}${NC}"
    echo -e "    Configured Repo: ${GREEN}${configured_repo_url}${NC}"
    echo -e "    Origin Remote: ${GREEN}${origin_remote}${NC}"
    echo -e "    Repo Authority: ${GREEN}${repo_authority}${NC}"
    echo -e "    Repo Access: ${GREEN}$(get_gcs_repo_access_mode "$configured_repo_url")${NC}"

    if [[ "$status" -gt 0 ]]; then
        echo -e "    Status: ${YELLOW}${status} modified files${NC}"
    else
        echo -e "    Status: ${GREEN}Clean${NC}"
    fi

    if [[ "$repo_authority" == "MISMATCH" ]]; then
        log_warn "Configured MDS_REPO_URL does not match the checkout remote. Re-run mds_gcs_init.sh or update_repo_ssh.sh to reconcile runtime repo authority."
    fi

    log_success "Repository verified"
    return 0
}

# Verify Python environment
verify_python_env() {
    local venv_path
    venv_path=$(get_venv_path)

    log_step "Verifying Python environment..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would verify Python environment${NC}"
        return 0
    fi

    if [[ ! -f "${venv_path}/bin/python" ]]; then
        log_error "Python venv not found at: $venv_path"
        return 1
    fi

    local python_version
    python_version=$("${venv_path}/bin/python" --version 2>&1 | grep -oP '\d+\.\d+\.\d+')

    echo -e "    Python: ${GREEN}${python_version}${NC}"
    echo -e "    Venv: ${GREEN}${venv_path}${NC}"

    # Check key packages
    local missing_packages=()
    for pkg in "${GCS_PYTHON_PACKAGES[@]}"; do
        if ! "${venv_path}/bin/python" -c "import $pkg" 2>/dev/null; then
            missing_packages+=("$pkg")
        fi
    done

    if [[ ${#missing_packages[@]} -eq 0 ]]; then
        echo -e "    Packages: ${GREEN}All critical packages installed${NC}"
    else
        echo -e "    Packages: ${RED}Missing: ${missing_packages[*]}${NC}"
        log_error "Required GCS Python dependencies are missing or broken. Rerun dependency setup before starting GCS."
        return 1
    fi

    log_success "Python environment verified"
    return 0
}

# Verify Node.js environment
verify_nodejs_env() {
    if is_dry_run; then
        log_info "Would verify the installed dashboard"
        return 0
    fi
    if [[ "${SKIP_NODEJS_ENV:-false}" == true ]]; then
        log_info "Dashboard build verification skipped (--skip-nodejs-env)"
        return 0
    fi
    if [[ "${SKIP_ENV_CONFIG:-false}" == true ]] && ! get_existing_gcs_env_value MDS_DASHBOARD_ENV_FILE >/dev/null; then
        verify_node_modules
        return
    fi
    local build
    build=$(managed_installer_dashboard locate) || return 1
    log_success "Verified dashboard build at $build"
}

# Test backend import
verify_backend() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    local venv_path
    venv_path=$(get_venv_path)

    log_step "Verifying backend can start..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would test backend import${NC}"
        return 0
    fi

    local owner
    owner=$(get_existing_gcs_env_value MDS_GCS_RUNTIME_USER "$GCS_CONFIG_FILE" || true)
    local -a as_user=()
    if [[ -n "$owner" && "$owner" != "$(id -un)" ]]; then
        as_user=(runuser -u "$owner" --)
    fi
    if "${as_user[@]}" bash -eu -c '
        if [[ -f "$1" ]]; then
            set -a
            source "$1"
            set +a
        fi
        cd -- "$2"
        export PYTHONPATH="$PWD:$PWD/gcs-server:$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
        exec "$3/bin/python" -c "from app_fastapi import app"
    ' -- "$GCS_CONFIG_FILE" "$install_dir" "$venv_path"; then
        log_success "Configured FastAPI backend imported successfully"
        return 0
    fi
    log_error "Backend import failed under the configured GCS environment"
    return 1
}

# Verify firewall rules
verify_firewall() {
    log_step "Verifying firewall rules..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would verify firewall${NC}"
        return 0
    fi

    if ! check_ufw_installed; then
        echo -e "    UFW: ${YELLOW}Not installed${NC}"
        return 0
    fi

    if check_ufw_active; then
        echo -e "    UFW: ${GREEN}Active${NC}"

        # Check key ports
        local ports_ok=true
        for port_proto in "22/tcp" "${MDS_DEFAULT_GCS_API_PORT:-5030}/tcp" "${MDS_DEFAULT_DASHBOARD_PORT:-3030}/tcp" "14550/udp"; do
            if ufw status | grep -q "$port_proto"; then
                echo -e "    Port ${port_proto}: ${GREEN}Open${NC}"
            else
                echo -e "    Port ${port_proto}: ${YELLOW}Not configured${NC}"
                ports_ok=false
            fi
        done
    else
        echo -e "    UFW: ${YELLOW}Inactive${NC}"
    fi

    log_success "Firewall verified"
    return 0
}

verify_git_sync_service() {
    log_step "Verifying git_sync_mds.service..."

    if [[ "${SKIP_SERVICES:-false}" == "true" ]]; then
        echo -e "    git_sync_mds.service: ${DIM}Skipped by request${NC}"
        return 0
    fi

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would verify git_sync_mds.service${NC}"
        return 0
    fi

    if ! command -v systemctl >/dev/null 2>&1; then
        echo -e "    git_sync_mds.service: ${YELLOW}systemctl unavailable${NC}"
        return 0
    fi
    if gcs_managed_without_boot_sync; then
        log_info "Software updates are applied explicitly"
        return 0
    fi

    local enabled_state="disabled"
    local active_state="inactive"

    if systemctl is-enabled --quiet git_sync_mds.service >/dev/null 2>&1; then
        enabled_state="enabled"
    fi

    active_state="$(systemctl is-active git_sync_mds.service 2>/dev/null || echo inactive)"

    echo -e "    Enabled: ${GREEN}${enabled_state}${NC}"
    echo -e "    Active:  ${GREEN}${active_state}${NC}"

    if [[ "$enabled_state" != "enabled" ]]; then
        log_warn "git_sync_mds.service is not enabled"
        return 1
    fi

    if [[ "$active_state" != "active" ]]; then
        log_warn "git_sync_mds.service is not active"
        return 1
    fi

    log_success "git_sync_mds.service verified"
    return 0
}

# =============================================================================
# SUMMARY AND NEXT STEPS
# =============================================================================

# Print final summary
print_summary() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    local venv_path
    venv_path=$(get_venv_path)

    echo ""
    echo -e "${CYAN}+==============================================================================+${NC}"
    echo -e "${CYAN}|${NC}  ${WHITE}INSTALLATION SUMMARY${NC}"
    echo -e "${CYAN}+==============================================================================+${NC}"
    echo ""

    echo -e "  ${WHITE}Installation Directory:${NC} ${install_dir}"
    echo -e "  ${WHITE}Virtual Environment:${NC} ${venv_path}"
    echo -e "  ${WHITE}Dashboard:${NC} $(get_dashboard_path)"
    echo -e "  ${WHITE}Config File:${NC} ${GCS_CONFIG_FILE}"
    echo -e "  ${WHITE}State File:${NC} ${GCS_STATE_FILE}"
    echo ""
}

wait_for_gcs_http() {
    local dashboard_port="$1" api_port="$2" deadline=$((SECONDS + 30))
    while true; do
        if curl -fsS --connect-timeout 1 --max-time 2 "http://127.0.0.1:$dashboard_port/" >/dev/null 2>&1 &&
            curl -fsS --connect-timeout 1 --max-time 2 "http://127.0.0.1:$api_port/api/v1/system/health" >/dev/null 2>&1; then
            return 0
        fi
        (( SECONDS < deadline )) || return 1
        printf '.'
        sleep 1
    done
}

print_next_steps() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}" dashboard_port api_port address active_state boot_state
    dashboard_port=$(get_existing_gcs_env_value MDS_DASHBOARD_PORT || true)
    api_port=$(get_existing_gcs_env_value MDS_GCS_API_PORT || true)
    dashboard_port=${dashboard_port:-${MDS_DEFAULT_DASHBOARD_PORT:-3030}}
    api_port=${api_port:-${MDS_DEFAULT_GCS_API_PORT:-5030}}
    [[ "$dashboard_port" =~ ^[0-9]+$ && "$api_port" =~ ^[0-9]+$ ]] || {
        log_error "Review dashboard/API ports in $GCS_CONFIG_FILE."
        return 1
    }
    active_state=$(systemctl show --property=ActiveState --value mds-gcs.service 2>/dev/null || true)
    boot_state=$(systemctl is-enabled mds-gcs.service 2>/dev/null || true)
    printf '\nGCS service: %s · Start at boot: %s\n' "${active_state:-unknown}" "${boot_state:-disabled or unavailable}"
    if [[ "$active_state" == active || "$active_state" == activating || "$active_state" == reloading ]]; then
        printf 'Checking dashboard'
        if wait_for_gcs_http "$dashboard_port" "$api_port"; then
            printf '\nDashboard ready on this server (HTTP check passed).\n'
        else
            printf '\nWeb startup is not confirmed. Check status and logs below.\n'
        fi
    else
        printf 'GCS is stopped. Choose Run now below to open the dashboard.\n'
    fi
    address=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
    [[ "$address" != *:* ]] || address="[$address]"
    printf 'Dashboard on this server: http://127.0.0.1:%s\n' "$dashboard_port"
    if [[ -n "$address" ]]; then
        printf 'Browser address: http://%s:%s (use this server address if reachable).\n' "$address" "$dashboard_port"
    fi
    printf 'API health: http://127.0.0.1:%s/api/v1/system/health\n' "$api_port"
    if [[ "$(gcs_scalar_option MDS_AUTH_ENABLED "" false)" == true ]]; then
        printf 'Sign in with your dashboard account. New account username: %s.\n' "${AUTH_ADMIN_USER:-admin}"
    else
        printf 'Browser login is disabled; use a trusted network.\n'
    fi
    printf '\nOn this server:\n  cd %q\n  sudo ./tools/mds_gcs_init.sh --run\n' "$install_dir"
    printf '  sudo systemctl status mds-gcs.service\n  sudo journalctl -u mds-gcs.service -n 50 --no-pager\n'
    printf '\nNext: try simulation, enroll an aircraft or restore a station. See docs/guides/gcs-setup.md.\n'
    printf 'Use an SSH tunnel only if direct browser access is unavailable (same guide).\n'
}

# =============================================================================
# MAIN PHASE RUNNER
# =============================================================================

review_installed_gcs_source() {
    # Never authorize an arbitrary manual checkout or a partially verified run.
    if is_dry_run || [[ "${SKIP_REPO:-false}" == true || "${SKIP_ENV_CONFIG:-false}" == true ||
            "${GCS_FIRST_INSTALL:-false}" == true || "$(gcs_state_get_value verified false)" != true ||
            "$(get_existing_gcs_env_value MDS_ACTIVE_CONFIG_BACKEND || true)" != sqlite ]]; then
        return 0
    fi
    local expected
    expected=$(gcs_state_get_value repo_full_commit) || return 1
    # An older completed installation may have only a short SHA on --resume.
    [[ -n "$expected" ]] || return 0
    run_as_gcs_dashboard_user env -u MDS_GCS_RUNTIME_DIR PYTHONPATH="$GCS_INSTALL_DIR" \
        "$(get_venv_path)/bin/python" -B "$GCS_INSTALL_DIR/gcs-server/station_software_update.py" \
        --verified-install "$GCS_CONFIG_FILE" "$expected"
}

run_verify_phase() {
    print_gcs_phase_header "10" "Verification"

    print_section "Component Verification"

    local errors=0

    verify_repository || ((errors++))
    verify_python_env || ((errors++))
    if ! verify_nodejs_env; then
        gcs_state_set_value "verified" "false"
        return 1
    fi
    if ! verify_backend; then
        gcs_state_set_value "verified" "false"
        return 1
    fi
    verify_firewall || ((errors++))
    verify_git_sync_service || ((errors++))

    print_section "Summary"

    if [[ $errors -eq 0 ]]; then
        gcs_state_set_value "verified" "true"
        gcs_state_set_value "verified_at" "$(date -Iseconds)"
    else
        echo ""
        echo -e "  ${WARN} ${YELLOW}Completed with $errors warning(s)${NC}"
        gcs_state_set_value "verified" "partial"
    fi

    print_summary
    return 0
}
