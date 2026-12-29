# Unified Logging System Guide

> **Package:** `mds_logging/` at repo root
> **Python:** 3.8+ (uses `from __future__ import annotations`)
> **Format:** JSONL (file) + colored text (console)

## Architecture

PX4 status text is retained as an event; its severity is not itself evidence
of a failed current launch check. Classification must match complete phrases:
`Arming denied` is a launch blocker, while `Disarming denied: not landed` is
a distinct in-flight event and must not match the embedded substring `arming
denied`. Preserve the latter in history and investigate its command/RC source;
do not hide it or relax native disarm protection.

For field evidence collection, distinguish the node's staged ULog job from the
file saved on the analysis host. Download status responses wrap state inside
`job`; `job.status == "ready"` is not proof the client has fetched the bytes.
Only confirm shutdown after every selected flight file matches its expected
size, has a valid ULog header and has a recorded checksum. Preserve partial
coverage explicitly on failure. ULog inventory dates may describe file ending;
use embedded GPS/boot timestamps to align the actual flight, not file recency.

Communications diagnostics distinguish transport recovery from aircraft state.
An open/silent WS is not fresh FC evidence, and an HTTP success receipt is not
command execution. The shared observation stream is latest-state delivery, not
a log archive: skipped generations are expected for slow readers. Retain native
source times and consult unified node/GCS logs when investigating a gap; do not
tune flight gains or suppress a native blocker to conceal a transport failure.

All MDS components share a single logging contract via the `mds_logging` package:

```
mds_logging/
  __init__.py     # Public API: get_logger(), set_session(), set_source()
  schema.py       # JSONL field definitions and validation
  constants.py    # Environment variable config (MDS_LOG_* prefix)
  formatter.py    # JSONLFormatter (file) + ConsoleFormatter (terminal)
  session.py      # Session lifecycle: create, list, cleanup
  handlers.py     # SessionFileHandler + WatcherHandler
  watcher.py      # In-memory pub/sub for SSE streaming
  registry.py     # Component self-registration
  cli.py          # Shared CLI flags (--verbose, --debug, --quiet, etc.)
  drone.py        # init_drone_logging() — drone-side init
  server.py       # init_server_logging() — GCS server init
```

## Quick Start

### Drone-side component

```python
from mds_logging.drone import init_drone_logging
from mds_logging import get_logger, register_component

register_component("my_component", "drone", "What this component does")
init_drone_logging(drone_id=5)
logger = get_logger("my_component")

logger.info("System ready")
logger.warning("Low battery", extra={"mds_extra": {"voltage": 11.2}})
```

### GCS server component

```python
from mds_logging.server import init_server_logging
from mds_logging import get_logger, register_component

register_component("my_api", "gcs", "REST API endpoints")
init_server_logging()
logger = get_logger("my_api")

logger.info("Server started on port 5030")
```

### Module that doesn't own initialization

