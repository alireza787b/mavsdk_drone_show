#!/bin/bash
# Shared runtime/build limits; the Python parser also owns SDK creation values.

sitl_configure_resource_limits() {
    DOCKER_RESOURCE_ARGS=()
    local prefix="${1:-MDS_SITL_DOCKER}"
    local helper="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tools/sitl_resource_limits.py"
    local arguments
    arguments="$(python3 "$helper" --prefix "$prefix")" || return $?
    if [[ -n "$arguments" ]]; then
        mapfile -t DOCKER_RESOURCE_ARGS <<< "$arguments"
    fi
}
