from pathlib import Path

import pytest

from src.project_data.paths import ProjectPaths
from src.project_data.contracts import canonical_bytes


def test_external_paths_are_explicit_and_mode_isolated(tmp_path):
    env = {"MDS_DATA_ROOT": str(tmp_path / "data")}
    real = ProjectPaths.resolve(code_root=tmp_path / "source", mode="real", environ=env)
    sitl = ProjectPaths.resolve(code_root=tmp_path / "source", mode="sitl", environ=env)
    assert real.catalog != sitl.catalog
    assert not real.root.exists()
    real.initialize()
    assert real.assets.is_dir()
    assert not real.catalog.exists()


@pytest.mark.parametrize("override", ["", "relative", "/"])
def test_rejects_ambiguous_roots(tmp_path, override):
    with pytest.raises(ValueError):
        ProjectPaths.resolve(code_root=tmp_path / "source", mode="real",
                             environ={"MDS_DATA_ROOT": override})


def test_rejects_checkout_nested_and_ancestor_roots(tmp_path):
    for root in (tmp_path / "source", tmp_path / "source" / "data", tmp_path):
        with pytest.raises(ValueError):
            ProjectPaths.resolve(code_root=tmp_path / "source", mode="real",
                                 environ={"MDS_DATA_ROOT": str(root)})


def test_default_uses_xdg_not_current_working_directory(tmp_path):
    resolved = ProjectPaths.resolve(code_root=tmp_path / "source", mode="sitl",
                                    environ={"XDG_DATA_HOME": str(tmp_path / "xdg")})
    assert resolved.root == tmp_path / "xdg" / "mds"


def test_initialization_rejects_mode_symlink(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (root / "real").symlink_to(other, target_is_directory=True)
    paths = ProjectPaths.resolve(code_root=tmp_path / "source", mode="real",
                                 environ={"MDS_DATA_ROOT": str(root)})
    with pytest.raises(ValueError):
        paths.initialize()
    assert list(other.iterdir()) == []


@pytest.mark.parametrize("payload", [{1: "coerced"}, {"v": float("nan")}, {"v": object()}])
def test_json_contract_never_coerces_or_invents_values(payload):
    with pytest.raises(ValueError):
        canonical_bytes(payload)
