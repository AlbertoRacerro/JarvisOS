# 523 — Capability origin, single active dispatch, and tier-0 alternative check

Status: draft
Depends on: none
Per il maintainer: ogni capacita del sistema mostra nel registro gia esistente da dove viene, le prove disponibili, il livello effettivo e l'unica implementazione selezionata al lancio; si sceglie la migliore dimostrata oppure il livello piu alto quando mancano prove, le sole capacita interne cercano alternative ogni settimana tramite il ciclo gia esistente e nessun modello puo cambiare o installare l'implementazione attiva.

## Goal

Extend the existing `module.toml` + `scripts/gen_modules.py` + `docs/MODULES.md` capability map (no second register) so every capability — including external CLIs — records its real implementation, version, licence, declared and evidence-backed effective tier (`0` internal or locally modified/forked, `1` established third party, `2` production grade with cited qualification evidence), and active target. Deterministic repo checks (including generated-file drift checks) stay separate from host-local versions and mutable search outcomes. Selection picks the best proven implementation on a `docs/strategy/RADAR.md` same-task battery or prefers the higher effective tier when evidence is absent while queueing a comparison. Actual selection and launch boundaries enforce exactly one target per slot (rejecting zero or multiple). Only effective tier `0` runs introduction and weekly free-model searches with public-safe query inputs via a weekly branch in `scripts/relay_continuity_roadmap.py::command_serve` once ownership is released. Model output cannot switch or install active implementations; governed Hermes tool calls stay intact.

## Why

Without verified origin, explicit missing-evidence flags, and boundary-enforced single dispatch, internal workarounds, local forks, and qualified third-party tools drift silently. Reusing `module.toml`, `docs/MODULES.md`, `docs/strategy/RADAR.md`, and the existing mission-owner loop keeps adoption effort focused on tier `0` with zero parallel registries or schedulers.

## Removes or replaces

Nothing is removed or replaced. Existing `module.toml` manifests, `scripts/gen_modules.py`, generated `docs/MODULES.md` (`--json`), `docs/strategy/RADAR.md`, and Coding → Runtime → Sviluppo are extended. No second register, parallel scheduler, or standalone daemon is introduced.

## What you will see

Apri Coding → Runtime → Sviluppo e vedi per ogni capacita l'origine reale, il livello effettivo con le prove mancanti segnalate esplicitamente, la versione installata locale separata dai controlli di repository e l'unica implementazione selezionata.
Per le sole capacita di livello zero vedi lo stato della ricerca settimanale di alternative, inclusi gli esiti negativi registrati e la coda deduplicata dei confronti sullo stesso compito.
Un secondo programma a riga di comando compare solo per un abbonamento inaccessibile tramite tutti i programmi gia supportati, con documentazione ufficiale e chiamata reale riuscita; i normali strumenti del broker restano invariati mentre nessun modello puo cambiare l'implementazione attiva.

## Code facts checked at `991b1439d`

