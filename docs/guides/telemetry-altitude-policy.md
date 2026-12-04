# Telemetry Altitude Policy

MDS treats altitude and map position as related but separate signals.

## Fleet and individual references

Overview uses **AMSL**: each aircraft's fused estimated elevation above mean sea
level. The formation height review names the top leader and compares each current
AMSL reading with that leader. If either sample is missing, old or future-dated,
its comparison is unavailable. Shared measurement bias cancels in a difference;
an individual bias does not. This observation does not establish physical levelness.

The aircraft inspector retains its own **REL**, relative to its current PX4 home.
REL is neither ground clearance nor a shared fleet zero. An observation-page
reference never changes flight commands. No new flight-mode or minimum-height
parameter is introduced. These displays report ground clearance as unavailable.

The individual altitude report prefers REL, then local NED, pressure and AMSL
when REL has never been established. Once a REL observation exists, an old REL
reading retains its reference and age instead of switching to a fresh pressure
reading. All available sources remain in `altitude_report.sources`.

`GLOBAL_POSITION_INT.relative_alt` alone does not establish a home reference.
Before a reported home, the flown PX4 build can send global altitude in that
field. MDS suppresses REL when home is unestablished. HOME_POSITION itself does
not carry PX4's native `valid_alt`; absent independent validity evidence, its
vertical reference remains unverified. Retained ULog home validity is separate
post-flight evidence and must never be invented in the live display.

Missing, blank, nonfinite and boolean values are unavailable. A measured zero
and a negative reading remain measurements. Source age uses the source's
recorded timestamp, never a repeated HTTP/WS delivery. A future or missing clock
has unknown age and cannot be fresh. Once observed ahead of the clock, the
same altitude sample stays historical across repeat polls and dashboard refreshes.
A distinct valid sample from the configured endpoint can restore freshness. The GCS recomputes cached altitude reports
and fences duplicate/older source observations within the configured endpoint.
Native sample receipt clocks cannot establish the age of an already-delayed
packet upstream of that sender; native source-time capture is required there.

## Quiet presentation and inspectable evidence

A brief loss retains the previous presentation for **three seconds** in Overview
cards, Takeoff rows, preflight observations, Swarm status and height summaries.
Recovery of routine link attention settles for two seconds. Details keep the raw
source and its last-known status; command eligibility, recipients, acknowledgments, actual readings
and current PX4 denials use their existing native evidence immediately. A grace
period never renews a sample or smooths a real height change.

The inspector shows one telemetry age, common elevation, own-home REL and PX4
local altitude (LCL), even without a common elevation. LCL is relative to its own
local NED origin; ground clearance remains unavailable. Stale source values are
marked last known. Post-flight Flight logs separate fused/local estimates, pressure,
reported home changes and validity, native reset counters and vertical requests
with NED sign and units. Missing position targets and upstream intent remain
unknown. Terminal arming state and recorded RC/kill-switch intervention are
observations. Without method evidence, the summary says **Method unknown**.
A completed Return receipt cannot establish an unassisted landing.

For capture exports, `tools/summarize_observation_capture.py capture.jsonl` reports
sample count, typical interval, longest gap, duplicates, out-of-order samples,
AP counter resets and concurrent downloads. Each JSONL row names `aircraft_id`,
`stream` and `clock_basis`; optional fields are `source_ms`, `gcs_received_ms`,
`browser_received_ms`, `ap_ms`, `ap_counters` and `downloads`. Counters may include
`retries`, `failed`, `disconnects`, `rx_bytes` and `tx_bytes`. Export existing
per-client AP observations privately; absent counters stay unsupported. Different
uncalibrated clocks cannot supply one-way latency or available radio capacity.

## Mission Planning

Mission planning must not promote display-only altitude into global mission
truth.

- QuickScout and other PX4 Mission-style planners require valid global
  coordinates when assigning or launching global waypoint missions.
- Swarm Trajectory authoring stores global latitude/longitude and MSL altitude.
  `Target AGL` is converted into stored MSL only after terrain/elevation is
  resolved for that waypoint.
- `relative_home`, `local_ned`, and `baro` can support local operator awareness
  but cannot define map placement, corridor buffers, distance-to-home, or
  terrain clearance by themselves.
- Missing or stale global position must be shown as unavailable. Do not plan
  from `(0, 0)` unless the operator explicitly selected `(0, 0)` as mission
  geometry.
- Last-known position is a source-labeled historical point. It can seed a
  last-known search only when the operator accepts it as search geometry; it is
  not fresh telemetry.
