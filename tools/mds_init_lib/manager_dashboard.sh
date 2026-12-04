# Shared by the node installer and the recurring MAVLink management update.
# Run in a subshell because the native package defines readonly shell globals.
mds_router_dashboard_current() {
    local tool
    tool="$(dirname "${BASH_SOURCE[0]}")/../manager_dashboard_version.py"
    python3 "$tool" "$3" /api/v1/status "$1/mavlink-anywhere" "$2" >/dev/null
}

mds_install_router_dashboard() (
    local install_dir="$1" ref="$2" listen="$3"
    (
        cd "$install_dir" || exit 1
        if [[ -f lib/dashboard.sh ]]; then
            source ./lib/dashboard.sh || exit 1
            if ! install_dashboard_binary "$ref"; then
                declare -F build_dashboard_binary_from_source >/dev/null || exit 1
                build_dashboard_binary_from_source || exit 1
            fi
            setup_dashboard_service "$listen" || exit 1
        else
            ./configure_mavlink_router.sh --install-dashboard --dashboard-listen "$listen" || exit 1
        fi
    ) || exit 1
    # systemd can report active while the HTTP listener is still starting.
    local attempt
    for attempt in 1 2 3 4 5; do
        mds_router_dashboard_current "$install_dir" "$ref" "$listen" && exit 0
        [[ "$attempt" == 5 ]] || sleep 0.25
    done
    echo "Requested MAVLink dashboard version could not be verified" >&2
    exit 1
)
