"""Retry managed simulator enrollment on the existing installed poll owner."""

import asyncio
import os
from pathlib import Path
from random import uniform
import signal
import subprocess
from time import monotonic

from mds_logging import get_logger

logger = get_logger('companion')
_HELPER_TIMEOUT_SEC = 20


class ManagedSITLAnnounce:
    def __init__(self):
        code = Path(__file__).resolve().parents[2]
        self._command = ['bash', str(code / 'tools/mds_node_announce.sh'),
                         '--identity-file', os.environ.get('MDS_NODE_IDENTITY_FILE', '/etc/mds/node_identity.json'),
                         '--local-env', os.environ.get('MDS_LOCAL_ENV_FILE', '/run/mds-managed-maintenance-no-local.env')]
        self.status = 'pending'
        self._next = 0.0
        self._delay = 2.0

    @classmethod
    def from_environment(cls, identity):
        if identity.get('runtime_mode') == 'sitl' and os.environ.get('MDS_CONTAINER_LAUNCH_FILE'):
            return cls()
        return None

    def _run(self):
        # The canonical helper bounds HTTP at 15s; also bound and own its process group.
        try:
            with subprocess.Popen(self._command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as process:
                try:
                    return process.wait(timeout=_HELPER_TIMEOUT_SEC) == 0
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
        except OSError:
            pass
        return False

    async def attempt(self):
        if self.status == 'announced' or monotonic() < self._next:
            return
        task = asyncio.create_task(asyncio.to_thread(self._run))
        try:
            success = await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            task.result()
            raise
        if success:
            self.status = 'announced'
            logger.info('Station enrollment announced')
        else:
            if self.status == 'pending':
                logger.warning('Station enrollment announcement pending; will retry')
            self.status = 'retrying'
            self._next = monotonic() + uniform(self._delay / 2, self._delay)
            self._delay = min(30.0, self._delay * 2)
