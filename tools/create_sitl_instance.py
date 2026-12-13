#!/usr/bin/env python3
"""Create one persistent simulator for the canonical Docker launcher."""
import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import subprocess
import sys

import docker

CODE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_ROOT))

from src.project_data.sitl_creation import ReplacementRequired, create_managed_slot
from src.project_data.sitl_launch_options import build_launch_options
from src.project_data.sitl_lifecycle import managed_slot_action
from src.project_data.paths import ProjectPaths
from src.project_data.sitl_placement import review_spawn


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hw-id', type=int, required=True)
    parser.add_argument('--runtime-root', type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--network', required=True)
    parser.add_argument('--ip', required=True)
    parser.add_argument('--command', required=True)
    parser.add_argument('--restart-policy', default='unless-stopped')
    parser.add_argument('--host-startup-script', action='store_true')
    parser.add_argument('--replace', action='store_true')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args(argv)
    client = None
    target = None
    sources = ()
    try:
        station_paths = ProjectPaths.resolve(code_root=CODE_ROOT, mode='sitl')
        client = docker.from_env()
        cli_engine = subprocess.check_output(['docker', 'info', '--format', '{{.ID}}'],
                                             text=True, timeout=10).strip()
        if not cli_engine or client.info().get('ID') != cli_engine:
            raise ValueError('The launcher and GCS SDK use different Docker daemons; select the same DOCKER_HOST')
        options, sources = build_launch_options(client, hw_id=args.hw_id, network=args.network, ip=args.ip,
            command=args.command, repo_root=CODE_ROOT, environ=os.environ,
            restart_policy=args.restart_policy, use_host_startup_script=args.host_startup_script)
        inputs = dict(runtime_root=args.runtime_root, hw_id=args.hw_id, code_root=CODE_ROOT,
                      image=args.image, create_kwargs=options, readonly_sources=sources,
                      placement=lambda: review_spawn(station_paths, CODE_ROOT, args.hw_id),
                      progress=lambda stage: print(f'{stage} drone-{args.hw_id}', flush=True))
        try:
            target = create_managed_slot(client, **inputs, replace_id=None)
        except ReplacementRequired as exc:
            if not args.replace:
                raise
            target = create_managed_slot(client, **inputs, replace_id=exc.expected_id)
        print(json.dumps({'status': 'started', 'container_id': target.id, 'name': target.name}), flush=True)
        if args.verbose:
            for chunk in target.attach(stream=True, logs=True):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
            return int(target.wait()['StatusCode'])
        return 0
    except KeyboardInterrupt:
        if target is not None:
            print(f'Stopping drone-{args.hw_id}', file=sys.stderr, flush=True)
            try:
                managed_slot_action(client, target, 'stop', runtime_root=args.runtime_root,
                                    code_root=CODE_ROOT, readonly_sources=sources)
            except Exception as exc:
                print(f'Could not confirm simulator stop: {exc}', file=sys.stderr, flush=True)
                return 1
        return 130
    except Exception as exc:
        print(f'Could not create drone-{args.hw_id}: {exc}', file=sys.stderr, flush=True)
        return 1
    finally:
        if client is not None:
            with suppress(Exception):
                client.close()


if __name__ == '__main__':
    raise SystemExit(main())
