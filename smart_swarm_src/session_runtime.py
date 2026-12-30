"""Node session context and bounded role acknowledgements; no flight policy."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

import aiohttp

from smart_swarm_src.return_alignment import LocalSlot
from src.drone_api_routes import DRONE_STATE_ROUTE
from src.gcs_auth_client import gcs_auth_headers
from src.gcs_api_routes import GCS_COMMAND_REPORT_CAPABILITY_HEADER
from src.swarm_runtime_state import publish_swarm_follower_mode, swarm_reentry_allowed
from src.smart_swarm_contract import SmartSwarmSession


class SwarmSessionRuntime:
    def __init__(self, params, logger):
        self.params, self.logger = params, logger
        raw_fd = os.environ.pop("MDS_SWARM_CONTEXT_FD", None)
        context = {}
        if raw_fd is not None:
            with os.fdopen(int(raw_fd), "r") as stream:
                context = json.load(stream)
        fd = context.get("reentry_fd")
        self._reentry_file = os.fdopen(fd, "r+b", buffering=0) if fd is not None else None
        self._reentry_superseded = False
        self.command_id = context.get("command_id") or str(uuid.uuid4())
        self.runtime_id = str(uuid.uuid4())
        self.capability = context.get("capability")
        snapshot = context.get("session")
        self.snapshot = SmartSwarmSession.model_validate(snapshot) if snapshot else None
        self.return_observed_until = 0.0
        self.return_rejoin_until = 0.0
        self.return_id = None
        self.return_slot = None
        self.return_alignment_id = None
        self.return_landing_id = None
        self.return_hold_until = 0.0
        self._return_report_sent = -1.0
        self.sequence = 0
        self.phase = "ready"
        self.detail = ""
        self.last_report_error = None

    def allows_reentry(self):
        if self._reentry_file is not None and not self._reentry_superseded:
            self._reentry_superseded = (
                self._reentry_file.closed or not swarm_reentry_allowed(self._reentry_file.fileno())
            )
        return not self._reentry_superseded

    def publish_owned_mode(self, hw_id, follow, mode, observed_at):
        if self._reentry_file is not None and not self._reentry_file.closed:
            publish_swarm_follower_mode(self._reentry_file.fileno(), hw_id=hw_id, follow=follow,
                                        mode=mode, observed_at=observed_at)

    def close_reentry_context(self):
        if self._reentry_file is not None:
            self.publish_owned_mode(None, None, None, 0)
            self._reentry_file.close()

    def observe_return(self, result, sent):
        # Charge the entire round trip to the remaining window. An old response
        # can never extend a countdown already observed by this process.
        if sent <= self._return_report_sent:
            return
        self._return_report_sent = sent
        key = result.get("return_id")
        remaining = result.get("return_rejoin_ms")
        if (self.phase != "holding" or not key or not result.get("engage")
                or result.get("abort") or type(remaining) is not int or not 0 <= remaining <= 20000):
            # Revoke movement immediately. Preserve the fixed deadline and the
            # brief passive Hold handoff so native Land can still verify ownership.
            self.return_observed_until = 0.0
            return
        self.return_observed_until = sent + 4.0
        self.return_hold_until = sent + 8.0
        if key != self.return_id:
            self.return_id = key
            self.return_rejoin_until = 0.0
        if remaining:
            until = sent + remaining / 1000
            self.return_rejoin_until = min(self.return_rejoin_until or until, until)

    async def report(self, hw_id, follow, revision, *, applied_revision=None, version=None):
        if self.snapshot is None:
            return {"engage": True, "abort": False}  # legacy/manual diagnostic runner
        sent = time.monotonic()
        self.sequence += 1
        payload = {"command_id": self.command_id, "hw_id": str(hw_id),
                   "runtime_id": self.runtime_id,
                   "sequence": self.sequence, "role": "leader" if int(follow) == 0 else "follower",
                   "follow": str(follow), "revision": revision,
                   "phase": self.phase, "detail": self.detail[:500]}
        if applied_revision is not None:
            payload["applied_revision"] = applied_revision
        url = f"http://{self.params.GCS_IP}:{self.params.gcs_api_port}/api/v1/command-reports/swarm-runtime"
        headers = gcs_auth_headers({GCS_COMMAND_REPORT_CAPABILITY_HEADER: self.capability or ""})
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as client:
                async with client.post(url, json=payload, headers=headers) as response:
                    response.raise_for_status()
                    result = await response.json()
                if result.get("return_slot") and self.allows_reentry():
                    try:
                        url = f"http://127.0.0.1:{self.params.drone_api_port}{DRONE_STATE_ROUTE}"
                        async with client.get(url) as local:
                            local.raise_for_status()
                            slot = LocalSlot.from_report(result, payload, await local.json(), sent, version, self.params)
                        if (sent > self._return_report_sent and self.allows_reentry()
                                and slot.return_id != self.return_landing_id):
                            self.return_slot = slot
                            self.return_alignment_id = slot.return_id
                    except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as exc:
                        if sent > self._return_report_sent:
                            self.return_slot = None
                        self.logger.debug("Return target unavailable (%s)", type(exc).__name__)
                elif sent > self._return_report_sent:
                    landing = result.get("return_landing_id")
                    if (landing and result.get("engage") and not result.get("abort")
                            and self.return_alignment_id in (None, landing)):
                        self.return_landing_id = landing
                    self.return_slot = None
            self.observe_return(result, sent)
            if self.last_report_error:
                self.logger.info("Swarm session reporting recovered")
            self.last_report_error = None
            return result
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            name = type(exc).__name__
            if name != self.last_report_error:
                self.logger.warning("Swarm session reporting unavailable (%s); local flight policy unchanged", name)
            self.last_report_error = name
            return {"engage": False, "abort": False}

    async def wait_for_cluster(self, hw_id, follow, revision, *, authority=None):
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if authority is not None:
                if authority.takeover_reason:
                    raise RuntimeError(f"Smart Swarm start cancelled: {authority.takeover_reason}")
                if not authority.has_fresh_mode() or authority.armed is not True:
                    await asyncio.sleep(0.1)
                    continue
            result = await self.report(hw_id, follow, revision)
            if result.get("abort"):
                raise RuntimeError(result.get("reason", "Smart Swarm startup cancelled"))
            if result.get("engage"):
                return
            await asyncio.sleep(0.5)
        raise TimeoutError("Required swarm role did not acknowledge startup; no follower control engaged")

    async def commit_recovery(self, hw_id, follow, revision):
        url = f"http://{self.params.GCS_IP}:{self.params.gcs_api_port}/api/v1/command-reports/swarm-recovery"
        headers = gcs_auth_headers({GCS_COMMAND_REPORT_CAPABILITY_HEADER: self.capability or ""})
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as client:
            async with client.post(url, headers=headers, json={
                'command_id': self.command_id, 'hw_id': str(hw_id),
                'follow': int(follow), 'revision': revision,
            }) as response:
                response.raise_for_status()
                return (await response.json())['assignment']
