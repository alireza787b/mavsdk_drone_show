"""Fresh station initialization and recovery through its public CLI and installer phase."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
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
for part in common services env_config station_data; do
    source "$REHEARSAL_ROOT/tools/mds_gcs_init_lib/gcs_$part.sh"
done
log_step() { :; }
log_success() { :; }
log_info() { :; }
log_error() { echo "$*" >&2; }
print_section() { :; }
print_phase_header() { :; }
configure_dashboard_env() { :; }
cleanup_dashboard_env() { :; }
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
sed -i 's/^MDS_MODE=.*/MDS_MODE=sitl/; s/^MDS_DASHBOARD_PORT=.*/MDS_DASHBOARD_PORT=1/' "$GCS_CONFIG_FILE.target"
run_env_config_phase
bash -eu -c '
    source "$1"
    test "$MDS_ACTIVE_CONFIG_BACKEND" = sqlite
    test "$MDS_MODE" = sitl
    test "$MDS_GCS_COMMAND_STATE_DIR" = /srv/journal
    test -L "$1"
    test "$(stat -Lc %a "$1")" = 600
    test -f "$MDS_DATA_ROOT/$MDS_MODE/station/active.sqlite3"
    test "$MDS_GCS_RUNTIME_DIR" = "$MDS_DATA_ROOT/runtime"
    test -f "$MDS_GCS_RUNTIME_DIR/fleet_candidates.json"
    test "$MDS_LOG_DIR" = "$MDS_GCS_RUNTIME_DIR/logs/sessions"
' -- "$GCS_CONFIG_FILE"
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


def _dashboard_setup(directory, script):
    prelude = """
set -eu
source "$INSTALL_LIB/gcs_env_config.sh"
get_dashboard_path() { printf '%s\\n' "$DASH_DIR"; }
is_dry_run() { return 1; }
log_step() { :; }
log_success() { echo "SUCCESS $*"; }
log_error() { echo "$*" >&2; }
log_info() { :; }
"""
    return subprocess.run(["bash", "-c", prelude + script], text=True, capture_output=True,
                          env={**os.environ, "INSTALL_LIB": str(ROOT / "tools/mds_gcs_init_lib"),
                               "NON_INTERACTIVE": "true", "DASH_DIR": str(directory)})


def test_dashboard_bootstrap_reports_unwritable_destination_and_preserves_existing_config(tmp_path):
    missing = _dashboard_setup(tmp_path / "missing", 'configure_dashboard_env || exit 1')
    assert missing.returncode != 0 and "SUCCESS" not in missing.stdout

    env = tmp_path / ".env"
    target = tmp_path / "station.env"
    target.write_bytes(b"REACT_APP_MDS_SERVER_URL=http://previous-host\n")
    env.symlink_to(target)
    result = _dashboard_setup(tmp_path, """
NON_INTERACTIVE=false
DIM= WHITE= GREEN= CYAN= NC=
confirm() { return 0; }
backup_file() { return 0; }
prompt_input() { return 0; }
mv() { return 1; }
configure_dashboard_env || exit 1
""")
    assert result.returncode != 0 and "SUCCESS" not in result.stdout
    assert env.is_symlink() and target.read_bytes() == b"REACT_APP_MDS_SERVER_URL=http://previous-host\n"
    assert not list(tmp_path.glob("station.env.*"))


def test_dashboard_bootstrap_creates_config_and_migrates_a_legacy_url_once(tmp_path):
    example = tmp_path / ".env.example"
    example.write_text("REACT_APP_SERVER_URL=http://station/?key=a=b\n# REACT_APP_SERVER_URL=old\nOTHER=1\n")
    result = _dashboard_setup(tmp_path, """
configure_dashboard_env || exit 1
cleanup_dashboard_env || exit 1
sed() { return 1; }
cleanup_dashboard_env || exit 1
""")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == "REACT_APP_MDS_SERVER_URL=http://station/?key=a=b\nOTHER=1\n"

    target = tmp_path / "host.env"
    (tmp_path / ".env").rename(target)
    (tmp_path / ".env").symlink_to(target)
    with target.open("a") as out:
        out.write("REACT_APP_SERVER_URL=http://obsolete\n")
    before = target.read_bytes()
    failed = _dashboard_setup(tmp_path, "sed() { return 1; }; cleanup_dashboard_env || exit 1")
    assert failed.returncode != 0 and target.read_bytes() == before
    assert _dashboard_setup(tmp_path, "cleanup_dashboard_env").returncode == 0
    assert (tmp_path / ".env").is_symlink()
    assert target.read_bytes() == before.split(b"REACT_APP_SERVER_URL=http://obsolete")[0]
