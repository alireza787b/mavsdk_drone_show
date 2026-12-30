"""Recoverable motion acquisition; flight authority and sample admission stay local.

HTTP fallback runs independently of bounded WebSocket probes. Only an accepted,
advancing motion sample makes a stream healthy; TCP/Pong/error traffic cannot.
"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
import random
import time
from dataclasses import dataclass
from typing import Callable

import aiohttp

from src.drone_api_routes import DRONE_SWARM_STATE_ROUTE, DRONE_WS_SWARM_STATE_ROUTE
from src.endpoint_paths import EndpointPaths, EndpointUnavailable, matches_payload, verified_read
from src.network_address import host_address
from smart_swarm_src.leader_relay import RelayRecovery
from smart_swarm_src.path_quality import PathQualityPolicy, compare_paths, motion_frame_key


@dataclass(frozen=True)
class LeaderTransportPolicy:
    port: int
    poll_interval: float
    request_timeout: float
    connect_timeout: float
    sample_idle_timeout: float
    backoff_initial: float
    backoff_max: float
    stream_enabled: bool = True
    http_enabled: bool = True
    quality_probe_enabled: bool = True


class LeaderStateSupervisor:
    """One target generation, two acquisition paths, no flight-command retries.

    ``apply_sample`` is synchronous and returns true only when native motion
    validation and ordering have accepted the sample. The target callback and
    change event belong to the same asyncio loop as assignment changes.
    """

    def __init__(self, current_target: Callable, target_changed: asyncio.Event,
                 apply_sample: Callable, policy: LeaderTransportPolicy, *, client=None, observe=None,
                 endpoint_policy=None, validate_sample=None, follower_id=None, use_local_ned=None,
                 relay_session=None, relay_grants=()):
        self.current_target = current_target
        self.target_changed = target_changed
        self.apply_sample = apply_sample
        self.policy = policy
        self.client = client
        self.observe = observe
        self.endpoint_policy = endpoint_policy
        self.validate_sample = validate_sample
        self.follower_id = follower_id
        self.relay_session, self.relay_grants = relay_session, relay_grants
        self._relay = None
        self.use_local_ned = use_local_ned or (lambda _sample: False)
        self._elective_address = None
        self._stream_address = None
        self._serving_boot = None
        self._retired_boots = deque(maxlen=16)
        self._arrivals = {"primary": {}, "backup": {}}
        self._quality_policy = PathQualityPolicy()
        self.logger = logging.getLogger(__name__)

    def _record(self, target, reason):
        if self.observe is not None and target == self.current_target():
            self.observe(reason)

    def _approval(self, target):
        return self.endpoint_policy(target[1]) if self.endpoint_policy is not None and target[2] else None

    def _path_current(self, target, paths):
        return target == self.current_target() and self._approval(target) == (paths.policy if paths else None)

    def _url(self, scheme, address, route):
        host = host_address(address)
        return f"{scheme}://{'[' + host + ']' if ':' in host else host}:{self.policy.port}{route}"

    def _offer(self, target, data, source, paths=None, address=None):
        # A response can outlive a role/IP change. Fence immediately before the
        # synchronous admission callback, including changes to the same hw_id/IP.
        if not self._path_current(target, paths):
            return False
        if not isinstance(data, dict) or data.get("error"):
            self._record(target, "malformed_sample")
            return False
        if paths is not None and not matches_payload(paths.policy, data):
            self._record(target, "identity_mismatch")
            return False
        boot = data.get('process_boot_id')
        if paths is not None and boot in self._retired_boots:
            self._record(target, "retired_process")
            return False
        try:
            if source == "http-relay":
                return bool(self._relay and self.apply_sample(data, source))
            if self._relay and not self._relay.direct_ready(data, address):
                return False
            accepted = bool(self.apply_sample(data, source))
            if accepted and paths is not None:
                key = motion_frame_key(data, use_local_ned=bool(self.use_local_ned(data)))
                if key is not None and address in (paths.policy.primary_ip, paths.policy.backup_ip):
                    arrivals = self._arrivals["primary" if address == paths.policy.primary_ip else "backup"]
                    arrivals.setdefault(key, time.monotonic())
                    if len(arrivals) > 512:
                        for old_key, _ in sorted(arrivals.items(), key=lambda item: item[1])[:128]:
                            arrivals.pop(old_key, None)
                if self._serving_boot is not None and boot != self._serving_boot:
                    self._retired_boots.append(self._serving_boot)
                self._serving_boot = boot
                previous = paths.active_address
                now = time.monotonic()
                paths.accepted(address, now, recheck_after=self.policy.backoff_max)
                if paths.requested_address == address:
                    paths.requested_address = None
                from_relay = self._relay and self._relay.via
                if self._relay:
                    self._relay.direct_accepted(data)
                if previous != address or from_relay:
                    self._record(target, "path_" + paths.observation('leader')['path'])
            return accepted
        except (ValueError, TypeError, KeyError, OverflowError):
            self._record(target, "malformed_sample")
            self.logger.debug("Malformed leader motion sample via %s", source, exc_info=True)
            return False

    async def _wait_target_changed(self, target, approval=None):
        delay = self.policy.backoff_max if self.endpoint_policy is not None and target[2] else None
        while target == self.current_target() and self._approval(target) == approval:
            try:
                async with asyncio.timeout(delay):
                    await self.target_changed.wait()
            except asyncio.TimeoutError:
                continue
            self.target_changed.clear()

    async def _read_approved(self, address, remaining, approved):
        try:
            async with self.client.get(self._url('http', address, DRONE_SWARM_STATE_ROUTE), allow_redirects=False,
                                       timeout=aiohttp.ClientTimeout(total=remaining)) as response:
                if 300 <= response.status < 400:
                    raise EndpointUnavailable('Leader state redirected outside the approved address')
                response.raise_for_status()
                data = await response.json()
            if not matches_payload(approved, data) or data.get('error'):
                raise EndpointUnavailable('Leader state did not verify as the approved aircraft')
            return data
        except aiohttp.ClientResponseError as exc:
            if exc.status in (401, 403):
                raise
            raise EndpointUnavailable('Leader read unavailable') from exc
        except (aiohttp.ClientError, ValueError, TypeError) as exc:
            raise EndpointUnavailable('Leader read unavailable') from exc

    async def _read_paths(self, target, paths, recovering):
        primary = paths.policy.primary_ip
        deadline = time.monotonic() + self.policy.request_timeout

        def current(_):
            stream = self._stream_address
            expected = paths.policy.backup_ip if recovering else None
            return stream == expected and self._path_current(target, paths)

        if recovering:
            # Elective choices reverse only on equivalent application evidence.
            # Loss of the active stream still enables normal failure fallback.
            if self.policy.quality_probe_enabled and self._elective_address == paths.policy.backup_ip:
                return
            accepted = False
            observed = False
            try:
                async with asyncio.timeout(self.policy.request_timeout):
                    data = await self._read_approved(primary, self.policy.request_timeout, paths.policy)
                if current(paths.policy) and time.monotonic() < deadline:
                    # A standby read must not mutate native motion, boot tracking
                    # or freshness until recovery has actually been confirmed.
                    stamp = data.get('local_position_timestamp_ms' if self.use_local_ned(data)
                                     else 'global_position_timestamp_ms')
                    if (matches_payload(paths.policy, data)
                            and data.get('process_boot_id') not in self._retired_boots
                            and type(stamp) in (int, float) and stamp > 0
                            and (self.validate_sample is None or self.validate_sample(data))):
                        observed = True
                        if paths.confirm_preferred((data['process_boot_id'], stamp), time.monotonic(),
                                                   recheck_after=self.policy.backoff_max):
                            accepted = self._offer(target, data, 'http-fallback', paths, primary)
            finally:
                if not accepted and not observed and current(paths.policy):
                    paths.failed(primary, time.monotonic(), recheck_after=self.policy.backoff_max)
            return

        def admit(address, data):
            if self._offer(target, data, 'http-fallback', paths, address):
                return True
            now = time.monotonic()
            if paths.recent(address, now, self.policy.sample_idle_timeout):
                return True  # A duplicate between native updates needs no second read.
            paths.failed(address, now, recheck_after=self.policy.backoff_max)
            return False

        await verified_read(paths, lambda ip, budget: self._read_approved(ip, budget, paths.policy),
            deadline=deadline, current=current, recheck_after=self.policy.backoff_max, admit=admit)

    def _probe_stagger(self):
        # Consumer identity, not the common leader, spreads a reconnect wave.
        import hashlib
        identity = str(self.follower_id) if self.follower_id is not None else str(id(self))
        fraction = int.from_bytes(hashlib.blake2s(identity.encode(), digest_size=4).digest(), 'big') / 2**32
        return fraction * 30.0

    async def _observe_candidate(self, target, paths):
        incumbent = paths.active_address or self._stream_address
        if (not incumbent or time.monotonic() < paths.quality_hold_until
                or self._stream_address != incumbent or not self._path_current(target, paths)):
            return
        candidate = paths.policy.backup_ip if incumbent == paths.policy.primary_ip else paths.policy.primary_ip
        if not candidate:
            return
        websocket = None
        try:
            async with asyncio.timeout(self.policy.connect_timeout):
                websocket = await self.client.ws_connect(self._url('ws', candidate, DRONE_WS_SWARM_STATE_ROUTE), heartbeat=15)
            started = time.monotonic()
            deadline = started + 3.0
            arrivals = {}
            while time.monotonic() < deadline:
                try:
                    async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                        frame = await websocket.receive()
                except asyncio.TimeoutError:
                    break  # Completing the observation window is normal.
                if frame.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    return
                if frame.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = frame.json()
                if (not self._path_current(target, paths) or not matches_payload(paths.policy, data)
                        or data.get('process_boot_id') in self._retired_boots
                        or self.validate_sample is not None and not self.validate_sample(data)):
                    continue
                key = motion_frame_key(data, use_local_ned=bool(self.use_local_ned(data)))
                if key is not None:
                    arrivals.setdefault(key, time.monotonic())
            history = self._arrivals['primary' if incumbent == paths.policy.primary_ip else 'backup']
            incumbent_arrivals = {key: at for key, at in history.items() if started <= at <= deadline}
            result = compare_paths(incumbent_arrivals, arrivals, policy=self._quality_policy,
                                   window=(started, deadline))
            self._record(target, 'path_quality_' + result['reason'])
            if not result['qualified']:
                return
            # The incumbent stays open until a new admissible candidate sample
            # is actually committed. Continue candidate acquisition during the
            # replacement watcher's bounded connection/readback interval.
            handoff_deadline = time.monotonic() + 2 * self.policy.connect_timeout
            committed = False
            while time.monotonic() < handoff_deadline and self._path_current(target, paths):
                if committed and self._stream_address == candidate:
                    return
                try:
                    async with asyncio.timeout(max(0.001, handoff_deadline - time.monotonic())):
                        frame = await websocket.receive()
                except asyncio.TimeoutError:
                    return
                if frame.type != aiohttp.WSMsgType.TEXT:
                    continue
                if self._offer(target, frame.json(), 'ws', paths, candidate) and not committed:
                    committed = True
                    self._elective_address = candidate
                    paths.requested_address = candidate
                    paths.quality_hold_until = time.monotonic() + 30.0
                    self._record(target, 'path_quality_committed')
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
            self._record(target, 'path_quality_unavailable')
        finally:
            if websocket is not None:
                try:
                    async with asyncio.timeout(min(1.0, self.policy.connect_timeout)):
                        await websocket.close()
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass

    async def _quality_probe(self, target, paths):
        await asyncio.sleep(self._probe_stagger())
        while True:
            await asyncio.sleep(30.0)
            await self._observe_candidate(target, paths)

    async def _http(self, target, fallback_needed, paths=None):
        url = self._url('http', target[2], DRONE_SWARM_STATE_ROUTE)
        timeout = aiohttp.ClientTimeout(total=self.policy.request_timeout)
        while True:
            await fallback_needed.wait()
            recovering = paths is not None and self._stream_address == paths.policy.backup_ip
            if recovering and (paths.active_address == paths.policy.primary_ip
                               or time.monotonic() < paths.preferred_retry_at):
                await asyncio.sleep(self.policy.poll_interval)
                continue
            self._record(target, "fallback_attempt")
            started = asyncio.get_running_loop().time()
            try:
                if paths is None:
                    async with self.client.get(url, timeout=timeout) as response:
                        response.raise_for_status()
                        data = await response.json()
                    self._offer(target, data, "http-fallback")
                else:
                    await self._read_paths(target, paths, recovering)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
                self._record(target, "http_" + type(exc).__name__)
                self.logger.debug("Leader HTTP fallback unavailable", exc_info=True)
            # Probe duration/backoff never inserts a hole into HTTP acquisition.
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0.0, self.policy.poll_interval - elapsed))

    async def _watch(self, target, fallback_needed, paths=None):
        backoff = self.policy.backoff_initial
        unavailable = False
        while True:
            websocket = None
            switching_to_preferred = False
            address = (paths.requested_address if paths is not None and paths.requested_address
                       else paths.candidates()[0] if paths is not None else target[2])
            if (paths and not paths.requested_address
                    and paths.recent(paths.policy.backup_ip, time.monotonic(), self.policy.sample_idle_timeout)):
                address = paths.policy.backup_ip
            url = self._url('ws', address, DRONE_WS_SWARM_STATE_ROUTE)
            try:
                # sock_connect alone does not bound an HTTP upgrade handshake.
                async with asyncio.timeout(self.policy.connect_timeout):
                    websocket = await self.client.ws_connect(url, heartbeat=15)
                deadline = asyncio.get_running_loop().time() + self.policy.sample_idle_timeout
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError("No advancing valid leader motion")
                    async with asyncio.timeout(remaining):
                        message = await websocket.receive()
                    if not self._path_current(target, paths):
                        return
                    if paths is not None and paths.requested_address and paths.requested_address != address:
                        switching_to_preferred = True
                        break
                    if (paths is not None and self._stream_address == address == paths.policy.backup_ip
                            and paths.active_address == paths.policy.primary_ip):
                        switching_to_preferred = True
                        break
                    if message.type == aiohttp.WSMsgType.TEXT:
                        if self._offer(target, message.json(), "ws", paths, address):
                            self._stream_address = address
                            deadline = asyncio.get_running_loop().time() + self.policy.sample_idle_timeout
                            if paths is None or address == paths.policy.primary_ip:
                                fallback_needed.clear()
                            else:
                                # Keep the backup publishing while HTTP checks preferred recovery at the existing backoff cadence.
                                fallback_needed.set()
                            backoff = self.policy.backoff_initial
                            if unavailable:
                                self.logger.info("Leader motion stream recovered")
                                unavailable = False
                    elif message.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED,
                                          aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSE):
                        raise RuntimeError("Leader motion stream closed")
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, RuntimeError) as exc:
                if paths is not None and not self.policy.http_enabled:
                    paths.failed(address, time.monotonic(), recheck_after=self.policy.backoff_max)
                self._record(target, "ws_" + type(exc).__name__)
                if not unavailable:
                    self.logger.warning("Leader motion stream unavailable; using HTTP fallback when enabled")
                unavailable = True
            finally:
                self._stream_address = None
                fallback_needed.set()
                if websocket is not None:
                    try:
                        async with asyncio.timeout(min(1.0, self.policy.connect_timeout)):
                            await websocket.close()
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
            if switching_to_preferred:
                continue
            await asyncio.sleep(random.uniform(backoff / 2, backoff))
            backoff = min(self.policy.backoff_max, backoff * 2)

    async def run(self):
        owned = self.client is None
        if owned:
            # WebSocket upgrades follow redirects unless the request is stopped here.
            async def reject_redirect(*_):
                raise aiohttp.ClientConnectionError("Unexpected leader redirect")

            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(reject_redirect)
            self.client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None), trace_configs=[trace])
        previous_target = None
        try:
            while True:
                self.target_changed.clear()
                target = self.current_target()
                if target != previous_target:
                    self._serving_boot = None
                    self._retired_boots.clear()
                    self._elective_address = None
                    self._arrivals = {"primary": {}, "backup": {}}
                    previous_target = target
                if not target[2]:
                    await self._wait_target_changed(target)
                    continue
                fallback_needed = asyncio.Event()
                fallback_needed.set()
                approved = self._approval(target)
                if approved is not None and (approved.hw_id != str(target[1]) or approved.primary_ip != target[2]):
                    await self._wait_target_changed(target, approved)
                    continue
                paths = EndpointPaths(approved) if approved is not None else None
                tasks = [asyncio.create_task(self._wait_target_changed(target, approved))]
                self._relay = None
                if paths and self.policy.http_enabled and self.relay_session and self.validate_sample:
                    grants = [g for g in self.relay_grants if g.follower == str(self.follower_id)
                              and g.leader == str(target[1])]
                    if grants:
                        self._relay = RelayRecovery(self, target, paths, self.relay_session, grants)
                        tasks.extend(asyncio.create_task(self._relay.poll(grant)) for grant in grants)
                if self.policy.stream_enabled:
                    tasks.append(asyncio.create_task(self._watch(target, fallback_needed, paths)))
                if paths is not None and self.policy.stream_enabled and self.policy.quality_probe_enabled:
                    tasks.append(asyncio.create_task(self._quality_probe(target, paths)))
                if self.policy.http_enabled:
                    tasks.append(asyncio.create_task(self._http(target, fallback_needed, paths)))
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if owned:
                await self.client.close()
                self.client = None
