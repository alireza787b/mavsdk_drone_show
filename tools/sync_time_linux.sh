#!/usr/bin/env bash
set -u

time_units() {
    # Read the distribution's and administrator's timedated unit lists.
    {
        timeout --foreground --kill-after=1s 2s systemd-analyze cat-config systemd/ntp-units.d 2>/dev/null || true
        printf '%s\n' chrony.service chronyd.service ntpsec.service ntp.service ntpd.service openntpd.service systemd-timesyncd.service
    } | awk 'NF == 1 && $1 ~ /^[[:alnum:]_.@:-]+[.]service$/ && !seen[$1]++ { print $1 }'
}

# Systemd owns the clock and keeps trying its configured sources after startup.
clock_properties() {
    timeout --foreground --kill-after=1s 2s timedatectl show --property=CanNTP --property=NTP \
        --property=NTPSynchronized 2>/dev/null
}

has_property() {
    [[ $'\n'$1$'\n' == *$'\n'"$2"$'\n'* ]]
}

clock_state() {
    local properties
    properties=$(clock_properties) || return 2
    if ! has_property "$properties" NTP=yes; then
        return 3
    fi
    if command -v chronyc >/dev/null &&
        timeout --foreground --kill-after=1s 2s systemctl is-active --quiet chrony.service chronyd.service; then
        timeout --foreground --kill-after=1s 2s chronyc -n waitsync 1 >/dev/null 2>&1 || return 1
    else
        has_property "$properties" NTPSynchronized=yes || return 1
    fi
}

report_clock() {
    case "$1" in
        0) printf 'Host clock synchronized by its OS time service.\n' ;;
        1|124|137) printf 'Host clock synchronization is unconfirmed. Check the OS time service and its sources.\n' ;;
        2) printf 'Host clock synchronization status unavailable.\n' ;;
        3) printf 'No active OS time service was reported.\n' ;;
    esac
    return "$1"
}

unit_properties() {
    timeout --foreground --kill-after=1s 2s systemctl show --property=LoadState \
        --property=ActiveState --property=UnitFileState -- "$1" 2>/dev/null
}

enable_clock() {
    local properties unit details active= enabled= available=
    local -a units
    if ! properties=$(clock_properties); then
        report_clock 2
        return
    fi

    mapfile -t units < <(time_units)
    for unit in "${units[@]}"; do
        details=$(unit_properties "$unit")
        has_property "$details" LoadState=loaded || continue
        if has_property "$details" ActiveState=active; then
            active=$unit
            break
        fi
        if has_property "$details" UnitFileState=enabled; then
            enabled=${enabled:-$unit}
        fi
        available=${available:-$unit}
    done

    if [[ -n "$active" ]]; then
        if has_property "$details" UnitFileState=disabled || has_property "$details" UnitFileState=enabled-runtime; then
            if ! timeout --foreground --kill-after=1s 4s systemctl --no-ask-password enable -- "$active"; then
                printf 'OS time service %s is active. Could not enable it at boot.\n' "$active"
                return 1
            fi
        fi
        printf 'Using the existing OS time service %s.\n' "$active"
        return 0
    fi
    if has_property "$properties" NTP=yes; then
        printf 'Using the existing OS time service.\n'
        return 0
    fi

    unit=${enabled:-$available}
    if [[ -n "$unit" ]]; then
        if timeout --foreground --kill-after=1s 4s systemctl --no-ask-password --no-block enable --now -- "$unit"; then
            printf 'Startup requested for OS time service %s.\n' "$unit"
            return 0
        fi
        printf 'Could not enable OS time service %s.\n' "$unit"
        return 1
    fi
    printf 'No supported OS time service is available. Enable the host time service before relying on network time.\n'
    return 1
}

needs_provider() {
    local properties unit details packages
    local -a units
    properties=$(clock_properties) || return 1
    has_property "$properties" CanNTP=no || return 1
    packages=$(dpkg-query -W -f='${db:Status-Status} ${Provides}\n') || return 1
    if grep -Eq '^installed .*\btime-daemon\b' <<< "$packages"; then
        return 1
    fi
    mapfile -t units < <(time_units)
    for unit in "${units[@]}"; do
        details=$(unit_properties "$unit")
        has_property "$details" LoadState=not-found || return 1
    done
}

poll_clock() {
    local status
    while true; do
        status=0
        clock_state || status=$?
        [[ "$status" == 1 ]] || return "$status"
        sleep 1
    done
}

run_bounded() {
    local seconds=$1 mode=$2
    local status=0
    timeout --kill-after=1s "$seconds" bash "$0" "$mode" || status=$?
    if [[ "$status" == 124 || "$status" == 137 ]]; then
        report_clock "$status"
    else
        return "$status"
    fi
}

case "${1:---status}" in
    --enable) run_bounded 8s --enable-host ;;
    --prepare) run_bounded 13s --prepare-host ;;
    --needs-provider) timeout --kill-after=1s 5s bash "$0" --check-provider ;;
    --wait) run_bounded 8s --poll ;;
    --enable-host) enable_clock ;;
    --check-provider) needs_provider ;;
    --status|--poll|--prepare-host)
        if [[ "${1:-}" == --prepare-host ]]; then
            enable_clock || exit $?
        fi
        status=0
        if [[ "${1:---status}" == --status ]]; then
            clock_state || status=$?
        else
            poll_clock || status=$?
        fi
        report_clock "$status"
        ;;
    *) printf 'Usage: %s [--status|--wait|--enable|--prepare]\n' "$0" >&2; exit 2 ;;
esac
