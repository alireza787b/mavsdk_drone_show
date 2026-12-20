#!/usr/bin/env python3
"""Maintain station configuration and transfer portable project backups."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import csv
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from src.project_data.active_station import ActiveStationStore, build_staged_database, decode_json
from src.project_data.assets import AssetStore
from src.project_data.bundles import backup_selection_tag, import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog, require_rollback_journal_header
from src.project_data.contracts import MAX_PAYLOAD_BYTES, RevisionConflict, canonical_bytes
from src.project_data.paths import ProjectPaths
from src.project_data.resources import FleetEntry, validate_resource
from src.project_data.runtime_migration import stage_runtime, verify_runtime
from src.project_data.show_storage import show_storage
from src.project_data.runtime_paths import (ACTION_DB, REGISTRY, require_external_runtime_path, require_owned_directory,
                                           resolve_gcs_runtime_dir, runtime_inventory)
from src.project_data.station_files import (open_directory as _directory, publish_directory as _publish_directory,
                                           station_storage_lease, sync_directory as _sync_directory)
from src.project_data.station_sources import _csv_rows, _identity, _read, normalize_legacy_fleet_transport
from src.project_data.service import ProjectService
from src.project_data.workspace import choose_workspace, read_workspace
from src.smart_swarm_contract import SwarmMember
from src.fleet_sidecar_store import DIRECTORY_KEY, FleetSidecarStore
from tools.mds_sidecar_storage import prepare_sidecars, verify_sidecar_directory
from tools.mds_project_transfer import COMMANDS as PROJECT_COMMANDS, add_project_commands, run_project_command
from tools.mds_hover_input import add_hover_command, run_hover_command

_DOMAINS = {"fleet": ("config", "drones"), "swarm": ("swarm", "assignments")}
_ORIGIN = "data/origin.json"
_MAINTENANCE_LOCK = threading.Lock()
_ALIASES = {"body_coord": "frame", "offset_n": "offset_x", "offset_e": "offset_y", "offset_alt": "offset_z"}
_DEFAULT_SITL_BUNDLE = CODE_ROOT / "assets" / "starter" / "sitl-project.zip"


def _filename(domain, mode):
    stem = _DOMAINS[domain][0]
    return stem + ("_sitl" if mode == "sitl" else "")


def _native_float(token):
    # A station JSON round trip must not quietly round high-precision numbers
    # or turn finite decimal metadata into zero or infinity.
    value = float(token)
    try:
        if math.isfinite(value) and Decimal(token) == Decimal(repr(value)):
            return value
    except InvalidOperation:
        pass
    raise ValueError("Numeric value cannot round-trip through native station JSON")


def _json_source(raw, domain):
    data = decode_json(raw.decode("utf-8"), parse_float=_native_float)
    if isinstance(data, dict):
        key = _DOMAINS[domain][1]
        if set(data) != {"version", key} or type(data["version"]) is not int or data["version"] != 1:
            raise ValueError(f"Unsupported {domain} wrapper version or fields")
        data = data[key]
    return data


def _csv_source(raw, domain):
    rows, columns = _csv_rows(raw.decode("utf-8"), domain, preserve_native=True)
    if not rows:
        if domain == "fleet":
            known = set(FleetEntry.model_fields) | {"marker_color"}
        else:
            known = set(SwarmMember.model_fields) | set(_ALIASES)
        if set(columns) - known:
            raise ValueError("An empty CSV has custom column names that cannot be preserved on a record")
    integers = ("hw_id", "pos_id", "mavlink_port", "baudrate") if domain == "fleet" else ("hw_id", "follow")
    if domain == "swarm" and any(alias in columns and key in columns for alias, key in _ALIASES.items()):
        raise ValueError("Swarm CSV contains both legacy and current names for the same column")
    for row in rows:
        for field in integers:
            if field in row:
                value = row[field].strip()
                if value and (not value.isascii() or not value.isdecimal()):
                    raise ValueError(f"Invalid CSV {field}")
                row[field] = int(value or 0)
        if domain == "swarm":
            for alias, key in _ALIASES.items():
                if alias in row:
                    row[key] = row.pop(alias)
                    if alias == "body_coord":
                        row[key] = row[key].strip()
                        if row[key] not in ("", "0", "1"):
                            raise ValueError("Invalid CSV body_coord")
                        row[key] = "body" if row[key] == "1" else "ned"
            for key in ("offset_x", "offset_y", "offset_z"):
                if key in row:
                    row[key] = _native_float(row[key].strip() or "0")
    return rows


def _validate_source(domain, rows):
    # Validate the native, known fields on a separate copy. Keep original row
    # order, names, numeric representations, nulls and nested metadata on disk.
    canonical_bytes(rows)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"Expected {domain} array of objects")
    model = FleetEntry if domain == "fleet" else SwarmMember
    projection = [{key: row[key] for key in model.model_fields if key in row} for row in rows]
    if domain == "fleet":
        for row in projection:
            normalize_legacy_fleet_transport(row)
    validate_resource(domain, projection)


def _read_origin(directory):
    try:
        raw = _read(directory, _ORIGIN)
    except FileNotFoundError:
        return None
    origin = decode_json(raw.decode("utf-8"), parse_float=_native_float)
    if not isinstance(origin, dict):
        raise ValueError("Station origin override must be an object")
    return origin


def _station_sources(station_root, mode):
    sources = {domain: [_filename(domain, mode) + ext for ext in (".json", ".csv")] for domain in _DOMAINS}
    with _directory(station_root) as directory:
        files = [_ORIGIN, *(name for names in sources.values() for name in names)]
        before = {name: _identity(directory, name) for name in files}
        result = {}
        for domain, names in sources.items():
            for name in names:
                try:
                    # A compact v1 wrapper and trailing newline surround the
                    # bounded array on rollback export.
                    limit = MAX_PAYLOAD_BYTES + 64 if name.endswith(".json") else MAX_PAYLOAD_BYTES
                    raw = _read(directory, name, byte_limit=limit)
                except FileNotFoundError:
                    continue
                rows = _json_source(raw, domain) if name.endswith(".json") else _csv_source(raw, domain)
                _validate_source(domain, rows)
                if domain in result and canonical_bytes(result[domain]) != canonical_bytes(rows):
                    raise ValueError(f"Ambiguous {domain}: JSON and CSV records differ")
                result.setdefault(domain, rows)
            if domain not in result:
                raise ValueError(f"Missing {domain} station source")
        origin = _read_origin(directory)
        if before != {name: _identity(directory, name) for name in files}:
            raise ValueError("Station sources changed during preparation")
    fleet_ids = {int(row["hw_id"]) for row in result["fleet"]}
    if any(int(row["hw_id"]) not in fleet_ids for row in result["swarm"]):
        raise ValueError("Swarm includes hardware outside the source fleet")
    return result["fleet"], result["swarm"], origin


def _check_separate(first, second):
    if first == second or first.is_relative_to(second) or second.is_relative_to(first):
        raise ValueError("Source and destination directories must be separate")


def _check_path(path):
    if path != path.resolve():
        raise ValueError("Station paths must be absolute and free of symlinks")


def prepare_station(station_root: Path, paths: ProjectPaths) -> Path:
    source = Path(station_root).absolute()
    target = paths.active_station
    _check_path(source)
    _check_path(target)
    _check_separate(source, paths.root)
    _check_separate(CODE_ROOT, paths.root)
    fleet, swarm, origin = _station_sources(source, paths.mode)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(os.path.lexists(str(target) + suffix) for suffix in ("", "-journal", "-wal", "-shm")):
        raise FileExistsError("Active station destination or SQLite sidecar already exists")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".station-") as tmp:
        stage = Path(tmp) / target.name
        stage.touch(mode=0o600, exist_ok=False)
        build_staged_database(stage, paths.mode, fleet, swarm, origin=origin)
        store = ActiveStationStore(stage, paths.mode, read_only=True)
        with store.snapshot():
            verified = (*store.read_pair(), store.read_origin())
        if any(canonical_bytes(old) != canonical_bytes(new) for old, new in zip((fleet, swarm, origin), verified)):
            raise ValueError("Prepared station verification failed")
        os.link(stage, target)
        _sync_directory(target.parent)
    return target


def _check_stopped_database(db_path):
    _check_path(db_path)
    # Maintenance requires a stopped owner. Fail before SQLite opens a
    # hot or WAL-mode source: recovery or WAL shared-memory creation would write.
    if any(os.path.lexists(str(db_path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("Stop the station and resolve existing SQLite sidecars before maintenance")
    descriptor = os.open(db_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("Station maintenance requires a regular database")
        require_rollback_journal_header(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _stopped_database(db_path):
    # Closing the raw header descriptor can release POSIX locks held by this
    # process on the same inode. Keep overlapping in-process maintenance calls
    # out until SQLite has also closed; separate CLI processes use SQLite locks.
    with _MAINTENANCE_LOCK:
        _check_stopped_database(db_path)
        yield


def review_show_storage(paths, *, reclaim=None, services_stopped=False):
    if reclaim is not None and not services_stopped:
        raise ValueError("Confirm that all station services are stopped with --services-stopped")
    with station_storage_lease(paths.mode_root, maintenance=True), _stopped_database(paths.catalog):
        with closing(ProjectCatalog(paths.catalog, read_only=True)) as catalog:
            service = ProjectService(catalog, AssetStore(paths.assets, create=False))
            return show_storage(service, reclaim=reclaim)


def upgrade_station(station_root: Path, paths: ProjectPaths) -> Path:
    source = Path(station_root).absolute()
    _check_path(source)
    _check_separate(source, paths.root)
    _check_separate(CODE_ROOT, paths.root)
    db_path = paths.active_station

    def read_legacy_origin():
        with _directory(source) as directory:
            before = _identity(directory, _ORIGIN)
            origin = _read_origin(directory)
            if before != _identity(directory, _ORIGIN):
                raise ValueError("Station origin changed during upgrade")
            return origin

    with _stopped_database(db_path):
        ActiveStationStore.upgrade_from_v1(db_path, paths.mode, read_legacy_origin)
    return db_path


def export_station(paths: ProjectPaths, output: Path) -> Path:
    target = Path(output).absolute()
    _check_path(target)
    _check_separate(paths.root, target)
    _check_separate(CODE_ROOT, target)
    db_path = paths.active_station
    with _stopped_database(db_path):
        store = ActiveStationStore(db_path, paths.mode, read_only=True)
        with store.snapshot():
            if store.pending_receipts():
                raise ValueError("Finish pending enrollment registry delivery before rollback export")
            fleet, swarm = store.read_pair()
            origin = store.read_origin()
    # Older standalone readers require this column even for fresh fleet rows.
    for row in fleet:
        row.setdefault("mavlink_port", 14550)
    if os.path.lexists(target):
        raise FileExistsError("Rollback output must be a new directory")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".station-export-") as tmp:
        stage = Path(tmp)
        for domain, rows in zip(_DOMAINS, (fleet, swarm)):
            name = _filename(domain, paths.mode) + ".json"
            with (stage / name).open("x", encoding="utf-8") as stream:
                json.dump({"version": 1, _DOMAINS[domain][1]: rows}, stream, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
        if origin is not None:
            origin_path = stage / _ORIGIN
            origin_path.parent.mkdir()
            with origin_path.open("xb") as stream:
                stream.write(canonical_bytes(origin))
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(origin_path.parent)
        _sync_directory(stage)
        _publish_directory(stage, target)
    return target


def _station_report(paths, *, expected_backup=None):
    """Read back what the normal station and project readers can open."""
    station = ActiveStationStore(paths.active_station, paths.mode, read_only=True)
    # This report only reads the workspace and project snapshot shared since v8.
    # The GCS owns the writable upgrade.
    with closing(ProjectCatalog(paths.catalog, read_only=True, compatible_read_versions=(8, 9, 10, 11, 12, 13, 14))) as catalog:
        project = read_workspace(catalog)["project"]
        if project is None:
            raise ValueError("Existing station has no current project. Open Mission Config to review it.")
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        snapshot = service.snapshot(project["project_id"])
        if expected_backup is not None:
            tag = backup_selection_tag(project["name"], snapshot["resources"], snapshot["heads"])
            if (snapshot["source_snapshot_digest"] != expected_backup["source_snapshot_digest"]
                    or tag != expected_backup["candidate_etag"]):
                raise ValueError("A different project is in use. Restore it from Mission Config → Backup.")
        plan = catalog.get_current(project["project_id"], "fleet-plan")
        if plan is None:
            raise ValueError("Current project has no default fleet plan")
        fleet = plan["payload"]["data"]["fleet"]
    return {"mode": paths.mode, "data_root": str(paths.root), "project": project["name"],
            "project_id": project["project_id"], "planned_aircraft": len(fleet),
            "station_aircraft": len(station.read("fleet"))}


def initialize_station(paths: ProjectPaths, *, restore_bundle: Path | None = None) -> dict:
    """Build the project, objects and active database privately, then publish the mode once."""
    _check_path(paths.mode_root)
    _check_separate(CODE_ROOT, paths.root)
    preview = None
    if restore_bundle is not None:
        preview = verify_project_bundle(restore_bundle, workspace_preview=True)
    if paths.mode_root.exists():
        if not paths.active_station.is_file() or not paths.catalog.is_file():
            raise ValueError(f"Incomplete station data in {paths.mode_root}. Inspect it before starting a fresh install.")
        return {"result": "existing", **_station_report(paths, expected_backup=preview)}

    source = restore_bundle
    if source is None and paths.mode == "sitl":
        source = _DEFAULT_SITL_BUNDLE
        preview = verify_project_bundle(source, workspace_preview=True)

    paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.root, prefix=".station-init-") as tmp:
        staged = ProjectPaths(Path(tmp), paths.mode)
        staged.initialize()
        from src.project_data.trajectory_installation import prepare_workspace
        prepare_workspace(staged)
        with closing(ProjectCatalog(staged.catalog)) as catalog:
            service = ProjectService(catalog, AssetStore(staged.assets))
            empty = {"fleet": [], "swarm": [], "origin": None}
            if source is None:
                saved = service.import_snapshot("Starter Project", [{
                    "domain": "fleet-plan", "payload": {"schema_version": 1, "data": empty}, "assets": [],
                }], actor="bootstrap")
            else:
                saved = import_project(service, source, actor="bootstrap",
                                       expected_snapshot_digest=preview["source_snapshot_digest"])
            project_id = saved["project"]["project_id"]
            choose_workspace(service, project_id, expected_tag=read_workspace(catalog)["etag"],
                             candidate_etag=preview["candidate_etag"] if preview else None, actor="bootstrap")
            from src.project_data import show_installation as standard, custom_show_installation as custom
            absent = staged.mode_root / ".fresh-no-legacy-show"
            for owner in (standard, custom):
                review = owner.review_installation(service, absent)
                if review["project"] is None:
                    owner.initialize_empty(service)
                else:
                    owner.apply_installation(service, absent, action="install", actor="bootstrap",
                        **{key: review[key] for key in ("project_id", "workspace_generation", "show_revision", "station_revision")})
            from src.project_data.hover_installation import seed_stock
            seed_stock(service)

            # Only the built-in simulation has a known local roster. A portable
            # backup supplies desired definitions, never physical enrollments.
            active = empty
            if source is not None and restore_bundle is None:
                active = service.get_resource(project_id, "fleet-plan")["payload"]["data"]
            staged.active_station.parent.mkdir(mode=0o700)
            staged.active_station.touch(mode=0o600, exist_ok=False)
            build_staged_database(staged.active_station, paths.mode, **active)
        _station_report(staged, expected_backup=preview)
        for directory in (staged.active_station.parent, staged.catalog.parent, staged.mode_root):
            _sync_directory(directory)
        try:
            _publish_directory(staged.mode_root, paths.mode_root)
        except FileExistsError:
            return {"result": "existing", **_station_report(paths, expected_backup=preview)}
    return {"result": "initialized", **_station_report(paths, expected_backup=preview)}


def prepare_runtime(data_root, *, legacy_runtime=None, check_legacy_runtime=None):
    """Publish a complete installation runtime; callers stop all writers before explicit migration."""
    root = require_external_runtime_path(data_root, CODE_ROOT)
    target = root / "runtime"
    source = legacy_runtime if legacy_runtime is not None else check_legacy_runtime
    initial = {}
    if source is not None:
        source = Path(source)
        _check_path(source)
        _check_separate(source, target)
        if check_legacy_runtime is not None and not os.path.lexists(source):
            source = None
        else:
            initial = runtime_inventory(source, managed=False)
    if check_legacy_runtime is not None and initial and not os.path.lexists(target):
        raise ValueError("Legacy runtime data exists. Stop the GCS and run prepare-runtime with "
                         f"--data-root {root} --legacy-runtime {source} before installation.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_owned_directory(root)
    if os.path.lexists(target):
        verify_runtime(target, source, initial)
        return target
    if REGISTRY not in initial:
        for mode in ("real", "sitl"):
            db = ProjectPaths(root, mode).active_station
            if os.path.lexists(db):
                _check_path(db)
                if ActiveStationStore(db, mode, read_only=True).has_decision_history():
                    raise ValueError(f"{mode.upper()} station has enrollment decision history. Restore its installation registry.")
            elif any(os.path.lexists(str(db) + suffix) for suffix in ("-wal", "-shm", "-journal")):
                raise ValueError(f"{mode.upper()} station database is missing alongside SQLite sidecars")
    with tempfile.TemporaryDirectory(dir=root, prefix=".runtime-") as temporary:
        stage = Path(temporary) / "runtime"
        stage.mkdir(mode=0o700)
        stage_runtime(stage, source, initial)
        _sync_directory(stage / ACTION_DB.parent)
        _sync_directory(stage)
        if source is not None and runtime_inventory(source, managed=False) != initial:
            raise ValueError("Legacy GCS runtime changed before publication. Stop its writers and retry.")
        try:
            _publish_directory(stage, target)
        except FileExistsError:
            verify_runtime(target, source, initial)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify-config", help="read back the station selected by the GCS launch environment")
    runtime = commands.add_parser("prepare-runtime", help="prepare shared GCS runtime storage outside the checkout")
    runtime.add_argument("--data-root", type=Path, required=True)
    legacy = runtime.add_mutually_exclusive_group()
    legacy.add_argument("--legacy-runtime", type=Path, help="copy enrollment and action history with GCS writers stopped")
    legacy.add_argument("--check-legacy-runtime", type=Path, help="require any detected legacy history to be migrated already")
    sidecars = commands.add_parser("prepare-sidecars", help="review and stage the station's Fleet Ops records")
    sidecars.add_argument("--data-root", type=Path, required=True)
    sidecars.add_argument("--station-root", type=Path, default=CODE_ROOT, help="existing software checkout")
    action = sidecars.add_mutually_exclusive_group()
    action.add_argument("--services-stopped", action="store_true", help="copy the reviewed files with writers stopped")
    action.add_argument("--first-install", action="store_true", help="initialize an empty fresh installation")
    trajectory = commands.add_parser('trajectory-workspace', help='review and copy an existing station trajectory workspace')
    trajectory.add_argument('--mode', choices=('real', 'sitl'), required=True)
    trajectory.add_argument('--data-root', type=Path, required=True)
    trajectory.add_argument('--source', type=Path, required=True, help='absolute legacy workspace or shared SITL mount')
    trajectory.add_argument('--apply-review', metavar='DIGEST', help='copy the previously reviewed inventory')
    trajectory.add_argument('--services-stopped', action='store_true', help='confirm source and destination writers are stopped')
    initialize = commands.add_parser(
        "initialize",
        help="create a fresh external SQLite station and select a starter project",
    )
    initialize.add_argument("--restore-bundle", type=Path,
                            help="verify and import a portable project backup instead of a starter")
    initialize.add_argument("--json", action="store_true", dest="as_json",
                            help="print the completed initialization report as JSON")
    prepare = commands.add_parser("prepare", help="prepare an external SQLite database from station files")
    upgrade = commands.add_parser("upgrade", help="upgrade a prepared station and adopt its origin override")
    for sub in (prepare, upgrade):
        sub.add_argument("--station-root", type=Path, required=True)
    export = commands.add_parser("export", help="stage native rollback JSON in a new directory")
    export.add_argument("--output", type=Path, required=True)
    storage = commands.add_parser("show-storage", help="review superseded installations on a stopped station")
    storage.add_argument("--reclaim", metavar="REVIEW_TOKEN", help="remove the generations in this review")
    storage.add_argument("--services-stopped", action="store_true", help="confirm all users of this store are stopped")
    for sub in (initialize, prepare, upgrade, export, storage):
        sub.add_argument("--mode", choices=("sitl", "real"), required=True)
        sub.add_argument("--data-root", type=Path, help="override MDS_DATA_ROOT with an absolute external path")
    add_project_commands(commands)
    add_hover_command(commands)
    args = parser.parse_args(argv)
    try:
        if args.command == 'trajectory-workspace':
            from src.project_data import trajectory_installation as trajectories
            paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode=args.mode, environ={'MDS_DATA_ROOT': str(args.data_root)})
            inventory = trajectories.review_workspace(args.source)
            review = trajectories.review_digest(paths, args.source, inventory)
            result = {'mode': paths.mode, 'source': str(args.source), 'entries': len(inventory), 'review': review}
            if args.apply_review is not None:
                if not args.services_stopped:
                    raise ValueError('Stop source and destination writers before copying the trajectory workspace')
                with station_storage_lease(paths.mode_root, maintenance=True):
                    workspace = trajectories.prepare_workspace(paths, source=args.source, expected_digest=args.apply_review)
                    result['workspace'] = str(workspace)
                    result['package'] = {'state': 'no_session'}
                    if (workspace / '.trajectory_session.json').exists():
                        from functions.swarm_session_manager import SwarmSessionManager
                        manager = SwarmSessionManager(captured_workspace=workspace, mode=paths.mode)
                        session = manager.get_current_session()
                        if session is None:
                            result['package'] = {'state': 'requires_processing', 'reason': 'Invalid captured session'}
                        else:
                            with closing(ProjectCatalog(paths.catalog)) as catalog:
                                service = ProjectService(catalog, AssetStore(paths.assets, create=False))
                                reviewed = trajectories.selection(catalog)
                                try:
                                    selected = trajectories.install_processed(service, manager, session, expected_token=reviewed.token())
                                except (ValueError, RevisionConflict) as exc:
                                    # The complete private workspace remains available for review and Process.
                                    result['package'] = {'state': 'requires_processing', 'reason': str(exc)}
                                else:
                                    result['package'] = {'state': 'verified', 'session_id': session.session_id,
                                                         'generation': selected.revision}
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "prepare-sidecars":
            report = prepare_sidecars(CODE_ROOT, args.station_root, args.data_root,
                                      services_stopped=args.services_stopped, first_install=args.first_install)
            print(json.dumps(report, indent=2))
            return 0
        if args.command == "prepare-runtime":
            print(prepare_runtime(args.data_root, legacy_runtime=args.legacy_runtime, check_legacy_runtime=args.check_legacy_runtime))
            return 0
        if args.command == "verify-config":
            sys.path.extend([str(CODE_ROOT / "gcs-server"), str(CODE_ROOT / "src")])
            from config import active_station_store
            station = active_station_store()
            if station is None:
                raise ValueError("The configured GCS is using the file backend")
            paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode=station.mode)
            if "MDS_GCS_RUNTIME_DIR" in os.environ:
                resolve_gcs_runtime_dir(code_root=CODE_ROOT)
            if DIRECTORY_KEY in os.environ:
                verify_sidecar_directory(FleetSidecarStore(CODE_ROOT).managed)
            report = _station_report(paths)
            print(f"{station.mode.upper()} storage verified: {report['project']}")
            return 0
        env = dict(os.environ)
        if args.data_root is not None:
            env["MDS_DATA_ROOT"] = str(args.data_root)
        if args.command in PROJECT_COMMANDS:
            if args.mode is None and args.data_root is not None:
                parser.error("--data-root requires --mode")
            paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode=args.mode, environ=env) if args.mode else None
            run_project_command(args, paths)
            return 0
        paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode=args.mode, environ=env)
        if args.command == 'hover':
            print(json.dumps(run_hover_command(args, paths), indent=2, sort_keys=True))
            return 0
        if args.command == "show-storage":
            report = review_show_storage(paths, reclaim=args.reclaim, services_stopped=args.services_stopped)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        if args.command == "initialize":
            report = initialize_station(paths, restore_bundle=args.restore_bundle)
            if args.as_json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print(f"{report['mode'].upper()} station ({report['result']})")
                print(f"Project: {report['project']}")
                print(f"Aircraft in project: {report['planned_aircraft']}, on station: {report['station_aircraft']}")
                print(f"Data root: {report['data_root']}")
            return 0
        if args.command == "export":
            path = export_station(paths, args.output)
        else:
            action = prepare_station if args.command == "prepare" else upgrade_station
            path = action(args.station_root, paths)
    except (OSError, ValueError, sqlite3.Error, csv.Error, RuntimeError, LookupError) as exc:
        parser.exit(1, f"Station maintenance failed: {exc}\n")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
