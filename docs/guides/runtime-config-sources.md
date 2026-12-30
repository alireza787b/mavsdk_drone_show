# Runtime Config Sources

This guide is the source of truth for where MDS runtime configuration lives.

Use it whenever there is ambiguity between:

- repo files such as `deployment/defaults.env`, `config.json`, `swarm.json`, or `src/params.py`
- GCS host runtime files such as `/etc/mds/gcs.env`
- node runtime files such as `/etc/mds/local.env`
- SITL launch-time environment variables

For how those layers should propagate across a fleet, and how secrets should be
handled separately from normal desired state, see
[Fleet Sync And Secrets](fleet-sync-and-secrets.md).

## Ownership Model

| Concern | Real source of truth | Notes |
|--------|-----------------------|-------|
| REAL active fleet and formation | REAL station database | Older file-backed GCS installations use `config.json` and `swarm.json`. |
| Standard show design on SQLite GCS | Current project's `skybrush-show` revision and its external asset objects | Design / Setup and Mission Config backup use this revision. Standalone aircraft and the Operate tab continue to use the installed show package. |
| Custom Show design on SQLite GCS | Current project's `custom-show` revision with original CSV and two preview objects | Design / Setup and Backup use the saved path. Operate reads the installed station CSV. |
| Repo-owned deployment defaults | `deployment/defaults.env` | Git-tracked repo/branch/GCS-address fallback layer |
| Runtime mode | `MDS_MODE=real|sitl` | Canonical mode selector for both GCS and nodes |
| GCS API port | `MDS_GCS_API_PORT` | Defaults to `5030` from `deployment/defaults.env` |
| Dashboard port | `MDS_DASHBOARD_PORT` | Defaults to `3030` |
| Python virtualenv | `MDS_VENV_PATH` | Written by GCS bootstrap; do not use retired `VENV_PATH` |
| Drone API port | `MDS_DRONE_API_PORT` | Defaults to `7070` |
| SITL Docker image | `MDS_DOCKER_IMAGE` or `MDS_DEFAULT_DOCKER_IMAGE` | Host override first; otherwise git-tracked deployment default |
| SITL active fleet and formation | SITL station database | Older file-backed GCS installations use `config_sitl.json` and `swarm_sitl.json`. |
| GCS host runtime overrides | `/etc/mds/gcs.env` | Repo/branch/auth/launcher behavior for the GCS host |
| Fleet Ops baselines and saved station policies | `MDS_FLEET_SIDECAR_DIR` | Fresh managed installations use `<MDS_DATA_ROOT>/fleet-sidecars`. Existing stations can migrate their checkout-backed records. |
| GCS command lifecycle state | `MDS_GCS_COMMAND_STATE_DIR` | Host-local SQLite/WAL journal and callback key; persistent and never git-tracked |
| GCS dashboard/API auth | `/etc/mds/gcs.env` + `/etc/mds/auth/*` | Config flags in env; user/token/session secrets in root-owned local files |
| Supervisor-safe launcher home | `MDS_USER_HOME` process override | Optional fallback only when a minimal supervisor does not provide a trustworthy `HOME`; resolved paths stay shell-local and are not another persisted setting |
| Installed dashboard | `MDS_DASHBOARD_ENV_FILE` in the GCS host environment | Station-owned API host, ports, map provider, layers and public Mapbox or MapTiler keys. Save maps in **Runtime → Maps** and reload other browsers. [GCS setup](gcs-setup.md#application-configuration) |
| Standalone React development | `app/dashboard/drone-dashboard/.env` | Build-time defaults for a developer running npm directly. |
| Node runtime overrides | `/etc/mds/local.env` | `MDS_HW_ID`, `MDS_MODE`, GCS routing, repo/branch/auth/connectivity overrides for that node |
| Precision Move aircraft policy | `/etc/mds/local.env` through Fleet Nodes / project aircraft preferences | Speed, limits, gains, tolerances, timeout and airborne threshold for the selected companion; running readback comes from its serving `Params`, while GCS policy is only the station default |
| Node identity metadata | `/etc/mds/node_identity.json` | Canonical structured node identity/reporting metadata |
| Fallback runtime policy | `src/params.py` | Runtime policy and final code defaults only |

## Saved projects on the GCS

`MDS_DATA_ROOT` optionally selects an absolute storage directory outside the software checkout.
By default the service uses `$XDG_DATA_HOME/mds` or `~/.local/share/mds`.
Each mode has its own `<real|sitl>/projects/catalog.sqlite3` and `<real|sitl>/assets/`.
Project-library edits create revisions here. Downloading an exported project and importing it on another
station creates an independent copy there. The operational station setup is separate.
Changing the storage path requires restarting the GCS with the intended catalog and assets in place.

### Enrollment and action history

On a fresh installation, the installer sets `MDS_GCS_RUNTIME_DIR` to `<MDS_DATA_ROOT>/runtime` in the station environment. It prepares this directory as the GCS service account. One station keeps its enrollment registry, enrollment event history and default Simurgh action database across REAL/SITL mode switches. Project backup and restore operate independently of those records. Include this runtime directory in a stopped **station** backup. Fresh installs also set `MDS_LOG_DIR` to `<MDS_GCS_RUNTIME_DIR>/logs/sessions` so service startup can write session logs with read-only software. If `MDS_AGENT_ACTION_RUN_DB` or `MDS_LOG_DIR` selects a separate location, include it in station recovery.

An existing station without `MDS_GCS_RUNTIME_DIR` continues to use its original `runtime_data` paths. To move it:

1. Stop the GCS and other writers to the enrollment files and action database. Identify the directory that actually backs `runtime_data`, including any mount. Keep a stopped backup.
2. Run the following command as the GCS service account, using the existing station data root and the stopped legacy directory. It stages the enrollment files and the default action database and checks them before publishing the new directory.

   ```sh
   python tools/mds_station_data.py prepare-runtime --data-root /path/to/station-data --legacy-runtime /path/to/old/runtime_data
   ```

3. Set `MDS_GCS_RUNTIME_DIR` in the host's `gcs.env` to the absolute directory printed by the command. For a read-only software installation, retain an external `MDS_LOG_DIR` or set it to the new runtime directory’s `logs/sessions` subdirectory. Restart the GCS, open **Enrollment**, and compare the candidate identities and history against the stopped snapshot. Keep any unrelated runtime files at their existing locations.
4. To roll back before recording new activity, stop the GCS and select the original location again. If new activity has been recorded, preserve the current files and use them for recovery so the station retains decisions made after the cutover. Older software reads the legacy filenames under its `runtime_data` directory. [Existing rollback rehearsal](../../tools/rehearsals/migration/README.md#enrollment-storage-upgrade-and-rollback)

### QuickScout and Simurgh history

On a fresh managed station the installer records two paths in `gcs.env`. Both modes share these station records. The project ZIP carries the saved project design. A private station backup includes the history at its effective paths.

| Setting | Fresh station location | Records |
| --- | --- | --- |
| `MDS_QUICKSCOUT_DB_PATH` | `<MDS_GCS_RUNTIME_DIR>/quickscout/quickscout.sqlite3` | QuickScout operations and findings |
| `MDS_AGENT_ASSISTANT_HISTORY_FILE` | `<MDS_GCS_RUNTIME_DIR>/simurgh/assistant_turns.jsonl` | Retained Simurgh turn metadata |

An existing installation continues using its configured paths. With either key unset or empty, that reader keeps its historical checkout-relative default under `runtime_data`. A fresh configuration that finds a pre-existing store keeps its location. If both locations contain distinct stores, supply the intended path during setup. These bindings also work with previous GCS releases that support the same keys.

**Move an existing history.** Stop all writers, confirm the expected volumes are mounted and back up the source. Use an empty, private destination owned by the GCS service account. For QuickScout use SQLite's backup operation or copy the closed database together with its SQLite sidecars as one stopped snapshot. Open the copy, run `PRAGMA integrity_check` and compare the operation and finding IDs. For Simurgh copy the JSONL file with restricted permissions and compare its SHA-256. Set the two keys in `gcs.env` to the verified absolute paths. Start the GCS and reopen a known operation and an original operator's turn history. The station keeps its configured time and count retention. To roll back before accepting new records, stop the GCS and restore its previous bindings. Preserve and reconcile any records written after switching. [Station backup and restore](station-recovery.md)

### Fleet Ops sidecar storage

On a clean first install, the GCS installer prepares `<MDS_DATA_ROOT>/fleet-sidecars` and sets `MDS_FLEET_SIDECAR_DIR` in `gcs.env`. An existing station without the binding continues to use its checkout-backed records. These records belong to the station across REAL and SITL modes. Each companion owns its installed profile, service configuration and credentials.

1. As the GCS service account, preview the migration with the current checkout as the legacy station root. The command reads the source and reports what it would prepare.

   ```sh
   python tools/mds_station_data.py prepare-sidecars --station-root /path/to/legacy-checkout --data-root /path/to/station-data
   ```

2. Stop the GCS and other processes that write the source or destination. Take a verified private station backup, then run the same command with `--services-stopped`. The command stages and verifies both baselines and both saved policy records before publishing the directory. [Station backup and restore](station-recovery.md#recover-connectivity-records)
3. Set `MDS_FLEET_SIDECAR_DIR` in `gcs.env` to the absolute path of the prepared `fleet-sidecars` directory. Restart the GCS and compare the baseline hashes and saved station policies in Fleet Ops with the source. A missing or invalid record in a bound directory raises an error and needs recovery from the verified station copy.
4. For rollback to an older release, stop the GCS and restore the older software together with the pre-upgrade station snapshot and its bindings. Preserve any records written after cutover for review before rolling back.

### What moves to another GCS

| What the operator changes | What a project ZIP carries |
| --- | --- |
| Mission Config aircraft definitions, formation, origin and additional fields | The saved plan and its referenced assets. The destination retains its own active station setup. |
| Skybrush and Custom Show in Design / Setup | The saved sources, measurements and preview assets, including processed trajectories for the Skybrush show. The Operate tab reads the locally installed package. |
| Named routes saved in the planner | The project backup carries the saved routes. Unsaved browser drafts stay in the originating browser. |
| Swarm Trajectory inputs and generated outputs | The backup includes saved waypoints and saved original files. Keep generated CSVs, plots and sessions in station recovery. |
| Project settings preset | The project ZIP carries explicit GCS transport preferences, aircraft console logging, parameter documentation/cache preferences and Smart Swarm tuning. An explicit choice can equal the shipped default. **Settings → Project preset** exports each scope separately as JSON. Restart the destination GCS to load its saved station preferences. Enrolled companions receive aircraft preferences automatically with their verified configuration on startup/reconnect; explicit local overrides remain local. [Preset workflow](../reference/mds-environment-registry.md#transfer-a-project-settings-preset) |
| Installed parameters, Environment, Wi-Fi and MAVLink | Save host-specific configuration with the installation. Use the owning editor's export for supported settings and profiles. |
| Physical enrollment, host identity, credentials, histories and ULogs | These belong to the installation. Keep their recovery copies with the station owner. |

The project ZIP can be restored during first install or from Mission Config. Large backups have a verified station-to-station CLI path. [Export or restore](project-setup.md#export-or-restore)

Project save, station apply and aircraft readback are separate operations. Check the device's effective state before reporting that an aircraft is current. MDS ships stock samples and software defaults. User edits to saved project resources live in the external store.

## Active fleet and formation

Fresh GCS bootstrap selects `MDS_ACTIVE_CONFIG_BACKEND=sqlite` in the host environment. The legacy default when the key is absent is `files`. Existing file-backed stations can migrate explicitly using the procedure below. The GCS then reads and writes `<MDS_DATA_ROOT>/<real|sitl>/station/active.sqlite3`. The database owns the active fleet, formation and explicit station origin for the selected mode. The project plan has its own revision history. The enrollment registry and event journal stay with the installation.

Perform a local cutover with the GCS stopped and a backup of its station files and installation state. Use the same data root and mode as the service. For example, with the installation’s Python environment active:

```sh
python tools/mds_station_data.py prepare --mode sitl --station-root /path/to/mds --data-root /path/to/station-data
```

Preparation requires the fleet and formation. It also imports a valid version 2 override from `data/origin.json` if present, including site-specific fields. Check the altitude and its source before converting an older origin. With no override, REAL starts unset and SITL uses its packaged default. Each selected mode has its own database. A legacy checkout has just one origin file, so review its applicability before preparing each mode.

If the station already uses the earlier version 1 SQLite store, stop the GCS, back up the database and its legacy origin, then run the upgrade for the selected mode. It retains the database's current roster, formation and enrollment receipts. Repeating the upgrade on version 2 keeps the saved origin.

```sh
python tools/mds_station_data.py upgrade --mode sitl --station-root /path/to/mds --data-root /path/to/station-data
```

Select `sqlite` in the host environment, restart the GCS, then check the fleet, applied formation and origin in **Station settings**. **Use station setup** reviews the same active records before copying them to a project. A missing or invalid selected database produces a startup error.

To roll back to file-based software, stop the station and export its current configuration to a new directory.

```sh
python tools/mds_station_data.py export --mode sitl --data-root /path/to/station-data --output /path/to/new-export
```

Install the exported fleet and formation files and the optional `data/origin.json` in the stopped file-based release. If that file is absent from the export, archive any stale override in the destination so its absence is restored. Use separate older software directories if REAL and SITL have different overrides. Keep the existing physical registry and journal, select `files`, restart, and verify all three values. If export reports pending enrollment decision delivery, resolve it with the SQLite-backed station running and stop it again before exporting.

### What a returning companion reads

The default companion reader loads its aircraft row from local `config.json` (REAL) or `config_sitl.json` (SITL) at startup. If you edit a callsign on the GCS while the companion is offline, its next heartbeat confirms contact. The companion can still be using the old callsign. The station also keeps its enrolled address when the companion reports a different one. Review the observed address before changing the binding. [Mission Config](project-setup.md)

For a file-based handoff, export the active pair for the correct mode with the station stopped. Install the reviewed pair on the stopped companion, then restart its reader and check the value it loaded. The Enrollment online indicator only measures contact.

The optional URL reader requires both `MDS_LOCAL_CONFIG_MODE=false` and an explicit `MDS_CONFIG_URL`. It sends no station credential. It replaces its existing cache only after the response parses and contains the requested hardware ID. A failed read leaves the old cache on disk and reports failure to the caller.

Allow a pending Enrollment **Replace** to finish on the original mode and storage before exporting or switching backends. The fleet, applied formation and replacement decision commit together. After an interruption, the station completes the corresponding registry entry and event on restart.

The standalone RTK Streamer GUI opens its REAL roster file by default. Native SITL setup and companion-local tools also read files. The historical configuration runtime validator restores a checkout file and requires a disposable file-backed station. Where one of these tools is required, keep its inputs synchronized through a reviewed export or stay on file storage until its integration is qualified.

## Canonical Environment Registry

The machine-readable registry is now the authoritative vocabulary for active
MDS env keys:

- registry file: `resources/config/mds_env_registry.json`
- schema file: `resources/config/mds_env_registry.schema.json`
- Python loader: `src/settings/env_registry.py`
- shared env-file parser/writer: `src/settings/env_files.py`

Every active `MDS_*` key that appears in `deployment/defaults.env` or
`tools/local.env.template` must be registered. The registry records scope,
domain, default, editability, restart requirement, docs path, and secret
handling policy.

Some Python consumers load a registered setting through `src/params.py` at process startup. For example, the companion's staged ULog job limit reads `MDS_ULOG_DOWNLOAD_MAX_JOBS` as `Params.ULOG_DOWNLOAD_MAX_JOBS`. Both names open the same row in Fleet → Settings on a companion that reports this binding. The companion saves the override in its installation settings. A fresh process reads the saved value unless a higher-priority process setting overrides it. Other class attributes include software defaults, derived values and constants. [Find an MDS software parameter](../reference/mds-environment-registry.md#find-an-mds-software-parameter)

Deprecated aliases such as `GCS_PORT`, `DASHBOARD_PORT`, `GCS_BACKEND`, and
`VENV_PATH` are not active operator settings. Use `MDS_GCS_API_PORT`,
`MDS_DASHBOARD_PORT`, and `MDS_VENV_PATH`.
Raw token environment variables are also not active operator settings. Use
file-based secret references such as `MDS_GIT_AUTH_TOKEN_FILE` and
`MDS_GCS_API_TOKEN_FILE`.
The dashboard no longer consumes `REACT_APP_SERVER_URL`; use browser
auto-detection or the explicit advanced override `REACT_APP_MDS_SERVER_URL`.

Dashboard control:

- `GCS Runtime` is for host runtime mode, controlled GCS update, and restart
  actions.
- **Settings → Ground station** compares an edit or partial profile with the station’s saved configuration. After saving, reopen the setting for readback. The ULog proxy timeout also reports the running value. [Setting review](../reference/mds-environment-registry.md#review-a-ground-station-profile)
- **Settings → Project preset** saves a portable preference for this project. A station can edit and transfer the preset with all aircraft offline. Reopen the preset after a project restore to inspect the desired value.
- **Settings → Fleet nodes** opens the selected companion's local settings. Direct edits and partial profile imports share a comparison. The companion checks the selected hardware identity and settings revision before saving. For documentation cache age and file count, a verified companion also reports the running value. Shared project preferences arrive automatically on startup/reconnect through the receiver configuration; no per-aircraft staging or review is required. [Automatic aircraft preferences](../reference/mds-environment-registry.md#stage-a-preset-for-an-aircraft)
- `POST /api/v1/system/env/fleet/plan` provides a dry-run plan for future
  fleet-wide node-scoped rollout. The project catalog stores portable preferences. Saving reviewed settings to a companion is a single-aircraft operation.

## Effective Precedence

### Host time synchronization

Each GCS and companion uses its Linux host's time service. The installers
preserve the existing daemon and source configuration. On a supported
Debian or Ubuntu systemd host without a time service, prerequisites can
install `systemd-timesyncd`. Use `--skip-ntp` to leave host time setup to the
administrator. SITL containers use their host's clock.

The dashboard and real companion report the OS synchronization state at
startup after a brief wait. The service remains available when synchronization
is unconfirmed, and the OS daemon continues retrying. Check `timedatectl show`
and `timedatectl timesync-status` for timesyncd, or `chronyc tracking` and
`chronyc sources` for chrony. Inspect time-service logs with `journalctl -b
-o short-monotonic -u systemd-timesyncd` or the corresponding chrony unit.

Check DNS, the selected network route and NTP over UDP port 123 when no source
responds. Use the OS's approved site or provider sources. For timesyncd, a
local `timesyncd.conf.d` drop-in can list multiple approved servers in `NTP=`.
Timesyncd tries those sources in turn. `FallbackNTP=` applies only when no
other source list is available. The OS may restore an approximate clock on
boot while accurate synchronization is still pending. [systemd time source configuration](https://www.freedesktop.org/software/systemd/man/latest/timesyncd.conf.html) · [systemd time synchronization](https://www.freedesktop.org/software/systemd/man/latest/systemd-timesyncd.service.html)

Ensure the host clock is credible before a first HTTPS installer download or
clone. For a clock that is substantially wrong, repair source access and
verify the correction during grounded maintenance. Timesyncd can step a large
offset when an accurate source becomes reachable. Keep operator timestamps in
UTC while comparing hosts.

### Python runtime on a node

`src/params.py` preloads `/etc/mds/local.env` into `os.environ` only for keys that
are not already set. That means the effective order is:

1. process environment
2. `/etc/mds/local.env`
3. `deployment/defaults.env`
4. code defaults

### Station address on a companion

Bootstrap enrollment, standalone enrollment and boot status share the same management API address lookup. They use the first available value below.

1. explicit `--gcs-api-url`
2. `MDS_GCS_API_BASE_URL` in process env
3. `MDS_GCS_API_BASE_URL` in `/etc/mds/local.env`
4. `MDS_GCS_IP` and `MDS_GCS_API_PORT` from the environment or local settings. The standard port is `5030`.

The explicit URL option applies to enrollment. Provision the same reachable station host and port on companions in the same network. Native heartbeat and execution callbacks use these host and port settings directly. When management HTTP uses a reverse proxy, supply its base URL as well. MAVLink destinations belong to the MAVLink routing profile.

### Node heartbeat runtime identity

Nodes should send the canonical runtime mode to GCS on heartbeat / announce:

- `runtime_mode=real`
- `runtime_mode=sitl`

GCS now uses that declaration as the primary mixed-mode intake fence. This is
intentional:

- safer than inferring mode from IPs, ports, or container naming
- cheap enough to send on every heartbeat
- operator-visible in heartbeat status and GCS Runtime diagnostics

Heartbeats that omit `runtime_mode` or use non-canonical aliases are rejected.
This is intentional: it prevents SITL/REAL command and telemetry mixing from
being silently accepted.

### Connectivity backend resolution

Companion nodes resolve connectivity ownership in this order:

1. process env `MDS_CONNECTIVITY_BACKEND`
2. `/etc/mds/local.env`
3. `deployment/defaults.env`
4. fallback `none`

When `MDS_CONNECTIVITY_BACKEND=smart-wifi-manager`, these companion-node values
also apply:

- `MDS_SMART_WIFI_MANAGER_MODE`
- `MDS_SMART_WIFI_MANAGER_IMPORT_MODE`
- `MDS_SMART_WIFI_MANAGER_REPO_URL`
- `MDS_SMART_WIFI_MANAGER_REF`
- `MDS_SMART_WIFI_MANAGER_INSTALL_DIR`
- `MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN`
- `MDS_SMART_WIFI_MANAGER_PROFILE_SOURCE`

### GCS backend runtime

`gcs-server/start_gcs_server.sh` sources `/etc/mds/gcs.env` before launching the
backend. Those exported values take precedence over repo fallback defaults in
`deployment/defaults.env` and `src/params.py`.

The dashboard **GCS Runtime** page edits this same host-local configuration.
For a mode change, the operator may either:

1. save the host config and then apply the restart, or
2. use the single **Save + restart** action when draft changes are present.

Both paths schedule the canonical launcher restart. Do not restart random
backend/frontend processes manually as the primary mode-switch workflow.

`git_sync_mds.service` now follows the same host-aware precedence:

1. `/etc/mds/gcs.env`
2. `/etc/mds/local.env`
3. `$HOME/.config/mds/env`

That ordering lets the GCS host follow `/etc/mds/gcs.env` while still letting
real companion nodes use `/etc/mds/local.env` as their canonical runtime
authority. If a host deliberately has both files, `/etc/mds/local.env`
overrides `/etc/mds/gcs.env`.

GCS bootstrap now also installs/reconciles `git_sync_mds.service` after
writing `/etc/mds/gcs.env`, so the service inherits the same precedence model
on a fresh host instead of depending on a later manual install step.

### Overview heartbeat display

Overview receives its heartbeat display windows in the fleet telemetry response's
`display_policy`. `MDS_OVERVIEW_STALE_SEC` sets its stale cue (default 10 seconds);
Available-view retention reuses the effective canonical `MDS_PRESENCE_STALE_SEC`
threshold (default 60 seconds, normalized by the existing presence policy).
The display resolver requires finite positive values and caps the stale cue at
retention. Edit the advanced GCS setting in `/etc/mds/gcs.env` or **Settings**,
then restart GCS; no dashboard rebuild is needed. This is display-only heartbeat
retention, not evidence of fresh telemetry, native armability or flight readiness,
and does not change command admission or the global presence policy.

### GCS command lifecycle state

`MDS_GCS_COMMAND_STATE_DIR` is the single host-local source of truth for
tracked-command restart recovery. It must be an absolute path on persistent
storage outside the repository. When unset, MDS uses
`${XDG_STATE_HOME:-~/.local/state}/mds/gcs-commands/<mode>-<port>` for the
account that owns the GCS process. The mode/port suffix prevents a co-located
SITL GCS and real GCS from sharing one journal accidentally.

The directory contains:

- `commands.sqlite3` plus its SQLite WAL files: command identities,
  idempotency bindings, deadlines, per-target lifecycle evidence, and events
- `callback-capability-key.json`: the versioned mode-`0600` HMAC key that lets
  an already-dispatched node callback remain authentic after a GCS restart
- retained ULogs under `ulog-copies/`, their ownership metadata, and the download-request journal
- fleet software and parameter operation journals when used

Include the original account records when moving retained logs. [Station recovery](station-recovery.md)

Operational rules:

- keep one GCS process as the journal writer; this is restart durability, not
  a multi-writer/distributed queue
- never place the directory or callback key in git, an image, or a shared
  fleet configuration package
- back up or migrate the complete directory while the GCS is stopped; do not
  copy only the database or only the key
- preserve ownership and mode `0700` on the directory and `0600` on the key
- if the directory/key is missing or corrupt, startup fails closed rather than
  silently rotating callback authority and losing command correlation

At startup, commands durably known to be before the dispatch boundary become
terminal interrupted failures. Commands at or after that boundary are never
replayed automatically; targets without persisted delivery evidence become
`delivery_unknown` and retain their original command ID, deadline, and callback
authority for reconciliation.

### GCS auth runtime

Dashboard/API auth flags are host-local and belong in `/etc/mds/gcs.env`:

- `MDS_AUTH_ENABLED`
- `MDS_API_AUTH_ENABLED`
- `MDS_AUTH_USERS_FILE`
- `MDS_API_TOKENS_FILE`
- `MDS_AUTH_SESSION_SECRET_FILE`
- `MDS_AUTH_CSRF_SECRET_FILE`
- `MDS_AUTH_SESSION_TTL_HOURS`
- `MDS_AUTH_SECURE_COOKIES`
- `MDS_AUTH_CSRF_ENABLED`

Older station files may also hold reserved authentication network settings.
These values remain for compatibility. Manage network restrictions and proxy
trust at the deployment boundary.

The referenced files under `/etc/mds/auth` are not git-tracked. See
[GCS Auth Guide](gcs-auth.md) for bootstrap, UI management, token, and recovery
workflows.

`MDS_REPO_URL` in `/etc/mds/gcs.env` and `/etc/mds/local.env` is the canonical
runtime repo authority for that host. The checkout remote (`git remote get-url
origin`) is derived state and must be reconciled to match the configured
runtime repo URL; it is not a second source of truth.

## What Not To Do

Do not use `src/params.py` as the normal place to store:

- a node’s hardware ID
- a deployment-specific GCS IP
- the default repo URL or default branch for a customer fleet
- a fleet connectivity backend or Wi-Fi profile source
- customer-specific host secrets or token file paths
- command journals or callback capability keys
- day-2 operational runtime changes

The following retired markers are no longer read by the active runtime path:

- `.hwID`
- `real.mode`
- `MDS_SIM_MODE`

Do not expect Fleet Enrollment to rewrite swarm topology automatically.

- enrollment updates `config.json`
- swarm relationships still live in `swarm.json`

## Recommended Operator Workflow

### Real hardware

1. bootstrap the GCS host and write `/etc/mds/gcs.env`
2. bootstrap each node and write `/etc/mds/local.env`
3. use Fleet Enrollment to add real nodes into `config.json`
4. manage swarm relationships through `swarm.json` or the GCS swarm UI/APIs
5. commit repo-wide repo/branch/network default changes in `deployment/defaults.env`
6. for Fleet Ops Wi-Fi rollout, install an approved baseline at the active GCS
   location and use dry-run/apply for selected drones. [Fleet baseline locations](../features/fleet-sidecar-profiles.md#fleet-baseline-locations)
7. keep private read credentials in local secret files; do not put them in git

### SITL

1. use `config_sitl.json` and `swarm_sitl.json`
2. export `MDS_REPO_URL`, `MDS_BRANCH`, and optional auth env vars before launch when needed
3. use `deployment/defaults.env` for repo-wide defaults and process env for temporary overrides
4. avoid editing `src/params.py` just to point SITL at a different repo or branch
5. keep `MDS_MODE=sitl` in the SITL runtime so git sync skips real-node systemd
   unit reconciliation and reports that step as `skipped`, not failed

## Practical Rule

If the change is:

- host-specific -> `/etc/mds/gcs.env`, `/etc/mds/local.env`, or `/etc/mds/node_identity.json`
- fleet/swarm membership -> `config*.json` / `swarm*.json`
- repo-wide deployment defaults -> `deployment/defaults.env`
- repo-owned optional connectivity profile -> `deployment/connectivity/smart-wifi-manager/profile.json`
- runtime policy -> typed settings / code defaults (`src/params.py` remains the transition shim until the typed settings rollout is complete)

For Smart Wi-Fi Manager specifically:

- tool version/channel intent belongs in `deployment/defaults.env`
- tool configuration intent belongs in `deployment/connectivity/smart-wifi-manager/profile.json`
- host-specific exceptions belong in `/etc/mds/local.env`

For the fleet-scale propagation model and operator rules, see
[Fleet Sync And Secrets](fleet-sync-and-secrets.md).

### Ground station transport preferences

Use **Settings → Project preset → Ground station preferences**. The **Station
links** group contains software-status refresh plus Advanced telemetry timeouts,
HTTP fallback refresh, routine/recovery request limits, command-preparation
capacity and fleet deadlines. Searching by label, environment key or `Params.*`
finds an Advanced row directly. Existing rates, capacities and deadlines are
unchanged until an explicit edit is saved and the GCS restarted.

The project database owns explicit choices; JSON profiles and project ZIPs
carry them. The serving GCS resolves one snapshot before constructing its
telemetry observer, request pools and command-submission lanes. Save does not
reconfigure an active worker. Running readback remains at its actual value
until **Restart GCS** loads the saved preferences. The restart check covers all
station preferences, including clearing an override.

With **Inherited** selected, an existing deployment environment value is used,
then the release registry default. The editor shows that station's inherited
value separately from the release default. Old deployment values remain startup
fallbacks; use the project preset for new edits, rather than a second editable
copy in Ground station installation settings. Inherited installation values
are not exported as project overrides: to carry one to a new station, uncheck
Inherited and explicitly save it. Invalid inherited values log a key-only
warning and use the release default. Invalid project values are rejected.

Telemetry refresh controls the sequential HTTP fallback, not the native node's
WebSocket emission rate. Stream silence resumes HTTP acquisition; it does not
change Smart Swarm motion freshness or PX4 policy. Routine and recovery pools
stay separate. Commands retain their existing delivery/replay rules.

Older GCS environment JSON exports (version 1) can be imported into **Project
preset → Ground station preferences**. The review offers only the portable
preferences supported by this release and counts other fields as skipped; no
credentials, addresses or host paths are copied into a project. The saved
profile uses version 2. For a mixed older file, import the same file under
**Ground station** for its installation settings; that review counts the moved
project preferences and directs you to their owning preset. The two reviews
save independently, and neither changes the other owner's data. The original
file stays intact. Unsupported future profile versions remain rejected.

### Precision Move aircraft policy

Precision Move values are aircraft settings. Open **Settings → Fleet nodes** or
apply the selected project's **Aircraft preferences** preset. The shared
editor shows the saved local value and the verified serving value separately;
changes require the companion service restart already reported by the native
settings workflow. The station's Precision Move policy endpoint remains a
useful default for a jog dialog when no aircraft is selected, but it does not
certify a particular aircraft's running policy. When a target is selected,
Fleet Nodes readback is authoritative and identity-bound.

The native candidate validator keeps related values coherent: default speed
cannot exceed maximum speed, vertical speed cannot exceed maximum speed, the
default position tolerance cannot be below its minimum, and the default timeout
cannot exceed its maximum. Invalid grouped edits are rejected before the local
settings file changes. The companion runner reads these same registered
`MDS_PRECISION_MOVE_*` keys at startup. The 0.3 m default airborne threshold is
relative to the reported home/local telemetry; this setting does not require a
rangefinder.
