"""Authenticated standby reads. The direct supervisor still owns motion admission."""
from __future__ import annotations

import asyncio
import time

import aiohttp

from src.gcs_auth_client import gcs_api_url, gcs_auth_headers
from src.swarm_observation import OBSERVATION_ROUTE, observation_url, read_observation
from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC
from smart_swarm_src.motion_state_validity import validate_recovery_source_activity


def source_identity(sample):
    return {field: sample.get(field) for field in (
        "process_boot_id", "session_id", "runtime_id", "applied_revision", "source_frame",
    )}


class RelayRecovery:
    """One direct baseline per approved target. No relay-only Start or leader change."""

    def __init__(self, owner, target, paths, session, grants):
        self.owner, self.target, self.paths = owner, target, paths
        self.session = session
        self.gcs_first = any(g.via == "gcs" for g in grants)
        self.baseline = None
        self.last_direct = self.last_relay = None
        self.via = None
        self.probes = {}
        self.gcs_headers = None

    def _motion_clock(self, data):
        field = "local_position_timestamp_ms" if self.owner.use_local_ned(data) else "global_position_timestamp_ms"
        return int(data[field]), int(data["attitude_timestamp_ms"])

    def _oldest_measurement(self, data):
        age = max(0, time.time_ns() // 1_000_000 - min(self._motion_clock(data)))
        return time.monotonic() - age / 1000

    def direct_accepted(self, data):
        identity = source_identity(data)
        self.baseline = identity if all(isinstance(item, str) and item for item in identity.values()) else None
        self.last_direct = self._oldest_measurement(data) if self.baseline else None
        self.via = None
        self.probes.clear()

    def direct_ready(self, data, address):
        if self.via is None or time.monotonic() - self.last_relay >= self.owner.policy.sample_idle_timeout:
            return True
        if not self.owner.validate_sample(data) or source_identity(data) != self.baseline:
            return False
        now = time.monotonic()
        previous = self.probes.get(address)
        current = self._motion_clock(data)
        if self._oldest_measurement(data) < self.last_relay:
            return False
        # A single intermittent packet cannot take over a healthy relay.
        if previous is None or now - previous[0] >= self.owner.policy.sample_idle_timeout:
            self.probes[address] = (now, current)
            return False
        return all(a > b for a, b in zip(current, previous[1]))

    def _needed(self, via):
        now = time.monotonic()
        delay = self.owner.policy.sample_idle_timeout / 2
        if self.gcs_first and via != "gcs" and self.via is None:
            delay += self.owner.policy.poll_interval
        if self.baseline is None or now - self.last_direct < delay:
            return False
        return (self.via is None or self.via == via
                or now - self.last_relay >= self.owner.policy.sample_idle_timeout / 2)

    def _address(self, via):
        if via == "gcs":
            return gcs_api_url(OBSERVATION_ROUTE), None
        peer = self.owner.endpoint_policy(via)
        leader = self.paths.policy
        if (not peer or peer.hw_id != via or peer.node_uuid == leader.node_uuid
                or peer.runtime_mode != leader.runtime_mode or peer.primary_ip in (leader.primary_ip, leader.backup_ip)):
            raise ValueError("Unapproved relay")
        return observation_url(peer.primary_ip, self.owner.policy.port), peer

    async def read(self, grant):
        if not self._needed(grant.via) or not self.owner._path_current(self.target, self.paths):
            return
        context = self.session()
        if context is None:
            return
        session, revision, *_ = context
        if revision != self.baseline["applied_revision"]:
            return
        route = self._address(grant.via)
        timeout = self.owner.policy.request_timeout
        deadline = time.monotonic() + timeout
        data = await read_observation(
            self.owner.client, route[0], grant, session=session, revision=revision,
            approval=self.paths.policy.revision, timeout=timeout,
            peer_uuid=route[1].node_uuid if route[1] else None,
            headers=self.gcs_headers if grant.via == "gcs" else {},
        )
        if (time.monotonic() >= deadline or not self._needed(grant.via)
                or self.session() != context or self._address(grant.via) != route
                or not isinstance(data, dict) or source_identity(data) != self.baseline):
            return
        activity = data.get("capture_activity")
        received = time.time_ns() // 1_000_000
        now = time.monotonic()
        # Forward a fresh landing or RTL observation so the local controller can stop immediately.
        if (not isinstance(activity, dict) or activity.get("swarm_active") is not True
                or activity.get("valid_for_ms", 0) <= max(0, received - data["emitted_at_ms"])
                or validate_recovery_source_activity(
                    dict(capture_activity=activity, activity_received_epoch_ms=received,
                         activity_received_monotonic=now),
                    now_monotonic=now, max_age_sec=MODE_OBSERVATION_TIMEOUT_SEC).code == "activity_unavailable"):
            self.owner._record(self.target, "relay_activity_unavailable")
            return
        if self.owner._offer(self.target, data, "http-relay", self.paths):
            if self.via != grant.via:
                self.owner._record(self.target, "path_gcs" if grant.via == "gcs" else "path_peer/" + grant.via)
            self.via = grant.via
            self.last_relay = self._oldest_measurement(data)

    async def poll(self, grant):
        while True:
            started = time.monotonic()
            try:
                if grant.via == "gcs" and self.gcs_headers is None:
                    self.gcs_headers = await asyncio.to_thread(gcs_auth_headers)
                await self.read(grant)
            except (aiohttp.ClientError, OSError, EOFError, ValueError, LookupError, TypeError, OverflowError):
                self.owner._record(self.target, "relay_unavailable")
            await asyncio.sleep(max(0, self.owner.policy.poll_interval - (time.monotonic() - started)))
