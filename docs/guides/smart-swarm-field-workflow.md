# Smart Swarm operator workflow

Use Smart Swarm to fly one leader with followers, either at planned spacing or
at spacing captured from their current positions. **Design** prepares the
formation; **Operate** controls the aircraft. Opening a page or capturing spacing
never arms or starts a mission.

## Choose how the formation turns

| Reference | What happens when the leader turns its nose |
|---|---|
| **Geographic** | North/East spacing stays fixed geographically. Technical name: NED. |
| **Leader-relative** | Forward/Right spacing rotates with the followed aircraft's heading. Technical name: Body. |

Leader-relative follows heading, not direction of travel. Moving sideways without turning
the nose does not rotate the formation. In both references, **Above** is positive
up; the formation does not tilt with the aircraft's pitch or roll. Followers
also turn their own noses toward the followed aircraft's heading.

## Prepare a planned formation

1. Open **Smart Swarm → Design Swarm** and select the intended cluster. The **Formation**
   strip provides **Edit layout** (layout symbol) and **Capture positions**
   (aircraft/crosshair symbol). Planning starts from the saved layout or your
   existing draft; it does not reset your work.
2. Check the leader and each **Follows** relationship. Aircraft labels identify
   physical hardware; changing mission slots does not change these relationships.
3. Select **Geographic** or **Leader-relative**, then edit spacing using the fields
   or drag the aircraft in the linked views. Leader-relative values are Forward,
   Right and Above.
4. Review Top, Front, Side and 3D. **Links** shows relationships, not distances.
   Preview heading changes the drawing only; it does not command yaw.
   If the device cannot display 3D, use the linked 2D views and spacing fields.
   In editable 3D, select a follower and drag its Up arrow to edit Above; all
   directions are available by default. Move-plane restrictions are optional.
5. Choose **Save to project** to store the editable project formation. Choose **Apply
   to station** to change the station plan. Aircraft already tracking may move
   to the new offsets at different times.

### Check the formation on an aircraft

Open the small settings icon beside the aircraft in either roster. It compares
the aircraft's running data with the applied station plan, including roles and
offsets. Saving a draft leaves this comparison unchanged.

| Indicator | What it means |
| --- | --- |
| Synced | The station verified the running assignment for this formation. |
| Pending | The new assignment or its use by the aircraft still needs confirmation. |
| Last seen | Earlier evidence is available but the aircraft report has aged out. |
| Unknown | Current settings or their formation revision could not be verified. |
| Review | Open the detail to check identity, receiver state or local overrides. |

An administrator can choose **Resync data** for an eligible receiver. This
requests a check of that aircraft's station assignment. Wait for fresh readback.
Resync does not publish a draft, start following or force a controller switch.
The **Live formation** count covers active controller reports. **Load on Swarm
start** means there is no running formation to check yet.

### Edit a draft

Design starts with one Top drawing. Other views are optional. Select an aircraft
for **Follow…**, **Make leader** or **Separate**; **Add aircraft** joins an existing
aircraft after explicit spacing review. These actions change the draft only.

Use **Files → Open saved formation** to edit the project's saved membership,
including aircraft that are offline or waiting for enrollment. Use **Open project
formation** if no formation has been saved. **Undo** restores your previous draft.
Saving keeps the applied station formation and Operate recipients intact. Match
the station fleet before using **Capture positions** or **Apply**.

**Plan formation** opens the editable workspace. **Capture positions** previews
measurements and adds them to that same draft only after **Use capture**. Switching
setup workflows does not discard edits. These are setup modes, not flight-control
modes; Takeoff and Start Swarm remain separate.

**Revert** is a separate restore-arrow action beside **Undo / Redo**. It replaces
the draft with its saved project or station plan after confirmation, and remains undoable. It is
always visible, disabled when there is nothing to revert. It does not pull Git,
start capture, Apply, or change which setup workflow is open.

![Formation setup: Plan formation and Capture positions](../assets/smart-swarm/formation-start.png)

![Revert is separate from setup, beside Undo and Redo](../assets/smart-swarm/formation-edit-tools.png)

