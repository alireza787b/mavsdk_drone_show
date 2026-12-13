"""One resource-limit contract for SDK creation and shell image preparation."""
from decimal import Decimal
import re


def resource_limits(environ, *, prefix='MDS_SITL_DOCKER'):
    if not re.fullmatch(r'MDS_SITL_(?:DOCKER|BUILD)', prefix):
        raise ValueError('Expected the SITL runtime or image-build resource prefix')
    options = {}
    for suffix, option in (('MEMORY', 'mem_limit'), ('MEMORY_SWAP', 'memswap_limit')):
        key = f'{prefix}_{suffix}'
        value = environ.get(key)
        if value:
            if not re.fullmatch(r'[1-9][0-9]*[bBkKmMgG]?', value):
                raise ValueError(f'{key} must be a positive Docker size, e.g. 2g')
            options[option] = value
    if 'memswap_limit' in options and 'mem_limit' not in options:
        raise ValueError(f'{prefix}_MEMORY_SWAP requires {prefix}_MEMORY')

    cpus = environ.get(f'{prefix}_CPUS')
    if cpus:
        if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)', cpus):
            raise ValueError(f'{prefix}_CPUS must be a positive decimal CPU count')
        nano_cpus = int(Decimal(cpus) * 1_000_000_000)
        if not 0 < nano_cpus < 2**63:
            raise ValueError(f'{prefix}_CPUS is outside the Docker limit range')
        options['nano_cpus'] = nano_cpus

    pids = environ.get(f'{prefix}_PIDS_LIMIT')
    if pids:
        if not re.fullmatch(r'[1-9][0-9]*', pids):
            raise ValueError(f'{prefix}_PIDS_LIMIT must be a positive integer')
        options['pids_limit'] = int(pids)
    return options

