# Drone API Server Documentation

**Version:** 5.0 (FastAPI)
**Previous Version:** 1.x (Flask) - Deprecated
**Migration Date:** 2025-11-22
**Status:** Validated development/field-test component; MDS as a whole is not safety-certified or production-ready

---

## Overview

`GET /api/v1/identity` returns the serving companion's `node_uuid`, decimal-string `hw_id`,
`runtime_mode` and `process_boot_id` for enrolled address verification. The process identifier
changes when the serving API restarts. The response uses `Cache-Control: no-store`. Missing or
changed provisioning, a different effective mode, or a hardware identity mismatch returns 409.

Coordinated standalone Takeoff uses the existing preparation/command lifecycle.
Readiness and preparation responses explicitly advertise
`coordinated_takeoff_supported`; absent support is false. Each action owns its
bounded armed wait and authenticated stage callbacks. Conditional group-failure
Hold checks the expected active command and fresh native takeoff state under the
node command lock, without overriding pilot control. See
[Coordinated Takeoff](../guides/coordinated-takeoff.md).

Launch readiness may be action-specific (`mission_type`). For Takeoff and
ground-start Swarm Trajectory (Mission 4), the
prepared observation includes `admission.predicate=takeoff_ground_disarmed`,
its exact native checks and matching mission type. A ready health result alone
does not authorize these ground starts. Both prepare and commit require the
matching mission's native Disarmed + On-ground decision; the trajectory executor
rechecks it before any flight-control command. Pre-ownership rejection does not
trigger Hold, disarm or landing cleanup. Recovery invalidates unused preparations and fences
commit-time installation; replaying the same recovery does not create a new
flight intent. State telemetry exposes PX4 `landed_state`, its timestamp and
age; home-relative altitude is not a substitute for landed state.

Aircraft state can carry `px4_arming_report` for the displayed mode and
`px4_takeoff_arming_report` for PX4 Takeoff. The companion's existing local
MAVLink listener reads the firmware's Events definitions and receives native
check summaries. A completed report provides the mode, arm permission, and
reasons. Its validity is capped at eight seconds, including the report's age
against the bound FC boot clock, allowing one missed refresh. Disconnects, reboot, Events
synchronization loss, and inapplicable mode or armed state clear the observation.

On the shared GCS fleet feed, reports carry a compact verdict and reasons
revision. Details reads the corresponding cached reasons from
`GET /api/v1/fleet/aircraft/{hw_id}/px4-arming-report?revision=…`.
The local observer uses MAVLink sender identity 244/190 for report and
read-only metadata requests. The managed MAVLink route must carry MAVLink 2
and allow reply traffic from the bound PX4 component.

On Overview, grounded aircraft use PX4's arming verdict for the displayed mode.
Airborne aircraft use native flight status: Active is green; Critical, Emergency
and Flight Termination are red. Missing evidence is neutral after the shared
brief-loss grace. Details retains the exact report, source and reasons.

The Drone API Server is a high-performance FastAPI-based server that runs on each drone, providing both HTTP REST endpoints and WebSocket streaming for real-time telemetry. It handles communication with the Ground Control Station (GCS) and serves drone state information, commands, and configuration data.

## API Evolution Note

The native `REBOOT_FC` action checks bounded live connection/disarm evidence
immediately before reboot, including direct CLI invocation. If PX4 landed-state
telemetry is available, it must freshly report ON_GROUND. Missing, stale or
unsafe evidence produces a typed precondition failure without sending reboot;
the legacy force flag cannot bypass it. This guard does not add GPS/health gates
or perform an automatic disarm.

As of the 2026-04-04 drone-contract cleanup, the supported HTTP contract is the canonical `/api/v1/...` surface. The old verb-style drone routes were retired instead of being kept as misleading compatibility aliases.

Use [api-modernization-blueprint.md](./api-modernization-blueprint.md) only for
migration history; this document and the generated OpenAPI schema describe the
current node contract.

### Precision Move admission

The companion accepts one Precision Move (112) at a time. A distinct move
during a pending or running move receives a rejected acknowledgement with
`E203`. The current controller keeps ownership. A Smart Swarm leader may keep
publishing while moving, but another vehicle controller on that leader must
finish first. Repeating a command ID with the same payload retrieves its
existing result, including a rejection. Send a new move only after reviewing
the outcome. Hold, Land and direct RTL retain their normal preemption paths.

Dashboard manual moves supply `expected_move_owner`, the aircraft's observed
`last_control_command_id` or an empty string when there was no owner. A
confirmed preceding move can supply its ID while telemetry catches up.
The companion rejects a mismatch at installation, including a delayed Move
that arrives after Hold. Existing callers can omit this field. Managed Return
uses its own guards.

### Managed Return landing admission

A follower approaching a reviewed landing slot can receive `return_slot` on
its existing authenticated Smart Swarm report. The reply is bound to the
aircraft, session runtime, report sequence, parent, applied revision and
flight. The companion deducts the round trip from the validity window and
checks the current local flight, command, position and Offboard ownership.
It projects the geographic target into its own estimator frame using fresh
global and local fixes at most 200 ms apart. Each local position step is
checked against elapsed time, the horizontal speed limit and the position
deadband. The existing controller retains vertical tracking, yaw, motion limits
and source-loss behavior. Once alignment starts, an expired or withdrawn
target or an implausible local jump causes horizontal braking until a fresh
slot arrives. A matching `return_landing_id` ends correction for that Return.
A selected follower receiving the landing hint brakes on all axes through
the handoff, including a follower without a fixed slot.

