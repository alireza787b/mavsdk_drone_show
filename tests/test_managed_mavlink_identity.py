"""An explicit FC source binding must survive managed configuration delivery."""
from types import SimpleNamespace

import pytest

from src.project_data.resources import validate_resource


def aircraft(**changes):
    return {"hw_id": 4, "pos_id": 4, "ip": "192.0.2.4", "mavlink_port": 14554, **changes}


@pytest.mark.parametrize("value", [4, "4", "004", 255])
def test_fleet_retains_an_explicit_mavlink_system_binding(value):
    result = validate_resource("fleet", [aircraft(mav_sys_id=value)])
    assert result[0]["mav_sys_id"] == int(value)
    assert validate_resource("fleet", result) == result


@pytest.mark.parametrize("value", [0, 256, True, 4.5, "4.5", " 4", "", -1])
def test_invalid_explicit_binding_is_rejected_not_downgraded_to_discovery(value):
    with pytest.raises(ValueError):
        validate_resource("fleet", [aircraft(mav_sys_id=value)])


def test_absent_binding_preserves_native_discovery():
    assert "mav_sys_id" not in validate_resource("fleet", [aircraft()])[0]


def test_installed_legacy_pin_survives_the_real_receiver_projection():
    from receiver_publication import effective_station_configuration

    station = SimpleNamespace(
        read_pair=lambda: ([aircraft(mav_sys_id="4", mavlink_port="14554")], [{"hw_id": "4", "follow": "0"}]),
        read_origin=lambda: None,
    )
    saved = {"schema_version": 1, "data": {"fleet": [aircraft()]}}
    result = effective_station_configuration(station, saved)
    assert result["data"]["fleet"][0]["mav_sys_id"] == 4
    assert result["data"]["fleet"][0]["hw_id"] == 4
