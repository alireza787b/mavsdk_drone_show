# PX4 Parameters: operator workflow

Open **PX4 Parameters** for inspection and deliberate aircraft maintenance.
This workspace does not tune or reboot an aircraft merely by opening it.

## 1. Inspect

Choose the aircraft, press **Refresh**, then search by parameter name or group.
Check the callsign/hardware ID and snapshot age. Select a row to inspect its
value, units and available reference information. Opening another aircraft does
not change the targets of an existing draft.

**List** starts with 50 rows per page. Choose **Show all** in the existing page-size
selector to scroll all matching parameters; it does not fetch another snapshot
or change apply targets. **Groups** replaces the list with collapsible PX4 group
headings and counts. Search includes group/category names and reveals matches
without opening groups; clearing search restores the opened groups. Missing
group metadata appears as **Ungrouped**. Both views use a bounded scrolling
surface on desktop, tablet and phone.

Alternating rows and hover/focus help scanning. The blue left edge marks the
inspected parameter, not a staged change or an apply target. Values belong to
the displayed aircraft snapshot, not a continuous live read. A stale snapshot
remains inspectable; Refresh obtains a new read, and a failed first read offers
**Retry read**.

A timeout under **Snapshot refresh failed** means the companion did not finish
reading the parameter list. Check the aircraft link, then select **Retry read**
or **Refresh**. The timeout shown here was configured for an isolated simulator
test that dropped one PX4 parameter reply.

![PX4 Parameters offers Retry read after an incomplete simulator snapshot times out](../assets/px4-parameters/px4-snapshot-incomplete.png)

![Inspect an aircraft parameter](../assets/px4-parameters/guide-01-inspect-1440-dark.png)

![Grouped browsing with a shared scroll surface](../assets/px4-parameters/guide-06-groups-1440-dark.png)

## 2. Prepare

Choose **Edit value**, enter the exact value and select **Review change**.
**Use current**, **Use default** and reference choices only populate the draft.
Defaults/ranges from reference material are not proof they match this firmware.

![Prepare an exact parameter value](../assets/px4-parameters/guide-02-edit-1440-dark.png)

## 3. Review and apply

Check **Apply targets**, then **Prepare review**. A single-aircraft edit starts
with that aircraft; profiles require an explicit target choice. Review each
aircraft's actual current → proposed differences, including any blocked targets.
Changing selection requires a new review. No unavailable aircraft is silently
dropped, and a reconnect never adds a new target.

Select **Apply** once. The receipt identity is saved before dispatch. Native
execution checks the configured live-disarm requirement and expected current
values before each write. A conflicting value requires a refreshed review.

![Review exact aircraft and differences](../assets/px4-parameters/guide-03-review-1440-dark.png)

## 4. Read the result

Open **Activity** for each aircraft's result:

| Result | Meaning / next action |
|---|---|
| Verified | The targeted readback matches the requested wire value. |
| Written · unverified | A write was acknowledged, but matching readback is missing. Inspect current values before another decision. |
| Readback mismatch | PX4 returned a different value. Inspect it; do not treat the change as verified. |
| Rejected / Not attempted | Read the target's reason, resolve it and prepare again. |
| Outcome unconfirmed | Use **Check receipt**, including after reloading. Do not repeat Apply to find out what happened. |

Fleet changes are not atomic. A restore is another explicit reviewed change,
not guaranteed rollback. Snapshot refresh failure does not erase known write
evidence. PX4 reboot, if required, is separate and guarded by native state checks.

![Read verified and per-aircraft outcomes](../assets/px4-parameters/guide-04-results-1440-dark.png)

## Save or transfer a project profile

1. Open **PX4 Params → Profiles**. The project name appears above its saved profiles. Choose **New profile**, then enter a name and a parameter or choose **Import parameter file**. An MDS JSON file supplies its saved name, metadata and typed values. A QGC file supplies parameter values. Check any skipped rows before saving.
2. Choose **Save profile**. If your new or imported profile uses an existing ID, compare the two versions before confirming replacement. To start from a station template, select **Station templates**, open the template and choose **Copy to project**.
3. Open a saved profile to inspect its values, edit it or **Export JSON**. On a second station, import the JSON through **New profile** to transfer that profile alone. To transfer every saved profile, use **Mission Config → Backup**. [Project backup and restore](project-setup.md#export-or-restore)

The project catalog stores the authored copy. Both transfer methods preserve component IDs, value types, any expected values, tags, scope and optional compatibility notes. Compatibility notes record the author's guidance. Opening or saving an archived profile requires only the ground station.

![Saved project profile with its values and export action](../assets/px4-parameters/guide-project-profile.png)

## Aircraft templates, files and smaller screens

**Station templates** contains the installation’s file-backed baselines. **Import QGC** in the aircraft parameter workspace parses a
`.params` file and reports skipped lines. Both enter the same review; neither
writes automatically. **Export** reads the currently inspected snapshot.
On tablet/phone, compact rows and the same review dialog preserve these steps.

![Compact parameter list on a phone](../assets/px4-parameters/guide-07-browse-390-dark.png)

![Review a reusable profile](../assets/px4-parameters/guide-05-profile-1440-dark.png)

[Full-size combined guide](../assets/px4-parameters/operator-walkthrough.png).
Illustrations use synthetic aircraft and example values, not flight tuning.
See [PX4 Parameters](../px4-parameters.md) for contracts, storage and validation.
