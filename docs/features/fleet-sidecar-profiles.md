# Fleet Sidecar Profile Contract

MDS treats Smart Wi-Fi Manager and MAVLink Anywhere as drone-side sidecars.
Fleet Ops may inspect, compare, dry-run, and explicitly reconcile their
profiles. GCS Runtime remains host-only and must not duplicate these controls.

This document is the MDS source of truth for sidecar profile modes, drift
states, sanitized hashes, redaction, and Fleet Ops API ownership.

## Policy Modes

Only these mode names are valid:

| Mode | Meaning | Mutation policy |
| --- | --- | --- |
| `observe` | Report only. Do not mutate the sidecar profile. | Apply is rejected. |
| `local` | The node-local sidecar dashboard/CLI is authoritative. | Fleet Ops may inspect and promote a sanitized draft only. |
| `fleet-merge` | Fleet baseline is applied while preserving local additions. | Dry-run plus explicit confirmation required. |
| `fleet-strict` | Fleet baseline is authoritative. Local drift may be pruned only after advanced confirmation. | Advanced/lab mode only; never a field default. |

Defaults:

- Smart Wi-Fi Manager: `fleet-merge`.
- MAVLink Anywhere: `local` unless a fleet endpoint baseline is explicitly configured.
- `fleet-strict` is never a default for field connectivity.

## Drift States

Only these drift states are valid:

| Drift state | Meaning |
| --- | --- |
| `in_sync` | Sanitized desired and local/applied hashes match. |
| `local_extra` | Local additions exist beyond the fleet baseline and are preserved. |
| `missing_fleet_baseline` | Fleet policy is expected but no fleet baseline is configured. |
| `outdated` | A fleet baseline exists and the local/applied profile differs or is missing. |
| `unmanaged` | The sidecar is absent, intentionally local-only, or not under Fleet Ops policy. |
| `unreachable` | Fleet Ops cannot reach the node-local reporting surface. |

When only hashes are available, MDS reports a mismatch as `outdated` rather
than guessing whether the difference is a safe local addition.

## Hash And Secret Semantics

Profile hashes compare canonical sanitized payloads, never raw secrets.

- APIs never return Wi-Fi passwords, tokens, private keys, or raw secret material.
- Secret fields are redacted recursively.
- `*_file` secret fields are returned only as the `external file` state marker,
  not as local paths.
- UI may show only `stored`, `missing`, `external file`, or `redacted`.
- Public repositories may contain only sanitized demo profile examples.
- Private fleet repos may contain field Wi-Fi baselines only when approved for
  that deployment.

Hash semantics label: `sha256:canonical-sanitized-payload:12`.

Fleet Ops list views identify drones as `P{pos}|H{hw}`. Detail dialogs split
that compact label back into separate Pos ID and HW ID fields.

Fleet Ops detail dialogs may show sanitized operational metadata:

- Wi-Fi profile names/SSIDs, profile IDs, priority, disabled/autoconnect state,
  and password state.
- MAVLink endpoint/source names, endpoint type, mode, role, enabled state,
  address/port, serial device, and baud rate.

They must not show raw Wi-Fi passwords, tokens, private keys, secret-file paths,
or raw profile bodies. Use exact language when reviewing UI: **profile source**
means where the sidecar profile came from; **MAVLink input source** means the
node-local serial/UDP/PX4 input overlay.

To avoid repeated rows in node detail dialogs, Fleet Ops shows fleet baseline
profiles separately from node differences. A profile or endpoint that exactly
matches the baseline should not be listed twice in the same detail dialog. A
same-ID profile or same-name endpoint with changed sanitized fields must remain
visible in node differences so drift is explainable.

## Fleet Baseline Locations

On a managed GCS, `MDS_FLEET_SIDECAR_DIR` holds two records for each sidecar.
Use `smart-wifi-manager` and `mavlink-anywhere` in place of `<sidecar>`.

| Record | Contents |
| --- | --- |
| `<sidecar>.json` | Fleet baseline or JSON `null` if no baseline is configured. |
| `<sidecar>.policy.json` | Saved station policy. An empty `node_modes` object records that there are no explicit choices. |

