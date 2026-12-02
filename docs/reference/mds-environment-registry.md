# MDS Environment Registry

The MDS environment registry is the canonical source for active environment
variable metadata.

## Files

| File | Purpose |
|---|---|
| `resources/config/mds_env_registry.json` | Active registry entries |
| `resources/config/mds_env_registry.schema.json` | JSON schema for the registry shape |
| `resources/config/mds_env_internal_allowlist.json` | Explicit list of active process-only `MDS_*` variables that are not operator-editable |
| `src/settings/env_registry.py` | Typed loader, validation, redaction, and value coercion |
| `src/settings/env_files.py` | Shared `.env` parser and atomic writer |
| `tools/audit_mds_env_registry.py` | Repository audit that fails on unregistered and unclassified active `MDS_*` references |
| `tools/generate_mds_env_reference.py` | Generates the markdown registry table from JSON |

## Policy

- Active operator-facing keys use canonical `MDS_*` names.
- Operator-editable or persisted runtime keys must be represented in
  `mds_env_registry.json`.
- Process-only launcher, build, test, and sidecar internals must be represented
  in `mds_env_internal_allowlist.json` with a reason.
- Raw secret values are not registry entries and are not accepted through
  environment APIs.
- Secret files are represented by path variables such as `*_FILE`.
- `GCS_PORT` and `DASHBOARD_PORT` are retired from active setup and launcher paths.
- `MDS_GIT_AUTH_TOKEN` and `MDS_GCS_API_TOKEN` are intentionally unsupported;
  use `MDS_GIT_AUTH_TOKEN_FILE` and `MDS_GCS_API_TOKEN_FILE`.
- `MDS_HW_ID` is never batch-applied because it is unique per node.
- Node-wide batch apply must use dry-run planning before mutation.
- No active `MDS_*` key may be left undocumented by both the registry and the
  internal allowlist.

## Generated Reference

The key table is generated from `resources/config/mds_env_registry.json`:

- [Generated MDS Environment Registry](mds-environment-registry.generated.md)
- Raw machine-readable manifest:
  `resources/config/mds_env_registry.json`

Regenerate or check it during review:

```bash
python3 tools/generate_mds_env_reference.py --write
python3 tools/generate_mds_env_reference.py --check
```

## API

The GCS exposes registry-backed inspection endpoints:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/system/env/registry` | Return registry metadata |
| `GET` | `/api/v1/system/env/gcs` | Return current GCS env posture |
| `PUT` | `/api/v1/system/env/gcs` | Persist registry-approved GCS env updates |
| `POST` | `/api/v1/system/env/gcs/apply` | Restart the GCS when persisted env changes require it |
| `POST` | `/api/v1/system/env/fleet/plan` | Dry-run node-scoped env rollout plan without mutating drones |
| `GET` | `/api/v1/system/env/fleet/nodes/{hw_id}` | Inspect one reachable node's registry-backed local env through the GCS |
| `PUT` | `/api/v1/system/env/fleet/nodes/{hw_id}` | Persist one registry-approved, non-secret node env edit through the GCS |
| `GET` | drone `/api/v1/system/env` | Inspect the local node env directly on a trusted network |
| `PUT` | drone `/api/v1/system/env` | Persist registry-approved local node env updates |

GCS-local mutation and single-node field repair are supported. Fleet nodes still
report compact env posture through their canonical `GET /api/v1/git/status`
payload, which the GCS already polls for Fleet Ops. `POST
/api/v1/system/env/fleet/plan` validates node-scoped updates against the same
registry and returns a per-node dry-run plan. Bulk node mutation remains blocked:
for hundreds of drones, promote stable desired state into the repo/bootstrap
source of truth and use sync/reconcile rather than ad hoc browser fanout.

### Review a GCS change through the API

Read `GET /api/v1/system/env/gcs` and keep its `revision`. Send the proposed keys to the existing PUT route with `dry_run: true` and `expected_revision` set to the revision you read. The response lists the saved and proposed value for each change. A missing saved override has `before_present: false`. Save the selected keys with that same revision. A stale revision returns HTTP 409. Fetch the latest values and review the proposal again. A successful save updates the station environment. Applying restart-sensitive settings is a separate operator action.

## Dashboard

The dashboard exposes the same GCS-local control surface at:

```text
/environments
```

Open **Fleet → Settings** and select **Ground station** or **Fleet nodes**. Select a row to inspect or edit it. The information button shows the registry version, source and guides. On **Fleet nodes**, choose one aircraft for a local edit or preview a proposed change across the selected group.

### Review a ground station profile

1. Open **Settings**, select **Ground station**, then **Import**. Choose a JSON file exported as an `mds-env-profile` (version 1, scope `gcs`). A partial profile needs only the entries you want to review.
2. In **Review ground station settings**, compare **Saved** with **Proposed**. Clear any row you want to keep. An absent override can be set explicitly, even when its value matches the default.
3. Choose **Save selected changes**. Reopen the setting to read the saved value. For the **ULog proxy timeout seconds** setting, enable **Advanced** and search for `MDS_ULOG_PROXY_TIMEOUT_SEC`. Its details also show the timeout used by the running GCS and where that value came from. After a restart, reopen it to check the applied value.
4. If another editor saved first, the page asks for a fresh review. Reopen the profile against the latest values.

![Ground station review comparing the saved, proposed and running ULog timeout](../assets/operator-workspaces/gcs-settings-review.png)

A single ground station edit uses the same review. The dashboard saves only the selected keys to the installation's GCS environment. Preserve the environment file in the installation backup. The service account needs permission to replace it atomically at its configured destination.

Operator rules:

- Use `GCS Runtime` for mode switching and controlled runtime updates.
- Use **Settings** for typed station and aircraft environment settings.
- Use `Fleet Ops` for drone-node sync, git posture, and sidecar posture.
- Use single-node env edits for repair/staging. Use repo/bootstrap profiles for
  fleet-wide desired-state changes.
- Do not put raw secrets in env values; reference secret files instead.

## Recovery

If the dashboard auth or env UI is unavailable, recover through SSH:

```bash
sudo editor /etc/mds/gcs.env
sudo python3 tools/mds_auth_admin.py list-users
sudo python3 tools/mds_auth_admin.py reset-password admin
```

After changing restart-sensitive GCS env values, relaunch through the canonical
dashboard launcher.
