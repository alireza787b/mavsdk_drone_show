import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.px4_param_models import Px4ParamMetadataSource
from src.settings.env_registry import load_env_registry
from src.px4_params.catalog import (
    Px4ParamCatalogEntry,
    _coerce_int,
    _coerce_number,
    _docs_cache_path,
    _normalize_configured_paths,
    _safe_cache_dir,
    load_px4_docs_reference_catalog_index,
    parse_px4_parameter_reference_html,
    resolve_px4_param_catalog_path,
)


def test_displayed_cache_directory_default_matches_consumer(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    default = load_env_registry().require("MDS_PX4_PARAMETER_METADATA_CACHE_DIR").default
    assert _safe_cache_dir(default) == _safe_cache_dir(None) == tmp_path / ".cache/mds/px4-param-docs"


def test_parse_px4_parameter_reference_html_extracts_reference_metadata():
    html = """
    <html>
      <body>
        <h2>Multicopter Position Control</h2>
        <h3 id="mpc-xy-cruise">MPC_XY_CRUISE (`FLOAT`)</h3>
        <p>Cruise speed.</p>
        <p>Cruise speed setpoint used for position control.</p>
        <ul>
          <li><code>0</code>: Disabled</li>
          <li><code>1</code>: Enabled</li>
        </ul>
        <table>
          <thead>
            <tr>
              <th>Reboot</th>
              <th>minValue</th>
              <th>maxValue</th>
              <th>increment</th>
              <th>default</th>
              <th>unit</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>&nbsp;</td>
              <td>0.0</td>
              <td>20.0</td>
              <td>0.1</td>
              <td>5.0</td>
              <td>m/s</td>
            </tr>
          </tbody>
        </table>
      </body>
    </html>
    """

    rows = parse_px4_parameter_reference_html(html)

    assert rows["MPC_XY_CRUISE"].source == Px4ParamMetadataSource.PX4_DOCS_CACHE
    assert rows["MPC_XY_CRUISE"].group == "Multicopter Position Control"
    assert rows["MPC_XY_CRUISE"].short_description == "Cruise speed."
    assert rows["MPC_XY_CRUISE"].long_description == "Cruise speed.\n\nCruise speed setpoint used for position control."
    assert rows["MPC_XY_CRUISE"].default_value == 5
    assert rows["MPC_XY_CRUISE"].min_value == 0
    assert rows["MPC_XY_CRUISE"].max_value == 20
    assert rows["MPC_XY_CRUISE"].increment == 0.1
    assert rows["MPC_XY_CRUISE"].unit == "m/s"
    assert rows["MPC_XY_CRUISE"].enum_values == [
        {"value": 0, "description": "Disabled"},
        {"value": 1, "description": "Enabled"},
    ]


def test_load_px4_docs_reference_catalog_index_uses_fresh_cache(tmp_path):
    url = "https://docs.px4.io/main/en/advanced_config/parameter_reference.html"
    cache_path = _docs_cache_path(tmp_path, "main", url)
    cache_path.write_text(
        """
        {
          "source": "px4_docs_cache",
          "source_url": "https://docs.px4.io/main/en/advanced_config/parameter_reference.html",
          "version": "main",
          "cached_at": 1,
          "parameters": [
            {
              "name": "MAV_SYS_ID",
              "short_description": "MAVLink system ID",
              "default_value": 1,
              "group": "MAVLink"
            }
          ]
        }
        """,
        encoding="utf-8",
    )
    os.utime(cache_path, (time.time(), time.time()))

    params = SimpleNamespace(
        PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED=True,
        PX4_PARAMETER_DOCS_VERSION="main",
        PX4_PARAMETER_DOCS_BASE_TEMPLATE="https://docs.px4.io/{version}/en/advanced_config/parameter_reference.html",
        PX4_PARAMETER_METADATA_CACHE_DIR=str(tmp_path),
        PX4_PARAMETER_METADATA_CACHE_TTL_DAYS=14,
        PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC=0.5,
        PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES=4,
    )

    rows = load_px4_docs_reference_catalog_index(params)

    assert rows["MAV_SYS_ID"].source == Px4ParamMetadataSource.PX4_DOCS_CACHE
    assert rows["MAV_SYS_ID"].short_description == "MAVLink system ID"


def test_catalog_paths_accept_documented_commas_and_legacy_path_separator(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text('{"parameters": []}')
    second.write_text('{"parameters": []}')
    os.utime(first, (10, 10))
    os.utime(second, (20, 20))
    for separator in (",", os.pathsep):
        value = f" {first}{separator} {second} "
        assert _normalize_configured_paths(value) == [str(first), str(second)]
        assert resolve_px4_param_catalog_path(SimpleNamespace(PX4_PARAMETER_METADATA_CATALOG_PATHS=value)) == second


@pytest.mark.parametrize(("ttl_days", "fresh_for"), [
    (1 / 24, 3600), (0.01, 3600), (-1, 3600), (0, 14 * 86400), (1.5, 36 * 3600),
])
def test_docs_cache_reuses_through_expiry_then_refreshes(monkeypatch, tmp_path, ttl_days, fresh_for):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    entries = {"EXAMPLE": Px4ParamCatalogEntry(name="EXAMPLE", short_description="Updated")}
    fetch = Mock(return_value=entries)
    monkeypatch.setattr("src.px4_params.catalog._fetch_and_parse_docs_reference", fetch)
    params = SimpleNamespace(PX4_PARAMETER_METADATA_CACHE_DIR=str(tmp_path), PX4_PARAMETER_METADATA_CACHE_TTL_DAYS=ttl_days)
    load_px4_docs_reference_catalog_index(params)
    fetch.reset_mock()
    path, = tmp_path.glob("parameter_reference_*.json")
    os.utime(path, (now - fresh_for, now - fresh_for))
    assert load_px4_docs_reference_catalog_index(params)["EXAMPLE"].short_description == "Updated"
    fetch.assert_not_called()
    now += 1
    assert load_px4_docs_reference_catalog_index(params) == entries
    fetch.assert_called_once()


@pytest.mark.parametrize(("capacity", "kept"), [(2, 2), (0, 4), (-2, 1), (10**310, 5)])
def test_docs_cache_prunes_by_effective_capacity_after_refresh(monkeypatch, tmp_path, capacity, kept):
    now = int(time.time())
    old_files = []
    for index in range(4):
        path = tmp_path / f"parameter_reference_{index}.json"
        path.write_text("{}")
        os.utime(path, (now - index - 1, now - index - 1))
        old_files.append(path)
    unrelated = tmp_path / "settings.json"
    unrelated.write_text("{}")
    monkeypatch.setattr("src.px4_params.catalog._fetch_and_parse_docs_reference",
                        Mock(return_value={"EXAMPLE": Px4ParamCatalogEntry(name="EXAMPLE")}))
    params = SimpleNamespace(PX4_PARAMETER_METADATA_CACHE_DIR=str(tmp_path), PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES=capacity,
                             PX4_PARAMETER_METADATA_CACHE_TTL_DAYS=1e308)
    assert "EXAMPLE" in load_px4_docs_reference_catalog_index(params)
    assert [path for path in old_files if path.exists()] == old_files[:kept - 1]
    assert len(list(tmp_path.glob("parameter_reference_*.json"))) == kept
    assert unrelated.is_file()


def test_reference_numeric_metadata_never_contains_nonfinite_or_truncated_integers():
    for value in (float("nan"), float("inf"), "NaN", "-Infinity", True):
        assert _coerce_number(value) is None
        assert _coerce_int(value) is None
    assert _coerce_int("1.5") is None
    assert _coerce_int(1.5) is None


def test_description_fetch_uses_serving_timeout(monkeypatch, tmp_path):
    entries = {'EXAMPLE': Px4ParamCatalogEntry(name='EXAMPLE', short_description='Example')}
    fetch = Mock(return_value=entries)
    monkeypatch.setattr('src.px4_params.catalog._fetch_and_parse_docs_reference', fetch)
    monkeypatch.setattr('src.px4_params.catalog._online_fetch_backoff_active', lambda: False)
    params = SimpleNamespace(PX4_PARAMETER_METADATA_CACHE_DIR=str(tmp_path),
                             PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC=3.5)
    assert load_px4_docs_reference_catalog_index(params) == entries
    assert fetch.call_args.kwargs['timeout_sec'] == 3.5
