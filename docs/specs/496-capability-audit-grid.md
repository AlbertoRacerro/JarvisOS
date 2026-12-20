# 496 — Capability audit grid (`CAPABILITY-AUDIT-GRID-1`)

Status: ready
Depends on: none
Per il maintainer: estende la mappa delle capacità con test, uso end-to-end, validazione pubblica e stato alpha, e produce le quattro liste di audit.

## Goal

After this slice, `scripts/gen_modules.py` extends the generated capability map (`docs/MODULES.md` and `--json`) with three audit columns — **tested**, **used in an end-to-end flow**, and **meets the alpha target** — alongside the existing **wired / backend-only / orphan** counts and **validated on public case** status, and runs a complete audit across every backend module and declared alpha gap. The generated `docs/MODULES.md` and `--json` output report four explicit lists (**built badly**, **built but not wired**, **missing**, and **fine**) so coordinators and the maintainer can see at a glance what is solid, what needs wiring or repair, and what is still missing for the alpha.

## Why

Directive `L20261220140818-0d59` item 3 schedules the capability audit grid right after the in-flight PRs (alongside step 2 of `L20261220080156-42df`). Today `docs/MODULES.md` (Spec 480) proves wiring (`ui`, AI tools, `wired / backend-only / orphan`), but does not show whether a module is covered by offline tests, exercised by an `e2e/` browser walk, validated on a published case, or actually meets the alpha target. Adding deterministic test and E2E detection plus manifest-checked public-case and alpha-target declarations turns `gen_modules.py --check` into a living audit gate and produces the four-bucket audit report once now over the whole product.

## Removes or replaces

Extends `scripts/gen_modules.py`, every backend `backend/app/modules/*/module.toml`, and generated `docs/MODULES.md`, and adds `docs/alpha_capability_gaps.toml` for missing alpha capabilities that do not yet have a backend module. Nothing existing is deleted; Spec 480's wiring rules (`[backend_only]` completeness and drift checks) remain intact.

## Code facts checked at `25b21cf0`

- `scripts/gen_modules.py::find_manifests` and `scripts/gen_modules.py::load_manifest` discover and validate every `module.toml` across the repository.
- `scripts/gen_modules.py::scan_path_literals` scans `frontend/src`, `e2e`, and `scripts` for backend route path literals and resolves exported path helpers.
- `scripts/gen_modules.py::ImportGraph` builds the AST import graph over `backend/app` and exposes `ImportGraph.edges` and `ImportGraph.edges_of`.
- `scripts/gen_modules.py::build_map` computes `CapabilityMap` (`routes`, `ai_tools`, `files`, `ai_branches`) classifying routes (`ui`, `ui-probable`, `backend-only (...)`, `none`) and module files (`wired`, `backend-only`, `orphan`).
- `scripts/gen_modules.py::_declaration_problems` enforces that every non-wired route or file in a backend module is declared in `[backend_only]` with a non-empty reason and rejects stale declarations.
- `scripts/gen_modules.py::render`, `scripts/gen_modules.py::map_json`, and `scripts/gen_modules.py::main` generate `docs/MODULES.md`, emit `--json`, and enforce `--check` in CI.

## Capability map entries touched

- `none`: this slice extends the capability-map generator (`scripts/gen_modules.py`), manifest metadata (`backend/app/modules/*/module.toml`), and generated `docs/MODULES.md` without adding or changing any FastAPI route, AI tool, or runtime backend module file.

## Scope

In scope:
1. **Deterministic `tested` and `e2e` detection (`scripts/gen_modules.py`):**
   - **Tested**: scan `backend/tests/**/*.py` via AST imports (and string references to `app.modules.<name>` or route prefixes) to count direct test files covering each backend module (`backend/app/modules/<name>`). A module is `yes (N)` when `N >= 1` test files reference it, or `no (0)` otherwise.
   - **End-to-end flow (`e2e`)**: reuse `scan_path_literals` over `e2e/` (`*.mjs`) matched against the module's routes (plus direct module/route-prefix hits in `e2e/`) to count `e2e/*.mjs` browser walks exercising each backend module. A module is `yes (N)` when `N >= 1` walks hit it, or `no (0)` otherwise.
2. **Manifest-checked `public_case` and `alpha_target` declarations (`backend/app/modules/*/module.toml` and `scripts/gen_modules.py`):**
   - Require every backend module manifest under `backend/app/modules/*/module.toml` to declare an `[audit]` table validated by `load_manifest` and `gen_modules.py --check`:
     - `public_case`: one of `"validated"`, `"partial"`, `"unvalidated"`, `"n/a"` (non-physics/infrastructure modules use `"n/a"`; physics/solver/engineering modules state their real status honestly).
     - `alpha_target`: one of `"meets"`, `"partial"`, `"built_badly"`, `"missing"`, `"n/a"`.
     - `note`: concise non-empty string required whenever `public_case` is `"partial"` or `"unvalidated"`, or `alpha_target` is not `"meets"` / `"n/a"` (citing concrete evidence, caveats, or gaps — e.g. Spec 491 Nu=0.47x Whitaker caveat, `flowsheet` to be rethought, `local_ai_eval` old generation).
   - Add `docs/alpha_capability_gaps.toml` listing generic missing alpha capabilities (each with `id`, `area`, `summary`, `status = "missing"`) that have no backend module yet (derived from the standing alpha directives without any private project names), validated by `gen_modules.py`.
