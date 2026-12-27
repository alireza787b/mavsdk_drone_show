# Install and enroll a companion

Pair a Linux companion computer with your ground station. PX4 runs on the
separate flight controller. You can check Linux installation and enrollment
without an FC; flight telemetry and readiness require a working FC stream.

Previous: [Install a ground station](gcs-setup.md)

## Before you begin

Use a 64-bit Linux host with **Python 3.11–3.13**, Internet access and a sudo
login. The reviewed SDK matrix covers Linux x86_64 and aarch64. Python 3.14 is
outside that matrix. A VPS can rehearse companion setup, but does not validate
physical GPIO, serial wiring, radios or aircraft behavior.

Have the GCS's reachable LAN/VPN address and a unique aircraft hardware ID
ready. The callsign is a readable name; it does not replace the ID. Keep your
usual Linux login for SSH: the installer-created runtime account does not
have a shared login password.

## 1. Copy the command from the GCS

**In the dashboard**, check **REAL** mode. Open **Fleet → Enrollment → Set up a
companion**. Enter the GCS address that this companion can reach and copy the
installation command. A browser's `127.0.0.1` tunnel address is not reachable
from another machine.

**On the companion**, paste the command into its SSH terminal and run it.
If browser copy is unavailable, select the displayed command and copy the text
manually. The command carries your station endpoint; use it instead of a bare
installer command that has no destination.

## 2. Review the installation choices

- **Identity:** confirm the current hardware ID or type the intended new ID.
  A reachable-station check is advisory; Enrollment makes the final pairing.
- **Device name:** choose the proposed `drone<ID>` name for a new board, or keep
  an existing host's name. Hostname and aircraft identity are separate.
- **MAVLink:** choose managed routing with the actual FC-facing source, or
  **Use existing routing** if you already provide the streams. A VPS has no
  serial flight controller; do not choose a guessed UART device. For a Linux
  rehearsal without an FC, choose **Use existing routing** to defer that setup.
  Expect no flight telemetry; provide the required streams when connecting the
  FC, before any flight.
- **Wi-Fi:** configure it only if needed. Keep working VPN access and existing
  local connectivity profiles unless you deliberately choose to change them.

With existing routing, your router must supply local UDP **14540** for MAVSDK
and **12550** for telemetry. UDP **14569** is the optional mavlink2rest target;
**14550** is the normal device-side GCS listener. Match serial baud and source
to the actual FC configuration. [Routing details](mavlink-routing-setup.md)

Continue only after required installation checks pass. A candidate announcement
means the GCS heard the setup request; it does not prove that the companion
runtime started or that PX4 telemetry exists.

## 3. Review the candidate in Enrollment

**On the GCS**, open the detected companion. Check its hardware ID, device
identity, address and optional callsign before accepting it. Select the
control address the station can actually reach.

For a new aircraft, enroll it or link it to the saved definition. If the ID
already exists, decide whether this companion should replace/recover that
existing aircraft. Reject a candidate that should not take the slot. To use
another ID instead, rerun setup on that board and review the new candidate.
If you deliberately changed the same board's ID, reject its older pending entry
before reviewing the new one. Do not replace an aircraft merely to dismiss a
conflict.

![Enrollment review with optional callsign and control address](../images/mds6-onboarding/enrollment-accept-900-light.png)

*Illustration: built MDS 6.2 dashboard with synthetic aircraft.*

Open **History** to review recorded enrollment actions. After accepting,
check the saved aircraft in **Mission Config** and its reported configuration
in **Fleet Ops**.

## 4. Check the running companion

**On the companion**, use the installed service name:

```bash
sudo systemctl status coordinator.service
sudo journalctl -u coordinator.service -n 50 --no-pager
```

Use `sudo journalctl -u coordinator.service -f` to follow logs. There is no
`mds` shell command or `mds.service` in this workflow. The setup log is
`/var/log/mds/mds_init.log`.

In the dashboard, check companion contact separately from FC telemetry. A
present companion without PX4 data is not ready to fly. When an FC is
connected, confirm live telemetry and the intended MAVLink identity before
continuing with the aircraft's operational checks.

## Repair or resume

Keep the same board, installation directory and runtime account. From your
usual SSH login, retry the default installation with:

```bash
sudo /home/droneshow/mavsdk_drone_show/tools/mds_node_init.sh --resume
```

Use the installer's printed path if you chose another directory. The runtime
account's home can be private; you do not need to enter it or change its permissions.
Correct the first required-phase failure. Do not repair a failed dependency
installation by adding one missing package or continuing to start services.
The same installer preserves installed profiles, credentials and data during
repair. Confirm the final service/configuration readback after a planned
reboot before relying on unattended startup.

## A companion with PixEagle installed

If the installer reports **pending PixEagle camera-only setup**, the normal
candidate announcement can still complete. Check the aircraft identity on the
station. Router, firewall, and service activation wait while the existing
PixEagle installation holds aircraft access.

![Enrollment shows a simulated aircraft awaiting PixEagle camera setup](../assets/fleet-ops/enrollment-camera-pending.png)

On the grounded companion, stop the PixEagle runtime and opt in to camera-only
operation in PixEagle setup. This role keeps the existing Core or Full profile
and leaves local vision available. Then rerun the MDS installer with `--resume`.
Deferred routing and service choices carry forward. If setup asks for the
router repository option again, use the same protected Git configuration.
The station receives a fresh announcement after activation. Review the
installed services and FC telemetry before using the companion.

PixEagle camera-only setup uses the existing camera and browser services. It
requires no additional MAVLink route from MDS.

## Maintenance of a converted companion

For software handover, deliberate stopped maintenance and configuration-cache
recovery, use [Companion maintenance](companion-maintenance.md).

## Recover a managed configuration

A protected station restore can retain the original pairing. Moving an already
enrolled companion to another project or station needs an explicit reviewed
recovery. [Review and apply configuration recovery](companion-maintenance.md#recover-a-managed-configuration)

## Station address during provisioning

A changed host address, reverse proxy or machine token needs its installed
endpoint updated. [Endpoint ownership and options](companion-maintenance.md#station-address-during-provisioning)

## References

[CLI options](mds-init-cli-reference.md) · [Troubleshooting](mds-init-troubleshooting.md)
· [Connectivity and secrets](fleet-sync-and-secrets.md) · [Service architecture](raspberry-pi-services.md)
· [Private repositories](custom-repo-workflow.md)

Next: [Fleet Ops](fleet-ops.md) · [Protect station data](station-recovery.md)
