# Station file comparison and project copy

The [Project Setup guide](../../../docs/guides/project-setup.md#save-a-station-snapshot-as-a-new-project-in-the-local-rehearsal) describes the operator workflow. From the repository root, run `python -m pytest -q -o addopts= tools/rehearsals/migration` for the local tests.

The isolated rehearsal mounts `make_migration_router(source_root, paths, require_admin_request)` against a fixed read-only snapshot and mode-specific project paths. Build its dashboard with `REACT_APP_MIGRATION_PREVIEW=true`. The ordinary GCS application omits these routes.

**Preview** reads the selected mode's fleet, swarm assignments and origin. Comparing against a project uses the existing saved fleet-plan head. A review can produce a portable copy when both fleet and swarm inputs are present and valid. A missing origin stays visibly missing and is saved as null. In SITL a packaged default is identified by filename if selected.

**Additional fields** in older station files may be flat JSON properties. Documented aircraft metadata such as `role_hint` has an established mapping. Additional eligible property names appear on explicit review and retain their JSON values. A literal legacy `extensions` object requires this review before its members become portable fields. Collisions, invalid types and station-owned or recognized credential fields require resolution in the source data. The original files stay intact. The default inventory limits display of unknown field names. The reviewed data retains every eligible name.

**Save as project** fetches a standard MDS ZIP from `GET /api/rehearsal/migration/bundle`. Its digest binds the raw input bytes and names, mode, review choice and normalized project data. The server rechecks the snapshot when preparing the ZIP and answers 409 if the review no longer matches. Existing library import and receipt routes create an independent project transaction and recover a repeated request by its UUID. The download and preview never initialize a catalog.

The source reader pins files and checks the identity of consulted paths across the scan. These checks detect ordinary concurrent replacements and sibling file creation or removal. The rehearsal also uses a read-only source snapshot. A future migration of a running writable station needs an owner-coordinated capture across its independent writers to establish one transaction boundary.
