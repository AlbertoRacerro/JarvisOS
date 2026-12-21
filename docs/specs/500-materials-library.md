# 500 — Extensible Materials Library (`MATERIALS-LIBRARY-1`)

Status: merged (#637)
Depends on: none
Per il maintainer: libreria materiali estensibile con schede compilabili anche dall'assistente, fonti per ogni dato e valori condivisi tra CAD, FEM, ottica e costi.

## Goal

After this slice, JarvisOS provides a lean, extensible, workspace-scoped Materials Library (`req-d72e2c0a`, directive `L20261220140818-0d59` item 1) placed before FreeCAD/FEM in Step 4 of `L20261220080156-42df`. Each material is a flexible card organizing properties across standard engineering categories (`mechanical`, `optical`, `permeability`, `cost`) plus arbitrary user- or AI-added custom keys. Every populated value records its numeric value (or text), unit, source citation, and provenance (`filled_by`: `seed`, `user`, or `assistant`), while absent properties render explicitly as `"manca il dato"`. Users can inspect, create, edit, and add properties directly in Design → Materials, and the assistant can read and fill cards from cited sources via `jarvis_materials_read` and `jarvis_materials_act` with `"scritto dall'assistente"` provenance and one-click Undo. A lean seed populates only common prototype materials (PET, ETFE, borosilicate glass, polycarbonate, AISI 316L stainless steel, AISI 304 stainless steel, S235 structural carbon steel) with textbook sources and leaves unverified properties explicitly missing. Shared typed reader helpers expose the same cards to CAD/FEM (`bluecad`), Optics, Economics, and future fatigue calculations.

## Why

Directive `L20261220140818-0d59` item 1 (`req-d72e2c0a`) places the Materials Library in Step 4 ahead of FreeCAD/FEM so mechanical, optical, permeability, and cost calculations read one provenanced source of truth rather than ad-hoc numbers typed separately into CAD, FEM, optics, and economics.

## Removes or replaces

Adds a new `backend/app/modules/materials/` module and Design → Materials UI panel. Replaces no existing module; existing inline material fields in `bluecad` and `economics` remain backward-compatible and gain shared lookup adapters from the materials library.

## What you will see

In Design appare la scheda **Materiali** con le schede dei materiali base (PET, ETFE, vetro borosilicato, policarbonato, acciai comuni) e la dicitura «manca il dato» per ogni proprietà non ancora compilata.
Cliccando su una scheda puoi vedere fonte e autore di ogni valore, aggiungere nuovi materiali o nuove proprietà e annullare con un clic le modifiche scritte dall'assistente.
Dalla chat puoi chiedere all'assistente di cercare e compilare una scheda materiale citando le fonti, e gli stessi valori sono pronti per CAD, FEM, ottica e costi.

## Code facts checked at `f1a8c70c`

- `backend/app/core/paths.py::build_paths` resolves `JARVISOS_DATA_ROOT` storage paths outside the repository.
- `backend/app/modules/workspaces/service.py::get_workspace` validates workspace existence for workspace-scoped modules.
- `backend/app/modules/bio_models/service.py::_unit_token` and `backend/app/modules/process_kernel/units.py::parse_unit_token` validate engineering units offline via `unit_registry()`.
- `backend/app/modules/bluecad/models.py::_AnalysisMaterial` defines the CalculiX-safe static FEM material contract (`name`, `E` in MPa, `nu` dimensionless, `rho` in tonne/mm³, `yield_strength` in MPa; CalculiX mm-N-s consistent units per `backend/app/modules/bluecad/fem_verification_battery.py::MATERIAL`, `backend/app/modules/bluecad/fem_pressure_integration.py::_deck_text`, and `test_fem_adapter.py`).
- `backend/app/modules/economics/routes.py::get_workspace_economics` and `backend/app/modules/agents/hermes/economics_tool.py::dispatch_economics_read_tool` establish the workspace REST + Hermes `read`/`act` + one-click Undo pattern.
- `backend/app/main.py::create_app` registers FastAPI routers for backend modules.
- `frontend/src/pages/DesignProject.tsx::DesignProject` mounts Design stage panels (`DesignEconomicsPanel`, `DesignOpticsPanel`, `DesignMotionPanel`).

## Capability map entries touched

- `backend/app/modules/materials` (`wired` — consumed by `DesignMaterialsPanel.tsx` and Hermes `jarvis_materials_read` / `jarvis_materials_act`):
  - `GET /workspaces/{workspace_id}/materials` (`wired`)
  - `GET /workspaces/{workspace_id}/materials/{material_id}` (`wired`)
  - `POST /workspaces/{workspace_id}/materials` (`wired`)
  - `PUT /workspaces/{workspace_id}/materials/{material_id}` (`wired`)
  - `DELETE /workspaces/{workspace_id}/materials/{material_id}` (`wired`)
  - `POST /workspaces/{workspace_id}/materials/undo/{undo_token}` (`wired`)
  - `POST /workspaces/{workspace_id}/materials/seed-defaults` (`wired`)
- `backend/app/modules/agents` (`hermes/materials_tool.py`: `wired` via `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, `thread_service.py`).

## Scope

In scope:
1. **Backend module (`backend/app/modules/materials/`):**
   - `models.py`: strict Pydantic models (`extra="forbid"`):
     - `MaterialPropertyEntry`: `key`, `category` (`"mechanical" | "optical" | "permeability" | "cost" | "custom"`), `label`, `value: float | str | None`, `unit: str | None`, `source: str`, `filled_by: Literal["seed", "user", "assistant"]`, `conditions: str = ""`, `updated_at: str`.
     - `MaterialCard`: `material_id`, `name`, `family` (e.g. `"polymer"`, `"glass"`, `"metal"`, `"composite"`, `"other"`), `notes`, `properties: dict[str, MaterialPropertyEntry]`, `provenance_badge` (`"scritto dall'assistente"` when last mutated by assistant, else `None`), `undo_token: str | None`, `updated_at`.
     - Standard canonical property keys displayed per card (showing `"manca il dato"` when absent):
       - `mechanical`: `density` (`kg/m3`), `youngs_modulus` (`Pa`), `poisson_ratio` (`1`), `yield_strength` (`Pa`), `ultimate_tensile_strength` (`Pa`)
       - `optical`: `par_transmittance` (`1`), `refractive_index` (`1`), `uv_resistance` (`text`)
       - `permeability`: `o2_permeability` (`cm3*mm/(m2*day*atm)`), `co2_permeability` (`cm3*mm/(m2*day*atm)`)
       - `cost`: `unit_price_kg` (`EUR/kg`)
     - Extensibility: any additional property key/category may be added to any card without schema changes.
   - `seed.py`: lean, source-attributed default seed of 7 generic engineering materials (`PET`, `ETFE`, `Borosilicate Glass`, `Polycarbonate`, `AISI 316L Stainless Steel`, `AISI 304 Stainless Steel`, `S235 Structural Carbon Steel`) using standard textbook/datasheet ranges with explicit source citations; unverified properties (such as permeability for metals or optical transmittance for opaque steels) remain explicitly absent (`"manca il dato"`).
   - `service.py`: workspace-scoped atomic JSON store under `build_paths().workspaces_dir / workspace_id / "materials_library.json"` with `RLock`, auto-seeding on first read if absent, CRUD for materials and properties, assistant-write Undo snapshots (`undo_token`, single-use), unit validation for numeric properties where a unit is supplied, and shared consumer adapters:
     - `to_calculix_material(card)` -> converts canonical SI card properties (`Pa`, `kg/m3`) to the CalculiX mm-N-s dict matching `bluecad/models.py::_AnalysisMaterial` (`name`, `E` in MPa, `nu`, `rho` in tonne/mm³, `yield_strength` in MPa) or raises a clear missing-property error listing missing keys.
     - `to_economics_material(card)` -> returns `density_kg_m3` and `price_per_kg` (or `None` when missing).
     - `to_optics_material(card)` -> returns `par_transmittance` and `refractive_index` (or `None` when missing).
   - `routes.py` + `module.toml`: REST routes under `/workspaces/{workspace_id}/materials`, registered in `backend/app/main.py::create_app`.
2. **Hermes AI tools (`backend/app/modules/agents/hermes/materials_tool.py`):**
   - `jarvis_materials_read`: list all material cards, get a specific card by id/name, or inspect missing properties (`"manca il dato"`).
   - `jarvis_materials_act`: create a material card, upsert/fill one or more properties (requiring a non-empty `source` on every AI-filled value), or remove a property — sets `filled_by="assistant"`, `provenance_badge="scritto dall'assistente"`, and returns `undo_token` for one-click Undo.
   - Wired through `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, and `thread_service.py` (following the Spec 483 `economics_tool.py` pattern).
3. **Frontend Design → Materials UI (`frontend/src/pages/DesignMaterialsPanel.tsx`, `frontend/src/api/materials.ts`, `frontend/src/pages/DesignProject.tsx`):**
   - New `"Materials"` stage in `DesignProject.tsx` showing the workspace's material cards, category-grouped properties with `"manca il dato"` for every missing canonical property, source + `filled_by` attribution on every populated property, `"scritto dall'assistente"` badge with one-click Undo button, inline form to add a new material, and inline form to edit or add any property (including custom properties).
   - Regenerate `frontend/src/api/generated` if applicable and `docs/MODULES.md`.

Out of scope (binding non-goals):
- No SQLite schema migration (JSON store under `JARVISOS_DATA_ROOT` keeps risk Medium and avoids migration churn).
- No exhaustive material catalogue or web scraper (lean 7-material seed + AI fill on request from sources).
- No private project names, organism names, or pack-specific material data.
- Wiring FreeCAD FEM workbench UI to consume `to_calculix_material` belongs to the upcoming FreeCAD FEM spec (which depends on this spec).

## Files likely touched

- `backend/app/modules/materials/module.toml` (new)
- `backend/app/modules/materials/__init__.py` (new)
- `backend/app/modules/materials/models.py` (new)
- `backend/app/modules/materials/seed.py` (new)
- `backend/app/modules/materials/service.py` (new)
- `backend/app/modules/materials/routes.py` (new)
- `backend/app/main.py`
- `backend/app/modules/agents/hermes/materials_tool.py` (new)
- `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/provenance.py`
- `backend/app/modules/agents/hermes/tool_disclosure.py`
- `backend/app/modules/ai/thread_service.py`
- `frontend/src/api/materials.ts` (new)
- `frontend/src/pages/DesignMaterialsPanel.tsx` (new)
- `frontend/src/pages/DesignProject.tsx`
- `frontend/tests/` (static `.mjs` test added to `frontend/package.json` build chain)
- `backend/tests/test_materials_library_500.py` (new)
- `e2e/materials_library_walk.mjs` (new browser walk proving reachability from `/` to Design → Materials, add/edit/undo)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Risk: Medium** (new workspace-scoped JSON store + REST routes + Hermes read/act with Undo + Design UI tab; no SQLite migration, no external egress, no secret/auth changes).
- **Zero fabricated values:** every seeded or AI-filled property MUST carry a non-empty `source` string; AI tool `jarvis_materials_act` MUST reject property writes missing a `source`. Missing canonical properties MUST render as `"manca il dato"`.
- **Single source of truth:** `to_calculix_material`, `to_economics_material`, and `to_optics_material` read directly from the stored `MaterialCard`.
- **UI reachability & browser proof:** UI-changing PR requires a passing `e2e/materials_library_walk.mjs` from `/` on a temporary data-root copy and `JARVISOS_PROOF_PORT` before merge.

## Acceptance criteria

1. `GET /workspaces/{workspace_id}/materials` auto-seeds the 7 lean prototype materials with non-empty `source` citations and `filled_by="seed"`, and exposes explicit missing canonical properties (`"manca il dato"`).
2. Creating a new material, updating an existing property, and adding a custom property persist atomically across reads, validate finite numeric values, and reject missing `source` on assistant writes.
3. `jarvis_materials_read` and `jarvis_materials_act` work through the Hermes broker/dispatcher, mark assistant-written cards `"scritto dall'assistente"`, and one-click Undo (`POST /workspaces/{workspace_id}/materials/undo/{undo_token}`) restores the exact prior state.
4. Shared adapters `to_calculix_material`, `to_economics_material`, and `to_optics_material` extract typed values from stored cards and clearly report missing properties when incomplete.
5. Design → Materials UI (`DesignMaterialsPanel.tsx`) is reachable from `/` via visible controls, displays `"manca il dato"` for missing properties, allows creating a material, editing/adding a property, and undoing an assistant edit, proven by `e2e/materials_library_walk.mjs`.
6. `gen_modules.py` reports every new route and file as `wired` (zero orphans), and backend tests, frontend build, ruff, mypy ratchet, and CI are green.

## Required tests

- `backend/tests/test_materials_library_500.py`: seed completeness & sources, missing-field representation, custom material & custom property CRUD, assistant write requiring source + `"scritto dall'assistente"` + Undo round-trip, CalculiX/economics/optics adapter outputs and missing-property errors, REST API round-trip.
- `frontend/tests/materials_panel.test.mjs` wired into `frontend/package.json` `build` script.
- `e2e/materials_library_walk.mjs` executed against the built frontend and real backend on a temp data-root copy.

## Definition of done

All acceptance criteria and offline tests pass, `e2e/materials_library_walk.mjs` passes on exact head, CI is green, coordinator severe review returns GO, `docs/specs/STATUS.md` is updated (`ready` -> `merged`), and `req-d72e2c0a` is closed with proof in the commitment register.
