"""One supervisory state owner per aircraft, with bounded stream/HTTP recovery.

The node's state WebSocket is preferred only after a valid, identity-matching
sample. HTTP remains sequential and independent while a stream is connecting,
unsupported or silent. Transport receipt never rewrites native sample clocks.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import random
import time

import aiohttp
import httpx

from mds_logging import get_logger
from px4_preflight_relay import Px4PreflightRelay, monotonic_ms
from src.drone_api_routes import DRONE_STATE_ROUTE, DRONE_WS_STATE_ROUTE
from src.endpoint_paths import EndpointChanged, EndpointPaths, EndpointUnavailable, matches_payload, verified_read


logger = get_logger('telemetry')


class _InvalidTelemetry(ValueError):
    pass


class _OlderTelemetry(_InvalidTelemetry):
    pass


def _identity(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    return str(int(text)) if text.isdecimal() else text or None


def index_telemetry_targets(drones):
    return {_identity(drone['hw_id']): drone for drone in drones}


def _valid_sample(data, expected_hw_id, *, stream):
    if not isinstance(data, dict) or not data or 'error' in data:
        raise _InvalidTelemetry('Drone telemetry must be a state object, not an error receipt')
    identity = data.get('hw_id', data.get('hw_ID'))
    if identity is None:
        # Older HTTP nodes omitted hw_id. Keep their configured endpoint binding,
        # but do not promote an unidentified WebSocket to the primary transport.
        if stream or 'hw_id' in data or 'hw_ID' in data:
            raise _InvalidTelemetry('Drone telemetry hardware identity is missing')
    elif _identity(identity) != _identity(expected_hw_id):
        raise _InvalidTelemetry(f'Drone telemetry hardware identity does not match H{expected_hw_id}')
    _source_time(data)
    return data


def _source_time(data):
    for name in ('update_time', 'timestamp'):
        value = data.get(name)
        if isinstance(value, bool):
            continue
        try:
            timestamp = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(timestamp) and timestamp > 0:
            return timestamp * 1000 if timestamp < 1_000_000_000_000 else timestamp
    raise _InvalidTelemetry('Drone telemetry has no valid sample timestamp')


@dataclass
class _PeerState:
    px4: Px4PreflightRelay = field(default_factory=Px4PreflightRelay)
    stream_valid: bool = False
    stream_revision: int = 0
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    paths: EndpointPaths | None = None
    stream_address: str | None = None
    source_boot: str | None = None
    source_stamp: tuple = (0, 0)
    retired_boots: deque = field(default_factory=lambda: deque(maxlen=16))

    def verify_source(self, data):
        if self.paths is None:
            return
        if not matches_payload(self.paths.policy, data):
            raise _InvalidTelemetry('Drone telemetry did not verify as this enrolled aircraft')
        node_tick = data.get('px4_node_monotonic_ms')
        stamp = (_source_time(data), node_tick if type(node_tick) is int else 0)
        boot = data['process_boot_id']
        if (boot in self.retired_boots or stamp <= self.source_stamp
                or (boot != self.source_boot and stamp[0] <= self.source_stamp[0])):
            raise _OlderTelemetry('Drone telemetry source has not advanced')
        return stamp

    def accept_source(self, data, address, *, recheck_after):
        data.pop('connection', None)
        if self.paths is None:
            return
        stamp = self.verify_source(data)
        boot = data['process_boot_id']
        if self.source_boot is not None and boot != self.source_boot:
            self.retired_boots.append(self.source_boot)
        self.source_boot = boot
        self.source_stamp = stamp
        self.paths.accepted(address, time.monotonic(), recheck_after=recheck_after)
        data['connection'] = {**self.paths.observation('telemetry'), 'observed_at_ms': time.time_ns() // 1_000_000}


class FleetTelemetryPoller:
    def __init__(self, params, targets, publish, *, client=None, ws_connect=None,
                 policy_lookup=None, policy_snapshot=None):
        self.params, self.targets, self.publish = params, targets, publish
        self.client = client
        self.limit = max(1, int(getattr(params, 'GCS_FLEET_RPC_CONCURRENCY', 48)))
        self.slots = asyncio.Semaphore(self.limit)
        # Handshake attempts must not occupy the HTTP pool or hold capacity for
        # the lifetime of a connected stream. Active sockets are roster-bounded.
        self.probes = asyncio.Semaphore(self.limit)
        self.interval = max(0.01, float(params.telem_poll_interval))
        self.request_timeout = float(params.GCS_TELEMETRY_REQUEST_TIMEOUT_SEC)
        self.connect_timeout = max(0.01, float(getattr(params, 'GCS_TELEMETRY_WS_CONNECT_TIMEOUT_SEC', 2.0)))
        self.idle_timeout = max(0.01, float(getattr(params, 'GCS_TELEMETRY_WS_IDLE_TIMEOUT_SEC', 3.0)))
        self.ws_connect = ws_connect
        self.policy_lookup = policy_lookup
        self.policy_snapshot = policy_snapshot

    def _targets_by_id(self):
        targets = self.targets()
        return targets if isinstance(targets, Mapping) else index_telemetry_targets(targets)

    def current(self):
        policies = self.policy_snapshot() if self.policy_snapshot else None
        current = {}
        for hw_id, drone in self._targets_by_id().items():
            key = (hw_id, drone['ip'])
            if policies is None:
                policy = self.policy_lookup(*key) if self.policy_lookup else None
            else:
                policy = policies.get(hw_id)
                if policy is not None and policy.primary_ip != key[1]:
                    policy = None
            current[(*key, policy.revision) if policy else key] = drone
        return current

    def _current_target(self, key, *, expected_policy=None):
        hw_id, ip = key[:2]
        drone = self._targets_by_id().get(hw_id)
        if drone is None or drone['ip'] != ip:
            return None
        policy = self.policy_lookup(hw_id, ip) if self.policy_lookup else None
        revision = key[2] if len(key) == 3 else None
        if ((policy.revision if policy else None) != revision
                or (expected_policy is not None and policy != expected_policy)):
            return None
        return drone

    def _current_policy(self, key, policy):
        return self._current_target(key, expected_policy=policy) is not None

    def _publish(self, key, data, error=None):
        # A removed/reassigned endpoint's late reply cannot overwrite its
        # replacement. Resolve mutable slot/config metadata at publication time.
        current = self._current_target(key)
        if current is not None:
            self.publish(current, data, error)

    def _retry_delay(self, failures, *, base=None):
        delay = min(30.0, (self.interval if base is None else base) * 2 ** min(failures, 5))
        return min(30.0, delay * random.uniform(0.8, 1.2))

    @staticmethod
    async def _wait_for_change(state, delay=None):
        try:
            async with asyncio.timeout(delay):
                await state.changed.wait()
        except asyncio.TimeoutError:
            pass
        finally:
            state.changed.clear()

    async def _read_http(self, address, key, state, timeout):
        known_revisions = {item[0] for item in state.px4.details.values()}
        options = {"headers": {"X-MDS-PX4-Revisions": ",".join(sorted(known_revisions))}} if known_revisions else {}
        host = f'[{address}]' if ':' in address else address
        try:
            async with asyncio.timeout(timeout):
                response = await self.client.get(f"http://{host}:{self.params.drone_api_port}{DRONE_STATE_ROUTE}",
                                                 timeout=timeout, **options)
            response.raise_for_status()
            data = _valid_sample(response.json(), key[0], stream=False)
            if state.paths and not matches_payload(state.paths.policy, data):
                raise _InvalidTelemetry('Drone telemetry did not verify as this enrolled aircraft')
            return data
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            if state.paths is None or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403)):
                raise
            raise EndpointUnavailable(str(exc)) from exc

    async def _http_worker(self, key, drone, state):
        failures = 0
        paths = state.paths
        while self._current_target(key) is not None:
            recovering = bool(paths and state.stream_valid and state.stream_address == paths.policy.backup_ip)
            if state.stream_valid:
                failures = 0
                delay = paths.preferred_retry_at - time.monotonic() if recovering else None
                if delay is None or delay > 0:
                    await self._wait_for_change(state, delay)
                    continue
            data, error = None, None
            revision = state.stream_revision
            address = drone['ip']
            recheck_after = self._retry_delay(max(1, failures), base=1.0) if paths else 0

            def fallback_superseded():
                if recovering:
                    return not state.stream_valid or state.stream_address != paths.policy.backup_ip
                return state.stream_valid or revision != state.stream_revision

            def admit(candidate, sample):
                now = time.monotonic()
                try:
                    if (candidate == paths.policy.primary_ip
                            and (recovering or paths.recent(paths.policy.backup_ip, now, self.idle_timeout))
                            and not paths.confirm_preferred(state.verify_source(sample), now, recheck_after=recheck_after)):
                        return False
                    state.accept_source(sample, candidate, recheck_after=recheck_after)
                except _OlderTelemetry:
                    if recovering or paths.recent(candidate, now, self.idle_timeout):
                        raise
                    paths.failed(candidate, now, recheck_after=recheck_after)
                    return False
                return True

            try:
                async with self.slots:
                    if fallback_superseded():
                        continue
                    started_ms = monotonic_ms()
                    if paths is None:
                        data = await self._read_http(address, key, state, self.request_timeout)
                        state.accept_source(data, address, recheck_after=recheck_after)
                    elif recovering:
                        data = await self._read_http(address, key, state, self.request_timeout)
                        if fallback_superseded() or not self._current_policy(key, paths.policy):
                            raise EndpointChanged('Aircraft connection changed during the request')
                        if not admit(address, data):
                            continue
                    else:
                        address, data = await verified_read(
                            paths, lambda candidate, budget: self._read_http(candidate, key, state, budget),
                            deadline=time.monotonic() + self.request_timeout, recheck_after=recheck_after,
                            current=lambda policy: not fallback_superseded() and self._current_policy(key, policy),
                            admit=admit,
                        )
                    if fallback_superseded():
                        continue
                failures = 0
            except EndpointChanged:
                continue
            except _OlderTelemetry:
                # An unchanged sample can arrive between native updates. It
                # proves neither a path outage nor a new useful observation.
                if recovering:
                    paths.failed(address, time.monotonic(), recheck_after=recheck_after)
                await self._wait_for_change(state, self.interval)
                continue
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                failures += 1
                data = None
                error = f'Unable to obtain valid drone telemetry: {exc or type(exc).__name__}'
                if recovering:
                    # An optional preferred probe never withdraws the live backup.
                    paths.failed(address, time.monotonic(), recheck_after=recheck_after)
                    continue
            # A fallback started before stream takeover may finish later. It
            # cannot overwrite either a newer stream sample or its failure state.
            if fallback_superseded():
                failures = 0
                continue
            if data is not None:
                if recovering:
                    state.stream_valid = False
                    state.changed.set()
                state.px4.update(data, earliest_send_ms=started_ms, received_ms=monotonic_ms())
                cache = state.px4.snapshot()
                if cache:
                    data['_px4_preflight_cache'] = cache
            self._publish(key, data, error)
            await self._wait_for_change(state, self.interval if not failures else self._retry_delay(failures))

    async def _stream_worker(self, key, drone, state):
        failures = 0
        last_issue = None
        loop = asyncio.get_running_loop()
        while self._current_target(key) is not None:
            socket = None
            retry_delay = None
            paths = state.paths
            address = paths.candidates()[0] if paths else drone['ip']
            if paths and paths.recent(paths.policy.backup_ip, time.monotonic(), self.idle_timeout):
                address = paths.policy.backup_ip
            host = f'[{address}]' if ':' in address else address
            try:
                # Keep the handshake in the worker task. A separate wait_for
                # task can consume a concurrent cancellation and strand a peer.
                async with self.probes, asyncio.timeout(self.connect_timeout):
                    connection_started = monotonic_ms()
                    socket = await self.ws_connect(
                        f"http://{host}:{self.params.drone_api_port}{DRONE_WS_STATE_ROUTE}?px4_reports=1",
                        max_msg_size=1024 * 1024,
                    )
                deadline = loop.time() + self.idle_timeout
                clock_sample = None
                while self._current_target(key) is not None:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise TimeoutError('No valid drone state before stream idle deadline')
                    try:
                        async with asyncio.timeout(remaining):
                            payload = await socket.receive_json()
                    except ValueError:
                        # Bad JSON/frames do not keep an otherwise dead stream
                        # alive. Only accepted state moves the valid-data clock.
                        continue
                    except TypeError as exc:
                        raise _InvalidTelemetry('Drone state stream closed without a state sample') from exc
                    if state.stream_address == address and not state.stream_valid:
                        # Preferred HTTP supplied a useful sample before retiring the backup stream.
                        retry_delay = 0
                        break
                    if paths is not None and not self._current_policy(key, paths.policy):
                        break
                    received = monotonic_ms()
                    if isinstance(payload, dict) and payload.get('type') == 'px4_clock':
                        node_ms = payload.get('monotonic_ms')
                        if clock_sample is None and type(node_ms) is int:
                            clock_sample = node_ms
                        continue
                    data = _valid_sample(payload, key[0], stream=True)
                    try:
                        recheck_after = self._retry_delay(1, base=1.0) if paths else 0
                        state.accept_source(data, address, recheck_after=recheck_after)
                    except _OlderTelemetry:
                        continue
                    sent_ms = data.get('px4_node_monotonic_ms')
                    lower_bound = None
                    if clock_sample is not None and type(sent_ms) is int and sent_ms >= clock_sample:
                        elapsed = sent_ms - clock_sample
                        # Allow 1000 ppm drift between the two monotonic clocks.
                        lower_bound = connection_started + elapsed - (elapsed // 1000 + 2)
                        if lower_bound > received:
                            lower_bound = None
                    state.px4.update(data, earliest_send_ms=lower_bound, received_ms=received)
                    cache = state.px4.snapshot()
                    if cache:
                        data['_px4_preflight_cache'] = cache
                    deadline = loop.time() + self.idle_timeout
                    failures = 0
                    last_issue = None
                    state.stream_revision += 1
                    state.stream_valid = True
                    state.stream_address = address
                    state.changed.set()
                    self._publish(key, data)
                    if clock_sample is not None and received - connection_started >= 240_000:
                        retry_delay = 0
                        break
            except (aiohttp.ClientError, OSError, TimeoutError, _InvalidTelemetry) as exc:
                failures += 1
                # HTTP-only old companions need bounded capability probes, not
                # a tight handshake/error loop. HTTP continues independently.
                if isinstance(exc, aiohttp.WSServerHandshakeError) and exc.status in (404, 405, 426):
                    retry_delay = 30.0
                issue = f'{type(exc).__name__}: {exc}'
                if issue != last_issue:
                    report = logger.warning if isinstance(exc, _InvalidTelemetry) else logger.debug
                    report('H%s state stream unavailable; HTTP fallback remains active: %s', key[0], issue)
                    last_issue = issue
            finally:
                state.stream_valid = False
                state.stream_address = None
                state.changed.set()
                if socket is not None:
                    try:
                        async with asyncio.timeout(1.0):
                            await socket.close()
                    except (aiohttp.ClientError, OSError, TimeoutError):
                        pass
            if self._current_target(key) is None:
                return
            await asyncio.sleep(retry_delay if retry_delay is not None else self._retry_delay(failures, base=1.0))

    async def _worker(self, key, drone):
        policy = self.policy_lookup(*key[:2]) if len(key) == 3 else None
        if len(key) == 3 and (policy is None or policy.revision != key[2]):
            return
        state = _PeerState(paths=EndpointPaths(policy) if policy else None)
        tasks = [asyncio.create_task(self._stream_worker(key, drone, state)),
                 asyncio.create_task(self._http_worker(key, drone, state))]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self):
        workers = {}
        owned = self.client is None
        ws_session = None
        if owned:
            self.client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=self.limit, max_keepalive_connections=self.limit),
                trust_env=False,
            )
        if self.ws_connect is None:
            # One socket per configured aircraft, with separately bounded probe
            # concurrency. A permanent connection must not exhaust a global
            # connector limit and prevent the remainder of a 100+ fleet joining.
            ws_session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), trust_env=False)
            self.ws_connect = ws_session.ws_connect
        try:
            while True:
                targets = self.current()
                removed = [key for key in workers if key not in targets]
                for key in removed:
                    workers[key].cancel()
                if removed:
                    await asyncio.gather(*(workers.pop(key) for key in removed), return_exceptions=True)
                for key, drone in targets.items():
                    if key not in workers:
                        workers[key] = asyncio.create_task(self._worker(key, drone))
                    elif workers[key].done():
                        # Surface programmer/callback failures rather than
                        # silently abandoning an aircraft's monitoring task.
                        workers[key].result()
                        workers[key] = asyncio.create_task(self._worker(key, drone))
                await asyncio.sleep(min(0.25, self.interval))
        finally:
            for task in workers.values():
                task.cancel()
            await asyncio.gather(*workers.values(), return_exceptions=True)
            if ws_session is not None:
                await ws_session.close()
                self.ws_connect = None
            if owned:
                await self.client.aclose()
                self.client = None
