# 523 — Capability origin, single active owner, and weekly alternative check

Status: draft
Depends on: none
Per il maintainer: ogni capacita del sistema registra nel registro gia esistente da dove viene davvero, la versione, la licenza, il livello di maturita e l'unico proprietario attivo, senza mai bloccare il codice interno; la ricerca settimanale con modelli gratuiti propone alternative e separa i modelli dagli abbonamenti.

## Goal

Extend the existing `module.toml` + `scripts/gen_modules.py` + `docs/MODULES.md` capability map (with no second register) so every capability — including external CLIs — records its real implementation, version, licence, origin tier (`0` internal including local changes, `1` established third party, `2` production grade), single active owner, candidates, and outcome evidence. `scripts/gen_modules.py` verifies declarations against the code, flags mismatches for correction, and never blocks tier `0`. A weekly, free-model alternative search runs on capability introduction and weekly thereafter via the existing supervisor loop, queueing evaluations on findings and surfacing the origin state inside Coding → Runtime.

## Why

Without verified origin metadata inside the single capability map, internal workarounds, local forks, external CLIs, and mature third-party libraries look identical, and duplicate owners drift silently. Recording honest origin tiers, separating models from subscriptions, and running a cheap weekly alternative search ensures JarvisOS adopts higher-tier proven tools when evidence supports them while keeping internal code unblocked and avoiding a second registry.

## Removes or replaces

Nothing is removed or replaced, and no second capability register is created. This spec extends the existing `module.toml` schema, `scripts/gen_modules.py`, generated `docs/MODULES.md` (and `--json`), the existing supervisor periodic-check hook (`scripts/relay_continuity_roadmap.py`), and the existing Coding → Runtime surface (`frontend/src/pages/CodingWorkbench.tsx`). `docs/strategy/RADAR.md` remains the intake-card guide; findings feed the existing evaluation queue rather than creating a parallel registry.

## What you will see

Apri Coding → Runtime → Sviluppo e vedi per ogni capacita l'origine reale (interna, terza parte o grado di produzione), la versione, la licenza e l'unico proprietario attivo.
Vedi i candidati alternativi emersi dalla ricerca settimanale con modelli gratuiti, le prove di risultato e quali valutazioni sono in coda.
Le capacita interne (anche con modifiche locali) risultano sempre utilizzabili e mai bloccate; i modelli restano separati dagli abbonamenti salvo esclusiva documentata e verificata con una chiamata reale.

## Code facts checked at `3088895e8`

- `scripts/gen_modules.py::find_manifests` discovers every `module.toml` across the repository.
- `scripts/gen_modules.py::load_manifest` validates required fields, status, and the `[audit]` table on `backend/app/modules/*/module.toml`.
- `scripts/gen_modules.py::build_map` builds the `CapabilityMap` of routes, AI tools, module files, test files, and E2E walks.
- `scripts/gen_modules.py::_declaration_problems` enforces `[backend_only]` completeness and rejects stale declarations.
- `scripts/gen_modules.py::_compute_audit` computes per-module audit metrics and the four-bucket classification (`built_badly`, `built_but_not_wired`, `missing`, `fine`).
- `scripts/gen_modules.py::render` generates `docs/MODULES.md` and `scripts/gen_modules.py::map_json` emits the `--json` payload.
- `scripts/gen_modules.py::main` handles `--check` and `--json` for CI drift detection.
- `scripts/free_model_monitor.py::maybe_run_daily` and `scripts/free_model_monitor.py::check` implement the only existing scheduled discovery check in the repository (24-hour cadence for free model lists and leaderboard scores); there is no existing weekly open-source capability check.
- `scripts/relay_continuity_roadmap.py::free_model_monitor` calls `maybe_run_daily` inside the mission owner loop without interrupting execution on failure.
- `scripts/worker_routing.py::AGY_POOLS` maps subscription quota pools separately from individual model capabilities and efforts.
- `frontend/src/pages/CodingWorkbench.tsx::runtimeView` and `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` render the five Runtime views (`adesso`, `quote`, `supervisore`, `modello`, `sviluppo`), including `CapabilityProvenancePanel` under `sviluppo`.
- `backend/app/modules/coding/runtime_routes.py::coding_capability_provenance` and `backend/app/modules/coding/runtime_routes.py::control_room` serve read-only Coding → Runtime projections.

Note on existing checks found during inspection:
- No weekly open-source package/capability check exists yet in `scripts/` or `.github/workflows/`.
- Outside-technology intake in `docs/strategy/RADAR.md` is a manual monthly review (first working day of each month), not an automated check.
- `scripts/free_model_monitor.py` is the only automated periodic discovery monitor, running daily inside `scripts/relay_continuity_roadmap.py`.

## Capability map entries touched