The aircraft state advertises `swarm_land_timing_supported`. For an opted-in
settled Return the guarded Land can carry `land_timing` with `issued_at_ms`,
`target_at_ms` and `max_wait_ms`. At receipt the node converts the target to a
local monotonic deadline. Local admission and controller release consume that
window. Duplicate receipts cannot renew it. After SDK discovery the aircraft can
wait in Hold or Position for up to `max_wait_ms` (hard limit 3 seconds).
The node rechecks the installed command, original flight, mode and expiry
immediately before Land. After a wait the mode must still match the initial
SDK observation on a fresh local PX4 heartbeat. This check uses the running
companion stream. A transit or clock discrepancy over 200 ms, a target
outside the allowed wait or a missed window skips the wait. The result reports
the invocation in `final_vehicle_state.landing_timing`. Direct Land has no wait.

Without the hint, Managed Return keeps the original wire payload and idempotency
hash. The node binds a separate local execution guard to the current supervised
Smart Swarm controller. Its existing per-Start anonymous reentry context carries
a child-owned mode observation, bound to process, aircraft, follow identity and
the original Start. Only fresh settled Offboard or internal Hold ownership may
authorize landing; pending entry, takeover, release and supersession clear it.

A short pending transition uses the existing mode-observation deadline before
the command lock. The transaction then rechecks ownership, installs the unchanged
request and records the admitted mode in `swarm_return_step`. After releasing
the old controller, Land checks fresh PX4 mode and the current command ID again.
The native landing check uses local observations and requires no station round trip.

### Key Features

- ✅ **HTTP REST API** - Canonical versioned endpoints
- ✅ **WebSocket Streaming** - Shared real-time observation delivery
- ✅ **Auto-Generated Docs** - Interactive API documentation at `/docs`
- ✅ **Type Validation** - Pydantic models ensure data integrity
- ✅ **Async/Await** - Non-blocking I/O for better performance
- ✅ **CORS Enabled** - Accessible from web dashboards
- ✅ **Canonical Contract** - One current route per domain for UI, runtime tooling, and future MCP layers

### Performance evidence boundary

FastAPI provides async HTTP/WebSocket primitives, but this repository does not
currently publish a reproducible hardware/profile benchmark for request rate,
latency, memory use, or maximum connections. Treat capacity as deployment- and
network-specific. Validate the intended node hardware, telemetry cadence,
authentication posture, and fleet topology before setting operational limits.

---

## Server Configuration

### Default Settings

| Parameter | Value | Description |
|-----------|-------|-------------|
| Host | `0.0.0.0` | Listen on all interfaces |
| Port | `7070` | Default from `MDS_DEFAULT_DRONE_API_PORT`; override per node with `MDS_DRONE_API_PORT` |
| Environment | `development` / `production` | Set via `Params.env_mode` |
| Auto-reload | `False` | Disabled for embedded systems |

### Accessing the Server

The examples below use the default `7070`; replace it with the configured `MDS_DRONE_API_PORT` when a node overrides the port.

**From same network:**
```
http://drone-ip:7070
```

**Interactive API docs:**
```
http://drone-ip:7070/docs
```

**Alternative docs (ReDoc):**
```
http://drone-ip:7070/redoc
```

**OpenAPI schema:**
```
http://drone-ip:7070/openapi.json
```

---

## HTTP REST Endpoints

### 1. Get Drone State

**Endpoint:** `GET /api/v1/drone/state`

**Description:** Retrieve current drone state (snapshot)

**Response:**
```json
{
  "hw_id": 1,
  "telemetry_available": true,
  "telemetry_error": null,
  "telemetry_last_update_age_ms": 100,
  "pos_id": 1,
  "detected_pos_id": 1,
  "state": 0,
  "mission": 0,
  "last_mission": 0,
  "position_lat": 47.397742,
  "position_long": 8.545594,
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
  "global_position_timestamp_ms": 1732270245000,
  "global_position_age_ms": 100,
  "position_source": "global_position_int",
  "position_unavailable_reason": null,
  "distance_to_home_m": 18.4,
  "velocity_north": 0.0,
  "velocity_east": 0.0,
  "velocity_down": 0.0,
  "yaw": 180.5,
  "battery_voltage": 12.6,
  "follow_mode": 0,
  "update_time": 1732270245,
  "timestamp": 1732270245000,
  "flight_mode": 50593792,
  "base_mode": 209,
  "system_status": 4,
  "is_armed": true,
  "is_ready_to_arm": true,
  "home_position_set": true,
  "readiness_status": "ready",
  "readiness_summary": "Ready to fly",
  "readiness_checks": [
    {
      "id": "gps",
      "label": "GPS quality",
      "ready": true,
      "detail": "GPS fix 3, HDOP 0.80",
      "source": "mds_observation"
    }
  ],
  "preflight_blockers": [],
  "preflight_warnings": [],
  "status_messages": [],
  "preflight_last_update": 1732270245000,
  "hdop": 0.8,
  "vdop": 1.2,
  "gps_fix_type": 3,
  "gps_raw_valid": true,
  "gps_raw_timestamp_ms": 1732270245000,
  "gps_raw_age_ms": 100,
  "gps_raw_altitude_m": 488.5,
  "satellites_visible": 12,
  "ip": "192.168.1.100"
}
```

