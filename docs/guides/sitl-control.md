# SITL Control

Open **Diagnose → SITL** to manage simulators on this GCS. In SITL mode,
**Enrollment → Create simulator** opens the same controls. If Docker or the
image is missing, the page shows the prerequisite and a **Setup guide** link.
Use the GCS server terminal for installation; ordinary simulator management
then stays in this page.

## First run

1. Start the GCS and sign in. Open **Diagnose → Runtime**. Under **Mode**, choose **SITL**, then select **Save + restart**. When the dashboard returns, verify the mode says **SITL**.
2. Load the verified simulator image in the **GCS server’s SSH terminal**. Use the [public release](sitl-comprehensive.md#downloading-the-official-sitl-docker-image) or [copy an archive you already have](sitl-comprehensive.md#use-a-local-archive). Open **Diagnose → SITL** and confirm **Image ready**. Refresh if the page was already open.
3. Enter `2` in **Simulators to add**, then select **Add aircraft** once. Wait for the operation and live telemetry; first startup may take a few minutes. The station assigns the next available slots. If a row says **Needs enrollment**, open its Enrollment link and review the new aircraft. A saved aircraft definition in Mission Config, a running container and live telemetry each have their own status. If the result is uncertain, refresh inventory before making another request.
4. Open **Overview** and check that both simulator rows report live telemetry. Return to SITL Control to view an individual simulator’s controls.
5. To edit a saved aircraft, open **Mission Config**, select its row, edit the callsign and choose **Save**. Reopen it to check the saved value. [Aircraft fields](project-setup.md#define-an-aircraft). For a fleet-only transfer, use **Transfer fleet → Export fleet**. To restore those aircraft, choose the exported JSON and confirm **Import fleet**. Matching hardware IDs are replaced. Use **Backup** there for a full project transfer.
6. After landing and disarming any simulated aircraft, check the simulator rows to manage, or check **All visible**. **Stop** halts the selected containers, **Restart** starts them again and **Remove** preserves their saved aircraft definitions. Searching does not clear your selection. Review the selected names before confirming.
7. To return to hardware mode, open **Diagnose → Runtime**, choose **REAL** and select **Save + restart**. In REAL, SITL Control can still remove leftover containers.

The first SITL project includes five saved aircraft definitions. If a new
simulator waits for configuration, open **Enrollment**. When its hardware ID
already belongs to a saved definition, review that exact aircraft and choose
**Recover aircraft** to pair it with the simulator. Return to SITL Control and
wait for **Live telemetry**. Do not add a duplicate definition or create the
simulator again.

A new simulator starts at its saved station origin and assigned show position.
An unassigned aircraft starts with standard spacing. Restart keeps that
container’s initial placement, including when the station is offline. To use a
changed origin or show for its initial placement, recreate the simulator; its
persistent node identity and saved aircraft definition are retained.

### Release image and advanced operation

Use the simulator image for the same MDS release as the dashboard. For a simulator created with Git sync disabled, load the matching image in SITL Control and recreate the simulator with it. The saved fleet definition stays in Mission Config. Fleet Ops directs these simulators back to SITL Control for software changes.

The dashboard uses the prepared image and the station’s startup policy. By default, dashboard-managed simulators use the code and dependencies baked into the image. **Advanced setup** lets developers enable Git or dependency sync explicitly, select another image, choose an exact slot, or reconcile a range. Reconcile recreates its requested range and prunes containers outside it. **Add aircraft** grows the existing fleet and preserves existing containers.

The first image download and verification take place on the GCS. The saved image can be used again for ordinary starts and restarts. **Images** contains local image details and release tools. **Operations** contains receipts and progress logs. **Host** contains Docker and resource details.

## Advanced Overrides

The page defaults to normal beginner-safe values:

- image repo/tag: configured image if loaded, otherwise the available local image
- Simulators to add: `1`; enter `2` for the first two-aircraft walkthrough
- start ID: `1`
- start IP: `2`
- Docker network: policy default, normally `drone-network`
- Git sync: follows station policy, off by default
- requirements sync: follows station policy, off by default

Advanced fields are folded behind `Advanced setup` so routine use stays simple.

For a specific free slot and address, choose **Advanced setup → Custom**.

## Reconcile Semantics

`Reconcile fleet` is a fresh-range operation:

- requested `drone-N` containers inside the selected range are recreated by the
  canonical launcher
- extra `drone-N` containers outside the requested range are removed afterward
- the result should be treated as the new clean local SITL baseline
- before replacing any container, the launcher verifies that the selected image
  is local or can be pulled. If neither succeeds, the operation fails without
  changing containers and reports the relevant pull/image error.

For a multi-step remove-then-create plan, do not blindly retry a failed run:
the remove step may already be complete. Recheck current inventory, correct the
image reference (or load/tag the intended image), and draft a new guarded
recovery action from the observed state.

### Command callback endpoint safety

Tracked flight commands must be dispatched and observed by the same GCS
process. Each current SITL container therefore reports the callback endpoint
from its own environment in the instance inventory:

- `callback_gcs_ip`
- `callback_gcs_api_port`

Before a tracked command is created in `SITL` mode, the GCS compares those
values with its active `GCS_IP` and API port for the selected targets. If a
running container points at another GCS process (for example, a validation
port instead of the production port), submission fails with HTTP `409` and a
reconciliation instruction. This prevents a drone from acting while the
operator card waits for execution callbacks that can never reach its tracker
and eventually times out.

Use `Diagnose -> SITL -> Advanced setup -> Reconcile` (or the typed CLI) to recreate
the fleet from the GCS instance that will dispatch the next test. Do not
restart or remove an armed/in-flight container. First put the vehicle into a
safe landed/disarmed state, then reconcile the fleet and verify that every
target's callback endpoint matches the active GCS before retrying.

Legacy images that do not expose callback environment values remain inventory
compatible; they are not rejected by this preflight and should be upgraded or
recreated before promotion-grade testing.

## API Surface

The page uses these GCS endpoints:

- `GET /api/v1/system/sitl/policy`
- `GET /api/v1/system/sitl/host`
- `GET /api/v1/system/sitl/images`
- `GET /api/v1/system/sitl/instances`
- `GET /api/v1/system/sitl/instances/{instance_name}/logs`
- `POST /api/v1/system/sitl/instances`
- `POST /api/v1/system/sitl/instances/actions`
- `POST /api/v1/system/sitl/reconcile`
- `POST /api/v1/system/sitl/images/release`
- `POST /api/v1/system/sitl/instances/{instance_name}/restart`
- `DELETE /api/v1/system/sitl/instances/{instance_name}`
- `GET /api/v1/system/sitl/operations`
- `GET /api/v1/system/sitl/operations/{operation_id}`

These routes are designed to stay MCP- and automation-friendly:

- typed request/response models
- explicit operation tracking
- no shell scraping in the browser
- canonical launcher reuse instead of parallel SITL orchestration logic

## Headless Automation

When GCS is already running, prefer the typed SITL Control API/CLI over raw
`create_dockers.sh` calls:

```bash
python3 tools/sitl_control_client.py policy \
  --base-url http://127.0.0.1:5030
```

```bash
python3 tools/sitl_control_client.py reconcile \
  --base-url http://127.0.0.1:5030 \
  --repo-root ~/mavsdk_drone_show \
  --drone-ids 1 2 3 \
  --mode auto
```

`--mode auto` is the recommended default:

- use the SITL Control API when the live GCS exposes it and Docker is reachable
- fall back to the canonical shell launcher only when the API is unavailable

Use `--mode shell` only for explicit cold-start or legacy-host workflows.

## Notes

- Instance inventory is limited to the MDS SITL container naming pattern
  (`drone-N`) and prepared MDS SITL images.
- Stop, restart and remove operate on the explicitly checked containers.
  **All visible** selects the displayed rows; the confirmation names the targets.
- **Add aircraft** grows the fleet by the entered count without pruning existing
  containers. Advanced exact-slot setup remains separate.
- In `REAL` mode, SITL Control becomes cleanup-only and only `Remove` actions
  stay available.
- Reconcile is the preferred way to converge the whole local fleet.
- Container log tails first use Docker logs, then fall back to the container's
  file-backed SITL runtime logs such as `startup_sitl.log` when Docker output
  is empty.
- Restart/remove now keep the page inventory visible and show only instance-
  local pending state instead of dropping the whole page into a blocking
  loading shell.
- Background inventory refresh stays visually quiet; only an explicit operator
  refresh shows a visible refresh state.
- Poll-driven load failures use throttled error toasts so temporary outages do
  not spam the operator every few seconds.
- Mobile/touch help icons use tappable inline info popovers instead of
  desktop-only hover titles, so the same hints remain usable on phones and
  tablets.
- Images and operations are intentionally secondary collapsed panels; the
  primary working surface is the searchable instance inventory.
- The in-dashboard image save workflow reuses the canonical
  `tools/release_sitl_image.sh` path. It does not snapshot live per-container
  state or preserve slot-specific runtime env like `hw_id`.

## Validation

This page was live-validated on a Hetzner SITL host against real Docker
containers:

- fresh reconcile to `3`
- single-instance restart
- single-instance remove
- reconcile back to `3`
- telemetry convergence back to `3/3 ready`

The implementation note for that checkpoint is:

- `docs/plans/2026-04-13-sitl-control-phase1-implementation.md`
