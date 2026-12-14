#!/usr/bin/env python3
"""
Coordinator Application for Drone Management

This script initializes and coordinates various components of the drone management system:
- Logging setup with log rotation.
- MAVLink communication.
- Drone communication and mission scheduling.
- LED control based on connectivity status.
- Systemd watchdog notifications.

Key components:
    - ConnectivityChecker: Pings a specified IP and updates LED status.
    - DroneCommunicator and DroneAPIServer: Handle communication and HTTP server.
    - HeartbeatSender: Sends regular heartbeat signals.
    - PosIDAutoDetector: Automatically detects position ID (if enabled).
"""

import os
import sys
import time
import threading
import datetime
import sdnotify  # For systemd watchdog notifications
import asyncio  # For async mission scheduling
from contextlib import contextmanager, ExitStack
from enum import Enum
from typing import Callable, Optional, Any

# Import necessary modules and classes
from src.drone_config import DroneConfig
from src.local_mavlink_controller import LocalMavlinkController
from src.drone_communicator import DroneCommunicator
from src.drone_setup import DroneSetup
from src.params import Params
# MavlinkManager REMOVED - MAVLink routing is now EXTERNAL:
#   - SITL: run_mavlink_router.sh started by startup_sitl.sh
#   - Real: mavlink-anywhere systemd service (user must configure)
from src.drone_api_server import DroneAPIServer
from src.led_controller import LEDController
from src.connectivity_checker import ConnectivityChecker
from src.enums import State  # Import State enum
from src.led_colors import LEDColors, LEDState  # Unified LED color system
from src.heartbeat_sender import HeartbeatSender
from src.pos_id_auto_detector import PosIDAutoDetector  # Import the new class

# Unified logging system
from mds_logging.drone import init_drone_logging
from mds_logging import get_logger, register_component

register_component("coordinator", "drone", "System initialization and heartbeat")
logger = get_logger("coordinator")

# -----------------------------------------------------------------------------
# Startup State Machine
# -----------------------------------------------------------------------------

class StartupState(Enum):
    """Tracks coordinator startup progress for diagnostics and LED feedback."""
    INITIALIZING = "initializing"
    LED_INIT = "led_init"
    MAVLINK_INIT = "mavlink_init"
    COMMUNICATOR_INIT = "communicator_init"
    API_SERVER_INIT = "api_server_init"
    HEARTBEAT_INIT = "heartbeat_init"
    DRONE_SETUP_INIT = "drone_setup_init"
    VALIDATION = "validation"
    READY = "ready"
    FAILED = "failed"


class StartupError(Exception):
    """Exception raised when a startup component fails to initialize."""
    pass


# Current startup state (for diagnostics)
_startup_state = StartupState.INITIALIZING


def safe_init(
    name: str,
    init_func: Callable[[], Any],
    led_controller_instance=None,
    critical: bool = True
) -> Optional[Any]:
    """
    Safely initialize a component with error handling and LED feedback.

    Args:
        name: Human-readable component name for logging
        init_func: Function that initializes the component
        led_controller_instance: Optional LED controller for status feedback
        critical: If True, raises StartupError on failure; if False, logs warning and returns None

    Returns:
        The result of init_func(), or None if non-critical and failed

    Raises:
        StartupError: If critical=True and initialization fails
    """
    global _startup_state
    try:
        logger.info(f"Initializing {name}...")
        result = init_func()
        logger.info(f"{name} initialized successfully")
        return result
    except Exception as e:
        _startup_state = StartupState.FAILED
        logger.error(f"Failed to initialize {name}: {e}", exc_info=True)

        if led_controller_instance:
            try:
                led_controller_instance.set_color(*LEDColors.ERROR)
            except Exception:
                pass

        if critical:
            raise StartupError(f"{name} initialization failed: {e}") from e
        else:
            logger.warning(f"{name} failed but marked non-critical, continuing...")
            return None


