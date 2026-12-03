"""Standard show revisions and portable artifacts use the same project graph."""

import hashlib
import json
import shutil
import stat
import struct
import zipfile

import pytest
from PIL import Image

from src.project_data.assets import AssetCorruptionError, AssetStore
from src.project_data.bundles import BundleError, export_project, import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, content_digest
from src.project_data.custom_show_resources import (
    CUSTOM_SHOW_DOMAIN, CustomShowError, CustomShowTooLarge, inspect_custom_show_path, open_custom_show_artifact,
    read_current_custom_show_workspace, read_custom_show, save_custom_show,
)
from src.project_data.service import ProjectService
from src.project_data.show_resources import (
    SHOW_DOMAIN, ShowPackageError, ShowPackageTooLarge, open_show_artifact, read_current_show_workspace,
    read_show_package, save_show_package, stage_show_archive,
)
from src.project_data.workspace import choose_workspace, read_workspace


_RAW_HEADER = "Time [msec],x [m],y [m],z [m],Red,Green,Blue\n"
_PROCESSED_HEADER = "idx,t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode,ledr,ledg,ledb\n"
_CUSTOM_CSV = (
    b"t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n"
    b"4,11,-7,5,0,0,0,0,0,0,0,70\n"
    b"5,11,-7,1,3,4,12,0,0,0,0,70\n"
    b"6.5,14,-3,2,3,0,0,0,0,0,0,70\n"
)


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


def staged_custom_show(tmp_path, name):
    directory = tmp_path / name
    directory.mkdir()
    source = directory / "upload.csv"
    source.write_bytes(_CUSTOM_CSV)
    previews = {}
    for theme, color in (("light", "white"), ("dark", "navy")):
        preview = directory / f"{theme}.png"
        Image.new("RGB", (12, 12), color).save(preview)
        previews[theme] = preview
    return {"filename": f"{name}.csv", "csv_path": source, "previews": previews}


def save_custom(service, package, generation, expected_revision=None):
    return save_custom_show(service, "shows", **package, expected_revision=expected_revision,
                            expected_workspace_generation=generation, actor="operator")


def test_custom_and_standard_show_heads_restore_independently(services, tmp_path):
    source = services("source")
    generation = selected_project(source)
    standard = save(source, staged_package(tmp_path, "Standard", slots=(2,)), generation)
    earlier = save_custom(source, staged_custom_show(tmp_path, "Earlier custom"), generation)
    package = staged_custom_show(tmp_path, "Custom path")
    current = save_custom(source, package, generation, earlier["revision"])
    assert read_show_package(source, "shows") == standard
    assert read_custom_show(source, "shows", revision=1) == earlier
    assert current["payload"]["data"]["summary"] == {
        "row_count": 3, "duration_sec": 6.5, "max_altitude": 0.0, "path_count": 1, "elapsed_duration_sec": 2.5,
        "max_height_above_start_m": 4.0, "max_distance_from_start_m": 5.83, "max_speed_m_s": 13.0,
    }

    backup = tmp_path / "backup.zip"
    export_project(source, "shows", backup)
    preview = verify_project_bundle(backup, workspace_preview=True)
    assert preview["standard_show"] == {"filename": "Standard.zip", "slot_count": 1}
    assert preview["custom_show"] == {"filename": "Custom path.csv", "path_count": 1, "row_count": 3}
    target = services("target")
    receipt = import_project(target, backup, actor="restore", new_project_id="restored")
    assert {head["domain"] for head in receipt["heads"]} == {"fleet-plan", SHOW_DOMAIN, CUSTOM_SHOW_DOMAIN}
    assert read_current_custom_show_workspace(target) == (None, 0, None)
    restored = read_custom_show(target, "restored")
    assert restored["digest"] == current["digest"]
    assert read_show_package(target, "restored")["digest"] == standard["digest"]
    for kind, path in {"source": package["csv_path"], **package["previews"]}.items():
        with open_custom_show_artifact(target, restored, kind=kind) as stream:
            assert stream.read() == path.read_bytes()
    selection = choose_workspace(target, "restored", expected_tag=read_workspace(target.catalog)["etag"],
                                 actor="restore", candidate_etag=preview["candidate_etag"])
    assert read_current_custom_show_workspace(services("target")) == ("restored", selection["generation"], restored)


