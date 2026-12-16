"""Unattended SDK admission is read-only; a breaking tuple needs maintenance."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/update_repo_ssh.sh'


def run_shell(repo, body, **extra):
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env['MDS_GIT_SYNC_STATE_DIR'] = str(repo.parent / 'sync-state')
    env.update(extra)
    result = subprocess.run(['bash', '-c', f'''
        source {shlex.quote(str(SCRIPT))}
        REPO_DIR={shlex.quote(str(repo))}
        RESOLVED_HOME={shlex.quote(str(repo / 'state-home'))}
        log_info() {{ :; }}; log_warn() {{ :; }}; log_debug() {{ :; }}
        {body}
    '''], env=env, capture_output=True, text=True, timeout=15)
    return result


def test_process_manual_policy_wins_over_saved_automatic_default(tmp_path):
    local_env = tmp_path / 'local.env'
    local_env.write_text('MDS_SOFTWARE_UPDATE_POLICY=automatic\n')
    result = run_shell(tmp_path, '''
        LOG_FILE=/dev/null
        load_runtime_env_files
        [[ "$MDS_SOFTWARE_UPDATE_POLICY" == manual ]]
    ''', MDS_SOFTWARE_UPDATE_POLICY='manual', MDS_LOCAL_ENV_FILE=str(local_env),
        MDS_GCS_ENV_FILE=str(tmp_path / 'missing-gcs'), MDS_USER_ENV_FILE=str(tmp_path / 'missing-user'))
    assert result.returncode == 0, result.stderr


def test_default_update_directory_is_the_invoked_checkout(tmp_path):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('MDS_') and key != 'REPO_DIR'}
    env['HOME'] = str(tmp_path)
    result = subprocess.run(['bash', '-c', f'''
        source {shlex.quote(str(SCRIPT))}
        printf '%s\\n' "$REPO_DIR"
        refresh_derived_runtime_paths
        printf '%s\\n' "$REPO_DIR"
    '''], env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(ROOT), str(ROOT)]


@pytest.fixture
def deployment(tmp_path):
    repo = tmp_path / 'deployment'
    (repo / 'config').mkdir(parents=True)
    (repo / 'config/mavsdk-runtime.json').write_text('{}')
    (repo / 'config/software-update.json').write_text('{"protocol":"mds-exact-software-v1"}')
    (repo / 'tools').mkdir()
    (repo / 'tools/mavsdk_runtime.py').write_text('# interpreter fixture handles requests\n')
    (repo / 'requirements.txt').write_text('example==1\n')
    return repo


def make_python(directory, *, compatible=True):
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / 'python3'
    executable.write_text('#!/bin/bash\n'
        'printf "%s\\n" "$*" >> "${0%/*}/calls"\n'
        f'if [[ "${{*: -1}}" == python-check ]]; then exit {0 if compatible else 1}; fi\n'
        'exit 0\n')
    executable.chmod(0o755)
    return executable


def test_default_matching_environment_is_read_only(deployment):
    python = make_python(deployment / 'venv/bin')
    result = run_shell(deployment, 'preflight_validate_mavsdk_sync_environment')
    assert result.returncode == 0, result.stderr
    calls = python.with_name('calls').read_text().splitlines()
    assert len(calls) == 1 and calls[0].endswith(' python-check')


def test_mismatching_pair_never_tries_pip(deployment):
    python = make_python(deployment / 'venv/bin', compatible=False)
    result = run_shell(deployment, '''
        ! preflight_validate_mavsdk_sync_environment
        [[ "$MAVSDK_RUNTIME_STATUS" == maintenance_required ]]
        ! check_requirements_update
        [[ "$REQUIREMENTS_UPDATE_STATUS" == maintenance_required ]]
    ''')
    assert result.returncode == 0, result.stderr
    assert all(line.endswith(' python-check') for line in python.with_name('calls').read_text().splitlines())


def test_explicit_python_wins_over_venv(deployment):
    selected = make_python(deployment / 'selected/bin')
    ignored = make_python(deployment / 'ignored/bin', compatible=False)
    result = run_shell(deployment, 'preflight_validate_mavsdk_sync_environment',
                       MDS_PYTHON_BIN=str(selected), MDS_VENV_PATH=str(ignored.parent.parent))
    assert result.returncode == 0, result.stderr
    assert selected.with_name('calls').exists() and not ignored.with_name('calls').exists()


def test_explicit_venv_used_for_guard_and_pip(deployment):
    selected = make_python(deployment / 'external/bin')
    ignored = make_python(deployment / 'venv/bin', compatible=False)
    marker = deployment / 'state-home/.mds/requirements.sha256'
    marker.parent.mkdir(parents=True)
    marker.write_text('old\n')
    result = run_shell(deployment, '''
        set_led_status() { :; }; mark_coordinator_restart_needed() { :; }
        preflight_validate_mavsdk_sync_environment
        check_requirements_update
        [[ "$REQUIREMENTS_UPDATE_STATUS" == updated ]]
    ''', MDS_VENV_PATH=str(selected.parent.parent))
    assert result.returncode == 0, result.stderr
    assert '-m pip install' in selected.with_name('calls').read_text()
    assert not ignored.with_name('calls').exists()


@pytest.mark.parametrize('selection', ['MDS_PYTHON_BIN', 'MDS_VENV_PATH'])
def test_invalid_explicit_selection_never_falls_back(deployment, selection):
    ignored = make_python(deployment / 'venv/bin')
    result = run_shell(deployment, '''
        ! preflight_validate_mavsdk_sync_environment
        [[ "$MAVSDK_RUNTIME_STATUS" == maintenance_required ]]
    ''', **{selection: str(deployment / 'absent')})
    assert result.returncode == 0, result.stderr
    assert not ignored.with_name('calls').exists()


def test_source_only_bootstrap_defers_environment_creation(deployment):
    result = run_shell(deployment, '''
        preflight_validate_mavsdk_sync_environment
        [[ "$MAVSDK_RUNTIME_STATUS" == bootstrap_pending ]]
        check_requirements_update
        [[ "$REQUIREMENTS_UPDATE_STATUS" == bootstrap_pending ]]
    ''')
    assert result.returncode == 0, result.stderr
    assert not (deployment / 'state-home/.mds/requirements.sha256').exists()


def test_existing_binary_without_environment_is_not_fresh_bootstrap(deployment):
    (deployment / 'mavsdk_server').write_bytes(b'known-working-server')
    result = run_shell(deployment, '''
        ! preflight_validate_mavsdk_sync_environment
        [[ "$MAVSDK_RUNTIME_STATUS" == maintenance_required ]]
    ''')
    assert result.returncode == 0, result.stderr
    assert (deployment / 'mavsdk_server').read_bytes() == b'known-working-server'


def test_main_admission_precedes_all_runtime_mutations():
    main = SCRIPT.read_text().split('main() {', 1)[1]
    admission = main.index('! preflight_validate_mavsdk_sync_environment')
    for mutation in ('\n    maybe_reexec_updated_sync_script', 'if ! check_service_updates', 'if ! ensure_mavsdk_runtime_artifact',
                     '\n    check_connectivity_updates', '\n    check_mavlink_runtime_updates',
                     'if ! check_requirements_update', '\n    apply_post_sync_service_actions'):
        assert admission < main.index(mutation)
    refusal = main[admission:main.index('if ! check_service_updates')]
    assert 'rollback_repository_to_previous_head "$previous_head"' in refusal
    assert 'exit_with_failure_result "SDK-MAINTENANCE"' in refusal


def test_real_source_sync_rolls_back_before_sdk_or_service_writes(deployment):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(deployment), *args], text=True).strip()
    git('init', '-b', 'main')
    git('config', 'user.name', 'SDK fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    (deployment / '.gitignore').write_text('venv/\nstate-home/\n')
    (deployment / 'mavsdk_server').write_bytes(b'known-working-server')
    (deployment / 'revision.txt').write_text('working')
    git('add', '.')
    git('commit', '-m', 'working source')
    previous = git('rev-parse', 'HEAD')
    library = deployment / 'tools/git_sync_mds/sdk_runtime_guard.sh'
    library.parent.mkdir()
    library.write_text((ROOT / 'tools/git_sync_mds/sdk_runtime_guard.sh').read_text())
    (deployment / 'tools/update_repo_ssh.sh').write_text('#!/bin/bash\n'
        + 'touch ' + shlex.quote(str(deployment / 'executed-before-admission')) + '\nexit 91\n')
    (deployment / 'revision.txt').write_text('incompatible new source')
    git('add', '.')
    git('commit', '-m', 'SDK migration')
    target = git('rev-parse', 'HEAD')
    git('reset', '--hard', previous)
    git('remote', 'add', 'origin', str(deployment))
    git('update-ref', 'refs/remotes/origin/main', target)
    python = make_python(deployment / 'venv/bin', compatible=False)
    result = run_shell(deployment, f'''
        LOG_FILE=/dev/null
        load_runtime_env_files() {{ :; }}; refresh_derived_runtime_paths() {{ :; }}
        parse_arguments() {{ BRANCH_NAME=main; REPO_URL={shlex.quote(str(deployment))}; }}
        configure_git_ssh_auth() {{ :; }}; acquire_lock() {{ :; }}
        report_git_sync_phase() {{ :; }}; set_led_status() {{ :; }}
        cleanup_git_locks() {{ :; }}; check_network_connectivity() {{ :; }}
        determine_git_url() {{ printf '%s' "$REPO_DIR"; }}
        perform_git_fetch() {{ :; }}
        check_runtime_process_updates() {{ :; }}; check_repo_update_restart_policy() {{ :; }}
        preflight_validate_post_sync_runtime_changes() {{ :; }}
        persist_git_sync_state() {{ :; }}; cleanup_on_exit() {{ :; }}
        retry_with_backoff() {{ shift 2; "$@"; }}
        check_service_updates() {{ printf 'unexpected write' > "$REPO_DIR/mutated"; exit 92; }}
        main
    ''')
    assert result.returncode == 1, result.stderr
    assert 'SDK-MAINTENANCE' in result.stdout
    assert git('rev-parse', 'HEAD') == previous
    assert (deployment / 'revision.txt').read_text() == 'working'
    assert (deployment / 'mavsdk_server').read_bytes() == b'known-working-server'
    assert not (deployment / 'mutated').exists()
    assert not (deployment / 'executed-before-admission').exists()
    assert all(line.endswith(' python-check') for line in python.with_name('calls').read_text().splitlines())


@pytest.mark.parametrize("case", ["approved", "unavailable", "offline", "local-edit", "different-source-ref",
    "untracked", "protected-override", "stash-failed", "stash-cleanup-failed", "ignored-clobber", "dirty-unavailable", "dirty-offline",
    "unsupported-target", "missing-contract", "dirty-unsupported-target", "ignored-collision", "ignored-generated", "local-commit"])
def test_exact_sync_fetches_origin_and_applies_only_the_reviewed_commit(deployment, case):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(deployment), *args], text=True, stderr=subprocess.PIPE).strip()

    git("init", "-b", "main")
    git("config", "user.name", "MDS fixture")
    git("config", "user.email", "fixture@example.invalid")
    (deployment / '.gitignore').write_text('venv/\nstate-home/\nmavsdk_server\nlogs/\ngenerated*\n')
    revision = deployment / "revision.txt"
    generated = 'generated [trace]\n.txt'

    def write_commit(value):
        revision.write_text(value)
        if value == 'B' and case == 'ignored-clobber':
            (deployment / 'mavsdk_server').write_bytes(b'target-server')
            git('add', '--force', 'mavsdk_server')
        if value == 'B' and case == 'ignored-collision':
            (deployment / generated).write_text('tracked release data')
            git('add', '--force', generated)
        if value == 'B' and case in {'unsupported-target', 'dirty-unsupported-target'}:
            (deployment / 'config/software-update.json').write_text('{"protocol":"unknown"}')
        if value == 'B' and case == 'missing-contract':
            (deployment / 'config/software-update.json').unlink()
        git("add", ".")
        git("commit", "-m", value)
        return git("rev-parse", "HEAD")

    before = write_commit("A")
    approved = write_commit("B")
    tip = write_commit("C")
    remote = deployment.parent / "origin.git"
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    options = "--branch main"
    if case == "different-source-ref":
        git("--git-dir=" + str(remote), "branch", "release", tip)
        options = "--branch station --source-ref refs/heads/release"
    git("reset", "--hard", before)
    preserved = {
        deployment / 'mavsdk_server': b'installed-server',
        deployment / 'venv/marker': b'installed-environment',
        deployment.parent / 'instance/assets/show.csv': b'instance-asset',
        deployment.parent / 'instance/node_identity.json': b'instance-identity',
    }
    for path, content in preserved.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    dirty_cases = {'local-edit', 'protected-override', 'stash-failed', 'stash-cleanup-failed', 'dirty-unavailable', 'dirty-offline',
                   'dirty-unsupported-target'}
    if case in dirty_cases:
        revision.write_text("operator edit")
    if case == 'untracked':
        (deployment / 'temporary.txt').write_text('local artifact')
    if case in {'ignored-collision', 'ignored-generated'}:
        (deployment / generated).write_text('generated local data')
    if case == 'local-commit':
        revision.write_text('local commit')
        git('add', '.')
        git('commit', '-m', 'Local software divergence')
        local_commit = git('rev-parse', 'HEAD')
    if case == 'protected-override':
        credential = deployment / 'node-key'
        credential.write_text('fixture credential')
    if case in {"offline", 'dirty-offline'}:
        remote.rename(remote.with_suffix(".offline"))
    requested = "d" * 40 if case in {"unavailable", 'dirty-unavailable'} else approved
    fault = ''
    env = {'MDS_PYTHON_BIN': sys.executable}
    if case in {'stash-failed', 'stash-cleanup-failed'}:
        bin_dir = deployment.parent / 'fault-bin'
        bin_dir.mkdir()
        real_git = shlex.quote(shutil.which('git'))
        call = f'{real_git} "$@"\n' if case == 'stash-cleanup-failed' else ''
        wrapper = bin_dir / 'git'
        wrapper.write_text('#!/bin/bash\nif [[ $1 == stash || ${2:-} == stash ]]; then\n' + call +
                           'exit 73\nfi\nexec ' + real_git + ' "$@"\n')
        wrapper.chmod(0o755)
        env['PATH'] = str(bin_dir) + os.pathsep + os.environ['PATH']
    if case == 'protected-override':
        env['MDS_GIT_AUTH_TOKEN_FILE'] = str(credential)
    result = run_shell(deployment, f'''
        LOG_FILE=/dev/null
        cd "$REPO_DIR"
        parse_arguments {options} --commit {requested}
        retry_with_backoff() {{ shift 2; "$@"; }}
        check_git_integrity() {{ exit 93; }}
        clean_reclone_repository() {{ exit 94; }}
        {fault}
        if ! perform_git_fetch {shlex.quote(str(remote))}; then exit 78; fi
        checkout_approved_commit
    ''', **env)
    assert all(path.read_bytes() == value for path, value in preserved.items())
    if case in ("approved", "different-source-ref", "local-edit", 'untracked', 'ignored-collision', 'ignored-generated', 'local-commit'):
        assert result.returncode == 0, result.stderr
        assert git("rev-parse", "HEAD") == approved
        source = "release" if case == "different-source-ref" else "main"
        assert git("rev-parse", f"refs/remotes/origin/{source}") == tip
        assert git("branch", "--show-current") == ("station" if case == "different-source-ref" else "main")
        assert revision.read_text() == "B"
        if case == "local-edit":
            assert git('show', 'refs/stash:revision.txt') == 'operator edit'
        if case == 'untracked':
            assert git('show', 'refs/stash^3:temporary.txt') == 'local artifact'
            assert not (deployment / 'temporary.txt').exists()
        if case == 'ignored-collision':
            assert git('show', 'refs/stash^3:' + generated) == 'generated local data'
            assert (deployment / generated).read_text() == 'tracked release data'
        if case == 'ignored-generated':
            assert (deployment / generated).read_text() == 'generated local data'
        if case == 'local-commit':
            assert git('show', local_commit + ':revision.txt') == 'local commit'
    else:
        assert result.returncode != 0, result.stderr
        if case in {'offline', 'dirty-offline'}:
            assert result.returncode == 78
        assert git("rev-parse", "HEAD") == before
        if case == 'stash-cleanup-failed':
            assert revision.read_text() == 'A'
            assert git('show', 'refs/stash:revision.txt') == 'operator edit'
            states = list((deployment.parent / 'sync-state').glob('*'))
            assert any('git-stash:' + git('rev-parse', 'refs/stash') in path.read_text() for path in states if path.is_file())
        else:
            assert revision.read_text() == ("operator edit" if case in dirty_cases else "A")
            assert not git('stash', 'list')


@pytest.mark.parametrize('location', ['external', 'inside', 'symlink', 'relative'])
def test_local_change_guard_preserves_configured_instance_paths(deployment, monkeypatch, location):
    from src.companion_software import guard_local_change_preservation

    subprocess.run(['git', 'init', '-b', 'main', str(deployment)], check=True, capture_output=True)
    credential = deployment.parent / 'node-key'
    credential.write_text('fixture credential')
    if location in {'inside', 'relative'}:
        credential = deployment / 'node-key'
        credential.write_text('fixture credential')
    elif location == 'symlink':
        link = deployment / 'node-key'
        link.symlink_to(credential)
        credential = link
    monkeypatch.setenv('MDS_GIT_AUTH_TOKEN_FILE', credential.name if location == 'relative' else str(credential))
    if location == 'external':
        guard_local_change_preservation(deployment)
    else:
        with pytest.raises(ValueError, match='MDS_GIT_AUTH_TOKEN_FILE'):
            guard_local_change_preservation(deployment)
    assert credential.read_text() == 'fixture credential'


@pytest.mark.parametrize(("remote", "expected"), [
    ("git@github.com:team/mds.git", 0),
    ("https://example-only:credential@github.com/Team/MDS.git", 0),
    ("https://github.com/other/software.git", 1),
    ("https://github.com/team/mds.git?other=ref", 1),
])
def test_exact_sync_checks_the_installed_source_without_disclosing_credentials(deployment, remote, expected):
    result = run_shell(deployment,
        f"check_approved_repository {shlex.quote(remote)} github.com/team/mds")
    assert result.returncode == expected, result.stderr
    assert "credential" not in result.stdout + result.stderr


@pytest.mark.parametrize("outcome", ["approved", "manual", "pending", "unreachable"])
def test_managed_startup_keeps_the_station_pin_across_updater_reentry(deployment, outcome):
    executable = deployment / "read-station"
    output = ("approved\nstation\n" + "b" * 40 + "\nrefs/heads/release\ngithub.com/team/mds"
              if outcome == "approved" else outcome)
    executable.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(output) +
                          ("\nexit 1\n" if outcome == "unreachable" else "\n"))
    executable.chmod(0o755)
    result = run_shell(deployment, f'''
        LOG_FILE=/dev/null
        load_runtime_env_files() {{ :; }}; refresh_derived_runtime_paths() {{ :; }}
        configure_git_ssh_auth() {{ exit 92; }}; acquire_lock() {{ :; }}
        resolve_sdk_sync_python() {{ printf '%s' {shlex.quote(str(executable))}; }}
        report_git_sync_phase() {{ printf '%s\\n' "$1"; }}
        set_led_status() {{ printf '%s\\n' "${{ORIGINAL_ARGV[@]}}" > "$REPO_DIR/pinned-arguments"; exit 0; }}
        cleanup_on_exit() {{ :; }}
        main --station-approved
    ''')
    assert result.returncode == 0, result.stderr
    saved = deployment / "pinned-arguments"
    if outcome == "approved":
        args = saved.read_text().splitlines()
        assert args == ["--branch", "station", "--commit", "b" * 40, "--source-ref",
                        "refs/heads/release", "--expected-repository", "github.com/team/mds",
                        "--repo-dir", str(deployment)]
    else:
        assert not saved.exists()
        assert ("manual" if outcome == "manual" else "station_pending") in result.stdout


def test_native_updater_reexec_retains_all_exact_source_arguments(deployment):
    import json

    def git(*args):
        return subprocess.check_output(['git', '-C', str(deployment), *args],
                                       text=True, stderr=subprocess.PIPE).strip()

    git('init', '-b', 'main')
    git('config', 'user.name', 'Updater fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    updater = deployment / 'tools/update_repo_ssh.sh'
    updater.write_text('# previous updater\n')
    git('add', '.')
    git('commit', '-m', 'Previous updater')
    previous = git('rev-parse', 'HEAD')
    updater.write_text('''#!/bin/bash
exec "$MDS_TEST_PYTHON" -c '
import json, os, sys
print(json.dumps(dict(arguments=sys.argv[1:], count=os.environ["MDS_GIT_SYNC_REEXEC_COUNT"],
                      previous=os.environ["MDS_GIT_SYNC_PREVIOUS_HEAD"],
                      recovery=os.environ["MDS_GIT_SYNC_RECOVERY_ACTION"],
                      backup=os.environ["MDS_GIT_SYNC_RECOVERY_BACKUP_PATH"])))
' "$@"
''')
    git('add', '.')
    git('commit', '-m', 'Replacement updater')
    target = git('rev-parse', 'HEAD')
    reader = deployment.parent / 'read-station'
    reader.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(
        f'approved\nstation\n{target}\nrefs/heads/release\ngithub.com/team/mds') + '\n')
    reader.chmod(0o755)
    result = run_shell(deployment, f'''
        LOG_FILE=/dev/null
        load_runtime_env_files() {{ :; }}; refresh_derived_runtime_paths() {{ :; }}
        configure_git_ssh_auth() {{ exit 92; }}; acquire_lock() {{ :; }}
        resolve_sdk_sync_python() {{ printf '%s' {shlex.quote(str(reader))}; }}
        report_git_sync_phase() {{ :; }}
        set_led_status() {{
            GIT_SYNC_RECOVERY_ACTION=stashed_local_changes
            GIT_SYNC_RECOVERY_BACKUP_PATH=git-stash:{previous}
            maybe_reexec_updated_sync_script {previous} {target}; exit 91
        }}
        cleanup_on_exit() {{ :; }}
        main --station-approved
    ''', MDS_TEST_PYTHON=sys.executable)
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout)
    assert record == dict(count='1', previous=previous, recovery='stashed_local_changes',
        backup='git-stash:' + previous, arguments=[
        '--branch', 'station', '--commit', target, '--source-ref', 'refs/heads/release',
        '--expected-repository', 'github.com/team/mds', '--repo-dir', str(deployment)])
