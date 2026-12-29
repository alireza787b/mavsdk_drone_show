# Fleet Ops

Open **Fleet Ops** to see which aircraft are connected, which report the same software as the ground station, and whether their assigned data and settings are confirmed. Software uses **Up to date**, **Update available** and **Unknown**. Data & settings uses **Synced**, **Pending**, **Review**, **Last seen** and **Unknown**; an offline row is muted and never treated as current. Select an aircraft row to inspect its hardware ID, revision, assignment evidence and update branch.

Find an aircraft by callsign, slot or hardware ID. On a narrow screen, tap the row to expand software and data details. Open **⋯**, right-click or press and hold an aircraft for its actions. On a keyboard use **Shift+F10**, or focus **⋯** and press **Enter**. Press **Escape** to close the menu.

- **Review software sync** previews just that hardware ID. Check the recipient and destination before **Apply sync**. Cancelling leaves the batch checkboxes unchanged.
- **Review data resync** opens the current assignment for inspection. **Manage addresses** opens the connection review. Both depend on station access and receiver support.
- **Smart Swarm flight controls** opens that aircraft in Smart Swarm. Opening the link sends no command and leaves the saved recipient list unchanged.

The compact Data & settings icon also appears on Overview aircraft cards and in aircraft details. Open it for the same evidence and choose **Resync data** when the receiver is enrolled. Resync rechecks the current station assignment and uses the existing authenticated receiver pull; it does not restart an aircraft, clear local overrides or submit a flight command. A changed project remains **Pending** until the receiver reports active readback.

1. Choose **Sync online** to preview online aircraft with a known revision. To review a subset, choose **Select aircraft**, tick the intended aircraft and choose **Sync selected**. Searching or filtering the roster preserves your selection.
2. Check the aircraft identities, eligibility and destination revision in **Review sync**. Use **SITL Control** to replace image-managed simulators. **Cancel** closes the preview. **Apply sync** starts the update for the reviewed recipients.
3. Leave the page if you need another dashboard. Returning to Fleet Ops in the same tab restores the operation. **Verified** means the GCS read the requested branch and exact target commit from that hardware ID, with a clean worktree and zero tracking drift. A partial result lists each unconfirmed aircraft.
4. If the connection drops, use **Refresh sync status** to read the existing receipt. A preview expires after five minutes. After a GCS interruption, review aircraft software before starting a fresh update.

![Fleet Ops showing the online count and reported software state of four example aircraft](../assets/fleet-ops/overview.png)

![Sync preview listing the two selected hardware IDs and the destination revision](../assets/fleet-ops/sync-preview.png)

[View the help control on a phone](../assets/fleet-ops/mobile-help.png).

A clean matching revision on another branch counts as synced when tracking is even. The branch name appears in aircraft details. To align it deliberately, go to **Maintenance → Repository access → Align branch** and review that aircraft.

The dashboard software notice opens a read-only review. A revision difference, local edits, tracking drift, an unavailable revision, or an explicit managed service/profile discrepancy can raise the notice. Each affected aircraft contributes once. The notice clears with the next shared status update.

**Maintenance** contains Wi-Fi profiles, MAVLink routing, per-aircraft repository access and service reports. The original Wi-Fi and MAVLink bookmarks still work. The GCS Runtime link opens host administration. Installations that use a separate Fleet Ops mutation token can set it under **Repository access → Maintenance token** for the current tab.

## Data Sources

Fleet Ops uses existing GCS APIs:

- `GET /api/v1/git/status`
- `GET /api/v1/fleet/heartbeats`
- `GET /api/v1/fleet/git-sync`
- `POST /api/v1/fleet/git-sync/dry-run`
- `POST /api/v1/fleet/git-sync/apply`
- `GET /api/v1/fleet/git-sync/operations/{operation_id}`
- `GET /api/v1/fleet/sidecars`
- `GET /api/v1/fleet/sidecars/{sidecar}`
- `GET /api/v1/fleet/sidecars/{sidecar}/baseline`
- `POST /api/v1/fleet/sidecars/{sidecar}/reconcile/dry-run`
- `POST /api/v1/fleet/sidecars/{sidecar}/reconcile/apply`
- `POST /api/v1/fleet/sidecars/{sidecar}/policy/dry-run`
- `POST /api/v1/fleet/sidecars/{sidecar}/policy/apply`

