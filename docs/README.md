# MDS documentation

Start with the concepts, install a ground station, then choose simulation,
companion enrollment or recovery. Operating guides follow the same dashboard
workspaces you use in MDS.

## Getting started

| Step | Guide |
| --- | --- |
| 1 · Understand the system | [How MDS fits together](guides/concepts.md) |
| 2 · Open your first dashboard | [Install a ground station](guides/gcs-setup.md) |
| 3 · Try simulated aircraft | [Run a simulation](guides/sitl-comprehensive.md) |
| Or add an aircraft | [Install and enroll a companion](guides/mds-init-setup.md) |
| Or replace a station | [Recover a protected backup](guides/station-recovery.md) |

[Forgot your password?](guides/gcs-auth.md)

## Operate

| Task | Guide |
| --- | --- |
| Monitor aircraft and choose command targets | [Overview](guides/dashboard-operator.md) |
| Save aircraft, formation and origin; transfer a design | [Mission Config and projects](guides/project-setup.md) |
| Add, stop, restart and remove simulators | [SITL Control](guides/sitl-control.md) |
| Inspect companion software and configuration | [Fleet Ops](guides/fleet-ops.md) |
| Import and launch a show | [Drone Show](features/drone-show.md) |
| Configure a live formation | [Smart Swarm](features/smart-swarm.md) · [Field workflow](guides/smart-swarm-field-workflow.md) |
| Plan coordinated routes | [Swarm Trajectory](features/swarm-trajectory.md) |
| Plan search and reconnaissance | [QuickScout](quickscout.md) · [Planning workspace](features/mission-planning-workspace.md) |
| Find and export logs | [Illustrated log workflow](guides/logs-operator-workflow.md) · [Logging reference](guides/logging-system.md) |
| Edit aircraft Wi-Fi | [Smart Wi-Fi Manager](guides/smart-wifi-manager-dashboard.md) |
| Use the operator assistant beta | [Simurgh Operator](guides/simurgh-operator.md) |

## Advanced deployment

Use these when maintaining an existing installation or changing the ordinary
public-software setup. They are separate from the first-run tutorials.

- **Optional camera integration** with [PixEagle setup, pairing and MP4 walkthrough](guides/fleet-ops.md#connect-a-pixeagle-camera).
- **Station:** [Deployment and updates](guides/gcs-deployment-reference.md),
  [authentication, roles and machine tokens](guides/gcs-auth-reference.md),
  [offline recovery and asset migration](guides/station-recovery-reference.md).
- **Companion:** [Maintenance and configuration recovery](guides/companion-maintenance.md),
  [CLI options](guides/mds-init-cli-reference.md),
  [troubleshooting](guides/mds-init-troubleshooting.md),
  [services](guides/raspberry-pi-services.md),
  [headless provisioning](guides/headless-automation.md).
- **Connectivity:** [MAVLink routing](guides/mavlink-routing-setup.md),
  [VPN](guides/netbird-setup.md), [fleet sync and secrets](guides/fleet-sync-and-secrets.md),
  [fleet profiles](features/fleet-sidecar-profiles.md),
  [transport ownership](guides/connectivity-runtime.md).
- **Custom software and images:** [Repository workflow](guides/custom-repo-workflow.md),
  [private SITL access](guides/custom-sitl-auth.md),
  [advanced SITL](guides/advanced-sitl.md),
  [image build and release](guides/sitl-custom-release-workflow.md),
  [automation shortcuts](guides/operator-makefile.md).
- **Configuration:** [Runtime ownership](guides/runtime-config-sources.md),
  [asset layout](guides/repo-asset-layout.md),
  [environment registry](reference/mds-environment-registry.md),
  [Python compatibility](guides/python-compatibility.md),
  [MAVSDK maintenance](guides/mavsdk-updates.md),
  [Mapbox](guides/mapbox-setup.md), [PX4 parameters](guides/px4-parameter-operator.md).

## Development and API reference

- [Contributing](../CONTRIBUTING.md) · [Architecture](configuration_architecture.md)
- [GCS API](apis/gcs-api-server.md) · [Aircraft API](apis/drone-api-server.md)
- [Agent context](agent-context/README.md) · [MCP clients](guides/simurgh-mcp-clients.md)
- [Frontend design system](guides/frontend-design-system.md) · [UI audit](guides/frontend-ui-audit.md)
- [Coordinates and control modes](control-modes-and-coordinates.md) · [Origin](features/origin-system.md)
- [SITL acceptance tooling](guides/sitl-validation-platform.md) · [Tracking analysis](guides/smart-swarm-tracking-analysis.md)
- [Runtime evidence reports](guides/runtime-evidence-reporting.md)
- [Companion instance storage](reference/companion-instance-data.md)
- [Release process](VERSIONING.md) · [Changelog](../CHANGELOG.md)

## Historical material

[Plans and acceptance records](plans/) and [archived documentation](archives/)
record earlier implementations and their tested scope. Old setup recipes are
historical; use the current tutorials above for installation.

[SDK 4 image acceptance](plans/2026-11-12-sdk4-image-release-acceptance.md)
· [Simurgh feasibility checkpoint](plans/2026-07-27-simurgh-feasibility-checkpoint.md)
· [Legacy CSV migration](guides/csv-migration.md)
· [Original versioned documentation](archives/legacy-versions/)

[Project home](../README.md) · [Report a documentation issue](https://github.com/alireza787b/mavsdk_drone_show/issues)
