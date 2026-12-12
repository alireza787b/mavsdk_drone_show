"""
Swarm Trajectory Session Management
Handles change detection, session tracking, and smart processing decisions
"""

import os
import json
import hashlib
import logging
import tempfile
import uuid
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, asdict

from functions.trajectory_formation import fetch_swarm_data, read_formation
from functions.swarm_trajectory_utils import get_swarm_trajectory_folders

logger = logging.getLogger(__name__)

@dataclass
class ProcessingSession:
    """Represents a trajectory processing session"""
    session_id: str
    timestamp: str
    swarm_fingerprint: str
    processed_leaders: List[int]
    total_drones: int
    parameters_hash: str
    raw_inputs_hash: str = ""
    processed_outputs_hash: str = ""

class SwarmSessionManager:
    """Manages swarm trajectory processing sessions and change detection"""

    def __init__(self, *, captured_workspace=None, mode=None):
        self.captured_mode = mode
        if captured_workspace is None:
            self.folders = get_swarm_trajectory_folders()
        else:
            if mode not in {'real', 'sitl'}:
                raise ValueError('Select the captured workspace mode')
            self.folders = {part: str(captured_workspace / part) for part in ('raw', 'processed', 'plots')}
            self.folders['base'] = str(captured_workspace)
        self.session_file = os.path.join(self.folders['base'], '.trajectory_session.json')

    def formation(self):
        if self.captured_mode is None:
            return fetch_swarm_data()
        def missing_saved_formation():
            raise ValueError('Captured trajectory workspace has no saved formation')
        return read_formation(self.folders['base'], fallback=missing_saved_formation)['assignments']

    def generate_swarm_fingerprint(self) -> str:
        """Generate fingerprint of current swarm configuration"""
        try:
            swarm_data = self.formation()
            # Sort by hw_id for consistent fingerprinting
            sorted_data = sorted(swarm_data, key=lambda x: x.get('hw_id', 0))

            # Include critical fields that affect trajectory processing
            fingerprint_data = []
            for drone in sorted_data:
                fingerprint_data.append({
                    'hw_id': drone.get('hw_id'),
                    'follow': drone.get('follow'),
                    'offset_x': drone.get('offset_x'),
                    'offset_y': drone.get('offset_y'),
                    'offset_z': drone.get('offset_z'),
                    'frame': drone.get('frame')
                })

            fingerprint_str = json.dumps(fingerprint_data, sort_keys=True)
            return hashlib.md5(fingerprint_str.encode()).hexdigest()

        except Exception as e:
            logger.error(f"Failed to generate swarm fingerprint: {e}")
            return "unknown"

    def generate_parameters_hash(self) -> str:
        """Generate hash of processing parameters that affect output"""
        try:
            from src.params import Params

            # Include parameters that affect trajectory processing
            param_data = {
                'swarm_leader_led_color': getattr(Params, 'swarm_leader_led_color', None),
                'swarm_follower_led_color': getattr(Params, 'swarm_follower_led_color', None),
                'swarm_smoothing_factor': getattr(Params, 'swarm_smoothing_factor', None),
                'swarm_formation_spacing': getattr(Params, 'swarm_formation_spacing', None),
                'sim_mode': (self.captured_mode == 'sitl' if self.captured_mode else getattr(Params, 'sim_mode', False))
            }

            param_str = json.dumps(param_data, sort_keys=True)
            return hashlib.md5(param_str.encode()).hexdigest()

        except Exception as e:
            logger.error(f"Failed to generate parameters hash: {e}")
            return "unknown"

    def generate_raw_inputs_hash(self) -> str:
        """Generate hash of uploaded raw trajectory contents."""
        try:
            raw_dir = self.folders['raw']
            if not os.path.exists(raw_dir):
                return "empty"

            file_fingerprints = []
            for filename in sorted(os.listdir(raw_dir)):
                if not (filename.endswith('.csv') and filename.startswith('Drone ')):
                    continue

                file_path = os.path.join(raw_dir, filename)
                if not os.path.isfile(file_path):
                    continue

                with open(file_path, 'rb') as trajectory_file:
                    content_hash = hashlib.file_digest(trajectory_file, 'sha256').hexdigest()

                file_fingerprints.append({
                    'filename': filename,
                    'content_hash': content_hash,
                })

            if not file_fingerprints:
                return "empty"

            fingerprint_str = json.dumps(file_fingerprints, sort_keys=True)
            return hashlib.sha256(fingerprint_str.encode()).hexdigest()

        except Exception as e:
            logger.error(f"Failed to generate raw inputs hash: {e}")
            return "unknown"

    def get_current_session(self) -> Optional[ProcessingSession]:
        """Get the current processing session if it exists"""
        try:
            if not os.path.exists(self.session_file):
                return None

            with open(self.session_file, 'r') as f:
                session_data = json.load(f)
                return ProcessingSession(**session_data)

        except Exception as e:
            logger.error(f"Failed to load session: {e}")
            return None

    def generate_processed_outputs_hash(self) -> str:
        """Bind validation to output contents, not merely existing filenames."""
        directory = self.folders['processed']
        records = []
        if os.path.isdir(directory):
            for filename in sorted(os.listdir(directory)):
                if not (filename.startswith('Drone ') and filename.endswith('.csv')):
                    continue
                with open(os.path.join(directory, filename), 'rb') as source:
                    digest = hashlib.file_digest(source, 'sha256').hexdigest()
                records.append((filename, digest))
        return hashlib.sha256(json.dumps(records).encode()).hexdigest()

    def save_session(self, session: ProcessingSession):
        """Save processing session to file"""
        try:
            os.makedirs(os.path.dirname(self.session_file), exist_ok=True)
            temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', dir=os.path.dirname(self.session_file),
                                                 prefix='.session-', delete=False) as f:
                    temporary_path = f.name
                    json.dump(asdict(session), f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temporary_path, self.session_file)
            finally:
                if temporary_path and os.path.exists(temporary_path):
                    os.unlink(temporary_path)
            logger.info(f"Saved processing session {session.session_id}")

        except Exception as e:
            logger.error(f"Failed to save session: {e}")
            raise

    def get_uploaded_leaders(self) -> List[int]:
        """Get list of leaders that have uploaded trajectory files"""
        try:
            uploaded = []
            raw_dir = self.folders['raw']

            if not os.path.exists(raw_dir):
                return uploaded

            for filename in os.listdir(raw_dir):
                if filename.endswith('.csv') and filename.startswith('Drone '):
                    try:
                        drone_id = int(filename.replace('Drone ', '').replace('.csv', ''))
                        uploaded.append(drone_id)
                    except ValueError:
                        continue

            return sorted(uploaded)

        except Exception as e:
            logger.error(f"Failed to get uploaded leaders: {e}")
            return []

    def get_expected_top_leaders(self) -> List[int]:
        """Get current top-level leader IDs from swarm configuration."""
        try:
            swarm_data = self.formation()
            leaders = []
            for drone in swarm_data:
                try:
                    if int(drone.get('follow', -1)) == 0:
                        leaders.append(int(drone.get('hw_id')))
                except (TypeError, ValueError):
                    continue
            return sorted(leaders)
        except Exception as e:
            logger.error(f"Failed to determine expected top leaders: {e}")
            return []

    def detect_changes(self) -> Dict[str, Any]:
        """Detect what has changed since last processing session"""
        current_session = self.get_current_session()
        current_fingerprint = self.generate_swarm_fingerprint()
        current_params = self.generate_parameters_hash()
        current_raw_inputs = self.generate_raw_inputs_hash()
        uploaded_leaders = self.get_uploaded_leaders()

        changes = {
            'has_previous_session': current_session is not None,
            'swarm_structure_changed': False,
            'parameters_changed': False,
            'trajectory_files_changed': False,
            'processed_outputs_changed': False,
            'new_uploads': [],
            'missing_uploads': [],
            'leader_structure_changed': False,
            'requires_full_reprocess': False,
            'safe_to_incremental': True
        }

        if current_session is None:
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False
            logger.info("No previous session found - full processing required")
            return changes

        try:
            outputs_hash = self.generate_processed_outputs_hash()
        except OSError:
            outputs_hash = None
        if not current_session.processed_outputs_hash or outputs_hash != current_session.processed_outputs_hash:
            changes['processed_outputs_changed'] = True
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False

        # Check swarm structure changes
        if current_fingerprint != current_session.swarm_fingerprint:
            changes['swarm_structure_changed'] = True
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False
            logger.warning("Swarm structure changed - full reprocess required")

        # Check parameter changes
        if current_params != current_session.parameters_hash:
            changes['parameters_changed'] = True
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False
            logger.warning("Processing parameters changed - full reprocess required")

        if current_raw_inputs != (current_session.raw_inputs_hash or ""):
            changes['trajectory_files_changed'] = True
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False
            logger.warning("Uploaded trajectory contents changed - full reprocess required")

        # Check upload changes
        previous_leaders = set(current_session.processed_leaders)
        current_leaders = set(uploaded_leaders)

        changes['new_uploads'] = list(current_leaders - previous_leaders)
        changes['missing_uploads'] = list(previous_leaders - current_leaders)

        # Check if leader structure changed (critical edge case)
        if changes['missing_uploads'] or (changes['new_uploads'] and changes['swarm_structure_changed']):
            changes['leader_structure_changed'] = True
            changes['requires_full_reprocess'] = True
            changes['safe_to_incremental'] = False
            logger.warning("Leader structure changed - full reprocess required")

        return changes

    def input_identity(self) -> Dict[str, str]:
        identity = {
            'swarm_fingerprint': self.generate_swarm_fingerprint(),
            'parameters_hash': self.generate_parameters_hash(),
            'raw_inputs_hash': self.generate_raw_inputs_hash(),
        }
        if any(value == 'unknown' for value in identity.values()):
            raise ValueError('Trajectory inputs could not be fingerprinted; retry generation')
        return identity

    def create_processing_session(self, processed_leaders: List[int], total_drones: int,
                                  expected_inputs: Optional[Dict[str, str]] = None) -> ProcessingSession:
        """Create a new processing session"""
        session_id = uuid.uuid4().hex
        timestamp = datetime.now().isoformat()
        identity = self.input_identity()
        if expected_inputs is not None and identity != expected_inputs:
            raise ValueError('Trajectory inputs changed during generation; regenerate the package')

        session = ProcessingSession(
            session_id=session_id,
            timestamp=timestamp,
            swarm_fingerprint=identity['swarm_fingerprint'],
            processed_leaders=processed_leaders,
            total_drones=total_drones,
            parameters_hash=identity['parameters_hash'],
            raw_inputs_hash=identity['raw_inputs_hash'],
            processed_outputs_hash=self.generate_processed_outputs_hash(),
        )

        self.save_session(session)
        return session

    def clear_session(self):
        """Clear current processing session"""
        try:
            if os.path.exists(self.session_file):
                os.remove(self.session_file)
                logger.info("Cleared processing session")
        except Exception as e:
            logger.error(f"Failed to clear session: {e}")

    def get_processing_recommendation(self) -> Dict[str, Any]:
        """Get smart recommendation for processing approach"""
        changes = self.detect_changes()
        uploaded_leaders = self.get_uploaded_leaders()
        expected_top_leaders = self.get_expected_top_leaders()
        missing_uploaded_leaders = sorted(set(expected_top_leaders) - set(uploaded_leaders))
        orphan_uploaded_leaders = sorted(set(uploaded_leaders) - set(expected_top_leaders))

        recommendation = {
            'action': 'unknown',
            'message': '',
            'details': [],
            'requires_confirmation': False,
            'uploaded_count': len(uploaded_leaders),
            'changes': changes,
            'expected_top_leaders': expected_top_leaders,
            'uploaded_leaders': uploaded_leaders,
            'missing_uploaded_leaders': missing_uploaded_leaders,
            'orphan_uploaded_leaders': orphan_uploaded_leaders,
        }

        if not uploaded_leaders:
            recommendation.update({
                'action': 'no_uploads',
                'message': 'No trajectory files uploaded',
                'details': ['Please upload at least one leader trajectory before processing']
            })
            return recommendation

        if changes['requires_full_reprocess']:
            if changes['swarm_structure_changed']:
                recommendation.update({
                    'action': 'mandatory_full_reprocess',
                    'message': 'Configuration changed - full reprocess required',
                    'details': [
                        'Swarm structure has been modified',
                        'Existing trajectories are incompatible',
                        'Previous outputs remain available until a complete replacement is generated'
                    ],
                    'requires_confirmation': True
                })
            elif changes['parameters_changed']:
                recommendation.update({
                    'action': 'mandatory_full_reprocess',
                    'message': 'Parameters changed - full reprocess required',
                    'details': [
                        'Processing parameters have been modified',
                        'Existing trajectories may be inconsistent',
                        'Previous outputs remain available until a complete replacement is generated'
                    ],
                    'requires_confirmation': True
                })
            elif changes['trajectory_files_changed']:
                recommendation.update({
                    'action': 'mandatory_full_reprocess',
                    'message': 'Uploaded trajectories changed - full reprocess required',
                    'details': [
                        'One or more uploaded leader CSV files changed',
                        'Existing processed outputs are no longer authoritative',
                        'All cluster trajectories will be regenerated from the updated raw inputs'
                    ],
                    'requires_confirmation': True
                })
            elif changes['leader_structure_changed']:
                recommendation.update({
                    'action': 'mandatory_full_reprocess',
                    'message': 'Leader structure changed - full reprocess required',
                    'details': [
                        'Top leaders have been modified',
                        'Formation structure is now incompatible',
                        'Previous outputs remain available until a complete replacement is generated'
                    ],
                    'requires_confirmation': True
                })
            else:
                recommendation.update({
                    'action': 'recommended_full_reprocess',
                    'message': 'Full reprocess recommended for consistency',
                    'details': [
                        f'{len(uploaded_leaders)} trajectory files ready',
                        'Starting fresh ensures all data is consistent',
                        'Previous outputs remain available until a complete replacement is generated'
                    ],
                    'requires_confirmation': True
                })

        elif changes['new_uploads']:
            recommendation.update({
                'action': 'incremental_with_option',
                'message': f'New uploads detected - choose processing method',
                'details': [
                    f'{len(changes["new_uploads"])} new trajectory files uploaded',
                    'You can add to existing data or start fresh',
                    'Fresh processing recommended for consistency'
                ],
                'requires_confirmation': True
            })

        else:
            recommendation.update({
                'action': 'safe_incremental',
                'message': 'Ready to process trajectories',
                'details': [
                    f'{len(uploaded_leaders)} trajectory files ready',
                    'No conflicts detected with existing data'
                ]
            })

        return recommendation
