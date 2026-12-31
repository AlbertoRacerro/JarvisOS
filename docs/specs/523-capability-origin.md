# 523 — Capability origin, single active dispatch, and tier-0 alternative check

Status: draft
Depends on: none
Per il maintainer: ogni capacita del sistema mostra nel registro gia esistente da dove viene davvero, la versione, la licenza, il livello effettivo corretto dal codice e l'unica implementazione attiva, mentre solo le capacita interne cercano alternative ogni settimana senza mai lasciare che un modello attivi uno strumento.

## Goal

Extend the existing `module.toml` + `scripts/gen_modules.py` + `docs/MODULES.md` capability map (no second register) so every capability — including external CLIs — records its real implementation, version, licence, declared and code-derived effective tier (`0` internal including local changes/forks, `1` established third party, `2` production grade), and single active implementation in actual dispatch. Deterministic repository checks run separately from host-local installed versions and mutable search outcomes. Only tier `0` triggers introduction and weekly free-model alternative searches (with negative findings recorded and a deduplicated queue), reusing an existing weekly hook rather than adding a parallel scheduler. Models never activate tools.

## Why

Without verified origin and dispatch facts inside the single capability map, internal workarounds, local forks, and mature external tools look identical and duplicate implementations drift silently. Keeping one active implementation per capability, separating deterministic checks from mutable host/search state, and focusing weekly alternative search only on tier `0` concentrates adoption effort where it pays off without blocking internal code or adding new scheduling infrastructure.

## Removes or replaces

No capability register is added or replaced; the existing `module.toml` manifests, `scripts/gen_modules.py`, generated `docs/MODULES.md` (`--json`), and Coding → Runtime `sviluppo` view are extended. `docs/strategy/RADAR.md` remains the manual monthly intake guide. No parallel scheduler, daemon, or second registry is introduced.

## What you will see

Apri Coding → Runtime → Sviluppo e vedi per ogni capacita l'origine reale, il livello effettivo corretto dal codice, la versione installata locale (separata dai controlli di repository), la licenza e l'unica implementazione attiva.
Per le sole capacita interne di livello zero vedi lo stato della ricerca settimanale di alternative, inclusi gli esiti negativi registrati e la coda deduplicata dei confronti sullo stesso compito.
Un secondo programma a riga di comando compare solo per un abbonamento ufficialmente non disponibile tramite il programma scelto, con documentazione del fornitore e una chiamata reale riuscita; nessun modello puo attivare uno strumento.

## Code facts checked at `3088895e8`

- `scripts/gen_modules.py::find_manifests` discovers every `module.toml` in the repository.
- `scripts/gen_modules.py::load_manifest` validates required fields, status, and `[audit]` on `backend/app/modules/*/module.toml`.
- `scripts/gen_modules.py::_dispatch_branches` inspects `backend/app/modules/agents/hermes/supervisor.py::dispatch_tool` to map AI capability IDs to reached implementation files.
- `scripts/gen_modules.py::build_map`, `scripts/gen_modules.py::_declaration_problems`, `scripts/gen_modules.py::render`, `scripts/gen_modules.py::map_json`, and `scripts/gen_modules.py::main` build, validate, and emit `docs/MODULES.md` and `--json`.
- `scripts/free_model_monitor.py::maybe_run_daily` (called by `scripts/relay_continuity_roadmap.py::command_serve`) runs a **daily (24 h)** free-model list and leaderboard-score monitor; it is **not** a weekly open-source capability alternative check.
- `scripts/relay_observe.py::commitments_digest_lines` runs a 7-day cadence solely for commitment-register staleness (`last_stale_digest_at`), not capability alternative search.
- `scripts/worker_routing.py::decide` and `scripts/worker_routing.py::launch_command` govern worker selection and CLI command construction.
- `backend/app/modules/coding/runtime_routes.py::control_room` serves `GET /api/coding/control-room`, and `backend/app/modules/coding/runtime_routes.py::coding_capability_provenance` serves `GET /api/coding/capability-provenance`.
- `frontend/src/pages/CodingWorkbench.tsx::runtimeView` and `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` render the five Runtime views (`adesso`, `quote`, `supervisore`, `modello`, `sviluppo`); `CapabilityProvenancePanel` is rendered under `sviluppo` only inside the collapsed-by-default Development pipeline panel.

Unresolved dependency (blocks moving to `ready`):
- No existing weekly open-source capability/alternative check exists in `scripts/` or `.github/workflows/` (`.github/workflows/ci.yml` and `.github/workflows/bluecad-real-tool-proof.yml` schedule CI and solver proofs only; `docs/strategy/RADAR.md` is a manual monthly review). Do **not** assume `scripts/free_model_monitor.py::maybe_run_daily` equals a weekly alternative check, and do **not** create a parallel scheduler. Before acceptance, the coordinator must designate which existing periodic owner/hook hosts the weekly tier-`0` search (or authorize adding a weekly branch to an existing non-consultant-owned owner).

