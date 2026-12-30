# Overview operator guide

Use **Overview** to check the fleet and send general aircraft commands. Set up,
start and monitor missions on their own pages: **Smart Swarm**, **Drone Show**,
**Custom CSV Show**, **Swarm Trajectory** or **QuickScout**.

[Open the five-step illustrated guide](../assets/operator-overview/overview-operator-guide.png).
The screenshots use a synthetic fleet, not aircraft clearance.

## Check who will receive a command

**To** lists the recipients. The online count and map filters can show a
different set. Overview and Smart Swarm remember separate selections.
Check **To** again when changing pages. To operate a pair, choose the two
aircraft by name and confirm **Use 2 aircraft** in the workspace you will use.

An offline bystander can still appear in the roster. Its status does not
prevent the pair from operating. In Smart Swarm use **Other actions → Hold
selection** or **Stop following** for the selected aircraft. **Hold all**
always addresses the entire displayed cluster.

## Read an action

While a button shows **Working** or **Checking**, the request or its receipt is still pending.
**Check status** looks up an existing request. Inspect a partial result by aircraft before
deciding whether to try again. A station save confirms the draft only. After applying it,
check **Data & settings** on the aircraft separately.

Open **⋯** with a click, tap or Enter. On aircraft rows you can also right-click,
press and hold, or use Shift+F10. Escape closes the menu. In Fleet Ops and Mission Config,
**Smart Swarm flight controls** opens the aircraft for inspection. Check **To** before sending.

[Phone example in Fleet Ops](../assets/fleet-ops/aircraft-menu.png) ·
[Phone example in Mission Config](../assets/fleet-ops/configuration-menu.png)

## Check the aircraft

1. Confirm **REAL** or **SITL** at the top of the page.
2. Check the available-aircraft and attention counts.
3. Open an aircraft card to inspect current measurements
   and any issue. Inspection does not select it for commands.

Overview and Fleet Map share flight symbols. Skids on a solid line mean grounded.
Three airflow marks under the aircraft mean airborne. Vertical arrows show
takeoff or landing. Hover
the symbol or focus the aircraft with Tab for its full state. On touch screens,
tap the aircraft to open details. A dashed question mark means the state is unknown.

**Available** is the initial filter: an accepted heartbeat in the last minute.
After ten seconds without a heartbeat the card dims and shows a clock; after
one minute it leaves Available. **All aircraft** still includes it, and
**Command aircraft** finds recipients even when no longer available.
These display windows are configurable; they are not flight-readiness checks.

**Board** is the initial view. **List** compares aircraft in compact rows;
**Map** shows current trusted positions. Switching views keeps the same targets.
Aircraft without current positions remain in the list; the map provides a link
to find them. A map marker opens inspection, not command selection.

![Overview with explicit aircraft targets and general controls](../assets/operator-overview/overview-3-1440-dark.png)

Callsigns are shown when configured; **H1**, **H2**, etc. identify the physical
aircraft even when names are duplicated. **P1**, **P2**, etc. identify position
slots. Each card pairs an aircraft schematic with a small phase marker for
grounded, airborne, taking off, landing or unknown. The illustration is not an
airframe footprint, heading or proof that motors stopped. Phase, named flight
mode and ground readiness sit together beside it. One fixed strip below shows
GNSS fix, altitude/datum, transport and battery in that order, in Board and List.
The GNSS slot shows **Unknown** until a receiver observation is available. A previous report
can be marked last known. The altitude reading keeps its unit and datum visible,
with the datum on a second line when space is tight. **AMSL** (legacy **MSL**)
is elevation above mean sea level. Open the aircraft for the full reading.
REL is the height above that aircraft’s current PX4 home. Aircraft can have
different homes even when they take off from the same field.

PX4 battery charge state and any reported fault are shown with the sample age.
Low, Critical, Emergency, Failed and Unhealthy are observations to investigate.
Voltage alone does not determine pack capacity.

