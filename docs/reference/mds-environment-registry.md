# MDS Environment Registry

The MDS environment registry is the canonical source for active environment
variable metadata.

## Files

| File | Purpose |
|---|---|
| `resources/config/mds_env_registry.json` | Active registry entries |
| `resources/config/mds_env_registry.schema.json` | JSON schema for the registry shape |
| `resources/config/mds_env_internal_allowlist.json` | Explicit list of active process-only `MDS_*` variables that are not operator-editable |
| `src/settings/env_registry.py` | Typed loader, validation, redaction, and value coercion |
| `src/settings/env_files.py` | Shared `.env` parser and atomic writer |
| `tools/audit_mds_env_registry.py` | Repository audit that fails on unregistered and unclassified active `MDS_*` references |
| `tools/generate_mds_env_reference.py` | Generates the markdown registry table from JSON |

## Policy

Ground station profile import skips recognized retired settings that have no replacement and shows the remaining changes for review. Unknown keys and settings with a named replacement still require review of the profile. Retained keys appear under **Settings information**.

An exact match with an editable value already saved on this station stays as written, including an older blank sign-in setting. The station still checks its revision and validates every proposed change. If an imported value is rejected, correct that entry in the source profile and review it again.

- Active operator-facing keys use canonical `MDS_*` names.
- Operator-editable or persisted runtime keys must be represented in
  `mds_env_registry.json`.
- Process-only launcher, build, test, and sidecar internals must be represented
  in `mds_env_internal_allowlist.json` with a reason.
- Raw secret values are not registry entries and are not accepted through
  environment APIs.
- Secret files are represented by path variables such as `*_FILE`.
- `GCS_PORT` and `DASHBOARD_PORT` are retired from active setup and launcher paths.
- `MDS_GIT_AUTH_TOKEN` and `MDS_GCS_API_TOKEN` are intentionally unsupported;
  use `MDS_GIT_AUTH_TOKEN_FILE` and `MDS_GCS_API_TOKEN_FILE`.
- `MDS_HW_ID` is never batch-applied because it is unique per node.
- Node-wide batch apply must use dry-run planning before mutation.
- No active `MDS_*` key may be left undocumented by both the registry and the
  internal allowlist.

## Adding a setting or group

Declare a new setting in `resources/config/mds_env_registry.json` after tracing the configuration reader and its actual default. Give it a stable key, an operator-facing title, scope, domain, type, default and any choices or supported bound. Use an existing domain or declare its display label once in the registry's `groups` map. New groups and rows appear through the shared Settings editor. A registry that declares groups rejects misspelled references.

Leave `project_portable` unset for installation values. Set it to `true` for a verified, nonsecret, editable aircraft or ground-station preference that belongs in a transferable preset. Aircraft profiles use version 1 and ground-station profiles use version 2. Both accept booleans, integers, durations, finite numbers and strings with named choices. Paths, credentials, addresses and free text stay with their existing installation workflows. The shared editor uses radio buttons for booleans, a dropdown for named choices and a numeric field for numeric values. The server validates imports and saves against the shipped definitions.

Keep the storage key stable when changing its label or group. New optional settings inherit their default on older backups. Before a breaking rename, type change, removal or narrowing of accepted values, supply a versioned migration and exercise an old JSON profile and full backup. Check that unchecked and omitted values survive a merge, an explicit value equal to the old default stays explicit, and the native process reads the intended setting after any required restart.

Smart Swarm transport, freshness and recovery fields use one policy validator
in `src/settings/swarm_policy.py`. Native edits validate the final candidate
against the saved baseline under the existing file lock; project presets and
bundle restore validate the same relationships against release defaults. Params
is a compatibility reader for those registry definitions. Startup fallback
preserves unrelated valid settings. A rejected project save returns HTTP 422
with fixed, input-free relationship messages; it neither writes nor discards
the operator's draft. Unknown outcomes still use the existing readback path.

