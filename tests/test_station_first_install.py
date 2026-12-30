"""Fresh station initialization and recovery through its public CLI and installer phase."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from src.project_data.active_station import ActiveStationStore
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from tools import mds_station_data as maintenance


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "app/dashboard/drone-dashboard/public/project-sample.zip"


def test_modes_and_retry_after_edit(tmp_path):
    real, sim = [ProjectPaths(tmp_path / "external", mode) for mode in ("real", "sitl")]
    fresh = maintenance.initialize_station(real)
    assert fresh["planned_aircraft"] == fresh["station_aircraft"] == 0
    assert ActiveStationStore(real.active_station, "real").read_origin() is None
    with closing(ProjectCatalog(real.catalog, read_only=True)) as catalog:
        assert catalog.get_current(fresh["project_id"], "custom-show") is None
    demo = maintenance.initialize_station(sim)
    assert demo["planned_aircraft"] == demo["station_aircraft"] == 5
    with closing(ProjectCatalog(sim.catalog, read_only=True)) as catalog:
        record = catalog.get_current(demo["project_id"], "skybrush-show")
        assert [slot["pos_id"] for slot in record["payload"]["data"]["slots"]] == [1, 2, 3, 4, 5]
        assert record["payload"]["data"]["plot_metadata"]["variants"]["combined_drone_paths.jpg"]
        custom = catalog.get_current(demo["project_id"], "custom-show")["payload"]["data"]
        assert custom["source"]["sha256"] == hashlib.sha256((ROOT / "shapes_sitl/active.csv").read_bytes()).hexdigest()
        assert set(custom["previews"]) == {"light", "dark"}
        assert custom["summary"]["path_count"] == 1
    with closing(ProjectCatalog(sim.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(sim.assets))
        saved = service.get_resource(demo["project_id"], "fleet-plan")
        plan = saved["payload"]["data"]
        plan["fleet"][0]["callsign"] = "Changed"
        service.save_configuration(demo["project_id"], **plan, expected_revision=saved["revision"], actor="test")
    assert maintenance.initialize_station(sim) == {**demo, "result": "existing"}
    with closing(ProjectCatalog(sim.catalog, read_only=True)) as catalog:
        assert catalog.get_current(demo["project_id"], "fleet-plan")["payload"]["data"]["fleet"][0]["callsign"] == "Changed"


def test_restored_project_and_attachments_are_verified_without_enrolling_aircraft(tmp_path):
    paths = ProjectPaths(tmp_path / "external", "real")
    result = maintenance.initialize_station(paths, restore_bundle=SAMPLE)
    assert result["planned_aircraft"] == 5 and result["station_aircraft"] == 0
    assert ActiveStationStore(paths.active_station, "real").read_origin() is None
    assert maintenance.initialize_station(paths, restore_bundle=SAMPLE) == {**result, "result": "existing"}
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        revision = service.get_resource(result["project_id"], "fleet-plan")
        assert len(revision["assets"]) == 1
        service.save_configuration(result["project_id"], [], [], None, expected_revision=1, actor="test")
    with pytest.raises(ValueError, match="Mission Config"):
        maintenance.initialize_station(paths, restore_bundle=SAMPLE)


@pytest.mark.parametrize("version", [8, 9, 10, 11, 12, 13, 14])
def test_reconfigure_previous_station_before_first_writable_open(tmp_path, version):
    paths = ProjectPaths(tmp_path / "external", "real")
    original = maintenance.initialize_station(paths)
    with closing(sqlite3.connect(paths.catalog)) as db:
        db.execute('ALTER TABLE configuration_assignments DROP COLUMN effective_configuration_digest')
        if version < 14:
            db.execute('DROP TABLE station_trajectory_sessions')
            db.execute('DROP TABLE station_trajectory')
        if version < 13:
            db.execute('DROP TABLE station_hover')
        if version < 12:
            db.execute('ALTER TABLE configuration_assignments DROP COLUMN mission_source_digest')
        if version < 11:
            db.execute("DROP TABLE station_skybrush_show")
        if version < 10:
            db.execute("DROP TABLE station_custom_show")
        if version == 8:
            db.execute("DROP TABLE receiver_settings_presets")
        db.execute(f"PRAGMA user_version={version}")
        db.commit()
    before = paths.catalog.read_bytes()
    with pytest.raises(ValueError, match="different project"):
        maintenance.initialize_station(paths, restore_bundle=SAMPLE)
    assert maintenance.initialize_station(paths) == {**original, "result": "existing"}
    assert paths.catalog.read_bytes() == before
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        assert catalog.get_current(original["project_id"], "fleet-plan")["revision"] == 1
    assert maintenance.initialize_station(paths)["project_id"] == original["project_id"]


def test_process_exit_before_publication_can_resume(tmp_path):
    paths = ProjectPaths(tmp_path / "external", "sitl")
    script = """
