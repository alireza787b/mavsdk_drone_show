#!/bin/bash
# =============================================================================
# MDS GCS Initialization Library: Services
# =============================================================================
# Version: 1.0.0
# Description: Reconcile GCS-side system services after env configuration
# Author: MDS Team
# =============================================================================

# Prevent double-sourcing
[[ -n "${_MDS_GCS_SERVICES_LOADED:-}" ]] && return 0
_MDS_GCS_SERVICES_LOADED=1

# systemd owns the saved boot policy; no parallel installer setting or supervisor.
set_gcs_autostart() {
    local enabled="$1" install_dir="${GCS_INSTALL_DIR:-$(pwd)}" unit_state
    if is_dry_run; then
        log_step "[DRY-RUN] Start at boot: $enabled"
        return 0
    fi
    unit_state=$(systemctl show --property=LoadState --value mds-gcs.service 2>/dev/null || true)
    case "$unit_state" in
        not-found)
            if [[ "$enabled" == false ]]; then
                printf 'Manual startup selected.\n'
                return 0
            fi
            MDS_GCS_SYSTEM_CONFIG="$GCS_CONFIG_FILE" bash "$install_dir/tools/install_gcs_service.sh" || return 1
            ;;
        loaded)
            if command -v age >/dev/null && command -v age-keygen >/dev/null &&
                [[ "$(systemctl show --property=LoadState --value mds-station-recovery.path 2>/dev/null || true)" == not-found ]]; then
                MDS_GCS_SYSTEM_CONFIG="$GCS_CONFIG_FILE" bash "$install_dir/tools/install_gcs_service.sh" --recovery-only || return 1
            fi
            ;;
        masked)
            log_error "mds-gcs.service is masked. Review the service before changing startup."
            return 1
            ;;
        *)
            log_error "Could not read the GCS systemd service. Check systemd before changing startup."
            return 1
            ;;
    esac
    if [[ "$enabled" == true ]]; then
        systemctl enable mds-gcs.service || return 1
        printf 'Autostart enabled for the next boot. systemd keeps GCS running.\n'
    else
        systemctl disable mds-gcs.service || return 1
        printf 'Autostart disabled. The current GCS session keeps running.\n'
    fi
}

configure_gcs_autostart() {
    local requested="${GCS_AUTOSTART:-}" choice default=2
    if [[ -z "$requested" && "${NON_INTERACTIVE:-false}" != true ]]; then
        systemctl is-enabled --quiet mds-gcs.service 2>/dev/null && default=1
        printf '\nStartup\n  [1] Start at boot\n  [2] Manual startup\n\n'
        prompt_input "Startup" "$default" choice || return 1
        case "$choice" in
            1) requested=true ;;
            2) requested=false ;;
            *) log_error "Choose 1 or 2."; return 1 ;;
        esac
    fi
    [[ -n "$requested" ]] || return 0
    set_gcs_autostart "$requested"
}

# Run now and boot policy are separate decisions, owned by the same unit.
start_gcs_now() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}" unit_state active_state
    if is_dry_run; then
        log_step "[DRY-RUN] Start mds-gcs.service now"
        return 0
    fi
    unit_state=$(systemctl show --property=LoadState --value mds-gcs.service 2>/dev/null || true)
    case "$unit_state" in
        not-found)
            MDS_GCS_SYSTEM_CONFIG="$GCS_CONFIG_FILE" bash "$install_dir/tools/install_gcs_service.sh" || return 1
            ;;
        loaded) ;;
        *) log_error "Cannot start mds-gcs.service ($unit_state). Check systemctl status mds-gcs.service."; return 1 ;;
    esac
    active_state=$(systemctl show --property=ActiveState --value mds-gcs.service 2>/dev/null || true)
    case "$active_state" in
        active|activating|reloading) log_info "GCS service is $active_state." ;;
        deactivating) log_error "GCS is stopping. Wait, then run sudo systemctl start mds-gcs.service."; return 1 ;;
        *) systemctl start mds-gcs.service || return 1 ;;
    esac
}

configure_gcs_run_now() {
    if can_prompt && confirm "Run GCS now?" y; then
        start_gcs_now || return 1
    fi
}

gcs_git_sync_service_user() {
    printf '%s\n' "${MDS_GCS_RUNTIME_USER:-$(id -un 2>/dev/null || echo root)}"
}

gcs_git_sync_service_home() {
    if [[ -n "${MDS_GCS_RUNTIME_HOME:-}" ]]; then
        printf '%s\n' "${MDS_GCS_RUNTIME_HOME}"
        return 0
    fi

    local runtime_user="${1:-$(gcs_git_sync_service_user)}"
    local passwd_home=""
    passwd_home="$(getent passwd "$runtime_user" 2>/dev/null | cut -d: -f6 || true)"
    if [[ -n "$passwd_home" ]]; then
        printf '%s\n' "$passwd_home"
    else
        printf '/root\n'
    fi
}

install_gcs_git_sync_service() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    local installer="${install_dir}/tools/git_sync_mds/install_git_sync_mds.sh"
    local runtime_user
    runtime_user="$(gcs_git_sync_service_user)"
    local runtime_home
    runtime_home="$(gcs_git_sync_service_home "$runtime_user")"

    log_step "Reconciling git_sync_mds.service..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would run: MDS_HOME=${runtime_home} MDS_INSTALL_DIR=${install_dir} ${installer} ${runtime_user}${NC}"
        return 0
    fi

    if [[ ! -f "$installer" ]]; then
        log_error "Git sync service installer not found: $installer"
        return 1
    fi

    env \
        MDS_USER="$runtime_user" \
        MDS_HOME="$runtime_home" \
        MDS_INSTALL_DIR="$install_dir" \
        bash "$installer" "$runtime_user"
}

gcs_managed_without_boot_sync() {
    [[ "$(get_existing_gcs_env_value MDS_ACTIVE_CONFIG_BACKEND 2>/dev/null)" == "sqlite" ]] &&
        [[ "$(systemctl show --property=LoadState --value git_sync_mds.service 2>/dev/null)" == "not-found" ]]
}

reconcile_gcs_recovery() {
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}" unit_state
    if is_dry_run || ! command -v age >/dev/null || ! command -v age-keygen >/dev/null; then
        return 0
    fi
    unit_state=$(systemctl show --property=LoadState --value mds-gcs.service 2>/dev/null || true)
    if [[ "$unit_state" == loaded ]]; then
        MDS_GCS_SYSTEM_CONFIG="$GCS_CONFIG_FILE" bash "$install_dir/tools/install_gcs_service.sh" --recovery-only
    fi
}

run_services_phase() {
    print_gcs_phase_header "9" "Services"

    if [[ "${SKIP_SERVICES:-false}" == "true" ]]; then
        log_info "Skipping services phase (--skip-services)"
        return 0
    fi
    reconcile_gcs_recovery || return 1
    if gcs_managed_without_boot_sync; then
        log_info "Software updates are applied explicitly in GCS Runtime or through the installer"
        return 0
    fi

    print_section "System Service Reconciliation"
    install_gcs_git_sync_service || return 1

    log_success "GCS services phase completed"
    return 0
}
