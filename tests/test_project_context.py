from concurrent.futures import ThreadPoolExecutor

import pytest

from project_context import ProjectServiceProvider


def _provider(tmp_path, mode="real"):
    return ProjectServiceProvider(code_root=tmp_path / "source", mode=mode,
                                  environ={"MDS_DATA_ROOT": str(tmp_path / "data")})


def test_construct_and_missing_read_do_not_create_storage(tmp_path):
    provider = _provider(tmp_path)
    assert provider.get() is None
    assert not (tmp_path / "data").exists()
    provider.close()


@pytest.mark.parametrize("create", [False, True])
def test_truncated_existing_catalog_is_preserved_for_recovery(tmp_path, create):
    provider = _provider(tmp_path)
    path = provider.paths.catalog
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(ValueError, match="Recover"):
        provider.get(create=create)
    assert path.read_bytes() == b""


def test_single_store_owner_under_concurrent_initialization(tmp_path):
    provider = _provider(tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=5) as executor:
            services = list(executor.map(lambda _: provider.get(create=True), range(5)))
        assert all(service is services[0] for service in services)
        assert provider.get() is services[0]
        assert provider.paths.catalog.is_file()
        assert services[0].catalog.list_projects() == []
    finally:
        provider.close()


def test_modes_do_not_share_review_data(tmp_path):
    real, sitl = _provider(tmp_path), _provider(tmp_path, "sitl")
    try:
        real.get(create=True).catalog.create_project("Review", project_id="review")
        assert sitl.get() is None
        assert sitl.get(create=True).catalog.list_projects() == []
        assert len(real.get().catalog.list_projects()) == 1
    finally:
        real.close()
        sitl.close()


def test_environment_changes_cannot_retarget_existing_provider(tmp_path):
    env = {"MDS_DATA_ROOT": str(tmp_path / "first")}
    provider = ProjectServiceProvider(code_root=tmp_path / "source", mode="real", environ=env)
    env["MDS_DATA_ROOT"] = str(tmp_path / "second")
    try:
        provider.get(create=True)
        assert provider.paths.root == tmp_path / "first"
        assert not (tmp_path / "second").exists()
    finally:
        provider.close()


def test_default_home_is_fixed_before_first_library_read(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "first-home")
    provider = ProjectServiceProvider(code_root=tmp_path / "source", mode="real", environ={})
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "second-home")
    assert provider.paths.root == tmp_path / "first-home" / ".local" / "share" / "mds"
    assert provider.get() is None
    assert not (tmp_path / "first-home").exists()
    assert not (tmp_path / "second-home").exists()


def test_root_alias_retarget_cannot_move_library_before_first_read(tmp_path):
    first, second, alias = (tmp_path / name for name in ("first", "second", "alias"))
    first.mkdir()
    second.mkdir()
    alias.symlink_to(first, target_is_directory=True)
    provider = ProjectServiceProvider(code_root=tmp_path / "source", mode="real",
                                      environ={"MDS_DATA_ROOT": str(alias)})
    alias.unlink()
    alias.symlink_to(second, target_is_directory=True)
    try:
        provider.get(create=True)
        assert provider.paths.root == first
        assert (first / "real" / "projects" / "catalog.sqlite3").is_file()
        assert list(second.iterdir()) == []
    finally:
        provider.close()


def test_invalid_path_cannot_be_repaired_by_retargeting_live_provider(tmp_path):
    source, data, alias = (tmp_path / name for name in ("source", "data", "alias"))
    source.mkdir()
    data.mkdir()
    alias.symlink_to(source, target_is_directory=True)
    environment = {"MDS_DATA_ROOT": str(alias)}
    provider = ProjectServiceProvider(code_root=source, mode="real", environ=environment)
    alias.unlink()
    alias.symlink_to(data, target_is_directory=True)
    with pytest.raises(ValueError, match="repair host configuration and restart"):
        provider.get(create=True)
    assert list(data.iterdir()) == []
    replacement = ProjectServiceProvider(code_root=source, mode="real", environ=environment)
    try:
        assert replacement.get(create=True) is not None
        assert replacement.paths.root == data
    finally:
        replacement.close()


def test_failure_does_not_leave_a_cached_partial_service(tmp_path, monkeypatch):
    provider = _provider(tmp_path)
    from project_context import AssetStore
    with monkeypatch.context() as patch:
        patch.setattr("project_context.AssetStore", lambda _: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError):
            provider.get(create=True)
    try:
        assert isinstance(provider.get(create=True).assets, AssetStore)
    finally:
        provider.close()


def test_close_releases_and_reopen_preserves_data(tmp_path):
    provider = _provider(tmp_path)
    service = provider.get(create=True)
    service.catalog.create_project("Review", project_id="review")
    provider.close()
    provider.close()
    try:
        reopened = provider.get()
        assert reopened is not service
        assert reopened.catalog.list_projects()[0]["project_id"] == "review"
    finally:
        provider.close()


def test_invalid_path_is_lazy_and_never_creates_a_store_in_source(tmp_path):
    provider = ProjectServiceProvider(code_root=tmp_path / "source", mode="real",
                                       environ={"MDS_DATA_ROOT": str(tmp_path / "source" / "data")})
    with pytest.raises(ValueError):
        provider.get()
    assert not (tmp_path / "source").exists()
