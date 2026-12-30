# Smart Swarm Guide

For pilot takeover, restart-safe command identities and the unresolved native
in-flight request boundary, see [Pilot authority and recovery verification](../guides/pilot-authority-and-recovery.md).

**Mission Type:** `2` (`SMART_SWARM`)  
**Primary UI Surface:** `Smart Swarm` (`/swarm-design`), with `Operate` / `Design Swarm` tabs
**Runtime Model:** live leader-follower formation with saved follow chains and in-flight reassignment

## Overview

### Follower settings

**Settings → Project preset → Aircraft preferences** includes a **Smart Swarm**
group. Use **Advanced** to browse the tuning controls, or search a label,
`MDS_*` key or `Params.*` name directly. Position correction gain (`MDS_SMART_SWARM_POSITION_GAIN`, default 0.5 1/s) controls the
softened position-error correction. Velocity correction gain
(`MDS_SMART_SWARM_VELOCITY_GAIN`, default 0.35) weights leader-minus-follower
velocity error; leader feedforward is separate. Both accept finite non-negative
numbers, including zero to disable the corresponding feedback term.

Save, compare and transfer these values using the project settings workflow.
Shared aircraft preferences arrive automatically in the verified receiver
configuration at startup/reconnect. Restart-required consumers activate through
the existing idle handover; saved, selected and running values remain distinct.
Explicit per-aircraft overrides remain visible separately. This is not live
in-flight tuning. Leaving a value
inherited, including in an older backup, retains the release default. The Python
attributes `SMART_SWARM_POSITION_GAIN` and `SMART_SWARM_KV` remain compatible;
their defaults now come from the registry rather than duplicate Python literals.

The same group also owns the existing follower motion limits:

| Setting | Default | Meaning |
| --- | --- | --- |
| `MDS_SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S` | 5 m/s | Horizontal speed ceiling |
| `MDS_SMART_SWARM_MAX_VERTICAL_SPEED_M_S` | 0.75 m/s | Symmetric climb/descent ceiling |
| `MDS_SMART_SWARM_MAX_ACCELERATION_M_S2` | 1 m/s² | Velocity-change limit |
| `MDS_SMART_SWARM_MAX_JERK_M_S3` | 2 m/s³ | Acceleration-change limit |

These four values must be finite and strictly positive. Review and transfer
an intended motion profile together; saving does not change the active controller
until companion restart. Existing environment keys and Python attribute names
remain supported. Registry defaults preserve the shipped behavior.

The same advanced group includes feedforward, yaw rate, capture/tracking
tolerances, deadbands, smoothing, softening and the optional election cooldown.
Feedforward, deadbands and cooldown allow zero; their other scalar limits are
strictly positive. Defaults remain the existing controller values. The shared
validator requires each outer tracking tolerance to be at least its inner
capture tolerance: the actual guard otherwise alternates between settling and
tracking at a fixed error between those values. These tolerances describe
progress; they do not prevent movement toward a valid target.

The former `SMART_SWARM_MAX_LEADER_UNREACHABLE_ATTEMPTS` declaration and unused
counter were removed. The active runtime uses accepted sample age and its
recovery window, not a failed-fetch count. The numerical integration step
(`SMART_SWARM_MAX_COMMAND_DT_SEC`) remains a code-owned bound. The local-NED
frame switch remains with the separately qualified altitude/frame policy; it
is not an independent editable tuning control.

Transport, sample-age and recovery settings use the same portable preset and
automatic verified delivery/idle activation path. Their release defaults are unchanged:

| Policy | Release default |
| --- | --- |
| Follower control / published leader state / HTTP fallback | 15 / 15 / 3 Hz |
| Leader fresh-data age / follower own-state age | 1.5 / 0.75 s |
| Full motion confidence / leader hard-stale Hold | 2.5 / 5 s |
| Motion extrapolation horizon | 2.5 s |
| Own-state hard-stale Hold | 2.5 s |
| Stable recovery / optional election wait | 1 / 10 s |

The prediction horizon and freshness threshold do not extend the hard-stale
age. With `hold_recover`, automatic rejoin expires at
`MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC` (15 s from the last usable leader
source sample). Before requesting Offboard, the follower reserves the existing
three-second native entry timeout within that deadline. If the remaining
time is too short, it stays in Hold and waits for reviewed Rejoin at expiry.
The separate election wait does not extend that permission.
Existing session and pilot-override rules still govern rejoin. This settings
migration does not change the controller, estimator or those authority rules.

The shared validator checks related values when loading a preset or saving
node settings: leader hard-stale age must exceed freshness and full-confidence
ages; own-state hard-stale age must be at least own-state freshness; stable
recovery must be shorter than election wait; initial stream backoff must not
exceed its maximum. Save related changes together. A rejected edit leaves the
saved configuration and draft intact. Older backups that omit these fields
inherit release defaults. Invalid startup input logs a warning and restores
only the invalid setting or related policy group, preserving unrelated tuning.

See the [generated settings reference](../reference/mds-environment-registry.generated.md)
for exact keys, types, units and restart requirements. Numerical integration
and coordinate-frame implementation constants retain their existing code owners.

### Aircraft actions and spacing

Right-click an aircraft or open its **…** menu. In Overview, Fleet Map and
Operate, formation edits open Design for review. In Design they affect the
draft. Select the intended aircraft when markers overlap. Use the row menu
for touch access in 3D. A keyboard user can focus the menu button and press
Enter or Shift+F10. Escape closes it. Opening the menu leaves **To** unchanged.

In the Operate roster, hover a status symbol, focus the row with Tab or tap
the aircraft for the full state. Inward arrows mean joining. A broadcast tower
marks the active leader and a chain link confirms following. The star beside
a name shows the assigned leader even before flight. Warnings and last-seen
reports remain in words.