import os
import sys
from pathlib import Path
from tools import mds_station_data as maintenance
maintenance._publish_directory = lambda *args: os._exit(81)
maintenance.initialize_station(maintenance.ProjectPaths(Path(sys.argv[1]), "sitl"))
"""
    stopped = subprocess.run([sys.executable, "-c", script, str(paths.root)], cwd=ROOT)
    assert stopped.returncode == 81
    assert not paths.mode_root.exists()
    assert maintenance.initialize_station(paths)["station_aircraft"] == 5


def test_concurrent_initializers_publish_once(tmp_path):
    paths = ProjectPaths(tmp_path / "external", "sitl")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: maintenance.initialize_station(paths), range(4)))
    assert sum(result["result"] == "initialized" for result in results) == 1
    assert len({result["project_id"] for result in results}) == 1


def test_bad_backup_and_partial_install(tmp_path):
    paths = ProjectPaths(tmp_path / "external", "real")
    broken = tmp_path / "bad.zip"
    broken.write_bytes(b"truncated")
    with pytest.raises(ValueError):
        maintenance.initialize_station(paths, restore_bundle=broken)
    assert not paths.mode_root.exists()
    paths.mode_root.mkdir(parents=True)
    marker = paths.mode_root / "operator.txt"
    marker.write_text("keep")
    with pytest.raises(ValueError, match="Incomplete station"):
        maintenance.initialize_station(paths)
    assert list(paths.mode_root.iterdir()) == [marker]


def test_install_phase_persists_usable_root_and_preserves_it_on_reconfigure(tmp_path):
    install = tmp_path / "software checkout"
    install.mkdir()
    (install / "tools").symlink_to(ROOT / "tools", target_is_directory=True)
    (install / "venv").symlink_to(Path(sys.executable).parent.parent, target_is_directory=True)
    data = tmp_path / 'station $data'
    env_file = tmp_path / "gcs.env"
    env = {**os.environ, "REHEARSAL_ROOT": str(ROOT), "GCS_CONFIG_FILE": str(env_file),
           "GCS_INSTALL_DIR": str(install), "MDS_DATA_ROOT": str(data), "GCS_RESTORE_BUNDLE": str(SAMPLE)}
    script = """
set -eu
for part in common services nodejs_env env_config station_data; do
    source "$REHEARSAL_ROOT/tools/mds_gcs_init_lib/gcs_$part.sh"
