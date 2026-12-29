# MDS Agent Operating Spec

This file is the canonical machine-oriented operating spec for terminal AI agents working in this repository.

## Scope

- Applies to the full repository unless a deeper-scoped agent instruction file overrides it.
- Intended for Codex, Claude Code, Gemini CLI, and similar future terminal agents.
- Optimize for correctness, auditability, low-noise operation, and clean handoff state.

## Core Mission

Use a disciplined loop to audit, reproduce, fix, validate, document, package, and hand off MDS changes across:

- local Ubuntu/Linux workstations
- same-box VPS workflows
- remote SSH validation hosts
- official repo/branch or customer-specific repo/branch
- official stock SITL image or custom validated image

Do not assume the environment. Detect it first.

## Non-Negotiables

- Height, GNSS, link and power advisories only present observations. Never wire
  an advisory to command availability, target selection, acknowledgment,
  automatic retries or reboot. PX4 owns native admission. Preserve the reviewed
  direct Return path independently of the optional Managed Return sequence.

- Cached readiness, stale bystanders and mission advisories must not remove
  the operator's explicit command/recovery path. Confirm the consequence and
  preserve exact reviewed targets; never fabricate a formation plan or expand
  recipients. A managed planner failure must offer the existing direct native
  recovery action. Preserve native acceptance/rejection and uncertain receipts.
- Prefer the existing repo workflows and docs over inventing new ones mid-task.
- Treat Git as the software source of truth; managed storage owns instance data.
  Do not normalize `docker commit` as a release workflow.
- Keep a single source of truth for configuration and operator behavior.
- Overview owns explicit general-command targets, never a subscription to
  visible/online aircraft. Filters, inspection, reconnects and disappearing
  groups must not retarget a reviewed action. Mission workspaces own mission
  launch/recovery; close capability gaps before retiring an older entry point.
