# GCS authentication reference

Fresh interactive GCS installation configures dashboard sign-in with one
admin password prompt. Browser sign-in and machine API authentication are
separate. An explicitly open profile remains available for an isolated, trusted
lab or SITL network and emits a warning at startup. Do not expose that profile
to an untrusted network.

When the installer is rerun unattended on an existing station, it reads and preserves the installed authentication mode, secret paths and session settings. Use an explicit --auth, --no-auth, --api-auth or --no-api-auth option when an intentional change is required.

## Security Modes

| Mode | Env | Intended use |
|------|-----|--------------|
| Trusted lab/demo | `MDS_AUTH_ENABLED=false`, `MDS_API_AUTH_ENABLED=false` | local development and isolated SITL on a trusted network |
| Dashboard login | `MDS_AUTH_ENABLED=true`, `MDS_API_AUTH_ENABLED=false` | recommended first production step; humans log in, existing drone/API flows keep working |
| Full API auth | `MDS_AUTH_ENABLED=true`, `MDS_API_AUTH_ENABLED=true` | advanced locked-down deployments where drones, agents, and scripts use bearer tokens |

Dashboard login and API bearer-token enforcement are deliberately separate.
This lets a fleet turn on human login without breaking existing companion-node
heartbeats, bootstrap announce calls, or field debugging tools.

## Source Of Truth

Auth configuration belongs in `/etc/mds/gcs.env` on the GCS host:

```bash
MDS_AUTH_ENABLED=true
MDS_API_AUTH_ENABLED=false
MDS_AUTH_USERS_FILE=/etc/mds/auth/users.json
MDS_API_TOKENS_FILE=/etc/mds/auth/api_tokens.json
MDS_AUTH_SESSION_SECRET_FILE=/etc/mds/auth/session_secret
MDS_AUTH_CSRF_SECRET_FILE=/etc/mds/auth/csrf_secret
MDS_AUTH_SESSION_TTL_HOURS=12
MDS_AUTH_SECURE_COOKIES=false
MDS_AUTH_CSRF_ENABLED=true
```

Secret state stays under `/etc/mds/auth/`. The user store contains password
hashes, stable account IDs and local session revocation records. API tokens are
stored as hashes. The station shows each plaintext token once at creation.

Signing out ends the current browser session. Changing account access or
resetting a password ends that account’s older sessions. A password change
from the signed-in profile gives the current browser a fresh session.

Do not commit `/etc/mds/auth/*` or raw passwords/tokens to git.

Auth env keys are also registered in the canonical environment registry:

- registry: `resources/config/mds_env_registry.json`
- reference: [MDS Environment Registry](../reference/mds-environment-registry.md)

The registry records which auth keys are editable, which require GCS restart,
and which values are secrets. Raw token/password values must not be exposed
through the dashboard, API payloads, Docker images, or git-tracked files.

In **Settings → Ground station**, open **Sign-in duration (hours)** to review
and save a whole number from 1 to 720 (default 12). The editor shows the saved
value and the duration currently used by authentication. A running value marked
`default` means the service inherited 12 hours or fell back to it after an invalid value. Restart the station
to apply a saved change. A shorter running duration also expires existing
sessions whose age exceeds that duration. The receiving station retains this
policy, its accounts and signing keys when a project backup is restored.
Ground station profile import/export can carry an explicit saved duration.

Open **Dashboard login enabled**, **Secure cookies**, or **CSRF protection
enabled** in the same Settings group to compare **Saved** with **Running**.
The running value shows the station policy, including the default used when
an installed value is missing or invalid. A change takes effect after a
station restart. These choices belong to the receiving station and stay
with it when restoring a project backup.

## Bootstrap

Fresh interactive GCS setup enables dashboard login and asks once for the
first admin password. The username defaults to `admin`; `--auth-admin-user`
selects another name. Existing accounts are preserved:

```bash
sudo ./tools/mds_gcs_init.sh
```

Headless setup can enable auth with an already provisioned, nonempty root-only
password file. Create that file through your protected provisioning system,
not by putting a plaintext password into shell history:

```bash
sudo ./tools/mds_gcs_init.sh \
  --auth \
  --auth-admin-user admin \
  --auth-admin-password-file /root/mds-admin.pass \
  -y
```

For the stricter machine-token mode:

```bash
sudo ./tools/mds_gcs_init.sh --auth --api-auth -y
```

Only enable `--api-auth` after drones, agents, and field scripts have a planned
token distribution path.

## Dashboard UI

![MDS sign-in screen](../assets/operator-workspaces/sign-in.png)

Enter your assigned **Username** and **Password**, then choose **Sign in**. Saved credentials can fill both fields. **Sign-in help** opens the account recovery guide. If the first connection fails, use **Retry** to check access again.