@pytest.mark.parametrize("failure", ["source", "dark", "png-checksum", "stale"])
def test_invalid_or_stale_custom_show_does_not_replace_current(services, tmp_path, failure):
    service = services("station")
    generation = selected_project(service)
    current = save_custom(service, staged_custom_show(tmp_path, "Original"), generation)
    replacement = staged_custom_show(tmp_path, "New path")
    if failure == "source":
        replacement["csv_path"].write_bytes(_CUSTOM_CSV.replace(b"4,11,-7,5", b"4,nan,-7,5"))
    if failure == "dark":
        replacement["previews"]["dark"].write_bytes(b"not a PNG")
    if failure == "png-checksum":
        path = replacement["previews"]["dark"]
        data = bytearray(path.read_bytes())
        chunk_type = data.index(b"IDAT")
        length = struct.unpack_from(">I", data, chunk_type - 4)[0]
        data[chunk_type + 4 + length] ^= 1
        path.write_bytes(data)
    expected_error = RevisionConflict if failure == "stale" else CustomShowError
    with pytest.raises(expected_error):
        save_custom(service, replacement, generation, None if failure == "stale" else current["revision"])
    assert read_custom_show(service, "shows") == current


def test_custom_source_row_limit_applies_before_building_preview(tmp_path, monkeypatch):
    monkeypatch.setattr("src.project_data.custom_show_schema.MAX_CUSTOM_SHOW_ROWS", 2)
    package = staged_custom_show(tmp_path, "Many rows")
    with pytest.raises(CustomShowTooLarge, match="up to 2 samples"):
        inspect_custom_show_path(package["csv_path"])


def test_custom_parser_keeps_preview_columns_and_accepts_extra_named_fields(tmp_path):
    package = staged_custom_show(tmp_path, "Optional CSV columns")
    header, *rows = _CUSTOM_CSV.splitlines()
    extra = [header + b",note", *(row + b',"export, sample"' for row in rows)]
    package["csv_path"].write_bytes(b"\n".join(extra) + b"\n")
    inspected = inspect_custom_show_path(package["csv_path"])
    assert inspected["points"][-1] == {"t": 6.5, "px": 14.0, "py": -3.0, "pz": 2.0}
    assert inspected["max_speed_m_s"] == 13.0


@pytest.mark.parametrize("failure, message", [
    ("duplicate", "duplicate protocol column"), ("missing", "Invalid custom CSV row"),
    ("overflow", "position relative to start is too large"),
])
def test_custom_parser_rejects_ambiguous_or_unrenderable_input(tmp_path, failure, message):
    source = tmp_path / "source.csv"
    header, *rows = _CUSTOM_CSV.splitlines()
    if failure == "duplicate":
        header += b",t"
    elif failure == "missing":
        rows[-1] = rows[-1].rsplit(b",", 1)[0]
    else:
        rows[0] = rows[0].replace(b"4,11", b"4,-1.5e308")
        rows[-1] = rows[-1].replace(b"6.5,14", b"6.5,1.5e308")
    source.write_bytes(b"\n".join([header, *rows]) + b"\n")
    with pytest.raises(CustomShowError, match=message):
        inspect_custom_show_path(source)


def test_custom_parser_bounds_multiline_csv_records(tmp_path):
    source = tmp_path / "source.csv"
    header, first, *_ = _CUSTOM_CSV.splitlines()
    note = b'"' + b'x' * 40_000 + b'\n' + b'y' * 40_000 + b'"'
    source.write_bytes(header + b",note\n" + first + b"," + note + b"\n")
    with pytest.raises(CustomShowTooLarge, match="CSV record exceeds"):
        inspect_custom_show_path(source)


