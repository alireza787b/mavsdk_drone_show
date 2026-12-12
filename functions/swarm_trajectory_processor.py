"""
Main Swarm Trajectory Processor
Orchestrates the complete swarm trajectory processing pipeline
"""
import os
import logging
import math
import threading
from contextlib import nullcontext
from pathlib import Path
import pandas as pd
from typing import Dict, Any, List

from functions.file_management import ensure_directory_exists, clear_directory
from functions.swarm_analyzer import analyze_swarm_structure
from functions.trajectory_formation import fetch_swarm_data, ensure_formation_snapshot
from functions.swarm_global_calculator import calculate_follower_global_position, calculate_follower_yaw
from functions.swarm_trajectory_smoother import smooth_trajectory_with_waypoints
from functions.swarm_plotter import generate_swarm_plots
from functions.swarm_trajectory_utils import get_swarm_trajectory_folders
from functions.swarm_session_manager import SwarmSessionManager
from functions.swarm_trajectory_package import StagedTrajectoryPackage
from src.params import Params
from src.project_data import trajectory_installation as station_trajectory
from src.project_data.station_files import sync_directory

logger = logging.getLogger(__name__)
_PROCESSING_LOCK = threading.Lock()

LEADER_TRAJECTORY_REQUIRED_COLUMNS = [
    'Name',
    'Latitude',
    'Longitude',
    'Altitude_MSL_m',
    'TimeFromStart_s',
    'EstimatedSpeed_ms',
    'Heading_deg',
    'HeadingMode',
]

LEADER_TRAJECTORY_NUMERIC_COLUMNS = [
    'Latitude',
    'Longitude',
    'Altitude_MSL_m',
    'TimeFromStart_s',
    'EstimatedSpeed_ms',
    'Heading_deg',
]


def validate_leader_trajectory_dataframe(trajectory_df: pd.DataFrame, leader_id: int | str = "unknown") -> pd.DataFrame:
    """Validate a leader CSV before it can drive global swarm trajectory generation."""
    missing_columns = [
        column for column in LEADER_TRAJECTORY_REQUIRED_COLUMNS
        if column not in trajectory_df.columns
    ]
    if missing_columns:
        raise ValueError(f"Leader {leader_id} CSV missing required columns: {missing_columns}")
    if trajectory_df.empty:
        raise ValueError(f"Leader {leader_id} CSV has no waypoint rows")

    normalized_df = trajectory_df.copy()
    invalid_columns: List[str] = []
    for column in LEADER_TRAJECTORY_NUMERIC_COLUMNS:
        normalized_df[column] = pd.to_numeric(normalized_df[column], errors='coerce')
        if normalized_df[column].isna().any() or not normalized_df[column].map(math.isfinite).all():
            invalid_columns.append(column)
    if invalid_columns:
        raise ValueError(f"Leader {leader_id} CSV has invalid numeric values in: {invalid_columns}")

    invalid_lat = ~normalized_df['Latitude'].between(-90.0, 90.0)
    invalid_lon = ~normalized_df['Longitude'].between(-180.0, 180.0)
    if invalid_lat.any() or invalid_lon.any():
        raise ValueError(f"Leader {leader_id} CSV contains out-of-range global coordinates")

    if len(normalized_df) < 2:
        raise ValueError(f"Leader {leader_id} CSV requires at least two waypoints")
    timestamps = normalized_df['TimeFromStart_s']
    if timestamps.lt(0).any():
        raise ValueError(f"Leader {leader_id} CSV TimeFromStart_s must be nonnegative")
    if not timestamps.diff().iloc[1:].gt(0).all():
        raise ValueError(f"Leader {leader_id} CSV TimeFromStart_s must be strictly increasing")

    return normalized_df


def load_leader_trajectories(raw_dir: str, top_leaders: list) -> Dict[int, pd.DataFrame]:
    """Load drone trajectory CSV files from raw directory"""
    leader_trajectories = {}
    missing_leaders = []
    
    for leader_id in top_leaders:
        csv_path = os.path.join(raw_dir, f'Drone {leader_id}.csv')
        
        if os.path.exists(csv_path):
            try:
                trajectory_df = pd.read_csv(csv_path)
                
                trajectory_df = validate_leader_trajectory_dataframe(trajectory_df, leader_id)
                
                leader_trajectories[leader_id] = trajectory_df
                logger.info(f"Loaded drone {leader_id} trajectory with {len(trajectory_df)} waypoints")
                
            except Exception as e:
                logger.error(f"Failed to load drone {leader_id} trajectory: {e}")
                missing_leaders.append(leader_id)
        else:
            logger.warning(f"Drone {leader_id} trajectory file not found: {csv_path}")
            missing_leaders.append(leader_id)
    
    if missing_leaders:
        if Params.swarm_missing_leader_strategy == 'error':
            raise FileNotFoundError(f"Missing leader trajectories: {missing_leaders}")
        else:
            logger.warning(f"Skipping missing leaders: {missing_leaders}")
    
    return leader_trajectories

