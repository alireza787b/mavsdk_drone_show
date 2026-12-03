# Simurgh Operator

Simurgh Operator is the governed AI operator layer for MDS dashboard and MCP
workflows.

The current beta is deny-by-default and combines live read evidence with a
selected, explicitly orchestratable guarded-action surface:

- provider-neutral runtime primitives
- deny-by-default policy evaluation
- YAML-backed curated tool registry
- approval, audit, session, and context-index helpers
- editable agent context files
- ChatGPT-style dashboard operator chat with local history
- dashboard assistant progress and answer streaming over a GCS-side SSE route
- compact activity trace that shows the current step, fades the last one or two
  evidence steps, and hides detailed trace rows behind an in-message disclosure
- optional OpenAI Responses semantic interpretation/composition adapter
- optional public web search for safe current/public facts, separated from local
  MDS state so installed firmware, fleet state, logs, IPs, and credentials stay
  on approved local tools
- authenticated provider-backed semantic routing normalization for typo-heavy,
  multilingual, tone-varying, and wrong-term-but-inferable prompts, without
  sending telemetry/log evidence to the provider
- optional MCP endpoint with resources and policy-allowed read-only GCS tools
- typed arguments for reviewed read-only MCP tools where needed
- dashboard chat execution of selected read-only registry tools, including
  reviewed typed-argument reads when the operator gives explicit IDs/values,
  through the same internal adapter used by MCP `tools/call`
- generated OpenAPI candidate inventory that is not runtime-callable by default
- generated public docs/chunk index with MCP search and bounded chunk retrieval
- read-only drone log, onboard PX4 ULog metadata, and derived ULog summaries
  through approved GCS-side log endpoints, without raw ULog content or erase
  exposure
- a provider-neutral turn-level semantic intent frame that produces one coherent
  routing decision before confirmation, action drafting, read-only tools, or
  provider fallback
- guarded SITL lifecycle actions through canonical GCS SITL Control routes
- guarded curated flight-command drafts through canonical GCS command routes
- no direct drone API exposure

## Maturity boundary: demo and proof of feasibility

Simurgh is an **early demo / proof-of-feasibility beta**, not a
production-ready, safety-certified, or autonomous flight product. The current
checkpoint demonstrates a useful end-to-end SITL workflow: typed intent,
human-gated actions, monitored progress, telemetry reporting, return/land
handling, and bounded ULog evidence. That evidence is encouraging, but it is
not approval for real-aircraft, commercial, regulatory, or unattended use.

Keep the circuit breaker and human confirmation enabled, use trusted SITL or
review environments, and treat missing or ambiguous telemetry as unknown. Real
aircraft hardening, broader flight-stack validation, richer flight-log
correlation, and production operational controls are deferred to a later
phase. The dated evidence, accepted scope, and deferred backlog are recorded
in [the feasibility checkpoint](../plans/2026-07-27-simurgh-feasibility-checkpoint.md);
the latest provider/routing handoff is in the
[routing-resilience checkpoint](../plans/2026-07-28-simurgh-routing-resilience-checkpoint.md).

## Semantic Understanding Boundary

Simurgh should not rely on scattered keyword checks as the user-facing
intelligence layer. Each assistant turn is first interpreted as one structured
intent frame that records the adapted routing text, read-only plan, possible
action draft, confirmation/rejection signal, confidence, and reasons. The route
then consumes that single frame instead of independently asking several regex
classifiers whether the message is a confirmation, action, read-only query, or
provider turn.

The sanitized response trace exposes this frame under `trace.intent` so PM
tests, dashboard UI, and future agent tooling can explain why a turn routed as a
read-only check, action draft, confirmation, rejection, or provider fallback
without scraping answer prose.

This frame is an interpretation layer, not an authority layer:

- semantic interpretation may decide that "go ahead and check SITL instances" is
  a read/status task instead of an approval;
- semantic interpretation may preserve a multi-step action plan such as
  takeoff, wait, move north, then RTL;
- deterministic enforcement still owns registry schema validation, runtime mode,
  approval, circuit breaker, auth, command submission, monitoring, and audit.

Authenticated provider-backed semantic normalization now plugs into this same
frame contract for eligible authenticated turns, including action requests that
the offline fallback parser recognizes only partially. It may improve typo,
language, tone, paraphrase, wrong technical term, ordered-sequence, and
target-memory understanding, but it only returns concise routing text plus
metadata. Its maintained prompt contract is the
`semantic_routing_instructions` block in `config/agent_assistant.yaml`; there is
no second hidden prompt copy in Python. Genuine ambiguity produces one short provider-derived clarification
question instead of falling through to docs or generic assistant prose. The
semantic layer receives no telemetry, logs, ULog content, IPs, coordinates,
tokens, or tool results. It may interpret a stop/reject request, but it never
confirms, submits, or directly cancels an action. The local session/run resolver,
typed planner, registry schema validation, runtime mode, approval gate, circuit
breaker, command submission, monitoring, and audit layers remain the authority.
Configured sensitive spans in an otherwise eligible semantic-routing request
are replaced with opaque, turn-local placeholders before the provider call and
restored only inside the locally validated structured result. Placeholder
descriptors carry type and position, not the original value. If the request
cannot be routed safely after tokenization, the normal local sensitive-input
block remains authoritative.
Approval/rejection classification must cite an exact span from the current
authenticated operator message. An ungrounded provider control label cannot
execute or cancel anything; when a pending draft exists, Simurgh shows that
draft for review instead.
Facts already parsed by the local typed planner must remain an ordered subset of
the provider-normalized draft. A semantic rewrite that changes a recognized
target, mission type, altitude, wait, direction, or translation is discarded;
the provider cannot silently turn a typed 10 m request into 100 m. When Simurgh
asks a clarification, the next semantic turn also receives the bounded prior
request and clarification question so the answer does not lose the mission
being clarified.

Provider normalization is a best-effort interpretation aid, not an availability
dependency. Invalid provider output, timeouts, and provider HTTP failures must
not discard a typed draft already built by the local planner. A complete local
draft continues to the normal confirmation gate; an incomplete local draft
continues to the normal conversational missing-detail gate. Simurgh asks a
generic interpretation clarification only when neither layer produced a typed
draft, and provider failure details remain in trace/audit metadata rather than
operator-facing prose.

The route arbitration contract is exposed in `trace.intent.route_commitment`:

- `typed-guarded-action-complete` permits a bounded local draft to continue
  through confirmation, precondition, circuit-breaker, and monitoring gates
  when the provider is unavailable.
- `typed-local-read-complete` keeps an authoritative current-state read local.
  This includes live fleet position/readiness and explicit coordinate-to-country
  lookup; a provider cannot replace live telemetry with configured origin data
  or promote a readiness question into a flight command.
- `typed-read-provider-refinement` leaves ambiguous, multilingual, typo-heavy,
  composite, or documentation-oriented reads eligible for provider
  normalization. If that call fails, Simurgh uses the local result when it is
  complete or asks one concise clarification when it is not.

Provider HTTP service failures, including rate limiting (`429`) and transient
gateway/server responses, are recoverable chat failures. They remain in
trace/audit metadata, never appear as raw transport errors, and never authorize
a command. Schema, policy, grounding, and safety failures remain real
interpretation failures and are not silently converted into actions.

Current fleet latitude/longitude/altitude answers come from the newest accepted
GCS telemetry sample. Altitude is always labeled with its frame (`REL`, `LCL`,
`BARO`, or `MSL`); the configured mission/global origin is a separate
`origin_status` read. When country is requested, Simurgh uses the packaged
offline boundary resolver and labels the result as approximate informational
context, not navigation, legal, airspace, or flight-authorization evidence.
Explicit numeric coordinate questions use that local resolver and do not
require provider or web access.

## Dashboard Chat UX Contract

The `/simurgh` dashboard surface should stay chat-first and low-noise:

- local browser history is a convenience cache under `mds.simurgh.chat.v2`, not
  the authoritative backend session store;
- each chat row has a quiet hover/focus overflow menu for deleting only that
  conversation;
- the destructive clear-all action stays behind the history header overflow
  menu, not as an always-visible primary action;
- assistant copy controls and code-snippet copy controls stay hidden until
  hover/focus or touch interaction;
- progress and streamed answer deltas stay inside the active assistant message;
- assistant answers render compact Markdown tables, lists, code, bold text, and
  only safe clickable dashboard/doc/HTTPS links.
- short status/readiness/location questions use a brief deterministic answer
  with explicit `Ready`, `Armed`, `Flight state`, and altitude-frame labels;
  detailed evidence remains available when the operator asks for it.
- guarded action drafts show a backend-generated, ordered operator plan first;
  raw action JSON stays available from a dashboard disclosure and the sanitized
  response trace, but it is not the default conversation view.
- command and SITL progress stays in one live action item: the current sequence
  step remains prominent, the most recent steps remain visible, and the complete
  trace is available on demand.