**Use Case:** Get current drone state for polling-based GCS

**Recommended For:** GCS polling, validator tooling, and direct operator diagnostics

Readiness fields:
- `is_ready_to_arm` is a compatibility boolean for the MDS telemetry observations. Use the native arm result for PX4 arming decisions.
- `smart_swarm_start_admission` is a read-only node decision shared with
  Smart Swarm command admission: `hw_id`, `status` (`ready`, `waiting`,
  `blocked`, `unknown`), `reason_code`, `message`, `observed_at_ms`,
  `valid_for_ms`, `source` (`mds_observation` or `coordination`), and optional `detail` and `error_code`. The decision reflects action ownership and
  existing fresh airborne evidence, not a reservation or proof of engagement.
  HTTP and WebSocket state snapshots expose the same field. Missing fields
  from older nodes are unknown to a Start review, not implicitly ready.
- `smart_swarm_reference_admission` uses the same native airborne, freshness and
  recovery rules for an uncommanded upstream data source. Unlike a new Start,
  an already-active leader role is permitted. New decisions advertise
  `scoped_start_supported=true`; older nodes default unsupported for selected
  Start requiring references. `smart_swarm_active` and `follow_mode` expose the
  current live role for source-chain verification, not a second formation plan.
- `readiness_status`, `readiness_summary`, and `preflight_warnings` describe MDS telemetry observations. The node publishes recent PX4 `STATUSTEXT` in `status_messages`.
- `gps_raw_valid` is raw GPS evidence from `GPS_RAW_INT`; it does not prove the drone has a usable mappable position.
- `gps_raw_altitude_m` is raw GPS altitude above MSL from `GPS_RAW_INT`. It can be shown as an altitude fallback while map placement remains unavailable.
- `global_position_valid` is true only after PX4 publishes a finite, non-zero `GLOBAL_POSITION_INT` coordinate. If GPS reports a fix but global position is not valid, keep map placement and `distance_to_home_m` unavailable.
- `relative_altitude_m` and the `relative_home` altitude source are available only after PX4 authoritatively reports `home_position_set=true`. A raw `GLOBAL_POSITION_INT.relative_alt` received before that point is not presented as home-relative altitude; the display policy falls back to local NED, barometric, or clearly labeled MSL altitude.
- `distance_to_home_m` is the horizontal great-circle distance from current valid LLA to PX4's authoritative home position. It is `null` until both current position and `home_position_set=true` are available; a local fallback cache is never presented as PX4 home.

---

### 2. Send Command

**Endpoint:** `POST /api/v1/drone/commands`

**Description:** Receive command from GCS

Identified commands are durably consumed before installation. Restart recovery
returns retained terminal evidence or an unknown outcome without reinstalling
the command. See [authority and restart boundaries](../guides/pilot-authority-and-recovery.md).

**Request Body:**
```json
{
  "mission_type": 10,
  "trigger_time": 1732270300,
  "command_id": "5c6c136a-0ea2-41ba-a00f-0e632c3c4418",
  "takeoff_altitude": 10
}
```

**Response:**
```json
{
  "status": "accepted",
  "command_id": "5c6c136a-0ea2-41ba-a00f-0e632c3c4418",
  "hw_id": "1",
  "pos_id": 1,
  "current_state": 0,
  "new_state": 1,
  "mission_type": 10,
  "trigger_time": 1732270300,
  "message": "Command TAKE_OFF accepted for immediate execution",
  "error_code": null,
  "error_detail": null,
  "timestamp": 1732270245000
}
```

The drone API returns structured ACKs for both accepted and rejected commands. A rejected command still uses HTTP 200 and places the reason in `status`, `error_code`, and `error_detail`.

Preferred mission encoding:
- canonical request fields are `mission_type` and `trigger_time`.
- legacy aliases such as `missionType` and `triggerTime` are rejected. GCS and
  direct integrations send the canonical snake_case contract.
- GCS-to-drone traffic should stay on numeric mission codes for consistency.

Launch admission and arming

- The live armability endpoint retains its legacy response shape.
  `observation.launch_admission` carries the operation decision used by
  command-bound preparation and commit. `observation.findings` carries
  advisory diagnostics independently. `ready` mirrors operation admission
  and has a bounded lease. Fresh disarmed and on-ground proof is required
  for Independent/Coordinated Takeoff and Swarm Trajectory. Independent
  Takeoff uses direct command submission; the aircraft checks native ground
  state before arming and before Takeoff, then verifies its outcome.
  The optional `include_px4_report=true` query returns the latest decoded
  native Events report, or a null report if none is available.
- The arm RPC supplies the current PX4 result. A native denial reports
  `ARM_COMMAND_DENIED` with source `px4`. An unknown acknowledgement
  reports `ARM_ACK_UNAVAILABLE` and is not retried automatically.

Action safety and interruption contract

- Takeoff, Hold, Arm/Disarm Ground Test, and the live-armability probe use one
  connection-bound safety snapshot. Each field reports local receipt age and,
  when the MAVSDK sample exposes it, source timestamp age or boot-clock value. A missing
  source clock is `unknown`; it is never represented as age zero.
