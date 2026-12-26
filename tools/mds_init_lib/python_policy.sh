#!/bin/bash
# The existing manifest-bound selector only inspects installed interpreters.
[[ -n "${_MDS_PYTHON_POLICY_LOADED:-}" ]] && return 0
_MDS_PYTHON_POLICY_LOADED=1
_MDS_PYTHON_POLICY_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

select_node_python() {
    local selected
    if ! selected=$(python3 "${_MDS_PYTHON_POLICY_ROOT}/tools/python_runtime.py" select \
            --venv "${MDS_INSTALL_DIR}/venv" 2>/dev/null); then
        log_error "No supported Python is available. Use a Debian-family host with Python 3.11–3.13 installed, then rerun setup. The OS Python will not be replaced."
        return 1
    fi
    MDS_NODE_PYTHON="$selected"
    export MDS_NODE_PYTHON
    local version
    version=$("$selected" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))') || return 1
    log_success "Python version: $version ($selected)"
    state_set_value python_version "$version"
}
