#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf 'Run with sudo: sudo bash tools/install_gcs_service.sh\n' >&2
    exit 1
fi

install_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
config=${MDS_GCS_SYSTEM_CONFIG:-/etc/mds/gcs.env}
recovery_only=false
if [[ "${1:-}" == "--recovery-only" ]]; then
    recovery_only=true
fi
if [[ ! -r "$config" || ! -x "$install_dir/venv/bin/gunicorn" ]]; then
    printf 'Finish the GCS install before setting up the service.\n' >&2
    exit 1
fi
account=$(sed -n 's/^MDS_GCS_RUNTIME_USER=//p' "$config" | tail -n 1)
account=${account:-root}
if [[ ! "$account" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || ! id "$account" >/dev/null 2>&1; then
    printf 'The configured GCS service account does not exist. See %s.\n' "$config" >&2
    exit 1
fi

# Escape systemd specifiers and quoted path characters.
escape_unit_path() {
    local path=$1
    [[ "$path" != *$'\n'* && "$path" != *$'\r'* ]] || return 1
    path=${path//\\/\\\\}
    path=${path//\"/\\\"}
    printf '%s' "${path//%/%%}"
}
unit_dir=$(escape_unit_path "$install_dir")
unit_config=$(escape_unit_path "$config")
installer_home=$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)
unit_nvm=$(escape_unit_path "$installer_home/.nvm")
unit=$(mktemp /etc/systemd/system/mds-gcs.XXXXXX)
recovery_unit=$(mktemp /etc/systemd/system/mds-station-recovery-service.XXXXXX)
recovery_path_unit=$(mktemp /etc/systemd/system/mds-station-recovery-path.XXXXXX)
guard_unit=$(mktemp /etc/systemd/system/mds-station-recovery-guard.XXXXXX)
helper_link=/usr/local/lib/mds/station-recovery
helper_stage=
cleanup() {
    rm -f -- "$unit" "$recovery_unit" "$recovery_path_unit" "$guard_unit"
    if [[ -n "$helper_stage" && "$(readlink -- "$helper_link" || true)" != "${helper_stage##*/}" ]]; then
        rm -rf -- "$helper_stage"
    fi
}
trap cleanup EXIT
cat > "$unit" <<EOF
[Unit]
Description=MDS Ground Control Station
Wants=network-online.target
After=network-online.target time-set.target

[Service]
Type=simple
User=$account
Environment=MDS_GCS_SYSTEMD_UNIT=mds-gcs.service
Environment="MDS_GCS_SYSTEM_CONFIG=$unit_config"
Environment="NVM_DIR=$unit_nvm"
ExecStart=/bin/bash "$unit_dir/app/linux_dashboard_start.sh" --prod
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
if [[ "$recovery_only" == false ]]; then
    chmod 0644 "$unit"
    mv -f -- "$unit" /etc/systemd/system/mds-gcs.service
fi
recovery_installed=false
if command -v age >/dev/null && command -v age-keygen >/dev/null &&
        /usr/bin/python3 -IS -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    # Keep the root worker independent of the runtime account's checkout and venv.
    # Install only stdlib recovery leaves and the trusted settings registry.
    helper_parent=/usr/local/lib/mds
    path_state=$(systemctl show --property=LoadState --value mds-station-recovery.path 2>/dev/null || true)
    install -d -o root -g root -m 0755 "$helper_parent"
    helper_stage=$(mktemp -d "$helper_parent/.station-recovery.XXXXXX")
    bundle_leaves=tools/station_recovery_bundle.txt
    mapfile -t leaves < "$install_dir/$bundle_leaves"
    for leaf in "$bundle_leaves" "${leaves[@]}"; do
        install -D -o root -g root -m 0644 "$install_dir/$leaf" "$helper_stage/$leaf"
    done
    /usr/bin/python3 -IS "$helper_stage/tools/mds_station_recovery.py" --config "$config" --checkout "$install_dir" install
    helper_stage=
    helper_tool=$helper_link/tools/mds_station_recovery.py
    config_path=$(realpath -- "$config")
    spool=$(escape_unit_path "$(dirname -- "$config_path")/.station-recovery-$(basename -- "$config_path")")
    cat > "$recovery_unit" <<EOF
[Unit]
Description=MDS protected station recovery worker

[Service]
Type=oneshot
User=root
Environment=PATH=/usr/bin:/bin:/usr/local/bin
ExecStart=/usr/bin/python3 -IS "$helper_tool" run
TimeoutStartSec=infinity
EOF
    cat > "$recovery_path_unit" <<EOF
[Unit]
Description=Watch the MDS protected station recovery mailbox

[Path]
PathExists=$spool/queued.json
Unit=mds-station-recovery.service

[Install]
WantedBy=multi-user.target
EOF
    cat > "$guard_unit" <<EOF
[Service]
ExecStartPre=+/usr/bin/python3 -IS "$helper_tool" guard
EOF
    chmod 0644 "$recovery_unit" "$recovery_path_unit" "$guard_unit"
    install -d -m 0755 /etc/systemd/system/mds-gcs.service.d
    mv -f -- "$guard_unit" /etc/systemd/system/mds-gcs.service.d/70-station-recovery.conf
    mv -f -- "$recovery_unit" /etc/systemd/system/mds-station-recovery.service
    if [[ "$path_state" != masked ]]; then
        mv -f -- "$recovery_path_unit" /etc/systemd/system/mds-station-recovery.path
    fi
    recovery_installed=true
fi
systemctl daemon-reload
if [[ "$recovery_installed" == true ]]; then
    if [[ "$path_state" == loaded ]]; then
        systemctl try-restart mds-station-recovery.path
    elif [[ "$path_state" != masked ]]; then
        systemctl enable --now mds-station-recovery.path
    fi
fi
printf 'GCS systemd service installed.\n'