Battery percentage remains readable inside the smaller gauge. Exact
heartbeat age and Fresh/Stale labels remain in the link hint and inspector
diagnostics. The card uses measured Wi-Fi strength arcs, or the actual Ethernet/
USB transport symbol. No percentage is permanently repeated beside Wi-Fi.
The battery outline fills to PX4's reported percentage, shown inside; a bolt
means current, fault-free charging evidence. Unknown charge is a dash, not an
empty battery or a voltage-based estimate. Hover the instruments for voltage,
SSID and reported signal. Keyboard focus announces phase, readiness, the first
issue, altitude, battery and link. Enter opens full details. Focus never puts a tooltip
over aircraft warnings. Tap the card for details on touch devices. Cached
measurements have a dotted underline and the shared stale/link marker; their
hints and inspection retain explicit last-known provenance.
The inspector also shows the **Configured IP**; this is an address
from the shared fleet model, not proof that the aircraft is reachable. The
current state/mode and any active mission appear below. Only actual issues add
warning text. Tap/click the card for satellites, voltage and full measurements.
The **Network** detail names the companion-reported primary transport: Wi-Fi,
Ethernet, cellular or USB network. Its icon matches the transport; only current
Wi-Fi evidence shows a signal percentage. Older companions without a primary
link show their single known transport or **Multiple links** rather than guessing
which is in use. Missing evidence stays **Unknown**; stale transport is marked
**last known**. This is not proof of Internet latency or the VPN's route.
Unavailable card measurements use a dash, never an invented zero. Altitude
precision adapts to scale. The hint and inspector retain one decimal place.
Small badges on the schematic distinguish initialization from sustained flight
telemetry loss. On the ground, the card's left edge is green when PX4 reports
that arming is allowed; red covers a denial or unavailable arming verdict.
During takeoff, flight and landing, the edge instead follows the native
heartbeat: green for PX4 Active, red for Critical, Emergency or Flight
Termination. Missing flight evidence has a neutral edge, not a red pre-arm
warning. Green reports the native state; it does not certify separation or
tracking accuracy. Open the aircraft for details. A briefly missing report
keeps its last confirmed presentation for up to three seconds, within the
shared display grace. A severity-prioritized
alert marker shows the condition count. Open it to see the full reasons near
the top of the aircraft inspector. Viewing a condition does not clear it.

![Aircraft state and alert badges, shown using synthetic examples](../assets/operator-overview/state-gallery-dark.png)

![Aircraft alert reasons remain in the identity-scoped inspector](../assets/operator-overview/aircraft-alerts-dark.png)
Flight modes use names; raw codes remain in inspection diagnostics. Wi-Fi signal
uses the aircraft’s reported measurement, never inferred radio range, packet
delivery or end-to-end latency. Its last reading and transport symbol stay
visible through heartbeat gaps; details identify the reading as last reported.
A question mark on Wi-Fi marks unknown strength.

A brief refresh/link failure immediately ages the underlying evidence. During
the three-second display grace, the previous flight phase can remain visible
with **Last known · reconnecting** in the inspector. Missing GNSS, altitude and
battery reports can retain their last measured values for up to three seconds
from the sample time, marked **last known**. Local altitude uses one decimal.
New receiver observations, native flight-state changes and urgent conditions
appear immediately. Routine link attention requires three seconds of persistence,
then two seconds of stable recovery to clear. A stale heartbeat alone keeps its
age and status in aircraft details while flight telemetry is current. Already-offline
evidence, native PX4 conditions and urgent battery alerts appear immediately. Raw facts remain in
aircraft details throughout. These presentation delays do not extend the
10-second stale/60-second Available windows or relax any command/flight checks.
Failed configuration refresh is not labelled a telemetry outage. With a cached
roster, a lone failed configuration refresh stays quiet; repeated failures warn.

