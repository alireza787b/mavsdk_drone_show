# Drone Show Guide

**Mission Type:** `1` (`DRONE_SHOW_FROM_CSV`)  
**Advanced Alternate Mode:** `3` (`CUSTOM_CSV_DRONE_SHOW`)  
**Primary UI Surface:** `Drone Show` (`/drone-show`)
**Supporting Surface:** `Mission Config` for aircraft assignments and origin

## Overview

MDS has two distinct CSV-based show workflows:

1. **Normal Drone Show**  
   Import a SkyBrush ZIP, generate one processed trajectory per drone, verify launch geometry, then schedule a synchronized multi-drone show.

2. **Custom CSV Drone Show**  
   An advanced/manual mode where every drone executes the same `active.csv` relative to its own launch frame. This is not the normal SkyBrush multi-drone pipeline.

Do not mix these mentally. The standard Drone Show path is the normal operator workflow. Custom CSV is a specialist test/research workflow.

## Save or restore a standard project show

1. Open **Drone Show → Design / Setup**. On a SQLite station, **Project show** identifies the saved design for this operating mode. Choose **Choose show ZIP**, select a Skybrush archive, then choose **Save show**. If the project already has a show, **Replace show** saves a new revision.
2. Open **Show slots** to see the planned aircraft for each position. **Unassigned** means the project has no aircraft with that slot. **Plots and analysis** opens the combined and individual previews and the available analysis. **Downloads** offers the original ZIP, source CSVs and processed CSVs.
3. To move the show and its assignments together, open **Mission Config → Backup**. On the receiving station choose the exported ZIP. Check the show filename and slot count before **Restore**, then reopen **Design / Setup**. [Project backup workflow](../guides/project-setup.md#export-or-restore)

![The restored two-slot project show with its six planned measurements and trajectory preview](../assets/operator-workspaces/project-show-restored.png)

4. To install the reviewed design on this GCS, open **Station copy**. Compare the slot counts and show times, then choose **Install on station**. Open **Operate** to check the installed show. Its plots, measurements, downloadable files and station-origin slot list use the same selection.
5. To undo, open **Station copy**, select **Restore previous copy** and confirm. If the previous station was empty, the review shows **Restore empty station**. Both choices survive a restart. The saved project stays available in Design / Setup.

![Standard show review comparing the project and installed slot counts and times](../assets/operator-workspaces/skybrush-station-copy.png)

The station records one rollback target per show format and operating mode. An older station may have the original CSVs, processed files and plots without a source ZIP. Rollback restores the available files. Aircraft keep their own installed packages. A file-backed station labels its editor **Station show** and uses its existing local import.

## Save or transfer a custom path

1. Open **Custom Show → Design / Setup**. On a SQLite station the header reads **Project CSV**. Choose **Choose CSV**, select a file, then **Save path**. When replacing a saved design, the button reads **Replace path**.
2. Check the filename, measurements and plot. Select a measurement for its reference or the plot to zoom. **Download CSV** returns the original file, including extra columns. Open **CSV format** for required columns. A project path can contain up to 250,000 samples and its CSV may be up to 16 MiB.
3. To move the entire setup, export through **Mission Config → Backup**. On the receiving GCS choose the ZIP. Check **Custom path** and its sample count before selecting **Restore**. Open **Custom Show → Design / Setup** to see the restored design. The backup can contain a Skybrush show as well.
4. To use the restored path on this ground station, open **Station copy**. Compare the project and station filenames and elapsed times, then choose **Install on station**. Open **Operate** to see the selected path and its previews. The selection survives a station restart.
5. To undo the installation, open **Station copy**, select **Restore previous copy** and confirm. If the station began empty, choose **Restore empty station**. For a change to the saved project itself, use **Mission Config → Backup → Restore previous setup**.

Installing here changes the GCS copy. Each aircraft has its own installed CSV.

Both Station copy dialogs show **Aircraft copies · Unverified**. Their receipts describe ground-station content.

![Station copy review showing the project and station filenames and elapsed times](../assets/operator-workspaces/custom-show-station-copy.png)

![Backup review showing the custom path filename and sample count](../assets/operator-workspaces/project-custom-restore-review.png)

Older file-backed stations label the editor **Station CSV**. **Validate & load** updates the installed path on those stations.

## Read the show metrics

In **Design / Setup** and **Operate**, the six instruments summarize the reviewed path or show. Select a reading for its definition. For a standard show, **Aircraft** counts the slots in the package. **Show time** is the planned timeline, **Peak height** uses the show origin, **Max distance** is the farthest three-dimensional displacement from an aircraft's first position, and **Max speed** uses the planned velocity vector. **Min separation** shows the closest planned pair when the package has a pair measurement. Select it to see the two slots and time. Select the plot to open the full-resolution image.

On **Custom Show**, **Paths** shows the one shared path. **Show time**, **Peak height** and **Max distance** use the first sample as their reference. **Operate** shows the current aircraft selection. Pair spacing depends on actual launch positions, so the separation reading displays a dash. **CSV format** contains the required columns and sample count.

![Custom Show with a shared path, its measured values and the restored trajectory and height preview](../assets/operator-workspaces/custom-show-metrics.png)

## Operate a station show

Use this workflow with the package already installed on the station.

1. Open `Drone Show`.
2. In **Operate**, check the station package name and aircraft count. A file-backed station can import its station package in **Design / Setup**.
3. Review the generated plots, metrics, trajectory validation, and safety result.
4. Review the live launch layout in Drone Show. Open `Mission Config` only to edit aircraft assignments or origin.
5. Select the launch mode in **Operate**; **Global · auto correction** is the normal outdoor choice.
6. Return to **Operate** and wait for the package, validation, safety, and fleet rows to be ready.
7. Select the exact aircraft in **Operate**. Filtering only changes visibility;
   it never changes the checked aircraft. Every selected show slot must exist in
   the package and have a unique configured hardware assignment.
8. Use the default **When ready**, or choose **After delay** / **At time**, then review and confirm
   **Launch show**. The review freezes the target IDs and requested timing;
   changing the package, assignment, reference or selection requires a new review.
   Absolute input uses the browser's local timezone; the review shows UTC and
   scheduling uses the GCS clock. Existing native synchronized-launch admission
   still applies, including rejection when the safe timing window is missed.
   **When ready** requests synchronized startup after aircraft checks; it does
   not mean immediate flight on acceptance. The coordinator records the actual
   shared trigger after preparation, and the operation view counts down from
   that tracked time. Explicit delayed/absolute times are not silently extended.
9. Monitor the operation rail and fleet rows from the same page.
10. Use **Hold**, **Managed return**, **Land here**, or **Cancel show** only when needed. Recovery controls act on the recorded show targets, not a newly edited launch selection.

An unconfirmed submission is saved in this browser session before sending.
**Check receipt** performs a read-only lookup of the original request identity;
it does not replay the command or issue a new launch after reload. A lookup miss
remains uncertain. Inspect aircraft and command history before any further action.
Accepted submissions join the shared command lifecycle and remain visible after
navigation. A completed command receipt is not independent proof of landing.

The old `/drone-show-design` and `/manage-drone-show` paths remain bookmark-compatible aliases to this same workspace. They are not separate implementations. `Custom Show` remains an advanced CSV-only path and is available from **Design / Setup → Custom CSV**.

## Import Pipeline

The importer accepts a Skybrush ZIP with one `Drone <slot>.csv` per position, including nested folders. Duplicate slot filenames are rejected. Source CSVs are converted and plotted in temporary storage. A SQLite station publishes the project revision after verifying its original ZIP, processed trajectories, images and available analysis. A failed import preserves the previous design. A file-backed station publishes the converted show to its existing directories.

## Origin Behavior in Stock SITL

The official stock SITL package ships with one tracked demo default origin:

- `data/origin.sitl.default.json`
- current location: **Azadi Stadium**

Fresh SITL uses that file only as a fallback seed so first-time testers get a consistent launch-reference baseline without a manual `PUT /api/v1/origin`.

Important distinction:

- `data/origin.sitl.default.json` is the tracked stock demo default
- `data/origin.json` is the local runtime override created after an operator changes origin from the dashboard or API
- the runtime override is intentionally untracked and takes precedence over the packaged SITL default on that machine
- if you want to return that server to the stock Azadi baseline, remove the local `data/origin.json` runtime override

So the stock demo comes up consistent out of the box, but operators can still change origin later without editing the repository.

## Control Modes

### 1. GLOBAL mode with Auto Global Launch Corrector

**Recommended for the normal outdoor Drone Show workflow.**

- uses global GPS setpoints
- uses a shared configured origin from GCS
- validates live launch-position deviations before start
- allows approximate launch placement within the configured tolerance envelope
- aborts if a drone is too far from its expected start position

Use this when:

- operators want shared-origin correction
- GPS quality is good
- the imported SkyBrush show is the active mission

### 2. GLOBAL mode with manual placement

- uses global GPS setpoints
- does **not** use shared-origin correction
- each drone uses its own captured launch position as origin
- launch accuracy depends on precise operator placement

Use this when:

- you intentionally want the legacy manual-placement behavior
- operators can place every aircraft exactly on its intended launch point

### 3. LOCAL mode

- uses local NED feedforward setpoints
- does not require the shared-origin correction path
- waypoint zeroing uses the trajectory CSV first row
- accuracy depends entirely on local estimator quality and exact manual placement

Current implementation note:

- the launch path still captures a telemetry-derived launch position before flight
- that means LOCAL mode is the right control-path audit target today, but it is not yet the final fully GPS-independent workflow

Use this when:

- you are testing local-frame execution
- you intentionally want the local-frame control path
- you have already validated the PX4/local-estimator and launch/home-reference workflow for this deployment

### 4. Custom CSV mode

`CUSTOM_CSV_DRONE_SHOW` is intentionally **local-only**.

- every drone executes the same `shapes/active.csv` or `shapes_sitl/active.csv`
- no shared-origin correction is used
- no per-drone imported SkyBrush file selection happens here
- the dashboard now treats this as an advanced/manual path, not a normal show-import mode

Use this when:

- you authored one local-frame path and want each drone to replay it independently
- you are doing research or specialized bench/SITL testing

Smart Swarm interaction:

- `CUSTOM_CSV_DRONE_SHOW` is a mission on the addressed drone; it does not
  automatically become a Smart Swarm leader command
- if that same drone is already executing Smart Swarm, the drone-side command
  gate rejects the custom show with `E203`
- for leader-follower demos, keep the leader out of Smart Swarm and start Smart
  Swarm only on the follower drones, then command the leader with Custom CSV,
  jog, manual control, or another mission as needed

## Trigger Timing and Synchronization

Drone Show missions are scheduled by canonical `trigger_time` and start through the coordinator:

- the operator can launch with a relative delay or specific time-of-day trigger
- the drone-side scheduler starts preparing slightly early via `trigger_sooner_seconds`
- the executer waits until the requested synchronized start time before beginning trajectory execution
- Drone Show, Custom CSV and Hover Test begin Python/MAVSDK setup 10 seconds
  before the trigger, rather than sharing the shorter general-action lead.
  `MDS_SYNCHRONIZED_SHOW_PREPARATION_SEC` is an advanced finite-positive setting
  that must match on GCS and nodes. The actual trigger, late-start protection
  and native arming checks do not change; Hold, Land and Return are unaffected.
  This visible deployment-scoped setting is configured in `/etc/mds/gcs.env`
  and each participating node's `/etc/mds/local.env`, or process environment.
  A coordinated grounded restart is required; one-sided environment UI Apply
  is intentionally unavailable. Deploy matching GCS/node code before using it.
- the dashboard mission scheduler now shows the synchronized execution time using the GCS-aligned UTC clock so operator confirmations and follow-up toasts do not depend on the browser wall clock

Operational guidance:

- keep clocks synchronized, especially on real hardware
- rehearse the actual delay window you intend to use
- verify the fleet is already `READY` before scheduling the trigger
- if the browser and GCS clocks diverge materially, the dashboard warns about the offset, but scheduling still follows the GCS clock
- offboard startup now also waits for MAVSDK/PX4 armability before arming, so transient pre-arm blockers are retried locally instead of immediately failing the mission start
- GCS launch dispatch now also performs a live per-drone MAVSDK armability probe for launch-from-ground missions, so passive telemetry alone cannot falsely clear a drone that PX4 would still refuse to arm
- strict synchronized missions now expose the same fail-closed doctrine in-page and in the confirmation dialog: if dispatch or startup slips beyond the safe pre-trigger / late-start window, they abort instead of pretending the choreography stayed in sync
- telemetry launch-readiness now treats `home_position_set` as actual PX4 HOME_POSITION truth, not just "a GPS position sample was seen once", so origin / takeoff readiness no longer gets falsely cleared by a fallback position cache
- `Command Control` now keeps a persistent live command monitor showing the normalized lifecycle stages (`awaiting_ack`, `scheduled`, `pending_execution`, `executing`, `finishing`, terminal outcome), the current acceptance/error counts, a same-target `Cancel Mission` path when operators need to abort before trigger time or stop a live mission cleanly, and a recent-command strip so a newer dispatch does not silently erase the previous command snapshot from view
- that command monitor now also rehydrates from the backend command history endpoints after a dashboard refresh/navigation event, and the same shared lifecycle stream now accepts updates from `Command Control`, per-drone airborne overrides, and `Smart Swarm Runtime`, so operators do not lose command context just because they changed route or used a different control surface

## Launch Readiness

The Drone Show **Operate** tab checks the real blockers for the standard Drone Show path:

- imported show exists
- origin is configured when auto correction is enabled
- live telemetry is available for launch-position verification
- critical placement errors are absent

Warnings remain visible for:

- GPS-quality concerns
- manual-placement assumptions
- non-critical placement drift

The operator surface distinguishes four outcomes instead of collapsing them into
one boolean:

- **Ready** — all required checks pass.
- **Ready with correction** — global auto-correction can handle a warning-level
  launch deviation; the measured aircraft and deviation remain visible.
- **Review** — a non-blocking warning or manual-placement assumption needs an
  operator decision.
- **Blocked** — origin, telemetry, PX4 readiness, trajectory analysis, or
  error-level geometry is not valid. The preflight row links directly to the
  page that can correct it.

**Launch geometry → Review layout** owns the shared expected-versus-live plot
and map. It uses the existing native deviations and trajectory-start API, not a
second geometry calculation. **Edit assignments** opens Mission Config; clicking
an aircraft in either view opens that exact hardware identity for editing.
Mission Config no longer embeds or polls show plots. Opening the layout from its
link expands the review directly; neither inspection nor navigation dispatches a
mission or changes command targets. A missing map origin is an edit link, not
invented coordinates; local-mode launch policy is unchanged.

Show imports render light and dark JPEGs from the same Matplotlib figure for
both combined and individual trajectories. Operate, Design / Setup and the
fullscreen viewer share one theme-aware renderer; changing the dashboard theme
switches assets without image inversion or changing aircraft colors. The plot
list keeps canonical gallery names in `filenames` and exposes theme choices in
`variants`, with a `revision` for cache invalidation. Existing canonical URLs
remain light/print compatible. To refresh older assets, run `plot_drone_paths`
with explicit processed/plot directories using the GCS service's Python virtual
environment; no trajectory conversion or aircraft command is required.

UI evidence probes must verify actual selected image names and image pixels,
not only page layout. Use `tools/probe_drone_show_operator_ui.py --plot-dir ...`
to validate real generated JPEGs across both themes, Operate, Setup and fullscreen.

Normal launch/landing at zero height produces no warning or finding. Minimum
show height is neutral data relative to the show origin, not measured terrain
clearance; even a negative height can be intentional for a lower landing area.
The historical `min_ground_clearance_m` API field is retained for compatibility
but has this show-relative meaning. No terrain/phase safety claim is inferred
from it. A configurable minimum-navigation-altitude/motion check would require
an explicit venue envelope, not arbitrary radius or percentage exclusions.
See [Skybrush's safety-check semantics](https://docs.skybrush.io/public/skybrush-studio-for-blender/latest/panels/safety_and_export/safety_check.html).

Separation violations (including exact overlaps), malformed/unaligned trajectory
data, explicit unsafe status and unexplained analysis failures remain actionable.
**View findings** opens aircraft pair, time, measured separation, analysis limit
and a corrective action. After updating from the former ground-minimum logic,
explicitly regenerate cached metrics with the normal processing workflow;
do not add a UI suppression rule for old cached `CAUTION` values. Fleet summaries
remain compact; the aircraft list is searchable and scrolls independently.

Flight control keeps **Immediate RTL** visible at all times. **Managed Return**
is under **Other actions** because it requires review of aircraft order and
interval before dispatch.

Validator note:

- the acceptance validator can target a live subset with `--drone-ids`, so offline config slots outside that selected subset do not fail the run by themselves
- that same validator still treats selected `status=error` deviation rows as launch blockers, matching the operator launch-readiness doctrine above
- the validator now re-checks selected-drone launch geometry immediately before each show/custom-show dispatch, so an idle-but-displaced fleet fails fast instead of launching from a bad staging state
- if you chain Smart Swarm or Swarm Trajectory drills before Drone Show validation on the same SITL fleet, recreate or otherwise restage the fleet on the show launch slots first
- `--expected-show-count` still refers to the imported Drone Show package size, not the selected live validation subset

That keeps the operator signal focused on actual launch blockers instead of generic page state.

## Overrides and Safety Actions

Generic flight actions remain available during or after a show:

- `HOLD`
- `LAND`
- `RTL`
- `KILL` only for true emergency cases

These are still per-drone commands. Rehearse your abort policy before flight testing so operators know when to use:

- a single-drone override
- a group/fleet action from the dashboard controls
- a mission cancel followed by explicit recovery commands

Operational dashboard note:

- the per-drone override strip on each overview card is intentionally treated as an airborne intervention surface
- when a drone is still disarmed, the controls stay visibly unavailable instead of pretending they are useful on the ground
- when telemetry is unavailable, the card tells the operator to recover link authority before attempting a per-drone override
- the per-drone `Mission` badge now reflects the live/current mission field; if the drone is idle the badge falls back to `No Mission`, and the last mission remains secondary history context instead of replacing the live label
- the overview Actions tab now keeps flight/test overrides compact by default, while still allowing optional GCS-clock scheduling for those actions when operators need a delayed takeoff or rehearsal start
- standalone `TAKEOFF` now reuses the same bounded PX4 armability retry gate as the synchronized mission launchers, so operators get the same "retry briefly, then fail loudly" startup posture instead of a one-shot arm attempt
- those standalone scheduled actions remain best-effort after acceptance; they do not inherit the strict offboard fail-closed queue window used by Drone Show / Custom CSV / Swarm Trajectory
- maintenance and danger actions remain immediate so recovery operations do not silently inherit a delayed trigger

## Where imports are saved

On a SQLite station, **Design / Setup** saves the current project revision in the mode-specific external catalog. Its referenced objects contain the source and previews for each show, plus processed trajectories for Skybrush. Both designs travel in the project backup. A file-backed station saves to its configured show directories. The **Operate** tabs read the packages installed for that station.

## Custom CSV Operational Note

Custom CSV now has its own dedicated dashboard surface at `Custom Show`.

[Illustrated workspace walkthrough](../assets/operator-workspaces/operator-workspace-guide.png)
([printable PDF](../assets/operator-workspaces/operator-workspace-guide.pdf)).
The illustrations use synthetic demonstration aircraft, not flight clearance.

Use **Design / Setup** to review the saved design. For the installed CSV, open **Operate** to
select exact hardware IDs and use When ready, After delay or At time. The confirmation
always uses native mission type 3 with LOCAL setpoints and no global-origin
correction. Every selected aircraft replays the same CSV in its own launch frame;
this is neither a SkyBrush multi-file package nor an implicit Smart Swarm leader
command. Native command/readiness and mission-conflict guards remain authoritative.

**Active CSV identity** shows a SHA-256 fingerprint of the GCS file for review.
It is not an immutable drone-side execution binding or proof of fleet file sync.
Changing that identity invalidates an open launch review. Observe the existing
repository/package delivery workflow before executing the file on aircraft.

Operate puts Launch, Hold and Immediate RTL first. **Other actions** contains
Managed Return (the shared sequential RTL queue), Land here and Cancel mission. Recovery
uses the recorded Custom CSV mission targets, independently of the next launch
selection. Hold ends execution rather than pausing it; cancel alone does not
prove Hold or landing; simultaneous native RTL paths may overlap. Custom CSV and
normal Drone Show have separate operation-history projections. Unconfirmed
receipts use the same session-persisted, read-only lookup described above.

Design / Setup validates and loads a CSV without starting a flight. The path
preview uses generated light/dark images, preserving path and start/end colors.
For an older light-only station preview, **Refresh preview** creates both images without
changing `active.csv`, its fingerprint or aircraft files. Switching tabs retains
the selected aircraft, timing and uncertain-receipt state. Completed runs sit in
the collapsed **Last run** section rather than occupying the flight controls.

![Custom Show setup with a generated dark preview](../assets/operator-workspaces/custom-setup-dark.png)
![Custom Show controls and selected aircraft](../assets/operator-workspaces/custom-operate-dark.png)

Mission Config places assignment search, Save and origin review above
the responsive aircraft editor. Live plot/map review belongs to Drone Show's
Launch geometry panel, reached through **Drone Show · launch layout**.
Enrollment, identity guidance and import/export tools remain available in
disclosures. Detected nodes are never enrolled automatically. Configuration save
review retains duplicate/missing-trajectory guards; changing the review clears
any previous duplicate-slot acknowledgment.

![Mission Config aircraft assignments](../assets/operator-workspaces/mission-config-dark.png)

That page is intentionally separate from the normal SkyBrush Drone Show workspace:

- operators can upload one ready-to-execute protocol CSV
- MDS validates the file, stores it as `active.csv`, and regenerates the preview
- no SkyBrush conversion, per-drone file mapping, or shared-origin correction happens there

Keep the workflows mentally separate:

- `Drone Show → Design / Setup` is the normal multi-drone SkyBrush import path
- `Custom Show` is an expert-only override path for specialized testing and research