```python
from mds_logging import get_logger

logger = get_logger("my_module")
logger.debug("Processing data")
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `MDS_LOG_LEVEL` | `INFO` | Console log level (DEBUG, INFO, WARNING, ERROR, CRITICAL) |
| `MDS_LOG_FILE_LEVEL` | `DEBUG` | File log level |
| `MDS_LOG_MAX_SESSIONS` | `10` | Maximum previous session files to keep at startup. Zero clears all previous sessions. |
| `MDS_LOG_MAX_SIZE_MB` | `100` | Total session-log budget in MiB during startup cleanup. Cleanup preserves the newest remaining session. |
| `MDS_LOG_DIR` | `logs/sessions` | Session log directory. Fresh GCS installations set an absolute path under the station runtime directory. |
| `MDS_LOG_CONSOLE_FORMAT` | `text` | Console format: `text` (colored) or `json` |
| `MDS_LOG_FLUSH` | `true` | Flush file handler after every line |

Both retention limits accept whole numbers of zero or greater. A zero size budget keeps the newest remaining session. If either installed value is invalid, startup logs a warning, preserves existing sessions and starts a new one. Correct the installation setting to resume cleanup on the next start. These limits apply to MDS session logs. Downloaded PX4 ULogs have separate retention controls.

Launcher defaults:
- Dashboard/GCS launchers default console logging to `INFO` in both development and production.
- Dashboard/GCS launchers set that console level through `MDS_GCS_CONSOLE_LOG_LEVEL`, so inherited shell state does not silently change first-run/operator behavior.
- If you want deeper live GCS console traces, set `MDS_GCS_CONSOLE_LOG_LEVEL=DEBUG` before launch.
- SITL drone containers default console logging to `INFO`, or `DEBUG` when started with `startup_sitl.sh --verbose`.
- File/session logging stays at `DEBUG` by default in all modes so historical analysis still has full detail.

### Deprecated (still supported via shim)

| Old Variable | Maps To |
|-------------|---------|
| `DRONE_LOG_LEVEL` | `MDS_LOG_LEVEL` |
| `DRONE_LOG_FILE` | `MDS_LOG_DIR` |

### Older Python logging settings

The GCS classifies HTTP request logs by route and response status in [request_logging.py](../../gcs-server/request_logging.py). Telemetry polling has its own [error and recovery logging](../../gcs-server/telemetry.py). Console verbosity is controlled by `MDS_LOG_LEVEL`.

The following legacy `Params` attributes had no reader in either repository. They have been removed from the modernization branch. An external script that reads one of these names directly needs updating. Existing environment files and exported settings profiles require no conversion for these names.

- The unused interval names were `TELEMETRY_REPORT_INTERVAL`, `GIT_STATUS_REPORT_INTERVAL`, `STATUS_DASHBOARD_INTERVAL` and `HEALTH_CHECK_INTERVAL`.
- The unused request-log options were `LOG_ROUTINE_API_CALLS`, `API_ERROR_LOG_THRESHOLD` and `LOG_SUCCESSFUL_COMMANDS`.
- `MAX_LOG_FILES` was also unused. GCS and companion startup read `MDS_LOG_MAX_SESSIONS` and `MDS_LOG_MAX_SIZE_MB` to enforce session retention.

## CLI Flags

Add to any argparse-based script:

```python
from mds_logging.cli import add_log_arguments, apply_log_args

parser = argparse.ArgumentParser()
add_log_arguments(parser)
args = parser.parse_args()
apply_log_args(args)
```

Available flags:
- `--verbose` / `--debug` — Set console level to DEBUG
- `--quiet` — Set console level to WARNING
- `--log-dir PATH` — Override log directory
- `--log-json` — Output JSON to console instead of colored text

## Session Management

Sessions are named `s_YYYYMMDD_HHMMSS` and stored as `.jsonl` files.
Concurrent sessions in the same second receive unique numeric suffixes using
exclusive creation; unrelated runs never share a session file.

```python
from mds_logging.session import create_session, list_sessions, cleanup_sessions

# Create a new session
session_id = create_session("logs/sessions")  # Returns "s_20260319_140000"

# List sessions (newest first)
sessions = list_sessions("logs/sessions")
# [{"session_id": "s_20260319_140000", "size_bytes": 1024, "modified": 1742...}, ...]

# Cleanup old sessions (hybrid: count + size)
cleanup_sessions("logs/sessions", max_sessions=10, max_size_mb=100)
```

## JSONL Schema

Every log line follows this schema:

```json
{
  "ts": "2026-03-19T14:00:00.123Z",
  "level": "INFO",
  "component": "coordinator",
  "source": "drone",
  "drone_id": 5,
  "session_id": "s_20260319_140000",
  "msg": "Armed successfully",
  "extra": {"mode": "OFFBOARD", "battery": 12.4}
}
```

| Field | Type | Description |
|-------|------|-------------|
| `ts` | string | ISO 8601 UTC timestamp with milliseconds |
| `level` | string | DEBUG, INFO, WARNING, ERROR, CRITICAL |
| `component` | string | Logical component name |
| `source` | string | drone, gcs, frontend, infra |
| `drone_id` | int/null | Drone identifier (null for GCS) |
| `session_id` | string | Current session ID |
| `msg` | string | Human-readable message |
| `extra` | object/null | Structured metadata |

## Console Output

Colored text format for terminals:

```
14:00:00.123 INFO  [coordinator] Armed successfully (mode=OFFBOARD)
14:00:00.456 ERROR [telemetry] Connection lost (drone_id=5)
```

## Component Registry

Components self-register at startup for auto-discovery:

```python
from mds_logging import register_component, get_registry

