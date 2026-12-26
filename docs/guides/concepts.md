# How MDS fits together

MDS coordinates PX4 aircraft from a ground station. You operate it through a
browser; each aircraft runs a companion service beside its flight controller.
You can learn the same dashboard with simulated aircraft first.

| Term | What it means |
| --- | --- |
| **GCS** | Ground Control Station: the Linux host running the dashboard, API and saved station data. Your browser can be on another computer. |
| **Companion** | Linux computer on an aircraft. It runs MDS, exchanges configuration with the station and communicates with PX4. |
| **Flight controller (FC)** | Runs PX4 and controls the aircraft. A working companion alone does not establish FC telemetry or readiness. |
| **SITL** | Software-in-the-loop simulation. Docker containers run simulated PX4 aircraft on the GCS host. No physical aircraft is needed. |
| **REAL / SITL** | Separate operating modes with separate projects and aircraft rosters. Check the mode before setup or commands. |
| **Hardware ID** | The aircraft's numeric identity. Choose a unique ID; the companion also has its own persistent device UUID. |
| **Callsign / show slot** | A readable aircraft name / position within a show. Neither replaces device identity. |
| **Enrollment** | Your review that pairs a detected companion with a saved aircraft definition. An announcement alone is not acceptance. |
| **Project** | Saved aircraft definitions, formation, origin, mission designs and assets. The active station roster and aircraft pairing have their own state. |

## What you see after setup

**Overview** shows the fleet and general controls. Mission workspaces own their
planning, launch and monitoring. **Mission Config** holds the saved project;
**Enrollment** pairs companions; **Fleet Ops** shows their installed and running
configuration. **Diagnose → Runtime** selects the station mode and **Diagnose →
SITL** manages simulators.

A companion can be present without flight-controller data. Treat missing
telemetry as unknown. Installation, enrollment and aircraft readiness are
separate checks.

## What is saved

Git supplies MDS software. Projects, station settings, accounts and retained
logs live in station storage. A **project ZIP** transfers a design. A protected
**station backup plus recovery key** recovers the station's private data; host
dependencies, VPN/TLS and aircraft-local material need their own protection.

Next: [Install a ground station](gcs-setup.md) · [Documentation](../README.md)
