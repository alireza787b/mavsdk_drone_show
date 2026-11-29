# Station file comparison rehearsal

The Project Setup guide describes the [operator workflow](../../../docs/guides/project-setup.md#compare-station-files-in-the-local-migration-rehearsal). To run the local regression suite from the repository root, use `python -m pytest -q -o addopts= tools/rehearsals/migration`.

A rehearsal host mounts `make_migration_router(source_root, paths, require_admin_request)` with a fixed station snapshot and mode-specific `ProjectPaths`. Build its dashboard with `REACT_APP_MIGRATION_PREVIEW=true`. The ordinary GCS application does not register this route.

The inventory reads fleet and swarm JSON or legacy CSV plus the station origin. Selecting a project opens the existing catalog read-only and compares with one saved fleet-plan revision. File changes detected during a read, incompatible formats and ambiguous sources are reported in the affected row. The independent files can have different save times. Capture a consistent source snapshot before using this comparison for a future import.
