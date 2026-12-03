"""Offline installed-generation retention must preserve selected and unknown data."""

from contextlib import closing
import os
import shutil

import pytest
from PIL import Image

from project_context import ProjectServiceProvider
from src.project_data import custom_show_installation as custom, show_installation as skybrush
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.station_files import station_storage_lease
from tests.test_project_show_resources import (
    _CUSTOM_CSV, _legacy_swarm, _skybrush_action, _station_action, save, save_custom, selected_project,
    staged_custom_show, staged_package,
)
from tools.mds_station_data import review_show_storage


@pytest.fixture(params=["custom", "skybrush"])
def station(tmp_path, request):
    kind = request.param
    paths = ProjectPaths(tmp_path / "data", "real")
    paths.initialize()
    legacy = tmp_path / "legacy"
    if kind == "custom":
        legacy.mkdir()
        (legacy / "active.csv").write_bytes(_CUSTOM_CSV)
    else:
        _legacy_swarm(legacy, staged_package(tmp_path, "old"))
    module, stage, save_package, action = (
        (custom, staged_custom_show, save_custom, _station_action) if kind == "custom"
        else (skybrush, staged_package, save, _skybrush_action)
    )
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        generation = selected_project(service)
        for i in range(3):
            package = stage(tmp_path, f"revision-{i}")
            if kind == "custom":
                Image.new("RGB", (12, 12), ("blue", "purple", "orange")[i]).save(package["previews"]["light"])
            save_package(service, package, generation, expected_revision=i or None)
            action(service, legacy, module.review_installation(service, legacy))

    return paths, kind, module, legacy, action


def generation_paths(paths, kind, review):
    folder = "station-custom-show" if kind == "custom" else "station-skybrush-show"
    return {row["status"]: paths.assets / folder / row["digest"]
            for row in sorted(review["generations"], key=lambda row: row["bytes"])
            if row["format"] == kind}


def reclaim(paths, review):
    return review_show_storage(paths, reclaim=review["review_token"], services_stopped=True)


def test_cleanup_preserves_current_previous_and_other_mode(station):
    paths, kind, *_ = station
    review = review_show_storage(paths)
    retained = generation_paths(paths, kind, review)
    assert {"current", "previous", "reclaimable"} <= retained.keys()
    other_mode = ProjectPaths(paths.root, "sitl")
    shutil.copytree(paths.mode_root, other_mode.mode_root)
    other_review = review_show_storage(other_mode)
    other_orphan = generation_paths(other_mode, kind, other_review)["reclaimable"]
    with pytest.raises(RevisionConflict):
        reclaim(other_mode, review)
    before = paths.catalog.read_bytes()
    with pytest.raises(ValueError, match="services-stopped"):
        review_show_storage(paths, reclaim=review["review_token"])
    reclaimed = reclaim(paths, review)
    assert reclaimed["removed_bytes"] == review["reclaimable_bytes"] > 0
    assert retained["current"].is_dir() and retained["previous"].is_dir()
    assert not retained["reclaimable"].exists()
    assert other_orphan.is_dir()
    assert not review_show_storage(paths)["reclaimable_bytes"]
    assert all(not (retained["current"].parent / row["digest"]).exists()
               for row in review["generations"] if row["status"] == "reclaimable")
    assert paths.catalog.read_bytes() == before


@pytest.mark.parametrize("change", ["selection", "same-size"])
def test_review_invalidated_by_selection_or_candidate_change(station, change):
    paths, kind, module, legacy, action = station
    review = review_show_storage(paths)
    orphan = generation_paths(paths, kind, review)["reclaimable"]
    if change == "selection":
        with closing(ProjectCatalog(paths.catalog)) as catalog:
            service = ProjectService(catalog, AssetStore(paths.assets))
            action(service, legacy, module.review_installation(service, legacy), "rollback")
    else:
        file = next(path for path in orphan.rglob("*") if path.is_file())
        original = file.read_bytes()
        file.chmod(0o600)
        file.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        file.chmod(0o400)
    with pytest.raises(RevisionConflict):
        reclaim(paths, review)
    assert orphan.is_dir()


@pytest.mark.parametrize("which", ["current", "previous"])
def test_corrupt_retained_package_blocks_reclamation(station, which):
    paths, kind, *_ = station
    review = review_show_storage(paths)
    generations = generation_paths(paths, kind, review)
    file = next(path for path in generations[which].rglob("*") if path.is_file())
    file.chmod(0o600)
    file.write_bytes(b"corrupt")
    file.chmod(0o400)
    with pytest.raises(ValueError):
        reclaim(paths, review)
    assert generations["reclaimable"].is_dir()


