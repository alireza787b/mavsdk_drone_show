"""One original ground fix per observed PX4 takeoff. No command/mission ownership."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import logging
import math
from pathlib import Path
import time
from uuid import uuid4

from geographiclib.geodesic import Geodesic
from pymavlink import mavutil

from src.command_installation import stage_json_artifact
from src.params import Params
from src.project_data.contracts import content_digest
from src.project_data.native_context import SelectedNativeContext
from src.project_data.station_files import open_directory, read_station_file
from src.project_data.storage_identity import DirectoryIdentity
from src.swarm_runtime_state import get_runtime_assignment_path

LOG = logging.getLogger(__name__)
FLIGHT_INFORMATION = 264
MAX_GAP = Params.SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC
POSITION_AGE = Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC


def gps_accuracy_m(msg, field):
    """MAVLink 2 accuracy extensions are mm. A missing extension decodes as zero."""
    value = getattr(msg, field, None)
    if type(value) is int and 0 < value < 0xffffffff and getattr(msg, 'fix_type', 0) in (3, 4, 5, 6):
        return value / 1000
    return None


def _coordinate(lat, lon, alt, timestamp):
    if (not all(type(v) is int for v in (lat, lon, alt)) or abs(lat) > 900000000
            or abs(lon) > 1800000000 or max(abs(lat), abs(lon)) <= 10 or abs(alt) >= 2147483647):
        return None
    return dict(latitude=lat / 1e7, longitude=lon / 1e7, altitude_msl_m=alt / 1000, observed_at_ms=timestamp)


def _distance(prior, fix):
    return Geodesic.WGS84.Inverse(prior['latitude'], prior['longitude'],
                                  fix['latitude'], fix['longitude'])['s12']


def _save(directory, path, receipt):
    try:
        directory.require_current()
        staged = stage_json_artifact(target=path, purpose='original launch observation',
                                     payload=dict(receipt=receipt, digest=content_digest(receipt, ())))
        try:
            directory.require_current()
            staged.commit()
            directory.require_current()
        finally:
            staged.finalize()
        return True
    except (OSError, ValueError, RuntimeError) as exc:
        LOG.warning('Original launch observation could not be saved: %s', exc)
        return False


class LaunchObserver:
    """Single writer on the bound FC listener. Readers only see a detached current record."""

    @classmethod
    def installed(cls, config):
        context = getattr(config, 'native_context', None)
        if not isinstance(context, SelectedNativeContext) or context.hw_id != config.hw_id:
            return None
        try:
            assignment = get_runtime_assignment_path()
            path = assignment.with_name(f'launch-{context.hw_id}.json')
            if (not path.is_absolute() or path == assignment or path.resolve() != path
                    or path.is_relative_to(Path(__file__).resolve().parents[1])):
                raise ValueError('Expected independent external companion storage')
            projection = context._projection
            owner = dict(hw_id=context.hw_id, mode=context.mode, device=projection.device_uuid,
                         incarnation=projection.incarnation,
                         host_boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
            return cls(owner, path)
        except (OSError, ValueError) as exc:
            LOG.warning('Original launch observation unavailable: %s', exc)
            return None

    def __init__(self, owner, path):
        self.owner, self.path = owner, path
        with open_directory(path.parent) as directory:
            self.directory = DirectoryIdentity.capture(path.parent, descriptor=directory)
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix='launch-observation')
        self.saved = self.write = self.boot_ms = None
        self.boot_epoch = uuid4().hex
        self.disconnect()
        try:
            raw = json.loads(read_station_file(None, path, byte_limit=8192, private=True))
            saved = raw['receipt']
            if (saved['owner'] == owner and raw['digest'] == content_digest(saved, ())
                    and isinstance(saved['event'], dict) and saved['reference']['hw_id'] == owner['hw_id']
                    and type(saved['boot_ms']) is int and type(saved['monotonic']) in (float, int)):
                self.saved = saved
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            LOG.warning('Ignoring unreadable original launch observation')

    def disconnect(self):
        if self.saved and self.saved['event'] is None:
            self._expire()
        self.published = self.transition = None
        self.verified = False
        self.heartbeat = self.landed = self.position = self.gps = self.home_at = -math.inf
        self.armed = self.state = self.home = self.anchor = None
        self.last_disarmed_boot_ms = 0
        self.first_armed_boot_ms = self.pending_arm = None
        self.ground = deque()
        self.arm_fix = self.arm_home = self.home_usec = self.motion_ms = None
        self.next_request = 0

    def snapshot(self):
        current = self.published
        if current:
            reference, deadline, write = current
            if time.monotonic() <= deadline and (write is None or write.done() and write.result()):
                return deepcopy(reference)
        return None

    def _expire(self):
        self.published = self.saved = self.write = self.transition = None
        self.pending_arm = None
        self.verified = False
        self.next_request = 0

    def observe(self, msg, config, source, mav):
        kind = msg.get_type()
        now = time.monotonic()
        if (self.verified or self.transition) and (now - min(self.heartbeat, self.landed) > MAX_GAP
                                                  or now - self.position > POSITION_AGE):
            self.disconnect()
        if kind == 'HEARTBEAT':
            if msg.autopilot != mavutil.mavlink.MAV_AUTOPILOT_PX4:
                self.disconnect()
                return
            if self.armed and not config.is_armed:
                self.ground.clear()
                self.anchor = None
            if config.is_armed and self.armed is False and self.state == 1 and self.ground:
                if (now - self.position <= POSITION_AGE
                        and now - min(self.landed, self.gps, self.heartbeat) <= MAX_GAP
                        and self.boot_ms - self.ground[-1]['source_time_boot_ms'] <= POSITION_AGE * 1000):
                    self.arm_fix = self.ground[-1]
                    self._observe_arm_home()
            self.heartbeat, self.armed = now, config.is_armed
            if not self.armed:
                self.arm_fix = self.arm_home = None
                self.last_disarmed_boot_ms = self.boot_ms or 0
                self.first_armed_boot_ms = None
                self._expire()
        elif kind == 'EXTENDED_SYS_STATE':
            if self.state == 1 and config.landed_state in (2, 3):
                recent_ground = self.ground and self.boot_ms - self.ground[-1]['source_time_boot_ms'] <= MAX_GAP * 1000
                if (now - min(self.heartbeat, self.landed, self.gps) <= MAX_GAP
                        and now - self.position <= POSITION_AGE and (self.arm_home or recent_ground)):
                    self.transition = (self.boot_ms, config.landed_state_timestamp_ms)
                else:
                    LOG.warning("No current launch for %s (ground=%s, home=%s, position age=%.2fs, state age=%.2fs)",
                                self.owner['hw_id'], bool(recent_ground), bool(self.arm_home),
                                now - self.position, now - self.landed)
                    self.ground.clear()
            if config.landed_state == 1 and self.state != 1:
                self.arm_home = self.arm_fix = None
                self.anchor = None
                self.ground.clear()
            self.landed, self.state = now, config.landed_state
            if self.state == 1:
                self._expire()
            elif self.state not in (2, 3, 4):
                self.disconnect()
                return
        elif kind == 'HOME_POSITION':
            self.home = _coordinate(msg.latitude, msg.longitude, msg.altitude, int(time.time() * 1000))
            self.home_at = now
            self.home_usec = getattr(msg, 'time_usec', None)
            if self.state == 1:
                self._observe_arm_home()
        elif kind == 'GPS_RAW_INT':
            self.gps = now if config.gps_fix_type in (3, 4, 5, 6) else -math.inf
            if self.gps != now and self.state == 1:
                self.arm_home = self.arm_fix = None
                self.anchor = None
                self.ground.clear()
        elif kind == 'GLOBAL_POSITION_INT':
            self._position(msg, config, now)
        elif kind != 'FLIGHT_INFORMATION':
            return

        deadline = min(self.heartbeat + MAX_GAP, self.landed + MAX_GAP, self.position + POSITION_AGE)
        if not self.armed or self.state not in (2, 3, 4) or now > deadline:
            self.published = None
            return
        if kind == 'FLIGHT_INFORMATION':
            self._confirm(msg, source, now)
        elif (kind == 'EXTENDED_SYS_STATE' and self.state in (2, 3) and self.transition and not self.verified
              and self.ground and self.pending_arm is None and self.motion_ms is None
              and self.boot_ms > self.transition[0]):
            # With no reply, two airborne reports can attest uninterrupted liftoff.
            # A pending native timestamp still needs the full pre-lift fix history.
            self._capture(self.ground[-1], source, now, self.boot_ms, event=None)
        if self.verified:
            self.published = self.saved['reference'], deadline, self.write
        if now >= self.next_request and (self.transition or (self.saved and not self.verified)):
            self.next_request = now + Params.SMART_SWARM_CAPTURE_STABLE_SEC
            try:
                mav.mav.command_long_send(*source, mavutil.mavlink.MAV_CMD_REQUEST_MESSAGE, 0,
                                          FLIGHT_INFORMATION, 0, 0, 0, 0, 0, 0)
            except OSError as exc:
                LOG.debug('PX4 flight information request unavailable: %s', exc)

    def _observe_arm_home(self):
        # HOME_POSITION can arrive on either side of the armed heartbeat.
        # PX4 stamps it in boot microseconds and may replace it at liftoff.
        if (self.arm_home is None and self.arm_fix and self.home and type(self.home_usec) is int
                and self.last_disarmed_boot_ms * 1000 <= self.home_usec
                and self.home_usec < ((self.first_armed_boot_ms or self.boot_ms) + 1) * 1000 + POSITION_AGE * 1e6
                and _distance(self.arm_fix, self.home) <= Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M):
            self.arm_home = dict(self.home, time_usec=self.home_usec)

    def _position(self, msg, config, now):
        boot = getattr(msg, 'time_boot_ms', None)
        if type(boot) is not int or not 0 < boot < 2**32:
            self.disconnect()
            return
        if self.boot_ms is not None and (boot < self.boot_ms or
                (self.position > -math.inf and (boot - self.boot_ms) / 1000 - (now - self.position) > MAX_GAP)):
            self._expire()
            self.disconnect()
            self.boot_epoch = uuid4().hex
        if boot == self.boot_ms:
            return
        self.boot_ms = boot
        if self.armed and self.first_armed_boot_ms is None:
            self.first_armed_boot_ms = boot
        fix = _coordinate(msg.lat, msg.lon, msg.alt, config.global_position_timestamp_ms)
        if not fix:
            self.disconnect()
            return
        if now - self.position > POSITION_AGE:
            self.anchor = None
            self.ground.clear()
        self.position = now
        if self.state != 1:
            return
        if now - min(self.heartbeat, self.landed, self.gps) > MAX_GAP:
            self.anchor = None
            self.ground.clear()
            return
        if not self.ground:
            self.motion_ms = None
        # Before arming, PX4 can report vertical estimator motion at rest.
        # After arming, freeze the ground altitude before a possible climb.
        horizontal = math.hypot(msg.vx, msg.vy) / 100
        moving = horizontal > Params.PRECISION_MOVE_SETTLE_SPEED_MPS
        speed = math.hypot(horizontal, msg.vz / 100) if self.armed else horizontal
        if not speed <= Params.PRECISION_MOVE_SETTLE_SPEED_MPS:
            self.anchor = None
            # Motion can arrive before the first airborne report. Preserve the
            # pre-motion samples only for a native liftoff that predates travel.
            if self.ground:
                last = self.ground[-1]
                seconds = (boot - last['source_time_boot_ms']) / 1000
                offset = _distance(last, fix)
                tolerance = Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M
                if seconds > MAX_GAP or offset > tolerance + horizontal * seconds:
                    # An aged ground sample cannot stand in for liftoff. A
                    # stationary arming Home still needs native flight proof.
                    if (moving or self.motion_ms is not None or not self.arm_home
                            or _distance(self.arm_home, fix) > tolerance):
                        self.arm_home = self.arm_fix = None
                    self.ground.clear()
                elif msg.vz >= 0 or moving or offset > tolerance:
                    self.motion_ms = self.motion_ms or boot
            elif self.arm_home and (moving or _distance(self.arm_home, fix) >
                                    Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M):
                self.arm_home = self.arm_fix = None
            return
        if self.arm_home and _distance(self.arm_home, fix) > Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M:
            self.arm_home = self.arm_fix = None
        if self.anchor:
            prior, started, first_boot = self.anchor
            # Compare with recent stable ground, not the first fix after boot.
            if self.ground:
                prior = self.ground[0]
            drift = _distance(prior, fix)
            if self.armed:
                drift = math.hypot(drift, fix['altitude_msl_m'] - prior['altitude_msl_m'])
            if drift > Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M:
                self.anchor = None
                self.ground.clear()
        if not self.anchor:
            self.anchor = fix, now, boot
            return
        if min(now - started, (boot - first_boot) / 1000) >= Params.SMART_SWARM_CAPTURE_STABLE_SEC:
            self.motion_ms = None
            self.ground.append(dict(**fix, source_time_boot_ms=boot,
                                    horizontal_accuracy_m=config.horizontal_accuracy_m,
                                    vertical_accuracy_m=config.vertical_accuracy_m,
                                    home=self.home if now - self.home_at <= MAX_GAP else None))
            while boot - self.ground[0]['source_time_boot_ms'] > MAX_GAP * 1000:
                self.ground.popleft()

    def _confirm(self, msg, source, now):
        # PX4 sends vehicle_status ARM and TAKEOFF hrt microseconds in the *_utc
        # fields. Flight counter alone can be zero or span more than one takeoff.
        boot, arm, lift, counter = (getattr(msg, key, None) for key in
            ('time_boot_ms', 'arming_time_utc', 'takeoff_time_utc', 'flight_uuid'))
        if (not all(type(v) is int for v in (boot, arm, lift, counter))
                or not 0 < arm < (boot + 1) * 1000 or not 0 <= lift < (boot + 1) * 1000 or counter < 0
                or abs(boot - self.boot_ms) > POSITION_AGE * 1000):
            self._expire()
            return
        if self.transition:
            # Bracket arming with FC position clocks on either side of the heartbeat change.
            if (boot < self.transition[0]
                    or not self.last_disarmed_boot_ms * 1000 <= arm < ((self.first_armed_boot_ms or boot) + 1) * 1000
                    or self.pending_arm not in (None, arm)):
                self._expire()
                return
            # TAKEOFF can precede the current arm's takeoff timestamp in vehicle_status.
            if lift < arm:
                self.pending_arm = arm
                return
        elif lift < arm:
            self._expire()
            return
        event = dict(system_id=source[0], component_id=source[1], arm=arm, lift=lift, counter=counter)
        if self.saved:
            if self.saved['event'] is None and self.verified:
                # A late native confirmation can strengthen only the same ground fix.
                if 0 < lift / 1000 - self.saved['reference']['source_time_boot_ms'] <= MAX_GAP * 1000:
                    self.saved = dict(self.saved, event=event)
                    self.transition = None
                    self.write = self.writer.submit(_save, self.directory, self.path, self.saved)
                    return
            if (self.saved['event'] != event or boot < self.saved['boot_ms']
                    or (not self.verified and boot == self.saved['boot_ms'])
                    or abs((now - self.saved['monotonic']) - (boot - self.saved['boot_ms']) / 1000) > MAX_GAP):
                self._expire()
                return
        else:
            fix = next((f for f in reversed(self.ground)
                        if 0 < lift / 1000 - f['source_time_boot_ms'] <= MAX_GAP * 1000), None)
            if not fix and self._home_matches(event):
                fix = self.arm_fix
            if (not fix or not self.transition or self.state == 4
                    or (self.motion_ms is not None and lift >= self.motion_ms * 1000)
                    or abs(lift / 1000 - self.transition[0]) > MAX_GAP * 1000):
                self._expire()
                return
            self._capture(fix, source, now, boot, event)
        self.verified = True

    def _home_matches(self, event):
        return (event and self.arm_home and event['arm'] <= self.arm_home['time_usec'] < event['lift']
                and self.arm_fix['source_time_boot_ms'] * 1000 < event['lift'])

    def _capture(self, fix, source, now, boot, event):
        origin = 'GLOBAL_POSITION_INT'
        if self._home_matches(event):
            # Keep ground MSL separate from the horizontal Home target.
            origin = 'HOME_POSITION'
            fix = dict(fix, latitude=self.arm_home['latitude'], longitude=self.arm_home['longitude'],
                       home=self.arm_home, altitude_source='GLOBAL_POSITION_INT')
        LOG.info("Recording launch for aircraft %s from %s", self.owner['hw_id'], origin)
        reference = dict(**fix, hw_id=self.owner['hw_id'], system_id=source[0], component_id=source[1],
                         flight_id=uuid4().hex, boot_epoch=self.boot_epoch, source=origin,
                         datum='MSL', airborne_at_ms=self.transition[1])
        self.saved = dict(owner=self.owner, event=event, monotonic=now, boot_ms=boot, reference=reference)
        self.write = self.writer.submit(_save, self.directory, self.path, self.saved)
        self.ground.clear()
        self.anchor = None
        if event is not None:
            self.transition = None
        self.verified = True