- `scripts/gen_modules.py` and `docs/MODULES.md`: extends the existing generated capability map and `--json` output with origin, licence, tier, active owner, candidates, and outcome evidence.
- `GET /api/coding/control-room` (or a sibling read-only route on `backend/app/modules/coding/runtime_routes.py`): exposes the generated origin view to Coding → Runtime → Sviluppo (`ui`).

## Scope

In scope:

1. **Origin metadata inside existing `module.toml` (no second register):**
   - Extend each `module.toml` (starting with `backend/app/modules/*/module.toml` and covering external CLIs owned by those modules) with structured capability-origin entries recording:
     - `implementation`: the real implementation actually invoked (module path, library/package name, or CLI binary name — never a wrapper alias).
     - `version`: exact version (pinned/detected) or `"local"` for internal-only code; record local patch/fork provenance explicitly when upstream code is modified locally.
     - `licence`: verified licence identifier (e.g. SPDX string) or `"unverified"` until checked against source/metadata; never fabricated.
     - `tier`: integer origin tier:
       - `0`: internal implementation, including any local changes, patches, or forks of external code.
       - `1`: established third-party library or CLI tool.
       - `2`: production-grade external engine, library, or tool.
     - `active_owner`: single active owner for the capability slot (including CLIs).
     - `candidates`: list of competing implementations/tools for the same slot, each with origin/tier, version, licence, and source link/reference.
     - `outcome_evidence`: structured link/summary of measured evidence (tests, benchmarks, failure records) supporting the active owner or candidate comparison.
     - `last_alternative_check`: timestamp/status of the last free-model alternative search.
   - Keep `docs/MODULES.md` and `scripts/gen_modules.py --json` as the single generated view of this metadata. Do not introduce a separate `capabilities.toml`, `origin_register.json`, or parallel database table.

2. **Code verification and mismatch correction (never block tier 0):**
   - `scripts/gen_modules.py` checks declared origin metadata against what the repository and offline environment actually contain:
     - Verifies imports, local module references, and CLI invocations match the declared `implementation`.
     - Cross-checks installed package metadata (version, declared licence) when available offline without network calls.
     - Detects local changes/forks under a module that would reclassify a claimed tier `1`/`2` implementation as tier `0`.
     - Reports mismatches clearly and fails `--check` only on invalid schema, duplicate active owners, or factual mismatches against code/metadata — **never** because a capability is tier `0`.
   - Tier `0` capabilities (including local changes) remain runnable, mergeable, and unblocked in all checks.

3. **One active owner, selection rule, and reevaluation:**
   - Enforce **exactly one active owner per capability slot**, including external CLIs and tool wrappers.
   - When multiple candidates exist for a capability and comparative outcome evidence is pending or inconclusive, **choose the higher tier pending comparison**.
   - Trigger reevaluation when:
     - an active owner or candidate is updated (new version, upstream release, or local change), or
     - better outcome evidence is recorded for a candidate.

4. **Free-model alternative search on introduction and weekly:**
   - Run an alternative search using free models only (no paid API calls):
     - **On introduction:** whenever a capability entry is newly added or has no recorded alternative search.
     - **Weekly:** on a 7-day cadence hooked into the existing mission owner loop pattern in `scripts/relay_continuity_roadmap.py` alongside `scripts/free_model_monitor.py::maybe_run_daily`.
   - When the search identifies a credible alternative (higher tier, newer release, or candidate addressing a measured gap), enqueue an evaluation item in the existing queue (no new scheduler or standalone daemon).
   - Graceful degradation: offline or unavailable free-model sources record a retryable status and never interrupt the supervisor loop.

5. **Strict separation of models and subscriptions:**
   - Record **models** (model identifier, capabilities/effort, version, licence, tier) separately from **subscriptions** (provider account, billing pool, quota windows, access path — aligned with `scripts/worker_routing.py`).
   - Do not treat a subscription pool as a model or vice versa.
   - **Only exception:** a model may be marked bound/coupled to a specific subscription only when it is a **proven exclusive subscription**, supported by both:
     1. official documentation stating exclusivity, and
     2. an actual successful call demonstrating the model is served exclusively through that subscription.
   - Any claimed exclusivity missing either piece of evidence is rejected by validation and kept separated.

6. **Visibility in Coding → Runtime:**
   - Surface the generated origin summary (real implementation, version, licence, tier, active owner, candidates, outcome evidence, weekly search status, queued evaluations, and model/subscription separation status) in `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` under the `sviluppo` view (read-only, reusing the existing Runtime panel pattern).

Out of scope (binding non-goals):

- Creating a second capability register file or standalone database table.
- Implementing the feature code, running external network searches, or calling live local/remote models during spec drafting.
- Editing `docs/specs/STATUS.md` in this draft task.
- Automatically downloading, installing, or switching active third-party packages/CLIs without normal review and user authorization (`docs/strategy/RADAR.md`).
- Blocking tier `0` internal code or local modifications.
- Including private project, customer, or personal names/paths anywhere in manifests, generated output, or Runtime responses.

## Files likely touched

