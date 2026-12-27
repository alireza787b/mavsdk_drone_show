"""Import-time portable baseline under the existing companion installation lock."""
from __future__ import annotations

import os
from pathlib import Path

from src.settings.runtime import preload_local_env, resolve_runtime_mode, local_env_exec_environment
from .paths import ProjectPaths
from .pull_owner_lock import INHERITED_PULL_OWNER_FD_ENV, inherited_pull_owner_fd, open_pull_owner
from .settings_preset import PortableSettingsProfile, empty_settings_preset
from .standalone_inputs import load_standalone_inputs

_baseline = {}
_injected = {}


def apply_baseline(entries):
    """Explicit process and board-local assignments take precedence."""
    global _baseline
    _baseline = PortableSettingsProfile.model_validate({**empty_settings_preset(), 'entries': entries}).entries
    for key, value in _baseline.items():
        if key not in os.environ:
            os.environ[key] = value
            _injected[key] = value


def baseline_matches(entries):
    return _baseline == entries


def baseline_evidence(entries):
    """Report portable input adoption and exception names, never environment values."""
    return {"settings_verified": baseline_matches(entries),
            "settings_override_keys": sorted(key for key, value in entries.items()
                                             if os.environ.get(key) != value)}


def project_baseline():
    return dict(_baseline)


def exec_environment():
    env = local_env_exec_environment()
    for key, value in _injected.items():
        if env.get(key) == value:
            env.pop(key)
    return env


def preload_companion_settings(code_root: Path):
    """Claim the pull lock before reading inputs; the runtime adopts its descriptor."""
    preload_local_env()
    paths = ProjectPaths.resolve(code_root=code_root, mode=resolve_runtime_mode().mode)
    directory = paths.mode_root / 'node'
    if directory.resolve() != directory:
        raise ValueError('Native configuration storage cannot follow symlinks')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, pin = open_pull_owner(directory / 'pull-owner.lock', inherited_fd=inherited_pull_owner_fd())
    try:
        context = load_standalone_inputs(code_root, companion_start=True, allow_unselected=True)
        pin.require_current()
        apply_baseline(context.node_settings if context else {})
        os.environ[INHERITED_PULL_OWNER_FD_ENV] = str(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
