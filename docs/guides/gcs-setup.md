# Install a ground station

Set up the Linux host that serves the MDS dashboard. You can open its browser
interface from your own computer.

Previous: [How MDS fits together](concepts.md)

## Quick start

Use Ubuntu 24.04 with **8 GB RAM, 20 GB free disk**, Internet access and a root
or sudo login. Source installation builds the dashboard; a 4 GB server can run
out of memory during that build. The reviewed Python versions are **3.11–3.13**.
Use a supported host rather than replacing the operating system's Python.

1. **On your computer**, connect to the server. Use your own login and address:

   ```bash
   ssh ubuntu@YOUR_SERVER_IP
   ```

2. **In the server terminal**, run the installer:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_gcs.sh | sudo bash
   ```

   Choose a password for the dashboard's **admin** account when asked. What you
   type stays hidden. There is no shared default password. Reinstalling keeps
   existing accounts. Setup can take several minutes; continue only when its
   verification succeeds.

3. Choose **Start at boot** to start the station after server reboots, or
   **Manual startup** to start it yourself. Choose **Run now** when asked to
   open it this time. These are separate choices.

4. **In your browser**, open the **Dashboard URL** printed by the installer.
   Sign in as **admin** with your chosen password. You should see Overview
   and the station's mode. A fresh station starts in **REAL**.

If you left it stopped, use the directory printed by setup (normally
`~/mavsdk_drone_show` for your login) and open the startup chooser:

```bash
cd ~/mavsdk_drone_show
sudo ./tools/mds_gcs_init.sh --run
```

Choose **Run now**. It starts the same `mds-gcs.service` used by boot startup.

## Choose your next step

| What you want to do | Continue with |
| --- | --- |
| Explore with simulated aircraft | [Run a simulation](sitl-comprehensive.md) |
| Connect a real aircraft's Linux computer | [Enroll a companion](mds-init-setup.md) |
| Recover data from another station | [Restore a protected station backup](station-recovery.md) |
| Reset a forgotten dashboard password | [Password recovery](gcs-auth.md) |

## First station project

A fresh REAL station has an empty roster. Add aircraft through **Enrollment**
or define them in **Mission Config**. SITL mode has a **Public Demo** project
with five saved aircraft definitions and show previews; simulators start
separately. Modes keep separate data. [Project setup and project ZIP transfer](project-setup.md)

## Browser access

On the GCS computer, use the printed localhost URL. From another computer,
use the server's reachable LAN or VPN address. Direct access requires both
the dashboard port (normally TCP 3030) and API port (normally TCP 5030) through
the host and provider firewalls. Restrict access to your intended network.
Use trusted networking or HTTPS for sign-in over a remote connection.

### Optional SSH tunnel

Use a tunnel when the server's web ports are private or you prefer SSH access.
In a second terminal **on your computer**, keep this command running:

```bash
ssh -N -L 3030:127.0.0.1:3030 -L 5030:127.0.0.1:5030 ubuntu@YOUR_SERVER_IP
```

Open [http://127.0.0.1:3030](http://127.0.0.1:3030) on that computer. No tunnel is
needed when the direct URL already works. A companion still needs the GCS's
reachable LAN or VPN address; it cannot use your browser's localhost tunnel.

## Status and logs

Run these **on the GCS server**:

```bash
sudo systemctl status mds-gcs.service
sudo journalctl -u mds-gcs.service -n 50 --no-pager
```

For live logs use `sudo journalctl -u mds-gcs.service -f`. Use **Diagnose →
Runtime** in the dashboard to check the running mode and software.

## Resume a failed installation

Read the first failed phase. Correct that cause before starting the dashboard.
For a download failure, restore connectivity; for confirmed build-memory
exhaustion, resize the host to 8 GB. Keep the existing directory and account:

```bash
cd ~/mavsdk_drone_show
sudo ./tools/mds_gcs_init.sh --resume
```

Resume retries incomplete setup. Keep `/var/log/mds/mds_gcs_init.log` if it
fails again. Review private details before sharing logs. An unsupported
Python version needs a supported host/interpreter, not a bypass of the check.

## Start at boot

Use `sudo ./tools/mds_gcs_init.sh --run` from the installed directory to change
the startup choice or run the station now. Check the saved boot setting with
`systemctl is-enabled mds-gcs.service`. Disabling boot startup leaves the
current session running.

## Advanced deployment

[Custom software, prebuilt dashboards and runtime updates](gcs-deployment-reference.md)
· [Machine authentication and roles](gcs-auth-reference.md)
· [VPN setup](netbird-setup.md)
· [Storage and configuration ownership](runtime-config-sources.md)

<a id="repository-options"></a>
<a id="manual-setup"></a>
<a id="cli-reference"></a>
<a id="configuration-files"></a>
<a id="application-configuration"></a>
<a id="prebuilt-only-production-deployment"></a>
<a id="gcs-runtime"></a>

Existing deployment and configuration links continue in the
[GCS deployment reference](gcs-deployment-reference.md).

<a id="firewall-ports"></a>

Firewall scope: TCP 22 for SSH, TCP 3030/5030 for browser/API access, and UDP
14550 where the GCS's MAVLink workflow requires it. Other MAVLink consumers
have their own endpoints; use the [routing reference](mavlink-routing-setup.md)
rather than opening every UDP port.

Next: [Simulation](sitl-comprehensive.md) · [Companion enrollment](mds-init-setup.md)
· [Station recovery](station-recovery.md)