The git-status payload already includes per-node:

- repo branch and commit
- sync posture against the GCS
- repo access mode
- software read access. Public HTTPS and image-managed SITL need no Git credential. Selected SSH and token-file modes report a missing credential.
- managed `mavlink-anywhere` status
- connectivity backend status
- sidecar desired/applied config hashes when reported by the node
- latest git-sync runtime summary

## Status Meaning

### Presence

Fleet Ops uses the canonical GCS presence contract from
`GET /api/v1/fleet/heartbeats`. Do not infer liveness from old git status
records; those are diagnostic records and can outlive a disconnected node.

Presence states:

- `never_seen`: configured/reporting identity exists, but this GCS runtime has no accepted heartbeat or telemetry evidence.
- `live`: heartbeat or telemetry is fresh enough for operator action.
- `recently_lost`: link dropped inside the short grace window; monitor for recovery.
- `stale`: link is older than the recent-loss window but not yet long-offline.
- `offline`: link has exceeded the stale threshold.
- `blocked`: link is live, but readiness/preflight blocks operation.

The thresholds are registry-backed GCS env keys:

- `MDS_PRESENCE_RECENT_LOSS_SEC`
- `MDS_PRESENCE_STALE_SEC`
- `MDS_PRESENCE_LONG_OFFLINE_SEC`

### Software: Up to date

The node reports the same revision as the GCS, a clean worktree and zero commits ahead or behind. Aircraft presence and flight readiness have their own indicators.

### Data & settings: Synced

The current station-owned receiver assignment matches the aircraft's selected
and running content, enrollment identity, process boot and verified consumers.
An active Smart Swarm controller must also report the applied formation. A
saved-only project draft does not replace the active station formation. Local
settings exceptions appear as **Review** with key names only. Wi-Fi profiles,
PX4 parameters and station sign-in have separate owners, linked from details.

**Pending** distinguishes checking, receiving and activation using available
readback. No percentage is estimated. **Resync data** rechecks the exact enrolled
receiver; an offline aircraft waits for its ordinary next authenticated pull.
Older software without the required readback cannot produce a green result.

After a confirmed apply, Fleet Ops waits for the exact target branch and
commit, a clean worktree, and zero ahead/behind drift. The bounded verification
window defaults to 150 seconds through
`MDS_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC`. That budget covers the node's startup
jitter, fetch/reset, post-sync validation, runtime reconcile, deferred restart,
and final status polling. Nodes are checked concurrently, so the deadline is
not multiplied by fleet size. Override it only for a measured deployment path;
accepted values are 30 through 900 seconds, and invalid or out-of-range values
fall back to 150 seconds. Changing it requires a GCS restart.

Fleet Ops also surfaces the latest node-local git-sync runtime summary. If
`service_reload_status=warning` and a deferred action ends in
`manual_unit_update_required`, the repository sync succeeded but the node could
not install an updated systemd unit file with its current controlled sudoers.
Rerun the node installer or refresh sudoers before expecting service unit
changes to apply automatically.

A successful `service_reload_status=updated` is a completed unit update, not
an attention condition.

For SITL containers, `service_reload_status=skipped` is expected. SITL does not
own real-node systemd units inside the git-sync path, so Fleet Ops treats that
state as healthy/not applicable rather than drift.

The **Review software** filter shows confirmed repository differences. The
**Attention** filter includes unconfirmed revisions, node-local git-sync
runtime warnings, and managed sidecar configuration issues.

### Auth

Shows method and health only. Fleet Ops does not expose raw token values,
private key paths, or local secret paths in normal operator UI.

### MAVLink

For real nodes, this reports managed `mavlink-anywhere` posture when the node
provides it. For SITL, managed `mavlink-anywhere` is not expected because SITL
containers use embedded `mavlink-routerd`.

For fleet-managed MAVLink configurations, `config_hash_match=false` indicates
sidecar drift even when the router service is active. It means the last
recorded reconcile differs from the current desired configuration.
For locally owned configurations, Fleet Ops shows **Locally managed** and
reports router and dashboard service problems separately from the hash comparison.
The node also reports normalized sidecar contract fields when available:
`tool`, `mode`, `service_state`, `installed_ref`, `desired_hash`,
`applied_hash`, `local_hash`, `drift_state`, `profile_summary`, and
`last_apply_result`. Detail dialogs show sanitized MAVLink input sources and
fleet endpoints when the node has synced a release that reports them. These are
safe status fields; they do not contain Wi-Fi passwords, tokens, private keys,
secret-file paths, or raw profile bodies.

