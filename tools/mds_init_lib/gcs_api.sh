#!/bin/bash
# Shared station API address and credential discovery for companion shell tools.

read_gcs_env_value() {
    local file="$1" key="$2"
    [[ -f "$file" ]] || return 1
    awk -v key="$key" '
        $0 ~ "^[[:space:]]*" key "=" {
            value = substr($0, index($0, "=") + 1)
            sub(/^[[:space:]]+/, "", value)
            sub(/[[:space:]]+$/, "", value)
        }
        END {
            quote = substr(value, 1, 1)
            if (length(value) >= 2 && (quote == "\047" || quote == "\042") &&
                substr(value, length(value), 1) == quote) {
                value = substr(value, 2, length(value) - 2)
            }
            print value
        }
    ' "$file"
}

normalize_gcs_api_base_url() {
    local url="$1"
    while [[ "$url" == */ ]]; do
        url="${url%/}"
    done
    case "$url" in
        */api/v1/fleet/candidates/announce) url="${url%/api/v1/fleet/candidates/announce}" ;;
        */api/v1/fleet/node-boot-status) url="${url%/api/v1/fleet/node-boot-status}" ;;
        */api/v1) url="${url%/api/v1}" ;;
        */api) url="${url%/api}" ;;
    esac
    [[ -n "$url" ]] || return 1
    printf '%s\n' "$url"
}

resolve_gcs_api_base_url() {
    local explicit_url="$1" local_env_path="$2" explicit_host="${3:-}"
    local url="${explicit_url:-${MDS_GCS_API_BASE_URL:-}}"
    local host="${explicit_host:-${MDS_GCS_IP:-${GCS_IP:-}}}"
    local port="${MDS_GCS_API_PORT:-}"

    if [[ -z "$url" ]]; then
        url="$(read_gcs_env_value "$local_env_path" MDS_GCS_API_BASE_URL || true)"
    fi
    if [[ -n "$url" ]]; then
        normalize_gcs_api_base_url "$url"
        return
    fi

    if [[ -z "$host" ]]; then
        host="$(read_gcs_env_value "$local_env_path" MDS_GCS_IP || true)"
    fi
    if [[ -z "$host" ]]; then
        host="$(read_gcs_env_value "$local_env_path" GCS_IP || true)"
    fi
    [[ -n "$host" ]] || return 1

    if [[ -z "$port" ]]; then
        port="$(read_gcs_env_value "$local_env_path" MDS_GCS_API_PORT || true)"
    fi
    if [[ "$host" == *:* && "$host" != \[*\] ]]; then
        host="[$host]"
    fi
    printf 'http://%s:%s\n' "$host" "${port:-${MDS_DEFAULT_GCS_API_PORT:-5030}}"
}

read_gcs_api_token() {
    local local_env_path="$1" explicit_token_file="${2:-}"
    local token_file="${explicit_token_file:-${MDS_GCS_API_TOKEN_FILE:-}}"
    local token

    if [[ -z "$token_file" ]]; then
        token_file="$(read_gcs_env_value "$local_env_path" MDS_GCS_API_TOKEN_FILE || true)"
    fi
    [[ -n "$token_file" && -r "$token_file" ]] || return 1

    token="$(tr -d '\r\n' < "$token_file")" || return 1
    [[ -n "$token" ]] || return 1
    printf '%s\n' "$token"
}