def calculate_follower_trajectory(leader_trajectory: pd.DataFrame, drone_config: Dict[str, Any]) -> pd.DataFrame:
    """Calculate follower trajectory based on leader trajectory and offset configuration"""
    
    follower_data = []
    
    for _, leader_row in leader_trajectory.iterrows():
        # Calculate follower position
        follower_lat, follower_lon, follower_alt = calculate_follower_global_position(
            leader_row['lat'], leader_row['lon'], leader_row['alt'], leader_row['yaw'],
            drone_config
        )
        
        # Calculate follower yaw
        follower_yaw = calculate_follower_yaw(leader_row['yaw'], drone_config)
        
        # Create follower data point
        follower_point = leader_row.copy()
        follower_point['lat'] = follower_lat
        follower_point['lon'] = follower_lon
        follower_point['alt'] = follower_alt
        follower_point['yaw'] = follower_yaw
        
        # Update LED colors for followers
        follower_point['ledr'] = Params.swarm_follower_led_color[0]
        follower_point['ledg'] = Params.swarm_follower_led_color[1]
        follower_point['ledb'] = Params.swarm_follower_led_color[2]
        
        follower_data.append(follower_point)
    
    return pd.DataFrame(follower_data)


def _normalize_swarm_dataframe(swarm_data: List[Dict[str, Any]]) -> pd.DataFrame:
    """Normalize swarm rows into a typed DataFrame used by processing helpers."""
    swarm_df = pd.DataFrame(swarm_data)
    if swarm_df.empty:
        return swarm_df

    swarm_df['hw_id'] = pd.to_numeric(swarm_df['hw_id'], errors='coerce')
    swarm_df['follow'] = pd.to_numeric(swarm_df['follow'], errors='coerce')
    swarm_df['offset_x'] = pd.to_numeric(swarm_df['offset_x'], errors='coerce')
    swarm_df['offset_y'] = pd.to_numeric(swarm_df['offset_y'], errors='coerce')
    swarm_df['offset_z'] = pd.to_numeric(swarm_df['offset_z'], errors='coerce')
    swarm_df = swarm_df.dropna(subset=['hw_id', 'follow'])
    swarm_df['hw_id'] = swarm_df['hw_id'].astype(int)
    swarm_df['follow'] = swarm_df['follow'].astype(int)
    return swarm_df


def _resolve_drone_trajectory(
    hw_id: int,
    *,
    row_by_hw_id: Dict[int, Dict[str, Any]],
    leader_trajectories: Dict[int, pd.DataFrame],
    all_trajectories: Dict[int, pd.DataFrame],
    processing_stats: Dict[str, int],
    processed_dir: str,
    visiting: set[int] | None = None,
) -> pd.DataFrame:
    """Build a drone trajectory by resolving its direct parent chain recursively."""
    if hw_id in all_trajectories:
        return all_trajectories[hw_id]

    if visiting is None:
        visiting = set()
    if hw_id in visiting:
        raise ValueError(f"Circular follow chain detected while processing drone {hw_id}")

    drone_config = row_by_hw_id.get(hw_id)
    if drone_config is None:
        raise ValueError(f"Drone {hw_id} not found in swarm configuration")

    visiting.add(hw_id)
    try:
        follow_id = int(drone_config['follow'])
        if follow_id == 0:
            if hw_id not in leader_trajectories:
                raise FileNotFoundError(f"Lead drone {hw_id} has no uploaded trajectory")

            waypoints_df = leader_trajectories[hw_id]
            trajectory = smooth_trajectory_with_waypoints(waypoints_df)
            processing_stats['leaders'] += 1
            logger.info(f"Processed lead drone {hw_id} with {len(trajectory)} trajectory points")
        else:
            if follow_id not in row_by_hw_id:
                raise ValueError(f"Follower {hw_id} references missing leader {follow_id}")

            parent_trajectory = _resolve_drone_trajectory(
                follow_id,
                row_by_hw_id=row_by_hw_id,
                leader_trajectories=leader_trajectories,
                all_trajectories=all_trajectories,
                processing_stats=processing_stats,
                processed_dir=processed_dir,
                visiting=visiting,
            )
            trajectory = calculate_follower_trajectory(parent_trajectory, drone_config)
            processing_stats['followers'] += 1
            logger.info(f"Processed follower {hw_id} following direct leader {follow_id}")

        save_drone_trajectory(hw_id, trajectory, processed_dir)
        all_trajectories[hw_id] = trajectory
        return trajectory
    finally:
        visiting.discard(hw_id)

