# Reconnect fixture

The FastAPI router lives in `reconnect_store.py`. Mount `make_reconnect_router(store)` on the loopback rehearsal service and keep `store.running()` active for its lifetime. Each station gets a distinct writable directory for `ReconnectStore`. GET reads the stored report. One background worker advances local verification even after the browser closes. POST actions compare the last reviewed operator generation inside a SQLite write transaction. A restart resumes the stored step.

**Software.** The fixture builds two reproducible commits in a private local Git repository, on branch `demo-main`. Its only tracked file is a synthetic release marker named `VERSION`. The software ID is the complete Git commit ID. The simulated device reads the marker back from its own file and compares it to the blob in that commit. This exercises independent software-version reporting without installing an MDS binary.

**Project data.** A revision takes the real public MDS project sample, edits H2's callsign in its typed fleet plan and carries forward its other fields and referenced attachment. The application’s existing bundle verifier computes `portable_content_digest` across the revision graph, content and asset sizes/digests. Each simulated device stages the ZIP, verifies its content, then reopens its local copy to read the revision and callsign. SQLite records the selected versions only after successful readback. The injected data fault truncates the staged ZIP. The software fault changes the staged release-marker bytes. Retrying after a data failure retains the successful software receipt.

**Addresses and identity.** Three synthetic enrolled UUIDs have known local endpoint aliases in the TEST-NET-1 address range. Confirming an address rechecks the current configured and online-reported addresses using the shared ownership helper. The selected alias must map to the expected enrolled UUID. Choosing the configured address edits routing intent only. Choosing a free address with no fixture identity fails verification. An unexpected UUID stays in identity review. The demonstration does not change a network interface or establish a live enrollment.

**Qualification boundary.** The fixture proves persistence, stale-review handling, independent tracks, staged bytes and local artifact readback. It covers a pre-enrolled three-device loopback scenario. The worker’s local JSON-in-SQLite session is specific to this rehearsal. The existing production catalog and enrollment owners retain responsibility for migrations and any later field integration.

From the repository root with the MDS test dependencies installed, run
`python -m pytest -q -o addopts= tools/rehearsals/reconnect/test_reconnect_store.py`.
The dashboard selects this Fleet Ops rehearsal at build time with
`REACT_APP_RECONNECT_REHEARSAL=true`. Only the isolated launcher mounts its API.

## Saved-project rehearsal

The catalog station mounts the same loopback API with `CatalogReconnectStore(root, service)` using the Project Setup service for that station's SITL library. Its three synthetic readers start with no assigned setup. H2 starts offline with a clean transfer selected. Each node retains its own desired revision, progress, last verified receipt and previous distinct verified receipt.

A saved assignment names the exact project ID, default fleet-plan head revision and fleet-plan digest shown in Project Setup. The station exports and verifies that head and its attachments in a package capped at 16 MiB. The reader accepts one fleet-plan head at schema version 1, requires consumer version 1 and checks the selected member's hardware ID. The exporter checks project visibility and its metadata tag before and after creating the package. The stored package remains available to queued jobs across later library changes and station restarts.

All three saved actions carry the reviewed `generation`, `library_id` and `mode`. Use `assign_saved` with `project_id`, `revision`, `digest` and a nonempty `targets` array. Replacing an unresolved target requires `replace_pending: true`. A node pairs with the selected project. Cancelling its first unfinished assignment releases that pairing. Once a node has verified a project, changing its pairing requires a rehearsal reset. Use `cancel_saved` with `node` to discard pending work and retain the last verified setup. After two distinct verified selections, `rollback_saved` queues the previous verified package for that node under a new job ID. An offline node retains its last report until it returns and passes identity and address checks.

For an independent readback, open `nodes/<node>/<lastVerified.packageDigest>.zip` under the station's rehearsal directory. Verify the ZIP using `verify_project_bundle` with `expected_snapshot_digest=lastVerified.packageDigest`. The package digest identifies the manifest, including the source project identity. The separate `lastVerified.data` digest identifies the fleet-plan content and its referenced assets. The node report names the specific job, project, revision, member callsign, library and mode. The job ID changes on replacement and rollback even when two requests select identical bytes. A readback here describes the fixture's local file reader.

Run both fixture suites with `python -m pytest -q -o addopts= tools/rehearsals/reconnect`.