- the cross-chat operation strip shows only currently active durable runs.
  Terminal success/failure evidence remains in its originating conversation and
  backend action journal, but opening a new chat does not restore old terminal
  cards into the composer workspace.
- SITL lifecycle prompts that ask to inspect a stale/current instance before a
  guarded remove/restart draft must check local SITL inventory first. Simurgh may
  infer `instance_names` from runtime inventory only after a typed lifecycle
  draft exists and exactly one SITL instance is listed; zero or multiple listed
  instances must keep the draft incomplete and ask the operator to identify the
  target. This inference does not depend on a list of user phrases or typos.
- SITL instance list/count/status follow-ups stay on local registry tools, even
  when a text provider is configured and authenticated. Provider semantic
  rewrite and provider composition must not replace local SITL runtime evidence
  for these checks.

Changing this UX should include a focused Jest test for history actions,
Markdown rendering, and copy controls. Browser-level visual regression is still
recommended before conference or field-demo handoff.

## Current Autopilot Support

MDS is currently **PX4-first and PX4-validated**. The production assumptions in
the GCS, companion workflows, readiness checks, MAVSDK command paths, PX4
parameter guidance, SYS_ID guidance, show execution, QuickScout, and Swarm
Trajectory flows are built and tested against PX4.

ArduPilot is a future integration candidate because it can also expose MAVLink,
but it is **not currently a supported or validated MDS flight-stack target** for
command/control. Before MDS advertises ArduPilot support, the project needs an
explicit adapter and review path for parameter names, flight modes, mission
semantics, offboard/control behavior, SITL coverage, bench tests, field tests,
operator docs, and safety policy.

Operator answer to give today: use PX4 for current MDS deployments; do not treat
ArduPilot as production-supported until an ArduPilot adapter has passed the same
tests and documentation gate.

## Configuration Files

Core artifacts:

- `config/agent_policy.yaml`
- `config/agent_tools.yaml`
- `config/agent_assistant.yaml`
- `config/agent_general_knowledge.yaml`
- `config/agent_public_places.yaml`
- `config/agent_provider_smoke.yaml`
- `docs/agent-context/context-index.yaml`
- `docs/agent-context/system-guidelines.md`
- `docs/agent-context/operator-guidelines.md`
- `docs/agent-context/safety-policy.md`
- `docs/agent-context/tool-usage-guidelines.md`
- `docs/agent-context/field-log-review-workflow.md`
- `docs/agent-context/provider-smoke-workflow.md`
- `docs/agent-context/prompts/default-operator.md`
- `docs/agent-context/evals/simurgh-foundation.yaml`
- `docs/agent-context/evals/simurgh-advisory-provider.yaml`
- `docs/agent-context/evals/simurgh-dashboard-prompts.yaml`
- `docs/agent-context/generated/simurgh-openapi-tool-candidates.yaml`
- `docs/agent-context/generated/simurgh-docs-index.json`
- `docs/guides/simurgh-mcp-clients.md`

Do not hardcode prompt text, policy text, or tool rules in provider adapters. Add
or change the artifact first, then update tests and docs in the same slice.

`docs/guides/simurgh-readonly-checkpoint.md` is retained only as project
history. It is deliberately excluded from the runtime context index; current
behavior, validation, and safety rules live in this guide and the versioned
policy/tool artifacts above.

## Advisory Evals

The runnable advisory-provider eval suite is:

```bash
python3 tools/run_simurgh_advisory_evals.py
```

The default suite uses deterministic mock turns and offline OpenAI fixtures. It
must not call live providers, expose mutation-capable MCP tools, use direct drone
APIs, submit raw GCS commands, or require raw API keys. Add new operator examples to
`docs/agent-context/evals/simurgh-advisory-provider.yaml` as workflows and
provider prompts evolve, then rerun the suite and update docs in the same slice.
If `--allow-live-provider` is used for a special manual run, fixture-backed
scenarios still stay offline; only scenarios without fixtures may call the
configured provider.

## Dashboard Prompt Evals

The dashboard-path prompt suite is:

```bash
python3 tools/run_simurgh_dashboard_prompt_evals.py
```

This suite exercises the actual dashboard assistant orchestration path rather
than forcing a provider. It runs PM-style multi-turn conversations through
query adaptation, session topic memory, local read-only MDS tools, and audit
metadata. Use it whenever routing, answer composition, MCP/read-tool coverage,
or conversational follow-up behavior changes. Add examples to
`docs/agent-context/evals/simurgh-dashboard-prompts.yaml`; keep prompts
sanitized and free of private coordinates, IPs, credentials, partner/site names, or
field logs.

The dashboard suite injects fixture-backed drone log/ULog transport. It must
not contact live companion APIs merely because a SITL or field drone happens to
be online on the validation host.

## Provider Smoke

The manual provider smoke suite is:

```bash
python3 tools/run_simurgh_provider_smoke.py
```

Dry mode is the default and does not call OpenAI. It validates the configured
scenario prompts, builds a text-only OpenAI Responses request, and checks that
the request preserves `store=false`, `tools=[]`, `tool_choice="none"`,
`parallel_tool_calls=false`, no conversation state, and `mds_execution=none`.

Live smoke requires an absolute restricted key file:

```bash
python3 tools/run_simurgh_provider_smoke.py --live --api-key-file /etc/mds/secrets/openai_api_key
```

Use live smoke only from a trusted validation host or maintenance window after
offline tests pass. The smoke report omits raw response content by default and
prints a content hash plus length. Keep
`MDS_AGENT_ACTION_CIRCUIT_BREAKER=true` and
`MDS_AGENT_ALWAYS_CONFIRM_BEFORE_ACTION=true`. MCP does not need to be enabled
for provider smoke; if it is enabled for a separate MCP validation, keep
`MDS_MCP_REQUIRE_AUTH=true`. Do not change `MDS_MODE` for provider smoke; the
OpenAI provider smoke path is text-only and does not execute tools.

## MCP Smoke Client

The external MCP validation client is:

```bash
python3 tools/simurgh_mcp_smoke_client.py --base-url https://<gcs-host> --token-file /path/to/agent-token --json
```

It validates the HTTP MCP path that n8n, Claude, VS Code bridges, and custom
agents use: `initialize`, `prompts/list`, `prompts/get`, `tools/list`,
`resources/list`, `resources/read`, `mds.operator.question.answer`,
`mds.docs.search`, `mds.docs.chunk.read`, and
`mds.simurgh.tool_candidates.read`. It also fails if the tool menu exposes
obvious raw/action/admin tool names, verifies that the live registry reports
zero unpromoted generator-eligible read-only candidates, and verifies that a
direct action request is blocked or dry-run only. Use it before debugging a
specific external client, and never put bearer tokens in committed MCP client
configuration.

When field logs produce new lessons, do not paste raw artifacts into eval
fixtures or context files. Follow
`docs/agent-context/field-log-review-workflow.md`: keep raw evidence private,
hash the source artifact, redact identifiers and network details, encode only a
minimal reusable pattern, and validate the scenario offline before reviewer
approval.

## Environment Variables

Default installs enable the local assistant orchestrator with deterministic mock
text composition. Guarded actions remain subject to the registry, confirmation,
and circuit breaker; MCP remains off:

```text
MDS_AGENT_ENABLED=true
MDS_MCP_ENABLED=false
MDS_AGENT_ACTION_CIRCUIT_BREAKER=true
MDS_AGENT_ALWAYS_CONFIRM_BEFORE_ACTION=true
MDS_AGENT_PROVIDER=mock
MDS_MCP_ALLOWED_ORIGINS=
MDS_MCP_REQUIRE_AUTH=true
MDS_MCP_REQUIRED_SCOPES=agent,admin
```

Operator-facing controls should stay small:

- **Agent enabled** maps to `MDS_AGENT_ENABLED`.
- **MCP enabled** maps to `MDS_MCP_ENABLED`; keep
  `MDS_MCP_REQUIRE_AUTH=true` outside isolated local development.
- **Circuit breaker** maps to `MDS_AGENT_ACTION_CIRCUIT_BREAKER=true`.
  It is the final execution stop: upstream planning and approval can still explain
  what would be called, but the executor must not run non-read-only tools while
  this is enabled.
- **Always confirm actions** maps to
  `MDS_AGENT_ALWAYS_CONFIRM_BEFORE_ACTION=true`. It is the approval gate
  immediately before the final executor layer.
- **OpenAI provider/model/key file** map to `MDS_AGENT_PROVIDER`,
  `MDS_AGENT_OPENAI_MODEL`, and `MDS_AGENT_OPENAI_API_KEY_FILE`.
- **Web search** maps to `MDS_AGENT_WEB_SEARCH_ENABLED`. It is only used for
  public/general prompts after local MDS tools decline the request; fleet state,
  logs, private network details, credentials, and operational actions stay out
  of the web-search lane. Reviewed public-place answers and explicit numeric
  coordinate-country lookups are answered locally first; an unknown public
  place may use web search only when the provider lane is enabled and returned
  sources are available.

