# Fleet Sync And Secrets

This guide is the source of truth for how configuration and credentials should
flow through an MDS fleet.

Use it when you need a clean answer to questions like:

- what should change once for the whole fleet?
- what must stay local on each node?
- how should a new drone inherit fleet defaults?
- how should private repo auth scale to many drones?
- which changes belong in git, env files, or secret files?

It complements:

- [Runtime Config Sources](runtime-config-sources.md)
- [Custom Repo Workflow](custom-repo-workflow.md)
- [Custom SITL Auth Guide](custom-sitl-auth.md)
- [Headless Automation Guide](headless-automation.md)
- [Git Sync System](../features/git-sync.md)

## 1. The Three-State Model

Do not treat all configuration the same.

MDS has three different kinds of state:

### A. Fleet desired state

Mission Config saves the planned aircraft, formation and origin in the current
project. The GCS keeps their revisions in SQLite and includes them in the
project ZIP. The active GCS store is selected per installation. Fresh stations use SQLite.
Older installations can still have file-backed fleet and swarm state. The station’s installed connectivity baselines have
their own writers and readback. [Mission Config](project-setup.md)

When present, the optional PixEagle project resource carries the camera request
and HTTPS port override for each equipped hardware ID. It travels in the project
ZIP with the saved design. The receiving station must approve its own connection.
Flight configuration delivery uses the saved fleet plan.

### B. Applied host runtime state

This is the configuration that a specific host actually runs with.

Examples:

- `/etc/mds/gcs.env`
- `/etc/mds/local.env`
- `/etc/mds/node_identity.json`
- service enablement / rendered systemd configuration

This state is rendered locally from desired state plus host facts and install
choices.

### C. Local secrets

This is credential material that should not be treated as ordinary fleet config.

Examples:

- `MDS_GIT_AUTH_TOKEN_FILE`
- `MDS_GIT_SSH_KEY_FILE`
- private Wi-Fi password files
- other customer secrets

This state stays local or comes from a separate secure distribution path.

## 2. What Changes Once Versus Per Node

### Change once for the fleet

Use Mission Config for planned membership and Design Swarm for formation
edits. Set the software repository and branch in the installation settings.
Use the existing Wi-Fi and MAVLink profile workflow for connectivity changes.

### Change per node

Use host-local runtime or identity for:

- hardware ID / durable identity
- actual node IP facts
- board-specific serial path overrides
- special hardware exceptions
- local secret file paths

### Do not mix them

Bad pattern:

- storing customer-specific repo URL, branch, GCS IP, or node identity in
  `src/params.py`

Good pattern:

- saved fleet and formation in the GCS project
- software and shipped defaults in Git
- applied runtime in `/etc/mds/*.env`
- secrets in local secret files

## 3. Current Auth Model

### Public official repo

- GCS, drones, and SITL can use plain HTTPS.
- No secret is required for read-only access.

### Private customer repo

A temporary DNS/router outage during boot must keep the configured SSH
transport and retry it. When `MDS_GIT_SSH_KEY_FILE` is configured, sync does
not switch a private SSH URL to unauthenticated HTTPS after a failed probe.
Check the actual boot sync result as well as the cached commit: serving the
last known code is a recovery state, not confirmation of a successful fetch.

Use repository-scoped read access on each station that fetches private software.
Keep secrets in host-local files. Development and release credentials belong to
the maintainers who publish software.

### Recommended private-repo credential matrix

An SSH deploy key is still an SSH key. The distinction is **where GitHub
authorizes its public half**, not the transport or the key filename:

- **Account SSH key:** attached to a user; inherits that account's repository
  permissions. A service that only runs `git fetch` does not make its credential
  read-only. Avoid personal-account keys as the steady-state aircraft model.
- **Repository deploy key:** attached to one repository; explicitly select
  read-only for aircraft. Generate a distinct key on each board, so access can
  be revoked independently. Do not share a private key across a fleet or clone
  it into an SD image; generate credentials after cloning that image.