def save_drone_trajectory(hw_id: int, trajectory: pd.DataFrame, processed_dir: str):
    """Save individual drone trajectory to processed directory"""
    ensure_directory_exists(processed_dir)

    # Format filename following existing pattern
    csv_path = os.path.join(processed_dir, f'Drone {hw_id}.csv')

    # Save CSV in format expected by execution scripts
    trajectory.to_csv(csv_path, index=False)
    logger.info(f"Saved drone {hw_id} trajectory to {csv_path}")

def clear_processed_data(force_clear: bool = False) -> Dict[str, Any]:
    """Clear all processed trajectory data and plots"""
    try:
        folders = get_swarm_trajectory_folders()
        cleared_items = []

        # Clear processed trajectories
        if os.path.exists(folders['processed']):
            files = [f for f in os.listdir(folders['processed']) if f.endswith('.csv')]
            for file in files:
                file_path = os.path.join(folders['processed'], file)
                os.remove(file_path)
                cleared_items.append(f"processed/{file}")
            logger.info(f"Cleared {len(files)} processed trajectory files")

        # Clear plots
        if os.path.exists(folders['plots']):
            files = [f for f in os.listdir(folders['plots']) if f.endswith(('.jpg', '.png'))]
            for file in files:
                file_path = os.path.join(folders['plots'], file)
                os.remove(file_path)
                cleared_items.append(f"plots/{file}")
            logger.info(f"Cleared {len(files)} plot files")

        # Clear session data
        session_manager = SwarmSessionManager()
        session_manager.clear_session()
        cleared_items.append("session_data")

        return {
            'success': True,
            'cleared_items': cleared_items,
            'message': f'Cleared {len(cleared_items)} items successfully'
        }

    except Exception as e:
        logger.error(f"Failed to clear processed data: {e}")
        return {
            'success': False,
            'error': str(e),
            'message': 'Failed to clear processed data'
        }

def auto_reload_missing_leaders(uploaded_leaders: List[int]) -> List[int]:
    """Auto-reload trajectory files for unchanged clusters"""
    try:
        folders = get_swarm_trajectory_folders()
        raw_dir = folders['raw']
        reloaded = []

        if not os.path.exists(raw_dir):
            return reloaded

        # Check for existing files that weren't explicitly uploaded this session
        for filename in os.listdir(raw_dir):
            if filename.endswith('.csv') and filename.startswith('Drone '):
                try:
                    drone_id = int(filename.replace('Drone ', '').replace('.csv', ''))
                    if drone_id not in uploaded_leaders:
                        # This file exists but wasn't uploaded this session - auto-include it
                        reloaded.append(drone_id)
                        logger.info(f"Auto-reloaded existing trajectory for drone {drone_id}")
                except ValueError:
                    continue

        return reloaded

    except Exception as e:
        logger.error(f"Failed to auto-reload leaders: {e}")
        return []

def get_processing_recommendation() -> Dict[str, Any]:
    """Get smart recommendation for processing approach"""
    session_manager = SwarmSessionManager()
    return session_manager.get_processing_recommendation()

def process_swarm_trajectories(force_clear: bool = False, auto_reload: bool = True, *, station_service=None) -> Dict[str, Any]:
    """One writer owns preflight, formation capture, generation and publication."""
    try:
        folders = get_swarm_trajectory_folders()
        with _PROCESSING_LOCK, station_trajectory.workspace_writer(station_service, folders.get('base')):
            if station_service is not None:
                current = station_trajectory.selection(station_service.catalog)
                StagedTrajectoryPackage.recover(folders, current)
            return _process_swarm_trajectories(force_clear, auto_reload, station_service=station_service)
    except Exception as error:
        return {'success': False, 'error': str(error), 'processing_stage': 'initialization'}