The dashboard Simurgh settings panel hot-applies these operator-facing keys to
the running GCS process and persists them to `/etc/mds/gcs.env`; a full GCS
restart is not required for provider/model, MCP enablement, or the safety
checkboxes to affect new Simurgh turns. Advanced keys remain editable from the
Environment page.

`MDS_MODE` is the only real-vs-SITL GCS runtime environment switch and Simurgh
uses it for policy posture. There is no separate user-facing Simurgh mode or
real-command override. If the circuit breaker is on, Simurgh may still produce
a dry-run explanation of the tool and arguments it would use, but the final
executor layer must not perform the action. If the circuit breaker is off, the
current `MDS_MODE`, tool risk policy, and human-confirmation rules still apply.
This switch belongs only to the optional Simurgh layer: it does not disable,
enable, or redefine normal human-operated MDS controls, vehicle readiness,
Bench, Take Off, mission, or recovery behavior.

## Guarded Actions

Simurgh uses one action workflow for simulation and real operations:

1. interpret the operator request;
2. draft a typed payload for one curated registry tool;
3. ask for confirmation when policy requires it;
4. evaluate runtime policy and the final circuit breaker;
5. submit only through the canonical GCS route for that tool when allowed;
6. when the operator asks to wait, report progress, or run a dependent cleanup,
   monitor the matching command/operation status until terminal success,
   terminal failure, cancellation, or a bounded timeout.

The active `MDS_MODE` only changes which registry tools are valid. It does not
create a separate agent mode. In `sitl`, guarded simulation tools can draft and
submit:

- `mds.sitl.instances.create` for one new SITL instance via
  `POST /api/v1/system/sitl/instances`;
- `mds.sitl.fleet.reconcile` for a requested fleet count such as “create 4 SITL
  drones” via `POST /api/v1/system/sitl/reconcile`;
- `mds.sitl.instances.action` for restart/remove of explicitly named SITL
  instances via `POST /api/v1/system/sitl/instances/actions`.

Direct lifecycle wording such as “build one SITL”, “start a SITL”, “create one
SITL instance”, or the same request phrased as “create one drone instance” while
the active session topic is SITL is treated as an action request and must produce
a guarded draft. Instructional wording such as “how do I build a SITL instance?”
remains help/docs guidance and must not create a pending action.
If the operator asks to "report when ready", "report when created", or uses
equivalent rough wording, the draft should request operation monitoring so the
assistant reports terminal create/reconcile status in chat instead of handing
the operator a raw status endpoint as the primary next step.

In `real`, those tools are denied by policy because their risk class is
`simulate`.

Flight commands use `mds.flight.command.execute`, which wraps a small typed set
of GCS command payloads and never exposes raw command submission. SITL lifecycle
actions use the same confirmation, audit, progress, and circuit breaker path.
Guarded status alone does not make a tool conversationally executable. A tool
must also declare an `assistant_action` contract in `config/agent_tools.yaml`,
including its intent family and monitor kind. Adding a future guarded endpoint
therefore cannot silently expose it to semantic planning before its typed
adapter, policy, monitoring, tests, and docs are ready.

Conditional action clauses are represented as typed registry facts rather than
provider-generated code or phrase-specific executor rules. A read-only tool may
publish bounded `assistant_facts` in `config/agent_tools.yaml`; the semantic
layer can reference only those fact IDs, registered value types, comparison
operators, and schema-valid read arguments. Simurgh evaluates every condition
before showing an approval and again immediately before dispatch. A condition
that is already false produces a visible `Not needed` result without creating a
pending approval or action run. An unavailable condition blocks the action
instead of guessing. The dashboard keeps the human-readable `Only if` condition
and action sequence visible while leaving the raw typed payload behind an
optional details control.

For follow-up action turns, Simurgh may infer an implicit target such as "the
drone" only from the previous submitted action in the same assistant session. It
must say that target was inferred and keep the same policy/circuit-breaker gate.
When a single SITL create/reconcile result clearly identifies `drone-N`, Simurgh
stores that as the next single follow-up target for the same session. If multiple
targets are possible, it must ask for the target instead of guessing.
If there is no stored target but the live runtime has exactly one action-safe
candidate, Simurgh may infer that target from live evidence rather than operator
wording. In `sitl`, one running SITL instance such as `drone-1` is enough
evidence. In either runtime, exactly one fresh live heartbeat/telemetry target is
enough evidence. Configured fleet entries alone are not enough, because "4
configured drones" does not mean "one intended action target". If the live
evidence has zero or multiple candidates, Simurgh asks one concise
conversational target question and keeps the parsed mission sequence visible.

With an authenticated provider configured, action wording is first normalized by
the semantic layer across language, tone, typos, paraphrases, and technical
wording. The offline/mock parser accepts the canonical action grammar as a
deterministic fallback. Both paths converge on the same typed draft, registry
schema, confirmation, circuit breaker, and GCS validation; provider text is
never submitted as a command. The fallback is also a one-way completeness
backstop: if it independently recognizes more ordered steps than a provider
plan, Simurgh asks one clarification rather than silently dropping those steps.
It does not veto a complete semantic plan merely because the operator used
another language or wording that the fallback does not recognize.

SITL lifecycle requests omit installation defaults unless the operator
explicitly overrides them. The service resolves omitted git-sync,
requirements-sync, image, network, and startup-script settings from the active
deployment once, then records the effective values in operation metadata.
Create/reconcile/restart/remove mutations are serialized across assistant
actors and service callers so condition rechecks, ID/IP allocation, launch, and
cleanup cannot race. An explicit duplicate instance ID or IP fails visibly
instead of replacing an existing container.

Long-running action monitoring is status-based, not sleep-based. Flight commands
poll the canonical command tracker. SITL create/reconcile/restart/remove actions
poll the SITL operation endpoint returned by the curated registry route. Command
monitoring follows the tracker's mission-specific `timeout_at`; each SITL
operation publishes its bounded monitor window in operation metadata. A
dependent post-action such as "land, wait until disarmed, then remove the SITL
instance" runs only after the command reaches terminal success; it is skipped on
failure, cancellation, or timeout.
After monitored LAND or RTL, command-tracker success is not treated as proof of
landing. Simurgh waits for fresh target telemetry to confirm disarm, landed or
settled state, bounded relative altitude and vertical speed, and for RTL a
non-negative bounded distance to home. The deployment thresholds are
`MDS_AGENT_FINAL_STATE_MAX_RELATIVE_ALTITUDE_M` (1.0 m),
`MDS_AGENT_FINAL_STATE_MAX_VERTICAL_SPEED_MPS` (0.75 m/s), and
`MDS_AGENT_RTL_MAX_HOME_DISTANCE_M` (5.0 m). Missing, stale, malformed, or
negative evidence is not treated as success. Simurgh reports an explicit
unverified final state and stops dependent steps if verification times out.
Every dispatched post-action is re-evaluated against the current policy and
circuit breaker. Sequence command idempotency keys are derived from the draft id
and ordered step number, so a transport retry cannot create a new movement
command. Assistant turns are serialized per authenticated actor so overlapping
confirm/retry messages cannot execute the same pending plan concurrently.
The dashboard progress stream is sequence-aware, so repeated updates replace the
same step row instead of duplicating it, and timeout states stay visible rather
than collapsing into a generic success label.

Compound flight requests may produce a primary command plus bounded dependent
post-actions. For example, “takeoff to 10 m, wait 10 s, then move 10 m north and
RTL” drafts one monitored TAKE_OFF command followed by a bounded delay, a typed
PRECISION_MOVE command, and a final RETURN_RTL command. The final executor,
confirmation, command tracker, and circuit breaker rules are identical in SITL
and real runtime.
Wait steps are validated before the primary command is dispatched. The
deployment limit is `MDS_AGENT_SEQUENCE_MAX_WAIT_SEC` (300 seconds by default);
requests above it are rejected visibly and are never silently shortened.
Conditional mission wording follows the same path when the operator clearly
asks Simurgh to act, for example “if it is ready, send it to this mission”.
Readiness-only wording such as “should it land?” or “can it RTL safely?” remains
read-only advisory/status. A complete typed readiness question remains read-only
even when it names the possible next action, for example “is drone 1 ready to
take off?”. A provider cannot promote that question into an action draft. If the
intent is genuinely ambiguous, Simurgh asks whether the operator wants a
readiness check or a guarded action plan instead of falling back to generic
provider or safety boilerplate.

Sequence boundaries matter. Clauses separated by `then`, `after that`,
punctuation, an explicit wait, or RTL/return wording become ordered monitored
steps. Same-clause motion components stay together, so "move 10 m east and climb
3 m at the same time" remains one precision move, while "move 10 m east, then
climb 3 m" becomes two precision moves. If the operator wording is ambiguous
and the target or ordering cannot be inferred from the active session, Simurgh
must ask a concise clarification instead of collapsing the sequence to the final
command.

