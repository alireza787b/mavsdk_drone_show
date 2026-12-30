"""The bound native observer owns the launch spot, including RC launches."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.drone_api_server import DroneStateResponse
from src.drone_communicator import DroneCommunicator
from src.drone_config import DroneConfig
from src.local_mavlink_controller import LocalMavlinkController
from src.params import Params
from tests.test_companion_selected_inputs import context
from tests.test_local_mavlink_controller import state_message, vehicle_heartbeat


class Flight:
    def __init__(self, clock):
        self.clock = clock
        self.config = DroneConfig({}, 1, native_context=context())
        with patch.object(LocalMavlinkController, '_open_mavlink_connection', return_value=Mock()), \
                patch('threading.Thread.start'):
            self.fc = LocalMavlinkController(self.config, Params)
        self.comm = DroneCommunicator(self.config, SimpleNamespace(
            enable_default_subscriptions=False), {})
        self.source = 17

    def send(self, kind, **fields):
        self.fc.process_message(state_message(kind, system=self.source, **fields))

    def heartbeat(self, armed=False):
        self.fc.process_message(vehicle_heartbeat(source_system=self.source, base_mode=129 if armed else 1))

    def position(self, lat=350000000, vz=0, vx=0, boot=None):
        self.send('GLOBAL_POSITION_INT', lat=lat, lon=510000000, alt=1212345,
                  vx=vx, vy=0, vz=vz, time_boot_ms=self.clock[0] if boot is None else boot)

    def ground(self, lat=350000000, vx=0, fix=3, home=True):
        self.heartbeat()
        self.send('EXTENDED_SYS_STATE', landed_state=1)
        if home:
            self.send('HOME_POSITION', latitude=350100000, longitude=510100000, altitude=1210000)
        for _ in range(4):
            self.send('GPS_RAW_INT', fix_type=fix, eph=40, epv=50, h_acc=340, v_acc=810, alt=1212000)
            self.position(lat, vx=vx)
            self.clock[0] += 400

    def liftoff(self, state=2, lat=350000000):
        self.heartbeat(armed=True)
        self.position(lat=lat, vz=-80)
        self.send('EXTENDED_SYS_STATE', landed_state=state)

    def proof(self, takeoff=101550000, arm=101300000, flight=0, **kwargs):
        self.send('FLIGHT_INFORMATION', time_boot_ms=self.clock[0], arming_time_utc=arm,
                  takeoff_time_utc=takeoff, flight_uuid=flight, **kwargs)
        write = self.fc.launch_observer.write
        if write:
            write.result(timeout=2)

    def state(self):
        return self.comm.get_drone_state()

    def reference(self):
        return self.state()['launch_reference']


@pytest.fixture
def flight(monkeypatch, tmp_path):
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', str(tmp_path / 'assignment.json'))
    monkeypatch.setattr(Params, 'runtime_mode', 'sitl')
    clock = [100000]
    monkeypatch.setattr('time.monotonic', lambda: clock[0] / 1000)
    monkeypatch.setattr('time.time', lambda: 1700000000 + clock[0] / 1000)
    return Flight(clock)


@pytest.mark.parametrize('state', [2, 3])
def test_native_launch_freezes_last_stable_ground_position_and_real_home(flight, state):
    flight.ground()
    flight.heartbeat(armed=True)
    assert flight.reference() is None
    flight.liftoff(state)
    assert flight.reference() is None
    flight.fc.mav.mav.command_long_send.assert_called_with(17, 1, 512, 0, 264, 0, 0, 0, 0, 0, 0)
    flight.proof(component=2)
    assert flight.reference() is None
    flight.proof()
    record = flight.reference()
    assert record['flight_id'] and record['boot_epoch']
    assert (record['system_id'], record['component_id'], record['hw_id']) == (17, 1, 1)
    assert (record['latitude'], record['longitude'], record['altitude_msl_m']) == (35., 51., 1212.345)
    assert (record['source'], record['datum']) == ('GLOBAL_POSITION_INT', 'MSL')
    assert record['source_time_boot_ms'] == 101200 and record['observed_at_ms'] == 1700000101200
    assert record['airborne_at_ms'] == 1700000101600
    assert (record['horizontal_accuracy_m'], record['vertical_accuracy_m']) == (0.34, 0.81)
    assert record['home'] == dict(latitude=35.01, longitude=51.01, altitude_msl_m=1210.,
                                  observed_at_ms=1700000100000)
    flight.send('HOME_POSITION', latitude=380000000, longitude=510100000, altitude=1200000)
    flight.clock[0] += 400
    flight.position(lat=360000000)
    assert flight.reference() == record
    assert flight.config.home_position['lat'] == 38
    flight.reference()['home']['latitude'] = 1
    assert flight.reference() == record


@pytest.mark.parametrize('kwargs', [dict(vx=300), dict(fix=2), dict(lat=990000000)])
def test_bad_ground_fix_cannot_be_substituted_by_home(flight, kwargs):
    flight.ground(**kwargs)
    flight.liftoff()
    flight.proof()
    assert flight.reference() is None


def test_new_launch_after_landing_cannot_reuse_old_spot(flight):
    flight.ground(home=False)
    flight.liftoff()
    flight.proof()
    first = flight.reference()
    assert first['home'] is None
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    assert flight.reference() is None
    flight.clock[0] += 300
    flight.ground(lat=351000000)
    flight.liftoff(lat=351000000)
    flight.proof(arm=103200000, takeoff=103450000, flight=1)
    second = flight.reference()
    assert second['flight_id'] != first['flight_id']
    assert second['latitude'] == 35.1


@pytest.mark.parametrize('interruption', ['restart', 'gap', 'reset'])
def test_fresh_native_flight_proof_required_after_interruption(flight, interruption):
    flight.ground()
    flight.liftoff()
    flight.proof()
    first = flight.reference()
    assert first
    flight.clock[0] += 6000
    if interruption == 'restart':
        flight = Flight(flight.clock)
    elif interruption == 'reset':
        flight.fc._reset_mavlink_connection('test')
    assert flight.reference() is None
    flight.liftoff()
    assert flight.reference() is None
    flight.proof()
    assert flight.reference() == first


@pytest.mark.parametrize('change', ['takeoff', 'flight', 'arm', 'source', 'boot', 'corruption'])
def test_persisted_spot_is_not_proof_of_flight_continuity(flight, change, tmp_path):
    flight.ground()
    flight.liftoff()
    flight.proof()
    assert flight.reference()
    flight.clock[0] += 6000
    if change == 'corruption':
        next(tmp_path.glob('launch-*.json')).write_text('{}')
    restarted = Flight(flight.clock)
    if change == 'source':
        restarted.source = 42
    if change == 'boot':
        restarted.clock[0] = 100
    restarted.liftoff()
    restarted.proof(**{change: 103000000 if change == 'takeoff' else 1}
                    if change in ('takeoff', 'flight', 'arm') else {})
    assert restarted.reference() is None


def test_live_boot_reset_invalidates_launch_and_stability(flight):
    flight.ground()
    flight.liftoff()
    flight.proof()
    assert flight.reference()
    flight.position(boot=1)
    assert flight.reference() is None
    flight.liftoff()
    flight.proof()
    assert flight.reference() is None


def test_native_and_gcs_drone_state_carry_launch_and_attitude(flight):
    from schemas import DroneTelemetry
    flight.ground()
    flight.liftoff()
    flight.proof()
    flight.config.last_control_command_id = 'return-1'
    flight.config.attitude_timestamp_ms = 1700000101500
    native = DroneStateResponse.model_validate(dict(flight.state(), timestamp=1700000101600)).model_dump()
    fleet = DroneTelemetry.model_validate(dict(native, hw_id='1')).model_dump()
    for payload in (native, fleet):
        assert payload['launch_reference'] == flight.reference() and flight.reference()
        assert payload['attitude_timestamp_ms'] == 1700000101500
        assert payload['last_control_command_id'] == 'return-1'
        assert payload['smart_swarm_active'] is False
        assert (payload['horizontal_accuracy_m'], payload['vertical_accuracy_m']) == (0.34, 0.81)


def test_uninterrupted_launch_supported_without_optional_flight_information(flight):
    flight.ground()
    flight.liftoff()
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert flight.reference() is None  # duplicate state without a new FC clock
    flight.clock[0] += 400
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.fc.launch_observer.write.result(timeout=2)
    record = flight.reference()
    assert record['source_time_boot_ms'] == 101200
    assert record['airborne_at_ms'] == 1700000101600
    flight.clock[0] += 6000
    restarted = Flight(flight.clock)
    restarted.liftoff()
    restarted.proof()
    assert restarted.reference() is None
    flight.liftoff()
    flight.proof()
    assert flight.reference() is None


@pytest.mark.parametrize('early_lift', [0, 101000000])
def test_incomplete_takeoff_event_preserves_observed_transition(flight, early_lift):
    flight.ground()
    flight.heartbeat(armed=True)
    flight.position()  # Still reports zero velocity after the eventual native liftoff time.
    flight.send('EXTENDED_SYS_STATE', landed_state=3)
    flight.proof(takeoff=early_lift)
    assert flight.reference() is None
    flight.clock[0] += 400
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=3)
    assert flight.fc.launch_observer.write is None
    flight.proof(takeoff=early_lift)
    assert flight.reference() is None
    request = flight.fc.mav.mav.command_long_send
    request.assert_called_once_with(17, 1, 512, 0, 264, 0, 0, 0, 0, 0, 0)
    flight.clock[0] += 600
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert request.call_count == 2
    request.assert_called_with(17, 1, 512, 0, 264, 0, 0, 0, 0, 0, 0)
    assert flight.reference() is None
    flight.proof(takeoff=101550000)
    original = flight.reference()
    assert original['source_time_boot_ms'] == 101200
    for _ in range(2):
        flight.clock[0] += 500
        flight.heartbeat(armed=True)
        flight.position(vz=-80)
    assert request.call_count == 2
    assert flight.reference() == original
    flight.clock[0] += 6000
    restarted = Flight(flight.clock)
    restarted.liftoff()
    restarted.proof(takeoff=101550000)
    assert restarted.reference() == original
    restarted.proof(takeoff=0)
    assert restarted.reference() is None


@pytest.mark.parametrize('captured', [False, True])
@pytest.mark.parametrize('lift', [0, 101550000])
def test_changed_arm_cannot_complete_a_local_launch(flight, captured, lift):
    flight.ground()
    flight.liftoff(state=3)
    flight.clock[0] += 400
    flight.position(vz=-80)
    if captured:
        flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof(takeoff=0)
    assert bool(flight.reference()) == captured
    flight.proof(arm=101400000, takeoff=lift)
    assert flight.reference() is None
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof()
    assert flight.reference() is None


@pytest.mark.parametrize('arm', [101100000, 101300000, 101900000])
def test_first_delayed_incomplete_reply_must_match_observed_arm_interval(flight, arm):
    flight.ground()
    flight.heartbeat(armed=False)
    flight.liftoff(state=3)
    flight.clock[0] += 400
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.fc.launch_observer.write.result(timeout=2)
    original = flight.reference()
    assert original
    flight.proof(arm=arm, takeoff=0)
    assert flight.reference() == (original if arm == 101300000 else None)


def test_incomplete_event_from_before_transition_cannot_preserve_candidate(flight):
    flight.ground()
    flight.liftoff(state=3)
    flight.send('FLIGHT_INFORMATION', time_boot_ms=101450, arming_time_utc=101300000,
                takeoff_time_utc=0, flight_uuid=0)
    flight.clock[0] += 400
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof()
    assert flight.reference() is None


def test_bad_fix_just_before_liftoff_invalidates_previous_stable_candidate(flight):
    flight.ground()
    flight.send('GPS_RAW_INT', fix_type=2, eph=40, epv=50)
    flight.heartbeat(armed=True)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof()
    assert flight.reference() is None


def test_missing_observation_during_transition_is_unknown(flight):
    flight.ground()
    flight.clock[0] += 3000
    flight.heartbeat(armed=True)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.position()
    flight.proof()
    assert flight.reference() is None


def test_clock_stall_live_rearm_and_changed_flight_invalidate_continuity(flight):
    flight.ground()
    flight.liftoff()
    flight.proof()
    assert flight.reference()
    flight.clock[0] += 1000
    flight.position(boot=101600)
    assert flight.reference() is None
    flight.liftoff()
    flight.proof()
    assert flight.reference()
    flight.proof(takeoff=102500000)
    assert flight.reference() is None
    flight.heartbeat(armed=False)
    flight.liftoff()
    flight.proof()
    assert flight.reference() is None


def test_unknown_accuracy_stays_unknown_and_cannot_use_dilution_of_precision(flight):
    flight.ground()
    flight.send('GPS_RAW_INT', fix_type=3, eph=40, epv=50, h_acc=0, v_acc=0xffffffff)
    flight.position()
    flight.clock[0] += 200
    flight.liftoff()
    flight.proof(takeoff=101750000)
    for payload in (flight.state(), flight.reference()):
        assert payload['horizontal_accuracy_m'] is None
        assert payload['vertical_accuracy_m'] is None


def test_replaced_storage_cannot_save_a_new_spot(flight, tmp_path):
    flight.ground()
    old = tmp_path.rename(tmp_path.with_name(tmp_path.name + '-old'))
    tmp_path.mkdir()
    flight.liftoff()
    flight.proof()
    assert flight.reference() is None
    assert not list(tmp_path.iterdir()) and not list(old.iterdir())


def test_no_stable_ground_interval_no_fallback_even_with_airborne_messages(flight):
    flight.heartbeat()
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    flight.send('GPS_RAW_INT', fix_type=3, eph=40, epv=50)
    flight.position()
    flight.clock[0] += 200
    flight.liftoff()
    flight.clock[0] += 400
    flight.position()
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert flight.reference() is None


def test_vertical_motion_does_not_hide_a_last_second_position_reset(flight):
    flight.ground()
    flight.heartbeat(armed=True)
    flight.position(lat=360000000, vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof()
    assert flight.reference() is None


def delayed_liftoff(flight):
    flight.ground()
    flight.heartbeat(armed=True)
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    # The first airborne report was missed. Positions arrive throughout the climb.
    for step in range(5):
        flight.position(lat=350000000 + 5 * step, vx=18, vz=-20)
        if step % 2 == 0:
            flight.heartbeat(armed=True)
            flight.send('GPS_RAW_INT', fix_type=6, eph=40, epv=50)
        if step < 4:
            flight.clock[0] += 400
    flight.send('EXTENDED_SYS_STATE', landed_state=3)


def test_native_liftoff_before_lateral_climb_recovers_original_mark(flight):
    delayed_liftoff(flight)
    flight.proof(takeoff=0)
    assert flight.reference() is None
    flight.clock[0] += 200
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    flight.proof()
    record = flight.reference()
    assert record['source_time_boot_ms'] == 101200
    assert record['latitude'] == 35.
    assert record['airborne_at_ms'] == 1700000103200


@pytest.mark.parametrize('lift', [None, 101900000])
def test_delayed_report_cannot_turn_ground_travel_into_a_launch(flight, lift):
    delayed_liftoff(flight)
    flight.clock[0] += 200
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert flight.reference() is None
    if lift:
        flight.proof(takeoff=lift)
        assert flight.reference() is None


def test_slow_estimator_drift_during_long_ground_wait_keeps_recent_stability(flight):
    for cycle in range(4):
        flight.ground(lat=350000000 + cycle * 4)
    flight.heartbeat(armed=True)
    flight.position(lat=350000016)
    flight.liftoff(lat=350000016)
    flight.proof(arm=106200000, takeoff=106350000)
    assert flight.reference()['source_time_boot_ms'] == 106000


def test_freeze_px4_arming_home_despite_liftoff_and_airborne_updates(flight):
    flight.ground(home=False)
    flight.send('GPS_GLOBAL_ORIGIN', latitude=375000000, longitude=515000000, altitude=1234000)
    flight.send('HOME_POSITION', latitude=350000002, longitude=510000001,
                altitude=1212310, time_usec=101300215)
    flight.heartbeat(armed=True)
    flight.position()
    flight.clock[0] += 400
    flight.send('HOME_POSITION', latitude=350000004, longitude=510000001,
                altitude=1213382, time_usec=101950000)
    flight.liftoff()
    flight.proof(takeoff=101950000)
    first = flight.reference()
    assert first['source'] == 'HOME_POSITION'
    assert (first['latitude'], first['longitude']) == (35.0000002, 51.0000001)
    assert first['altitude_msl_m'] == 1212.345
    assert first['home']['altitude_msl_m'] == 1212.31
    flight.send('HOME_POSITION', latitude=370000000, longitude=500000000, altitude=1225000)
    assert flight.reference() == first
    flight.heartbeat(armed=False)
    assert flight.reference() is None


@pytest.mark.parametrize('stamp,lat', [(99000000, 350000001), (101300215, 360000000)])
def test_wrong_or_previous_arm_home_cannot_replace_observed_ground(flight, stamp, lat):
    flight.ground(home=False)
    flight.heartbeat(armed=True)
    flight.send('HOME_POSITION', latitude=lat, longitude=510000000, altitude=1212700, time_usec=stamp)
    flight.liftoff()
    flight.proof()
    assert flight.reference()['source'] == 'GLOBAL_POSITION_INT'
    assert flight.reference()['latitude'] == 35.


def test_armed_home_survives_short_position_pause_but_needs_this_flight(flight):
    flight.ground(home=False)
    flight.heartbeat(armed=True)
    flight.send('HOME_POSITION', latitude=350000001, longitude=510000000,
                altitude=1212300, time_usec=101300215)
    flight.position()
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    flight.clock[0] += 900
    flight.heartbeat(armed=True)
    flight.send('GPS_RAW_INT', fix_type=6, eph=40, epv=50)
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=3)
    flight.clock[0] += 300
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert flight.reference() is None
    flight.proof(takeoff=102300000)
    assert flight.reference()['source'] == 'HOME_POSITION'
    assert flight.reference()['latitude'] == 35.0000001


def test_delayed_lateral_climb_still_uses_arm_home(flight):
    flight.ground(home=False)
    flight.heartbeat(armed=True)
    flight.send('HOME_POSITION', latitude=350000001, longitude=510000000,
                altitude=1212300, time_usec=101300215)
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    for step in range(4):
        flight.position(lat=350000000 + step * 6, vx=20, vz=-30)
        flight.clock[0] += 300
    flight.heartbeat(armed=True)
    flight.send('EXTENDED_SYS_STATE', landed_state=3)
    flight.proof()
    assert flight.reference()['source'] == 'HOME_POSITION'
    assert flight.reference()['latitude'] == 35.0000001


@pytest.mark.parametrize('bad_home', [False, True])
def test_vertical_estimator_motion_on_ground_needs_this_arms_home(flight, bad_home):
    flight.ground(home=False)
    flight.heartbeat(armed=True)
    flight.send('HOME_POSITION', latitude=350000001, longitude=510000000,
                altitude=1212300, time_usec=99100000 if bad_home else 101300000)
    # PX4 still reported ground for four seconds with 0.24 m/s vertical
    # estimator motion and less than 4 cm of horizontal displacement.
    for step in range(10):
        flight.heartbeat(armed=True)
        flight.send('GPS_RAW_INT', fix_type=6, eph=40, epv=50)
        flight.send('EXTENDED_SYS_STATE', landed_state=1)
        flight.position(lat=350000000 + step // 3, vx=2, vz=-24)
        flight.clock[0] += 400
    flight.liftoff()
    flight.clock[0] += 200
    flight.position(vz=-80)
    flight.send('EXTENDED_SYS_STATE', landed_state=2)
    assert flight.reference() is None
    flight.proof(takeoff=105450000)
    if bad_home:
        assert flight.reference() is None
    else:
        record = flight.reference()
        assert record['source'] == 'HOME_POSITION'
        assert record['source_time_boot_ms'] == 101200
        assert record['latitude'] == 35.0000001


@pytest.mark.parametrize('travel', [False, True])
def test_repeat_launch_with_vertical_drift_preserves_only_stationary_new_home(flight, travel):
    flight.ground(home=False)
    flight.liftoff()
    flight.proof()
    previous = flight.reference()
    flight.heartbeat()
    flight.send('EXTENDED_SYS_STATE', landed_state=1)
    for step in range(5):
        flight.clock[0] += 400
        flight.heartbeat()
        flight.send('GPS_RAW_INT', fix_type=6, eph=40, epv=50)
        flight.send('EXTENDED_SYS_STATE', landed_state=1)
        flight.send('GLOBAL_POSITION_INT', lat=350001000, lon=510000000, alt=1212345 + 50 * step,
                    vx=1, vy=0, vz=-23, time_boot_ms=flight.clock[0])
    arm = flight.clock[0] * 1000 + 100000
    flight.heartbeat(armed=True)
    flight.send('HOME_POSITION', latitude=350001001, longitude=510000000,
                altitude=1212500, time_usec=arm)
    for step in range(10):
        flight.clock[0] += 400
        flight.heartbeat(armed=True)
        flight.send('GPS_RAW_INT', fix_type=6, eph=40, epv=50)
        flight.send('EXTENDED_SYS_STATE', landed_state=1)
        flight.position(lat=350001000 + (step * 8 if travel else 0), vx=20 if travel else 1, vz=-23)
    flight.send('EXTENDED_SYS_STATE', landed_state=3)
    flight.proof(arm=arm, takeoff=flight.clock[0] * 1000 - 4000)
    if travel:
        assert flight.reference() is None
    else:
        assert flight.reference()['flight_id'] != previous['flight_id']
        assert flight.reference()['source'] == 'HOME_POSITION'
        assert flight.reference()['latitude'] == 35.0001001
