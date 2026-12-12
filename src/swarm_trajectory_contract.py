"""Package identity shared by mission review, dispatch and aircraft execution."""

from pydantic import BaseModel, ConfigDict, Field, field_validator
import hashlib
from pathlib import Path


class SwarmTrajectoryPackage(BaseModel):
    model_config = ConfigDict(extra='forbid')

    revision: str = Field(min_length=1, max_length=128)
    # Generated trajectories are keyed by hardware identity, not show slots.
    files: dict[str, str] = Field(min_length=1)

    @field_validator('files')
    @classmethod
    def validate_files(cls, files):
        for aircraft, digest in files.items():
            if not aircraft.isdecimal() or str(int(aircraft)) != aircraft or int(aircraft) < 1:
                raise ValueError('Trajectory aircraft identities must be positive canonical integers')
            if len(digest) != 64 or any(character not in '0123456789abcdef' for character in digest):
                raise ValueError('Trajectory file identity must be a lowercase SHA-256 digest')
        return files


def verify_local_package(package, hardware_id, trajectory_path, *, native_context=None):
    """Prove file presence/identity during node prepare/commit, without arming."""
    parsed = SwarmTrajectoryPackage.model_validate(package)
    expected = parsed.files.get(str(hardware_id))
    if expected is None:
        raise ValueError('This aircraft is missing from the reviewed trajectory package')
    if native_context is not None:
        from src.project_data.mission_input_transport import open_selected_mission_input
        if str(native_context.hw_id) != str(hardware_id):
            raise ValueError('Trajectory verification requires the installed hardware identity')
        asset = native_context.mission_asset('swarm_trajectory')
        if asset is None or (asset['sha256'], asset['source_revision']) != (expected, parsed.revision):
            raise ValueError('Selected trajectory differs from the reviewed package; receive current inputs and review again')
        try:
            with open_selected_mission_input(native_context, 'swarm_trajectory'):
                return
        except (OSError, LookupError) as error:
            raise ValueError('Selected trajectory object is unavailable') from error
    try:
        with Path(trajectory_path).open('rb') as source:
            actual = hashlib.file_digest(source, 'sha256').hexdigest()
    except OSError as exc:
        raise ValueError('Reviewed trajectory file is unavailable; synchronize this aircraft') from exc
    if actual != expected:
        raise ValueError('Trajectory file differs from the reviewed package; synchronize and review again')
