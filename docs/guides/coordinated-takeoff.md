# Takeoff with all aircraft ready

Dashboard, Smart Swarm and aircraft-card Takeoff controls open the same review.
Takeoff does not start following; start Smart Swarm separately after both aircraft
are airborne and settled.

The review displays native PX4 arming details alongside MDS observations.
**Independent** Takeoff lets the operator continue with unverified MDS
observations. The aircraft confirms fresh disarmed/on-ground state before requesting native
arming and confirms armed/on-ground state before requesting Takeoff. It then
tracks airborne confirmation. It reports a completed launch only with continuous
native evidence of a transition from on ground to airborne. A fresh altitude
baseline also lets MDS verify climb. If PX4 rejects Takeoff after acknowledging
arm, MDS checks the current state. It requests normal disarm only when the
command observed a disarmed ground start and fresh state still confirms armed
on the ground. An uncertain request or interrupted link requires operator
recovery unless fresh observations confirm disarm.

**All armed first** obtains fresh, command-bound ground state before arming
and waits for every selected aircraft to confirm armed and on the ground
before release. Review flags expire after at most five seconds without renewal.

- **PX4** displays the native Events arming report when available, including the selected mode and decoded problems. Command results and time-correlated denial messages remain separate from the Events report.
- **MDS observation** identifies unavailable or stale telemetry, the aircraft
  state required for this operation, and advisory system, sensor, GPS, home,
  health, and battery findings. The MDS battery reserve threshold controls
  the advisory only. PX4 owns battery-related arming decisions.
- **Coordination** identifies software compatibility, the all-armed release
  barrier, cancellation, and partial-launch recovery. Start Swarm separately
  checks airborne state, flight mode, formation, and command ownership.

### Readiness audit

| Evidence | How launch uses it |
| --- | --- |
| MAVLink system state, sensor flags, GPS fix/HDOP, home initialized, and the MAVSDK health booleans | MDS observations. These previously formed a parallel arming prediction. PX4 evaluates the health requirements for its active mode. |
| Low or missing battery estimate | The MDS reserve is a separate threshold configured by `MDS_LAUNCH_BATTERY_MIN_REMAINING_PERCENT`. It supplies an advisory. Missing or stale battery and health samples describe evidence availability. |
| Fresh disarmed and on-ground state | Required operation admission for Independent/Coordinated Takeoff and Swarm Trajectory. Command preparation and execution sample it at their respective boundaries. A missing sample cannot prove the requested ground start is applicable. |
| Actual navigation reference | Required where the mission uses it for geometry or altitude conversion. Missing geometry is an MDS observation. |
| PX4 arm acknowledgement | The arming decision. A missing acknowledgement leaves the outcome unknown and MDS never automatically replays it. |
| Armed, on-ground release reports and airborne Start Swarm eligibility | Operation coordination. Every selected Takeoff participant must confirm before release. Smart Swarm requires airborne and mode evidence, valid selected roles and references, and command ownership. Its runtime verifies live airborne state and obtains actual navigation references. |

## Operator steps

1. Select the aircraft or complete swarm cluster and choose **Takeoff**. The
   initiating page's aircraft are already checked; unrelated aircraft are not
   added to this review.
2. Set **Takeoff height**. Check the names and live readiness rows. Aircraft
   checkboxes only control inclusion in this Takeoff.
3. Check the aircraft count. **Select all** and **Clear** change the review roster. For **Independent** Takeoff, use **Continue with unverified MDS observations** to acknowledge missing ground observations. Current armed or airborne evidence is not overridden. For **All armed first**, resolve the aircraft-state findings before confirming.
4. For a group, leave **Launch mode → All armed first** selected unless you
   intentionally want **Independent** execution. Clear the launch area, then
   choose **Arm & take off** once. Motors may start
   during arming. There is no second confirmation while aircraft are armed.
5. Watch **Arming → Taking off → Airborne**. Before launch release,
   **Cancel launch** cancels the operation; **Close** only closes the dialog.
6. Verify each aircraft's actual flight state before starting Smart Swarm.

Selection locks on confirmation. Excluding an aircraft affects only this
Takeoff, not the saved formation or the complete-cluster **Start Swarm** action.
No aircraft is automatically excluded because it is blocked. An uncertain
submission retains its exact selected subset for receipt recovery, including
after closing and reopening the same review.

The captures below use simulated browser responses, not real aircraft telemetry.

![Takeoff review, selection, blocked readiness, arming and confirmed cancellation](../assets/coordinated-takeoff/takeoff-workflow-combined.png)

Full-size views: [Ready](../assets/coordinated-takeoff/01-ready.png),
[Blocked](../assets/coordinated-takeoff/02-blocked.png),
[Arming](../assets/coordinated-takeoff/03-arming.png),
[Cancelled](../assets/coordinated-takeoff/04-cancelled.png).

