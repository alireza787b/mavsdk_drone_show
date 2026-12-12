# Companion instance-data ownership

This describes the local modernization candidate. Enrollment and software sync
do **not yet** populate this cache automatically. The delivery/bootstrap and
remaining runtime-reader integration are release acceptance items, not an
operator procedure to perform manually.

## Storage and selection

The companion uses the existing `ProjectPaths` external root rules: explicit
`MDS_DATA_ROOT`, otherwise `$XDG_DATA_HOME/mds` or `~/.local/share/mds` for the
service user. The root must be separate from the software checkout.

| Data | Owner and location |
| --- | --- |
| Authored fleet, formation and origin | Existing GCS project catalog and active-station workflow |
| Immutable received fleet-plan bytes | Existing content-addressed asset store, `<root>/<mode>/assets` |
| Companion pairing, selected generation and receipts | `NodeConfigCache`, `<root>/<mode>/node/config-cache.sqlite3` |
| Node settings and credentials | Existing reviewed Settings receiver and protected installation files; a fleet plan cannot replace them |
| Software | Git checkout; code updates are independent of data selection |

A projection is a complete validated fleet/formation/origin snapshot. Both
supported fleet-plan versions retain their typed fields, including v2 additional
fields. The receiver is bound to the station deployment, project, enrollment
incarnation, node UUID, hardware ID and REAL/SITL mode. A different receiver or
mode cannot reuse the store. Those identity strings and content hashes do not
authenticate a sender; delivery must separately enforce existing station trust
and reviewed enrollment authority.

1. **Stage** verifies complete canonical bytes before recording a durable receipt.
   A failed or partial transfer does not change the selection.
2. **Select** compares the reviewed previous selection, requires the newest
   staged generation, and atomically records the new pointer and receipt.
3. **Consume** passes one immutable `SelectedNativeContext` to a native reader.
   `DroneConfig` and `ConfigLoader` accept this explicit input, without opening
   checkout fleet/formation files or downloading a fallback.
4. **Read back** records evidence from the named consumer in the current process
   and selection. Staging, selecting and consumer verification are separate.

Retries return their original receipts. Older delayed generations cannot replace
a newer stage; a deliberate rollback is a new higher generation containing the
reviewed older data. Missing or corrupt selected bytes produce an error, never a
fallback to another mode or a shipped fleet. A new process retains selected data
and history, but must provide new consumer evidence. Independent readers receive
the context from the active owner; opening another owner with a different process
ID intentionally invalidates the previous owner's current-process operations.

The selected context detaches public nested values. A new selection does not
change an existing consumer's position ID, transport address or configuration.
An explicit lifecycle/admission boundary must adopt it; sockets and running
missions must not silently switch because a pointer changed.

## Remaining integration

- Provision the external node store through bootstrap, preserving existing
  identity/settings and keeping an unassigned companion visible for enrollment.
- Authorize a receiver-specific immutable assignment through the existing GCS
  catalog/enrollment owners. Reuse the retained assignment and delivery journal
  schemas. Authenticate the machine fetch and reject another valid node's token.
- Connect startup, heartbeat, communicator, native API and scheduled/standalone
  subprocesses to that same admitted selection. Preserve existing flight-command
  ownership and live Smart Swarm formation contracts.
- Connect selected show/trajectory artifacts and their launch-position readers.
  A fleet plan alone supplies no show positions: the context-backed
  `load_all_configs()` returns an empty mapping instead of consulting checkout
  trajectories. This adapter alone does not qualify show execution.
- Inventory explicit legacy `mav_sys_id` pins and migrate them through a typed
  supported owner before adopting existing hardware; arbitrary additional fields
  are metadata, not transport overrides.
- Prove receipt lookup, reboot, software-only update, offline reconnect and
  saved-versus-running Settings through the real enrollment/dashboard flow.

The stock legacy/SITL reader remains unchanged unless an explicit selected context
is provided. Its continued availability is compatibility for this local stage,
not evidence that the final Git-independent migration is complete.