done
log_step() { :; }
log_success() { :; }
log_info() { :; }
log_error() { echo "$*" >&2; }
print_section() { :; }
print_phase_header() { :; }
gcs_state_get_value() { echo "$2"; }
backup_file() { :; }
NON_INTERACTIVE=true
run_env_config_phase
grep -Fqx 'MDS_GIT_AUTO_PUSH=false' "$GCS_CONFIG_FILE"
unset GCS_RESTORE_BUNDLE
printf 'MDS_GCS_COMMAND_STATE_DIR=/srv/journal\n' >> "$GCS_CONFIG_FILE"
chmod 600 "$GCS_CONFIG_FILE"
mv "$GCS_CONFIG_FILE" "$GCS_CONFIG_FILE.target"
ln -s "$GCS_CONFIG_FILE.target" "$GCS_CONFIG_FILE"
sed -i 's/^MDS_DATA_ROOT/  MDS_DATA_ROOT/; s/^MDS_ACTIVE_CONFIG_BACKEND/  export MDS_ACTIVE_CONFIG_BACKEND/' "$GCS_CONFIG_FILE.target"
sed -i '/^MDS_DASHBOARD_ENV_FILE=/d; s/^MDS_MODE=.*/MDS_MODE=sitl/; s/^MDS_GCS_API_PORT=.*/MDS_GCS_API_PORT=8850/; s/^MDS_DASHBOARD_PORT=.*/MDS_DASHBOARD_PORT=8830/' "$GCS_CONFIG_FILE.target"
cp -- "$GCS_CONFIG_FILE.target" "$GCS_CONFIG_FILE.before"
backup_file() { return 1; }
if run_env_config_phase; then echo "Ignored backup failure" >&2; exit 1; fi
cmp "$GCS_CONFIG_FILE.before" "$GCS_CONFIG_FILE.target"
backup_file() { :; }
run_env_config_phase
bash -eu -c '
    source "$1"
    test "$MDS_ACTIVE_CONFIG_BACKEND" = sqlite
    test "$MDS_MODE" = sitl
    test "$MDS_GCS_COMMAND_STATE_DIR" = /srv/journal
    test "$MDS_DASHBOARD_ENV_FILE" = "$(dirname "$1")/dashboard/dashboard.env"
    test -r "$MDS_DASHBOARD_ENV_FILE"
    test "$MDS_DASHBOARD_PORT" = 8830
    test "$MDS_GCS_API_PORT" = 8850
    test -L "$1"
    test "$(stat -Lc %a "$1")" = 600
    test -f "$MDS_DATA_ROOT/$MDS_MODE/station/active.sqlite3"
    test "$MDS_GCS_RUNTIME_DIR" = "$MDS_DATA_ROOT/runtime"
    test -f "$MDS_GCS_RUNTIME_DIR/fleet_candidates.json"
    test "$MDS_FLEET_SIDECAR_DIR" = "$MDS_DATA_ROOT/fleet-sidecars"
    test -f "$MDS_FLEET_SIDECAR_DIR/smart-wifi-manager.policy.json"
    test "$MDS_LOG_DIR" = "$MDS_GCS_RUNTIME_DIR/logs/sessions"
    test "$MDS_QUICKSCOUT_DB_PATH" = "$MDS_GCS_RUNTIME_DIR/quickscout/quickscout.sqlite3"
    test "$MDS_AGENT_ASSISTANT_HISTORY_FILE" = "$MDS_GCS_RUNTIME_DIR/simurgh/assistant_turns.jsonl"
' -- "$GCS_CONFIG_FILE"
# A configured station can have records on a temporarily unmounted legacy volume.
sed -i '/^MDS_QUICKSCOUT_DB_PATH=/d; /^MDS_AGENT_ASSISTANT_HISTORY_FILE=/d' "$GCS_CONFIG_FILE.target"
cp "$GCS_CONFIG_FILE.target" "$GCS_CONFIG_FILE.before"
run_env_config_phase
cmp "$GCS_CONFIG_FILE.before" "$GCS_CONFIG_FILE.target"
"""
    subprocess.run(["bash", "-c", script], env=env, check=True)
    real = ProjectPaths(data, "real")
    report = maintenance.initialize_station(real, restore_bundle=SAMPLE)
    assert report["planned_aircraft"] == 5 and report["station_aircraft"] == 0
    check = subprocess.run([sys.executable, str(ROOT / "tools/mds_station_data.py"), "initialize",
                            "--mode", "sitl", "--data-root", str(data), "--json"], check=True, capture_output=True)
    assert json.loads(check.stdout)["station_aircraft"] == 5


def test_resume_restores_requested_options_before_and_after_env_publication(tmp_path):
    script = """
set -eu
source "$REHEARSAL_ROOT/tools/mds_gcs_init_lib/gcs_station_data.sh"
gcs_git_sync_service_user() { id -un; }
log_error() { echo "$*" >&2; }
GCS_INITIAL_MODE=sitl
GCS_RESTORE_BUNDLE=$ZIP
SKIP_ENV_CONFIG=false
gcs_first_install_options
for published in false true; do
    if [[ "$published" == true ]]; then touch "$GCS_CONFIG_FILE"; fi
    unset GCS_INITIAL_MODE GCS_RESTORE_BUNDLE MDS_GCS_RUNTIME_USER MDS_DATA_ROOT
    gcs_first_install_options
    test "$GCS_INITIAL_MODE" = sitl
    test "$GCS_RESTORE_BUNDLE" = "$ZIP"
    test "$MDS_DATA_ROOT" = "$DATA"
