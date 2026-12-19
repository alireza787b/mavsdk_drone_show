# Connectivity Runtime

This guide covers the MDS connectivity environment variables used by real
companion nodes. SITL nodes normally report connectivity management as not
applicable.

**Observe** keeps the saved networks on the device. MDS sets the service to Observe before installation starts it. You can inspect the effective Wi-Fi configuration path and mode with the connectivity status command. A file supplied with `--smart-wifi-config` is an import source. The service uses its own private file, or the destination selected by `MDS_SMART_WIFI_MANAGER_CONFIG_FILE`.

For an exact rollback, restore the pre-upgrade copies of both manager configurations and both dashboard environment files with their private permissions, then restart the services. Downgrading the packages alone can leave a dashboard listen-address entry written by the newer installer. Keep these backup files with the station credentials.

## Operator Model

MDS treats networking as an optional node-side capability:

- `MDS_CONNECTIVITY_BACKEND=none` means the node uses whatever network the
  operating system already provides.
- `MDS_CONNECTIVITY_BACKEND=smart-wifi-manager` means MDS expects the optional
  Smart Wi-Fi Manager sidecar to manage Wi-Fi profiles and report status.
- Ethernet, cellular, NetBird-only, and manually managed links should use
  `none` unless Smart Wi-Fi Manager is deliberately installed.

Fleet Ops is the dashboard surface for checking node connectivity posture,
profile hash drift, and Smart Wi-Fi dashboard links. GCS Runtime is host-local
and should not be used as the primary place to manage drone Wi-Fi.

## Fleet Defaults

Git-tracked defaults live in `deployment/defaults.env`:

