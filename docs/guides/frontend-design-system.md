# Frontend Design System

This guide is the canonical UI/UX contract for MDS dashboard changes. It is for
human maintainers and AI agents working on official or customer forks.

## Product Goal

MDS is an operator console, not a documentation page. Every screen should make
the current state, risk, and next safe action obvious from a quick scan.

Use this information hierarchy:

1. Always visible: aircraft identity, status, target count/scope, runtime mode,
   stale or unknown evidence, primary action, and actionable partial/uncertain results.
2. On hover, tap, or info affordance: supplementary meaning, cause, and secondary metadata.
3. In linked docs or drill-down views: setup instructions, policy, full context.

If a sentence explains policy or workflow, it usually belongs in a tooltip,
expandable detail block, or guide, not as permanent page chrome.
Action consequences and safety-critical uncertainty are exceptions: keep them
visible at the decision point. Never require hover or color alone to recognize them.

Group current conditions across the full observed fleet. Bound the number of
rendered details and retain aircraft search. A source outage has one notice.
Advisory details use their own source timestamps. A missing measurement stays
unknown. Acknowledgment is optional and has no effect on commands or recipients.

## Workspace structure

Start with the task and the evidence the operator needs to do it.
Use the shell for navigation and identity once. Omit an unnecessary subtitle,
summary strip, repeated section title or duplicate status count. Use a table
for comparison, a spatial view for position and a single inspector for detail.
Reserve notices for changes that need attention. An empty view should offer
a useful next action.

Overview uses the shared application shell with a dedicated flat fleet surface,
view switch, inspector, and target/action rail. Do not force its aircraft into
stacked generic cards merely to reproduce another page's composition.

On a narrow screen, keep flight recovery in reach while reviewing the aircraft.
Collapse setup and advanced controls first. Check keyboard navigation and touch
with the actual longest aircraft names and partial results.

### Available-space layout

The application `.content` owns the outer gutter and exposes `--workspace-height`.
A direct `PageShell` fills its available width without adding a second gutter;
panels own their internal spacing. Maps, editors and logs should size against
that available area, not independently subtract arbitrary viewport offsets.
Keep prose/form readability limits local rather than narrowing the whole page.
Do not hide sizing defects with `overflow-x: hidden` on body/root/content.
Wide tables or data surfaces scroll within their own panel. Account for both
sidebar states, browser zoom and mobile navigation when testing.

## Action Bar Standard

Give one operation visual priority. Keep its location stable as the current
phase changes. Use `PageActionBar` for routine document actions. Flight controls
need a persistent secondary group with named scope. A pending launch or move
must leave recovery reachable. Review the intended recipients once, then track
the command alongside telemetry without trapping focus in a progress dialog.

## Fleet And Mission Ownership

Overview owns fleet awareness and general aircraft commands. Drone Show,
Custom Show, Smart Swarm, and Swarm Trajectory own their mission execution in
their dedicated workspaces; do not recreate mission launchers in Overview.
Sequential RTL belongs to the relevant mission workspace. Smart Swarm also
owns Swarm Return. Overview Return sends the immediate native return request.

Overview Board, List, and Map are deliberate views of the same fleet resource
model, not simultaneous independently polling surfaces. Keep aircraft identity
and ordering stable. Inspection is separate from command-target selection;
changing a filter, view, or inspected aircraft must not retarget a command.
Initialize a one-time snapshot of available configured aircraft only when the
roster and heartbeat snapshot are known and no saved selection exists. Restore deliberate selections, including None, in
their deployment/runtime/operator context; missing or invalid saved targets
must never silently widen to All. The command-adjacent **To** chooser owns an
explicit draft, applied with **Use N aircraft**; Cancel leaves scope unchanged.
Its presets snapshot identities, never subscribe to availability or a cluster.
Card bodies/markers inspect only; a distinct blue card checkbox edits the same
recipient state as **To**, never the green readiness indicator. Lock recipient
edits while a frozen action review is open. Smart Swarm reuses this chooser with
a full-cluster preset; it does not subscribe targets to live availability.
Its **To** choice covers Takeoff, Start, Swarm Return and Sequential RTL. **Hold all** alone
is explicitly whole-cluster. Persist exact choices in their browser-session,
operator, runtime and cluster context. Carry forward only the accepted Takeoff
payload, never cancelled edits or the pre-review roster. Show the selected/total
count beside controls and retain named blocked/unavailable evidence while
refreshing. Cached observations never replace command-bound native preparation:
keep the review available through gaps, then report preparation and its result.
Package, target identity, synchronized timing and native flight requirements
still apply.
The eye-marked **Show** tools affect visibility only. Hidden-recipient counts
use actual rendered identities, including Map's current-position restriction.
Keep essential command labels and identities visible; use symbols and hover/tap
help for routine status, without hiding consequential actions behind hover.

Widgets and the inspector consume the shared resource/model freshness and
source labels. Failed polling must not freeze a fresh badge indefinitely.
Unavailable evidence stays unavailable: armed alone does not prove airborne,
and missing telemetry does not prove disarmed or landed. Do not invent readings
or duplicate native readiness/command policy in a view component. See the
[Dashboard Operator Guide](dashboard-operator.md) for the complete operator flow.

