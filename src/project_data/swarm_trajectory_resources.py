"""Project catalog accessors for authored Swarm Trajectory revisions."""

from . import workspace
from .bundle_capacity import check_bundle_capacity
from .bundles import MAX_RESOURCES
from .contracts import RevisionConflict, canonical_bytes, label
from .show_artifacts import open_verified_asset
from .swarm_trajectory_schema import SWARM_TRAJECTORY_DOMAIN, prepare_trajectory_edit, trajectory_asset_sizes


class RouteNameConflict(RevisionConflict):
    """The reviewed name is in use by another current route."""


def check_trajectory_save(service, previous_revision, saved):
    """Guard the proposed head inside the transaction that advances it."""
    db = service.catalog._db
    project, domain, route_id = saved["project_id"], saved["domain"], saved["resource_id"]
    name = saved["payload"]["data"]["name"]
    previous_name = None
    if previous_revision is not None:
        previous_name = db.execute(
            """SELECT json_extract(payload, '$.data.name') FROM revisions
               WHERE project_id=? AND domain=? AND resource_id=? AND revision=?""",
            (project, domain, route_id, previous_revision),
        ).fetchone()[0]
    if previous_name != name:
        # Stored payloads are canonical JSON. Only parse candidate rows containing
        # the encoded name field, and match the actual route label inside those.
        encoded_name = '"name":' + canonical_bytes(name).decode("utf-8")
        duplicate = db.execute(
            """SELECT 1 FROM current_revisions c JOIN revisions r USING (project_id, domain, resource_id, revision)
               WHERE c.project_id=? AND c.domain=? AND c.resource_id<>? AND
                   CASE WHEN instr(r.payload, ?) THEN json_extract(r.payload, '$.data.name') END = ? LIMIT 1""",
            (project, domain, route_id, encoded_name, name),
        ).fetchone()
        if duplicate:
            raise RouteNameConflict("A saved route already has this name. Choose another name.")
    check_bundle_capacity(service, previous_revision, saved)


def save_swarm_trajectory(service, project_id: str, payload: dict, *, expected_revision: int | None,
                          expected_workspace_generation: int, actor: str,
                          asset_digests: tuple[str, ...] = (), resource_id: str = "default") -> dict:
    """Save one complete authored route revision without station adoption."""
    return service.save_resource(
        project_id,
        SWARM_TRAJECTORY_DOMAIN,
        payload,
        expected_revision=expected_revision,
        expected_workspace_generation=expected_workspace_generation,
        actor=actor,
        asset_digests=asset_digests,
        resource_id=resource_id,
    )


MAX_PLANNER_SOURCE_BYTES = 16 * 1024 * 1024


def save_reviewed_trajectory(service, project_id, proposed, previous, *, resource_id, revision, generation,
                             actor, source_upload=None):
    """Keep immutable file pins and authored data together in a single CAS revision."""
    data = prepare_trajectory_edit(proposed, previous)
    if source_upload is not None:
        filename, stream = source_upload
        obj = service.assets.put(stream, max_bytes=MAX_PLANNER_SOURCE_BYTES)
        source = {"name": filename, "sha256": obj.sha256, "size_bytes": obj.size_bytes}
        if data["source"] is None or data["source"]["sha256"] != obj.sha256:
            data["outputs"] = {"processed": [], "plots": [], "session": None}
            data["summary"] = {"waypoint_count": len(data["route"]["waypoints"])}
        data["source"] = source
    return save_swarm_trajectory(
        service, project_id, data, resource_id=resource_id, expected_revision=revision or None,
        expected_workspace_generation=generation, actor=actor, asset_digests=tuple(trajectory_asset_sizes(data)),
    )


def open_reviewed_trajectory_source(service, project_id, generation, resource_id, revision):
    """Open the verified original at an immutable revision of the selected project."""
    if service is None:
        raise LookupError("Project not found")
    catalog = service.catalog
    with catalog._transaction(write=False):
        if workspace.selection(catalog) != (generation, project_id):
            raise RevisionConflict("The selected project changed")
        record = catalog.get_revision(project_id, SWARM_TRAJECTORY_DOMAIN, revision, resource_id=resource_id)
    if record is None:
        raise LookupError("Route revision not found")
    data = service.validate_record(record, verify_assets=False)["payload"]["data"]
    if data["source"] is None:
        raise LookupError("This route revision has no original file")
    stream = open_verified_asset(service.assets, data["source"])
    try:
        # A large legacy original can take time to verify. Recheck selection
        # without holding a SQLite read transaction during object I/O.
        with catalog._transaction(write=False):
            if workspace.selection(catalog) != (generation, project_id):
                raise RevisionConflict("The selected project changed")
        return data["source"], stream
    except BaseException:
        stream.close()
        raise


def read_swarm_trajectory(service, project_id: str, *, revision: int | None = None,
                          resource_id: str = "default") -> dict | None:
    record = (service.catalog.get_current(project_id, SWARM_TRAJECTORY_DOMAIN, resource_id=resource_id)
              if revision is None else service.catalog.get_revision(
                  project_id, SWARM_TRAJECTORY_DOMAIN, revision, resource_id=resource_id))
    return service.validate_record(record, verify_assets=False) if record is not None else None


def read_current_swarm_trajectory_workspace(service, *, resource_id: str = "default") -> tuple[str | None, int, dict | None]:
    if service is None:
        return None, 0, None
    with service.catalog._transaction(write=False):
        generation, project_id = workspace.selection(service.catalog)
        if project_id is None:
            return None, generation, None
        record = service.catalog.get_current(project_id, SWARM_TRAJECTORY_DOMAIN, resource_id=resource_id)
    return project_id, generation, service.validate_record(record, verify_assets=False) if record is not None else None


def list_current_swarm_trajectories(service) -> dict:
    if service is None:
        return {"project_id": None, "workspace_generation": 0, "routes": []}
    catalog = service.catalog
    with catalog._transaction(write=False):
        generation, project_id = workspace.selection(catalog)
        routes = [dict(row) for row in catalog._db.execute(
            """SELECT c.resource_id, c.revision, json_extract(r.payload, '$.data.name') AS name,
                      json_array_length(r.payload, '$.data.route.waypoints') AS waypoint_count
               FROM current_revisions c JOIN revisions r USING (project_id, domain, resource_id, revision)
               WHERE c.project_id=? AND c.domain=?
               ORDER BY c.resource_id LIMIT ?""",
            (project_id, SWARM_TRAJECTORY_DOMAIN, MAX_RESOURCES + 1),
        )]
    if len(routes) > MAX_RESOURCES:
        raise ValueError("The route catalog exceeds the project resource limit")
    routes.sort(key=lambda route: (label(route["name"]).casefold(), route["resource_id"]))
    return {"project_id": project_id, "workspace_generation": generation, "routes": routes}


__all__ = [
    "SWARM_TRAJECTORY_DOMAIN", "read_current_swarm_trajectory_workspace",
    "read_swarm_trajectory", "save_swarm_trajectory", "list_current_swarm_trajectories",
]