In **Technical details**, **Requested version** shows the release the station asked for.
**Dashboard version** shows the last version reported by the running Wi-Fi or MAVLink
dashboard. **Unconfirmed** means MDS has no such report. An interrupted update can
leave the previous dashboard serving. Retry the update and check the reported version.

### Wi-Fi

**Active** means Smart Wi-Fi is running without a selected aircraft bootstrap
profile. Shared networks remain under **Maintenance → Wi-Fi**; an absent optional
bootstrap file does not mean that the station baseline is missing. **Profile
missing** identifies a selected source that really is absent. **Not checked**
means the source could not be verified. Service failures and a reported hash
mismatch remain separate maintenance findings. **Locally managed** under MAVLink
identifies aircraft-owned routing, rather than a failed service.

The MAVLink **Connections** count uses the readable router file or the native
manager's read-only summary. A protected or unavailable source stays **Unknown**
until verified; zero means a confirmed empty configuration. **Dashboard** opens
the standalone manager where a direct link is available. **Local only** describes
its listener, not a missing router; use the central profile details and controls.

### Aircraft connections

On the modernization candidate, an administrator can approve one alternate IP
for an accepted aircraft. Open **Fleet Ops**, inspect the aircraft, and choose
**Manage addresses** under **Connection**. The accepted row in **Fleet →
Enrollment** opens the same review. Enrollment's control address remains the
preferred address. The fleet-wide **LAN/VPN peer path** setting is
the only LAN/VPN path behavior switch; save it once in the project preferences
for automatic delivery to enrolled companions. The aircraft dialog records and verifies an
address for that aircraft. It does not add a second on/off switch.

1. Choose **Add backup** or **Change backup**. Use **Find backup** to check
   reported LAN and VPN addresses, or enter an assigned IPv4 address and choose
   **Verify address**. Direct verification means the station reached a service
   that identifies as this enrolled aircraft.
2. Select the verified address and choose **Save addresses**. The station
   rechecks the proof at save, then approves that address for the fleet-wide
   path policy. To exclude one aircraft, choose **Remove backup** and save.
   Older records that were saved with approval off are shown as **Needs
   verification** and must be checked once before they can be used.
3. For a station-verified pair, check **Telemetry path** in the aircraft details. **Using preferred** or
   **Using backup** comes from current station telemetry. **Last observed** is
   an earlier receipt. **Unknown** means the station lacks a confirmed path.

![Aircraft H81 connection showing the preferred address, enabled backup and current telemetry path](../images/mds6-modernization/aircraft-backup-enabled.png)

*This simulator has an enabled backup. Telemetry is still arriving on the preferred address.*

A cloud station can approve a reported private address as an **Aircraft-only
backup** when it can verify the preferred address and the same enrolled board
sent a recent report using its dedicated authenticated machine credential.
Aircraft can try that address after accepting the new configuration. Station
telemetry and Settings continue using the preferred address unless the station
can reach and directly verify the backup. A manual address needs direct proof.

