"""One host observation format for private managed simulator containers."""
from copy import deepcopy
from pathlib import Path
from uuid import UUID

from . import host_instance
from .container_boundary import _binding, _require_exited


_HOST_IDENTITY_PROVIDER_LABEL = 'io.mds.sitl.host-identity-provider'


def launch_binding(container, engine_id, slot, *, readonly_sources=(), readonly_mounts=None):
    root = slot['data_root']
    binding = _binding(dict(version=1,engine_id=engine_id,container_id=container.get('Id'),
                            node_uuid=slot['identity']['node_uuid'],data_root=root), slot['identity'], root)
    host = container.get('HostConfig') or {}
    if (host.get('PidMode') not in ('', 'private') or host.get('Privileged') is not False
            or host.get('Devices') or host.get('DeviceRequests') or host.get('CapAdd')):
        raise ValueError('Managed simulators require an ordinary private PID namespace')
    if (container.get('Config') or {}).get('User', '') not in ('', '0', '0:0'):
        raise ValueError('This rootful simulator profile requires a UID-matched maintenance worker')
    mounts = container.get('Mounts') or []
    destinations = [row.get('Destination') for row in mounts]
    if len(set(destinations)) != len(destinations):
        raise ValueError('Simulator mount destinations must be unique')
    expected = {root:(root, True), '/etc/mds/node_identity.json':(slot['identity_file'], False)}
    by_destination = {row.get('Destination'):row for row in mounts}
    for destination, (source, writable) in expected.items():
        row = by_destination.get(destination) or {}
        if row.get('Type') != 'bind' or row.get('Source') != source or row.get('RW') is not writable:
            raise ValueError('Simulator identity or data mount differs from its slot')
    launch = by_destination.get('/run/mds-container') or {}
    if (launch.get('Type') != 'bind' or launch.get('RW') is not False
            or not isinstance(launch.get('Source'), str)):
        raise ValueError('Simulator launch binding needs a separate read-only directory')
    launch_path = Path(launch['Source'])
    if (not launch_path.is_absolute() or launch_path.resolve() != launch_path
            or launch_path.is_relative_to(Path(root)) or launch_path == Path(launch_path.anchor)):
        raise ValueError('Simulator launch binding cannot share writable slot data')

    labels = (container.get('Config') or {}).get('Labels') or {}
    provider_mounts = [row for row in mounts if isinstance(row.get('Destination'), str)
                       and Path(row['Destination']).is_relative_to(host_instance._CONTAINER_DIR)]
    if _HOST_IDENTITY_PROVIDER_LABEL in labels:
        provider = labels[_HOST_IDENTITY_PROVIDER_LABEL]
        if not isinstance(provider, str) or provider not in host_instance._KERNEL_FILES:
            raise ValueError('Unknown simulator host identity provider')
        target = str(host_instance._CONTAINER_DIR / provider)
        source = str(host_instance._KERNEL_FILES[provider].resolve())
        identity_mount = by_destination.get(target) or {}
        if (len(provider_mounts) != 1 or identity_mount.get('Source') != source
                or identity_mount.get('Type') != 'bind' or identity_mount.get('RW') is not False):
            raise ValueError('Simulator host identity requires its fixed read-only file bind')
        binding['host_identity_provider'] = provider
    elif provider_mounts:
        raise ValueError('Simulator host identity mount requires a known provider')

    allowed = set(expected) | {'/run/mds-container'}
    observed_mounts = []
    for row in mounts:
        if row.get('Destination') in allowed:
            continue
        if (row.get('Type') != 'bind' or row.get('RW') is not False
                or (readonly_mounts is None and row.get('Source') not in readonly_sources)):
            raise ValueError('Simulator has an unexpected host mount')
        observed_mounts.append([row.get('Source'), row.get('Destination')])
    if readonly_mounts is not None and (len(observed_mounts) != len(readonly_mounts)
            or any(pair not in readonly_mounts for pair in observed_mounts)):
        raise ValueError('Simulator has an unexpected host mount')
    return binding


def stopped_evidence(container, engine_id, slot, generation, *, readonly_sources=(), readonly_mounts=None):
    binding = launch_binding(container, engine_id, slot, readonly_sources=readonly_sources,
                             readonly_mounts=readonly_mounts)
    _require_exited(container.get('State'))
    if not isinstance(generation, str) or str(UUID(generation)) != generation:
        raise ValueError('Expected the exact active simulator generation')
    mount = next(row for row in container['Mounts'] if row['Destination'] == slot['data_root'])
    return deepcopy(dict(binding,generation=generation,pid_mode=container['HostConfig']['PidMode'],
                         privileged=container['HostConfig']['Privileged'],state=container['State'],mount=mount))
