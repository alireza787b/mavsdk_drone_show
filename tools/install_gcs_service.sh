#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf 'Run with sudo: sudo bash tools/install_gcs_service.sh\n' >&2
    exit 1
fi

install_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
config=${MDS_GCS_SYSTEM_CONFIG:-/etc/mds/gcs.env}
if [[ ! -r "$config" || ! -x "$install_dir/venv/bin/gunicorn" ]]; then
    printf 'Finish the GCS install before setting up the service.\n' >&2
    exit 1
fi
account=$(sed -n 's/^MDS_GCS_RUNTIME_USER=//p' "$config" | tail -n 1)
if [[ -n "$account" && "$account" != root ]]; then
    printf 'This service installer expects the default root GCS account. See the service account in %s.\n' "$config" >&2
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
trap 'rm -f -- "$unit"' EXIT
cat > "$unit" <<EOF
[Unit]
Description=MDS Ground Control Station
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=root
Environment=MDS_GCS_SYSTEMD_UNIT=mds-gcs.service
Environment="MDS_GCS_SYSTEM_CONFIG=$unit_config"
Environment="NVM_DIR=$unit_nvm"
ExecStart=/bin/bash "$unit_dir/app/linux_dashboard_start.sh" --prod
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "$unit"
mv -f -- "$unit" /etc/systemd/system/mds-gcs.service
systemctl daemon-reload
printf 'Service installed. Start at boot with sudo systemctl enable --now mds-gcs.service\n'