An address selects an existing route to the companion API. Set up NetBird or
the LAN separately, and change Wi-Fi adapter preference in its native manager.
The saved LAN address belongs to the field router and its DHCP reservation; it
is not valid just because the same aircraft is powered in a lab. A project
export can carry the address as a hint, but the receiving station must verify
and approve it again for its enrollment and runtime mode. A protected backup
can preserve approval for the same installation. Native leader reads use the
policy selected by the companion. Check **Configuration** for desired,
selected and running readbacks after changes. [Native configuration ownership](../reference/companion-instance-data.md#approved-peer-addresses)

Configure and verify field addresses while the station and aircraft are
connected, then confirm **Configuration → Running** before starting the mission.
An address save does not replace the connection policy pinned by an already
running mission. A router DHCP reservation keeps the reviewed address stable.
If the address changes or identifies another aircraft, review it again; MDS
does not guess a replacement or rewrite the preferred address.

With an approved aircraft-only backup, a running Smart Swarm follower can read
its leader directly over the shared LAN even while the remote station is
unreachable. It retains the current formation; new station commands and edits
still need a connection to that station. A GCS on the same LAN can also use a
directly verified backup for its supported MDS operations. These are independent
path choices: the station and follower need not use the same address.

The pair is failover, not simultaneous traffic duplication or automatic
lowest-latency selection. A healthy preferred path stays in use. A failed or
wrong backup leaves the preferred path available; neither address is evidence
of fresh motion by itself. Recurring motion/telemetry reads keep their original
request timeout; a silent endpoint may use that budget before the next bounded
poll tries the other address. A healthy backup stays in use while spaced,
advancing preferred observations qualify recovery. A shared-radio failure can
affect both addresses. In Smart Swarm's open aircraft inspector, **Leader path**
identifies the selected preferred/backup path separately from the station's
**Telemetry path**.
The same observation is retained with the flight's companion link record.

Supported MDS operations verify the peer before using its approved alternate
address. Commands and settings writes keep their existing receipts and are
submitted once. If a reply is unconfirmed, check that operation's receipt or
readback. An interrupted ULog transfer keeps its existing transfer recovery and
integrity checks. MAVLink to PX4 or QGC is configured separately. [MAVLink
routing setup](mavlink-routing-setup.md)

### Connect a PixEagle camera

You can install MDS or PixEagle first. On the shared Linux companion, use
PixEagle’s **camera-only** role and finish MDS enrollment. MDS keeps the
aircraft connection. Local tracking and compatible AI models remain available
to PixEagle operators. If PixEagle was already running, restart it after
enrollment. See [setup in either order and standalone restore](https://github.com/alireza787b/PixEagle/blob/main/docs/setup/setup-profiles.md#use-pixeagle-as-a-camera-on-an-mds-companion).

Use a trusted HTTPS hostname for each dashboard. Both must be reachable
from the browser over the LAN or VPN. Serve the station dashboard and API
from the same origin. On PixEagle, use the production remote browser-session
profile. The companion needs its own enrolled MDS machine credential.
Use dashboard sign-in with secure cookies and CSRF protection. Sign in again
if you upgraded with an older browser session. See the [station authentication
settings](gcs-auth-reference.md).

For **MDS Viewer** sign-in, install the optional packages in the station's
existing Python environment during maintenance, before pairing. From the MDS
checkout, run `python -m pip install -r requirements-pixeagle.txt` and restart
the station service. No companion installation is needed for these packages.
Without them, preview still uses your MDS session and the full dashboard
uses PixEagle's own login. If already paired without Viewer, disconnect and
confirm removal before pairing again to grant Viewer access.

1. Sign in as an MDS administrator. In **Overview**, select **Set up** on
   the aircraft. You can also open **Fleet Ops**, inspect the row marked
   **Camera** and choose **Camera** in the details or the **⋯** menu.
2. Check the aircraft ID and mode. Leave **Advanced → Port** on **Auto**
   unless you configured a different PixEagle HTTPS port. Choose **Connect**.
3. Choose **Open PixEagle**. Sign in as a PixEagle administrator if asked.
   Compare **MDS station** and **PixEagle camera** in both tabs, including
   the ports. The station should match the MDS tab’s address bar. Check the
   aircraft ID and six-character code. You do not need to enter the code.
   **Copy code** is optional.
4. Choose **Allow camera** only when the details match. If station sign-in is
   offered, this also grants signed-in MDS users PixEagle Viewer access,
   including downloads of available recordings and model files.
5. Return to MDS and wait for **Camera connected**. Follow **Overview** and
   select the camera icon to [watch](dashboard-operator.md#watch-a-camera).
   To test the Viewer link in the same browser, first sign out of the
   PixEagle administrator account.

![MDS Fleet Ops shows the comparison code for simulated aircraft H1](../assets/fleet-ops/pixeagle-camera-approval.png)

[Aircraft menu](../assets/fleet-ops/pixeagle-camera-menu.png) · [Phone layout](../assets/fleet-ops/pixeagle-camera-mobile.png) · [Connected and ready to watch](../assets/fleet-ops/pixeagle-camera-connected.png)

![Silent PixEagle and MDS camera walkthrough](../assets/fleet-ops/pix-mds-camera-walkthrough.gif)

The walkthrough uses a looping MP4 source. The current player labels this
**Playback**. The earlier recording shows pairing, local PixEagle
tracking, MDS WebRTC preview, the read-only MDS Viewer, JPEG fallback, reconnect
and access removal.

The project ZIP carries the camera request and any HTTPS port override.
The station creates and renews its read-only preview credential after approval.
Passwords, credentials and browser sessions stay out of the export.
Before moving a project, export the project, then **Disconnect** on the
original station while the original companion is available. Wait for
**Camera off**. PixEagle accepts one active station approval at a time.
Import the project and approve the new station. Restoring project data
does not restore the camera grant.

Keep a project ZIP from **before** the upgrade. MDS 6.7 cannot import
the new camera resource, even after disconnection. For rollback, use the
pre-upgrade ZIP and protected station backup.

Follow the same disconnection procedure before replacing a board, reinstalling
PixEagle or rolling back MDS. If the original installation has already gone,
station access can be removed locally but remote removal may remain unconfirmed.
If the original camera is permanently gone, select **Original camera
replaced?** and review **Retire pairing**. This archives the unresolved
removal locally and frees the aircraft for a fresh approval. It cannot
remove access on the old installation. If that device returns, remove
the old station in PixEagle before putting it back into service.

For a dry run, configure PixEagle’s `VIDEO_FILE` source with a local MP4 and the
`LOOP` policy. Follow the same pairing steps and check for moving video in
[Overview](dashboard-operator.md#watch-a-camera). [PixEagle video-file setup](https://github.com/alireza787b/PixEagle/blob/main/docs/video/02-input-sources/video-file.md)

| What you see | Next step |
| --- | --- |
| **Waiting for approval** | Follow **Open PixEagle** in the dialog. A closed tab can be reopened while the request is valid. |
| **Request expired** or **declined** | Select **Connect** to request another code. |
| **Port mismatch** | Clear the port to return to **Auto**, or enter the configured HTTPS port. |
| **Checking camera status again** | MDS retries the status read. It never repeats your change. |
| **Camera offline** or **Camera status unavailable** | Check the companion and station connection, then choose **Check again**. |
| **Access expired** or a new approval is needed | Select **Reconnect**. If a code appears, compare and approve it again. |
| **Pairing saved** | The station remembers this camera. Check the preview in **Overview**. If access changed on the camera, select **Reconnect**. |
| **Another station is connected** | Disconnect on the previous station. If it is lost, select **Review access in PixEagle**. A PixEagle administrator can confirm **Remove station** on the original camera. Return to MDS and select **Connect** for a fresh approval. |
| **Station access removed** | Bring the original companion online. Reopen **Camera** to check for confirmation. |

To renew working access, choose **Reconnect** once. Wait for
[**Camera access renewed**](../assets/fleet-ops/pixeagle-camera-renewed.png)
before returning to **Overview**. If PixEagle requests approval again,
compare the new details and wait for **Camera connected**.

To end sharing, open **Fleet Ops → ⋯ → Camera** and choose **Disconnect**.
[Review the confirmation](../assets/fleet-ops/pixeagle-camera-disconnect.png).
**Back** keeps the connection. Confirming removes station access and clears
the project’s camera setting for that aircraft, including any port override.
Local PixEagle video and tracking can keep running.

MDS blocks access immediately and waits for acknowledgment if the companion
is offline. Once the dialog says **Camera off**, an advertised camera can
still show **Set up**.

Before replacing a companion and reusing its hardware ID, disconnect its camera
while the original device is reachable. Wait for the confirmation before
enrolling the replacement. A pending removal stays linked to the original
companion until that device acknowledges it.

### Connectivity

If the fleet policy sets connectivity backend to `none`, Smart Wi-Fi Manager is
not expected and missing service state is not a failure. If a Smart Wi-Fi
backend is configured, service and profile status are shown as node compliance
signals.

`Profile missing` means the companion reports that its configured native
profile source is missing. In the Fleet Ops Wi-Fi table, separately open
**Fleet settings** to check whether the GCS has a fleet baseline for reconcile.
[Fleet baseline locations](../features/fleet-sidecar-profiles.md#fleet-baseline-locations)

When Smart Wi-Fi Manager is configured, Fleet Ops shows the resolved profile
hash plus desired/applied config hashes. Hashes are shortened in the UI for
operator readability; raw profile content and secrets are not displayed.

Open **Fleet Ops → Wi-Fi networks** to see aircraft presence, fleet settings status and the reported network count. Choose **Fleet settings** to inspect the shared networks. Select the status or details icon beside an aircraft to compare its report. **Technical details** contains identifiers, source, hashes and the last apply result. The manager icon opens the individual dashboard when available.

Select an aircraft to **Copy from aircraft** and generate a review draft. Select one or more aircraft to **Review settings** or **Review mode**. Check the recipients and results before applying. **Advanced** holds the operator token and the offline selection option.

![Wi-Fi networks in Fleet Ops with saved settings and the aircraft roster](../assets/fleet-ops/wifi-networks.png)

The Wi-Fi detail view shows Pos ID and HW ID as separate fields, the same Wi-Fi
Manager dashboard icon near the node facts, the fleet baseline profiles, and node
Wi-Fi differences. Exact baseline matches are hidden from the node-difference
section to avoid duplicate rows, but same profile IDs with changed sanitized
fields remain visible so `local_extra` never appears unexplained. Operators may
see SSIDs, profile IDs, priority, disabled/autoconnect posture, and password
state values such as `stored`, `missing`, `external file`, or `redacted`.
Operators must not see raw passwords or local secret-file paths.

Open the node details to compare **Station policy** with **Last companion report**.
**Inherited** means the station has no saved choice. **Unknown** means the
companion did not report a policy. Check **Presence** for the last contact time.

`local_extra` drift in Wi-Fi `fleet-merge` means the node has local profiles in
addition to the fleet baseline. Fleet Ops keeps those profiles because they may
be field/emergency connectivity. To make a connected drone the new baseline,
open its redacted node summary, promote a sanitized reference draft, review the
draft with the operator, and have a station administrator install the approved
baseline. Use **Review settings**, check the selected aircraft, then choose **Apply settings**. Keep raw
passwords out of docs, tickets, public repos, and screenshots.
[Fleet baseline locations](../features/fleet-sidecar-profiles.md#fleet-baseline-locations)

Fleet Ops MAVLink profile controls live at `/fleet-ops/mavlink` and use the
same operator model. The fleet baseline owns shared endpoint policy; hardware
source settings such as UART device, baud, UDP input source, and PX4 port stay
node-local unless an operator deliberately changes them through node-local
MAVLink Anywhere tooling.

The MAVLink detail view shows Pos ID and HW ID as separate fields, sanitized
node-local input sources, node MAVLink endpoint differences, and the fleet
MAVLink endpoint baseline, with a compact MAVLink Anywhere dashboard icon near
the node facts. Exact baseline matches are hidden from the node-difference
section; changed same-name endpoints remain visible. The dashboard icon links to
the board-local MAVLink Anywhere dashboard on that node's sidecar port. This is
for quick operator inspection; SITL routing remains separate and real-node
hardware sources are not overwritten by `fleet-merge`.

**Copy from aircraft** generates a sanitized reference for review. A station
administrator installs the approved baseline separately.

## Dashboard Links

Fleet Ops only opens a node sidecar dashboard when the node reports a direct
URL or a non-loopback listen address such as `0.0.0.0:9070` or
`0.0.0.0:9080`. A listen address such as `127.0.0.1:9070` is treated as
local-only and appears as a disabled icon with a tooltip. This avoids giving
operators broken NetBird links while still showing that the sidecar exists.

For a one-off diagnostic session, use SSH port forwarding or temporarily set a
node-local dashboard listen value, then run node sync/reconcile:

```bash
MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=0.0.0.0:9070
MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN=0.0.0.0:9080
```

Do not expose sidecar dashboards on untrusted networks. Prefer NetBird, a local
field LAN, or a future GCS proxy surface.

## Related Guides

- [Fleet Sync And Secrets](fleet-sync-and-secrets.md)
- [Runtime Config Sources](runtime-config-sources.md)
- [Smart Wi-Fi Manager Dashboard](smart-wifi-manager-dashboard.md)
- [MAVLink Routing Setup](mavlink-routing-setup.md)
- [SITL Control](sitl-control.md)