- `scripts/gen_modules.py`
- `backend/app/modules/*/module.toml` (and any non-backend `module.toml` declaring CLI/runtime capabilities)
- `docs/MODULES.md` (regenerated by `scripts/gen_modules.py`, never hand-edited)
- `scripts/free_model_monitor.py` or a sibling weekly alternative-search helper invoked by `scripts/relay_continuity_roadmap.py`
- `scripts/worker_routing.py` (only if reading/validating separated model vs subscription metadata)
- `backend/app/modules/coding/runtime_routes.py`
- `frontend/src/pages/CodingWorkbench.tsx` and a read-only origin panel component under `frontend/src/components/`
- `backend/tests/test_gen_modules.py` and `backend/tests/test_gen_modules_capability_map.py` (plus new focused offline tests for weekly search and Runtime projection)

## Design constraints

- **Single source of truth (no second register):** `module.toml` is the only authored manifest; `docs/MODULES.md` and `scripts/gen_modules.py --json` are generated outputs.
- **No caps (`AGENTS.md`):** do not truncate candidate lists, evidence entries, or mismatch reports.
- **Never block tier 0:** tier `0` (internal code, including local changes) is always a valid, non-blocking origin state.
- **Offline deterministic verification:** `scripts/gen_modules.py --check` and all tests run strictly offline without network calls, live data roots, or local models.
- **Free models only for alternative search:** respect safe defaults (no paid AI egress, zero budget).
- **Model vs subscription invariant:** coupling requires both official documentation link/excerpt and recorded actual-call proof.
- **Public repository hygiene:** generic public descriptions only; pass `scripts/check_ip_denylist.py`.
- **Risk: Medium** (tooling, manifests, generated docs, supervisor periodic hook, read-only Runtime UI; no runtime execution or migration risk unless persisted queue state changes).

## Acceptance criteria

1. Every capability (including external CLIs) declares `implementation`, `version`, `licence`, `tier` (`0` | `1` | `2`), single `active_owner`, `candidates`, and `outcome_evidence` inside its existing `module.toml`; no second register file is added.
2. `scripts/gen_modules.py` verifies declared origin entries against code and offline package/CLI metadata, reports mismatches, fails `--check` on invalid schema, duplicate active owners, or mismatches, and **never** fails or blocks solely because a capability is tier `0` (including local changes).
3. `docs/MODULES.md` and `scripts/gen_modules.py --json` expose the verified origin table and JSON fields, and `scripts/gen_modules.py --check` passes.
4. Exactly one active owner is enforced per capability slot (including CLIs); when comparison evidence is pending, the selection rule picks the higher tier; updates or better outcome evidence flag the capability for reevaluation.
5. Free-model alternative search triggers on capability introduction (missing check record) and on a 7-day cadence inside the existing `scripts/relay_continuity_roadmap.py` loop pattern; findings enqueue evaluation items without paid calls or blocking the supervisor loop.
6. Models and subscriptions are represented separately; validation rejects any model-to-subscription binding lacking both official exclusivity docs and actual-call proof.
7. Coding → Runtime → Sviluppo displays the read-only capability origin summary (implementation, version, licence, tier, active owner, candidates, evidence, weekly search/queue state).
8. No private project names, paths, or credentials appear in manifests, generated files, tests, or UI; `scripts/check_ip_denylist.py` passes.

## Required tests

- Offline unit tests in `backend/tests/test_gen_modules.py` / `backend/tests/test_gen_modules_capability_map.py`:
  - Valid/invalid origin schema (`implementation`, `version`, `licence`, `tier` enum `0`/`1`/`2`).
  - Tier `0` (including local changes) always passes `--check`.
  - Mismatch detection between declared implementation/version/licence/tier and synthetic repo fixture code/metadata.
  - Single active owner enforcement across modules and CLIs (duplicate active owner rejected).
  - Selection rule chooses higher tier when outcome evidence is pending; reevaluation triggered on version update or improved evidence.
  - Model vs subscription separation: unverified binding rejected; binding with both official docs and actual-call proof accepted.
- Offline unit tests for the weekly free-model alternative search:
  - Runs on introduction (no prior check) and after 7 days; skips within 7-day cadence.
  - Enqueues evaluation item on fake finding; fails open / retries on source error without crashing supervisor loop.
  - Never uses paid endpoints.
- Read-only Coding → Runtime endpoint test returning the origin projection and matching the generated schema.
- When UI is implemented: `e2e/` browser walk over Coding → Runtime → Sviluppo verifying the origin view from a clean profile.

## Definition of done

Test gate green (`AGENTS.md`), `scripts/gen_modules.py --check` and `scripts/check_ip_denylist.py` passing, all acceptance criteria met, adversarial spec review answered before moving to `ready` (`docs/PROCESS.md` §3 rule 9), spec status updated in `docs/specs/STATUS.md` in the implementation/acceptance PR, and summary written.