def _process_swarm_trajectories(force_clear: bool = False, auto_reload: bool = True, *, station_service=None) -> Dict[str, Any]:
    """
    Smart trajectory processing with change detection and session management

    Args:
        force_clear: Regenerate from raw inputs without auto-reloading leaders
        auto_reload: Auto-reload existing trajectory files for unchanged clusters
    """
    mode_str = "SITL" if Params.sim_mode else "real"
    logger.info(f"Starting smart swarm trajectory processing in {mode_str} mode")

    try:
        # Initialize session manager
        ensure_formation_snapshot()
        session_manager = SwarmSessionManager()

        # Get processing recommendation
        recommendation = session_manager.get_processing_recommendation()
        logger.info(f"Processing recommendation: {recommendation['action']}")

        # Never erase the last package before a replacement has been generated.
        # Every attempt builds a complete new output set in isolated staging.

        # Get uploaded leaders
        uploaded_leaders = session_manager.get_uploaded_leaders()

        # Auto-reload existing files if enabled
        reloaded_leaders = []
        if auto_reload and not force_clear:
            reloaded_leaders = auto_reload_missing_leaders(uploaded_leaders)

        all_available_leaders = sorted(set(uploaded_leaders + reloaded_leaders))

        logger.info(f"Processing leaders: {len(uploaded_leaders)} uploaded, {len(reloaded_leaders)} auto-reloaded")

        if not all_available_leaders:
            return {
                'success': False,
                'error': 'No trajectory files available for processing',
                'recommendation': recommendation,
                'uploaded_count': len(uploaded_leaders)
            }

        # Continue with actual processing
        return _execute_trajectory_processing(
            all_available_leaders,
            session_manager,
            recommendation,
            reloaded_leaders=reloaded_leaders,
            _workspace_locked=True,
            **({'station_service': station_service} if station_service is not None else {}),
        )

    except Exception as e:
        logger.error(f"Smart processing failed: {e}")
        return {
            'success': False,
            'error': str(e),
            'processing_stage': 'initialization'
        }

def _execute_trajectory_processing(
    available_leaders: List[int],
    session_manager: SwarmSessionManager,
    recommendation: Dict[str, Any],
    reloaded_leaders: List[int] | None = None,
    *, station_service=None, _workspace_locked=False,
) -> Dict[str, Any]:
    """Generate in staging and publish only a complete successful package."""
    folders = get_swarm_trajectory_folders()
    guard = nullcontext() if _workspace_locked else _PROCESSING_LOCK
    workspace = nullcontext() if _workspace_locked else station_trajectory.workspace_writer(station_service, folders.get('base'))
    with guard, workspace:
        if station_service is not None:
            old_selection = station_trajectory.selection(station_service.catalog)
            StagedTrajectoryPackage.recover(folders, old_selection)
        session_file = os.path.join(os.path.dirname(folders['processed']), '.trajectory_session.json')
        try:
            expected_inputs = session_manager.input_identity()
            with StagedTrajectoryPackage(folders, session_file) as staged:
                result = _generate_trajectory_processing(
                    available_leaders, recommendation, staged.folders, reloaded_leaders,
                )
                if not result.get('success') or result.get('outcome') != 'success':
                    result['success'] = False
                    result['published'] = False
                    result.setdefault('error', 'Generation incomplete. Previous package was preserved; resolve missing routes and generate again.')
                    return result
                def save_session():
                    session = session_manager.create_processing_session(
                        result['processed_leaders'], result['processed_drones'], expected_inputs=expected_inputs)
                    if station_service is not None:
                        sync_directory(Path(folders['base']))
                        try:
                            station_trajectory.install_processed(station_service, session_manager, session,
                                                                expected_token=old_selection.token())
                        except BaseException:
                            # A storage check can fail after COMMIT. Preserve the journal
                            # if the outcome changed or we cannot read the original selection.
                            staged.preserve_recovery = True
                            observed = station_trajectory.selection(station_service.catalog)
                            staged.preserve_recovery = observed.token() != old_selection.token()
                            raise
                    return session

                if station_service is not None:
                    staged.record_recovery_basis(old_selection)
                session = staged.publish(save_session)
                result['session_id'] = session.session_id
                result['published'] = True
                return result
        except Exception as error:
            logger.exception('Trajectory package generation/publication failed')
            return {
                'success': False, 'published': False, 'error': str(error),
                'processing_stage': 'execution', 'recommendation': recommendation,
            }


