"""Application boundary checks; already-transmitted mode requests need native review."""
from unittest.mock import Mock

import pytest

from smart_swarm_src.control_authority import ControlAuthority


@pytest.mark.parametrize("phase", ["priming", "tracking", "internal_hold", "pending_entry"])
@pytest.mark.parametrize("override", ["LAND", "RETURN_TO_LAUNCH", "POSCTL", "disarm"])
def test_observed_takeover_stops_sender_in_every_phase_and_latches(phase, override):
    stop = Mock()
    authority = ControlAuthority(stop_setpoint_sender=stop)
    authority.update_armed(True)
    authority.update_mode("HOLD", leader=False)
    if phase == "priming":
        authority.prime_sender()
    else:
        authority.expect("OFFBOARD")
        if phase != "pending_entry":
            authority.accept_offboard_request()
            authority.update_mode("OFFBOARD", leader=False)
            if phase == "internal_hold":
                authority.expect("HOLD")
                authority.update_mode("HOLD", leader=False)
    if override == "disarm":
        authority.update_armed(False)
    elif override == "POSCTL" and phase == "priming":
        # A caller observing a mode change while priming also latches takeover.
        authority.preserve_external("PX4 mode changed while preparing follower entry")
    else:
        authority.update_mode(override, leader=False)
    assert authority.takeover_reason
    stop.assert_called_once()
    authority.update_mode("OFFBOARD", leader=False)
    authority.update_armed(True)
    assert not authority.accept_offboard_request()
    assert not authority.expect("OFFBOARD")
    assert not authority.owns_fresh_offboard()
    stop.assert_called_once()


def test_sender_stop_failure_keeps_takeover_latched_and_handoff_unconfirmed():
    authority = ControlAuthority(stop_setpoint_sender=Mock(side_effect=OSError("server busy")))
    authority.prime_sender()
    authority.update_mode("LAND", leader=False)
    authority.update_mode("LAND", leader=False)
    assert authority.takeover_reason and authority.handoff_unconfirmed
    assert not authority.expect("OFFBOARD")


def test_new_explicit_operation_gets_a_new_authority_not_a_reset_of_the_old_one():
    old = ControlAuthority()
    old.update_mode("LAND", leader=False)
    new = ControlAuthority()
    new.update_armed(True)
    new.update_mode("POSCTL", leader=False)
    assert new.can_request_offboard()
    assert not old.can_request_offboard()
