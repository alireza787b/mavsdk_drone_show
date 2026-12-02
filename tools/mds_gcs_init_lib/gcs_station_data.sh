#!/bin/bash
# Save the first-install inputs before phases can be interrupted. Keep the
# pending record beside the installer state, independent of Python and jq.
# The caller holds the installer lock until configuration finishes.
gcs_first_install_options() {
    local pending="${GCS_STATE_FILE}.first-install"
    local mode="${GCS_INITIAL_MODE:-}" bundle="${GCS_RESTORE_BUNDLE:-}"
    local owner="${MDS_GCS_RUNTIME_USER:-}" root="${MDS_DATA_ROOT:-}"
    if [[ -L "$GCS_CONFIG_FILE" && ! -f "$GCS_CONFIG_FILE" ]]; then
        log_error "The GCS configuration link has no readable target: $GCS_CONFIG_FILE"
        return 1
    fi
    if [[ -f "$pending" && ! ( "${FORCE:-false}" == true && ! -e "$GCS_CONFIG_FILE" ) ]]; then
        local -a saved
        mapfile -t saved < "$pending" || return 1
        if [[ "${#saved[@]}" != 5 || "${saved[0]}" != "$GCS_INSTALL_DIR" ||
              -n "$mode" && "$mode" != "${saved[1]}" || -n "$bundle" && "$bundle" != "${saved[2]}" ||
              -n "$owner" && "$owner" != "${saved[3]}" || -n "$root" && "$root" != "${saved[4]}" ||
              "$SKIP_ENV_CONFIG" == true ]]; then
            log_error "First-install options differ from the pending installation at $pending."
            return 1
        fi
        GCS_INITIAL_MODE="${saved[1]}" GCS_RESTORE_BUNDLE="${saved[2]}"
        MDS_GCS_RUNTIME_USER="${saved[3]}" MDS_DATA_ROOT="${saved[4]}"
    elif [[ -f "$GCS_CONFIG_FILE" || "$SKIP_ENV_CONFIG" == true ]]; then
        if [[ -n "$mode$bundle" ]]; then
            log_error "Existing stations restore a project in Mission Config → Backup."
            return 1
        fi
        return 0
    else
        GCS_INITIAL_MODE="${mode:-real}"
        MDS_GCS_RUNTIME_USER="$(gcs_git_sync_service_user)" || return 1
        MDS_DATA_ROOT="${root:-$(gcs_git_sync_service_home "$MDS_GCS_RUNTIME_USER")/.local/share/mds}"
        local option tmp
        for option in "$GCS_INSTALL_DIR" "$bundle" "$MDS_DATA_ROOT" "$MDS_GCS_RUNTIME_USER"; do
            if [[ "$option" == *$'\n'* || "$option" == *$'\r'* ]]; then
                log_error "First-install paths and account names must fit on one line."
                return 1
            fi
        done
        [[ "$MDS_DATA_ROOT" == /* ]] || { log_error "MDS_DATA_ROOT must be absolute"; return 1; }
        if [[ -n "$bundle" && ! -f "$bundle" ]]; then
            log_error "Project backup not found: $bundle"
            return 1
        fi
        tmp=$(mktemp "${pending}.XXXXXX") || return 1
        if ! printf '%s\n' "$GCS_INSTALL_DIR" "$GCS_INITIAL_MODE" "$bundle" "$MDS_GCS_RUNTIME_USER" "$MDS_DATA_ROOT" > "$tmp" ||
           ! mv -fT "$tmp" "$pending"; then
            rm -f -- "$tmp"
            return 1
        fi
    fi
    GCS_FIRST_INSTALL=true
}

# Initialize both modes before publishing the environment that points the
# launcher at SQLite. A normal reinstall preserves the host's storage choice.
prepare_gcs_station_data() {
    if [[ -e "$GCS_CONFIG_FILE" ]]; then
        if [[ -n "${GCS_RESTORE_BUNDLE:-}" && "${GCS_FIRST_INSTALL:-false}" != true ]]; then
            log_error "This station is configured. Open Mission Config → Backup to restore a project."
            return 1
        fi
        return 0
    fi
    if is_dry_run; then
        log_info "Would initialize the REAL and SITL project databases"
        return 0
    fi
    local runtime_user data_root mode runtime_dir legacy="$GCS_INSTALL_DIR/runtime_data"
    runtime_user="$(gcs_git_sync_service_user)" || return 1
    data_root="${MDS_DATA_ROOT:-$(gcs_git_sync_service_home "$runtime_user")/.local/share/mds}"
    [[ "$data_root" == /* && "$data_root" != *$'\n'* && "$data_root" != *$'\r'* ]] || {
        log_error "Station data needs an absolute, single-line directory path"
        return 1
    }
    data_root=$(realpath -m -- "$data_root") || return 1
    local -a as_user=() source=()
    if [[ "$runtime_user" != "$(id -un)" ]]; then
        as_user=(runuser -u "$runtime_user" --)
    fi
    for mode in real sitl; do
        source=()
        if [[ "$mode" == "${GCS_INITIAL_MODE:-real}" && -n "${GCS_RESTORE_BUNDLE:-}" ]]; then
            source=(--restore-bundle "$GCS_RESTORE_BUNDLE")
        fi
        "${as_user[@]}" "$GCS_INSTALL_DIR/venv/bin/python" "$GCS_INSTALL_DIR/tools/mds_station_data.py" \
            initialize --data-root "$data_root" --mode "$mode" "${source[@]}" || return 1
    done
    # A missing host env can also mean a lost installation config. Check the
    # legacy records before publishing a binding to the new runtime directory.
    runtime_dir=$("${as_user[@]}" "$GCS_INSTALL_DIR/venv/bin/python" "$GCS_INSTALL_DIR/tools/mds_station_data.py" \
        prepare-runtime --data-root "$data_root" --check-legacy-runtime "$legacy") || return 1
    [[ "$runtime_dir" == "$data_root/runtime" ]] || { log_error "Could not verify the prepared GCS runtime path"; return 1; }
    GCS_STATION_ENV=$(printf 'MDS_ACTIVE_CONFIG_BACKEND=sqlite\nMDS_DATA_ROOT=%s\nMDS_GCS_RUNTIME_DIR=%s\nMDS_LOG_DIR=%s\nMDS_GCS_RUNTIME_USER=%s' \
        "$(gcs_env_literal "$data_root")" "$(gcs_env_literal "$runtime_dir")" "$(gcs_env_literal "$runtime_dir/logs/sessions")" "$runtime_user")
}


# Check the published bindings from the runtime account in a clean shell, just
# as the dashboard launcher reads them. A root-only database is insufficient.
verify_first_station_config() {
    [[ "${GCS_FIRST_INSTALL:-false}" == true ]] || return 0
    local -a as_user=()
    if [[ "$MDS_GCS_RUNTIME_USER" != "$(id -un)" ]]; then
        as_user=(runuser -u "$MDS_GCS_RUNTIME_USER" --)
    fi
    "${as_user[@]}" bash -eu -c '
        unset MDS_ACTIVE_CONFIG_BACKEND MDS_DATA_ROOT MDS_MODE MDS_GCS_RUNTIME_USER MDS_GCS_RUNTIME_DIR
        set -a
        source "$1"
        set +a
        [[ "$MDS_MODE" == "$3" && "$MDS_ACTIVE_CONFIG_BACKEND" == sqlite &&
           "$MDS_DATA_ROOT" == "$(realpath -m -- "$4")" && "$MDS_GCS_RUNTIME_USER" == "$(id -un)" &&
           "$MDS_GCS_RUNTIME_DIR" == "$MDS_DATA_ROOT/runtime" ]]
        exec "$2/venv/bin/python" "$2/tools/mds_station_data.py" verify-config
    ' -- "$GCS_CONFIG_FILE" "$GCS_INSTALL_DIR" "$GCS_INITIAL_MODE" "$MDS_DATA_ROOT"
}