register_component("coordinator", "drone", "System initialization")
register_component("api", "gcs", "FastAPI server")

# GCS exposes this via GET /api/logs/sources
registry = get_registry()
```

## Log API Endpoints

### Drone-Side Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/logs/sessions` | GET | List available log sessions |
| `/api/logs/sessions/{session_id}` | GET | Retrieve session JSONL (supports `?level=`, `?component=`, `?limit=`, `?offset=`) |
| `/api/logs/stream` | GET (SSE) | Real-time log stream via Server-Sent Events |

### GCS-Side Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/logs/sources` | GET | List registered log components |
| `/api/logs/sessions` | GET | List GCS sessions |
| `/api/logs/sessions/{session_id}` | GET | Retrieve GCS session content |
| `/api/logs/stream` | GET (SSE) | Real-time GCS log stream via SSE |
| `/api/logs/drone/{drone_id}/sessions` | GET | List sessions on a drone (proxied) |
| `/api/logs/drone/{drone_id}/sessions/{session_id}` | GET | Retrieve drone session content (proxied) |
| `/api/logs/drone/{drone_id}/stream` | GET (SSE) | Proxy real-time drone log stream |
| `/api/logs/drone/{drone_id}/ulog/policy` | GET | Onboard ULog maintenance policy and capability summary |
| `/api/logs/drone/{drone_id}/ulog/files` | GET | List file-backed onboard PX4 ULogs |
| `/api/logs/drone/{drone_id}/ulog/files/{log_id}/summary` | GET | Return a derived local PX4 ULog summary without returning raw ULog content |
| `/api/logs/drone/{drone_id}/ulog/files/{log_id}/download` | POST | Create a staged browser-download job for one onboard ULog |
| `/api/logs/drone/{drone_id}/ulog/download-requests/{request_id}` | GET | Recover creation acceptance by actor-bound UUID without replay |
| `/api/logs/drone/{drone_id}/ulog/downloads/{job_id}` | GET | Poll onboard job state; `gcs_copy=true` observes GCS copy verification |
| `/api/logs/drone/{drone_id}/ulog/downloads/{job_id}` | DELETE | Drop a staged onboard-ULog download job |
| `/api/logs/drone/{drone_id}/ulog/downloads/{job_id}/content` | GET | Stream staged onboard-ULog content to the browser |
| `/api/logs/drone/{drone_id}/ulog/erase-all` | POST | Erase all file-backed onboard PX4 ULogs on the target drone |
| `/api/logs/ulog/summary` | POST | Summarize one uploaded PX4 ULog locally without storing or returning raw content |
| `/api/logs/frontend` | POST | Receive frontend error reports |
| `/api/logs/export` | POST | Export sessions as JSONL or ZIP |
| `/api/logs/config` | POST | Toggle background pull at runtime |

### Simurgh Read-Only Log Use

Simurgh may use reviewed read-only log tools to summarize per-drone log session
counts, bounded latest-session warning/error lines, onboard PX4 ULog file
metadata, and derived local ULog summaries. The ULog summary path uses the
approved onboard staging policy, parses the selected log locally with `pyulog`,
returns bounded metrics such as duration, topic/sample counts, local-position
envelope, battery range, command/ack counts, and dropout counts, then deletes
the staged job. This path is for operator evidence only: it does not return raw
ULog bytes, raw topic arrays, raw logged-message text, browser download content,
erase logs, expose unrestricted drone-local APIs to MCP clients, or treat
backend API warnings as flight-log evidence.

The semantic routing contract requests evidence depth as structured booleans
(`verify_operation`, `include_unified_logs`, and `analyze_latest_ulog`) rather
than relying on a maintained list of phrases such as "check the flight." Local
code validates these options and still owns target/action-run correlation,
limits, parser policy, and raw-artifact exclusion.

Operators and integrations may also use `POST /api/logs/ulog/summary`
with one uploaded `.ulg` file. The GCS stores the upload only as a temporary
file during parsing, applies `MDS_ULOG_UPLOAD_SUMMARY_MAX_BYTES`, returns the
same derived summary contract, and deletes the temporary file before responding.
This upload route is intentionally not part of the Simurgh/MCP callable registry
in the current slice.