An older browser draft is optional under the collapsed **Unsaved draft** control.
**Restore draft** opens it for review, with Undo; **Discard draft** keeps the saved
plan. Neither action applies a plan or sends a command. A draft already matching
the applied plan does not raise a recovery notice.

![Optional draft recovery with styled Restore and Discard controls](../assets/smart-swarm/formation-draft-recovery.png)

## Capture the spacing already on the field

For best accuracy, use stationary aircraft on the ground or in a settled hover.
Capture reads observations during operations. Applying captured changes is
separate. Use independent aircraft without a shared load.

1. Place the aircraft. In **Operate → To**, select the leader and the followers
   you want to measure. Leave unused aircraft out.
2. Choose **Capture positions** in **Operate** or **Design**. The preview
   measures the selected aircraft and any leaders needed as references.
   Unselected aircraft keep their saved assignments.
3. Inspect the **3D** formation. Drag to orbit; right-drag or Shift-drag to pan.
   On touch, one finger orbits, two fingers pan and pinch zooms. Fit restores
   the whole view. **Top / Front / Side** give flat views without changing spacing.
   Solid aircraft show the proposed spacing. Ghost outlines show live
   estimates. Check the frozen sample time, motion and headings.
4. Check **Height**. Grounded aircraft default to **Same height**. Settled
   airborne aircraft default to **Current**.
5. To fine-tune spacing, expand **Adjust formation**. Choose the follower and
   check the parent shown beside its callsign. Enter signed offsets in metres
   or drag the selected follower. Top edits horizontal spacing. Front and Side
   also edit height. Positive **Above** means higher than the parent.
6. **Reset** restores one follower’s spacing. **Reset all** restores all
   spacing for the current leader, reference and height choice. **Undo**
   reverses your last action, including a change of leader or reference.
   Choosing a height option replaces custom heights.
7. Choose **Use capture** to update the browser draft. **Save to project**
   stores it for reuse. **Apply to station** changes the full station formation
   after confirmation. Check **Live formation** for aircraft confirmation.

Delayed observations retry automatically. A temporary outage preserves the
last verified sample. A scope or revision conflict requires a new capture.
To measure again after editing, choose **Reset all**, then **Refresh**.

![Capture current spacing with leader, reference and height choices](../assets/smart-swarm/capture-01-options.png)

![Captured spacing in the linked formation views](../assets/smart-swarm/capture-02-design.png)

| Height | Use it when |
|---|---|
| **Same height** (ground default) | All aircraft should follow at the same intended height. |
| **Current** (settled-airborne default) | Preserve the estimated height differences of the captured cluster. |
| **Keep plan** | Retain the saved relative heights. |

**Current** uses comparable PX4 global MSL estimates on the ground or in the
air. Inspect the height differences before using them. Mixed or uncertain
states can require an explicit choice.
Once you deliberately select Height, Refresh preserves that choice. Before a
deliberate selection, a new successful capture can update the automatic default.
The scene and selected aircraft's **Height from leader** readout show the same
draft (0 m for **Same height**) before Use capture; nothing moves until a
separate explicit mission action. Symbols are not physical footprints and the
grid is a reference plane, not terrain. The read-only 3D scene also works without WebGL.

![Current heights selected during a settled airborne capture](../assets/smart-swarm/capture-current-heights.png)

### More than one cluster

Capture keeps the cluster selected in Design or Operate. Its **Formation** selector
appears only when there are multiple formations with followers. From **All clusters**,
choose the intended formation first; capture does not silently choose or combine
independent leaders. Each capture updates only the selected aircraft’s spacing.
Capture another cluster if needed, then review and Apply the complete draft;
Undo reverses one capture at a time. Single-aircraft independent leaders have no
relative spacing to capture. Roles, heights and spacing of other clusters stay intact.