Aircraft edge meaning follows flight phase. Grounded aircraft use the native
arming verdict. Taking off, airborne and landing aircraft use current native
MAV_STATE: Active is green; Critical, Emergency and Flight Termination are red.
Unavailable flight evidence is neutral after the shared brief-loss grace.
Armed alone never proves phase or health. Keep the condition's meaning in its
accessible hint and the inspector; no new permanent explanatory card text.

Return review must name the exact recipients and show the projected landing
positions. Offer **Captured layout** only with approved ground capture evidence
and retain **Current formation** as a separate choice. Keep advisories and direct
recovery accessible. Keep flight identities tied to their receipts across a new
flight. A delayed station preview override applies only to the reviewed attempt
and leaves native checks in effect.

Battery presentation uses reported charge state, fault and sample age. Keep
unknown and stale evidence distinct. Battery advisories do not change targets
or command availability. Optional observation relays require explicit local
provisioning and remain read-only.

## Copy Standard

Map and 3D aircraft details share `MapAircraftInspector`, with one bounded,
scrollable viewport and an accessible identity/Close header. Do not recreate
provider-specific popups with guessed content heights or frame-by-frame React
position updates. Keep inspection identity separate from command targets; a new
aircraft must not inherit an open action or jog review. Network icons/labels come
from the reported transport, not IP ranges or the presence of a secondary radio.

- Omit a subtitle if the title and data already explain the view.
- Buttons should use one or two words where practical.
- Badges should be noun/adjective states: `Ready`, `Blocked`, `SITL`, `REAL`.
- Avoid repeated paragraphs across page shell, cards, and notices.
- Put advanced explanations in the route guide linked by the page docs button.

## Operation progress

Every lasting operation shows its current stage, whether work is advancing,
and the next available action in the same stable location. Reuse shared loading,
step and result primitives across setup, boot, sync, transfer and mode changes.
Use measured progress when available; otherwise show a short stage label with
restrained activity, never a guessed percentage or an indefinitely fresh spinner.
A stalled source, failed attempt and retry must be distinguishable from active
work. Completion follows verified readback. Keep secondary diagnostics behind
an accessible detail control. Reserve space so updates do not shift controls;
respect reduced motion and settle routine presentation without hiding uncertainty.

Keep the action in place while its label changes from **Sending** to
**Checking receipt** during a read-only lookup. Show the verified result or
an explicit **Unconfirmed** state with a way to check the original request.
Reserve retry wording for an actual retry and identify what is being retried.

Use the shared `ActionButton` for an operation with a confirmed outcome. Its
idle content reserves the control's width. Set `pending` during submission,
`checking` during reconciliation and `success` after readback. An error
action must say what it retries. Flight controls recover an uncertain request
by identity. Never send another movement on a timer.

For partial or uncertain receipts, supply a separate status lookup or leave
the action disabled until reconciliation. A resolved promise alone only ends
local progress. Keep the existing action label accessible on icon controls.
Use the shared aircraft menu for contextual commands. Preserve a visible
keyboard and touch trigger, restore focus on dismissal and keep callsign
and primary state visible as the row collapses.

## Notification delivery

The command monitor owns command feedback. Merge transitions by identity.
Progress stays beside the work. Activity keeps one evolving record and shows
late evidence. Alerts track ongoing fleet conditions. Reserve brief toasts for
off-page outcomes and deliberate saves. Keep an unresolved outcome visible
with the affected aircraft, a plain-language cause and the next available
action. Announce phase changes once, never every telemetry tick.

## Visual Standard

Prefer alignment, whitespace and numeric columns over cards inside cards,
ornamental icons, decorative gradients and repeated success badges. Use color
sparingly with a legible label. Preserve measured zero and distinguish missing
values. Present units once per value or column. Review a real populated screen
in daylight and dark themes. Compare idle, busy, partial and offline layouts
at the same viewport and remove movement unrelated to the operator's action.

Modal focus must not open a touch keyboard just to review a selection. Shared
dialogs keep initial text-field focus on fine-pointer desktops; on coarse-pointer
devices they focus the dialog panel until the operator taps the field. Preserve
focus trapping/return and the Cancel-first default for flight confirmations.
Use input capability, not a second viewport breakpoint, for this behavior.

Overview instruments are small SVG/CSS gauges, not additional controls: measured
Wi-Fi arcs, real transport icons and a state-of-charge battery with its percentage
inside. Zero, unknown and stale evidence must be visually distinct. Never derive
charge from voltage or show a secondary Wi-Fi radio as the primary Ethernet link.
Native hover hints, one dismissible keyboard-focus summary and the existing
touch inspector expose details without adding tab stops per instrument. Keep
the hint text stable; ticking ages belong in diagnostics, not hover labels.

