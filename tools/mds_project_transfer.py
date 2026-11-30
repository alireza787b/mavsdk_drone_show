"""Maintenance project ZIP transfer through the standard catalog and workspace APIs."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import NAMESPACE_URL, uuid5

from src.project_data.active_station import decode_json
from src.project_data.assets import AssetStore
from src.project_data.bundles import backup_selection_tag, export_project, import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, canonical_bytes, digest, label
from src.project_data.service import ProjectService
from src.project_data.station_sources import _directory, _read
from src.project_data.storage_identity import FileIdentity
from src.project_data.workspace import choose_workspace, read_workspace


COMMANDS = {"project-export", "project-verify", "project-restore"}
_MAX_REVIEW_BYTES = 64 * 1024


def _catalog_identity(paths):
    try:
        descriptor = os.open(paths.catalog, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError as exc:
        raise ValueError(f"No {paths.mode.upper()} project catalog. Initialize the station first.") from exc
    try:
        return FileIdentity.capture(paths.catalog, descriptor=descriptor)
    finally:
        os.close(descriptor)


def _workspace_fields(workspace):
    return {"workspace_etag": workspace["etag"], "workspace_generation": workspace["generation"]}


def export_current_project(paths, output: Path) -> dict:
    """Export one pinned snapshot from the current project, without changing the store."""
    identity = _catalog_identity(paths)
    with closing(ProjectCatalog(paths.catalog, expected_identity=identity, read_only=True)) as catalog:
        project = read_workspace(catalog)["project"]
        if project is None:
            raise ValueError("The station has no current project. Select a project before exporting.")
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        receipt = export_project(service, project["project_id"], output)
    return {"mode": paths.mode, **receipt}


def review_project_bundle(bundle: Path, *, expected_snapshot_digest=None, paths=None) -> dict:
    review = verify_project_bundle(bundle, expected_snapshot_digest=expected_snapshot_digest, workspace_preview=True)
    if paths is not None:
        identity = _catalog_identity(paths)
        with closing(ProjectCatalog(paths.catalog, expected_identity=identity, read_only=True)) as catalog:
            workspace = read_workspace(catalog)
        review.update(_workspace_fields(workspace), mode=paths.mode, data_root=str(paths.root),
                      current_project=workspace["project"])
    return review


def _restore_report(paths, review, workspace, *, result):
    return {"result": result, "mode": paths.mode, **_workspace_fields(workspace), "project": workspace["project"],
            "previous_project": workspace["previous"], "source_snapshot_digest": review["source_snapshot_digest"],
            "portable_content_digest": review["portable_content_digest"], "operational_adoption": False}


def _matching_copy(catalog, project_id, snapshot_digest):
    receipt = catalog.bundle_import_receipt(project_id)
    if receipt is None:
        return False
    if receipt["source_snapshot_digest"] != snapshot_digest:
        raise RevisionConflict("This restore reference belongs to a different project backup")
    return True


def _restored_receipt(paths, catalog, workspace, project_id, review):
    project = workspace["project"]
    if (project is None or project["project_id"] != project_id
            or not _matching_copy(catalog, project_id, review["source_snapshot_digest"])):
        return None
    service = ProjectService(catalog, AssetStore(paths.assets, create=False))
    snapshot = service.snapshot(project_id)
    selection_tag = backup_selection_tag(snapshot["project"]["name"], snapshot["resources"], snapshot["heads"])
    if selection_tag != review["candidate_etag"] or read_workspace(catalog)["etag"] != workspace["etag"]:
        raise RevisionConflict("The restored project changed. Review the current project before continuing.")
    return _restore_report(paths, review, workspace, result="already-restored")


def restore_project_bundle(paths, bundle: Path, *, expected_snapshot_digest: str,
                           expected_workspace_etag: str, actor: str) -> dict:
    """Verify before opening a writer, stage a retryable copy, then compare and select."""
    actor = label(actor, maximum=128)
    if not re.fullmatch(r'"workspace:[0-9a-f]{64}"', expected_workspace_etag):
        raise ValueError("Use the full workspace ETag from project-verify --mode")
    review = review_project_bundle(bundle, expected_snapshot_digest=expected_snapshot_digest)
    restore_id = str(uuid5(NAMESPACE_URL, f"mds:project-restore:{paths.mode}:{expected_workspace_etag}:{expected_snapshot_digest}"))
    identity = _catalog_identity(paths)
    with closing(ProjectCatalog(paths.catalog, expected_identity=identity, read_only=True)) as catalog:
        workspace = read_workspace(catalog)
        receipt = _restored_receipt(paths, catalog, workspace, restore_id, review)
        if receipt is not None:
            return receipt
        if workspace["etag"] != expected_workspace_etag:
            raise RevisionConflict("Current project changed. Review the backup and station again before restoring.")

    with closing(ProjectCatalog(paths.catalog, expected_identity=identity)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        if not _matching_copy(catalog, restore_id, expected_snapshot_digest):
            try:
                import_project(service, bundle, actor=actor, expected_snapshot_digest=expected_snapshot_digest,
                               new_project_id=restore_id)
            except sqlite3.IntegrityError:
                # Two invocations of the same reviewed restore can stage concurrently.
                if not _matching_copy(catalog, restore_id, expected_snapshot_digest):
                    raise
        try:
            workspace = choose_workspace(service, restore_id, expected_tag=expected_workspace_etag,
                                         candidate_etag=review["candidate_etag"], actor=actor)
        except RevisionConflict:
            workspace = read_workspace(catalog)
            receipt = _restored_receipt(paths, catalog, workspace, restore_id, review)
            if receipt is None:
                raise
            return receipt
    return _restore_report(paths, review, workspace, result="restored")


def _restore_pins(args, paths):
    if args.review is None:
        if args.expect_snapshot_digest is None or args.expect_workspace_etag is None:
            raise ValueError("Supply --review or both --expect-snapshot-digest and --expect-workspace-etag")
        return args.expect_snapshot_digest, args.expect_workspace_etag
    if args.expect_snapshot_digest is not None or args.expect_workspace_etag is not None:
        raise ValueError("Use --review or the two explicit review flags")
    path = args.review.absolute()
    try:
        with _directory(path.parent) as parent:
            raw = _read(parent, path.name, byte_limit=_MAX_REVIEW_BYTES)
        review = decode_json(raw.decode("utf-8"))
        canonical_bytes(review)
        if not isinstance(review, dict) or not {"mode", "data_root", "source_snapshot_digest", "workspace_etag"} <= review.keys():
            raise ValueError("Review must contain the source digest and destination review")
        snapshot_digest = digest(review["source_snapshot_digest"])
        workspace_etag = review["workspace_etag"]
        if not isinstance(workspace_etag, str):
            raise ValueError("Review must include a workspace ETag")
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid review file. Use project-verify --mode with --json: {exc}") from exc
    if review["mode"] != paths.mode or review["data_root"] != str(paths.root):
        raise ValueError("Review file was produced for a different station data root or mode")
    return snapshot_digest, workspace_etag


def add_project_commands(commands):
    export = commands.add_parser("project-export", help="export the current project to a new portable ZIP")
    export.add_argument("--output", type=Path, required=True, help="new ZIP path")
    verify = commands.add_parser("project-verify", help="verify a portable ZIP and optionally review a destination")
    restore = commands.add_parser("project-restore", help="restore a verified project on an existing station")
    for command in (verify, restore):
        command.add_argument("--bundle", type=Path, required=True, help="portable project ZIP")
        command.add_argument("--expect-snapshot-digest", metavar="SHA256",
                             help="reviewed source snapshot digest from project-verify")
    restore.add_argument("--review", type=Path, help="saved project-verify --mode --json review instead of explicit pins")
    restore.add_argument("--expect-workspace-etag", metavar="ETAG",
                         help="reviewed destination workspace ETag from project-verify --mode")
    restore.add_argument("--actor", default="maintenance", help="operator name for the project audit record")
    for command in (export, verify, restore):
        command.add_argument("--mode", choices=("sitl", "real"), required=command is not verify)
        command.add_argument("--data-root", type=Path, help="override MDS_DATA_ROOT with an absolute external path")
        command.add_argument("--json", action="store_true", dest="as_json", help="print the receipt as JSON")


def run_project_command(args, paths):
    if args.command == "project-export":
        report = export_current_project(paths, args.output)
    elif args.command == "project-verify":
        report = review_project_bundle(args.bundle, expected_snapshot_digest=args.expect_snapshot_digest, paths=paths)
    else:
        snapshot_digest, workspace_etag = _restore_pins(args, paths)
        report = restore_project_bundle(paths, args.bundle, expected_snapshot_digest=snapshot_digest,
                                        expected_workspace_etag=workspace_etag, actor=args.actor)

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    if args.command == "project-export":
        print(f"Exported {report['mode'].upper()} project to {report['destination']} ({report['size_bytes']:,} bytes)")
    elif args.command == "project-verify":
        print(f"Verified project {report['name']} ({report['aircraft_count']} aircraft, {report['asset_bytes']:,} asset bytes)")
        if paths is not None:
            current = report["current_project"]
            print(f"Current {report['mode'].upper()} project: {current['name'] if current else 'None'}")
            print(f"Workspace ETag: {report['workspace_etag']}")
    else:
        print(f"{report['mode'].upper()} project {report['result'].replace('-', ' ')}: {report['project']['name']}")
        previous = report["previous_project"]
        if previous is not None:
            print(f"Previous setup: {previous['name']} (Restore previous setup in Mission Config)")
    print(f"Snapshot digest: {report['source_snapshot_digest']}")
