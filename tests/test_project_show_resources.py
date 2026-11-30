"""Standard show revisions and portable artifacts use the same project graph."""

import hashlib
import json
import stat
import zipfile

import pytest
from PIL import Image

from src.project_data.assets import AssetCorruptionError, AssetStore
from src.project_data.bundles import BundleError, export_project, import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, content_digest
from src.project_data.service import ProjectService
from src.project_data.show_resources import (
    SHOW_DOMAIN, ShowPackageError, ShowPackageTooLarge, open_show_artifact, read_current_show_workspace,
    read_show_package, save_show_package, stage_show_archive,
)
from src.project_data.workspace import choose_workspace, read_workspace


_RAW_HEADER = "Time [msec],x [m],y [m],z [m],Red,Green,Blue\n"
_PROCESSED_HEADER = "idx,t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode,ledr,ledg,ledb\n"


@pytest.fixture
def services(tmp_path):
    opened = []

    def create(name):
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        catalog = ProjectCatalog(root / "projects.sqlite3")
        opened.append(catalog)
        return ProjectService(catalog, AssetStore(root / "assets"))

    yield create
    for catalog in opened:
        catalog.close()


def select(service, project_id):
    return choose_workspace(service, project_id, expected_tag=read_workspace(service.catalog)["etag"],
                            actor="operator", candidate_etag=None)["generation"]


def selected_project(service):
    service.catalog.create_project("Show project", project_id="shows")
    service.save_configuration("shows", [{"hw_id": 7, "pos_id": 2, "ip": "192.0.2.7", "mavlink_port": 14551}],
                               [], None, expected_revision=None, actor="operator")
    return select(service, "shows")


def staged_package(tmp_path, name, slots=(2, 10)):
    root = tmp_path / name
    root.mkdir()
    source, raw, processed, plots = (root / file for file in ("original.zip", "raw", "processed", "plots"))
    for directory in (raw, processed, plots):
        directory.mkdir()
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for slot in slots:
            trajectory = _RAW_HEADER + f"0,{slot},0,0,1,2,3\n1000,{slot},0,8,1,2,3\n"
            archive.writestr(f"Blender Export/Drone {slot}.csv", trajectory)
    assert stage_show_archive(source, raw, sample_interval=0.05) == len(slots)
    for slot in slots:
        (processed / f"Drone {slot}.csv").write_text(
            _PROCESSED_HEADER + f"0,0,{slot},0,0,0,0,0,0,0,0,0,70,1,2,3\n"
            + f"1,1,{slot},0,-8,0,0,0,0,0,0,0,70,1,2,3\n"
        )
    individual_plots = [f"drone_{slot}_path.jpg" for slot in slots]
    for file in ("combined_drone_paths.jpg", "combined_drone_paths_dark.jpg", *individual_plots):
        Image.new("RGB", (12, 12), "navy").save(plots / file)
    metrics = root / "metrics.json"
    metrics.write_text(json.dumps({"basic_metrics": {"drone_count": len(slots)}}))
    return {"filename": f"{name}.zip", "archive_path": source, "raw_dir": raw,
            "processed_dir": processed, "plots_dir": plots, "metrics_path": metrics}


def save(service, package, generation, expected_revision=None):
    return save_show_package(service, "shows", **package, expected_revision=expected_revision,
                             expected_workspace_generation=generation, actor="operator")


def test_project_show_restores_current_head_and_exact_original_without_selection(services, tmp_path):
    source = services("source")
    generation = selected_project(source)
    earlier = save(source, staged_package(tmp_path, "Earlier", slots=(2,)), generation)
    package = staged_package(tmp_path, "Final")
    current = save(source, package, generation, earlier["revision"])
    assert earlier == read_show_package(source, "shows", revision=1)
    assert current["revision"] == 2
    assert len(current["assets"]) == 7  # Light and dark can share the exact same object.

    backup = tmp_path / "backup.zip"
    export_project(source, "shows", backup)
    preview = verify_project_bundle(backup, workspace_preview=True)
    assert preview["standard_show"] == {"filename": "Final.zip", "slot_count": 2}
    target = services("target")
    receipt = import_project(target, backup, actor="restore", new_project_id="restored")
    assert {head["domain"] for head in receipt["heads"]} == {"fleet-plan", SHOW_DOMAIN}
    assert read_current_show_workspace(target) == (None, 0, None, [])
    restored = read_show_package(target, "restored")
    assert restored["digest"] == current["digest"]
    assert restored["payload"] == current["payload"]
    assert read_show_package(target, "restored", revision=1) is None
    with open_show_artifact(target, restored, kind="source") as stream:
        assert stream.read() == package["archive_path"].read_bytes()
    with open_show_artifact(target, restored, kind="processed", name="Drone 10.csv") as stream:
        assert stream.read() == (package["processed_dir"] / "Drone 10.csv").read_bytes()
    selection = choose_workspace(target, "restored", expected_tag=read_workspace(target.catalog)["etag"],
                                 actor="restore", candidate_etag=preview["candidate_etag"])
    project_id, reopened_generation, reopened, fleet = read_current_show_workspace(services("target"))
    assert (project_id, reopened_generation, reopened) == ("restored", selection["generation"], restored)
    assert [row["hw_id"] for row in fleet] == [7]


def test_corrupt_artifact_stays_unavailable_to_download_and_export(services, tmp_path):
    service = services("station")
    package = staged_package(tmp_path, "Imported", slots=(2,))
    record = save(service, package, selected_project(service))
    checksum = record["payload"]["data"]["source"]["sha256"]
    source = service.assets.root / "objects" / checksum[:2] / checksum
    source.chmod(0o600)
    content = source.read_bytes()
    source.write_bytes(content[:-1] + bytes([content[-1] ^ 0x80]))
    assert read_show_package(service, "shows") == record
    with pytest.raises(AssetCorruptionError):
        open_show_artifact(service, record, kind="source")
    with pytest.raises(AssetCorruptionError):
        export_project(service, "shows", tmp_path / "broken.zip")
    assert not (tmp_path / "broken.zip").exists()


