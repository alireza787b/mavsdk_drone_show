# Project Setup

Open **Project Setup** in the sidebar. Choose **Open sample** to try the public five-aircraft project, or **Import project** to open a saved MDS ZIP. Choose **Station setup** to work on the station’s current configuration.

![Project Setup with Open sample and Import project in an empty library](../assets/operator-workspaces/project-setup-library.png)

## Edit a saved project

1. Open the project. Each row shows the aircraft hardware ID, assigned slot and callsign.
2. Change a callsign and choose **Save**. The saved indicator confirms the ground station has recorded your edit.
3. Return to **Projects** and open the saved copy again to check the value.

![Saved callsign Atlas 01 with Download available in the project header](../assets/operator-workspaces/project-setup-saved.png)

If another operator edits the same project first, choose **Review changes**. Compare the stored value with your draft before saving again.

### Compare station files in the local migration rehearsal

From **Projects**, choose **Preview station files** to see the station’s fleet entries, swarm assignments and origin. Open a saved project and choose the same action to compare its latest saved revision. Expand **Review differences** to see which aircraft and fields differ.

To try a database save, open the sample, change the callsign for H2, choose **Save**, then reload. Open the preview again. The Fleet row identifies H2’s callsign change. A missing or unsupported source has its own status. Closing the preview leaves the original files in place. **Station setup** still edits the active station through its existing file workflow.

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
3. Check the aircraft callsigns in the imported copy. Both stations keep their current active fleet and origin.

![Receiving station with the chosen ZIP beside Save copy](../assets/operator-workspaces/project-setup-import.png)

The ZIP carries the supported saved fleet, swarm definition, origin and their referenced attachments. Browser transfers support up to 16 MiB compressed and expanded. Shows, trajectories, host credentials and full-station recovery have separate scopes. The project list’s **Manage** control also provides rename and archive. Use the station configuration reference for existing station setup fields. [Station configuration reference](config-json-format.md)
