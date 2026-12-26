# Run a simulation

Start two simulated PX4 aircraft and manage them from the dashboard. No physical
aircraft is needed. Complete [GCS installation](gcs-setup.md) first.

Previous: [Install a ground station](gcs-setup.md)

## Prepare the GCS host

Keep the **8 GB RAM** source-install host for this walkthrough. Simulator
resource use grows with fleet size; begin with two. Check available disk for
the compressed archive, extracted image and Docker's imported copy.

**In the GCS server's terminal**, check Docker:

```bash
sudo docker version
```

If it is missing, install Docker on this Ubuntu host:

```bash
sudo apt update
sudo apt install -y docker.io p7zip-full
```

Keep an existing Docker installation rather than installing a second distribution.

## Downloading the official SITL Docker image

Download the [official simulator archive](https://mega.nz/file/eHBAGSAI#QJvpeEXvbvifpAhTMDs5rKPhRMu2bKzAbW1dgIbmHVk)
in your browser. The filename is `mavsdk-drone-show-sitl-image.7z`.
Use the archive matched to your installed MDS software. The published v6
archive's [acceptance record](../plans/2026-11-12-sdk4-image-release-acceptance.md)
identifies its baked revision and tested scope; it is not physical-flight
qualification.

## Use a local archive

If you downloaded it on your computer, copy it **from that computer's terminal**:

```bash
scp /path/to/mavsdk-drone-show-sitl-image.7z ubuntu@YOUR_SERVER_IP:~/
```

**Back in the GCS server terminal**, install `p7zip-full` if needed, then
verify and load the archive. This checksum is for the linked v6 archive; use
a successor release's published checksum for a different archive.

```bash
sudo apt install -y p7zip-full
cd ~
printf '%s  %s\n' 'ed66ea06ca31db6ae1e15ea7e46b4f3e0997de1aaf9ddd9018e76daf61ec3c0c' 'mavsdk-drone-show-sitl-image.7z' | sha256sum -c - && \
  7z t mavsdk-drone-show-sitl-image.7z && \
  7z x mavsdk-drone-show-sitl-image.7z && \
  sudo docker load -i mavsdk-drone-show-sitl-image.tar
```

Continue only after checksum, archive and image-load success. A changed or
missing archive needs its matching release receipt; do not skip verification.
The archive restores `mavsdk-drone-show-sitl:latest` and `:v6` tags.

## Start and manage simulators

**In the dashboard**, follow [SITL Control: first run](sitl-control.md#first-run).
It walks through switching to SITL, checking **Image ready**, adding two
aircraft, reviewing Enrollment, checking live telemetry and stopping/removing
simulators afterward. All ordinary simulator lifecycle controls are there.

A saved aircraft definition, a running container and live PX4 telemetry have
separate status. A simulator that needs enrollment must be reviewed before it
can receive its selected configuration. After creating aircraft, open
**Overview** and confirm their identities and live data.

## Explore a mission

The fresh SITL project contains saved demo aircraft and show previews. Choose
one workspace and follow its operator guide:

- [Drone Show](../features/drone-show.md): review an imported show and its launch readiness.
- [Smart Swarm](../features/smart-swarm.md): review the formation, take off and start following.
- [Swarm Trajectory](../features/swarm-trajectory.md): author, process and preview coordinated routes.

Check the selected aircraft and mode before confirming a command. Land and
disarm the simulated aircraft before stopping or recreating their containers.

## Troubleshooting

If **Image ready** is missing, check that the image was loaded on this GCS,
not on your workstation. For **Needs enrollment**, review the specific
candidate and existing saved definition instead of creating duplicates.
For missing live data, open the simulator's logs in SITL Control and the
station's [Logs](logs-operator-workflow.md).

## Advanced and development

[CLI automation and lifecycle contracts](sitl-control.md#headless-automation)
· [Runtime configuration](advanced-sitl.md)
· [Private software sources](custom-repo-workflow.md)
· [Build and qualify an image](sitl-custom-release-workflow.md)
· [Runtime acceptance suites](sitl-validation-platform.md)

The stock isolated lab profile supports open machine APIs. Keep it on a trusted
network. Dashboard sign-in does not by itself enable machine API authentication;
shared deployments need the [authentication reference](gcs-auth-reference.md).

<a id="docker-installation"></a>
<a id="load-an-extracted-image"></a>
<a id="run-drone-instances"></a>
<a id="clean-up"></a>
<a id="smart-swarm-notes"></a>

Image loading is above; ordinary start/stop/remove is in [SITL Control](sitl-control.md).
Advanced validation is in the [SITL validation guide](sitl-validation-platform.md).

Next: [SITL Control](sitl-control.md) · [Documentation](../README.md)