- A disconnect during sampling invalidates the complete snapshot, even if the
  link reconnects before the response. A new post-reconnect observation is
  required. Source boot-clock rollback and mixed stale/fresh fields also fail
  closed.
- The action subprocess handles `SIGTERM` and `SIGINT` cooperatively. If
  TAKE_OFF or the ground test has crossed its arm boundary, it receives one
  fixed, shielded cleanup window to confirm LAND/disarm before emitting its
  terminal result. Repeated signals do not cancel that cleanup.
- Recovery replacement grants TAKE_OFF/TEST the action cleanup grace. Emergency
  Stop remains immediate; if it must force-kill either action, the prior
  command is reported as `superseded_cleanup_unconfirmed` rather than implying
  a verified safe final state.

---

### 3. Get Home Position

**Endpoint:** `GET /api/v1/navigation/home`

QuickScout uses `?require_px4=true` to acquire the actual home altitude for
waypoint conversion. The endpoint returns HTTP 404 until a PX4 home is available.

**Description:** Get drone home position

**Response:**
```json
{
  "latitude": 47.397742,
  "longitude": 8.545594,
  "altitude": 488.0,
  "timestamp": 1732270245000
}
```

---

### 4. Get GPS Global Origin

**Endpoint:** `GET /api/v1/navigation/global-origin`

**Description:** Get GPS global origin from autopilot

`timestamp` is the companion receipt time of the cached native origin, never
the HTTP read time. Legacy caches without a receipt use `0` (unknown age).
An observed FC reboot, lost native heartbeat or listener reset clears the cache;
the endpoint returns 404 until a new origin arrives.

**Response:**
```json
{
  "latitude": 47.397742,
  "longitude": 8.545594,
  "altitude": 488.0,
  "origin_time_usec": 1732270245000000,
  "timestamp": 1732270245000
}
```

---

### 5. PX4 Parameters

The drone-side PX4 parameter routes are the vehicle-local MAVSDK facade behind the higher-level GCS workflow. Operators and dashboard clients should use the GCS `px4-params` routes instead of calling these directly.

#### `GET /api/v1/px4-params/policy`
Return the local policy envelope, including docs-link configuration and mutation safety policy.

#### `POST /api/v1/px4-params/snapshots/refresh`
Fetch a fresh snapshot directly from the local PX4 vehicle.

**Request:**
```json
{
  "component_id": 1
}
```

#### `GET /api/v1/px4-params/snapshots/current`
Return the most recent locally cached snapshot. Returns `404` if no snapshot has been refreshed yet.

#### `GET /api/v1/px4-params/values/{name}`
Read one PX4 parameter directly from the local vehicle.

#### `PATCH /api/v1/px4-params/values/{name}`
Write one PX4 parameter and optionally verify readback.

**Request:**
```json
{
  "component_id": 1,
  "value_type": "int",
  "value": 4,
  "verify_readback": true
}
```

#### `POST /api/v1/px4-params/patches/apply`
Apply a multi-parameter patch to the local PX4 vehicle.

Reviewed GCS operations additionally supply `operation_id`, `expected_hw_id` and
an `expected_current_value` for each entry. The native service checks hardware,
component, actual parameter type and expected values under its operation lock.
The configured disarmed requirement is checked from live native state before
writing; missing/cached default state is not confirmed disarm.

Native receipts persist before mutation. Repeating the same operation identity
returns its recorded result; a conflicting payload is rejected. Interrupted or
uncertain writes are lookup-only, not automatically replayed. Per-entry results
separate write acknowledgment, actual readback, mismatch and unavailable evidence;
`applied` and `verified` are not interchangeable. A patch can be partial.

Notes:
- the default safety policy requires confirmed disarm for writes; browsing and
  reads do not add GPS or navigation-readiness gates
- docs links are generated from the configured PX4 docs version and the parameter anchor, not from live web scraping
- metadata beyond live name/type/value is best-effort; source and authoritative
  fields are explicit, and documentation fallback does not authorize limits
- these routes exist as the vehicle-local MAVSDK facade; dashboard and operator flows should still go through the GCS `px4-params` routes so snapshots, diffs, imports, and batch jobs stay tracked in one place

---

### 5. Get Git Status

**Endpoint:** `GET /api/v1/git/status`

The response also includes `smart_swarm_policy`: the running leader-loss strategy,
recovery wait/stability times, and hard-stale threshold. Use this read-only
evidence together with its horizontal/vertical speed, acceleration, and jerk
limits (`max_horizontal_speed_m_s`, `max_vertical_speed_m_s`,
`max_acceleration_m_s2`, `max_jerk_m_s3`). Use the effective running values as
evidence after a code/settings update; a matching Git revision alone does not
prove which environment overrides a running node loaded.

**Description:** Get current git status of drone repository

**Response:**
```json
{
  "branch": "main-candidate",
  "commit": "29d1ba0abc123...",
  "author_name": "Developer Name",
  "author_email": "dev@example.com",
  "commit_date": "2025-11-22T10:30:00+00:00",
  "commit_message": "refactor: Migrate to FastAPI",
  "remote_url": "git@github.com:alireza787b/mavsdk_drone_show.git",
  "tracking_branch": "origin/main-candidate",
  "status": "clean",
  "uncommitted_changes": [],
  "commits_ahead": 0,
  "commits_behind": 0,
  "mavlink_runtime": {
    "management_mode": "local",
    "ref": "v3.0.8",
    "router_service_status": "active",
    "desired_config_hash": "9c4d...",
    "applied_config_hash": "9c4d...",
    "config_hash_match": true
  },
  "connectivity_runtime": {
    "backend": "none",
    "ref": "v2.1.9",
    "profile_hash": null,
    "config_hash_match": null
  }
}
```

