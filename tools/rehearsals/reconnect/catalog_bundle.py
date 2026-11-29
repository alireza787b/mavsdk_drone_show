"""Freeze and inspect the one fleet-plan head reviewed in Project Setup."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zipfile

from src.project_data.bundles import BundleSizeLimit, export_project, verify_project_bundle
from src.project_data.library_review import review_saved_project

from fixture_artifacts import publish
from reconnect_store import Conflict


MAX_ARCHIVE_BYTES = 16 * 1024 * 1024


def archive_bytes(path):
    with path.open("rb") as stream:
        payload = stream.read(MAX_ARCHIVE_BYTES + 1)
    if len(payload) > MAX_ARCHIVE_BYTES:
        raise Conflict("Saved setup exceeds the 16 MiB rehearsal limit.")
    return payload


def inspect_bundle(path, pin):
    """Recompute manifest and object identities, then read the pinned fleet head."""
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise Conflict("Saved setup exceeds the 16 MiB rehearsal limit.")
    verify_project_bundle(path, expected_snapshot_digest=pin["packageDigest"],
                          max_total_asset_bytes=MAX_ARCHIVE_BYTES)
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    if manifest["project"]["project_id"] != pin["projectId"]:
        raise Conflict("The saved package belongs to another project.")
    heads = manifest["heads"]
    if len(heads) != 1 or (heads[0]["domain"], heads[0]["resource_id"]) != ("fleet-plan", "default"):
        raise Conflict("Assign a project with one default fleet-plan head.")
    head = heads[0]
    record = next(row for row in manifest["resources"] if all(row[key] == value for key, value in head.items()))
    if record["revision"] != pin["revision"] or record["digest"] != pin["data"]:
        raise Conflict("The saved revision or digest changed. Review it again.")
    if record["payload"]["schema_version"] != 1:
        raise Conflict("The synthetic reader requires fleet-plan schema version 1.")
    return manifest["project"]["name"], record["payload"]["data"]["fleet"]


def member_callsign(fleet, device):
    for row in fleet:
        if row["hw_id"] == int(device[1:]):
            return row.get("callsign")
    raise Conflict(f"{device} is absent from this saved fleet plan.")


def freeze(service, packages: Path, action):
    if not action.project_id or action.revision is None or not action.digest:
        raise Conflict("Review a saved project, revision and digest before assigning.")
    pin = {"projectId": action.project_id, "revision": action.revision, "data": action.digest}
    try:
        review, tag = review_saved_project(service.catalog, action.project_id)
        if review["archived"]:
            raise Conflict("Restore the archived project before assigning it.")
        with TemporaryDirectory(dir=packages) as directory:
            archive = Path(directory) / "snapshot.zip"
            report = export_project(service, action.project_id, archive, max_archive_bytes=MAX_ARCHIVE_BYTES)
            pin["packageDigest"] = report["source_snapshot_digest"]
            pin["projectName"], fleet = inspect_bundle(archive, pin)
            callsigns = {device: member_callsign(fleet, device) for device in action.targets}
            current, current_tag = review_saved_project(service.catalog, action.project_id)
            if current["archived"] or current_tag != tag:
                raise Conflict("Saved project visibility or metadata changed. Review it again.")
            publish(packages / (pin["packageDigest"] + ".zip"), archive_bytes(archive))
    except Conflict:
        raise
    except BundleSizeLimit as exc:
        raise Conflict("Saved setup exceeds the 16 MiB package size limit.") from exc
    except LookupError as exc:
        raise Conflict("Saved project is unavailable in this library. Refresh and review again.") from exc
    except ValueError as exc:
        raise Conflict("Verify the saved project schema version, content and attachments before assigning.") from exc
    return pin, callsigns
