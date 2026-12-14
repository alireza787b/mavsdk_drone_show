"""Station-owned Fleet Ops reference profiles and saved policy choices."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

from src.project_data.active_station import decode_json
from src.project_data.contracts import MAX_PAYLOAD_BYTES, RevisionConflict, canonical_bytes
from src.project_data.runtime_paths import require_external_runtime_path, require_owned_directory
from src.project_data.station_files import open_directory, read_station_file

SIDECAR_SCHEMA = "mds.sidecar_profile.v1"
DIRECTORY_KEY = "MDS_FLEET_SIDECAR_DIR"
DIRECTORY_NAME = "fleet-sidecars"
POLICY_MODES = {"observe", "local", "fleet-merge", "fleet-strict"}
LEGACY_BASELINES = {
    "smart-wifi-manager": (
        "config/fleet-profiles/smart-wifi-manager/config.json",
        "fleet_profiles/smart-wifi-manager/config.json",
        "deployment/connectivity/smart-wifi-manager/profile.json",
    ),
    "mavlink-anywhere": (
        "config/fleet-profiles/mavlink-anywhere/profile.json",
        "fleet_profiles/mavlink-anywhere/profile.json",
        "deployment/mavlink-anywhere/profile.json",
    ),
}


def record_name(sidecar, *, policy):
    return f"{sidecar}.policy.json" if policy else f"{sidecar}.json"


def empty_policy(sidecar):
    return {"schema": SIDECAR_SCHEMA, "sidecar": sidecar, "node_modes": {}}


def parse_record(raw, sidecar, *, policy, allow_absent=False):
    try:
        value = decode_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in {sidecar} {'policy' if policy else 'baseline'}") from exc
    if value is None and allow_absent and not policy:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"Invalid {sidecar} record")
    if policy:
        modes = value.get("node_modes")
        if value.get("sidecar", sidecar) != sidecar or value.get("schema", SIDECAR_SCHEMA) != SIDECAR_SCHEMA:
            raise ValueError(f"Unexpected {sidecar} policy identity or schema")
        if not isinstance(modes, dict) or any(
            not isinstance(row, dict) or not isinstance(row.get("mode"), str) or row["mode"] not in POLICY_MODES
            for row in modes.values()
        ):
            raise ValueError(f"Invalid {sidecar} policy")
    return value


def legacy_record_path(root, sidecar, *, policy, migration=False):
    choices = (f"data/fleet-sidecar-policy/{sidecar}.json",) if policy else LEGACY_BASELINES[sidecar]
    for name in choices:
        path = root / name
        if migration and path != path.resolve():
            raise ValueError(f"Resolve the linked station input before migrating {name}")
        if path.exists():
            return path
    return None


def read_managed_record(directory, sidecar, *, policy):
    name = record_name(sidecar, policy=policy)
    with open_directory(directory) as fd:
        raw = read_station_file(fd, name, private=True)
    return raw, parse_record(raw, sidecar, policy=policy, allow_absent=True)


def _replace_record(directory, fd, name, raw):
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp.name, name, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            tmp.unlink(missing_ok=True)


class FleetSidecarStore:
    def __init__(self, code_root):
        self.code_root = Path(code_root).resolve()
        self.managed = None
        if DIRECTORY_KEY in os.environ:
            self.managed = require_external_runtime_path(os.environ[DIRECTORY_KEY], self.code_root)
            require_owned_directory(self.managed)

    def baseline(self, sidecar):
        if self.managed is not None:
            _, value = read_managed_record(self.managed, sidecar, policy=False)
            return f"{DIRECTORY_NAME}/{record_name(sidecar, policy=False)}", value
        path = legacy_record_path(self.code_root, sidecar, policy=False)
        if path is not None:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                return str(path.resolve().relative_to(self.code_root)), value if isinstance(value, dict) else None
            except (OSError, ValueError):
                pass
        return None, None

    def policy(self, sidecar, *, for_update=False):
        if self.managed is not None:
            return read_managed_record(self.managed, sidecar, policy=True)[1]
        path = legacy_record_path(self.code_root, sidecar, policy=True)
        if path is not None:
            if for_update:
                return parse_record(path.read_bytes(), sidecar, policy=True)
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    return value
            except (OSError, ValueError):
                pass
        return empty_policy(sidecar)

    def review_baseline(self, sidecar):
        raw, value = read_managed_record(self.managed, sidecar, policy=False)
        return hashlib.sha256(raw).digest(), value

    def save_baseline(self, sidecar, expected_revision, candidate):
        name = record_name(sidecar, policy=False)
        raw = canonical_bytes(candidate)
        with open_directory(self.managed) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            current = read_station_file(fd, name, private=True)
            if hashlib.sha256(current).digest() != expected_revision:
                raise RevisionConflict("Fleet settings changed. Review the profile again.")
            _replace_record(self.managed, fd, name, raw)

    def update_policy(self, sidecar, updates):
        if self.managed is None:
            directory = self.code_root / "data" / "fleet-sidecar-policy"
            directory.mkdir(parents=True, exist_ok=True)
            name = f"{sidecar}.json"
        else:
            directory = self.managed
            name = record_name(sidecar, policy=True)
        # Lock the directory so atomic replacement and concurrent updates to different rows compose.
        with open_directory(directory) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            value = self.policy(sidecar, for_update=True)
            value.update(schema=SIDECAR_SCHEMA, sidecar=sidecar)
            value["node_modes"].update(updates)
            raw = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
            if self.managed is not None and len(raw) > MAX_PAYLOAD_BYTES:
                raise ValueError("Fleet Ops policy exceeds the station record limit")
            _replace_record(directory, fd, name, raw)