- **Maintenance SSH key:** logs into Linux hosts through `authorized_keys`.
  It is separate from Git access and must not be registered as a Git credential.

For a small single-repository fleet, use per-aircraft read-only deploy keys and
a separate read-only credential for the GCS. For larger/multi-repository deployments, prefer a GitHub App, with a
tested token-renewal path; an App token file without renewal will eventually
stop unattended sync. Public MDS software uses credential-free HTTPS.

| Runtime | Access | Recommended credential | Notes |
|---------|--------|------------------------|-------|
| Drone / companion node | Read-only | Distinct per-node repository deploy key | Best current fit for one repo per fleet; private key stays on that node, not a reusable image. |
| Private SITL / validation host | Read-only | Token file or read-only deploy key | Use disposable credentials for temporary CI/SITL hosts. |
| GCS with private software | Read-only | Repository-scoped read key or token | Keep the credential on the station. |
| Multi-repo / enterprise automation | Fine-grained read/write | GitHub App | Preferred long-term model when token lifecycle and repo scoping matter. |

GitHub deploy-key facts to preserve in reviews:

- a deploy key is an SSH key attached to one repository, not a user account;
- deploy keys are read-only by default, but can be granted write access when
  added to a repository;
- a deploy key cannot be reused across multiple repositories;
- write-capable deploy keys can push to the repository and must be treated like
  production write credentials;
- new GitHub organizations may disallow repository deploy-key creation by
  policy, and enterprise policy can prevent org owners from overriding it;
- GitHub recommends GitHub Apps for finer-grained access and lifecycle control.

Primary references:

- GitHub Docs: [Managing deploy keys](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys)
- GitHub Docs: [Restricting deploy keys in your organization](https://docs.github.com/en/enterprise-cloud@latest/organizations/managing-organization-settings/restricting-deploy-keys-in-your-organization)
- GitHub Changelog: [Repository deploy keys are controlled by enterprise and organization policy](https://github.blog/changelog/2024-10-23-repository-deploy-keys-are-controlled-by-enterprise-and-organization-policy-ga/)

If adding deploy keys is blocked in a customer repository, ask the organization
owner to check **Organization Settings -> Member privileges ->
Deploy keys** and any enterprise repository-management policy. If policy should
stay locked down, use a GitHub App or approved machine-user flow instead of
trying to bypass the restriction.

Repository administration alone does not grant organization-owner permission.
A 404 on the organization settings link does not prove the setting is absent;
check the signed-in account and its organization role. The deploy-key policy is
organization-wide, so explain that scope before asking an owner to enable it.

For existing nodes, migrate one grounded aircraft at a time: identify the actual
key/account mapping without exposing private material, provision the replacement
read-only credential, configure its existing secret-path setting, verify a fetch
as the runtime user, then verify boot sync. Preserve working credentials until
their replacement is proven. Check other consumers before revoking an old key;
never force-reset a dirty checkout to conceal an authentication failure.

## 4. How A Fleet Change Should Propagate

### Fleet definition, formation and software changes

Save fleet definitions and the planning origin in **Mission Config**. **Save** in
**Design Swarm** records a formation in the current GCS project. **Apply plan** updates
the active station formation. Use **Backup** in Mission Config to transfer the
supported project data to another station. [Project workflow](project-setup.md)

For a formation-only change, an updated managed companion can keep its
telemetry and API connections open. It waits for fresh disarmed and landed
reports and an idle scheduler, including after a previous flight. Temporary
MAVSDK helpers must finish and the companion must verify their exit. A completed
probe still blocks an automatic service restart. The companion checks the saved
assignments served by its API, the local telemetry assignment, fleet and origin
before confirming the new revision. A failed check leaves the previous formation
in use. Check **Data & settings** for each aircraft.

An active controller keeps its current inputs. This update cannot transfer
flight control. Changes to the fleet, origin, mission assets, endpoint policies
or aircraft preferences still use the supervised restart path. If native work
keeps that restart pending, see [Companion maintenance](companion-maintenance.md).

**Fleet Ops** verifies each node’s reported software revision. Wi-Fi and MAVLink
profiles retain their installation-specific preview, apply and readback workflows.
Check the device report when verifying an installed setting. The GCS project
save receipt covers the station copy. [Fleet Ops](fleet-ops.md)

### New node bootstrap

Flow:

1. bootstrap node identity and local secret(s)
2. point the node at the fleet repo/branch
3. render `/etc/mds/local.env`
4. start services
5. announce/enroll with the GCS
6. verify the saved aircraft definition and check the installed state in Fleet Ops

### Secret rotation

This is different from ordinary config rollout.

Flow:

1. replace the secret contents at the same local path when possible
2. rerun the relevant sync/start path
3. verify health and repo access

This is a controlled secret event, not a normal config save.

## 5. What The GCS Should And Should Not Do

### The GCS should

- own fleet desired state
- fetch versions from its configured software source
- expose health / sync status / rollout visibility
- serve as the operational control point
- surface node-local sidecar posture without becoming the direct owner of each
  sidecar config file or secret

### The GCS should not

- be treated as the source from which drones directly “read” secrets
- silently copy raw repo tokens into the repo
- require per-node shell edits for ordinary fleet config changes

## 6. Smart Wi-Fi Manager And MAVLink Anywhere

Fleet Ops reads its shared baselines and saved policies from the station’s
configured storage. The GCS can use a managed external directory or its legacy
checkout paths. Companion bootstrap and sync use their configured native
sources. Keep host-specific overrides and secrets local.
[Fleet Ops storage](runtime-config-sources.md#fleet-ops-sidecar-storage)

### Smart Wi-Fi Manager

Companion profile flow:

- the configured baseline supplies shared connectivity settings
- nodes apply that profile unless they have a justified local override
- node sync/reconcile uses the companion’s configured profile source
- Fleet Ops preview and confirmed apply use the active GCS baseline
- Fleet Ops and node runtime status compare hashes without exposing profile
  secrets

### MAVLink Anywhere

Routing profile ownership:

- the installation supplies shared routing settings
- nodes may override input source details when hardware requires it
- local serial device path and board-specific differences remain host-local

### Operator visibility

The GCS should make node-local runtime posture visible without pretending those
tools are centrally edited there.

Current expectation:

- fleet git status shows whether node-local git auth is healthy
- fleet git status shows compact node-local `mavlink-anywhere` and Smart Wi-Fi
  posture
- fleet git status shows the latest node-local post-sync runtime summary so an
  operator can see whether service updates, coordinator restart scheduling, and
  sidecar reconcile steps actually applied
- fleet git status now also exposes whether systemd unit reload succeeded,
  whether unit changes were rolled back safely, and which unit actions are
  deferred until the next invocation / restart / boot
- node git-sync reports recovery action, retained backup path, and disk free
  space posture so operators can distinguish normal sync drift from recovered
  repository corruption
- sidecar status uses the same normalized vocabulary for Smart Wi-Fi Manager
  and MAVLink Anywhere: `tool`, `mode`, `service_state`, installed ref,
  desired/applied/local hashes, `drift_state`, compact `profile_summary`, and
  `last_apply_result`
- direct dashboard links appear only when the node-side listen address is
  actually reachable from the operator network
- loopback-only dashboards are shown as local-only instead of rendering broken
  links

### Exact software review on a database-managed station

Fleet Ops uses the station's last confirmed running software approval for its
preview and apply operation. The approval identifies the repository, source
ref, local branch and full commit. An upstream branch advancing during the
operation does not change the reviewed target.

A fresh station records its initial clean running version when startup
completes. This requires a full commit and a known repository, branch and
tracking ref. Incomplete or locally modified startup sources remain unapproved.
Existing update/recovery receipts are preserved across ordinary restarts.

Verification checks the companion's running-process revision as well as its
checkout. A checkout change awaiting restart stays unconfirmed. A companion
behind a newer upstream tip can still match the approved station revision.
For managed companions, `synced` requires both running and installed software
to match that approval. A clean mismatch reports `behind` the approved target,
independently of upstream ancestry; missing or stale evidence stays `unknown`.
An unavailable approval, incompatible companion installer or different software
source appears in the existing update progress details.

For maintenance scripts, the existing worker accepts `--branch LOCAL_BRANCH
--commit FULL_SHA --source-ref refs/heads/SOURCE_BRANCH
--expected-repository HOST/OWNER/REPOSITORY`. It reads the installed origin and
verifies its credential-free identity. These options require a full commit.
The target must declare `mds-exact-software-v1` in its code-owned
`config/software-update.json`. This declares the exact commit/ref/source options
and startup approval behavior. Missing or unsupported declarations leave the
installed checkout and local edits intact. Older releases require an explicit
staged migration; the updater does not guess whether their installer is compatible.

For a prepared database-managed companion, the installed Git sync service uses
`--station-approved`. At startup it reads the approval from its configured GCS
management endpoint with the existing machine credential. The station request
has a ten-second total limit, including one retry after a transport error.
A refusal or invalid response ends that boot check. An unavailable or unconfirmed station version
keeps the installed software and records a pending status. An updater re-entry
retains the original approved target even if the station advances meanwhile.

The installed companion also retries after delayed connectivity through its
existing configuration polling owner, at most once per 30 seconds. An idle
scheduler with fresh native grounded evidence closes command admission, drains
its native resources and asks only `git_sync_mds.service` to restart through the
installed polkit rule. systemd owns the updater's 600-second lifetime and its
children. The companion retains its installation lock through the next entry.
The runtime account does not gain arbitrary unit management or bypass
`NoNewPrivileges`. A mission or helper that acquired native custody first leaves
the software update pending for the next startup or verified maintenance.

If one aircraft stays on **Update available** after connectivity returns,
check its Git sync result and coordinator journal. A successful systemd exit
with `station_pending` means the aircraft kept its installed software. Verify
the updater unit is a root-owned regular file and the coordinator can request the
installed service. See [service ownership and recovery](../features/git-sync.md#service-ownership-and-recovery).
Check **Software** and **Data & settings** separately after reconnect.

Shared aircraft preferences travel inside the same immutable receiver
configuration as fleet/formation data and mission assets. A preference-only edit
advances the configuration generation. Save the project preference once in GCS;
each enrolled companion pulls it on startup/reconnect without staging or a
per-aircraft review. The verified baseline loads before `Params` consumers.
Removing a project override removes it from the next baseline. Explicit process
and board-local overrides still take precedence and are visible in Settings.

The node-local setting `MDS_SOFTWARE_UPDATE_POLICY` defaults to `automatic`.
Set it to `manual` in `/etc/mds/local.env` to skip automatic software updates on
the next boot. Explicit Fleet Ops software updates remain available. Change it
back to `automatic` to resume startup alignment. This software policy does not
disable the separate delivery of fleet configuration and mission assets.
Legacy services retain their existing startup behavior until migration prepares
their external command storage and regenerates the service.

Exact updates preserve local tracked edits and untracked software artifacts in
a Git stash after the target is fetched and verified. They then apply the
approved commit without reapplying those edits. The existing progress details
also cover ignored generated files that collide with newly tracked paths. Git
receives a literal, NUL-delimited list of only changed files and those collisions;
other ignored files and protected runtime directories are not swept. The details
record `stashed_local_changes` and a `git-stash:FULL_SHA` recovery reference,
including across updater re-entry. This is local recovery material, separate
from the portable project backup. For inspection, use
`git stash show --stat FULL_SHA` in the installed checkout.

Ignored environments, native server binaries and external project data are
preserved. Configured installation paths come from the settings registry and
the installed environment files. If one overlaps software changes, preservation
stops before moving it. Repair that external-storage binding through the setup
or restore workflow rather than committing credentials or instance data.
Missing/offline targets are rejected before preservation; a failed preservation
does not advance the checkout. If Git saved recovery material before a cleanup
failure, its reference remains in the progress details.

Changed runtime files and the installed SDK environment are checked before
replacing the running updater. Failed validation restores the previous source
before any service, dependency or native-server changes. The successful update
indicator is emitted after reconciliation and service actions finish.

Local startup policy, service rendering and preservation checks are recorded
for this candidate. Complete native updater/service activation retains its
separate release acceptance check.

## 7. Current Support Versus Planned Support

### Supported now

- repo/branch defaults through `deployment/defaults.env`
- host-local runtime env in `/etc/mds/gcs.env` and `/etc/mds/local.env`
- read-only node/private SITL auth through `MDS_GIT_AUTH_TOKEN_FILE`
- read-only GCS software updates
- optional connectivity-backend foundation in runtime/bootstrap code
- Fleet Ops Smart Wi-Fi reconcile and status using secret-safe hashes
- node sync/reconcile applies repo-owned Smart Wi-Fi profiles to managed real nodes
  with merge as the default import behavior, preserving field-added local SSIDs
  unless an operator explicitly uses replace/reset semantics
- node git-sync uses a scoped lock, avoids broad deletion of Git lock files,
  avoids normal `git gc` field repair, and can recover corrupted worktrees by
  retaining a timestamped backup and recloning cleanly

### Planned next

- richer fleet-default versus node-override UI
- portable Wi-Fi and MAVLink presets with reviewed installation overrides
- encrypted fleet Wi-Fi secret material instead of plaintext private profiles
- long-term GitHub App support for better large-fleet credential management

Do not assume planned support is already operator-ready unless the relevant
guide says it is live.

## 8. AI / MCP / Automation Rules

If you are writing automation or using an AI agent:

- prefer `--report-json` and `--announce-report-json`
- do not scrape colored shell output if structured JSON is available
- treat `/etc/mds/gcs.env` and `/etc/mds/local.env` as the canonical rendered
  runtime files
- preserve secret file paths when rotating credentials
- do not overwrite host-local secrets just because desired state changed
- do not use `src/params.py` as the operational customization point

## 9. Service User Reality

Current runtime examples and deployed scripts use the `droneshow` service user
on nodes.

That is the current supported operational truth. Human field operators may SSH
with a human/admin account, but MDS files and services are owned by the service
account.

Normal access pattern:

```bash
ssh <human-user>@<node-ip>
sudo -u droneshow -H bash -lc 'cd ~/mavsdk_drone_show && git status --short --branch'
```

The `sudo -u droneshow` command uses the human/admin account's sudo permission.
It does not need a `droneshow` password. If the human/admin account is not
passwordless sudo, `sudo` may ask for that human user's password. For remote
checks, use `sudo -n -u droneshow ...` so the command fails fast when sudo would
prompt.

Do not set or share a password for `droneshow` as a normal operator workflow.
Keep it as a locked or key-only service account. If direct service-user SSH is
required for a controlled deployment, add a named authorized key and document
who owns it; do not create a common fleet password.

Service-user parameterization is part of the broader runtime cleanup program,
but operators and automation should still treat `droneshow` as the active node
runtime user today unless the deployment explicitly says otherwise.

## 10. Quick Decision Table

| If you need to change... | Put it here |
|--------------------------|-------------|
| authored fleet and formation | selected project in the GCS catalog |
| default repo / branch / fleet channel | `deployment/defaults.env` |
| actual host runtime selection | `/etc/mds/gcs.env`, `/etc/mds/local.env` |
| node identity | `/etc/mds/node_identity.json`, `MDS_HW_ID` |
| private repo read credential | local secret file + `MDS_GIT_SSH_KEY_FILE` or `MDS_GIT_AUTH_TOKEN_FILE` |
| installed fleet Wi-Fi baseline | station-managed profile directory on a new installation |
| board-specific MAVLink input path | host-local runtime override |

## 11. Bottom Line

The scalable model is:

- authored project data in station storage
- node runtime rendered locally
- secrets handled separately
- fleet defaults with explicit node overrides
- normal config rollout separated from secret rotation

If a workflow requires SSHing into every node for ordinary fleet config changes,
the design is not finished yet and should be tightened before calling it the
steady-state model.