done
GCS_INITIAL_MODE=real
if gcs_first_install_options; then exit 1; fi
"""
    data = str(tmp_path / "data")
    subprocess.run(["bash", "-c", script], check=True, env={**os.environ,
        "REHEARSAL_ROOT": str(ROOT), "MDS_DATA_ROOT": data, "DATA": data, "ZIP": str(SAMPLE),
        "GCS_CONFIG_FILE": str(tmp_path / "gcs.env"), "GCS_INSTALL_DIR": str(ROOT),
        "GCS_STATE_FILE": str(tmp_path / "state")})

def test_verification_failure_is_reported_even_if_python_prints_ok(tmp_path):
    script = """
set -eu
source "$REHEARSAL_ROOT/tools/mds_gcs_init_lib/gcs_env_config.sh"
source "$REHEARSAL_ROOT/tools/mds_gcs_init_lib/gcs_verify.sh"
log_step() { :; }; log_error() { :; }; log_success() { :; }
print_phase_header() { :; }; print_section() { :; }
is_dry_run() { return 1; }
get_venv_path() { echo "$GCS_INSTALL_DIR/venv"; }
verify_repository() { :; }; verify_python_env() { :; }; verify_nodejs_env() { :; }
gcs_state_set_value() { echo "$1=$2" > "$GCS_INSTALL_DIR/state"; }
if run_verify_phase; then exit 1; fi
grep -Fxq verified=false "$GCS_INSTALL_DIR/state"
"""
    bin_dir = tmp_path / "venv/bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text("#!/bin/sh\ntest \"$MDS_MODE\" = sitl || exit 2\necho OK\nexit 1\n")
    python.chmod(0o755)
    env_path = tmp_path / "gcs.env"
    env_path.write_text("MDS_MODE=sitl\n")
    subprocess.run(["bash", "-c", script], check=True, env={**os.environ,
        "REHEARSAL_ROOT": str(ROOT), "GCS_INSTALL_DIR": str(tmp_path), "GCS_CONFIG_FILE": str(env_path)})


def _dashboard_setup(directory, script="configure_dashboard_env", **overrides):
    prelude = """
set -eu
for part in common services nodejs_env env_config; do
    source "$INSTALL_LIB/gcs_$part.sh"
done
log_step() { :; }
log_success() { echo "SUCCESS $*"; }
log_error() { echo "$*" >&2; }
log_info() { :; }
"""
    return subprocess.run(["bash", "-c", prelude + script], text=True, capture_output=True,
                          env={**os.environ, "INSTALL_LIB": str(ROOT / "tools/mds_gcs_init_lib"),
                               "NON_INTERACTIVE": "true", "GCS_INSTALL_DIR": str(directory / "checkout"),
                               "GCS_CONFIG_FILE": str(directory / "host/gcs.env"), **overrides})


def test_dashboard_bootstrap_migrates_effective_public_settings_once(tmp_path):
    dashboard = tmp_path / "checkout/app/dashboard/drone-dashboard"
    dashboard.mkdir(parents=True)
    env = dashboard / ".env"
    env.write_text("REACT_APP_SERVER_URL=http://previous-host\nREACT_APP_MAPBOX_TOKEN=pk.legacy\n"
                   "PRIVATE_KEY=only-on-old-host\nREACT_APP_UNRELATED=private-build-hint\n")
    override = dashboard / ".env.production.local"
    override.write_text("REACT_APP_MDS_SERVER_URL=http://field-gcs:8400\nREACT_APP_MAP_PROVIDER=leaflet\n")
    prior = {p: p.read_bytes() for p in (env, override)}
    result = _dashboard_setup(tmp_path)
    assert result.returncode == 0, result.stderr
    managed = tmp_path / "host/dashboard/dashboard.env"
    assert managed.parent.stat().st_mode & 0o777 == 0o700
    assert managed.parent.stat().st_uid == os.geteuid() == managed.stat().st_uid
    active = [line for line in managed.read_text().splitlines() if line and not line.startswith("#")]
    assert set(active) == {"REACT_APP_MDS_SERVER_URL=http://field-gcs:8400", "REACT_APP_MAP_PROVIDER=leaflet",
                           "REACT_APP_MAPBOX_ACCESS_TOKEN=pk.legacy"}
    assert prior == {p: p.read_bytes() for p in prior}
    managed.write_text("REACT_APP_MDS_SERVER_URL=\n")
    managed.chmod(0o640)
    before = managed.stat()
    assert _dashboard_setup(tmp_path).returncode == 0
    assert managed.read_text() == "REACT_APP_MDS_SERVER_URL=\n"
    assert (managed.stat().st_ino, managed.stat().st_mode) == (before.st_ino, before.st_mode)


def test_dashboard_bootstrap_retains_bound_host_symlink_and_reports_missing_or_invalid_file(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    target = host / "actual settings.env"
    target.write_text("REACT_APP_GCS_PORT=8430\n")
    alias = host / "custom dashboard.env"
    alias.symlink_to(target)
    (host / "gcs.env").write_text(f'MDS_DASHBOARD_ENV_FILE="{alias}"\n')
    assert _dashboard_setup(tmp_path).returncode == 0
    assert alias.is_symlink() and target.read_text() == "REACT_APP_GCS_PORT=8430\n"
    assert not (host / "dashboard.env").exists()
    target.unlink()
    failed = _dashboard_setup(tmp_path)
    assert failed.returncode != 0 and "SUCCESS" not in failed.stdout
    assert alias.is_symlink() and not target.exists()
    target.write_text("REACT_APP_MAPBOX_ACCESS_TOKEN=sk.do-not-print\n")
    failed = _dashboard_setup(tmp_path)
    assert failed.returncode != 0 and "sk.do-not-print" not in failed.stderr


def test_dashboard_bootstrap_rejects_checkout_and_system_config_destinations(tmp_path):
    for path in (tmp_path / "checkout/settings.env", tmp_path / "host/gcs.env"):
        result = _dashboard_setup(tmp_path, MDS_DASHBOARD_ENV_FILE=str(path))
        assert result.returncode != 0 and not path.exists()


def test_resume_adopts_a_predecessor_dashboard_and_validates_reopen(tmp_path):
    host = tmp_path / "host"
    host.mkdir(mode=0o755)
    config = host / "gcs.env"
    previous = b"# Site-managed backend\nMDS_GCS_API_PORT=8211\nMDS_MODE=real\nMDS_AUTH_ENABLED=true\nMDS_AUTH_ALLOWED_CIDRS=127.0.0.0/8\n"
    config.write_bytes(previous)
    config.chmod(0o640)
    script = """