Notes:
- `tracking_branch` may be empty on detached worktrees or custom local branches
  without an upstream; this is not an error
- `commits_ahead` / `commits_behind` remain `0` when no tracking branch exists
- the drone route now uses the shared Git manager contract, so drone and GCS
  git-status semantics stay aligned
- managed sidecar hash fields are drift markers for Fleet Ops; they do not
  expose profile contents, Wi-Fi secrets, token values, or SSH key paths

---

### 6. Node Environment

#### `GET /api/v1/system/env`

Inspect registry-backed `/etc/mds/local.env` values on the local node. Secret
values are redacted, and the response includes registry metadata, unknown keys,
deprecated keys, and the compact env posture summary also reported in
`GET /api/v1/git/status`.

#### `PUT /api/v1/system/env`

Persist one or more registry-approved node-local env values.

**Request:**
```json
{
  "updates": {
    "MDS_CONNECTIVITY_BACKEND": "smart-wifi-manager"
  },
  "dry_run": false
}
```

Policy:
- only registered node-scope keys are accepted
- raw secrets are never accepted through this API
- `dry_run=true` validates without writing
- the response reports `restart_required` and `apply_actions`; operators should
  restart/reconcile the relevant node service when required
- the normal dashboard path is through the GCS proxy:
  `GET/PUT /api/v1/system/env/fleet/nodes/{hw_id}`

---

### Onboard PX4 ULogs

