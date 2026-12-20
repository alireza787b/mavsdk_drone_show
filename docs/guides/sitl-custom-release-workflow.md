# SITL Custom Release Workflow

## Overview

This guide is the source of truth for advanced SITL image maintenance.

Use it when you need one of these workflows:
- maintain your own fork
- maintain a customer-owned private repo
- build a custom validated SITL image
- package a release archive for other users
- keep a large fleet on a pinned tested image instead of mutable latest-on-boot sync

This guide is about the **Docker SITL image workflow**. It does not replace the real-hardware setup guides for Raspberry Pi, Jetson, or field deployment.

If you are aligning GCS, drones, and SITL around the same customer repo/branch, read [Custom Repo Workflow](custom-repo-workflow.md) first.

For public/private repo authentication, read [Custom SITL Auth Guide](custom-sitl-auth.md). It covers repository read access for the GCS, SITL and image preparation.

## Choose The Right Workflow

| Goal | Recommended workflow |
|------|----------------------|
| Quick evaluation on a fresh VPS | Use the official public archive and `mavsdk-drone-show-sitl:latest` |
| Active development on your own fork | Use runtime git sync with `MDS_SITL_GIT_SYNC=true` |
| Customer delivery or stable demo image | Rebuild a validated image, package it, and deploy with `MDS_SITL_GIT_SYNC=false` |
| Large fleet, 100+ containers | Use a pinned rebuilt image with `MDS_SITL_GIT_SYNC=false` and usually `MDS_SITL_REQUIREMENTS_SYNC=false` |

## Core Rules

- Do not use `docker commit` as the normal release workflow.
- Treat running containers as disposable runtime instances, not as the source of truth.
- Commit changes to git first, then rebuild a clean image.
- After dependency updates, prepare the PX4/Gazebo build-only targets before
  flattening. Updated headers can invalidate an inherited cache; do not defer
  parallel C++ compilation to each aircraft's first startup. Record the actual
  prepared binary digest and verify fresh containers do not repeat that work.
- Startup launches that prepared binary in PX4's foreground daemon mode (`-d`),
  from its rootfs, using the installed airframe/world metadata. It does not run
  `make` or the interactive PXH console in a detached log pipeline. Unsupported
  targets or missing build assets fail explicitly instead of silently selecting
  a different vehicle or compiling at aircraft startup.
- Keep PX4 and the baked `mavsdk_server` pinned inside the image and update them only through a validated image rebuild.
- Use runtime git sync only when you intentionally want mutable latest-on-boot behavior.
- A source prerelease tag does not refresh the downloadable SITL image. Record
  its unit/UI/SITL evidence separately; do not imply an older archive contains
  the tagged runtime, or promote unvalidated mission capabilities to hardware.

## What Container Startup Actually Syncs

When `MDS_SITL_GIT_SYNC=true`:
- the container fetches and hard-resets the `mavsdk_drone_show` repo to the configured branch
- untracked MDS files are cleaned, while runtime artifacts such as `venv/`, `logs/`, and the baked `mavsdk_server` are preserved

What it does **not** refresh as a complete image:
- PX4 source tree
- PX4 build outputs
- system packages
- a supported interpreter/dependency/build-cache baseline

The manifest-backed SDK provisioner can reconcile the native server when idle;
that is not a substitute for a validated source/environment/server tuple or image
rebuild. Explicit custom overrides remain unverified compatibility choices.

That means runtime git sync is useful for development, but it is not a full image refresh and not a reproducible release process.
For private GitHub repos, add `MDS_GIT_AUTH_TOKEN_FILE` or read-only `MDS_GIT_SSH_KEY_FILE` during mutable runtime sync or image preparation; plain HTTPS alone will not clone a private repo. Raw token environment variables are intentionally not supported.
If the build fails with a GitHub `403` and `The token in this link has expired`,
refresh the token file and rerun the build. That is an environment credential
expiry issue, not a reason to switch back to mutable in-container edits.

## Official Tested Archive Workflow

For the shared official image:

1. Download the public archive described in [SITL Comprehensive Guide](sitl-comprehensive.md).
2. Load it with `docker load`.
3. Start containers with:

```bash
bash multiple_sitl/create_dockers.sh 2
```

For stable validated runs, prefer:

```bash
export MDS_SITL_GIT_SYNC=false
export MDS_SITL_REQUIREMENTS_SYNC=false
bash multiple_sitl/create_dockers.sh 2
```

## Development Workflow On Your Fork

Use this when you want containers to pull the latest committed MDS code from your fork or customer repo on boot.

```bash
export MDS_REPO_URL="https://github.com/YOURORG/YOURREPO.git"
export MDS_BRANCH="your-branch"
export MDS_SITL_GIT_SYNC=true
export MDS_SITL_REQUIREMENTS_SYNC=true

bash multiple_sitl/create_dockers.sh 2
```