def validate_startup_prerequisites(*, native_context=None) -> bool:
    """
    Validate that necessary files and configurations exist before starting.

    Returns:
        True if all prerequisites are met, False otherwise
    """
    issues = []

    # Check config file exists
    config_file = Params.config_file_name
    if native_context is None and not os.path.exists(config_file):
        issues.append(f"Config file not found: {config_file}")

    # Check venv exists (for real mode)
    if not Params.sim_mode:
        venv_python = os.path.join(os.path.dirname(__file__), 'venv', 'bin', 'python')
        if not os.path.exists(venv_python):
            logger.warning(f"venv not found at expected location (non-critical)")

    if issues:
        for issue in issues:
            logger.error(f"Startup prerequisite failed: {issue}")
        return False

    logger.info("Startup prerequisites validated")
    return True


# -----------------------------------------------------------------------------
# Global Variables and Component Initialization
# -----------------------------------------------------------------------------

# mavlink_manager REMOVED - external routing via mavlink-anywhere/run_mavlink_router.sh
global_telemetry = {}
run_telemetry_thread = threading.Event()
run_telemetry_thread.set()
drones = {}
params = Params()
drone_config = None
drone_comms = None
drone_setup = None
heartbeat_sender = None
connectivity_checker = None
pos_id_auto_detector = None
api_server = None

# Initialize LEDController instance if not in simulation mode
if not Params.sim_mode:
    try:
        led_controller = LEDController.get_instance()  # Get the singleton instance
    except Exception as e:
        logger.error("Failed to initialize LEDController: %s", e)
        led_controller = None
else:
    led_controller = None

# Initialize systemd notifier for watchdog notifications
notifier = sdnotify.SystemdNotifier()

# -----------------------------------------------------------------------------
# Mission Scheduling Functions
# -----------------------------------------------------------------------------

@contextmanager
def mission_scheduler(drone_setup_instance, stop_event, *, idle_check=None):
    """Keep the scheduler loop alive until command listeners have drained."""
    ready = threading.Event()
    scheduler_stop = threading.Event()
    failures = []

    def run():
        try:
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                if idle_check is None:
                    runner.run(schedule_missions_async(drone_setup_instance, scheduler_stop, ready))
                else:
                    runner.run(schedule_missions_async(drone_setup_instance, scheduler_stop, ready, idle_check=idle_check))
        except BaseException as exc:
            failures.append(exc)
        finally:
            ready.set()
            stop_event.set()

    thread = threading.Thread(target=run, name='mission-scheduler')

    def check():
        if failures:
            raise RuntimeError('Mission scheduler failed') from failures[0]
        if not scheduler_stop.is_set() and not thread.is_alive():
            raise RuntimeError('Mission scheduler stopped before its owner')

    try:
        thread.start()
        ready.wait()
        check()
        yield check
        check()
    finally:
        scheduler_stop.set()
        if thread.ident is not None:
            thread.join()
        check()  # A teardown failure can first arrive during the final join.


async def schedule_missions_async(drone_setup_instance, stop_event, ready, *, idle_check=None):
    """
    Asynchronous function that continuously schedules missions.
    Notifies the systemd watchdog and logs state changes (not every tick).
    """
    drone_setup_instance.bind_mission_event_loop()
    ready.set()
    # Track last state to implement change-based logging
    last_mission = None
    last_state = None
    last_trigger_time = None
    last_summary_time = 0
    SUMMARY_INTERVAL = 60  # Log status summary every 60 seconds

    try:
        while not stop_event.is_set():
            notifier.notify("WATCHDOG=1")
            current_time = int(time.time())

            # Detect changes
            mission_changed = drone_config.mission != last_mission
            state_changed = drone_config.state != last_state
            trigger_changed = drone_config.trigger_time != last_trigger_time

            # Log only on state changes (INFO level - visible)
            if mission_changed or state_changed or trigger_changed:
                changes = []
                if mission_changed:
                    changes.append(f"Mission: {last_mission} → {drone_config.mission}")
                if state_changed:
                    changes.append(f"State: {last_state} → {drone_config.state}")
                if trigger_changed:
                    changes.append(f"Trigger: {last_trigger_time} → {drone_config.trigger_time}")

                logger.info(f"Scheduler state change: {', '.join(changes)}")

                # Update tracked values
                last_mission = drone_config.mission
                last_state = drone_config.state
                last_trigger_time = drone_config.trigger_time

            # Periodic summary (every SUMMARY_INTERVAL seconds) - helps confirm system is alive
            elif current_time - last_summary_time >= SUMMARY_INTERVAL:
                logger.debug(
                    f"Scheduler status: Mission={drone_config.mission}, "
                    f"State={drone_config.state}, Trigger={drone_config.trigger_time}"
                )
                last_summary_time = current_time

            await drone_setup_instance.schedule_mission()
            if idle_check is not None:
                await idle_check()
            await asyncio.sleep(1.0 / params.schedule_mission_frequency)
    finally:
        await drone_setup_instance.drain_command_bookkeeping()

