#!/usr/bin/env python3
"""Prepare or export a local, stopped station's fleet and applied formation."""
from __future__ import annotations

import argparse
import csv
import ctypes
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from src.project_data.active_station import ActiveStationStore, build_staged_database, decode_json
from src.project_data.catalog import require_rollback_journal_header
from src.project_data.contracts import MAX_PAYLOAD_BYTES, canonical_bytes
from src.project_data.paths import ProjectPaths
from src.project_data.resources import FleetEntry, validate_resource
from src.project_data.station_sources import _csv_rows, _directory, _identity, _read, normalize_legacy_fleet_transport
from src.smart_swarm_contract import SwarmMember

_DOMAINS = {"fleet": ("config", "drones"), "swarm": ("swarm", "assignments")}
_ALIASES = {"body_coord": "frame", "offset_n": "offset_x", "offset_e": "offset_y", "offset_alt": "offset_z"}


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


def _source_pair(station_root, mode):
    sources = {domain: [_filename(domain, mode) + ext for ext in (".json", ".csv")] for domain in _DOMAINS}
    with _directory(station_root) as directory:
        files = [name for names in sources.values() for name in names]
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
        if before != {name: _identity(directory, name) for name in files}:
            raise ValueError("Station sources changed during preparation")
    fleet_ids = {int(row["hw_id"]) for row in result["fleet"]}
    if any(int(row["hw_id"]) not in fleet_ids for row in result["swarm"]):
        raise ValueError("Swarm includes hardware outside the source fleet")
    return result["fleet"], result["swarm"]


def _check_separate(first, second):
    if first == second or first.is_relative_to(second) or second.is_relative_to(first):
        raise ValueError("Source and destination directories must be separate")


def _check_path(path):
    if path != path.resolve():
        raise ValueError("Station paths must be absolute and free of symlinks")


def _sync_directory(path):
    with _directory(path) as directory:
        os.fsync(directory)


def prepare_station(station_root: Path, paths: ProjectPaths) -> Path:
    source = Path(station_root).absolute()
    target = paths.active_station
    _check_path(source)
    _check_path(target)
    _check_separate(source, paths.root)
    _check_separate(CODE_ROOT, paths.root)
    fleet, swarm = _source_pair(source, paths.mode)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(os.path.lexists(str(target) + suffix) for suffix in ("", "-journal", "-wal", "-shm")):
        raise FileExistsError("Active station destination or SQLite sidecar already exists")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".station-") as tmp:
        stage = Path(tmp) / target.name
        stage.touch(mode=0o600, exist_ok=False)
        build_staged_database(stage, paths.mode, fleet, swarm)
        verified = ActiveStationStore(stage, paths.mode, read_only=True).read_pair()
        if any(canonical_bytes(old) != canonical_bytes(new) for old, new in zip((fleet, swarm), verified)):
            raise ValueError("Prepared station verification failed")
        os.link(stage, target)
        _sync_directory(target.parent)
    return target


def _publish_directory(stage, target):
    # Linux renameat2(RENAME_NOREPLACE) atomically publishes the complete pair
    # and cannot replace even an empty directory created by another exporter.
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        rename = libc.renameat2
    except AttributeError as exc:
        raise OSError("Atomic exclusive directory publication requires renameat2") from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    with _directory(target.parent) as directory:
        if rename(directory, os.fsencode(stage.name), directory, os.fsencode(target.name), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
        os.fsync(directory)


def export_station(paths: ProjectPaths, output: Path) -> Path:
    target = Path(output).absolute()
    _check_path(target)
    _check_separate(paths.root, target)
    _check_separate(CODE_ROOT, target)
    db_path = paths.active_station
    _check_path(db_path)
    # Maintenance export requires a stopped owner. Fail before SQLite opens a
    # hot or WAL-mode source: recovery or WAL shared-memory creation would write.
    if any(os.path.lexists(str(db_path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("Stop the station and resolve existing SQLite sidecars before export")
    descriptor = os.open(db_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("Export requires a regular station database")
        require_rollback_journal_header(descriptor)
    finally:
        os.close(descriptor)
    store = ActiveStationStore(db_path, paths.mode, read_only=True)
    with store.snapshot():
        if store.pending_receipts():
            raise ValueError("Finish pending replacement registry delivery before rollback export")
        fleet, swarm = store.read_pair()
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
        _sync_directory(stage)
        _publish_directory(stage, target)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="prepare an external SQLite database from station files")
    prepare.add_argument("--station-root", type=Path, required=True)
    export = commands.add_parser("export", help="stage native rollback JSON in a new directory")
    export.add_argument("--output", type=Path, required=True)
    for sub in (prepare, export):
        sub.add_argument("--mode", choices=("sitl", "real"), required=True)
        sub.add_argument("--data-root", type=Path, help="override MDS_DATA_ROOT with an absolute external path")
    args = parser.parse_args(argv)
    try:
        env = dict(os.environ)
        if args.data_root is not None:
            env["MDS_DATA_ROOT"] = str(args.data_root)
        paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode=args.mode, environ=env)
        path = prepare_station(args.station_root, paths) if args.command == "prepare" else export_station(paths, args.output)
    except (OSError, ValueError, sqlite3.Error, csv.Error, RecursionError) as exc:
        parser.exit(1, f"Station maintenance failed: {exc}\n")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