## Capability map entries touched

- `scripts/gen_modules.py` and `docs/MODULES.md`: extend the generated capability map and `--json` payload with declared origin, code-derived effective tier, single active dispatch target, and references to separate local-version and search-outcome views.
- `GET /api/coding/control-room` (or a sibling read-only route on `backend/app/modules/coding/runtime_routes.py`): exposes the read-only origin projection in Coding → Runtime → Sviluppo (`ui`).

## Scope

In scope:

1. **Origin metadata inside existing `module.toml` (no second register):**
   - Record per capability (including external CLIs):
     - `implementation`: real target actually invoked (module path, library/package, or CLI binary — never a wrapper alias).
     - `version`: pinned/declared version or `"local"` for internal-only code.
     - `licence`: verified SPDX identifier or `"unverified"` until checked; never fabricated.
     - `tier`: declared tier (`0` internal or locally modified/forked external code, `1` established third party, `2` production grade).
     - `active_implementation`: single active implementation in actual dispatch.
     - `candidates`: competing options for the same capability slot with source, tier, version, and licence.
     - `outcome_evidence`: measured same-task comparison records or links (or `"pending"`).

2. **Three separated evidence planes:**
   - **Deterministic repository checks** (`scripts/gen_modules.py --check`, offline, CI-safe): schema validity, dispatch-path inspection, effective tier derivation from committed code, and single-active-implementation enforcement.
   - **Local installed versions** (host-local, offline read): detected binary/package versions and installed licence metadata; surfaced as host state and never allowed to fail deterministic CI when absent or differing across machines.
   - **Mutable search outcomes** (external, time-varying): timestamped free-model search results (positive **and** negative findings), deduplicated comparison queue, and reopen state; stored outside committed deterministic repo outputs so CI stays reproducible.

3. **Automatic effective-tier correction (never fail on downgrade):**
   - `scripts/gen_modules.py` computes the **effective tier** from actual code/repository state (for example, local changes, forks, or internal implementations lower a claimed tier `1`/`2` to effective tier `0`).
   - When the code yields a lower tier than declared, automatically report the corrected effective tier in `docs/MODULES.md` and `--json`. Do **not** fail `--check` on tier `0` or on a tier downgrade.
   - Fail `--check` only on invalid schema, missing required fields, or more than one active implementation in actual dispatch.

4. **One active implementation in actual dispatch, same-task comparison, and tool activation guard:**
   - Enforce **exactly one active implementation in actual dispatch** per capability slot (checked against real dispatch paths such as `backend/app/modules/agents/hermes/supervisor.py::dispatch_tool` and CLI/worker launch paths, not only manifest prose).
   - Compare incumbent and candidate on the **same task** (identical inputs and pass/outcome criterion).
   - Queue pending comparisons (deduplicated) rather than dropping them or blocking tier `0`.
   - Reopen a settled or negative comparison when either the active implementation or a candidate has a **version change** or an **outcome change**.
   - **Never let a model activate a tool.** Models may discover candidates or draft evaluations; switching the active implementation requires deterministic policy or explicit maintainer authorization.

5. **Tier-0-only alternative search (no parallel scheduler):**
   - Trigger free-model alternative search **only for effective tier `0` capabilities**:
     - on introduction (no recorded search yet), and
     - weekly thereafter via the existing periodic owner/hook resolved above (no parallel scheduler, no standalone daemon, no paid API calls).
   - **Record negative findings** (timestamp, capability, query/scope, reason no viable candidate was found or accepted) so completed searches are auditable and not churned.
   - **Deduplicate the evaluation queue** by capability slot, candidate identity, and version so repeated runs update or preserve the existing pending entry instead of appending duplicates.
   - Source errors record a retryable status without interrupting the supervisor loop.

6. **Second-CLI exception (no model-subscription binding rule):**
   - Use one chosen CLI by default.
   - A **second CLI** is permitted **only** to access a subscription that is **officially unavailable via the chosen CLI**, and **only** when both proofs are recorded:
     1. official provider documentation stating the subscription is unavailable via the chosen CLI, and
     2. a successful real call executed through the second CLI.
   - Missing either proof rejects the second-CLI exception.
   - Do **not** add a model-to-subscription binding rule.

7. **Read-only visibility in Coding → Runtime → Sviluppo:**
   - Show per-capability declared vs effective tier, real implementation, licence, single active dispatch target, local installed version plane, tier-`0` search status (including negative findings), deduplicated comparison queue, and second-CLI proof status without hiding behind the collapsed pipeline toggle.

Out of scope (binding non-goals):