When dashboard auth is enabled:

- unauthenticated users see the sign-in form
- the sidebar shows the current signed-in user
- Runtime Admin shows dashboard/API auth posture
- admins can create/disable users and create/revoke API tokens
- active API tokens are shown by default; revoked token records remain available
  behind a compact audit toggle so short-lived debug/verification tokens do not
  clutter the normal operator view
- signed-in users can open their sidebar profile and change their own password
- viewer users are read-only
- operator users can use normal operator actions but cannot manage auth/runtime administration

If auth is enabled but no admin user exists, the login page shows the SSH
recovery command instead of leaving the operator guessing.

Shared observation sockets use the same read authority as HTTP, validate browser
Origin and periodically recheck credentials. Modern v1 clients use browser
cookies or authorization headers, not bearer tokens in URLs. Expiry requires
renewed login, not repeated radio reconnects. See the
[GCS API stream contract](../apis/gcs-api-server.md) for bounds and legacy support.

## SSH Recovery CLI

For a forgotten browser password, use the short [password recovery guide](gcs-auth.md).

Use the CLI when the browser session is broken, a password is lost, or the first
admin user was not created during bootstrap.

On a station configured with a non-root `MDS_GCS_RUNTIME_USER`, the CLI runs
auth-store commands as that account, even when invoked using `sudo`. The
installer and CLI can read an explicitly supplied root-only password file
before dropping privilege. Configuration toggles still run as the invoking
administrator. Restored auth stores and their containing directories must be
accessible to the configured account: if they are not, the command stops
rather than replacing unreadable records or changing their ownership.

```bash
sudo ./venv/bin/python tools/mds_auth_admin.py status
sudo ./venv/bin/python tools/mds_auth_admin.py add-user admin --role admin
sudo ./venv/bin/python tools/mds_auth_admin.py set-password admin
sudo ./venv/bin/python tools/mds_auth_admin.py disable-dashboard
sudo ./venv/bin/python tools/mds_auth_admin.py enable-dashboard
sudo ./venv/bin/python tools/mds_auth_admin.py rotate-session-secret
```

`status` output intentionally reports posture, users, and token metadata only;
it does not print password hashes or token hashes.

Revoked API token records are retained as audit metadata. They cannot be used
after revocation, but keeping the record preserves who created it, when it
expired, and when it was revoked. For field/debug automation, prefer short TTLs,
descriptive names, and immediate revocation after validation.

Token examples:

```bash
sudo ./venv/bin/python tools/mds_auth_admin.py create-token \
  --name field-debug \
  --scope readonly \
  --ttl-hours 4

sudo ./venv/bin/python tools/mds_auth_admin.py revoke-token tok_abc123
```

The root `Makefile` provides thin shortcuts:

```bash
make auth-status
make auth-add-user ARGS="admin --role admin"
make auth-enable-api
make auth-disable-api
make auth-create-token ARGS="--name field-debug --scope readonly --ttl-hours 4"
```

Never place passwords or raw tokens directly in shell history. Use the hidden
prompt or a local root-readable password file.

## API And Swagger Docs

With dashboard auth enabled, `/docs`, `/redoc`, and `/openapi.json` require a
valid login session or bearer token. Log in to the dashboard in the same browser,
then open `/docs`.

When full API auth is disabled, machine endpoints used by current companion-node
heartbeats and announce flows remain open:

- `GET /api/v1/origin/bootstrap`
- `POST /api/v1/fleet/heartbeats`
- `POST /api/v1/command-reports/execution-start`
- `POST /api/v1/command-reports/execution-result`
- `POST /api/v1/fleet/candidates/announce`

When full API auth is enabled, scripts and agents must send:

```text
Authorization: Bearer mds_...
```

Browser session mutations use CSRF protection through the `X-MDS-CSRF-Token`
header. The dashboard handles this automatically.

## Drone And SITL Impact

Dashboard login mode does not change drone heartbeat, command report, candidate
announce, or SITL reconciliation behavior.

Full API auth is stricter. Drones, SITL containers, field scripts, and AI agents
must have a bearer token before `MDS_API_AUTH_ENABLED=true` is applied.

MDS intentionally does not auto-approve unknown drones that ask for a token.
That would let an untrusted host on the network request fleet access. The safe
workflow is explicit token provisioning by an admin.

### Current Drones

If only dashboard login is enabled (`MDS_API_AUTH_ENABLED=false`), current
hardware boards and SITL containers continue to use the trusted-network machine
routes when they reconnect. Nodes with no `MDS_GCS_API_TOKEN_FILE` also expose
ULog through the warned trusted-network demo posture. Once that token path is
configured, ULog authentication fails closed independently of broad API auth.