### ULog API and MCP Contract

ULog inventory and summary responses use `schema_version: "1.0"`. The dashboard
assistant and external MCP clients discover the same two read tools from
`config/agent_tools.yaml`:

- `mds.logs.drone_ulog_files.read` lists metadata without staging file content.
- `mds.logs.drone_ulog_summary.read` returns bounded derived metrics and always
  reports `raw_content_included: false`.

The registry owns each tool's input schema, output schema, timeout setting, role,
runtime-mode exposure, and safety notes. A parser limit, malformed file, missing
parser dependency, or timeout is returned as a typed failure instead of a
successful empty summary. Expected HTTP mappings are:

| Status | Meaning |
|--------|---------|
| `429` | Bounded parser workers and queue are currently full; retry later |
| `404` | Drone, ULog id, or staged job is unavailable to this caller |
| `413` | File exceeds the configured analysis or transfer limit |
| `422` | The file exists but is not a valid parseable PX4 ULog |
| `424` | MAVSDK/PX4 transport dependency setup failed before ULog access |
| `502` | The selected drone/log source could not be reached |
| `503` | The local ULog parser dependency is unavailable |
| `504` | Node-local ULog transport setup, proxy/transfer, or isolated parser deadline expired |

Timeout stages remain distinct in the error payload. `ulog_transport_timeout`
means the node could not establish its bounded MAVSDK/PX4 ULog transport before
the file inventory, staging, or parser work began; its `stage` identifies
server startup, MAVSDK RPC setup, or the PX4 connection wait.
`ulog_summary_timeout` is reserved for the isolated parser deadline. The GCS
preserves this structured node detail, while Simurgh renders its concise
operator message. Typed failures carry the canonical `code` field and retain
the matching legacy `error` field for compatibility. A transport timeout
therefore is not evidence that the ULog was too large or that the 90-second
parser budget was exhausted.

Parsing runs in a separate child process with wall-clock, address-space, CPU,
output-file, and open-file limits. The child receives a minimal environment
without GCS credentials, cannot create ordinary Python socket/subprocess paths,
and sets Linux `no_new_privs` when available. Parser output is validated against
a closed, finite-value Pydantic schema before it reaches GCS or MCP. The GCS
event loop and drone telemetry loop do not parse `.ulg` files directly. Active
workers and queued requests are both bounded; a full queue returns `429` rather
than growing without limit. `pyulog` remains a pinned trusted parser dependency,
not a general sandbox for arbitrary native code.

MCP text and `structuredContent` share the same response budget. When a route
response exceeds that budget, Simurgh returns bounded text plus truncation
metadata and omits the original structured object so it cannot bypass the
limit.

Raw browser downloads have a separate security and lifecycle path:

- only authenticated `operator` or `admin` actors may create or access jobs;
- the browser receives an opaque, signed, actor-and-drone-bound handle rather
  than the drone-local job id or capability;
- the GCS uses a transient derived capability when calling the trusted
  drone-side raw-content routes;
- the drone stores only a capability hash, and failed, expired, or deleted jobs
  lose their capability state;
- active jobs are never evicted to satisfy retention limits;
- per-file size, aggregate staging size, free-space reserve, idle deadline, and
  total deadline are checked before and during transfer;
- service shutdown cancels and awaits active transfer tasks.

These controls protect raw files. Sanitized summary/list calls remain
viewer-readable and never return raw content.

### ULog Runtime Controls

The environment registry is the canonical configuration source. Shared
deployment settings must be applied consistently to GCS and node env files;
node-only settings live in `/etc/mds/local.env`.

