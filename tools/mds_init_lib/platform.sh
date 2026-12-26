#!/bin/bash
# Shared hardware eligibility for bootstrap and native service reconciliation.
[[ -n "${_MDS_PLATFORM_LOADED:-}" ]] && return 0
_MDS_PLATFORM_LOADED=1

# Check if running on Raspberry Pi
is_raspberry_pi() {
    [[ -f /proc/device-tree/model ]] && grep -qi "raspberry" /proc/device-tree/model 2>/dev/null
}

