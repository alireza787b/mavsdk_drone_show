# GCS deployment reference

For a first station, follow [Install a ground station](gcs-setup.md). This reference covers custom software, unattended setup, prebuilt dashboards and runtime maintenance.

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
[resume instructions](gcs-setup.md#resume-a-failed-installation). After verification run
`sudo systemctl start mds-gcs.service`. Open **GCS Runtime** and compare the
running revision and software source with your selection. On database-managed
stations, Fleet Ops retains the prior approval until a new worker confirms the
clean checkout, repository, branch, tracking ref and full revision. Restarting
an arbitrary checkout cannot replace an existing approval.

The managed launcher automatically prepares the React dashboard before serving
it. It reuses a verified matching release artifact or cached build, or builds
the current source in the service user's cache when needed. Public dashboard
settings remain separate from that bundle. At startup, the backend compares the
actual local HTTP index, application scripts and public settings with the
current verified build in a bounded background check. Recovery API startup does
not wait for the dashboard. **Software details → Dashboard at startup** reports
that result separately from the backend source approval. **Unverified** means
the launch did not supply managed-dashboard evidence; **Needs review** means
the served files or settings could not be confirmed. **Check again** on an
unconfirmed update repeats the same bounded diagnostic without another update
or restart. Inspect service logs if the mismatch remains.

On an installed systemd station, this workflow refreshes the protected recovery worker and keeps the existing GCS boot setting. Use the full installer for releases that change the recovery worker or its bundled files.

If a source change fails, use the installer with the previous repository and
branch at the previously approved revision. The checkout restore command below
is for updates within the same source.

## Installer options

Run `sudo ./tools/mds_gcs_init.sh --help` from the installed checkout for the
current CLI. The public wrapper uses the invoking sudo user's home by default;
`MDS_INSTALL_DIR` can select an explicit directory. Keep the existing directory
and runtime account on repair. A wrapper started from a checkout also reads
`deployment/defaults.env`.

For automation, explicitly select `--autostart` or `--no-autostart` when changing
the boot setting. Omitting both preserves its existing policy. A fresh
unattended install remains manual unless boot startup is selected. Use the
interactive `--run` chooser to start now; a boot-policy flag does not imply an
immediate start. [First-run and service help](gcs-setup.md)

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
MDS_INSTALL_DIR=/home/mds/mavsdk_drone_show

# Dashboard Settings
MDS_DASHBOARD_PORT=3030
MDS_DASHBOARD_ENV_FILE=/etc/mds/dashboard.env

# Optional Dashboard/API Auth
MDS_AUTH_ENABLED=true
MDS_API_AUTH_ENABLED=false
MDS_AUTH_USERS_FILE=/etc/mds/auth/users.json
MDS_API_TOKENS_FILE=/etc/mds/auth/api_tokens.json
MDS_AUTH_SESSION_SECRET_FILE=/etc/mds/auth/session_secret
MDS_AUTH_CSRF_SECRET_FILE=/etc/mds/auth/csrf_secret
MDS_AUTH_SESSION_TTL_HOURS=12
MDS_AUTH_SECURE_COOKIES=false
MDS_AUTH_CSRF_ENABLED=true

# Virtual Environment
MDS_VENV_PATH=/home/mds/mavsdk_drone_show/venv
```

Use [Runtime Config Sources](runtime-config-sources.md) as the source of truth
for what belongs in `/etc/mds/gcs.env`, what belongs in `/etc/mds/local.env`,
what belongs in repo files such as `deployment/defaults.env`, `config.json`,
`swarm.json`, and what still remains runtime policy in `src/params.py`.

On older GCS installations with `git_sync_mds.service`, the unit also reads `/etc/mds/gcs.env`, so repo,
branch, install-dir, and auth changes written by `mds_gcs_init.sh` are reused
by later boot-time/runtime sync without requiring a second hidden env file.
Fresh database-backed installations use explicit software updates through
GCS Runtime or the installer; they do not require a separate Git sync service.

Optional dashboard/API authentication is covered in [GCS Auth Guide](gcs-auth.md).
Fresh interactive installs configure dashboard login. Machine API authentication is a separate setting; provision companion and integration credentials before enabling it.

---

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
  The waiting indicator follows the update and reconnection; success requires
  both the reviewed backend worker and its verified served dashboard. A
  **Dashboard unconfirmed** result keeps that distinction visible. The button
  still refuses frontend and dependency changes; use the installer above for
  those releases so their required build and setup stages run.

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