The drone API exposes file-backed PX4 ULogs through a bounded local service.
Dashboard users and external integrations should call the corresponding GCS
`/api/logs/drone/{drone_id}/ulog/...` routes. Direct drone routes are the trusted
GCS-to-node contract and are not a public client surface.

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/v1/ulog/policy` | `GET` | Report capability, disarm policy, and staging posture |
| `/api/v1/ulog/files` | `GET` | List metadata for available onboard ULogs |
| `/api/v1/ulog/files/{log_id}/summary` | `GET` | Return schema-versioned derived metrics without raw content |
| `/api/v1/ulog/files/{log_id}/download` | `POST` | Create one bounded raw staging job |
| `/api/v1/ulog/downloads/{job_id}` | `GET` | Read raw-job progress |
| `/api/v1/ulog/downloads/{job_id}` | `DELETE` | Delete the job and staged file |
| `/api/v1/ulog/downloads/{job_id}/content` | `GET` | Stream the staged file |
| `/api/v1/ulog/erase-all` | `POST` | Erase file-backed onboard ULogs under disarm policy |

The stock zero-config lab posture leaves direct node ULog routes open on the
trusted deployment network and emits a warning when they are used. Configuring
`MDS_GCS_API_TOKEN_FILE` hardens the complete node ULog namespace: every request
then requires a short-lived `X-MDS-Machine-Credential` issued by the GCS. The
credential expires after 15 seconds, is bound to the target hardware identity
and one ULog operation, and is single-use at the node. The GCS derives it from
an active `drone`-scoped API token; the node verifies it using that root-readable
token file. A configured but unreadable token fails closed.

Raw-job calls additionally require the transient `X-MDS-ULog-Job-Token`
capability supplied by the trusted GCS. The node stores only its hash and
returns `404` for a mismatched capability so job existence is not disclosed.
The dashboard receives neither this capability nor the drone-local job id; it
receives a signed opaque GCS handle bound to the authenticated actor and drone.

`POST /api/v1/ulog/files/{log_id}/download` accepts an optional `request_id`
(1–128 ASCII letters/digits plus `_.:-`, beginning with a letter/digit) alongside
the existing optional `pos_id`. GCS supplies a stable request ID and capability
before native staging. Repeating that identity and immutable file/runtime scope
returns the existing job without re-listing or scheduling another transfer;
conflicting reuse returns `409`. A small durable metadata claim survives native
restart, but staged jobs do not: a claimed identity without runtime job state is
unavailable/unknown, never permission to recreate it. Direct legacy calls that
omit `request_id` retain one new job per create call.

Admission rejection for an identified create is durably fenced before the node
returns request-bound rejection evidence, authenticated with the existing
transient job capability. An already claimed/accepted identity cannot acquire
that rejection proof. The GCS marks a request terminally rejected only after
verifying this evidence; an unmarked `409` or lost response remains unknown.

Under the configured download/erase disarm policy, native execution checks
confirmed fresh disarm immediately before staging/copy, the MAVSDK download, or
erase. Filesystem fallback and summary-internal staging use the same guard.
Missing/stale evidence is not disarm; these checks add no GPS gate and do not
disarm aircraft. Inventory and existing-job recovery remain reads, not new
staging authority.

Summary parsing runs in an isolated, killable child process with configured
input, memory, concurrency, and wall-clock limits. Raw transfers enforce
per-file and aggregate limits, disk reserve, total and idle deadlines, job
retention, and active-task shutdown cleanup. An open content stream holds a
lease on its verified file descriptor, so expiry or deletion cannot replace or
remove the staged file mid-transfer. See
[logging-system.md](../guides/logging-system.md) for the canonical policy,
environment settings, GCS routes, MCP tools, and error mapping.

---

### 7. Health

**Primary Endpoint:** `GET /api/v1/system/health`

**Operational Alias:** `GET /ping`

**Description:** Health check endpoint

**Response:**
```json
{
  "status": "ok",
  "timestamp": 1732270245000,
  "version": "5.0.31"
}
```

---

### 7. Get Position Deviation

**Endpoint:** `GET /api/v1/navigation/position-deviation`

**Description:** Calculate deviation from expected position

**Response:**
```json
{
  "deviation_north": 0.5,
  "deviation_east": -0.3,
  "total_deviation": 0.58,
  "within_acceptable_range": true
}
```

**Use Case:** Verify drone is at correct starting position before mission

---

### 8. Get Network Status

**Endpoint:** `GET /api/v1/network/status`

**Description:** Get current network connectivity information

**Response:**
```json
{
  "wifi": {
    "ssid": "DroneNet5G",
    "signal_strength_percent": 85
  },
  "ethernet": {
    "interface": "eth0",
    "connection_name": "Wired connection 1"
  },
  "timestamp": 1732270245000
}
```

---

### 9. Get Swarm Data

The live motion routes are `GET /api/v1/swarm/state` and `WS /ws/swarm-state`.
They carry independent `global_position_timestamp_ms` and
`attitude_timestamp_ms` (companion receipt epoch milliseconds). Only a valid
ATTITUDE message refreshes heading age; heartbeat/position traffic does not.
`yaw_rate_deg_s` is Euler heading rate computed from ATTITUDE roll, pitch and
body-axis rates, not simply body-z angular velocity. It is nullable when
unavailable, allowing the follower to derive rate from successive heading-source
timestamps. Heading prediction uses that independent attitude clock and the
existing bounded prediction horizon. Both transports preserve the
same fields. Smart Swarm requires fresh finite position and heading; mixed
versions missing the attitude timestamp must be synchronized before testing.
See [Smart Swarm motion policy](../features/smart-swarm.md#motion-profile-and-heading-freshness).

The native state also carries `capture_activity` schema version 1: current MDS
state/mission, PX4 mode, whether a Smart Swarm controller is active, timestamped
armed/landed evidence and a node-derived `valid_for_ms` lifetime. The GCS subtracts
round-trip and collection time rather than comparing host wall clocks. Activity
freshness follows the native MAVLink policy, separately from the faster position
and heading sample ages. `follow_mode` may describe a saved assignment and is
not proof that following is active. Consumers must not infer inactivity from
missing fields on an older node.

For active assignments the motion response includes `session_id`, `runtime_id`
and `applied_revision` when available. `GET /api/v1/swarm/observation`
serves the [optional observation relay](../features/smart-swarm.md#optional-leader-observation-relay).
A leader signs its current native sample. An approved peer fetches only that
fixed route from its enrolled leader and adds its own proof over the original
bytes. One read may be in flight per grant. The relay never requests another
relay. The caller verifies both proofs, the current approvals, process, runtime,
session, frame, formation and native motion clocks. Changing a follower's
assignment while a request is pending invalidates its reply.

**Endpoint:** `GET /api/v1/swarm/config`

**Description:** Get swarm configuration (leader/follower relationships)

**Response:**
```json
[
  {
    "hw_id": "1",
    "follow": "0",
    "offset_x": "0",
    "offset_y": "0",
    "offset_z": "0",
    "frame": "ned"
  },
  {
    "hw_id": "2",
    "follow": "1",
    "offset_x": "5.0",
    "offset_y": "0.0",
    "offset_z": "0.0",
    "frame": "body"
  }
]
```

---

### 10. Get Local Position NED

**Endpoint:** `GET /api/v1/telemetry/local-position`

**Description:** Get LOCAL_POSITION_NED data from MAVLink

**Response:**
```json
{
  "time_boot_ms": 12345678,
  "x": 0.5,
  "y": -0.3,
  "z": -5.2,
  "vx": 0.0,
  "vy": 0.0,
  "vz": 0.0,
  "timestamp": 1732270245000
}
```

**Coordinate System:** North-East-Down (NED)

---

## WebSocket Endpoint (Real-Time Streaming)

### WebSocket Drone State Stream

**Endpoint:** `WS /ws/drone-state`

**Description:** Real-time drone state streaming (recommended for GCS)

The GCS prefers this stream only after a valid identity-matching state sample.
HTTP acquisition continues during connection attempts and resumes when useful
state is absent; an open socket alone is not live telemetry. Both paths preserve
native sample timestamps. HTTP remains a supported resource for other clients.

The node produces and encodes one state generation for all subscribers at the
configured cadence, with one pending latest frame per client, a subscriber cap
and a bounded send deadline. Intermediate observations can coalesce; this is not
an event archive or command channel. It does not establish simultaneous native
sensor sampling. Bandwidth/latency savings depend on payload, link and consumers,
not a universal percentage or millisecond guarantee.

### Connection URL

```
ws://drone-ip:7070/ws/drone-state
```

### Update Frequency

**Default:** 1 Hz (1 message per second)

The general state stream remains 1 Hz. Smart Swarm motion uses its separate
configured `/ws/swarm-state` cadence and direct follower-to-leader path, not this
supervisory stream. Changing a browser rate does not change flight-control rates.

### Current Contract

- When state is available, each WebSocket message uses the same canonical
  payload shape as `GET /api/v1/drone/state`.
- The typed contract retains `hw_id` and native `telemetry_available`, error and
  sample-age fields. Unknown availability remains `null`; no FC sample time
  produces `timestamp: 0`, never a manufactured publication timestamp.
- When state is temporarily unavailable, the server sends the sentinel payload
  `{"error": "Drone state not available", "timestamp": ...}`.
- This endpoint is currently a one-way monitoring stream. Command submission
  remains the HTTP route `POST /api/v1/drone/commands`.

Connection admission, snapshot size and send deadlines are bounded. A slow or
disconnected viewer cannot create an unlimited historical telemetry backlog.
The node's encoded state-frame budget is 1 MiB; oversize or nonfinite source
state produces an unavailable sentinel, not a truncated or apparently healthy
snapshot.

### Data Format

Same as HTTP `/api/v1/drone/state` endpoint - JSON format with all telemetry fields.

### Usage Examples

#### JavaScript (Browser)

```javascript
const ws = new WebSocket('ws://192.168.1.100:7070/ws/drone-state');

