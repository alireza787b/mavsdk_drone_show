# Recover a ground station

Use a **project ZIP** to take a design to another station. Use a **private station backup** to replace the host and keep its active roster, pending settings assignments, accounts and retained logs. A project ZIP can be exported independently from Mission Config. [Project transfer](project-setup.md#export-or-restore)

## Back up and restore from Maintenance

Open **Maintenance** and sign in with a GCS administrator account. Protected station recovery is available on managed systemd installations with the recovery worker, system Python 3.10 or later and the `age` tools. The page lists the station's effective backup locations and any data that needs separate protection. Resolve missing locations before backing up. Keep a reproducible installation of the same software revision and the site's operating-system, TLS, VPN and companion recovery material.

1. Select **Back up station** when the fleet is idle and a brief station restart is safe. The installed service stops while it copies the consistent data. It starts again before verification and encryption of the snapshot.
2. Choose **Save backup** and **Save recovery key** from the completed receipt. Keep the two files in separate protected locations. The saved key records the archive checksum. The same key remains downloadable from the receipt, so retry that download if its response is interrupted.
3. Keep the replacement isolated from the fleet. Install the same software revision there. Choose **Restore backup**, select the `.tar.age` backup, then choose **Choose recovery key** and select its saved key. The worker checks the checksum, authenticates the archive and validates its staged files and SQLite databases while the current station is running. Cancel an unapplied restore to discard its staged files.
4. Read the isolation and restart confirmation before applying the verified restore. The worker stops the station, keeps the previous files, selects the staged files, maps service-account ownership and verifies the restarted service. Sign in with the restored operator account and perform the checks below before changing the site's fleet routing.

![Backup ready with separate Save backup and Save recovery key buttons](../images/mds6-modernization/station-backup-downloads.png)

*Save both files while the original station is available.*

![Verified restore confirmation with Cancel and Restore & restart actions](../images/mds6-modernization/station-restore-confirmation.png)

*Keep the original station stopped before confirming the replacement restart.*

The archive keeps the original installation settings. A restore imports the project-owned GCS settings and protected credentials from the archive and keeps the receiving station's installation bindings, dashboard connection and sign-in policy. REAL and SITL command histories and retained logs return to their respective modes. The replacement keeps its selected runtime mode. Use separate directories for the REAL and SITL command histories. If an earlier backup format is reported as unsupported, capture a new backup with the software installed on the replacement.

On a freshly installed replacement, you can stage and apply a verified backup before opening the dashboard. Use the root-owned recovery helper installed by the GCS service setup. An identity without the saved checksum comment needs a trusted checksum from the original capture receipt via `--sha256`.

```bash
sudo /usr/bin/python3 -IS /usr/local/lib/mds/station-recovery/tools/mds_station_recovery.py \
  restore --archive /path/to/backup.tar.age --identity /path/to/recovery-key.txt
```

If the startup guard reports an interrupted swap, review the station and let the installed helper restore its previous files.

```bash
sudo /usr/bin/python3 -IS /usr/local/lib/mds/station-recovery/tools/mds_station_recovery.py rollback
```

## Before an offline backup

1. Record the installed software revision, service account and IDs, enabled services, mode, API port, logical paths, mounts and overrides. Record these for each GCS instance hosted on the machine. Keep a reproducible copy of the software and dependency versions.
2. Finish active file transfers and enrollment reviews. Record a known project, asset checksum, enrolled device identity, pending assignment revision, and one retained log checksum and expiry. Use records the original operator can read. A partially retrieved log can still depend on the aircraft and its expiry.
3. Stop the GCS and other processes that write the paths below. Keep the source stopped while taking the backup. Use the site's offline filesystem backup or coordinated volume snapshot to capture the whole set at the same instant, including the SQLite journals and keys. Include the backing storage behind mounts and symlinks. Preserve permissions, owners, ACLs and extended attributes.
4. Keep the backup private and encrypted. Verify the archive against a trusted checksum or the backup system's authenticated manifest before restoring it.

| Include | How to locate it |
| --- | --- |
| Both mode stores, active rosters, project history, settings assignments and assets | The whole effective `MDS_DATA_ROOT`, including `real` and `sitl`. A project ZIP carries the saved preset. Its assignment to one enrolled receiver lives in the station catalog. |
| Enrollment registry, event and action history, session logs | Effective `MDS_GCS_RUNTIME_DIR`, `MDS_LOG_DIR` and any `MDS_AGENT_ACTION_RUN_DB` override. Managed installations usually put the shared runtime under the data root. Older installations may mount `runtime_data` in the checkout. |
| Retained ULogs, download receipts, command journal and callback key | The **whole** `MDS_GCS_COMMAND_STATE_DIR` for each instance. Its default is `${XDG_STATE_HOME:-~/.local/state}/mds/gcs-commands/<mode>-<port>` under the service account. This can be on a different volume from the data root. |
| Host settings, identities and access | The GCS system environment file, its `MDS_DASHBOARD_ENV_FILE`, the files bound by `MDS_AUTH_USERS_FILE`, `MDS_API_TOKENS_FILE`, `MDS_AUTH_SESSION_SECRET_FILE` and `MDS_AUTH_CSRF_SECRET_FILE`, and any separately provisioned credentials. Preserve original user records for account-owned ULogs. A newly created account with the same name has a different identity. |
| Site-specific feature data | Check `shapes/` and `shapes_sitl/` for installed shows, custom paths and previews, generated trajectory packages and planner sessions. Resolve any shared SITL trajectory mount. Follow `MDS_QUICKSCOUT_DB_PATH` and `MDS_AGENT_ASSISTANT_HISTORY_FILE`. Fresh managed stations bind both under the external runtime. With a key absent on an older station, its history defaults to the checkout’s `runtime_data`. [History locations and relocation](runtime-config-sources.md#quickscout-and-simurgh-history) Include the actual writable targets in use. |
| Deployment and connectivity | Keep the local service definitions and drop-ins, installer state, reverse proxy and TLS configuration, and network, VPN or Git credential references. Follow the provider's recovery procedure for machine-bound credentials. Record any new enrollment the replacement will need. |

Keep the station software-update SQLite receipt (`station-software-*.sqlite3`) with its existing protected runtime/state directory and source-checkout binding. This receipt retains the installation's verified update and previous/current shipped-default references. A portable project can include the source defaults reference for its saved Settings preset. Restore installation update authority through protected recovery. [Compare settings and software defaults](../reference/mds-environment-registry.md#compare-settings-without-changing-either-source)

### Recover connectivity records

For managed storage, include the whole directory bound by
`MDS_FLEET_SIDECAR_DIR` in the same stopped, private station snapshot. Fresh
installations place it under `MDS_DATA_ROOT`. If it lives elsewhere, include
that location and its binding in the backup. Preserve both baseline and both
policy files, including records that represent empty choices. On a
checkout-backed station, include the effective baseline files and the
`data/fleet-sidecar-policy/` directory. After restore, open **Fleet Ops** and
compare the baseline hashes and saved station policies with the source.
[Baseline locations](../features/fleet-sidecar-profiles.md#fleet-baseline-locations) ·
[Move a checkout-backed station](runtime-config-sources.md#fleet-ops-sidecar-storage)

Each companion owns its installed profile, service settings and secrets.
Resolve its actual Smart Wi-Fi Manager configuration and MAVLink Router
configuration paths, along with `/etc/mds/local.env` and any referenced
credentials. Review absolute paths when restoring to a different layout.
Restore secret files with their original access restrictions or provision new
credentials through the receiving installation. Verify the destination can read
the binding before reconnecting it. **Mission Config → Backup** transfers the
project and its assets. Connectivity records and credentials travel through
this protected recovery workflow.

## Recover installed shows

Include the mode’s project catalog and its entire asset root in the same stopped snapshot. The catalog selects the current and previous packages under `assets/station-custom-show/`. Each package holds the CSV and its available previews. Before the first reviewed installation, the station reads its legacy shapes directory. Include that directory when backing up an existing installation. A project ZIP transfers the editable design. The receiving station chooses which copy to install.

For standard Skybrush shows, include `assets/station-skybrush-show/` under the same mode’s asset root. Each installed generation holds its raw and processed slot files, plots and any saved measurements and source ZIP. An upgraded station can still be reading its original `shapes/swarm/` or `shapes_sitl/swarm/` directory before its first explicit installation. Include the active legacy directory in the snapshot.

With the replacement offline, open **Design / Setup → Station copy** in each show workspace. Compare the installed filename, slot count where applicable, and time. Open **Operate** and check a known plot. If a selected package fails verification, stop the GCS and recover the verified catalog and assets together. For a software downgrade across a catalog schema upgrade, restore the older release’s pre-upgrade station snapshot.

### Recover installed Hover

Fresh managed stations receive the release Hover path outside Git. Existing
stations keep their current state until its effective CSV is reviewed. Before
replacing an older checkout, preserve its actual Hover file, including any
`hover_test_csv_file_name` override. Compare private per-aircraft overrides before
choosing a shared station copy. Run these commands as the station service account
from the qualified software checkout, with `ROOT` set to the external data root
and `MODE` to `real` or `sitl`.

```bash
venv/bin/python tools/mds_station_data.py hover --mode "$MODE" --data-root "$ROOT"
venv/bin/python tools/mds_station_data.py hover --mode "$MODE" --data-root "$ROOT" \
  --source /absolute/path/to/the-existing-hover.csv > /private/hover-review.json
```

Read that JSON review and check the source filename and complete hash, then
install exactly that file. Keep the original file for a software downgrade.

```bash
venv/bin/python tools/mds_station_data.py hover --mode "$MODE" --data-root "$ROOT" \
  --apply-review /private/hover-review.json
```

The report shows current/previous objects, revision and `station_revision`.
A retry returns the verified current selection without another revision. If the
source or a different selection changed, review again. To restore the previous
copy, inspect the current report, put its `station_revision` into `TOKEN`, and run:

```bash
venv/bin/python tools/mds_station_data.py hover --mode "$MODE" --data-root "$ROOT" \
  --rollback "$TOKEN"
```

The private station backup includes the mode catalog and the entire asset root,
including both Hover objects. Restore those together. Project ZIP restore
preserves an existing station's installed Hover choice; a new station uses the
release default. For downgrade across schema 13, recover the matching older
release and its pre-upgrade station snapshot.

### Recover generated trajectory workspaces

A managed station keeps its working Swarm Trajectory files under
`MDS_DATA_ROOT/<mode>/swarm_trajectory`. Include that directory, its mode catalog
and the whole object store in the same private snapshot. Capture an old station's
actual REAL workspace and configured SITL shared mount independently before
replacing its checkout. Preserve its authored routes through the normal project
backup too.

With all source/destination writers stopped, review the exact old directory.
Set `ROOT` and `MODE` as above, and use the actual absolute source path:

```bash
venv/bin/python tools/mds_station_data.py trajectory-workspace \
  --mode "$MODE" --data-root "$ROOT" --source /absolute/old/swarm_trajectory
```

Inspect the returned inventory, put its `review` digest into `TOKEN`, and copy:

```bash
venv/bin/python tools/mds_station_data.py trajectory-workspace \
  --mode "$MODE" --data-root "$ROOT" --source /absolute/old/swarm_trajectory \
  --apply-review "$TOKEN" --services-stopped
```

The command retains source files and verifies any reusable session against its
formation, inputs and complete outputs before selecting it. A stale package is
preserved as source data and reports `requires_processing`; use **Process** in
the existing workspace before dispatch. A publication recovery directory must
be reconciled before migration or dispatch. Preserve an ambiguous copy rather
than deleting it. For downgrade across schema 14, restore the matching older
release and its pre-upgrade station snapshot.

### Recover space from older show installations

1. Stop all GCS instances and other processes using the mode’s files. Take and verify the private station backup described above. Run the following commands as the station service account. Set `ROOT` to its absolute MDS data root and `MODE` to `real` or `sitl`.
2. Review the current installation, previous installation and reclaimable generations for each format. Each mode needs its own installed-show directories. The command matches old copies against saved project revisions or their original station metadata and checks the file contents.

   ```bash
   python tools/mds_station_data.py show-storage --mode "$MODE" --data-root "$ROOT"
   ```

3. Check `reclaimable_bytes` and the entries marked `reclaimable`. The count measures file contents. Filesystem allocation and snapshots can affect the space returned to the volume. Copy the report’s `review_token` into `TOKEN` and apply it to the same stopped mode.

   ```bash
   python tools/mds_station_data.py show-storage --mode "$MODE" --data-root "$ROOT" \
     --reclaim "$TOKEN" --services-stopped
   ```

4. Run the review command once more. Check the remaining generations and any `skipped` entries. Then restart the GCS and open the installed show. Its previous copy remains available under **Station copy**. Project revision history, backups and the other mode are separate from this cleanup.

If a review expires, inspect the new report before applying it. If a retained copy fails verification, recover the matching catalog and assets from the verified backup. An interrupted removal can leave a `.reclaim-…` directory under the format’s storage root. The command lists it under `skipped` for offline inspection.

## Restore and verify

Catalog schema 15 retains the effective configuration digest with an assignment.
Keep the catalog and its receiver projection objects in the same backup. For a
downgrade across schema 15, restore the older release and its pre-upgrade station
snapshot.

1. Keep the replacement isolated from the fleet. Provision the same supported MDS revision, runtime dependencies and service account. Restore the verified station backup into an empty destination, including its original file ownership and effective path bindings. The service home, port and mount paths determine which stores open. Linux user and group IDs determine who can access those stores.
2. With writers still stopped, compare the restored file inventory and checksums to the backup and run a SQLite integrity check on the restored databases. If the runtime account has different numeric IDs, use the backup inventory to map its old ownership to its new IDs on the recovered files and directories. Check any named ACL entries too. Preserve root-owned files, other owners and private modes. As the destination service account, verify access to the private auth records and signing keys, and write access to each SQLite file and its parent directory. An unrelated local account should still be unable to read the credentials.
3. Run the normal installer configuration against the restored system environment and start **one** GCS instance. An unattended rerun uses its installed auth settings unless explicitly overridden. The bootstrap option `--restore-bundle` imports a portable project on first install. A whole-station replacement already has its project and active databases.
4. Sign in as the original operator. Open the saved project and verify a known asset, both enrolled identities where applicable, the pending assignment and its exact revision. Download a retained log with the aircraft offline and verify its checksum. Check a second account's access, machine authentication, effective station settings and the expected histories. Account-owned copies retain their original expiry.
5. For cutover, stop the source and verify only the intended instance is reachable. If rolling back before accepting changes, stop the replacement, restore the previous routing and restart the original station. If the replacement accepted new writes, preserve it and reconcile those records before switching back. Returning to the older snapshot discards intervening edits.

Restoring the GCS recovers its side of enrollment. Each companion still owns its local identity and credential. Test a real reconnect and any replacement VPN or TLS identity before declaring a host migration complete. [Enrollment and bootstrap](mds-init-setup.md) · [Storage and runtime ownership](runtime-config-sources.md)

A same-scope protected restore retains companion pairings. A reviewed portable
project selection does not authorize or change a companion's installation. If
an enrolled companion should change project or station, use the reviewed
Enrollment recovery and stopped companion maintenance path. [Recover a managed
configuration](mds-init-setup.md#recover-a-managed-configuration)