- Editing consultant-owned scripts.
- Creating a second capability register, parallel scheduler, or standalone daemon.
- Adding a model-to-subscription binding rule.
- Automatic installation or model-triggered activation of any package or CLI.
- Including private accounts, project names, customer names, personal paths, or credentials in public files (`module.toml`, docs, tests, UI, or search queries).
- Blocking tier `0` capabilities or failing CI on tier downgrades.

## Files likely touched

Exact weekly-hook target remains pending the unresolved dependency above; consultant-owned scripts are excluded.

- `scripts/gen_modules.py`
- `backend/app/modules/*/module.toml` (and existing non-backend `module.toml` files declaring CLI/runtime capabilities)
- `docs/MODULES.md` (regenerated by `scripts/gen_modules.py`, never hand-edited)
- `backend/app/modules/coding/runtime_routes.py`
- `frontend/src/pages/CodingWorkbench.tsx` and a read-only origin panel component under `frontend/src/components/`
- `backend/tests/test_gen_modules.py` and `backend/tests/test_gen_modules_capability_map.py` (plus focused offline tests for queue dedupe, second-CLI exception, and Runtime projection)

## Design constraints

- **Risk: High (supervisor/egress).** Touches supervisor scheduling/hook boundaries, outbound free-model search egress, and CLI dispatch exceptions. Requires full diff review by a second qualified session plus real-environment proof for the second-CLI exception and weekly-hook execution (`AGENTS.md`, `docs/PROCESS.md`).
- **Single source of truth:** `module.toml` is the only authored manifest; `docs/MODULES.md` and `scripts/gen_modules.py --json` are generated outputs.
- **Evidence-plane isolation:** deterministic repo checks, local installed versions, and mutable search outcomes remain strictly separate.
- **No caps (`AGENTS.md`):** never truncate candidate lists, negative findings, queue items, or diagnostic output.
- **Never block tier `0` or tier downgrades:** effective tier is corrected automatically from code.
- **Zero private accounts in public files:** generic public metadata only; pass `scripts/check_ip_denylist.py`.
- **Safe defaults:** free models only for search (zero paid budget); models never activate tools.
- **No consultant-owned script edits.**

## Acceptance criteria

1. Existing `module.toml` manifests carry origin fields (`implementation`, `version`, `licence`, `tier`, `active_implementation`, `candidates`, `outcome_evidence`) with no second register file.
2. `scripts/gen_modules.py --check` stays strictly deterministic and offline, automatically derives and reports effective tier from code without failing on tier `0` or tier downgrades, and rejects schema errors or multiple active implementations in actual dispatch.
3. Local installed versions and mutable search outcomes are stored and surfaced separately from deterministic repository checks and never cause CI drift.
4. Only effective tier `0` capabilities trigger introduction and weekly free-model alternative searches through the resolved existing periodic hook (no parallel scheduler); negative findings are recorded and the comparison queue is deduplicated.
5. Comparisons pair incumbent and candidate on the same task, pending comparisons stay queued, version or outcome changes reopen settled/negative entries, and no code path allows a model to activate a tool.
6. A second CLI is accepted only when accessing a subscription officially unavailable via the chosen CLI, backed by both official provider documentation and a successful real call via the second CLI; no model-subscription binding rule is introduced.
7. No consultant-owned scripts are edited, and no private accounts, project names, personal paths, or credentials appear in any public file (`scripts/check_ip_denylist.py` passes).
8. Coding → Runtime → Sviluppo exposes all three evidence planes, active dispatch, negative findings, deduplicated queue, and second-CLI proof status read-only.

## Required tests

- `scripts/gen_modules.py` offline tests: valid/invalid origin schema; automatic effective-tier correction on local modification/fork (tier `1`/`2` → effective `0`) without failing `--check`; single active implementation check in actual dispatch (duplicate rejected); separation of local version probes and mutable search outcomes from `--check`.
- Tier-`0` alternative-search offline tests: tier `1`/`2` never trigger search; tier `0` triggers on introduction and after 7 days, skips inside cadence; negative findings persisted; queue deduplication by slot + candidate + version; reopen on version or outcome change; free-only sources; supervisor loop unaffected on error.
- Same-task comparison & tool-activation guard tests: model output cannot change `active_implementation`.
- Second-CLI exception tests: rejected without provider doc; rejected without successful real call; accepted only when both proofs exist for a subscription officially unavailable via the chosen CLI.
- Read-only Runtime endpoint test matching the separated three-plane projection; clean-profile `e2e/` browser walk over Coding → Runtime → Sviluppo when UI ships.

## Definition of done

Unresolved weekly-hook dependency settled before moving to `ready`; adversarial spec review answered (`docs/PROCESS.md` §3 rule 9); High-risk second-session full diff review and real-environment execution evidence recorded; test gate, `scripts/gen_modules.py --check`, and `scripts/check_ip_denylist.py` green; `docs/specs/STATUS.md` updated in the implementation PR.