def _generate_trajectory_processing(
    available_leaders: List[int],
    recommendation: Dict[str, Any],
    folders: Dict[str, str],
    reloaded_leaders: List[int] | None = None,
) -> Dict[str, Any]:
    """Generate the candidate package without modifying active files/session."""
    mode_str = "SITL" if Params.sim_mode else "real"
    reloaded_leaders = sorted(reloaded_leaders or [])

    try:
        # Ensure directories exist
        ensure_directory_exists(folders['processed'])
        ensure_directory_exists(folders['plots'])

        # Step 1: Analyze swarm structure
        swarm_data = fetch_swarm_data()
        swarm_structure = analyze_swarm_structure(swarm_data)
        logger.info(f"Found {len(swarm_structure['top_leaders'])} top leaders")

        # Check for leader structure mismatch (critical edge case)
        missing_leaders = [leader for leader in swarm_structure['top_leaders'] if leader not in available_leaders]
        extra_leaders = [leader for leader in available_leaders if leader not in swarm_structure['top_leaders']]

        if missing_leaders:
            logger.warning(f"Top leaders missing trajectories: {missing_leaders}")
        if extra_leaders:
            logger.info(f"Extra trajectory files uploaded (will be ignored): {extra_leaders}")

        # Filter available leaders to only include valid top leaders
        valid_leaders = [leader for leader in available_leaders if leader in swarm_structure['top_leaders']]

        if not valid_leaders:
            return {
                'success': False,
                'error': 'No valid leader trajectories found for current swarm structure',
                'recommendation': recommendation,
                'available_leaders': available_leaders,
                'expected_leaders': swarm_structure['top_leaders']
            }

        # Step 2: Load leader trajectories
        leader_trajectories = load_leader_trajectories(folders['raw'], valid_leaders)

        if not leader_trajectories:
            return {
                'success': False,
                'error': 'Failed to load leader trajectory files',
                'recommendation': recommendation
            }

        # Step 3: Process each drone
        all_trajectories = {}
        processing_stats = {'leaders': 0, 'followers': 0, 'errors': 0}

        # Load swarm data from API for drone configurations
        swarm_df = _normalize_swarm_dataframe(swarm_data)
        row_by_hw_id = {
            int(drone_row['hw_id']): drone_row.to_dict()
            for _, drone_row in swarm_df.iterrows()
        }
        expected_drone_ids = sorted(row_by_hw_id.keys())

        for hw_id in expected_drone_ids:
            try:
                _resolve_drone_trajectory(
                    hw_id,
                    row_by_hw_id=row_by_hw_id,
                    leader_trajectories=leader_trajectories,
                    all_trajectories=all_trajectories,
                    processing_stats=processing_stats,
                    processed_dir=folders['processed'],
                )
            except FileNotFoundError as e:
                logger.warning(f"Skipping drone {hw_id} - {e}")
                continue
            except Exception as e:
                logger.error(f"Failed to process drone {hw_id}: {e}")
                processing_stats['errors'] += 1
                continue

        # Step 5: Generate plots
        logger.info("Generating visualization plots...")
        generate_swarm_plots(all_trajectories, swarm_structure, folders['plots'])

        # Step 6: Summarize candidate; caller publishes only complete output.
        total_processed = processing_stats['leaders'] + processing_stats['followers']
        processed_leaders = list(leader_trajectories.keys())
        processed_drone_ids = sorted(all_trajectories.keys())
        skipped_drone_ids = sorted(set(expected_drone_ids) - set(processed_drone_ids))
        outcome = 'success'
        if missing_leaders or processing_stats['errors'] > 0 or skipped_drone_ids:
            outcome = 'partial'
        message = (
            f"Processed {total_processed}/{len(expected_drone_ids)} drones "
            f"({processing_stats['leaders']} leaders, {processing_stats['followers']} followers)."
        )
        if outcome == 'partial':
            message += " Some clusters still need attention before launch."

        logger.info(f"Processing complete: {total_processed} drones processed ({processing_stats['leaders']} leaders, {processing_stats['followers']} followers, {processing_stats['errors']} errors)")

        return {
            'success': True,
            'outcome': outcome,
            'message': message,
            'processed_drones': total_processed,
            'processed_drone_list': processed_drone_ids,
            'expected_drone_list': expected_drone_ids,
            'skipped_drone_ids': skipped_drone_ids,
            'statistics': processing_stats,
            'session_id': None,
            'recommendation': recommendation,
            'processed_leaders': processed_leaders,
            'missing_leaders': missing_leaders,
            'auto_reloaded': reloaded_leaders,
            'ignored_leaders': extra_leaders,
        }

    except Exception as e:
        logger.error(f"Trajectory processing execution failed: {e}")
        return {
            'success': False,
            'error': str(e),
            'processing_stage': 'execution',
            'recommendation': recommendation
        }