Preset search and group filters reuse the native settings filter. Advanced
controls are hidden from the default view, but label/key/`Params.*` searches can
find them directly. Filtering does not discard edits or change the reviewed
scope. Project metadata carries `ui_visibility` alongside type/choice/bound
information; older responses without it keep their prior operator visibility.

Ground station transport preferences use the registry's `params_attribute`
binding and one startup snapshot in `src/settings/gcs_preferences.py`.
Project metadata includes the installation's `inherited_value`; `default` stays
the release default. Readback comes from the same snapshot used to construct the
workers. The restart endpoint compares the whole saved snapshot, rather than
one interval. [Ownership and restart workflow](../guides/runtime-config-sources.md#ground-station-transport-preferences)

## Generated Reference

The key table is generated from `resources/config/mds_env_registry.json`:

- [Generated MDS Environment Registry](mds-environment-registry.generated.md)
- Raw machine-readable manifest:
  `resources/config/mds_env_registry.json`

Regenerate or check it during review:

```bash
python3 tools/generate_mds_env_reference.py --write
python3 tools/generate_mds_env_reference.py --check
```

## API

The GCS exposes registry-backed inspection endpoints:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/system/env/registry` | Return registry metadata |
| `GET` / `PUT` | `/api/v1/system/projects/current/settings-preset` | Read or save portable overrides for `scope=node` (default) or `scope=gcs`. Each scope has its own revision within the reviewed workspace generation |
| `GET` / `PUT` | `/api/v1/system/projects/current/settings-preset/receiver/{hw_id}` | Read or stage one project preset revision for an enrolled aircraft on this station |
| `GET` | `/api/v1/system/env/gcs` | Return current GCS env posture |
| `PUT` | `/api/v1/system/env/gcs` | Persist registry-approved GCS env updates |
| `POST` | `/api/v1/system/env/gcs/apply` | Restart the GCS when a saved project preference or installation setting differs from the running value |
| `POST` | `/api/v1/system/env/fleet/plan` | Dry-run node-scoped env rollout plan without mutating drones |
| `GET` | `/api/v1/system/env/fleet/nodes/{hw_id}` | Inspect one reachable node's registry-backed local env through the GCS |
| `PATCH` | `/api/v1/system/env/fleet/nodes/{hw_id}` | Review or save selected changes against the native companion’s identity and revision |
| `PUT` | `/api/v1/system/env/fleet/nodes/{hw_id}` | Legacy direct update for existing clients |
| `GET` | drone `/api/v1/system/env` | Inspect the local node env directly on a trusted network |
| `PATCH` | drone `/api/v1/system/env` | Check identity and baseline on the companion and return the per-setting changes |
| `PUT` | drone `/api/v1/system/env` | Legacy direct update of registry-approved local settings |

GCS-local mutation and single-node field repair are supported. Fleet nodes still
report compact env posture through their canonical `GET /api/v1/git/status`
payload, which the GCS already polls for Fleet Ops. `POST
/api/v1/system/env/fleet/plan` validates node-scoped updates against the same
registry and returns a per-node dry-run plan. Fleet-wide planning is a preview. The dashboard can stage project settings for one enrolled aircraft and save selected values after a live review.

### Review a GCS change through the API

Read `GET /api/v1/system/env/gcs` and keep its `revision`. Send the proposed keys to the existing PUT route with `dry_run: true` and `expected_revision` set to the revision you read. The response lists the saved and proposed value for each change. A missing saved override has `before_present: false`. Save the selected keys with that same revision. A stale revision returns HTTP 409. Fetch the latest values and review the proposal again. A successful save updates the station environment. Applying restart-sensitive settings is a separate operator action.

## Dashboard

The dashboard exposes the same GCS-local control surface at:

```text
/environments
```

Open **Fleet → Settings**. **Ground station** and **Fleet nodes** open the selected installation's settings. **Project preset** opens the ground-station and aircraft preferences saved with this project.

On the modernization candidate, Settings reads can use the enrolled aircraft's
directly verified backup address. Manage that approval in **Fleet Ops → Inspect aircraft
→ Manage addresses**. Settings retains its existing device review and save
readback. Check the aircraft's saved and running values after applying a change.
[Aircraft connections](../guides/fleet-ops.md#aircraft-connections)

### Compare settings without changing either source

Open **Settings → Compare settings**. Choose **REAL and SITL project presets** to inspect the two saved projects, **Two enrolled aircraft** for a pair of identity-checked native Settings reads, or **Two profile files** for a local comparison of compatible JSON files. Select **Compare settings**. Differences appear first. **Show unchanged** includes the other rows. A missing field, an unsupported field, an unknown value and an unavailable source have separate outcomes. An aircraft comparison needs both selected receivers to answer. The station stays in its current mode throughout.

![Settings comparison showing the REAL and SITL project presets and their different log levels](../images/mds6-modernization/settings-compare-presets.png)

*The REAL preset inherits INFO. The SITL preset sets WARNING.*

Choose **Software upgrade** and a scope to see the previous and current shipped defaults alongside the current project's explicit override. An override equal to the old default remains explicit. The station records two registry references in its protected software-update receipt after verified clean startup. A changed registry advances the pair. A verified rollback records the reverse transition. The first verified capture has no previous reference. A missing former key is unknown unless release metadata identifies its retirement or replacement.

A saved portable Settings preset can carry a nonsecret defaults reference. Its individual JSON export and full project ZIP retain that reference across installations. It describes the preset's source. Imports apply only reviewed overrides. Older presets without the reference remain readable.

A former public setting can remain in a transferred preset as inactive. The receiving installation verifies its original registry against the recorded source commit and digest before revealing or transferring the archived value. The running service uses supported settings only. When the station cannot verify an old field, the project Settings view lists its name and withholds its value. Restore the matching trusted software history to verify it, or use **Review retirement** to remove the listed fields from the current revision. The prior revision remains in station history. Export the project after the review or retain the full protected station backup. [Protected recovery](../guides/station-recovery.md)

### Transfer a project settings preset

1. Open **Fleet → Settings → Project preset**. Choose **Aircraft preferences**. Under **Logging**, choose the console log level from the dropdown. Under **PX4**, use **Online parameter descriptions** to choose whether the companion may use documentation descriptions. **Inherited** follows the software default. Choosing **Enabled** or **Disabled** records an explicit preference.
2. Under **PX4**, the project can also specify **Description cache age (days)** and **Cached description files**. Leave **Inherited** on to use the shipped defaults of 14 days and 4 files. Select **Review changes**, compare the saved, proposed and default values, then **Save preset** to write the selected changes to the current project's SQLite catalog.
3. For the preset alone, choose **Export**. On the other station choose the same scope in **Project preset**, select **Import**, then select the JSON and review the changes. An omitted or unchecked setting keeps its destination value, including an explicit **Disabled**. A version 1 profile containing only the log level still works. If another operator saves first, reopen the comparison against the latest values.
4. For a complete project, use **Mission Config → Backup**. Open **Project preset** on the destination to inspect the restored choices. Choose an enrolled aircraft on that station to apply the project preset. [Stage a preset for an aircraft](#stage-a-preset-for-an-aircraft)

### LAN/VPN peer path policy

The single fleet-wide control is visible at **Fleet → Settings → Project
preset → Aircraft preferences → LAN / VPN peer path**. Choose **Enabled** to
allow Smart Swarm to compare an identity-verified LAN path with VPN and switch
only after sustained application-data evidence. Choose **Disabled** to stop
elective comparison; the existing transport fallback remains available. Leave
**Inherited** selected to use the shipped default.

Saving this control changes the project preset only. To apply it to a companion,
open **Fleet nodes**, select that aircraft, choose **Stage project preset**, then
when it is online choose **Review staged preset → Save selected changes** and
verify **Saved** and **Running**. The aircraft connection dialog is only for
approving its alternate address; it has no second path-policy switch. A saved
LAN address must be re-verified on the field router and is not assumed valid in
the lab.

Under **Logging**, the **Raw ULog staged-job limit** controls how many staged
downloads each aircraft retains. The default is eight. After applying the
preset and restarting the companion service, compare **Saved** with **Running**
in its settings. Active downloads keep their slots.

![Project preset import with Log level checked and Online parameter descriptions left at the destination value](../assets/operator-workspaces/project-settings-review.png)

### Change the ground station's software-status refresh

1. Open **Fleet → Settings → Project preset → Ground station preferences**. Under **Software status refresh (s)**, clear **Inherited** and enter the interval in whole seconds (1 through 86,400).
2. Choose **Review changes → Save preset**. The project saves the choice to SQLite. **Running** shows the interval this GCS is using. When the two differ, choose **Ground station → Restart GCS**, then reopen the preference to verify it.
3. Choose **Inherited**, review and save to return to the shipped 10-second interval. **Export** transfers these station preferences as JSON. **Mission Config → Backup** includes both aircraft and ground-station preferences.

The interval controls how long the GCS waits between completed software-status polling rounds. A software report becomes unknown after two intervals plus the request timeout. With the current five-second timeout, intervals of 10 and 20 seconds give report age limits of 25 and 45 seconds. If an older site customized `Params.git_poll_interval` in its checkout, record that value before upgrading and save the same preference here.

### Find an MDS software parameter

On **Fleet nodes**, choose the aircraft by its fleet name. An unnamed aircraft with hardware ID 11 appears as **Aircraft 11**. Open the information button for its hardware ID and assigned show slot.

For example, search for **staged-job** and open **Raw ULog staged-job limit**. The names `Params.ULOG_DOWNLOAD_MAX_JOBS` and `MDS_ULOG_DOWNLOAD_MAX_JOBS` find the same row. A search by title or exact technical name includes matching advanced settings on the selected target. Turn on **Advanced** to browse the full list. Python-name lookup requires a binding reported by that software version. Firmware parameters are under **Fleet → PX4 Params**.

### Review a ground station profile

1. Open **Settings**, select **Ground station**, then **Import**. Choose a JSON file exported as an `mds-env-profile` (version 1, scope `gcs`). A partial profile needs only the entries you want to review.
2. In **Review ground station settings**, compare **Saved** with **Proposed**. Clear any row you want to keep. An absent override can be set explicitly, even when its value matches the default. The receiving station keeps its credential-file paths by default. Open **Credential paths** to compare and deliberately select a path change if the local store is ready.
3. Choose **Save selected changes**. Reopen the setting to read the saved value. For the **ULog proxy timeout seconds** setting, search for `MDS_ULOG_PROXY_TIMEOUT_SEC`. Its details also show the timeout used by the running GCS and where that value came from. After a restart, reopen it to check the applied value.
4. If another editor saved first, the page asks for a fresh review. Reopen the profile against the latest values.

![Ground station review comparing the saved, proposed and running ULog timeout](../assets/operator-workspaces/gcs-settings-review.png)

A single ground station edit uses the same review. The dashboard saves only the selected keys to the installation's GCS environment. Preserve the environment file in the installation backup. The service account needs permission to replace it atomically at its configured destination.

### Stage a preset for an aircraft

1. Open **Fleet → Settings → Fleet nodes** and select the aircraft. Choose **Stage project preset**. The station remembers the revision even if the aircraft is offline or the station restarts.
2. When the aircraft is connected, choose **Review staged preset**. Compare its saved values with the proposed ones, select the changes you want, and choose **Save selected changes**.
3. Check **Saved** and **Running** in the readback for the reviewed revision. A new preference can be saved before the service uses it. After the companion service restarts, select **Refresh settings** to read both values again.

After a lost save reply, **Save unconfirmed** shows the result of one read from the selected receiver. **Saved values match the review** means its file contains the selected values. **Saved values differ from the review** means you should compare again before retrying. If the device identity cannot be verified or the read fails, the readback shows **Unavailable**. An already staged newer revision stays available for its own review. If the aircraft has moved to another address, open **Fleet → Enrollment → Review address**. [Example showing 8 saved and 4 running](../assets/operator-workspaces/staged-preset-readback.png)

If the project preset changes, stage its new revision for this aircraft. On reconnect, review it and save the selected changes. Choose **Remove staged preset** to withdraw a pending review, even while the aircraft is offline. Previously saved settings stay on the receiver. Use the receiver’s readback to check the outcome of a change that was already sent. To restore an earlier value, save it as a new project revision and review it on the receiver. A replacement aircraft requires its own enrollment review. The project backup carries the preferences. Each station keeps its own aircraft assignments.

![Project preset staged for one offline aircraft with Review staged preset as the next action](../assets/operator-workspaces/node-project-preset.png)

### Review an aircraft settings profile

1. Open **Fleet → Settings → Fleet nodes** and select the aircraft by its fleet name. If two names match, the selector adds the hardware ID. Choose **Import** and open a version 1 `mds-env-profile` with scope `node`, or open a single setting to edit it.
2. Compare the saved and proposed values. Leave checked only the changes you want on this aircraft. The source aircraft ID in an exported profile identifies where it came from. The selected receiver appears in the review.
3. Choose **Save selected changes**. Reopen the aircraft settings to verify what its local service configuration contains. Any required service restart is a separate step. An aircraft that cannot supply a verified revision can still be inspected.

If a save reply is lost, the dashboard reads the selected aircraft once. **Saved values match the review** means the aircraft's settings file contains all selected values. If the values differ, review the latest values before saving again. **Save unconfirmed** means a verified comparison was unavailable. Refresh when the aircraft is reachable. The dashboard sends a new write only after an operator reviews and saves again.

Open an aircraft preference to compare **Saved** with **Running**. For **Log level**, the companion reports the threshold on its active console handler. For **Online parameter descriptions**, it reports whether its catalog may use online documentation. The two cache preferences report the age and file-count limits. An older companion or an unavailable reader can leave **Running** absent in the setting details.

For example, saving **DEBUG** can leave the console running at **INFO** for the rest of that session. After restarting the companion service, refresh and reopen **Log level** to check the threshold it now uses. [Console readback example](../assets/operator-workspaces/node-console-readback.png)

![Cached description files on a test companion showing seven saved and four running](../assets/operator-workspaces/node-settings-readback.png)

![Aircraft settings review with two logging settings and one selected change](../assets/operator-workspaces/node-settings-review.png)

The GCS resolves the hardware ID using the configured address where available. Enrollment owns address changes. The companion checks its running and configured identities and the baseline when it writes. A concurrent edit, conflicting identity or reassigned address requires a fresh review. Check **Enrollment** if the address reports another aircraft.

API clients read the hardware ID and revision from GET. Send both as `expected_hw_id` and `expected_revision` on PATCH, together with the proposed `updates` and `dry_run: true`. Then PATCH the selected keys against the same revision. A stale review returns HTTP 409. The dashboard uses this method for all reviewed node edits; the fleet batch action still produces a preview. Node profiles omit identity fields and raw secrets. Review any installation-specific paths or addresses when moving a profile.

An older settings profile may contain `MDS_LOG_BACKUP_COUNT`. That historical template key had no logging consumer. Omit it before importing the profile. The native session-count setting `MDS_LOG_MAX_SESSIONS` and the total size limit `MDS_LOG_MAX_SIZE_MB` control distinct parts of startup cleanup. [Logging settings](../guides/logging-system.md#environment-variables)

Operator rules:

- Use `GCS Runtime` for mode switching and controlled runtime updates.
- Use **Settings** for typed station and aircraft environment settings.
- Use `Fleet Ops` for drone-node sync, git posture, and sidecar posture.
- Use single-node env edits for repair/staging. Use repo/bootstrap profiles for
  fleet-wide desired-state changes.
- Do not put raw secrets in env values; reference secret files instead.

## Recovery

If the dashboard auth or env UI is unavailable, recover through SSH:

```bash
sudo editor /etc/mds/gcs.env
sudo python3 tools/mds_auth_admin.py list-users
sudo python3 tools/mds_auth_admin.py reset-password admin
```

After changing restart-sensitive GCS env values, relaunch through the canonical
dashboard launcher.
