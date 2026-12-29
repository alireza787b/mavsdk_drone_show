"""Observe an approved software target; activation belongs to idle handover."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import os
from pathlib import Path
import pwd
import stat
import subprocess
import threading
import time

import httpx

from mds_logging import get_logger
from src.companion_software import fetch_station_approval_async
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry
from src.software_approval import SoftwareApproval
from src.software_source import checkout_state, git_read, repository_identity
from .native_context import SelectedNativeContext


CODE_ROOT = Path(__file__).resolve().parents[2]
CHECK_INTERVAL = 30.0
RETRY_AT = '_MDS_SOFTWARE_RETRY_AT'
logger = get_logger('companion')


@dataclass(frozen=True)
class SoftwareCandidate:
    context: SelectedNativeContext
    approval: SoftwareApproval


def automatic_policy():
    entry = load_env_registry(DEFAULT_ENV_REGISTRY_PATH).require('MDS_SOFTWARE_UPDATE_POLICY')
    return coerce_value(entry, os.environ.get(entry.name, entry.default)) == 'automatic'


def checkout_report(code_root):
    commit, branch, dirty = checkout_state(code_root)
    try:
        remote = git_read(code_root, 'remote', 'get-url', 'origin')
    except (OSError, subprocess.SubprocessError):
        remote = ''
    return dict(commit=commit, branch=branch, remote_url=remote,
                status='clean' if dirty is False else 'unknown' if dirty is None else 'dirty')


class SoftwareConvergence:
    def __init__(self):
        self._lock = threading.Lock()
        report = checkout_report(CODE_ROOT)
        self.running = dict(repository=repository_identity(report['remote_url']), commit=report['commit'],
                            branch=report['branch'], tracked_changes=report['status'] != 'clean')
        raw_retry = os.environ.pop(RETRY_AT, None)
        self._target = None
        self._retry_at = float(raw_retry) if raw_retry else 0.0
        self._next_check = self._retry_at
        if not math.isfinite(self._retry_at) or self._retry_at < 0:
            raise ValueError('Invalid inherited software retry time')
        self._state = 'awaiting_station'

    def status(self):
        with self._lock:
            return {'state': self._state, 'target': self._target.model_dump(mode='json') if self._target else None}

    def candidate(self, context):
        with self._lock:
            if self._target is None or self._state != 'pending' or time.monotonic() < self._retry_at:
                return None
            return SoftwareCandidate(context, self._target)

    async def refresh(self):
        if not automatic_policy():
            with self._lock:
                self._state, self._target = 'manual', None
            return
        now = time.monotonic()
        with self._lock:
            if now < self._next_check:
                return
            self._next_check = now + CHECK_INTERVAL
            previous = self._target
        try:
            async with asyncio.timeout(10):
                async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                    target = await fetch_station_approval_async(client)
            report = await asyncio.to_thread(checkout_report, CODE_ROOT)
            report['running_software'] = self.running
            matches = target is not None and target.matches_running_report(report)
            with self._lock:
                self._target = None if matches else target
                self._state = 'current' if matches else 'pending' if target else 'awaiting_station'
        except (OSError, ValueError, httpx.HTTPError, TimeoutError):
            with self._lock:
                self._target = previous
                self._state = 'pending' if previous else 'awaiting_station'


def systemd_update_available():
    """Only the installed OS owner may run the privileged reconciliation steps."""
    try:
        result = subprocess.run(['/usr/bin/systemctl', '--system', '--no-pager', 'show',
            '--property=User', '--property=WorkingDirectory', '--property=Type',
            '--property=ExecStart', '--property=FragmentPath', '--', 'git_sync_mds.service'],
            check=True, capture_output=True, text=True, timeout=5)
        properties = dict(line.split('=', 1) for line in result.stdout.splitlines())
        fragment = Path(properties['FragmentPath'])
        info = fragment.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != 0 or info.st_mode & 0o022):
            logger.warning("Automatic software update pending. Verify git_sync_mds.service ownership "
                           "and permissions with the node installer (uid=%d, mode=%o)",
                           info.st_uid, stat.S_IMODE(info.st_mode))
            return False
        return (properties['User'] == pwd.getpwuid(os.getuid()).pw_name
                and properties['Type'] == 'oneshot'
                and Path(properties['WorkingDirectory']).resolve() == CODE_ROOT
                and f'path={CODE_ROOT}/tools/update_repo_ssh.sh ;' in properties['ExecStart']
                and '--station-approved' in properties['ExecStart'])
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return False


def grounded_for_update(config, now_ms):
    from src.action_safety import SAFETY_EVIDENCE_VALIDITY_MS
    timestamps = [getattr(config, field, None) for field in
                  ('heartbeat_timestamp_ms', 'landed_state_timestamp_ms')]
    mode = getattr(config, 'base_mode', None)
    return (type(mode) is int and 0 <= mode <= 255 and not mode & 128
            and getattr(config, 'landed_state', None) == 1
            and all(type(value) in (int, float) and math.isfinite(value) and value > 0
                    and 0 <= now_ms - value <= SAFETY_EVIDENCE_VALIDITY_MS for value in timestamps))


def apply_software(candidate, environment):
    """Called after verified native shutdown, with installation custody retained."""
    environment[RETRY_AT] = str(time.monotonic() + CHECK_INTERVAL)
    if not systemd_update_available() or not automatic_policy():
        logger.warning('Software update remains pending; installed update service is unavailable')
        return
    # D-Bus asks the existing system unit to run outside the coordinator's
    # NoNewPrivileges boundary. systemd owns its descendants and 600 s deadline.
    arguments = ['/usr/bin/systemctl', '--system', '--no-ask-password', 'restart', 'git_sync_mds.service']
    try:
        result = subprocess.run(arguments, cwd=CODE_ROOT, env=environment, timeout=660, check=False)
        if result.returncode:
            logger.warning('Approved software update failed; reopening installed software after a bounded retry delay')
    except subprocess.TimeoutExpired as exc:
        # Do not reopen Python imports while the OS update owner may still write.
        raise RuntimeError('Installed software update has not released its systemd job') from exc
    except OSError:
        logger.exception('Approved software update did not complete; reopening installed software')
    finally:
        environment[RETRY_AT] = str(time.monotonic() + CHECK_INTERVAL)
