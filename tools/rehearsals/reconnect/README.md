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
