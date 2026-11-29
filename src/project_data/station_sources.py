"""Inspect legacy station files or an explicitly supplied active station snapshot."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import stat
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.project_data.contracts import MAX_PAYLOAD_BYTES, canonical_bytes
from src.project_data.resources import FleetEntry, FormationOrigin, configuration_schema_version, native_origin_fields, validate_resource
from src.smart_swarm_contract import SwarmMember

from .legacy_fields import DOCUMENTED_FLEET_FIELDS, review_flat_fields


MAX_ROWS = 1024
MAX_FIELD_NAMES = 32
_MODELS = {"fleet": FleetEntry, "swarm": SwarmMember, "origin": FormationOrigin}
_CSV_SWARM_ALIASES = {"offset_n": "offset_x", "offset_e": "offset_y",
                      "offset_alt": "offset_z", "body_coord": "frame"}
_PUBLIC_EXTENSIONS = DOCUMENTED_FLEET_FIELDS | {"x", "y", "debug_port"}


@dataclass(frozen=True)
class ActiveStationInputs:
    fleet: list[dict]
    swarm: list[dict]
    origin: dict | None


@dataclass
class Inspection:
    state: str
    detail: str
    count: int | None = None
    data: list | dict | None = None
    sources: list[str] = field(default_factory=list)
    unknown: Counter = field(default_factory=Counter)
    source_digests: dict[str, str] = field(default_factory=dict)
    can_review_fields: bool = False
    reviewed_fields: set[str] = field(default_factory=set)

    @property
    def unsupported_fields(self):
        return _inventory(self.unknown)


class _Issue(ValueError):
    def __init__(self, state, detail):
        super().__init__(detail)
        self.state = state


@contextmanager
def _directory(path: Path, *, parent=None):
    # All station reads, including the data directory and the caller's root,
    # walk pinned descriptors. Replacing a path with a symlink cannot redirect a read.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        for component in path.parts:
            parent = os.open(component, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent


def _read(root, relative, *, byte_limit=MAX_PAYLOAD_BYTES):
    path = Path(relative)
    with _directory(path.parent, parent=root) as parent:
        with ExitStack() as stack:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise _Issue("unsupported", "Only regular station files can be reviewed.")
            if before.st_size > byte_limit:
                raise _Issue("unsupported", f"File exceeds the {byte_limit}-byte station input limit.")
            with open(fd, "rb", closefd=False) as stream:
                raw = stream.read(byte_limit + 1)
            try:
                after = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                raise _Issue("ambiguous", "File changed during review. Refresh the preview.") from None
            if (len(raw) != before.st_size or before.st_dev != after.st_dev
                    or before.st_ino != after.st_ino or before.st_ctime_ns != after.st_ctime_ns):
                raise _Issue("ambiguous", "File changed during review. Refresh the preview.")
    return raw


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _Issue("ambiguous", "A JSON object has a repeated field.")
    return result


def _inventory(unknown):
    # Input keys can themselves contain private data. Only documented
    # extension names can appear verbatim in the interactive report.
    labels = []
    private = 0
    remainder = 0
    for key, count in sorted(unknown.items(), key=lambda item: (item[0] not in _PUBLIC_EXTENSIONS, item[0])):
        if len(labels) == MAX_FIELD_NAMES:
            remainder += count
            continue
        if key in _PUBLIC_EXTENSIONS:
            name = key
        else:
            private += 1
            name = f"Custom field {private}"
        labels.append({"field": name, "occurrences": count})
    if len(unknown) > MAX_FIELD_NAMES:
        labels.append({"field": f"{len(unknown) - MAX_FIELD_NAMES} additional custom fields",
                       "occurrences": remainder})
    return labels


def _csv_rows(text, domain, *, preserve_native=False):
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    names = next(reader, [])
    header = [cell.strip() for cell in names]
    if preserve_native and names != header:
        raise _Issue("ambiguous", "A padded CSV header needs review before exact preservation.")
    if not header or any(not key for key in header):
        raise _Issue("malformed", "The CSV requires a named header row.")
    if len(set(header)) != len(header):
        raise _Issue("ambiguous", "The CSV repeats a column name.")
    required = {"hw_id", "pos_id", "ip", "mavlink_port"} if domain == "fleet" else {"hw_id"}
    if not required.issubset(header):
        raise _Issue("malformed", "The CSV header is missing required columns.")
    trim_fields = (set(_MODELS[domain].model_fields) - {"notes"}) | {"marker_color"} | set(_CSV_SWARM_ALIASES)
    if preserve_native:
        trim_fields = set()
    rows = []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise _Issue("malformed", "A CSV row has a different number of fields from its header.")
        if len(rows) >= MAX_ROWS:
            raise _Issue("unsupported", f"File exceeds the {MAX_ROWS}-record preview limit.")
        rows.append({key: cell.strip() if key in trim_fields else cell for key, cell in zip(header, cells)})
    return rows, header


def _assign_alias(row, alias, target, value):
    if target in row and row[target] != value:
        raise _Issue("ambiguous", f"The {alias} and {target} fields disagree.")
    del row[alias]
    row[target] = value


def _color(value):
    if isinstance(value, str) and re.fullmatch(r"#[a-fA-F0-9]{3}(?:[a-fA-F0-9]{3})?", value):
        return ("#" + "".join(c * 2 for c in value[1:]) if len(value) == 4 else value).lower()
    return value


def normalize_legacy_fleet_transport(row):
    """Normalize decimal legacy transport fields in a detached fleet record."""
    for key in ("mavlink_port", "baudrate"):
        value = row.get(key)
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            row[key] = int(value)


def _normalize_row(domain, row, csv_input, notes, *, sqlite_input):
    if csv_input:
        for key in {"hw_id", "follow", "pos_id", "baudrate", "mavlink_port"} & row.keys():
            if not re.fullmatch(r"[0-9]+", row[key] or "0"):
                raise _Issue("malformed", "An integer CSV field is invalid.")
            row[key] = int(row[key] or "0")
        for key in {"offset_x", "offset_y", "offset_z", "offset_n", "offset_e", "offset_alt"} & row.keys():
            row[key] = float(row[key] or "0")
        if domain == "swarm":
            for legacy, target in _CSV_SWARM_ALIASES.items():
                if legacy in row:
                    value = row[legacy]
                    if legacy == "body_coord":
                        if value not in ("", "0", "1"):
                            raise _Issue("malformed", "The legacy body_coord flag is invalid.")
                        value = "body" if value == "1" else "ned"
                    _assign_alias(row, legacy, target, value)
                    notes.add("Legacy frame and offset columns use project field names.")
    elif sqlite_input and domain == "fleet":
        normalize_legacy_fleet_transport(row)
    if domain == "fleet" and "marker_color" in row:
        if "color" in row:
            row["color"] = _color(row["color"])
        _assign_alias(row, "marker_color", "color", _color(row["marker_color"]))
        notes.add("Station marker_color maps to the project's six-digit color field.")


def _inspect(text, domain, path, include_custom_fields):
    csv_input = path.endswith(".csv")
    notes = set()
    header = []
    if csv_input:
        data, header = _csv_rows(text, domain)
        notes.add("Legacy CSV columns were read in memory.")
    else:
        data = json.loads(text, object_pairs_hook=_unique_object)
        canonical_bytes(data)
        if domain != "origin" and isinstance(data, dict):
            key = "drones" if domain == "fleet" else "assignments"
            if set(data) - {"version", key}:
                return Inspection("unsupported", "The station wrapper has unsupported fields.",
                                  unknown=Counter(set(data) - {"version", key}))
            if type(data.get("version")) is not int or data["version"] != 1:
                raise _Issue("unsupported", "Unrecognized station wrapper version.")
            data = data.get(key)
            notes.add("Read the version 1 station wrapper.")
    return _inspect_records(data, domain, include_custom_fields, csv_input=csv_input, notes=notes, header=header)


def _inspect_records(data, domain, include_custom_fields, *, csv_input, notes, header, sqlite_input=False):
    if domain == "origin":
        if not isinstance(data, dict):
            raise _Issue("malformed", "The origin file requires a coordinate object.")
        rows = [data]
    else:
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise _Issue("malformed", "The station file requires a list of records.")
        rows = data
    if len(rows) > MAX_ROWS:
        raise _Issue("unsupported", f"File exceeds the {MAX_ROWS}-record preview limit.")
    known = set(_MODELS[domain].model_fields)
    if domain in {"fleet", "origin"}:
        known.add("extensions")
    if domain == "fleet":
        known.add("marker_color")
    if domain == "swarm" and csv_input:
        known.update(_CSV_SWARM_ALIASES)
    review = review_flat_fields(rows, header, domain, known, include=include_custom_fields)
    if review.blocked:
        return Inspection("unsupported", review.issue or "The project format cannot represent all station fields.",
                          len(rows), unknown=review.blocked, can_review_fields=review.eligible)
    if review.issue:
        notes.add(review.issue)
    elif review.included:
        notes.add("Reviewed additional fields are included as portable metadata.")

    if domain == "origin":
        version = data.get("version")
        if version is None or type(version) is int and version == 1:
            raise _Issue("unsupported", "Legacy origin needs review of its altitude and source.")
        if type(version) is not int or version != 2:
            raise _Issue("unsupported", "Unrecognized origin version.")
        if type(data.get("timestamp")) is int:
            ms = data["timestamp"]
            if ms < 0:
                raise _Issue("malformed", "Invalid origin timestamp.")
            data["timestamp"] = (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)).isoformat()
            notes.add("Converted the version 2 millisecond timestamp to UTC in memory.")
    else:
        for row in rows:
            _normalize_row(domain, row, csv_input, notes, sqlite_input=sqlite_input)
    version = configuration_schema_version(rows if domain == "fleet" else [], data if domain == "origin" else None)
    checked = validate_resource(domain, data, schema_version=version)
    if domain == "fleet":
        for row in checked:
            if "color" in row:
                row["color"] = row["color"].lower()
    # Canonical defaults can expand a small source beyond the typed store's
    # payload limit. Attribute that failure to the input which expanded.
    try:
        canonical_bytes(checked)
    except ValueError:
        return Inspection("unsupported", "Normalized records exceed the 1 MiB project limit.", len(rows))
    detail = " ".join(sorted(notes)) or "Validated against the project format."
    return Inspection("ready" if rows else "empty", detail, len(rows), checked,
                      can_review_fields=review.eligible, reviewed_fields=review.included)


def _source(root, path, domain, include_custom_fields):
    try:
        raw = _read(root, path)
        result = _inspect(raw.decode("utf-8"), domain, path, include_custom_fields)
        result.source_digests[path] = hashlib.sha256(raw).hexdigest()
    except FileNotFoundError:
        return None
    except _Issue as issue:
        result = Inspection(issue.state, str(issue))
    except OSError:
        result = Inspection("unsupported", "The station file could not be read safely.")
    except (ValueError, TypeError, RecursionError, OverflowError, csv.Error):
        result = Inspection("malformed", "The file contains invalid data for this project domain.")
    result.sources = [path]
    return result


def _active_source(rows, domain, include_custom_fields):
    label = f"Active station SQLite ({domain})"
    try:
        raw = canonical_bytes(rows)
        # Review can modify the records in memory. Keep the reviewed source
        # digest bound to the original snapshot, including fields changed by normalization.
        data = json.loads(raw)
        notes = set()
        if domain == "origin":
            interpreted = data | native_origin_fields(data)
            if data != interpreted:
                notes.add("Converted native coordinates, defaults or timestamp for the portable project.")
            data = interpreted
        result = _inspect_records(data, domain, include_custom_fields,
                                  csv_input=False, notes=notes, header=(), sqlite_input=True)
        result.source_digests[label] = hashlib.sha256(raw).hexdigest()
    except _Issue as issue:
        result = Inspection(issue.state, str(issue))
    except (ValueError, TypeError, RecursionError, OverflowError):
        result = Inspection("malformed", "The active station records could not be represented as project data.")
    result.sources = [label]
    return result


def _choose(root, domain, paths, include_custom_fields):
    found = []
    for path in paths:
        item = _source(root, path, domain, include_custom_fields)
        if item is not None:
            if domain == "origin":
                if path.endswith(".default.json"):
                    item.detail = "Using the packaged SITL default because the station override is absent. " + item.detail
                return item
            found.append(item)
    if not found:
        return Inspection("missing", f"No station file found for {' or '.join(paths)}.")
    if len(found) == 1:
        return found[0]
    invalid = [item for item in found if item.state not in {"ready", "empty"}]
    if invalid:
        detail = " ".join(f"{item.sources[0]} — {item.detail}" for item in invalid)
        unknown = Counter()
        for item in invalid:
            unknown.update(item.unknown)
        return Inspection(invalid[0].state, detail, sources=paths, unknown=unknown,
                          can_review_fields=all(item.can_review_fields for item in invalid))
    if canonical_bytes(found[0].data) != canonical_bytes(found[1].data):
        return Inspection("ambiguous", "The JSON and CSV files describe different records.", sources=paths)
    item = found[0]
    item.sources = paths
    item.source_digests.update(found[1].source_digests)
    item.can_review_fields |= found[1].can_review_fields
    item.reviewed_fields |= found[1].reviewed_fields
    item.detail = "The JSON and CSV files describe the same records. " + found[1].detail
    return item


def _identity(root, relative):
    path = Path(relative)
    try:
        with _directory(path.parent, parent=root) as parent:
            meta = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        return meta.st_dev, meta.st_ino, meta.st_ctime_ns
    except OSError as exc:
        return exc.errno


def inspect_station(code_root: Path, mode: str, *, include_custom_fields=False,
                    active_inputs: ActiveStationInputs | None = None) -> dict[str, Inspection]:
    if mode not in ("sitl", "real"):
        raise ValueError("Expected an explicit sitl or real station mode.")
    suffix = "_sitl" if mode == "sitl" else ""
    checked = {}
    paths = {}
    packaged_origin = "data/origin.sitl.default.json"
    if active_inputs is None:
        paths.update(fleet=[f"config{suffix}.json", f"config{suffix}.csv"],
                     swarm=[f"swarm{suffix}.json", f"swarm{suffix}.csv"],
                     origin=["data/origin.json"])
        if mode == "sitl":
            paths["origin"].append(packaged_origin)
    else:
        checked.update(fleet=_active_source(active_inputs.fleet, "fleet", include_custom_fields),
                       swarm=_active_source(active_inputs.swarm, "swarm", include_custom_fields))
        if active_inputs.origin is not None:
            checked["origin"] = _active_source(active_inputs.origin, "origin", include_custom_fields)
        elif mode == "sitl":
            paths["origin"] = [packaged_origin]
        else:
            checked["origin"] = Inspection("missing", "No origin has been saved at this station.")
    if not paths:
        return checked
    directory = Path(code_root).absolute()
    try:
        if ".." in directory.parts:
            raise ValueError("Invalid station directory.")
        with _directory(directory) as root:
            before = {path: _identity(root, path) for candidates in paths.values() for path in candidates}
            checked.update({name: _choose(root, name, candidates, include_custom_fields) for name, candidates in paths.items()})
            for domain, candidates in paths.items():
                sources = checked[domain].sources
                # The packaged origin is irrelevant when an override is present.
                consulted = candidates[:1] if domain == "origin" and sources == candidates[:1] else candidates
                if any(_identity(root, path) != before[path] for path in consulted):
                    checked[domain] = Inspection("ambiguous", "Station files changed during review. Refresh the preview.")
    except (ValueError, OSError):
        checked.update({name: Inspection("unsupported", "The station directory could not be read safely.") for name in paths})
    return checked