# -----------------------------------------------------------------------------
# Main Loop
# -----------------------------------------------------------------------------

def main_loop(*, stop_event, check_workers):
    """
    Main loop of the coordinator application.
    Monitors drone state changes, updates LED status via ConnectivityChecker,
    sends watchdog notifications, and manages thread cleanup on exit.
    """
    global connectivity_checker

    connectivity_checker = ConnectivityChecker(params, led_controller)

    try:
        logger.info("Starting the main loop...")
        # Note: LED already set to IDLE_CONNECTED in main() before entering loop

        logger.info("Native services started.")

        last_state_value = None
        last_mission_value = None

        while not stop_event.is_set():
            check_workers()
            notifier.notify("WATCHDOG=1")
            current_state = drone_config.state
            current_mission = drone_config.mission

            # Log mission changes
            if current_mission != last_mission_value:
                drone_config.last_mission = last_mission_value
                last_mission_value = current_mission
                logger.info(f"Drone mission changed to {current_mission}")

            # Handle state changes and associated actions
            if current_state != last_state_value:
                last_state_value = current_state
                logger.info(f"Drone state changed to {current_state}")

                if current_state == State.IDLE.value:
                    # In IDLE state, start connectivity checking only if no mission
                    # and if connectivity check is enabled via params.
                    if current_mission == 0 and params.enable_connectivity_check:
                        if not connectivity_checker.is_running:
                            connectivity_checker.start()
                            logger.debug("Connectivity checker started.")
                    logger.debug("Drone is idle on ground (state == IDLE).")
                elif current_state == State.MISSION_READY.value:
                    # Stop connectivity checking and set LED to Orange when armed
                    if connectivity_checker.is_running:
                        connectivity_checker.stop()
                        logger.debug("Connectivity checker stopped.")
                    if led_controller:
                        led_controller.set_color(*LEDColors.MISSION_ARMED)  # Orange
                    logger.debug(f"Trigger time received ({drone_config.trigger_time}).")
                elif current_state == State.MISSION_EXECUTING.value:
                    # Stop connectivity checking when mission is triggered
                    if connectivity_checker.is_running:
                        connectivity_checker.stop()
                        logger.debug("Connectivity checker stopped.")
                    logger.info("Mission started (state == TRIGGERED).")
                else:
                    # Unknown state: stop connectivity checking and set LED to Red
                    if connectivity_checker.is_running:
                        connectivity_checker.stop()
                        logger.debug("Connectivity checker stopped.")
                    if led_controller:
                        led_controller.set_color(*LEDColors.ERROR)  # Red
                    logger.warning(f"Unknown drone state: {current_state}")

            stop_event.wait(params.sleep_interval)

    except Exception as e:
        logger.error(f"An error occurred in main loop: {e}", exc_info=True)
        if led_controller:
            led_controller.set_color(*LEDColors.ERROR)  # Red to indicate error
        raise
    finally:
        # Clean up threads and components on exit
        logger.info("Closing threads and cleaning up...")
        if connectivity_checker and connectivity_checker.is_running:
            connectivity_checker.stop()
            logger.info("Connectivity checker stopped.")

# -----------------------------------------------------------------------------
# Main Entry Point
# -----------------------------------------------------------------------------