def test_unknown_linked_and_unrecognized_generations_are_preserved(station, tmp_path):
    paths, kind, *_ = station
    review = review_show_storage(paths)
    generation = generation_paths(paths, kind, review)["current"]
    root = generation.parent
    unknown = root / ("a" * 64)
    unknown.mkdir(mode=0o700)
    (unknown / "unrecognized").write_bytes(b"private data")
    target = tmp_path / "external"
    target.mkdir()
    external = target / "active.csv"
    external.write_bytes(b"private data")
    alias = root / ("b" * 64)
    alias.symlink_to(target, target_is_directory=True)
    orphan = generation_paths(paths, kind, review)["reclaimable"]
    hardlink = root / ("c" * 64)
    shutil.copytree(orphan, hardlink)
    linked_file = next(path for path in hardlink.rglob("*") if path.is_file())
    linked_file.unlink()
    os.link(external, linked_file)
    external.chmod(0o400)
    stage = root / ".stage-abandoned"
    stage.mkdir()
    lookalike = root / ("d" * 64)
    shutil.copytree(orphan, lookalike)
    reviewed = review_show_storage(paths)
    assert {unknown.name, alias.name, hardlink.name, stage.name, lookalike.name} <= {
        row["name"] for row in reviewed["skipped"]
    }
    reclaim(paths, reviewed)
    assert (unknown / "unrecognized").read_bytes() == external.read_bytes()
    assert alias.is_symlink() and linked_file.samefile(external)
    assert stage.is_dir() and lookalike.is_dir()
    assert not orphan.exists()


def test_empty_legacy_backup_is_retained(tmp_path):
    paths = ProjectPaths(tmp_path / "data", "real")
    paths.initialize()
    legacy = tmp_path / "empty"
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        generation = selected_project(service)
        save_custom(service, staged_custom_show(tmp_path, "first"), generation)
        _station_action(service, legacy, custom.review_installation(service, legacy))
    review = review_show_storage(paths)
    backup = generation_paths(paths, "custom", review)["previous"]
    assert backup.is_dir() and not list(backup.iterdir())
    reclaim(paths, review)
    assert backup.is_dir()


def test_active_provider_and_maintenance_exclude_each_other(tmp_path):
    provider = ProjectServiceProvider(code_root=tmp_path / "source", mode="real",
                                      environ={"MDS_DATA_ROOT": str(tmp_path / "data")})
    try:
        provider.get(create=True)
        with pytest.raises(ValueError, match="busy"):
            review_show_storage(provider.paths)
        provider.close()
        with station_storage_lease(provider.paths.mode_root, maintenance=True):
            with pytest.raises(ValueError, match="busy"):
                provider.get()
        assert provider.get() is not None
    finally:
        provider.close()


def test_interrupted_reclamation_preserves_selections_and_allows_reinstall(station, monkeypatch):
    from src.project_data import show_storage as storage
    from tests.test_project_show_resources import _file_bytes

    paths, kind, module, legacy, action = station
    review = review_show_storage(paths)
    generations = generation_paths(paths, kind, review)
    old = generations["reclaimable"]
    old_bytes = _file_bytes(old)
    selected = {status: _file_bytes(generations[status]) for status in ("current", "previous")}
    retired = []
    publish = storage.publish_directory

    def interrupt(source, target):
        publish(source, target)
        next(path for path in target.rglob("*") if path.is_file()).unlink()
        retired.append(target)
        raise OSError("interrupted cleanup")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "publish_directory", interrupt)
        with pytest.raises(OSError, match="interrupted cleanup"):
            reclaim(paths, review)
    quarantine, = retired
    assert quarantine.is_dir()
    assert not quarantine.with_name(quarantine.name.removeprefix(".reclaim-")).exists()
    fresh = review_show_storage(paths)
    assert fresh["reclaimable_bytes"] > 0
    assert quarantine.name in {row["name"] for row in fresh["skipped"]}
    assert reclaim(paths, fresh)["removed_bytes"] == fresh["reclaimable_bytes"]
    assert quarantine.is_dir()
    for status, contents in selected.items():
        assert _file_bytes(generations[status]) == contents

    # Restore the historical saved package through the ordinary install action.
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        domain = "custom-show" if kind == "custom" else "skybrush-show"
        record = catalog.get_revision("shows", domain, 1)
        current = module.review_installation(service, legacy)
        service.save_resource("shows", domain, record["payload"]["data"],
                              schema_version=record["payload"]["schema_version"],
                              expected_revision=current["show_revision"], actor="test",
                              asset_digests=tuple(record["assets"]),
                              expected_workspace_generation=current["workspace_generation"])
        action(service, legacy, module.review_installation(service, legacy))
    assert _file_bytes(old) == old_bytes
    assert quarantine.is_dir()
    assert generation_paths(paths, kind, review_show_storage(paths))["current"] == old


def test_aliased_other_mode_refuses_maintenance(station):
    paths, kind, *_ = station
    review = review_show_storage(paths)
    orphan = generation_paths(paths, kind, review)["reclaimable"]
    other_mode = ProjectPaths(paths.root, "sitl")
    other_mode.mode_root.mkdir()
    other_mode.assets.symlink_to(paths.assets, target_is_directory=True)
    with pytest.raises(ValueError):
        review_show_storage(paths)
    with pytest.raises(ValueError):
        reclaim(paths, review)
    assert orphan.is_dir()
