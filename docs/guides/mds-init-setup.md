# MDS Companion Node Setup Guide

Complete step-by-step guide for initializing a Linux-based companion computer for the MDS drone swarm platform.

## Overview

The `mds_node_init.sh` script is an enterprise-grade bootstrap system that configures a fresh companion-computer node for use in MDS drone swarm operations. It handles:

- System prerequisites and validation
- Repository cloning with SSH/HTTPS support (custom repo selection included)
- Hardware identity configuration
- Python virtual environment setup
- MAVSDK binary installation
- Systemd service installation
- Firewall configuration with SSH port detection
- NTP time synchronization
- Candidate announce to the GCS enrollment registry when the API is reachable
- Optional: NetBird VPN (official or self-hosted), Static IP, Smart Wi-Fi Manager

## Prerequisites

### Hardware Requirements

- Raspberry Pi 4 or 5 (4GB+ RAM recommended)
- Other Debian-family companion computers are also supported when they can host the same services and MAVLink routing stack
- 16GB+ SD card (32GB recommended)
- Stable power supply (5V 3A minimum)
- Network connection (Ethernet or WiFi)

### Software Requirements

- Raspberry Pi OS or another Debian-family Linux distribution (64-bit recommended)
- Python 3.11 or later (included in latest Raspberry Pi OS)
- Internet connectivity for package downloads

An Ubuntu 24.04 x86_64 VM with systemd can rehearse companion installation,
REAL-mode service startup and GCS enrollment. Without a flight controller,
choose **Manual setup** when asked about MAVLink routing, then confirm **Continue
with initialization (configure mavlink later)?**. Check Raspberry Pi UART and
live flight-controller telemetry separately on the actual hardware. For an
unattended no-FC rehearsal, `--mavlink-skip` keeps routing unconfigured; it does
not certify a working MAVLink connection.

## Quick Start

### Commission a new board without changing a working fleet

