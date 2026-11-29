# Project Setup

Open **Project Setup** in the sidebar. Choose **Open sample** to try the public five-aircraft project, or **Import project** to open a saved MDS ZIP. Choose **Mission Config** beside **Active station** to open the original station editor. Existing aircraft bookmarks still open the selected aircraft.

![The empty project library with Mission Config beside Active station](../assets/operator-workspaces/project-setup-library.png)

## Find the original Mission Config editor

From the project library, choose **Mission Config**. From inside a saved project, first choose **Projects**. In the active station editor, choose **Edit** on an aircraft to see its hardware and position IDs, IP address, MAVLink port, serial device, baud rate and additional mission fields. This workspace uses the station’s existing **Save & Commit** workflow. [Station configuration](config-json-format.md)

## Edit a saved project

1. Open the project. Each row shows the aircraft hardware ID, assigned slot and callsign.
2. Edit a callsign inline. Choose **Details** beside an aircraft to edit its show slot, connection settings and additional fields. Hardware ID identifies the row across saved revisions.
3. Under **Additional fields**, choose **Add field**, enter a name and choose a type. Use JSON for a list or object. Choose **Save** in the project header, then reopen the project to check the stored values. Saving changes the library project. Station selection and aircraft assignment have their own actions.

![H2 expanded in a saved project, showing its serial connection and additional fields](../assets/operator-workspaces/project-setup-saved.png)

If another operator edits the same project first, choose **Review changes**. Compare the stored value with your draft before saving again.

### Save a station snapshot as a new project in the local rehearsal

1. Return to **Projects** and choose **Review station snapshot**. Inspect the fleet, formation and origin source states.
2. If the source contains eligible additional fields, choose **Include additional fields** and review their names. Unknown formats or ambiguous inputs need attention before they can be copied.
3. Choose **Save as new project** to open an independent saved copy. Closing the review before saving leaves the library as it was. If the source changes between review and save, review it again.
4. Open **Details** on an aircraft, edit it and **Save**. **Preview station files** compares the latest saved revision with the source. Enable the same additional fields for the comparison. **Download** exports the saved project with its supported metadata.

Portable aircraft and origin metadata can carry text, numbers, booleans, null and structured JSON. User fields live under `extensions` in the versioned project format. Names that collide with native fields require review. Use the installation’s protected settings for credentials. Projects with additional fields require a reader that supports fleet-plan version 2.

### Try assigning a saved revision on the local bench

In the catalog rehearsal, open a saved project and choose **Assign saved revision**.
Select the simulated aircraft that should receive it and confirm. **Open Fleet Ops**
shows each selected aircraft's assigned revision alongside its last verified report.
An offline aircraft keeps its previous report until it reconnects and reads the
assigned copy. Saving another edit leaves the existing assignment in place.

Before verification finishes, **Cancel pending assignment** restores the previous
assignment. After two different revisions have been verified, **Roll back to
previous verified** requests a fresh check of the earlier copy. Both actions apply
to the aircraft shown in the inspector. [Local rehearsal setup](../../tools/rehearsals/reconnect/README.md)

## Transfer to another station

1. In the open project, choose **Download** after saving. The ZIP includes the latest saved changes, including any from another editor.
2. On the other station, open **Project Setup → Import project**, choose the ZIP and select **Save copy**.
3. Open an aircraft’s **Details** and check the saved callsign, connection settings and additional fields in the imported copy. Both stations keep their current active fleet and origin.

![Receiving station with the chosen ZIP beside Save copy](../assets/operator-workspaces/project-setup-import.png)

The ZIP carries the supported saved fleet, swarm definition, origin and their referenced attachments. Browser transfers support up to 16 MiB compressed and expanded. Shows, trajectories, host credentials and full-station recovery have separate scopes. The project list’s **Manage** control also provides rename and archive. Use the station configuration reference for existing station setup fields. [Station configuration reference](config-json-format.md)
