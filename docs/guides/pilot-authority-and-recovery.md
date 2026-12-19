# Pilot authority and recovery verification

An observed pilot takeover ends the current follower's application authority.
Land, Return, an external mode change, disarm and an ambiguous native-mode
readback latch that operation off. The sender is stopped immediately when it
has been primed, is tracking, is holding internally or has an entry request
pending. Later acknowledgements or reconnects do not clear the latch. A new
deliberate operator command creates a new operation; status lookup never does.

For routine operation, use the [operator briefing and planned RC handover](smart-swarm-field-workflow.md#operator-briefing-and-planned-rc-handover):
after the initial phase, use MDS for mission commands and cancel the software
operation before a planned RC transfer, with aircraft confirmation. Emergency
RC intervention remains independent of GCS cancellation. This briefing is an
operational instruction, not native pilot-retention acceptance.

## Native transport boundary

Stopping an application or cancelling an RPC cannot recall a MAVLink mode
request already handed to the transport. A sufficiently short pilot-mode
interval may also fall between MAVSDK mode observations. An internally requested
Hold and an external selection of the same Hold mode cannot be distinguished
from the mode label alone. These cases require native source/authority evidence.

Application sender cancellation is therefore a mitigation, not proof of pilot
retention. Native acceptance must include an older mode request already in
transit, either side of the pilot action, duplicates, reconnect and observation
lag. Use PX4's own clock, requested actions, sender identity and actual mode.
Retain a failed candidate result. Require independent PX4 integration review
before flight acceptance when native pilot retention has not passed. Do not
change RC override/failsafe settings to make the application test pass.

An old takeover reason alone is not evidence that the aircraft is still under
pilot control. Handoff reporting exposes the fresh observed mode separately;
an observed return to Offboard cannot be reported as preserved pilot control.

## Command identity across restart

The node consumes each identified command durably before mutating mission
state. The SQLite history lives alongside the runtime assignment under
`<data-root>/<mode>/node/commands/node-command-<hw_id>.sqlite3` for the prepared
managed entry, or beside an explicitly retained `MDS_SWARM_RUNTIME_ASSIGNMENT_PATH`.
The unconverted source entry still defaults to `logs/runtime`. Stopped conversion
and the remaining activation boundary are documented in
[companion instance data](../reference/companion-instance-data.md#installed-command-storage-local-candidate). It contains identifiers, payload hashes and
receipt metadata, without command callback credentials. Preserve it across
coordinator updates and restarts. Consumed identities are not expired with the
bounded in-memory cache; storage grows with operator intents.

After restart, a repeated identity returns retained terminal evidence or an
unknown execution outcome. It cannot reinstall the operation. A crash after
the claim but before receipt persistence also remains unknown. A distinct,
deliberately issued command gets a new identity. If the durable claim cannot be
written, the node rejects installation rather than performing untracked work.
Legacy requests without a command identity do not gain this restart guarantee.
The history cannot invalidate a delayed first delivery the node never saw,
or revoke a native mode request already in flight. General flight overrides
currently carry no node-incarnation or pilot-authority generation. Preventing
those obsolete first deliveries requires a reviewed authority-generation
contract; the durable consumed-ID fence does not provide that contract.

The GCS journal keeps exact per-aircraft newer-intent references in
`superseded_by`. These record intent, not proof that the newer command reached
an offline aircraft. Late results remain attached to the original command and
cannot reactivate a superseded receipt. Shared startup barriers may abort a
required-role launch; they do not broaden a later command's reviewed targets.

## Sequential RTL evidence

Sequential RTL keeps its preparatory Hold and each subsequent RTL distinct.
If the Hold cannot reach a required aircraft and no RTL was sent, report that
explicitly. `hold_confirmation.delivery_at_stop` preserves delivery evidence
when the sequence stopped; later Hold receipts update current evidence without
rewriting that historical outcome. Direct Return remains a separate action.

A pending Sequential RTL retains its idempotency key through navigation and
reload. Recovery uses the read-only
`GET /api/v1/swarm/runtime/sequential-return?idempotency_key=...` lookup. Missing
or ambiguous receipts remain unconfirmed; refreshing does not create another
flight action. A deliberate new action uses a new identity.

Keep the existing three-second brief-loss presentation grace. Raw ages, native
mode changes and command outcomes remain separate from settled presentation.
Do not infer movement, RC reception or successful landing from a card, link
status, command ACK or teardown receipt.
