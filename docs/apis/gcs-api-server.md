# GCS API Server Documentation

**Version:** 5.0 (FastAPI)
**Port:** 5030 (default, configurable with `MDS_GCS_API_PORT`)
**Base URL:** `http://localhost:5030`
**Documentation:** `/docs` (Swagger UI) | `/redoc` (ReDoc)

Standalone multi-aircraft Takeoff supports the command-bound all-armed barrier,
native read-only readiness and pre-release cancellation. See the
[Coordinated Takeoff API and operator guide](../guides/coordinated-takeoff.md).

---

## Table of Contents

1. [Overview](#overview)
2. [Quick Start](#quick-start)
3. [API Endpoints](#api-endpoints)
4. [WebSocket Endpoints](#websocket-endpoints)
5. [Authentication](#authentication)
6. [Error Handling](#error-handling)
7. [Migration from Flask](#migration-from-flask)

---

## Overview

The GCS (Ground Control Station) API Server provides comprehensive control and monitoring for drone swarms. Built with FastAPI, it offers:

- **71+ HTTP REST endpoints** for drone configuration, telemetry, and show management
- **3 WebSocket endpoints** for real-time telemetry, git status, and heartbeat streaming
- **Automatic OpenAPI documentation** at `/docs` and `/redoc`
- **Type-safe request/response** validation with Pydantic
- **Background services** for telemetry and git status polling
- **File upload/download** support for show management
- **Canonical `/api/v1/...` business routes** plus a small set of intentionally stable operational roots

## API Evolution Note

Fleet telemetry REST responses and `/ws/telemetry` join the latest accepted
heartbeat metadata when read, independently of FC telemetry-poll backoff. They
copy cached rows under the telemetry lock, then read heartbeat snapshots under
their own lock; no lock nesting or mutation of the stored FC sample occurs.
Only heartbeat receipt/network metadata is refreshed. Native timestamps,
telemetry availability, readiness, flight state, roster and command authority
are not refreshed by an HTTP/WebSocket response or a companion heartbeat.

Execution callbacks and command status retain optional bounded `action_result`,
`control_release` and `teardown_forced` evidence. Action results preserve the
exact admission/recovery predicate and final observed state. Control release is
bound to command, aircraft and process ownership; it proves released authority,
not that a replacement Hold or RTL completed. Deploy the GCS before nodes using
these callback fields; roll back both together rather than stripping evidence
to accommodate an older server.

As of the 2026-04-03 API modernization checkpoints, the GCS business API source of truth is the canonical `/api/v1/...` surface.

The remaining versionless roots are intentional:
- `/health` and `/ping` remain stable operational health probes
- `/ws/*` remains the stable real-time transport surface
- `/api/logs/*` and `/api/sar/*` remain stable subsystem roots

Use [api-modernization-blueprint.md](./api-modernization-blueprint.md) as the planning and migration source of truth.

---

## Quick Start

### Starting the Server

```bash
# Recommended full launcher for GCS + dashboard in SITL
bash app/linux_dashboard_start.sh --sitl

# Production-style launcher
bash app/linux_dashboard_start.sh --prod --sitl
```

If you only want the backend service without the React dashboard:

```bash
cd gcs-server

# Development backend only
./start_gcs_server.sh development 5030

# Production backend only
./start_gcs_server.sh production 5030
```

Notes:
- `--sitl` starts FastAPI plus the dashboard in development mode.
- `--prod --sitl` builds/serves the React dashboard and runs FastAPI in production mode.
- Production stays single-worker on purpose: the command journal has one owning writer, while heartbeat state and background services remain process-local. Tracked command identity/evidence is durable across a restart, but this is not a multi-worker distributed command queue.

### Interactive API Documentation

Visit `/docs` for Swagger UI or `/redoc` for ReDoc documentation:
- **Swagger UI:** http://localhost:5030/docs
- **ReDoc:** http://localhost:5030/redoc

---

## API Endpoints

### Health & System

#### `GET /api/v1/system/health`
Canonical system health endpoint.

**Response:**
```json
{
  "status": "ok",
  "timestamp": 1700000000000,
  "version": "5.0"
}
```

#### `GET /health`
Stable operational alias for quick liveness probes.

#### `GET /ping`
Stable operational alias for quick liveness probes.

#### SITL Control

The SITL Control subsystem exposes typed routes for local Docker-backed SITL
management.

- In `SITL` mode it allows the full local lifecycle surface.
- In `REAL` mode it drops to cleanup-only: inventory, logs, operations, and
  remove remain available so leftover local SITL containers can be cleaned up
  without switching the GCS back to simulation.

Current routes:

- `GET /api/v1/system/sitl/policy`
- `GET /api/v1/system/sitl/host`
- `GET /api/v1/system/sitl/images`
- `GET /api/v1/system/sitl/instances`
- `GET /api/v1/system/sitl/instances/{instance_name}/logs`
- `POST /api/v1/system/sitl/reconcile`
- `POST /api/v1/system/sitl/instances/{instance_name}/restart`
- `DELETE /api/v1/system/sitl/instances/{instance_name}`
- `GET /api/v1/system/sitl/operations`
- `GET /api/v1/system/sitl/operations/{operation_id}`

Design notes:

- dashboard, validators, and headless automation can all use the same API
- GCS still reuses the canonical `multiple_sitl/create_dockers.sh` launcher
  under the hood rather than introducing a parallel Docker workflow
- operation polling is the intended way to track reconcile/restart/remove
  completion without scraping shell output

Example reconcile request:

```json
{
  "target_count": 3,
  "start_id": 1,
  "start_ip": 2,
  "git_sync_enabled": true,
  "requirements_sync_enabled": true
}
```

---

### Sequential Smart Swarm Return

#### Capture current formation

`POST /api/v1/config/swarm/capture-preview` reads a settled capture scope into
an unsaved candidate. Optional `target_hw_ids` selects editable aircraft within
`cluster_id`; omission preserves full-cluster behavior. Required upstream
ancestors are sampled read-only. Excluded assignment rows, including extension
fields, remain unchanged; rerooting cannot rewrite an excluded ancestor. It sends no flight commands and writes neither the GCS
configuration nor Git. It uses native estimator positions, independently dated
headings and activity evidence; a successful HTTP connection alone is not valid
capture evidence. Both grounded and settled airborne aircraft are supported;
active following, pending Start and native recovery/transition modes are not.

The request contains the current `revision`, complete draft `assignments`,
`cluster_id`, optional `leader_hw_id`, `frame` (`ned` or `body`) and `height_mode`.
Height mode is `keep` (retain planned relative heights), `level` (zero relative
heights), or explicit `current` (estimated relative heights from a common PX4 MSL
datum). Current requires both native sampling epochs to confirm every member
armed/airborne and height change within the existing capture-drift confidence bound;
otherwise it rejects with `capture_current_heights_unavailable`. Keep/level do not
acquire this additional requirement and never import measured height differences.
Offsets use Up-positive
vertical values in both NED and Body. Leader replacement reverses the path to the
new root; off-path relay branches and unrelated clusters remain intact.

The response contains `capture_id`, `captured_at_ms`, base `revision`, resulting
`cluster_id`, complete candidate `assignments`, sampled `headings`, frozen
`observations`, temporary projection `reference`, `current_heights_available`,
`current_heights_reason`, `captured_hw_ids`, `reference_hw_ids`,
`unchanged_hw_ids`, and explicit `saved:false`,
`commands_sent:false`. The temporary reference is not a PX4 home or saved show
origin. The browser may rederive candidate roles/frame/heights from these frozen
observations; only explicit Refresh takes new measurements.

`flight_state` is `grounded`, `airborne`, or `mixed`, based on selected aircraft
and required read-only references across both native epochs. Grounded includes an armed aircraft confirmed ON_GROUND;
arming alone is not flight. Airborne requires armed plus IN_AIR throughout.
`recommended_height_mode` is `level` for grounded, `current` for airborne with
Current capability, otherwise `null`. It is UI advice, not an implicit API mutation;
request default `keep` is unchanged for compatibility. The UI initializes from the
recommendation, preserves explicit choices, and requires a choice when none is
recommended. Clients must not use cached live markers to select these defaults.

Acquisition waits for two advancing native sample epochs within a fixed overall
deadline. The portable advanced GCS defaults are
`MDS_SWARM_CAPTURE_ACQUISITION_TIMEOUT_SEC=10`,
`MDS_SWARM_CAPTURE_MAX_SOURCE_AGE_SEC=3` and
`MDS_SWARM_CAPTURE_MAX_SKEW_SEC=2`. These affect Capture only. Identity/boot fences,
activity and stationary geometry checks still apply; delayed or repeated packets
do not extend the deadline.

Each observation contains `planned_up_m` and `current_up_m`. The latter is its
estimated MSL height minus the frozen reference height, not a local-down or
above-home value. `current_heights_available:false` is not a failure of keep/level;
the reason explains why only Current is unavailable. UI labels Geographic and
Leader-relative map to unchanged `ned` and `body` values.

The modal's hollow live markers use the existing `GET /api/v1/fleet/telemetry`
cache, never a second aircraft polling service or a capture result used for saving.
Only explicit Capture/Refresh performs native validation. A viewer/MCP read of
configuration or telemetry does not apply a capture or dispatch a mission.

Typed HTTP 409 failures identify a `code`, actionable `message` and, where
applicable, `hw_id`. Do not partially apply a failed cluster capture or invent
heading/position defaults. Old nodes without native capture evidence need updating.

Capture-derived drafts use existing `PUT /api/v1/config/swarm?commit=false` with
the normal base `revision` and `require_inactive_hw_ids`. This optional precondition
checks affected old/new dependencies and fresh native activity, and serializes
the final save against GCS Smart Swarm Start registration. Unknown or active
aircraft reject without writing; this path does not offer Apply anyway. Normal
intentional active formation edits retain their existing semantics. This local
guard is not a distributed flight reservation.

After uncertain Apply responses, read the canonical resource/revision rather than
resampling or blindly submitting another operation. The retired repository publication
endpoint returns HTTP 410. Project saves use the revision-checked project configuration route. Preview is an operator API; adding
it here does not implicitly expose a new Simurgh/MCP tool or grant flight authority.

See the [illustrated operator workflow](../guides/smart-swarm-field-workflow.md).

#### Runtime and return APIs

`GET /api/v1/swarm/runtime/preview` supplies the saved topology revision,
clusters, runtime mode and advisory per-member telemetry to both operation
surfaces. `POST /api/v1/swarm/runtime/start` takes `cluster_id`, `revision`,
optional `target_hw_ids` and `idempotency_key`; the revision binds the reviewed
layout. Omitted targets default to the full cluster. Explicit targets must be
unique known members of that cluster; the server infers `reference_hw_ids` from
their complete saved upstream chains. References receive no command. Remaining
members are explicit omissions, independent of availability. Legacy
`excluded_hw_ids` remains accepted for dependency-closed subsets, but cannot be
combined with explicit targets. Generic mission-2 requests without a session
still require one complete cluster. Explicit session payloads partition that
cluster into disjoint targets/references/omissions; malformed scope is rejected,
never expanded or silently reparented.

`GET /api/v1/swarm/runtime/preview?cluster_id=1&check_start=true` adds
`start_admissions`, keyed by hardware ID, from bounded parallel node-state
reads for that cluster only. Ordinary background previews perform no node
RPC. The GCS verifies node identity and subtracts its monotonic transit time
from each node's `valid_for_ms`; it does not compare clocks across hosts.
Missing/old-node responses are unknown. This read never arms or reserves.
Repeated `target_hw_ids=2&target_hw_ids=3` parameters review a selected subset.
The response adds `reference_hw_ids` and separate `reference_admissions` for its
read-only sources. Source action ownership alone does not disqualify an active
leader, but native freshness, airborne state, takeover modes and matching live
follow links still apply. Targets must advertise `scoped_start_supported=true`
when references are needed. The startup barrier revalidates sources before
engaging; no reference probes are needed after engagement. Empty references
are omitted from session wire serialization for older full-cluster nodes.
Background previews also provide `observed_at_ms` and `runtime_nodes` keyed by
hardware ID (latest command identity, report, `has_session`, `stale`). This is
journal evidence, not proof of current flight state. A later retry/recovery
cannot be masked by an older cluster session.
All new mission-2 submissions repeat this review before any dispatch. A known
ineligible target returns HTTP 409 with `detail.message`, `start_admissions`
and `dispatched=false`. Idempotent replay lookup happens first, so a lost
receipt can recover its existing command even after aircraft state changes.
Final transactional node admission and the required-role barrier remain
authoritative; a successful review cannot guarantee later acceptance.

`GET /api/v1/commands/lookup?idempotency_key=...` performs read-only receipt
recovery (200 existing `CommandSubmissionReceipt`, 404 absent). It never
creates or dispatches a command. An absent receipt is not proof that an
in-flight request cannot arrive; the UI retains the original identity and
requires fresh review plus explicit confirmation to submit again. Ambiguous
5xx/invalid receipts remain unresolved unless nondispatch is authoritative.

- `POST /api/v1/swarm/runtime/sequential-return`: start or recover an idempotent
  interval-based return queue (202). Body: `target_drone_ids` in dispatch order,
  `delay_sec` (default 10, 1–300 seconds), `idempotency_key`.
- `GET /api/v1/swarm/runtime/sequential-return`: latest queue, or `null`. Optional
  `idempotency_key` queries the matching retained request or returns 404; this
  lookup never submits or resumes an action.
- `GET /api/v1/swarm/runtime/sequential-return/{return_id}`: queue status.
- `POST /api/v1/swarm/runtime/sequential-return/{return_id}/cancel`: cancel
  commands not yet issued; already-issued commands continue.

One queue runs at a time. Reusing a key with different order/delay returns 409.
The queue preserves the explicit recipients. `omitted_follower_ids` reports
tracked followers outside the selection at start and before each RTL.
The advisory neither adds those aircraft nor blocks dispatch. If initial
Hold fails, the status identifies unavailable/rejected targets and reports that
no RTL commands were sent. An uncertain RTL submission is not labelled unsent.
`hold_confirmation.delivery_at_stop` preserves each aircraft’s delivery evidence
when the sequence stopped. Later Hold receipts do not rewrite that result.
The command status `superseded_by` map names newer per-aircraft GCS intent; it
does not prove delivery to an unreachable target or native control transfer.
Hold and per-aircraft RTL use the canonical command lifecycle; their command IDs
are returned in `hold_command_id` and `commands`. Queue states are `holding`,
`dispatching`, `waiting`, `dispatched`, `cancelled`, `interrupted`, `failed`.
`dispatched` means RTL commands started, not landings completed. GCS restarts
never resume pending dispatches. See [operator semantics](../features/smart-swarm.md#sequential-return).

### Swarm Return

- `POST /api/v1/swarm/runtime/swarm-return/preview` reviews ordered `target_drone_ids` for two or more aircraft in a saved cluster including its active leader. The response includes `plan_id`, `leader_hw_id`, `cluster_id`, `revision`, `destination` (`formation_at_leader_launch`), `leader_destination` (latitude, longitude and source `launch_reference`), `phases`, `omitted_follower_ids` and `advisories`. An unavailable maneuver returns 409 with a reason.
- `POST /api/v1/swarm/runtime/swarm-return` starts the reviewed plan (202). Send the same ordered `target_drone_ids`, `plan_id` and an `idempotency_key`. The GCS checks the plan again before starting. An expired review, changed selection or incompatible reuse of a key returns 409.
- `GET /api/v1/swarm/runtime/swarm-return` returns the latest operation or `null`. Use `?idempotency_key=…` for a specific receipt or append `/{return_id}` for status by operation ID. A missing requested receipt returns 404.
- `POST /api/v1/swarm/runtime/swarm-return/{return_id}/cancel` cancels remaining steps without invoking fallback. Issued commands continue.
- `POST /api/v1/swarm/runtime/swarm-return/{return_id}/land-now` ends the current recovery wait. Repeated clicks do not submit another Land.

Preview accepts an optional `layout` of `captured` or `current`. The default is
`captured` when one applied ground capture covers the selected formation.
Otherwise it is `current`. An explicit unavailable capture returns 409. Start
uses the reviewed `plan_id`. Changing the layout or timing requires another preview.

Preview accepts `landing_timing` of `independent` (default) or `best_effort`.
Receipts preserve this choice, `land_lead_ms` and `land_max_wait_ms`. Only a
settled formation with compatible aircraft, current flight identities, fresh
clock evidence and enough guard time can receive a shared `land_target_at_ms`.
The station immediately submits one guarded Land command to the reviewed
recipients. No aircraft waits for other acknowledgments. Land now and recovery expiry skip timing.

`landing_timing_results` maps aircraft IDs to `status` of `independent`,
`on_time` or `late`, with a `reason` when timing was skipped. For a timed
command, the aircraft's terminal report supplies `target_at_ms`, `ready_at_ms`
after SDK discovery and initial control verification, and `invoked_at_ms` for
the native Land call. More than 200 ms after the target counts as `late`.
A missing result means timing is unknown. Timing alone cannot establish
PX4 acceptance, touchdown or disarm.

Preview and operation receipts include `layout`, `captured_available`, known
`flight_ids` by aircraft, and `slots` in recipient order. Each slot contains
`hw_id`, `north_m`, `east_m`, `latitude`, `longitude` and `launch_delta_m`.
Offsets are relative to the leader’s verified arming Home or its recorded
pre-lift fix. A missing individual launch mark gives a null delta. With
Current formation, a missing parent heading can leave a slot unavailable.
The reviewed recipients remain in `target_drone_ids`. Fresh airborne evidence
from the expected controller can fill a missing follower flight ID. A later
observation cannot replace it. Duplicate and out-of-order runtime reports
receive no new slot or recovery window.

During `returning`, only the leader receives a horizontal Precision Move (112)
if outside `radius_m`. Followers keep their active controllers. During
`approaching`, a formation with a valid ground capture uses fixed horizontal
targets for the chosen layout. The station checks clearance between complete
correction segments, including the stationary leader. Unconfirmed geometry or
crossing paths withhold corrections. Projects without capture history keep
tracking the active offsets. Neither case adds a recipient or starts another
movement controller. The path check cannot detect terrain, obstacles or other
traffic. Review `advisories` and clear the landing area.

`arrival_at_ms` records entry into settling. Each selected aircraft needs
two seconds of advancing samples. The station evaluates average horizontal
drift and vertical velocity separately. `waiting_reasons` reports `settling`,
`horizontal_drift`, `vertical_motion`, `outside_slot`, `tracking`, `telemetry`
or `separation` by aircraft. A `guidance_unavailable` advisory and wait reason
identify selected followers whose sessions cannot confirm fixed targets.
The warning adds no wait or recipients. If recovery is needed, `rejoining` uses one
deadline from `recovery_sec` (default 20 seconds). `land_reason` records
`settled`, `deadline` or `land_now`.
`land_requested_at_ms` records the station decision. The aircraft independently
admit and execute native Land (101) in place. Check each outcome. Touchdown
location and timing can differ.

`max_duration_sec` defaults to 600 seconds through landing confirmation.
`commands` records tracked submissions and `landed_hw_ids` requires native
ground and disarm evidence. `aircraft_states` and `message` report individual
outcomes or interruptions. Terminal operation states are `completed`, `stopped`,
`cancelled` and `interrupted`. Historical receipts can also include `fallback`
and `fallback_results`. Readback never dispatches, retries or resumes an operation.
[Operator workflow](../features/smart-swarm.md#swarm-return)

### PX4 Parameters

The PX4 parameter subsystem is a dedicated GCS-orchestrated workflow. The dashboard should talk only to GCS, and GCS fans out to drone-local MAVSDK param access when a fresh snapshot is needed.

The admin project API stores authored parameter profiles in the current project catalog. `GET /api/v1/system/projects/current/parameter-profiles` returns the project, selection generation and a summary of each profile. Append `/{profile_id}` to read a profile and its revision. A `PUT` to that detail URL takes `project_id`, `expected_generation`, `expected_revision` and the typed `profile`. Send revision 0 for creation. A changed project or profile returns HTTP 409 so the operator can review the current copy. Project backups include these profiles. [Individual file and project transfer](../guides/px4-parameter-operator.md#save-or-transfer-a-project-profile)

Current routes:

#### `GET /api/v1/px4-params/policy`
Return the live policy envelope for the subsystem, including:
- documentation base/version configuration
- mutation safety policy
- metadata-source expectations

**Response:**
```json
{
  "subsystem": "px4_params",
  "docs": {
    "provider": "px4_parameter_reference",
    "version": "main",
    "base_url": "https://docs.px4.io/main/en/advanced_config/parameter_reference.html",
    "param_anchor_supported": true
  },
  "metadata": {
    "runtime_values": "mavsdk_param",
    "float_metadata": "component_information",
    "docs_links": "px4_parameter_reference",
    "reboot_required": "component_information"
  },
  "mutations": {
    "require_disarmed": true,
    "supports_batch_apply": true,
    "supports_qgc_import": true,
    "supports_mds_profiles": true,
    "supported_component_ids": [1]
  }
}
```

#### `POST /api/v1/px4-params/snapshots`
Request fresh parameter snapshots from one or more configured drones.

**Request:**
```json
{
  "hw_ids": ["1", "2"],
  "component_id": 1
}
```

**Response:**
```json
{
  "snapshots": [
    {
      "snapshot": {
        "snapshot_id": "px4-params-1-1712659200000",
        "hw_id": "1",
        "component_id": 1,
        "px4_docs_version": "main",
        "total_params": 2,
        "created_at": 1712659200000,
        "stale_after_ms": 60000
      },
      "rows": [
        {
          "component_id": 1,
          "name": "MAV_SYS_ID",
          "value_type": "int",
          "value": 1,
          "writable": true,
          "docs_url": "https://docs.px4.io/main/en/advanced_config/parameter_reference.html#MAV_SYS_ID",
          "short_description": null,
          "long_description": null,
          "unit": null,
          "decimal_places": null,
          "default_value": null,
          "min_value": null,
          "max_value": null,
          "reboot_required": null,
          "metadata_sources": ["vehicle", "px4_docs"]
        }
      ]
    }
  ],
  "errors": [],
  "total_targets": 2,
  "timestamp": 1712659200000
}
```

#### `GET /api/v1/px4-params/snapshots/{snapshot_id}`
Return one stored GCS-managed snapshot envelope.

#### `GET /api/v1/px4-params/snapshots/{snapshot_id}/rows`
Return the row collection for a stored snapshot.

#### `POST /api/v1/px4-params/diff`
Compare a desired parameter set against one stored snapshot and return only the rows that would change by default.

**Request:**
```json
{
  "snapshot_id": "px4-params-1-1712659200000",
  "desired_entries": [
    {
      "component_id": 1,
      "name": "GF_MAX_HOR_DIST",
      "value_type": "float",
      "value": 120.0
    }
  ],
  "include_unchanged": false
}
```

#### `POST /api/v1/px4-params/imports/qgc`
Parse a QGroundControl `.params` file into typed patch entries without writing them.

#### `POST /api/v1/px4-params/imports/mds`
Parse a typed MDS JSON patch payload into patch entries without writing them.

#### `POST /api/v1/px4-params/reviews`
Prepare a read-only, immutable review from fresh per-aircraft values. This does
not write parameters. The response binds aircraft/component/snapshot identity,
exact changed values, source/profile revision and expiry to a review hash.

**Request:**
```json
{
  "hw_ids": ["1", "2"],
  "excluded_hw_ids": [],
  "source": "manual",
  "verify_readback": true,
  "entries": [
    {
      "component_id": 1,
      "name": "GF_MAX_HOR_DIST",
      "value_type": "float",
      "value": 120.0
    }
  ]
}
```

The response includes `review_id`, `review_hash`, `runtime_binding`, `targets`,
`blocked`, `warnings`, `created_at` and `expires_at`. Each target lists its
`changes` with `current_value` and `desired_value`, `unchanged_count`, blockers
and metadata/reboot hints. An unreadable/missing/type-conflicting target is not
silently removed. To exclude aircraft, prepare a new review with the exact
included/excluded IDs. Optional `profile_id` binds a saved profile's contents.

#### `GET /api/v1/px4-params/reviews/{review_id}`
Retrieve the same prepared review. Inspection is not permission to overwrite
changed vehicle values; expected values are rechecked at native execution.

#### `POST /api/v1/px4-params/patch-jobs`
Accept a reviewed operation and return **202 Accepted** with a durable receipt
before any vehicle write. Acceptance does not mean completion or verification.

```json
{
  "review_id": "px4-review-example",
  "review_hash": "the hash returned by preparation",
  "idempotency_key": "client-generated-unique-operation-key"
}
```

Targets and entries cannot be replaced in this submission. Repeating the same
idempotency identity retrieves the same job; reusing it for a different review
conflicts. Relevant value/source/runtime conflicts require a new review.

Legacy `{hw_ids, source, verify_readback, entries}` bodies remain a compatibility
input to this same review/job engine, not a second mutation path. New clients
should prepare explicitly and retain their idempotency key before submitting.
Clients must handle accepted/running receipts rather than assuming the POST
contains a finished batch result.

#### `GET /api/v1/px4-params/patch-jobs/{job_id}`
Return the durable receipt, including `terminal`, job status and per-aircraft
results. Status is `queued`, `running`, `completed`, `partial`, `failed` or
`unknown`; per-entry write/readback evidence determines actual verification.

#### `GET /api/v1/px4-params/patch-jobs/by-idempotency/{idempotency_key}`
Recover the original receipt after a lost POST response, without resubmitting a
new parameter operation. A GCS restart fences interrupted work; it never resumes
possibly delivered writes automatically. Reconciliation establishes current
observations, not proof of a previous write or reboot activation.

Known write/readback results survive a subsequent snapshot refresh failure.
Timeout or missing readback is not fabricated as “no write happened.” Writes may
be partial; restoration requires its own current-value review.

Notes:
- full parameter retrieval happens between GCS and drones, not between dashboard and drones
- docs links are generated from the configured PX4 docs version and parameter anchor
- QGC interoperability is supported through import/export helpers, but MDS keeps its own typed patch format for automation and future MCP use
- metadata such as defaults, min/max limits, decimal hints, and reboot-required flags are best-effort and may be null when PX4 does not expose them through the live vehicle/component-information path
- the current dashboard workspace supports single-drone snapshot inspection/editing plus batch patch dispatch; dashboard clients still do not talk directly to drone APIs

---

### Configuration Management

The older verb-style GCS configuration aliases were retired on 2026-04-03. Use the canonical `/api/v1/config/fleet*` routes below.

#### `GET /api/v1/config/fleet`
Get current drone configuration from config.json.

**Response:**
```json
[
  {
    "hw_id": 1,
    "pos_id": 1,
    "ip": "192.168.1.101",
    "mavlink_port": 14551,
    "serial_port": "/dev/ttyS0",
    "baudrate": 57600
  }
]
```

#### `PUT /api/v1/config/fleet`
Save drone configuration to config.json.

**Request:**
```json
[
  {
    "hw_id": 1,
    "pos_id": 1,
    "ip": "192.168.1.101",
    "mavlink_port": 14551,
    "serial_port": "/dev/ttyS0",
    "baudrate": 57600
  }
]
```

**Response:**
```json
{
  "success": true,
  "message": "Configuration saved successfully",
  "updated_count": 1
}
```

Invalid or non-list JSON payloads now return the shared `422 Validation error`
envelope instead of route-local string errors.

#### `POST /api/v1/config/fleet/validation`
Validate configuration without saving.

**Request:** Same as `PUT /api/v1/config/fleet`

**Response:**
```json
{
  "updated_config": [...],
  "summary": {
    "duplicates_count": 0,
    "missing_trajectories_count": 0,
    "role_swaps_count": 0
  }
}
```

Invalid or non-list JSON payloads now return the shared `422 Validation error`
envelope.

#### `GET /api/v1/config/fleet/trajectory-start-positions`
Get initial positions for all drones from trajectory CSV files.

**Response:**
```json
[
  {
    "hw_id": 1,
    "pos_id": 0,
    "x": 0.0,
    "y": 0.0
  }
]
```

#### `GET /api/v1/config/fleet/trajectory-start-positions/{pos_id}`
Get expected position from a single trajectory CSV file using canonical `x` / `y` naming.

**Response:**
```json
{
  "pos_id": 0,
  "x": 0.0,
  "y": 0.0,
  "source": "Drone 0.csv (first waypoint)"
}
```

The older query-string compatibility route was retired. Use the path-parameter form above.

---

### Telemetry

#### `GET /api/v1/fleet/telemetry`
Canonical fleet telemetry snapshot used by the dashboard and validation tooling.

**Response:**
```json
{
  "telemetry": {
    "1": {
      "pos_id": 1,
      "hw_id": "1",
      "state": 0,
      "mission": 0,
      "last_mission": 0,
      "trigger_time": 0,
      "flight_mode": 65536,
      "base_mode": 81,
      "system_status": 4,
      "is_armed": false,
      "is_ready_to_arm": true,
      "readiness_status": "ready",
      "readiness_summary": "Ready to fly",
      "readiness_checks": [],
      "preflight_blockers": [],
      "preflight_warnings": [],
      "status_messages": [],
      "position_lat": 35.123456,
      "position_long": -120.654321,
      "position_alt": 488.5,
      "altitude_display_m": 18.4,
      "altitude_source": "relative_home",
      "relative_altitude_m": 18.4,
      "baro_altitude_m": 17.9,
      "altitude_report": {
        "display_m": 18.4,
        "source": "relative_home",
        "label": "REL",
        "stale": false,
        "sources": {
          "relative_home": {"valid": true, "value_m": 18.4, "fresh": true, "label": "REL"},
          "absolute_msl": {"valid": true, "value_m": 488.5, "fresh": true, "label": "MSL"},
          "local_ned": {"valid": true, "value_m": 18.2, "fresh": true, "label": "LCL"},
          "baro": {"valid": true, "value_m": 17.9, "fresh": true, "label": "BARO"}
        }
      },
      "global_position_valid": true,
      "global_position_timestamp_ms": 1700000000000,
      "global_position_age_ms": 120,
      "position_source": "global_position_int",
      "position_unavailable_reason": null,
      "distance_to_home_m": 18.4,
      "velocity_north": 0.0,
      "velocity_east": 0.0,
      "velocity_down": 0.0,
      "battery_voltage": 12.6,
      "hdop": 0.8,
      "vdop": 1.1,
      "gps_fix_type": 3,
      "gps_raw_valid": true,
      "gps_raw_timestamp_ms": 1700000000000,
      "gps_raw_age_ms": 120,
      "gps_raw_altitude_m": 488.5,
      "satellites_visible": 12,
      "ip": "192.168.1.101",
      "heartbeat_last_seen": 1700000000000,
      "heartbeat_network_info": {},
      "heartbeat_first_seen": 1699999999000,
      "timestamp": 1700000000000
    }
  },
  "total_drones": 10,
  "online_drones": 8,
  "display_policy": {"stale_sec": 10, "available_sec": 60},
  "timestamp": 1700000000000
}
```

The older GCS HTTP telemetry aliases were retired on 2026-04-03. Use the canonical route above.

`display_policy` is an additive Overview display contract. `stale_sec` is the
heartbeat-age stale cue (`MDS_OVERVIEW_STALE_SEC`, default 10 seconds);
`available_sec` is the heartbeat retention window from the effective canonical
`MDS_PRESENCE_STALE_SEC` presence threshold (default 60 seconds). Both are finite
and positive; the stale cue is capped at the retention window. These fields do
not change telemetry freshness, native armability, readiness or command admission.

`readiness_status`, `readiness_summary`, and `preflight_warnings` describe MDS telemetry observations. `status_messages` provides recent PX4 messages. Takeoff review returns source-labeled operation admission and advisory findings. PX4 arm results arrive through tracked execution.

`gps_raw_valid` describes raw GPS fix evidence. `gps_raw_altitude_m` is raw GPS altitude above MSL from `GPS_RAW_INT`; dashboards may show it as an altitude fallback, but must not use it for map placement. `global_position_valid` describes whether PX4 has published a usable mappable global coordinate. These are intentionally separate: a board can have a 3D GPS fix while `position_lat=0` and `position_long=0` because the estimator has not emitted a valid `GLOBAL_POSITION_INT` yet. Dashboards must not map `0,0,0` as a real aircraft position.

`relative_altitude_m` and the `relative_home` altitude source are nullable until the drone reports `home_position_set=true`. GCS also revalidates legacy node payloads so a pre-home `GLOBAL_POSITION_INT.relative_alt` cannot be mislabeled as home-relative altitude.

`distance_to_home_m` is a nullable horizontal distance from the drone's current valid global position to PX4's authoritative home position; dashboards should show `n/a` until current position is valid and `home_position_set=true`. A companion fallback cache is not authoritative home.

#### `GET /api/v1/fleet/action-readiness`

Read cached, freshness-bounded readiness evidence for 1–100 `target_drone_ids`
query entries (repeat the query parameter for each aircraft). More than 100
entries returns HTTP 422. The response deduplicates IDs in first-requested order;
missing, unavailable or stale telemetry cannot count as ready. The matching
`mds.fleet.action_readiness.read` tool also accepts up to 100 unique IDs.

This read-only check performs no per-aircraft RPC and does not grant command
authority. Configuration, heartbeat and locked telemetry snapshots are acquired
separately; they are not one fleet-wide atomic observation. Native command
admission still rechecks readiness.

---

### Heartbeat

#### `POST /api/v1/fleet/heartbeats`
Receive heartbeat from drone (fire-and-forget).

**Request:**
```json
{
  "pos_id": 0,
  "hw_id": "1",
  "timestamp": 1700000000000,
  "runtime_mode": "real"
}
```

**Response:**
```json
{
  "success": true,
  "message": "Heartbeat received",
  "server_time": 1700000000000
}
```

Mode-fencing notes:

- Nodes should declare `runtime_mode` as `real` or `sitl`.
- GCS rejects missing, invalid, or mode-mismatched heartbeats at
  intake so SITL and real nodes do not contaminate each other's live state.
- A rejected heartbeat still returns `success: true` because the transport
  request itself succeeded; the operator-facing `message` explains that the
  heartbeat was ignored due to runtime-mode mismatch.

#### `GET /api/v1/fleet/heartbeats`
Get heartbeat status for all drones.

**Response:**
```json
{
  "heartbeats": [
    {
      "pos_id": 0,
      "hw_id": "1",
      "runtime_mode": "real",
      "online": true,
      "last_heartbeat": 1700000000000
    }
  ],
  "total_drones": 10,
  "online_count": 8,
  "timestamp": 1700000000000
}
```

#### `POST /api/v1/fleet/node-boot-status`
Receive a best-effort boot/init status report from a drone node before the
normal coordinator heartbeat is available.

This route is intended for field observability only. It lets Fleet Ops show
states such as git sync, runtime reconcile, restart pending, success, or error
while a board is visible on the network but not yet ready in MDS. A boot-status
report never marks a drone online, commandable, or flight-ready; only accepted
mode-matched heartbeats do that.

**Request:**
```json
{
  "hw_id": "2",
  "pos_id": 2,
  "runtime_mode": "real",
  "status": "running",
  "phase": "fetch",
  "message": "Fetching latest repo state",
  "ip": "198.51.100.12"
}
```

**Response:**
```json
{
  "success": true,
  "message": "Node boot status received",
  "node": {
    "hw_id": "2",
    "phase": "fetch",
    "status": "running",
    "timestamp": 1700000000000,
    "first_seen": 1700000000000
  },
  "server_time": 1700000000000
}
```

#### `GET /api/v1/fleet/node-boot-status`
Get the latest boot/init status reports keyed by hardware ID.

Fleet Ops merges this payload with git status and heartbeat state. If a node has
recent boot status but no accepted heartbeat, the UI may show it as
`Initializing`, but it remains offline for command/readiness decisions.

**Response:**
```json
{
  "nodes": {
    "2": {
      "hw_id": "2",
      "runtime_mode": "real",
      "status": "running",
      "phase": "restart",
      "message": "Restarting coordinator after runtime sync",
      "timestamp": 1700000000000,
      "first_seen": 1700000000000
    }
  },
  "timestamp": 1700000000000
}
```

#### `GET /api/v1/fleet/network-status`
Show the latest accepted companion heartbeat per positive reported slot. **Reachable** means the GCS received a heartbeat within the configured live window. The last check uses GCS receipt time. Unseen slots are absent, and packet loss is unknown without an independent measurement. The network-details route retains per-aircraft interface observations.

**Response:**
```json
{
  "network_status": {
    "1": {
      "pos_id": 1,
      "hw_id": "8",
      "ip": "192.168.1.101",
      "reachable": true,
      "last_check": 1700000000000
    }
  },
  "total_drones": 10,
  "reachable_count": 8,
  "timestamp": 1700000000000
}
```

#### `GET /api/v1/fleet/network-details`
Get detailed heartbeat-derived per-drone network metadata.

This route is distinct from `GET /api/v1/fleet/network-status`: it exposes detailed interface metadata gathered from live heartbeats instead of only the higher-level reachability summary.

---

### Origin Management

Canonical origin routes are exposed under `/api/v1/...`.

#### `GET /api/v1/origin`
Get the current station origin. The response includes `X-MDS-Origin-Storage` with the value `files` or `sqlite`, including a 404 for an unset origin. The header identifies the selected backend. A SITL station using either backend may return the packaged default as its source.

**Response:**
```json
{
  "lat": 35.123456,
  "lon": -120.654321,
  "alt": 488.0,
  "timestamp": 1700000000000,
  "source": "manual"
}
```

#### `PUT /api/v1/origin`
Persist a manual origin or atomically derive one from a live drone reference.

**Manual request:**
```json
{
  "method": "manual",
  "lat": 35.123456,
  "lon": -120.654321,
  "alt": 488.0
}
```

`alt` defaults to `0.0` meters MSL when omitted. The server owns the source
label; clients do not submit `alt_source`.

**Drone-reference request:**
```json
{
  "method": "drone_reference",
  "hw_id": "2"
}
```

For a drone reference, the GCS resolves the configured slot, revalidates a
fresh disarmed `GLOBAL_POSITION_INT` sample with absolute MSL altitude, computes
the origin, and persists it as one operation. Validation failure leaves the
saved origin unchanged.

#### `GET /api/v1/origin/bootstrap`
Canonical origin bootstrap payload for runtime consumers that need origin before flight.

**Response:**
```json
{
  "lat": 35.123456,
  "lon": -120.654321,
  "alt": 488.0,
  "timestamp": 1700000000000,
  "source": "manual"
}
```

#### `GET /api/v1/navigation/global-origin`
Get GPS global origin.

**Response:**
```json
{
  "latitude": 35.123456,
  "longitude": -120.654321,
  "altitude": 488.0,
  "has_origin": true
}
```

#### `GET /api/v1/origin/elevation?lat={lat}&lon={lon}`
Get elevation data for coordinates.

**Parameters:**
- `lat` (required): Latitude
- `lon` (required): Longitude

**Response:**
```json
{
  "elevation": 488.0,
  "resolution": "30m"
}
```

#### `GET /api/v1/origin/show-slots`

Returns the station mode and the show slots with finite North/East values in the first row of
the installed processed CSVs. For example, `{"mode":"sitl","position_ids":[2,7]}`.

#### `POST /api/v1/origin/compute`
Preview origin from a configured drone's current position.

The browser supplies the hardware ID. Portable project captures also supply
`station_show_mode` (`sitl` or `real`) to require the matching installed station show.
The GCS resolves slot ownership and authoritative telemetry. A raw 3D receiver fix
without a valid PX4 global position is rejected.

**Request:**
```json
{
  "hw_id": "2"
}
```

**Response:**
```json
{
  "status": "success",
  "origin": {
    "lat": 35.123456,
    "lon": -120.654321,
    "alt": 488.0,
    "source": "drone_global_position_msl"
  },
  "reference": {
    "hw_id": "2",
    "pos_id": 2,
    "latitude": 35.1234,
    "longitude": -120.6543,
    "altitude_msl": 488.0,
    "position_source": "global_position_int",
    "position_timestamp_ms": 1785859200000,
    "position_age_ms": 800,
    "gps_fix_type": 3
  },
  "reference_max_age_ms": 15000,
  "intended_offset": {
    "north_m": -5.0,
    "east_m": -2.5
  }
}
```

Operational reference failures return `409` with a typed `detail.code` and an
operator-facing `detail.message`. Unknown hardware or missing trajectory return
`404`; malformed requests return the shared `422` validation envelope.

#### `GET /api/v1/origin/deviations`
Calculate position deviations for all drones. Only fresh, valid PX4 global
positions are compared; invalid or stale samples are reported as
`no_telemetry` rather than being treated as coordinates.

**Response:**
```json
{
  "status": "success",
  "origin": {...},
  "deviations": {
    "1": {
      "hw_id": "1",
      "pos_id": 0,
      "expected": {...},
      "current": {...},
      "deviation": {
        "horizontal": 1.23,
        "within_threshold": true
      },
      "status": "ok"
    }
  },
  "summary": {
    "total_drones": 10,
    "online": 8,
    "within_threshold": 7,
    "average_deviation": 1.45
  }
}
```

#### `GET /api/v1/origin/launch-positions?heading={degrees}&format={json|csv|kml}`
Calculate GPS coordinates for each drone's desired launch position.

**Parameters:**
- `heading` (optional): Formation heading (0-359 degrees, default: 0)
- `format` (optional): Output format (json, csv, kml, default: json)

`heading` is applied before GPS projection. JSON returns the rotated `north` / `east` offsets plus the original trajectory offsets for auditability. `format=csv` and `format=kml` return downloadable attachments.

**Response:**
```json
{
  "origin": {...},
  "positions": [
    {
      "pos_id": 0,
      "hw_id": "1",
      "latitude": 35.123456,
      "longitude": -120.654321,
      "north": 0.0,
      "east": 0.0,
      "trajectory_north": 0.0,
      "trajectory_east": 0.0
    }
  ],
  "total_drones": 10,
  "heading": 0.0
}
```

---

### Show Management

The show domain now exposes canonical v1 routes grouped by workflow:

- standard SkyBrush ZIP import / processing under `/api/v1/shows/skybrush/*`
- custom per-drone local replay CSV import under `/api/v1/shows/custom/*`

The older verb-style show-management aliases were retired on 2026-04-03. Use the canonical routes below.

The dashboard's canonical operator surface is `/drone-show`. The legacy
`/drone-show-design` and `/manage-drone-show` browser paths are compatibility
aliases only; they do not represent separate show state.

On a SQLite station, request `GET /api/v1/shows/skybrush/workspace?view=design` to review the current project show. Project review uses the existing project administrator authorization. The response identifies the project, workspace generation and show revision. To save, post the selected file as multipart data with `project_id`, `expected_workspace_generation` and `expected_revision` (use 0 for a first show). A missing precondition returns 428. A changed project or show returns 409. A successful receipt includes `operational_adoption=false`.

Both project show import routes check project access before accepting a multipart file. Each GCS worker accepts one of these uploads at a time. A second upload returns 429 and a stalled upload returns 408 after 90 seconds without a body chunk. An oversized request returns 413.

To download an artifact from the reviewed revision, request `archives/source`, `archives/raw`, `archives/processed` or `plots/{filename}` under `/api/v1/shows/skybrush/` with `view=design`, `project_id` and `show_revision`. The source archive preserves the original ZIP bytes. The workspace without a view parameter reads the station package used by Operate. On a file-backed station the design workspace identifies its source as `station`. [Operator workflow](../features/drone-show.md#save-or-restore-a-standard-project-show)

#### `POST /api/v1/shows/skybrush/import`
Import and process drone show files (multipart file upload).

**Request:**
- Content-Type: `multipart/form-data`
- Field: `file` (ZIP file containing show CSVs)

**Response:**
```json
{
  "success": true,
  "message": "Show imported and processed successfully",
  "show_name": "show.zip",
  "files_processed": 10,
  "drones_configured": 10,
  "raw_files_found": 10,
  "plots_generated": 11,
  "warnings": [],
  "next_steps": [
    "Review launch positions and origin in Mission Config.",
    "Confirm telemetry and readiness in Overview before launch."
  ],
  "git_info": null
}
```

#### `GET /api/v1/shows/skybrush`
Get show metadata (drone count, duration, altitude).

**Response:**
```json
{
  "drone_count": 10,
  "duration_ms": 120000,
  "duration_minutes": 2,
  "duration_seconds": 0,
  "max_altitude": 50.0
}
```

#### `GET /api/v1/shows/skybrush/workspace`
Return the non-mutating aggregate used by the Drone Show Design / Setup tab.
It combines package metadata, cached metrics, safety and trajectory validation,
available plots, and a server timestamp. Missing optional analysis is reported
as unavailable; this route never imports, recalculates, deploys, or commands a
show.

#### `GET /api/v1/shows/operation/status`
Return the non-mutating live projection used by the Drone Show Operate tab.
The response includes the latest show/recovery command phase, progress summary,
target hardware IDs, operation kind, telemetry age/freshness, armed state, and
battery percentage. It derives state from the command tracker and does not
create or alter commands.

The optional `mission_type=1` (SkyBrush) or `mission_type=3` (Custom CSV)
query filters the recorded show/recovery history for its owning workspace.
Omitting it preserves the combined projection. Other values are rejected.
The fleet inventory is not changed by this history filter.

Example shape:
```json
{
  "state": "active",
  "phase": "executing",
  "progress_percent": 0,
  "operation_kind": "show",
  "target_drone_ids": ["1", "2"],
  "fleet": [
    {"hw_id": "1", "telemetry_age_ms": 420, "telemetry_fresh": true, "armed": true}
  ]
}
```

#### `GET /api/v1/shows/skybrush/installation` and `POST /api/v1/shows/skybrush/installation`

An administrator can compare the current project, station and previous packages. The review includes each package’s slot count, duration in milliseconds, metrics availability and full content revision. A source filename and SHA-256 are available for a saved original ZIP. On older stations either can be null.

Confirm with `action` (`install` or `rollback`) and the exact `project_id`, `workspace_generation`, `show_revision` and `station_revision` from the review, including null values. Success returns the new review. A changed review or incomplete legacy slot set returns 409. If the reply is lost, read the current review before another action. A station may roll back to an empty selection. Project transfers and the Custom Show copy are independent of this selection.

Station workspace responses include `package.content_revision` after the first install. Station plot URLs accept the `revision` from the plot list and return 409 if the current selection has changed. Installed packages serve their saved metrics. A package without metrics reports an unavailable snapshot.

#### `GET /api/v1/shows/skybrush/archives/source`

An administrator can download the exact original ZIP of an installed project package. A station without the original archive returns 404.

#### `GET /api/v1/shows/skybrush/archives/raw`
Download raw show files as ZIP.

**Response:** ZIP file download

#### `GET /api/v1/shows/skybrush/archives/processed`
Download processed show files as ZIP.

**Response:** ZIP file download

#### `GET /api/v1/shows/custom`
Get metadata for the active custom replay CSV. A valid CSV supplies `path_count` (one). The dashboard uses `elapsed_duration_sec`, `max_height_above_start_m`, `max_distance_from_start_m` (three-dimensional displacement) and `max_speed_m_s` (provided velocity vector magnitude). The first sample is the time and position reference. Fields without a reliable value may be null. A single path cannot supply the fleet size or minimum pair separation. Existing `duration_sec` and `max_altitude` retain their older time and coordinate references.

`sha256` is the current GCS CSV fingerprint for operator review. It is not a
drone-side package receipt or a binding that guarantees the installed file on
every aircraft. The field is absent/null when no active file is available.

**Response:**
```json
{
  "exists": true,
  "filename": "active.csv",
  "row_count": 240,
  "duration_sec": 120.0,
  "max_altitude": 35.0,
  "preview_exists": true,
  "preview_themes": {"light": true, "dark": true},
  "execution_mode": "local per-drone replay",
  "required_columns": ["t", "px", "py", "pz", "vx", "vy", "vz", "ax", "ay", "az", "yaw", "mode"]
}
```

Add `?view=design` to read the Custom Show in the selected project on a SQLite station. This view returns `source`, `project_id`, `workspace_generation` and `show_revision`. An empty project path returns `exists=false` and a null revision. Project design and artifact reads use the same administrator authorization as standard shows. On a file-backed station the design view returns `source=station`.

#### `GET /api/v1/shows/custom/installation` and `POST /api/v1/shows/custom/installation`

An administrator on a managed station can review the project, installed and previous Custom Show packages. Each available package reports its filename, elapsed duration in seconds and CSV SHA-256. `matches` also compares both preview files. `can_rollback=true` with `previous=null` offers a return to the original empty station.

To confirm, send `action` (`install` or `rollback`) and the exact `project_id`, `workspace_generation`, `show_revision` and `station_revision` from the review. Include null values when present. The response is the updated review. A stale selection or unavailable action returns 409. If the response is lost, read the review again before deciding whether to submit another change. Station metadata and previews read the installed package after restart.

#### `GET /api/v1/shows/custom/source`

Download the original project CSV using `view=design`, `project_id` and `show_revision` from the review. The attachment preserves the original filename and bytes. A changed revision returns 409. The source is available when a project CSV has been saved.

#### `POST /api/v1/shows/custom/import`

On a SQLite station, use `?view=design` and provide the multipart `file`, `project_id`, `expected_workspace_generation` and `expected_revision` (0 for a first save). The server parses the CSV, renders both previews and saves the reviewed revision. The receipt identifies the project, generation, new revision, source SHA-256 and `operational_adoption=false`. Missing review fields return 428, and concurrent project or path changes return 409. The portable format accepts up to 250,000 samples, 65,536 characters per CSV record and 16 MiB per artifact. Rendering large paths can take several seconds. When another show import or preview is processing in the server worker, HTTP 429 lets the editor keep its selected file and retry.

On a file-backed station the existing upload validates the CSV and replaces the installed station file. Its request and response are shown below.

**Request:**
- Content-Type: `multipart/form-data`
- Field: `file` (CSV file using the custom-show protocol columns)

**Response:**
```json
{
  "success": true,
  "message": "Custom CSV validated and activated successfully",
  "filename": "custom_show.csv",
  "stored_as": "active.csv",
  "row_count": 240,
  "duration_sec": 120.0,
  "max_altitude": 35.0,
  "preview_generated": true,
  "warnings": [],
  "next_steps": [
    "Review the generated preview and confirm the path is correct.",
    "Remember: every drone will execute the same CSV in its own local launch frame.",
    "Use Mission Config and Overview to confirm spacing and readiness before launch."
  ],
  "git_info": null
}
```

#### `GET /api/v1/shows/skybrush/plots`
Get list of all show plot images.

**Response:**
```json
{
  "filenames": ["combined_drone_paths.jpg", "drone_1_path.jpg"],
  "variants": {
    "combined_drone_paths.jpg": {"light": "combined_drone_paths.jpg", "dark": "combined_drone_paths_dark.jpg"},
    "drone_1_path.jpg": {"light": "drone_1_path.jpg", "dark": "drone_1_path_dark.jpg"}
  },
  "revision": "1793188800000000000",
  "uploadTime": "Fri Nov 22 12:00:00 2025"
}
```

If the plots directory does not exist yet, the response is an empty list with `"uploadTime": "unknown"` instead of creating the directory as a side effect.

`filenames` contains one entry per view, not one per theme. `variants` maps
those entries to available theme assets; older packages can have only a light
asset. Include `revision` in the image query string to invalidate cached images
after regeneration. The workspace API embeds this same manifest.

#### `GET /api/v1/shows/skybrush/plots/{filename}`
Get specific show plot image.

**Response:** JPG image file

The server now rejects path traversal attempts and only serves files inside the configured show-plots directory.

#### `GET /api/v1/shows/custom/preview`
Get the custom drone show trajectory plot image. Optional `theme=light|dark`
defaults to `light` for existing clients. For a saved project preview, also pass `view=design`, `project_id` and `show_revision` from its design review. An outdated project selection returns 409. Missing station variants return 404. Invalid themes return 422.

**Response:** PNG image file

#### `POST /api/v1/shows/custom/preview`
Explicitly regenerate both theme variants from the active CSV. This image-only
maintenance write does not import, sync or modify the CSV, issue an aircraft
command, or change its SHA-256 identity. No request body is required. It uses
the normal authenticated write boundary; it is not a callable Simurgh tool.
Returns 404 if no active CSV exists, or a validation error for invalid CSV data. Project previews are created with the project revision. A project-scoped regeneration request returns 409. An installed package also returns 409 and sets `preview_regeneration_available=false` in station metadata. Its previews travel with the CSV.

```json
{"success": true, "preview_generated": true, "preview_themes": {"light": true, "dark": true}}
```

#### `GET /api/v1/shows/skybrush/metrics`
Retrieve comprehensive trajectory analysis metrics.

**Response:**
```json
{
  "safety_metrics": {...},
  "performance_metrics": {...},
  "formation_metrics": {...}
}
```

#### `GET /api/v1/shows/skybrush/metrics/snapshot`
Read the current cached comprehensive trajectory metrics snapshot without recalculating or writing metrics files. Use this route for MCP/read-only inspections.

**Response with current cache:**
```json
{
  "available": true,
  "snapshot_only": true,
  "cache_current": true,
  "metrics": {
    "safety_metrics": {...},
    "performance_metrics": {...},
    "formation_metrics": {...}
  }
}
```

**Response when no current cache exists:**
```json
{
  "available": false,
  "snapshot_only": true,
  "cache_current": false,
  "detail": "No current cached SkyBrush metrics snapshot is available..."
}
```

The legacy `GET /api/v1/shows/skybrush/metrics` route may refresh cached metrics and is therefore not exposed as a read-only MCP tool.

#### `GET /api/v1/shows/skybrush/safety-report`
Get detailed safety analysis report.

**Response:**
```json
{
  "safety_analysis": {...},
  "recommendations": [
    "Maintain minimum 2m separation between drones"
  ]
}
```

#### `GET /api/v1/shows/skybrush/validation`
Get the current validation snapshot for the processed show package.

**Response:**
```json
{
  "validation_status": "PASS",
  "issues": [],
  "findings": [],
  "metrics_summary": {...}
}
```

`findings` adds operator-facing `severity`, `title`, `detail` and optional
separation `evidence` (position IDs, distance in meters, time in seconds).
Normal zero-level launch/landing samples produce no warning. The historical
`min_ground_clearance_m` statistic is height relative to the show origin, not
terrain clearance, and does not determine validation severity. Separation
violations and unexplained unsafe results remain `FAIL`; unavailable analysis
is `UNKNOWN`. UI, cached workspace validation and optional agent read tools share the
same assessment function. This analysis is not a flight-safety certification.

#### `POST /api/v1/shows/skybrush/deployments`
This retired endpoint returns HTTP 410. Show import stores its validated files on this station. Device deployment requires a separate delivery and readback workflow.

---

### Swarm Management

The older verb-style GCS swarm configuration aliases were retired on 2026-04-03. Use the canonical `/api/v1/config/swarm*` routes below.

#### `GET /api/v1/config/swarm`
Get the canonical swarm configuration resource.

The response includes an `ETag` derived from the existing normalized formation
revision and `Cache-Control: no-cache`. `If-None-Match` supports weak validators,
multiple validators and `*`; a match returns `304` without a body.

#### `GET /api/v1/swarm/observation`

Optional machine read for the [one-hop leader relay](../features/smart-swarm.md#optional-leader-observation-relay).
The station forwards a single authenticated read to the approved leader.
It never forwards the caller's bearer token. A fresh nonce, follower session,
formation and connection revision are bound to the request. The follower
checks independent HMAC-SHA256 proofs from the leader and station against
the same response bytes. No project data, cached dashboard position, command
or user-selected URL is accepted. With no grant file, the handler returns 404.
Invalid or replayed requests return 403. A busy grant returns 429 and an
unavailable leader returns 503.

A follower's `link_observation` includes the last accepted `connection_path`
(`preferred`, `backup`, `gcs` or `peer`), optional `relay_hw_id` and
`path_changed_at_ms`. Relayed samples report `transport: http-relay`.
The position and heading ages remain independent of relay receipt time.

#### `WS /ws/swarm-config`

Read-only formation watch, authorized through the existing WebSocket auth path.
Node clients supply the existing bearer header; no new credential mode is added.
Dashboard-only login preserves the existing machine HTTP resource's trusted-network
access. Enabling full API authentication requires credentials for both HTTP and
the watch; ordinary dashboard WebSockets retain their existing login requirement.
On connection and after a change, messages use `type: swarm_config` with the
complete canonical resource under `data` (`version`, `revision`, `assignments`).
The assignments array is nonempty and normalized. Heartbeat messages use
`{"type":"heartbeat"}` at idle intervals of 15 seconds. Delivery is latest-state,
not an event log: reconnect obtains a current snapshot. Slow clients are
disconnected after a 5-second send timeout. Existing runtime reports, rather
than transport receipt, determine effective installation. No handover commands
are carried on this stream. Existing HTTP/MCP read tools remain authoritative
and need no streaming adapter.

#### Canonical formation resource

**Response:**
```json
{
  "version": 1,
  "assignments": [
    {
      "hw_id": 1,
      "follow": 0,
      "offset_x": 0,
      "offset_y": 0,
      "offset_z": 0,
      "frame": "ned"
    }
  ]
}
```

#### `PUT /api/v1/config/swarm?commit={true|false}`
Save the canonical swarm configuration resource.

Design editors pass the `revision` returned by GET. A stale revision returns
409 before writing. Revision-aware writes also accept
`acknowledged_unavailable_hw_ids` (string IDs): when changed aircraft are not
reachable, 409 detail has `code=unavailable_confirmation_required` and the
exact `unavailable_hw_ids` to review and explicitly confirm. This is best-effort
configuration application, not a simultaneous network transaction. Offline
aircraft may consume the new canonical configuration when they reconnect.
The legacy revision-less PUT remains compatible during rollout; new editors
must not omit the revision to bypass conflict or reachability review.

`application` in the response describes node readback separately from the GCS
save. New edits are rejected with `formation_apply_pending` while a reachable
active node has not confirmed the current configuration. Stop/Hold remains an
independent operation and application never arms, starts, or resumes a swarm.

#### `GET /api/v1/config/swarm/status`

Returns `revision`, `unavailable_hw_ids`, and per-aircraft `nodes` with `hw_id`,
`status`, `active`, `phase`, `received_revision`, and `applied_revision`.
Statuses are `applied`, `pending`, `not_reachable`, or `inactive`. Applied means
fresh authenticated evidence that the running controller installed its role,
offsets and frame; it does **not** mean formation arrival or guaranteed clearance.
Older nodes without effective-configuration evidence remain pending. Inactive
aircraft use the saved formation on their next explicit Start; they are not
silently engaged by Apply.

`update_pending` distinguishes an unresolved later Apply from the session's
confirmed startup revision. Older nodes can accept a first edit from their
confirmed startup layout without being falsely marked Applied; subsequent
unconfirmed changes require controller readback or ending the active swarm.
Deploy the GCS before nodes that send the optional authenticated
`applied_revision` report field.

#### `POST /api/v1/config/swarm/publish`

This retired endpoint returns HTTP 410. Saving a project formation uses its revision-checked project configuration endpoint. Applying writes the station formation.

#### PUT request and response

Older clients can continue sending the `commit` query parameter. All values save the applied station formation without Git.

**Request:**
```json
{
  "version": 1,
  "assignments": [
    {
      "hw_id": 1,
      "follow": 0,
      "offset_x": 0,
      "offset_y": 0,
      "offset_z": 0,
      "frame": "ned"
    }
  ]
}
```

**Response:**
```json
{
  "status": "success",
  "message": "Swarm configuration saved successfully",
  "config": {
    "version": 1,
    "assignments": [
      {
        "hw_id": 1,
        "follow": 0,
        "offset_x": 0,
        "offset_y": 0,
        "offset_z": 0,
        "frame": "ned"
      }
    ]
  }
}
```

The canonical response returns the normalized assignment resource, including the
defaulted offset fields and frame for each assignment.

#### `PATCH /api/v1/config/swarm/assignments/{hw_id}`

Revision-aware clients may include `revision` and
`acknowledged_unavailable_hw_ids`, as with PUT. A stale revision returns `409`
without saving; receipt metadata is never written into an aircraft assignment.
Legacy payloads remain accepted during rollout. Both paths use the same atomic
canonical persistence and watch notification boundary.
Patch a saved swarm assignment for one hardware drone.

This is the canonical replacement for the older leader-only naming. The live
contract can update `follow`, `offset_x`, `offset_y`, `offset_z`, and `frame`
together for a single saved assignment.

**Request:**
```json
{
  "follow": 1,
  "offset_x": 2.5,
  "offset_y": 0.0,
  "offset_z": 0.0,
  "frame": "body"
}
```

The `hw_id` path parameter owns the target resource. The request body no longer
accepts a second `hw_id` field.
Omitting `follow` preserves the existing parent; an offset-only patch never
promotes the aircraft to independent leader.

**Response:**
```json
{
  "status": "success",
  "message": "Swarm assignment updated",
  "assignment": {
    "hw_id": 2,
    "follow": 1,
    "offset_x": 2.5,
    "offset_y": 0.0,
    "offset_z": 0.0,
    "frame": "body"
  }
}
```

#### `GET /api/v1/swarm-trajectories/leaders`
Get top leaders from this mission's Formation snapshot, not editable live
Smart Swarm roles. Before the snapshot is saved, reads expose the initial live
layout as a draft without writing it.

**Response:**
```json
{
  "success": true,
  "leaders": [1, 5],
  "hierarchies": {"1": 2, "5": 1},
  "follower_details": {"1": [2, 3], "5": [6]},
  "uploaded_leaders": [1],
  "simulation_mode": true
}
```

#### `POST /api/v1/swarm-trajectories/upload/{leader_id}`
Upload CSV trajectory for specific leader.

**Parameters:**
- `leader_id`: Leader drone ID

**Request:**
- Content-Type: `multipart/form-data`
- Field: `file` (CSV trajectory file)

**Response:**
```json
{
  "success": true,
  "message": "Drone 1 trajectory uploaded successfully",
  "filepath": "/path/to/Drone 1.csv"
}
```

#### `POST /api/v1/swarm-trajectories/process`
Smart processing with automatic change detection.

**Request:**
```json
{
  "force_clear": false,
  "auto_reload": true
}
```

**Response:**
```json
{
  "success": true,
  "outcome": "partial",
  "message": "Processed 2/4 drones (1 leaders, 1 followers). Some clusters still need attention before launch.",
  "processed_drones": 2,
  "processed_drone_list": [1, 2],
  "expected_drone_list": [1, 2, 5, 6],
  "skipped_drone_ids": [5, 6],
  "missing_leaders": [5],
  "auto_reloaded": [1],
  "statistics": {
    "leaders": 1,
    "followers": 1,
    "errors": 0
  }
}
```

The dashboard now prefers the asynchronous job API for operator-facing
processing so the UI can show phase/progress/cancel state instead of waiting on
one long request. Keep this synchronous endpoint for compatibility and simple
automation, but do not build new UI flows that can spin indefinitely on it.

#### `POST /api/v1/swarm-trajectories/process/jobs`
Create an asynchronous processing job.

**Request:**
```json
{
  "force_clear": false,
  "auto_reload": true
}
```

**Response:**
```json
{
  "success": true,
  "job_id": "swarm-process-abc123",
  "status": "queued",
  "phase": "queued",
  "progress": 0,
  "message": "Processing job queued",
  "result": null,
  "error": null
}
```

#### `GET /api/v1/swarm-trajectories/process/jobs/{job_id}`
Read processing job state. Terminal states are `succeeded`, `failed`,
`canceled`, and `expired`.

#### `POST /api/v1/swarm-trajectories/process/jobs/{job_id}/cancel`
Request cancellation. If the underlying processor is already in a non-
interruptible operation, the job response reports the safe terminal state and
message instead of pretending cancellation stopped work immediately.

#### `GET /api/v1/swarm-trajectories/status`
Get current processing status and file counts.

`leader_count` and `follower_count` count processed aircraft assigned in the
current mission formation. Optional `unassigned_processed_drones` lists retained
output IDs without a current assignment; these are files, not extra followers.
The read-only preview may expose their paths for explicit inspection without
adding them to the mission or deleting them.

**Response:**
```json
{
  "success": true,
  "status": {
    "raw_trajectories": 1,
    "processed_trajectories": 2,
    "generated_plots": 0,
    "has_results": true,
    "expected_top_leaders": [1, 5],
    "uploaded_leaders": [1],
    "missing_uploaded_leaders": [5],
    "orphan_uploaded_leaders": [],
    "cluster_summary": {
      "cluster_count": 2,
      "ready_cluster_count": 0,
      "needs_processing_cluster_count": 0,
      "missing_upload_cluster_count": 1,
      "partial_output_cluster_count": 1,
      "processed_cluster_count": 1,
      "all_clusters_ready": false,
      "overall_state": "partial"
    },
    "clusters": [
      {
        "leader_id": 1,
        "state": "partial_outputs",
        "leader_uploaded": true,
        "leader_processed": true,
        "expected_drone_count": 3,
        "processed_drone_count": 2,
        "missing_follower_ids": [3]
      }
    ]
  }
}
```

#### `GET /api/v1/swarm-trajectories/validate`
Validate the active processed package for commit/transfer/launch review.

**Response:**
```json
{
  "success": true,
  "ready": false,
  "state": "blocked",
  "blockers": [
    {
      "code": "missing_leader_upload",
      "severity": "blocked",
      "message": "Leader 5 has no uploaded route."
    }
  ],
  "warnings": [],
  "advisories": [],
  "processed_drone_ids": [1, 2],
  "expected_drone_ids": [1, 2, 5, 6],
  "missing_drone_ids": [5, 6]
}
```

#### `GET /api/v1/swarm-trajectories/preview`
Return downsampled processed paths and cluster relationships for map preview.
Optional query: `max_points_per_drone` between `10` and `2000`.

#### `POST /api/v1/swarm-trajectories/elevation/batch`
Resolve terrain/elevation for waypoint authoring. Each result reports whether
terrain was available; clients must not silently use a guessed elevation for
AGL waypoint storage.

**Request:**
```json
{
  "points": [
    {"lat": 35.0, "lng": 51.0}
  ]
}
```

#### `GET /api/v1/swarm-trajectories/policy`
Get the operator-facing trajectory planner envelope sourced from backend `Params`.

**Response:**
```json
{
  "success": true,
  "policy": {
    "altitude": {
      "default_msl": 100.0,
      "default_target_agl": 100.0,
      "min_msl": 1.0,
      "max_msl": 10000.0
    },
    "speed": {
      "default_preferred": 8.0,
      "min_preferred": 0.5,
      "optimal_max": 12.0,
      "absolute_max": 20.0
    },
    "timing": {
      "default_route_entry_delay_s": 10.0,
      "default_fallback_leg_duration_s": 10.0,
      "derived_time_step_s": 0.1
    },
    "terrain": {
      "min_safe_clearance_m": 50.0,
      "default_safe_clearance_m": 100.0
    }
  }
}
```

Use this endpoint as the frontend source of truth for Swarm Trajectory planner defaults and operator envelopes instead of maintaining a separate hardcoded policy table.

Additional active Swarm Trajectory endpoints:

- `GET /api/v1/swarm-trajectories/workspace`: typed aggregate package review,
  preview, independent formation and reviewed launch identity.
- `GET /api/v1/swarm-trajectories/operation`: command-tracker and fleet-presence
  projection, including command-scoped aircraft trajectory reports. Commanded
  route time is not measured tracking accuracy.
- `GET|PUT /api/v1/swarm-trajectories/formation`: read/save the mission-owned
  snapshot. PUT carries `assignments` and the previous `revision`; stale revisions
  return 409. Reads never create a snapshot or change live Smart Swarm roles.
- Package-mutating requests reject active tracked Mission 4 runs. Processing-job
  `progress_percent` may be null; use phase/status rather than inventing a percent.

Mission 4 command submission rechecks package readiness and attaches a typed
`swarm_trajectory` identity containing `revision` and a `files` mapping from
hardware ID to lowercase SHA-256 digest. A caller may provide its reviewed
identity; submission rejects it if it differs from the current package. Nodes
verify their generated file before arming. This field is invalid for other
missions. It does not replace PX4 readiness or certify trajectory clearance.

Mission 4 is ground-start only: FleetRPC and the node prepare/commit boundaries
require current mission-specific native Disarmed + On-ground admission, not a
generic ready-health response. Update GCS and nodes together; old nodes without
this evidence cannot authorize a ground-start trajectory mission.

- `GET /api/v1/swarm-trajectories/recommendation`
- `POST /api/v1/swarm-trajectories/process/jobs`
- `GET /api/v1/swarm-trajectories/process/jobs/{job_id}`
- `POST /api/v1/swarm-trajectories/process/jobs/{job_id}/cancel`
- `GET /api/v1/swarm-trajectories/validate`
- `GET /api/v1/swarm-trajectories/preview`
- `POST /api/v1/swarm-trajectories/elevation/batch`
- `POST /api/v1/swarm-trajectories/clear`
- `POST /api/v1/swarm-trajectories/clear-leader/{leader_id}`
- `DELETE /api/v1/swarm-trajectories/remove/{leader_id}`
- `POST /api/v1/swarm-trajectories/clear-drone/{drone_id}`
- `GET /api/v1/swarm-trajectories/download-cluster-kml/{leader_id}`
- `POST /api/v1/swarm-trajectories/commit` (retired, HTTP 410)

The older versionless `/api/swarm/...` compatibility routes for this domain are retired.

Swarm Trajectory failures now use the same shared error envelope as the rest of
the GCS HTTP surface. A legacy repository `commit` request receives HTTP 410
with an explanation that generation already stores outputs on this station.

The active Swarm Trajectory success surfaces are now typed in the GCS schema
layer as well, so `/docs` and `/openapi.json` expose the current contract for:

- `GET /api/v1/swarm-trajectories/leaders`
- `GET /api/v1/swarm-trajectories/recommendation`
- `GET /api/v1/swarm-trajectories/status`
- `GET /api/v1/swarm-trajectories/validate`
- `GET /api/v1/swarm-trajectories/preview`
- `POST /api/v1/swarm-trajectories/elevation/batch`
- `GET /api/v1/swarm-trajectories/policy`
- `POST /api/v1/swarm-trajectories/process`
- `POST /api/v1/swarm-trajectories/process/jobs`
- `GET /api/v1/swarm-trajectories/process/jobs/{job_id}`
- `POST /api/v1/swarm-trajectories/process/jobs/{job_id}/cancel`
- `POST /api/v1/swarm-trajectories/clear-processed`
- `POST /api/v1/swarm-trajectories/clear`
- `POST /api/v1/swarm-trajectories/clear-leader/{leader_id}`
- `DELETE /api/v1/swarm-trajectories/remove/{leader_id}`
- `POST /api/v1/swarm-trajectories/clear-drone/{drone_id}`

`process` accepts an optional typed JSON body. Schema/body
violations use the standard shared `422 Validation error` envelope instead of
custom route-local parsing behavior.

#### `POST /api/v1/swarm-trajectories/clear-processed`
Explicitly clear all processed data and plots.

**Response:**
```json
{
  "success": true,
  "message": "Processed data cleared"
}
```

---

### Command Execution

#### `POST /api/v1/commands`
Create tracked command work and return an immutable HTTP `202` receipt. The
receipt proves only that GCS tracking exists; readiness, delivery, ACK,
execution, and terminal outcome remain authoritative at the returned
`tracking_url`.

**Request:**
```json
{
  "mission_type": 10,
  "trigger_time": 0,
  "idempotency_key": "launch-wave-001",
  "target_drone_ids": ["1", "2"],
  "operator_label": "Launch all",
  "takeoff_altitude": 10
}
```

**Response:**
```json
{
  "accepted_for_tracking": true,
  "command_id": "5c6c136a-0ea2-41ba-a00f-0e632c3c4418",
  "idempotency_key": "launch-wave-001",
  "replayed": false,
  "mission_type": 10,
  "mission_name": "TAKE_OFF",
  "target_drones": ["1", "2"],
  "tracking_url": "/api/v1/commands/5c6c136a-0ea2-41ba-a00f-0e632c3c4418",
  "message": "Command accepted for tracked preparation. Monitor the tracking URL for readiness, dispatch, execution, and terminal outcome.",
  "timestamp": 1700000000000
}
```

Important semantics:
- `accepted_for_tracking=true` does **not** mean a drone accepted or executed the command.
- canonical request fields are `mission_type`, `trigger_time`, `idempotency_key`, `operator_label`, and either non-empty `target_drone_ids` or explicit `target_scope="all"`.
- `idempotency_key` is the canonical replay-safe client key. Repeating the same submission with the same `idempotency_key` and the same normalized payload returns the existing `command_id` with `replayed=true` instead of creating or dispatching a second command.
- the HTTP `202` identity, idempotency binding, deadline, and per-target evidence are committed to the host-local command journal before they are exposed as authoritative state.
- reusing the same `idempotency_key` with a different normalized payload fails with `409 Conflict`.
- legacy aliases are rejected at this executable boundary; first-party callers and integrations use only canonical snake_case fields.
- `target_drone_ids` contains hardware identities only. Position/trajectory slots are not command addresses.
- omitted/empty targets never broaden to the fleet. Use `target_scope="all"` deliberately for whole-fleet dispatch.
- malformed JSON, non-object bodies, invalid/duplicate target arrays, unknown hardware IDs, and ambiguous target selection fail before any drone dispatch.
- launch-from-ground missions enter a tracked preparation phase. Every selected node must return current command-bound readiness before dispatch begins; monitor per-target preparation evidence at the tracking resource.
- Long-running actions such as `TAKE_OFF`, `LAND`, `DRONE_SHOW_FROM_CSV`, `SMART_SWARM`, and `QUICKSCOUT` should be tracked via `GET /api/v1/commands/{command_id}` rather than treated as finished at submission time.
- `timeout_at` in the tracking resource is authoritative and already includes any future trigger delay plus the expected execution/cleanup window; clients must not guess a separate flat timeout.
- tracker timeout budgets are mission-aware instead of one flat timeout: short actions use action-specific budgets, while Drone Show, Custom CSV, and Swarm Trajectory derive longer tracking windows from the active mission assets plus cleanup buffers.
- Standard Show duration uses the selected aircraft's assigned position slots in the installed show. Hardware IDs remain the command recipients; a hardware/slot swap does not shorten tracking or include an unselected slot's longer trajectory.
- if `trigger_time` schedules the command in the future, that waiting period is reflected in authoritative `timeout_at`; delayed-command clients continue monitoring that resource instead of imposing a shorter local timeout.
- For Drone Show, Custom CSV and Hover Test, GCS dispatch deadlines, node commit
  admission and executor scheduling share a 10-second Python/MAVSDK preparation
  lead (`MDS_SYNCHRONIZED_SHOW_PREPARATION_SEC`, finite positive override matched
  on GCS and nodes). This starts setup earlier, not arming: the original trigger,
  one-second late-start abort and live native checks are unchanged. Other mission
  and recovery scheduling keeps its existing lead.
- For strict synchronized missions, `trigger_time=0` means as soon as safely
  synchronized: GCS selects one future trigger after the readiness barrier.
  An explicit timestamp is preserved only if the bounded dispatch/preparation
  window still fits after that barrier; otherwise it is rejected, not silently
  moved. Preparation timeouts are maximum budgets, not a fixed operator delay.
- duplicate delivery of the same `command_id` to a drone is treated as idempotent while that command is still queued or executing; the drone returns an accepted ACK rather than re-installing the mission.
- `mission_type=0` is the dedicated cancel/clear path for shared command control. It clears queued or active mission state without launching a normal mission subprocess.
- there is currently no separate command-specific cancel resource. Live cancellation goes through `POST /api/v1/commands` with `mission_type=0` so the cancel action is actually dispatched to drones.
- a GCS restart never automatically replays a command fan-out. If durable state proves dispatch had not begun, the command becomes a terminal interrupted failure. If dispatch may have begun, targets without persisted evidence become `delivery_unknown`; retry the original request with the same `idempotency_key` to recover its original `command_id`, not to create a replacement.

#### `GET /api/v1/commands/{command_id}`
Retrieve the current lifecycle state for a previously submitted command.

**Response:**
```json
{
  "command_id": "5c6c136a-0ea2-41ba-a00f-0e632c3c4418",
  "idempotency_key": "launch-wave-001",
  "mission_type": 10,
  "mission_name": "TAKE_OFF",
  "target_drones": ["1", "2"],
  "status": "executing",
  "phase": "in_progress",
  "outcome": null,
  "acks": {
    "expected": 2,
    "received": 2,
    "accepted": 2,
    "offline": 0,
    "rejected": 0,
    "errors": 0,
    "details": {}
  },
  "executions": {
    "expected": 2,
    "started": 1,
    "active": 1,
    "received": 0,
    "succeeded": 0,
    "failed": 0,
    "details": {}
  },
  "late_reports": {
    "acks": {
      "received": 0,
      "accepted": 0,
      "offline": 0,
      "rejected": 0,
      "errors": 0,
      "details": {}
    },
    "execution_starts": {
      "received": 0,
      "details": {}
    },
    "executions": {
      "received": 0,
      "succeeded": 0,
      "failed": 0,
      "details": {}
    }
  },
  "progress": {
    "stage": "executing",
    "label": "Execution in progress",
    "message": "Execution is active on 1 drone(s).",
    "ack_pending": 0,
    "accepted": 2,
    "execution_pending": 1,
    "active": 1,
    "completed": 0,
    "remaining": 2,
    "scheduled_trigger_time": null
  },
  "created_at": 1700000000000,
  "submitted_at": 1700000000100,
  "execution_started_at": 1700000002000,
  "completed_at": null,
  "updated_at": 1700000002000,
  "error_summary": null
}
```

Important semantics:
- `progress` is the normalized operator-facing lifecycle view and should be preferred for dashboards/toasts over trying to infer meaning from legacy `status` alone.
- `progress.stage=scheduled` means accepted drones are waiting for a future trigger time.
- `progress.stage=pending_execution` means delivery/ACKs are done, but no drone has reported execution start yet.
- `progress.stage=executing` means at least one drone has started and none have reported completion yet.
- `progress.stage=finishing` means some drones already reported terminal execution results while other accepted drones are still active; this is the normal state during long end behaviors such as RTL / land / disarm cleanup.
- command timeout promotion runs continuously in the FastAPI background services, so a command that never reaches terminal execution reporting will still move to a terminal timeout state instead of remaining stuck forever in `submitted` or `executing`.
- command status, deadlines, idempotency bindings, target evidence, and callback authority survive a normal GCS process restart through the configured host-local SQLite/WAL journal. A restored `delivery_unknown` target remains open for its capability-authenticated callback until the original tracker deadline.
- drone-side execution-start and execution-result callbacks are now retried through a bounded in-memory queue with backoff and per-command coalescing when GCS is temporarily unreachable; duplicate callback delivery is idempotent, so brief network loss should degrade into delayed tracker updates rather than permanently missing terminal state.
- in `SITL` mode, tracked-command submission performs a read-only callback-endpoint preflight for the selected running containers. If a container's `MDS_GCS_IP`/`MDS_GCS_API_PORT` points at a different GCS process, the request fails with HTTP `409` before delivery, instead of accepting a command whose execution callbacks cannot update this tracker. The endpoint observed per instance is available from `GET /api/v1/system/sitl/instances` as `callback_gcs_ip` and `callback_gcs_api_port`.
- execution-start and execution-result callbacks also count as authoritative acceptance evidence. If the original GCS->drone HTTP ACK was lost or temporarily marked offline, the tracker upgrades that target to accepted once execution is confirmed.
- once a command already reached `phase=terminal`, later ACK/execution callbacks no longer rewrite its final outcome. They are exposed under `late_reports` as post-terminal evidence for audit/debugging only.
- failed execution reports preserve the first concrete per-drone reason in `error_summary` and the execution `details` object, so dashboards, logs, and assistants should show that reason instead of only saying that all executions failed.
- strict synchronized offboard missions (`DRONE_SHOW_FROM_CSV`, `CUSTOM_CSV_DRONE_SHOW`, `SWARM_TRAJECTORY`, `HOVER_TEST`) stop GCS-side retries once the safe queue window before `trigger_time - trigger_sooner_seconds - COMMAND_SYNC_DISPATCH_GUARD_SEC` has passed, and the drone runtime aborts if actual mission start slips beyond `SYNCHRONIZED_MISSION_LATE_START_TOLERANCE_SEC`.
- standalone actions such as `TAKEOFF` are not treated as strict synchronized choreography. Once accepted, they still use bounded drone-local startup retries, but they do not keep rejoining a missed synchronized timeline after the safe window has passed.

#### `GET /api/v1/commands/recent`
Retrieve recent tracked commands for persistent operator monitoring surfaces.

**Query parameters:**
- `limit` (optional): max commands to return, default `50`
- `status` (optional): filter by terminal or active status name
- `mission_type` (optional): filter by numeric mission type

Use this endpoint for recent command history panels instead of keeping frontend-only command monitor state.

#### `GET /api/v1/commands/active`
Retrieve currently active non-terminal commands.

Use this endpoint to rehydrate command monitors after a dashboard refresh/navigation event so operators do not lose in-flight command context when the page remounts.

#### `GET /api/v1/commands/policy/precision-move`
Retrieve the live runtime defaults and safety envelope for the Precision Move action.

Translation uses velocity-only Offboard commands, not a final position target
with velocity feed-forward. `speed_m_s` bounds the full 3D command magnitude;
vertical speed, acceleration and jerk are separately limited. Actual aircraft
speed can differ transiently and must be measured. Success requires position,
yaw, measured speed and commanded speed within tolerance for the settle time,
then hands off to PX4 Hold. Gains/limits are independent of Smart Swarm.

**Response:**
```json
{
  "action": "precision_move",
  "defaults": {
    "speed_m_s": 1.0,
    "position_tolerance_m": 0.15,
    "yaw_tolerance_deg": 5.0,
    "settle_time_sec": 1.0,
    "timeout_sec": 30.0
  },
  "limits": {
    "max_translation_m": 100.0,
    "max_speed_m_s": 5.0,
    "max_vertical_speed_m_s": 1.25,
    "max_acceleration_m_s2": 2.0,
    "max_jerk_m_s3": 4.0,
    "settle_speed_m_s": 0.1,
    "position_gain": 0.5,
    "velocity_damping_gain": 0.35,
    "min_position_tolerance_m": 0.05,
    "max_timeout_sec": 180.0,
    "min_airborne_altitude_m": 0.3,
    "control_rate_hz": 10.0
  },
  "execution": {
    "supported_frames": ["body", "ned"],
    "supported_yaw_modes": ["hold_current", "relative_delta", "absolute_heading"],
    "hold_mode": "px4_hold",
    "immediate_only": true,
    "requires_airborne": true,
    "requires_local_position": true
  }
}
```

Use this contract for:
- operator UI defaults and limit hints
- CLI / automation wrappers that want the live backend policy instead of mirrored constants
- future MCP/AI-agent adapters that need to discover whether the action is immediate-only, airborne-only, and local-position dependent

---

### Git Operations

Canonical git routes are exposed under `/api/v1/...`. The old versionless HTTP aliases are retired.

#### `GET /api/v1/git/status`

`branch_only_count` counts reviewable aircraft reporting a clean matching commit
on another update branch. It is a subset of `needs_sync_count`.

Source-review counts retain heartbeat-observed aircraft for the configured
Overview Available window, including a brief loss; expired/offline records stay
in diagnostic rows but do not contribute to the notice. Counts are not update
eligibility or flight readiness. Unknown worktree evidence is never counted as
synced. An unavailable/invalid presence snapshot returns `503` rather than a
false empty-fleet/all-clear response. Update routes retain fresh-evidence checks.
Get git status from all drones.

**Response:**
```json
{
  "git_status": {
    "1": {
      "pos_id": 1,
      "hw_id": "1",
      "ip": "10.0.0.1",
      "status": "synced",
      "branch": "main-candidate",
      "commit": "abc12345",
      "commit_message": "Phase 4 git cleanup",
      "in_sync_with_gcs": true,
      "commits_ahead": 0,
      "commits_behind": 0,
      "mavlink_runtime": {
        "management_mode": "local",
        "ref": "v3.0.8",
        "router_service_status": "active",
        "dashboard_access_mode": "local_only",
        "desired_config_hash": "9c4d...",
        "applied_config_hash": "9c4d...",
        "config_hash_match": true
      },
      "connectivity_runtime": {
        "backend": "none",
        "ref": "v2.1.9",
        "profile_hash": null,
        "config_hash_match": null
      },
      "last_check": 1700000000000
    }
  },
  "total_drones": 10,
  "synced_count": 8,
  "needs_sync_count": 2,
  "gcs_status": {
    "branch": "main-candidate",
    "commit": "abc12345",
    "status": "clean"
  },
  "sync_in_progress": false,
  "timestamp": 1700000000000
}
```

#### `GET /api/v1/fleet/git-sync`
Return Fleet Ops git-sync posture for configured drones.

#### `POST /api/v1/fleet/git-sync/dry-run`
Pass `hw_ids` for explicit hardware identities, or `pos_ids` for older clients. An explicit empty list selects no recipients. Omit both to preview the configured fleet with per-aircraft eligibility. Mutation-token headers
are required when `MDS_FLEET_OPS_MUTATION_TOKEN` is configured.

#### `POST /api/v1/fleet/git-sync/apply`
Apply a confirmed dry-run by sending `UPDATE_CODE` only to eligible targets.
The request must include the dry-run id and confirmation token returned by the
dry-run response.

Pass `?background=true` to receive an operation receipt while execution continues. The synchronous API still returns its final summary. Repeating a confirmed apply for the same preview retrieves the existing operation.

#### `GET /api/v1/fleet/git-sync/operations/{operation_id}`

Read the operation by the ID returned in the preview. The receipt includes `preview_id`, `phase`, `target_counts`, `per_aircraft_state` keyed by hardware ID, and millisecond UTC timestamps for start, last update and completion. Confirmation tokens are issued only when creating a preview. A GCS restart can leave the operation interrupted. A fresh read is safe after an uncertain HTTP response. Previews expire after five minutes. The GCS keeps operation receipts for seven days. A verified result records the observed revision and worktree state, including an aircraft that already matched before the update.

Sidecar hashes are compact compliance markers. They are intended for drift
visibility and should not be treated as profile content or credentials.

---

### GCS Configuration

#### `GET /api/v1/system/gcs-config`
Get the GCS runtime configuration resource.

**Response:**
```json
{
  "sim_mode": false,
  "mode": "real",
  "mode_source": "env:MDS_MODE",
  "configured_mode": "real",
  "configured_sim_mode": false,
  "gcs_port": 5030,
  "git_auto_push": false,
  "configured_git_auto_push": false,
  "acceptable_deviation": 2.0,
  "gcs_config_path": "/etc/mds/gcs.env",
  "gcs_config_present": true,
  "restart_required": false
}
```

#### `PUT /api/v1/system/gcs-config`
Update the GCS runtime configuration resource.

The current implementation persists only the safe host-local subset of runtime
settings:

- `mode` / `sim_mode` -> `MDS_MODE` in `/etc/mds/gcs.env`
- `git_auto_push` is a retired compatibility input. It is ignored with a warning; both returned publication flags are false.

Fields such as `gcs_port` and `acceptable_deviation` are deliberately not
persisted here because they belong to broader runtime/fleet config ownership,
not the narrow host-local GCS mode switch surface.

**Request:**
```json
{
  "mode": "sitl"
}
```

**Response:**
```json
{
  "success": true,
  "status": "success",
  "message": "Host-local GCS settings were persisted. Restart the GCS runtime to apply them.",
  "persisted": true,
  "config_path": "/etc/mds/gcs.env",
  "updated_keys": [
    "MDS_MODE"
  ],
  "configured_mode": "sitl",
  "configured_git_auto_push": false,
  "restart_required": true,
  "warnings": []
}
```

Malformed/non-object JSON payloads still return the shared `422 Validation
error` envelope. Conflicting `mode` and `sim_mode` values also return `422`
instead of silently guessing which one should win.

#### `POST /api/v1/system/gcs-config/apply`
Apply the persisted host-local runtime configuration by scheduling a controlled
GCS relaunch through the canonical launcher.

This route does not mutate the persisted configuration. It compares the running
process against `/etc/mds/gcs.env`, reports drift, and only schedules a relaunch
when the configured host-local mode differs from the active process.

**Request:**
```json
{}
```

**Response:**
```json
{
  "success": true,
  "status": "scheduled",
  "message": "GCS restart scheduled to apply host-local runtime changes.",
  "configured_mode": "sitl",
  "configured_git_auto_push": false,
  "restart_required": true,
  "scheduled": true,
  "restart_delay_ms": 2000,
  "warnings": [
    "2 SITL instance(s) are still running; mode-tagged heartbeats will be ignored after restart until those instances are stopped or the host returns to SITL mode."
  ]
}
```

If the running process already matches the persisted host-local settings, the
route returns `status: "no_restart_required"` and does not schedule a relaunch.

#### `GET /api/v1/system/runtime-status`
Get the resolved runtime/admin posture for the active GCS process.

This is the operator-facing status surface consumed by GCS Runtime. It
combines:

- running process mode and uptime
- configured host-local mode from `/etc/mds/gcs.env`
- repo/auth health for the current checkout
- local external-tool posture such as managed `mavlink-anywhere` and
  Smart Wi-Fi Manager runtime status
- relevant documentation links for operators and headless automation

Example response excerpt:

```json
{
  "version": "5.2.0",
  "mode": "real",
  "configured_mode": "sitl",
  "git_auto_push": false,
  "configured_git_auto_push": false,
  "restart_required": true,
  "repo_access_mode": "https_token_file",
  "git_auth_health": {
    "status": "healthy"
  },
  "fleet_defaults": {
    "connectivity_backend": "smart-wifi-manager"
  },
  "mavlink_runtime": {
    "dashboard_service_status": "active"
  },
  "connectivity_runtime": {
    "service_status": "active"
  }
}
```

#### `GET /api/v1/fleet/sidecars`
Return Fleet Ops sidecar contract metadata plus Wi-Fi and MAVLink table data.

#### `GET /api/v1/fleet/sidecars/{sidecar}`
Return one sidecar table. `{sidecar}` is `smart-wifi-manager` or
`mavlink-anywhere`.

Each row includes:

- drone identity and last-known presence
- service state and installed ref
- `mode` for the table’s selected policy, preferring the saved station choice, then the companion report, then the sidecar default
- `station_policy_mode` for the saved station choice and `reported_policy_mode` for the last companion policy report. Each can be null when absent. Check presence separately for recency.
- profile source
- desired, local, and applied hashes
- drift state
- profile/endpoint count
- dashboard link metadata
- last apply result
- `profiles` for sanitized Smart Wi-Fi node-local profiles when reported
- `sources` and `endpoints` for sanitized MAVLink node-local input sources and
  route endpoints when reported

#### `GET /api/v1/fleet/sidecars/{sidecar}/baseline`
Return the redacted fleet baseline summary and desired hash. A configured
baseline in managed storage reports the logical path
`fleet-sidecars/<sidecar>.json`. Its hash uses the existing sanitized payload
semantics. JSON `null` in the stored baseline means the baseline is absent.
A missing or invalid managed record is a storage error. Older stations without
the binding continue to report checkout-relative baseline paths.
[Fleet baseline locations](../features/fleet-sidecar-profiles.md#fleet-baseline-locations)

Baseline responses include sanitized Smart Wi-Fi `profiles` or MAVLink
`endpoints`. MAVLink baseline endpoints intentionally exclude node hardware
input overlays such as UART devices and PX4 UDP input sources.

#### `GET /api/v1/fleet/sidecars/{sidecar}/nodes/{hw_id}`
Return one node-local redacted profile summary and drift posture. Wi-Fi node
responses may include sanitized `profiles`; MAVLink node responses may include
sanitized `sources` and `endpoints`. Credentials, tokens, private keys,
secret-file paths, and raw profile bodies are not returned.

#### `POST /api/v1/fleet/sidecars/{sidecar}/promote-draft`
Generate a sanitized reference draft from one selected node for review.
The response retains `mutated_repo_baseline: false`.

#### `POST /api/v1/fleet/sidecars/{sidecar}/reconcile/dry-run`
Build a reconcile plan for selected nodes. No mutation.

**Request:**
```json
{
  "node_ids": ["demo-drone-1"],
  "mode": "fleet-merge"
}
```

#### `POST /api/v1/fleet/sidecars/{sidecar}/reconcile/apply`
Apply a previously generated dry-run plan. Requires explicit confirmation:

```json
{
  "dry_run_id": "dryrun-abc123",
  "confirmation": {
    "operator": "dashboard",
    "acknowledged_risks": true,
    "advanced_strict_ack": false,
    "confirmation_token": "token-from-dry-run"
  }
}
```

#### `POST /api/v1/fleet/sidecars/{sidecar}/policy/dry-run`
Preview policy-mode changes for selected nodes.

#### `POST /api/v1/fleet/sidecars/{sidecar}/policy/apply`
Apply confirmed policy-mode changes. `fleet-strict` requires
`advanced_strict_ack=true`.

#### `GET /api/v1/fleet/sidecars/jobs/{job_id}`
Read job results. Job-read responses omit sidecar confirmation tokens.

Mutation routes require dry-run first and explicit confirmation second. When
`MDS_FLEET_OPS_MUTATION_TOKEN` is configured, callers must send
`X-Fleet-Ops-Token` or `Authorization: Bearer ...`.

---

### QuickScout / SAR Mission Planning

QuickScout keeps the stable `/api/sar/*` subsystem root because it is a mission
subsystem, not a legacy compatibility alias. See
[QuickScout](../quickscout.md) for operator semantics.

#### `POST /api/sar/mission/plan`
Compute a QuickScout package synchronously. Current first-party UI prefers the
job endpoint below for long operations, but this route remains available for
bounded automation and compatibility.

Mission templates:

- `point_dispatch`
- `last_known_point`
- `area_sweep`
- `corridor_search`

Planner safety:

- selected-drone planning rejects missing, stale, invalid, or placeholder
  telemetry positions
- `(0, 0)` is valid only when explicitly supplied as operator geometry
- terrain-following requests fail with a terrain-unavailable error when
  required elevation data cannot be resolved

#### `POST /api/sar/mission/plan/jobs`
Create an asynchronous planning job.

**Response:**
```json
{
  "success": true,
  "job_id": "quickscout-plan-abc123",
  "status": "queued",
  "phase": "queued",
  "progress": 0,
  "message": "Planning job queued",
  "result": null,
  "error": null
}
```

#### `GET /api/sar/mission/plan/jobs/{job_id}`
Read planning job state. Terminal states are `succeeded`, `failed`, `canceled`,
and `expired`.

#### `POST /api/sar/mission/plan/jobs/{job_id}/cancel`
Request cancellation for a planning job.

#### Active QuickScout endpoints

- `GET /api/sar/missions`
- `POST /api/sar/mission/launch`
- `GET /api/sar/mission/{mission_id}/workspace`
- `GET /api/sar/mission/{mission_id}/status`
- `GET /api/sar/mission/{mission_id}/handoff`
- `POST /api/sar/mission/{mission_id}/pause`
- `POST /api/sar/mission/{mission_id}/abort`
- `POST /api/sar/mission/{mission_id}/progress`
- `POST /api/sar/findings`
- `GET /api/sar/findings`
- `PATCH /api/sar/findings/{finding_id}`
- `DELETE /api/sar/findings/{finding_id}`
- `POST /api/sar/elevation/batch`

QuickScout planning job state is in memory. Persisted mission packages,
findings, and handoff data remain in the QuickScout store.
Paused coverage is not directly resumable: hold the active package, then create
a follow-up plan from the current aircraft state.

---

### Stable Subsystem Roots

Not every current GCS API domain needs to move under `/api/v1/...`.

- `/api/logs/*` is an intentional stable logging subsystem root shared with drone-side log access and SSE streaming semantics.
- `/api/sar/*` is an intentional QuickScout mission-subsystem root.

The versioning work after the main Phase 4 cleanup is therefore focused on stream-contract policy and route quality, not on renaming these already namespaced subsystem domains for the sake of uniformity alone.

### Logging API: bounded sessions, exports and ULog requests

The logging root remains `/api/logs`, not `/api/v1/logs`. GCS sessions use
`GET /api/logs/sessions` and `GET /api/logs/sessions/{session_id}`. Aircraft
session equivalents are under `/api/logs/drone/{drone_id}/sessions`. Live SSE
stays under `/api/logs/stream` or the selected aircraft's `/stream`; stream
connection/coverage is not aircraft health or complete historical coverage.

Session content accepts `level`, `component`, `search`, `since`, `until`,
`limit`, `offset` and `cursor`. Filters apply before pagination. `since` is
exclusive and `until` inclusive; timestamps without an offset mean UTC.
The default page limit is 500, accepted limits are 1–2,000, and the initial
offset is 0–100,000. Search is bounded to 256 characters. Invalid limits/ranges
return `422`, not an empty success.

The response retains `session_id`, `count` and `lines`, adding
`schema_version: "1.1"`, `snapshot_id`, `entry_offsets`, `has_more`,
`next_cursor` and `coverage`. Coverage declares the page's byte interval,
pinned snapshot/source sizes and skipped malformed, oversized or incomplete
records. Pages have a 2 MiB record-data budget and 16 MiB scan budget; individual
records over 256 KiB are skipped/reported, not fabricated. A zero-row page can
still have continuation when filtering/scanning consumes its budget.

Continue with the returned cursor and the same source/session/filters. Its
read boundary excludes later appends. A restart, expired cursor, rotation,
truncation or changed file/filter returns `409` and requires a fresh view;
another file must never occupy an old cursor silently. Older companions that
cannot provide the bounded query contract require an update for paged
search/export.

`POST /api/logs/export` and `POST /api/logs/drone/{drone_id}/export` accept:

```json
{
  "session_ids": ["selected-session"],
  "format": "zip",
  "filters": {"level": "WARNING", "search": "timeout"}
}
```

Exports traverse every continuation, not just the first page. Omit `filters`
for full selected sessions. Preparation uses temporary files outside the event
loop, a 128 MiB aggregate JSONL-data budget, 60-second deadline, two-export
concurrency bound and disk-reserve checks. Busy returns `429`, oversized
exports `413`, insufficient staging space `507`, and a changed source `409`.
`X-MDS-Export-Records`, `X-MDS-Export-Skipped` and `X-MDS-Export-Scope` describe
the produced artifact. Temporary exports are cleaned after streaming; this is
not a persistent archive or a claim that the browser saved a file.

Raw ULog creation remains
`POST /api/logs/drone/{drone_id}/ulog/files/{log_id}/download`. Clients should
persist the exact aircraft/file and an opaque `request_id` before posting:

```json
{"request_id": "ulog-request-example"}
```

The successful response retains `job` and `timestamp`, adding `request_id`.
Legacy omitted IDs are generated internally. Accepted job IDs are signed,
actor-and-aircraft-bound GCS handles, not native job tokens.

Recover a lost response with
`GET /api/logs/drone/{drone_id}/ulog/download-requests/{request_id}`. The
response is `{request_id, status, job, error, timestamp}`: `status` is
`accepted`, `unknown` or terminal `rejected`, and `job` is the protected job object or `null`, not a
nested response envelope. The route is operator/admin-only. Another actor,
aircraft or runtime cannot recover that receipt; conflicting reuse for another
aircraft/file is rejected. A failed create response includes `request_id` and
`creation_status: "unknown"` in its detail when acceptance remains uncertain.
Only explicit evidence can produce `creation_status: "rejected"`: a durable
GCS pre-handoff failure or a request-and-capability-bound native rejection
before acceptance. Rejected receipts are recoverable through the same GET and
allow a new explicit request with a new ID. Generic HTTP errors, transport loss
or a missing-job `404` are not proof of rejection and remain unknown.

The GCS commits bounded request metadata before calling the node. Duplicate
known requests return the same job; uncertain requests are never silently
resubmitted. Recovery uses native status lookup only. Native restart/expiry or
an unavailable endpoint remains unknown/unavailable, not another staging
attempt. Historical acceptance does not prove a staged file still exists:
continue normal `/ulog/downloads/{handle}` polling and explicit content save.
For transfers created with `gcs_copy=true`, use that same query on
`GET /ulog/downloads/{handle}` and `/ulog/downloads/{handle}/content`.
The status route reads the existing GCS copy owner, reports copy/verification
progress, and only returns ready after retained-copy verification. It neither
polls the aircraft nor starts another transfer. Request-receipt lookup remains
the recovery path after an uncertain create. A verified retained copy can be
read while the aircraft is offline; actor, aircraft and expiry checks still apply.

GCS/node receipt stores contain metadata only, capped at 16 MiB/1,024 identities
with an 8 KiB envelope; capacity fails closed and preserves existing lookup
identities rather than recycling them. No raw archive or node/root token is
persisted in GCS request receipts.

Raw transfer creation, request recovery, handles/content, staged-copy deletion
and erase-all are excluded from model/MCP tools. Approved ULog inventory and
derived-summary tools are unchanged. See the [logging guide](../guides/logging-system.md)
for policy, roles, upload summaries and operator behavior.

### Stable Transport Roots

The GCS WebSocket surface is also intentional and canonical.

- `/ws/telemetry` is the canonical real-time fleet telemetry stream.
- `/ws/heartbeats` is the canonical real-time heartbeat stream.
- `/ws/git-status` is the canonical real-time git-status stream.

These transport roots stay versionless on purpose. They are long-lived event channels, not leftover HTTP compatibility aliases.

---

### Swarm Trajectory Static Assets

#### `GET /api/v1/swarm-trajectories/plots/{filename}`
Serve generated Swarm Trajectory plot images.

---

## WebSocket Endpoints

WebSocket endpoints provide real-time streaming for high-frequency data.

The three current GCS WebSocket endpoints are intentional canonical transport roots, not temporary compatibility aliases.

FastAPI/OpenAPI does not describe WebSocket contracts. For `/ws/*`, this
section plus [`tests/test_gcs_api_websocket.py`](../../tests/test_gcs_api_websocket.py)
are the source of truth.

### `WS /ws/telemetry`
Real-time telemetry streaming. The default cadence is 1 Hz.

Optional query:
- `interval_ms`: requested stream interval in milliseconds. The server bounds this between 500 ms and 6000 ms so tactical map clients can reduce bandwidth on constrained links without opening a new API surface.

**Connection:**
```javascript
const ws = new WebSocket('ws://localhost:5030/ws/telemetry?interval_ms=1000');

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  console.log('Telemetry:', data);
};
```

**Message Format:**
```json
{
  "type": "telemetry",
  "timestamp": 1700000000000,
  "data": {
    "1": {
      "pos_id": 0,
      "hw_id": 1,
      "battery_voltage": 12.6,
      "position_lat": 35.123456
    }
  }
}
```

**Benefits:**
- Periodic observations without one HTTP request per browser refresh.
- Shared server-side publication and bounded latest-only delivery.
- Reconnect starts with a complete current snapshot, not an event replay.

#### Versioned shared observation snapshots

Telemetry, heartbeat and Git sockets accept `protocol_version=1`. Their legacy
`type`, `timestamp` and `data` shapes remain unchanged; telemetry additionally
includes the canonical HTTP `display_policy`. The following fields are additive:

```json
{
  "protocol_version": 1,
  "stream_id": "publisher-epoch-uuid",
  "sequence": 42,
  "published_at_ms": 1700000000000,
  "delivery": "latest_snapshot"
}
```

`stream_id` identifies one publisher epoch, not an aircraft boot, mission or
command. Sequence increases within that epoch; skipped numbers are expected
when intermediate snapshots are coalesced. Consumers replace the complete
topic snapshot, including aircraft removals, and reset sequence comparison on a
new epoch. Unsupported protocol versions close with `1002`; these streams are
read-only and reject application messages from clients. They are not a durable
event history or a command-delivery/acknowledgement channel.

Canonical HTTP reads remain available at `/api/v1/fleet/telemetry`,
`/api/v1/fleet/heartbeats` and `/api/v1/git/status`. Adding
`?protocol_version=1` returns the same metadata and shared generation for its
topic. The existing HTTP domain body is unchanged (`telemetry`, `heartbeats`,
or `git_status`, respectively). Unversioned HTTP remains a fresh direct read
for compatibility. Shared publication intervals are 500 ms for telemetry,
2 s for heartbeats and 5 s for Git; telemetry `interval_ms` still limits each
client's outbound cadence to 500–6000 ms (default 1000 ms).

Publication time and the HTTP `X-MDS-Server-Time` header are GCS observations,
never FC freshness. A new frame can contain the same old or unavailable native
sample. Native sample timestamps, unknown flight states, heartbeat-specific
receipts and configuration/readiness authority are preserved. No cross-host
clock subtraction or snapshot sequence grants flight admission.

Each topic validates and serializes one generation for all socket consumers,
with one pending latest snapshot per client. Limits are 128 subscribers/topic,
8 MiB per encoded snapshot, a 5 s send deadline and a 15 s publication-idle
deadline. Capacity/slow-consumer/idle failures close `1013`; a snapshot build
failure closes `1011` (`observation_unavailable`) instead of fabricating an
empty healthy fleet. Peer disconnects retire their subscriptions; the publisher
stops when the last socket leaves. These are bounded implementation limits,
not measured fleet-scale or network-throughput guarantees. Full snapshots still
carry full fleet payloads; shared encoding does not itself compress bandwidth.

When auth is enabled, sockets apply the canonical HTTP read-role restrictions
and check current token revocation/expiry and user/session validity every 5 s
(a send in progress is separately bounded to 5 s). Authentication/authorization
failures close `1008`; versioned clients receive a reason of
`authentication_required`, `permission_denied` or `origin_not_allowed`.
Credential-store validation failures close `1011` (`authentication_unavailable`).
Browser Origins must match the API host and its port or the standard dashboard/
API ports, or an explicit existing `MDS_CORS_ALLOW_ORIGIN_REGEX` override.
Native clients can omit Origin. Versioned clients use the normal session cookie
or Authorization bearer header, never a token in the URL; legacy query-token
compatibility is not extended to this protocol. The existing trusted-network
auth-disabled lab posture and dashboard-only machine config access are unchanged.
Logout alone does not revoke previously issued stateless session cookies;
disable the user or let the session expire when immediate existing-session
invalidation is required. No new authentication mode is introduced.

### `WS /ws/git-status`
Real-time git status streaming (0.2 Hz).

Canonical HTTP snapshot reads for the same domain remain available at `GET /api/v1/git/status`.

**Connection:**
```javascript
const ws = new WebSocket('ws://localhost:5030/ws/git-status');

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  console.log('Git Status:', data);
};
```

**Message Format:**
```json
{
  "type": "git_status",
  "timestamp": 1700000000000,
  "data": {
    "git_status": {
      "1": {
        "pos_id": 1,
        "hw_id": "1",
        "branch": "main-candidate",
        "status": "synced",
        "in_sync_with_gcs": true
      }
    },
    "total_drones": 1,
    "synced_count": 1,
    "needs_sync_count": 0,
    "gcs_status": {
      "branch": "main-candidate",
      "commit": "abc12345"
    },
    "sync_in_progress": false,
    "timestamp": 1700000000000
  },
  "sync_in_progress": false
}
```

`data` mirrors the canonical `GET /api/v1/git/status` snapshot body. The
top-level `sync_in_progress` is a convenience copy for stream consumers that do
not want to inspect the nested snapshot payload.

### `WS /ws/heartbeats`
Real-time heartbeat monitoring (0.5 Hz).

**Connection:**
```javascript
const ws = new WebSocket('ws://localhost:5030/ws/heartbeats');

ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  console.log('Heartbeats:', data);
};
```

**Message Format:**
```json
{
  "type": "heartbeat",
  "timestamp": 1700000000000,
  "data": [
    {
      "pos_id": 0,
      "hw_id": "1",
      "online": true,
      "last_heartbeat": 1700000000000
    }
  ]
}
```

`data` matches the `heartbeats` list from `GET /api/v1/fleet/heartbeats`; it is
not the older raw internal heartbeat map.

---

## Authentication

Authentication is optional and disabled by default for isolated demos and local
development.

Recommended staged production posture:

1. Enable dashboard login with `MDS_AUTH_ENABLED=true`.
2. Keep machine/API auth disabled with `MDS_API_AUTH_ENABLED=false` until drone,
   SITL, AI-agent, and field-script token provisioning has been tested.
3. Enable full bearer-token enforcement only when every machine client can send
   `Authorization: Bearer mds_...`.

Auth management routes:

- `GET /api/v1/auth/status`
- `POST /api/v1/auth/login`
- `POST /api/v1/auth/logout`
- `GET /api/v1/auth/me`
- `GET /api/v1/auth/users` (admin)
- `POST /api/v1/auth/users` (admin)
- `PATCH /api/v1/auth/users/{username}` (admin)
- `GET /api/v1/auth/tokens` (admin)
- `POST /api/v1/auth/tokens` (admin)
- `POST /api/v1/auth/tokens/{token_id}/revoke` (admin)

When dashboard auth is enabled, `/docs`, `/redoc`, and `/openapi.json` require a
login session or bearer token. Log into the dashboard in the same browser before
opening Swagger UI.

When `MDS_API_AUTH_ENABLED=false`, current companion-node machine endpoints
remain open on the trusted network:

- `GET /api/v1/origin/bootstrap`
- `POST /api/v1/fleet/heartbeats`
- `POST /api/v1/command-reports/execution-start`
- `POST /api/v1/command-reports/execution-result`
- `POST /api/v1/fleet/candidates/announce`

In the stock lab/demo posture, a node with no `MDS_GCS_API_TOKEN_FILE` accepts
ULog proxy calls on the trusted network and logs a warning. Hardened ULog uses a
single-use, 15-second machine credential bound to the target hardware identity
and operation. The GCS derives it from an active `drone`-scoped token, while the
node verifies it through `MDS_GCS_API_TOKEN_FILE`. Full API auth or a configured
SITL token path prevents unauthenticated fallback. Raw download jobs also use a
separate per-job capability; dashboard clients see only actor- and drone-bound
opaque handles.

See [GCS Auth Guide](../guides/gcs-auth.md) for bootstrap flags, roles, token
rotation, SSH recovery, and API-auth rollout guidance.

### Companion configuration delivery

`GET /api/v1/fleet/configuration?hw_id=…&node_uuid=…&runtime_mode=…`
returns the accepted receiver's immutable configuration intent. Machine-auth
installations require its reviewed, unique drone-scoped bearer credential.
A matching `If-None-Match` returns 304 only while the project, effective station
configuration, installed mission sources and receiver binding still match.
One station-owned background worker prepares accepted receivers at GCS startup
and after committed project, station, enrollment and mission-source changes.
Offline receivers are included. Repeated notifications coalesce, publication
uses local storage without aircraft requests, and one receiver requiring review
does not prevent its peers from progressing. The worker drains storage work
before the station catalog closes. A normal authenticated reconnect can also
finish publication after an interrupted save; it cannot enroll an aircraft or
authorize a different project workspace.

The effective configuration contains active station transport, applied formation
and active origin, with saved callsign, color, notes and typed custom fields for
matching project definitions. Empty applied formation/origin stay empty.
Planned project connection changes do not replace the live connection.
Per-position show and per-hardware trajectory objects use these effective IDs.
The project revision/digest remain provenance in the existing assignment history.

`GET /api/v1/fleet/configuration/object` accepts `intent_id` and `sha256` with the
same receiver identity. It authorizes only an object in the current intent,
streams its verified bytes, and never creates an assignment. A superseded intent
returns 409; fetch configuration again before requesting its new objects.

Admin `GET`/`PUT /api/v1/system/projects/current/configuration/receiver/{hw_id}`
review and prepare through the same composer. PUT echoes the reviewed target,
project/resource revision, expected assignment generation, mission-source digest
and effective-configuration digest. A changed basis returns 409. Legacy callers
may omit the effective digest only when applied data equal their saved plan.
After a workspace restore/switch, retain explicit reviewed delivery authority;
passive identity or credential observations cannot grant a new scope.

Saved, published, selected on the companion and running are separate states.
`operational_adoption: false` is not a consumer readback or mission-ready result.

### Optional connection for an enrolled board

Administrators can review a board at `GET /api/v1/fleet/candidates/{candidate_id}/connections`.
The response includes the enrolled `node_uuid`, `hw_id`, `runtime_mode`, station enrollment
`incarnation`, current `revision`, preferred `primary_ip`, nullable `backup_ip`, approval
state `enabled`, and current interface suggestions with `address`, `interface` and `network`.
Suggestions come from a fresh identity-matched interface report. A newly enrolled board uses
its existing preferred address. To change the preferred address, use the existing enrollment review.

Send `{"expected_revision":"…","backup_ip":"10.12.0.4"}` to `POST …/connections/probe`.
The station contacts the companion identity service at that numeric IPv4 address and its
configured API port. The response includes `address`, `verified` and a human-readable `reason`.
This verifies the board identity reported over the station network. It grants no command authority.

Send the same revision and address plus `"enabled":true` to `PUT …/connections` to approve.
Save independently verifies the board on the backup path and rechecks the enrollment and address
owners before it commits. Use `"enabled":false` to retain an unapproved address, or also set
`"backup_ip":null` to remove it. A conflict or stale revision returns 409. Reload before reviewing again.

The station setup bundle includes the reusable `backup_ip` alongside `ip`. Each saved project
retains its own reviewed fleet plan. A receiving station must verify and approve its board
before enabling the transferred hint. The protected station backup retains that installation's
enrollment and approval receipts together. An enrollment change retires the previous binding.

The fleet Settings GET reports the actual `endpoint`. A successful reviewed read also reports
`connection_path` (`preferred` or `backup`) and `connection_revision`. Both address attempts
share the normal five-second budget. The station checks the responding Settings service's board,
hardware ID, mode and serving-process identity. Changing the approval during a read returns 409.
An access denial stops the read immediately.

### Fleet Enrollment Runtime Domains

On an active SQLite station the queue advertises `decision_replay_supported`. The Accept and Recover POST bodies accept an optional UUID `request_id`. A matching retry returns the original decision. Reusing the UUID with another candidate, operation or payload returns HTTP 409. Look up a decision at `GET /api/v1/fleet/candidates/{candidate_id}/decisions/{request_id}`. A 200 identifies the recorded operation and its validation warnings. Only HTTP 404 with `detail.code = enrollment_decision_not_found` identifies a missing receipt for this candidate. Check the current candidate and project definition separately. Receipts cover the station decision, while project linking uses its own revision check. This workflow uses the existing single GCS registry writer per installation.

A fresh Recover for an identified companion marks earlier accepted enrollment records for the same hardware ID and runtime mode as `superseded`. The `candidate.recovered` journal event lists any displaced records in `superseded_candidate_ids`. Read current enrollment to select a receiver after a reinstall. If an earlier software version left two accepted UUIDs for one slot, verify the intended UUID and address and submit a newly reviewed Recover for that candidate. Replaying a historical receipt returns its original result.

`GET /api/v1/fleet/candidates` defaults to the current GCS runtime mode so SITL
and REAL candidates do not appear in the same operator queue. Use
`runtime_mode=real`, `runtime_mode=sitl`, or `runtime_mode=all` only when
intentionally auditing another domain. Bootstrap announce payloads should include
`runtime_mode`; `tools/mds_node_announce.sh` derives it from
`/etc/mds/node_identity.json`.

### Environment Control Plane

The environment control plane is registry-backed. It is intended for typed
inspection and small repairs, not as a replacement for repo/bootstrap desired
state.

GCS host routes:

- `GET /api/v1/system/env/registry`
- `GET /api/v1/system/env/gcs`
- `PUT /api/v1/system/env/gcs`
- `POST /api/v1/system/env/gcs/apply`

The apply route compares both installation settings and the current project's saved GCS refresh interval with the running process. A change to either owner can schedule the existing GCS restart.

Use `GET` and `PUT /api/v1/system/projects/current/settings-preset?scope=gcs` for portable station preferences. The default `scope=node` accesses the separate aircraft preset. GCS responses include `running_entries`, which can differ from the saved profile until restart. [Project settings workflow](../reference/mds-environment-registry.md#change-the-ground-stations-software-status-refresh)

The admin routes `GET` and `PUT /api/v1/system/projects/current/settings-preset/receiver/{hw_id}` inspect and stage the current aircraft preset on the station. A stage is bound to the enrolled identity, workspace generation and project revision. Pass the returned `staged` object as `staged_preset` to the fleet-node PATCH during review and save, together with the companion's reviewed revision and the selected values. A stale stage or local revision returns HTTP 409. [Operator workflow](../reference/mds-environment-registry.md#stage-a-preset-for-an-aircraft)

For an accepted receiver with one configured IPv4 address, candidate detail and the enrollment list with `include_inactive=true` expose a fresh identity-bound `endpoint_report` when its interfaces omit that address. Inspect the reported `addresses` and `endpoint_conflicts`. The existing candidate Recover operation accepts a reviewed interface and updates the station fleet row. [Operator address review](../guides/project-setup.md)

Fleet-node routes through the GCS proxy:

- `POST /api/v1/system/env/fleet/plan`
- `GET /api/v1/system/env/fleet/nodes/{hw_id}`
- `PUT /api/v1/system/env/fleet/nodes/{hw_id}`

Policy:

- raw secret values are redacted and cannot be edited through env APIs
- GCS edits only accept registry-approved GCS keys
- single-node edits only accept registry-approved node keys
- fleet-wide env mutation remains dry-run only; promote stable changes into the
  repo/bootstrap source of truth and let nodes sync/reconcile
- node proxy calls require the drone API to be reachable from the GCS on the
  configured `MDS_DRONE_API_PORT`

### Simurgh Operator MCP Review

Simurgh exposes two separate surfaces on purpose:

- reviewed callable tools: `GET /api/v1/simurgh/tools` and
  `POST /api/v1/simurgh/mcp`
- first-party dashboard assistant turns:
  `POST /api/v1/simurgh/assistant/turns` and
  `POST /api/v1/simurgh/assistant/turns/stream`
- first-party durable action runs:
  `GET /api/v1/simurgh/action-runs`,
  `GET /api/v1/simurgh/action-runs/{run_id}`,
  `GET /api/v1/simurgh/action-runs/{run_id}/events`,
  `GET /api/v1/simurgh/action-runs/{run_id}/events/stream`, and
  `POST /api/v1/simurgh/action-runs/{run_id}/controls`
- generated review-only candidates: `GET /api/v1/simurgh/tool-candidates`

`GET /api/v1/simurgh/tool-candidates` reads
`docs/agent-context/generated/simurgh-openapi-tool-candidates.yaml`, summarizes
the current OpenAPI-derived candidate set, and reports which candidates already
match curated registry routes. It does not make routes callable.

Useful query parameters:

- `eligible_read_only=true|false`: filter by generator-inferred read-only MCP
  eligibility
- `risk_class=observe|sensitive_observe|operate|admin|...`: filter by inferred
  risk class
- `search=<text>`: filter by candidate id, route, operation id, summary, or tag
- `limit` and `offset`: bounded pagination, with `limit` capped at 200

Promotion remains manual and reviewed:

```text
OpenAPI route
  -> generated non-callable candidate
  -> config/agent_tools.yaml
  -> config/agent_policy.yaml
  -> tests/docs/evals
  -> reviewer approval
  -> MCP tools/list and tools/call
```

This lets FastAPI-MCP, FastMCP, MCPify, or future adapters help with discovery
without replacing the MDS safety boundary.

`POST /api/v1/simurgh/assistant/turns/stream` returns `text/event-stream` for
the dashboard chat UI. It emits `progress`, `delta`, `final`, `done`, and
sanitized `error` events. The `final` payload matches the normal assistant-turn
response shape. This SSE route is not an MCP transport and is not callable from
the generated OpenAPI candidate menu unless a future reviewed registry/policy
promotion explicitly approves it.

Confirmation returns an action-run snapshot immediately; execution does not
belong to the assistant-turn request or its SSE subscriber. The action-run event
stream supports `after=<event_id>` and `Last-Event-ID` replay. Supported control
actions are `pause_after_current_step`, `resume`, and `cancel_remaining`.
Controls take effect between steps and do not recall a GCS command already
submitted. Active runs are actor-scoped and persisted in SQLite. A GCS restart
never resumes an unfinished run: the prior owner lease remains authoritative
until it expires, after which the journal marks the orphaned run `interrupted`
before releasing its resources. These routes are first-party operator APIs, not
external MCP tools.

For authenticated dashboard/operator sessions with `MDS_AGENT_PROVIDER=openai`,
assistant turns may first execute a policy-approved read-only Simurgh advisory
tool and then ask OpenAI to compose the final text from a bounded
`session.read_only_mds_evidence` context document. The route still reports the
selected local `trace.tool.intent`, does not expose raw prompts in the trace, and
does not allow provider-side tool execution. Unauthenticated local-tool turns
remain deterministic `mds-tools` answers so field-visible GCS deployments do not
turn into an external provider surface.

---

## Error Handling

Current GCS HTTP routes now return one consistent error envelope for non-2xx
failures. Success payloads still vary by subsystem and operation type, but the
error contract is shared.

**Error Response Format:**
```json
{
  "error": "Error message",
  "detail": "Detailed error information",
  "timestamp": 1700000000000,
  "path": "/endpoint-path"
}
```

**Common Status Codes:**
- `200`: Success
- `400`: Bad Request (invalid parameters)
- `401`: Authentication Required
- `403`: Permission Denied
- `404`: Not Found
- `422`: Validation Error
- `500`: Internal Server Error
- `503`: Service Unavailable

---

## Migration from Flask

The FastAPI implementation replaced the earlier Flask server, but the public contract is no longer a blanket one-for-one Flask mirror.

### Current Contract Policy
- Canonical business routes live under `/api/v1/...`
- Stable operational probes remain versionless at `/health` and `/ping`
- Stable real-time transports remain under `/ws/*`
- Legacy verb-style GCS business routes that were migrated during the 2026-04-03 cleanup are retired rather than preserved indefinitely

### Migration Steps
1. Install dependencies: `pip install fastapi uvicorn pydantic python-multipart`
2. Start FastAPI server: `uvicorn app_fastapi:app --port 5030`
3. Use the canonical `/api/v1/...` contract for new integrations
4. Check [api-modernization-blueprint.md](./api-modernization-blueprint.md) before assuming an older route is still supported

### Advantages of FastAPI
- Async HTTP and streaming primitives
- **Automatic OpenAPI docs** at `/docs` and `/redoc`
- **Type safety** with Pydantic validation
- **WebSocket support** for real-time streaming
- **Async/await** for better concurrency
- **Better error messages** with detailed validation errors

---

## Performance evidence

Capacity and latency require a reproducible deployment/network benchmark. The
shared observation publisher bounds subscribers, frame bytes, pending state and
send time; these implementation limits are not a validated fleet-flight capacity.
Measure source age, retries, bytes, queue wait, CPU/memory and healthy-consumer
isolation. HTTP, stream and command acceptance tests establish different scopes.

---

## Support

- **Documentation:** `/docs` (Swagger UI)
- **Issues:** [GitHub Issues](https://github.com/alireza787b/mavsdk_drone_show/issues)
- **Migration Plan:** See `GCS_SERVER_MIGRATION_PLAN.md`

---

**Last Updated:** 2026-05-27
**Version:** 5.5 (FastAPI)
**Maintainer:** MAVSDK Drone Show Team


### Flight height advisories and Hold receipts

The existing Smart Swarm runtime preview returns an optional `altitude_warning`
for each saved cluster. `samples` carries each member’s explicit source times,
fused MSL reading, observed GPS fix and accumulated planned vertical offset.
`spread_m` compares raw readings. `comparison_spread_m` accounts for the saved
vertical spacing when every compared aircraft has current in-air evidence.
`valid_count` and `expected_count` describe coverage. A single usable reading
yields a null spread. These are read-only observations. The fleet display policy
publishes the same review threshold and sample age. A reported
`rtk_fixed_observed_since_ms` describes the beginning of the GCS’s current
series of fresh fixed samples. The first sample, a source gap or a fix change
leaves duration unknown until a second advancing sample.

Sequential RTL’s latest and per-job GETs expose `hold_confirmation` with
`deadline_at_ms`, `stopped_at_ms`, `confirmed_at_stop`, `pending_at_stop`,
`confirmed_now` and `pending_now` when known. Use the saved stop evidence for
the queue outcome and current receipts for subsequent arrivals. An uncertain
in-flight submission can identify its target in `uncertain_dispatch_hw_id`.
`rtl_dispatched_count` counts commands whose GCS dispatch boundary was
committed. Aircraft acceptance and PX4 mode confirmation are recorded separately
in the command lifecycle. A null count means dispatch coverage is unknown.
The `commands` array carries tracked submissions, including those still
preparing for dispatch. Sequential RTL uses the native flight controller's
`heartbeat_timestamp_ms` for armed and mode checks, with a five-second freshness
window. Hold requires a heartbeat at or after its submission. Companion
presence and other telemetry samples have separate clocks.
Neither lookup replays commands. Direct Return retains its ordinary reviewed
recipients and native PX4 behavior.

For receipt timing, correlate logs by command and aircraft ID. Companion logs
record when the local result becomes ready, waits for the start callback, and
each callback attempt's elapsed time and response status. GCS logs record when
an authenticated callback entered its handler and the elapsed time through
tracker recording. A repeated callback can be accepted without changing the
recorded outcome. Compare elapsed times within each host to avoid clock skew.

## Managed dashboard maps

Authenticated administrators use `GET /api/v1/system/gcs-config/maps` to read
the revision, provider, default layer, styles, key presence and write
availability. Responses omit credential values. Send a reviewed `PUT`
with `revision`, `provider` (auto, leaflet, mapbox or maptiler), `default_layer`,
`mapbox_style` and `maptiler_style`. For `mapbox_token` and `maptiler_key`,
omit or send null to retain the saved value, send an empty string to remove
it, or supply a public browser credential to replace it.
Reload after a revision conflict. The managed dashboard publishes public map
settings to browsers. [Setup and permissions](../guides/mapbox-setup.md)
