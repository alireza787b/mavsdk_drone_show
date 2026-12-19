# MDS 6 implementation history

Detailed development notes preserved from the pre-release changelog. For the
operator release summary and migration links, see [MDS 6](../../CHANGELOG.md#60---2026-12-19).

- Add reviewed Swarm Return for level 2–4 aircraft clusters: record original
  launch spots, release following through verified Hold, translate the formation
  through guarded position legs and hand off to native PX4 Land at each own pad.
  On failure, request native RTL only for aircraft still under confirmed operation
  control; preserve pilot overrides, uncertain delivery and restart interruption.
  Rename the existing staggered action Sequential RTL without changing its API.
  Store advanced return speed, clearance and pad radius in the project preset.
  Keep a fresh locally observed launch through an early incomplete PX4 flight
  information reply; continue bounded-rate proof requests while retaining strict
  arming, source and restart-continuity checks.
  Check bounded clockwise/counterclockwise own-pad approaches when a rotated
  formation's direct path crosses a waiting aircraft. Keep the same clearance.
- Allocate simulator addresses within their selected Docker network; unrelated
  networks no longer reserve matching last-octet numbers. Preserve duplicate IDs
  and same-network address conflicts. Use real PR head refs for dashboard docs
  links and exercise the new return/launch contracts in CI.

- Pin Smart Wi-Fi Manager v2.3.0 for managed connectivity, including reviewed
  configuration binding, NetworkManager connection rollback and the corrected
  dashboard-only/source-build installation paths. Keep installed profiles and
  explicit per-node version choices.

- Review older GCS environment exports through their current owners: portable
  station preferences in Project preset, installation settings on the station.
  Show fields belonging elsewhere without silently applying or discarding them.

- Use Precision Move's configured airborne threshold in the native runner,
  matching its advertised policy; retain the 0.3 m default.
- Keep GCS transport preferences in the portable project preset. Resolve the
  worker pools, telemetry and request deadlines together at startup, show
  inherited and running values separately, and detect every pending restart.
- Keep converted companions' reviewed Wi-Fi and MAVLink profiles during
  software sync. Managed fleet applies use the native profile API and show the
  saved result separately from connection status. Changed or unreachable
  aircraft need a fresh review.
- Include the raw ULog staged-job limit in portable aircraft settings and show
  the value the companion is using.

- Copy or import a shared Fleet Ops profile, review the changes, and save it
  to managed station storage. Apply the saved profile to selected aircraft
  through the native sidecar review. Preserve matching station Wi-Fi
  credentials and keep MAVLink input connections on their aircraft.

- Prepare fresh companion command storage as the configured service user.
  Keep the database on retry and report systemd reload, enable and start failures.
- Include configuration transfers in the companion's idle admission checks.
  Track the revision whose native consumers started and retain its receipt
  across a newer Save or reboot. When an enabled UDP listener's desired port
  is occupied at boot, use the verified previous configuration if its port can
  bind. Keep the desired revision and report the failed start in presence.

- Preserve the installed pull-owner flock across an explicit exec descriptor
  handoff, sealing it before runtime imports. Add scheduler-owned command/API
  quiescence with durable replay and request-owned log-stream leases. After a
  verified no-child idle claim, the installed companion transfers its lock and
  any enabled, prebound UDP listener through the fixed launcher. A failed
  attempt can reopen the verified working revision while retaining the Save.
  Serialize explicit service maintenance per unit and show its stages and errors.

- Render converted companion services using their actual external storage and
  environment file from any working directory. Defer automatic restarts of an
  active converted coordinator; explicit maintenance verifies stopped custody
  and the exact retirement receipt before starting. Withdraw the unqualified
  polling-based idle handover while admission/exec acceptance remains pending.

- Retain the managed companion cache owner until its heartbeat thread has
  actually stopped. Join off the asyncio loop, drain cancelled cleanup and
  serialize overlapping close calls; distinguish bounded legacy stopping from
  a completed stop.

- Prepare accepted offline receivers from committed station data at startup and
  after relevant saves. Coalesce notifications in one GCS worker, keep bulk work
  off the application loop, isolate receiver conflicts and drain storage before
  shutdown. Background trajectory generation signals after completion.

- Reconcile accepted companion configuration on authenticated reconnect using
  applied station transport, formation and origin with portable project metadata.
  Share the composer with admin review, fence stale conditional/object requests,
  and retain project/credential scope during address recovery.

- Bind receiver assignments to an optional effective station configuration digest
  while retaining saved project provenance. Verify immutable receiver data against
  that pin, preserve migrated legacy receipts and recheck mutable station inputs
  before committing a prepared assignment.

- Initialize fresh Standard and Custom Show station selections in external storage
  from the starter or restored project. Publish explicit empty choices where no
  design is supplied, preserve existing selections on reinstall, and leave an
  interrupted first installation unpublished for a clean retry.

- Store generated Swarm Trajectory workspaces and installed session inventories
  outside Git. Reuse staged publication with catalog-bound crash recovery,
  current-mode clearing and stopped private-workspace migration. Bind station
  dispatch, receiver snapshots, native admission and parsing to the same hardware,
  session and object hashes; bound runtime samples before padding allocation.

- Bind managed QuickScout input to the exact command-installed bytes and existing
  node identity through readonly exec transport. Validate waypoints before SDK
  entry, preserve command rollback/cancellation and legacy standalone behavior,
  and attribute progress through the installed station URL without redirects.

- Keep installed Hover data in a per-mode catalog selection and the existing
  external object store. Fresh initialization validates and seeds the release
  fixture; existing stations use reviewed import and rollback. Include reviewed
  Hover in receiver assignments and remove managed Custom/Hover dependence on
  legacy CSV filename parameters.

- Read selected Standard/Custom Show inputs from verified external objects before
  runtime entry. Preserve launch slots and origin from one admitted projection,
  validate the complete CSV, require paired supervised descriptors and fence
  identity changes. Standalone children use readonly installed selection without
  claiming the cache owner; unmanaged parsing remains compatible.

- Stream only mission objects authorized by the receiver's current assignment.
  Download bounded identity-encoded bytes into private staging, verify before
  native selection, preserve prior data on interruption, and keep bulk storage
  work off the asyncio loop. Conditional replies also verify selected objects
  and recheck selection identity; cancellation fences publication and drains I/O.

- Bind installed mission sources to immutable receiver-assignment generations,
  including show-only install and rollback. Preserve old fleet-only intents and
  unaffected peer grants; reject stale source review and historical-grant revival.

- Prepare installed Standard/Custom Show snapshots in the existing object store,
  independently of draft edits, preserving rollback generations and position-ID
  selection. Reuse verified objects, reject unexpected imports before publishing
  bytes, and retain a short transactional selection/object recheck.

- Add typed optional mission-asset manifests and complete-object checks to the
  existing companion cache, preserving legacy wire bytes and SQLite schema.
  Keep status metadata reads separate from bulk integrity verification.

- Compose managed companion presence and configuration pulling in one explicit
  startup lifecycle. Keep selected versus constructed inputs distinct, preserve
  pinned readers across reconnects, and reuse that record/sender in the local
  coordinator integration. Normal service cutover remains pending acceptance.

- Pass pinned managed fleet inputs to supervised action and Smart Swarm children
  through the existing private descriptor mechanism, preserving command channels
  and process sessions. Validate installed identity and avoid child cache/file
  fallback. Managed asset-dependent executors remain pending integration.

- Use one pinned configuration for managed companion roster, peer observations,
  saved formation and swarm/origin API reads. Keep live swarm ownership separate
  and prevent checkout show fallback when managed show positions are unavailable.
  Automatic coordinator activation and mission-child integration remain pending.

- Let the existing companion heartbeat report unassigned presence from installed
  identity without borrowing a shipped fleet position/address or stale flight
  state. Defer coordinator fleet construction until startup; managed lifecycle
  activation remains a separate local integration step.

- Add the bounded native companion configuration-pull component. Keep verified
  external data available offline, separate selection from running readback,
  and preserve SQLite crash recovery and process ownership. Native heartbeat
  honors the installed GCS API URL from its first request and preserves the
  selected machine authentication. Coordinator/startup adoption remains pending.

- Add reviewed companion configuration assignments and an identity-bound machine
  fetch through the existing catalog/delivery journal. Preserve exact receipts,
  separate receiver credentials and station snapshots. Native bootstrap and
  running-consumer adoption remain separate local modernization tasks.

- Add the local modernization companion fleet-plan cache and immutable reader
  context, scoped to node identity and runtime mode. Preserve v2 additional
  fields, atomic selection and separate current-process readback. Bootstrap,
  automatic delivery and remaining consumer integration are still pending.

- Reconcile native PX4 arming reports, advisory-only observations, bounded Smart
  Swarm startup and independent/group Takeoff across the release lines. An
  expired readiness observation returns an unavailable result rather than an
  HTTP error; decoded reports retain their FC-clock age. Native link resets
  clear the cached navigation origin. Rejected initial trajectory admission
  does not send cleanup commands without control ownership.
- Software review excludes locally managed MAVLink configuration drift and
  keeps unknown software separate from a differing revision. Capture shows
  draft geometry, command activity links to its logs, and reopened Managed
  Return receipts retain the original result without sending another request.


- Check GCS installer connectivity over HTTPS on hosts that filter ICMP. Document the first signed-in dashboard and restart.
- Give SITL Control a direct add-aircraft workflow, show container and live telemetry state separately, and default dashboard-managed startup to the prepared image. Explicit station or operator sync settings still apply.
- Transfer aircraft records as fleet JSON through Mission Config without replacing the project.

- Ground station profile import preserves identical installed values, so an older blank sign-in setting can no longer block a change to another preference.

- Show the running dashboard login, Secure cookies and CSRF policy alongside the saved settings.

- Keep the receiving station's account, token and signing-file paths unselected when reviewing an imported ground station profile. Show their comparison under a compact disclosure and allow explicit selection.

- Retire the reserved network access and proxy-trust controls from editable station settings. Retain installed values for compatibility and flag configured lists in either the saved file or running service.

- Show the running sign-in duration and its effective source in ground station Settings. Validate new durations against the existing whole-hour range of 1–720 and handle decimal installer values without octal or overflow errors.

- Ground station Settings accepts older profiles that include a retired publication option. Its presence in the installed file is available under Settings information.

- Remove the unused automatic Git publication helper. Legacy auto-push values are retained in existing files for rollback compatibility, reported as disabled, and no longer editable or restart-triggering.

- A fresh GCS fetches official software over public HTTPS. Re-running setup keeps the installed software source and branch. Updates preserve unpublished commits and report when the station cannot fast-forward.

- Mission Config briefly names the project opened after a confirmed backup restore or recovery.

- Project backup and show-copy reviews identify the ground-station scope and unverified aircraft copies.

- Fleet Ops reports the requested and running management dashboard versions. Interrupted Wi-Fi and MAVLink dashboard upgrades remain pending for retry.

- Document routine MDS mission control, confirmed cancellation before planned RC handover, and independent urgent pilot takeover; retain the unresolved native race and acceptance limits.

- Observed follower takeover immediately stops primed and active SDK senders. Durable node command identities prevent re-execution after restart; Managed Return retains its request through navigation and reports zero-RTL failures per aircraft. Native pilot retention against an already-transmitted mode request remains unverified for flight and requires PX4 integration review.

- Smart Swarm's default leader-loss Hold keeps waiting beyond the election window and rejoins the same leader after stable, advancing data. Pilot takeover and newer flight commands still cancel recovery. Operate distinguishes restored data from continued Hold.

- During a telemetry interruption, the Takeoff button can check the connection. A lost submission response triggers a bounded lookup of the original receipt. Cached future-dated heights remain historical until a distinct valid sample arrives.

- Fleet observations use common AMSL estimates and name the top leader; aircraft details show own-home REL, PX4 local altitude and one telemetry age, with stale sources marked last known. Missing height stays unavailable, and future clocks cannot establish freshness.
- Short telemetry gaps retain presentation for three seconds across Overview, Takeoff and Swarm. Raw evidence, native PX4 denials and command review keep their existing authority.
- Retained flight logs distinguish home changes, estimate resets, pressure and vertical requests, and show observed terminal state and recorded pilot intervention separately from command completion.

- Authenticated GCS installs and account maintenance write private records as the configured service account, including when an administrator runs setup with sudo.

- Optional management dashboards now use Smart Wi-Fi Manager v2.2.4 and MAVLink Anywhere v3.1.1 by default.

- Wi-Fi setup honors Observe on first start, keeps local networks in Observe, and uses the selected private configuration path across reinstalls.

- Fleet Ops Wi-Fi and MAVLink show aircraft status and fleet settings together. Open details for the reported mode, versions and hashes. Copying an aircraft’s settings creates a review draft.

- Fleet Ops profile dialogs open above the expanded sidebar at tablet and desktop widths.

- Fresh managed ground stations keep Fleet Ops sidecar baselines and saved policies in private station storage. Existing installations can preview and verify a stopped migration before switching paths.

- Fleet Ops sidecar details show the saved station policy and last companion report separately. The station recovery guide identifies the connectivity files to back up.

- PX4 Params saves authored parameter profiles in the current project. Operators can transfer a single profile as typed JSON or restore the collection with a project backup.

- Fleet Settings keeps the reviewed preset visible when refreshing the receiver’s saved and running values after a service restart or an interrupted save.

- Station maintenance can review and reclaim superseded Drone Show and Custom Show installations with the GCS stopped. It verifies the current and previous copies before freeing space.

- Drone Show can install a reviewed Skybrush package on the ground station and restore its previous copy. Operate, downloads, plots and station slot lookups read the selected generation after restart.

- Custom Show can install the reviewed project CSV and its previews on the ground station, show the selected copy in Operate, and restore the previous station copy.

- Fleet → Settings shows the running companion console level and online parameter-description preference alongside their saved values.

- Ground station and companion startup preserve existing session logs and continue logging when either installed retention limit is invalid. The settings editor rejects negative session storage budgets.

- Fresh managed stations keep QuickScout and Simurgh histories in external station storage. Existing installations retain their selected paths.

- Preserve installed GCS authentication settings during unattended station recovery unless an explicit installer option changes them.

- Fleet → Settings can save portable preferences for console logging and online parameter descriptions. Choose values from a dropdown or Enabled/Disabled controls, review selected changes, and transfer the preset as JSON or with a Mission Config backup. Setting controls and groups follow the registry. Existing installations also accept mixed-case console levels at logger startup.

- Settings uses the aircraft’s fleet name or hardware ID. Its information panel identifies the show slot separately. Searching an exact registered setting key or a supported `Params` name opens the matching row on the selected target, including advanced settings.

- Fleet node Settings now compares edits and partial imports against the selected companion’s saved values. The receiving companion verifies its hardware ID and settings revision before saving the checked changes. Older companions remain available for inspection.

- Logging settings now describe the total session storage budget in MiB. The unused historical log backup count is retained in existing files and excluded from editable profiles.

- Ground station settings now preview edits and partial profile imports side by side, save the selected rows, and detect intervening changes. The ULog inventory timeout shows both the saved setting and the value in use.

- Installed dashboards load their API address, service ports and public map settings from the station after restart. The installer carries existing browser settings forward and can reuse the same dashboard build across stations.

- Mission Config now identifies backups that exceed the browser limit and shows how to transfer them on the ground stations. The station CLI can export the current project, verify a ZIP against its destination, and restore the reviewed copy while keeping the preceding setup available.

- Custom Show saves its original CSV, path metrics and both preview images in the current project. Download the original from Design / Setup, or move it alongside the Skybrush show through Mission Config backup. The fresh SITL project includes a stock custom path.

- Standard Skybrush shows can be saved in a portable project with their original ZIP, slot mapping, processed trajectories and previews. Design / Setup opens the saved show after a project restore. The fresh SITL project includes the stock five-slot design. Browser project backup and restore now support 256 MiB.

- Drone Show and Custom Show display planned time, height, distance, speed and the applicable aircraft or path count together above the plot. Open a reading for its reference or closest pair, and open a preview at full resolution.

- Fresh GCS setup creates external SQLite stores for REAL and SITL, opens a five-aircraft simulation example and supports restoring a project ZIP during installation. Existing installations retain their selected backend.

- Fleet Enrollment now records SQLite station Enroll and Recover decisions with the fleet edit. After a lost reply, the operator can reload the tab and check the saved decision before retrying. The queue shows the aircraft, slot and contact status, with network details available on selection.

- Mission Config can set a project origin from a grounded aircraft at its assigned station-show launch position. Aircraft definitions offer serial port presets and custom devices. A confirmed hardware ID correction preserves the show slot and updates the current plan’s formation links.

- The optional SQLite station store now includes the mode-specific origin. Station setup, project preview and stopped rollback export use the same override. Existing SQLite installations can upgrade their store in place while the GCS is stopped.

- Enrollment measures last contact with the station clock, including when a returning companion has the wrong time.
- The optional companion configuration download preserves its previous cache if the request fails or the downloaded file cannot supply that aircraft's entry.

- Fleet Enrollment offers current LAN and VPN interface addresses from identified
  companions alongside saved and custom addresses. It saves one operator-selected
  control address and checks its current ownership. Older companions can still
  report a single address.

- Finished flight-log notices can be dismissed from the dashboard and reopened in Flight logs. Sign-in uses MDS aircraft artwork and supports saved credentials. Startup and page changes show a compact loading indicator, with a retry if the first connection fails.

- Fleet Ops previews software updates by aircraft identity, restores verification progress after navigation, and reports partial results. Node access, Wi-Fi and MAVLink tools are grouped under Maintenance.

- Smart Swarm records each follower's reason for requesting Hold, the age of its
  motion observations, and its transport and recovery history. The relationship
  diagram shows the latest link observation in the existing aircraft details.
  With zero motion confidence the follower keeps its last commanded heading.
- Followers verify current PX4 authority before requesting Hold or re-entering
  Offboard. An observed pilot Return or Land ends following. A silent mode
  stream ends the owned setpoint sender and records an unconfirmed handoff.
- A follower that accepts a new Hold, Return or Land during link recovery
  gives that command priority, even when PX4 already reports Hold.
- GCS runtime inspection runs outside the telemetry event loop. The SITL
  inventory skips unrelated containers.
- A saved flight log includes an offline UTC timeline of PX4 events and
  available companion evidence. The GCS applies the copy's existing owner,
  deletion and retention policy to both.
- Fleet network status uses accepted heartbeat receipts. The software notice
  clears for clean matching revisions on differently named branches.

- Smart Swarm shows an advisory when fresh, comparable aircraft heights differ
  from the formation's planned vertical spacing. Immediate Return remains a
  separate reviewed action.
- Managed Return uses the tracked Hold deadline and fresh flight-controller
  heartbeats. Queue status distinguishes tracked RTL submissions, dispatches
  started, and Hold receipts that arrive after the queue stops.

- Overview aircraft cards use one aligned GNSS/altitude/link/battery strip,
  a compact percentage gauge and a single aircraft/state anchor. Cached values
  retain provenance without repeated labels; keyboard descriptions no longer
  cover warnings. Selection, freshness and aircraft command policies are unchanged.

- Aircraft selectors no longer focus their search field automatically on touch
  devices. Desktop search focus and safe flight-confirmation focus are retained.

### Shared observations and recoverable communications

- Shared authenticated browser resource ownership replaces independent fleet
  readers in Overview, Globe and canonical workspace hooks; shell fleet alerts
  continue across navigation. Retained observations age through silence and
  late callbacks cannot cross operator/runtime contexts.
- GCS/node WebSocket publishers sample/encode bounded latest-state generations
  once for subscribers. Optional v1 GCS metadata provides epoch/sequence/full
  snapshot identity while retaining manual/third-party HTTP and legacy WS.
- Aircraft supervisory and direct follower motion acquisition keep HTTP fallback
  effective during bounded WS probes, validate useful state and fence stale
  responses. Motion gains, native admission/recovery and exact command targets
  are unchanged; commands/logs/files are not placed in a lossy telemetry queue.
- Heartbeat diagnostics distinguish HTTP success from semantic acceptance.
  Local MAVLink ingress binds FC/sensor source identities without assuming
  hardware ID equals MAVLink system ID. WS authorization validates browser
  origins/read roles and periodically rechecks existing credential authority.

### Quiet fleet instruments and truthful link attention

- Overview Board/List use measured Wi-Fi arcs and a filled battery gauge with
  its percentage inside. Hover, keyboard focus and the existing touch inspector
  retain voltage, SSID and signal details; unknown/stale readings and Ethernet
  remain distinct. No new UI dependency or percentage-based battery policy.
- Routine link warnings settle for 3 s and clear after 2 s of stable recovery.
  Raw ages/unknown flight states and urgent PX4/battery conditions remain
  immediate; native readiness, command recipients and flight safeguards do not
  change. Configuration refresh failure is no longer a telemetry-outage alarm.
- Fleet telemetry REST/WS join current accepted heartbeat metadata on read, so
  FC polling backoff cannot freeze the companion receipt or Wi-Fi report.
  Snapshots do not mutate the cached sample or invent a newer FC timestamp.

### Consistent mission recipients and actionable return status

- Smart Swarm shares one **To** choice across Takeoff, Start and Managed Return.
  Accepted reduced Takeoff targets carry forward; cancelled edits do not. Exact
  selections survive navigation in the same browser session/operator/cluster;
  reconnects never add aircraft. **Hold all** remains whole-cluster recovery.
- Managed Return rejects an omitted tracked follower before returning its
  source, with another check before each RTL. It neither expands targets nor
  changes roles. A failed initial Hold identifies unavailable aircraft and
  explicitly reports that no RTL commands were sent.
- Start review retains named unavailable/blocking evidence instead of replacing
  it with a generic Checking indicator when a different readiness lease expires.
  Expired ready evidence still cannot authorize dispatch.

### Shared recipient controls and selected Smart Swarm Start

- Overview card checkboxes update the existing **To** state; card inspection,
  display filters and green readiness symbols remain independent.
- Smart Swarm defaults to its complete first cluster. Its **To** chooser also
  permits deliberate subsets and individual follower retries, without changing
  saved roles or restarting unselected leaders. Empty/missing selections stay
  explicit across telemetry refreshes. **Hold all** retains whole-cluster
  recovery; Managed Return uses the same explicit recipients as launch.
- Selected Start checks unselected upstream aircraft as read-only references.
  Native airborne/freshness/recovery and live-follow checks apply before
  dispatch and at the startup barrier. After engagement, existing aircraft-local
  link/recovery policy remains authoritative. Older companions keep normal
  full-cluster compatibility but require an update for reference-based Start.
- Operate observes runtime ownership per aircraft, so a healthy old leader
  session cannot hide a later follower retry. Lost receipts use the original
  command lookup rather than replay or broader targets.

### Explicit command recipients, quiet fleet display

- Overview separates eye-marked display tools from a single **To** chooser
  beside flight controls. Card bodies and map markers inspect; card checkboxes
  offer a quick edit of the same recipient state without another toolbar.
- The searchable chooser stages exact aircraft IDs until **Use N aircraft**.
  Cancel, filtering, reconnects, cluster changes and later arrivals cannot
  retarget commands. Empty/missing saved selections and existing native
  readiness, request identity and unavailable-aircraft reviews are preserved.
- Hidden-recipient counts now include selected aircraft omitted from Map for
  lack of current position. Takeoff shares the controlled choice-row style,
  while keeping its own frozen roster and launch checks.
- Shared aircraft search requires explicit separators for structured filters;
  ordinary callsigns beginning with field keywords are no longer misread as
  hardware/position filters.

### Quiet software attention and grounded migration

- Mission Config is focused on aircraft/slot editing with scoped, theme-aware
  controls. Drone Show owns expected/live launch plot and map review, with direct
  links back to the selected aircraft; the unused PositionTabs wrapper and
  show-only editor polling are retired. Map/globe inspection uses a flat console
  surface and resets all action/jog state when the inspected hardware changes.
- Shared-shell software attention uses one flat review notice, distinguishes
  unknown evidence from confirmed revision differences and never prepares an
  update by navigation. Polling is sequential/cancellable and retains aging
  evidence through brief outages; dismissals track affected revisions.
- Source attention uses the existing Available review window through brief
  aircraft dropouts, without relaxing update eligibility. Missing presence
  evidence returns unavailable instead of an incorrect all-clear response.
- Overview link state uses radio/clock/disconnected symbols and measured signal
  instead of repeating Fresh/Stale on every card. Hover and inspection retain
  the full labels, freshness evidence and unchanged command scope.
- Aircraft details and card icons distinguish the companion-reported Wi-Fi,
  Ethernet and other network transports. A secondary Wi-Fi radio cannot supply
  a misleading signal for a primary Ethernet link; stale/missing evidence is
  explicit and older single-transport reports remain compatible.
- Unknown Git worktree reports cannot count as both synced and unknown. Managed
  sidecar fetches retain named tags to avoid unnecessary reinstallation; staged
  virtual-environment links stay outside Git changes.

- Companion setup pins Smart Wi-Fi Manager v2.1.14 with its existing browser
  login/CSRF workflow. Credentials stay sidecar-local and survive reconcile;
  no remote-write bypass or second MDS authentication mode is introduced.
  Reconcile checks dashboard runtime identity instead of trusting a source tag
  or unchanged profile hash after an incomplete installation.

- The host Smart Swarm validator waits for the UI's native Start review after
  Takeoff and retains structured HTTP rejection evidence. It does not queue or
  replay Start, add a flight policy, or change aircraft runtime behavior.

- The embedded companion API keeps the standard asyncio loop instead of
  Uvicorn's automatic process-wide uvloop policy. This prevents a reproduced
  mission/recovery subprocess hang in native gRPC's child fork handler while
  preserving controller process groups, evidence FDs and flight admission.

- Integrated SITL validation now checks the existing ground-only trajectory
  admission while airborne instead of requesting an unsupported handoff. It
  verifies non-dispatch and continued live following before leader Hold/jog.
  Phase waits fail immediately on incompatible terminal receipts and retain the
  native preparation reason instead of spending the full polling timeout.

### Maintained flight SDK and image dependency baseline

- Migrated from the shadowing vendored SDK to installed `mavsdk-grpc==4.0.5`
  and its matching native server. One manifest governs Python pins, server
  hashes and supported platforms across bootstrap, maintenance and SITL.
  Provisioning verifies a bounded candidate before activation and preserves
  rollback artifacts; custom overrides remain explicitly unverified choices.
- Updated compatible security dependencies, removed unused Flask packages and
  migrated the companion API to FastAPI lifespan cleanup. SDK stdout/stderr
  drains concurrently and preserves native severity; explicit UDP listeners
  retain the existing transport topology. Flight gains and policies are unchanged.
- Image preparation can provision checksum-pinned CPython 3.12.16 separately
  from the operating system interpreter. Startup preserves a supported venv
  instead of mistaking the old system Python for dependency drift.
- Image Git authentication uses file-backed credentials without token URLs;
  final filesystem and metadata gates run after staged-secret cleanup.
  These source changes require a rebuilt and accepted SITL image, not only a
  source tag. See [SDK maintenance](docs/guides/mavsdk-updates.md).
- Image preparation builds the PX4/Gazebo dependency targets after header
  updates, with bounded parallelism, so fresh aircraft do not each repeat large
  C++ compilations. Optional separate Docker build/runtime resource budgets
  protect shared hosts without changing aircraft admission or mission policies.
- Prepared Gazebo runtimes launch PX4 directly in foreground daemon mode,
  preserving the selected model/world without runtime compilation or a detached
  interactive-console redraw loop. Missing runtime assets fail explicitly.
- Bootstrap and image preparation include the ICMP diagnostic utility. Missing
  or unexecutable ICMP probes report unknown instead of a false disconnected
  link. Runtime validators retain native readiness blockers on timeout.
- Unattended SDK-pair changes now require a prevalidated selected environment
  before any runtime mutation. A mismatch restores the previous source commit
  without replacing the working server/packages/services; first bootstrap stays
  separate from migration. Compatible requirement updates use the selected Python.
- Action and QuickScout native-output wrappers use their registered component
  loggers, fixing an undefined logger reference that could stop pipe draining.
- Completed MDS landing/RTL and show paths clear residual Offboard only after
  fresh connected disarmed/ON_GROUND evidence, then verify Hold. Grounded LAND/
  RETURN_TO_LAUNCH completion uses the same path. Other modes and
  unknown/airborne states are untouched; recovery is never gated on this step.

- PX4 Parameters adds a List / Groups switch, collapsible group headings and
  Show all in the existing pagination control, including phones. Both layouts
  stay virtualized for large snapshots. Search includes groups/categories;
  alternating rows, hover/focus and a distinct inspection rail improve scanning.
  Snapshot/stale/read-failure labels remain separate from apply targets, with
  no changes to parameter write authority or aircraft selection.

- Fixed the shared console-dialog field rule expanding radio/checkbox controls
  to full width and clipping aircraft/source labels. Browser regression checks
  cover Logs and PX4 Parameters pickers across responsive widths and themes.

### Logs operator workspace and evidence integrity

- Replaced Ops/Dev logging modes with Live / Sessions / Flight logs, one explicit
  source, accessible record inspectors, UTC filters, bounded history and complete
  selected-session/filter exports. Shared flat styling covers desktop, tablet and
  phone; connection, empty, unavailable and partial-coverage states stay distinct.
- Fixed same-second session collisions, unbounded/malformed session reads, thread
  unsafe stream publication and silent replay/subscriber gaps. Temporary exports
  have byte, disk, concurrency and preparation-time bounds.
- Added metadata-only ULog request recovery and idempotency without replay after
  an uncertain response. Ready files have explicit Save; native staging/erase use
  fresh authoritative disarm evidence. Raw transfers remain outside optional MCP.
- Proven pre-handoff rejection is terminal and clearly distinguished from an
  uncertain transfer, so correcting a rejection does not leave preparation locked.
  GCS and companion requirements now share the validated `pyulog==1.3.0` pin.
- Mission Config no longer treats an unseen row's placeholder slot as a live
  mismatch or offers stale slot adoption. Parameter profile component/type labels
  have a separate line, preventing adjacent-column collisions.

- PX4 Parameters uses one flat Parameters / Profiles workspace with explicit
  aircraft inspection, complete per-target difference reviews and recoverable
  Activity receipts. Manual edits, QGC imports and profiles share the same
  bounded native apply/readback pipeline; duplicate writers are retired.
- Parameter jobs persist identity before dispatch, reject changed expected
  values and fence interrupted operations without replay. Live disarm evidence
  is checked before each native write. Strict typed parsing and binary32 wire
  comparison prevent fractional integer truncation, tiny-value false verification
  and float underflow/overflow. Reference metadata remains advisory; read-only
  agent tools remain read-only.
- Direct and tracked PX4 reboot actions now require fresh native disarm evidence
  and ON_GROUND when landed-state telemetry is available; unknown or stale state
  blocks before reboot, including calls using the legacy force flag.

- Custom Show now shares the flat Operate / Design & Setup layout, native
  scheduling/recovery and themed path previews. Explicit preview regeneration
  changes images only. Mission Config prioritizes assignments and launch layout,
  with advanced tools collapsed and a shared accessible save-review dialog.
  Aircraft inspectors show configured IPs; exact freshness ages move to
  diagnostics/hints while live, stale and unavailable states remain visible.

- Overview is a flat aircraft Board/List/Map with an identity-based live
  inspector, explicit targets and general Takeoff/Hold/Land/immediate Return.
  First-use Available and remembered selections (including empty) remain independent
  of filtering, inspection, arrivals and reconnection. Missing telemetry is no
  longer replaced by invented GPS or flight state. Shared resource polling is
  sequential/cancellable, and age advances even when requests stall.
- Overview defaults to heartbeat-observed aircraft (60 seconds), with an earlier
  configurable stale cue (10 seconds). Cards place compact measured status around
  a central aircraft schematic, with decoded flight modes and phase markers. Optional
  cluster grouping changes only the display. Matching More panels freeze bulk
  or single-aircraft scope; unavailable targets require deliberate removal or
  acknowledgment before a bounded new dispatch. Uncertain receipts remain
  lookup-only; flight admission, PX4 parameters and control gains are unchanged.
- Shared navigation moves repository/clock diagnostics into System/About.
  Command activity survives navigation; bounded session alerts distinguish
  Seen, clear evidence and last-observed conditions without per-aircraft toasts.
  The responsive drawer follows one viewport owner across phone/tablet/desktop.
- Mission launchers now belong to their dedicated workspaces. Custom CSV adds
  explicit-target local-frame operations; Drone Show adds target subsets and
  scheduling. Both default to native synchronized **When ready**, retain explicit
  timing choices and recover ambiguous receipts by lookup without replay.
  Superseded Overview controllers, styles and five unused direct dependencies
  are retired; shared command/API identities and native Takeoff remain intact.
- Fleet action-readiness HTTP/tool capacity is aligned to 100 targets, with
  cached-evidence evaluation and explicit missing/stale coverage.
- Drone Show, Custom CSV and Hover Test share a configurable executor preparation
  lead (10 seconds by default) across GCS timing, node commit and scheduling.
  The exact synchronized trigger, native preflight/arming and one-second late
  abort remain unchanged; unrelated action preparation timing is unchanged.

- Formation setup now separates Plan formation / Capture positions from a
  distinct, always-visible Revert action beside Undo/Redo. Opening planning or
  cancelling capture preserves the draft; Revert confirms replacement separately.
- Swarm Design 3D starts with all movement axes visible, including Up. Horizontal
  and vertical plane locks remain optional; dragging still edits the local draft
  only and follows the same NED/Body and undo/cancel contracts.
- Smart Swarm exposes graphical planning / capture setup workflows
  in Design and Operate. Recovery is a compact optional Unsaved draft control
  using shared button styles; restoring legacy browser drafts preserves follow
  relationships, and equivalent/applied drafts no longer trigger false conflicts.
  Plan application and mission execution remain separate explicit actions.
- Capture opens in lightweight interactive 3D with aircraft silhouettes, camera
  controls and Top/Front/Side views. Height choices use diagrams; leader/reference
  controls are collapsed. Native capture recommends Same height on the ground
  and Current in settled flight; mixed/uncertain states require a choice. Explicit
  selections survive Refresh. Existing Apply/Start boundaries and tuning are unchanged.
- Smart Swarm capture adds linked read-only Top/Side views with distinct live
  aircraft and frozen capture markers. One-cluster setup is automatic; multiple
  clusters preserve explicit scope and ignore obsolete responses. Current
  airborne heights are an explicit native-validated common-MSL option alongside
  Keep plan and Same height. Operator reference labels are Geographic and
  Leader-relative; `ned`/`body` contracts and flight tuning are unchanged.

- Smart Swarm can capture settled aircraft spacing into its existing editable
  draft, with NED/Body references, explicit leader choice and planned/level
  heights. Capture is read-only; revision-aware inactive Apply remains separate
  from Start and repository publication. Linked-view undo includes capture
  headings and evidence. Illustrated field instructions cover the full workflow.
- Body following converts body-axis angular rates to heading rate and projects
  heading from its independent attitude sample clock. Gains, limits and
  leader-loss policy are unchanged.
- Overview ages link status independently of HTTP polling success. Offline
  cards keep a readable link label and no longer claim cached arm/mode/mission
  states as current.

- Optional LEDs select the legacy PWM/DMA backend only on supported pre-RP1
  Raspberry Pi hardware. CM5/Pi5 and unknown boards avoid its native initialization
  and use the existing SPI backend when available, otherwise no LEDs. This
  prevents an observed CM5 shutdown segfault without hiding failed action exits.

- Bootstrap sidecar updates preserve local environment ownership/permissions,
  so the service user can still load REAL mode and its GCS endpoint. MAVLink
  auto-configuration honors explicit UART, endpoints and UDP input overrides
  instead of silently replacing them with auto-detected defaults.

- Companion MAVSDK verification uses a bounded, transport-free `--help` probe
  instead of the unsupported `--version` argument. Installed version provenance
  is bound to the binary hash, preventing fresh setup and final verification
  from hanging or reporting a version for replaced bytes.

- Fresh companion identity setup no longer references the retired inline-token
  variable under strict shell mode. Credential rendering preserves externally
  provisioned files and records only their configured paths.

- Fleet credential guidance distinguishes account, deploy and maintenance SSH
  keys; recommends distinct read-only aircraft keys, documents organization-owner
  policy control and preserves working access during verified migration.

- Companion commissioning guide now separates admin access, durable identity,
  installation, enrollment, FC connection and final readiness. It documents
  existing-VPN preservation, per-node read-only Git access and ground-only
  topology changes without confusing companion provisioning with PX4 readiness.

- PX4 status-text classification matches complete phrases so an airborne
  `Disarming denied` event is preserved without becoming an `Arming denied`
  preflight blocker. Swarm Operate distinguishes delayed telemetry from
  confirmed offline state and does not present cached flight/preflight facts
  as current after a preview failure.
- Typed command supersession is presented as an informational replacement,
  rather than a generic execution failure. Genuine failures retain warnings;
  stored execution counts, outcomes and flight authority are unchanged.

- Takeoff review uses a separate bounded five-second advisory status lifetime,
  instead of flashing Ready for a sub-second native execution lease. Slow or
  stalled refreshes still expire; native launch preparation, PX4 checks and
  the all-armed barrier remain unchanged.

- Launch preparation reports native readiness rejections before compatibility
  hints; modern rejected responses advertise coordinated-Takeoff support.
  Missing native observations reject without issuing launch authority.
  Smart Swarm guides include privacy-reviewed reference-frame and measured
  staggered-return illustrations.

- GCS telemetry now polls peers independently with bounded async connections and
  outage backoff. Offline demo/fleet entries no longer serially age healthy
  aircraft snapshots. Route tests isolate host Docker discovery; production
  callback-endpoint guards remain enforced. Formation watch authentication now
  matches machine HTTP configuration reads under dashboard-only login.
- Leader hard-stale timing is configurable through advanced node settings;
  malformed recovery timings fall back safely at startup. Existing defaults,
  automatic-promotion policy and motion gains are unchanged. The SITL Apply
  rehearsal adds Body/NED changes, 10m spacing and guarded local leader-outage
  validation with verified restore/landing evidence.

- Smart Swarm configuration delivery adds authenticated latest-state WebSocket
  snapshots, conditional HTTP reconciliation and bounded reconnect/fallback.
  Canonical saves are atomic and notify before Git publication; invalid snapshots
  retain the current plan. Reference fields install before new follower tasks
  start, and PATCH supports revision-aware receipts. Motion telemetry, gains,
  leader-loss policy and existing role-change semantics are unchanged. Continuous
  moving leader handover is not implemented or flight-cleared by this change.

- Takeoff reserves checkboxes for aircraft inclusion. Stable Select all/Clear
  actions replace the master checkbox, and a distinct Launch mode radio group
  separates All armed first from Independent execution. Confirmed operations
  show a compact immutable settings summary. Native command behaviour is unchanged.

- Takeoff review preselects its initiating aircraft scope and adds per-aircraft
  checkboxes, select-all, muted excluded rows and an explicit confirmation count.
  Selection freezes on confirmation and survives uncertain receipt recovery;
  single-aircraft subsets retain independent execution. Blocked reasons remain
  visible even with a zero group-readiness lease. Swarm Start scope is unchanged.

- Standalone multi-aircraft Takeoff adds a command-bound all-armed barrier and
  shared operator dialog across Dashboard, Smart Swarm and aircraft cards.
  Native readiness, bounded waiting, pre-release cancellation and verified
  ground cleanup replace independent arming/launch by default for groups.
  Independent mode remains explicit; PX4 checks and tuning are unchanged.
  Coordinated release reduces partial launches but is not atomic flight.

- Swarm Trajectory route entry delays reflow preferred-speed legs instead of
  treating calculated arrivals as fixed deadlines. Explicit zero values, minute
  rounding, editable controls and dark/mobile fields are corrected. Editor
  dialogs use one overlay host so map layers cannot intercept their controls.
  Waypoint rows keep one compact numeric summary and selected-point controls,
  without repeated guide cards, normal-status tags or instructional paragraphs.

- Swarm Trajectory includes a slow home-loop demo with complete REAL/SITL
  packages and tracked content-validation manifests. A reusable preparation tool
  preserves the configured formation/origin, backs up replaced assets and checks
  generated motion/separation. Operate now uses a read-only geographic map with
  MSL-aware 3D when available and automatic 2D fallback.

- Swarm Trajectory uses one flat, theme-aware operator console across Operate,
  Formation, Route, Uploads, Generate, Review and confirmations. Review adds a
  geographic map, working aircraft visibility/search and thin stable-color
  paths. Retained files outside the mission are collapsed by default and no
  longer inflate follower counts. No live Smart Swarm flight tuning changed.

- Swarm Trajectory's first-use formation is the current Smart Swarm layout as an
  unsaved draft. `Copy Smart Swarm` makes copying explicit; saving/customizing
  affects only the mission snapshot, never live Smart Swarm. This source release
  remains a trajectory-workspace candidate; coordinated Resume and flight SITL
  acceptance are not included.

- Swarm Trajectory Plan now embeds the full route editor with per-leader drafts,
  drag editing, undo/redo, reorder, library and import/export. Existing editor
  bookmarks redirect to Plan; the duplicate basic map editor and sidebar entry
  are removed. Terrain uncertainty/provenance survives library/CSV roundtrips
  instead of being upgraded to verified by missing metadata.
  Shared operator styles load in one fixed app-shell order, independent of lazy
  route navigation; explicit MSL remains usable without terrain lookup.

- Swarm Trajectory gains an initial Plan/Operate workspace, independent mission
  formation snapshots, whole-cluster start review, receipt recovery and typed
  read-only workspace APIs/MCP tools. Aircraft report stale-aware commanded
  trajectory time. Native preparation/commit reject changed package files.
  Hold remains terminal and coordinated Pause/Resume is not enabled in this
  checkpoint.

- Mission 4 managed launches now bind reviewed trajectory hashes to hardware
  identities and verify exact loaded bytes before arming. Staged regeneration
  preserves prior outputs on failure, and leader drafts are isolated/recoverable.
  Server/node updates and legacy package regeneration are required together.

- Swarm Trajectory dispatch now enforces canonical package readiness for selected
  and whole-fleet starts. Processing sessions detect changed output contents;
  legacy sessions require regeneration. The planner no longer substitutes file
  presence for validation or fabricates repository-save percentages.

- Swarm Trajectory now loads its route before arming, rejects malformed processed
  samples instead of silently skipping them, and requires explicit altitude and
  finite motion data. Leader and processed routes reject negative, duplicate or
  decreasing timestamps. Coordinated pause/resume remains under development.

- Removed the spurious zero-height Drone Show warning: normal launch/landing
  samples are neutral show-relative data, not a terrain hazard. Separation
  violations now include exact overlaps between distinct aircraft; malformed
  or unaligned trajectories remain actionable rather than silently passing.

- Drone Show previews now use real light/dark plot variants in Operate, Setup
  and fullscreen through one reactive renderer. Removed image-inversion
  workarounds; gallery manifests separate variants from views and cache-bust
  refreshed assets. UI evidence checks assert theme filenames and image pixels.

- Added the canonical `/drone-show` workspace with separate Operate and
  Design / Setup tabs. It aggregates package metadata, plots, safety and
  trajectory readiness, launch mode, live fleet status, and show recovery
  actions. `/drone-show-design` and `/manage-drone-show` remain thin
  compatibility aliases to the same implementation; the retired duplicate
  pages are no longer routed. Read-only workspace and operation-status APIs
  expose one source of truth for the operator UI.

- Swarm Design adds linked four-view editing, readable distance display without
  quantizing saved values, undoable Reset draft, consistent hardware/callsign
  labels, frame help and visible Apply plan / Save to repo actions. Repository
  saving applies a changed draft then publishes the acknowledged revision.
  Operate removes historical return clutter, retains active/unconfirmed work,
  uses consistent controls and moves secondary actions behind overflow.
  Shared dashboard layout fills available space and fixes sidebar/page overflow
  without changing flight logic or PX4 parameters. Repository writes reject a
  detached/mismatched deployment branch before staging or pushing the wrong ref.

- Swarm Design gains a linked Top/Side/3D/Links workspace with constrained
  dragging, shared selection, undo/redo and recoverable browser-local drafts.
  Body-frame previews and mixed follow chains use explicit preview headings;
  independent clusters are no longer presented as a shared physical origin.
  Apply is distinct from publishing the applied plan. Revision-aware edits
  detect conflicts and require explicit acknowledgement of unreachable members.
  Authenticated effective-configuration readback distinguishes Applied from
  Pending/Unreachable/Next start. Four views are now the default; Fit, Focus
  and zoom are linked across the projections until Independent views is chosen.
  Pending/Unreachable/Next start. Offset-only patches retain their leader.

- Smart Swarm adds one-press cluster-wide **Hold Swarm**, including the leader,
  with per-aircraft confirmation and explicit Start to rejoin. Recovery fences
  older pending launches/starts and invalidates unused node launch preparations.
  Takeoff and airborne admission use fresh native armed/landed evidence rather
  than home-relative altitude. PX4 preflight limits remain unchanged.
- Command results retain bounded typed action/recovery evidence. Smart Swarm
  reports control release separately from process teardown, avoiding a false
  failure when a released controller needs forced cleanup; missing or invalid
  release proof remains unconfirmed.

- Smart Swarm Start reviews now use the same node-owned admission decision
  as command acceptance, showing a compact Finishing takeoff/Checking/Ready
  status without queued automatic engagement. Cluster submissions recheck all
  targets before dispatch; required-role rejection takes precedence over
  legacy LED diagnostics. Uncertain Start submissions retain their original
  identity across browser refresh. Take Off no longer retains action ownership
  for optional success-blink sleeps. Gains, PX4 parameters and recovery policy
  are unchanged.

- Swarm workspace now uses a flat operator-console presentation. The former
  Formation tab is **Design Swarm**: a compact saved relationship diagram and
  one selected-aircraft editor replace the repeated assignment/topology/plot
  panels. Publish is the primary plan action; draft save, import, export and
  revert remain secondary and report repository state separately from aircraft
  synchronization. Operate replaces the embedded map with a non-geographic
  leader/follower status diagram, and Return is labelled **Managed Return**.
  Dialog fields, focus handling, mobile layout and navigation use the same
  console treatment. Flight commands and PX4 behaviour are unchanged.

- Overview and Smart Swarm Operate share compact Takeoff, Start Swarm and Return
  controls. Cluster scope is independent of inspection, confirmations bind the
  saved revision, and Return defaults to the existing 10-second sequential queue.
  Formation editing has a separate tab. Explicit session payloads can no longer
  bypass full-cluster/partial-availability validation. No PX4 or motion gains change.

- Shared MDS ground-state validation now tolerates ±1.0 m reported height
  relative to home for Take Off and the ground arm/disarm test. Fresh evidence,
  landed/disarmed requirements, airborne thresholds and PX4 checks are unchanged.

- Smart Swarm operation is now cluster-first. The UI defaults to the first
  complete saved cluster, keeps single-drone scope out of the normal workflow,
  and the GCS rejects leader-only Smart Swarm target sets before dispatch.

- Smart Swarm Runtime adds Sequential Return with a configurable RTL interval
  (10 seconds by default), named order confirmation, recoverable queue status
  and cancellation of pending dispatches. It confirms Hold before sending
  tracked per-aircraft PX4 RTL commands. Timed returns may overlap; no altitude
  layering, collision-avoidance planner or aircraft parameter change is implied.
  Pilot/failsafe state changes, command failures, new MDS flight commands and
  GCS restarts stop pending dispatches.
- A selected-aircraft Horizontal Velocity Response Trial profile exposes the
  evidence-led `MPC_XY_VEL_P_ACC=2.2` candidate for isolated airframe testing.
  It changes no other gains/checks and is neither automatically applied nor
  described as hardware-validated.

- Flight dispatch now presents a compact operational readiness strip with
  explicit `READY`, `READY · CAUTION`, and `NOT READY` states. Armable PX4
  advisory warnings remain dispatchable and visible in amber; real blockers,
  stale telemetry, and unknown state still fail closed. Mission choices and
  Smart Swarm controls use denser operator-focused cards with details deferred
  to review/confirmation and command monitoring. No PX4 navigation thresholds
  or EKF checks were relaxed; GNSS drift-rate and position uncertainty remain
  separate measurements.

- Precision Move now uses bounded velocity-only translation, with acceleration/
  jerk shaping and measured-speed arrival settling. This prevents PX4 position
  correction from exceeding the requested jog-speed command. The responsive
  follower candidate increases acceleration/jerk to 4/8 without changing gains.
- Smart Swarm adds a validated vertical-speed environment override, an opt-in
  responsive motion-profile candidate, and bounded debug diagnostics for
  shaping limits, freshness and command timing. Stock gains/limits and PX4
  arming checks remain unchanged. Offline model and speed-selectable SITL
  rehearsal tools distinguish command responsiveness from aircraft clearance.
- A logging-only Navigation Diagnostics PX4 profile enables boot-to-shutdown
  navigation capture without applying unrelated estimator or failsafe changes.
- A Routine Flight Logging PX4 profile restores both `SDLOG_PROFILE=1` and
  `SDLOG_MODE=0` after diagnostics. Guidance distinguishes armed-only routine
  capture from temporary boot logging; neither profile changes flight checks
  or control gains.
- The SITL tracking rehearsal waits for both Swarm role acknowledgements before
  moving the leader and reports measured jog overspeed as a validation failure.

- Smart Swarm runtime confirmations now name their exact targets and explain
  Hold/Land/RTL behavior. Ambiguous or stale cluster selections fail closed,
  staged formation edits cannot silently retarget recovery commands, and
  targets changing during confirmation require a fresh review.
- Smart Swarm's horizontal follower ceiling is now 5 m/s, with existing
  1 m/s² acceleration, 2 m/s³ jerk, gains, vertical limit, and hover filtering
  retained. Validated environment overrides and node policy readback support
  deployment-specific motion limits without editing source.
- Leader heading carries an independent ATTITUDE timestamp through streaming
  and HTTP fallback. Fresh position traffic cannot hide a stale heading;
  yaw-rate fallback uses source time and control logs expose tracking state.
- Stop Swarm cancellation now runs on the mission subprocess owner's event
  loop, preserving safety-handoff reporting and cleanup if the API request
  is cancelled. This fixes cross-loop failures after SIGTERM.

- Smart Swarm now defaults to bounded Hold/recovery without automatic leader
  promotion. Stable fresh data can resume following within the recovery window;
  expiration requires explicit Stop/Start. Pilot takeover remains authoritative,
  and automatic recovery no longer overwrites the saved formation.

- The GCS launcher now propagates `MDS_SITL_GCS_API_TOKEN_FILE` through its
  explicit tmux environment allowlist, so authenticated SITL reconciliation
  can mount the configured drone-scoped callback token without manual process
  environment injection.

### Added
- Smart Swarm now performs smooth automatic formation acquisition from a
  large valid separation. A filtered, deadbanded, smoothly saturated follower
  controller reduces GPS-noise corrections while preserving speed,
  acceleration, jerk, freshness, and geofence limits.
- Smart Swarm now has a compact Dashboard start action that resolves the saved
  executable cluster, carries a revision/session snapshot, and reports role
  acknowledgements before follower engagement. A single explicit partial-start
  confirmation is available only for an unavailable dependency-safe follower.
- A fail-closed two-drone Smart Swarm SITL rehearsal now reproduces the field
  topology (`H1` leader, `H2` follower at `+6 m north` in NED), acquires the
  formation without prestaging, proves fresh independent streams, exercises
  takeoff, repeated leader jogs, HOLD, and LAND, restores the complete prior assignment,
  and emits checksummed JSON/CSV/plot evidence with unconditional cleanup.
- The 2026-08-13 pre-field acceptance checkpoint records the passed exact
  rehearsal, bounded tracking/smoothness measurements, correlated unified-log
  and ULog evidence, non-blocking observability debt, and the explicit boundary
  between SITL acceptance and real-aircraft flight authority.

### Changed
- Dashboard deployment manifests can now identify a validated Hetzner build
  instead of falsely attributing every packaged build to GitHub Actions.
- The reviewed multidrone PX4 field profile reduces the Offboard-loss delay
  from 20 seconds to 1 second while retaining RTL as the configured loss
  action. Applying the profile remains a grounded, reviewed, per-aircraft
  diff/readback operation; no live vehicle parameter is changed implicitly.
- Real-node bootstrap now keeps the MDS `--gcs-ip` control-plane address
  separate from full-rate MAVLink routing. A remote push route requires the
  explicit `--mavlink-push-endpoint HOST:PORT` opt-in with auto configuration
  or a complete explicit endpoint list; existing route sets are not rewritten
  by a push-only invocation. The stock SITL GCS bridge remains unchanged.

### Fixed
- Removed duplicate leader Kalman filtering from Smart Swarm after SITL log
  replay exposed phantom forward velocity following a leader stop. Bounded
  projection of PX4's fused state now feeds the single noise/smoothness path.
- Missing drone git reports now display an unconfirmed software version rather
  than reusing a previous container's commit as a current sync mismatch.
- Smart Swarm reserves braking room before velocity saturation, preventing
  normal sustained/turning requests from exhausting the jerk-continuous speed
  envelope. Continuous deadbands cover noisy hover and small corrections using
  the same controller as long acquisition; finite separation is not a gate.
- Follower acquisition/tracking/holding reports now pass the GCS contract and
  cannot be hidden by a healthy leader. Leader actions borrow the session's
  MAVSDK connection; an exclusive motion lease serializes follower handover.
- Leader-side RC, jog, Precision Move, and Drone Show actions no longer
  terminate the Smart Swarm role session. Followers continue listening to the
  leader; RTL, Land, Stop Swarm, or an incompatible follower mission still
  performs an explicit session transition.
- Opening the Smart Swarm mission card now shows a compact scenario/status
  review instead of dispatching. Start requires a separate final confirmation
  of the named drones and offsets; cancelling or backing out sends nothing.
- Private-node startup sync retains configured SSH credentials through a
  temporary boot network failure instead of falling back to anonymous HTTPS.
- Smart Swarm runtime ownership is now session-scoped and inactive after
  shutdown or external takeover. The follower watches PX4 control authority so
  RC/QGC RTL or Land cannot be countermanded by MDS HOLD; existing upstream
  leader-loss election remains the sole failover policy.
- Launch prepare/commit now reuses the same typed, identity-bound readiness
  observation only inside its maximum two-second evidence lease. Delayed work
  still re-probes and fails closed, while an immediate valid commit no longer
  starts a redundant second MAVSDK probe that could time out after preparation
  had already passed.
- Smart Swarm has a saved-formation start card beside Drone Show, backed by
  the same session contract as the dedicated runtime. It does not use the
  generic scheduled mission form, and
  command tracking preserves bounded per-aircraft preparation, acknowledgement,
  and execution failure reasons for the operator.
- Normal Smart Swarm cancellation now exits Offboard and establishes Hold
  before reporting completion instead of relying on the PX4 Offboard-loss
  timeout after its process is terminated.