In Operate, the live plot starts north up and follows the leader at a fixed
scale. Markers show names. Click **REL** in the roster heading for altitude
above mean sea level, then **MSL** to return to height above each home.
A dash indicates missing evidence. The 3D and side views always use MSL. Select **Ground fixed** or pan to stop following. Choose **Follow
leader** to recenter. A missing leader leaves the camera at its last pivot.
Use **Fit** to include off-screen aircraft, **Locate** for the inspected
aircraft, or **Fullscreen** to enlarge the plot. The
[Fleet Map camera controls](../guides/dashboard-operator.md#fleet-map)
also work here.

**Show spacing** in Operate or a focused Overview or Fleet Map view draws
expected follower positions. Dashed outlines use the saved offset from each
direct parent's observed position. Leader-relative spacing requires a current
parent heading. Inspect a follower or expand **Expected follower positions**
to see measured minus planned North, East and Up in metres and the age of the
oldest input. Up and vertical projections require common MSL readings.
Missing references leave a gap in the comparison. The count describes
available horizontal comparisons, with no tracking or clearance verdict.

### Formation workflow

Design and Operate expose a compact graphical **Formation** strip: **Edit layout**
opens the editable saved layout or existing draft; **Capture positions** previews
settled aircraft spacing. These setup workflows share one draft and never silently
reset it. **Revert** is a separate history action. Neither workflow selects a live
flight mode, pulls a repository, applies changes or launches aircraft. Apply and Start remain explicit.
Optional browser recovery lives under **Unsaved draft**, not a blocking banner.

Smart Swarm is the live, cooperative formation mode in MDS. Managed companions
use their selected native formation snapshot from the external project-data
owner. Dashboard Save stores formation edits in that owner; it does not commit
them to Git. Standalone compatibility inputs still accept `swarm.json` for real
hardware or `swarm_sitl.json` for SITL.

- `hw_id` identifies the physical drone
- `follow` identifies the drone it should follow by **hardware ID**
- `offset_x`, `offset_y`, `offset_z` define the relative formation offset
- `frame` controls whether offsets are interpreted in `ned` or `body`

Unlike the time-synchronized **Swarm Trajectory** mode, Smart Swarm is designed for live clustered operations where operators may change leaders, offsets, frames, or relay roles while drones are airborne.

Identity rule:

- Mission Config slot reassignment changes show-slot ownership only
- Smart Swarm follow chains stay `hw_id`-anchored
- true spare replacement belongs in Fleet Enrollment, which is where follow references are rewritten for the new hardware identity

The current Smart Swarm inner loop is a hybrid model:

- leader telemetry arrives as global `lat/lon/alt`
- when available, leader local `LOCAL_POSITION_NED` also rides along the dedicated swarm-state stream
- the follower runtime converts that into a shared local NED frame
- offsets are applied in either `ned` or leader-`body` coordinates
- PX4 receives local offboard `VelocityNedYaw` setpoints

That is intentional. Smart Swarm is a relative-control problem, so local offboard control is the primary path; global telemetry is only the outer reference.

## First SITL Run

For a clean first Smart Swarm demo in SITL:

1. launch the fleet:
   ```bash
   bash multiple_sitl/create_dockers.sh 5
   ```
2. start the dashboard:
   ```bash
   bash app/linux_dashboard_start.sh --sitl
   ```
3. open `Overview` to inspect aircraft identity, live telemetry and any conditions needing attention
4. open `Smart Swarm` → `Design Swarm` and verify the saved SITL assignments in the active project
5. use Top, Side, 3D and Links views to preview the intended cluster
6. open `Operate`, select the saved cluster and review its aircraft; use **Takeoff** if needed, then wait for the aircraft to be airborne and settled
7. choose **Start Swarm**, review the exact formation scope and native readiness, then confirm. **Return** becomes the main action in formation. Direct **RTL** and **Land here** stay below. **Other actions** contains Sequential RTL. Each uses the explicit **To** selection.
8. if you want the full branch acceptance run from the command line, use:
   ```bash
   python3 tools/validate_smart_swarm_runtime.py
   ```
9. if you plan to chain Drone Show or Swarm Trajectory validation immediately afterward on the same SITL fleet, recreate the containers or manually restage the aircraft onto the next mode's launch geometry before the next run

The shipped 5-drone SITL demo layout currently contains two clusters and mixed `ned` / `body` offsets, so formation settle time is not instantaneous after takeoff.

Validator note:

- the Smart Swarm validator restores the selected saved swarm assignments after a successful reassignment drill, so a temporary runtime reassignment does not become the new saved SITL baseline
- it does **not** magically put landed aircraft back onto Drone Show staging slots; cross-mode launch validation still needs a deliberate launch-geometry reset between mission families

**Start Swarm** uses one confirmation. Cached checklist results are advisory.
With a slow link, **Use last preview** in Takeoff or Start uses the last
displayed formation and skips the extra dashboard refresh for this review.
Unchecked, the dashboard attempts the refresh for up to 1.5 seconds. If the
read is lost, it uses the reviewed roster and shows a warning. A changed
formation or explicit refusal still requires a new review. Checking the box
alone never sends a command.
The station still verifies the Start revision and recipients. Takeoff retains
its selected launch mode. Rejoin requires the current control owner. An
unconfirmed delivery uses the original receipt lookup instead of a new request.

The aircraft still checks native airborne evidence before
starting the controller. A follower requires a fresh eligible native PX4 mode
before requesting Offboard and checks it again after seeding the setpoint.
Active operations, PX4 recovery, and required leader references retain their
admission checks.

## Operator Model

Operator controls say **Geographic** for `ned` and **Leader-relative** for `body`.
The stored/API values and coordinate math are unchanged. NED and Body remain the
technical terms in help, logs and configuration documentation.

For illustrated field steps, including capture, takeoff, following, Hold and
return, use the [Smart Swarm operator workflow](../guides/smart-swarm-field-workflow.md).

![NED and Body spacing, and staggered native RTL](../assets/smart-swarm/frames-and-return.svg)

The diagram is conceptual, not live telemetry. NED horizontal spacing stays
earth-fixed; Body spacing follows the parent's heading. Sequential RTL staggers
native RTL submissions; it does not separate return paths. Changing leaders is
not a continuous motion handover: review roles while stopped for the normal
operator workflow. Continuous moving handover remains outside the accepted scope.

### Design Swarm workflow

The **Design Swarm** tab is one linked formation workspace. Top, Front, Side, 3D,
Links, the aircraft list, and the inspector all use the same draft.
Links shows the leader/follower relationship, not geographic spacing. Body-frame
geometry uses an explicit design-preview heading; live telemetry never moves a
draft underneath the operator. Independent clusters are shown separately and
do not imply saved spacing between their leaders.

**Capture positions** opens the only cluster automatically, or preserves the selected cluster
when several exist. Its preview opens in interactive orthographic 3D,
with Top/Front/Side switches, multirotor silhouettes and a leader star. It uses
the shared formation-coordinate model; its small vector renderer does not need
WebGL. Orbit, pan and zoom only change the camera. Solid aircraft show the draft
from a verified sample. Ghost outlines show live estimates from the GCS fleet
cache. After two native samples pass validation, the timestamp stays fixed until
**Refresh**. Use **Reset all** before refreshing an adjusted sample.
Delayed or nonadvancing samples are marked, including during successful but
frozen HTTP responses. Live data cannot edit an assignment or satisfy capture
authority. Changing cluster cancels/ignores the old capture request.

Capture accepts the explicit **To** subset. Selected aircraft are edited; any
upstream aircraft used only to resolve a follower reference are read-only, and
unselected rows remain unchanged. The review identifies selected, reference and
unchanged aircraft; the latter is available from the compact info affordance.
Capture acquires two advancing native position epochs inside one fixed deadline.
The portable advanced defaults are 10 seconds overall, 3 seconds maximum source
age and 2 seconds maximum inter-aircraft sample skew. These settings affect
capture evidence only; they do not alter PX4 admission or flight commands.

Motion, turning, drift and spread between observations are quality cues.
Grounded aircraft default to **Same height**, setting relative
heights to zero. Settled airborne aircraft default to **Current** when the
estimated MSL differences are available. Mixed or unstable evidence requires
a deliberate choice. Explicit choices survive **Refresh**. The height setting
does not calibrate independent altitude estimates.

Expand **Adjust formation** to change the leader or reference and edit
spacing. Choose a follower by callsign. Its arrow points to its immediate
parent. Enter signed offsets in metres, or drag the selected aircraft in
Top, Front or Side. Children move with a relay and keep their own offsets.
**Reset** restores the selected link and **Reset all** restores every link
using the current leader, reference and height choice. **Undo** reverses one
field edit, drag, reset or settings change. A new height choice replaces
custom vertical edits. **Use capture** transfers the result to the browser draft.

Changing a follower’s reference frame leaves an unchanged leader’s frame intact, so
unrelated offline siblings do not need to reconnect for **Apply to station**.
Current's availability and reason come from the backend's frozen observations,
not separate UI thresholds. A captured draft still requires inactive, revision-aware
Apply; other clusters and existing in-flight edit behavior remain unchanged.

1. Select an aircraft. Set **Follows**, the reference frame and spacing.
2. Choose **Save to project** to keep this formation with the project and its backup. **Files → Open saved formation** loads the project formation into the editor.
3. Choose **Apply to station** to change the active formation. The dashboard reads back the station plan before confirming. **Load on Swarm start** means all members are inactive. During operation, expand **Live formation** to check which aircraft have confirmed the applied revision. This count refers to the station plan even while you edit a new draft.
4. Use **Operate** for flight commands.

Aircraft defined in Mission Config can be used in a project formation while offline
or before enrollment. Use **Files → Open project formation** to start a plan for
that fleet, or **Open saved formation** to edit its existing membership. Project
save leaves the station formation and Operate recipients intact. **Apply to station**
and **Capture positions** require a draft whose aircraft match the station fleet.
Reload the project to check an interrupted save. A stale save keeps the draft for
review. Import and export remain under **Files**.

**Revert** restores the current draft's saved project plan or applied station
plan after confirmation. **Undo** restores the preceding edit or drag.

**Top** is the default drawing. Choose Front, Side, 3D or Links when needed;
**Four views** opens Top, Front, Side and 3D together and a panel can be expanded.
Fit, Focus and zoom are linked across panels by default;
toggle **Linked views** off when independent camera control is needed.
All views use the selected aircraft's reference: North/East for NED, or the
followed aircraft's Forward/Right axes at its explicit preview heading for Body.
Top changes both horizontal axes; Front changes East/Right and Up; Side changes
North/Forward and Up. Viewing orientation never changes saved offsets.
The 3D move tool starts with **All directions**, so a selected follower has
horizontal and Up handles. **Move** also offers optional horizontal and vertical
plane restrictions. Height edits update **Above** in the same undoable draft;
no flight command is sent. Roots are fixed local
origins, not geographic destinations. A changed relay moves its dependent branch;
children retain their relative offsets. Frame changes and reparenting within one
cluster preserve preview positions. Joining independent clusters requires a separate
spacing review because there is no shared origin to preserve. **Follow…** opens
the parent selector, **Make leader** reverses the necessary links while preserving
spacing, and **Separate** keeps the selected aircraft and its dependents together
as an independent group. **Add aircraft** uses an existing aircraft; joining
groups requires explicit offsets and a drawing before **Use spacing**.
These are undoable draft edits. Preview headings do
not command yaw. Undo/Redo acts on whole drag gestures; Escape cancels a drag.
Focusing an offset preserves its short display. An untouched field keeps the
exact measurement. Unnamed aircraft show position and hardware IDs where
available. Duplicate callsigns include hardware ID. **Show IDs** adds identifiers
to plot labels.

### Operate display

**Telemetry delayed** means the current aircraft sample is unavailable or the
preview fetch failed, not proof the aircraft is powered off. Cached formation
membership remains visible, but stale telemetry cannot claim current airborne,
grounded or preflight status. A separate stale controller report is
**Unconfirmed**; a fresh controller failure still appears as **Failed**.
Replacing a running swarm with Hold or another command normally ends the old
operation as **superseded**, not a successful completed flight and not an
unexpected controller failure. The old operation's replacement notice is
informational; separately verify the new Hold/Return result on every aircraft.

**Operate** shows current measured positions, heading when available and individual
flight status. Select an aircraft for details. The main action changes from
**Takeoff** to **Start Swarm** and then **Return**. Airborne aircraft may still
be operating independently. **Rejoin** keeps the leader running.

Below the formation, **Hold all** targets the whole cluster. **Land here** and
**RTL** use the reviewed selection. **Jog** selects one aircraft from **To**.
Drag the Jog panel by its handle, use arrow keys on the handle or dock it to
either side. Prepare the next step while a move runs. It requires a new tap
after completion. **Hold** stays available. If delivery is uncertain, check
the original receipt before attempting another move.

After a tap, **Horizontal change** shows the straight-line distance from the reported
position at the time of the request. This includes drift. The value disappears if
the position gets stale. Check Activity for the command outcome.

To jog a tracking follower, stop its following session and wait for confirmed
Hold. Choose **Rejoin** explicitly afterward. The saved formation is unchanged.

A refused Return review sends no movement. Choose the indicated recovery or
retry the preview. Managed Return preview and start conflicts keep the HTTP
409 detail string and may include `recovery` with `code`, `message`, `hw_ids`
and `actions`. A missing command receipt requires lookup by the original key.

Active return queues keep progress and Cancel remaining visible. Historical
terminal queues are not persistent banners; a newly dispatched summary expires
after 10 seconds while aircraft Returning/Landing/Grounded status remains driven
by fresh telemetry. Unconfirmed work remains visible; dismissing a failure notice
does not cancel a command. Full command history remains in the existing activity/log surfaces.

**Apply during flight:** editing alone sends nothing. Applying changes the GCS
configuration that running swarm processes watch and reconcile. Reachable aircraft can adopt changes before
offline aircraft. Review the proposed change once and check adoption separately.
The readback strip separates **Applied** (effective
controller configuration), **Pending**, **Unreachable**, and **Next start** (no active
swarm). Operate uses the latest same-command report and its acknowledged effective
revision after a live Apply; the original Start snapshot remains unchanged. A
received revision alone does not confirm adoption. Applied does not mean the
aircraft has arrived at its new formation position.
Editing never resumes a Hold, pilot takeover, Swarm Return or Sequential RTL.
An unresolved active update must be resolved or the swarm stopped before another
update. Revision conflicts preserve the local draft for review rather than overwriting
a newer GCS plan.

### Swarm Return

Use **Smart Swarm → Operate → Swarm Return** to bring an active formation back
to the leader’s launch point. Use **independent aircraft only**. Native descent
and touchdown are independent after Land. Clear the full width of the
formation along the route and around the landing area. MDS commands no climb
for obstacles and assigns no individual landing pads.

1. Check **To**. Select the leader and its intended followers from one saved
   cluster. Include every aircraft still following. A follower left out can
   keep following the leader but will receive no Land command.
2. Compare the numbered estimates with the open launch circles. When available,
   **Land in** offers **Captured layout** from an approved ground capture and
   **Current formation** using the applied offsets and current parent headings.
   Geographic offsets stay aligned with north and east. A missing heading can
   leave an estimate unavailable.
   The leader's destination is the launch
   position recorded for this flight. Changing PX4 home or adding rally points
   does not move it. A **Launch point unconfirmed** notice means the selected
   airborne leader has no confirmed launch record in the current report.
   Open Return to check again. If it stays unavailable, review the direct
   recovery choices. MDS never substitutes the previous flight’s launch.
   If **Review advisories** appears, check the named aircraft
   and landing space before confirming.
3. Choose **Start Swarm Return**. Watch **Going home → Settling → Landing → Landed**.
   Open **Aircraft details** to check each outcome. The landed count requires
   ground and disarm reports from PX4.

**Going home** uses one horizontal Precision Move for the leader at its current
altitude and heading. A leader already within the arrival radius skips the move.
The move uses the reviewed Return arrival radius and allows at least 60 seconds
in addition to estimated travel time, within the existing move and Return limits.
Followers keep their active Smart Swarm sessions. The reviewed landing slots
guide terminal alignment. There is no initial group Hold.

**Settling** requires two seconds of advancing leader samples inside the arrival
radius at low speed. After verified arrival, five seconds without settling starts
one visible recovery countdown (default 20 seconds). Missing followers at settlement use the same
deadline. Recovery can finish early. **Land now** ends the wait. **Hold all**
cancels future steps and requests Hold for the cluster.

**Landing timing** can be independent or best effort. A settled group with
compatible aircraft can aim for the same native mode entry. The GCS sends
one target time. Each aircraft limits its wait and rechecks ownership at
release. Clock uncertainty, late readiness or insufficient time can lead to
independent timing. Inspect each aircraft's result. The optional target does
not apply to direct Land, recovery expiry or Land now.

**Landing** uses [PX4 Land](https://docs.px4.io/main/en/flight_modes_mc/land)
at current positions. At zero this includes an eligible follower in autonomous
Hold. Each supervised controller gets a bounded opportunity to confirm release
before the landing command takes control. A direct pilot recovery can interrupt
this handoff. Check the entire landing area. Spacing and touchdown times may differ.
An aircraft without confirmed control remains unconfirmed. Verify ground and
disarm for every selected aircraft.

#### Control and recovery

- Return freezes the horizontal PX4 Home recorded at arming when the aircraft
  can match it to its ground fix and the current flight. Later changes to Home
  or the local navigation origin do not move the target. Ground altitude comes
  from the observed ground fix. Without a verified arming Home, MDS uses the
  last stable fix before liftoff. A delayed airborne message can be reconciled
  with the flight controller's takeoff time.
- The leader needs a current flight record, a known launch point and active
  Smart Swarm control. The move must fit the Precision Move limits and return
  time budget. **Maximum Swarm Return duration (s)** defaults to 600 seconds
  through landing confirmation.
- Missing follower positions and close spacing are advisories. Offline aircraft
  outside **To** need no reconnection. Neither old command history nor a new
  connection adds recipients.
- Brief gaps in required leader data allow a bounded wait. Before landing, MDS
  also waits briefly for missing follower control identity. Each aircraft checks
  the expected command, flight mode and expiry locally. Pilot takeover, a
  failsafe or a newer command takes precedence.
- A follower in autonomous Hold can land when its current on-aircraft controller
  confirms ownership. Normal Hold/rejoin transitions do not need a new GCS
  mode review. An unowned or released Hold does not authorize automatic landing. Holding followers
  appear in the existing following advisory before Return.
- An error stops the sequence. Use **RTL** explicitly if appropriate. Review
  the paths since independent PX4 returns can cross.

- **Aircraft details → Cancel remaining** stops future steps without requesting
  fallback. Commands already issued continue. **Check return receipt** looks
  up a lost response without sending a second request.
- For one aircraft or an independent return, use **RTL**.
  Check **To** before confirming. For a staggered return, use **Sequential RTL**.

### Sequential RTL

The status shows the next aircraft while the queue is running. Once Return has
been sent, open **Return details** for each aircraft’s result. **Landed** requires
PX4 ground and disarm evidence in the command receipt.

Takeoff rows show ground and height observations. Hover or focus the icons
for the reading. The Start review concentrates on formation and readiness.
After launching a pair, **Other actions → Takeoff remaining** opens a separate
review of grounded aircraft. The pair stays in **To** until you change it.

**Sequential RTL** is the operator-facing sequential RTL action. It first
requests Hold, then sends native PX4 RTL commands in the displayed order at the
configured interval (10 seconds by default). The interval is between command
issuance, not between landings. Paths may cross. Each aircraft uses its PX4
return settings and destination, which can be home, rally or mission landing.
Fleet Map provides a geographic view. Operate shares its metric scene controls.

Takeoff, Start Swarm, Swarm Return and Sequential RTL share the exact **To** choice. Accepted
reduced Takeoff targets carry forward; cancelled edits do not. Choices survive
navigation in the same browser session/operator/runtime/cluster. A new cluster
defaults to its full roster; reconnects never add targets. **Hold all** is the
explicit whole-cluster exception. Omitted followers are reported as an advisory;
the operator's selected targets remain unchanged. Returning their source can
interrupt their following and does not provide flight-path separation.

![Measured two-aircraft SITL return at a 10-second command interval](../assets/smart-swarm/sequential-return-sitl.png)

Measured SITL example: the dashed lines mark RTL submissions, not landing
clearance. Height is relative to each aircraft's own home. This run illustrates
the queue; it does not prove separation for other homes, heights or return paths.
The rehearsal selected two flying aircraft with a third configured but offline:
Takeoff, following, Stop/Start and selected Sequential RTL completed without
changing the saved formation. An omitted follower is now advisory. Verify this
without dispatching a leader-only flight using
`tests/test_sequential_return_service.py::test_omitted_follower_is_advisory_and_not_retargeted`.
To repeat the selected-pair rehearsal in an isolated SITL deployment:

```bash
python3 tools/validate_sequential_return_runtime.py \
  --base-url http://127.0.0.1:5000 --drone-ids 1 2 --delay-sec 10 \
  --exercise-operator-flow --output-dir /tmp/return-rehearsal
```

This validator refuses REAL mode and never changes saved roles or offsets.

### Hold Swarm

**Hold all** sends Hold to the entire displayed cluster, including its leader,
in one press. It remains available while routine commands are waiting; no
confirmation dialog or remembered Swarm session is required. Roles and offsets
are preserved. Held aircraft do not resume following when the leader moves:
review and confirm **Start Swarm** to rejoin.

An accepted request is not a confirmed stop. Each aircraft reports **Held**,
**Disarmed** (or **Grounded** when PX4 confirms landed state), or **Hold
unconfirmed**. Disarmed Hold is a no-op: it does not arm or launch. A new recovery
request fences older pending Takeoff/Start work and invalidates unused launch
preparations, so a delayed reply cannot silently restart that work. This is a
networked flight-mode request, not a replacement for the pilot's RC takeover.

### Design persistence workflow

**Save to project** updates the project revision. **Apply to station** updates the formation used by this GCS. A saved project formation can be reopened and edited before application.

Offset fields accept signed meter values. On mobile, use the normal text
keyboard if the numeric keyboard does not expose a minus key.

Smart Swarm now has two clean command scopes:

### 1. Single-drone commands

Use Overview's general aircraft actions when you want to affect only one
aircraft. New mission starts belong on that mission's dedicated page with its
own reviewed targets, not on Overview.

Examples:

- send `RTL` to one drone
- send `LAND` to one drone
- select one aircraft in the relevant mission workspace when that mission supports a single-aircraft scope

These commands stay scoped to that drone. They do **not** automatically cancel Smart Swarm on unrelated drones.

Important caveat:

- if the addressed drone is a leader or relay leader, its followers may still react through normal leader-loss logic
- that can mean continued following, upstream reassignment, or self-hold, depending on topology and live health
- so command scope stays local, but topology side effects can still propagate through the follow chain

### 2. Normal Smart Swarm start

Open **Smart Swarm → Operate**, select the saved cluster and review its
leader/offset/status summary. Use **Takeoff** there, or take off through
QGroundControl or RC, and let the aircraft stabilize. Choose **Start Swarm** and
confirm the reviewed aircraft. Opening the page or changing inspection never
sends a command. **To** initially contains the complete saved cluster. Open it
only to deliberately command a subset. Required unselected upstream aircraft
become read-only leader references, not additional command recipients; saved
follow links are never rewritten. The takeoff does not have to come from MDS. Overview
retains fleet awareness and general aircraft actions, not a second swarm launcher.

Confirm the recipients once. **Connecting** means the follower is still
collecting leader observations. After a confirmed failed attempt releases
control, **Rejoin** sends a new request only to those followers.
An active leader continues running. **Jog** opens an aircraft picker.

Operate also shows a yellow master-caution style advisory when fresh fused
aircraft heights differ by more than 1 m. At least two valid PX4 global position
samples must be current; receipt of unrelated telemetry does not refresh their
age. No advisory does not prove that heights agree. This is an operator warning only.
PX4 and the aircraft-side admission remain authoritative for launch decisions.

Aircraft validate flight state and required references at execution.
MDS checks a missing receipt automatically with the original identity.
An absent
receipt requires fresh review and explicit confirmation, retaining the same
Start identity. The browser retains an unresolved Start in session
storage so refresh can recover that same command. Stop/Hold, Land, RTL and
pilot takeover do not wait for this review machinery. A busy Start dialog can
be closed to reach recovery controls; closing the display does not cancel an
already-confirmed command. Pending intent is scoped to that backend/runtime.

MDS still performs authoritative node-side airborne, PX4, link, and
configuration checks. These are not UI bypasses. Dashboard telemetry age is
advisory, not a second start gate. Start normally includes every displayed saved
role, independently of Overview's generic selection checkboxes. **To** also
supports an explicit healthy subset or follower retry. References need current
native airborne evidence, compatible software and matching live follow links;
they are checked before dispatch and again before the required-role barrier
releases. They receive no Start and introduce no ongoing GCS flight dependency.
An unavailable/returning source blocks Start rather than orphaning its followers.
Full-cluster starts retain the existing older-companion wire contract.

Recipient edits affect future Takeoff, Start, Swarm Return, Sequential RTL and individual recovery.
They do not stop an existing follower. **Hold all** explicitly retains full
displayed-cluster recovery. The
runtime preview reports latest ownership per aircraft, not just the newest
cluster command, so an old leader cannot mask a new follower retry.

### 3. Advanced Swarm runtime commands

Use **Smart Swarm → Operate** for live Smart Swarm control:

- **Start Swarm** for the reviewed saved cluster
- **Hold all** for the displayed cluster
- **Swarm Return** to bring the leader to launch and land **To** in formation
- **Other actions → Sequential RTL** for staggered native returns to **To**
- **Other actions → Stop following / Land here / Immediate RTL** for explicit recovery

The Operate cluster selection is independent of formation inspection and
Overview's general aircraft selection. **To** selects the aircraft for Takeoff,
Start, Swarm Return, Sequential RTL and Other actions; inspect the exact target list before
confirming. Hold all retains the entire displayed cluster. An ambiguous or non-executable
cluster blocks cluster commands instead of silently choosing another cluster.
Runtime preview and targets use the saved assignment; unsaved formation edits
do not silently change a recovery target set.

**Hold all** ends following across the cluster; **Other actions → Stop following**
ends following only for To. Both command PX4 Hold on the addressed
airborne drone; resuming requires an explicit Start. **Land here** commands each
selected drone to land at its current position. **Immediate RTL** ends following and
commands each selected drone's own PX4 Return mode. It is **not** a coordinated
formation return: PX4 may climb, choose different paths/destinations, or reject
Return if its position/home requirements are unmet. MDS recovery commands
require a working data link and per-aircraft acceptance, so monitor the tracked
result for every target and keep the RC takeover path available. Review each
aircraft's RTL configuration and landing separation before flight.

This keeps swarm intent explicit instead of overloading the generic command sender with swarm-only controls, and it preserves mixed-mission operations when only part of the fleet is flying Smart Swarm.

### Sequential Return

On **Smart Swarm → Operate**, check **To** and choose **Other actions → Sequential RTL**.
Review the **Return interval** (default **10 seconds**, range 1–300 seconds).
The confirmation lists the exact aircraft order and relative dispatch times.
MDS ends following and confirms Hold on all selected aircraft, then dispatches
each aircraft's normal PX4 RTL in that order. The interval is a minimum between
RTL submissions; delayed confirmation can extend it. It does **not** wait for
each landing. Return paths can overlap: this mode spaces commands and does not
plan collision-free trajectories or assign altitude layers. Each aircraft keeps
its own PX4 return altitude, home/rally/mission landing destination, descent and failsafes.

The GCS owns the queue, so navigating away or refreshing the browser does not
stop it. The panel recovers its status after refresh. **Cancel remaining** stops
pending commands; an already-issued Hold or RTL continues. A newer MDS flight
command affecting a participating aircraft cancels the pending queue. Before
each RTL, fresh telemetry must still show that waiting aircraft armed in Hold;
pilot takeover, disarming or missing telemetry stops the remaining queue.
Command rejection or unconfirmed execution also stops it, with the reason shown.
Use the existing command monitor for each individual Hold/RTL result.

A GCS shutdown/restart interrupts the remaining queue and never silently
resumes it. Aircraft already in RTL continue under PX4; aircraft still waiting
remain under PX4 Hold/failsafe control. The final status **RTL commands started**
does not claim that the aircraft have landed. Plan battery reserve for the
waiting interval as well as each return flight. This initial version adds no
formation, leader-election, PX4 parameter or estimator changes.

The dedicated Operate page owns the tracked swarm session contract, cluster
selection and recovery controls; it does not use a generic mission scheduling
form. Start requires a complete saved follow chain. Individual recovery remains
an explicit **Other actions** choice, not a change to Start's cluster scope.

Overview's general **Return** immediately requests native PX4 RTL for its selected
aircraft.
See the [Dashboard Operator Guide](../guides/dashboard-operator.md) for general actions.

These runtime commands publish into the same shared command activity as
Overview's general aircraft actions. The backend-backed live/recent monitor
recovers command context after refresh/navigation; runtime actions are not
toast-only events.

Mixed-mission leader rule:

- a Smart Swarm leader can be selected alone and reassigned into Standard Drone
  Show or Custom CSV Drone Show without cancelling Smart Swarm on unrelated
  followers
- the addressed leader interrupts its own Smart Swarm runtime script before the
  new show mission starts; follower drones keep their current Smart Swarm
  mission and continue tracking the leader as long as usable leader telemetry is
  still published
- use **Hold all** to stop the whole formation. For selected aircraft, use
  **Other actions → Stop following**, **Land here** or **Immediate RTL**
- if the leader changes, update the saved/runtime follow chain deliberately in
  Swarm Design instead of relying on implicit mission side effects

### Formation preview and live readiness

The dedicated **Smart Swarm → Operate** tab owns the saved-cluster control panel:
**Start Swarm**, **Hold all** and **Swarm Return** stay on the main toolbar.
**Other actions** contains Sequential RTL and Immediate RTL. Takeoff and the
preflight height strip appear when the exact **To** selection includes grounded
or unconfirmed aircraft. Once all selected aircraft are verified airborne, the
strip moves into aircraft inspection and Takeoff leaves the toolbar. Brief data
gaps use the shared presentation grace; switching **To** or cluster recalculates
the layout without changing the targets. Active or unconfirmed Sequential RTL
progress stays visible when Other actions is closed.
The first saved cluster is the initial default. The runtime
selection is retained for this GCS/mode browser session and is independent of
drone inspection, formation plots and general dashboard dispatch selection.
If the selected cluster disappears, select again; MDS never substitutes another.
The **Design Swarm** tab holds editing, graphs, imports, exports and project saves.

**Sequential RTL** defaults to **10 s** between dispatches. Review the order and
interval before confirming. Paths may cross. Immediate RTL, Land here and explicit
individual-aircraft recovery are in **Other actions**. **Stop following** commands
Hold and requires an explicit start to resume. Aircraft already in RTL continue
when **Cancel remaining** cancels pending work.

The preview is advisory, not proof of PX4 acceptance. Armed does not mean
airborne; missing/stale evidence is unknown. Confirmations bind the saved
formation revision and targets. Full starts use the cluster-start API;
partial starts are an explicit advanced exception using current unavailable
dependency exclusions. Supplied session snapshots cannot bypass cluster scope.

The `Smart Swarm Runtime` panel intentionally separates:

- saved formation preview
- live readiness snapshot

The preview shows the saved follow chain, roles, and offsets for the current runtime target. The live readiness snapshot is based on current telemetry/readiness state for the targeted drones.

Important operator rule:

- formation plots are not live flight views
- every targeted drone must have current telemetry and authoritative
  armed/airborne evidence; MSL altitude is never treated as height above launch
- runtime start performs the same final airborne admission again at command
  dispatch time
- Takeoff uses a coherent, fresh native disarmed/`ON_GROUND` observation plus
  PX4 launch readiness. Home-relative height is diagnostic, not ground clearance
  or an additional Takeoff gate. Swarm requires fresh armed/`IN_AIR` evidence,
  not an arbitrary home-relative height floor. PX4 still owns EKF, heading,
  navigation and arming checks. The props-off ground arm/disarm test retains
  its separate ±1.0 m home-height guard.
- if a target drone is not ready, fix that on `Overview` or `Mission Config` before start
- normal Smart Swarm starts are cluster-first: the page opens the first executable
  saved cluster and shows the full leader/follower roster before confirmation;
  a leader-only target is rejected before dispatch
- multi-aircraft standalone Takeoff defaults to **Launch mode → All armed first**:
  confirm native readiness, arm all, then release takeoff only after every
  selected aircraft confirms armed on ground. The shared dialog includes height,
  per-aircraft reasons and progress. See the
  [Coordinated Takeoff guide](../guides/coordinated-takeoff.md).
  Launch is not physically atomic after release: one aircraft can still reject
  while another accepts. Verify each aircraft is airborne and settled before
  starting the exact Smart Swarm cluster. PX4 checks are unchanged.

### Runtime ownership and leader changes

Each start carries a command/session ID and saved-topology revision. Both roles
acknowledge that session before the follower engages. Runtime status separates
configured role from active role and reports `Starting`, `Active`, `Partial`,
`Pilot takeover`, or `Stopped`. Missing runtime evidence is `Degraded` or
`Unconfirmed`, never proof that the aircraft stopped. If one required role
rejects startup, another role's process launch is not shown as a fully active
formation. A retry after a lost HTTP response recovers the same command ID.

The follower watches PX4 mode, armed state and landed state. A pilot switch
to Return, Land or a manual mode ends the follower's control. Reselecting
an already active Hold on a radio may produce no observable mode change.
To keep an aircraft in Hold after its link returns, use the dashboard's
explicit **Stop following** or Hold action and check that aircraft's receipt.
A command can remain undelivered when the aircraft is offline.

See [Leader-loss handling](#leader-loss-handling) for the recovery timeline.

Automatic promotion is disabled by default. The [advanced aircraft preferences](#follower-settings)
default to `MDS_SMART_SWARM_LEADER_LOSS_STRATEGY=hold_recover`,
`MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC=10` and
`MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC=1`.

`MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC=5.0` controls when stale leader data
initiates protective Hold. It is available in advanced node configuration and
must exceed both the accepted-source freshness threshold and the 2.5 s full-confidence
window. All timing changes require
a grounded node-service restart. Invalid/non-finite recovery timing or a stable
interval not shorter than the wait window logs a warning and restores 10s/1s
defaults at startup, rather than failing when protective recovery is needed.
Automatic promotion remains disabled by default; these settings do not change
saved roles or make an unvalidated moving handover available.
Change them only while grounded and restart the affected runtime. For deliberate
multi-level failover, set the strategy to `upstream_or_hold` consistently on GCS
and nodes; after the recovery window it follows a cycle-safe upstream leader,
or self-promotes and holds. Automatic recovery never saves a new formation.
User-edited leader changes use the same transition
path. Runtime assignment files carry session ownership and become inactive on
shutdown, landing, takeover, and restart.

## Slot Reassignment vs Spare Replacement

These scenarios are intentionally not the same workflow.

### Slot reassignment

Example:

- `H5` is reassigned from `P5` to `P6`
- `H6` is reassigned from `P6` to `P5`

Use:

- `Mission Config`

Effect:

- Drone Show / Swarm Trajectory slot ownership changes
- launch plots and `Drone {pos_id}.csv` mapping change
- Smart Swarm follow chains do **not** change automatically

Why:

- Smart Swarm topology is about which physical aircraft follows which physical
  leader, so `follow` remains `hw_id`-anchored

### Spare replacement

Example:

- failed fleet member `H12`
- spare airframe `H101` must take over slot `P12`

Use:

- `Fleet Enrollment` → `Replace existing slot`

Effect:

- slot `P12` is preserved
- the new physical drone takes over that fleet slot
- replacement rewrites the affected Smart Swarm `hw_id` / `follow`
  references so the spared-in aircraft becomes the new physical leader target
  where needed

### Same airframe, new companion image

Use:

- `Fleet Enrollment` → `Recover existing node`

Effect:

- same `hw_id`
- same `pos_id`
- refreshed IP / companion metadata only

## Runtime Behavior

### Leader transport and latency model

Smart Swarm now uses a dedicated leader-state contract instead of the old
generic drone-state HTTP poll path:

- primary transport: leader drone `WS /ws/swarm-state`
- fallback transport: leader drone `GET /api/v1/swarm/state`
- assignment source of truth: GCS swarm config routes
- follower-side live assignment cache: persisted runtime assignment file

The dedicated swarm-state payload exists so Smart Swarm timing can evolve
without coupling itself to the broader operator dashboard snapshot. The
transport now carries:

- millisecond telemetry timestamps
- monotonic stream sequence numbers
- leader global position/velocity
- leader local NED position/velocity when available
- yaw and yaw-rate

Follower freshness is no longer keyed off a coarse second-resolution
`update_time`. Runtime freshness now depends on the dedicated stream contract,
with HTTP fallback only when the realtime stream is unavailable.

Runtime tuning metadata and release defaults are centralized in the
[settings registry](../reference/mds-environment-registry.generated.md).
`Params` retains the Python attribute names as a compatibility reader for
existing consumers. The dedicated Settings editor owns operator changes,
review and portable profiles; editing `params.py` is not the normal tuning
workflow. Numerical integration and coordinate-frame implementation constants
retain their code owners. Former generic PD/low-pass declarations and the
unused failed-fetch counter are not a second configuration path.

### Optional leader observation relay

Direct reads use the configured preferred address, typically the NetBird
address. An enrolled LAN backup requires an enabled connection approval in the
running companion configuration. Direct WebSocket and HTTP acquisition keep
running during recovery. Use the follower's **Leader path** and sample ages
to verify which path last supplied accepted motion.

The read-only relay is disabled by default. Explicit local route credentials
opt each route in. It requires managed companions,
HTTP fallback, a current approved leader address pair and a direct sample
from an active leader with the applied formation revision. A manual source
without an active Smart Swarm session continues to use direct transport.
A relay cannot initiate tracking, change leader, replay commands or extend
the automatic rejoin window. Validate in isolation before considering field use.

When the older position or heading measurement reaches half the source-age
limit, the follower can request a fresh leader sample through the station.
One explicitly authorized peer can also provide this service. If both are
configured, the peer waits one additional HTTP polling interval on initial
loss. A healthy relay stays selected until direct recovery or relay loss.
Handback from a healthy relay requires two advancing, fresh direct observations
on one address. Each relay can read only the leader's preferred address.
The station must have direct connection approval for that leader. An aircraft
relay also requires the follower's approved address pair for the relay itself.

#### Provisioning for isolated tests

Provision private credentials outside the checkout and project backups. The
service user must be able to read `/etc/mds/auth/swarm-observation.json`
on each participant. Use a protected directory and a regular file owned by
that user or root with mode `0600`. Keep the private network or encrypted
tunnel in place. The proof covers integrity and origin, without encryption.
A missing or invalid file disables the relay. Load or revoke grants during
idle maintenance and restart the participating services.

Each file contains an `identity` string (hardware ID or `gcs`) and a `routes`
array. Each entry contains string fields `follower`, `leader` and `via`
(the station value `gcs` or one other hardware ID). All three identities must
differ. Generate two independent random 32-byte values for each route with a
secure secret manager. Encode as 64 lowercase hexadecimal characters. Share
only the listed fields through a protected channel.

| Local role | Keys in that route entry |
| --- | --- |
| Follower | `source_key` and `relay_key` |
| Leader | `source_key` |
| Station or aircraft providing the hop | `relay_key` |

Do not reuse keys across routes, distribute a complete follower file to the
relay, or reuse station API credentials. Station API authentication still
applies. Verify independent direct loss, relay loss, source loss, recovery,
pilot takeover and the operator's Hold and Rejoin controls before acceptance.

### Tracking proof workflow

If you need to prove that a follower is tracking the leader on the current
runtime path, use the dedicated tracking-analysis guide:

- [Smart Swarm Tracking Analysis](../guides/smart-swarm-tracking-analysis.md)

That workflow captures:

- expected follower `N/E/D` from leader state plus offsets
- actual follower `N/E/D`
- repeated jog-sized leader moves
- explicit NED offsets and leader jogs (body-frame transforms also have unit tests)
- JSON, CSV, and plot artifacts for later review

### Current transport behavior and next-step roadmap

The configuration watch sends a complete revisioned snapshot on connection and
after the station formation changes. Slow clients keep only
the latest snapshot. Reconnect uses jittered backoff capped at 15 seconds and
always resynchronizes current state; missed edits are not replayed as commands.
One server reader also checks for external Git/file replacement every second
while clients are subscribed. Invalid/empty snapshots retain the last valid plan.
Configuration connectivity alone never triggers Hold or changes leader-loss policy.

Both push and HTTP feed the same serial installer. Existing applied-revision
reports remain the evidence of installation, not simply receipt or arrival at a
formation position. Older servers continue to work through HTTP fallback.
This transport changes neither leader-motion telemetry nor flight gains.

**Acceptance boundary:** source/transport tests are not flight acceptance. Moving
leader handover remains a separate unfinished capability; current transitions
still use the existing Hold/ownership path. Do not use faster delivery as proof
of synchronized role changes or collision avoidance.

Current runtime contract:

- follower-to-leader state is websocket-primary with bounded reconnect/backoff
- follower-to-leader HTTP fallback is still available and intentionally kept
- fallback acquisition continues while bounded WS probes run; a valid advancing
  motion sample, not TCP/Pong/error traffic, renews stream health. An assignment
  change cancels the old target even during message silence. Both paths feed the
  existing native identity/freshness/order validator, so a late fallback response
  cannot undo newer motion.
- all active roles subscribe to the authenticated GCS formation watch; HTTP
  reconciliation runs every 30 seconds while connected, or every 2 seconds
  while disconnected (plus request duration)
- follower-to-GCS leader-change notify remains HTTP POST
- stale-data and transport-loss handling share the same failover path

Why this is the correct current design:

- realtime leader updates no longer wait on second-resolution timestamps
- the websocket stream cuts avoidable polling delay without removing the known-good HTTP path
- reconnect, stale-data grace, and failover remain explicit instead of hidden inside transport-specific side effects
- command scope and assignment scope stay loosely coupled

Why it is still not the final large-scale architecture:

- General GCS observations use shared WS/HTTP acquisition and browser ownership;
  native mission/admission, configuration, event logs and file transactions keep
  their distinct authority and semantics.
- GCS telemetry polls now run independently per aircraft with bounded async
  connections and backoff for unreachable peers, so offline fleet entries do
  not serially delay healthy aircraft. Native timestamps and stale thresholds
  are unchanged; this is observation transport, not a guidance-gain change.
- formation delivery is recoverable desired-state synchronization, not a
  simultaneous multi-aircraft authority-transfer protocol
- real-world degraded networks can still benefit from transport metrics, confidence scoring, and richer outage analytics

Recommended next industrial path:

1. keep the websocket + HTTP recovery path, without two continuous normal readers
2. validate degraded-network behavior under induced delay/loss/partitions
3. add richer operator-visible leader-state confidence and transport metrics
4. only then consider payload compression or more aggressive transport optimization

Real-world network considerations to keep in mind:

- short disconnects must not immediately cause unsafe topology churn
- stale but reachable links are often more dangerous than hard failures
- leader election should stay topology-safe even when GCS is slow or briefly unavailable
- reconnect behavior must avoid synchronized thundering-herd retries
- operator logs must distinguish transport loss, stale data, and actual flight-mode failover
- transport changes must not hide command scope; a leader-only override should stay leader-only unless explicit swarm logic says otherwise

### Mission start

When Smart Swarm starts, each drone:

1. loads the local fleet config
2. refreshes the latest swarm assignment from GCS
3. decides whether it is a top leader or follower
4. starts follower tasks only if it is configured as a follower

This avoids stale local `swarm_sitl.json` assignments at startup.

### Dynamic reassignment

During flight, the runtime periodically refreshes assignments from GCS. Supported live changes include:

- changing the followed leader
- changing offsets
- switching between `ned` and `body`
- switching a drone between leader and follower roles

When a drone transitions back into follower mode, the runtime now explicitly re-establishes offboard control and restarts any missing follower tasks instead of assuming the previous follower runtime is still healthy.

Session-scoped failover validation uses the node's own callback capability and
a topology revision check. It never writes canonical `swarm.json`; only an
explicit operator save changes the next mission's plan. NED offsets compose along skipped ancestor
links (for example, `+6 m` plus `+6 m` stays `+12 m` from the upstream leader).
Body-frame ancestor headings cannot be inferred reliably after that source
is lost, so that recovery holds instead of guessing. A failed validation keeps
the local Hold assignment until the operator changes that slot or starts a
new session; an unchanged saved assignment cannot silently restart following.

### Follower control behavior

Follower control now uses one stateful motion pipeline:

- leader and own motion must pass identity, validity, finite-value, and
  freshness checks before use
- the follower may enter a formation from a large valid separation; the
  controller reports an `acquiring` phase and closes the error with bounded
  speed, acceleration, and jerk
- leader-velocity feedforward is included in the target velocity command
- leader body-frame offsets include yaw-rate-induced offset velocity
- horizontal speed, vertical speed, acceleration, jerk, and yaw rate are shaped
  from the first command after the zero Offboard seed
- a delayed event-loop iteration cannot spend the whole scheduling delay as a
  larger acceleration or yaw budget
- topology/offset changes and leader jog-sized target changes are filtered and
  shaped without a binary zero-velocity capture gate
- a filtered, continuous position deadband reduces corrections driven by small
  GPS noise; velocity damping and the shared command shaper limit oscillation
- stale leader confidence scales feedback and feedforward together before the
  hard failover deadline

That makes the controller better suited for:

- leaders moving under mission scripts
- live jog/manual leader motion
- in-flight role changes and offset edits
- mixed-quality links where short jitter bursts should not immediately create a topology event

### Motion profile and heading freshness

The default horizontal follower ceiling is **5 m/s**; vertical speed remains
**0.75 m/s**, acceleration **1 m/s²**, and jerk **2 m/s³**. Position gain (0.5),
velocity damping (0.35), unit velocity feedforward, deadbands, and prediction
horizon are unchanged. A higher ceiling provides headroom behind a moving
leader; it does not turn a large stationary position error into a full-speed
charge. Position correction retains its smooth saturation.

Do not treat 5 m/s as a leader test-speed target. Start with gentle translation
and stops, leaving space for braking: 5 m/s at 1 m/s² needs at least 12.5 m
even before jerk ramp, telemetry delay, or aircraft dynamics. Close formations
need slower leader manoeuvres. In body frame, rotation consumes the same speed
budget as translation (`speed = yaw rate × offset radius`); at 6 m, 30°/s
alone needs about 3.14 m/s. Start body-frame testing with slow yaw in place,
then gentle combined movement. Offset changes use the existing smooth command
path; there is no collision avoidance.

For a tested deployment-specific profile, set the horizontal/vertical speed,
acceleration, and jerk overrides in [local.env.template](../../tools/local.env.template)
and restart MDS. Invalid/non-finite/non-positive values fall back to defaults.
`GET /api/v1/git/status` exposes the effective limits under `smart_swarm_policy`.
PX4 estimator, preflight, and aircraft limits are not relaxed by these settings.

The [responsive candidate](../../deployment/examples/smart-swarm-responsive.env)
uses 6 m/s horizontal, 1.25 m/s vertical, 4 m/s² acceleration and 8 m/s³ jerk.
It is opt-in and is **not a field-approved 5 m/s leader envelope**. Syncing the
example alone does not enable it; review and merge its keys into each grounded
node's local environment, restart, and verify policy readback. Keep gains,
deadbands and filtering unchanged while comparing it to stock. A 6 m/s ceiling
provides headroom behind 5 m/s translation, but body rotation consumes that
headroom too. The same continuous shaper handles braking and hover.

Debug control records include limiting factors, own-state receive age, separate
heading and leader receipt age, loop interval and command-send duration. Own
age measures local receipt, not IMU acquisition; send duration measures the
MAVSDK call, not PX4 execution. Leader source age includes source production,
transport/queuing and clock offset. None alone is pure radio latency.

See [responsive flight preparation](../guides/smart-swarm-responsive-flight.md)
for comparisons, navigation logging, remaining limitations and deployment.

Both position and heading must have fresh source timestamps. The swarm stream
and HTTP fallback carry `attitude_timestamp_ms`, refreshed only by valid
ATTITUDE messages, independently of position and heartbeat traffic. Old or
missing heading uses the same delayed-source Hold/recovery path, not a new
operator gate. Update **both nodes** before testing; an old leader without this
field cannot provide validated heading. Yaw-rate fallback uses heading-source
time and handles wraparound, not network arrival intervals. Detailed control
logs include own/target positions and velocity so tracking error can be
distinguished from command saturation; enable normal PX4 position/estimator
ULog topics as well before diagnosing real aircraft dynamics.

### Leader-loss handling

When an approved follower has both a LAN and VPN address, MDS keeps the current
path while it measures the alternate path. It does not choose an address from a
ping, an IP range, or the presence of a second radio. At a bounded interval it
opens one temporary, read-only motion stream, matches advancing frames by
aircraft/process/frame and source timestamps, and compares arrival time on the
follower's monotonic clock. Sparse, tied, or identity-mismatched evidence keeps
the incumbent path. A sustained improvement may switch once, then a hold-down
prevents oscillation; an active path failure still uses the normal fallback
immediately. The GCS may remain on its remote VPN path while followers use a
verified local peer path. The aircraft details view reports **Using LAN** or
**Using VPN** only from accepted follower-path evidence.
The project setting `MDS_SMART_SWARM_PEER_PATH_QUALITY_ENABLED` is the single
fleet-wide control for this elective comparison. Stage it once in the project
preset and apply it to the companions; do not create a separate per-aircraft
quality switch. An aircraft's verified alternate address is only an approved
route record. Removing that address is the per-aircraft exception. Turning the
fleet setting off leaves the configured address and normal transport fallback
available, but stops elective LAN/VPN quality comparison and switching.

The default `hold_recover` policy keeps the assigned leader. The following
times are measured from the last usable leader observation.

| Time | What the follower does |
|---|---|
| Up to 2.5 s | Keeps full confidence in the last accepted observation. Position and heading prediction is capped at 2.5 s from that sample. An observation older than 1.5 s is not newly accepted, but the retained sample continues to drive motion without an age slowdown. |
| 2.5 s to 5.0 s | Holds the same predicted target while scaling the complete requested motion linearly to zero. The aircraft still needs time to brake; this is not a guarantee of separation. |
| At 5.0 s | Requests PX4 Hold and waits for stable data from the same assigned leader. Automatic recovery remains eligible until the 15 s source-age deadline. |
| At 15.0 s | Automatic rejoin ends. Hold is retained; select **Rejoin** to review a new operation. |

To resume automatically, PX4 must confirm the follower is airborne, armed
and in the Hold that MDS requested. The same leader's position and heading
and the follower's own motion data must be fresh for one continuous second
with advancing position and heading samples. A single cached packet cannot restart following. Fresh arrivals do not extend the fixed 15-second permission window. Re-entry and the first motion command must occur before it expires; otherwise a new reviewed Rejoin is required. The setting is portable and editable in the same Advanced Smart Swarm group. The final requirement is retained locally so it can be shown when GCS connectivity returns.

A due flight-control override accepted by the aircraft, including Hold,
Return or Land, cancels recovery of that session. A dashboard submission
alone cannot confirm delivery. A pilot mode change, disarm, landing, lost control
authority or formation change also cancels this recovery. No saved roles change.
**Hold all** deliberately ends following; returned data cannot undo that command.
After a cancelled or unconfirmed recovery, use **Stop Swarm**, then
**Start Smart Swarm** when ready and check the new session receipt.

Operate shows **Data restored · Holding** while current leader data is back and
the follower is still checking recovery. Open the aircraft for the current PX4
mode and link sample time. Receiving updates is distinct from confirmed Offboard
entry or measured aircraft motion. Brief telemetry losses retain the existing
three-second presentation grace; current overrides and confirmed transitions
remain immediate.

Leader-loss handling now treats both cases as degraded leader health:

- outright leader API fetch failures
- leader transport that still responds while the authoritative motion-source
  timestamp stops advancing

Open **Settings → Project preset → Aircraft preferences → Smart Swarm**.
Under **Advanced**, choose **Leader-loss response**. Save the preset,
review and apply it to the intended aircraft, then restart each companion
while grounded. The available policies are

- `hold_recover` - default, stable-data rejoin in the same operation before the automatic-rejoin deadline; after expiry retain Hold and require explicit Rejoin, without promotion
- `upstream_or_hold` - opt-in ancestor recovery with composed NED offsets;
  if no usable upstream leader exists, self-promote locally and Hold
- `hold` - advanced compatibility mode that self-promotes and holds without automatic rejoin
- `next_hw_id` - advanced compatibility mode for deterministic legacy election

Optional role changes last only for the current session. For deployments
without the Settings editor, use `MDS_SMART_SWARM_LEADER_LOSS_STRATEGY`
in `/etc/mds/local.env`. The [Python alias](../../src/params.py)
`Params.SMART_SWARM_LEADER_LOSS_STRATEGY` reads the configured value.

Cycle protection is enforced in two places:

- dashboard assignment validation before save
- GCS backend validation for canonical `PUT /api/v1/config/swarm` and `PATCH /api/v1/config/swarm/assignments/{hw_id}` updates

That prevents live leader changes from silently introducing a loop into the follow chain.

## Runtime Guarantees Added In This Audit

The UI-default bullet below records the earlier runtime panel. For the current
saved-cluster Operate scope and individual recovery controls, see
[Advanced Swarm runtime commands](#3-advanced-swarm-runtime-commands).

- dedicated leader-state stream at `WS /ws/swarm-state` with `GET /api/v1/swarm/state` fallback
- expected leader identity, producer validity, finite motion values, and
  millisecond source freshness are checked before a sample enters control
- follower control waits for both own-state and leader-state lock before sending formation setpoints
- leader prediction uses the validated PX4 fused position/velocity directly,
  extrapolates only over a bounded source-age horizon, and never advances the
  measurement clock. The redundant slow Kalman filter was removed after log
  replay showed residual forward velocity and a false forward target after
  the leader stopped. The single downstream controller owns noise smoothing
- follower commands include leader-velocity feedforward before saturation, reducing steady-state lag against moving leaders
- body-frame offsets include leader yaw-rate compensation
- startup and reconfiguration use an explicit `acquiring` phase rather than
  requiring manual staging at the offset. No finite distance or target-step
  threshold rejects formation acquisition; invalid numeric state remains rejected
- the command sent to PX4 is limited from its first sample by separate
  horizontal/vertical speed envelopes plus acceleration, jerk, and yaw rate
- stale-data confidence applies to the complete motion request; invalid own
  state suspends motion, while valid target jumps and
  tracking divergence return through bounded acquisition
- follower re-entry restarts offboard mode cleanly after leader-to-follower transitions
- failed follower re-entry now retries instead of getting stuck half-switched
- stale leader telemetry now participates in the same failover path as explicit request failures
- runtime controls default to `Selected Drone`; cluster scope is opt-in, and
  every target requires fresh armed/airborne evidence
- cluster-scoped start blockers now apply only to the targeted drones instead of unrelated unsaved edits elsewhere in the design page

## Files That Matter

### Runtime and failover

- [smart_swarm.py](../../smart_swarm.py)
- [failover.py](../../smart_swarm_src/failover.py)
- [follower_controller.py](../../smart_swarm_src/follower_controller.py)
- [formation_guard.py](../../smart_swarm_src/formation_guard.py)
- [motion_state_validity.py](../../smart_swarm_src/motion_state_validity.py)
- [velocity_command_shaper.py](../../smart_swarm_src/velocity_command_shaper.py)
- [params.py](../../src/params.py)
- [local_mavlink_controller.py](../../src/local_mavlink_controller.py)
- [drone_communicator.py](../../src/drone_communicator.py)
- [drone_api_server.py](../../src/drone_api_server.py)
- [swarm_runtime_state.py](../../src/swarm_runtime_state.py)

### GCS persistence and live updates

- [swarm.py](../../gcs-server/api_routes/swarm.py)
  - `GET /api/v1/config/swarm`
  - `PUT /api/v1/config/swarm`
  - `PATCH /api/v1/config/swarm/assignments/{hw_id}`

### Frontend control surfaces

- [SwarmDesign.js](../../app/dashboard/drone-dashboard/src/pages/SwarmDesign.js)
- [SwarmRuntimeControls.js](../../app/dashboard/drone-dashboard/src/components/SwarmRuntimeControls.js)
- [swarmDesignUtils.js](../../app/dashboard/drone-dashboard/src/utilities/swarmDesignUtils.js)
- [swarmRuntimeUtils.js](../../app/dashboard/drone-dashboard/src/utilities/swarmRuntimeUtils.js)

## Operational Notes

- Smart Swarm follow links use `hw_id`, not `pos_id`.
- Slot swaps change the show slot, not the follow chain.
- Start Smart Swarm only after saving the intended assignments.
- In SITL, the default demo file is `swarm_sitl.json`; it currently defines 5 drones across two clusters.
- Use swarm runtime controls when you want either a selected-drone override or an explicit cluster-level intent.
- Use single-drone controls when you want a scoped override.
- Followers may start away from their configured offsets. Smart Swarm first
  reports `Acquiring` and moves them toward the formation through the shared
  speed/acceleration/jerk shaper. Operators must still keep the formation
  inside the configured flight/geofence envelope.
- RC, jog, Precision Move, and Drone Show actions on a leader do not end its
  Smart Swarm role session. RTL, Land, Stop Swarm, or a configured terminal
  mode ends the session. An incompatible mission sent to a follower releases
  that follower only and reports the change to the cluster.
- Leader actions borrow the session's MAVSDK server and never terminate it.
  One OS-held motion lease prevents a follower role change from issuing
  setpoints while that action is finishing. Role changes retry against the
  latest assignment; Stop/RTL/Land and pilot takeover retain precedence.
- Hover, small corrections, acquisition, and turns use the same controller:
  filtered position error, continuous deadband, smooth bounded feedback,
  leader velocity feedforward, velocity damping, then speed/acceleration/jerk
  shaping. The shaper reserves braking room before reaching a speed limit;
  saturation is normal operation, not a reason to terminate following.
- `Joining formation`, `Settling into formation`, `Following`, and
  `Following paused` describe actual follower reports. An active leader cannot
  hide a missing follower report. An unexpected control failure holds and
  remains reported until the operator stops/restarts the session.
- Deadbands trade small residual position error for quieter hovering. Tune
  `SMART_SWARM_POSITION_DEADBAND_M`, `SMART_SWARM_VERTICAL_DEADBAND_M`, the
  position-filter time constant, gains, and motion limits together using flight
  logs. Noisy-hover and lagged-plant tests are regression evidence, not proof
  against every GNSS disturbance or aircraft dynamic. This is not collision
  avoidance: large acquisition paths must still be clear, and PX4 geofences
  and estimator failsafes are unchanged.
- Do not weaken PX4 estimator, GNSS, arming, or Offboard-loss policy to make a
  field test pass. Resolve the underlying readiness evidence and review the
  active aircraft parameter profile deliberately.

## Recommended SITL Validation

For each Smart Swarm release, validate at minimum:

1. takeoff with 4-5 drones
2. start Smart Swarm on a cluster
3. change offsets and frame in flight
4. reassign one follower to a different leader
5. send a single-drone override to confirm other followers remain in Smart Swarm
6. run `Land Swarm` or `RTL Swarm`
7. verify all drones disarm cleanly

The reusable validation tool for this flow is:

```bash
python3 tools/validate_smart_swarm_runtime.py
```

For stricter acceptance or degraded-network/failover checks, also run:

```bash
python3 tools/validate_smart_swarm_runtime.py \
  --horizontal-tolerance 1.5 \
  --altitude-tolerance 0.6

python3 tools/validate_smart_swarm_runtime.py \
  --simulate-leader-dropout
```

The leader-dropout drill is SITL-oriented. It pauses the active leader
container, validates promotion / continued follower tracking, then confirms the
paused leader resumes telemetry after unpause.

## Known Next-Step Opportunities

- richer operator-facing swarm stop/hold state reporting
- smarter cluster-level leader election policies
- coordinated moving leader handover with verified successor motion ownership,
  parent-first activation and durable recovery evidence; the current role-change
  path is not a validated continuous moving handover
- UI playback and incident review tied to unified logging

[PX4 Return behavior](https://docs.px4.io/main/en/flight_modes_mc/return) ·
[MAVLink command acknowledgements](https://mavlink.io/en/services/command.html)
