# Companion maintenance and recovery

Start with [Enroll a companion](mds-init-setup.md) for a new board. These procedures apply to an existing managed companion.

### Maintenance of a converted companion

Normal startup and reconnect need no settings review on each aircraft. The
companion pulls its enrolled station's fleet, mission assets and shared aircraft
preferences into one verified configuration. It loads the preferences before
starting parameter consumers. Explicit board-local overrides remain local.
An idle companion activates a complete newer configuration automatically;
active work keeps its current inputs and reports the newer revision as pending.

When automatic software updates are enabled and the station was unavailable at
boot, the existing configuration owner retries the approved software check at
30-second intervals. Before the first mission/helper launch, fresh native
disarm and landed evidence plus the scheduler's command fence allow an orderly
software handover. The existing OS update service performs reconciliation, then
the same companion entry starts the verified installed inputs. No update is
injected into an airborne or unresolved native run. A pending update remains
visible until running and installed revisions both match the station target.

The installer prepares a private runtime-owned settings target, retaining
`/etc/mds/local.env` as its stable binding. This allows atomic API edits without
making `/etc/mds` writable. Bootstrap repair preserves the binding and values.
Setup grants the runtime account only the fixed Git-sync unit restart through
polkit; it retains the coordinator's `NoNewPrivileges` containment. Older
installations need the normal setup/services repair once to install that rule.

For a companion already using external project data, a software sync keeps a
running coordinator in place. It reports `stopped_maintenance_required` instead
of interrupting it. On a grounded installation, the explicit service-update
helper uses the same service renderer as setup and verifies stopped process
custody before starting again. It preserves the command journal. A failed
verification leaves the service stopped and prints the failure; there is no
PID-signal fallback.

To restart a converted installation deliberately, use its installed interpreter
and actual runtime paths (substitute your user, home and checkout):

```bash
sudo /home/droneshow/mavsdk_drone_show/venv/bin/python \
  /home/droneshow/mavsdk_drone_show/tools/render_companion_service.py restart \
  --unit coordinator.service --user droneshow --home /home/droneshow \
  --code /home/droneshow/mavsdk_drone_show --environment-file /etc/mds/local.env
```

Use this command for maintenance of a converted installation. Unconverted
installations retain their existing entry.

A converted companion can activate a saved configuration automatically after
its scheduler verifies that the service is idle and has no child process to
retire. If native work is active, the companion reports the selected revision
while it continues serving the working revision. After any
child launch that leaves process custody unresolved, use the deliberate
maintenance command to activate the pending revision. If automatic activation
fails, the companion can reopen the previously verified configuration from
its local cache and report which revision failed.

### Recover a managed configuration

A protected station restore with the same project and deployment retains the
companion's pairing. A portable project restore changes the saved design. For
an already enrolled companion switching to that project or to a different
station, open **Fleet → Enrollment**, select the accepted aircraft, and choose
**Recover configuration**. Review its mode, UUID, hardware ID and selected
project. The station saves the reviewed scope and shows the configuration
receipt. It does not change the active companion process.

If the board is switching stations, configure the destination's reachable API
address and its own machine credential using the existing
[station endpoint options](#station-address-during-provisioning). Use a new
credential from the destination station. Never copy a different companion's
identity or credential.

On the intended companion, with the aircraft safely grounded and the work
finished, run the command from your usual SSH login. Use your installed paths
if customized, and replace `INTENT_ID` with the receipt shown in Enrollment.

```bash
sudo /home/droneshow/mavsdk_drone_show/venv/bin/python \
  /home/droneshow/mavsdk_drone_show/tools/render_companion_service.py repair-configuration INTENT_ID
```

This command uses the installed coordinator unit and its service account. It
stops the service, verifies native custody, fetches and checks the exact
reviewed package, retains the previous cache and starts the installed service.
If the reviewed package changed, return to Enrollment for the current
receipt. A verified storage receipt means the configuration is selected.
Confirm the board's reported running scope and revision before relying on the change.
The command leaves command history and local settings in place.

To recover the previous verified cache, repeat the command with `--restore`.
If the previous station address or credential also changed, restore it through
its existing installation owner before relying on reconnect. Keep the
companion's external data and content objects together in the protected
backup.

For same-board credential rotation, issue a separate active **Drone** token
through the existing [API token controls](gcs-auth.md).
Provision its plaintext only in the companion's existing local token file.
In **Recover configuration**, select its token record ID and confirm the same
companion. The explicit review changes its authorized credential. A passive
announcement cannot perform the rotation. The existing project pairing can
continue through ordinary reconnect. Confirm the new credential and actual
running readback, then revoke the old token through the same auth owner.


## Station address during provisioning

Use a common GCS host for companions that can reach the same station. Set it once
in the provisioning inputs supplied to that group. A node on a different network
can have its own installation override. The companion reads its installed settings
from `/etc/mds/local.env`. Restoring a Mission Config project preserves the
receiving installation’s endpoint and token file.

| Existing setting | Consumer |
| --- | --- |
| `--gcs-ip` / `MDS_GCS_IP`, with `MDS_GCS_API_PORT` | Fallback host and port for management and native heartbeat when no explicit API URL is set. Existing execution callbacks still use this host/port contract. |
| `--gcs-api-url` / `MDS_GCS_API_BASE_URL` | Candidate announcement, boot-status reporting, native heartbeat and the configuration-pull component use this HTTP(S) endpoint, preserving a reverse-proxy prefix. |
| MAVLink profile | Delivery of MAVLink traffic has its own endpoints, ports and direction. |

A DNS name can remain stable across address changes where DNS is available on
the participating networks. Rerunning bootstrap preserves a saved endpoint unless
a replacement is supplied. On `--resume`, completed phases are reused except for
explicitly requested setup changes. Saved GCS connection settings are refreshed
even when identity was previously completed. To announce immediately, run
`sudo ./tools/mds_node_announce.sh` after updating the destination, then verify the
same aircraft UUID/slot in Enrollment rather than adding a duplicate. Announcement
does not prove a working FC stream. For a site with an overlay, provision a destination
the companion can reach from that overlay. Check enrollment and heartbeat
separately when validating a new installation. [CLI settings](mds-init-cli-reference.md)