Recommended rules:
- commit and push before testing changes that must survive container recreation
- do not rely on editing files inside running containers
- rebuild the image once the fork state is approved and needs to become a stable release
- for private repos, make sure the runtime environment can authenticate before you rely on mutable boot sync
- keep `MDS_SITL_GIT_SYNC_PREFLIGHT=true` so the launcher checks repo/branch/read auth before starting containers

## Build A Clean Custom Image

When your fork or customer-specific branch is approved, build a clean image from git:

On a shared host, optionally set `MDS_SITL_BUILD_MEMORY`,
`MDS_SITL_BUILD_MEMORY_SWAP`, `MDS_SITL_BUILD_CPUS` and
`MDS_SITL_BUILD_PIDS_LIMIT` before building. They use Docker's normal units and
apply to the single preparation container, independently of
`MDS_SITL_DOCKER_*` runtime limits. Equal memory/swap limits disable container
swap. Unset settings preserve Docker defaults; choose a budget leaving host/GCS
headroom. Build and validation evidence must live on persistent storage if a
reboot may be needed.

```bash
export MDS_REPO_URL="https://github.com/YOURORG/YOURREPO.git"
export MDS_BRANCH="your-release-branch"

bash tools/build_custom_image.sh \
  "$MDS_REPO_URL" \
  "$MDS_BRANCH" \
  "yourcompany-mds-sitl:v6-custom"
```

Notes:
- the builder keeps one prebuilt Python venv
- PX4 stays pinned in the image with real git and submodule metadata intact
- the final image is flattened so old `docker commit` layer history does not accumulate
- export `MDS_MAVSDK_VERSION` or `MDS_MAVSDK_URL` before building if you intentionally want a different baked `mavsdk_server`
- export `MDS_SITL_KEEP_ARM_TOOLCHAIN=true` before building only if your custom image intentionally needs the PX4 ARM toolchain
- for private repos, prefer authenticated HTTPS via `MDS_GIT_AUTH_TOKEN_FILE`; read-only SSH via `MDS_GIT_SSH_KEY_FILE` is also supported
- the helper validates repo/branch/auth before starting image preparation unless `MDS_SKIP_GIT_ACCESS_PREFLIGHT=true`

### Python and security refresh boundary

The supported Python minors and SDK pair are declared in
`config/mavsdk-runtime.json`. An older Ubuntu image can retain its system
Python 3.10: image preparation provisions the SHA-256-pinned official CPython
source release from `config/python-runtime.json` under its versioned
`/opt/mds-python/` prefix when no supported interpreter exists. It does not
replace `/usr/bin/python3`, add a PPA, upgrade the Ubuntu release or modify PX4,
Gazebo, firmware parameters or control gains. The venv, its health check and
requirements marker use the selected venv interpreter, not the system minor.
Startup never compiles Python; an old image without an eligible interpreter
requires a rebuild. Source provisioning remains subject to the normal final
image build and runtime validation gates.

The build records Python/SDK manifests, interpreter version, SDK binary hash
and compatibility evidence. PX4 provenance records the full checkout commit,
binary SHA-256 and actual gitlink/submodule evidence. An empty submodule status
file is **not** verified provenance: a base checkout without gitlinks is marked
`unavailable_no_gitlinks`. Preserve that limitation in the release manifest.