If arming fails, the group receives no takeoff release. The system cancels the
attempt and normally disarms aircraft it armed when fresh telemetry confirms
they are still on the ground. An unconfirmed recovery requires pilot attention;
it is not displayed as successful disarming. Retry is always an explicit action.

**All armed first** coordinates arming and launch release. It cannot make
independent PX4 aircraft take off atomically. A rejection or communications failure
after release can still produce a partial launch. Pending releases are cancelled;
conditional Hold recovery must not override pilot takeover, a newer command or
native Return/Land. The failed aircraft retains its own failed-climb recovery.

Choosing **Independent** explicitly selects independent Takeoff. It does not bypass
PX4 preflight checks. Single-aircraft Takeoff keeps its existing execution path.
The dialog shows **Single aircraft** when only one is selected. Re-selecting a
group restores its previous mode. After confirmation, a compact height/mode
summary replaces the settings; bulk-selection actions are hidden.

## Deployment and verification

Coordinated Takeoff requires supporting GCS and node software. Unsupported nodes
are identified before launch; the GCS never silently substitutes independent
execution. Both official and private deployments must verify the actual node
revision before field acceptance. This does not require changing PX4 preflight,
formation, controller gains, or automatic disarm parameters.

The node reads its actual `COM_DISARM_PRFLT` before arming and bounds its own wait
inside the usable window. PX4 automatic disarming remains a backup. Loss of GCS
connectivity cannot extend the armed wait indefinitely. Runtime timing defaults
live together in `Params.COORDINATED_TAKEOFF_*`, not in per-page UI rules.

Protocol messages are bound to the existing command identity and per-aircraft
callback capability. Freshness challenges, bounded leases and a shared release
time prevent old readiness reports from authorizing a new launch. The command
journal records decisions; restored commands never regain old release authority.

## API contract

- `POST /api/v1/commands`: standalone Takeoff accepts `takeoff_mode`:
  `coordinated` or `independent`. Groups default to coordinated; single targets
  use independent execution. The reviewed mode is part of command identity.
- `GET /api/v1/commands/takeoff-readiness?target_drone_ids=1&target_drone_ids=2`:
  read-only native per-aircraft readiness, capability support and remaining
  freshness lease. No arming or dispatch occurs.
- `POST /api/v1/commands/{command_id}/cancel-launch`: operator-authorized
  cancellation before release. Closing a browser dialog does not call it.
- `POST /api/v1/command-reports/takeoff-stage`: node-only stage exchange,
  authenticated using the existing command-report capability header. It does
  not grant a general Arm or Takeoff capability.
- Existing command status includes `coordinated_takeoff`, a sanitized progress
  projection. Internal challenges and credentials are never operator fields.
- Conditional `HOLD` may carry `expected_control_command_id` for group-failure
  recovery. The node rechecks current ownership and fresh native takeoff state
  before allowing it. This is not an operator override or a general bypass.

Browser screenshots are simulated UI evidence, not proof of flight behaviour.
Before hardware acceptance, validate success, rejected arming, cancellation,
communications loss and partial-launch recovery in two-aircraft SITL.

### Current source-candidate acceptance

Two-node PX4 SITL passed a successful all-armed launch, immediate cancellation,
cancellation after an aircraft armed, and native PX4 preflight rejection. The
test source was overlaid onto the stock image; it is not a newly distributed
image or hardware-flight approval. Tests cover additional stale-data,
lost-response, ownership and restart cases, but not all have live fault-injection
evidence yet.

Repeated native readiness probes after landing can intermittently miss SDK
telemetry despite fresh MAVLink input. This remains an acceptance issue; closing
the connection iterator fixes a proven cleanup omission, not the whole defect.
An unavailable sample is not a proven PX4 preflight rejection and must not be
treated as Ready. See the [implementation checkpoint](../plans/2026-10-30-coordinated-takeoff-checkpoint.md)
for evidence and the remaining release boundary.

### PX4 arming acceptance in SITL

Use a matched GCS and node build in an isolated SITL fleet. With
`tools/validate_coordinated_takeoff.py`, save one JSON result per scenario.
Use `arm-denied` with one connected, disarmed simulator configured to deny
arming. Use `stale` while one selected simulator is unavailable. Use
`reconnect` with that same simulator initially unavailable and restore its
link when prompted. For `partial`, arrange a post-release fault on one
simulator after a peer has reported airborne, and save the related Hold
receipt and ownership evidence from the command journal. Preserve unified
PX4 and node logs for each run. Run the existing mission smoke validators for
Drone Show, Hover Test, Swarm Trajectory, QuickScout, and Smart Swarm on the
same build before hardware release.
