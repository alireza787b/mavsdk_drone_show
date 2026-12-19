#!/bin/bash
# =============================================================================
# MDS GCS Initialization Library: Repository Setup
# =============================================================================
# Version: 4.4.0
# Description: Fetch station software from the configured repository
# Author: MDS Team
# =============================================================================

# Prevent double-sourcing
[[ -n "${_MDS_GCS_REPO_LOADED:-}" ]] && return 0
_MDS_GCS_REPO_LOADED=1

_GCS_REPO_RUNTIME_PATH_HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/shell_runtime_paths.sh"
# shellcheck disable=SC1090
source "${_GCS_REPO_RUNTIME_PATH_HELPER}"

# =============================================================================
# CONSTANTS
# =============================================================================

readonly GCS_DEFAULT_SSH_KEY_PATH="$(mds_resolve_user_home)/.ssh/mds_gcs_deploy_key"
GCS_SSH_KEY_PATH=""
GCS_SSH_KEY_PUB=""

sync_gcs_ssh_key_paths() {
    if [[ -n "${MDS_GIT_SSH_KEY_FILE:-}" ]]; then
        GCS_SSH_KEY_PATH="${MDS_GIT_SSH_KEY_FILE}"
    else
        GCS_SSH_KEY_PATH="${GCS_DEFAULT_SSH_KEY_PATH}"
    fi
    GCS_SSH_KEY_PUB="${GCS_SSH_KEY_PATH}.pub"
}

gcs_ssh_key_is_explicit() {
    [[ -n "${MDS_GIT_SSH_KEY_FILE:-}" ]]
}

gcs_git_ssh_command() {
    sync_gcs_ssh_key_paths
    printf 'ssh -i %q -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new' "$GCS_SSH_KEY_PATH"
}

is_github_ssh_repo_url() {
    [[ "${1:-}" == git@github.com:* ]]
}

prepare_gcs_ssh_runtime() {
    sync_gcs_ssh_key_paths
    local gcs_home
    gcs_home="$(gcs_runtime_home)" || return 1
    mkdir -p "${gcs_home}/.ssh"
    chmod 700 "${gcs_home}/.ssh"

    if [[ -f "$GCS_SSH_KEY_PATH" ]]; then
        chmod 600 "$GCS_SSH_KEY_PATH"
    fi

    if [[ -f "$GCS_SSH_KEY_PUB" ]]; then
        chmod 644 "$GCS_SSH_KEY_PUB"
    fi

    if ! grep -q "github.com" "${gcs_home}/.ssh/known_hosts" 2>/dev/null; then
        ssh-keyscan -t ed25519 github.com >> "${gcs_home}/.ssh/known_hosts" 2>/dev/null || true
    fi
}

configure_repo_ssh_command() {
    local repo_dir="$1"
    local repo_url="$2"

    if ! [[ -d "${repo_dir}/.git" ]]; then
        return 0
    fi

    if is_github_ssh_repo_url "$repo_url"; then
        git -C "$repo_dir" config core.sshCommand "$(gcs_git_ssh_command)"
    else
        git -C "$repo_dir" config --unset-all core.sshCommand >/dev/null 2>&1 || true
    fi
}

reconcile_gcs_repo_checkout_remote() {
    local repo_dir="$1"
    local repo_url="$2"
    local current_remote=""

    if ! [[ -d "${repo_dir}/.git" ]]; then
        return 0
    fi

    current_remote=$(git -C "$repo_dir" config --get remote.origin.url 2>/dev/null || echo "")
    if [[ -n "$current_remote" && "$current_remote" != "$repo_url" ]]; then
        log_info "Updating remote URL..."
        log_info "  From: $current_remote"
        log_info "  To:   $repo_url"
        run_gcs_git_command "$repo_url" -C "$repo_dir" remote set-url origin "$repo_url" || {
            log_error "Failed to update remote URL"
            return 1
        }
        log_success "Remote URL updated"
    fi

    configure_repo_ssh_command "$repo_dir" "$repo_url"
    return 0
}

