"""One verified fleet revision per consumer; never mix it with checkout data."""
from copy import deepcopy
from unittest.mock import patch

import pytest

from src.drone_config import ConfigLoader, DroneConfig
from src.params import Params
from src.project_data.native_context import SelectedNativeContext
from src.project_data.node_cache import build_projection


def projection(revision=1, *, mode="sitl", slot=7, address="192.0.2.77", swarm=True):
    return build_projection(
        deployment_id="station-a", project_id="project-a", device_uuid="device-a",
        incarnation="enrollment-a", hw_id=1, runtime_mode=mode, revision=revision,
        payload={"fleet": [{"hw_id": 1, "pos_id": slot, "ip": address, "mavlink_port": 14550}],
                 "swarm": [{"hw_id": 1}] if swarm else [], "origin": None},
    )


def context(value=None, **kwargs):
    return SelectedNativeContext.from_projection(
        value or projection(), process_boot_id="process-a", hw_id=1, mode="sitl", **kwargs)


def test_context_detaches_nested_input_and_returned_data():
    value = projection()
    selected = context(value)
    value.payload["fleet"][0]["ip"] = "changed.example"
    detached = selected.payload
    detached["fleet"][0]["pos_id"] = 99
    selected.fleet_entry()["ip"] = "another.example"
    assert selected.fleet_entry()["ip"] == "192.0.2.77"
    assert selected.fleet_entry()["pos_id"] == 7
    assert selected.revision == 1
    assert selected.digest == projection().digest


@pytest.mark.parametrize("hw_id,mode", [(2, "sitl"), (True, "sitl"), (1, "real"), (1, "other")])
def test_context_rejects_different_consumer_identity_or_mode(hw_id, mode):
    with pytest.raises(ValueError):
        SelectedNativeContext.from_projection(projection(), process_boot_id="process-a", hw_id=hw_id, mode=mode)


def test_managed_loader_does_not_read_checkout_or_network(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    selected = context()
    with patch.object(ConfigLoader, "read_file", side_effect=AssertionError("checkout read")), \
            patch.object(ConfigLoader, "fetch_online_config", side_effect=AssertionError("network read")):
        assert ConfigLoader.read_config(1, native_context=selected)["pos_id"] == 7
        assert ConfigLoader.read_swarm(1, native_context=selected)["hw_id"] == "1"
        # A fleet revision does not include a selected show. Do not invent its launch positions.
        assert ConfigLoader.load_all_configs(native_context=selected) == {}
        with pytest.raises(LookupError):
            ConfigLoader.read_config(2, native_context=selected)


def test_verified_empty_formation_has_no_legacy_fallback():
    with patch.object(ConfigLoader, "read_file", side_effect=AssertionError("checkout read")):
        assert ConfigLoader.read_swarm(1, native_context=context(projection(swarm=False))) is None


def test_facade_remains_on_its_selected_revision_after_new_selection(monkeypatch):
    monkeypatch.setattr(Params, "runtime_mode", "sitl")
    first = context()
    newer = context(projection(2, slot=8, address="192.0.2.88", swarm=False))
    config = DroneConfig({}, 1, native_context=first)
    assert config.config["ip"] == "192.0.2.77"
    assert config.pos_id == 7
    assert config.read_config() == first.fleet_entry()
    assert config.read_swarm()["hw_id"] == "1"
    assert config.load_all_configs() == {}
    restarted = DroneConfig({}, 1, native_context=newer)
    assert restarted.pos_id == 8
    assert restarted.config["ip"] == "192.0.2.88"
    assert restarted.swarm is None
    assert config.pos_id == 7
    assert config.read_config()["ip"] == "192.0.2.77"


def test_facade_rejects_runtime_or_hardware_mismatch(monkeypatch):
    monkeypatch.setattr(Params, "runtime_mode", "real")
    with pytest.raises(ValueError):
        DroneConfig({}, 1, native_context=context())
    monkeypatch.setattr(Params, "runtime_mode", "sitl")
    with pytest.raises(ValueError):
        DroneConfig({}, 2, native_context=context())


def test_managed_facade_properties_cannot_change_its_selected_inputs(monkeypatch):
    monkeypatch.setattr(Params, "runtime_mode", "sitl")
    config = DroneConfig({}, 1, native_context=context())
    config.config["ip"] = "mutated.example"
    config.config["pos_id"] = 99
    config.swarm["follow"] = "99"
    config.all_configs[99] = {"x": 9, "y": 9}
    assert config.config == config.read_config() == context().fleet_entry()
    assert config.config["pos_id"] == config.pos_id == 7
    assert config.swarm == config.read_swarm()
    assert config.swarm["follow"] == "0"
    assert config.all_configs == {}


def test_invalid_projection_cannot_be_wrapped_as_native_inputs():
    invalid = deepcopy(projection())
    invalid.payload["fleet"][0]["ip"] = "tampered.example"
    with pytest.raises(ValueError):
        context(invalid)


def test_legacy_loader_contract_stays_available_for_stock_sitl():
    with patch.object(ConfigLoader, "read_file", return_value={"hw_id": 1}) as reader:
        assert ConfigLoader.read_config(1) == {"hw_id": 1}
        reader.assert_called_once()
