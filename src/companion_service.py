"""Installed companion entry: one presence/pull owner and one native stack."""
from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import threading
from uuid import uuid4

from mds_logging import get_logger
from mds_logging.drone import init_drone_logging
from src.enrollment_endpoints import EndpointIdentity
from src.params import Params
from src.project_data.companion_runtime import CompanionRuntime
from src.project_data.companion_handover import IdleHandover, receive_handover
from src.project_data.paths import ProjectPaths
from src.project_data.companion_commands import bind_command_storage
from src.project_data.native_run import RunCustody
from src.settings.identity import load_node_identity, require_installed_identity
from src.settings.runtime import resolve_runtime_mode

logger = get_logger('companion')


def _installed_paths():
    return ProjectPaths.resolve(code_root=Path(__file__).resolve().parents[1],
                                mode=resolve_runtime_mode().mode)


def _run_native(runtime, stop, **options):
    import coordinator
    try:
        coordinator.main(runtime=runtime, stop_event=stop, **options)
    except SystemExit as exc:
        if exc.code:
            raise RuntimeError(f'Native coordinator failed with exit {exc.code}') from exc


async def _join_owned(task):
    """Do not release the installation lock while an off-loop operation runs."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()
        raise


async def _finish_native(task, stop):
    stop.set()
    if task is not None:
        await _join_owned(task)


def _claim_native(custody, generation, stop):
    from src.project_data.systemd_boundary import capture_systemd_boundary
    from src.project_data.native_reboot import can_retire_previous_boot
    previous = custody.status()
    if previous['state'] == 'active' and not isinstance(previous['containment'], str):
        raise ValueError('Previous native containment is missing; recovery is required')
    recorded = json.loads(previous['containment']) if previous['state'] == 'active' else {}
    manager = 'container' if 'MDS_CONTAINER_LAUNCH_FILE' in os.environ else 'systemd'
    boundary = recorded.get(manager) if isinstance(recorded, dict) else None
    instance = boundary.get('host_instance') if isinstance(boundary, dict) else None
    provider = instance.get('provider') if isinstance(instance, dict) else None
    boot = Path('/proc/sys/kernel/random/boot_id')
    provenance = {'pid': os.getpid(), 'host_boot_id': boot.read_text().strip() if boot.exists() else None,
                  'service_invocation': os.environ.get('INVOCATION_ID'),
                  'systemd': capture_systemd_boundary(provider_hint=provider) if provider and manager == 'systemd'
                             else capture_systemd_boundary()}
    if manager == 'container':
        from src.project_data.container_boundary import capture_container_boundary
        provenance['container'] = capture_container_boundary(load_node_identity() or {}, _installed_paths().root)
    # Only a verified reboot of this host releases the old processes here.
    # Same-boot recovery still belongs to the outside OS supervisor.
    if not stop.is_set() and can_retire_previous_boot(boundary, provenance.get(manager)):
        custody.retire_stopped(previous['generation'], containment=previous['containment'])
        logger.info('Recovered native process custody after a verified host reboot')
    claimed = custody.begin(generation, containment=provenance, stop_requested=stop.is_set)
    return claimed, custody.status()


async def run_installed(stop, *, handover=None, attempt_id=None, inherited_udp=None):
    """Never infer a legacy configuration when installed inputs are unavailable."""
    if stop.is_set():
        return
    manifest = load_node_identity()
    if manifest is None:
        raise ValueError('Installed node identity is missing or unreadable; resume companion setup')
    identity = EndpointIdentity.model_validate({
        'node_uuid': manifest.get('node_uuid'), 'hw_id': str(manifest.get('hw_id')),
        'runtime_mode': manifest.get('runtime_mode')})
    require_installed_identity(identity)
    paths = _installed_paths()
    commands = bind_command_storage(paths, identity=manifest, code_root=Path(__file__).resolve().parents[1])
    polling = None
    try:
        async with CompanionRuntime(paths, identity=manifest, process_boot_id=str(uuid4()), stop=stop,
                                    command_history=commands.history) as runtime:
            if stop.is_set():
                return
            previous_boot = runtime.choose_handover_boot(attempt_id)
            custody = RunCustody(commands.history)
            if previous_boot is not None:
                previous = custody.status()
                if (previous["state"], previous["generation"]) != ("clean", previous_boot):
                    raise ValueError("Inherited handover did not retire the expected native generation")
            polling = asyncio.create_task(runtime.poll(stop, interval=Params.heartbeat_interval))
            selected = asyncio.create_task(runtime.wait_configuration())
            terminated = asyncio.create_task(stop.wait())
            native_stop = threading.Event()
            native = None
            telemetry_socket = inherited_udp
            try:
                logger.info('Waiting for the station configuration')
                await asyncio.wait((selected, polling, terminated), return_when=asyncio.FIRST_COMPLETED)
                if polling.done():
                    await polling
                    if not stop.is_set():
                        raise RuntimeError('Configuration polling stopped before its owner')
                if stop.is_set():
                    return
                config = selected.result()
                if attempt_id is not None and Params.enable_udp_telemetry and telemetry_socket is None:
                    raise ValueError("Enabled UDP handover is missing the prebound listener")
                if telemetry_socket is not None:
                    if (not Params.enable_udp_telemetry or telemetry_socket.family != socket.AF_INET
                            or telemetry_socket.type != socket.SOCK_DGRAM
                            or telemetry_socket.getsockname() != ('0.0.0.0', config.config["mavlink_port"])):
                        raise ValueError("Inherited telemetry socket differs from the selected binding")
                    telemetry_socket.setblocking(False)
                elif Params.enable_udp_telemetry:
                    from src.drone_communicator import DroneCommunicator
                    try:
                        telemetry_socket = DroneCommunicator.bind_telemetry_socket(config)
                    except OSError as exc:
                        if exc.errno != errno.EADDRINUSE:
                            raise
                        port = int(config.config["mavlink_port"])
                        working = await _join_owned(asyncio.create_task(asyncio.to_thread(
                            runtime.recover_occupied_port, config, port)))
                        if working is None:
                            raise
                        telemetry_socket = DroneCommunicator.bind_telemetry_socket(working)
                    if stop.is_set():
                        return
                generation = runtime.status()['process_boot_id']
                try:
                    claimed, previous = await _join_owned(asyncio.create_task(asyncio.to_thread(_claim_native, custody, generation, stop)))
                except (ValueError, sqlite3.Error, OSError) as exc:
                    logger.error('Native run requires recovery: %s', exc)
                    claimed, previous = False, {}
                if not claimed and stop.is_set():
                    return
                if not claimed:
                    runtime.set_native_lifecycle('recovery_required', generation=previous.get('generation'),
                                                 reason='Previous native run needs recovery')
                    logger.warning('Native admission closed; identity presence and configuration polling remain active')
                    await asyncio.wait((polling, terminated), return_when=asyncio.FIRST_COMPLETED)
                    if polling.done():
                        await polling
                        if not stop.is_set():
                            raise RuntimeError('Configuration polling stopped before its owner')
                    return
                runtime.set_native_lifecycle('starting', generation=generation)
                if stop.is_set():
                    return
                options = {"telemetry_socket": telemetry_socket} if telemetry_socket is not None else {}
                if handover is not None:
                    options["handover"] = handover
                native = asyncio.create_task(asyncio.to_thread(_run_native, runtime, native_stop, **options))
                await asyncio.wait((native, polling, terminated), return_when=asyncio.FIRST_COMPLETED)
                if polling.done():
                    await polling
                    if not stop.is_set():
                        raise RuntimeError('Configuration polling stopped before its owner')
                if native.done():
                    await native
                    if not stop.is_set():
                        if handover is None or handover.candidate is None or not runtime.native_shutdown_verified:
                            raise RuntimeError('Native coordinator stopped before its owner')
            finally:
                try:
                    try:
                        await _finish_native(native, native_stop)
                    finally:
                        if native is not None and runtime.native_shutdown_verified:
                            await _join_owned(asyncio.create_task(asyncio.to_thread(custody.finish, generation)))
                            runtime.set_native_lifecycle('stopped', generation=generation)
                    if (runtime.native_shutdown_verified and handover is not None
                            and handover.candidate is not None and not stop.is_set()):
                        receipt = await _join_owned(asyncio.create_task(asyncio.to_thread(
                            runtime.record_handover, handover.candidate)))
                        handover.receipt_id = receipt["receipt_id"]
                finally:
                    if telemetry_socket is not None:
                        telemetry_socket.close()
                    selected.cancel()
                    terminated.cancel()
                    await asyncio.gather(selected, terminated, return_exceptions=True)
    finally:
        if polling is not None and polling.done() and not polling.cancelled():
            polling.result()


async def _main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    inherited_udp = None
    handover = IdleHandover()
    try:
        attempt_id, inherited_udp = receive_handover()
        await run_installed(stop, handover=handover, attempt_id=attempt_id, inherited_udp=inherited_udp)
        if handover.receipt_id is not None and not stop.is_set():
            try:
                handover.exec()
            except OSError:
                logger.exception('Could not launch the selected companion configuration; reopening the verified prior start')
                if not stop.is_set():
                    if handover.udp is not None:
                        handover.udp.close()
                    handover.exec(recover=True)
    finally:
        handover.close()
        if inherited_udp is not None:
            inherited_udp.close()
        for signum in signals:
            loop.remove_signal_handler(signum)


def main():
    try:
        paths = _installed_paths()
        paths.initialize()
        if 'MDS_LOG_DIR' not in os.environ and 'DRONE_LOG_FILE' not in os.environ:
            logs = paths.mode_root / 'logs'
            if logs.resolve() != logs:
                raise ValueError('Installed log directory cannot redirect through symlinks')
            os.environ['MDS_LOG_DIR'] = str(logs)
        init_drone_logging()
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(_main())
    except Exception as exc:
        logger.error('Installed companion startup failed: %s', exc, exc_info=True)
        return 1
    return 0
