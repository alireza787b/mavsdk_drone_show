# Mission Config

Open **Mission Config** in the sidebar. It opens the station’s current aircraft roster. The REAL and SITL modes keep separate settings.

![Mission Config with one station roster](../assets/operator-workspaces/project-setup-library.png)

## First use

A freshly initialized REAL station opens an empty saved roster. Choose **Add aircraft** or open **Backup → Choose backup ZIP**. A fresh SITL station opens **Public Demo** with five definitions, a five-slot Skybrush show and one shared Custom Show path ready to preview. The installer can also restore a project before the dashboard starts. Fresh installation publishes that project’s Standard and Custom Show choices into the external station store, including explicit empty choices when no design is supplied. Ordinary reinstall preserves the installed choices. [First station project](gcs-setup.md#first-station-project)

![First opening of Mission Config on a REAL station with an empty roster and the Add aircraft and Backup controls](../assets/operator-workspaces/project-fresh-real.png)

On an existing installation without a current project, choose **Use station setup** to review the installed fleet, formation and origin. If the station has additional fields, inspect their names and include them. Confirm **Use station setup**. A station can also start from a compatible project ZIP using **Restore backup**. If an older installation contains several saved setups, select the one that belongs to this station once. The earlier records remain recoverable.

## Define an aircraft

Open an aircraft by callsign or hardware ID. **⋯**, right-click, a long press or **Shift+F10** opens the same row menu. Choose **Edit aircraft** for details, **Change hardware ID** to review a correction or **Remove aircraft** to check dependencies. Save pending edits before opening another workspace. **Smart Swarm flight controls** opens the aircraft in that workspace without sending a command or replacing the saved recipients.

1. Select an aircraft row. **Identity** contains the hardware ID, show slot and callsign. **Connection** contains the aircraft’s planned address, optional MAVLink system ID and serial settings. Enter a host name or an IP address. Under **Serial port**, select a device preset, choose **Custom device…** to enter a device such as `/dev/ttyUSB0` or `COM9`, or select **SITL / none** to clear the device. **Additional fields** holds your own values.
2. Edit the fields and choose **Save**. To create an offline definition, choose **Add aircraft**, enter its identity and connection, and choose **Save aircraft**. Find it again through aircraft search. **Remove aircraft** reviews its slot and dependent records before saving.
3. Open **Origin**. Choose **Coordinates** for a surveyed point or **Station show** to use a disarmed aircraft standing at its assigned launch mark. Review the position and choose **Save origin**. The project keeps the measuring aircraft, slot and sample time. Open **Station settings → Origin** to change the active GCS origin. [Origin sources and requirements](../features/origin-system.md#saving-a-portable-project-origin)

To correct a planned hardware ID, use the pencil beside **Hardware ID**. Enter the ID reported by the intended aircraft and confirm the displayed old and new IDs. The full roster is checked, including offline aircraft. The saved formation uses the new ID and the show slot keeps its assignment. A recorded origin measurement keeps its original aircraft ID. Review the physical pairing separately in **Enrollment**.

![Expanded H2 with labeled groups](../assets/operator-workspaces/project-setup-saved.png)

<details>
<summary>Show origin and hardware ID screenshots</summary>

![A grounded synthetic H2 supplies a position for show slot P2. The launch offsets are available under Station fix.](../assets/operator-workspaces/project-origin-station-show.png)

![The ID confirmation shows H2 changing to H22. The aircraft keeps show slot P2 and the earlier origin measurement stays attributed to H2.](../assets/operator-workspaces/project-hardware-id-review.png)

</details>

If another editor saved first, **Review changes** keeps the draft available for comparison. Project revisions and their content hashes live in the mode-specific SQLite catalog. Referenced objects live in its asset store. Software updates continue to use Git.

The ground station address comes from companion bootstrap and installation settings. If an older definition contains a GCS address, expand **Legacy GCS address** to inspect it. Ordinary edits and project backups preserve the historical value. The destination station keeps its own connection settings when it restores a project.

## Connect detected hardware

Open **Enrollment** from an aircraft’s menu or expanded row to review its detected hardware. If it has yet to appear, the page shows which hardware ID it is waiting for. For an existing planned aircraft, **Link aircraft** reuses its slot and transport settings. For an unplanned new aircraft, **Enroll aircraft** saves the station enrollment and adds a definition to the current project when both writes succeed. The operator enters the details once.

In Enrollment, choose **⋯ → Review aircraft** to check the candidate. Confirm the node UUID and runtime under **Identification & network** when several boards report the same hardware ID. The menu offers the available enrollment, recovery, replacement, ignore or rejection reviews. Each decision still needs confirmation. If the candidate changes during review, inspect the current board again.

Enrollment fills in a single reported address or a unique match to the saved address. Expand **Control address · Change** to inspect it. When there are several choices and no match, select the LAN or VPN address this station should use. For a new aircraft, the selected address becomes its project address. An existing aircraft keeps its planned project address. If this station needs a different address, Enrollment saves the local choice. To change the portable address too, edit the aircraft in Mission Config. Observed interfaces and physical bindings stay with the installation.

An exported backup address is a hint. Review the intended aircraft in
**Enrollment → Manage addresses** to approve it on the receiving station.
[Aircraft connections](fleet-ops.md#aircraft-connections)

An enrolled aircraft appears in the review queue when its latest verified interface report omits its saved IPv4 address. Open **Review address**, select a reported LAN or VPN interface, and choose **Save address**. You can also keep the saved address or enter a custom one. Saving updates this station’s address for the aircraft. If another aircraft owns the address, review that aircraft first. A saved hostname or IPv6 address stays outside this IPv4 comparison.

![Reviewing the saved address and the new LAN address for Drone 18](../assets/operator-workspaces/enrollment-changed-address.png)

![Choosing between the reported LAN and VPN addresses for one aircraft](../assets/operator-workspaces/enrollment-addresses.png)

Select a detected aircraft to see its silhouette and slot. **Suggested slot** comes from the aircraft report. **Project slot** and **Station slot** identify where the displayed assignment is saved. On a phone, **Aircraft list** returns to the queue. Open **Filters** for history or another runtime view.

On a SQLite station, **Enroll aircraft** and **Recover aircraft** save the fleet change and its decision receipt together. If the reply is interrupted, choose **Check save**. You can reload the same browser tab first. A recorded decision opens the aircraft for review. If the station has no receipt, **Retry save** repeats the original decision when the aircraft and reviewed settings still match. **Review aircraft** opens the current setup. Closing the tab ends browser-side recovery. An older or file-backed station requires checking the roster manually after an interrupted reply.

After reinstalling a companion, review its new UUID and control address and choose **Recover aircraft** for the existing hardware ID. The recovered companion keeps the station slot. The previous enrollment appears as **Superseded** in the same runtime mode. Once enrolled, the replacement automatically receives the current project's shared aircraft preferences with its verified configuration. Machine identity, credentials and explicit board-local overrides stay with their installation.

The registry retains the station’s physical identity decision. If the project changed during enrollment, reopen the accepted aircraft and choose **Save aircraft definition** after review. Conflicting slots or addresses require a correction in Mission Config. For a replacement, review any project references to the previous aircraft before changing its definition. The current device report belongs in Fleet Ops. [Enrollment and bootstrap](mds-init-setup.md)

## Export or restore

1. In Mission Config open **Backup → Export backup** to save the current project ZIP.
2. On the destination station choose **Backup → Choose backup ZIP**. Review the file, aircraft count and the setup it will replace. Choose **Restore**. A brief confirmation names the project that opened. Cancelling the review keeps the current setup.
3. To undo a restore, open **Backup → Restore previous setup** and confirm. If the network drops during restore, **Check saved setup** checks the original receipt and selection. Reopen Mission Config to see the station’s current roster.

After a restore, open **Design / Setup** in **Drone Show** or **Custom Show** to review that saved design. In **Station copy**, compare the project and station, then choose **Install on station** to change what **Operate** shows on this GCS. Each format has its own previous copy to restore. [Standard show walkthrough](../features/drone-show.md#save-or-restore-a-standard-project-show) · [Custom Show walkthrough](../features/drone-show.md#save-or-transfer-a-custom-path)

![Reviewed backup replacement](../assets/operator-workspaces/project-setup-import.png)

The restore review labels the scope **Ground station project**. **Aircraft definitions** counts the saved records. **Aircraft readback · Unverified** identifies the limit of this review.

If the backup includes authored PX4 parameter profiles, the restore review shows their count. Open **PX4 Params → Profiles** on the destination to inspect the restored collection. [Transfer a single profile](px4-parameter-operator.md#save-or-transfer-a-project-profile)

This ZIP includes the current aircraft, formation, origin, additional fields, referenced attachments and both saved show designs. The restore review names the Skybrush show and its slot count, and the Custom Show CSV and its sample count. The original Custom CSV and both preview images travel with the project. The browser accepts up to 256 MiB for both the archive and its expanded objects. For a larger ZIP or expanded project, follow [Transfer a large project](#transfer-a-large-project). For a single saved Swarm Trajectory, the review shows its name and waypoint count. For multiple routes, it shows the route count. The ZIP carries each saved route and its attached files, including its layout if present. Older drafts and autosaves kept only in the planner browser stay on that browser. When a project contains a Settings preset, the review shows its override count or **Software defaults**. After restoring, open **Fleet → Settings → Project preset** to see the saved aircraft preferences. For the settings alone, use [individual preset transfer](../reference/mds-environment-registry.md#transfer-a-project-settings-preset). For enrolled devices, account-owned logs and pending receiver assignments, follow [station recovery](station-recovery.md). [Show save and preview](../features/drone-show.md#save-or-restore-a-standard-project-show)

![Mission Config restore review with both shows and the saved Swarm Trajectory name and waypoint count](../assets/operator-workspaces/project-show-restore-review.png)


### Transfer a large project

Use the station terminal when Mission Config reports the 256 MiB browser limit. The project format accepts up to 1 GiB of referenced objects in total, with a maximum of 256 MiB per object and a 1 MiB manifest. Allow space for the ZIP on the source and for the ZIP and its imported objects on the destination.

Run these commands in the installed MDS checkout with the GCS service account and its Python environment. Use the station's configured `MDS_DATA_ROOT`, or pass `--data-root /absolute/path` for its external data directory. Choose the correct mode on each station. This example uses REAL.

1. **Export on the source station.** Choose a new ZIP filename. The command exports the current project, checks the objects as it writes and prints the snapshot digest.

   ```bash
   python tools/mds_station_data.py project-export --mode real --output team-project.zip
   ```

2. **Copy and review on the destination station.** Transfer the ZIP through your usual file-transfer channel. On the destination, write a review receipt and open it before restoring. Check the backup name, aircraft count, `current_project`, mode and `source_snapshot_digest`. The digest should match the source station's export. To verify a file on its own, omit `--mode`.

   ```bash
   python tools/mds_station_data.py project-verify --mode real --bundle team-project.zip --json > team-review.json
   cat team-review.json
   ```

3. **Restore the reviewed copy.** Use the receipt from step 2. Mission Config opens the restored design. The previous project remains available under **Backup → Restore previous setup**. Physical enrollment and installed aircraft packages are managed separately.

   ```bash
   python tools/mds_station_data.py project-restore --mode real --bundle team-project.zip --review team-review.json
   ```

If the reply was lost, rerun step 3 with the same ZIP and receipt. If the ZIP or destination changed, inspect the current project and repeat the review before deciding to restore. For an empty replacement host, the installer accepts the project directly. [First station project](gcs-setup.md#first-station-project)

### Active station edits

Tap the station row to expand slot, link and software details. Open **⋯ → Edit aircraft** and choose **Update draft** to stage your changes. **Replace aircraft** opens Enrollment for an offline aircraft or one with unknown presence. **Remove aircraft** asks for confirmation before modifying the draft.

**Save station changes** in the station tools at `/mission-config?station=1` updates the active GCS fleet. Design Swarm’s **Apply plan** updates the active formation. On a station prepared for SQLite both saves go to its external station database. Existing file-based installations use their configured station files. [Station storage and rollback](runtime-config-sources.md#active-fleet-and-formation) · [Station file format](config-json-format.md)

The station editor keeps your aircraft edits during background refreshes. If two editors change the same field, review the latest fleet before saving. For API clients, `GET /api/v1/config/fleet` returns the fleet’s ETag. Send that tag in `If-Match` on the fleet PUT to detect a conflicting save. HTTP 412 means the active fleet changed since the reviewed read.
