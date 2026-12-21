# Companion instance-data ownership

This describes the local modernization candidate. Normal station saves and
enrollment publish receiver assignments. Managed systemd services and prepared
SITL slots use the installed entry and can start from verified offline data.
Local startup, process custody, configuration adoption and native mission
receipts apply to their tested installations and revisions. The replacement
release image and physical aircraft still require their own qualification.

## Storage and selection

The companion uses the existing `ProjectPaths` external root rules: explicit
`MDS_DATA_ROOT`, otherwise `$XDG_DATA_HOME/mds` or `~/.local/share/mds` for the
service user. The root must be separate from the software checkout.

| Data | Owner and location |
| --- | --- |
| Authored fleet, formation and origin | Existing GCS project catalog and active-station workflow |
| Approved assignment and receiver projection | Existing catalog assignment/delivery tables, with immutable projection objects in its asset store |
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

## Installed show snapshot boundary

The local candidate's `snapshot_installed_shows` prepares Standard and Custom
Show objects from their existing **installed station selections**, independently
of saved project drafts. Standard Show chooses its CSV by position ID, not
hardware ID. A missing position and an explicitly empty installation omit that
role; an unreviewed legacy installation requires its existing installation review.
Private rollback packages remain valid sources.

The snapshot records source content and installation generation, verifies or
imports complete objects outside SQLite, and offers a detached manifest. Cached
objects are verified and reused without staging another copy. Imports check the
expected digest before permanent publication. The eventual publisher must recheck
the snapshot inside its catalog transaction: station selection, catalog/store
identity and verified objects' file identity/change metadata must still match.
These short metadata checks do not hash CSVs while holding SQLite. As elsewhere
in the local store, this detects ordinary replacement and change; it is not
attestation against privileged filesystem manipulation.

Receiver preparation now binds that installed-source digest to its immutable
assignment. The existing private review includes this source pin and refuses a
changed installation at commit. A show-only install or rollback advances the
assignment; receiver replacement can preserve another receiver's grant only
across identical fleet and source pins. Returning to older content requires a
new grant. Existing fleet-only intent bytes remain readable after the additive
catalog upgrade. Two unreviewed installation pointers retain the legacy form;
a partly reviewed pair requires coherent installation review.

Normal Save and enrollment publication use these source pins. The installed
readers below cover Standard Show, Custom Show, Hover and generated Swarm
Trajectory inputs. New release and field flight checks use the exact installed
assets, assignments and supported mission cases.

## Installed Hover input

`hover_installation` reuses the catalog's current/previous/revision selection
pattern and its existing object store. Schema 13 adds one initially unreviewed
row per mode; upgrading an existing catalog does not select a checkout file.
Fresh initialization validates the release Hover fixture and stores its exact
bytes before publishing the new mode directory. Installer reruns and project
restores preserve existing installed choices.

An existing installation imports its effective legacy CSV through the station
maintenance review/apply operation. It validates complete bounded CSV bytes,
source identity and station scope before publication, stages objects outside
SQLite, and rechecks selection/source/object metadata in the publishing
transaction. A matching lost-response retry verifies the same source/object and
returns the current generation without advancing it. A different concurrent
selection requires a new review. Rollback retains objects and advances generation.
A private station backup carries both catalog and current/previous objects;
a portable project ZIP does not silently activate a private station Hover override.