| Setting | Default | Scope |
|---------|---------|-------|
| `MDS_ULOG_PROXY_TIMEOUT_SEC` | `30` | GCS inventory/maintenance proxy |
| `MDS_ULOG_SUMMARY_TIMEOUT_SEC` | `90` | GCS and node parser deadline |
| `MDS_ULOG_SUMMARY_MAX_WORKERS` | `2` | GCS and node parser concurrency |
| `MDS_ULOG_SUMMARY_MAX_QUEUE` | `4` | Queued summaries beyond active workers |
| `MDS_ULOG_SUMMARY_MAX_MEMORY_MB` | `1024` | Per parser child process |
| `MDS_ULOG_SUMMARY_MAX_CPU_SEC` | `60` | Per parser child CPU-time ceiling |
| `MDS_ULOG_SUMMARY_MAX_OUTPUT_BYTES` | `8388608` | Per parser child output-file ceiling |
| `MDS_ULOG_SUMMARY_MAX_OPEN_FILES` | `64` | Per parser child descriptor ceiling |
| `MDS_ULOG_SUMMARY_MAX_BYTES` | `67108864` | Parseable local file size |
| `MDS_ULOG_UPLOAD_SUMMARY_MAX_BYTES` | `67108864` | GCS multipart upload |
| `MDS_ULOG_DOWNLOAD_MAX_BYTES` | `536870912` | One raw transfer |
| `MDS_ULOG_DOWNLOAD_AGGREGATE_MAX_BYTES` | `1073741824` | Node staging total |
| `MDS_ULOG_DOWNLOAD_MIN_FREE_BYTES` | `536870912` | Node disk reserve |
| `MDS_ULOG_DOWNLOAD_TIMEOUT_SEC` | `900` | Total transfer/browser deadline |
| `MDS_ULOG_DOWNLOAD_IDLE_TIMEOUT_SEC` | `60` | Node progress idle deadline |
| `MDS_ULOG_DOWNLOAD_JOB_TTL_SEC` | `1800` | Terminal staged-job retention |
| `MDS_ULOG_DOWNLOAD_MAX_JOBS` | `8` | Retained jobs per node |

Disarm requirements, staging path, and optional PX4 filesystem fallback roots
are also registry-owned through `MDS_ULOG_DOWNLOAD_REQUIRE_DISARMED`,
`MDS_ULOG_ERASE_REQUIRE_DISARMED`, `MDS_ULOG_DOWNLOAD_STAGE_DIR`, and
`MDS_ULOG_FILESYSTEM_FALLBACK_DIRS`.

### SSE Stream Usage

Connect via `EventSource` (browser) or any SSE client:

```javascript
const source = new EventSource('/api/logs/stream?level=WARNING');
source.onmessage = (event) => {
  const entry = JSON.parse(event.data);
  console.log(`[${entry.level}] ${entry.component}: ${entry.msg}`);
};
```

Query parameters for filtering:
- `level` — minimum log level (e.g., `WARNING` shows WARNING, ERROR, CRITICAL)
- `component` — filter by component name
- `source` — filter by source type (`drone`, `gcs`, `frontend`, `infra`)
- `drone_id` — filter by drone ID

### Session Export

```bash
# Single session as JSONL
curl -X POST /api/logs/export -H 'Content-Type: application/json' \
  -d '{"session_ids": ["s_20260319_140000"], "format": "jsonl"}' -o session.jsonl

# Multiple sessions as ZIP
curl -X POST /api/logs/export -H 'Content-Type: application/json' \
  -d '{"session_ids": ["s_20260319_140000", "s_20260319_150000"], "format": "zip"}' -o logs.zip
```

### Background Pull

Optional periodic pull of WARNING+ logs from drones to GCS. Disabled by default.

| Variable | Default | Description |
|----------|---------|-------------|
| `MDS_LOG_BACKGROUND_PULL` | `false` | Enable periodic log collection |
| `MDS_LOG_PULL_INTERVAL_SEC` | `30` | Pull interval in seconds |
| `MDS_LOG_PULL_LEVEL` | `WARNING` | Minimum level to collect |
| `MDS_LOG_PULL_MAX_DRONES` | `10` | Max concurrent drone pulls |

Toggle at runtime: `POST /api/logs/config` with `{"background_pull": true}`.

## Troubleshooting

**No log output?**
Call `init_drone_logging()` or `init_server_logging()` before `get_logger()`. The init functions set up handlers on the root logger.

**Duplicate log lines?**
Ensure init is called only once per process. The init functions call `root.handlers.clear()` to prevent duplicates.

