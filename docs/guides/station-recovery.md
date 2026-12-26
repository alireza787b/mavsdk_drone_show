# Recover a ground station

Use a protected station backup to recover projects, aircraft pairings, settings,
accounts, history and retained logs on a replacement host. Save **both the
backup and its recovery key**. A project ZIP from Mission Config transfers a
design; it does not replace a station backup.

Previous: [Install a ground station](gcs-setup.md)

## Save a backup

1. **On the original GCS**, sign in as an administrator and open
   **Fleet Ops → Maintenance → Backup & restore**. Review the backup locations
   and any data listed for separate
   protection. Wait until fleet work is finished and a brief restart is safe.
2. Select **Back up station**. The station restarts while the worker captures
   consistent data, then verifies and encrypts the snapshot.
3. When **Backup ready** appears, choose **Save backup** and **Save recovery
   key**. Keep the two downloads in separate protected locations. If a download
   is interrupted, retry it from the completed receipt.

![Backup ready with separate backup and recovery-key downloads](../images/mds6-modernization/station-backup-downloads.png)

## Restore on the replacement

1. Keep the replacement isolated from the aircraft. Install the **same MDS
   software revision** and its dependencies using the [GCS setup](gcs-setup.md).
   Protected recovery needs a managed systemd installation, its recovery worker
   and the age tools supplied by setup.
2. **On the replacement**, open **Fleet Ops → Maintenance → Backup & restore**.
   Choose **Restore backup**, select
   the `.tar.age` backup and choose its saved recovery-key file. Wait for the
   checksum, archive and database checks to finish. A wrong key must be corrected
   before a restore can proceed.
3. Read the verified restore summary. Stop the original station before applying
   the replacement. Confirm **Restore & restart**. The worker keeps the previous
   files and verifies the restarted service. Sign in with the restored account.

![Verified restore confirmation and restart action](../images/mds6-modernization/station-restore-confirmation.png)

## Check before reconnecting aircraft

Open **Mission Config** and check a known project and asset. Check enrolled
identities, settings, accounts and history; download a retained log. REAL and
SITL histories return to their respective modes. The replacement keeps its
installation bindings, selected mode and connection/sign-in policy.

If the GCS address changed, update the companions' reachable station endpoint
and verify actual reconnect. A restored roster does not prove connectivity.
Only one station should control the fleet during cutover.

The archive does not install compatible software or OS dependencies, rebuild
VPN/TLS access, or recreate uncollected aircraft-local profiles and credentials.
Protect those separately. The backup page's inclusion summary shows what was
captured and what needs separate handling.

## Interrupted or failed restore

Cancel an unapplied staged restore from the page. If a restore fails after
application, keep the replacement isolated and review its reported rollback
state before retrying. Do not route aircraft to an unverified replacement.
[Installed recovery helper, rollback and offline recovery](station-recovery-reference.md)

## Detailed recovery reference

[Offline inventories and restored-state checks](station-recovery-reference.md)
· [Project ZIP transfer](project-setup.md#export-or-restore)
· [Companion configuration recovery](mds-init-setup.md#recover-a-managed-configuration)

<a id="back-up-and-restore-from-maintenance"></a>
<a id="before-an-offline-backup"></a>
<a id="recover-connectivity-records"></a>
<a id="recover-installed-shows"></a>
<a id="recover-installed-hover"></a>
<a id="recover-generated-trajectory-workspaces"></a>
<a id="recover-space-from-older-show-installations"></a>
<a id="restore-and-verify"></a>

Existing detailed recovery links continue in the
[station recovery reference](station-recovery-reference.md).

Next: [Enrollment](mds-init-setup.md) · [Documentation](../README.md)