is_github_https_repo_url() {
    [[ "${1:-}" == https://github.com/* ]]
}

gcs_should_use_https_access() {
    local repo_url="${1:-${REPO_URL:-}}"

    if is_github_ssh_repo_url "$repo_url"; then
        return 1
    fi

    if [[ "${USE_HTTPS:-false}" == "true" ]]; then
        return 0
    fi

    if is_github_https_repo_url "$repo_url"; then
        return 0
    fi

    if gcs_git_auth_enabled; then
        return 0
    fi

    return 1
}

gcs_git_auth_enabled() {
    [[ -n "${MDS_GIT_AUTH_TOKEN_FILE:-}" && -r "${MDS_GIT_AUTH_TOKEN_FILE}" ]]
}

gcs_runtime_home() {
    mds_resolve_user_home
}

gcs_git_askpass_path() {
    local gcs_home
    gcs_home="$(gcs_runtime_home)"
    printf '%s\n' "${gcs_home}/.cache/mds-runtime/mds_gcs_git_askpass_runtime.sh"
}

prepare_gcs_git_askpass() {
    local askpass_path
    local askpass_dir
    askpass_path="$(gcs_git_askpass_path)"
    askpass_dir="$(dirname "$askpass_path")"

    if [[ -x "$askpass_path" ]]; then
        return 0
    fi

    mkdir -p "$askpass_dir"
    chmod 700 "$(dirname "$askpass_dir")" "$askpass_dir" 2>/dev/null || true

    cat >"$askpass_path" <<'EOF'
#!/bin/sh
prompt="${1:-}"
if printf '%s' "$prompt" | grep -qi 'username'; then
    printf '%s\n' "${MDS_GIT_AUTH_USERNAME:-x-access-token}"
    exit 0
fi
if [ -n "${MDS_GIT_AUTH_TOKEN_FILE:-}" ] && [ -r "${MDS_GIT_AUTH_TOKEN_FILE}" ]; then
    tr -d '\r\n' < "${MDS_GIT_AUTH_TOKEN_FILE}"
    exit 0
fi
exit 1
EOF

    chmod 700 "$askpass_path"
}

run_gcs_git_command() {
    local repo_url="$1"
    shift

    if is_github_ssh_repo_url "$repo_url"; then
        GIT_SSH_COMMAND="$(gcs_git_ssh_command)" git "$@"
    elif is_github_https_repo_url "$repo_url" && gcs_git_auth_enabled; then
        prepare_gcs_git_askpass
        env \
            GIT_TERMINAL_PROMPT=0 \
            GIT_ASKPASS_REQUIRE=force \
            GIT_ASKPASS="$(gcs_git_askpass_path)" \
            MDS_GIT_AUTH_USERNAME="${MDS_GIT_AUTH_USERNAME:-x-access-token}" \
            MDS_GIT_AUTH_TOKEN_FILE="${MDS_GIT_AUTH_TOKEN_FILE:-}" \
            git -c credential.username="${MDS_GIT_AUTH_USERNAME:-x-access-token}" "$@"
    else
        git "$@"
    fi
}

# =============================================================================
# REPOSITORY SELECTION
# =============================================================================

# Compare selected repo settings against the git-tracked deployment profile defaults
verify_fork_config() {
    if [[ -z "${REPO_URL:-}" ]]; then
        return 0
    fi

    log_step "Verifying fork configuration..."

    local profile_repo="${GCS_DEFAULT_REPO_SSH}"
    local profile_branch="${GCS_DEFAULT_BRANCH}"

    local current_repo="${REPO_URL}"
    local current_branch="${BRANCH:-$GCS_DEFAULT_BRANCH}"

    # Convert both to comparable format (remove .git suffix)
    local clean_profile_repo="${profile_repo%.git}"
    local clean_current_repo="${current_repo%.git}"
    # Convert SSH to HTTPS format for comparison
    clean_profile_repo=$(echo "$clean_profile_repo" | sed 's|git@github.com:|https://github.com/|')
    clean_current_repo=$(echo "$clean_current_repo" | sed 's|git@github.com:|https://github.com/|')

    local mismatches=0

    if [[ -n "$profile_repo" ]] && [[ "$clean_profile_repo" != "$clean_current_repo" ]]; then
        echo ""
        echo -e "  ${YELLOW}⚠ Repository override detected:${NC}"
        echo -e "    Configured (GCS): ${CYAN}${current_repo}${NC}"
        echo -e "    Profile default:  ${CYAN}${profile_repo}${NC}"
        mismatches=$((mismatches + 1))
    fi

    if [[ -n "$profile_branch" ]] && [[ "$profile_branch" != "$current_branch" ]]; then
        echo ""
        echo -e "  ${YELLOW}⚠ Branch override detected:${NC}"
        echo -e "    Configured (GCS): ${CYAN}${current_branch}${NC}"
        echo -e "    Profile default:  ${CYAN}${profile_branch}${NC}"
        mismatches=$((mismatches + 1))
    fi

    if [[ $mismatches -gt 0 ]]; then
        echo ""
        echo -e "  ${WHITE}What this means:${NC}"
        echo -e "  ${DIM}• GCS dashboard startup uses /etc/mds/gcs.env (your selection above)${NC}"
        echo -e "  ${DIM}• deployment/defaults.env is the repo-owned default layer${NC}"
        echo -e "  ${DIM}• Real nodes use /etc/mds/local.env for host-specific repo/branch overrides${NC}"
        echo ""
        echo -e "  ${WHITE}No action needed${NC} — the dashboard start script exports your"
        echo -e "  selection as MDS_REPO_URL / MDS_BRANCH so the backend picks it up."
        echo ""
        log_warn "Configuration differences noted (GCS will use your selection)"
    else
        log_success "Fork configuration verified"
    fi

    return 0
}

# Retain the checkout on a rerun. A fresh station uses the public HTTPS source.
select_gcs_software_source() {
    local install_dir="$1"
    if [[ -z "${REPO_URL:-}" && -d "$install_dir/.git" ]]; then
        REPO_URL=$(git -C "$install_dir" config --get remote.origin.url) || {
            log_error "Choose the software repository with --repo-url."
            return 1
        }
        if [[ -z "${BRANCH:-}" ]]; then
            BRANCH=$(git -C "$install_dir" symbolic-ref --short HEAD) || {
                log_error "Choose the software branch with --branch."
                return 1
            }
        fi
    fi
    if [[ -z "${REPO_URL:-}" && -n "${MDS_GIT_SSH_KEY_FILE:-}" && "${USE_HTTPS:-false}" != true ]]; then
        REPO_URL="$GCS_DEFAULT_REPO_SSH"
    fi
    REPO_URL="${REPO_URL:-$GCS_DEFAULT_REPO}"
    BRANCH="${BRANCH:-$GCS_DEFAULT_BRANCH}"
    export REPO_URL BRANCH
}

# =============================================================================
# SSH KEY MANAGEMENT
# =============================================================================

# Generate SSH deploy key
generate_ssh_key() {
    log_step "Generating SSH deploy key..."

    sync_gcs_ssh_key_paths

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would generate SSH key at: ${GCS_SSH_KEY_PATH}${NC}"
        return 0
    fi

    # Create .ssh directory if needed
    local gcs_home
    gcs_home="$(gcs_runtime_home)" || return 1
    mkdir -p "${gcs_home}/.ssh"
    chmod 700 "${gcs_home}/.ssh"

    # Check if key already exists
    if [[ -f "$GCS_SSH_KEY_PATH" ]]; then
        log_info "SSH key already exists: ${GCS_SSH_KEY_PATH}"
        return 0
    fi

    if gcs_ssh_key_is_explicit; then
        log_error "Configured --git-ssh-key-file is not readable: ${GCS_SSH_KEY_PATH}"
        log_info "Provide an existing SSH private key file or omit --git-ssh-key-file to let the installer manage ${GCS_DEFAULT_SSH_KEY_PATH}"
        return 1
    fi

    # Generate new key
    local hostname
    hostname=$(hostname)
    local email="mds-gcs@${hostname}"

    if ssh-keygen -t ed25519 -f "$GCS_SSH_KEY_PATH" -N "" -C "$email" 2>/dev/null; then
        chmod 600 "$GCS_SSH_KEY_PATH"
        chmod 644 "$GCS_SSH_KEY_PUB"
        log_success "SSH deploy key generated"
        return 0
    else
        log_error "Failed to generate SSH key"
        return 1
    fi
}

# Display SSH key and instructions
display_ssh_key_instructions() {
    sync_gcs_ssh_key_paths
    echo ""
    echo -e "${CYAN}+------------------------------------------------------------------------------+${NC}"
    echo -e "${CYAN}|${NC}  ${WHITE}SSH DEPLOY KEY SETUP REQUIRED${NC}"
    echo -e "${CYAN}+------------------------------------------------------------------------------+${NC}"
    echo ""
    echo -e "  ${YELLOW}IMPORTANT: You need to add this deploy key to your GitHub repository.${NC}"
    echo ""
    echo -e "  ${WHITE}Your deploy key (copy this entire key):${NC}"
    echo -e "  ${DIM}───────────────────────────────────────────────────────────────────────────${NC}"
    echo ""
    if [[ -f "$GCS_SSH_KEY_PUB" ]]; then
        cat "$GCS_SSH_KEY_PUB"
        echo ""
    else
        echo -e "  ${YELLOW}Public key file not found. If you supplied an existing private key, authorize its matching public key for this repository.${NC}"
        echo ""
    fi
    echo -e "  ${DIM}───────────────────────────────────────────────────────────────────────────${NC}"
    echo ""
    echo -e "  ${WHITE}Steps to add the deploy key:${NC}"
    echo ""
    echo -e "  1. Go to your repository on GitHub"
    echo -e "  2. Click ${CYAN}Settings${NC} → ${CYAN}Deploy keys${NC} → ${CYAN}Add deploy key${NC}"
    echo -e "  3. Title: ${GREEN}MDS GCS - $(hostname)${NC}"
    echo -e "  4. Paste the key above"
    echo -e "  ${YELLOW}5. Leave 'Allow write access' unchecked${NC}"
    echo -e "  6. Click ${CYAN}Add key${NC}"
    echo -e "  7. Verify: ${GREEN}ssh -i ${GCS_SSH_KEY_PATH} -o IdentitiesOnly=yes -T git@github.com${NC}"
    echo ""
    echo -e "${CYAN}+------------------------------------------------------------------------------+${NC}"

    # Wait for user to read the instructions
    wait_for_keypress "Press any key after copying the key..."
}

# Configure SSH for GitHub
configure_ssh_github() {
    log_step "Configuring SSH for GitHub..."

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would configure SSH for GitHub${NC}"
        return 0
    fi

    prepare_gcs_ssh_runtime
    log_success "SSH GitHub access prepared"
    return 0
}

# Test SSH connection to GitHub
test_ssh_connection() {
    log_step "Testing SSH connection to GitHub..."

    sync_gcs_ssh_key_paths

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would test SSH connection to GitHub${NC}"
        return 0
    fi

    local result
    prepare_gcs_ssh_runtime
    result=$(ssh \
        -T \
        -o BatchMode=yes \
        -o ConnectTimeout=10 \
        -o IdentitiesOnly=yes \
        -o StrictHostKeyChecking=accept-new \
        -i "${GCS_SSH_KEY_PATH}" \
        git@github.com 2>&1) || true

    if echo "$result" | grep -qi "successfully authenticated"; then
        log_success "SSH connection to GitHub verified"
        gcs_state_set_value "ssh_key_configured" "true"
        return 0
    else
        log_warn "SSH key not yet authorized on GitHub"
        return 1
    fi
}

# Wait for user to configure SSH key
wait_for_ssh_key() {
    if [[ "${NON_INTERACTIVE:-false}" == "true" ]]; then
        log_error "Non-interactive mode: SSH key is not yet authorized on GitHub"
        log_info "Authorize the key, then rerun this script with the same repo/branch selection"
        log_info "Or switch to an HTTPS repo URL with --git-auth-token-file if you want read-only/private access"
        return 1
    fi

    display_ssh_key_instructions

    while true; do
        echo ""
        if confirm "Have you added the read-only deploy key to the repository?" "n"; then
            if test_ssh_connection; then
                return 0
            else
                log_warn "SSH authentication failed. Please verify the key was added correctly."
                echo ""
            fi
        else
            echo ""
            if confirm "Do you want to use HTTPS instead (no git sync features)?" "n"; then
                USE_HTTPS="true"
                export USE_HTTPS
                log_info "Switching to HTTPS mode"
                return 0
            fi
        fi
    done
}

# =============================================================================
# REPOSITORY OPERATIONS
# =============================================================================

# Get the repository URL to use
get_repo_url() {
    if [[ "${USE_HTTPS:-false}" == "true" ]]; then
        if [[ -n "${REPO_URL:-}" ]]; then
            # Convert SSH URL to HTTPS if needed
            echo "$REPO_URL" | sed 's|git@github.com:|https://github.com/|'
        else
            echo "$GCS_DEFAULT_REPO"
        fi
    else
        if [[ -n "${REPO_URL:-}" ]]; then
            # Convert HTTPS URL to SSH if needed
            echo "$REPO_URL" | sed 's|https://github.com/|git@github.com:|'
        else
            echo "$GCS_DEFAULT_REPO_SSH"
        fi
    fi
}

# Clone or update repository
clone_or_update_repo() {
    local repo_url
    repo_url=$(get_repo_url)
    local branch="${BRANCH:-$GCS_DEFAULT_BRANCH}"
    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"

    REPO_URL="$repo_url"
    BRANCH="$branch"
    export REPO_URL BRANCH

    log_step "Repository: $repo_url"
    log_step "Branch: $branch"
    log_step "Install directory: $install_dir"

    if is_dry_run; then
        echo -e "  ${DIM}[DRY-RUN] Would clone/update repository${NC}"
        return 0
    fi

    # Check if already in a git repo
    if [[ -d "${install_dir}/.git" ]]; then
        cd "$install_dir" || return 1

        reconcile_gcs_repo_checkout_remote "$install_dir" "$repo_url" || return 1
        log_info "Fetching from remote..."

        # Fetch and checkout branch
        start_progress "Fetching from remote" "depends on network speed"
        local fetch_rc=0
        run_gcs_git_command "$repo_url" fetch origin "$branch" >/dev/null 2>&1 || fetch_rc=$?
        stop_progress

        if [[ $fetch_rc -ne 0 ]]; then
            log_error "Could not fetch the requested software branch."
            return 1
        fi

        # Check current branch
        local current_branch
        current_branch=$(git branch --show-current 2>/dev/null)

        if [[ "$current_branch" != "$branch" ]]; then
            log_info "Switching from $current_branch to $branch"
            run_gcs_git_command "$repo_url" checkout "$branch" 2>/dev/null || run_gcs_git_command "$repo_url" checkout -b "$branch" "origin/$branch" 2>/dev/null || {
                log_error "Failed to checkout branch: $branch"
                return 1
            }
        fi

        # Use the fetched revision. A site with unpublished commits needs an explicit decision.
        if ! git merge-base --is-ancestor HEAD FETCH_HEAD; then
            log_error "The installed branch has local commits. Its files have been preserved."
            return 1
        fi
        git merge --ff-only FETCH_HEAD || return 1

        local commit
        commit=$(git rev-parse --short HEAD 2>/dev/null)
        log_success "Repository updated (commit: $commit)"
        gcs_state_set_value "repo_commit" "$commit"

    else
        log_info "Cloning repository..."

        # Ensure parent directory exists
        local parent_dir
        parent_dir=$(dirname "$install_dir")
        mkdir -p "$parent_dir"

        local clone_rc=0
        start_progress "Cloning repository" "may take 1-3 min for first clone"
        run_gcs_git_command "$repo_url" clone -b "$branch" "$repo_url" "$install_dir" >/dev/null 2>&1 || clone_rc=$?
        if [[ $clone_rc -eq 0 ]]; then
            stop_progress
            cd "$install_dir" || return 1
            configure_repo_ssh_command "$install_dir" "$repo_url"
            local commit
            commit=$(git rev-parse --short HEAD 2>/dev/null)
            log_success "Repository cloned (commit: $commit)"
            gcs_state_set_value "repo_commit" "$commit"
        else
            stop_progress
            log_error "Failed to clone repository"
            return 1
        fi
    fi

    # Preserve the fetched full revision through dependency setup and --resume.
    local installed_commit
    installed_commit=$(git rev-parse --verify HEAD) || return 1
    gcs_state_set_value "repo_full_commit" "$installed_commit" || return 1

    # Store repo info in state
    gcs_state_set_value "repo_url" "$repo_url"
    gcs_state_set_value "repo_branch" "$branch"
    gcs_state_set_value "install_dir" "$install_dir"

    # Git run by systemd does not inherit sudo's trusted invoking UID.
    local target_user="${MDS_GCS_RUNTIME_USER:-}" target_group
    if [[ -z "$target_user" ]] && declare -F get_existing_gcs_env_value >/dev/null; then
        target_user="$(get_existing_gcs_env_value MDS_GCS_RUNTIME_USER || true)"
    fi
    target_user="${target_user:-$(id -un)}"
    if [[ "$(stat -c '%U' "$install_dir/.git")" != "$target_user" ]]; then
        target_group="$(id -gn "$target_user")" || return 1
        log_info "Setting checkout ownership for the GCS runtime account $target_user"
        chown -R -- "$target_user:$target_group" "$install_dir" || return 1
    fi

    return 0
}

# =============================================================================
# MAIN PHASE RUNNER
# =============================================================================

run_repository_phase() {
    print_gcs_phase_header "4" "Repository Setup"

    # Check skip flag
    if [[ "${SKIP_REPO:-false}" == "true" ]]; then
        log_info "Skipping repository setup (--skip-repo)"
        return 0
    fi

    local install_dir="${GCS_INSTALL_DIR:-$(pwd)}"
    select_gcs_software_source "$install_dir" || return 1
    if [[ "$REPO_URL" == "$GCS_DEFAULT_REPO" || "$REPO_URL" == "$GCS_DEFAULT_REPO_SSH" ]]; then
        gcs_state_set_value "repo_type" "default"
    else
        gcs_state_set_value "repo_type" "fork"
    fi
    if gcs_should_use_https_access "$REPO_URL"; then
        USE_HTTPS=true
    fi
    export USE_HTTPS

    # =========================================================================
    # Configure the private SSH transport when selected.
    # =========================================================================
    if is_github_ssh_repo_url "$(get_repo_url)"; then
        print_section "SSH repository access"
        log_info "Setting up SSH key for repository access..."
        echo ""

        generate_ssh_key || return 1
        configure_ssh_github || return 1

        if ! test_ssh_connection; then
            wait_for_ssh_key || return 1
        fi
    fi

    # =========================================================================
    # Apply the software source.
    # =========================================================================
    print_section "Applying Repository Configuration"
    clone_or_update_repo || return 1

    # Store access method in state
    if [[ "${USE_HTTPS:-false}" == "true" ]]; then
        gcs_state_set_value "access_method" "https"
    else
        gcs_state_set_value "access_method" "ssh"
    fi

    # =========================================================================
    # Verify a custom source.
    # =========================================================================
    if [[ "$REPO_URL" != "$GCS_DEFAULT_REPO" && "$REPO_URL" != "$GCS_DEFAULT_REPO_SSH" || "$BRANCH" != "$GCS_DEFAULT_BRANCH" ]]; then
        print_section "Repo Configuration Check"
        verify_fork_config
    fi

    echo ""
    log_success "Repository phase completed"
    return 0
}