def test_processed_duration_allows_the_legacy_stock_end_sample_gap(services, tmp_path):
    service = services("station")
    package = staged_package(tmp_path, "Older show", slots=(2,))
    processed = package["processed_dir"] / "Drone 2.csv"
    processed.write_text(processed.read_text().replace("1,1,2", "1,0.9499999999999999,2"))
    saved = save(service, package, selected_project(service))
    assert saved["payload"]["data"]["summary"]["duration_ms"] == 1000.0


@pytest.mark.parametrize("invalid", ["processed", "raw", "plot", "metrics"])
def test_bad_artifact_does_not_advance_show_head(services, tmp_path, invalid):
    service = services("station")
    generation = selected_project(service)
    first = save(service, staged_package(tmp_path, "Existing", slots=(2,)), generation)
    package = staged_package(tmp_path, "Replacement", slots=(2,))
    if invalid == "processed":
        path = package["processed_dir"] / "Drone 2.csv"
        path.write_text(path.read_text().replace("1,1,2", "1,9,2"))
    elif invalid == "raw":
        path = package["raw_dir"] / "Drone 2.csv"
        path.write_text(path.read_text().replace(",8,", ",9,"))
    elif invalid == "plot":
        (package["plots_dir"] / "combined_drone_paths.jpg").write_text("invalid image")
    else:
        package["metrics_path"].write_text('{"basic_metrics":{"drone_count":9}}')
    with pytest.raises(ShowPackageError):
        save(service, package, generation, first["revision"])
    assert read_show_package(service, "shows") == first
    assert [row["revision"] for row in service.catalog.list_revisions("shows", SHOW_DOMAIN)] == [1]


@pytest.mark.parametrize("member", ["../Drone 2.csv", "folder/Drone 02.csv", "folder/Drone 2.csv", "link"])
def test_staging_rejects_ambiguous_or_unsafe_members(tmp_path, member):
    source, raw = tmp_path / "source.zip", tmp_path / "raw"
    raw.mkdir()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Drone 2.csv", _RAW_HEADER + "0,2,0,0,1,2,3\n1000,2,0,8,1,2,3\n")
        info = zipfile.ZipInfo(member)
        if member == "link":
            info.external_attr = stat.S_IFLNK << 16
        archive.writestr(info, "invalid")
    with pytest.raises(ShowPackageError):
        stage_show_archive(source, raw)
    assert not list(raw.iterdir())


def test_duration_preflight_bounds_interpolation(tmp_path):
    source, raw = tmp_path / "source.zip", tmp_path / "raw"
    raw.mkdir()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Drone 2.csv", _RAW_HEADER + "0,2,0,0,1,2,3\n1000000000000,2,0,8,1,2,3\n")
    with pytest.raises(ShowPackageTooLarge, match="duration"):
        stage_show_archive(source, raw, sample_interval=0.05)


def test_project_switch_during_verification_does_not_commit(services, tmp_path, monkeypatch):
    service = services("station")
    generation = selected_project(service)
    service.import_snapshot("Another setup", [{"domain": "fleet-plan", "assets": [],
                            "payload": {"schema_version": 1, "data": {"fleet": [], "swarm": [], "origin": None}}}],
                            actor="operator", new_project_id="another")
    original_verify = service._verify_resource_assets

    def verify_then_switch(*args):
        original_verify(*args)
        select(service, "another")

    monkeypatch.setattr(service, "_verify_resource_assets", verify_then_switch)
    with pytest.raises(RevisionConflict, match="Station project changed"):
        save(service, staged_package(tmp_path, "Racing"), generation)
    assert read_show_package(service, "shows") is None
    assert read_show_package(service, "another") is None


def test_bundle_with_rehashed_wrong_artifact_is_rejected_by_preview_and_import(services, tmp_path):
    service = services("source")
    save(service, staged_package(tmp_path, "Original", slots=(2,)), selected_project(service))
    backup = tmp_path / "backup.zip"
    export_project(service, "shows", backup)
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(backup) as source, zipfile.ZipFile(forged, "w") as target:
        manifest = json.loads(source.read("manifest.json"))
        resource = next(row for row in manifest["resources"] if row["domain"] == SHOW_DOMAIN)
        artifact = resource["payload"]["data"]["processed"][0]
        original = artifact["sha256"]
        invalid = b"not a trajectory"
        checksum = hashlib.sha256(invalid).hexdigest()
        artifact.update(sha256=checksum, size_bytes=len(invalid))
        resource["assets"] = sorted(set(resource["assets"]) - {original} | {checksum})
        resource["digest"] = content_digest(resource["payload"], tuple(resource["assets"]))
        next(item for item in manifest["assets"] if item["sha256"] == original).update(
            sha256=checksum, size_bytes=len(invalid))
        target.writestr("manifest.json", json.dumps(manifest))
        for item in manifest["assets"]:
            path = f"objects/{item['sha256']}"
            target.writestr(path, invalid if item["sha256"] == checksum else source.read(path))
    with pytest.raises(BundleError, match="SkyBrush show artifacts"):
        verify_project_bundle(forged, workspace_preview=True)
    target_service = services("target")
    with pytest.raises(BundleError, match="SkyBrush show artifacts"):
        import_project(target_service, forged, actor="operator", new_project_id="invalid")
    with pytest.raises(LookupError):
        read_show_package(target_service, "invalid")
