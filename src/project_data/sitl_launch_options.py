"""Translate the SITL launcher's runtime settings into Docker create options."""

from collections.abc import Mapping
from ipaddress import IPv4Address
import os
from pathlib import Path
import re

from docker.types import Mount

from src.project_data.sitl_lifecycle import _POLICIES
from . import host_instance
from .container_host import _HOST_IDENTITY_PROVIDER_LABEL
from .sitl_resource_limits import resource_limits
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, load_env_registry


_CONTAINER_REPO = '/root/mavsdk_drone_show'
_RUNTIME_KEYS = {
    'MDS_REPO_URL', 'MDS_BRANCH', 'MDS_GCS_API_PORT', 'MDS_LOG_FILE_LEVEL',
    'MDS_GZ_PARTITION', 'MDS_GZ_PARTITION_PREFIX', 'MDS_QT_QPA_PLATFORM',
    'MDS_PX4_DIR', 'MDS_PX4_GZ_TARGET', 'MDS_PX4_GCS_PORT',
    'MDS_MAVSDK_VERSION', 'MDS_MAVSDK_URL',
    'MDS_SITL_GIT_SYNC', 'MDS_SITL_REQUIREMENTS_SYNC', 'MDS_SITL_PARAM_OVERRIDES',
    'MDS_SITL_FILE_LOG_MODE', 'MDS_SITL_FILE_LOG_MAX_BYTES', 'MDS_SITL_FILE_LOG_BACKUP_COUNT',
    'MDS_SITL_STRIP_PXH_PROMPTS', 'MDS_SITL_KILL_STALE_PROCESSES',
    'MDS_SITL_LOG_TAIL_LINES', 'MDS_SITL_TRACE',
}
_HOST_KEYS = {
    'MDS_ACTIVE_CONFIG_BACKEND', 'MDS_DEFAULT_DASHBOARD_PORT', 'MDS_DEFAULT_DOCKER_IMAGE',
    'MDS_FLEET_SIDECAR_DIR', 'MDS_GCS_RUNTIME_DIR',
    'MDS_DATA_ROOT', 'MDS_MODE', 'MDS_HW_ID', 'MDS_POS_ID', 'MDS_NODE_IDENTITY_FILE',
    'MDS_LOCAL_ENV_FILE', 'MDS_PX4_PARAMETER_METADATA_CACHE_DIR',
}
_SECRET_FILES = (
    ('MDS_GIT_AUTH_TOKEN_FILE', 'MDS_GIT_AUTH_TOKEN_FILE', '/run/secrets/mds_git_auth_token'),
    ('MDS_GIT_SSH_KEY_FILE', 'MDS_GIT_SSH_KEY_FILE', '/run/secrets/mds_git_ssh_key'),
    ('MDS_SITL_GCS_API_TOKEN_FILE', 'MDS_GCS_API_TOKEN_FILE', '/run/secrets/mds_gcs_api_token'),
)
_STARTUP_FILES = (
    ('multiple_sitl/startup_sitl.sh', '/tmp/mds_startup_sitl.sh'),
    ('tools/git_token_askpass.sh', '/tmp/git_token_askpass.sh'),
)


def _readonly_file(path, target, label):
    try:
        source = Path(path).resolve(strict=True)
        if source.is_file() and os.access(source, os.R_OK):
            return Mount(target, str(source), type='bind', read_only=True)
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError(f'{label} must point to a readable regular file')


def build_launch_options(client, *, hw_id: int, network: str, ip: str, command: str,
                         repo_root: str | Path, environ: Mapping[str, str],
                         restart_policy: str = 'unless-stopped', use_host_startup_script: bool = False):
    """Return Docker create kwargs and the exact read-only bind sources for this launch."""
    if type(hw_id) is not int or hw_id <= 0:
        raise ValueError('Expected a positive managed SITL slot')
    if restart_policy not in _POLICIES:
        raise ValueError('Unsupported managed simulator restart policy')
    if network in {'host', 'none', 'bridge', 'default'} or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', network):
        raise ValueError('Managed simulator creation requires a custom Docker network')

    registry = load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    allowed = _RUNTIME_KEYS | {
        entry.name for entry in registry.list_entries(include_deprecated=False)
        if entry.scope in {'deployment', 'node'} and not entry.secret
    }
    allowed.difference_update(_HOST_KEYS, (key for _, key, _ in _SECRET_FILES))
    environment = {key: value for key, value in environ.items() if key in allowed}
    for key in ('MDS_REPO_URL', 'MDS_DEFAULT_REPO_URL_HTTPS', 'MDS_DEFAULT_REPO_URL_SSH'):
        url = environment.get(key, '')
        if re.match(r'https?://[^/]*@', url, re.IGNORECASE) or '?' in url or '#' in url:
            raise ValueError(f'{key} must not contain credentials, a query or a fragment')
    environment.update(
        MDS_BASE_DIR=_CONTAINER_REPO,
        MDS_INSTALL_DIR=_CONTAINER_REPO,
        MDS_REPO_ROOT=_CONTAINER_REPO,
        MDS_DEPLOYMENT_PROFILE_FILE=f'{_CONTAINER_REPO}/deployment/defaults.env',
        MDS_SITL_USE_HOST_STARTUP_SCRIPT='true' if use_host_startup_script else 'false',
    )

    mounts = []
    for host_key, container_key, target in _SECRET_FILES:
        # The registry's node client token is the existing fallback for the dedicated SITL token.
        if host_key == 'MDS_SITL_GCS_API_TOKEN_FILE' and not environ.get(host_key):
            host_key = container_key
        if path := environ.get(host_key):
            mounts.append(_readonly_file(path, target, host_key))
            environment[container_key] = target
    if use_host_startup_script:
        for path, target in _STARTUP_FILES:
            mounts.append(_readonly_file(Path(repo_root) / path, target, path))

    options = {
        'name': f'drone-{hw_id}',
        'command': ['bash', '-lc', command],
        'network': network,
        'networking_config': {network: client.api.create_endpoint_config(ipv4_address=str(IPv4Address(ip)))},
        'restart_policy': {'Name': restart_policy},
        'environment': environment,
        'mounts': mounts,
        **resource_limits(environ),
    }
    if binding := host_instance.host_binding_provider():
        mounts.append(Mount(binding.destination, binding.source, type='bind', read_only=True))
        options['labels'] = {_HOST_IDENTITY_PROVIDER_LABEL: binding.provider}
    return options, tuple(mount['Source'] for mount in mounts)