**Old env vars not working?**
`DRONE_LOG_LEVEL` and `DRONE_LOG_FILE` are supported via deprecation shim with a warning. Migrate to `MDS_LOG_*` prefix.

**Where are log files?**
Default: `logs/sessions/s_YYYYMMDD_HHMMSS.jsonl`. Override with `MDS_LOG_DIR` env var or `--log-dir` CLI flag.

---

## Log Viewer UI

### Accessing the Log Viewer

Navigate to `/logs` in the dashboard sidebar (under "System" section).

### Workspaces

One `/logs` page provides **Live**, **Sessions** and **Flight logs**. There is
no Operations/Developer mode: severity, search and export are ordinary operator
tools. GCS is the initial runtime source. **Source** chooses one aircraft by
callsign and hardware ID; filters, reconnects and inspection never change it.

- **Live** starts at Warnings+. Search and severity are visible; component and
  time-window filters expand on request. Select a record for its complete message
  and raw fields. Stream connection/coverage is not aircraft flight readiness.
- **Sessions** selects one recorded session and reads bounded pages. Search,
  component, severity and explicit **After (UTC)** / **Through (UTC)** filters
  apply before pagination. After is exclusive; Through is inclusive.
- **Flight logs** needs an explicit aircraft for onboard inventory, summary and
  staged download. **Open file** also summarizes a local `.ulg` without an
  aircraft, through the existing temporary local parser. Nothing is uploaded to
  an external provider or retained as a new GCS archive.

For a verified GCS copy, the download-job summary can include a bounded PX4
`timeline` and `companion_evidence` with coverage status and events. A missing
or partial companion record leaves the verified ULog available. The combined
summary uses the copy owner's access, removal and seven-day retention controls.

#### Recovering a collection

Before collection, record each selected aircraft hardware ID and log ID together
with the inventory size and timestamp. Save the request ID before creating a
transfer, then preserve the response, job handle, status and expiry for that
pair. Keep credentials and handles private. Do not equate identical log IDs on
different aircraft or use a file's date alone to identify a flight.

If the create response is missing or malformed, keep the original request ID
and use the operator/admin receipt lookup described in the
[GCS API guide](../apis/gcs-api-server.md). A lookup returns a `job` directly
inside the receipt, which can be null when acceptance is unknown. A missing job,
timeout or `404` does not prove rejection; do not replay the create request or
replace its ID while the outcome remains uncertain. Preserve the error and
request record for reconciliation. Explicit rejection permits a new, deliberate
request with a new ID.

For `gcs_copy=true`, check the retained copies owned by the same operator at
`GET /api/logs/ulog/copies`, or poll the original handle with `gcs_copy=true`.
An unexpired verified copy can be saved even if the aircraft is offline. If the
original transfer is known to have expired or failed, record that outcome before
deliberately starting a new collection. A node restart can make a staged job
unavailable even before its displayed expiry; it does not restore the staged
file or authorize a repeat of an uncertain create. Observe the existing idle
handover and fresh-disarm guards before any new staging work.

Save each retrieved file to a separate partial path, verify its expected size and
ULog header, calculate a SHA-256 checksum, and only then promote it to the final
aircraft/log filename. Preserve the original receipts, inventory, partial files
and restart logs alongside a manifest of verified and missing files. Keep malformed
or truncated companion records as original evidence and report gaps separately;
they do not invalidate an independently verified ULog or establish complete
auxiliary coverage.

See the illustrated [operator workflow](logs-operator-workflow.md).

### Empty States

The Log Viewer explains why the table is empty instead of silently showing a blank grid:
- waiting for live GCS logs
- waiting for live drone logs
- no entries in the selected session view
- no logs matching the current search or filter set

### Real-Time Streaming

The Log Viewer uses Server-Sent Events (SSE) for real-time streaming:
- 200ms batch interval prevents UI thrashing
- 5000-line ring buffer prevents memory bloat
- Auto-reconnect on connection loss
- **Freeze view** freezes display, not logging or flight. Pending rows remain
  bounded; overflow and stream/replay gaps are reported. **Resume updates** resumes
  the display. **Clear view** removes browser rows only.
