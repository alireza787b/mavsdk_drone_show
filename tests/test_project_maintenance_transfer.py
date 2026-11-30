"""Public portable transfer commands preserve station authority and restore receipts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from src.project_data.assets import AssetCorruptionError, AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.workspace import choose_workspace, read_workspace
from tools import mds_project_transfer as transfer
from tools.mds_station_data import initialize_station


_ROOT = Path(__file__).resolve().parents[1]
_CLI = _ROOT / "tools/mds_station_data.py"
_STARTER = _ROOT / "assets/starter/sitl-project.zip"


def station_flags(paths):
    return ["--mode", paths.mode, "--data-root", str(paths.root)]


def cli(*args, **kwargs):
    return subprocess.run([sys.executable, str(_CLI), *args], capture_output=True, text=True, **kwargs)


def json_cli(*args):
    return json.loads(cli(*args, "--json", check=True).stdout)


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cli_exports_verifies_and_restores_without_changing_active_station(tmp_path):
    source = ProjectPaths(tmp_path / "sender", "sitl")
    target = ProjectPaths(tmp_path / "receiver", "real")
    sent = initialize_station(source)
    prior = initialize_station(target)
    active_digest = file_digest(target.active_station)
    before_source = file_digest(source.catalog)
    before_target = file_digest(target.catalog)

    archive = tmp_path / "portable show backup.zip"
    exported = json_cli("project-export", *station_flags(source), "--output", str(archive))
    assert exported["project_id"] == sent["project_id"]
    assert exported["size_bytes"] == archive.stat().st_size
    assert file_digest(source.catalog) == before_source
    published = file_digest(archive)
    failed = cli("project-export", *station_flags(source), "--output", str(archive))
    assert failed.returncode == 1 and "already exists" in failed.stderr
    assert file_digest(archive) == published

    checked = json_cli("project-verify", *station_flags(target), "--bundle", str(archive))
    assert checked["current_project"]["project_id"] == prior["project_id"]
    assert checked["standard_show"]["slot_count"] == 5 and checked["custom_show"]["path_count"] == 1
    assert checked["source_snapshot_digest"] == exported["source_snapshot_digest"]
    assert file_digest(target.catalog) == before_target
    review_file = tmp_path / "restore review.json"
    review_file.write_text(json.dumps(checked), encoding="utf-8")
    restore_args = ["project-restore", *station_flags(target), "--bundle", str(archive)]
    with_target = [*restore_args,
                   "--expect-snapshot-digest", checked["source_snapshot_digest"],
                   "--expect-workspace-etag", checked["workspace_etag"]]
    receipt = json_cli(*restore_args, "--review", str(review_file))
    assert receipt["result"] == "restored" and receipt["operational_adoption"] is False
    assert receipt["previous_project"]["project_id"] == prior["project_id"]
    assert receipt["portable_content_digest"] == exported["portable_content_digest"]
    assert receipt["workspace_generation"] == checked["workspace_generation"] + 1
    assert file_digest(target.active_station) == active_digest
    assert json_cli(*with_target) == {**receipt, "result": "already-restored"}

    with closing(ProjectCatalog(target.catalog)) as catalog:
        assert len(catalog.list_projects()) == 2
        service = ProjectService(catalog, AssetStore(target.assets, create=False))
        current = receipt["project"]["project_id"]
        assert service.get_resource(current, "custom-show")["payload"]["data"]["summary"]["path_count"] == 1
        choose_workspace(service, prior["project_id"], expected_tag=receipt["workspace_etag"],
                         candidate_etag=receipt["previous_project"]["etag"], actor="undo test")
        assert read_workspace(catalog)["project"]["project_id"] == prior["project_id"]
    rejected = cli(*with_target)
    assert rejected.returncode == 1 and "Current project changed" in rejected.stderr
    assert file_digest(target.active_station) == active_digest


def test_invalid_source_or_stale_review_does_not_stage_a_copy(tmp_path):
    target = ProjectPaths(tmp_path / "receiver", "real")
    first = initialize_station(target)
    review = transfer.review_project_bundle(_STARTER, paths=target)
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"truncated")
    before = file_digest(target.catalog)
    flags = {"expected_snapshot_digest": review["source_snapshot_digest"],
             "expected_workspace_etag": review["workspace_etag"], "actor": "test"}
    with pytest.raises(ValueError):
        transfer.restore_project_bundle(target, broken, **flags)
    with pytest.raises(ValueError, match="differs from the expected"):
        transfer.restore_project_bundle(target, _STARTER, **(flags | {"expected_snapshot_digest": "0" * 64}))
    assert file_digest(target.catalog) == before

    with closing(ProjectCatalog(target.catalog)) as catalog:
        ProjectService(catalog, AssetStore(target.assets)).save_configuration(
            first["project_id"], [], [], {"lat": 2.0, "lon": 3.0, "alt": 4.0, "alt_source": "manual"},
            expected_revision=1, actor="other operator",
        )
    before = file_digest(target.catalog)
    with pytest.raises(RevisionConflict, match="Current project changed"):
        transfer.restore_project_bundle(target, _STARTER, **flags)
    assert file_digest(target.catalog) == before


def test_restore_resumes_same_copy_after_interruption_before_selection(tmp_path, monkeypatch):
    target = ProjectPaths(tmp_path / "receiver", "real")
    first = initialize_station(target)
    review = transfer.review_project_bundle(_STARTER, paths=target)
    flags = {"expected_snapshot_digest": review["source_snapshot_digest"],
             "expected_workspace_etag": review["workspace_etag"], "actor": "test"}

    def interrupt(*args, **kwargs):
        raise RuntimeError("interrupted after staging")

    with monkeypatch.context() as patch:
        patch.setattr(transfer, "choose_workspace", interrupt)
        with pytest.raises(RuntimeError, match="interrupted after staging"):
            transfer.restore_project_bundle(target, _STARTER, **flags)
    with closing(ProjectCatalog(target.catalog, read_only=True)) as catalog:
        assert read_workspace(catalog)["project"]["project_id"] == first["project_id"]
        staged, = [row["project_id"] for row in catalog.list_projects() if row["project_id"] != first["project_id"]]

    receipt = transfer.restore_project_bundle(target, _STARTER, **flags)
    assert receipt["project"]["project_id"] == staged
    assert receipt["previous_project"]["project_id"] == first["project_id"]


def test_concurrent_retries_select_one_copy_and_one_generation(tmp_path):
    target = ProjectPaths(tmp_path / "receiver", "real")
    initialize_station(target)
    review = transfer.review_project_bundle(_STARTER, paths=target)
    flags = {"expected_snapshot_digest": review["source_snapshot_digest"],
             "expected_workspace_etag": review["workspace_etag"], "actor": "test"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: transfer.restore_project_bundle(target, _STARTER, **flags), range(2)))
    assert {item["result"] for item in receipts} == {"restored", "already-restored"}
    assert len({item["project"]["project_id"] for item in receipts}) == 1
    with closing(ProjectCatalog(target.catalog, read_only=True)) as catalog:
        assert len(catalog.list_projects()) == 2 and read_workspace(catalog)["generation"] == 2


@pytest.mark.parametrize("change", ["edit", "switch-back", "damage"])
def test_restore_retry_verifies_current_content_instead_of_provenance_only(tmp_path, change):
    target = ProjectPaths(tmp_path / "receiver", "real")
    previous = initialize_station(target)
    review = transfer.review_project_bundle(_STARTER, paths=target)
    flags = {"expected_snapshot_digest": review["source_snapshot_digest"],
             "expected_workspace_etag": review["workspace_etag"], "actor": "test"}
    restored = transfer.restore_project_bundle(target, _STARTER, **flags)
    project_id = restored["project"]["project_id"]
    with closing(ProjectCatalog(target.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(target.assets))
        if change == "edit":
            record = service.get_resource(project_id, "fleet-plan")
            payload = record["payload"]["data"]
            payload["fleet"][0]["callsign"] = "Changed after restore"
            service.save_configuration(project_id, **payload, expected_revision=record["revision"], actor="editor")
        elif change == "switch-back":
            previous_workspace = choose_workspace(service, previous["project_id"], expected_tag=restored["workspace_etag"],
                                                  candidate_etag=restored["previous_project"]["etag"], actor="operator")
            choose_workspace(service, project_id, expected_tag=previous_workspace["etag"],
                             candidate_etag=previous_workspace["previous"]["etag"], actor="operator")
        else:
            checksum = service.get_resource(project_id, "custom-show")["payload"]["data"]["source"]["sha256"]
            path = target.assets / "objects" / checksum[:2] / checksum
            path.chmod(0o600)
            path.write_bytes(b"damaged")
    before = file_digest(target.catalog)
    if change == "switch-back":
        retry = transfer.restore_project_bundle(target, _STARTER, **flags)
        assert retry["result"] == "already-restored" and retry["workspace_generation"] == 4
    else:
        error = RevisionConflict if change == "edit" else AssetCorruptionError
        with pytest.raises(error):
            transfer.restore_project_bundle(target, _STARTER, **flags)
    assert file_digest(target.catalog) == before


def test_export_never_publishes_when_open_object_changes_during_copy(tmp_path, monkeypatch):
    source = ProjectPaths(tmp_path / "sender", "sitl")
    initialized = initialize_station(source)
    with closing(ProjectCatalog(source.catalog, read_only=True)) as catalog:
        checksum = catalog.get_current(initialized["project_id"], "custom-show")["payload"]["data"]["source"]["sha256"]
    open_object = AssetStore.open

    def open_then_change(store, digest):
        stream = open_object(store, digest)
        if digest == checksum:
            path = store.root / "objects" / checksum[:2] / checksum
            path.chmod(0o600)
            with path.open("r+b") as corrupt:
                corrupt.write(b"!")
        return stream

    monkeypatch.setattr(AssetStore, "open", open_then_change)
    output = tmp_path / "changed.zip"
    with pytest.raises(ValueError, match="Object changed during export"):
        transfer.export_current_project(source, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".mds-bundle-*.tmp"))


@pytest.mark.parametrize("invalid", ["offline", "other-mode", "other-root", "incomplete", "mixed", "oversized", "duplicate"])
def test_cli_rejects_unbound_and_malformed_reviews(tmp_path, invalid):
    target = ProjectPaths(tmp_path / "receiver", "real")
    initialize_station(target)
    review = transfer.review_project_bundle(_STARTER, paths=None if invalid == "offline" else target)
    if invalid == "other-mode":
        review["mode"] = "sitl"
    if invalid == "other-root":
        review["data_root"] = str(tmp_path / "a different station")
    if invalid == "incomplete":
        review.pop("workspace_etag")
    text = json.dumps(review)
    if invalid == "oversized":
        text = " " * (64 * 1024) + text
    if invalid == "duplicate":
        text = text[:-1] + ', "mode": "real"}'
    review_file = tmp_path / "review.json"
    review_file.write_text(text, encoding="utf-8")
    before = file_digest(target.catalog)
    flags = ["--expect-snapshot-digest", review["source_snapshot_digest"]] if invalid == "mixed" else []
    denied = cli("project-restore", *station_flags(target), "--bundle", str(_STARTER),
                 "--review", str(review_file), *flags)
    assert denied.returncode == 1
    assert "review" in denied.stderr.lower()
    assert file_digest(target.catalog) == before


def test_cli_mode_free_verify_and_explicit_pins_contract(tmp_path):
    check = json_cli("project-verify", "--bundle", str(_STARTER))
    assert "workspace_etag" not in check and "data_root" not in check
    invalid = cli("project-verify", "--bundle", str(_STARTER), "--data-root", str(tmp_path))
    assert invalid.returncode == 2 and "requires --mode" in invalid.stderr
    incomplete = cli("project-restore", "--mode", "sitl", "--data-root", str(tmp_path),
                     "--bundle", str(_STARTER), "--expect-snapshot-digest", check["source_snapshot_digest"])
    assert incomplete.returncode == 1 and "both" in incomplete.stderr
