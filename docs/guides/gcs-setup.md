# GCS Server Setup Guide

**Complete guide for setting up the MDS Ground Control Station on Ubuntu/VPS**

---

## Table of Contents

- [Quick Start](#quick-start)
- [First station project](#first-station-project)
- [Repository Options](#repository-options)
- [Manual Setup](#manual-setup)
- [CLI Reference](#cli-reference)
- [Configuration Files](#configuration-files)
- [Firewall Ports](#firewall-ports)
- [Verification](#verification)
- [Troubleshooting](#troubleshooting)
- [Running the Dashboard](#running-the-dashboard)
- [VPN Networking](#vpn-networking)

---

## Quick Start

### Install and open your first station

For this source-install walkthrough, use a fresh Ubuntu 24.04 server with
**8 GB RAM, 20 GB disk**, a `sudo` login and Internet access. Preparing the
dashboard can exceed a 4 GB server's memory. For browser access through SSH,
allow only SSH in the VPS provider’s firewall. The installer opens ports 3030
and 5030 in Ubuntu’s firewall by default.

1. Connect to the server from your computer. Replace the example address and username with the values from your host.

   ```bash
   ssh ubuntu@YOUR_SERVER_IP
   ```

2. On the server, run this line on its own. Type the password you want to use for the MDS dashboard account **admin**, then press Enter. The terminal does not display what you type.

   ```bash
   read -rsp 'MDS admin password: ' mds_admin_password; printf '\n'
   ```

   Save it for the installer in the same terminal. Continue when **Password saved** appears.

   ```bash
   if [[ -n "${mds_admin_password:-}" ]]; then
     sudo install -m 600 /dev/null /root/mds-admin.pass
     printf '%s\n' "$mds_admin_password" | sudo tee /root/mds-admin.pass >/dev/null
     sudo test -s /root/mds-admin.pass && printf 'Password saved\n'
   else
     printf 'No password entered. Repeat the password prompt above.\n'
   fi
   unset mds_admin_password
   ```

3. Run the installer. It reads the dashboard password from the file in step 2.
   A first install downloads dependencies and may take several minutes. Wait
   for **All verifications passed** before continuing. If it stops, use
   [Resume a failed installation](#resume-a-failed-installation).
   This command selects **Start at boot**. Use `--no-autostart` instead if you
   want to start MDS manually each time.

   ```bash
   set -o pipefail
   curl -fsSL https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_gcs.sh | \
     sudo bash -s -- --auth --auth-admin-password-file /root/mds-admin.pass --autostart -y
   ```

4. Open the startup chooser and select **Run now** for this walkthrough.
   Boot startup was selected during installation. Run now starts that systemd
   service immediately, or reuses it if it is already running.

   ```bash
   cd ~/mavsdk_drone_show
   sudo ./tools/mds_gcs_init.sh --run
   ```

5. Open a second terminal **on your computer** and leave this tunnel running. The terminal stays quiet once connected.

   ```bash
   ssh -N -L 3030:127.0.0.1:3030 -L 5030:127.0.0.1:5030 ubuntu@YOUR_SERVER_IP
   ```

   On the computer running the tunnel, open [http://127.0.0.1:3030](http://127.0.0.1:3030). Sign in as **admin** with the password from step 2. The Overview opens in **REAL**. Open **Mission Config** to see your new aircraft roster. For password recovery, see the [sign-in guide](gcs-auth.md).

6. To verify a saved change after restart, use **Mission Config** to add and save an aircraft definition. For **Run now**, run the launcher again on the server and reopen Mission Config. The saved row should still be there.

   ```bash
   cd ~/mavsdk_drone_show
   sudo ./app/linux_dashboard_start.sh
   ```

   For a running systemd installation, restart with `sudo systemctl restart mds-gcs.service` instead. **Run now** reuses an active service.

A new database-backed GCS uses explicit software updates through [GCS Runtime](#gcs-runtime) or the installer. Existing installations with a Git sync service retain that service.

For simulation, continue with [SITL Control](sitl-control.md). To start MDS at boot and keep it running, see [Start at boot](#start-at-boot).

#### Installer options

The wrapper defaults to `~/mavsdk_drone_show` for the user who invoked `sudo`. An advanced installation can override that location with `sudo env MDS_INSTALL_DIR=/srv/customer-mds bash` in the installer pipeline. A wrapper started from a checkout also reads `deployment/defaults.env`.

If setup stops, see the first failed phase and follow [Troubleshooting](#troubleshooting). Keep the same installation directory and runtime account when resuming.

---

## First station project

On a fresh install, MDS creates the project catalog, asset directory and active station database. REAL and SITL each have their own data. Switching back to a mode reopens its saved setup. An existing station keeps its configured storage. Older file-backed installations have a separate migration procedure. [Storage and rollback](runtime-config-sources.md#active-fleet-and-formation)

| First use | What to do | What opens in Mission Config |
| --- | --- | --- |
| Set up actual aircraft | Run the installer, then open **Mission Config** | **Aircraft 0**. Choose **Add aircraft** to define the first one. Enrollment pairs it with a physical board. |
| Explore the software | Start a new installation with `--station-mode sitl` | **Public Demo** with five planned and five station aircraft plus a project show ready for preview. Simulator startup is a separate step. |
| Recover a saved project | After setup choose **Mission Config → Backup → Choose backup ZIP → Restore** | Review the aircraft count and destination before confirming. **Restore previous setup** returns to the preceding project. |

To restore during an unattended first install, run the installer from the software version that supports portable projects. Give it a compatible MDS project ZIP readable by the GCS runtime account.

```bash
sudo ./tools/mds_gcs_init.sh --yes --https --station-mode real --restore-bundle "/backups/team project.zip"
```

The installer verifies the complete bundle, including its attachments. Its receipt distinguishes planned aircraft from the active station roster. A recovered project starts with zero station aircraft on a fresh host. Restore paired-device identities, network access and login separately. A saved standard show travels with its source ZIP, processed paths, plots and available analysis. A saved Custom Show travels with its original CSV, measurements and both preview images. The SITL starter includes a five-slot Skybrush show and one shared custom path. Saved Swarm Trajectory routes and project Settings presets travel with the project. Pending per-aircraft assignments belong to the station. [Project backup contents and screenshots](project-setup.md#export-or-restore)

For a replacement that must retain sign-in, enrolled hardware, pending assignments and verified ULogs, restore the private installation backup. [Station recovery](station-recovery.md)

The data directory defaults to `~/.local/share/mds` under the dashboard account. A default root or `sudo` installation uses the existing root service account. `sudo ./tools/mds_gcs_init.sh --run` launches the dashboard as the recorded account. For a service installation, set `MDS_GCS_RUNTIME_USER` to its service user and optionally set `MDS_DATA_ROOT` to a dedicated absolute directory writable by that account. Launch the dashboard as the same account. Both modes store their data outside the checkout. The installer also prepares one shared enrollment and action-history directory at `<MDS_DATA_ROOT>/runtime`. Existing stations keep their enrollment paths on reinstall. [Migrating an existing station](runtime-config-sources.md#enrollment-and-action-history)

If interrupted, rerun the installer with `--resume`. The installer remembers the selected mode, backup path, data directory and account until setup finishes. Keep the original backup available during recovery. A complete matching store is reused. An incomplete destination or a conflicting backup produces an error identifying the station data to review. Before a host configuration exists, `--force` can start a new installer attempt with different choices. After setup finishes, use Mission Config for subsequent restores. Large projects can be reviewed and restored with the station CLI. [Transfer a large project](project-setup.md#transfer-a-large-project)

Fresh managed installations also prepare Fleet Ops baselines and station policies at `<MDS_DATA_ROOT>/fleet-sidecars`. Existing stations keep their checkout-backed Fleet Ops records until the operator binds a prepared directory. Include the active records in the private station backup. [Fleet Ops storage and migration](runtime-config-sources.md#fleet-ops-sidecar-storage)

For release maintainers, the versioned SITL starter is `assets/starter/sitl-project.zip`. To reproduce it after updating the shipped example, run `python tools/build_sitl_project.py /tmp/new-sitl-project.zip` with an unused output filename. Run the packaging tool in the GCS Python environment with its plotting dependencies. It reads the public fleet example and both stock shows. New installations read the verified bundle directly. Existing projects keep their saved revisions.

## Repository Options

Use the official repository for standard MDS software. A team that maintains its own code can specify a fork or private repository and branch. Either software source can open the station's external project data.

| Software source | Installer option | Access needed for updates |
| --- | --- | --- |
| Public MDS | Default | Public HTTPS, no GitHub account or deploy key |
| Private repository over HTTPS | `--repo-url URL --git-auth-token-file PATH` | A token with repository read access |
| Private repository over SSH | `--repo-url URL --git-ssh-key-file PATH` | A key authorized to read that repository |

A first-time non-interactive private SSH installation needs an authorized key before cloning. The interactive installer can generate a read-only deploy key for that repository. Saving in the project editor creates a local database revision.

For a full customer repo decision tree, see [Custom Repo Workflow](custom-repo-workflow.md).
For a private GitHub repo over HTTPS, use `--git-auth-token-file /path/to/read_only_token`; plain HTTPS alone is not sufficient. For private GitHub repo access over SSH, use `--git-ssh-key-file /path/to/private_key` when you want to reuse an existing repo-scoped or machine-user key. For SITL/private image auth, use [Custom SITL Auth Guide](custom-sitl-auth.md).

---

## Update a station from a chosen software source

Use the installer when changing the repository or branch, or when an update
includes dashboard, launcher, installer or dependency changes. Finish flights,
stop simulators and back up station data first. Use the existing installation
directory and service account. Check that the checkout has no local edits.
For the standard systemd installation, replace `main` with the branch you
reviewed. Use the same repository and branch for the bootstrap and checkout.

```bash
branch=main
set -o pipefail
sudo systemctl stop mds-gcs.service
curl -fsSL "https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/$branch/tools/install_gcs.sh" | \
  sudo bash -s -- --repo-url https://github.com/alireza787b/mavsdk_drone_show.git --branch "$branch" --https --force --yes
```

Wait for **All verifications passed**. If setup stops, use the
[resume instructions](#resume-a-failed-installation). After verification run
`sudo systemctl start mds-gcs.service`. Open **GCS Runtime** and compare the
running revision and software source with your selection. On database-managed
stations, Fleet Ops retains the prior approval until a new worker confirms the
clean checkout, repository, branch, tracking ref and full revision. Restarting
an arbitrary checkout cannot replace an existing approval.

On an installed systemd station, this workflow refreshes the protected recovery worker and keeps the existing GCS boot setting. Use the full installer for releases that change the recovery worker or its bundled files.

If a source change fails, use the installer with the previous repository and
branch at the previously approved revision. The checkout restore command below
is for updates within the same source.

## Manual Setup

### Prerequisites

- **Operating System:** Ubuntu 20.04, 22.04, or 24.04 (recommended: 22.04)
- **Architecture:** x86_64 or arm64/aarch64
- **RAM:** Use 8 GB for source installation. The dashboard build can exhaust a
  4 GB host even though the Node heap limit is 4 GB; the OS and build tooling
  also need memory. Smaller hosts should use a verified prebuilt dashboard.
- **Disk Space:** Minimum 5GB free
- **Network:** Internet access for package downloads
- **Privileges:** Root or sudo access

### Step-by-Step Installation

1. **Clone the repository:**
   ```bash
   git clone -b main https://github.com/alireza787b/mavsdk_drone_show.git
   cd mavsdk_drone_show
   ```

   Or clone the customer repo you intend to operate:
   ```bash
   git clone -b customer-demo git@github.com:yourorg/customer-mds.git
   cd customer-mds
   ```

2. **Run the GCS initialization script:**
   ```bash
   sudo ./tools/mds_gcs_init.sh
   ```

3. **Follow the interactive prompts to:**
   - Set up Python virtual environment
   - Install npm dependencies
   - Configure firewall rules
   - Set up Mapbox token (optional, for map features; see [Mapbox Setup](mapbox-setup.md))

For customer/private repos, prefer a fully explicit command:

```bash
sudo ./tools/mds_gcs_init.sh \
  --repo-url git@github.com:yourorg/customer-mds.git \
  --branch customer-demo
```

---

## CLI Reference

### Mode Selection

| Option | Description |
|--------|-------------|
| `--configure` | Full setup mode (default) |
| `--station-mode real\|sitl` | Choose the first runtime mode on a fresh installation. Default REAL. |
| `--restore-bundle ZIP` | Initialize the chosen mode from an MDS project ZIP. |
| `--run` | Start services only (skip setup) |
| `--autostart` / `--no-autostart` | Enable or disable systemd boot startup. May also be used with `--run` to change it later. |

### Common Options

| Option | Description |
|--------|-------------|
| `--repo-url URL` | Use an explicit repository URL |
| `-y, --yes` | Non-interactive mode (accept defaults) |
| `--dry-run` | Preview changes without executing |
| `--resume` | Continue interrupted setup from last checkpoint |
| `--https` | Use HTTPS for repository (no SSH key needed) |
| `--force` | Rerun installer phases. Existing project data keeps its revisions. |
| `-v, --verbose` | Show detailed output |
| `--debug` | Show debug-level logging |

### Skip Options

| Option | Description |
|--------|-------------|
| `--skip-prereqs` | Skip prerequisite checks |
| `--skip-ntp` | Leave host time service setup to the administrator |
| `--skip-python` | Skip Python installation |
| `--skip-nodejs` | Skip Node.js installation |
| `--skip-repo` | Skip repository clone/update |
| `--skip-firewall` | Skip firewall configuration |
| `--skip-python-env` | Skip virtual environment setup |
| `--skip-nodejs-env` | Skip npm dependencies |
| `--skip-env-config` | Skip .env configuration |

### Examples

```bash
# Full interactive setup
sudo ./tools/mds_gcs_init.sh

# Non-interactive setup with HTTPS
sudo ./tools/mds_gcs_init.sh -y --https

# Explicit custom repo + branch
sudo ./tools/mds_gcs_init.sh --repo-url git@github.com:yourorg/customer-mds.git --branch customer-demo

# Explicit private HTTPS repo + token file
sudo ./tools/mds_gcs_init.sh --repo-url https://github.com/yourorg/customer-mds.git --branch customer-demo --git-auth-token-file /root/.mds_git_read_token

# Explicit private SSH repo + existing read-only key
sudo ./tools/mds_gcs_init.sh --repo-url git@github.com:yourorg/customer-mds.git --branch customer-demo --git-ssh-key-file /root/.ssh/customer_gcs_read_key

# Dry run to preview changes
sudo ./tools/mds_gcs_init.sh --dry-run

# Resume interrupted installation
sudo ./tools/mds_gcs_init.sh --resume

# Skip firewall changes (if using external firewall)
sudo ./tools/mds_gcs_init.sh --skip-firewall

# Optional dashboard login with a headless first-admin password file
printf '%s\n' 'change-this-password' > /root/mds-admin.pass
chmod 600 /root/mds-admin.pass
sudo ./tools/mds_gcs_init.sh \
  --auth \
  --auth-admin-user admin \
  --auth-admin-password-file /root/mds-admin.pass \
  -y
```

---

## Configuration Files

### System Configuration

| File | Purpose |
|------|---------|
| `/etc/mds/gcs.env` | System-wide GCS configuration |
| `/var/lib/mds/gcs_init_state.json` | Installation state (for resume) |
| `/var/log/mds/mds_gcs_init.log` | Installation logs |

### Application Configuration

| File | Purpose |
|------|---------|
| `/etc/mds/dashboard.env` | Station dashboard settings (API host, API ports, public map settings) |
| `requirements.txt` | Python dependencies |
| `app/dashboard/drone-dashboard/package.json` | Node.js dependencies |

The installer creates `dashboard.env` beside `gcs.env` and records its absolute path in `MDS_DASHBOARD_ENV_FILE`. On upgrade it imports the effective public browser settings from the old dashboard’s production dotenv files, including the previous URL and map-token spellings. On a station with a completed installation record, `sudo ./tools/mds_gcs_init.sh --resume` adds the binding while preserving the existing GCS environment, including authentication and ports. The original dashboard files stay available for rollback. Rerunning the installer preserves the station file, including an explicitly empty setting. A missing file at an installed binding is reported during setup and startup.

For most stations, leave the dashboard file as generated. The browser uses its current hostname and the station’s GCS and drone API ports. To use a GCS on a different host, set `REACT_APP_MDS_SERVER_URL` to its scheme and hostname (for example `https://gcs.example.org`). You can include a port in that URL. An explicit `REACT_APP_GCS_PORT` takes precedence over the URL port, followed by the station service port. `REACT_APP_DRONE_PORT` controls the drone API port. Edit `REACT_APP_MAPBOX_ACCESS_TOKEN` to use a public Mapbox token, or set `REACT_APP_MAP_PROVIDER=leaflet` to use Leaflet.

Restart the dashboard service and reload the browser. The browser receives these five public settings. Keep station credentials in their existing secret stores. The installer reuses a compatible software artifact or builds from source in the runtime user’s cache. Include the dashboard settings file in the **station** backup. A project import keeps the receiving station’s connection and map settings.

### Example `/etc/mds/gcs.env`

```bash
# MDS GCS Configuration
MDS_GCS_API_PORT=5030

# Station storage (example service account)
MDS_MODE=real
MDS_ACTIVE_CONFIG_BACKEND=sqlite
MDS_DATA_ROOT=/home/mds/.local/share/mds

# Software checkout
MDS_REPO_URL=https://github.com/alireza787b/mavsdk_drone_show.git
MDS_BRANCH=main
MDS_GIT_AUTO_PUSH=false
MDS_INSTALL_DIR=~/mavsdk_drone_show

# Dashboard Settings
MDS_DASHBOARD_PORT=3030
MDS_DASHBOARD_ENV_FILE=/etc/mds/dashboard.env

# Optional Dashboard/API Auth
MDS_AUTH_ENABLED=false
MDS_API_AUTH_ENABLED=false
MDS_AUTH_USERS_FILE=/etc/mds/auth/users.json
MDS_API_TOKENS_FILE=/etc/mds/auth/api_tokens.json
MDS_AUTH_SESSION_SECRET_FILE=/etc/mds/auth/session_secret
MDS_AUTH_CSRF_SECRET_FILE=/etc/mds/auth/csrf_secret
MDS_AUTH_SESSION_TTL_HOURS=12
MDS_AUTH_SECURE_COOKIES=false
MDS_AUTH_CSRF_ENABLED=true

# Virtual Environment
MDS_VENV_PATH=~/mavsdk_drone_show/venv
```

Use [Runtime Config Sources](runtime-config-sources.md) as the source of truth
for what belongs in `/etc/mds/gcs.env`, what belongs in `/etc/mds/local.env`,
what belongs in repo files such as `deployment/defaults.env`, `config.json`,
`swarm.json`, and what still remains runtime policy in `src/params.py`.

On older GCS installations with `git_sync_mds.service`, the unit also reads `/etc/mds/gcs.env`, so repo,
branch, install-dir, and auth changes written by `mds_gcs_init.sh` are reused
by later boot-time/runtime sync without requiring a second hidden env file.
Fresh GCS bootstrap now reconciles that service as an explicit `services`
phase after `env_config`, so a new host does not need a separate manual
post-install repair to make self-update functional.

Optional dashboard/API authentication is covered in [GCS Auth Guide](gcs-auth.md).
The default remains open for isolated demos; customer/operator-visible
deployments should enable dashboard login and keep full machine API auth staged
until drone/agent token provisioning is tested.

---

## Firewall Ports

### Ports Opened By `mds_gcs_init.sh`

| Port | Protocol | Purpose |
|------|----------|---------|
| 22 | TCP | SSH access |
| 5030 | TCP | GCS API Server (FastAPI) |
| 3030 | TCP | React Dashboard |
| 14550 | UDP | GCS MAVLink (from drones) |

### Optional Or Local-Only Ports

These are not opened by default anymore. Add them manually only when your workflow actually needs them:

| Port | Protocol | Purpose |
|------|----------|---------|
| 24550 | UDP | Remote GCS / QGroundControl via router or VPN |
| 34550 | UDP | Legacy server-side router listen port |
| 14540 | UDP | Local MAVSDK SDK endpoint |
| 12550 | UDP | Local telemetry endpoint |
| 14569 | UDP | Optional local `mavlink2rest` target |

### Manual Firewall Configuration

If you skipped firewall setup or need to configure manually:

```bash
# Using UFW
sudo ufw allow 22/tcp
sudo ufw allow 5030/tcp
sudo ufw allow 3030/tcp
sudo ufw allow 14550/udp
sudo ufw enable
```

If you intentionally use multi-GCS/QGroundControl or custom local consumers, open the extra UDP ports explicitly:

```bash
sudo ufw allow 24550/udp
sudo ufw allow 34550/udp
sudo ufw allow 14540/udp
sudo ufw allow 12550/udp
sudo ufw allow 14569/udp
```

---

## Verification

For host clock startup status and NTP source recovery, see the shared
[Host time synchronization](runtime-config-sources.md#host-time-synchronization) guide.

### Check Installation Status

Minimal supervisors may omit `HOME`. Bootstrap resolves the existing
`MDS_USER_HOME` override or the operating-system passwd entry without changing
the process's `HOME`; SSH/known-hosts paths follow that resolved identity.

```bash
# View state file
cat /var/lib/mds/gcs_init_state.json | jq .

# Check log file
tail -50 /var/log/mds/mds_gcs_init.log

# Verify Python environment
source ~/mavsdk_drone_show/venv/bin/activate
python -c "import fastapi; print('FastAPI OK')"
python tools/mavsdk_runtime.py python-check

# Verify Node.js environment
ls ~/mavsdk_drone_show/app/dashboard/drone-dashboard/node_modules | head -5

# Verify GCS storage ownership
grep -E '^MDS_(ACTIVE_CONFIG_BACKEND|DATA_ROOT)=' /etc/mds/gcs.env
```

A fresh SQLite installation writes the retired `MDS_GIT_AUTO_PUSH=false` compatibility value. Check `MDS_ACTIVE_CONFIG_BACKEND=sqlite` and the intended `MDS_DATA_ROOT` in the same file.

### Run Diagnostic Check

```bash
cd ~/mavsdk_drone_show/app
./linux_dashboard_start.sh --check
```

---

## Troubleshooting

### Resume a failed installation

Stop at the first failed phase; do not try to launch an incomplete installation.
For **Admin password file is empty** or **password is required**, repeat
Quick Start step 2 in the same terminal and wait for **Password saved**.

If a dependency download reports a connection or TLS error, restore a working
Internet connection and retry the failed installation once. Keep certificate
verification enabled and keep the dependency lockfile unchanged.

If the dashboard build reports **out of memory** or **process exited too early**,
check the reported diagnostic log. If it confirms memory exhaustion, resize
the server to 8 GB RAM in the hosting provider's controls, then reconnect.
Do not change Node packages or the build command to work around missing memory.

```bash
cd ~/mavsdk_drone_show
sudo ./tools/mds_gcs_init.sh --resume --auth --auth-admin-password-file /root/mds-admin.pass --autostart -y
```

Resume keeps completed setup phases and retries the failed ones. Continue only
after **All verifications passed**. If the same error returns, keep the reported
diagnostic log and `/var/log/mds/mds_gcs_init.log` for support. Share logs after
checking them for private details; never share the password file.

Keep the startup option you originally chose: the example retries **Start at
boot**. Use `--no-autostart` for manual startup. Without either option, Resume
preserves systemd's existing policy; a startup choice not yet applied before a
failure needs its option repeated.

### SSH Key Issues

**Problem:** SSH authentication fails when cloning repository.

**Solutions:**
1. **Use HTTPS instead:**
   ```bash
   sudo ./tools/mds_gcs_init.sh --https
   ```

2. **Verify deploy key is added to GitHub:**
   - Go to repository Settings > Deploy keys
   - Ensure the key from `~/.ssh/mds_gcs_deploy_key.pub` is added
   - Leave "Allow write access" unchecked

3. **Test SSH connection:**
   ```bash
   ssh -T git@github.com
   ```

4. **Verify the configured repo and branch, not just GitHub in general:**
   ```bash
   grep '^MDS_REPO_URL=' /etc/mds/gcs.env
   grep '^MDS_BRANCH=' /etc/mds/gcs.env
   git -C ~/mavsdk_drone_show remote -v
   git -C ~/mavsdk_drone_show branch --show-current
   ```

### Port Conflicts

**Problem:** Port already in use error.

**Solution:**
```bash
# Find process using port
sudo lsof -i :5030
# or
sudo netstat -tlnp | grep 5030

# Kill the process
sudo kill -9 <PID>
```

### Python Environment Issues

**Problem:** Virtual environment creation fails.

**Solutions:**
1. **Install Python venv module:**
   ```bash
   sudo apt-get install python3.11-venv
   ```

2. **Remove corrupted venv and retry:**
   ```bash
   rm -rf ~/mavsdk_drone_show/venv
   sudo ./tools/mds_gcs_init.sh --resume
   ```

### Dashboard source build failures

A source build runs `npm ci` with the release lockfile in the dashboard service account’s cache. Check the first npm error in the installer output, available disk space, the Node version, and registry access from that account. Retry installation with `--resume` after correcting the cause. The verified prebuilt path can be used on hosts with limited RAM or offline npm access. [Prebuilt deployment](#prebuilt-only-production-deployment)

### Resume Interrupted Installation

If installation was interrupted:
```bash
sudo ./tools/mds_gcs_init.sh --resume
```

This will continue from the last completed phase.

---

## Running the Dashboard

After successful installation, start the dashboard:

### Quick Start

```bash
cd ~/mavsdk_drone_show/app

# SITL mode (simulation) - development mode, runs in tmux by default
# The station serves the prepared dashboard. The development backend runs in a single process.
./linux_dashboard_start.sh --sitl

# Real mode (hardware drones)
./linux_dashboard_start.sh --real
```

### Common Options

| Option | Description |
|--------|-------------|
| `--sitl` | Simulation mode (no real drones) |
| `--real` | Hardware mode (real drones) |
| `--prod` | Production mode (optimized builds) |
| `--dev` | Development backend. Installed dashboards use the prepared build. Standalone frontend development supports React hot reload. |
| `--rebuild` | Force rebuild React app |
| `--require-prebuilt-dashboard` | Production only: verify an exact provenance-bound dashboard artifact and refuse npm/build work during startup |
| `--status` | Show current status |
| `-n` | Do NOT use tmux |
| `--help` | Show all options |

### Examples

```bash
# Development with simulation
./linux_dashboard_start.sh --sitl

# Production with simulation
./linux_dashboard_start.sh --prod --sitl

# Production with real drones
./linux_dashboard_start.sh --prod --real

# Production with a previously verified CI- or build-host artifact
./linux_dashboard_start.sh --prod --real --require-prebuilt-dashboard

# Check status
./linux_dashboard_start.sh --status
```

### Prebuilt-Only Production Deployment

Use `--require-prebuilt-dashboard` on a production host where frontend builds
are prohibited or too expensive. The release quality gate already compiles and
tests the dashboard. A designated build host may package the same exact tree
with `--provider hetzner`; both paths retain an artifact named
`dashboard-build-<full-commit-sha>` containing:

- `build/`, with no `.env`, dependency tree, source map, or credential file
- `mds-dashboard-build-manifest.json`, binding the complete bundle tree to the
  repository, builder provider, full commit SHA, branch ref, product version, package
  lock, compile-input profile, file count, and content hashes
- `SHA256SUMS` for the compressed transfer archive

When the workflow creates a GitHub release, that exact archive and checksum are
also attached as durable release assets; the seven-day limit applies only to
ordinary branch/run artifacts.

For a customer/private checkout, use the artifact produced by that private
repository's successful quality-gate run. An official-repository artifact has
different repository and commit provenance and is intentionally rejected.
The authenticated GitHub download is the trust boundary; the bundled manifest
and checksum detect source/content or transfer mismatch but are not an
independent signature. Do not accept a re-hosted bundle unless its checksum or
signature arrives through a separately trusted channel.

Deployment sequence:

1. Confirm the target checkout is clean, on the intended branch and exact
   commit, and that its private CI quality gate is green.
2. On an authenticated control workstation, download the matching
   `dashboard-build-<full-commit-sha>` artifact with GitHub CLI or the Actions
   UI. Do not install GitHub credentials on the production GCS just to fetch it.
3. Run `sha256sum --check SHA256SUMS`, transfer the archive over a verified SSH
   connection, verify the checksum again on the GCS, and extract it into a
   staging directory on the same filesystem as the dashboard checkout.
4. Keep the current `build/` as a rollback copy, move the staged `build/` into
   place, and run:

   ```bash
   bash app/linux_dashboard_start.sh \
     --prod --real --require-prebuilt-dashboard
   ```

5. Verify `/health`, `/ping`, the dashboard HTML, runtime mode, and displayed
   source provenance before deleting the single rollback copy.

The flag is fail-closed. It is incompatible with `--rebuild` and
`--overwrite-ip`, requires production mode, and treats exact manifest
provenance plus the full build-tree hash as authoritative. This avoids false
rejections caused by timestamps being different across the CI runner, Git
checkout, archive, and production host. If the bundle is missing, stale,
altered, from another repository/commit/ref, or built from another package lock
or compile-input profile, the launcher exits before port or tmux teardown and
does not invoke Node, npm, frontend dependency installation, or a React build.
Install the correct artifact instead of touching timestamps or bypassing the
check.

Operational note: the FastAPI backend currently keeps heartbeats, command tracking, telemetry polling, and other live runtime state in process memory. For that reason:
- `--prod` intentionally runs a single Gunicorn worker
- `--sitl` / `--dev` now keep the backend single-process by default as well
- backend auto-reload is an explicit debug override only: `export MDS_GCS_BACKEND_RELOAD=true`
- when you change host-local runtime mode, use GCS Runtime or relaunch the
  canonical launcher so the process restarts cleanly in the target mode instead
  of trying to mix SITL and real heartbeats in one long-lived backend process

### GCS Runtime

The dashboard GCS Runtime page is the host-local control surface for the GCS
process. It is intentionally narrow:

- save host-local mode (`MDS_MODE`)
- show running vs configured drift
- schedule a controlled relaunch through the canonical launcher
- expose repo/auth, MAVLink, and connectivity health summaries with guide links

Current operator rules:

- use GCS Runtime for host-local GCS behavior only
- use Mission Config for saved aircraft definitions and the formation editor for formation data. On fresh installations these use station storage. Use Enrollment to pair an actual device.
- do not treat GCS Runtime as the place to edit raw GitHub secrets
- **Update GCS** checks the configured remote, then applies the reviewed revision to the checkout it inspected. It is also available when the last cached tracking reference matches the installed code; the server checks again before deciding whether an update is needed.
  If the local checkout changes before the update starts, review it again.
  Use the manual update path for launcher, frontend, tooling, or dependency changes.
  The station keeps its previous software approval until a new GCS process
  verifies the clean revision, repository, branch and tracking reference.
  If you see **Update unconfirmed**, use **Check again** to read the result
  without starting another update.

If a reviewed update leaves the GCS unable to start, stop it and restore the
previous software as the account that runs the station. For the standard
systemd installation, run these from the MDS checkout:

```bash
sudo systemctl stop mds-gcs
sudo bash app/linux_dashboard_start.sh --restore-previous-software
sudo systemctl start mds-gcs
```

For a station started manually, use `bash app/linux_dashboard_start.sh --stop`,
run the same restore option as that user, then start with `--prod`. The
receipt limits the restore to the interrupted update and its previous
revision. After startup, **GCS Runtime** reports **Previous software restored**
when the previous revision is running.

When switching between SITL and real mode:

- save the desired mode first
- apply the restart so the backend comes back up cleanly in the new mode
- the launcher now injects the current runtime env into the fresh tmux session
  before starting the backend, so long-lived tmux server state no longer keeps
  an old `MDS_MODE`
- stop old SITL containers if you are leaving SITL; the backend now fences
  mode-mismatched heartbeats at intake, but explicit cleanup is still the right
  operational practice

When using the constrained GCS self-update path:

- the checkout must be clean and tracking a remote branch
- the fetched upstream must be fast-forward-only
- pending changes must stay off blocked surfaces such as:
  - `app/`
  - `tools/`
  - files installed with the protected station recovery worker
  - dependency manifests like `package.json`, `requirements*.txt`,
    `pyproject.toml`
- GCS Runtime will refuse those blocked updates and tell the operator to use
  the manual update workflow instead

### Start at boot

On Ubuntu, the single `mds-gcs.service` runs the dashboard and API at boot and
restarts them if either process exits. Interactive installation asks **Startup**:
choose **Start at boot** or **Manual startup**. Unattended installation accepts
`--autostart` or `--no-autostart`; omitting both preserves the current systemd
policy. A fresh unattended install without either option remains manual.

To change it later, open the same setup chooser and select **Start at boot**
or **Disable start at boot**.
An installed service keeps its existing account and configuration. A new
service uses the default root account. Boot startup takes effect on the next
server boot. **Run now** starts the same service immediately when boot startup
is enabled.

```bash
cd ~/mavsdk_drone_show
sudo ./tools/mds_gcs_init.sh --run
```

Open the dashboard through the same SSH tunnel. The service uses the mode saved
in **Diagnose → Runtime**, and **Save + restart** restarts the service. View logs
with `sudo journalctl -u mds-gcs.service -f`. Existing deployments with their own
service units should continue using those units.

For unattended changes, use the same entry point:

```bash
sudo ./tools/mds_gcs_init.sh --run --autostart -y
# Or disable future boot startup without stopping the current session:
sudo ./tools/mds_gcs_init.sh --run --no-autostart -y
```

Systemd's enabled state is the saved startup choice; MDS does not keep a second
startup preference in its database or create a cron/tmux boot supervisor.
The manual Run now session and systemd service use the same station account,
configuration and databases. After enabling boot startup, reboot at a suitable
time with `sudo reboot` to verify startup. An earlier manual session ends at
reboot; do not start a second supervisor alongside it.

### Service quick reference

The installer also lists these commands in `./tools/mds_gcs_init.sh --help`.

| Task | Command |
| --- | --- |
| Boot startup state | `systemctl is-enabled mds-gcs.service` |
| Running state | `sudo systemctl status mds-gcs.service` |
| Start now | `sudo systemctl start mds-gcs.service` |
| Restart | `sudo systemctl restart mds-gcs.service` |
| Stop until started again or next boot | `sudo systemctl stop mds-gcs.service` |
| Recent logs | `sudo journalctl -u mds-gcs.service -n 50 --no-pager` |
| Follow logs | `sudo journalctl -u mds-gcs.service -f` |

Use service commands once systemd owns the running station. Manual tmux logs
are separate; they are used only for a Run now session outside systemd.

### Managing the Services

For a manual session, use the launcher from Quick Start. To return to manual
operation after enabling auto-start, first run `sudo systemctl disable --now mds-gcs.service`.

```bash
# View running services started with sudo
sudo tmux attach -t MDS-GCS

# Detach from tmux: Ctrl+B, then D

# Stop all services
sudo tmux kill-session -t MDS-GCS
```

### Access Points

After starting:
- **React Dashboard:** http://YOUR_SERVER_IP:3030
- **GCS API Server:** http://YOUR_SERVER_IP:5030
- **API Health Check:** http://YOUR_SERVER_IP:5030/api/v1/system/health

---

---

## VPN Networking

For drones to communicate with your GCS over the internet, both must be on the same VPN network.

### Recommended: NetBird

NetBird provides secure, easy-to-setup networking:

```bash
# Install on GCS
curl -fsSL https://pkgs.netbird.io/install.sh | sh
sudo netbird up
```

After connecting:
1. Note your NetBird IP (typically `100.x.x.x`)
2. Use this IP as `GCS_IP` when configuring drones
3. Install NetBird on each drone and connect to the same network

See [NetBird Setup Guide](netbird-setup.md) for detailed instructions.

### Network Architecture

```
GCS Server (192.0.2.1) ◄──NetBird VPN──► Drone 1 (192.0.2.2)
                        ◄──────────────► Drone 2 (192.0.2.3)
                        ◄──────────────► Drone N (100.64.0.N)
```

---

## Next Steps

1. **Configure Mapbox Token** (optional): Edit `.env` file to add your Mapbox access token for map features
2. **Set up VPN Networking**: See [NetBird Setup](netbird-setup.md) for secure drone-GCS communication
3. **Set up MAVLink Routing**: See [MAVLink Routing Setup](mavlink-routing-setup.md)
4. **Configure Companion Nodes**: See [MDS Init Setup](mds-init-setup.md) for companion-computer hardware
5. **Review Runtime Config Ownership**: See [Runtime Config Sources](runtime-config-sources.md)
6. **Review Fleet Sync / Secret Handling**: See [Fleet Sync And Secrets](fleet-sync-and-secrets.md)
7. **Review SITL Guide**: See [SITL Comprehensive Guide](sitl-comprehensive.md) for simulation testing

---

**Last reviewed:** December 20, 2026 · MDS 6.0
