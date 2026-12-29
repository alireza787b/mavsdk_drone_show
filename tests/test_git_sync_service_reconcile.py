"""Service reconcile status must reflect the publication, not absent backup paths."""
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def shell(body):
    return subprocess.run(['bash', '-c', f"source '{ROOT}/tools/update_repo_ssh.sh'\ntrap - EXIT\nLOG_FILE=/dev/null\n" + body],
                          cwd=ROOT, capture_output=True, text=True)


@pytest.mark.parametrize('entry,remove_fails', [('none', False), ('new', False), ('existing', False), ('existing', True)])
def test_backup_cleanup_succeeds_when_no_previous_unit_existed(tmp_path, entry, remove_fails):
    backup = tmp_path / 'previous.service'
    backup.write_text('prior unit')
    argument = '' if entry == 'none' else f"'{tmp_path}/unit.service|{backup if entry == 'existing' else ''}|{'true' if entry == 'existing' else 'false'}'"
    result = shell(f"""
{'rm() { return 23; }' if remove_fails else ''}
status=0
cleanup_staged_unit_backup_entries {argument} || status=$?
exit "$status"
""")
    assert (result.returncode != 0) == remove_fails, result.stderr
    if entry == 'existing':
        assert backup.exists() == remove_fails


@pytest.mark.parametrize('unit,pi,installed,expected', [
    ('coordinator', False, False, True), ('coordinator', False, True, True),
    ('led_indicator', False, False, False), ('led_indicator', False, True, False),
    ('led_indicator', True, False, True), ('led_indicator', True, True, True),
])
def test_new_unit_reconcile_returns_success_and_respects_optional_hardware(tmp_path, unit, pi, installed, expected):
    repo = tmp_path / 'repo'
    systemd = tmp_path / 'units'
    relative = 'tools/coordinator.service' if unit == 'coordinator' else 'tools/led_indicator/led_indicator.service'
    template = repo / relative
    template.parent.mkdir(parents=True)
    template.write_text('[Service]\nExecStart=/fixture/program\n')
    systemd.mkdir()
    if installed:
        (systemd / f'{unit}.service').write_text('prior unit content')
    calls = tmp_path / 'calls'
    result = shell(f"""
REPO_DIR='{repo}'
SYSTEMD_DIR='{systemd}'
MDS_MODE=real
is_raspberry_pi() {{ {'return 0' if pi else 'return 1'}; }}
log_info() {{ :; }}
log_warn() {{ :; }}
render_service_template_for_validation() {{ cat "$REPO_DIR/$1" > "$2"; }}
validate_rendered_unit_file() {{ return 0; }}
unit_metadata_matches() {{ [[ -f "$1" && $(stat -c %a "$1") == 644 ]]; }}
sudo() {{ [[ "$1" != -n ]] || shift; "$@"; }}
systemctl() {{
  case "$1" in
    is-enabled) return 1 ;;
    daemon-reload) echo reload >> '{calls}' ;;
    *) return 99 ;;
  esac
}}
if ! check_service_updates; then
    printf 'Caller observed false service-reconcile failure: %s\\n' "$SERVICE_RELOAD_STATUS"
    exit 1
fi
printf 'status=%s\\n' "$SERVICE_RELOAD_STATUS"
""")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (systemd / f'{unit}.service').exists() == (installed or expected)
    if installed and not expected:
        assert (systemd / f'{unit}.service').read_text() == 'prior unit content'
    assert calls.exists() == expected
    assert ('status=updated' if expected else 'status=not_required') in result.stdout


def test_platform_helper_change_reexecs_sync_before_reconciliation():
    result = shell("""
git() { printf 'tools/mds_init_lib/platform.sh\\n'; }
sync_logic_changed_between_heads previous next
""")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('reference,mode,expected', [
    ('original', 0o644, True), ('other', 0o644, False), ('original', 0o666, False),
    (None, 0o644, False),
])
def test_pre_network_repair_only_republishes_matching_installer_copy(tmp_path, reference, mode, expected):
    unit = tmp_path / 'git_sync_mds.service'
    unit.write_text('original')
    unit.chmod(0o600)
    if reference:
        saved = tmp_path / '.git_sync_mds.service.mds-approved'
        saved.write_text(reference)
        saved.chmod(mode)
    result = shell(f"""
SYSTEMD_DIR='{tmp_path}'
unit_metadata_matches() {{ [[ -f "$1" && $(stat -c %a "$1") == 644 ]]; }}
sudo() {{ [[ "$1" == -n ]] && shift; "$@"; }}
log_warn() {{ :; }}
log_info() {{ :; }}
repair_sync_unit_owner
repair_sync_unit_owner
printf '%s\\n' "${{DEFERRED_UNIT_ACTIONS[@]}}"
""")
    assert result.returncode == 0, result.stderr
    assert (unit.stat().st_mode & 0o777) == (0o644 if expected else 0o600)
    assert unit.read_text() == 'original'
    assert ('manual_unit_update_required' in result.stdout) != expected
    assert not list(tmp_path.glob('*.mds-new'))