| Variable | Purpose |
|---|---|
| `MDS_DEFAULT_CONNECTIVITY_BACKEND` | Default backend for new nodes |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_SLUG` | Public repo slug used for docs/bootstrap URLs |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS` | Default Smart Wi-Fi Manager source repo |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_REF` | Pinned Smart Wi-Fi Manager release/tag/branch |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_MODE` | Sidecar policy mode, default `fleet-merge` |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_IMPORT_MODE` | Legacy profile import behavior; new Fleet Ops profile control uses `observe`, `local`, `fleet-merge`, or `fleet-strict` |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_INSTALL_DIR` | Sidecar installation directory |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_DASHBOARD_LISTEN` | Sidecar dashboard listen address |
| `MDS_DEFAULT_SMART_WIFI_MANAGER_PROFILE_PATH` | Repo-owned fleet profile path |

Use fleet defaults for repeatable deployments. Use node-local env values only
for hardware-specific overrides.

## Node-Local Overrides

Node-local values live in `/etc/mds/local.env`:

| Variable | Purpose |
|---|---|
| `MDS_CONNECTIVITY_IP` | Optional connectivity-check target IP |
| `MDS_CONNECTIVITY_PORT` | Optional connectivity-check target port |
| `MDS_INTERNET_CHECK_ENABLED` | Enable low-rate node internet reachability reporting |
| `MDS_INTERNET_CHECK_HOST` | Internet reachability target, default `1.1.1.1` |
| `MDS_INTERNET_CHECK_PORT` | Optional TCP port; keep `0` for ICMP ping |
| `MDS_INTERNET_CHECK_INTERVAL_SEC` | Minimum seconds between internet probes |
| `MDS_INTERNET_CHECK_TIMEOUT_SEC` | Per-probe timeout |
| `MDS_CONNECTIVITY_BACKEND` | Node backend: `none` or `smart-wifi-manager` |
| `MDS_SMART_WIFI_MANAGER_MODE` | Node Smart Wi-Fi policy mode: `observe`, `local`, `fleet-merge`, or `fleet-strict` |
| `MDS_SMART_WIFI_MANAGER_IMPORT_MODE` | Legacy node profile import mode; keep merge-like behavior unless explicitly resetting through confirmed Fleet Ops policy |
| `MDS_SMART_WIFI_MANAGER_REPO_URL` | Node sidecar source repo override |
| `MDS_SMART_WIFI_MANAGER_REF` | Node sidecar release/tag/branch override |
| `MDS_SMART_WIFI_MANAGER_INSTALL_DIR` | Node sidecar install directory |
| `MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN` | Node sidecar dashboard listen address |
| `MDS_SMART_WIFI_MANAGER_PROFILE_SOURCE` | `repo:<path>` or `file:<path>` profile source |

Do not store Wi-Fi passwords in public repositories. Smart Wi-Fi Manager
supports inline passwords and password-file references. Recommended policy:

- public repo or public demo: never commit real SSIDs/passwords; use
  placeholders or node-local profile files.
- private fleet repo: a repo-owned Smart Wi-Fi profile may contain inline
  passwords only when the repo access policy is acceptable for the operator.
- highest-security fleet: commit SSIDs and use node-local password files so the
  repo does not contain credentials.

Ad-hoc field credentials can also be applied node-local through the Smart Wi-Fi
dashboard. A fleet rollout uses the baseline installed on the GCS.
The default policy mode is `fleet-merge`, so node-local field profiles remain in
the Smart Wi-Fi config and Fleet Ops reports drift instead of silently pruning
the operator's temporary network. Use `fleet-strict` only after advanced
confirmation when you intentionally want the fleet baseline to be authoritative.

## Rollout Workflow

1. Set fleet defaults in `deployment/defaults.env`.
2. Bootstrap or sync real nodes so they receive `/etc/mds/local.env`.
3. If using Smart Wi-Fi Manager, install the approved baseline at the active
   [Fleet Ops baseline location](../features/fleet-sidecar-profiles.md#fleet-baseline-locations).
4. In Fleet Ops Wi-Fi, dry-run reconcile for selected drones, review drift, then
   confirm apply.
5. Confirm Fleet Ops shows matching desired/applied profile hashes and healthy
   sidecar status.

If Fleet Ops reports `Profile missing`, check the companion’s configured native
profile source. Open **Fleet settings** in the Fleet Ops Wi-Fi table to review the
separate GCS baseline used for reconcile.

On managed companions, **Apply settings** shows progress while each selected
aircraft reviews and saves its own profile. When the active Wi-Fi link changes,
Smart Wi-Fi Manager checks the association and opens a fresh connection to the
companion's configured station endpoint before committing. A saved standby
network can be applied without switching to it. **Wi-Fi restored** means the
manager recovered the previous connection and kept the previous settings.
With **Unconfirmed**, refresh the aircraft profile before starting a new review.
If Fleet Ops asks for a Wi-Fi Manager update, install the version paired with
the MDS release before applying from the dashboard.

For an existing field node, enable Smart Wi-Fi Manager only while a known-good
management path is still available, such as Ethernet or a stable NetBird route.
Start with `MDS_SMART_WIFI_MANAGER_MODE=observe` when you only need the
dashboard and status. Move to `fleet-merge` after the profile is verified so a
bad SSID/password cannot strand the node by removing local recovery networks.

To make the node dashboard reachable from a NetBird-connected operator
machine, use a non-loopback listen address:

```bash
MDS_CONNECTIVITY_BACKEND=smart-wifi-manager
MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN=0.0.0.0:9080
```

If Fleet Ops shows the dashboard icon as local-only, the node is probably still
reporting `127.0.0.1:9080`; use SSH tunneling or change the listen address
through the node-local env workflow.

Remote Smart Wi-Fi dashboard mutation is intentionally authenticated. The pinned
v2.4.0 supports normal browser login plus its bundled CSRF header; machine
clients may use `SMART_WIFI_MANAGER_API_TOKEN`. MDS's node-local proxy uses
loopback. Provision the sidecar browser login once using its own installer;
MDS updates preserve that root-local authentication. Port access is not edit
authorization. If an older/unprovisioned page reports a required token, follow
the [dashboard setup](smart-wifi-manager-dashboard.md), or use Fleet Ops Wi-Fi /
an SSH tunnel. Do not disable the guard or store credentials in fleet profiles.

Fleet Wi-Fi profile changes use the manager/dashboard pair from the same
release. v2.4.0 binds a review to the current saved configuration and runs the
connection trial in the manager. A failed trial restores the previous
NetworkManager connection; Fleet Ops distinguishes a verified apply, a confirmed
rollback and an unconfirmed outcome. Read back an unconfirmed result before
reviewing another change. [Native release](https://github.com/alireza787b/smart-wifi-manager/releases/tag/v2.4.0).

Adapter selection defaults to Auto. An optional per-board preferred adapter
uses permanent hardware identity and can fall back to another eligible radio
with a known network. Fleet networks never replace that local choice. Normal
SSID editing and guarded single-radio apply remain available. See
[adapter selection](smart-wifi-manager-dashboard.md#choose-a-wi-fi-adapter).

## Transport And Internet Reporting

Heartbeat network metadata distinguishes:

- Wi-Fi (`wlan*`/NetworkManager Wi-Fi)
- Ethernet (`eth*`, `en*`)
- USB modem / HiLink 4G (`usb*`, or USB-backed `enx*` Ethernet devices)
- cellular/GSM (`wwan*`, `ppp*`, NetworkManager GSM)
- VPN/NetBird (`wt*`, `tun*`)

Each connected Wi-Fi radio reports its own SSID and signal. The dashboard uses
the observed default route to label the primary link. With multiple radios and
no established primary, signal attribution remains unknown rather than borrowing
another radio's reading. The Wi-Fi manager's selected adapter is a separate
observation; a default route does not establish a particular GCS socket's path. Huawei E3372
HiLink-style dongles normally appear to Linux as USB Ethernet (`usb0` or
`enx...`) and should be reported as `4G USB`, not as the wired airframe Ethernet
port. The dashboard drone card renders this primary link as an icon-only header
indicator with hover/tap details so transport state does not add noisy text to
every card.

Use NetworkManager route metrics for transport priority instead of custom
routing scripts:

- Ethernet on the bench: lower metric, for example `100`
- Wi-Fi field router: medium metric, for example `200`
- USB 4G fallback: higher metric, for example `900`

Smart Wi-Fi Manager decides which Wi-Fi SSID to join. NetworkManager route
metrics decide which active transport carries traffic when Ethernet, Wi-Fi, and
4G are all present.

Nodes also report a cached internet probe. Keep the default low-rate ICMP check
or set `MDS_INTERNET_CHECK_PORT` to use a TCP check against an operator-owned
endpoint. The internet probe is diagnostic only; GCS reachability and MAVLink
health remain the flight-control signals. Bootstrap and image preparation
install `iputils-ping`. A missing probe utility or an ICMP execution error is
reported as unknown, not a lost link.

## Failure Handling

- `none` plus no Smart Wi-Fi service is healthy.
- `smart-wifi-manager` plus missing service is a node setup issue.
- hash mismatch means the node has not applied the current desired profile.
- dashboard links are optional diagnostics; the compliance summary in Fleet Ops
  is the primary operator signal.

## Link evidence and display continuity

Companion heartbeats, FC telemetry freshness, Internet reachability and command
acceptance are different observations. A Wi-Fi strength gauge is not an
end-to-end latency measurement. Fleet telemetry REST/WS responses join accepted
heartbeat metadata at read time, independently of FC telemetry-poll backoff;
they do not refresh the FC sample or grant command readiness.

Overview keeps raw ages and unknown flight state immediate, while routine link
attention settles for 3 seconds and clears after 2 seconds of stable recovery.
Missing initial data and already-offline/urgent conditions are not hidden. A
configuration refresh error is reported separately from a telemetry outage.
The existing 10-second stale/60-second Available display windows are unchanged.

### Shared observations and transport recovery

The [communications modernization plan](../plans/2026-11-15-communications-modernization.md)
defines shared snapshot/subscription ownership, HTTP compatibility, bounded
delivery, identity/clock contracts, migration slices and validation gates.
Current-source behavior is described below; release/image and hardware acceptance
must cite the matching validation record. Source age is not pure network latency.
See the [source and SITL validation record](../plans/2026-11-15-communications-validation.md)
for measured capacity, fault coverage and the separate image/hardware boundaries.

The GCS owns one per-aircraft supervisory acquisition task: node-state WebSocket
after a valid identity-matching sample, with independent sequential pooled HTTP
fallback while connecting, unsupported, silent or disconnected. Handshake probes
have separate capacity from HTTP acquisition. An old endpoint/HTTP response cannot
overwrite a newer stream generation. Native measurement clocks are unchanged.

Overview, Globe and canonical fleet readers share an authenticated browser
observation owner. Shell monitoring continues across navigation. One resource
owner manages valid-data idle detection, bounded reconnect and HTTP fallback;
opening a socket is not application freshness. Configuration, software and
runtime reads are shared rather than polled separately by shell and page.
Late callbacks from a previous user/runtime/connection are fenced. A new receipt
of a cached sample never changes its native measurement timestamp.

GCS telemetry, heartbeat and Git WebSockets publish bounded latest-state
generations shared by subscribers. Optional `protocol_version=1` adds producer
epoch/sequence and complete-snapshot semantics, also available on HTTP snapshots.
Sequence gaps are permitted for coalesced state; reconnect obtains a complete
snapshot. There is no replay queue of flight commands in this transport.
Legacy HTTP and WS payload contracts remain available over the same services.

Commands, bulk transfers and direct flight-control traffic retain distinct
ownership and capacity. Native preparation/capture, exact recipients and the
optional MCP boundary are unchanged. Logs retain their selected-source event
stream and coverage contract; parameters retain explicit reviewed transactions.

The local MAVLink receiver binds state to a classified flight-controller
heartbeat source, independently of MDS hardware/position IDs. Estimator/health
messages require that FC component; raw GPS/battery peripherals may use another
component in the bound system. A second FC cannot silently replace the owner.
An explicit configured `mav_sys_id`, when supplied, constrains discovery; no
firmware parameter is changed. This prevents accidental source mixing, not
spoofing of the same source header. Fix routing/configuration and restart the
receiver after an identity collision; a network timeout never reassigns ownership.

Further payload deltas, compression, brokers and new transports remain conditional
on measured benefit. No fixed percentage bandwidth saving or cellular flight
performance is promised.

Smart Swarm's aircraft-to-aircraft leader-state WS stream and HTTP fallback are
already separate from dashboard monitoring. Evaluate their existing source-age,
sequence, boot-clock and fallback evidence separately; compare direct local and
VPN/relay paths before changing stream rates or reconnect budgets. Do not route
flight-critical following through a browser or optional MCP/assistant layer.

Related guides:

- [Fleet Ops](fleet-ops.md)
- [Smart Wi-Fi Manager Dashboard](smart-wifi-manager-dashboard.md)
- [Fleet Sync And Secrets](fleet-sync-and-secrets.md)
- [Runtime Config Sources](runtime-config-sources.md)