Status follow-ups after a guarded action should use the nearest live local
evidence surface before any generic provider/docs answer. SITL instance-count
and policy questions use the SITL registry state tools. SITL vehicle readiness
questions use Docker/SITL instance state plus PX4/MAVLink heartbeat/telemetry
where available. Flight-session summaries use the command tracker and local
read-only fleet/log tools. Public web search and provider composition are only
used after local MDS state is not the right evidence source.

Pending draft follow-ups are also local session-context reads. If the operator
asks whether the current draft includes a wait, movement step, RTL, cleanup, or
other planned segment, Simurgh answers from the private pending draft and states
that no action has executed yet. If a submitted action record exists but a newer
pending draft is active, the pending draft is the nearest context unless the
operator explicitly asks about the previous executed/submitted command.

Guarded action confirmations are local runtime decisions, not provider-composed
answers. When a pending draft is shown in dashboard chat, the UI presents compact
**Confirm**, **Reject**, and **Amend** controls tied to that draft id. Typed
confirmations such as `confirm action act-...` use the same path. Amend opens
the normal composer against one immutable pending draft; the semantic layer
must preserve every unchanged step and return a complete replacement plan. The
original draft remains unexecuted, and the replacement receives a fresh draft
id and the normal confirmation gate. If a browser stream or network request
drops before the next turn, Simurgh may recover exactly one recent pending draft
for the same operator and execute it after policy evaluation. If there is no
pending draft, or there are multiple recent pending drafts, Simurgh must not
guess; it gives a local no-execute answer using the live runtime policy state
and asks for the specific draft id or a fresh action request. Public context
defaults must not be used to answer confirmation-state questions.

The confirmation view must remain operator-interpretable: show the inferred
target, ordered steps, waits, movement direction/distance, RTL/land/cleanup
steps, monitor condition, and circuit-breaker posture in prose or bullets. Keep
the typed payload available for audit/reviewer inspection, but do not make raw
JSON the only visible explanation of what would execute.

The **Stop Simurgh response** control aborts only the current answer transport.
It does not own, hide, or cancel an approved action run. Approved work is stored
in the durable action-run journal and continues independently of the chat HTTP
or SSE connection. The operator page reconnects with an event cursor, replays
missed steps, and shows the same human-readable plan from confirmation through
terminal reporting. Every run snapshot includes the journal revision and last
event id so delayed snapshots or progress events cannot move a nonterminal card
backward.

An active run exposes **Pause after step**, **Resume**, and **Cancel remaining**
controls. Pause and cancellation take effect at a safe step boundary: a command
already dispatched to GCS is not recalled mid-step, but no later undispatched
step starts. `pause_requested` and `cancel_requested` remain visibly pending
until the runner reaches that boundary; once the boundary is applied, the UI
shows `Paused` rather than retaining the earlier `Pausing` request. A GCS
restart never resumes an orphaned run. The prior owner lease remains
authoritative until it expires; the journal then marks the run `interrupted`
before releasing its resources. The first-party action-run endpoints are:

- `GET /api/v1/simurgh/action-runs`
- `GET /api/v1/simurgh/action-runs/{run_id}`
- `GET /api/v1/simurgh/action-runs/{run_id}/events`
- `GET /api/v1/simurgh/action-runs/{run_id}/events/stream`
- `POST /api/v1/simurgh/action-runs/{run_id}/controls`

These dashboard endpoints are actor-scoped and are not automatically promoted
to the external MCP tool menu.

Terminal action-run history is pruned by age and per-operator count using
`MDS_AGENT_ACTION_RUN_MAX_AGE_DAYS` and
`MDS_AGENT_ACTION_RUN_MAX_RECORDS`. Retention never removes active runs. The
ownership lease is controlled by `MDS_AGENT_ACTION_RUNNER_LEASE_SECONDS`; active
runners renew it on an independent keepalive derived from the configured lease,
not from chat/progress traffic. Ownership loss propagates to the action
coordinator and cancels further orchestration; it is never discarded as a
background-task detail. An expired owner is interrupted rather than resumed.

When one operator turn combines a current-state question with an action request,
for example configured fleet/SITL counts plus "build one", Simurgh should run
the policy-approved read-only status tools first, show that evidence, then stop
at the normal guarded action confirmation gate. The read-only precheck must not
bypass human confirmation, approval policy, route validation, or the circuit
breaker.

If the operator cancels a draft or asks a follow-up such as "read again",
"same sequence", "do the job", or "try again", Simurgh may replay the last
action request text stored in the private session context. Replay still creates
a fresh draft id and still requires the normal confirmation/policy path. It must
not re-run an old draft blindly, and it must preserve the last submitted action
context, such as the single SITL `drone-N` target created earlier in the same
session.

Keep `MDS_AGENT_PROVIDER=mock` on unauthenticated or field-reachable GCS
services. If `MDS_AGENT_PROVIDER=openai` is enabled for text composition, the
assistant API refuses turns unless the request has an authenticated MDS
operator/admin session or a bearer token with `agent`, `operator`, or `admin`
scope. Drone-only bearer tokens are not accepted for external provider calls.
This prevents an exposed GCS or lower-privilege machine token from becoming an
external-provider, cost, or data-egress surface.

Tool discovery, capability answers, draft creation, confirmation, and dispatch
all use the authenticated actor role. `viewer` and legacy `agent` callers can
use approved status/evidence tools, `operator` callers can use reviewed
operator actions such as curated flight commands, and `admin` is required for
host-level lifecycle mutations such as SITL create/reconcile/remove. The role
is re-evaluated with policy immediately before dispatch; a capability answer
never advertises a guarded tool that the current actor cannot use.

Advanced paths:

```text
MDS_AGENT_POLICY_FILE=config/agent_policy.yaml
MDS_AGENT_TOOL_REGISTRY_FILE=config/agent_tools.yaml
MDS_AGENT_CONTEXT_INDEX_FILE=docs/agent-context/context-index.yaml
MDS_AGENT_ASSISTANT_FILE=config/agent_assistant.yaml
MDS_AGENT_ASSISTANT_HISTORY_FILE=runtime_data/simurgh/assistant_turns.jsonl
MDS_AGENT_ASSISTANT_HISTORY_MAX_AGE_DAYS=30
MDS_AGENT_ASSISTANT_HISTORY_MAX_RECORDS=200
# Default uses the station runtime directory. Set an absolute path for a separate database.
# MDS_AGENT_ACTION_RUN_DB=/path/to/action_runs.sqlite3
MDS_AGENT_ACTION_RUN_MAX_AGE_DAYS=30
MDS_AGENT_ACTION_RUN_MAX_RECORDS=200
MDS_AGENT_ACTION_RUNNER_LEASE_SECONDS=60
MDS_AGENT_DOCS_INDEX_FILE=docs/agent-context/generated/simurgh-docs-index.json
MDS_AGENT_PROVIDER_MAX_CONCURRENCY=4
MDS_AGENT_OPENAI_API_KEY_FILE=
MDS_AGENT_OPENAI_MODEL=gpt-5.6-sol
MDS_AGENT_OPENAI_BASE_URL=https://api.openai.com/v1
MDS_AGENT_OPENAI_TIMEOUT_SEC=30
MDS_AGENT_OPENAI_MAX_OUTPUT_TOKENS=4000
MDS_AGENT_OPENAI_REASONING_EFFORT=medium
MDS_AGENT_OPENAI_TEXT_VERBOSITY=low
MDS_AGENT_SEQUENCE_MAX_WAIT_SEC=300
MDS_AGENT_FINAL_STATE_MAX_RELATIVE_ALTITUDE_M=1.0
MDS_AGENT_FINAL_STATE_MAX_VERTICAL_SPEED_MPS=0.75
MDS_AGENT_RTL_MAX_HOME_DISTANCE_M=5.0
MDS_AGENT_WEB_SEARCH_ENABLED=false
MDS_AGENT_WEB_SEARCH_CONTEXT_SIZE=medium
MDS_AGENT_WEB_SEARCH_EXTERNAL_ACCESS=true
MDS_AGENT_WEB_SEARCH_ALLOWED_DOMAINS=
MDS_AGENT_WEB_SEARCH_BLOCKED_DOMAINS=
```

`MDS_MCP_ALLOWED_ORIGINS` is optional. Empty means browser-origin requests are
accepted only from localhost-style origins. For a deployed MCP browser client,
set a comma-separated exact Origin allowlist, for example:

```text
MDS_MCP_ALLOWED_ORIGINS=https://gcs.example.com,https://ops.example.com
```

Wildcard browser origins are intentionally not supported.

When MCP is enabled, `MDS_MCP_REQUIRE_AUTH=true` requires
`Authorization: Bearer` before the endpoint processes MCP requests. Keep this
true for production. Set it false only for isolated local development where the
endpoint is not reachable from other hosts.

When MDS auth is enabled, accepted bearer tokens must have an `agent` or `admin`
scope. `MDS_MCP_REQUIRED_SCOPES` can narrow the accepted set to those two scope
names, but weaker values such as `drone`, `operator`, or `viewer` are ignored
and cannot grant MCP access. The HTTP challenge advertises the least-privilege
`agent` scope by default. Dashboard cookie sessions are rejected for MCP even
when they include a valid CSRF token.