Capture records PX4's estimated horizontal spacing, not surveyed physical
spacing. It does not calibrate GNSS, heading, home or altitude. Planned heights
follow the visible Height choice; estimated height differences are copied when
Current is selected, including the automatic settled-airborne selection.
With **Geographic**, North and East spacing stays fixed when the parent
turns. With **Leader-relative**, Forward and Right rotate with each parent’s
heading. A verified ground capture can preserve the captured landing layout
for Swarm Return. Review the heading and projected spacing before starting.

Capture requires the selected aircraft and their upstream references. It never
silently stops a running controller. If following is running, use
**Hold all**, confirm the aircraft have stopped following, then capture.
Applying a captured draft repeats the inactive-state check; a concurrent Start
does not turn a pre-start capture into an unnoticed active update.

## Take off and start following

1. Open **Smart Swarm -> Operate**. The complete first cluster is selected in
   **To** by default; no extra selection step is needed. Confirm that cluster and
   fresh aircraft states. Overview inspection and command targets do not select
   this cluster. Resolve any named PX4 or connectivity blocker.
2. Select **Takeoff**. Review the aircraft selection and altitude. For a group,
   **All armed first** waits for every selected aircraft before releasing takeoff.
   It reduces partial launches; it cannot make a distributed launch atomic.
3. Confirm takeoff and watch every aircraft reach a stable hover. Manual/RC or
   QGC takeoff is supported too; an earlier MDS Takeoff command is not required.
4. Select **Start Swarm**, review the formation and confirm. Wait for follower
   engagement on every member before moving the leader.
5. Begin with gentle translation. For Leader-relative, test a slow heading change separately:
   followers need additional motion to travel around the leader as it turns.

On a Takeoff row, inspect the ground and height icons and open **PX4** for
the native verdict. Expand a reason for more detail when available. Recheck
refreshes the report. Start Swarm omits the preflight height comparison.
For a separate launch, choose **Other actions → Takeoff remaining** and
verify the grounded aircraft. The earlier **To** selection stays in place.


![Operate defaults to the full cluster with controls above the status roster; synthetic SITL aircraft](../assets/smart-swarm/operate-recipients.png)

### Fly two aircraft while a third is offline

Check **To** in Smart Swarm even if you already selected a pair on Overview.
Select the leader and the intended follower. Choose **Use 2 aircraft**.
Check the two names in the review. The third row may still say **Telemetry
delayed**. Leave it visible. No reconnection is needed for this pair.

| Intent | Control | Who receives it |
| --- | --- | --- |
| Launch or start | **Takeoff** or **Start Swarm** | The reviewed pair |
| Pause the pair | **⋯ → Stop following** or **Hold selection** | The pair in **To** |
| Recover a failed join | **Rejoin** | Only the eligible followers named in the review |
| Return together | **Return** | The selected leader and follower |
| Land or return independently | **Land here** or **RTL** | The reviewed selection |
| Stop the entire cluster | **Hold all** | Everyone in that cluster, including the third aircraft |

If someone is already following, removing them from **To** does not stop
their controller. Check their status separately. An omitted follower can
remain in motion and will not receive the pair’s Land. Only a selected
follower can trigger the Return wait for a missing follower.

A warning does not add a recipient. When the station preview is delayed, the
Takeoff and Start reviews offer **Skip station refresh for this attempt** with
the preview age. Changing the Takeoff selection clears that choice. Checking it
sends no command; the aircraft checks remain in effect. If an outcome is unknown, check the
original request in Activity. Review a new selection before retrying only
the affected aircraft. An unavailable leader needed by a selected follower
is a dependency. If a formation cannot be verified, the operator can still
review a direct **Land here** or **RTL** for the intended aircraft.

### Command a subset or retry one follower

1. Open **To**, select the intended aircraft and choose **Use N aircraft**.
   **Cluster** restores the full displayed formation. Cancel changes nothing.
2. Select **Start Swarm**. For a follower-only Start, the review identifies its
   required **Leader reference**; no Start is sent to that source aircraft.
   The review leads with the most urgent current issue. Expand **Aircraft checks**
   to see per-aircraft reasons. During a link interruption, open reasons stay
   under **Last reported checks**.