def main(*, runtime=None, stop_event=None, telemetry_socket=None, handover=None):
    """
    Main entry point for the coordinator application.
    Initializes all necessary components and starts the main loop.

    Uses safe_init() wrapper for error handling and LED feedback during startup.
    """
    global drones, drone_config, drone_comms, drone_setup, heartbeat_sender, _startup_state
    stop_event = stop_event if stop_event is not None else threading.Event()
    if stop_event.is_set():
        return

    # Resolve runtime inputs at startup, never as an import-time file read.
    if runtime is not None:
        drones = runtime.drones
    drone_config = runtime.configuration() if runtime is not None else DroneConfig(drones)
    if drone_config is None:
        logger.info("Awaiting the station's aircraft configuration; presence remains available.")
        return

    logger.info("=" * 60)
    logger.info("Starting the coordinator application...")
    logger.info(f"Mode: {'SIMULATION' if params.sim_mode else 'REAL HARDWARE'}")
    logger.info(f"GCS IP: {params.GCS_IP}")
    logger.info("=" * 60)

    # Set initial LED state
    if led_controller:
        led_controller.set_color(*LEDColors.NETWORK_INIT)  # Blue during init

    # Validate prerequisites
    _startup_state = StartupState.VALIDATION
    if not validate_startup_prerequisites(native_context=drone_config.native_context):
        logger.error("Startup prerequisites not met - check configuration")
        if led_controller:
            led_controller.set_color(*LEDColors.ERROR)
        # Continue anyway for graceful degradation in some cases

    # MAVLink routing is now EXTERNAL:
    #   - SITL: run_mavlink_router.sh started by startup_sitl.sh
    #   - Real: mavlink-anywhere systemd service (user must configure)
    # See docs/guides/mavlink-routing-setup.md for configuration
    logger.info("MAVLink routing expected from external source (mavlink-anywhere or run_mavlink_router.sh)")

    readback_failure = None
    try:
        with ExitStack() as resources:
            # Initialize local MAVLink controller for local operations
            _startup_state = StartupState.MAVLINK_INIT
            local_drone_controller = safe_init(
                "LocalMavlinkController",
                lambda: LocalMavlinkController(drone_config, params, False),
                led_controller,
                critical=True
            )

            resources.callback(local_drone_controller.close)
            if stop_event.is_set():
                return

            # Initialize DroneCommunicator and DroneAPIServer for communications
            _startup_state = StartupState.COMMUNICATOR_INIT
            global api_server
            drone_comms = safe_init(
                "DroneCommunicator",
                lambda: DroneCommunicator(drone_config, params, drones, **(
                    {"telemetry_socket": telemetry_socket} if telemetry_socket is not None else {})),
                led_controller,
                critical=True
            )

            resources.callback(drone_comms.stop_communication)
            if stop_event.is_set():
                return

            _startup_state = StartupState.API_SERVER_INIT
            api_server = safe_init(
                "DroneAPIServer",
                lambda: DroneAPIServer(params, drone_config,
                    command_history=runtime.command_history if runtime is not None else None,
                    project_paths=runtime.paths if runtime is not None else None,
                    native_admission=runtime.native_admission if runtime is not None else None),
                led_controller,
                critical=True
            )

            drone_comms.set_api_server(api_server)
            logger.info("DroneCommunicator's DroneAPIServer set.")

            api_server.set_drone_communicator(drone_comms)
            logger.info("DroneAPIServer's DroneCommunicator set.")

            # Initialize DroneSetup for mission scheduling and execution
            _startup_state = StartupState.DRONE_SETUP_INIT
            global drone_setup
            drone_setup = safe_init(
                "DroneSetup",
                lambda: DroneSetup(params, drone_config, api_server=api_server, command_history=(
                    runtime.command_history if runtime is not None else None)),
                led_controller,
                critical=True
            )
            if drone_setup:
                drone_config.drone_setup = drone_setup

            # Adjust the clock before scheduling work or admitting commands.
            if params.online_sync_time:
                if params.sim_mode:
                    logger.info("Skipping time synchronization in simulation mode.")
                else:
                    drone_setup.synchronize_time()

            if stop_event.is_set():
                return
            if handover is None:
                scheduler = mission_scheduler(drone_setup, stop_event)
            else:
                scheduler = mission_scheduler(drone_setup, stop_event, idle_check=lambda: handover.consider(
                    runtime, drone_setup, drone_comms, stop_event))
            check_scheduler = resources.enter_context(scheduler)
            drone_comms.start_communication()
            logger.info("DroneCommunicator communication started.")

            # Register cleanup before a partial listener/lifespan startup can fail.
            resources.callback(api_server.stop)
            if stop_event.is_set():
                return
            if params.enable_drones_http_server:
                api_server.start()
                logger.info("FastAPI HTTP server started.")

            _startup_state = StartupState.HEARTBEAT_INIT
            heartbeat_sender = runtime.heartbeat if runtime is not None else safe_init(
                "HeartbeatSender", lambda: HeartbeatSender(drone_config), led_controller, critical=False
            )
            if heartbeat_sender and runtime is None:
                resources.callback(heartbeat_sender.stop, wait=True)
                heartbeat_sender.start()

            # Optionally, start the PosIDAutoDetector if auto-detection is enabled
            if params.auto_detection_enabled:
                global pos_id_auto_detector
                pos_id_auto_detector = safe_init(
                    "PosIDAutoDetector",
                    lambda: PosIDAutoDetector(drone_config, params, api_server),
                    led_controller,
                    critical=False  # Non-critical
                )
                if pos_id_auto_detector:
                    resources.callback(pos_id_auto_detector.stop)
                    pos_id_auto_detector.start()
            else:
                logger.info("PosIDAutoDetector is disabled via parameters.")

            # Startup complete - set LED to indicate ready state
            _startup_state = StartupState.READY
            if led_controller:
                led_controller.set_color(*LEDColors.STARTUP_COMPLETE)  # White flash
                time.sleep(0.5)  # Brief flash
                led_controller.set_color(*LEDColors.IDLE_CONNECTED)  # Green

            logger.info("=" * 60)
            logger.info("Coordinator startup complete - entering main loop")
            logger.info("=" * 60)

            # Enter the main application loop
            def check_workers():
                check_scheduler()
                if not local_drone_controller.telemetry_thread.is_alive():
                    raise RuntimeError('Local MAVLink worker stopped before its owner')
                if any(not thread.is_alive() for thread in drone_comms._assignment_threads):
                    raise RuntimeError('Swarm observation worker stopped before its owner')
                for name in ('telemetry_thread', 'command_thread'):
                    thread = getattr(drone_comms, name, None)
                    if thread is not None and thread.ident is not None and not thread.is_alive():
                        raise RuntimeError('UDP communication worker stopped before its owner')
                if params.enable_drones_http_server:
                    api_server.check_running()

            if stop_event.is_set():
                return
            check_workers()
            if runtime is not None:
                try:
                    observations = {}
                    if handover is not None:
                        observations["origin_readback"] = api_server._get_origin_from_gcs()
                    if telemetry_socket is not None:
                        observations["udp_binding"] = drone_comms.sock.getsockname()
                    runtime.native_started(drone_config, **observations)
                except ValueError as exc:
                    if handover is None or not runtime.handover_start:
                        raise
                    # The admission gate stayed closed. Run every teardown before reporting release.
                    readback_failure = exc
                else:
                    resources.callback(runtime.native_stopped, drone_config)
                    logger.info("Managed native configuration activated.")
            if readback_failure is None:
                main_loop(stop_event=stop_event, check_workers=check_workers)

        if runtime is not None:
            runtime.native_drained(drone_config, spawned_children=(drone_setup.controller_spawn_attempted
                                   or api_server.native_helper_spawn_attempted))
        if readback_failure is not None:
            raise readback_failure

    except StartupError as e:
        _startup_state = StartupState.FAILED
        logger.critical(f"Startup failed: {e}")
        if led_controller:
            led_controller.set_color(*LEDColors.ERROR)
        sys.exit(1)
    except Exception as e:
        _startup_state = StartupState.FAILED
        logger.critical(f"Unexpected error during startup: {e}", exc_info=True)
        if led_controller:
            led_controller.set_color(*LEDColors.ERROR)
        sys.exit(1)

if __name__ == "__main__":
    init_drone_logging()
    main()
