"""Inspect the single local-frame trajectory shared by Custom Show aircraft."""

import csv
import math


CUSTOM_SHOW_REQUIRED_COLUMNS = ("t", "px", "py", "pz", "vx", "vy", "vz", "ax", "ay", "az", "yaw", "mode")
CUSTOM_SHOW_PATH_METRICS = (
    "path_count", "elapsed_duration_sec", "max_height_above_start_m", "max_distance_from_start_m", "max_speed_m_s",
)
_PREVIEW_COLUMNS = ("t", "px", "py", "pz")
_MAX_RECORD_CHARS = 64 * 1024


class CustomShowError(ValueError):
    """The custom trajectory or one of its review assets is invalid."""


class CustomShowTooLarge(CustomShowError):
    """The show exceeds the portable artifact limits."""


def _portable_records(csv_file):
    remaining = _MAX_RECORD_CHARS

    def lines():
        nonlocal remaining
        while line := csv_file.readline(remaining + 1):
            if len(line) > remaining:
                raise CustomShowTooLarge("Custom Show CSV record exceeds the portable size limit")
            remaining -= len(line)
            yield line

    for row in csv.reader(lines(), strict=True):
        remaining = _MAX_RECORD_CHARS
        yield row


def inspect_custom_show_stream(csv_file, *, include_points: bool = False, max_rows: int | None = None,
                               preview_points_only: bool = False) -> dict:
    try:
        records = csv.reader(csv_file) if max_rows is None else _portable_records(csv_file)
        return _inspect_rows(records, include_points=include_points, max_rows=max_rows,
                             preview_points_only=preview_points_only)
    except (csv.Error, UnicodeError) as exc:
        raise CustomShowError("Invalid Custom Show CSV text") from exc


def _inspect_rows(records, *, include_points, max_rows, preview_points_only):
    fieldnames = next(records, [])
    indexes = {key: index for index, key in enumerate(fieldnames)}
    if max_rows is not None and len(fieldnames) != len(indexes):
        raise CustomShowError("Custom CSV has duplicate protocol column names")
    missing_columns = [column for column in CUSTOM_SHOW_REQUIRED_COLUMNS if column not in indexes]
    if missing_columns:
        raise CustomShowError(f"Custom CSV is missing required protocol columns: {', '.join(missing_columns)}")

    row_count = 0
    duration_sec = max_altitude = max_height = max_distance = max_speed = 0.0
    start = None
    points = []

    for line_no, row in enumerate(records, start=2):
        if len(row) > len(fieldnames):
            raise CustomShowError(f"Invalid custom CSV row {line_no}: unexpected columns")
        if not any(value.strip() for value in row):
            continue
        if max_rows is not None and row_count == max_rows:
            raise CustomShowTooLarge(f"Project Custom Show CSVs support up to {max_rows:,} samples")

        try:
            point = {key: float(row[indexes[key]]) for key in CUSTOM_SHOW_REQUIRED_COLUMNS if key != "mode"}
            if not all(math.isfinite(value) for value in point.values()):
                raise ValueError("trajectory values must be finite")
            point["mode"] = int(row[indexes["mode"]])
        except (IndexError, ValueError) as exc:
            raise CustomShowError(f"Invalid custom CSV row {line_no}: {exc}") from exc

        t = point["t"]
        if t < 0:
            raise CustomShowError(f"Invalid custom CSV row {line_no}: time must be non-negative")
        if t < duration_sec:
            raise CustomShowError(f"Invalid custom CSV row {line_no}: time values must be non-decreasing")

        if start is None:
            start = point
        north, east, down = (point[axis] - start[axis] for axis in ("px", "py", "pz"))
        if max_rows is not None and not all(math.isfinite(value) for value in (north, east, down)):
            raise CustomShowError(f"Invalid custom CSV row {line_no}: position relative to start is too large")
        row_count += 1
        duration_sec = t
        max_altitude = max(max_altitude, -point["pz"])
        max_height = max(max_height, -down)
        max_distance = max(max_distance, math.hypot(north, east, down))
        max_speed = max(max_speed, math.hypot(point["vx"], point["vy"], point["vz"]))
        if include_points:
            points.append({key: point[key] for key in _PREVIEW_COLUMNS} if preview_points_only else point)

    if start is None:
        raise CustomShowError("Custom CSV contains no executable trajectory rows")

    summary = {
        "row_count": row_count, "duration_sec": round(duration_sec, 2), "max_altitude": round(max_altitude, 2),
        "path_count": 1, "elapsed_duration_sec": round(duration_sec - start["t"], 2),
        "max_height_above_start_m": round(max_height, 2) if math.isfinite(max_height) else None,
        "max_distance_from_start_m": round(max_distance, 2) if math.isfinite(max_distance) else None,
        "max_speed_m_s": round(max_speed, 2) if math.isfinite(max_speed) else None,
    }
    if include_points:
        summary["points"] = points
    return summary
