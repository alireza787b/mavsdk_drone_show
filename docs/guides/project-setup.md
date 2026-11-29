# Project Setup

Open **Project Setup** in the sidebar. Choose **Open sample** to try the public five-aircraft project, or **Import project** to open a saved MDS ZIP. Choose **Station setup** to work on the station’s current configuration.

## Edit a saved project

1. Open the project. Each row shows the aircraft hardware ID, assigned slot and callsign.
2. Change a callsign and choose **Save**. The saved indicator confirms the ground station has recorded your edit.
3. Return to **Projects** and open the saved copy again to check the value.

If another operator edits the same project first, choose **Review changes**. Compare the stored value with your draft before saving again.

## Transfer to another station

1. In the open project, choose **Download** after saving. The ZIP includes the latest saved changes, including any from another editor.
2. On the other station, open **Project Setup → Import project**, choose the ZIP and select **Save copy**.
3. Check the aircraft callsigns in the imported copy. Both stations keep their current active fleet and origin.

The ZIP carries the supported saved fleet, swarm definition, origin and their referenced attachments. Browser transfers support up to 16 MiB compressed and expanded. Shows, trajectories, host credentials and full-station recovery have separate scopes. The project list’s **Manage** control also provides rename and archive. Use the station configuration reference for existing station setup fields. [Station configuration reference](config-json-format.md)
