#!/usr/bin/env python3
"""Print validated Docker resource arguments for the shared shell launcher."""
import argparse
from decimal import Decimal
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.project_data.sitl_resource_limits import resource_limits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', default='MDS_SITL_DOCKER')
    args = parser.parse_args()
    try:
        limits = resource_limits(os.environ, prefix=args.prefix)
        for key, flag in (('nano_cpus', '--cpus'), ('pids_limit', '--pids-limit'),
                          ('mem_limit', '--memory'), ('memswap_limit', '--memory-swap')):
            if key in limits:
                value = limits[key]
                if key == 'nano_cpus':
                    value = format(Decimal(value) / 1_000_000_000, 'f')
                print(flag)
                print(value)
        return 0
    except ValueError as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