For deployments behind an OAuth gateway or authorization server, set:

```text
MDS_MCP_AUTHORIZATION_SERVERS=https://auth.example.com/issuer
MDS_MCP_RESOURCE_URL=https://gcs.example.com/api/v1/simurgh/mcp
```

`MDS_MCP_AUTHORIZATION_SERVERS` is advertised in the protected-resource
metadata. If it is empty while MCP auth is required, the resource server derives
the issuer from the canonical public origin. `MDS_MCP_RESOURCE_URL` pins the
canonical resource identifier and the `WWW-Authenticate resource_metadata`
origin when a reverse proxy would otherwise make the internal request URL
misleading.

Provider-specific credentials use server-side secret files only. The dashboard
can paste/update an OpenAI key, but the API never returns the raw key; it only
shows ready/fingerprint/updated status. To enable the text-only OpenAI adapter
manually, set:

```text
MDS_AGENT_PROVIDER=openai
MDS_AGENT_OPENAI_API_KEY_FILE=/etc/mds/secrets/openai_api_key
```

Do not put raw API keys in environment values, config files, docs, commits,
tests, Telegram reports, or shell history. The OpenAI adapter uses the Responses
API with `store=false`, no conversation state, no uploaded files, no
provider-native streaming, and no background jobs. `store=false` is a fixed
invariant in this slice, not an operator-configurable setting. The dashboard may
use the GCS-side assistant SSE endpoint for progress/delta UI, but that stream
does not expose model tools or change the provider request invariants.
`MDS_AGENT_OPENAI_BASE_URL` is pinned to `https://api.openai.com/v1`; custom
OpenAI-compatible gateways are rejected in this slice to prevent API key egress
to unreviewed destinations.

When `MDS_AGENT_WEB_SEARCH_ENABLED=true`, Simurgh may add the official OpenAI
Responses `web_search` tool only for public/general prompts such as current
weather, public geography lookup beyond the reviewed local registry, laws/rules,
or internet-style current facts. The request still uses `store=false`; it does
not include GCS tool results, fleet telemetry, private logs, credentials, or
raw operational evidence. Inline web citations returned by OpenAI are preserved
and rendered as clickable `Sources` links in the dashboard; the trace separates
web-search requested, web-search returned, and citation count so reviewers can
see when a provider response did not return source URLs. If public web search
runs but no citation URLs are returned, Simurgh adds a short source note instead
of inventing links or hiding the missing-source condition. Use
`MDS_AGENT_WEB_SEARCH_ALLOWED_DOMAINS` or `MDS_AGENT_WEB_SEARCH_BLOCKED_DOMAINS`
only with bare domains and only when an eval-backed deployment needs source
control. Do not set both lists at the same time.

Before a provider is called, Simurgh first routes common operator questions
through local read-only MDS/GCS tools. Fleet count, drone IP lookup, live
presence, swarm formation/cluster geometry, show upload/readiness, show
duration, Simurgh runtime posture, board/setup documentation links,
companion-computer bootstrap guidance, add-drone workflow guidance, SITL startup
guidance, backend warning/error summaries, action-capability explanations, and
capability-menu answers are produced locally and do not require OpenAI auth.
When an authenticated dashboard/operator session has the OpenAI provider
enabled, Simurgh may run the same read-only local tool first and then ask OpenAI
to compose the final wording from a bounded `session.read_only_mds_evidence`
context document. The tool evidence remains authoritative: exact counts, IPs,
routes, modes, coordinates, safety caveats, and no-action statements must be
preserved. If provider composition fails or the request is unauthenticated,
Simurgh falls back to the deterministic local answer rather than losing the
operator evidence.
Dashboard sessions keep only safe short-lived routing metadata such as
`last_domain=drone_show` or `last_domain=logs`; they do not store raw transcript
text. The local wrapper also infers a response mode, for example `status`,
`interpret`, `workflow`, `compare`, or `capability`, so follow-ups like `is
there any uploaded?` or `what does it mean?` can reuse the right evidence source
without repeating the previous template. Prompts outside those curated read-only
intents use the configured provider subject to the auth and safety gates above.

After a SITL lifecycle action, readiness follow-ups such as “is it alive?”, “do
we have telemetry?”, “ready to fly?”, or “preflight summary” must route to live
fleet heartbeat/telemetry evidence. They must not answer from command queues,
docs, or generic provider text unless live evidence is unavailable and the answer
explicitly says what evidence is missing.

General robotics/MDS-adjacent answers that should not be misrouted to live GCS
tools are curated in `config/agent_general_knowledge.yaml`. Keep that file small
and public-safe: it is for definitions such as drone/MAVLink and external-data
fallbacks such as weather when no live weather evidence source is connected. Do
not put private field facts, credentials, network maps, or operator transcripts
there. If a new general topic becomes review-critical, add it to that config, add an
eval/test, and keep the answer conversational while clearly separating general
knowledge from live vehicle or flight-readiness evidence.

Public geography/distance prompts use `config/agent_public_places.yaml` plus
deterministic geodesy math before falling back to the provider. This prevents a
general model from guessing coordinates or distances for reviewed demo/operator
places. Keep it limited to public, non-sensitive references; never add private
mission coordinates, customer sites, launch positions, or field logs. If a place
is missing and exact public data matters, enable the public web-search lane and
require citations instead of inventing a value.

## Query Planning And Retrieval Context

Simurgh does not rely on a naive "chunk, embed, return top-k" path for operator
chat. The current provider path uses a small deterministic query-planning layer
before any external model call:

- normalize common field typos without changing the operator's meaning;
- infer a domain such as `drone_show`, `fleet`, `swarm`, `logs`, `setup`,
  `runtime`, `mcp`, `ui`, or `general`;
- infer the answer mode, for example `status`, `interpret`, `workflow`,
  `compare`, `capability`, or `clarify`;
- prefer local read-only MDS tools for factual GCS state;
- retrieve bounded public documentation chunks only when no local evidence tool
  handled the prompt;
- keep only safe routing metadata such as `last_domain`, never raw transcript
  text, secrets, raw logs, or field evidence;
- add audit metadata for the inferred domain, response mode, uncertainty, and
  number of retrieved context chunks.

This keeps deterministic work deterministic while still letting the provider
answer unexpected, typo-heavy, or partially unclear prompts naturally. A nonsense
or very low-signal message should not be ignored; Simurgh should state the most
likely MDS interpretation, provide the nearest safe next step, and ask one short
clarifying question only when needed.

## Procedural Agent Loop Target

Simurgh should feel like a live expert because the runtime is procedural, not
because it exposes hidden chain-of-thought. Operator-visible progress is limited
to safe stage labels and evidence summaries. Raw model reasoning, private prompts,
credentials, full logs, and unbounded telemetry are never streamed to the UI or
MCP clients.

The target loop for each turn is:

1. understand the operator request, language, tone, domain, and risk class;
2. plan the smallest approved evidence/action path from the registry and policy;
3. call zero or more local read-only tools, public docs retrieval tools, public
   web/search tools, or trusted external MCP tools, each behind its own egress and
   approval policy;
4. adapt the plan from returned evidence, including additional read-only calls
   when the first evidence source is insufficient;
5. compose the answer from cited evidence, preserving exact MDS facts and safety
   caveats;
6. for supported guarded mutation/flight actions, produce an action proposal,
   require human confirmation when policy says so, then let the final executor
   enforce the circuit breaker and runtime mode before anything reaches GCS or a
   drone path;
7. monitor approved long-running work through explicit status tools and stream
   progress until completion, cancellation, or a bounded timeout.

Current production scope implements the procedural foundation for read-only
registry tools, selected guarded actions, bounded command/operation monitoring,
and the public/general OpenAI web-search lane. The SSE route emits safe
understand/policy/context events, plan events, per-tool running/complete/error
events, action/monitor progress, public-web/provider progress, answer deltas,
final, and done. Future deeper web research and external MCP connector lanes
must plug into the same event and policy model. They must not create a second
hardcoded chatbot path or bypass the registry/audit/circuit-breaker layers.

The retrieval artifact is
`docs/agent-context/generated/simurgh-docs-index.json`, generated from approved
public docs and context files. Provider retrieval and MCP docs tools share this
artifact through `gcs-server/agent_runtime/retrieval.py`, so dashboard chat,
external MCP clients, and future custom agents have the same documentation
surface. The production default is `LexicalDocsRetriever`: lexical/tag-filtered
search with bounded context budgets and multi-query fusion that favors the
operator's original wording over broader expansion queries. Future hybrid vector
search, reranking, GraphRAG-style entity/community retrieval, or agentic
multi-step retrieval must plug in behind the same `RetrievalQuery` / `RetrievalHit`
contract and be gated by retrieval evals before becoming production default.

Retrieval quality checks live in
`docs/agent-context/evals/simurgh-retrieval-quality.yaml` and
`tests/test_simurgh_retrieval_quality.py`. Keep review-critical prompts in that eval
set whenever a retrieval or query-planning change is made.

