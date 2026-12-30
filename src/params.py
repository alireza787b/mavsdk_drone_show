# src/params.py

import os
from pathlib import Path

from mds_logging import get_logger
from src.settings.deployment_profile import load_deployment_profile
from src.settings.env_registry import EnvRegistryError, coerce_value, shipped_setting
from src.settings.swarm_policy import resolve_swarm_settings
from src.settings.precision_move_policy import resolve_precision_move_settings
from src.settings.runtime import preload_local_env, resolve_runtime_mode
from src.mission_timing import resolve_show_preparation_seconds
from src.drone_api_routes import (
    DRONE_COMMANDS_ROUTE,
    DRONE_LIVE_ARMABILITY_ROUTE,
    DRONE_LOCAL_POSITION_ROUTE,
    DRONE_NAVIGATION_GLOBAL_ORIGIN_ROUTE,
    DRONE_NAVIGATION_HOME_ROUTE,
    DRONE_POSITION_DEVIATION_ROUTE,
    DRONE_STATE_ROUTE,
)
from src.gcs_api_routes import GCS_FLEET_HEARTBEATS_ROUTE
import math

logger = get_logger("params")

# ===================================================================================
# LOCAL CONFIGURATION LOADING
# ===================================================================================
# Load local overrides from /etc/mds/local.env if it exists.
# This allows per-drone configuration without modifying the repository.
#
# Effective priority after this preload step:
#   process environment > /etc/mds/local.env > hardcoded defaults
#
# See tools/local.env.template for available settings.
# ===================================================================================
_local_env_path = preload_local_env(logger)
_deployment_profile = load_deployment_profile()


def _safe_int(value: str, default: int) -> int:
    """Safely convert string to int with fallback to default."""
    try:
        return int(value)
    except (ValueError, TypeError):
        logger.warning(f"Invalid integer value '{value}', using default {default}")
        return default


def _safe_float(value: str, default: float) -> float:
    """Safely convert string to float with fallback to default."""
    try:
        parsed = float(value)
        if not math.isfinite(parsed):
            logger.warning(
                f"Non-finite float value {value!r}, using default {default}"
            )
            return default
        return parsed
    except (ValueError, TypeError, OverflowError):
        logger.warning(f"Invalid float value '{value}', using default {default}")
        return default


def _registered_env_value(name):
    definition = shipped_setting(name)
    try:
        value = coerce_value(definition, os.environ.get(name, definition.default), canonical_choices=True)
    except EnvRegistryError:
        logger.warning("Invalid setting %s; using the release default", name)
        value = coerce_value(definition, definition.default, canonical_choices=True)
    return value


def _registered_env_number(name, parse):
    return parse(_registered_env_value(name), shipped_setting(name).default)


def _env_flag(name: str, default: bool) -> bool:
    """Read a boolean feature flag from environment or local.env."""
    value = os.environ.get(name)
    if value is None:
        return default

    normalized = value.strip().lower()
    if normalized in {'1', 'true', 'yes', 'on'}:
        return True
    if normalized in {'0', 'false', 'no', 'off'}:
        return False

    logger.warning(f"Invalid boolean value for {name!r}: {value!r}. Using default {default}.")
    return default


def _positive_env_float(name: str, default: float) -> float:
    """Load a finite, positive setting or use its default."""
    value = _safe_float(os.environ.get(name, str(default)), default)
    if not math.isfinite(value) or value <= 0:
        logger.warning("Invalid positive setting %s=%r, using %s", name, value, default)
        return default
    return value


# Fleet Ops verification starts immediately after asynchronous UPDATE_CODE
# dispatch, so its budget covers the node's complete sync/reconcile/restart
# lifecycle rather than only the final git-status request. Keep this default in
# one importable location so the verifier and command tracker cannot drift.
DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC = 150.0
MIN_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC = 30.0
MAX_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC = 900.0


def resolve_gcs_git_sync_verify_timeout_sec(value=None) -> float:
    """Return a finite, positive Fleet Ops verification budget.

    Invalid or out-of-policy overrides fall back to the evidence-based default
    rather than turning verification into an immediate false failure or an
    effectively unbounded operator wait.
    """
    raw_value = (
        os.environ.get(
            "MDS_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC",
            str(DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC),
        )
        if value is None
        else value
    )
    try:
        timeout_sec = float(raw_value)
    except (TypeError, ValueError):
        timeout_sec = math.nan

    if not math.isfinite(timeout_sec) or not (
        MIN_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC
        <= timeout_sec
        <= MAX_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC
    ):
        logger.warning(
            "Invalid MDS_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC %r; expected %.0f..%.0f "
            "seconds, using default %.0f",
            raw_value,
            MIN_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC,
            MAX_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC,
            DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC,
        )
        return DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC

    return timeout_sec


_swarm_settings = resolve_swarm_settings(os.environ, fallback=True, warn=logger.warning)
_precision_move_settings = resolve_precision_move_settings(os.environ, fallback=True, warn=logger.warning)