- Stable `epoch:sequence` SSE IDs support bounded retained replay. Named `status`
  and `gap` events disclose coverage separately from real log records. Silence,
  reconnecting and unavailable sources are not replaced with fabricated events.
- The live list keeps its scroll position by default. Choose **Follow latest**
  to track new records. **View command logs** in command activity opens recorded sessions
  filtered by that receipt. Pick GCS or one of its target aircraft as the source.
  The workspace checks up to five sessions near the receipt; use **Session**
  to inspect another recorded session.
- Live time windows advance with the wall clock, or the deliberately frozen
  display clock. For complete recorded evidence, use Sessions rather than the
  live buffer.

### Export

From Sessions, **Export** freezes the source and offers selected sessions in
JSONL or ZIP (multiple sessions use ZIP). **Whole selected sessions** ignores
view filters; **Current filters** includes all matching records, not only the
visible page. Skipped malformed/oversized records are counted explicitly.

Session reads default to 500 rows, maximum 2,000. Signed cursors pin the file's
read boundary; append-only growth does not change later pages. A changed file,
query or server restart requires Refresh instead of silently mixing history.
Exports spool to temporary disk, cap output at 128 MiB, retain a 512 MiB free
space reserve and admit at most two concurrent responses. Narrow the export
when a bound is reached. Older companions may support bounded reads but must be
updated for cursor paging and complete remote exports.

### Onboard ULog

Flight logs lists file-backed PX4 recorder files on the selected aircraft.
An unavailable inventory is unknown, not a successful zero-file result.

Current behavior:
- maintenance workflow anchored to `hw_id`, while the UI still shows compact
  `Pn|Hm` identity for operator clarity
- supports `list`, on-demand derived analysis, staged `download`, and `erase all`
- the **Summary** control calls the GCS summary endpoint and shows bounded flight
  duration, local movement/altitude envelope, battery range, and command/ack
  evidence inline; raw ULog content is never rendered
- **Prepare download** stages one file on the aircraft; **Save file** streams it
  to the browser once ready. Immediate-ready responses also offer Save. Browser
  download requested is not proof of a completed local save or safe shutdown.
- a context-bound Activity list survives navigation/reload using metadata and
  signed handles only. A UUID is saved before creation; accepted requests recover
  by receipt/status lookup, never automatic POST replay. Unknown outcomes and
  expired staging remain explicit. Closing an inspector does not cancel work.
- fresh native disarm evidence is checked at actual staging/erase boundaries
  under the existing policy, including filesystem fallback. A missing or cached
  false armed flag is not disarm authority. Listing metadata stays available.
- unknown command/ack counts and partial duration remain unknown/partial, not
  zero or whole-flight claims. File metadata time is not inferred flight time.
- designed for file-backed PX4 ULogs only; MAVLink log streaming is a separate
  future feature
- single-file delete is intentionally not exposed in the generic v1 contract

Operational notes:
- capability and recorder policy remain available in one expandable section;
  admin erase is isolated under Maintenance with a frozen aircraft/count review
- stock lab/demo nodes with no `MDS_GCS_API_TOKEN_FILE` use explicit
  trusted-network ULog mode and log a warning; this preserves plug-and-play
  operation but must not be exposed to untrusted peers
- when `MDS_GCS_API_TOKEN_FILE` is configured, every GCS-to-node ULog request
  carries a single-use, 15-second `X-MDS-Machine-Credential` bound to the target
  hardware identity and exact ULog operation; the node verifies it from that
  root-readable token, and an unreadable configured path fails closed
- the GCS issues hardened credentials only from an active `drone`-scoped API
  token; full API auth or a configured SITL token path prevents unauthenticated
  proxy fallback
- SITL launchers read the host path from `MDS_SITL_GCS_API_TOKEN_FILE`, mount it
  read-only at `/run/secrets/mds_gcs_api_token`, and expose only that mounted
  path to the container as `MDS_GCS_API_TOKEN_FILE`
- download progress is polled and surfaced as a compact job-status card before
  the browser transfer starts
- raw job handles are opaque and bound to the authenticated operator and target
  drone; copying a handle to another session does not grant access
- the GCS handle and the node-local `X-MDS-ULog-Job-Token` are separate
  capabilities; neither raw token is returned in assistant evidence or normal
  dashboard payloads
