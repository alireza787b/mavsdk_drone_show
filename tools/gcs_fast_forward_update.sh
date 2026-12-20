#!/bin/bash
#
# gcs_fast_forward_update.sh - constrained GCS fast-forward updater
#
# This script is intentionally narrow:
# - only fast-forward merges to the reviewed commit
# - no dependency install / frontend rebuild / repo repair
# - restart happens through the canonical linux_dashboard_start.sh launcher
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
START_SCRIPT="${REPO_ROOT}/app/linux_dashboard_start.sh"
UPDATE_LOG="${MDS_GCS_UPDATE_LOG:-/tmp/mds_gcs_update.log}"
RESTART_DELAY_SECONDS="${MDS_GCS_UPDATE_RESTART_DELAY_SECONDS:-2}"

REVIEWED_HEAD="${1:-}"
REVIEWED_TARGET="${2:-}"
REVIEWED_BRANCH="${3:-}"
TARGET_MODE="${4:-}"

log() {
    local message="$1"
    printf '[%s] [gcs-runtime-update] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$message" >> "$UPDATE_LOG"
}

fail() {
    local message="$1"
    log "ERROR: ${message}"
    exit 1
}

commit_pattern='^([0-9a-f]{40}|[0-9a-f]{64})$'
if [[ ! "$REVIEWED_HEAD" =~ $commit_pattern || ! "$REVIEWED_TARGET" =~ $commit_pattern || -z "$REVIEWED_BRANCH" ]]; then
    fail "reviewed branch and full Git revisions are required"
fi

if [[ "$TARGET_MODE" != "sitl" && "$TARGET_MODE" != "real" ]]; then
    fail "target mode must be 'sitl' or 'real'"
fi

if [[ ! -x "$START_SCRIPT" ]]; then
    fail "launcher not found or not executable at ${START_SCRIPT}"
fi

cd "$REPO_ROOT"

git_dir="$(git rev-parse --absolute-git-dir)" || fail "Git checkout is unavailable"
exec 9>"$git_dir/mds-runtime-update.lock"
flock -n 9 || fail "Another GCS update is in progress"
current_commit="$(git rev-parse --verify HEAD)" || fail "Installed revision is unavailable"
current_branch="$(git symbolic-ref --quiet --short HEAD)" || fail "Current branch is unavailable"
worktree_status="$(git status --porcelain --untracked-files=normal)" || fail "Working tree could not be checked"
if [[ "$REVIEWED_HEAD" != "$current_commit" || "$REVIEWED_BRANCH" != "$current_branch" || -n "$worktree_status" ]]; then
    fail "Checkout changed since the update was reviewed"
fi
log "Starting controlled fast-forward update current=${current_commit} branch=${current_branch} target=${REVIEWED_TARGET} mode=${TARGET_MODE}"

git merge --ff-only "$REVIEWED_TARGET" >> "$UPDATE_LOG" 2>&1 || fail "Reviewed revision could not be applied"

updated_commit="$(git rev-parse --verify HEAD)" || fail "Could not read the applied revision"
[[ "$updated_commit" == "$REVIEWED_TARGET" ]] || fail "Checkout does not match the reviewed revision"
log "Fast-forward complete new_commit=${updated_commit}"

# Runtime schedules its own restart after it has reaped this Git worker.
if [[ "${5:-}" == "--apply-only" ]]; then
    exit 0
fi

sleep "$RESTART_DELAY_SECONDS"
exec 9>&-
if [[ "${MDS_GCS_SYSTEMD_UNIT:-}" == "mds-gcs.service" ]]; then
    exec systemctl --no-block restart mds-gcs.service >> "$UPDATE_LOG" 2>&1
fi
exec "$START_SCRIPT" --prod --"$TARGET_MODE" >> "$UPDATE_LOG" 2>&1