def test_custom_parser_can_report_unrepresentable_speed_without_a_nonfinite_value(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(_CUSTOM_CSV.replace(b",3,4,12,", b",1.5e308,1.5e308,1.5e308,"))
    info = inspect_custom_show_path(source)
    assert info["max_speed_m_s"] is None
    assert info["max_distance_from_start_m"] == 5.83


def test_rehashed_wrong_custom_show_summary_is_rejected_by_preview_and_import(services, tmp_path):
    source = services("source")
    save_custom(source, staged_custom_show(tmp_path, "Original"), selected_project(source))
    backup = tmp_path / "backup.zip"
    export_project(source, "shows", backup)
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(backup) as archive, zipfile.ZipFile(forged, "w") as target:
        manifest = json.loads(archive.read("manifest.json"))
        row = next(record for record in manifest["resources"] if record["domain"] == CUSTOM_SHOW_DOMAIN)
        row["payload"]["data"]["summary"]["elapsed_duration_sec"] = 1.5
        row["digest"] = content_digest(row["payload"], tuple(row["assets"]))
        target.writestr("manifest.json", json.dumps(manifest))
        for item in manifest["assets"]:
            name = f"objects/{item['sha256']}"
            target.writestr(name, archive.read(name))
    with pytest.raises(BundleError, match="Custom Show artifacts"):
        verify_project_bundle(forged, workspace_preview=True)
    target_service = services("target")
    with pytest.raises(BundleError, match="Custom Show artifacts"):
        import_project(target_service, forged, actor="restore", new_project_id="forged")
    with pytest.raises(LookupError):
        read_custom_show(target_service, "forged")


def _station_action(service, legacy, review, action="install"):
    from src.project_data.custom_show_installation import apply_installation

    keys = ("project_id", "workspace_generation", "show_revision", "station_revision")
    return apply_installation(service, legacy, action=action, actor="operator", **{key: review[key] for key in keys})


@pytest.mark.parametrize("old_csv", [True, False])
def test_installation_preserves_exact_legacy_or_empty_package_across_restart(services, tmp_path, old_csv):
    from src.project_data.custom_show_installation import installed_custom_show_dir, review_installation

    service = services("station")
    generation = selected_project(service)
    package = staged_custom_show(tmp_path, "Named project")
    save_custom(service, package, generation)
    legacy = tmp_path / "shapes"
    legacy.mkdir()
    original = {}
    if old_csv:
        original = {"active.csv": _CUSTOM_CSV.replace(b"6.5,14", b"6.0,14"),
                    "trajectory_plot.png": package["previews"]["light"].read_bytes()}
    for name, contents in original.items():
        (legacy / name).write_bytes(contents)
    review = review_installation(service, legacy)
    assert review["project"]["duration_sec"] == 2.5
    assert (review["station"]["duration_sec"] if old_csv else review["station"]) == (2 if old_csv else None)
    assert not review["can_rollback"] and installed_custom_show_dir(service, legacy) == legacy
    installed = _station_action(service, legacy, review)
    assert installed["station"] == review["project"] and installed["previous"] == review["station"]
    assert installed["can_rollback"] and installed["matches"]
    expected = {"active.csv": _CUSTOM_CSV, "trajectory_plot.png": package["previews"]["light"].read_bytes(),
                "trajectory_plot_dark.png": package["previews"]["dark"].read_bytes()}
    pinned = installed_custom_show_dir(service, legacy)
    assert pinned.is_relative_to(service.assets.root)
    assert {p.name: p.read_bytes() for p in pinned.iterdir()} == expected
    assert {p.name: p.read_bytes() for p in legacy.iterdir()} == original
    assert _station_action(service, legacy, installed) == installed
    with pytest.raises(RevisionConflict):
        _station_action(service, legacy, review, action="rollback")

    (legacy / "active.csv").write_bytes(b"external update")
    reopened = services("station")
    assert installed_custom_show_dir(reopened, legacy) == pinned
    restored = _station_action(reopened, legacy, installed, action="rollback")
    assert restored["station"] == review["station"] and not restored["can_rollback"]
    restored_path = installed_custom_show_dir(reopened, legacy)
    assert restored_path != legacy
    assert {p.name: p.read_bytes() for p in restored_path.iterdir()} == original
    assert {p.name: p.read_bytes() for p in pinned.iterdir()} == expected


def test_stopped_station_relocation_and_portable_project_restore(services, tmp_path):
    from src.project_data.custom_show_installation import installed_custom_show_dir, review_installation

    source = services("source")
    generation = selected_project(source)
    design = staged_custom_show(tmp_path, "Named project")
    save_custom(source, design, generation)
    legacy = tmp_path / "source-shapes"
    legacy.mkdir()
    original_csv = _CUSTOM_CSV.replace(b"6.5,14", b"6.0,14")
    (legacy / "active.csv").write_bytes(original_csv)
    installed = _station_action(source, legacy, review_installation(source, legacy))
    bundle = tmp_path / "project.zip"
    export_project(source, "shows", bundle)
    source.catalog.close()

    shutil.copytree(tmp_path / "source", tmp_path / "recovered")
    recovered = services("recovered")
    empty_legacy = tmp_path / "destination-shapes"
    fresh = review_installation(recovered, empty_legacy)
    assert fresh["station_revision"] != installed["station_revision"]
    assert {**fresh, "station_revision": installed["station_revision"]} == installed
    current = installed_custom_show_dir(recovered, empty_legacy)
    assert current.is_relative_to(recovered.assets.root)
    assert {entry.name: entry.read_bytes() for entry in current.iterdir()} == {
        "active.csv": _CUSTOM_CSV, "trajectory_plot.png": design["previews"]["light"].read_bytes(),
        "trajectory_plot_dark.png": design["previews"]["dark"].read_bytes(),
    }
    with pytest.raises(RevisionConflict):
        _station_action(recovered, empty_legacy, installed, action="rollback")
    reverted = _station_action(recovered, empty_legacy, fresh, action="rollback")
    assert reverted["station"] == installed["previous"] and not reverted["can_rollback"]
    previous = installed_custom_show_dir(recovered, empty_legacy)
    assert {entry.name: entry.read_bytes() for entry in previous.iterdir()} == {"active.csv": original_csv}

    clean = services("portable-only")
    prior = review_installation(clean, empty_legacy)
    preview = verify_project_bundle(bundle, workspace_preview=True)
    import_project(clean, bundle, actor="restore", new_project_id="restored")
    choose_workspace(clean, "restored", expected_tag=read_workspace(clean.catalog)["etag"],
                     candidate_etag=preview["candidate_etag"], actor="restore")
    portable = review_installation(clean, empty_legacy)
    assert portable["project"] == installed["project"] and portable["project_id"] == "restored"
    assert portable["station"] is None and not portable["can_rollback"]
    assert portable["station_revision"] == prior["station_revision"]
    assert installed_custom_show_dir(clean, empty_legacy) == empty_legacy


def test_installation_guards_legacy_sidecars_and_project_head(services, tmp_path, monkeypatch):
    from src.project_data import custom_show_installation as store

    service = services("station")
    generation = selected_project(service)
    package = staged_custom_show(tmp_path, "Named project")
    save_custom(service, package, generation)
    legacy = tmp_path / "shapes"
    legacy.mkdir()
    (legacy / "active.csv").write_bytes(_CUSTOM_CSV)
    review = store.review_installation(service, legacy)
    for changed_pin in ({"project_id": "another"}, {"workspace_generation": generation + 1}):
        with pytest.raises(RevisionConflict):
            _station_action(service, legacy, {**review, **changed_pin})
    (legacy / "trajectory_plot.png").write_bytes(package["previews"]["light"].read_bytes())
    with pytest.raises(RevisionConflict):
        _station_action(service, legacy, review)
    review = store.review_installation(service, legacy)
    newer = staged_custom_show(tmp_path, "Changed preview")
    save_custom(service, newer, generation, expected_revision=1)
    with pytest.raises(RevisionConflict):
        _station_action(service, legacy, review)
    review = store.review_installation(service, legacy)
    publish = store._publish

    def external_writer(*args):
        publish(*args)
        (legacy / "active.csv").write_bytes(_CUSTOM_CSV.replace(b"6.5,14", b"7.5,14"))

    monkeypatch.setattr(store, "_publish", external_writer)
    with pytest.raises(RevisionConflict):
        _station_action(service, legacy, review)
    assert store.installed_custom_show_dir(service, legacy) == legacy
    assert not list(service.assets.root.rglob(".stage-*"))


def test_installation_binds_preview_changes_and_rejects_damaged_selected_bytes(services, tmp_path):
    from src.project_data.custom_show_installation import installed_custom_show_dir, review_installation

    service = services("station")
    generation = selected_project(service)
    package = staged_custom_show(tmp_path, "Initial")
    save_custom(service, package, generation)
    legacy = tmp_path / "empty-shapes"
    first = _station_action(service, legacy, review_installation(service, legacy))
    original = installed_custom_show_dir(service, legacy)
    changed = staged_custom_show(tmp_path, "New colors")
    Image.new("RGB", (10, 10), "purple").save(changed["previews"]["dark"])
    save_custom(service, changed, generation, expected_revision=1)
    difference = review_installation(service, legacy)
    assert not difference["matches"] and difference["station"]["sha256"] == difference["project"]["sha256"]
    installed = _station_action(service, legacy, difference)
    assert installed["previous"] == first["station"]
    path = installed_custom_show_dir(service, legacy)
    assert path != original
    dark = path / "trajectory_plot_dark.png"
    dark.chmod(0o600)
    dark.write_bytes(changed["previews"]["light"].read_bytes())
    dark.chmod(0o400)
    with pytest.raises(CustomShowError, match="differs"):
        installed_custom_show_dir(service, legacy)
    dark.unlink()
    dark.symlink_to(changed["previews"]["dark"])
    with pytest.raises(CustomShowError, match="regular"):
        installed_custom_show_dir(service, legacy)


def test_installation_mode_scoped_review_and_competing_writers(services, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from src.project_data.custom_show_installation import review_installation

    legacy = tmp_path / "empty"
    package = staged_custom_show(tmp_path, "Named project")
    sitl, real = services("sitl"), services("real")
    for service in (sitl, real):
        save_custom(service, package, selected_project(service))
    review = review_installation(sitl, legacy)
    with pytest.raises(RevisionConflict):
        _station_action(real, legacy, review)
    barrier = Barrier(2)
    other_connection = services("sitl")

    def install(connection):
        barrier.wait()
        try:
            return _station_action(connection, legacy, review)["station_revision"]
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(install, (sitl, other_connection)))
    assert results.count(None) == 1
    assert review_installation(sitl, legacy)["station_revision"] in results
    assert review_installation(real, legacy)["station"] is None


def test_installation_io_failure_and_removed_catalog_row_do_not_select_legacy(services, tmp_path, monkeypatch):
    from src.project_data import custom_show_installation as store

    service = services("station")
    generation = selected_project(service)
    save_custom(service, staged_custom_show(tmp_path, "Named project"), generation)
    legacy = tmp_path / "empty"
    review = store.review_installation(service, legacy)
    sync = store._sync

    def reject_stage(directory):
        if ".stage-" in str(directory):
            raise OSError("test stage sync failure")
        sync(directory)

    monkeypatch.setattr(store, "_sync", reject_stage)
    with pytest.raises(OSError, match="stage sync"):
        _station_action(service, legacy, review)
    assert store.review_installation(service, legacy) == review
    assert not list(service.assets.root.rglob(".stage-*"))
    with service.catalog._transaction():
        service.catalog._db.execute("DELETE FROM station_custom_show")
    with pytest.raises(CustomShowError, match="selection is missing"):
        store.installed_custom_show_dir(service, legacy)