3. Confirm when ready, then verify the selected follower reports Following.
   An already-running selected follower must first be stopped with
   **Other actions → Stop following**, or finish its previous action.

![All three simulated aircraft are airborne and the original pair remains selected in To](../assets/smart-swarm/retained-pair.png)

![To stages an exact recipient choice on a phone](../assets/smart-swarm/operate-recipient-picker.png)

![Follower-only Start identifies its read-only leader reference; synthetic SITL review](../assets/smart-swarm/operate-selected-follower.png)

Sources may be flying manually or already leading. They must have fresh native
airborne evidence and not be taking off, returning or landing. An active relay
must have applied the saved follow relationship. Resolve any named issue;
there is no automatic inclusion or force bypass. Reference-based Start requires
updated companion software. The same Start receipt is looked up if its result
is uncertain; changing To does not replace that pending command.

**To** controls Takeoff, Start, Rejoin, Swarm Return, Sequential RTL and individual **Other actions**.
Deselecting an aircraft does not stop existing following or edit its role.
**Hold all** alone recovers the entire displayed cluster, regardless of To.
An accepted reduced Takeoff becomes the To choice for the next Start and Return;
cancelling the Takeoff review leaves To unchanged. Choices are remembered for
each cluster/operator/runtime in this browser session. A first visit selects
the full cluster; polls, reconnects and new members never silently add targets.

![One recipient choice across launch, following and return](../assets/smart-swarm/command-scope.svg)

