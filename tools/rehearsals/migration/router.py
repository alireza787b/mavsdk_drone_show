"""Local rehearsal alias for the normal station snapshot reader."""
from api_routes.project_station_snapshot import station_snapshot_router


def make_migration_router(source_root, paths, authorize):
    return station_snapshot_router(lambda: source_root, paths.mode, lambda: paths, authorize,
                                   prefix="/api/rehearsal/migration")