For a dependency security refresh, install the whole requirements set into an
isolated environment and run both `python -m pip check` and a current
`python -m pip_audit --format json`. Audit the resolved installed graph, not just
exact requirements lines; preserve the report and date. Repeat against the
final image venv after building. Python advisory results do not establish OS,
PX4, native-library or real-hardware security clearance. Credential gates run
after build-secret cleanup and before flattening; see
[Custom SITL Auth](custom-sitl-auth.md#image-prep-read-access).

## Rebuild And Package A Validated Release

If you want a stable distributable release, use the release helper instead of hand-running multiple steps:

```bash
bash tools/release_sitl_image.sh \
  --base-image mavsdk-drone-show-sitl:latest \
  --image-repo yourcompany-mds-sitl \
  --version-tag v6-custom \
  --repo-url "https://github.com/YOURORG/YOURREPO.git" \
  --branch "your-release-branch" \
  --package
```

By default the helper tags the image with the repository's `VERSION`
prefixed by `v`. Set `MDS_SITL_VERSION_TAG` or pass `--version-tag` for a custom tag.

This does all of the following:
- prepares a clean release filesystem
- preserves PX4 provenance metadata
- tags the image as `latest`, the release tag, and the baked commit tag
- exports a stable archive basename
- streams `docker save` directly into `7z` by default when the raw tar is not
  meant to be retained, so packaging stays viable on disk-constrained VPS hosts
- verifies the resulting `.7z`
- writes checksum and manifest files

If you only need packaging for an already-built image:

```bash
bash tools/package_sitl_image.sh \
  --image-repo yourcompany-mds-sitl \
  --version-tag v6-custom
```

## Recommended Deployment Mode For Large Fleets

For customer demos, stable testing, or 100+ containers:

```bash
export MDS_DOCKER_IMAGE="yourcompany-mds-sitl:v6-custom"
export MDS_SITL_GIT_SYNC=false
export MDS_SITL_REQUIREMENTS_SYNC=false

bash multiple_sitl/create_dockers.sh 100
```

Why:
- avoids one git fetch per container at boot
- avoids one Python dependency sync per container at boot
- keeps startup faster and more repeatable
- ensures every container is running the same validated image state

## When To Leave Runtime Sync Enabled

Keep `MDS_SITL_GIT_SYNC=true` only when you explicitly want:
- mutable development behavior
- rapid testing of new committed branch changes
- a temporary staging environment that follows the latest MDS branch content on boot

Do not confuse that mode with a pinned release.

## Archive Naming And Versioning

Best practice for shared release archives:
- keep one stable archive filename
- let Docker tags carry the release version

Example:
- archive file: `mavsdk-drone-show-sitl-image.7z`
- image tags inside archive: `mavsdk-drone-show-sitl:latest`, `mavsdk-drone-show-sitl:v5`, `mavsdk-drone-show-sitl:c2f6e88`

This keeps the download instructions stable while still preserving release traceability.

## MEGA Distribution Workflow

Use the official `MEGAcmd` client for both public downloads and authenticated archive management.

Recommended Ubuntu 24.04 install:

```bash
curl -fsSLo /tmp/megacmd-xUbuntu_24.04_amd64.deb \
  https://mega.nz/linux/repo/xUbuntu_24.04/amd64/megacmd-xUbuntu_24.04_amd64.deb
sudo apt install -y /tmp/megacmd-xUbuntu_24.04_amd64.deb
```

This keeps the official MEGA client under `apt`/`dpkg` management instead of mixing in third-party tools. Use `MEGAcmd` for:

- `mega-login`
- `mega-get`
- `mega-ls`
- `mega-put`
- `mega-export`
- `mega-rm`

Typical release flow:
1. package the image archive locally or on the release host
2. upload the new `.7z`, checksum, and manifest
3. update or replace the public shared link
4. remove obsolete release artifacts you no longer want to keep
5. update the public docs link only after the new upload is confirmed

The repo now includes a helper for the publish step:

```bash
bash tools/publish_sitl_release_to_mega.sh \
  --artifact-dir /path/to/release-dir \
  --mega-target /Root/mavsdk-drone-show-sitl/releases/YOUR_VERSION \
  --json
```

Stage a new versioned folder first. Download that uploaded archive again,
verify its SHA-256 and `7z t`, then load/inspect the exact image before updating
the public link or retiring the old distribution. Keep the accepted archive
available throughout verification. `--replace-existing` removes matching
remote files **before** upload; it is not a transactional release promotion and
must not be used on the only accepted copy.

Recommended auth order:

1. reuse an existing MEGAcmd session
2. or log in with a reusable session string via `mega-session`
3. only use raw email/password stdin fallback when session reuse is unavailable

Why:
- the official `mega-login` command accepts `email password` or `session`
- session reuse avoids putting raw account credentials into the scripted workflow
- the helper keeps release metadata configurable (`repo`, `branch`, `version`, `commit`, target folder, archive basename) so both operators and AI agents can run the same flow without hardcoded account-specific values

If you maintain your own customer distribution, document:
- which tag is the approved release
- which archive file is the public download
- whether older archives are retained or replaced

## Recommended Maintenance Policy

### Isolated validation beside a REAL GCS

Use a separate checkout, API port, log/state directories and owned runtime env
file. Set both the process `MDS_MODE=sitl` and the management configuration path
`MDS_GCS_SYSTEM_CONFIG` to that owned env file. Confirm `mode=sitl`,
`configured_mode=sitl` and `restart_required=false` through runtime-status before
any validator dispatches a simulated command. Do not point a lab at the real
host's configuration file or bypass the validator's mode guard.

Verify container-to-GCS callbacks as well as host-to-container HTTP: one direction
working does not prove that heartbeats/origin retrieval can return through a host
firewall. If needed, add only a temporary bridge/source/destination/port-scoped
rule and remove that exact rule after the owned lab stops.

An explicitly recorded current-source overlay can diagnose source changes when
rebuild headroom is unavailable. Record the base image, source commit and any
temporary dependency additions. This is **not** a rebuilt/pinned distribution
image or release-provenance validation. Never publish it using `docker commit`;
rebuild/package/checksum through the documented release path when space permits.

### Shared releases and custom forks

For official shared releases:
- validate on the release image first
- publish `latest` plus the current release tag
- update docs only after the archive is uploaded and tested

For custom fork maintainers:
- develop on your fork with runtime sync if convenient
- cut a clean rebuilt image once approved
- deploy the rebuilt image with runtime sync disabled for stable fleets

For PX4 updates:
- do not patch around PX4 internals casually
- update PX4 through a deliberate rebuild and revalidation pass
- preserve PX4 git and submodule metadata in the image for provenance and maintenance

## Related Guides

- [SITL Comprehensive Guide](sitl-comprehensive.md)
- [Advanced SITL Configuration Guide](advanced-sitl.md)
- [Custom SITL Auth Guide](custom-sitl-auth.md)
- [Documentation Index](../README.md)