**Pilot takeover.** A follower that observes Return, Land or another external mode change
releases control for that session. If peer or own-motion data goes stale while the
follower owns Offboard, it first replaces its repeating velocity with zero body
velocity and zero yaw rate. It waits for a new PX4 mode report before relinquishing
Offboard to native Hold. If the neutral update takes longer than 250 ms, or mode
reports stop for 2.5 s, the companion stops its setpoint sender. PX4 then handles
Offboard loss according to the aircraft configuration. Check native mode on the
flight controller if the ground station reports an unconfirmed handoff.
[MAVSDK Offboard behavior](https://mavsdk.mavlink.io/main/en/cpp/guide/offboard.html)
and [PX4 Offboard-loss behavior](https://docs.px4.io/main/en/flight_modes/offboard.html#offboard-parameters).

The main action stays above the roster. **Hold all**, **Land here**, **RTL**
and **Jog** appear below it as applicable. Click the **REL** heading to
switch the altitude column to **MSL**. Click it again to switch back. A single cluster has no formation selector; multiple clusters
show one selector. Large recipient summaries collapse to a count, while To and
the aircraft details retain exact identities. Scrolling the roster selects no
aircraft and dispatches nothing.

## Operator briefing and planned RC handover

For an otherwise authorized test, brief one source of routine mission control.
After initial positioning and the agreed start phase, use MDS commands while
Smart Swarm is active. Avoid routine RC mode changes mixed with automatic
following. Keep the pilot's radio available throughout the mission.

For a **planned** transfer to RC, request cancellation of the current Smart
Swarm operation for the reviewed aircraft first. Confirm the per-aircraft
outcome and that the software controller has stopped before changing to RC
control. Cancellation alone is not proof of Hold, landing or native handover.
Closing a review, deselecting a target, a fresh connection, or a GCS-only
cancellation notice does not establish that the aircraft received the request.
An unreachable or unconfirmed aircraft remains unconfirmed. **Hold all** is a
separate whole-cluster stop-following/Hold request; a connection-loss protective
Hold can still have automatic rejoin armed.

For an **urgent pilot takeover**, RC intervention remains independent of the
networked Cancel request. Do not require the pilot to wait for an unreachable
GCS or an unconfirmed cancellation. A distinct new mode-switch selection may
request takeover again; holding the switch in one position does not continually
resend that selection. Brief and verify the actual radio mapping and native
response on the motor-disabled bench.

This operating procedure reduces overlapping routine inputs. It does not
resolve the known delayed-mode-request race or replace native/physical-RC
acceptance. A request already in transport may still arrive after takeover.
Briefing, cancellation or a second pilot action must not be reported as a
verified fix. See [pilot authority and recovery limits](pilot-authority-and-recovery.md).

## Pause and resume

Select **Hold all** to request Hold for the complete displayed cluster,
including the leader. Confirm each aircraft reports Held or a confirmed grounded
state; **Hold unconfirmed** requires attention. Hold retains the formation but
does not automatically restart following. Select and confirm **Start Swarm** when
ready to resume. RC takeover remains independent of the networked request.

## Change spacing or roles

| Task | Operator sequence |
|---|---|
| Adjust spacing during an unloaded flight | Edit in Design → review → Apply plan. Following aircraft acquire the new targets smoothly within their limits. |
| Change Geographic to Leader-relative without changing the intended preview shape | Change Reference in Design; review using the correct preview heading before Apply. |
| Choose a new leader before starting | Capture → choose Leader → inspect the resulting Links and spacing → Use capture → Apply plan. |
| Choose a new leader while airborne | Hold the cluster → confirm following stopped → let aircraft settle → capture with the new leader → Apply → explicitly Start Swarm. |
| Reuse the same formation tomorrow | Choose **Save**. Open the saved formation from **Files** for review. |
| Use a different field arrangement | Capture again; do not assume yesterday's spacing matches today's placement. |

Changing leaders preserves existing relay links by reversing the path to the new
leader; it does not silently flatten a complex cluster. Inspect **Links** after
the change. Continuous leader replacement while the formation is moving is not
this workflow. Independent clusters remain independent.

Ordinary deliberate in-flight edits use the existing update/readback workflow.
The capture workflow is more specific: its Apply requires stopped following.
**Applied** means configuration installed, not position reached. Missing aircraft
may not adopt an ordinary update at the same time; do not assume simultaneous motion.

## Review height observations

On **Operate**, the height line covers aircraft in **To**. Start review also
includes any named, read-only leader references. Open the line for fused MSL
height and GPS fix reports and their ages. An unavailable or stale reading is
unknown; it does not establish agreement. In flight, when all relevant aircraft
have current airborne evidence, the difference accounts for planned vertical
spacing. Otherwise it compares the readings directly. This is an advisory; it
adds no confirmation or flight gate. PX4 and the existing aircraft-side checks
remain authoritative. See [PX4 estimator documentation](https://docs.px4.io/main/en/advanced_config/tuning_the_ecl_ekf) for background.

![Synthetic example of height observations and a stopped return](../assets/smart-swarm/height-advisory-1440.png)

## Check the leader path

Open the follower's link details. **Leader path** identifies the last accepted
source path. Check **Position age**, **Heading age** and the sample time
together. A backup address still connects directly to the leader. A station
or peer relay forwards observations only. The path describes MDS traffic
and cannot identify which radio or internal NetBird route carried it.
[Optional relay setup](../features/smart-swarm.md#optional-leader-observation-relay)
requires separate local credentials.

## Automatic rejoin after leader-data loss

By default, the follower requests protective Hold after 5 seconds without usable
leader data. Automatic rejoin has a 15-second deadline measured from the last
usable leader sample. Within that window, the follower needs fresh own
navigation, confirmed armed and airborne native Hold, and a continuous second
of fresh, advancing leader position and heading before it can rejoin. A data
gap resets the stability check. **Data restored · Holding** means data is back
while the follower is still holding. Changes to the node timing settings take
effect after a grounded companion restart. Verify the running values on the node.

At the deadline, automatic recovery ends and the follower releases Smart Swarm
control. Later leader updates alone cannot restart following. If an aircraft
shows **Rejoin required**, include it in **To** and select **Rejoin**. The review
names the selected aircraft that will rejoin, the already-following selections
that stay in place, and the read-only leader references. Confirm after the
native checks pass to start a new operation for only the named Rejoin targets.
Your **To** selection carries forward. If receipt is unconfirmed, check the
original Rejoin command.

The main action changes from **Takeoff** to **Start Swarm** once the chosen
aircraft are airborne. **Return** appears when the formation is active.
**Rejoin** stays beside **Return** during formation flight. Select it to
see follower status or review an eligible retry. After a failed handoff,
the aircraft must report an inactive session and airborne PX4 Hold with
the same assignment and an active leader. Confirm the named followers.
A link returning by itself never sends a new Start. Confirmed landing restores Takeoff.
Missing observations alone do not turn an ongoing flight into a ground setup.
The inspector still shows current observation availability. Pending command and
Return receipts stay accessible for checking, even if the current job is missing.

**Hold all**, a newer local Hold/Land/Return, pilot takeover, disarm, landing or
a changed formation cancels automatic recovery. Open the follower details to
compare **Receiving updates** with **PX4 mode** and verify **Following** after
rejoin.

## Inspect a follower’s link

**Waiting for leader data** means the follower has yet to accept a motion update
from its assigned leader. PX4 can already show Offboard at this point. Smart Swarm
uses the leader’s live position and motion plus the follower’s own navigation origin
to express global coordinates in the follower’s local frame. Each aircraft keeps
its own PX4 home for native RTL. [PX4 local-position reference](https://docs.px4.io/v1.17/en/msg_docs/VehicleLocalPosition) · [PX4 multicopter Return](https://docs.px4.io/v1.17/en/flight_modes_mc/return)

In **Operate**, the mark beside the leader ID shows the follower’s last reported
update state. A clock means delayed, a broken link means missing, and a question
mark means the observation is unavailable or expired. Select the follower to
see the sampled position and heading ages, longest update gap, and transport.
Use **Session counts** for accepted, rejected, duplicate and fallback totals.
Selecting a row only opens its details. The target selection stays in **To**.

![Example follower reporting delayed updates in the aircraft inspector](../assets/smart-swarm/follower-link-details.png)

## Return and land

On arrival, the leader can still be broadcasting its role from the original
Start while the home move owns vehicle control. Planned Land checks the
current flight owner and separately asks the matching role process to finish.
Direct recovery commands can still interrupt the planned handoff.

### Land in formation

Use independent aircraft only. PX4 controls each descent separately after
Land. Vertical spacing and simultaneous touchdown are not guaranteed.

1. On **Smart Swarm → Operate**, check **To**. Include the flying leader and
   every follower still tracking it. Leave grounded aircraft out. An omitted
   follower may keep following without receiving Land.
2. Choose **Swarm Return**. Compare the projected landing points with launch circles.
   **At launch mark** describes where an aircraft is expected to land. Its current
   distance from home can be different after Jog. Check any
   **Review advisories**. When available, **Land in** offers **Captured layout**
   from the approved ground capture and **Current formation**. Review the
   projection for the chosen layout and clear the whole path and landing area.
   The leader flies horizontally to its recorded launch point at current
   altitude. Followers align to the reviewed landing slots.
   **Landing timing** applies to this return. **Independent** lets each
   eligible aircraft begin when ready. **Best effort** seeks a shared start
   for PX4 Land after the formation settles. It does not wait for missing
   receipts. Late or unsupported aircraft can land independently. Different
   heights, descent rates and ground levels can produce different touchdown
   times. Neither choice holds a fixed vertical offset through touchdown.
3. Choose **Start Swarm Return** and watch **Going home → Settling → Landing → Landed**.
   The leader holds over launch for two seconds of stable observations. If it has
   reached the pad but remains unsettled after five seconds, or if a follower
   is missing at settlement, one recovery countdown appears (20 seconds by default).
4. Clear the current landing locations. Recovery can finish early.
   **Land now** ends the wait. **Hold all** cancels pending automatic landing
   and requests Hold for the cluster. Check the outcome for each aircraft.
   At zero, eligible aircraft land in place even if the leader remains unsettled
   or a follower is still in an owned Hold. Expect differences in spacing
   and touchdown times. Pilot control takes precedence.
5. Check **Aircraft details** for ground and disarm confirmation. Missing
   authority or missing reports can leave aircraft unconfirmed. A failure
   does not request automatic RTL. **Cancel remaining** stops future steps.
   Commands already issued continue. Once fixed-slot alignment starts, a
   follower losing its target brakes horizontally. It needs a fresh target
   to resume alignment. Cancelling leaves it braking instead of sending it
   back across the formation. Check the aircraft and use direct recovery
   or a newly reviewed Start as appropriate.

![Projected landings after a 60-degree turn using Geographic spacing in SITL](../assets/smart-swarm/projected-landings.png)

### Timing defaults

In the project GCS settings preset, choose `MDS_LANDING_TIMING` as
`independent` (installation default) or `best_effort`. Apply the preset
and restart the station while grounded. The review can override that choice
for a single return. The recovery window uses `MDS_SWARM_RETURN_RECOVERY_SEC`.
**Land now**, countdown expiry and direct **Land here** bypass the timing wait.

Under **Aircraft details**, **Land requested** means dispatch has begun.
**Landing** requires aircraft mode evidence. **Grounded · armed** still
requires disarm confirmation. Check **Landed** for each aircraft and inspect
unconfirmed outcomes before moving or powering down equipment. Activity can show **Handed over to Swarm Return** while the accepted
Land command is executing. Only fresh ground and disarm evidence confirms
completion. Unresolved and failed handoffs stay in review.

### Return independently

For staggered native returns, check **To** and open **Other actions → Sequential RTL**.
Review aircraft order and the interval, then confirm. It requests Hold and submits
native RTL commands one by one. The default interval is **10 seconds between
submissions**, not between landings. Watch each aircraft's result.

An omitted follower advisory leaves **To** unchanged. Include any follower
that should also return or explicitly stop it first. If initial Hold fails, the queue names the unavailable
aircraft and confirms that no RTL commands were sent; inspect the result before
retrying. The result shows **RTL dispatches started** when the dispatch count
is available; legacy results show **RTL commands tracked** instead. It also
shows the Hold receipts known at the stop. Later Hold receipts update the evidence but do not
restart the stopped queue. An unconfirmed RTL submission must be checked in the
command result. A request receipt alone is not a completed Hold or Return.

When Sequential RTL is active or stopped, **Review Immediate RTL for current To** opens
the normal Immediate RTL review for the currently selected aircraft. Opening the
review sends nothing; verify the listed targets before confirming.

Overview **Return** submits an immediate native return request to its reviewed
targets.

![Return review showing aircraft order and command interval](../assets/smart-swarm/capture-05-return.png)

Immediate RTL and Sequential RTL use each aircraft's PX4 return settings.
PX4 can choose home, a rally point or a mission landing. Paths may cross.
See [PX4 Return mode](https://docs.px4.io/main/en/flight_modes/return) for native
behavior. A physically attached net needs a separate loaded-flight and recovery
procedure before use.

For **Immediate RTL** or **Land here**, first check **To**, then open
**Other actions**. These commands address To, not unselected aircraft.
Land here descends at the current location; RTL follows PX4's return procedure.

## Resolve a blocked step

| Display | Next action |
|---|---|
| Position or heading unavailable | Check the named aircraft's link/navigation source, then Refresh. Capture never substitutes zero heading or raw GPS for a missing estimator position. |
| Aircraft moving or turning | Let the aircraft settle, then Refresh. |
| Following or another action active | Finish or explicitly stop that action; confirm the state before retrying. |
| Plan changed | Keep the draft, review the newer GCS plan, then retry; do not overwrite another operator's work blindly. |
| Project changed during Save | Reload the project. Review the saved formation and decide whether to keep the draft. |
| Aircraft offline | On Overview choose **Filter aircraft -> Unavailable** (or **All aircraft**) to inspect configured offline aircraft; filtering does not change command targets. **Targets -> All** changes command scope instead. Current flight states are unavailable, not proof of disarm or landing. |
| Start still finishing takeoff | Wait for the native takeoff transition to finish, then review Start again. |

For detailed configuration, recovery and limits, see the
[Smart Swarm guide](../features/smart-swarm.md). For takeoff behavior, see
[Coordinated Takeoff](coordinated-takeoff.md).