ws.onopen = () => {
    console.log('Connected to drone');
};

ws.onmessage = (event) => {
    const droneState = JSON.parse(event.data);
    console.log('Drone state:', droneState);

    // Update UI
    document.getElementById('altitude').textContent = droneState.position_alt;
    document.getElementById('battery').textContent = droneState.battery_voltage;
};

ws.onerror = (error) => {
    console.error('WebSocket error:', error);
};

ws.onclose = () => {
    console.log('Disconnected from drone');
};
```

#### Python (asyncio + websockets)

```python
import asyncio
import websockets
import json

async def monitor_drone(drone_ip):
    uri = f"ws://{drone_ip}:7070/ws/drone-state"

    async with websockets.connect(uri) as websocket:
        print(f"Connected to drone at {drone_ip}")

        while True:
            try:
                message = await websocket.recv()
                state = json.loads(message)

                print(f"Altitude: {state['position_alt']:.2f}m")
                print(f"Battery: {state['battery_voltage']:.1f}V")
                print(f"GPS Fix: {state['gps_fix_type']}")
                print("-" * 40)

            except websockets.exceptions.ConnectionClosed:
                print("Connection closed")
                break

# Run
asyncio.run(monitor_drone("192.168.1.100"))
```

#### Python (websockets library - simpler)

```python
import websockets
import json
import asyncio

async def monitor():
    async with websockets.connect('ws://192.168.1.100:7070/ws/drone-state') as ws:
        async for message in ws:
            state = json.loads(message)
            print(f"Drone {state['pos_id']}: Alt={state['position_alt']:.2f}m")

asyncio.run(monitor())
```

#### Python (Monitoring Multiple Drones)

```python
import asyncio
import websockets
import json

async def monitor_drone(drone_id, drone_ip):
    uri = f"ws://{drone_ip}:7070/ws/drone-state"

    async with websockets.connect(uri) as websocket:
        async for message in websocket:
            state = json.loads(message)
            print(f"[Drone {drone_id}] Alt: {state['position_alt']:.2f}m | "
                  f"Battery: {state['battery_voltage']:.1f}V | "
                  f"Armed: {state['is_armed']}")

async def monitor_swarm(drones):
    """Monitor multiple drones concurrently"""
    tasks = [
        monitor_drone(drone_id, ip)
        for drone_id, ip in drones.items()
    ]
    await asyncio.gather(*tasks)

# Run
drones = {
    1: "192.168.1.101",
    2: "192.168.1.102",
    3: "192.168.1.103"
}

asyncio.run(monitor_swarm(drones))
```

---

## API Authentication

The drone API remains a private-network service. Broad bearer-token enforcement
for legacy node routes depends on the deployment's GCS API-auth posture. The
stock lab/demo profile is intentionally zero-configuration and trusted-network
only. Once `MDS_GCS_API_TOKEN_FILE` is configured, the entire
`/api/v1/ulog/...` namespace requires the short-lived, operation-bound GCS
machine credential described above. Raw ULog jobs also require their per-job
capability in both postures.

Use a private overlay or VPN and host firewall rules. Do not expose the drone
API directly to the public internet, and do not call node ULog routes from a
browser or external integration; use the authenticated GCS proxy.

---

## Error Handling

### HTTP Errors

| Status Code | Description |
|-------------|-------------|
| 200 | Success |
| 400 | Bad Request (invalid input) |
| 401 | Required machine credential or job capability is missing, expired, replayed, or invalid |
| 404 | Not Found (data not available) |
| 409 | Runtime conflict, unsafe state, or active ULog transfer |
| 413 | ULog input exceeds a configured parser/transfer limit |
| 503 | Required dependency or node machine authentication is unavailable |
| 507 | ULog staging capacity or disk reserve is unavailable |
| 500 | Internal Server Error |

### Error Response Format

```json
{
  "detail": "Error description"
}
```

### WebSocket Errors

If drone state is unavailable:
```json
{
  "error": "Drone state not available",
  "timestamp": 1732270245000
}
```

---

## Testing the API

### Manual Testing

#### 1. Test HTTP Endpoints

```bash
# Ping
curl http://192.168.1.100:7070/ping

