"""Read companion software reports on a bounded maintenance connection pool."""

import asyncio
import time

import httpx

from drone_api_routes import DRONE_GIT_STATUS_ROUTE
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry


GIT_STATUS_POLL_INTERVAL_KEY = "MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC"


def git_status_poll_interval(overrides):
    """Resolve the current project's polling interval once for the GCS worker."""
    setting = load_env_registry(DEFAULT_ENV_REGISTRY_PATH).require(GIT_STATUS_POLL_INTERVAL_KEY)
    return int(coerce_value(setting, overrides.get(setting.name, setting.default)))


async def poll_git_reports(client, targets, *, port, timeout, concurrency, publish):
    """Publish each read independently so a slow companion cannot hold up its peers."""
    slots = asyncio.Semaphore(concurrency)
    bind_target = getattr(client, 'for_target', None)

    async def read(drone):
        async with slots:
            hw_id = str(drone["hw_id"])
            address = drone['ip']
            host = f'[{address}]' if ':' in address else address
            started = int(time.time() * 1000)
            report = {"status": "unknown"}
            try:
                target = bind_target(hw_id, address) if bind_target is not None else client
                response = await target.get(f"http://{host}:{port}{DRONE_GIT_STATUS_ROUTE}", timeout=timeout)
                response.raise_for_status()
                candidate = response.json()
                if isinstance(candidate, dict) and str(candidate.get("hw_id")) == hw_id and not candidate.get("error"):
                    report = {**candidate, "last_check": int(time.time() * 1000)}
            except (httpx.HTTPError, ValueError):
                pass
            publish(hw_id, started, report)

    await asyncio.gather(*(read(drone) for drone in targets))