The compact **Software differs** notice compares source revisions with the GCS;
it is not a flight-health warning. **Version unavailable** is unconfirmed evidence,
not proof that an update is required. **Review** opens Fleet operations without
preparing or sending an update. Source updates belong to grounded maintenance.
Brief refresh failures keep the existing surface and measurements; older software
evidence becomes explicitly unavailable. No reconnect changes command targets.
Known source attention remains during the Available window instead of disappearing
and reappearing on a brief aircraft link loss. This is display continuity only;
Fleet operations still requires fresh evidence before an update.

![Compact source-review notice and symbolic link state, using synthetic SITL aircraft](../assets/operator-overview/software-review-desktop-dark.png)

[Phone view of the same workflow](../assets/operator-overview/software-review-phone-dark.png).

## Fleet Map

Overview Map and Fleet Map open with the first available positions in view.
Use **Fit** to frame the current aircraft again. **3D / Globe** opens Fleet Map
in a separate tab and copies the latest Overview search, Show filter, grouping,
cluster, spacing and recipient highlights for the same station, runtime and
operator. The copy is display-only. Later changes stay in their own tab.
If the browser blocks storage, Fleet Map opens with all aircraft visible.

Fleet Map opens in **Map** on the first visit and remembers your view. Switch
to **Scene** for metre-scaled comparisons. Each view keeps its camera. On
both maps, open **Layers** to choose a basemap, see recent paths or compare
formation spacing when a cluster is focused. **Map settings** opens the
station's configuration. MapTiler and Mapbox add style choices, rotation,
tilt and optional **3D terrain**. Use the compass to reset north and tilt. Free map stays north-up.
If imagery is temporarily unavailable, aircraft positions remain visible and
**Retry tiles** reopens the requested basemap.

Select a map marker or a name in Fleet Map's **Aircraft** roster to open the
inspector. Use the arrow beside a long roster to see more aircraft. Overlapping
markers offer an aircraft chooser. Right-click, long
press or Shift+F10 opens the aircraft actions. The inspector follows the same
hardware through slot changes. Review its direct parent, altitude, battery and
update age. Expand **Details** for GNSS, network, identifiers and timestamps.
**Software** and **Data & settings** report separate evidence. Escape closes
an open menu or inspector. Inspecting, filtering and moving the camera leave
**To** unchanged.

**Locate** centers once. **Track** follows the aircraft until manual movement
or lost position. Use **Fit** after panning away. In Fleet Map, a delayed marker briefly
shows the last reported position. It stays out of fit. The roster keeps
aircraft with missing fixes inspectable. **Map** and **Top** retain horizontal
positions when a common MSL height is unavailable. The other projections
require MSL height. **Origin** marks the station's assigned coordinates when
available. The labeled reference plane and hollow footprints show relative
height in the scene. The plane does not measure ground clearance.
Click **REL** beside the aircraft list to switch all its readings to **MSL**.
Click again to switch back. A missing reading shows a dash. This changes
only the displayed numbers. The 3D reference and aircraft commands stay unchanged.

In **Top**, north is up and east is right. **Front** looks north, with east
to the right. **Side** looks west, with north to the right. **3D** restores
the last orbit. Drag or use the arrow keys to orbit and tilt in 3D. Hold
Shift to pan. A single drag pans in flat views. Two fingers pan and pinch.
The wheel and **+** / **−** change scale. **F** fits the displayed positions.

## Watch a camera