class Params:
    """
    Params class manages configuration settings for the drone system.

    Canonical runtime mode is `MDS_MODE=real|sitl`.

    This class contains class variables that can be accessed throughout the code
    without instantiation. The variables are initialized at module load time,
    and depend on the operational mode.

    Attributes:
        sim_mode (bool): Indicates if the system is in simulation mode.
        config_file_name (str): Filename for the configuration file (JSON).
        swarm_file_name (str): Filename for the swarm file (JSON).
        GIT_BRANCH (str): Git branch name used for synchronization.
        (Other attributes as per project requirements.)
    """

    runtime_mode_info = resolve_runtime_mode()
    runtime_mode = runtime_mode_info.mode
    mode_source = runtime_mode_info.source
    sim_mode = runtime_mode_info.sim_mode

    # Optional online configuration endpoints.
    # Managed companions use selected external project data. These URLs are
    # optional inputs for standalone deployments with an external publisher.
    config_url = os.environ.get('MDS_CONFIG_URL', '')
    swarm_url = os.environ.get('MDS_SWARM_URL', '')

    # Git Configuration
    # ===================================================================================
    # REPOSITORY CONFIGURATION: Environment Variable Support
    # ===================================================================================
    # These settings use canonical MDS_* variables for advanced deployments.
    #
    # Git-tracked repo defaults now come from deployment/defaults.env.
    # Host-local runtime env files still override them when present.
    #
    # FOR ADVANCED USERS (Custom Forks):
    #   - Set environment variables before running any MDS scripts:
    #     export MDS_REPO_URL="git@github.com:yourcompany/your-fork.git"
    #     export MDS_BRANCH="your-production-branch"
    #   - All Python components (GCS server, functions, etc.) automatically use your config
    #
    # ENVIRONMENT VARIABLES:
    #   MDS_REPO_URL       - Git repository URL (SSH or HTTPS)
    #   MDS_BRANCH         - Git branch name
    # ===================================================================================
    # Legacy readers may still inspect this attribute. Runtime publication is retired.
    GIT_AUTO_PUSH = False
    GIT_REPO_URL = os.environ.get('MDS_REPO_URL', _deployment_profile.repo_url_ssh)
    GIT_BRANCH = os.environ.get('MDS_BRANCH', _deployment_profile.branch)

    # ===================================================================================
    # GCS (Ground Control Station) CONFIGURATION
    # ===================================================================================
    # Central GCS IP address used by all drones for:
    #   - Heartbeat sending
    #   - MAVLink routing
    #   - Telemetry reporting
    #   - API communication
    #   - Origin coordinate fetching
    #
    # Mode-specific GCS IP configuration:
    #   - SITL: Uses Docker gateway (172.18.0.1)
    #   - Real: Uses Tailscale/physical network IP
    #
    # Override via process env or /etc/mds/local.env.
    # For real deployments, prefer host runtime env files over editing this module.
    # ===================================================================================
    if sim_mode:
        GCS_IP = os.environ.get('MDS_GCS_IP', _deployment_profile.sitl_gcs_ip)
    else:
        GCS_IP = os.environ.get('MDS_GCS_IP', _deployment_profile.real_gcs_ip)

    gcs_api_port = _safe_int(
        os.environ.get('MDS_GCS_API_PORT', str(_deployment_profile.gcs_api_port)),
        _deployment_profile.gcs_api_port,
    )
    connectivity_check_ip = os.environ.get('MDS_CONNECTIVITY_IP', GCS_IP)
    connectivity_check_port = _safe_int(os.environ.get('MDS_CONNECTIVITY_PORT', str(gcs_api_port)), gcs_api_port)
    connectivity_check_interval = 10       # Interval in seconds between connectivity checks

    # Conditional Configuration File Names based on sim_mode
    if sim_mode:
        config_file_name = "config_sitl.json"
        swarm_file_name = "swarm_sitl.json"
    else:
        config_file_name = "config.json"
        swarm_file_name = "swarm.json"

    # General Settings
    enable_drones_http_server = True  # Enable HTTP server on drones
    single_drone = False              # Enable single drone mode
    offline_config = _env_flag('MDS_LOCAL_CONFIG_MODE', True)   # Read config.json locally by default
    offline_swarm = _env_flag('MDS_LOCAL_SWARM_MODE', True)     # Read swarm.json locally by default
    default_sitl = True               # Use default 14550 port for single drone simulation
    online_sync_time = True           # Report OS clock synchronization at real companion startup
    # Smart Swarm runtime policy. These are the single source of truth for
    # transport freshness, formation admission, and follower motion shaping.
    SMART_SWARM_CONTROL_RATE_HZ = float(_swarm_settings['MDS_SMART_SWARM_CONTROL_RATE_HZ'])
    SMART_SWARM_HTTP_FALLBACK_RATE_HZ = float(_swarm_settings['MDS_SMART_SWARM_HTTP_FALLBACK_RATE_HZ'])
    SMART_SWARM_CONFIG_REFRESH_INTERVAL_SEC = float(_swarm_settings['MDS_SMART_SWARM_CONFIG_REFRESH_INTERVAL_SEC'])
    SMART_SWARM_CONFIG_RECONCILE_INTERVAL_SEC = float(_swarm_settings['MDS_SMART_SWARM_CONFIG_RECONCILE_INTERVAL_SEC'])
    SMART_SWARM_CONFIG_BACKOFF_MAX_SEC = float(_swarm_settings['MDS_SMART_SWARM_CONFIG_BACKOFF_MAX_SEC'])
    SMART_SWARM_SOURCE_MAX_AGE_SEC = float(_swarm_settings['MDS_SMART_SWARM_SOURCE_MAX_AGE_SEC'])
    SMART_SWARM_OWN_STATE_MAX_AGE_SEC = float(_swarm_settings['MDS_SMART_SWARM_OWN_STATE_MAX_AGE_SEC'])
    SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC = float(_swarm_settings['MDS_SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC'])
    SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC'])
    SMART_SWARM_HARD_STALE_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC'])
    SMART_SWARM_LEADER_STATE_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_LEADER_STATE_TIMEOUT_SEC'])
    SMART_SWARM_GCS_CONFIG_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_GCS_CONFIG_TIMEOUT_SEC'])
    SMART_SWARM_GCS_NOTIFY_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_GCS_NOTIFY_TIMEOUT_SEC'])
    SMART_SWARM_USE_REALTIME_STREAM = _swarm_settings['MDS_SMART_SWARM_USE_REALTIME_STREAM'] == 'true'
    SMART_SWARM_ENABLE_HTTP_FALLBACK = _swarm_settings['MDS_SMART_SWARM_ENABLE_HTTP_FALLBACK'] == 'true'
    SMART_SWARM_PEER_PATH_QUALITY_ENABLED = _swarm_settings['MDS_SMART_SWARM_PEER_PATH_QUALITY_ENABLED'] == 'true'
    SMART_SWARM_STATE_STREAM_RATE_HZ = int(_swarm_settings['MDS_SMART_SWARM_STATE_STREAM_RATE_HZ'])
    SMART_SWARM_STREAM_CONNECT_TIMEOUT_SEC = float(_swarm_settings['MDS_SMART_SWARM_STREAM_CONNECT_TIMEOUT_SEC'])
    SMART_SWARM_STREAM_BACKOFF_INITIAL_SEC = float(_swarm_settings['MDS_SMART_SWARM_STREAM_BACKOFF_INITIAL_SEC'])
    SMART_SWARM_STREAM_BACKOFF_MAX_SEC = float(_swarm_settings['MDS_SMART_SWARM_STREAM_BACKOFF_MAX_SEC'])
    SMART_SWARM_STREAM_PREDICT_GRACE_SEC = float(_swarm_settings['MDS_SMART_SWARM_STREAM_PREDICT_GRACE_SEC'])
    SMART_SWARM_USE_LOCAL_NED_WHEN_VALID = False
    SMART_SWARM_POSITION_GAIN = float(_swarm_settings['MDS_SMART_SWARM_POSITION_GAIN'])
    SMART_SWARM_KV = float(_swarm_settings['MDS_SMART_SWARM_VELOCITY_GAIN'])
    SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD = float(_swarm_settings['MDS_SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD'])
    SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S = float(_swarm_settings['MDS_SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S'])
    SMART_SWARM_MAX_VERTICAL_SPEED_M_S = float(_swarm_settings['MDS_SMART_SWARM_MAX_VERTICAL_SPEED_M_S'])
    SMART_SWARM_MAX_ACCELERATION_M_S2 = float(_swarm_settings['MDS_SMART_SWARM_MAX_ACCELERATION_M_S2'])
    SMART_SWARM_MAX_JERK_M_S3 = float(_swarm_settings['MDS_SMART_SWARM_MAX_JERK_M_S3'])
    SMART_SWARM_MAX_COMMAND_DT_SEC = 0.1
    SMART_SWARM_MAX_YAW_RATE_DEG_S = float(_swarm_settings['MDS_SMART_SWARM_MAX_YAW_RATE_DEG_S'])
    SMART_SWARM_CAPTURE_HORIZONTAL_M = float(_swarm_settings['MDS_SMART_SWARM_CAPTURE_HORIZONTAL_M'])
    SMART_SWARM_CAPTURE_VERTICAL_M = float(_swarm_settings['MDS_SMART_SWARM_CAPTURE_VERTICAL_M'])
    SMART_SWARM_CAPTURE_STABLE_SEC = float(_swarm_settings['MDS_SMART_SWARM_CAPTURE_STABLE_SEC'])
    SMART_SWARM_TRACKING_HORIZONTAL_M = float(_swarm_settings['MDS_SMART_SWARM_TRACKING_HORIZONTAL_M'])
    SMART_SWARM_TRACKING_VERTICAL_M = float(_swarm_settings['MDS_SMART_SWARM_TRACKING_VERTICAL_M'])
    SMART_SWARM_POSITION_DEADBAND_M = float(_swarm_settings['MDS_SMART_SWARM_POSITION_DEADBAND_M'])
    SMART_SWARM_VERTICAL_DEADBAND_M = float(_swarm_settings['MDS_SMART_SWARM_VERTICAL_DEADBAND_M'])
    SMART_SWARM_POSITION_FILTER_TIME_CONSTANT_SEC = float(_swarm_settings['MDS_SMART_SWARM_POSITION_FILTER_TIME_CONSTANT_SEC'])
    SMART_SWARM_POSITION_SOFTENING_M = float(_swarm_settings['MDS_SMART_SWARM_POSITION_SOFTENING_M'])
    SMART_SWARM_VERTICAL_SOFTENING_M = float(_swarm_settings['MDS_SMART_SWARM_VERTICAL_SOFTENING_M'])
    
    # minimum seconds between successive elections
    SMART_SWARM_LEADER_ELECTION_COOLDOWN_SEC = float(_swarm_settings['MDS_SMART_SWARM_LEADER_ELECTION_COOLDOWN_SEC'])
    # Retain the assigned leader in Hold until stable data permits same-session
    # rejoin. The wait setting bounds opt-in election, not default rejoining.
    SMART_SWARM_LEADER_LOSS_STRATEGY = _swarm_settings['MDS_SMART_SWARM_LEADER_LOSS_STRATEGY']
    SMART_SWARM_LEADER_RECOVERY_WAIT_SEC = float(_swarm_settings['MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC'])
    SMART_SWARM_LEADER_RECOVERY_STABLE_SEC = float(_swarm_settings['MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC'])
    SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC = float(_swarm_settings['MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC'])

    csv_dt = 0.05                     # default step time of the processed CSV file to generate (s)



    # API Server Configuration
    drone_api_port = _safe_int(
        os.environ.get('MDS_DRONE_API_PORT', str(_deployment_profile.drone_api_port)),
        _deployment_profile.drone_api_port,
    )
    polling_interval = 1                    # Default companion telemetry subscription interval in seconds
    telem_poll_interval = _registered_env_number("MDS_GCS_TELEMETRY_POLL_INTERVAL_SEC", _safe_float)
    GCS_TELEMETRY_REQUEST_TIMEOUT_SEC = _registered_env_number("MDS_GCS_TELEMETRY_REQUEST_TIMEOUT_SEC", _safe_float)
    GCS_TELEMETRY_WS_CONNECT_TIMEOUT_SEC = _registered_env_number("MDS_GCS_TELEMETRY_WS_CONNECT_TIMEOUT_SEC", _safe_float)
    GCS_TELEMETRY_WS_IDLE_TIMEOUT_SEC = _registered_env_number("MDS_GCS_TELEMETRY_WS_IDLE_TIMEOUT_SEC", _safe_float)
    GCS_GIT_STATUS_POLL_INTERVAL_SEC = _registered_env_number("MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC", _safe_int)
    GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC = _registered_env_number("MDS_GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC", _safe_float)
    get_drone_state_URI = DRONE_STATE_ROUTE.lstrip('/')  # Canonical drone state route
    send_drone_command_URI = DRONE_COMMANDS_ROUTE.lstrip('/')  # Canonical drone command route

    # GCS telemetry polling logs
    POLLING_QUIET_MODE = True               # Suppress routine polling success messages
    ERROR_REPORT_THROTTLE = 20              # Report recurring errors every N occurrences

    # Ultra-Quiet Mode Settings
    ULTRA_QUIET_MODE = True                 # Enable ultra-quiet mode for production
    SUPPRESS_RECOVERY_MESSAGES = True       # Don't log every recovery event
    MIN_ERROR_THRESHOLD = 5                 # Minimum errors before logging starts

    get_drone_home_URI = DRONE_NAVIGATION_HOME_ROUTE.lstrip('/')  # Canonical drone home route
    get_drone_gps_origin_URI = DRONE_NAVIGATION_GLOBAL_ORIGIN_ROUTE.lstrip('/')  # Canonical drone origin route
    get_live_armability_URI = DRONE_LIVE_ARMABILITY_ROUTE.lstrip('/')  # Canonical drone live-armability route
    get_drone_local_position_URI = DRONE_LOCAL_POSITION_ROUTE.lstrip('/')  # Canonical LOCAL_POSITION_NED route

    get_position_deviation_URI = DRONE_POSITION_DEVIATION_ROUTE.lstrip('/')
    acceptable_deviation = 3.0              # Acceptable deviation in meters

    TELEMETRY_POLLING_TIMEOUT = 10  # Threshold in seconds to check for telemetry timeout
    HTTP_REQUEST_TIMEOUT = 5        # Timeout in seconds for HTTP requests
    PRESENCE_RECENT_LOSS_SEC = _safe_float(os.getenv('MDS_PRESENCE_RECENT_LOSS_SEC', '30'), 30.0)
    PRESENCE_STALE_SEC = _safe_float(os.getenv('MDS_PRESENCE_STALE_SEC', '60'), 60.0)
    PRESENCE_LONG_OFFLINE_SEC = _safe_float(os.getenv('MDS_PRESENCE_LONG_OFFLINE_SEC', '300'), 300.0)
    # Display-only stale cue; Overview retention uses canonical PRESENCE_STALE_SEC.
    OVERVIEW_STALE_SEC = _safe_float(os.getenv('MDS_OVERVIEW_STALE_SEC', '10'), 10.0)

    enable_default_subscriptions = True  # All drones subscribe to each other for continuous polling
    
    enable_connectivity_check  = True # Enable Connectivity check Thread to ping GCS

    # Environment Mode - controls logging verbosity
    # Set ENV_MODE environment variable to 'production' for cleaner logs
    env_mode = os.getenv('ENV_MODE', 'production')  # Default to production (less verbose)

    local_mavlink_refresh_interval = 0.1  # Refresh interval for local MAVLink connection

    # -------------------------------------------------------------------------
    # MAVLink Ports Configuration
    # -------------------------------------------------------------------------
    # MAVLink routing is EXTERNAL (not managed by this application):
    #   - SITL: tools/run_mavlink_router.sh (started by startup_sitl.sh)
    #   - Real hardware: mavlink-anywhere systemd service
    # See docs/guides/mavlink-routing-setup.md for setup instructions.
    #
    # These ports must match the external router configuration:
    mavsdk_port = 14540                # MAVSDK SDK connection
    local_mavlink_port = 12550         # LocalMavlinkController (pymavlink telemetry)
    LOCAL_MAVLINK_TIMEOUT_SEC = 5      # Per-read timeout for local pymavlink listener
    LOCAL_MAVLINK_RECONNECT_AFTER_TIMEOUTS = 3  # Re-open listener after repeated silence
    LOCAL_MAVLINK_STALE_TIMEOUT_SEC = 15  # Treat the local telemetry feed as stale after this many seconds without updates
    local_mavlink2rest_port = 14569    # mavlink2rest REST API bridge
    gcs_mavlink_port = 14550           # Ground Control Station (QGC)

    # Serial port defaults (used as fallback in drone_config if not specified in config)
    # These are reference values for mavlink-anywhere configuration on real hardware
    serial_mavlink_port = '/dev/ttyS0' # Default serial port (Raspberry Pi UART)
    serial_baudrate = 57600            # Default serial baudrate

    hard_reboot_command_enabled = True  # Allow hard reboot commands (ensure root privileges)
    force_reboot = True

    schedule_mission_frequency = 2  # Frequency for scheduling missions

    # Sleep Interval for Main Loop
    sleep_interval = 0.1           # Sleep interval for the main loop in seconds
    trigger_sooner_seconds = 4     # Trigger mission a bit early to compensate for initialization
    # Python/MAVSDK setup only: the show executor still waits for its exact
    # synchronized timestamp before arming. Does not advance other actions.
    SYNCHRONIZED_SHOW_PREPARATION_SEC = resolve_show_preparation_seconds(
        os.environ.get("MDS_SYNCHRONIZED_SHOW_PREPARATION_SEC")
    )

    max_takeoff_alt = 100          # Maximum allowable takeoff altitude
    default_takeoff_alt = 10       # Default takeoff altitude
    SWARM_CAPTURE_ACQUISITION_TIMEOUT_SEC = _registered_env_number("MDS_SWARM_CAPTURE_ACQUISITION_TIMEOUT_SEC", _safe_float)
    SWARM_CAPTURE_MAX_SOURCE_AGE_SEC = _registered_env_number("MDS_SWARM_CAPTURE_MAX_SOURCE_AGE_SEC", _safe_float)
    SWARM_CAPTURE_MAX_SKEW_SEC = _registered_env_number("MDS_SWARM_CAPTURE_MAX_SKEW_SEC", _safe_float)
    SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M = _registered_env_number("MDS_SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M", _safe_float)
    SWARM_RETURN_PAD_RADIUS_M = _registered_env_number("MDS_SWARM_RETURN_PAD_RADIUS_M", _safe_float)
    SWARM_RETURN_MAX_DURATION_SEC = _registered_env_number("MDS_SWARM_RETURN_MAX_DURATION_SEC", _safe_int)
    TAKEOFF_TIMING = _registered_env_value("MDS_TAKEOFF_TIMING")
    LANDING_TIMING = _registered_env_value("MDS_LANDING_TIMING")
    SWARM_RETURN_LAND_LEAD_MS = _registered_env_number("MDS_SWARM_RETURN_LAND_LEAD_MS", _safe_int)
    SWARM_RETURN_LAND_MAX_WAIT_MS = _registered_env_number("MDS_SWARM_RETURN_LAND_MAX_WAIT_MS", _safe_int)
    SWARM_RETURN_RECOVERY_SEC = _registered_env_number("MDS_SWARM_RETURN_RECOVERY_SEC", _safe_int)
    SWARM_RETURN_SPEED_M_S = _registered_env_number("MDS_SWARM_RETURN_SPEED_M_S", _safe_float)
    PRECISION_MOVE_DEFAULT_SPEED_MPS = float(_precision_move_settings["MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS"])
    PRECISION_MOVE_MAX_SPEED_MPS = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_SPEED_MPS"])
    PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS"])
    PRECISION_MOVE_MAX_ACCELERATION_MPS2 = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_ACCELERATION_MPS2"])
    PRECISION_MOVE_MAX_JERK_MPS3 = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_JERK_MPS3"])
    PRECISION_MOVE_SETTLE_SPEED_MPS = float(_precision_move_settings["MDS_PRECISION_MOVE_SETTLE_SPEED_MPS"])
    PRECISION_MOVE_POSITION_GAIN = float(_precision_move_settings["MDS_PRECISION_MOVE_POSITION_GAIN"])
    PRECISION_MOVE_VELOCITY_DAMPING_GAIN = float(_precision_move_settings["MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN"])
    PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M = float(_precision_move_settings["MDS_PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M"])
    PRECISION_MOVE_MIN_POSITION_TOLERANCE_M = float(_precision_move_settings["MDS_PRECISION_MOVE_MIN_POSITION_TOLERANCE_M"])
    PRECISION_MOVE_DEFAULT_YAW_TOLERANCE_DEG = float(_precision_move_settings["MDS_PRECISION_MOVE_DEFAULT_YAW_TOLERANCE_DEG"])
    PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC = float(_precision_move_settings["MDS_PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC"])
    PRECISION_MOVE_DEFAULT_TIMEOUT_SEC = float(_precision_move_settings["MDS_PRECISION_MOVE_DEFAULT_TIMEOUT_SEC"])
    PRECISION_MOVE_MAX_TIMEOUT_SEC = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_TIMEOUT_SEC"])
    PRECISION_MOVE_CONTROL_RATE_HZ = float(_precision_move_settings["MDS_PRECISION_MOVE_CONTROL_RATE_HZ"])
    PRECISION_MOVE_MAX_TRANSLATION_M = float(_precision_move_settings["MDS_PRECISION_MOVE_MAX_TRANSLATION_M"])
    PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M = float(_precision_move_settings["MDS_PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M"])
    PX4_PARAMETER_DOCS_VERSION = "main"
    PX4_PARAMETER_DOCS_BASE_TEMPLATE = "https://docs.px4.io/{version}/en/advanced_config/parameter_reference.html"
    PX4_PARAMETER_DEFAULT_COMPONENT_ID = 1
    PX4_PARAMETER_SNAPSHOT_MAX_AGE_SEC = _registered_env_number("MDS_PX4_PARAMETER_SNAPSHOT_MAX_AGE_SEC", _safe_float)
    PX4_PARAMETER_MUTATION_REQUIRE_DISARMED = True
    # Deprecated compatibility attribute; verification now requires equal
    # binary32 transport values. This cannot widen readback/precondition checks.
    PX4_PARAMETER_FLOAT_VERIFY_TOLERANCE = 1e-6
    PX4_PARAMETER_MAVLINK_SNAPSHOT_TIMEOUT_SEC = _registered_env_number("MDS_PX4_PARAMETER_MAVLINK_SNAPSHOT_TIMEOUT_SEC", _safe_float)
    PX4_PARAMETER_METADATA_CATALOG_PATHS = os.environ.get("MDS_PX4_PARAMETER_METADATA_CATALOG_PATHS", "")
    PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED = _env_flag("MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED", True)
    PX4_PARAMETER_METADATA_CACHE_DIR = os.environ.get("MDS_PX4_PARAMETER_METADATA_CACHE_DIR", "~/.cache/mds/px4-param-docs")
    PX4_PARAMETER_METADATA_CACHE_TTL_DAYS = _registered_env_number("MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS", _safe_float)
    PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC = _registered_env_number("MDS_PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC", _safe_float)
    PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES = _registered_env_number("MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES", _safe_int)
    PX4_PARAMETER_PROFILE_DIR = os.environ.get("MDS_PX4_PARAMETER_PROFILE_DIR", "resources/px4_param_profiles")
    PX4_PARAMETER_STATE_MAX_BYTES = _safe_int(os.environ.get("MDS_PX4_PARAMETER_STATE_MAX_BYTES", "67108864"), 67108864)
    PX4_PARAMETER_REVIEW_MAX_AGE_SEC = _safe_float(os.environ.get("MDS_PX4_PARAMETER_REVIEW_MAX_AGE_SEC", "300"), 300.0)
    PX4_PARAMETER_OPERATION_STATE_DIR = os.environ.get("MDS_PX4_PARAMETER_OPERATION_STATE_DIR", "")
    PX4_PARAMETER_OPERATION_MAX_RECORDS = _safe_int(os.environ.get("MDS_PX4_PARAMETER_OPERATION_MAX_RECORDS", "4096"), 4096)
    PX4_PARAMETER_OPERATION_MAX_BYTES = _safe_int(os.environ.get("MDS_PX4_PARAMETER_OPERATION_MAX_BYTES", "67108864"), 67108864)
    ACTION_MAVSDK_SERVER_START_TIMEOUT_SEC = 10  # Local MAVSDK server listen deadline for standalone actions
    ACTION_VEHICLE_CONNECTION_TIMEOUT_SEC = 10  # PX4 connection deadline after MAVSDK starts
    TAKEOFF_ARMED_CONFIRM_TIMEOUT_SEC = 10  # Fresh armed-state confirmation after the arm RPC
    # Group Takeoff only. These do not override PX4 arming or auto-disarm settings.
    COORDINATED_TAKEOFF_ARM_BARRIER_TIMEOUT_SEC = 8.0
    COORDINATED_TAKEOFF_REPORT_MAX_AGE_SEC = 1.0
    COORDINATED_TAKEOFF_RELEASE_DELAY_SEC = 1.5
    COORDINATED_TAKEOFF_RELEASE_GUARD_SEC = 0.5
    COORDINATED_TAKEOFF_REPORT_INTERVAL_SEC = 0.2
    COORDINATED_TAKEOFF_STATE_RATE_HZ = 5.0  # Local SDK observations, not remote GCS telemetry
    COORDINATED_TAKEOFF_CLOCK_TOLERANCE_SEC = 0.5
    TAKEOFF_STATE_TRANSITION_TIMEOUT_SEC = 15  # PX4 TAKING_OFF/IN_AIR transition deadline
    TAKEOFF_ALTITUDE_CONFIRM_TIMEOUT_SEC = 60  # Allow slower multi-drone SITL climbs before declaring takeoff failure
    TAKEOFF_FINAL_STATE_CONFIRM_TIMEOUT_SEC = 20  # Bound the coherent IN_AIR terminal-state confirmation phase
    LAND_ACTION_MIN_DISARM_WAIT_SEC = 45       # Minimum wait budget for LAND action to fully disarm
    LAND_ACTION_ASSUMED_DESCENT_RATE_MPS = 1.5 # Conservative PX4 autonomous descent-rate estimate for high-altitude LAND/RTL flows
    LAND_ACTION_DISARM_BUFFER_SEC = 30         # Extra landing/disarm buffer above the estimated descent time
    LAND_ACTION_MAX_DISARM_WAIT_SEC = 900      # Cap LAND action wait time for very high-altitude recoveries
    LAND_ACTION_TOUCHDOWN_DISARM_GRACE_SEC = 20  # Extra wait after touchdown before forcing explicit disarm
    RTL_ACTION_COMPLETION_TIMEOUT = 300        # Minimum wait budget for standalone RTL to return home, land, and disarm
    RTL_ACTION_COMPLETION_BUFFER_SEC = 120     # Extra travel-home buffer above the estimated landing/disarm time
    RTL_ACTION_COMPLETION_MAX_TIMEOUT = 1200   # Hard cap for very long standalone RTL recoveries
    # Local mission-controller preemption policy. These are safety bounds, not
    # deployment toggles: routine replacements may shut down gracefully,
    # recovery commands wait at most a brief grace period, and Emergency Stop
    # signals the old controller immediately.
    MISSION_PROCESS_STOP_GRACE_SEC = 5.0
    RECOVERY_PROCESS_STOP_GRACE_SEC = 0.20
    EMERGENCY_PROCESS_STOP_GRACE_SEC = 0.0
    COMMAND_TRACKING_DEFAULT_TIMEOUT_MS = 60000  # Fallback tracker timeout when no mission-specific estimate is available
    # Bounded asynchronous GCS-to-node transport. Routine and recovery pools
    # remain separate so a slow launch/polling fan-out cannot starve LAND/RTL/
    # HOLD/KILL delivery. Fleet-level deadlines bound degraded 1,000-node
    # operations instead of accumulating unbounded tasks or threads.
    GCS_FLEET_RPC_CONCURRENCY = _registered_env_number("MDS_GCS_FLEET_RPC_CONCURRENCY", _safe_int)
    GCS_FLEET_RECOVERY_CONCURRENCY = _registered_env_number("MDS_GCS_FLEET_RECOVERY_CONCURRENCY", _safe_int)
    GCS_FLEET_PREPARE_DEADLINE_SEC = _registered_env_number("MDS_GCS_FLEET_PREPARE_DEADLINE_SEC", _safe_float)
    GCS_FLEET_DISPATCH_DEADLINE_SEC = _registered_env_number("MDS_GCS_FLEET_DISPATCH_DEADLINE_SEC", _safe_float)
    GCS_FLEET_RECOVERY_DEADLINE_SEC = _registered_env_number("MDS_GCS_FLEET_RECOVERY_DEADLINE_SEC", _safe_float)
    GCS_COMMAND_HTTP_TIMEOUT_SEC = _registered_env_number("MDS_GCS_COMMAND_HTTP_TIMEOUT_SEC", _safe_float)
    GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC = resolve_gcs_git_sync_verify_timeout_sec()
    # Bounded lifespan-owned submission lanes return a tracker ID before slow
    # readiness/dispatch I/O. Recovery work has independent admission so a
    # burst of routine submissions cannot starve LAND/RTL/HOLD/KILL.
    GCS_COMMAND_SUBMISSION_CONCURRENCY = _registered_env_number("MDS_GCS_COMMAND_SUBMISSION_CONCURRENCY", _safe_int)
    GCS_COMMAND_RECOVERY_SUBMISSION_CONCURRENCY = _registered_env_number("MDS_GCS_COMMAND_RECOVERY_SUBMISSION_CONCURRENCY", _safe_int)
    GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC = _registered_env_number("MDS_GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC", _safe_float)
    GCS_COMMAND_PREPARATION_PROVISIONAL_TIMEOUT_MS = _safe_int(
        os.environ.get("MDS_GCS_COMMAND_PREPARATION_PROVISIONAL_TIMEOUT_MS", "300000"),
        300000,
    )
    _xdg_state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    _gcs_command_state_root_candidate = Path(
        _xdg_state_home or (Path.home() / ".local" / "state")
    ).expanduser()
    _gcs_command_state_root = (
        _gcs_command_state_root_candidate
        if _gcs_command_state_root_candidate.is_absolute()
        else Path.home() / ".local" / "state"
    )
    GCS_COMMAND_STATE_DIR = os.environ.get(
        "MDS_GCS_COMMAND_STATE_DIR",
        str(
            (
                _gcs_command_state_root
                / "mds"
                / "gcs-commands"
                / f"{runtime_mode}-{gcs_api_port}"
            ).resolve()
        ),
    )
    COMMAND_TRACKING_ACTION_BUFFER_SEC = 30      # Extra tracker slack for short actions after expected completion
    COMMAND_TRACKING_MISSION_BUFFER_SEC = 120    # Extra tracker slack for show/trajectory mission playback
    COMMAND_TRACKING_HOVER_TEST_TIMEOUT_SEC = 180  # Conservative tracker budget for hover-test workflows
    COMMAND_TRACKING_QUICKSCOUT_TIMEOUT_SEC = 900  # Fallback tracker budget until QuickScout duration is estimator-backed
    COMMAND_TRACKING_PRECISION_MOVE_TIMEOUT_SEC = 45  # Tracker budget for precision repositioning actions
    COMMAND_TRACKING_SMART_SWARM_TIMEOUT_SEC = 21600  # Long-lived live-follow budget; Smart Swarm remains active until superseded or stopped
    COMMAND_TRACKING_CHECK_INTERVAL_SEC = 1.0     # Background cadence for promoting stale commands to terminal timeout state
    QUICKSCOUT_MISSION_UPLOAD_TIMEOUT_SEC = 45.0  # Max wait for MAVSDK mission upload before aborting QuickScout startup
    QUICKSCOUT_MISSION_START_TIMEOUT_SEC = 30.0   # Max wait for MAVSDK mission start before aborting QuickScout startup
    QUICKSCOUT_AIRBORNE_TIMEOUT_SEC = 120.0       # Max wait for climb confirmation after QuickScout mission start
    QUICKSCOUT_AIRBORNE_MIN_GAIN_M = 2.0          # Required relative-altitude gain used to confirm QuickScout takeoff
    QUICKSCOUT_POST_ACTION_TIMEOUT_SEC = 240.0    # Max wait for post-mission RTL/LAND completion in QuickScout
    QUICKSCOUT_PROGRESS_REPORT_INTERVAL_SEC = 2.0 # Canonical cadence for QuickScout runtime status reports to GCS
    QUICKSCOUT_PROGRESS_STREAM_TIMEOUT_SEC = 0.5  # Per-read timeout when mission-progress callbacks are only hints
    QUICKSCOUT_FINISHED_CHECK_TIMEOUT_SEC = 5.0   # Timeout for each is_mission_finished probe during QuickScout monitoring
    ULOG_DOWNLOAD_REQUIRE_DISARMED = _env_flag("MDS_ULOG_DOWNLOAD_REQUIRE_DISARMED", True)
    ULOG_ERASE_REQUIRE_DISARMED = _env_flag("MDS_ULOG_ERASE_REQUIRE_DISARMED", True)
    ULOG_DOWNLOAD_JOB_TTL_SEC = _positive_env_float(
        "MDS_ULOG_DOWNLOAD_JOB_TTL_SEC", shipped_setting("MDS_ULOG_DOWNLOAD_JOB_TTL_SEC").default,
    )
    ULOG_DOWNLOAD_MAX_JOBS = max(1, _registered_env_number("MDS_ULOG_DOWNLOAD_MAX_JOBS", _safe_int))
    ULOG_DOWNLOAD_STAGE_DIR = os.environ.get("MDS_ULOG_DOWNLOAD_STAGE_DIR", "runtime_data/ulog_downloads")
    ULOG_FILESYSTEM_FALLBACK_DIRS = os.environ.get(
        "MDS_ULOG_FILESYSTEM_FALLBACK_DIRS",
        "~/PX4-Autopilot/build/px4_sitl_default/rootfs/log",
    )
    COMMAND_SYNC_DISPATCH_GUARD_SEC = 1.0         # Extra lead time before synchronized mission trigger-minus-warmup; GCS stops retries after this safe queue window
    COMMAND_REPORT_HTTP_TIMEOUT_SEC = 5           # Per-attempt HTTP timeout for drone -> GCS execution callbacks
    COMMAND_REPORT_RETRY_BASE_DELAY_SEC = 2       # Initial backoff for queued execution callback retries
    COMMAND_REPORT_RETRY_MAX_DELAY_SEC = 60       # Maximum backoff between queued execution callback retries
    COMMAND_REPORT_RETRY_MAX_AGE_SEC = 1800       # Drop queued execution callbacks after this age if GCS never returns
    COMMAND_REPORT_RETRY_LOOP_INTERVAL_SEC = 1.0  # Retry worker wake interval for queued execution callbacks
    COMMAND_IDEMPOTENCY_HISTORY_SEC = 1800        # Keep recently completed command_ids for this long so late resends cannot re-execute
    COMMAND_IDEMPOTENCY_MAX_HISTORY = 256         # Maximum recent command_id records retained per drone
    SYNCHRONIZED_MISSION_LATE_START_TOLERANCE_SEC = 1.0  # Abort synchronized offboard missions if actual launch slips past this tolerance after the requested start time

    # LED Configuration
    led_count = 25        # Number of LED pixels
    led_pin = 10          # GPIO pin connected to the pixels
    led_freq_hz = 800000  # LED signal frequency in hertz
    led_dma = 10          # DMA channel to use for generating signal
    led_brightness = 255  # Brightness of the LEDs
    led_invert = False    # True to invert the signal
    led_channel = 0       # GPIO channel

    custom_csv_file_name = "active.csv"         # Name of custom CSV execution
    hover_test_csv_file_name = "hover_test.csv" # Name of hover test CSV execution
    main_offboard_executer = "drone_show.py"    # Name of script that executes offboard missions from CSV
    smart_swarm_executer = "smart_swarm.py"     # Name of the smart swarm executor script
    

    # at the end of your Params class or module
    USE_GLOBAL_SETPOINTS: bool = True   # if True, send PositionGlobalYaw instead of PositionNedYaw


    # Drift configuration
    DRIFT_THRESHOLD = 0.5  # Drift threshold in seconds
    DRIFT_CHECK_PERIOD = 1  # Time between drift checks in seconds (this can match the CSV step size)

    
    # Heartbeat interval (in seconds)
    heartbeat_interval = 10  

    # The API endpoint path for receiving drone heartbeats on GCS
    gcs_heartbeat_endpoint = GCS_FLEET_HEARTBEATS_ROUTE

    netbird_ip_prefix = "100."

    # GPS 3D Fix Requirement
    # When True, waits for GPS 3D fix and home position before starting mission
    # When False, skips GPS health checks (useful for LOCAL mode or future non-GPS modes)
    # Default: False (allows LOCAL mode operation without GPS)
    # Note: GLOBAL mode requires GPS regardless of this setting
    REQUIRE_GLOBAL_POSITION: bool = False

    # Phase 2: Auto Global Origin Correction Mode
    # When enabled, drones fetch shared origin from GCS and apply intelligent position correction
    # Default: True for new deployments (maximum precision)
    # Set to False to use legacy operator-placement mode (v3.7 behavior)
    AUTO_GLOBAL_ORIGIN_MODE = True

    # Safety threshold: Abort flight if drone position deviates more than this from expected position
    # Default: 20.0 meters (catches major operator placement errors)
    ORIGIN_DEVIATION_ABORT_THRESHOLD_M = 20.0

    # Duration of smooth transition from current position to corrected trajectory after initial climb
    # Default: 3.0 seconds (prevents abrupt movements)
    BLEND_TRANSITION_DURATION_SEC = 3.0

    # Minimum altitude safety margin during blend phase (Phase 2)
    # Prevents sinking by ensuring blend target altitude is never below current altitude minus this margin
    # Set to 0.0 to allow descent, or positive value to force upward bias during blend
    # Default: 0.5 meters (ensures slight upward movement, preventing any sinking)
    MIN_BLEND_ALTITUDE_MARGIN_M = 0.5

    # Warn if cached origin is older than this (in seconds)
    # Default: 3600 seconds (1 hour)
    ORIGIN_CACHE_STALENESS_WARNING_SEC = 3600

    # Timeout for fetching origin from GCS server
    # Default: 5.0 seconds
    ORIGIN_FETCH_TIMEOUT_SEC = 5.0

    # Fixed gRPC Port for MAVSDK Server
    DEFAULT_GRPC_PORT = 50040

    # Critical Operation Settings
    PREFLIGHT_MAX_RETRIES = 40       # Maximum number of retries for pre-flight checks
    PRE_FLIGHT_TIMEOUT = 80          # Mission navigation reference acquisition budget
    LANDING_TIMEOUT = 10            # Timeout during landing phase in seconds
    # Advisory state-of-charge threshold in percentage points (30 = 30%).
    # PX4 owns battery-related arming decisions.
    LAUNCH_BATTERY_MIN_REMAINING_PERCENT = _safe_float(
        os.environ.get("MDS_LAUNCH_BATTERY_MIN_REMAINING_PERCENT", "30"),
        30.0,
    )
    OFFBOARD_ARM_MAX_ATTEMPTS = 3            # Bounded arm retries for transient PX4 pre-arm denials
    OFFBOARD_ARM_ACTION_TIMEOUT_SEC = 15.0   # Timeout for each MAVSDK arm RPC so missions cannot hang forever behind a stuck arm call
    OFFBOARD_ARM_DENIAL_DIAGNOSTIC_SEC = 0.25  # Grace for PX4 text arriving after a denial
    OFFBOARD_ARM_RETRY_DELAY_SEC = 2.0       # Delay between arm retries after COMMAND_DENIED
    OFFBOARD_START_MAX_ATTEMPTS = 3          # Bounded retries when starting offboard mode
    OFFBOARD_START_RETRY_DELAY_SEC = 1.0     # Delay between offboard-start retries
    LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC = 5.0  # Local MAVSDK connect wait for on-demand launch probes
    LIVE_ARMABILITY_PROBE_TIMEOUT_SEC = 6.0          # Bounded wait for live MAVSDK armability probes
    LIVE_ARMABILITY_PROBE_HTTP_BUFFER_SEC = 2.0      # Extra transport margin for the HTTP caller wrapping the probe

    # Trajectory and Landing Configuration
    GROUND_ALTITUDE_THRESHOLD = 1.0        # Threshold to determine if trajectory ends at ground level
    CONTROLLED_LANDING_ALTITUDE = 2.0      # Minimum altitude to start controlled landing
    CONTROLLED_LANDING_TIME = 1.0          # Minimum time before end of trajectory to start controlled landing
    MISSION_PROGRESS_THRESHOLD = 0.5       # Minimum mission progress percentage for controlled landing
    CONTROLLED_DESCENT_SPEED = 0.5         # Descent speed during controlled landing in m/s
    CONTROLLED_LANDING_TIMEOUT = 7        # Maximum time to wait during controlled landing
    CONTROLLED_LANDING_BUFFER_SEC = 5      # Extra touchdown margin for low-altitude precision descent
    CONTROLLED_LANDING_MAX_TIMEOUT_SEC = 120  # Hard cap for controlled landing fallback wait


    AUTO_LAUNCH_POSITION = True  # Auto start trajectories at 0,0,0


    # Initial Position Correction
    ENABLE_INITIAL_POSITION_CORRECTION = _registered_env_value('MDS_SHOW_INITIAL_POSITION_CORRECTION') == 'true'

    # Initial Climb Phase Settings
    INITIAL_CLIMB_ALTITUDE_THRESHOLD = 5.0  # Altitude threshold for initial climb phase
    INITIAL_CLIMB_TIME_THRESHOLD = 5.0      # Time threshold for initial climb phase
    INITIAL_CLIMB_VZ_DEFAULT = 1.0  # m/s

    # Possible values: "BODY_VELOCITY" or "LOCAL_NED"
    INITIAL_CLIMB_MODE = _registered_env_value('MDS_SHOW_INITIAL_CLIMB_MODE')

    # Feedforward Control Settings
    FEEDFORWARD_VELOCITY_ENABLED = False        # Enable feedforward velocity setpoints
    FEEDFORWARD_ACCELERATION_ENABLED = False   # Enable feedforward acceleration setpoints

    # New parameters for pos_id auto-detection
    auto_detection_enabled = True  # Enable or disable auto-detection
    auto_detection_interval = 15  # Interval in seconds
    max_deviation = 1.5 # Maximum allowed deviation in meters for pos_id detection

    # =========================
    # SWARM TRAJECTORY CONFIGURATION
    # =========================

    # Basic Trajectory Settings
    swarm_trajectory_dt = 0.05              # Trajectory interpolation timestep (seconds)
    swarm_trajectory_max_speed = 20.0       # Maximum allowed speed (m/s) - for safety
    TRAJECTORY_PLANNER_DEFAULT_MSL = 100.0  # Default altitude entry for authored leader waypoints (m MSL)
    TRAJECTORY_PLANNER_DEFAULT_TARGET_AGL = 100.0  # Default terrain clearance when authoring in AGL mode (m)
    TRAJECTORY_PLANNER_MIN_MSL = 1.0        # Minimum authored altitude accepted by the planner (m MSL)
    TRAJECTORY_PLANNER_MAX_MSL = 10000.0    # Maximum authored altitude accepted by the planner (m MSL)
    TRAJECTORY_PLANNER_DEFAULT_PREFERRED_SPEED = 8.0  # Default preferred inbound leg speed (m/s)
    TRAJECTORY_PLANNER_MIN_PREFERRED_SPEED = 0.5      # Minimum preferred inbound leg speed (m/s)
    TRAJECTORY_PLANNER_OPTIMAL_MAX_SPEED = 12.0       # Nominal operator planning band upper bound (m/s)
    TRAJECTORY_PLANNER_ROUTE_ENTRY_DELAY_S = 10.0     # Default delay from mission start to route entry (s)
    TRAJECTORY_PLANNER_FALLBACK_LEG_DURATION_S = 10.0 # Fallback leg duration when no better timing data exists (s)
    TRAJECTORY_PLANNER_DERIVED_TIME_STEP_S = 0.1      # Time quantization step for derived ETA values (s)
    TRAJECTORY_PLANNER_MIN_SAFE_CLEARANCE_M = 50.0    # Minimum terrain clearance before planner warns (m)
    TRAJECTORY_PLANNER_DEFAULT_SAFE_CLEARANCE_M = 100.0  # Suggested safe terrain clearance for one-click fixes (m)

    # WAYPOINT ACCEPTANCE RADIUS (most important setting)
    # How close to waypoint before considering "reached" and starting turn
    swarm_waypoint_acceptance_radius = 4.0  # meters

    # TUNING GUIDE:
    # 1.0-2.0m  = Very tight turns (precision/aerobatic shows)
    # 3.0-5.0m  = Balanced turns (recommended for most shows)  ← YOU ARE HERE
    # 6.0-10.0m = Smooth turns (cinematic/large formations)
    #
    # TOO TIGHT NOW? Try: 5.0 or 6.0
    # TOO LOOSE?    Try: 3.0 or 2.0

    # FLIGHT MODE
    swarm_flyover_mode = True               # True = fly OVER waypoints exactly
                                            # False = cut corners for efficiency
                                            # Keep True for precision shows

    # ADVANCED SETTINGS (usually don't need to change)
    swarm_curve_tightness = 0.6             # 0.0-1.0 (not used in current implementation)
    swarm_speed_adaptive = True             # Auto-adjust radius based on speed

    # LED Colors for swarm trajectory mode (RGB)
    swarm_leader_led_color = (255, 0, 0)    # Red for leaders
    swarm_follower_led_color = (0, 255, 0)  # Green for followers

    # Processing configuration
    swarm_missing_leader_strategy = 'skip'  # 'skip' or 'error' when leader CSV missing

    # =========================
    # Swarm Trajectory Mode Parameters
    # =========================
    
    # File Path Configuration
    SWARM_TRAJECTORY_BASE_PATH = "swarm_trajectory/processed"
    SWARM_TRAJECTORY_FILE_PREFIX = "Drone "
    SWARM_TRAJECTORY_FILE_SUFFIX = ".csv"
    
    # End-of-Mission Behavior Options
    # Available modes: 'return_home', 'land_current', 'hold_position', 'continue_heading'
    SWARM_TRAJECTORY_END_BEHAVIOR = 'return_home'
    
    # Mission Execution Settings
    SWARM_TRAJECTORY_FORCE_GLOBAL = True       # Always use global offboard positioning
    SWARM_TRAJECTORY_REQUIRE_YAW = True        # Use yaw from CSV trajectory
    SWARM_TRAJECTORY_SYNC_TOLERANCE = 0.1      # Synchronization tolerance in seconds
    
    # Safety and Performance
    SWARM_TRAJECTORY_SAFETY_MARGIN = 2.0       # Safety margin for trajectory execution
    SWARM_TRAJECTORY_MAX_VELOCITY = 15.0       # Maximum velocity for trajectory mode
    SWARM_TRAJECTORY_TIMEOUT_MULTIPLIER = 1.2  # Timeout multiplier for mission duration
    SWARM_TRAJECTORY_RTL_COMPLETION_TIMEOUT = 600  # Max time to wait for RTL end behavior to land/disarm
    SWARM_TRAJECTORY_RTL_COMPLETION_BUFFER_SEC = 180  # Extra RTL leg time before touchdown/disarm should complete
    SWARM_TRAJECTORY_RTL_COMPLETION_MAX_TIMEOUT = 1800  # Hard cap for very long RTL recoveries
    SWARM_TRAJECTORY_RTL_DISARM_GRACE_SEC = 15    # Grace period to auto-disarm after RTL touchdown if PX4 remains armed
    SWARM_TRAJECTORY_RTL_HOME_STALL_RADIUS_M = 25.0  # Treat the drone as "back home" when within this horizontal radius
    SWARM_TRAJECTORY_RTL_STALL_DESCENT_EPS_MPS = 0.3  # Smaller descent rates are treated as effectively stalled
    SWARM_TRAJECTORY_RTL_HOME_STALL_TRIGGER_SEC = 20  # Time to tolerate home-hover stall before forcing LAND fallback
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_ALTITUDE_M = 0.75  # Treat RTL as effectively down once relative altitude is near ground
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_SPEED_EPS_MPS = 1.5  # Horizontal motion below this starts the near-ground RTL cleanup timer
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_STALL_TRIGGER_SEC = 10  # Time to tolerate a near-ground low-motion RTL state before forcing LAND fallback
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_RELEASE_ALTITUDE_M = 1.5  # Once the timer starts, keep it armed until the aircraft climbs well clear of the ground again
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_RELEASE_SPEED_EPS_MPS = 2.5  # Near-ground cleanup tolerates some skid/drift before resetting the timer
    SWARM_TRAJECTORY_RTL_NEAR_GROUND_RELEASE_DESCENT_EPS_MPS = 0.6  # Release the timer only when vertical motion meaningfully departs from the near-ground state
    SWARM_TRAJECTORY_ACTION_COMMAND_TIMEOUT_SEC = 10  # Bound MAVSDK action RPCs so cleanup cannot hang indefinitely
    SWARM_TRAJECTORY_RTL_MODE_TRANSITION_TIMEOUT_SEC = 15  # PX4 should enter RTL promptly after command acceptance
    SWARM_TRAJECTORY_RTL_ENGAGE_MAX_ATTEMPTS = 2  # Retry RTL once before degrading to LAND fallback
    SWARM_TRAJECTORY_LAND_TRANSITION_TIMEOUT_SEC = 15  # LAND should reach a landing/touchdown state promptly once commanded
    
    # Takeoff Configuration (same as drone show)
    SWARM_TRAJECTORY_TAKEOFF_MODE = "BODY_VELOCITY"  # Use same as drone show
    SWARM_TRAJECTORY_TAKEOFF_ALT = 5.0               # Initial takeoff altitude
    
    # Logging and Debug
    SWARM_TRAJECTORY_VERBOSE_LOGGING = True     # Enable detailed trajectory logging
    SWARM_TRAJECTORY_LOG_WAYPOINTS = False      # Log each waypoint execution
    SWARM_TRAJECTORY_PROGRESS_LOG_INTERVAL_WAYPOINTS = 200  # Regular progress-log cadence during long missions
    
    # React UI Integration
    swarm_trajectory_executer = "swarm_trajectory_mission.py"  # Script name for UI

    # =========================
    # SWARM TRAJECTORY INITIAL CLIMB CONFIGURATION
    # =========================

    # Dedicated climb phase parameters for swarm trajectory mode multicopter synchronization
    # These handle the gap between t=0 and first CSV waypoint time in swarm trajectory missions
    SWARM_TRAJECTORY_INITIAL_CLIMB_HEIGHT = 5.0    # meters above first setpoint altitude
    SWARM_TRAJECTORY_INITIAL_CLIMB_TIME = 5.0      # seconds for climb phase duration
    SWARM_TRAJECTORY_INITIAL_CLIMB_SPEED = 1.0     # m/s vertical climb speed (positive = up)
    SWARM_TRAJECTORY_SHARED_DIR = os.getenv("MDS_SITL_SHARED_SWARM_TRAJECTORY_DIR", "").strip()

    @classmethod
    def get_swarm_trajectory_file_path(cls, position_id):
        """
        Returns the path to the swarm trajectory file based on position ID and mode.
        
        Args:
            position_id (int): The drone's position identifier.
            
        Returns:
            str: Full path to the trajectory CSV file
        """
        filename = f"{cls.SWARM_TRAJECTORY_FILE_PREFIX}{position_id}{cls.SWARM_TRAJECTORY_FILE_SUFFIX}"

        if cls.sim_mode and cls.SWARM_TRAJECTORY_SHARED_DIR:
            shared_path = os.path.join(
                cls.SWARM_TRAJECTORY_SHARED_DIR,
                "processed",
                filename,
            )
            if os.path.exists(shared_path):
                logger.debug(f"Swarm Trajectory File: {shared_path} (shared SITL workspace)")
                return shared_path

        base_dir = 'shapes_sitl' if cls.sim_mode else 'shapes'
        trajectory_path = os.path.join(
            base_dir,
            cls.SWARM_TRAJECTORY_BASE_PATH,
            filename
        )

        logger.debug(f"Swarm Trajectory File: {trajectory_path}")
        return trajectory_path

    @classmethod
    def get_trajectory_files(cls, position_id, custom_csv):
        """
        Returns the paths to the trajectory files based on the current mode.

        Args:
            position_id (int): The identifier for the drone's position.
            custom_csv (str): The filename for the custom trajectory CSV.

        Returns:
            tuple: (drone_show_trajectory_filename, custom_show_trajectory_filename)
        """
        if cls.sim_mode:
            drone_show_trajectory_filename = os.path.join(
                'shapes_sitl', 'swarm', 'processed', f"Drone {position_id}.csv"
            )
            custom_show_trajectory_filename = os.path.join(
                'shapes_sitl', custom_csv
            )
        else:
            drone_show_trajectory_filename = os.path.join(
                'shapes', 'swarm', 'processed', f"Drone {position_id}.csv"
            )
            custom_show_trajectory_filename = os.path.join(
                'shapes', custom_csv
            )

        logger.debug(f"Drone Trajectory File: {drone_show_trajectory_filename}")
        logger.debug(f"Custom Trajectory File: {custom_show_trajectory_filename}")

        return (drone_show_trajectory_filename, custom_show_trajectory_filename)