Before enabling full API auth for an already-installed drone:

1. Create a scoped token from Runtime Admin, or through SSH:

   ```bash
   make auth-create-token ARGS="--name drone-1 --scope drone --ttl-hours 8760"
   ```

2. Copy the plaintext token once to the drone as root:

   ```bash
   sudo install -d -m 700 /root/.mds/keys
   sudo sh -c 'umask 077; printf "%s\n" "mds_REPLACE_WITH_TOKEN" > /root/.mds/keys/gcs_api_token'
   ```

3. Ensure `/etc/mds/local.env` points to that file:

   ```bash
   MDS_GCS_API_TOKEN_FILE=/root/.mds/keys/gcs_api_token
   ```

4. Restart the drone-side MDS services, or reboot the companion computer.

When the token file exists, heartbeat sender, command reports, origin bootstrap,
and candidate announce calls add:

```text
Authorization: Bearer mds_...
```

### New Drone Bootstrap

For a new drone in a full-API-auth deployment, provide the token as a
root-readable file during bootstrap:

```bash
sudo ./tools/mds_node_init.sh \
  -d 5 \
  --gcs-api-url http://GCS_HOST:5030 \
  --gcs-api-token-file /root/.mds/keys/gcs_api_token \
  -y
```

If full API auth is enabled and a drone has no token, bootstrap/announce does
not create an approval queue. It receives `401 authentication_required`, writes
that into the bootstrap report, and the operator must provision a token or
temporarily disable API auth.

To retry announce after adding a token:

```bash
sudo ./tools/mds_node_announce.sh \
  --gcs-api-url http://GCS_HOST:5030 \
  --gcs-api-token-file /root/.mds/keys/gcs_api_token
```

### SITL Containers

Zero-config SITL keeps ULog available on the trusted lab network and logs a
security warning when it is used. For an untrusted, shared, customer, or
commercial validation host, provision one dedicated `drone`-scoped token:

```bash
make auth-create-token ARGS="--name sitl-ulog --scope drone --ttl-hours 8760"
sudo install -d -m 700 /etc/mds/secrets
sudo sh -c 'umask 077; printf "%s\n" "mds_REPLACE_WITH_TOKEN" > /etc/mds/secrets/sitl_gcs_api_token'
```

Store only its host path in `/etc/mds/gcs.env`:

```bash
MDS_SITL_GCS_API_TOKEN_FILE=/etc/mds/secrets/sitl_gcs_api_token
```

The canonical SITL launcher mounts that file read-only at
`/run/secrets/mds_gcs_api_token` and sets the existing node-side source of truth,
`MDS_GCS_API_TOKEN_FILE`, to that mounted path. Token content is never placed in
Docker environment values, the image, git, or browser state.

With `MDS_API_AUTH_ENABLED=true` or
`MDS_SITL_GCS_API_TOKEN_FILE` configured, the GCS cannot silently fall back to
unauthenticated ULog proxying. A missing token record/file is an actionable
configuration error. Rotate or revoke dedicated SITL tokens after customer
demos or when a validation host changes ownership.

### Enabling Or Disabling API Auth

Changing auth mode through the CLI updates `/etc/mds/gcs.env`. Restart the GCS
launcher after changing dashboard/API auth so the running process uses the new
environment:

```bash
make auth-enable-api
make gcs-stop
make gcs-prod-real
```

Use `make auth-disable-api` and restart the GCS to return machine endpoints to
trusted-network/open mode.

Full API auth should only be enabled when:

- drone bootstrap has received a machine token or equivalent enrollment token
- SITL containers know how to read their token from runtime config
- field scripts and AI agents have their bearer token configured
- the GCS admin can revoke/rotate tokens from Runtime Admin or SSH

## Network Restriction

Manage network access restrictions and proxy trust in the deployment's network
and reverse-proxy configuration. The historical reserved settings
`MDS_AUTH_ALLOWED_CIDRS` and `MDS_AUTH_TRUSTED_PROXY_CIDRS` are retained for
compatibility. They have no enforcement behavior in this release. Settings
shows one notice if either the saved file or the running service still contains a
configured list. New station profiles omit both settings.

For public HTTPS/domain deployments, put MDS behind a maintained reverse proxy
such as Caddy or nginx and set:

```bash
MDS_AUTH_SECURE_COOKIES=true
```

## Operational Checklist

1. Keep auth disabled for quick isolated demos.
2. Enable dashboard login for customer/operator-visible deployments.
3. Create at least one admin and one operator account.
4. Store recovery access through SSH, not browser-only state.
5. Use short-lived tokens for debug and automation.
6. Revoke unused tokens after tests.
7. Enable full API auth only after drone/agent token provisioning is tested.