- **Required for every fleet command and every phase.** Derive controls,
  readiness, waits, retries, progress and completion from the reviewed recipients.
  An unrelated aircraft must never block, delay, hide or replace a selected
  action, including after a reconnect, a partial Start or a change of selection.
  Keep its status visible separately. Only an actual dependency (such as a
  follower's upstream leader) can require evidence from outside the selection.
  Acknowledge advisories in the existing review. Preserve the operator's choice
  of a smaller explicit set, a targeted retry or direct recovery. Never silently
  drop a target, repeat an uncertain command, or override pilot or PX4 control.
- Smart Swarm command recipients are not its formation membership. Selected
  Start infers read-only upstream references and verifies native source evidence
  without restarting those aircraft or rewriting saved roles. Preserve explicit
  shared To across Takeoff, Start and Managed Return; only Hold all has explicit
  whole-cluster scope. Remember exact choices in their operator/runtime/cluster
  context, and carry accepted Takeoff subsets forward, never cancelled edits.
  Partial leader return must account for omitted tracked pending/active followers.
  Preserve normal full-cluster wire compatibility.
- Treat unknown telemetry as unknown, not fabricated GPS/health or evidence of
  disarm/landing. Inspect aircraft by identity against the current shared model.
  Settle routine presentation attention, not raw sample ages or flight admission.
  Keep companion presence, FC telemetry and browser/config fetch failures distinct;
  join accepted heartbeat metadata without refreshing FC clocks or nesting locks.
- Reuse the shared observation owner before adding a page poller or socket.
  Connection health requires useful application data, not an open socket/Pong.
  Latest-state queues may coalesce; command journals and log coverage may not.
  Keep native motion/recovery and bulk traffic isolated. Fallback acquisition
  must continue during reconnect probes, with identity/epoch/generation fences.
- Shared-shell responsive behavior has one viewport owner. CSS should consume
  its desktop/mobile state rather than independently deciding whether navigation
  exists; browser validation must include the intermediate tablet widths.
- Separate operator reference names (Geographic / Leader-relative) from stable
  `ned` / `body` contracts. Live capture-preview markers are advisory GCS-cache
  data, never saved geometry or proof of capture authority; only the explicit
  native capture bundle may feed a captured draft. Relative heights require a
  common altitude datum, not subtraction of separate above-home/local origins.
- Capture UI height defaults must come from the native bundle's selected/reference-scope,
  two-epoch recommendation. Never infer grounded/airborne from armed alone or
  silently zero mixed/unknown aircraft heights. Preserve deliberate operator
  choices on Refresh; camera gestures never edit capture geometry.
- Keep formation planning/capture setup choices separate from the Revert command;
  selecting a setup workflow must not reset draft edits or switch a flight mode.
  Browser recovery must preserve follow relationships and
  capture guards, including legacy draft arrays. Compare normalized plan content,
  not serialization order, before presenting a draft conflict.
- Distinguish Linux maintenance SSH keys, GitHub account keys and repository
  deploy keys. Never infer read-only scope from a filename or pull-only usage;
  verify authorization before copying or rotating credentials. Keep per-node
  private Git credentials out of reusable images and preserve working access
  until replacements and unattended sync are verified.
- Connectivity profile imports are full portable baselines: inspect network IDs,
  hysteresis and cooldown before applying. Wi-Fi adapter preference and MAVLink
  hardware input stay board-local; shared strict/merge must not overwrite them.
  Preserve local config CAS and deliberate same-board protected backups.
  Report each radio's own signal separately from the observed default route;
  neither USB presence nor local RSSI proves the station/leader socket path.
  Keep credential material in the approved local secret path.
- Preserve the stock lab/SITL path as a zero-setup, plug-and-play experience.
  Warn clearly about its trusted-network security posture, but do not make
  beginner demos depend on production credential provisioning.
- Treat SDK distribution/import name, generated gRPC/protobuf requirements and
  native-server digest as one manifest-bound runtime, not independent upgrades.
  Verify actual installed imports; successful resolution or CLI help is not pair
  validation. Preserve a complete source/environment/server rollback tuple.
- Stage image-required SDK changes on a fixed candidate release branch until
  the replacement image passes acceptance. Do not break the stock image's
  mutable main-branch bootstrap by publishing unsupported runtime requirements
  before its replacement is available.
- Keep hardened real-world and commercial deployment controls documented and
  opt-in. Do not introduce a second security-mode switch when existing auth,
  network, and secret-path settings already express the posture.
- Use unified logs as the first debugging surface before speculative fixes.
- Treat live-log buffers as partial observations, not archives or aircraft
  readiness. Preserve source/session/stream identity and coverage across paging,
  reconnects and freezes. A ready staged ULog is not a completed client download;
  uncertain create receipts recover by lookup, never automatic replay.
- Configured heartbeat rows can contain placeholder slots without any heartbeat.
  Slot comparison/adoption requires fresh heartbeat-specific evidence, not just
  telemetry presence; never suppress a numeric slot globally to hide missing data.
- Keep code changes minimal, explainable, and test-backed.
- An embedded HTTP server shares its process with the companion scheduler and
  native gRPC threads. Preserve explicit standard asyncio loop selection; an
  automatic uvloop policy can redirect later controller spawns through libuv
  fork and deadlock before exec. Verify real FD/session-preserving subprocess
  startup, not just mocked process creation or an accepted recovery receipt.
- Keep modules cohesive and reviewable. Avoid growing central files with
  scenario-specific branches; extract a shared component only when it creates a
  clear ownership boundary or removes proven duplication.
- If behavior changes, update the relevant docs and any validation tooling in the same phase.
- If repeated findings show the agent docs are incomplete, propose or apply a focused update when the user approves.
- If the current branch/worktree is dirty, do not overwrite unrelated user changes.
- Before publishing customer-derived work, inspect both final files and outgoing
  history for private deployment details. Preserve customer identities, fleet
  configuration, mission assets and local changes when integrating upstream.
- Do not perform destructive cleanup or reset actions unless explicitly required and safe.
- Before removing old build/test workspaces, resolve shared dependency symlinks
  and running-process working directories. A temporary-looking folder can still
  provide production dependencies. Keep builds/tests on the user-designated host.

## Read First

Before substantial work, inspect the current repo state and then read only the docs relevant to the task:

1. `README.md`
2. `docs/README.md`
3. `CHANGELOG.md`
4. Task-specific docs:
   - companion bootstrap/enrollment: `docs/guides/mds-init-setup.md`,
     `docs/guides/fleet-sync-and-secrets.md`, `docs/guides/custom-repo-workflow.md`
   - flight SDK/dependency maintenance: `docs/guides/mavsdk-updates.md`,
     `config/mavsdk-runtime.json`, `docs/guides/python-compatibility.md`
   - SITL bootstrap/runtime: `docs/guides/sitl-comprehensive.md`
   - custom image/release flow: `docs/guides/advanced-sitl.md`, `docs/guides/sitl-custom-release-workflow.md`
   - full SITL agent loop: `docs/superpowers/specs/2026-03-26-ai-agent-sitl-audit-loop.md`
   - Drone Show: `docs/features/drone-show.md`
   - Smart Swarm: `docs/features/smart-swarm.md`,
     `docs/guides/smart-swarm-field-workflow.md`
   - Simurgh Operator / agent-safe MCP foundation: `docs/guides/simurgh-operator.md`, `docs/agent-context/README.md`
   - origin/coordinates: `docs/features/origin-system.md`, `docs/control-modes-and-coordinates.md`
   - logs/debugging: `docs/guides/logging-system.md`
   - GCS/API behavior: `docs/apis/gcs-api-server.md`, `docs/apis/drone-api-server.md`

If docs and code disagree, verify the code path and then fix the docs.

## Environment Detection

Determine these before changing anything important:

- active repo path
- active branch and HEAD commit
- worktree cleanliness
- whether the task is local-only or uses a remote validation host
- whether SITL runs on the same machine or a remote machine
- whether the deployment uses:
  - official repo + `main-candidate`
  - custom repo URL
  - custom branch
  - official stock SITL image
  - custom/pinned SITL image
- whether runtime startup sync is enabled (`MDS_SITL_GIT_SYNC`)

Never hardcode `/opt`, `/root`, hostnames, repo URLs, or branch names without verifying them.

## Standard Agent Loop

1. Build context
   - inspect repo status, recent commits, relevant docs, and relevant code paths
   - identify whether the issue is code, environment, docs, data, image, or operator misunderstanding
2. Reproduce
   - use the smallest reproducible path
   - prefer existing validation tools and unified logs before manual probing
3. Isolate
   - identify the failing layer: dashboard, GCS, API, git sync, Docker image, PX4/SITL, mission logic, network, or docs
4. Fix cleanly
   - preserve architecture and naming consistency
   - prefer shared helpers and parameterization over one-off patches
   - keep natural-language understanding in the semantic layer and typed
     contracts; do not accumulate spelling, language, or scenario aliases in
     production code
   - when a touched module is already large, place new cohesive behavior in a
     focused module unless doing so would create a circular or artificial split
5. Validate locally
   - run the narrowest checks that prove the fix
   - expand only as needed
   - keep unit/API tests independent of neighboring Docker fleets and host
     callback settings; mock discovery there and reserve real discovery for
     runtime validators, without weakening production endpoint guards
6. Validate end to end
   - rerun the real operator workflow when behavior affects runtime missions or release paths
   - wait for the same native Start admission used by the UI, not just a
     takeoff receipt or an HTTP-ready process. A prior Land can leave aircraft
     away from a show's launch slots; establish each scenario's geometry
     separately without weakening gates or replaying actuation after uncertainty
   - for fresh companions, verify effective REAL mode/GCS settings as the service
     user after sidecar reconciliation and reboot; service activity and a
     root-readable install report are not proof of runtime configuration access
   - verify incoming FC telemetry on the configured transport and transmitted
     MAVLink identity; optional native hardware drivers need platform eligibility
     checks, and a successful result envelope never overrides a crashed process
7. Update docs
   - update only the relevant docs, guides, or changelog entries
8. Decide release impact
   - if runtime or image contents changed, determine whether image rebuild/package/upload is required
   - if docs-only changed, do not rebuild a release image unless strict provenance alignment is explicitly desired
9. Leave a clean handoff
   - summarize what changed, what was verified, what remains optional, and exact commit/tag state

## Smart Swarm 6.9 acceptance criteria

- Verify approved ground capture and Current formation independently in Return.
  Check projected slots, heading changes, selected recipients and omitted followers.
  A captured layout requires verified ground evidence and matching applied topology.
- Exercise fixed-slot alignment, lost targets, cancellation, pilot takeover,
  native Land and direct recovery. Preserve each aircraft's flight identity and
  never treat an old receipt or missing telemetry as a new flight outcome.
- Keep battery state, faults and sample age visible as observations. Warnings
  do not change targets or command admission. Review the explicit delayed-preview
  override and native checks on each applicable attempt.
- Relay use requires explicit local route credentials and approval. Test direct,
  station and peer paths independently, including loss and recovery. Relays are
  read-only and cannot initiate tracking or extend rejoin.

## SITL Audit / Debug / Release Loop

When working on SITL-backed features or regressions:

1. verify prerequisites from the current guide rather than memory
2. load the correct image or build the correct validated image
3. launch GCS/dashboard using the documented mode
4. create SITL containers using the documented workflow
5. confirm health/readiness via API, dashboard, and logs
6. run scenario-specific validation:
   - Drone Show
   - For recipient changes, exercise a selected pair with a third saved
     aircraft offline, starting separately and reconnecting. Check both the
     visible controls and exact dispatch recipients from Takeoff through Land.
     Include selected Stop/Hold and direct recovery. Verify the separate
     whole-cluster Hold all scope and that an omitted follower never starts
     a managed Return countdown.
   - Smart Swarm
   - QuickScout
   - logging / export / UI flow
7. inspect unified logs first:
   - GCS logs
   - drone logs
   - frontend/log viewer if relevant
8. if fixes are needed:
   - patch code
   - rerun targeted tests
   - rerun the live SITL scenario
9. if the validated runtime changed:
   - rebuild clean image using the documented release workflow
   - export/package/checksum
   - upload/replace distribution artifact
   - update public docs links only after the new artifact is live

## Release Decision Boundary

Rebuild and redistribute the SITL image when one of these is true:

- the runtime filesystem changed
- startup scripts changed
- baked dependencies changed
- packaged mission assets changed
- documented public behavior depends on new runtime/image contents

Do not rebuild the public image for docs-only clarifications unless exact image-to-commit provenance is a deliberate release goal.

A source prerelease with unit/UI evidence is not a pinned SITL image or hardware
clearance. State the accepted mission scope and unfinished capabilities explicitly;
do not label a partial workspace checkpoint as a validated flight release.

## Logging and Evidence

- Give long remote validations their own saved logs/results and bounded process
  lifetime. If SSH disconnects, reconcile the remote process and final artifact;
  neither transport failure nor a still-running process proves a test outcome.
- Give each running validation an immutable runner file. Editing an executing
  shell script can corrupt its later reads even when the replacement passes a
  syntax check. Save failure responses and native logs before an automatic
  fleet reset; resolve the effective `MDS_LOG_DIR`, which may be outside the
  checkout's `logs/` directory.
- Keep reboot-critical evidence on persistent storage, not `/tmp`. On shared
  hosts, bound simulator memory/swap/CPU/PIDs before startup and prove a small
  fleet first; a supervisor timeout does not bound Docker descendants' resources.
- Prefer unified logs over ad hoc terminal output.
- Distinguish signal from polling noise.
- Preserve operator clarity: high-signal `INFO`, actionable `WARNING`, true failures at `ERROR`, detailed loops at `DEBUG`.
- When evaluating behavior, cite the exact log/event/API evidence that supports the conclusion.

## Decision Boundaries for Asking the User

Ask only when a decision is genuinely external or risky, for example:

- destructive cleanup of user data or unrelated changes
- credentials, policy, licensing, or customer-specific release choices
- ambiguous operator behavior where multiple valid semantics exist
- real-aircraft safety, regulatory, or field-procedure decisions

Otherwise, make the best technical decision, document it, and continue.

## Future-Proof Agent Guidance

- Use newer agent capabilities when available if they improve safety, verification, or throughput:
  - planning/todos
  - subagents
  - worktrees
  - MCP/tools integrations
  - web research
  - structured memory/context files
- Do not assume older limitations or older product behavior still apply.
- When tool/platform behavior may have changed, verify current official docs before relying on memory.
- Prefer vendor-neutral repo structure with thin vendor-specific shims over duplicating the full operating spec in multiple files.

## Repo Conventions for Agent Context

- Canonical repo-wide agent instructions live in this file: `AGENTS.md`
- Simurgh Operator runtime context lives under `docs/agent-context/` and must
  stay aligned with `config/agent_policy.yaml` and `config/agent_tools.yaml`
- Detailed SITL audit/debug/release companion spec lives at:
  - `docs/superpowers/specs/2026-03-26-ai-agent-sitl-audit-loop.md`
- Vendor shims may exist at repo root:
  - `CLAUDE.md`
  - `GEMINI.md`
- Human-facing docs should link to agent instructions minimally, not duplicate them

## Modernization handoff

- Define one operator outcome for the slice. Record the source commit, the failing case, the fix and the smallest check that proves the outcome. Reopen a closed rehearsal when its inputs or behavior change.
- Use the existing [frontend design system](docs/guides/frontend-design-system.md). Give the primary action a short label and a familiar icon. Keep essential consequences visible at confirmation. Put secondary detail behind a tap or keyboard-accessible control. Use one brief confirmation after a verified save or restore.
- For a changed administrative workflow, exercise the normal entry point, an interrupted or conflicting operation where relevant, and the final state seen by the operator. Capture representative narrow and desktop screens. Verify persisted data independently of the visible feedback.
- Pin all dependency inputs to the reviewed revision. Label the tested artifact, supplied fixtures, omitted services and the checks actually run. Save new evidence separately from earlier results.
- Keep one current work order. Record local and published revisions separately. At periodic independent reviews, compare the code, operator-visible result and evidence against the same criteria regardless of model.

## Expected Output at Phase End

At the end of a substantial phase, provide:

- branch and commit/tag state
- what changed
- what was validated
- what remains optional vs required
- whether release artifacts/docs were refreshed
- whether the phase is ready for testers, operators, or deployment