Once reviewed, Hover participates in the same assignment source pin, authenticated
object transfer and managed show reader. Its source revision is the complete CSV
hash, source generation is the station revision, and its selector is null. A
Hover-only station can publish with both show selections unreviewed. A partly
reviewed Standard/Custom pair still requires coherent review. Until Hover is
reviewed, existing source digests and fleet-only behavior remain unchanged.
Managed Custom/Hover command handlers use their admitted objects, not a legacy
filename parameter. [Capture/restore commands](../guides/station-recovery.md#recover-installed-hover).

## Native pull owner

`CompanionConfigurationPull` is the native client of the assignment endpoint.
Its caller owns the async lifecycle and serializes refreshes; this component
does not install a daemon, repeat requests indefinitely or activate missions.
It uses the installed GCS API URL and existing file-based bearer credentials.
An explicit HTTPS URL, certificate validation and reverse-proxy prefix survive
the first request. Redirects and ambient netrc credentials are not accepted.

A refresh has an eight-second network budget and a bounded uncompressed body.
Only a complete validated receiver projection can be staged and selected. An
ETag is tied to that verified selection; an older response cannot replace newer
data. Local status and selected inputs remain readable while a fetch waits.
Changing or closing the process owner fences late publication.

Mission objects use the same installed endpoint and reviewed machine principal,
through `GET /api/v1/fleet/configuration/object`, scoped to current intent and
receiver identity. The route serves only a digest in that manifest, with a pinned
verified handle that closes on completion or disconnect. A superseded intent
must refresh configuration before fetching more objects. Existing trusted-LAN
auth posture is unchanged; the resource is excluded from agent-tool promotion.

The native client closes the configuration response before fetching objects.
Each object has a separate 120-second transfer budget, the existing HTTP idle
timeout, declared-length bound and expected SHA-256. Redirects, encoded bodies,
wrong size and wrong bytes cannot become data. Private staging is removed on
normal failure/cancellation; completed local objects are verified and reused.
The first pairing is created only after required network objects are complete.
A subsequent local storage failure can retain a bound-but-unselected cache for
explicit retry, as in the existing fleet-only path. Process death can leave its
private staging debris, consistent with the object's existing no-GC contract.

Bulk verification and publication run on a worker; status reads remain separate.
Cancellation fences stage/select and drains outstanding file operations before
closing borrowed streams. Conditional responses verify the selected manifest's
objects and recheck its revision after hashing. These operations do not record
consumer application or activate missions.

Reopening uses the cache's existing pairing, rather than a second pairing file.
SQLite can recover its own interrupted transaction before the binding is read;
this does not authorize creating a missing ledger over received artifacts or
repairing corrupt data. A bound cache without a selected revision remains
awaiting assignment. Network errors retain prior selected data, and storage
failures propagate distinctly. Neither selection nor offline reuse fabricates
consumer readback.

The explicit installed entry connects this client to native coordinator startup.
Normal Save/enrollment publication is connected; bootstrap/default service
activation and idle adoption remain release work.

## Unassigned presence

The existing `HeartbeatSender` also accepts an installed identity without a
`DroneConfig`. This startup input reports the existing zero position sentinel
and no configured address; only a measured NetBird address may populate the
top-level IP. Its interface report uses the same validated identity snapshot.
It does not load fleet files, consult stale swarm runtime state or imply FC
readiness. Replacing the installed identity or mode invalidates that owner.

Coordinator import no longer constructs a checkout-backed aircraft record.
Legacy startup still constructs its normal record in `main`; the identity-only
presence path is available for the managed lifecycle integration, not yet enabled
by bootstrap. Runtime adoption remains the next task.

## Managed native readers

When explicitly constructed from `SelectedNativeContext`, the aircraft facade,
communicator and companion API retain that same snapshot. Peer roster reads
return detached data. Peer observations use the supported native state API
and stream, with independent telemetry state and no copied command/setup owner.
The old optional MDS binary UDP telemetry path has been retired.
A peer observation cannot become the local API or communicator receiver.

Saved formation reads use the selected context rather than a legacy online
URL or checkout file. An absent formation row is a valid empty saved assignment;
live Smart Swarm ownership remains independent and retains its existing expiry.
The API keeps the existing swarm envelope and returns the selected origin.
An absent origin stays absent, without borrowing a station/network fallback.

Position-deviation checks cannot use checkout show files with managed inputs.
Until verified managed show positions are supplied, they report unavailable
through the existing response contract. Selecting a newer plan in storage does
not alter a bound communicator, API or peer observation. The lifecycle owner
must explicitly construct/admit replacement consumers at the agreed boundary.

The managed entry uses these readers at startup and supplies pinned inputs to
its supervised children. Legacy construction without a selected context retains
its existing readers.

### Approved peer addresses

The station can publish an optional preferred/backup pair in a receiver's
closed configuration ledger. A portable backup address hint requires separate
approval. The published policy binds the enrolled peer's UUID, hardware ID,
runtime mode and approval revision. A follower reads policies from its
selected native context. A station save can change station routing before a
companion has selected or started the new configuration. Check desired,
selected and running readbacks before relying on changed peer routes.

Direct approval requires a response at the backup address. On an authenticated
station, an unreachable backup may be approved for native peer reads when the
same enrolled board's dedicated credential sent a fresh interface report and
the preferred address verifies that board. When a running boot is reported,
the preferred service's managed boot must match it. The station continues using
its preferred address for a peer-only approval.

Leader reads use the approved addresses and the existing motion admission,
source clocks and priority. A path change preserves the logical leader and the
normal freshness, Hold, newer-command and pilot-override rules. If the companion
is enrolled against a new identity, review its addresses again. [Manage backup
addresses](../guides/fleet-ops.md#aircraft-connections)

The selected policy is local to the admitted consumer. It does not consult the
cloud on every motion sample or expire because a station poll fails. That lets
an existing follower use its reviewed LAN address during a station outage;
the last formation remains in effect while configuration reconciliation retries.
It does not relay new station commands or make a cloud-orchestrated recovery
operation work without that station. Approve address changes before mission
admission and check the receiver's running revision. Station-side revocation
cannot instantly update an offline or immutable already-admitted consumer.

UUID/HW/mode/process checks prevent ordinary address reuse and cross-aircraft
mix-ups; they are not cryptographic authentication of arbitrary LAN traffic.
Direct HTTP/WebSocket access retains the existing trusted-network deployment
posture. Keep the existing VPN or deployment TLS/authentication controls where
the underlying network is not trusted.

## Supervised mission inputs

For explicitly managed action and Smart Swarm children, `DroneSetup` passes the
receiver's pinned canonical projection through a private anonymous file and the
existing `pass_fds` mechanism. This data channel does not carry node credentials,
cache ownership or flight-command capability. Existing action result, takeoff,
swarm context, reentry and control-release channels remain separate.

The child takes and closes the descriptor once, validates its bounded canonical
data and installed UUID/HW/mode, then uses that immutable snapshot. Managed local
identity stays pinned even if installed identity changes after acceptance.
Malformed present input is an error, never a request to read checkout files.
With no inherited input, legacy/manual behavior remains unchanged. This internal
descriptor variable is not an operator setting.

Reviewed action, Smart Swarm, Standard/Custom/Hover, Swarm Trajectory and
QuickScout child inputs now use the same private projection transport, with
separate role/command data descriptors where needed. Custom CSV and
position-override entry paths use those bindings. Legacy and managed SITL
construction remain compatible. The local candidate's native mission checks
have bounded scope and use identified software, selected inputs and aircraft.

## Managed startup lifecycle

`CompanionRuntime` composes the existing pull and heartbeat owners on the
caller's asyncio lifecycle. Entering starts identity-only presence without
constructing fleet readers. `refresh()` performs one bounded fetch;
`poll(stop, interval=…)` reuses it on the caller's existing loop and cadence.
Only one polling task is allowed. All close callers join one owned cleanup task,
which cancels/awaits polling, joins the actual heartbeat worker off the asyncio
loop, and waits for any independent refresh before releasing the pull/cache
owner. Cancellation of any caller drains the entire cleanup, including repeated
cancellation; a second close cannot skip a stranded pull owner.
A slow observation or HTTP request cannot leave an old sender running after
managed storage ownership transfers. The sender's bounded legacy stop reports
whether it stopped; managed cleanup requests a completed join. No new daemon
or operator setting is introduced.

`configuration()` returns no record while unassigned. Once selected data is
available, it constructs one `DroneConfig` without publishing an operational
configuration. The coordinator calls `native_started()` only after its native
readers and API have started; that method publishes the exact object once.
Subsequent requests return that object, even if newer data is received. A
different or unconstructed object is rejected, and status keeps `constructed`
and `native_started` distinct. Before native teardown, `native_stopped()` withdraws
that exact binding and returns to identity-only presence. A configured heartbeat
observation acquired before withdrawal is discarded before POST.
Status separates `selected` from `constructed` input and reports
`pending_activation` when they differ. Constructed input does not imply active
sockets, FC readiness or successful mission execution. No consumer receipt is
created merely by this construction.

The explicit coordinator integration `main(runtime=…)` uses that record and
existing heartbeat, avoiding checkout prerequisites and a second sender. An
unassigned call starts no operational readers. An injected stop event requests
ordered teardown through the coordinator's single resource owner. Mission setup
and its scheduler loop are attached before command listeners start. Listener bind
and critical worker failures reach the owner; readiness is not retained after a
dead API, telemetry, scheduler or formation-observation worker. The API drains
its requests/lifespan while the mission loop remains available, then both owned
loops stop. Each uses an explicit standard asyncio loop even if the SDK changed
the process-wide event-loop policy. Local MAVLink closes its final socket after
the monitor exits; communication, detector and connectivity cleanup joins actual
work instead of claiming completion at a timeout. Communication startup owns
default peer subscriptions and drains them on stop, including partial startup.
API teardown attempts every closer even if an earlier closer fails, and reports
a failed lifespan to its owner after joining. A pending stop is checked before
construction and between startup phases. Borrowed presence remains owned by
`CompanionRuntime`.

The managed lifecycle covers idle adoption and reports the native input it is
serving. Active or uncertain child custody can require stopped maintenance.
Verified retirement relies on the installation's process boundary and durable
generation. Replacing the installed identity invalidates the managed owner.

### Explicit installed process entry

`tools/run_companion.py` is the fixed installed entry under local qualification.
It uses the service account's `ProjectPaths`, installed identity and a new process
boot ID. Missing, damaged, wrong-mode or redirected input does not select a
checkout configuration. Orphan SQLite journal/WAL/SHM files are retained for
recovery rather than treated as a fresh pairing.

One runtime starts identity-only presence and supervises the existing pull
poller. `wait_configuration()` checks the verified local cache first and then
waits on that poller's updates; it adds no second fetch loop. Native startup can
finish while a station fetch is delayed. A received newer selection stays
pending against the constructed native inputs; this entry does not silently
replace a running mission configuration. Native or poll failure reaches the
outer owner. SIGINT/SIGTERM and cancellation drain native work, then presence
and storage. Repeated cancellation during cache opening cannot abandon a newly
acquired owner, and a stop during that opening starts no late sender.

The chosen process entry initializes logging once. Managed logging defaults to
the external mode's `logs` directory after validating that it cannot redirect;
existing `MDS_LOG_DIR` and `DRONE_LOG_FILE` precedence is preserved. Ordinary
legacy source invocation still initializes its own logging.

Bootstrap and the normal service renderer select the managed entry for a
prepared store. The SITL wrapper uses it for host-prepared slots. Those paths
use external command/log bindings, exact prior-process custody and the installed
reader receipts. Legacy installations keep their entry until stopped conversion.
Physical Pi commissioning remains a separate hardware check.

## Mission asset manifest and cache

An optional versioned `mission_assets` manifest binds the four CSV input roles
to object SHA-256, byte length, source revision/generation and typed selector.
Standard Show selects by fleet position ID; Swarm Trajectory selects by hardware
ID. Custom Show and Hover are shared inputs without an aircraft selector. Source
revision strings retain existing content hashes and trajectory session IDs.
There are no caller-controlled filenames or paths in the manifest.

Legacy projections omit this field and retain their exact prior bytes/digest.
A present empty manifest explicitly contains no mission assets. Explicit null
is rejected. For a populated manifest, the content digest includes the manifest
alongside the existing fleet schema/data; changing a package reference changes
the input identity even if the fleet is unchanged. No node database migration or
second object store is introduced.

The cache verifies all required object hashes and lengths before staging,
including an exact stage retry, and before selection or installed-cache reopen.
Reopen verifies outside the SQLite transaction before claiming a new boot;
the context is checked again when that claim commits. Failed verification does
not retire the previous owner. Declared size is checked on the actual object
handle before hashing, and reads stay bounded if a corrupt file grows.
Routine status reads validate the small manifest without hashing large CSVs.
`verify_selected_assets()` is an explicit blocking lifecycle check; callers
must keep bulk verification outside active event loops/control work. A native
context exposes detached descriptors. Its `open_mission_asset()` verifies the
actual object when a consumer opens it; a descriptor alone proves no available
or applied bytes.

Async startup uses `await CompanionConfigurationPull.create(…)`; it performs
reopen verification on a worker and closes a returned owner if the awaiting
task was canceled. Direct synchronous construction remains available for
non-async tools. Cancellation cannot leave an abandoned ownership lock.

Installed Standard/Custom snapshots, source-generation binding and authenticated
object transfer now use this manifest. Format 2 adds finite launch-position
metadata from the verified installed Standard Show package. Format 1 remains
readable without this field; adding the format-2 metadata advances the station
source pin. The native fleet facade exposes only launch slots in its pinned
fleet, while the metadata can describe additional installed package slots.

### Standard and Custom Show readers

Supervised show children receive their admitted context and a readonly mission
object descriptor through the established private `pass_fds` transport. Both
parts are required; a partial handoff cannot use legacy checkout files. The
supervisor opens a metadata-checked handle without hashing on its control loop.
The child verifies role, installed UUID/HW/mode, size, SHA-256 and file change
metadata before parsing. Existing publication validators check the whole CSV,
then the existing runtime parser produces detached waypoints. Identity is checked
again before runtime entry, and the CSV handle closes before execution.

Standard Show uses its selected position ID, pinned launch map and project
origin. Auto Origin requires that geometry before SDK startup; a format-1 input
without it cannot request that mode. Custom Show retains its existing global/
local zeroing rules. A command-attached show origin must agree with the selected
project; managed commands never stage a mutable legacy origin file.

A separately invoked show process with no inherited transport reads one selected
snapshot through readonly SQLite and the same schema/object validators. It never
claims cache ownership or changes boot, stage or selection. Missing/corrupt,
unpaired, wrong-mode or hot-journal data fail explicitly; the writable cache
owner performs SQLite recovery. A genuinely unmanaged installation keeps its
legacy behavior. This standalone reader is for separate processes, not a second
reader connection inside the live cache-owner process.

Managed startup and normal receiver publication use these readers. Qualify the
installed package and each required flight mode for the actual aircraft before
field use.

## Generated Swarm Trajectory inputs

Managed station generation uses one external workspace under the mode root:
`swarm_trajectory/`, including raw sources, mission formation, generated paths,
plots and session metadata. Explicit offline fixture roots and legacy SITL
shared mounts keep their established paths. Fresh initialization prepares an
empty workspace; stopped migration inventories/copies an existing private tree
without replacing its originals. Authored routes keep their project ZIP owner.

Schema 14 adds a current/previous station selection and immutable session/hash
history. Both Process entry points use the same writer lease from formation
capture through publication. Generated CSVs share the existing runtime parser's
finite/global/time checks and effective sample bounds, including bounded 10 Hz
padding and the child's ten-sample minimum. Verify the complete output digest
against its session before importing new objects. Imports bind each expected
hash, reuse verified objects and occur outside SQLite. The final short catalog
CAS binds session, full hardware-ID inventory, object identities and monotonic
source generation. The private backup includes workspace, catalog and objects.

A durable publication basis distinguishes interruption before or after catalog
commit. Reopen under the writer lease recovers the prior files or verifies the
newly committed session before discarding recovery material. Pending publication
blocks dispatch and assignment snapshots. Managed workspace mutation retires
its installed trajectory role before changing files; interruption cannot leave
the invalidated package publishable. Old immutable objects remain available to
already-pinned consumers. A failed edit can require Process again to install the
workspace; it does not restore authority merely because old bytes remain.
Clear operates only on the current mode, never the other mode's data.

The receiver snapshot includes this role only for a matching hardware ID; show
position slots do not choose trajectory files. Source revision is the existing
32-character processing session, source generation is the station revision.
GCS dispatch must match the installed session and hashes. Both native prepare
and commit verify the selected external object on a worker; scheduler and child
retain session as well as digest. Managed parsing closes its verified stream
and rechecks installed identity before SDK entry. Existing native PX4/global
execution and pilot/command ownership remain unchanged.

Use the existing stopped recovery procedure to migrate the workspace. Physical
launch geometry and the installed trajectory session remain part of field
qualification. [Stopped workspace migration](../guides/station-recovery.md#recover-generated-trajectory-workspaces)

## QuickScout command inputs

QuickScout waypoints remain owned by the existing reversible command installer.
The installer records the exact staged UTF-8 bytes' full SHA-256 and length in
the same native state transaction as the file, mission and command IDs. The
shorter semantic hash in the filename is only a collision-resistant basename;
it is not the input's verified digest. Failed installation restores both the
previous bytes and fields. Another command family clears the QuickScout pin.

Managed launch appends a readonly file descriptor beside the existing private
fleet context, using the established exec/session and cancellation owner. The
supervisor checks metadata without hashing on the control loop. The child binds
node UUID/HW/mode, command ID, mission ID and return behavior; hashes bounded
actual bytes, parses the waypoint array and checks required coordinates and
existing numeric conversions/defaults before SDK entry. Every owned descriptor
closes on acceptance or failure. Closed standard descriptors are promoted above
FD 2, as with the private projection transport. A partial handoff cannot fall
back to a pathname. An inherited fleet selection alone does not authenticate
an unrelated standalone command file. Unpaired explicit standalone use retains
its existing workflow.

Progress uses the installed GCS endpoint, including HTTPS, port and proxy prefix;
local telemetry stays on the loopback navigation API. Managed explicit endpoints
must match the installed destination. Identifiers remain data in URL components
and CLI arguments. Machine headers retain their installed owner, redirects are
disabled, and only 2xx responses count as accepted progress. A progress response
never establishes execution, pilot release or permission to replay a command.
The local candidate exercises this command input path separately from field
qualification.

## Receiver publication and recovery

### Implemented receiver delivery boundary

The existing catalog now pins an exact saved fleet-plan revision with a monotonic
deployment generation. Its receiver intent binds the accepted candidate, UUID,
hardware ID, runtime mode, workspace, configured endpoint and observed machine
principal. Assignment and intent publication share one catalog transaction.
No new configuration editor or transport daemon is introduced.

| Endpoint | Contract |
| --- | --- |
| `GET /api/v1/system/projects/current/configuration/receiver/{hw_id}` | Admin reads the current receiver, saved revision and assignment basis. |
| `PUT` to that same endpoint | Admin submits the returned `target`, `project_id`, `resource_revision`, `expected_generation`. An exact retained retry returns the original intent; a stale basis cannot create another receiver's grant. |
| `GET /api/v1/fleet/configuration?hw_id=…&node_uuid=…&runtime_mode=…` | Machine fetches its approved immutable projection. No assignment returns 404; changed enrollment/project returns a conflict. An ETag can avoid resending unchanged bytes, after authorization is checked again. |

Normal Save/enrollment publication prepares these assignments through the
existing station lifecycle worker. Ordinary operators do not call these endpoints
manually or confirm every save again.
The delivery response reports `operational_adoption: false`. The companion's
persistent owner reports selection, and a fresh identity-bound heartbeat reports
the configuration consumed by the running service.

When API authentication is enabled, the fetch requires the dedicated drone bearer
observed during that companion's authenticated announcement. Store only its
non-secret token record ID. A different valid token, a browser session or an
admin token without the receiver's drone scope does not authorize that fetch.
A credential known to another UUID, including a retired/replaced aircraft, is
not treated as dedicated. Existing observations cannot silently change to another
principal. Same-board credential rotation uses reviewed administrative recovery
and a credential issued for that board. With API auth
disabled, retain the existing trusted-LAN machine route posture; dashboard login
alone does not require credentials on the companion.

Delivery requires the managed station backend. Receiver resolution holds the
registry and its active station SQLite snapshot through the local catalog
operation, releasing all locks before network work. The legacy file backend
cannot claim this transaction boundary and returns unavailable for these new
routes. Existing legacy/SITL operations are unaffected.

Renewing a receiver creates a new generation without changing old targets. Other
receivers retain their reviewed grants only through consecutive assignments for
the identical plan. Changing a plan and later restoring old bytes never revives
a historical lower-generation grant. Interrupted publication rolls back catalog
references; an unreferenced complete content object may remain for existing
retention/backup handling. No automatic GC or command replay is added.

### Candidate acceptance and physical commissioning

- The local candidate has exercised provisioned startup, unassigned enrollment,
  managed SITL creation and replacement, offline cached startup, receipt recovery,
  command custody, installed mission inputs and running status readback. Keep
  each receipt with the software and input versions it exercised.
- Use **Recover configuration** in Enrollment for a reviewed rebind or same-board
  credential rotation. Confirm the companion's running revision after recovery.
  [Recover a managed configuration](../guides/mds-init-setup.md#recover-a-managed-configuration)
- Review existing explicit MAVLink system ID pins before commissioning. The
  typed `mav_sys_id` stays separate from hardware ID and show position. Preserve
  an intentional pin and verify the actual FC system ID, UART and QGC connection
  on the board. [Fleet configuration](../guides/config-json-format.md)
- Qualify the final matched source, dashboard and image on the required clean
  installations. Verify real aircraft, field connectivity and installed customer
  mission inputs during physical commissioning.


## Installed command storage (local candidate)

The fixed managed entry requires prepared command storage before presence or
command admission. Its default is `<root>/<mode>/node/commands`: the existing
runtime-assignment resolver, durable `node-command-<hw_id>.sqlite3` and trajectory
progress all share that directory. Children inherit the absolute assignment path
through the existing `MDS_SWARM_RUNTIME_ASSIGNMENT_PATH`; code updates do not own
these files. Managed units and prepared SITL slots use this binding. The legacy
source entry retains its existing default until conversion.

Preparation belongs to stopped installation/recovery. Run as the service user
with the normal installed identity, mode and data-root environment:

Verify that `<root>/<mode>` is writable by that account before conversion.
An older SDK installation may own the shared data parent as root. In that case,
the administrator creates only the missing mode directory with the service
user/group and mode `0700`. Preserve existing contents and permissions; do not
recursively change the shared parent or its installed SDK environments.

```bash
# New installation with no previous command state:
venv/bin/python tools/mds_companion_data.py --fresh --stopped

# Existing installation: old service, child writers and restart must be stopped.
venv/bin/python tools/mds_companion_data.py \
  --source-assignment /absolute/old/software/logs/runtime/smart_swarm_assignment.json \
  --stopped
```

`--stopped` is a maintenance assertion, not a way to stop the service or prove
that old controllers are gone. The legacy writer does not share the managed
owner lock. The installer must establish that window before invoking conversion;
fresh bootstrap prepares its new store before enabling the managed unit. An
existing history requires the reviewed stopped conversion above. Subsequent
managed restarts use the installed service maintenance owner and verify native
process retirement before restarting.

The converter keeps the source, stages privately on the destination filesystem,
recovers only its disposable SQLite copy, verifies every command row through the
[SQLite backup API](https://www.sqlite.org/backup.html), then publishes the whole
directory exclusively. Existing matching preparation is retryable; divergent or
missing histories require recovery and are never merged by timestamp. Imported
claims remain consumed while later outcomes may advance. The checked ledger's
file identity follows one history owner into the native API; deletion/replacement
cannot silently create a fresh ledger for a previously accepted command.

A [WAL](https://www.sqlite.org/fileformat2.html#wal_format) is part of database
recovery state. Nonempty malformed, truncated or incompletely verified WALs are
refused with the original retained. Ambiguous physical WAL tails require storage
recovery rather than accepting a potentially incomplete command history.

Existing explicit assignment overrides stay in place with their sibling history
and parent permissions. Preparation records their absolute binding and original
relative spelling, so the same relative setting remains stable after a working
folder change. A missing override or a different installation/mode cannot silently
claim that ledger. Fresh installs use the default; a new arbitrary explicit
filename is not created by this converter. To preserve an existing custom binding,
pass its effective assignment path as `--source-assignment` and retain the same
override. To migrate its history into the default, clear the override during
stopped preparation and supply that old path explicitly. Rebinding an already
prepared installation remains a reviewed recovery operation.

Old assignment and trajectory JSON are retained as `previous-*` observations.
Their PIDs, monotonic clocks and active flags never become live authority in a
new default store. The installed lifecycle verifies process retirement and
preserves uncertain command outcomes independently of the copied history.


### Installed native-run ownership

Stopped preparation also initializes one `native_run` row in that same ledger.
Ordinary startup never creates a clean row. With the exclusive configuration-pull
lock retained, the entry claims its process generation before any native listener
or controller can start. An unretired previous run, a missing provisioned row or an
unsupported schema leaves the successor in identity-only presence and polling.
Its existing heartbeat network metadata reports `native_lifecycle` and the
recovery reason; received configuration can advance without opening command
admission or disturbing the old controller.

The claim checks the stop request again after acquiring SQLite's writer lock;
that check is its admission decision. A stop already delivered while the worker
waits preserves the prior record. A claim that wins first keeps the conservative
shutdown rules below. Presence switches its configuration and lifecycle together,
and drops a slow observation if either snapshot has since changed.

A completed idle teardown that never attempted a controller spawn may retire
only its exact generation. Partial startup, cancellation during a claim and
unverified descendant cleanup leave it active. A completed child can retain
unresolved descendant custody. Use the installed retirement procedure below
for the service or container. Keep the custody record and command history
through any recovery.

### Recovery after a host reboot (local candidate)

The installed entry can retire a recorded process generation after a verified
new kernel boot of the same host and installation. This releases OS process
custody only: command receipts, unknown execution outcomes and vehicle handoff
state remain unchanged. A replay of a consumed command is still a replay.

The manager boundary records a source-tagged hash of a live firmware identity.
Raspberry Pi uses its firmware device tree; qualified virtual machines use an
independently assigned SMBIOS product UUID. The converted systemd service can
receive a root-readable UUID through the standard read-only `LoadCredential`
facility. Managed Docker binds the selected kernel attribute read-only; each
native invocation reads that live file, never a cached value from slot data.
Raw hardware identifiers are not written into the custody record or logs.

A changed host, same-boot restart, different container, unavailable firmware
identity or older active record without a fingerprint keeps recovery-only
presence. The comparison also requires the same stable manager, installation
and exact container identity where applicable. Retirement compares the original
generation and containment atomically before a stop-aware new claim. No new
operator switch, reset control or data-schema migration is required. Existing
same-boot stopped maintenance remains available. Real Pi firmware identity and
physical device behavior require field qualification.

Temporary API SDK startup owns its child until successful handoff. Startup
failure, timeout and request teardown use the same off-loop terminate/wait/kill
routine, retaining the worker through repeated cancellation. Reaping that direct
child does not clear the run's spawn-attempt record or attest to all descendants.

### Stopped systemd retirement (local candidate)

The installed entry records verified containment for a direct non-root system
service in `system.slice`. It matches the real manager unit, main PID and
invocation to observed cgroup2 membership before any native admission. It binds
the host, boot, cgroup namespace and hierarchy/directory identities. Terminal
scopes, user services or containers may inherit an invocation environment variable; that alone
grants no systemd authority. They retain unmanaged process provenance instead.

After the host maintenance owner stops the unit with restart inhibited, run the
existing data CLI **outside that service**, as its data-owning account with the
normal installed environment and the expected generation captured for this stop:

```bash
venv/bin/python tools/mds_companion_data.py \
  --retire-native-run EXPECTED-GENERATION --systemd-unit coordinator.service --stopped
```

This command does not stop or start a service. Under the existing installation
flock it verifies the prepared binding and exact generation, checks the local
manager before and after the OS observation, and requires the recorded cgroup
empty or removed on the same manager-owned hierarchy. A terminal stop timeout
still requires actual process-boundary proof. Service mount namespaces, including
`PrivateTmp`, can change mount IDs; identity checks use the verified hierarchy
and subgroup rather than treating those diagnostic IDs as cross-namespace keys.

The final SQLite transaction compares that exact generation and containment.
A matching lost-response retry succeeds; a newer run, missing record, replaced
database, busy installation or unavailable proof fails without clearing it.
Command receipts and unknown outcomes remain consumed. Successful process
retirement does not establish a vehicle handoff or authorize swarm re-entry.
Old records without verified containment require supported recovery, never a
guess from a missing PID. The normal installed maintenance helper uses this
verification before restarting the converted service.

### Stopped simulator retirement (local candidate)

A managed companion stages ULog downloads under its mode-local
`node/ulog-downloads` directory in the same external instance data root. The
default never writes into software, including a read-only container checkout.
An explicitly configured custom `MDS_ULOG_DOWNLOAD_STAGE_DIR` still takes
precedence; the unmanaged legacy entry retains its original default.

A managed simulator slot keeps its UUID manifest and external data directory
across container replacement. Before starting the container, the host publishes
its Docker engine and full container ID through a separate read-only launch
mount. The native claim records that binding and its private PID namespace.
It never obtains Docker-daemon access.

After the host lifecycle owner stops and inspects that exact container, a
same-storage-UID maintenance worker can use the existing data CLI:

```bash
venv/bin/python tools/mds_companion_data.py \
  --retire-native-run EXPECTED-GENERATION \
  --container-evidence /run/mds-proof/stopped.json --stopped
```

The host retains its slot lock through worker completion. The proof is a
read-only host mount outside writable slot data, bound to the engine, full
container ID, UUID, data mount and expected generation. Only a terminal exited
private namespace can retire the recorded run under the existing installation
lock and SQLite comparison. A missing container, changed generation or invalid
mount cannot clear custody. Command receipts remain consumed. SITL Control
calls this stopped maintenance path for managed slots.

SITL Control single, batch and prune actions share this host lifecycle for
explicitly prepared slots. Internal `io.mds.sitl.*` labels identify the format,
hardware slot and intended restart policy; a UUID file alone does not classify
an existing container. The host checks its own per-creation launch file, disables
automatic restart, stops/waits/reloads the exact ID, and performs maintenance in
a bounded network-disabled worker using that container's pinned image and data
UID. Restart starts it only after verification; removal is then non-forced and
retains its slot data. Failed verification leaves the stopped container available
for recovery. Existing operation reports expose each real stage. Unlabeled
legacy containers retain their existing lifecycle until stopped conversion.

The managed creation owner publishes a host-private setup receipt atomically
with a genuinely new slot. Only its pending initialization can run stopped
`--fresh` preparation. Established slots require their verified clean history;
an absent ledger, unmarked older slot or legacy container requires recovery or
stopped conversion. Replacing a simulator requires its reviewed full ID and
keeps the same host lock over retirement, removal and creation.

Creation records its attempt before submitting it to Docker, publishes the
exact-ID launch file before start and checks the result afterward. A lost
response is reconciled against that recorded container and mount binding;
its normalized create inputs must have the same digest, including command,
network, environment and replacement scope. A changed retry cannot silently
finish the old request.
An ambiguous outcome never triggers another create or start. The receipt and
resources remain inspectable. This owner uses standard Docker SDK arguments;
the canonical shell and SITL Control create path call this owner through
`tools/create_sitl_instance.py`. The local image walkthrough exercised managed
creation, enrollment and native verification. Repeat the affected checks on the
final matching image.

A confirmed Engine invalid-create rejection with no observed container releases
only that rejected intent for an explicit corrected retry. Uncertain transport
outcomes retain their existing receipt. Verified removal records the exact
retired ID before calling Docker, so a lost removal response can be reconciled
without resetting identity or command history. A never-started container also
requires zero Docker start history and a clean verified ledger. A changed or
unretired predecessor cannot authorize recreation.

Each new receipt records its approved read-only source/destination pairs.
Maintenance verifies the predecessor against that original approval, then
validates successor mounts independently. Its worker omits simulator-only Git
and API secret mounts, so a removed credential file does not prevent cleanup.
Existing older receipts continue to require explicit caller mount approval.

SITL Control and shell failure diagnostics share a bounded archive reader for
the actual managed startup log, including after exit when execution is no
longer possible. Legacy checkout component logs remain a fallback. The reader
returns a bounded text tail, rejects links and unexpected archive members, and
never extracts archive paths.

The same stopped maintenance CLI exposes `--native-run-status --stopped` to
read the verified generation under the existing installation lock. It does not
prepare or clear history. Host lifecycle automation uses that storage-UID read
before binding its stop proof to a generation.

The SITL wrapper selects `tools/run_companion.py` only for a host-prepared
container with a launch binding; legacy containers keep `coordinator.py`.
Console and logged modes both supervise the selected entry, PX4 and the router.
If one exits, the wrapper stops its other children and retains the exit status;
readiness checks look for the same selected entry. A process check is not proof
that native configuration or vehicle readiness has been accepted.

Normal managed creation derives its initial PX4 home from the external station's
saved origin and H→position assignment plus the verified installed standard-show
offsets. Unassigned slots or an explicitly empty show use recorded starter
spacing. Corrupt installed data is an error before replacement stops the old
container. The creation receipt retains the reviewed pose across an interrupted
attempt and publishes a read-only `spawn.json` bound to the exact container and
node identity before first start. Managed runtime reads only this snapshot;
same-container restart keeps its original physical placement. New creation or
replacement reviews the current station. This derived initial pose is separate
from the companion's selected mission configuration and requires a matching
image containing the managed spawn reader.

A managed SITL entry uses the canonical node announcement helper before the
first network configuration pull. The existing installed poll owner retries an
unavailable station with bounded backoff and stops announcing after success.
It retains the helper worker through cancellation and shutdown. Cached native
startup remains independent of this network attempt. Announcing a persistent
UUID creates an enrollment candidate; it does not accept a receiver, alter its
identity or grant native command admission. Physical and unmanaged entries keep
their existing bootstrap enrollment workflow. Authenticated receivers still need
distinct machine principals; a shared SITL token is not their replacement.

Service rendering uses the same durable command-store binding to distinguish a
converted installation from a legacy checkout. A legacy manifest alone keeps
the legacy coordinator entry. A valid converted binding renders
`tools/run_companion.py`; an eligible DMI host receives its firmware UUID via
systemd `LoadCredential`, while Raspberry Pi reads its firmware property
directly. A missing, changed or mode-mismatched binding is an explicit recovery
error and cannot silently fall back to the legacy entry. The stopped maintenance
helper verifies exact native custody before starting a converted unit. Setup and
installed maintenance use the shared renderer. A failed proof leaves the service
stopped for review.

When a new verified selection arrives, the installed runtime exposes desired,
constructed and running state separately. The coordinator may request a handover
only at its real admission boundary: IDLE, no mission, no controller spawn and
no native API helper spawn. The old native configuration drains, the exact
generation is retired, and the next generation is claimed through the same
custody ledger. A running command or uncertain descendant keeps the old
configuration and reports pending activation; Save never kills a controller to
manufacture an idle state. This is a local no-child handover path, not a
vehicle command or flight-safety gate.

### Local execution settlement

The installed API and scheduler share the checked command-history owner. A
scheduler terminal observation is captured before result reporting. SQLite writes
run off the scheduler loop in one owned worker; contention does not hold the
command-state lock or relaunch a consumed request. Failed observations remain
pending, use the existing report-retry cadence, and do not starve other IDs.
The original HTTP receipt and fingerprint remain intact when a late acknowledgment
arrives. Both warm and restarted API replay use the retained terminal phase;
`superseded_cleanup_unconfirmed` remains a failed, explicitly uncertain cleanup.

Retired monitor/report tasks remain accounted for after the process record is
removed. Shutdown drains them while the scheduler loop is alive, retains a
cancelled callback retry batch, and surfaces unresolved writes or controllers.
A reporting exception cannot turn completed local execution into failed execution.
This bookkeeping is not cross-boot controller isolation or permission to adopt a
new configuration. A live helper, unresolved cleanup or unfinished journal still
requires the separate custody/recovery boundary before default activation.
