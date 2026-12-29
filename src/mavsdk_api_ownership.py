"""Exclude node API SDK work during mission launch across the two event loops."""

import asyncio
from concurrent.futures import Future
from contextlib import asynccontextmanager
import threading

from src.mavsdk_server_ownership import MavsdkServerBusy


class ApiMavsdkAccess:
    def __init__(self):
        self._lock = threading.Lock()
        self._operation = None
        self._launches = 0

    async def run(self, operation, *, read_only=False):
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._launches or self._operation is not None:
                raise MavsdkServerBusy("MAVSDK is in use by another local operation")
            done = Future()
            task = loop.create_task(operation())
            self._operation = (loop, task, done, read_only)
            task.add_done_callback(lambda _: self._completed(done))
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise MavsdkServerBusy("MAVSDK operation was interrupted for a local mission") from None

    def _completed(self, done):
        with self._lock:
            self._operation = None
        done.set_result(None)

    @asynccontextmanager
    async def mission_launch(self, *, recovery=False, timeout=1.0):
        """Close admission before cancelling a helper and until spawn is recorded."""
        with self._lock:
            self._launches += 1
            operation = self._operation
        try:
            if operation is not None:
                loop, task, done, read_only = operation
                if read_only or recovery:
                    try:
                        loop.call_soon_threadsafe(task.cancel)
                    except RuntimeError:
                        # An unavailable API loop cannot vouch for process exit.
                        pass
                try:
                    await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(done)), timeout)
                except TimeoutError:
                    if not recovery:
                        raise MavsdkServerBusy("MAVSDK is in use by a node API operation") from None
                    # The child launcher still verifies port ownership. Keep
                    # recovery dispatch independent of an unresponsive API.
            yield
        finally:
            with self._lock:
                self._launches -= 1