- `scripts/gen_modules.py::find_manifests`, `scripts/gen_modules.py::load_manifest`, `scripts/gen_modules.py::build_map`, `scripts/gen_modules.py::_declaration_problems`, `scripts/gen_modules.py::render`, `scripts/gen_modules.py::map_json`, and `scripts/gen_modules.py::main` discover `module.toml` files, validate manifests, check `docs/MODULES.md` drift (`--check`), and emit `--json`.
- `scripts/gen_modules.py::ImportGraph` and `scripts/gen_modules.py::_dispatch_branches` inspect AST imports and `dispatch_tool` branches; `scripts/gen_modules.py::render` states that importing a file counts even when the imported function is never called (discovery, not execution proof).
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._handle_tool` receives model tool frames and calls `backend/app/modules/agents/hermes/supervisor.py::dispatch_tool` (gated by `live_grants`) using `backend/app/modules/agents/hermes/supervisor.py::_TOOL_CAPABILITIES`.
- `scripts/worker_routing.py::bare_command` supports six CLI kinds (`codex`, `claude`, `copilot`, `opencode`, `local`, `agy`); `scripts/worker_routing.py::decide`, `scripts/worker_routing.py::launch_command`, and `scripts/worker_routing.py::admitted_worker_command` govern worker selection, launch, and admission.
- `scripts/relay_continuity_roadmap.py::command_serve` is the mission-owner loop and already invokes `scripts/free_model_monitor.py::maybe_run_daily` inside a non-fatal `try/except`; `maybe_run_daily` is a 24 h free-model list monitor, not a capability alternative search.
- `scripts/relay_observe.py::commitments_digest_lines` runs a 7-day cadence only for commitment-register staleness (`last_stale_digest_at`).
- `docs/strategy/RADAR.md::Intake` defines slots, decision batteries, measured gap vs three-run noise, and `TRIAL` / `BORROW` / `WATCH` / `DROP` outcomes.
- `backend/app/modules/coding/runtime_routes.py::control_room` serves `GET /api/coding/control-room`, and `backend/app/modules/coding/runtime_routes.py::coding_capability_provenance` serves `GET /api/coding/capability-provenance`.
- `frontend/src/pages/CodingWorkbench.tsx::runtimeView` and `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` render the five Runtime views; `frontend/src/components/CapabilityProvenancePanel.tsx::CapabilityProvenanceView` is mounted only when `showPipeline` is toggled open under `sviluppo`.
- `scripts/check_ip_denylist.py::main` checks public-repository content against private/IP leaks.

## Capability map entries touched

- `scripts/gen_modules.py` and `docs/MODULES.md`: extend generated output and `--json` with origin fields, evidence-backed effective tier, explicit unknown-evidence flags, and static discovery links (retaining `--check` drift enforcement).
- `GET /api/coding/control-room` (or a sibling read-only route on `backend/app/modules/coding/runtime_routes.py`): read-only three-plane origin projection for Coding → Runtime → Sviluppo (`ui`).

## Review disposition

1. **P1 — Selection rule missing:** accepted. Selection rule (best proven implementation, else higher effective tier and queued comparison) is now an acceptance criterion reusing `docs/strategy/RADAR.md` slots, batteries, and measured gap.
2. **P1 — Second-CLI exception condition too weak:** accepted. Requires provider documentation that **no existing supported program** (`codex`, `claude`, `copilot`, `opencode`, `local`, `agy`) can access the subscription plus a successful real call via the proposed CLI; explicitly governs the coding-worker CLI slot (`Coordinator/workers`).
3. **P1 — Static import map cannot prove dispatch:** accepted. `scripts/gen_modules.py` import analysis is discovery-only; single-target enforcement moves to the actual selection and launch boundary and rejects **both zero and multiple** selected targets.
4. **P1 — "Models never activate tools" conflicts with Hermes broker:** accepted. Narrowed to: model output cannot **switch, install, or change the active implementation**; governed Hermes tool calls (`HermesSupervisor._handle_tool` → `dispatch_tool`) are preserved.
5. **P2 — Effective tier overclaimed as code-derived:** accepted. Static inspection derives only internal vs external origin and detected vendored/local modifications; tier `2` requires cited qualification evidence, and missing/unknown evidence is reported explicitly without failing `--check` or blocking tier `0`.
6. **Periodic owner located:** accepted. Weekly tier-`0` search is assigned to a weekly branch in `scripts/relay_continuity_roadmap.py::command_serve` (separate from 24 h `free_model_monitor.maybe_run_daily`), gated on ownership release of that script. Unresolved-owner blocker removed.

## Scope

In scope:

1. **Origin metadata in existing `module.toml` (no second register):**
   - Fields per capability (including external CLIs): `implementation` (real invoked module, package, or binary — not a wrapper alias), `version` (pinned/declared or `"local"`), `licence` (SPDX ID or `"unverified"`), `tier` (`0` internal or locally modified/forked, `1` established third party, `2` production grade), `active_implementation` (single target ID), `candidates` (competing options with source, tier, version, licence), `qualification_evidence` (cited reference for tier `2`, or `"missing"`/`"unknown"`), and `outcome_evidence` (same-task comparison records/links or `"pending"`).

2. **Three separated evidence planes & drift checks:**
   - **Deterministic repo plane** (`scripts/gen_modules.py --check`, offline, CI-safe): validates manifest schema, required fields, generated `docs/MODULES.md` drift (and generated-file drift checks across `frontend/src/api/generated`), effective-tier calculation from committed evidence, and active-slot declaration validity.
   - **Host-local installed plane** (offline read): detected installed binary/package versions and licences; never fails deterministic CI when absent or differing across hosts.
   - **Mutable search plane** (external, time-varying): timestamped free-model search outcomes (positive and negative), deduplicated comparison queue, and reopen state; stored outside committed deterministic repo outputs.

3. **Evidence-backed effective tier (explicit unknowns, never fail on downgrade):**
   - From committed repository evidence, derive only what is provable: internal vs external origin (in-repo path vs declared external package/CLI) and detected vendored/local modifications (when patch markers, local overrides, or committed source diffs are present). Do **not** claim import reachability proves maturity or detects every fork.
   - Effective tier rules: tier `2` requires cited `qualification_evidence`; tier `1` requires declared and checked external provenance with no detected local modifications; otherwise effective tier drops to `0`. Missing/unverifiable maturity, fork, or licence facts are emitted explicitly as `"unknown"` / `"missing"`.
   - Downgrades and tier `0` never fail `--check` and never block execution.

4. **Selection rule, boundary-enforced single target, and dispatch authority:**
   - **Selection rule:** choose the best proven implementation for the capability slot (winning on a `docs/strategy/RADAR.md` identical-task decision battery beyond three-run noise). When evidence is absent, prefer the higher effective tier and enqueue a deduplicated same-task comparison (reusing `RADAR.md` slot, battery, measured gap, and `TRIAL` / `BORROW` / `WATCH` / `DROP` outcomes). Reopen settled or negative comparisons when either the active implementation or a candidate changes version or outcome.
   - **Single target at the actual selection/launch boundary:** reuse `scripts/gen_modules.py` (`ImportGraph`, `_dispatch_branches`) for discovery only. Enforce **exactly one** selected target per capability slot at runtime selection/launch boundaries (`dispatch_tool` for tool-call slots; `decide` / `launch_command` / `admitted_worker_command` for coding-worker slots). Reject **zero** selected targets and **multiple** selected targets with a deterministic error.
   - **No model authority over dispatch:** model output cannot switch, install, or mutate `active_implementation`, worker-slot selection, or installed packages/CLIs; deterministic policy or explicit maintainer authorization owns that mutation. Governed tool calls (`HermesSupervisor._handle_tool` → `dispatch_tool`, gated by `live_grants`) remain preserved.

5. **Tier-0-only weekly search in existing mission owner (public-safe queries):**
   - Host a weekly branch inside `scripts/relay_continuity_roadmap.py::command_serve` (non-fatal `try/except`, persisted state/retry backoff alongside the existing loop pattern) — **implemented only once ownership of that script is released**. Do not fold into `scripts/free_model_monitor.py::maybe_run_daily` (24 h model-list check) and do not add a parallel scheduler or daemon.
   - Trigger **only** for effective tier `0` capabilities: on introduction (no recorded search yet) and weekly (7-day cadence) thereafter; skip inside cadence; record retryable error status without interrupting the owner loop.
   - Record negative findings (timestamp, slot, sanitized query/scope, reason) and deduplicate the comparison queue by `(capability_slot, candidate_id, version)`.
   - **Public-safe query inputs:** build outbound queries solely from allowlisted public metadata (slot name, generic capability purpose, licence/runtime constraints). Reject private accounts, project/customer names, personal paths, credentials, and raw repo/user text before egress; pass `scripts/check_ip_denylist.py`. Free-model sources only (zero paid budget).

6. **Second-CLI exception (coding-worker CLI slot):**
   - Applies specifically to the `Coordinator/workers` CLI execution slot launched via `scripts/worker_routing.py::bare_command` and `scripts/worker_routing.py::launch_command` (existing supported kinds: `codex`, `claude`, `copilot`, `opencode`, `local`, `agy`).
   - Permit a second CLI **only** when **both** proofs are recorded: (1) official provider documentation establishing that **no existing supported program** can access the subscription, and (2) a successful real call executed through the proposed second CLI. Missing either proof rejects the exception. No model-to-subscription binding rule.

7. **Read-only visibility in Coding → Runtime → Sviluppo:**
   - Render all three evidence planes, declared vs effective tier plus explicit unknown-evidence flags, selection-boundary target status, tier-`0` search state (including negative findings), deduplicated queue, and second-CLI proof status directly under `sviluppo` (not hidden behind `showPipeline` or collapsed `<details>`).

Out of scope (binding non-goals):

- Editing `scripts/relay_continuity_roadmap.py` (or any consultant-owned script) before ownership is released.
- Second capability register, parallel scheduler, or standalone daemon.
- Hand-editing generated files (`docs/MODULES.md`, `frontend/src/api/generated`).
- Model-to-subscription binding rules or automatic installation/switching of packages or CLIs.
- Private accounts, project/customer names, personal paths, or credentials in manifests, docs, UI, tests, or outbound search queries.
- Blocking tier `0` capabilities or failing CI on tier downgrades or missing host-local installs.

## Files likely touched

- `scripts/gen_modules.py`
- `backend/app/modules/*/module.toml` (and non-backend `module.toml` files declaring CLI/runtime capabilities)
- `docs/MODULES.md` (regenerated by `scripts/gen_modules.py`, never hand-edited)
- `scripts/worker_routing.py` (single-target boundary rejection + second-CLI proof gate)
- `backend/app/modules/agents/hermes/supervisor.py` (single-target boundary check at `dispatch_tool`; no change to governed tool calling)
- `scripts/relay_continuity_roadmap.py` (**only after ownership release** — weekly tier-`0` branch in `command_serve`)
- `backend/app/modules/coding/runtime_routes.py`
- `frontend/src/pages/CodingWorkbench.tsx` and read-only origin panel component under `frontend/src/components/`
- `backend/tests/test_gen_modules.py`, `backend/tests/test_gen_modules_capability_map.py`, and focused offline tests for selection/boundary/query-safety/second-CLI contracts

## Design constraints

- **Risk: High (supervisor/egress/dispatch).** Requires second-session full diff review and real-environment proof for the second-CLI call and weekly owner-loop branch (`AGENTS.md`, `docs/PROCESS.md`).
- **Single source of truth:** `module.toml` is the only authored manifest; `docs/MODULES.md` and `frontend/src/api/generated` drift checks stay enforced.
- **No caps (`AGENTS.md`):** never truncate candidate lists, negative findings, queue items, or diagnostic output.
- **Safe defaults:** free-only search, zero paid budget, public-safe query allowlist, no model authority to switch/install implementations.
- **Ownership gate:** weekly branch in `scripts/relay_continuity_roadmap.py::command_serve` waits for ownership release.

## Acceptance criteria

1. Existing `module.toml` files carry the origin fields with no second register; `scripts/gen_modules.py --check` stays offline/deterministic, enforces `docs/MODULES.md` drift (and generated-file drift checks remain active), reports explicit unknown/missing evidence, lowers unsupported tier claims to effective tier `0` (tier `2` requires cited `qualification_evidence`), and never fails on tier `0` or downgrades.
2. Local installed versions and mutable search outcomes live and surface separately from deterministic repo checks and never cause CI drift.
3. Selection chooses the best proven implementation on a `docs/strategy/RADAR.md` same-task battery beyond three-run noise; when evidence is absent, it prefers the higher effective tier and enqueues a deduplicated comparison without blocking tier `0`. Settled/negative entries reopen on version or outcome change.
4. `scripts/gen_modules.py` import analysis is used for discovery only. Actual selection and launch boundaries (`dispatch_tool`; `decide` / `launch_command` / `admitted_worker_command`) enforce exactly one selected target per capability slot and reject both **zero** and **multiple** selected targets.
5. No model output can switch, install, or mutate `active_implementation` or dispatch target selection; governed Hermes tool calls (`HermesSupervisor._handle_tool` → `dispatch_tool`, gated by `live_grants`) continue to work unchanged.
6. Only effective tier `0` capabilities trigger introduction and weekly free-model searches via a weekly branch in `scripts/relay_continuity_roadmap.py::command_serve` (gated on ownership release), recording negative findings, deduplicating the queue by `(capability_slot, candidate_id, version)`, and building outbound queries strictly from public-safe allowlisted inputs (`scripts/check_ip_denylist.py` passes).
7. A second CLI for the coding-worker slot (`Coordinator/workers`) is accepted only with official provider docs proving no existing supported program (`codex`, `claude`, `copilot`, `opencode`, `local`, `agy`) can access the subscription **and** a successful real call via the proposed second CLI; no model-to-subscription binding rule exists.
8. Coding → Runtime → Sviluppo displays all three evidence planes, unknown-evidence flags, selection-boundary status, negative findings, deduplicated queue, and second-CLI proof status read-only without being hidden behind `showPipeline` or collapsed `<details>`.

## Required tests

- `scripts/gen_modules.py` offline tests: origin schema validation; `docs/MODULES.md` drift failure retained; effective tier downgraded without failing `--check` when `qualification_evidence` is missing or local modifications are detected; explicit `"unknown"`/`"missing"` flags emitted; host-local versions and mutable search state excluded from `--check`.
- Selection & boundary tests: best-proven wins on same-task battery; absent evidence prefers higher effective tier and queues comparison; reopen on version/outcome change; boundary rejects **zero** selected targets and **multiple** selected targets and accepts exactly one; import-only edges are not treated as execution proof.
- Authority & broker tests: model output cannot mutate `active_implementation` or worker-slot selection; governed `HermesSupervisor._handle_tool` → `dispatch_tool` calls with valid `live_grants` still succeed.
- Weekly search & query-safety tests: tier `1`/`2` never trigger search; tier `0` runs on introduction and after 7 days, skips inside cadence; negative findings persisted; queue deduplicated by `(capability_slot, candidate_id, version)`; retryable failure leaves `command_serve` running; outbound query builder rejects private/project/path/credential inputs; free-only sources; `scripts/check_ip_denylist.py` passes.
- Second-CLI tests: rejected without provider docs establishing inaccessibility across all supported programs; rejected without successful real call; accepted only when both proofs exist for the `Coordinator/workers` slot; no model-subscription binding rule.
- Runtime API test matching the separated three-plane read-only projection; clean-profile `e2e/` browser walk over Coding → Runtime → Sviluppo when UI ships.

## Definition of done

Ownership release obtained before editing `scripts/relay_continuity_roadmap.py`; review findings above verified resolved before moving to `ready`; High-risk second-session diff review and real-environment proof recorded for second-CLI and weekly owner-loop execution; test gate, `scripts/gen_modules.py --check`, generated-file drift checks, and `scripts/check_ip_denylist.py` green; `docs/specs/STATUS.md` updated in the implementation PR.
