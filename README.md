# MDS - Mission-Directed Swarm

**Open-source MAVLink fleet operations for PX4 drones, SITL, drone shows, SAR, and cooperative autonomy.**

[![Version](https://img.shields.io/github/v/release/alireza787b/mavsdk_drone_show?sort=semver)](https://github.com/alireza787b/mavsdk_drone_show/releases)
[![License](https://img.shields.io/badge/license-PolyForm%20Dual-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](docs/guides/python-compatibility.md)
[![PX4](https://img.shields.io/badge/PX4-MAVLink-005CAF.svg)](https://px4.io/)
[![MAVSDK](https://img.shields.io/badge/MAVSDK-Python-21D4FD.svg)](https://mavsdk.mavlink.io/)

![MDS logo](assets/brand/mds-logo.svg)

MDS began as MAVSDK Drone Show and now covers a broader PX4-oriented fleet stack:
drone-side runtime, GCS/backend services, React operator dashboard, SITL, real
companion computers, sidecar connectivity, and mission execution workflows. It
is built to stay simple enough for a quick SITL demo while remaining structured
enough for serious multi-drone validation, operations, and custom deployments.

## What MDS Covers

- **Offline drone shows** with SkyBrush-imported trajectories and synchronized execution
- **Smart swarm missions** with live leader-follower coordination and runtime control
- **QuickScout SAR / recon** with multi-drone coverage planning and PX4 Mission Mode execution
- **Unified operations tooling** with SITL, GCS services, Swarm Trajectory planning, and live/historical logs

MDS is a field-operations and research platform, not certified avionics. Flight
testing requires qualified operators, local aviation compliance, geofencing,
failsafe review, and independent safety validation.

### Simurgh maturity boundary

Simurgh Operator is currently a **demo / proof-of-feasibility beta**, not a
production-ready or safety-certified autonomy product. The completed SITL
checkpoint demonstrates that typed intent, guarded confirmation, monitored
actions, telemetry evidence, and ULog review can work together in a repeatable
operator workflow. It does not establish production readiness, real-aircraft
approval, or commercial/field safety.

Use Simurgh only with the documented human-confirmation and circuit-breaker
controls in a trusted SITL or review environment. Treat telemetry gaps,
ambiguous state, provider behavior, and all remaining deferred items as
operator-visible limitations. Real-aircraft and commercial hardening are
explicitly deferred to a later phase; see the
[Simurgh feasibility checkpoint](docs/plans/2026-07-27-simurgh-feasibility-checkpoint.md).

## Start Here

| If you want to... | Start here |
|-------------------|------------|
| run the first demo quickly | [SITL Comprehensive Guide](docs/guides/sitl-comprehensive.md) |
| use the governed Simurgh AI operator or connect an MCP client | [Simurgh Operator Guide](docs/guides/simurgh-operator.md) |
| import and launch a drone show | [Drone Show Guide](docs/features/drone-show.md) |
| run Smart Swarm from the dashboard | [Smart Swarm Guide](docs/features/smart-swarm.md) |
| plan and validate precomputed Swarm Trajectory missions | [Swarm Trajectory Guide](docs/features/swarm-trajectory.md) |
| point MDS at a customer/private repo | [Custom Repo Workflow](docs/guides/custom-repo-workflow.md) |
| install a GCS on a VPS or Ubuntu box | [GCS Setup Guide](docs/guides/gcs-setup.md) |
| deploy real drone hardware | [MDS Init Setup Guide](docs/guides/mds-init-setup.md) |
| build or ship a validated custom SITL image | [SITL Custom Release Workflow](docs/guides/sitl-custom-release-workflow.md) |
| browse everything else | [Documentation Index](docs/README.md) |

## Quick Demo

Start with the **[SITL Comprehensive Guide](docs/guides/sitl-comprehensive.md)**.
It covers the official SITL archive, validation, bootstrap, dashboard launch,
and the current dashboard-first SITL Control workflow.

The stock lab/SITL profile is intentionally plug-and-play: dashboard and
machine API authentication are off on the trusted deployment network, and MDS
warns when a feature uses that open posture. Do not expose that profile to an
untrusted network. Before shared, field, customer, or commercial deployment,
follow the staged hardening path in the
**[GCS Auth Guide](docs/guides/gcs-auth.md)**.

For normal demos, use the dashboard **SITL Control** page to reconcile/start
SITL drones instead of copying low-level shell commands from the README. Shell
and `make` wrappers still exist for automation and advanced operators; see the
**[Operator Makefile Guide](docs/guides/operator-makefile.md)** when you need
scripted control.

The dashboard launcher keeps the FastAPI backend single-process by default, so
telemetry, heartbeats, command tracking, and other in-memory operational state
stay coherent during live SITL runs. Backend auto-reload is only for backend
code editing; the SITL guide covers that advanced mode.

Fresh managed SITL starts with the packaged Azadi Stadium demo origin. Mission Config saves the project origin in its external project database; the active station origin is saved separately in the mode-specific station database. Change either through its Mission Config editor. Project backups carry the project origin, while a private station backup also preserves the station override. See the **[Origin guide](docs/features/origin-system.md)** for these workflows and older file-backed installations.

Dashboard project saves use station storage. Software acquisition uses read access to the selected repository. The former automatic Git publication option is retired.

If you skipped the bootstrap installer and do not have the repo yet, follow the
clone/bootstrap path in the SITL guide instead of copying ad-hoc commands from
the README.

For a first dashboard-driven Smart Swarm run after SITL launch:

1. open `Overview` and check aircraft identities, live telemetry and attention items
2. open `Smart Swarm` and review the saved formation in `Design Swarm`
3. use `Operate` to take off, or take off with QGC/RC and stabilize
4. review `Start Swarm`, then confirm the intended cluster
5. monitor from `Operate`; use Pause/Stop following, Land or Managed Return there when needed

Overview retains general Takeoff, Hold, Land and immediate PX4 Return controls.
Mission setup/start/monitoring belongs to its dedicated workspace. Overview
selection is explicit: first-use Available or the remembered selection; filtering and
reconnecting never change its targets. See the
[Overview operator guide](docs/guides/dashboard-operator.md).

Smart Swarm operator and automation workflows are documented in the Smart
Swarm and SITL guides. The rebuilt SDK 4 image's current two/three-aircraft
[acceptance record](docs/plans/2026-11-12-sdk4-image-release-acceptance.md)
distinguishes tested artifact/runtime scope from later hardware maintenance.

If you need your own fork, custom image, or a pinned redistribution workflow, do not improvise from the demo path. Use:

- **[Custom Repo Workflow](docs/guides/custom-repo-workflow.md)**
- **[Advanced SITL Guide](docs/guides/advanced-sitl.md)**
- **[SITL Custom Release Workflow](docs/guides/sitl-custom-release-workflow.md)**

These advanced and real-hardware paths require stronger PX4/Linux/networking knowledge plus licensing, regulatory, and operational review. If you need private assistance or deployment consulting, contact [Alireza on LinkedIn](https://www.linkedin.com/in/alireza787b/) or [p30planets@gmail.com](mailto:p30planets@gmail.com).

## More Guides

- **[Advanced SITL Guide](docs/guides/advanced-sitl.md)** for custom runtime env vars, mutable boot-sync behavior, and debug-oriented SITL tuning
- **[Logging System Guide](docs/guides/logging-system.md)** for live and historical GCS / drone logs
- **[Logs Operator Workflow](docs/guides/logs-operator-workflow.md)** for illustrated session export and PX4 flight-log retrieval
- **[QuickScout Guide](docs/quickscout.md)** for SAR / recon workflows
- **[Documentation Index](docs/README.md)** for the full map, APIs, archived notes, and deeper references

## Optional Ecosystem Tools

MDS can integrate optional companion-side tools when real hardware needs them:

- **[Smart Wi-Fi Manager](https://github.com/alireza787b/smart-wifi-manager)** for field Wi-Fi profile management on Linux companion computers
- **[MAVLink Anywhere](https://github.com/alireza787b/mavlink-anywhere)** for MAVLink routing over companion computers, LTE/Wi-Fi/VPN, UDP, and serial

They remain standalone projects and are not required for a first SITL demo.

## Product Highlights

- **Single operator surface**: React dashboard for monitoring, control, QuickScout, Swarm Trajectory, and log review
- **Governed AI operator demo**: Simurgh combines live MDS evidence, multilingual semantic planning, human confirmation, durable progress, and circuit-breaker enforcement as an early proof-of-feasibility beta
- **Modern SITL workflow**: prebuilt PX4 Gazebo SITL image, fast container startup, and reproducible custom-image tooling
- **Operational visibility**: unified logging across GCS, drones, and frontend error reporting with exportable sessions
- **Drone Show pipeline**: staged SkyBrush ZIP import, processed trajectory plots, readiness gating, and synchronized launch control
- **Scalable architecture**: designed for anything from a small demo to large validated multi-container runs

## Roadmap Direction

Active and planned work is tracked in [ROADMAP.md](ROADMAP.md). Current research
directions include:

- MCP-compatible AI-agent workflows for drone swarms and fleet operations
- automated SAR, surveillance, and cooperative mission workflows
- PixEagle integration for vision-assisted swarm control
- GPS-denied and indoor swarm feasibility using AI/image-processing pipelines such as monocular vision
- future ArduPilot support exploration
- optimized minimal SIH Docker simulation for lightweight validation

## Dashboard Scope

The dashboard covers:

- live fleet monitoring and control
- mission upload and execution
- Swarm Trajectory planning and advanced route editing
- QuickScout mission planning and monitoring
- live and historical Log Viewer workflows

Map-heavy features such as Swarm Trajectory, the Advanced Route Editor, and QuickScout use Mapbox when available and Leaflet fallback otherwise. See the relevant guides in [Documentation Index](docs/README.md).

## Videos

<table>
  <tr>
    <td align="center">
      <a href="https://www.youtube.com/watch?v=mta2ARQKWRQ">
        <img src="https://img.youtube.com/vi/mta2ARQKWRQ/mqdefault.jpg" alt="MDS 3 Complete Feature Showcase" width="220">
      </a>
      <br>
      <a href="https://www.youtube.com/watch?v=mta2ARQKWRQ">Feature Showcase</a>
    </td>
    <td align="center">
      <a href="https://www.youtube.com/watch?v=VsNs3kFKEvU">
        <img src="https://img.youtube.com/vi/VsNs3kFKEvU/mqdefault.jpg" alt="100-Drone SITL Test" width="220">
      </a>
      <br>
      <a href="https://www.youtube.com/watch?v=VsNs3kFKEvU">100-Drone SITL</a>
    </td>
    <td align="center">
      <a href="https://youtu.be/qRXE3LTd40c">
        <img src="https://img.youtube.com/vi/qRXE3LTd40c/mqdefault.jpg" alt="Smart Swarm Demo" width="220">
      </a>
      <br>
      <a href="https://youtu.be/qRXE3LTd40c">Smart Swarm Demo</a>
    </td>
  </tr>
</table>

- **Project history and walkthrough playlist:** [YouTube playlist](https://www.youtube.com/watch?v=dg5jyhV15S8&list=PLVZvZdBQdm_7ViwRhUFrmLFpFkP3VSakk&pp=sAgC)
- **MDS 5 walkthrough:** coming soon, to be linked here when published

## Documentation

- **[Documentation Index](docs/README.md)**: full guide map
- **[CHANGELOG.md](CHANGELOG.md)**: notable changes
- **[VERSIONING.md](docs/VERSIONING.md)**: release/version workflow
- **[Python Compatibility](docs/guides/python-compatibility.md)**: supported Python versions

## Licensing

MDS uses dual licensing:

- **PolyForm Noncommercial** for education, research, and other non-commercial use
- **PolyForm Small Business** for qualifying small commercial operators
- **Commercial license** for larger commercial deployments

See [LICENSE](LICENSE) and [LICENSE-COMMERCIAL.md](LICENSE-COMMERCIAL.md).

## Contact And Contributions

- **Commercial / deployment inquiries:** [p30planets@gmail.com](mailto:p30planets@gmail.com)
- **GitHub issues:** [bug reports and feature requests](https://github.com/alireza787b/mavsdk_drone_show/issues)
- **Contributing guide:** [CONTRIBUTING.md](CONTRIBUTING.md)

Contributors should start feature branches from `main`. Use short-lived feature or client branches for work-in-progress, then merge back to `main` only after SITL/hardware validation.

## Safety Note

Real-drone deployment requires appropriate flight-test discipline, regulatory compliance, and failsafe validation. Treat SITL success as a prerequisite, not as proof of real-world readiness.