set -eu
source "$INSTALLER"
RESUME=true
NON_INTERACTIVE=true
GCS_INSTALL_DIR="$WORK/checkout"
gcs_state_get_phase() { echo completed; }
gcs_state_set_phase() { :; }
gcs_state_get_value() { echo "$2"; }
backup_file() { :; }
print_phase_header() { :; }
print_section() { :; }
log_step() { :; }
log_info() { :; }
log_success() { :; }
log_error() { echo "$*" >&2; }
run_phase env_config 8
grep -q '^MDS_DASHBOARD_ENV_FILE=' "$GCS_CONFIG_FILE"
run_env_config_phase() { echo "unexpected reconfiguration" >&2; return 2; }
run_phase env_config 8
echo 'REACT_APP_GCS_PORT=bad' > "$WORK/host/dashboard/dashboard.env"
if run_phase env_config 8; then exit 1; fi
"""
    result = subprocess.run(["bash", "-c", script], text=True, capture_output=True,
                            env={**os.environ, "GCS_CONFIG_FILE": str(config), "WORK": str(tmp_path),
                                 "INSTALLER": str(ROOT / "tools/mds_gcs_init.sh")})
    assert result.returncode == 0, result.stderr
    assert "unexpected reconfiguration" not in result.stderr
    assert config.read_bytes() == previous + f"\nMDS_DASHBOARD_ENV_FILE={host / 'dashboard/dashboard.env'}\n".encode()
    assert config.stat().st_mode & 0o777 == 0o640


def test_unattended_reconfigure_preserves_security_and_respects_explicit_overrides(tmp_path):
    """Use the entrypoint option defaults too. They once disabled both auth layers on restore."""
    conf = tmp_path / "gcs.env"
    script = r"""