Design references for reviewers:

- OpenAI Responses/tool guidance: https://developers.openai.com/api/docs/guides/tools
- OpenAI MCP/connectors guidance: https://developers.openai.com/api/docs/guides/tools-connectors-mcp
- IBM RAG overview: https://www.ibm.com/think/topics/retrieval-augmented-generation
- IBM mtRAG benchmark: https://research.ibm.com/publications/mtrag-a-multi-turn-conversational-benchmark-for-evaluating-retrieval-augmented-generation-systems--1
- Microsoft GraphRAG query engine: https://microsoft.github.io/graphrag/query/overview/
- LangGraph agentic RAG tutorial: https://docs.langchain.com/oss/python/langgraph/agentic-rag
- MCP tools/resources/security guidance: https://modelcontextprotocol.io/specification/draft/server/tools

Reviewer smoke prompts to keep healthy:

- `How many drones do we have configured?`
- `What is the swarm formation planned now?`
- `What drone show is planned now and how long will it take?`
- `Is there a drone show uploaded and ready?`
- `Is there any uploaded?` after a drone-show turn
- `What is the scout drone IP?`
- `If I want to add a third drone now, what workflow must be done?`
- `Check latest backend logs and report anything worth mentioning for operation`
- `What does it mean?` after a logs turn
- `What runtime are we in, and how do I switch to SITL safely?`
- `Can you check backend log warnings?`
- `Give me links for setting up a new board, env, and keys.`
- `Give me links for creating a SITL demo.`
- `If I allowed it, what APIs would be needed for takeoff/hold/move/return?`

Doc-link prompts must never fall through to connectivity checks just because
they contain the word `link`; this is covered by
`tests/test_agent_assistant_runtime.py`.

Architecture note: MCP is the external interoperability surface for n8n, Claude
Desktop, VS Code, and other agent clients. The dashboard assistant should not
become a separate ungoverned tool stack; internal assistant adapters and the MCP
endpoint must converge on the same registry, policy engine, audit model, and
curated executors. New GCS APIs may be discovered from OpenAPI metadata, but
they must enter the registry as classified candidates and are not callable until
policy, schemas, safety notes, docs, and tests approve them. Public MDS docs are
available through the same MCP tool menu via `mds.docs.search` and
`mds.docs.chunk.read`; future vector or embedding retrieval should sit behind
that interface rather than bypassing the registry/policy boundary.

## Safety Boundary

All tool execution must pass through:

```text
model or MCP client
  -> Simurgh adapter
  -> tool registry
  -> policy engine
  -> approval broker when required
  -> curated GCS wrapper
  -> existing GCS API/service
  -> audit trail
```

The drone API is not exposed to MCP clients. Raw `POST /api/v1/commands` is not
exposed to models. The dashboard agent currently exposes a small set of guarded
GCS action wrappers through the local registry, policy, approval, circuit
breaker, and audit path. Exposing command-capable wrappers to external MCP
clients remains future work and requires a separate safety case, least-privilege
authorization, live readiness evidence, explicit approval, and dedicated tests.

## MCP Endpoint

The MCP endpoint is mounted at:

- `POST /api/v1/simurgh/mcp`
- `GET /.well-known/oauth-protected-resource`
- `GET /.well-known/oauth-protected-resource/api/v1/simurgh/mcp`

It is off by default and requires both:

```text
MDS_AGENT_ENABLED=true
MDS_MCP_ENABLED=true
```

The default is fail-closed because MCP is an external interoperability surface.
It is production-acceptable to enable MCP only when `MDS_MCP_REQUIRE_AUTH=true`,
dashboard cookie sessions are rejected, and issued bearer tokens have the least-privilege `agent` scope.

Protocol slice:

- Protocol version: `2025-11-25`
- Transport: Streamable HTTP request/response JSON only
- SSE/GET stream: not supported; `GET /api/v1/simurgh/mcp` returns `405`
- Capabilities: `prompts`, `resources`, and `tools`
- MCP tools: `tools/list` returns policy-allowed read-only tools from
  `config/agent_tools.yaml`; `tools/call` executes only read-only route tools
  and approved route-less advisory/docs tools that pass Simurgh policy for the
  `mcp` channel
- Auth challenge: `WWW-Authenticate: Bearer ... scope="agent"` when MDS auth is
  enabled and the request has no acceptable bearer token

Resources exposed:

- `mds://simurgh/status`
- `mds://simurgh/policy`
- `mds://simurgh/tool-registry`
- `mds://simurgh/context-index`
- `mds://simurgh/sessions`
- `mds://simurgh/audit`
- `mds://simurgh/context/{resource_id}` for public context resources

The tool registry remains the source of truth for the MCP menu. Excluded tools,
non-GCS tools, raw command routes, drone-local APIs, destructive routes, and
non-read-only routes are not callable. The route-less
`mds.operator.question.answer` tool is the shared natural-language advisory
wrapper for dashboard chat and external MCP clients; it answers with read-only
context and still blocks direct operational requests. The endpoint rejects
JSON-RPC batching, invalid origins, unsupported protocol headers, unknown tools,
denied tools, and unexpected tool arguments.

Raw ULog browser transfers remain excluded, including the metadata-only
`GET /api/logs/drone/{drone_id}/ulog/download-requests/{request_id}` recovery
route. That actor-bound route may return a signed content handle; it is not an
inventory/summary evidence tool and must not be promoted merely because it uses
GET or JSON. Raw create, content, staged-copy deletion and erase-all remain
outside model-driven tooling. Download uncertainty never authorizes create
replay.

### Production MCP Setup

Use this path for n8n, Claude Desktop/VS Code bridges, or any external agent
client that needs the Simurgh tool/resource menu:

1. Enable MCP in the runtime settings or `/etc/mds/gcs.env`:

   ```text
   MDS_AGENT_ENABLED=true
   MDS_MCP_ENABLED=true
   MDS_MCP_REQUIRE_AUTH=true
   MDS_MCP_REQUIRED_SCOPES=agent,admin
   ```

2. Issue a bearer token with `agent` scope from the MDS auth/token workflow.
   Store the token in the client secret store. Do not paste it into docs,
   Telegram, git, screenshots, or chat prompts.

3. Configure the client endpoint:

   ```text
   URL: http(s)://<gcs-host>/api/v1/simurgh/mcp
   Method: POST
   Headers:
     Authorization: Bearer <agent-token>
     Content-Type: application/json
     MCP-Protocol-Version: 2025-11-25
   ```

4. Initialize, then discover resources/tools:

   ```json
   {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","clientInfo":{"name":"mds-client","version":"1.0"},"capabilities":{}}}
   ```

   ```json
   {"jsonrpc":"2.0","id":2,"method":"resources/list","params":{}}
   ```

   ```json
   {"jsonrpc":"2.0","id":3,"method":"tools/list","params":{}}
   ```

5. Call read-only tools with `tools/call`. Most route-backed status tools do
   not accept arguments yet; the advisory wrapper accepts one required string,
   docs search accepts a bounded `query`, and `mds.logs.session.read` requires
   `session_id` plus a bounded `limit`:

   ```json
   {"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"mds.operator.question.answer","arguments":{"question":"What are the different Drone Show modes?"}}}
   ```

   Unexpected arguments are rejected.

n8n can use an HTTP Request node or MCP-capable node pointed at the endpoint
above. Claude Desktop and VS Code integrations vary by client version: if the
client supports remote Streamable HTTP MCP, configure the URL and bearer token;
if it only supports stdio MCP, place a reviewed local bridge/proxy in front of
this endpoint and keep the token in that bridge environment.

Typed public docs search example:

```json
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"mds.docs.search","arguments":{"query":"SkyBrush show upload","limit":3}}}
```

Bounded docs chunk read example using a chunk id returned by search:

```json
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"mds.docs.chunk.read","arguments":{"chunk_id":"mds.drone_show:001-01-drone-show-guide","max_chars":2000}}}
```

Typed read-only call example for a single GCS log session:

```json
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"mds.logs.session.read","arguments":{"session_id":"s_20260524_234257","level":"WARNING","limit":20}}}
```

Current MCP tool execution is intentionally limited to read-only route tools
and the read-only advisory wrapper. Mutation wrappers for runtime changes, SITL
lifecycle, mission planning, or real operations require a later slice with typed
input schemas, approval records, operator confirmation UI, audit evidence, and
explicit tests.

External client recipes for n8n, Claude, VS Code, and stdio bridge patterns live
in `docs/guides/simurgh-mcp-clients.md`. Keep that guide in sync whenever the MCP
endpoint, auth model, client support posture, or bridge tooling changes.

### Generated Docs Index

`tools/generate_simurgh_docs_index.py` reads `docs/agent-context/context-index.yaml`
and writes `docs/agent-context/generated/simurgh-docs-index.json`. Only public
resources explicitly marked `searchable: true` or `docs_search: include` are
indexed. Generated files also require both `docs_search: include` and
`generated_safe_for_search: true`; the environment registry is the current
approved generated-reference exception. The generator skips unapproved generated
artifacts, evals, `docs/plans/`, private resources, and raw secret-looking
content.

