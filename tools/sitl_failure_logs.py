#!/usr/bin/env python3
"""Print existing startup diagnostics from a selected SITL container."""

import argparse
from contextlib import closing
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import docker

from src.project_data.sitl_log_tail import iter_sitl_log_tails, sitl_log_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('container')
    args = parser.parse_args()
    with closing(docker.from_env(timeout=5)) as client:
        try:
            target = client.containers.get(args.container)
        except docker.errors.NotFound:
            return 1
        for source, lines in iter_sitl_log_tails(target, sitl_log_environment(target),
                                                tail_lines=60, component_lines=40):
            print(f'--- {source} ---', file=sys.stderr)
            print('\n'.join(lines), file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