- staged downloads intentionally re-fetch the current MAVSDK log entry inside
  the background worker before downloading; this keeps asynchronous browser
  jobs aligned with MAVSDK's `get_entries` then `download_log_file` flow and
  avoids stale reconstructed entries being rejected by PX4/MAVSDK
- Simurgh and the Logs API share the same 30-second ULog inventory/maintenance
  proxy timeout; ULog parsing uses the separately bounded
  `MDS_ULOG_SUMMARY_TIMEOUT_SEC` setting
- Simurgh scopes drone-log/ULog review to an explicit target, the most recent
  command targets, or fresh heartbeat/telemetry presence before using the
  configured fallback scan. `MDS_SIMURGH_DRONE_LOG_MAX_DRONES` bounds that
  fallback and `MDS_SIMURGH_ULOG_SUMMARY_MAX_DRONES` bounds expensive parsing
- base per-drone session, latest-warning, and ULog inventory reads fan out with
  at most `MDS_SIMURGH_DRONE_LOG_MAX_WORKERS` workers and share one
  `MDS_SIMURGH_DRONE_LOG_EVIDENCE_DEADLINE_SEC` wall-clock budget; a slow or
  offline node becomes explicit unavailable evidence instead of serially
  delaying the complete fleet answer
- unavailable or timed-out log sources are reported as `unknown`, not as zero
  sessions, zero ULogs, or zero warnings; partial fleet coverage and parser caps
  remain visible in the summary
- a ULog is described as correlated with an action only when target identity,
  the action time window/reference, and the matching command IDs are all
  present in local evidence; file recency alone is not proof of association
- staged-analysis cleanup is part of the evidence result: a failed or missing
  staged-job deletion is reported explicitly rather than silently treated as
  successful cleanup
- blocking drone log and ULog proxy work runs outside the async assistant event
  loop, so one slow onboard log cannot freeze unrelated chat/status requests
- ULog parsing runs in a killable resource-bounded child process; timeout,
  malformed input, oversize input, and missing-parser outcomes remain distinct
- node-local MAVSDK server, RPC-channel, and PX4-connection setup failures are
  reported as retryable `ulog_transport_unavailable` or
  `ulog_transport_timeout` results; parser exhaustion remains the separate
  `ulog_summary_timeout` result
- direct parser and filesystem-fallback summaries are both validated against
  the same strict versioned response schema before GCS, MCP, or Simurgh can use
  them
- an open raw-content response holds a lease on the securely opened staged file;
  job deletion and retention expiry return a conflict or defer cleanup until the
  stream closes
- download filenames are normalized to include slot when known, hardware id,
  PX4 log timestamp when available, and the PX4/MDS log identifier, for example
  `mds-ulog_P12_H5_20260411T102233Z_L7.ulg`
- in SITL or companion deployments where MAVSDK log listing is unavailable but
  PX4 `.ulg` files are locally accessible, MDS may fall back to the configured
  local ULog directories instead of failing the entire workflow
- drone health and ULog policy responses include `ulog_capability`, including
  `mavsdk_server_present`, executable/path state, and configured filesystem
  fallback paths
- if `mavsdk_server` is missing or not executable and no filesystem fallback is
  available, ULog list/download/erase routes return an actionable dependency
  error instead of a generic server failure

ULog-specific failures remain typed across node and GCS boundaries:

| Status | Meaning |
|--------|---------|
| `401` | A required machine/job credential is missing, expired, replayed, or invalid |
| `403` | Authenticated actor lacks the required operator/admin role |
| `409` | Vehicle/runtime conflict or an active leased transfer |
| `413` | File or parser input exceeds a configured limit |
| `424` | MAVSDK/PX4 transport dependency setup failed before ULog access |
| `503` | Machine authentication or a required ULog dependency is unavailable |
| `507` | Staging quota or disk reserve cannot safely accept the file |

### Error Boundary

The app is wrapped in an `ErrorBoundary` component that:
- Catches React render errors anywhere in the component tree
- Automatically reports the error to `POST /api/logs/frontend`
- Shows a fallback UI with a "Try Again" button
- The error appears in the Log Viewer under the `frontend` source