The runtime docs adapter loads this generated index through
`MDS_AGENT_DOCS_INDEX_FILE` and exposes it through reviewed MCP tools:

- `mds.docs.search`: lexical/tag/heading search over approved public chunks.
- `mds.docs.chunk.read`: bounded chunk retrieval by id.

Search results include canonical context URLs such as
`/api/v1/simurgh/context/mds.drone_show/markdown` and dashboard route hints where
available. The dashboard chat renderer turns those approved routes into links
that open in a new tab. Dashboard-local advisory answers and MCP docs tools use
the same generated docs index/service; the dashboard helper is not a separate
model-visible tool registry. Future vector retrieval can replace or augment the
indexer behind the same tool contract, but it must not ingest private field logs,
secrets, client-only notes, generated candidate artifacts, or unapproved docs.

### Generated OpenAPI Candidates

`tools/generate_simurgh_tool_candidates.py` reads the FastAPI OpenAPI schema and
writes `docs/agent-context/generated/simurgh-openapi-tool-candidates.yaml`.
This artifact is a reviewer menu only. It is not loaded by the runtime registry,
and every generated entry has `callable: false`.

Promotion path:

```text
OpenAPI route
  -> generated non-callable candidate
  -> human classification in config/agent_tools.yaml
  -> policy review in config/agent_policy.yaml
  -> typed input/output contract
  -> docs, tests, safety notes, reviewer approval
  -> MCP tools/list and tools/call exposure
```

This keeps MDS compatible with FastAPI-MCP, FastMCP, MCPify, or a future better
adapter without making any adapter the safety boundary. No FastAPI-MCP, FastMCP,
or MCPify runtime dependency is active in this slice, and no automatic
OpenAPI-to-MCP route exposure is enabled. Auto-discovery speeds up review; it
does not grant execution rights. Route-specific promotions such as the SkyBrush
metrics snapshot are registry entries over auto-discovered API routes, not
separate hardcoded chat branches. The dashboard assistant and external MCP
clients should converge on the same registry/policy/tool executor as capability
coverage grows.

The review endpoint also reports `summary.registry_coverage`. That section
compares generator-eligible read-only routes against `config/agent_tools.yaml`
and groups any still-unpromoted routes by API/dashboard area. Use it as the
slice-planning gate for read-only completion: a route may be visible in the
candidate menu, but it is not callable through MCP or Simurgh until it is
promoted with typed arguments, docs, tests, safety notes, and reviewer approval.

## GCS API Surface

The foundation API exposes metadata/session/audit/assistant routes, a
read-only MCP tool executor for policy-allowed GCS `GET` routes, and the
first-party guarded action-run path used by dashboard chat. External MCP
`tools/call` remains read-only in this beta; dashboard actions use separately
classified registry entries and still pass local policy, confirmation, circuit
breaker, typed route validation, monitoring, and audit. The dashboard assistant
can also explain the registry-backed capability menu in chat so operators
understand what MCP clients can discover when MCP is enabled. Route-backed tools
accept arguments only when their registry entry has an explicit `input_schema`;
otherwise unexpected arguments are rejected.

The dashboard assistant has a registry-domain bridge for capability questions.
When an operator asks what Simurgh can inspect, query, or expose for a domain
such as SITL, SAR/QuickScout, fleet sidecars, logs, PX4 params, Drone Show,
Swarm Trajectory, origin, or runtime, the answer is built from
`config/agent_tools.yaml` after policy filtering. This is not a separate
hardcoded chat menu and it does not call routes by itself; it lets dashboard
chat and external MCP clients describe the same approved read-only capability
surface while route-backed execution remains behind `tools/call`, typed
arguments, auth, and policy gates. Registry-domain menu answers stay local-only
even for authenticated OpenAI sessions so operator capability discovery remains
fast, deterministic, and identical to the MCP policy-filtered menu.

For concrete read-only state prompts, the dashboard assistant can execute an
approved subset of registry tools through the same internal adapter used by MCP
`tools/call`. The chat planner selects from policy-filtered registry entries
only; it does not scrape raw OpenAPI routes, invent arguments, or bypass
registry exposure. No-argument tools execute directly. Required-argument read
tools execute only when the operator supplied enough explicit, schema-valid
values in the prompt, such as `session_id`, `sidecar`, `hw_id`, `mission_id`,
`profile_id`, `chunk_id`, or `lat`/`lon`; missing IDs are not guessed.

Current coverage is intentionally bounded to safe status/catalog evidence such
as SITL state, SAR/QuickScout mission catalogs or explicit mission status, Fleet
Ops sidecar/network tables and specific nodes, Fleet Ops git-sync posture,
bounded log-session reads, runtime posture, environment registry state, PX4
parameter policy/profile summaries, JSON-only desired launch-position
coordinates, origin/deviation/elevation evidence, Swarm Trajectory
status/validation/leaders, SkyBrush validation/safety/metrics snapshots, fleet
candidates, and GCS health. Fleet software summaries show unknown counts when the GCS report is unavailable. A missing report-age policy leaves each observed aircraft visible with unknown sync status.

Read-only routes:

- `GET /api/v1/simurgh/status`
- `GET /api/v1/simurgh/policy`
- `GET /api/v1/simurgh/tools`
- `GET /api/v1/simurgh/tools/{tool_id}`
- `GET /api/v1/simurgh/context`
- `GET /api/v1/simurgh/context/{resource_id}`
- `GET /api/v1/simurgh/sessions`
- `GET /api/v1/simurgh/audit`
- `GET /api/v1/simurgh/assistant/turns`

Session routes:

- `POST /api/v1/simurgh/sessions`
- `DELETE /api/v1/simurgh/sessions/{session_id}`

Assistant scaffold route:

- `POST /api/v1/simurgh/assistant/turns`
- `POST /api/v1/simurgh/assistant/turns/stream`

The stream route returns `text/event-stream` and emits bounded events for the
dashboard chat UI:

- `progress`: short stage labels such as understanding, policy, context,
  planning, tool work, provider composition, and answer streaming. When a
  registry read executes, the stream emits a plan event, a running event for each
  selected tool, and a complete/error event for each selected tool. Tool-stage
  payloads include reviewed tool id(s), reviewed titles, and bounded status
  fields so the dashboard can show concrete steps such as `Checking Read fleet
  sidecar node` without exposing raw request text, hidden reasoning, secrets, or
  full evidence payloads.
- `delta`: text chunks for incremental rendering inside the assistant bubble
- `final`: the same sanitized assistant-turn payload returned by the normal
  `POST /api/v1/simurgh/assistant/turns` route
- `done`: final id/session marker
- `error`: sanitized status/detail when orchestration fails

The stream route is for first-party dashboard UX. It is generated as an
OpenAPI/MCP candidate but remains `callable: false`, `exclude`, and
review-only. External MCP clients should continue to use
`POST /api/v1/simurgh/mcp`; MCP itself still uses Streamable HTTP request/response
JSON in this slice, not SSE.

Session creation requires `MDS_AGENT_ENABLED=true`. If an installation disables
the agent runtime, operators and maintainers can still inspect policy, tool
metadata, and context resources.

Assistant turns also require `MDS_AGENT_ENABLED=true`. The default adapter is
deterministic `mock`. The optional `openai` adapter calls the OpenAI Responses
API for semantic interpretation or response composition after the same policy,
actor/session, message-size, metadata-size, and public-context checks pass. The
provider cannot approve, dispatch, or directly call MDS tools. Its structured
interpretation is grounded against the operator's source request, current
runtime identities, registry schemas, and local policy before any guarded draft
exists. Concrete MDS state questions may use local GCS evidence without a
provider call. Approved action drafts execute only through the local Simurgh
action-run path after human confirmation and final circuit-breaker evaluation.
If `MDS_AGENT_PROVIDER` is unsupported, the route returns a not-implemented
error.

`GET /api/v1/simurgh/status` reports `assistant_provider`,
`assistant_model`, and `assistant_external_provider` so dashboards and agent
clients can warn operators when text may leave the GCS for a configured model
provider. Operator UI must not describe the assistant as local-only unless the
reported provider is `mock`.

Provider instructions and input templates live in `config/agent_assistant.yaml`.
Changing those prompts should be done by editing the config artifact, then
updating tests and docs. The adapter must not embed mission policy, tool rules,
or prompt text in code.