3. **Extended capability map table and four-bucket audit report (`docs/MODULES.md` and `--json`):**
   - Extend the `## Backend modules: capability map` table in `docs/MODULES.md` with columns:
     `Tested`, `E2E flow`, `Public case`, and `Alpha target` next to `Files wired / backend-only / orphan`.
   - Add a generated `## Capability audit report` section in `docs/MODULES.md` with four explicit, deterministic lists:
     1. **Built badly** (modules with `alpha_target = "built_badly"`, or `public_case = "partial"` / `"unvalidated"` with quality caveat).
     2. **Built but not wired** (modules with non-zero `backend-only` or `orphan` routes/files, summarizing their counts and referencing the `Not wired` table).
     3. **Missing** (entries from `docs/alpha_capability_gaps.toml` plus any module with `alpha_target = "missing"` or `"partial"` missing-scope notes).
     4. **Fine** (modules that are `wired` with zero orphans, `tested`, `alpha_target = "meets"`, and `public_case` in `{"validated", "n/a"}`).
   - Expose the structured `audit` object (per-module `tested_files`, `e2e_walks`, `public_case`, `alpha_target`, `note`, plus the four bucket lists `built_badly`, `built_but_not_wired`, `missing`, `fine`) in `scripts/gen_modules.py --json`.
4. **Initial full-product audit run:**
   - Populate honest, code-verified `[audit]` tables in all 29 `backend/app/modules/*/module.toml` files and `docs/alpha_capability_gaps.toml` (generic wording only, zero private project names), regenerate `docs/MODULES.md`, and verify `python scripts/gen_modules.py --check` passes.

Out of scope (binding non-goals):
- Modifying any runtime backend route, FastAPI handler, database schema, or frontend component.
- Modifying `scripts/relay_observe.py` or `scripts/commitments.py` (reserved for Spec 495; the coordinator records any priority change in the cycle note).
- Claiming a physics capability is `"validated"` when its public-case evidence failed or has an open caveat (e.g. Spec 491 Nu=0.47x Whitaker must be `"partial"` with the caveat noted).
- Including any private project, customer, organism, or reactor names in manifests, `docs/alpha_capability_gaps.toml`, or `docs/MODULES.md`.

## Files likely touched

- `scripts/gen_modules.py`
- `backend/app/modules/*/module.toml` (all 29 backend module manifests)
- `docs/alpha_capability_gaps.toml` (new, generic missing alpha capabilities)
- `docs/MODULES.md` (regenerated by `scripts/gen_modules.py`)
- `backend/tests/test_gen_modules.py` and `backend/tests/test_gen_modules_capability_map.py`

## Design constraints

- **Risk: Low/Medium** (developer tooling, manifests, and generated documentation; zero runtime product mutation).
- **Deterministic and offline:** `scripts/gen_modules.py` and its tests run strictly offline without network calls or live data roots.
- **No fabricated validation claims (AGENTS.md Never #8):** every `public_case` and `alpha_target` entry must match verified code and evidence on `origin/master`.
- **Public-repo clean:** zero private project names or paths in any manifest, gap entry, or generated markdown.

## Acceptance criteria

1. `scripts/gen_modules.py` deterministically computes `tested` (test file count per backend module from `backend/tests/`) and `e2e` (walk count per backend module from `e2e/*.mjs`), and validates the required `[audit]` table (`public_case`, `alpha_target`, `note`) on every `backend/app/modules/*/module.toml` plus `docs/alpha_capability_gaps.toml`.
2. `scripts/gen_modules.py --check` fails if any backend `module.toml` is missing `[audit]`, uses an invalid enum value, omits `note` when required, or if `docs/MODULES.md` is stale.
3. `docs/MODULES.md` displays the extended capability map columns (`Tested`, `E2E flow`, `Public case`, `Alpha target`) next to `Files wired / backend-only / orphan`, and includes the generated `## Capability audit report` with all four explicit lists (`Built badly`, `Built but not wired`, `Missing`, `Fine`).
4. `scripts/gen_modules.py --json` includes the structured `audit` metrics per module and the four bucket lists (`built_badly`, `built_but_not_wired`, `missing`, `fine`).
5. All 29 backend module manifests and `docs/alpha_capability_gaps.toml` are populated honestly against `origin/master`, `python scripts/gen_modules.py --check` passes, and `scripts/check_ip_denylist.py` is clean.

## Required tests

- `backend/tests/test_gen_modules.py` and `backend/tests/test_gen_modules_capability_map.py`:
  - Valid and invalid `[audit]` manifest validation (missing table, bad enum, missing required `note`).
  - Deterministic `tested` and `e2e` detection on synthetic mini-repo fixtures.
  - Four-bucket classification (`built_badly`, `built_but_not_wired`, `missing`, `fine`) and `--json` audit payload structure.
  - Real-repo `gen_modules.py --check` and `check_ip_denylist.py` clean.

## Definition of done

All acceptance criteria and tests pass, CI is green on the exact head, coordinator review passes, `docs/MODULES.md` is regenerated cleanly, `docs/specs/STATUS.md` is updated (`in_review` -> `merged`), and the coordinator cycle note records the four lists and whether priorities change.
