"""Bounded validation and staging for standard SkyBrush artifacts."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import shutil
import stat
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path

from .show_package_schema import (
    MAX_SHOW_ASSET_BYTES, MAX_SHOW_ASSET_TOTAL_BYTES, MAX_SHOW_SLOTS,
    ShowPackageError, ShowPackageTooLarge, show_summary, trajectory_slot,
)


_RAW_COLUMNS = ("Time [msec]", "x [m]", "y [m]", "z [m]", "Red", "Green", "Blue")
_PROCESSED_COLUMNS = ("t", "px", "py", "pz", "vx", "vy", "vz", "ax", "ay", "az",
                      "yaw", "mode", "idx", "ledr", "ledg", "ledb")
_ZIP_MAX_ENTRIES = 10_000
_CSV_MAX_LINE = 64 * 1024
_CHUNK_BYTES = 1024 * 1024
# Older stock show exports used a 50 ms grid that excluded the end sample.
_LEGACY_END_SAMPLE_GAP_SECONDS = 0.05
# Budget a typical generated row of indices and floating-point samples before
# constructing any interpolation arrays. The exported files are capped again.
_ESTIMATED_PROCESSED_ROW_BYTES = 256


@contextmanager
def open_regular(path: Path, *, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ShowPackageError("SkyBrush artifacts must be regular files")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream, before.st_size
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ShowPackageError("SkyBrush artifact changed while reading")
    finally:
        os.close(fd)


def _members(archive):
    seen, trajectories = set(), {}
    total = 0
    for entry in archive.infolist():
        name = entry.filename
        parts = name.removesuffix("/").split("/")
        if (name != entry.orig_filename or "\\" in name or ":" in name
                or any(part in {"", ".", ".."} for part in parts)
                or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in name)):
            raise ShowPackageError("SkyBrush ZIP contains an unsafe member path")
        folded = name.removesuffix("/").casefold()
        if folded in seen:
            raise ShowPackageError("SkyBrush ZIP contains duplicate member paths")
        seen.add(folded)
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if kind not in ((0, stat.S_IFDIR) if entry.is_dir() else (0, stat.S_IFREG)):
            raise ShowPackageError("SkyBrush ZIP members must be regular files or folders")
        if entry.flag_bits & (0x1 | 0x40) or entry.volume:
            raise ShowPackageError("Encrypted or multipart SkyBrush ZIP members are unsupported")
        if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ShowPackageError("Unsupported SkyBrush ZIP compression")
        total += entry.file_size
        if entry.file_size > MAX_SHOW_ASSET_BYTES or total > MAX_SHOW_ASSET_TOTAL_BYTES:
            raise ShowPackageTooLarge("SkyBrush ZIP expands beyond its size limit")
        basename = parts[-1]
        if not entry.is_dir() and basename.lower().endswith(".csv"):
            trajectory_slot(basename)
            if basename in trajectories:
                raise ShowPackageError("SkyBrush ZIP contains duplicate trajectory filenames")
            trajectories[basename] = entry
    if not trajectories:
        raise ShowPackageError("SkyBrush ZIP contains no drone CSV trajectories")
    if len(trajectories) > MAX_SHOW_SLOTS:
        raise ShowPackageTooLarge(f"SkyBrush packages support up to {MAX_SHOW_SLOTS} trajectory files")
    return trajectories


@contextmanager
def _show_archive(stream, size):
    from .bundles import _check_container
    from .bundle_manifest import BundleError

    if size > MAX_SHOW_ASSET_BYTES:
        raise ShowPackageTooLarge("SkyBrush ZIP exceeds its size limit")
    try:
        _check_container(stream, size_bytes=size, max_entries=_ZIP_MAX_ENTRIES)
        with zipfile.ZipFile(stream, "r", allowZip64=False) as archive:
            yield archive, _members(archive)
    except (BundleError, zipfile.BadZipFile, zipfile.LargeZipFile, EOFError,
            UnicodeError, RuntimeError, NotImplementedError, zlib.error) as exc:
        raise ShowPackageError("Invalid or unsupported SkyBrush ZIP archive") from exc


def _csv_lines(stream):
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
    try:
        while line := text.readline(_CSV_MAX_LINE + 1):
            if len(line) > _CSV_MAX_LINE:
                raise ShowPackageError("SkyBrush CSV exceeds the supported line length")
            yield line
    finally:
        text.detach()


def inspect_csv(stream, name, *, processed=False):
    columns = _PROCESSED_COLUMNS if processed else _RAW_COLUMNS
    with_lines = _csv_lines(stream)
    rows = csv.reader(with_lines, strict=True)
    count = 0
    earliest, duration, altitude = math.inf, 0.0, 0.0
    try:
        header = next((row for row in rows if row), None)
        if header is None or len(set(header)) != len(header) or not set(columns) <= set(header):
            raise ValueError("Missing or duplicate CSV columns")
        indexes = [header.index(column) for column in columns]
        for row in rows:
            if not row or (len(row) == 1 and not row[0].strip()):
                continue
            if len(row) != len(header):
                raise ValueError("Inconsistent CSV row width")
            values = [float(row[index]) for index in indexes]
            if not all(math.isfinite(value) for value in values) or values[0] < 0:
                raise ValueError("CSV samples must be finite with nonnegative timestamps")
            timestamp = values[0]
            if processed and (timestamp <= duration if count else timestamp != 0.0):
                raise ValueError("Processed CSV timestamps must start at zero and increase")
            count += 1
            earliest = min(earliest, timestamp)
            duration = max(duration, timestamp)
            altitude = max(altitude, values[3])
        if count < 2 or earliest == duration:
            raise ValueError("CSV needs at least two trajectory samples")
    except (ValueError, UnicodeError, csv.Error, OverflowError) as exc:
        raise ShowPackageError(f"Invalid SkyBrush trajectory {name}") from exc
    finally:
        with_lines.close()
    return duration, altitude


def stage_show_archive(archive_path: Path, raw_dir: Path, *, sample_interval: float | None = None) -> int:
    """Validate then flatten an upload into a caller-owned, empty staging directory."""
    if sample_interval is not None and (not math.isfinite(sample_interval) or sample_interval <= 0):
        raise ValueError("SkyBrush processing requires a positive sample interval")
    raw_dir = Path(raw_dir)
    if not raw_dir.is_dir() or raw_dir.is_symlink() or any(raw_dir.iterdir()):
        raise ShowPackageError("SkyBrush extraction requires an empty staging directory")
    with open_regular(Path(archive_path)) as (source, size), _show_archive(source, size) as (archive, entries):
        estimated_total = size + sum(entry.file_size for entry in entries.values())
        for name, entry in entries.items():
            with archive.open(entry) as stream, (raw_dir / name).open("xb") as target:
                shutil.copyfileobj(stream, target, length=_CHUNK_BYTES)
            with (raw_dir / name).open("rb") as stream:
                duration_ms, _ = inspect_csv(stream, name)
            if sample_interval is not None:
                estimated = (duration_ms / 1000 / sample_interval + 2) * _ESTIMATED_PROCESSED_ROW_BYTES
                estimated_total += estimated
                if estimated > MAX_SHOW_ASSET_BYTES or estimated_total > MAX_SHOW_ASSET_TOTAL_BYTES:
                    raise ShowPackageTooLarge("SkyBrush duration exceeds the trajectory processing size limit")
    return sum("/" in entry.filename for entry in entries.values())


def _verify_original(source, size, raw_assets):
    with _show_archive(source, size) as (archive, members):
        if set(members) != set(raw_assets):
            raise ShowPackageError("Original SkyBrush ZIP does not match the saved raw trajectories")
        for name, entry in members.items():
            asset = raw_assets[name]
            if entry.file_size != asset["size_bytes"]:
                raise ShowPackageError(f"Raw trajectory {name} differs from the original ZIP")
            checksum = hashlib.sha256()
            with archive.open(entry) as stream:
                while chunk := stream.read(_CHUNK_BYTES):
                    checksum.update(chunk)
            if checksum.hexdigest() != asset["sha256"]:
                raise ShowPackageError(f"Raw trajectory {name} differs from the original ZIP")


def _verify_plot(stream, name):
    from PIL import Image

    try:
        with Image.open(stream, formats=("JPEG",)) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError("SkyBrush plot image is too large to render")
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ShowPackageError(f"Invalid SkyBrush plot {name}") from exc


def _verify_metrics(stream, slot_count):
    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Metric must be finite")
        return number

    def distinct_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate metrics field")
            result[key] = value
        return result

    try:
        metrics = json.load(stream, parse_constant=finite, parse_float=finite, object_pairs_hook=distinct_keys)
        if not isinstance(metrics, dict):
            raise ValueError("Metrics must be a JSON object")
        for section in ("basic_metrics", "safety_metrics", "performance_metrics", "formation_metrics", "quality_metrics", "show_info"):
            if section in metrics and not isinstance(metrics[section], dict):
                raise ValueError("Invalid show metrics section")
        count = metrics.get("basic_metrics", {}).get("drone_count", slot_count)
        if type(count) is not int or count != slot_count:
            raise ValueError("Metrics must match the number of show slots")
        collisions = metrics.get("safety_metrics", {}).get("collision_warnings_count", 0)
        speed = metrics.get("performance_metrics", {}).get("max_velocity_ms", 0)
        if type(collisions) is not int or collisions < 0 or type(speed) not in (int, float) or speed < 0:
            raise ValueError("Invalid show metrics values")
    except (ValueError, UnicodeError, TypeError, RecursionError, OverflowError) as exc:
        raise ShowPackageError("Invalid saved SkyBrush metrics") from exc


def open_verified_asset(assets, asset):
    stream = assets.open(asset["sha256"])
    try:
        if os.fstat(stream.fileno()).st_size != asset["size_bytes"]:
            raise ShowPackageError("SkyBrush asset size differs from its saved metadata")
    except BaseException:
        stream.close()
        raise
    return stream


def verify_show_artifacts(data, open_asset):
    """Validate portable artifacts with a reader for each manifest-verified digest."""
    raw_assets = {asset["name"]: asset for asset in data["raw"]}
    source = data["source"]
    with open_asset(source) as stream:
        _verify_original(stream, source["size_bytes"], raw_assets)
    if verify_show_outputs(data, open_asset) != data["summary"]:
        raise ShowPackageError("Saved SkyBrush summary differs from its raw trajectories")


def verify_show_outputs(data, open_asset):
    """Check station-readable files, including legacy imports without an original ZIP."""
    raw_assets = {asset["name"]: asset for asset in data["raw"]}
    duration, altitude = 0.0, 0.0
    raw_durations = {}
    for name, asset in raw_assets.items():
        with open_asset(asset) as stream:
            raw_duration, raw_altitude = inspect_csv(stream, name)
        raw_durations[name] = raw_duration
        duration, altitude = max(duration, raw_duration), max(altitude, raw_altitude)
    slot_count = len(raw_assets)
    for asset in data["processed"]:
        name = asset["name"]
        with open_asset(asset) as stream:
            processed_duration, _ = inspect_csv(stream, name, processed=True)
        source_duration = raw_durations[name] / 1000
        if (not math.isclose(processed_duration, source_duration, rel_tol=1e-10, abs_tol=1e-10)
                and not 0 < round(source_duration - processed_duration, 10) <= _LEGACY_END_SAMPLE_GAP_SECONDS):
            raise ShowPackageError(f"Processed trajectory {name} has a different duration than its source")
    for asset in data["plots"]:
        with open_asset(asset) as stream:
            _verify_plot(stream, asset["name"])
    if data["metrics"] is not None:
        with open_asset(data["metrics"]) as stream:
            _verify_metrics(stream, slot_count)
    return show_summary(slot_count, duration, altitude)
