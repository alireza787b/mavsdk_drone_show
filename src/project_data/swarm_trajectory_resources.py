"""Project catalog accessors for authored Swarm Trajectory revisions."""

from . import workspace
from .swarm_trajectory_schema import SWARM_TRAJECTORY_DOMAIN, validate_swarm_trajectory_payload


def save_swarm_trajectory(service, project_id: str, payload: dict, *, expected_revision: int | None,
                          expected_workspace_generation: int, actor: str,
                          asset_digests: tuple[str, ...] = ()) -> dict:
    """Save one complete authored route revision without station adoption."""
    normalized = validate_swarm_trajectory_payload(payload)
    return service.save_resource(
        project_id,
        SWARM_TRAJECTORY_DOMAIN,
        normalized,
        expected_revision=expected_revision,
        expected_workspace_generation=expected_workspace_generation,
        actor=actor,
        asset_digests=asset_digests,
    )


def read_swarm_trajectory(service, project_id: str, *, revision: int | None = None) -> dict | None:
    record = (service.catalog.get_current(project_id, SWARM_TRAJECTORY_DOMAIN)
              if revision is None else service.catalog.get_revision(project_id, SWARM_TRAJECTORY_DOMAIN, revision))
    return service.validate_record(record, verify_assets=False) if record is not None else None


def read_current_swarm_trajectory_workspace(service) -> tuple[str | None, int, dict | None]:
    if service is None:
        return None, 0, None
    with service.catalog._transaction(write=False):
        generation, project_id = workspace.selection(service.catalog)
        if project_id is None:
            return None, generation, None
        record = service.catalog.get_current(project_id, SWARM_TRAJECTORY_DOMAIN)
    return project_id, generation, read_swarm_trajectory(service, project_id) if record else None


__all__ = [
    "SWARM_TRAJECTORY_DOMAIN", "read_current_swarm_trajectory_workspace",
    "read_swarm_trajectory", "save_swarm_trajectory",
]
