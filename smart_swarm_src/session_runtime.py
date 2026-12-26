"""Node session context and bounded role acknowledgements; no flight policy."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

import aiohttp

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

    async def report(self, hw_id, follow, revision, *, applied_revision=None):
        if self.snapshot is None:
            return {"engage": True, "abort": False}  # legacy/manual diagnostic runner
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