Routine link warning promotion/recovery is presentation-only (3 s / 2 s), driven
by the existing fleet clock, not one timer per card. Unknown flight state and
sample ages remain immediate; urgent conditions bypass settling. Do not conflate
configuration refresh failure with loss of the telemetry source. Keep routine
age, reconnect and recovery details inside the compact Alerts or aircraft
details controls, accessible by tap, Enter or Space. Avoid duplicate banners
and layout shifts. Keep urgent warnings and action outcomes visible. Follow the
[W3C hover/focus guidance](https://www.w3.org/WAI/WCAG22/Understanding/content-on-hover-or-focus.html)
and [status message guidance](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html).

- Use `DesignTokens.css` for colors, spacing, shadows, z-index, and typography.
- Do not add hardcoded colors or numeric z-indexes in component CSS.
- Use the shared console corners on operational dialogs and controls. Separate
  settings, evidence, and aircraft rows with spacing and dividers. Keep
  expanded evidence inline with its source row.
- Prefer icon + compact label over long inline text.
- Every icon-only control must have an `aria-label` and hover/touch help.
- Flight-critical and destructive actions must stay explicit and confirmable.

## Aircraft interactions

Use the shared AircraftMenu for aircraft in lists and plots. Offer a visible
menu button as well as right-click and keyboard access. Preserve normal click
for inspection, and retain touch access through the roster when dragging or
orbiting owns the scene. When aircraft overlap, require an explicit choice.
Keep the menu above the inspector and inside the active fullscreen container.

Keep the command recipient set independent of camera, cluster focus, inspection
and draft editing. A contextual command opens the existing review for the chosen
hardware ID. If that target becomes unavailable, retain its identity and
explain the condition. Never substitute a different target.

Use the station's shared heartbeat evidence for settings. Show the aircraft's
role and immediate parent ahead of slot metadata. Distinguish stale evidence
with an icon and accessible text. Expected positions are an optional comparison
with current measurements. Missing references remove that comparison.

## Map And Globe Standard

- 3D and 2D map views must keep equivalent core controls: filter, fit/focus,
  map/provider controls, and selected-drone dismissal.
- Touch behavior must match pointer behavior; no hover-only workflows.
- Selected drone cards should be compact, close on outside click/tap, and avoid
  duplicated close buttons from nested map libraries.
- Global navigation uses `--z-navigation` and must remain above scene popovers,
  selected-drone cards, and map/globe controls. Modal dialogs may still dim the
  page, but non-modal tactical cards must never block the sidebar.
- Leaflet fallback is operational, not degraded. If Mapbox is unavailable, the
  user should still have satellite/OSM layers, fit-to-fleet, and clear status.

## Telemetry Altitude Standard

- Dashboard and tactical cards show one primary altitude chip, source-labeled:
  `MSL`, `GPS MSL`, or `Local`.
- `MSL` comes from valid PX4 global position and can support map/home context.
- `GPS MSL` comes from `GPS_RAW_INT` when a 3D GPS fix exists, but it is not a
  map coordinate by itself.
- `Local` comes from `LOCAL_POSITION_NED` and supports VIO/non-GPS workflows;
  it must not be called AGL unless a ground/terrain/home reference is known.
- Home distance and map placement remain unavailable until a valid global
  coordinate exists.

## Documentation Links

Top-level route docs are declared in:

```text
app/dashboard/drone-dashboard/src/config/routeDocs.js
```

The application shell shows one 44 px guide beside Alerts. A page can supply
its repository and branch through `PageShell docsRoute` and `docsOptions`.
Standalone pages keep their own guide. Give a separate contextual document
its own descriptive label. Production links must resolve to the repository
even while station metadata is loading.

## Change Checklist

### Formation capture

Keep planning/capture workflow choices separate from editing commands. Place
Revert with Undo/Redo, never use a setup selector as a disguised reset. Both
workflows share one draft and retain explicit Use capture / Apply boundaries.

Use a dominant read-only scene with identifiable aircraft silhouettes and one
short primary action. Default to interactive 3D; expose flat views beside it,
not as extra permanent panels. Mouse, touch and keyboard camera controls must
never edit geometry. Distinguish frozen capture from advisory live estimates
using shape/stroke, not color alone. Only the selected aircraft needs offset details.
Keep leader/reference changes in progressive disclosure. Native whole-cluster
capture evidence chooses contextual defaults; explicit operator selections survive
Refresh. Never trade a silent height/role change for fewer clicks.

These principles are informed by [Auterion's operator/advanced-feature separation](https://docs.auterion.com/hardware-integration/flight-controller-customization/amcs-advanced-mode)
and [DJI Pilot's primary view with compact contextual controls](https://dl.djicdn.com/downloads/m200_v2/20200515/M200_Series_V2_User_Manual_en.pdf).
They are design references, not evidence of MDS certification or equivalent safety.

Before closing a frontend slice:

- Run `python3 tools/audit_frontend_ui.py`.
- Run focused tests for changed pages/components.
- Build on the approved heavy-test host.
- Capture mobile and desktop screenshots for changed routes when practical.
- Verify route docs links open the intended guide.
- Update docs/tests when visible workflow or operator behavior changes.