The GCS installer creates the station databases. Each companion bootstrap creates its own identity and announces it to the GCS. A project restored on another station can already contain this board’s planned hardware ID. Open **Enrollment** to match the physical board to that definition. Accepted managed companions retrieve their selected configuration and referenced assets from the station and retain a verified cache outside the checkout. [First station project](gcs-setup.md#first-station-project)

Use this order for a first board or an additional aircraft:

1. **Access:** record the human/admin SSH login, reachable LAN/VPN address and
   sudo access. A VPN device name is not necessarily its Linux login. Confirm
   the board model, OS, architecture, free storage and stable power before install.
   Keep the hostname chosen during OS setup, or deliberately choose **Use droneX**
   during companion setup. Later hardware ID or role changes leave the name alone.
2. **Identity:** reserve a unique hardware ID on GCS. A hostname, callsign,
   position slot and leader/follower role are different settings. Do not copy
   another aircraft's `node_identity.json`, credentials or complete SD image.
3. **Install:** use the public wrapper below; supply the intended GCS address
   and repo/branch. Keep an already-working VPN with `--skip-netbird`. Private
   repositories need a separately authorized **read-only** node credential. Preview an existing checkout with `--dry-run` before
   resuming or changing it; do not treat wrapper bootstrap as a no-write preview.
4. **Enroll the aircraft.** Open the detected entry in **Enrollment**.
   **Link aircraft** reuses its Mission Config definition. **Enroll aircraft**
   creates a definition for a new entry when the station has a current project.
   Check the roster in **Mission Config** and the node’s reported state in **Fleet Ops**.
   An accepted row in the modernization candidate offers **Manage addresses**
   for optional backup over an existing LAN or VPN route. [Aircraft connections](fleet-ops.md#aircraft-connections)
5. **Connect the flight controller:** MDS runs on the Linux companion; PX4
   normally runs on the separate flight controller. A companion with no FC can
   be provisioned, but cannot pass aircraft readiness. Confirm the actual
   carrier-board wiring, serial device and baud rate rather than copying
   settings from a different board. Missing FC telemetry is not a reason to
   relax preflight checks or install PX4 SITL on real hardware.
6. **Verify:** confirm services, current repo commit, native telemetry, home and
   RC/failsafe state. Review the complete formation while all aircraft are
   landed/disarmed; confirm offsets and frame, then verify all affected nodes
   received the same saved plan. Check unattended sync once more after a
   planned restart before field testing. Do not arm from this installation guide.

Changing roles on the ground is a saved formation update, not continuous
in-flight leader handover. Launch-position-derived offsets are not automatically
captured by adding a new node. See [Smart Swarm](../features/smart-swarm.md) for
the currently supported operational scope.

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
finished, run the command from its installed checkout. Replace `INTENT_ID` with
the receipt shown in Enrollment.

```bash
sudo ./venv/bin/python tools/render_companion_service.py repair-configuration INTENT_ID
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

### Option 1: One-Line Installation (Recommended)

Use this on a fresh companion-computer host that does not already have the MDS
repo cloned locally. This is the public bootstrap wrapper.

In REAL mode, open **Fleet → Enrollment → Set up a companion**. Enter the
station address reachable from the companion, copy the command and run it on
the companion. Use a LAN or VPN address instead of the workstation's SSH tunnel
address. Review the detected aircraft in Enrollment after bootstrap. If the
station uses a separate reverse proxy address or requires a machine API token,
follow the [station endpoint options](#station-address-during-provisioning) for that setup.

Ordinary setup uses official public MDS `main`; no GitHub account or deploy key
is needed. Prefer the command copied from Enrollment because it already contains
the reachable station address. The bare command below does not discover or ask
for a GCS address yet: supply `--gcs-ip HOST --gcs-api-url http://HOST:5030` when
installing directly from a terminal. A saved endpoint is retained on later runs.

The public entrypoint:

```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | sudo bash
```

By default the wrapper creates the `droneshow` runtime user and clones the repo
into `/home/droneshow/<repo-dir>`. Override those wrapper-level defaults with
`MDS_USER` and `MDS_INSTALL_DIR` if you need a different runtime identity or
install location:

```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | \
  sudo env MDS_USER=companion MDS_INSTALL_DIR=/srv/customer-mds bash -s -- -d 1 -y
```

When you run the wrapper from a local checkout instead of the raw GitHub URL, it
also loads repo defaults from `deployment/defaults.env` before applying any
environment overrides.

**With drone ID (non-interactive):**
```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | sudo bash -s -- -d 1 -y
```

**Using your own fork or org repo:**
```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | sudo bash -s -- --fork yourusername -d 1 -y
```

For confidentiality-sensitive customers, prefer an org-owned private repo instead of assuming a normal GitHub fork will be private.

**Using a customer org/private repo path:**
```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | sudo bash -s -- --fork yourorg/customer-mds --branch customer-demo -d 1 -y
```

For a first-time private SSH bootstrap, omit `-y` unless the deploy key is already authorized on GitHub. Non-interactive `-y` is safe only after that prerequisite is already satisfied.

**Using an explicit repository URL:**
```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | sudo bash -s -- --repo-url git@github.com:yourorg/customer-mds.git --branch customer-demo -d 1 -y
```

**Using a private HTTPS repository with a read-only token file:**
```bash
install -m 600 /dev/null /home/<mds-user>/.mds_git_read_token
printf '%s' 'YOUR_READ_ONLY_GITHUB_TOKEN' > /home/<mds-user>/.mds_git_read_token

curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | \
  sudo bash -s -- \
  --repo-url https://github.com/yourorg/customer-mds.git \
  --branch customer-demo \
  --git-auth-token-file /home/<mds-user>/.mds_git_read_token \
  -d 1 -y
```

**Using a private SSH repository with an existing read-only key:**
```bash
curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh | \
  sudo bash -s -- \
  --repo-url git@github.com:yourorg/customer-mds.git \
  --branch customer-demo \
  --git-ssh-key-file /home/<mds-user>/.ssh/customer_git_read_key \
  -d 1 -y
```

`install_companion.sh` is the public entrypoint for fresh hardware.
`install_mds_node.sh` remains an equivalent packaged entrypoint for automation
that already references the node-specific filename.

### Runtime User And SSH Access

Keep using the username and password or SSH key you chose when installing the
Pi's operating system. MDS does not replace that login. A newly created
`droneshow` service account has no password and cannot accept password-based
SSH login. If the account already exists, setup reuses it without changing its
password, authorized SSH keys or home files. This also applies when you are
already logged in as `droneshow`.

For normal administration, SSH with your existing OS login, then use
`sudo -iu droneshow` when you need its shell. Direct service-account SSH is an
advanced choice: add your authorized key, or deliberately set a password with
`sudo passwd droneshow` if the host permits SSH password authentication. There
is no shared default password.

The normal companion-node model has two identities:

- a human/admin SSH user, used to log into the board and run `sudo`; and
- the `droneshow` service user, which owns the MDS checkout, venv, and services.

Use the human/admin account for SSH, then run service-user commands explicitly:

```bash
ssh <human-user>@<node-ip>
sudo -u droneshow -H bash -lc 'cd ~/mavsdk_drone_show && git status --short --branch'
```

### Device name

Setup offers **Keep NAME** by default and **Use droneX** for the selected hardware
ID. The Linux name, MDS hardware ID, callsign and PX4 system ID are separate.
Changing a role or hardware ID does not rename the board or replace its node UUID.

For an unattended install, omit the name option to keep the current name.
To request a custom OS name, add `--hostname bench-04` to the companion command.
Linux validates and persists that explicit choice through `hostnamectl`.

An unfinished name request is retried by `--resume`. To replace a failed request,
rerun with `--resume --hostname NAME`. A completed rename is not replayed on later
reruns. `--dry-run` previews the name without queuing an OS change.
Setup shows the device name, including before/after values when changed, without
requiring verbose mode. Names containing line breaks are rejected before they
can become a pending recovery request. A failed recovery cannot retain an old
overall completed status.

Keep the known management address while verifying a renamed board. LAN `.local`
and VPN DNS names are managed by their own network services; the Linux name alone
does not establish remote name resolution.

That `sudo -u droneshow` step uses the human/admin account's sudo permission.
It does **not** require or check a `droneshow` password. Depending on the site's
sudo policy, it may ask for the human/admin user's password; if that account has
passwordless sudo, it will not prompt. For automation, test with `sudo -n -u
droneshow ...`; `sudo -n` fails instead of prompting, which makes credential
gaps visible.

Do not create a shared password for `droneshow` as a normal fleet practice. Keep
it locked or key-only. If a deployment needs direct service-user SSH, install a
named authorized key for that deployment and record it in the site handoff.

### Option 2: Manual Installation

Use this when the repo is already present on the node, or when you are
repairing, resuming, or deliberately re-running configuration on an existing
node.

### Which Script Should I Run?

| Scenario | Recommended entrypoint |
|------|--------------------------|
| Fresh OS image, no repo cloned yet | `install_companion.sh` (`install_mds_node.sh` also works) |
| Repo already cloned on the node | `mds_node_init.sh` |
| Resume or repair an interrupted init on the same node | `mds_node_init.sh --resume` |
| Provisioned node could not reach GCS during bootstrap | `mds_node_announce.sh` |
| Replace / recover / reassign a drone in the fleet manifest | Use **Fleet Enrollment** after announce; do not rerun full bootstrap unless the node itself needs reprovisioning |

#### Step 1: Prepare the OS Image

1. Prepare a supported Debian-family image for your companion computer
2. If you are using Raspberry Pi, [Raspberry Pi Imager](https://www.raspberrypi.com/software/) is the recommended path
3. Configure network access, SSH and a unique hostname for this board
4. Boot the companion computer

#### Step 2: Initial System Setup

SSH into the companion computer:

```bash
ssh <human-admin-user>@<node-ip-or-hostname>
```

Check the installed OS updates with your site administrator. On a new, unused
board, update packages before installing MDS; do not run an unattended OS upgrade
on an aircraft already in operation:

```bash
sudo apt update && sudo apt upgrade -y
```

#### Step 3: Clone the Repository

Only do a manual clone if the repo is already present on the node or you are
deliberately repairing an existing checkout. Fresh hosts should start from the
official wrapper so first-time private deploy-key authorization happens before
the target repo clone.

Manual clone example for an already-provisioned host:

```bash
git clone -b customer-demo git@github.com:yourorg/customer-mds.git
cd customer-mds
```

#### Step 4: Run the Initialization Script

**Interactive mode (recommended for first-time setup):**

```bash
sudo ./tools/mds_node_init.sh
```

**Non-interactive mode with drone ID:**

```bash
sudo ./tools/mds_node_init.sh -d 1 -y
```

**Using your own fork or custom repo:**

```bash
sudo ./tools/mds_node_init.sh -d 1 --fork yourusername -y
```

Or fully explicit:

```bash
sudo ./tools/mds_node_init.sh -d 1 \
    --repo-url git@github.com:yourorg/customer-mds.git \
    --branch customer-demo \
    -y
```

Private read-only HTTPS is also supported explicitly:

```bash
sudo ./tools/mds_node_init.sh -d 1 \
    --repo-url https://github.com/yourorg/customer-mds.git \
    --branch customer-demo \
    --git-auth-token-file /home/droneshow/.mds_git_read_token \
    -y
```

Private read-only SSH is also supported explicitly:

```bash
sudo ./tools/mds_node_init.sh -d 1 \
    --repo-url git@github.com:yourorg/customer-mds.git \
    --branch customer-demo \
    --git-ssh-key-file /home/droneshow/.ssh/customer_git_read_key \
    -y
```

### Private Repo Deploy-Key Checklist

For private customer repositories, provision repo access before expecting reboot
sync to work unattended:

1. Generate a separate read-only SSH key on each drone after imaging; do not
   include a shared private Git key in a reusable board image.
2. Add the public key under GitHub repository **Settings -> Deploy keys** without
   write access.
3. Put the private key on the node with owner `droneshow` and mode `0600`.
4. Set `MDS_GIT_SSH_KEY_FILE=/home/droneshow/.ssh/<key-name>` in
   `/etc/mds/local.env` or pass `--git-ssh-key-file` during init.
5. Test from the service account:

```bash
sudo -u droneshow -H bash -lc 'GIT_SSH_COMMAND="ssh -i /home/droneshow/.ssh/<key-name> -o IdentitiesOnly=yes" git ls-remote git@github.com:yourorg/customer-mds.git HEAD'
```

If GitHub does not let the repository owner add deploy keys, the organization or
enterprise may restrict them. Ask the org owner to check **Organization Settings
-> Member privileges -> Deploy keys**. If that policy should remain disabled,
use a GitHub App or approved machine-user/token model instead.

The GCS uses read access for software updates. Keep developer credentials with the software maintainers.

With an explicit GCS API URL for candidate announce:

```bash
sudo ./tools/mds_node_init.sh -d 1 \
    --gcs-api-url https://gcs.example/api \
    -y
```

## Initialization Phases

The script runs through these phases automatically:

| Phase | Description |
|-------|-------------|
| 1. Prerequisites | Validates system requirements, creates directories |
| 2. MAVLink Router Setup | Auto-configures `mavlink-anywhere` when requested, or preserves intentional manual routing |
| 3. Repository | Clones/updates repository, manages SSH keys |
| 4. Identity | Configures drone ID, `local.env`, and `node_identity.json` |
| 5. Environment | Sets up environment variables |
| 6. Firewall | Configures UFW rules for MDS services |
| 7. Python Environment | Creates venv, installs requirements |
| 8. MAVSDK | Verifies/provisions the manifest-pinned server; preserves the previous artifact on failure |
| 9. Services | Installs and enables systemd services |
| 10. NTP | Reports the OS time service's synchronization status |
| 11. Netbird | (Optional) Configures VPN access |
| 12. Static IP | (Optional) Configures static IP address |
| 13. Connectivity Backend | (Optional) Installs Smart Wi-Fi Manager or keeps manual networking |
| 14. Verify | Final verification of installation |
| 15. Candidate Announce | Sends the node identity to the GCS enrollment registry when reachable |

Clock setup begins before the installation phases. The OS continues to check
its time sources when the companion starts. [Host time synchronization](runtime-config-sources.md#host-time-synchronization)

## Common Setup Scenarios

### Scenario 1: Single Drone Setup

For a single drone with ID 1:

```bash
sudo ./tools/mds_node_init.sh -d 1 -y
```

### Scenario 2: Custom Repository

For using a forked repository or org-owned repo (simple shorthand):

```bash
sudo ./tools/mds_node_init.sh -d 1 --fork yourusername -y
```

Or with a customer org/private repo:

```bash
sudo ./tools/mds_node_init.sh -d 1 \
    --repo-url git@github.com:yourorg/customer-mds.git \
    --branch customer-demo \
    -y
```

For the full cross-target workflow, see [Custom Repo Workflow](custom-repo-workflow.md).

### Scenario 3: Full Setup with VPN and Static IP

```bash
sudo ./tools/mds_node_init.sh -d 5 \
    --netbird-key "YOUR_NETBIRD_SETUP_KEY" \
    --static-ip 192.168.1.105/24 \
    --gateway 192.168.1.1 \
    -y
```

NetBird is optional. For same-LAN or static-IP deployments, omit
`--netbird-key` and use the node's reachable LAN IP for QGroundControl. If the
topology requires device-side push, configure its destination separately with
`--mavlink-push-endpoint HOST:PORT`.

### Scenario 4: Resume Interrupted Installation

If the script was interrupted, resume from the last checkpoint:

```bash
sudo ./tools/mds_node_init.sh --resume
```

Resume uses the software already installed on the companion. If a maintainer
has supplied an installer correction, first rerun the same public bootstrap
command to obtain it. Use the same hardware ID and station address. To recheck
all phases after updating, add `--force` to that command; this reruns setup while
preserving the installed node identity and local settings. Keep any deliberate
routing/network options. For a provisioned node without its flight controller,
retain the configure-later routing choice rather than selecting a serial port.


### Scenario 5: Dry Run (Test Mode)

See what would happen without making changes:

```bash
sudo ./tools/mds_node_init.sh -d 1 --dry-run
```

### Scenario 6: Re-send Candidate Announce Only

If the node is provisioned but the GCS was unavailable during bootstrap:

```bash
sudo ./tools/mds_node_announce.sh --gcs-api-url http://192.0.2.75:5030
```

## Post-Installation

### Verify Installation

Check service status:

```bash
systemctl status coordinator
systemctl status git_sync_mds
```

Also check the effective configuration **as the runtime user**, not only as root:

```bash
sudo -u droneshow -H bash -lc 'cd ~/mavsdk_drone_show && venv/bin/python -c "from src.params import Params; print(Params.runtime_mode, Params.GCS_IP)"'
```

For real hardware this must report `real` and the intended GCS address. A
root-readable identity report or an active service does not prove the runtime
user can read `/etc/mds/local.env`. Keep that file readable by the runtime user;
credential **contents** belong in separately protected secret files. Repeat this
check and verify live FC telemetry and successful Git fetch after a companion
reboot. Do not clear readiness failures merely to make the dashboard green.

### MAVLink identity and optional LEDs

MDS hardware ID, fleet position, hostname, callsign and PX4 `MAV_SYS_ID` are
separate identities. Each aircraft sharing QGC or another MAVLink network needs
a unique MAVLink system ID. Set it while grounded/disarmed, verify parameter
readback, then reboot the FC as required and verify the **transmitted heartbeat
system ID**. A companion reboot alone does not reboot the separate FC.

The legacy `rpi_ws281x` PWM/DMA backend is selected only on known supported
pre-RP1 Raspberry Pi hardware. Importing its Python package is not proof of
hardware compatibility. CM5/Pi5 use the existing optional `Pi5Neo` SPI backend
when installed and correctly wired/configured; otherwise LED feedback remains
disabled. Do not enable SPI or install a different kernel driver merely to hide
an LED warning. LED feedback is not required for Smart Swarm; light-show LED
hardware needs its own acceptance test. A native driver crash is a real process
failure, even if a successful action result was emitted before shutdown.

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

## Enrollment Follow-Up

For the local modernization candidate, enrollment and a successful Git update
do not yet prove that the companion received its database-backed fleet data.
The external cache and selected-reader contract have their own acceptance;
automatic delivery and runtime integration remain open.
[Current implementation boundary](../reference/companion-instance-data.md).

Bootstrap and candidate announce do not finish fleet enrollment on their own.
The announce payload includes the node's canonical `runtime_mode` from
`/etc/mds/node_identity.json`, so a SITL node cannot pollute the REAL enrollment
queue and a REAL node cannot pollute the SITL queue.

In **Fleet Enrollment**, select the detected aircraft. **Link aircraft** uses an existing project definition. **Enroll aircraft** can create a definition for a new member of the current project. Use **Replace existing slot** for a spare airframe or **Recover existing node** when the same airframe returns with a rebuilt companion.

Review one control address for this station. Current LAN and VPN IPv4 addresses appear by interface when a recent heartbeat reports the same companion UUID, hardware ID and runtime mode as its bootstrap announcement. When one option is clear, review it under **Control address** and use **Change** to pick another. Choose the interface reachable from the station. If the interface list is empty, you can choose the saved aircraft address or enter a custom address you have verified. Older companions can still show their single reported address. Inspect the saved station record and check the aircraft’s reported settings in Fleet Ops. [Mission Config and enrollment recovery](project-setup.md)

Enrollment measures last contact on the station clock when it receives an accepted heartbeat. The timestamp of an interface observation is checked separately. A companion can be online while its interface list is stale. A returning companion can report a new IP while its enrolled control address stays the same.

Check the installation log:

```bash
cat /var/log/mds/mds_init.log
```

### Wi-Fi during setup

Choose **Keep existing network** to retain the board's working network and any
installed manager configuration. Choose **Manage Wi-Fi from MDS** to install
the optional manager in Observe mode. Shared profile changes are reviewed from
Fleet Ops after enrollment.

For unattended setup or an explicit local profile import, use the existing
`--connectivity-backend`, `--smart-wifi-config` and `--smart-wifi-mode` options.
Those advanced choices are separate from the ordinary two-option prompt.

### Configure remote Wi-Fi dashboard access

If Smart Wi-Fi Manager is enabled, port reachability and edit authorization
are separate. Keep its default loopback listener for local/proxied use. For a
direct NetBird browser link, use the pinned sidecar's normal browser login:
follow [Wi-Fi dashboard setup](smart-wifi-manager-dashboard.md) once on the
grounded node, then reload the page and sign in. The sidecar owns the local
credential/hash; ordinary MDS sync preserves it. Do not copy SSH credentials
into the dashboard, disable remote-write protection or put passwords in Git.

### Configure MAVLink Routing

Current best practice:

- use `mds_node_init.sh --mavlink-auto` for the default managed path
- keep the managed `mavlink-anywhere` repo/ref/install defaults in
  `deployment/defaults.env`
- use `/etc/mds/local.env` only for node-specific MAVLink ownership overrides
  when a board needs different runtime handling
- interactive bootstrap lets the operator choose between recommended defaults, a guided `mavlink-anywhere` wizard, or fully manual routing
- or provide explicit headless routing flags such as `--mavlink-uart` and
  `--mavlink-endpoints`
- keep `--gcs-ip` for the MDS HTTP/control plane; add
  `--mavlink-push-endpoint HOST:PORT` only when the node must continuously
  push MAVLink to a known remote consumer
- use `--mavlink-input udp --mavlink-input-port ...` when the node should ingest MAVLink from a network source instead of a serial FC link
- use manual routing only when you intentionally manage `mavlink-anywhere`
  yourself

Managed examples:

```bash
sudo ./tools/mds_node_init.sh -d 1 --mavlink-auto --gcs-ip 192.0.2.75 -y
```

```bash
sudo ./tools/mds_node_init.sh \
  -d 1 \
  --mavlink-auto \
  --gcs-ip 192.0.2.75 \
  --mavlink-push-endpoint 192.0.2.75:24550 \
  -y
```

```bash
sudo ./tools/mds_node_init.sh \
  -d 1 \
  --mavlink-input udp \
  --mavlink-input-port 14550 \
  --mavlink-endpoints "127.0.0.1:14540,127.0.0.1:14569,127.0.0.1:12550" \
  -y
```

If you intentionally keep routing manual, bootstrap and enrollment still work.
In that case, manage `mavlink-anywhere` yourself and keep that routing profile
documented for the fleet.

Managed runtime ownership and local overrides:

- `deployment/defaults.env`
  - `MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE`
  - `MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS`
  - `MDS_DEFAULT_MAVLINK_ANYWHERE_REF`
  - `MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR`
- `/etc/mds/local.env`
  - `MDS_MAVLINK_MANAGEMENT_MODE`
  - optional `MDS_MAVLINK_ANYWHERE_REPO_URL`
  - optional `MDS_MAVLINK_ANYWHERE_REF`
  - `MDS_MAVLINK_ANYWHERE_INSTALL_DIR`
  - `MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN`
  - `MDS_MAVLINK_ANYWHERE_SKIP_DASHBOARD`

After changing only the managed runtime ownership settings on an existing node:

```bash
sudo ./tools/reconcile_mavlink_runtime.sh apply --force
```

Current `mavlink-anywhere` defaults include a device-side GCS listener on
`14550/udp`, so the normal QGC workflow is to connect **to the node / CM4 IP
on port 14550**. `--gcs-ip` does not create a full-rate route. Use
`--mavlink-push-endpoint HOST:PORT` (or an explicitly managed endpoint profile)
only when you intentionally need remote push-mode delivery.

If you are using the Holybro Pixhawk RPi CM4 baseboard, the PX4/Holybro docs wire the CM4 to the FC through **TELEM2** and expect PX4 to use:

- `MAV_1_CONFIG = TELEM2 (102)`
- `MAV_1_MODE = Onboard (2)`
- `SER_TEL2_BAUD = 921600`

#### CM5 on the Holybro carrier

The [Holybro CM4/5 carrier](https://docs.holybro.com/autopilot/pixhawk-baseboards/pixhawk-rpi-cm4-5-baseboard/connections-and-ports)
supports either compute module. Its internal TELEM2 connection uses GPIO14/15
and optional flow-control GPIO16/17. The carrier and the compute module are
different components; a CM5 product listing alone does not identify its carrier.

Do not copy a CM4's `/dev/ttyS0` setting onto a CM5. On Pi 5-class hardware,
`/dev/serial0` may instead point to the dedicated debug UART (`ttyAMA10`),
which can already host the Linux console. Check the actual device and console:

```bash
ls -l /dev/serial* /dev/ttyAMA* 2>/dev/null
cat /proc/cmdline
dtoverlay -h uart0-pi5
pinctrl get 14-17
```

For this confirmed carrier, a fresh CM5 image may need the GPIO UART enabled
in `/boot/firmware/config.txt` using `dtoverlay=uart0-pi5` (add `,ctsrts` when
using its connected hardware flow-control pins). Back up the boot configuration,
follow the [Raspberry Pi UART documentation](https://www.raspberrypi.com/documentation/computers/configuration.html#configure-device-tree-overlays-for-uarts),
and reboot the **companion**, not the flight controller. Verify the resulting
device, normally `/dev/ttyAMA0`, and actual incoming PX4 telemetry before passing
that device with `--mavlink-uart` and the matching baud with `--mavlink-baud`.
Automatic discovery on Pi 5/CM5 selects the available GPIO UART0; if it is
absent, setup asks for a verified device instead of selecting the debug UART.
UART repair removes a console assignment only when it resolves to the same
device as the selected flight-controller input. A separate debug console remains.
Do not point MAVLink routing at an active console or assume another carrier
uses these pins. This is host-specific setup, not a fleet-wide serial default.

After reinstalling the companion OS, recheck GPIO overlays, network access and
the new VPN address. Public MDS uses HTTPS without a Git credential. A private
software source requires its authorized read-only credential. Settings
stored on the separate PX4 flight controller do not restore Linux UART settings.
Retire an obsolete deploy key only after verifying its replacement works.

Enrollment records the selected input after successful router configuration.
A skipped or reused router can report an unknown input until native readback
is available; an available serial device alone does not establish that route.

If you want the web dashboard reachable from the LAN or VPN, expose it explicitly:

```bash
sudo ./configure_mavlink_router.sh --install-dashboard \
  --dashboard-listen 0.0.0.0:9070
```

### Reboot

After installation, reboot to start all services:

```bash
sudo reboot
```

## Configuration Files

After installation, key configuration files are:

| File | Purpose |
|------|---------|
| `/etc/mds/local.env` | Per-node runtime overrides (hardware ID, GCS routing, optional GCS API URL, repo/branch overrides, etc.) |
| `/etc/mds/node_identity.json` | Structured machine-readable node manifest for automation, enrollment, and diagnostics |
| `/var/lib/mds/init_state.json` | Installation state tracking |
| `~/.local/share/mds/<mode>/node/config-cache.sqlite3` | Managed receiver selection and configuration receipts; follows `MDS_DATA_ROOT` / `XDG_DATA_HOME` when configured |
| Managed external asset store under the same data root | Verified received fleet/formation, origin and mission objects; no repository data edits |
| `src/params.py` and the typed release registry | Software-owned defaults and internal constants; use **Settings** for registered deployment overrides |

### Source Of Truth

Use these ownership rules consistently:

- **Mission Config** saves the current project’s planned roster, formation and origin in SQLite.
- The normal managed station owns membership and applied formation in its external mode-local database. Companion readers use their verified receiver projection. Legacy file installations retain `config.json` / `swarm.json` and SITL variants only for compatibility; these files are not the managed installation's data source.
- **Fleet Enrollment** records physical enrollment and writes the active station backend on accept, replace or recover.
- `/etc/mds/local.env`: node-local runtime identity and GCS routing source of truth on each companion computer
- `src/params.py`: fallback defaults only; not the normal operator customization point for real hardware
- See [Runtime Config Sources](runtime-config-sources.md) for the full precedence table and ownership model.

Practical consequence:

- changing `MDS_GCS_IP` or `MDS_GCS_API_BASE_URL` belongs in `/etc/mds/local.env`
- enrolling a new node belongs in **Fleet Enrollment**
- replacing a failed airframe in **Fleet Enrollment** updates its active fleet row and the affected formation references
- editing `src/params.py` should be reserved for code-level defaults that apply repo-wide, not for per-deployment runtime state

### Editing Local Configuration

To change drone-specific settings:

```bash
sudo nano /etc/mds/local.env
sudo systemctl restart coordinator
```

To preview or resend the candidate announce payload:

```bash
sudo ./tools/mds_node_announce.sh --dry-run --report-json -
```

## Troubleshooting

See [MDS Init Troubleshooting Guide](mds-init-troubleshooting.md) for common issues.

### Quick Fixes

**Script fails to start:**
```bash
chmod +x tools/mds_node_init.sh
```

**Permission denied:**
```bash
sudo ./tools/mds_node_init.sh
```

**Check installation state:**
```bash
cat /var/lib/mds/init_state.json | jq
```

## Next Steps

1. Confirm MAVLink routing mode (`--mavlink-auto`, explicit headless flags, or intentional manual mode)
2. Set up WiFi manager if using wireless networks
3. Test drone connectivity with the GCS
4. Run first system test

## Related Documentation

- [CLI Reference](mds-init-cli-reference.md) - All command-line options
- [Headless Automation](headless-automation.md) - Fleet provisioning
- [Troubleshooting](mds-init-troubleshooting.md) - Common issues
- [Service Architecture](raspberry-pi-services.md) - Systemd services

---

**Version:** 6.0 | **Last reviewed:** 2026-12-20