On **Board**, **List** or in the aircraft inspector, find the camera beside
the aircraft name. **Set up** opens [camera pairing in Fleet Ops](fleet-ops.md#connect-a-pixeagle-camera).
**Check** opens the same aircraft for review. An administrator manages
pairing. Aircraft without a camera report or saved pairing have no camera
control.

![Set up beside the camera on H1 in Overview](../assets/operator-overview/pixeagle-camera-setup.png)

Select the video camera icon to watch. Check the aircraft ID and mode in
the header. Your current MDS sign-in opens one preview at a time and
**To** stays unchanged. **Close camera** or **Escape** closes the preview.
A camera picture says nothing about flight readiness.

On a desktop, drag the move handle or focus it and use the arrow keys.
Choose **Dock camera preview** to put it back above the action rail. On
smaller screens, it opens docked. A video file shows **Playback** and the transport.
A current camera feed shows **Live**.

![Overview with a simulated H1 MP4 feed over WebRTC. The PixEagle link opens the paired dashboard.](../assets/operator-overview/pixeagle-camera-preview.png)

The preview uses direct adaptive WebRTC over UDP between the browser and
PixEagle when the LAN or VPN allows it. HTTPS handles authentication and
signaling. The WebRTC sender can reduce bitrate, resolution and frame rate on
a constrained link. If direct video cannot start or stops, the player can
switch to adaptive JPEG over a secure WebSocket through the station after it
verifies the same camera. Check the transport beside **Live** or **Playback**.

| What you see | Next step |
| --- | --- |
| **Stale frame** | The picture clears while the player waits for fresh video. |
| **Preview paused while away** or **Ready to retry** | Return to the tab and select **Retry**. Playback waits for your click. |
| **Camera offline** or **Camera status unavailable** | Wait for the companion heartbeat to return. Then select **Retry**. |
| **Preview unavailable** | Select **Retry** when the link returns. If the preview stays unavailable, open **Fleet Ops**. |
| **Check camera access** | Open **Fleet Ops** in the player. Ask an administrator to check the camera and reconnect if needed. |

Select **PixEagle** beside the close button for the full dashboard in a new
tab. With station sign-in approved, **MDS Viewer · Read-only** uses your MDS
account. Check the aircraft ID and mode in the PixEagle header. The Viewer
can download available recordings and model files. **Follower Usable**
describes tracker output quality. Check **Following** separately.
Use a PixEagle operator or administrator account for local target or model
selection. An administrator manages the model catalog. If a PixEagle account
is already signed in, keep that session or sign out of PixEagle before
opening the Viewer link again.

![PixEagle shows the moving simulated H1 feed and the MDS Viewer account indicator.](../assets/operator-overview/pixeagle-station-viewer.png)

If the station sign-in is unavailable, choose **Sign in to PixEagle** and use
your [existing PixEagle account](../assets/operator-overview/pixeagle-sign-in.png).
Signing out of MDS closes its previews and ends the corresponding PixEagle
viewer session. Use PixEagle’s own sign-out to close an independent PixEagle
login.

## Select command targets

A fresh browser session starts with the **available configured aircraft** selected
once the first configuration and heartbeat snapshot have loaded. Where a
saved selection is available for the same operator, GCS and runtime, it is
restored—including a deliberately empty selection.

- The **To** control beside Takeoff/Hold/Land/Return shows command recipients.
  If they are correct, go straight to the command—no extra selection step.
- To change them, open **To**, check aircraft, then **Use N aircraft**.
  Search never excludes hidden rows. Cancel/Escape discards the draft.
- For a quick change, use the blue checkbox on a card. It updates the same
  **To** list immediately; no command is sent. It locks while an action review
  owns the recipient snapshot. The separate green readiness tick is status only.
- **Available** snapshots aircraft available now. Cluster shortcuts appear only
  for multiple clusters; **All configured** is under the ellipsis menu. The
  clear icon makes an empty draft; applying it disables commands.
- The eye-marked **Show**, search and Board/List/Map change only what you see.
  The card body opens details; only its blue checkbox changes recipients.
  A selected checkbox is not evidence that the aircraft is ready to fly.
- The eye-slash count beside **To** identifies recipients outside the current
  view (including aircraft without a current map position). Click it to reveal
  the recipient list; command recipients do not change.
- Link loss, reconnects and newly discovered aircraft never change your targets.
- If a remembered aircraft no longer exists in the configuration, resolve the
  named missing target before dispatch. It is never silently replaced.

Unselected aircraft stay readable so their hazards are not hidden. Before
confirming an action, check its aircraft names and count again.

For multiple multi-aircraft formations, the cluster icon groups the display
without changing targets. It is hidden for a single formation; the cluster
shortcut inside **To** separately changes the recipient draft.

![Command recipients are reviewed separately from the display, using synthetic aircraft](../assets/operator-overview/command-aircraft-1440-dark.png)

## Send a general command

| Control | Result |
| --- | --- |
| **Takeoff** | Opens the shared aircraft/height/readiness review. Groups default to **All armed first** before release. |
| **Hold** | Commands an airborne aircraft to hold its position; it does not take off. |
| **Land** | Lands at the aircraft's current position. |
| **Return** | Sends immediate PX4 RTL. No sequencing or route separation. |
| **More** | Ground tests, less-used actions and service controls. Read the action review before confirming. |

If a brief telemetry gap coincides with your click, the Takeoff review shows **Checking connection** and refreshes the current selection. When the data returns, the normal action is available again. A longer interruption offers **Check again**. If the connection drops after submission, the dashboard checks the original receipt in the background. When that check ends without a receipt, unresolved aircraft show **Unconfirmed**. Choose **Check command** to look up the original request without sending another Takeoff.

![Takeoff review keeps aircraft targets separate from the launch mode](../assets/operator-overview/takeoff-review-dark.png)

For an isolated intervention, inspect an aircraft and use its own controls.
These address that aircraft only, independently of the dashboard selection.
**Move** is available for a currently observed airborne aircraft. Its **More**
panel is scoped to that exact hardware ID, not the bulk selection. Opening a
panel freezes its target set; subsequent filtering or reconnects cannot retarget it.

![More actions uses the same scoped side-panel layout](../assets/operator-overview/more-actions-dark.png)

If a new general action includes unavailable aircraft, the review names them.
**Remove unavailable** creates a reduced-target review without changing the main
selection. Alternatively, **Attempt unavailable aircraft** acknowledges one
bounded dispatch attempt to the exact targets. This is not deferred delivery or
automatic replay after reconnection. PX4/native checks still apply. Takeoff keeps
its own live readiness and coordinated-launch checks; this acknowledgment cannot
bypass them. An unconfirmed command can only be looked up, not edited or resent.

![Unavailable aircraft are named in the action review](../assets/operator-overview/unavailable-target-review-dark.png)

The motor-arm test is a physical test, not just a connectivity check. On real
aircraft, confirmation requires propellers removed, airframes secured and the
test area clear. PX4 and native action checks still apply.

**Return** on Overview and **Immediate RTL** in Smart Swarm request native
PX4 return immediately. **Sequential RTL** spaces those requests in time.
PX4 can choose home, rally or mission landing. Paths may cross.

For an active formation, use [Smart Swarm → Operate → Swarm Return](smart-swarm-field-workflow.md#return-and-land).
The leader flies back to its recorded launch point at the current altitude and
heading. The review offers **Captured layout** when an approved ground capture
is available and **Current formation**. Check the projected positions and
advisories. Followers align as needed before PX4 Land is requested for **To**.
Keep the route and landing area clear for the full formation.

![Immediate Return review states its actual behavior](../assets/operator-overview/return-review-dark.png)

## Read command progress

For **Precision Move**, review the selected aircraft and choose a reference frame and step. In **Planned** mode, the arrows stage a move and **Send move** submits it. **Live Jog** sends one step on each click or tap. Height and turn controls are beside the direction pad. Drag the Jog handle or dock the panel on either side. During movement you can prepare the next step. Send it with another tap after completion. **Hold** stays available in the header. Open **Manual values** or **Tuning** for exact inputs.

**Tuning** identifies verified aircraft defaults or unavailable aircraft readback. Verified defaults are included in the move request; explicit inputs take precedence. Unavailable readback keeps station defaults labelled as such and does not replay a command or disable Hold. Change the portable baseline under **Settings → Project preset → Aircraft preferences → Advanced → Precision Move**. Fleet Nodes shows the selected aircraft’s saved and running values separately; restart its service to activate saved changes.

The top strip follows you between pages. Open **Activity** for commands in
progress, results observed this session, affected aircraft and rejection reasons.
**History** holds earlier and acknowledged results from the GCS. **Logs** shows
the transfer stage and measured progress. An unchanged reading shows how long
it has held. Reopen saved copies from **Flight Logs → Log transfers**.
**Memos** links to software or maintenance items for review.

Request acceptance is not completion. Check partial, rejected or unconfirmed
outcomes before retrying. An unconfirmed submission retains its request identity;
its **Check** control looks up the receipt without sending it again. An
unconfirmed request does not disable unrelated Hold, Land or Return actions;
their own target-bound reviews remain separate. Nothing automatically replays
when the connection returns.

Closing a review or monitor is not a command to stop an aircraft. Use the named
flight/recovery controls on Overview or the owning mission page.

Open **Alerts** for current **Warning** and **Caution** groups. Expand a group
to find an aircraft. **New** marks unseen conditions. **Clear** acknowledges one
notice and **Clear all** acknowledges current notices across the strip. Acknowledged
conditions stay visible as **Seen**. Neither action stops work, removes history,
changes recipients or resolves an aircraft condition.
Fleet observation continues while another workspace is open. When the shared
source cannot provide current evidence, the panel shows the last observation
and its age; it does not claim those conditions are current or resolved.
A GCS outage is one aggregate alert, not a repeating aircraft toast. Connection
recovery requires no transport selection and never replays a flight command.

## Understand unavailable data

**Live** means current telemetry is available. **Heartbeat only**, **Link lost**,
**Offline** and **Never seen** identify different missing-evidence situations.
Configured aircraft remain inspectable when unavailable. **Unknown** does not
mean disarmed or landed.

Last-known measurements are marked; missing measurements stay unknown. GPS fix
type and usable map position are separate. **3D fix → DGPS → RTK float → RTK
fixed** are receiver fix classifications, not an instruction from PX4 to skip
RTK. An aircraft can report a GPS fix before a valid global position is ready.

Readiness in a review is action-specific. PX4 and the drone recheck at execution;
a green display cannot guarantee physical takeoff. Position uncertainty in
metres is different from stationary drift in metres/second. The dashboard does
not bypass PX4 drift, heading, estimator or arming checks.

## Tablet and phone

The same selection and confirmation rules apply. Navigation opens from the
menu button; inspection opens as a screen-sized panel. The selected count and
action rail remain accessible. Secondary information is available by tap and
keyboard as well as hover.

![Phone layout retains targets and flight controls](../assets/operator-overview/overview-3-390-light.png)

## Mission workspaces

| Mission | Next step |
| --- | --- |
| [Smart Swarm](../features/smart-swarm.md) | Review or capture the formation. Use Operate for Takeoff, Start Swarm, Hold all, Swarm Return and Sequential RTL. |
| [Drone Show](../features/drone-show.md) | Import/review the package, check origin and launch slots, select targets/timing, then launch from Operate. |
| [Custom CSV Show](../features/drone-show.md#custom-csv-mode) | Review the shared local-frame CSV, select aircraft/timing and launch from its Operate tab. |
| [Swarm Trajectory](../features/swarm-trajectory.md) | Plan, generate and review the package, then Start from Operate. |
| [QuickScout](../quickscout.md) | Prepare the search package and use its own launch review and monitor. |

## Related guides

- [Coordinated Takeoff](coordinated-takeoff.md)
- [Fleet Ops](fleet-ops.md)
- [Telemetry altitude policy](telemetry-altitude-policy.md)
- [Runtime configuration](runtime-config-sources.md)
- [SITL Control](sitl-control.md)
