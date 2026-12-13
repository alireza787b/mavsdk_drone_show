"""Read and hash live host identity from a fixed platform provider."""

from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple


_DEVICE_TREE = Path('/sys/firmware/devicetree/base')
_COMPATIBLE_FILE = _DEVICE_TREE / 'compatible'
_CONTAINER_DIR = Path('/run/mds-host-identity')
_PI_ID = 'rpi-machine-id'
_PI_SERIAL = 'rpi-serial64'
_PI_ROOT = 'rpi-root-serial'
_DMI = 'dmi-product-uuid'
_KERNEL_FILES = {
    _PI_ID: _DEVICE_TREE / 'chosen/rpi-machine-id',
    _PI_SERIAL: _DEVICE_TREE / 'chosen/rpi-serial64',
    _PI_ROOT: _DEVICE_TREE / 'serial-number',
    _DMI: Path('/sys/devices/virtual/dmi/id/product_uuid'),
}
_DMI_UUID = re.compile(rb'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')
_DMI_PLACEHOLDERS = {
    b'03000200-0400-0500-0006-000700080009', b'00020003-0004-0005-0006-000700080009',
    b'12345678-1234-1234-1234-123456789abc', b'01234567-89ab-cdef-0123-456789abcdef',
}


class HostIdentityBind(NamedTuple):
    provider: str
    source: str
    destination: str


def _read_file(path, *, limit=64, readonly=False, credential=False):
    if not path.is_absolute():
        return None
    try:
        parent = path.parent if readonly else path.parent.resolve(strict=True)
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(fd, 'rb') as stream:
                mode = os.fstat(fd).st_mode
                if (not stat.S_ISREG(mode) or (readonly and not os.fstatvfs(fd).f_flag & os.ST_RDONLY)
                        or (credential and mode & 0o222)):
                    return None
                content = stream.read(limit + 1)
        finally:
            os.close(directory)
    except (OSError, RuntimeError, ValueError):
        return None
    return content if len(content) <= limit else None


def _providers(hint):
    compatible = _read_file(_COMPATIBLE_FILE, limit=512) or b''
    pi = any(re.fullmatch(rb'raspberrypi,[a-z0-9][a-z0-9-]*', item) for item in compatible.split(b'\0'))
    providers = (_PI_ID, _PI_SERIAL, _PI_ROOT) if pi else (_DMI,)
    if hint is None:
        return providers
    return (hint,) if hint in providers else ()


def _fingerprint(provider, content):
    if content is None:
        return None
    if provider == _DMI:
        value = content.removesuffix(b'\n').lower()
        if not _DMI_UUID.fullmatch(value) or value in _DMI_PLACEHOLDERS:
            return None
        digits = value.replace(b'-', b'')
    else:
        value = digits = content.removesuffix(b'\0').lower()
        width = 32 if provider == _PI_ID else 16
        if len(value) != width or not re.fullmatch(rb'[0-9a-f]+', value):
            return None
        if provider == _PI_ROOT and value.startswith(b'00000000'):
            return None
    if len(set(digits)) == 1:
        return None
    return {'provider': provider, 'sha256': sha256(provider.encode('ascii') + b'\0' + value).hexdigest()}


def read_systemd_instance(provider_hint: str | None = None) -> dict | None:
    """Read the platform attribute or its systemd-provided credential."""
    credentials = os.environ.get('CREDENTIALS_DIRECTORY')
    for provider in _providers(provider_hint):
        content = _read_file(_KERNEL_FILES[provider])
        if content is None and credentials:
            path = Path(credentials) / f'mds-host-{provider}'
            content = _read_file(path, readonly=True, credential=True)
        if result := _fingerprint(provider, content):
            return result
    return None


def read_container_instance(provider: str | None) -> dict | None:
    """Read only the fixed read-only file selected by the verified host launch record."""
    if not isinstance(provider, str) or provider not in _KERNEL_FILES:
        return None
    return _fingerprint(provider, _read_file(_CONTAINER_DIR / provider, readonly=True))


def host_binding_provider(provider_hint: str | None = None) -> HostIdentityBind | None:
    """Locate a platform attribute for the host to bind without opening its contents."""
    for provider in _providers(provider_hint):
        path = _KERNEL_FILES[provider]
        try:
            if stat.S_ISREG(path.lstat().st_mode):
                return HostIdentityBind(provider, str(path.resolve(strict=True)), str(_CONTAINER_DIR / provider))
        except (OSError, RuntimeError):
            continue
    return None