Assistant turns are written to the JSONL file selected by `MDS_AGENT_ASSISTANT_HISTORY_FILE`. Fresh managed installations use `<MDS_GCS_RUNTIME_DIR>/simurgh/assistant_turns.jsonl`. Older stations with no binding continue using `runtime_data/simurgh/assistant_turns.jsonl`. [Moving an existing history](runtime-config-sources.md#quickscout-and-simurgh-history)

History records keep prompt hashes, response metadata, context
metadata, blocked-intent signals, and safety notes; raw operator prompts and
assistant response text are omitted from persisted history and from the history
API response. Records are retained by both age and count; set
`MDS_AGENT_ASSISTANT_HISTORY_MAX_AGE_DAYS=0` only if an installation needs to
disable age-based retention while keeping count-based bounding. The history
endpoint is filtered by actor and is not exposed as an MCP resource. Audit
events continue to store hashes rather than raw prompts.

## Dashboard

The dashboard route `/simurgh` displays runtime posture, policy locks,
registered tools, context resources, active or recorded sessions, audit records,
and the assistant history for the dashboard actor. The current Simurgh Operator
page is a minimal chat surface with compact runtime settings. New assistant
turns stream progress and answer chunks in the active message bubble, while the
final saved local history still stores only completed user/assistant messages.
Guarded action drafts show a human-readable plan with the raw typed payload
available behind a details toggle. After confirmation, the durable action card
streams ordered steps, waits, monitoring, retries, pause/cancel state, and final
verification. The page never exposes direct drone-local APIs or raw command
submission; all actions go through the governed GCS path.

The navigation label is **Simurgh Operator** under the System section.

## Beta Deployment And Rollback

Deploy Simurgh beta from an immutable official commit/tag in a clean deployment
checkout. Keep installation-specific configuration, credentials, and downstream
deployment metadata outside the public repository. Before restarting GCS:

1. record the release tag/commit and the deployment checkout's current commit;
2. back up `/etc/mds/gcs.env` and the server-side OpenAI key file metadata
   without copying the key into git or logs;
3. run generated-contract checks, backend tests, dashboard tests/build, and the
   PM SITL acceptance prompts on the deployment host;
4. remove test SITL instances before field/real-mode handoff.

Rollback by checking out the previously recorded immutable release tag in a
clean deployment checkout, restoring the prior environment backup if settings
changed, restarting GCS/dashboard through the documented service workflow, and
verifying runtime mode, circuit breaker, provider, fleet telemetry, and zero
unexpected SITL instances. Do not use an unscoped `git reset --hard HEAD~1` as
the release rollback procedure.

## Development Notes

Run focused validation after changing Simurgh artifacts:

```bash
pytest tests/test_agent_assistant_evals.py tests/test_agent_assistant_runtime.py tests/test_gcs_simurgh_assistant.py tests/test_gcs_simurgh_mcp.py tests/test_gcs_simurgh_routes.py tests/test_agent_runtime_foundation.py tests/test_api_route_inventory.py tests/test_env_registry.py
python3 tools/run_simurgh_dashboard_prompt_evals.py
python3 tools/generate_mds_env_reference.py --check
python3 tools/generate_simurgh_tool_candidates.py --check
pytest tests/test_simurgh_tool_candidate_generator.py
cd app/dashboard/drone-dashboard && npm test -- --runTestsByPath src/pages/SimurghOperatorPage.test.js src/services/gcsApiService.test.js src/config/routeDocs.test.js src/components/SidebarMenu.test.js src/App.test.js --watchAll=false
```

If docs and code disagree, treat the stale doc as a product bug. Fix the doc or
the code before exposing the context to a model or MCP client.

### Orchestration Trace And Language Profile

Assistant turn responses include a sanitized `trace` object for reviewer/test
review. It exposes provider/model, session topic, query domain/confidence,
selected local tool intent, retrieved-context count, safety posture, and a
language/tone profile. It never includes the raw operator message, secrets, or
returned provider content.

Language/script/tone metadata comes from
`gcs-server/agent_runtime/language.py`, but that metadata is not the
intelligence layer. Current behavior is:

- the configured semantic provider interprets typo-heavy, multilingual,
  mixed-tone, and multi-step requests into a typed intent/plan contract;
- local grounding preserves exact targets, numeric values, coordinate frames,
  sequence order, dependencies, and approval state, and rejects unsupported or
  contradictory provider output;
- deterministic routing remains a narrow fast path and fail-safe for concrete
  local status questions, explicit controls, and policy-sensitive boundaries;
- lexical normalization only case-folds and cleans Unicode/punctuation; it does
  not correct typos, translate language, or enumerate operator phrases;
- canonical MDS/PX4/MAVLink/SITL vocabulary may remain in deterministic
  fast paths, while new operator wording is covered by semantic evals rather
  than production typo aliases;
- provider composition may answer or transform verified evidence in the
  operator's language when the configured egress policy permits it; raw logs,
  secrets, and unapproved field artifacts remain local;
- genuine ambiguity produces one concise conversational clarification instead
  of a tool menu, implementation error, or guessed action.

This split keeps language and phrasing flexible while policy, target identity,
typed arguments, confirmation, circuit breaker enforcement, and execution
evidence remain locally authoritative and provider-independent.

### Answer Composer And Follow-Up Behavior

Simurgh local evidence answers use
`gcs-server/agent_runtime/answer_composer.py` for compact Markdown composition.
The composer is formatting-only: it cannot route prompts, retrieve docs, call
tools, bypass policy, or execute actions. High-risk answers should be
evidence-first, include only useful dashboard/doc routes, and state whether an
action occurred when that distinction matters.

Session metadata keeps a short safe topic memory (`last_domain`, `last_intent`,
`last_response_mode`). Follow-up prompts such as “what does it mean?”, “and the
selected drone?”, “what scripts should I use?”, or “can n8n use that same
menu?” use that topic plus durable action/run context to select the relevant
evidence or target instead of repeating a stale block or falling back to
generic provider text.

The session store also keeps a bounded private previous-answer context for referential follow-ups such as “say it in Persian” or “make that shorter”. This context is in-memory only: it is not exposed through session APIs, assistant history, audit payloads, or MCP resources. When the configured provider is available and the request passes provider-auth and safety gates, Simurgh can transform the previous answer without re-routing the prompt to an unrelated capability catalog or inventing new facts.

The beta deployment must run exactly one GCS application worker. Live fleet state and
short-lived Simurgh session context are process-local; multiple workers could split
an operator conversation from its pending action. Both supported production launchers
enforce one worker. `tools/run_gcs_dashboard_service.sh` fails fast if
`MDS_GCS_WORKERS` is not `1`, while `app/linux_dashboard_start.sh --prod` normalizes
`MDS_PROD_WSGI_WORKERS` to `1`. Horizontal GCS scaling requires a future distributed
authoritative state store rather than raising either worker count.

Follow-up routing covers drone-show, logs/ULogs, fleet, swarm, setup, runtime,
capabilities/MCP, SITL, pending drafts, and durable action runs. Conversation
context may resolve a referent only when it is uniquely grounded in current
runtime or durable evidence. It never authorizes an action, relaxes sensitive
input filters, changes provider-auth requirements, or bypasses confirmation,
policy, or the circuit breaker.

Concrete local status requests may use the shared deterministic query planner
as a bounded fast path. Broader phrasing, multilingual requests, typo-heavy
instructions, and multi-step actions use semantic interpretation and then local
typed validation. Polite phrasing such as “can you ...” must not imply a
capabilities/MCP question by itself; the capability catalog should appear only
for explicit capability, tool, API, or MCP-menu requests.

Backend log answers distinguish between status and interpretation. A first log check may show the latest warning/error table; a follow-up such as “does this mean something is wrong?” should return a direct operational verdict instead of repeating the same table. Without an explicit time window, “latest logs” means the current/newest GCS session so a stale error from an older service run does not look current after a restart. Requests with explicit windows such as “last 30 minutes” are filtered to that parsed window when timestamps are available and may include previous sessions inside that window. Text log lines with time-only prefixes such as `03:17:15.633`, JSONL `time`/`timestamp` aliases, and embedded clocks are displayed with the best available time rather than `time n/a`. The scanner prefers the newest session JSONL logs, ignores stale fallback text logs when fresh session logs exist, and suppresses routine unauthenticated dashboard polling noise from the operator warning summary while preserving real POST/non-routine auth failures and server errors.

### Composer Coverage Expansion

The reusable answer composer now covers the operator-visible local answer surfaces: fleet/IP summaries, connectivity, runtime posture, GCS/system health, environment registry summaries, Fleet Ops sidecar dashboards, PX4 parameter profile support, origin/launch-position status, command tracker summaries, MCP/capability catalog, mission-mode comparison, drone-show status/readiness, and backend log summaries. These answers still come from read-only GCS/MDS evidence and still flow through the same policy-gated advisory tool used by MCP. Authenticated OpenAI composition is a presentation layer over that evidence, not a separate source of truth and not a model tool-execution path.

Read-only routing for these surfaces must stay semantic rather than prompt-specific. For example, PX4/ArduPilot support questions must not be routed to PX4 parameter profile status unless the operator explicitly asks about parameters/profiles/snapshots/diffs. Board, drone, or companion setup questions must not be routed to the environment registry merely because they mention env keys; they should remain in setup/onboarding guidance and link to the environment page only where relevant.

Tables are intentional for compact operational comparison, but each answer must remain readable as plain Markdown for clients that do not render rich UI. New local tools should prefer `AnswerComposer` before adding custom string templates.
