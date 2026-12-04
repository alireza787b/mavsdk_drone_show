"""Stopped, all-or-nothing adoption of the GCS's existing Fleet Ops records."""
import json
import os
from pathlib import Path
import tempfile

from src.fleet_sidecar_store import (
    DIRECTORY_NAME, LEGACY_BASELINES, empty_policy, legacy_record_path, parse_record, read_managed_record, record_name,
)
from src.project_data.runtime_paths import require_external_runtime_path, require_owned_directory
from src.project_data.station_files import open_directory, publish_directory, read_station_file, sync_directory


def _snapshot(source):
    sources, records = {}, {}
    with open_directory(source) as fd:
        for sidecar in LEGACY_BASELINES:
            for policy in (False, True):
                name = record_name(sidecar, policy=policy)
                path = legacy_record_path(source, sidecar, policy=policy, migration=True)
                if path is None:
                    default = empty_policy(sidecar) if policy else None
                    records[name] = (json.dumps(default) + "\n").encode()
                    sources[name] = None
                else:
                    relative = str(path.relative_to(source))
                    raw = read_station_file(fd, relative)
                    parse_record(raw, sidecar, policy=policy)
                    records[name] = raw
                    sources[name] = relative
    return sources, records


def verify_sidecar_directory(directory):
    require_owned_directory(directory)
    return {record_name(sidecar, policy=policy): read_managed_record(directory, sidecar, policy=policy)[0]
            for sidecar in LEGACY_BASELINES for policy in (False, True)}


def prepare_sidecars(code_root, station_root, data_root, *, services_stopped=False, first_install=False):
    source = Path(station_root)
    if source != source.resolve():
        raise ValueError("Use an absolute, non-linked path for the legacy checkout")
    root = require_external_runtime_path(data_root, code_root)
    require_external_runtime_path(root, source)
    target = root / DIRECTORY_NAME
    sources, records = _snapshot(source)
    report = {"directory": str(target), "sources": sources, "result": "preview"}
    def verify_existing():
        require_owned_directory(root)
        if target != target.resolve() or verify_sidecar_directory(target) != records:
            raise ValueError("Existing Fleet Ops storage differs from the source. Review the station backup.")
        return {**report, "result": "existing"}

    if os.path.lexists(target):
        return verify_existing()
    if not (services_stopped or first_install):
        return report
    if first_install and any(sources.values()):
        raise ValueError("Legacy Fleet Ops records exist. Stop the GCS and run prepare-sidecars with --services-stopped.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_owned_directory(root)
    with tempfile.TemporaryDirectory(dir=root, prefix=".sidecars-") as work:
        stage = Path(work) / DIRECTORY_NAME
        stage.mkdir(mode=0o700)
        for name, raw in records.items():
            dest = stage / name
            with open(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        if verify_sidecar_directory(stage) != records or _snapshot(source) != (sources, records):
            raise ValueError("Fleet Ops records changed during preparation. Stop writers and retry.")
        sync_directory(stage)
        try:
            publish_directory(stage, target)
        except FileExistsError:
            return verify_existing()
    return {**report, "result": "prepared"}