# Get drone state
curl http://192.168.1.100:7070/api/v1/drone/state

# Send command
curl -X POST http://192.168.1.100:7070/api/v1/drone/commands \
  -H "Content-Type: application/json" \
  -d '{"mission_type": 10, "trigger_time": 0}'
```

#### 2. Test WebSocket (websocat tool)

```bash
# Install websocat
# macOS: brew install websocat
# Linux: cargo install websocat

# Connect to WebSocket
websocat ws://192.168.1.100:7070/ws/drone-state
```

#### 3. Interactive API Documentation

Visit `http://drone-ip:7070/docs` in browser:
- Try out all endpoints
- See request/response schemas
- Test with real drone

---

## Migration from Flask (v1.x)

### What Changed

| Feature | Flask (v1.x) | FastAPI (v2.0) |
|---------|-------------|----------------|
| Module name | `flask_handler.py` | `drone_api_server.py` |
| Class name | retired Flask server | `DroneAPIServer` |
| WebSocket | ❌ Not supported | ✅ Supported |
| API docs | ❌ Manual | ✅ Auto-generated at `/docs` |
| Type validation | ❌ Manual | ✅ Pydantic models |
| Async support | ❌ No | ✅ Yes |

### What Stayed the Same

- ✅ Default port number (`7070`, configurable through `MDS_DRONE_API_PORT`)
- ✅ WebSocket route (`/ws/drone-state`)
- ✅ CORS configuration
- ✅ Core request/response payload shapes preserved while routes were canonicalized

The obsolete `FlaskHandler` class alias has been removed. Runtime code and
extensions must import `DroneAPIServer`; keeping two names for the same current
server obscured ownership without preserving a supported HTTP contract.

---

## Performance Tuning

### WebSocket Update Rate

**Location:** `src/drone_api_server.py:473`

```python
await asyncio.sleep(1.0)  # 1 Hz (default)
```

**Recommendations:**

| Use Case | Update Rate | Sleep Value |
|----------|-------------|-------------|
| Precision flight monitoring | 10 Hz | `0.1` |
| Standard telemetry | 1 Hz | `1.0` |
| Bandwidth-constrained | 0.5 Hz | `2.0` |
| Low-priority monitoring | 0.2 Hz | `5.0` |

### Concurrent connections

Connection capacity is deliberately not stated as a universal number. Measure
it on the intended node hardware and network with the same telemetry cadence,
TLS/authentication, and reconnect behavior used in deployment.

---

## Troubleshooting

### Common Issues

#### 1. Connection Refused

**Symptom:** `Connection refused` error

**Solutions:**
- Verify server is running: `ps aux | grep drone_api_server`
- Check firewall: `sudo ufw status`
- Verify port: `netstat -tulpn | grep "${MDS_DRONE_API_PORT:-7070}"`

#### 2. WebSocket Connection Drops

**Symptom:** WebSocket disconnects frequently

**Solutions:**
- Check network stability
- Increase TCP timeout
- Add reconnection logic in client
- Check drone CPU usage

#### 3. State Data Not Updating

**Symptom:** `/api/v1/drone/state` returns stale data

**Solutions:**
- Verify DroneCommunicator is running
- Check MAVLink connection
- Review coordinator.py logs

---

## Related Documentation

### Internal Docs
- [Backend Analysis Report](../../BACKEND_ANALYSIS_REPORT.md) - Complete backend architecture
- [GCS Server API](./gcs-api-server.md) - Ground Control Station API
- [Swarm Trajectory](../features/swarm-trajectory.md) - Swarm mission coordination

### Auto-Generated Docs
- **Interactive API Docs:** `http://drone-ip:7070/docs` (Swagger UI)
- **Alternative Docs:** `http://drone-ip:7070/redoc` (ReDoc)
- **OpenAPI Schema:** `http://drone-ip:7070/openapi.json`

### External Resources
- [FastAPI Documentation](https://fastapi.tiangolo.com/)
- [WebSocket Protocol](https://datatracker.ietf.org/doc/html/rfc6455)
- [Pydantic Models](https://docs.pydantic.dev/)

---

## Version History

| Version | Date | Changes |
|---------|------|---------|
| 2.0.0 | 2025-11-22 | ✅ Migrated to FastAPI, added WebSocket support |
| 1.x | 2024-2025 | Flask-based implementation (deprecated) |

---

## Future Enhancements

### Planned Features
- [ ] Broader per-route bearer-token coverage for remaining trusted-network node APIs
- [ ] GraphQL endpoint for flexible queries
- [ ] Binary protocol option (MessagePack/Protobuf)
- [ ] Command acknowledgment via WebSocket
- [ ] Multi-stream WebSocket (telemetry + video)
- [ ] Compression support for bandwidth optimization

### Performance Goals
- Target: 5,000 req/s per drone
- Target: 10,000 concurrent WebSocket connections
- Target: Sub-1ms latency for local requests

These are aspirational targets, not current capability claims. Any promoted
limit requires a checked-in benchmark procedure, environment description, and
reproducible result artifact.

---

## Support

**Issues:** Report at [GitHub Issues](https://github.com/alireza787b/mavsdk_drone_show/issues)

**Questions:** See `/help` in main README

---

**Last Updated:** 2026-04-04
**Maintainer:** MAVSDK Drone Show Team
**License:** Same as main project