The GCS reads all four records exclusively from the bound directory. Fleet Ops
reports a storage error when a record is missing or invalid. When installing an
approved baseline, keep it owned by the GCS service account with file permissions
`0600`. Include the directory in the private station backup.
[Setup and migration](../guides/runtime-config-sources.md#fleet-ops-sidecar-storage)

When `MDS_FLEET_SIDECAR_DIR` is unset, the GCS continues to read the checkout.

| Sidecar | Preferred checkout baseline |
| --- | --- |
| Smart Wi-Fi Manager | `config/fleet-profiles/smart-wifi-manager/config.json` |
| MAVLink Anywhere | `config/fleet-profiles/mavlink-anywhere/profile.json` |

The checkout workflow tries `config/fleet-profiles/`, `fleet_profiles/`, then
the packaged paths `deployment/connectivity/smart-wifi-manager/profile.json`
and `deployment/mavlink-anywhere/profile.json`. Saved station policies live
under `data/fleet-sidecar-policy/`. Companion bootstrap and sync continue to
use their configured native profile sources.

## Fleet Ops API

Canonical routes live under `/api/v1/fleet`.

| Route | Method | Purpose |
| --- | --- | --- |
| `/api/v1/fleet/sidecars` | `GET` | Combined sidecar contract metadata and table data. |
| `/api/v1/fleet/sidecars/{sidecar}` | `GET` | One sidecar table, where `{sidecar}` is `smart-wifi-manager` or `mavlink-anywhere`. |
| `/api/v1/fleet/sidecars/{sidecar}/baseline` | `GET` | Redacted fleet baseline summary and desired hash. |
| `/api/v1/fleet/sidecars/{sidecar}/baseline/export` | `GET` | Portable profile with private credentials and board-local inputs omitted. |
| `/api/v1/fleet/sidecars/{sidecar}/baseline/review` | `POST` | Compare a profile file or an online aircraft's shared profile with the station baseline. |
| `/api/v1/fleet/sidecars/{sidecar}/baseline/save` | `POST` | Save the exact reviewed profile in managed station storage. |
| `/api/v1/fleet/sidecars/{sidecar}/nodes/{hw_id}` | `GET` | Redacted node-local profile summary and drift details. |
| `/api/v1/fleet/sidecars/{sidecar}/promote-draft` | `POST` | Generate a sanitized reference draft from one selected node for review. |
| `/api/v1/fleet/sidecars/{sidecar}/reconcile/dry-run` | `POST` | Build a reconcile plan for selected nodes. No mutation. |
| `/api/v1/fleet/sidecars/{sidecar}/reconcile/apply` | `POST` | Apply a previously generated dry-run plan with explicit confirmation. |
| `/api/v1/fleet/sidecars/{sidecar}/policy/dry-run` | `POST` | Preview sidecar policy-mode changes. |
| `/api/v1/fleet/sidecars/{sidecar}/policy/apply` | `POST` | Apply confirmed policy-mode changes; `fleet-strict` requires advanced confirmation. |
| `/api/v1/fleet/sidecars/jobs/{job_id}` | `GET` | Read job result without exposing sidecar confirmation tokens. |
| `/api/v1/fleet/git-sync` | `GET` | Per-drone git sync posture. |
| `/api/v1/fleet/git-sync/dry-run` | `POST` | Preview selected drone sync targets. |
| `/api/v1/fleet/git-sync/apply` | `POST` | Apply a confirmed sync dry-run by dispatching `UPDATE_CODE` only to eligible targets. |

Mutation routes require dry-run first. When `MDS_FLEET_OPS_MUTATION_TOKEN` is
configured on the GCS host, callers must send it as `X-Fleet-Ops-Token` or an
`Authorization: Bearer ...` header.

## Dry-Run Definition

A dry-run is an executable preview of a fleet mutation. It checks selected
targets, current presence, current policy mode, the requested baseline, and the
planned sidecar action, then returns the exact plan Fleet Ops would apply. It
must not write node files, change NetworkManager profiles, restart sidecar
services, alter MAVLink routes, or change policy mode.

An apply request is accepted only after the operator reviews a dry-run plan and
confirms the selected targets. Fleet Ops blocks apply requests for stale or
offline targets unless an explicitly supported maintenance workflow says
otherwise. `fleet-strict` additionally requires advanced confirmation because it
can prune managed local drift.

## Wi-Fi Drift And Reference Workflow

`local_extra` is expected in `fleet-merge` when a node has emergency,
site-local, or operator-added Wi-Fi profiles beyond the fleet baseline.
Fleet Ops preserves those additions and reports the drift instead of silently
overwriting connectivity.

On a managed station, use the same workflow under **Wi-Fi networks** and
**MAVLink connections**:

1. Select one online aircraft and choose **Copy from aircraft**, or choose
   **Import profile** and select a native JSON profile. Include only settings
   intended for the fleet. Inspect the changes in **Review fleet profile**.
2. Choose **Save fleet settings** to replace the station's shared profile.
   If the saved profile changed since review, open a fresh review.
3. Select the destination aircraft, choose **Review settings**, and confirm
   **Apply settings**. Check the result for each aircraft.

**Saved on aircraft** confirms the manager accepted the profile. Open the
aircraft's details to check its connection separately. If its address changes
or it goes offline after review, refresh the fleet and review again. When an
apply reply is lost, the dashboard closes that review and marks the outcome
unconfirmed. Refresh the aircraft profiles and check their current settings
before making a new review.
Converted companions keep their installed sidecar profiles during software
sync. Use Fleet Ops for a fleet profile change and the local manager for
board-specific settings.

Choose **Fleet settings → Export profile** to download a portable JSON profile.
Import it through the same review on another station.

Under **Wi-Fi networks → Fleet settings**, select a saved network to edit its
SSID, priority, automatic connection or password. Choose **Add network** to
enter a new one. The editor shows password availability and accepts a masked
replacement. Leave the password blank to keep it for the same SSID. When the
SSID changes, enter the new network's password. Review and save the changes
before applying to aircraft.

Copy and import preserve station credentials for matching network IDs and SSIDs.
For a new secured network, set its password in Fleet settings or provision it
on the aircraft before applying. MAVLink fleet profiles carry
shared destinations and preserve the board-local input. Keep emergency
networks on the aircraft and use **Merge** to preserve local additions.

For a checkout-backed station, use **Copy from aircraft** to inspect the draft
and have the administrator install the approved profile at the active
[fleet baseline location](#fleet-baseline-locations).

After apply, a node is `in_sync` only when its sanitized profile matches the
fleet baseline with no extra local profile material. If approved local profiles
remain on that node, `fleet-merge` should continue to report `local_extra`;
that state is actionable visibility, not by itself a failure.

## Sidecar Product Contracts

Smart Wi-Fi Manager exposes safe profile summary/export/validate/diff/import,
confirmed apply, and promote-reference-draft APIs. `fleet-merge` preserves
node-local emergency SSIDs; `fleet-strict` may prune only profiles marked as
Smart-Wi-Fi-managed and only after advanced confirmation.

MAVLink Anywhere exposes the same mental model, but the fleet baseline owns only
shared endpoint policy, stream policy, dashboard policy, and auth/access policy.
Node hardware overlays remain local: serial device, baud, UDP input source, PX4
port, and board-specific router constraints are preserved by default. SITL
routing remains separate from real-node MAVLink Anywhere profiles.