set -eu
source "$INSTALLER"
parse_arguments --yes --install-dir /opt/mds "$@"
# This fixture checks environment preservation without installing software.
# Account creation/login and rerun preservation use real storage in
# test_gcs_first_dashboard.py.
configure_gcs_initial_admin_user() { :; }
configure_gcs_env
"""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "INSTALLER": str(ROOT / "tools/mds_gcs_init.sh"),
           "GCS_CONFIG_FILE": str(conf), "GCS_LOG_FILE": str(tmp_path / "installer.log")}

    def configure(*args, **overrides):
        subprocess.run(["bash", "-c", script, "--", *args], env={**env, **overrides}, check=True, capture_output=True)

    def saved():
        from src.settings.env_files import read_env_assignments
        return read_env_assignments(conf)

    configure("--auth", "--api-auth", "--auth-secure-cookies", "--auth-session-ttl-hours", "7",
              MDS_AUTH_USERS_FILE=str(tmp_path / "user records"), MDS_API_TOKENS_FILE=str(tmp_path / "tokens"),
              MDS_AUTH_SESSION_SECRET_FILE=str(tmp_path / "session $key"), MDS_AUTH_CSRF_SECRET_FILE=str(tmp_path / "csrf"),
              MDS_AUTH_ALLOWED_CIDRS="192.0.2.0/24", MDS_AUTH_TRUSTED_PROXY_CIDRS="127.0.0.1/32")
    original = conf.read_bytes()
    baseline = saved()
    assert baseline["MDS_AUTH_USERS_FILE"] == str(tmp_path / "user records")
    assert baseline["MDS_AUTH_SESSION_SECRET_FILE"] == str(tmp_path / "session $key")
    configure()
    assert conf.read_bytes() == original
    # Force regeneration of the file, with a handwritten boolean and an unrelated station edit.
    conf.write_text(conf.read_text().replace("MDS_AUTH_ENABLED=true", "export MDS_AUTH_ENABLED='yes' # installed"))
    configure(MDS_GCS_API_PORT="5130")
    assert saved() == {**baseline, "MDS_GCS_API_PORT": "5130"}
    configure("--no-api-auth", "--auth-session-ttl-hours", "9", MDS_AUTH_ALLOWED_CIDRS="",
              MDS_AUTH_CSRF_SECRET_FILE=str(tmp_path / "rotated key"))
    assert saved() == {**baseline, "MDS_GCS_API_PORT": "5130", "MDS_API_AUTH_ENABLED": "false",
                       "MDS_AUTH_SESSION_TTL_HOURS": "9", "MDS_AUTH_ALLOWED_CIDRS": "",
                       "MDS_AUTH_CSRF_SECRET_FILE": str(tmp_path / "rotated key")}
    configure("--no-auth")
    assert saved()["MDS_AUTH_ENABLED"] == "false"
    conf.write_text(conf.read_text().replace("MDS_API_AUTH_ENABLED=false", "MDS_API_AUTH_ENABLED=true"))
    configure()
    assert saved()["MDS_API_AUTH_ENABLED"] == "true"
    conf.write_text(conf.read_text().replace("MDS_AUTH_ENABLED=false", "MDS_AUTH_ENABLED=maybe"))
    malformed = conf.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        configure()
    assert conf.read_bytes() == malformed


def test_optional_history_bindings_handle_old_files_before_publishing(tmp_path):
    checkout = tmp_path / "software"
    managed = tmp_path / "external"
    key = "MDS_QUICKSCOUT_DB_PATH"
    relative = Path("quickscout/quickscout.sqlite3")
    old, new = checkout / "runtime_data" / relative, managed / relative
    for path in (old, new):
        path.parent.mkdir(parents=True)
    env = {"PATH": os.environ["PATH"], "ROOT": str(ROOT), "GCS_INSTALL_DIR": str(checkout),
           "GCS_CONFIG_FILE": str(tmp_path / "gcs.env")}
    script = """
set -eu
source "$ROOT/tools/mds_gcs_init_lib/gcs_env_config.sh"
source "$ROOT/tools/mds_gcs_init_lib/gcs_station_data.sh"
log_error() { echo "$*" >&2; }
gcs_history_binding "$@"
"""

    def select(**overrides):
        return subprocess.run(["bash", "-c", script, "--", key, str(relative), str(managed)],
                              env={**env, **overrides}, capture_output=True, text=True)

    assert select().stdout == f"{key}={new}"
    wal = Path(f"{old}-wal")
    wal.touch()
    assert select().returncode != 0 and not old.exists()
    wal.unlink()
    old.write_bytes(b"old")
    assert select().stdout == f"{key}={old}"
    new.write_bytes(b"new")
    assert select().returncode != 0
    assert select(**{key: str(old)}).stdout == f"{key}={old}"
    assert select(**{key: "x\ny"}).returncode != 0
    assert (old.read_bytes(), new.read_bytes()) == (b"old", b"new")
