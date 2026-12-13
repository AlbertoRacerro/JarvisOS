# 484 — ECON-PROFILES-1: V0 prototype vs V1 target should-cost on Design versions

Status: ready
Depends on: 483

## Goal

Extend the Design version selector and the per-version **Design → Costi** engine (`backend/app/modules/economics`, Specs 393 and 483) so an engineer can model and compare a **prototype (V0)** and a **target should-cost (V1)** as ordinary **Design versions** labelled `prototype` or `target`—with no separate profile concept and no duplicated economics code—and compare them via the existing `GET /workspaces/{project_id}/design-versions/diff` route.

Specifically:
1. **Design version role label (`prototype` / `target`)**: allow labelling any Design version in `design_project_versions` with `profile_role: "prototype" | "target" | null` (selectable at creation or via `PATCH /workspaces/{project_id}/design-versions/{version_id}`), displayed directly in the existing Design version selector dropdown in `DesignProject.tsx`.
2. **V0 prototype & V1 should-cost economics fields** (stored in the version's existing `model.json` via `EconomicsModelInput`, zero extra SQLite tables for economics):
   - **V0 prototype**: supports unit prices, 3D-printing / fabrication notes, and off-the-shelf part costs (already supported by `CapexItem.unit_cost` + `sourcing_kind: "off_the_shelf" | "3d_printed" | "custom_fabricated" | "other"`).
   - **V1 should-cost**:
     - Per-CAPEX-item volume quotes at **1, 1k, and 10k units** (`quote_1`, `quote_1k`, `quote_10k`), each storing `{unit_cost, source, quote_date}` (no supplier-quote workflow; only the quote record is stored) plus selectable `active_volume_tier: "1" | "1k" | "10k" | null` so evaluation can price the item at the chosen tier (falling back to `unit_cost` when `null`).
     - **Raw-material floor** per CAPEX item: optional `material_density_kg_m3` and `material_price_per_kg`, combined deterministically with the attached component's CAD solid volume (`total_volume_mm3` read live from `design_component_geometry` → `bluecad_attempts.manifest_artifact_id` → `manifest.json::assembly.total_volume_mm3`, or explicit manual `cad_volume_mm3` override when no CAD candidate is attached; when neither exists, the floor is `null` and reported honestly as missing data, never invented).
     - **Four production drivers with provenance (`assumed` | `literature` | `measured`)**:
       1. `service_life_years` (service life, years)
       2. `maintenance_hours_per_month` (maintenance hours per month, plus `maintenance_hourly_rate` in currency/h)
       3. `areal_productivity_g_m2_day` (areal dry-biomass productivity, g/(m²·day), plus `culture_area_m2` and `operating_days_per_year`)
       4. `specific_energy_kwh_per_kg` (specific energy per kg dry weight, kWh/kg, plus `electricity_price_per_kwh`)
     - **€/kg dry weight** (`cost_per_kg_dry_weight`) and deterministic **one-at-a-time sensitivity** to each of the four drivers (e.g., ±20% or declared low/high band per driver, reporting delta €/kg and tornado-ranked sensitivity). Missing drivers report `cost_per_kg_dry_weight = null` with explicit `missing_items` entries (never fabricated).
3. **V0 vs V1 comparison via `design-versions/diff`** (`L20261210152929-a9d3` Q13):
   - Extend `DesignVersionDiff` in `backend/app/modules/workspaces/version_diff.py` with an `economics: EconomicsDiffSummary | None` block comparing base vs target version's `profile_role`, CAPEX (purchased/installed/with contingency), annual OPEX, total annualized cost, total raw-material floor, and `cost_per_kg_dry_weight` (with numeric and percentage deltas; percentage delta is `null` when the base value is zero).
   - Wire `GET /workspaces/{project_id}/design-versions/diff` to the UI in `DesignEconomicsPanel.tsx` ("Confronta versioni") and to `jarvis_economics_read` (`op="compare_versions"`), clearing the Spec 480 `[backend_only]` entry for `GET /workspaces/{project_id}/design-versions/diff` in `backend/app/modules/workspaces/module.toml`.

## Why

Maintainer directives `L20261210100849-533c` (Lane A item 9) and `L20261210152929-a9d3` (Q13) require modeling prototype (V0) and target should-cost (V1) directly as labelled Design versions selected in the existing version dropdown—without duplicating economics code or inventing a parallel profile concept—and wiring `GET /workspaces/{project_id}/design-versions/diff` to compare V0 and V1. Spec 472 (later) will read its cost column from this per-version evaluation.

## Removes or replaces

Removes `"GET /workspaces/{project_id}/design-versions/diff" = "pending maintainer decision (480)"` from `[backend_only]` in `backend/app/modules/workspaces/module.toml` once wired to both `DesignEconomicsPanel.tsx` and `jarvis_economics_read`. Replaces no screen or backend owner.

## What you will see

- Nel selettore versioni di **Design**, posso contrassegnare una versione come **prototype (V0)** o **target (V1)** (alla creazione o modificando la versione) e vederne il badge direttamente nel menu a tendina delle versioni.
- In **Design → Costi**, per ogni voce CAPEX posso inserire:
  - la modalità di approvvigionamento (`off_the_shelf`, `3d_printed`, `custom_fabricated`, `other`) e il prezzo unitario (V0);
  - le quotazioni a **1 / 1k / 10k unità** con fonte e data, e scegliere il livello di volume attivo (V1 should-cost);
  - densità materiale (kg/m³) e prezzo materia prima (€/kg) per calcolare il **raw-material floor** dal volume CAD del componente collegato (o vedere esplicitamente "volume CAD mancante" se il componente non ha geometria).
- Nella sezione **Driver di produzione e €/kg**, inserisco i quattro driver (vita utile, ore manutenzione/mese, produttività areale, energia specifica per kg) ciascuno con provenienza esplicita (`assumed`, `literature`, `measured`), e vedo il costo in **€/kg di biomassa secca** insieme alla tabella di sensibilità ordinata sui quattro driver (o un avviso esplicito per ogni driver mancante).
- Nel pannello **Confronta versioni (V0 / V1)** scelgo due versioni del progetto e vedo il diff deterministico (CAPEX, OPEX, costo annuo, raw-material floor, €/kg e delta percentuali) restituito da `GET /workspaces/{project_id}/design-versions/diff`.

## Code facts checked at `0a69b59a`

- `backend/app/core/schema.py` defines `design_project_versions` (lines 191–203) and additive `ALTER TABLE design_project_versions ADD COLUMN source_mode TEXT` (line 824); `CURRENT_SCHEMA_MIGRATION_ID` is `0045_blocker_coverage_map` at line 53 (this spec uses the next sequential migration ID on top of `main` at merge time).
- `backend/app/modules/workspaces/design_versions.py` defines `VersionCreate`, `DesignVersion`, `DesignVersionSet`, `_fork_content`, `list_design_versions`, `create_design_version`, `activate_design_version`, and `get_design_version_diff` (`GET /workspaces/{project_id}/design-versions/diff`).
- `backend/app/modules/workspaces/version_diff.py` defines `DesignVersionDiff` and `diff_design_versions(connection, project_id, base_version_id, target_version_id)`.
- `backend/app/modules/workspaces/module.toml` currently lists `"GET /workspaces/{project_id}/design-versions/diff" = "pending maintainer decision (480)"` under `[backend_only]`.
- `backend/app/modules/bluecad/candidate_build.py` registers `bluecad_manifest` (`manifest.json`) in `bluecad_attempts.manifest_artifact_id`, and `backend/app/modules/bluecad/export.py` writes `manifest["assembly"]["total_volume_mm3"]`. `design_component_geometry` maps `component_id` → `candidate_id` (which on forked versions points to the parent's `bluecad_candidates.workspace_id`, exposed as `geometry_workspace_id` in `design_components.py`). `backend/app/modules/bluecad/evidence_verdict.py::_resolve_stored_path` confines artifact reads to `build_paths().data_root`.
- `backend/app/modules/economics/models.py` and `service.py` (extended by Spec 483) define `EconomicsAssumptions`, `CapexItem`, `OpexItem`, `CapexItemBreakdown`, `MissingCostItem`, `EconomicsModelInput`, `EconomicsEvaluation`, `WorkspaceEconomicsResponse`, `evaluate_economics` (pure, no DB/disk I/O), `get_workspace_economics_response(connection, workspace_id)`, `save_workspace_economics`, `save_assistant_workspace_economics`, and `resolve_economics_workspace_id`. `routes.py` defines the `get_workspace_economics` route handler.
- `backend/app/modules/agents/hermes/broker_mcp.py` (Spec 483) registers `jarvis_economics_read` and `jarvis_economics_act`, and `backend/app/modules/agents/hermes/economics_tool.py` implements `dispatch_economics_read_tool` and `dispatch_economics_act_tool` (calling `save_assistant_workspace_economics`).
- `frontend/src/api/designProject.ts` defines `DesignVersion`, `listDesignVersions`, `createDesignVersion`, and `activateDesignVersion`.
- `frontend/src/pages/DesignProject.tsx` renders the Design version selector dropdown and mounts `DesignEconomicsPanel` for the `"Costi"` stage (Spec 483).

## Design

### 1. Additive SQLite migration for `design_project_versions.profile_role`

- Per `docs/MIGRATIONS.md` and `backend/tests/test_migration_discipline.py`, add nullable `profile_role TEXT` to **both** `CREATE TABLE IF NOT EXISTS design_project_versions` **and** `SCHEMA_MIGRATION_STATEMENTS` (`ALTER TABLE design_project_versions ADD COLUMN profile_role TEXT`) in `backend/app/core/schema.py`, along with the next sequential `CURRENT_SCHEMA_MIGRATION_ID` / `SCHEMA_MIGRATION_RECORDS` entry on top of `main`. Because the column is added to both `CREATE TABLE` and `SCHEMA_MIGRATION_STATEMENTS`, `_create_only_columns` and `MIGRATION_ONLY_COLUMNS` are unchanged; `BASE_CREATE_ONLY_SHA256` and `_MIGRATION_ONLY_BY_TABLE` in `backend/tests/test_migration_discipline.py` must **not** be modified.
- Allowed values enforced in `design_versions.py` Pydantic models: `Literal["prototype", "target"] | None = None`. `profile_role` is an advisory label (multiple versions in a project may carry `prototype` or `target`).
- Extend `VersionCreate` with optional `profile_role: Literal["prototype", "target"] | None = None`.
- Extend `DesignVersion` with `profile_role: Literal["prototype", "target"] | None = None`.
- Add `PATCH /workspaces/{project_id}/design-versions/{version_id}` (`VersionUpdate` with `expected_active_version_id: str`, optional `profile_role: Literal["prototype", "target"] | None = None`, and optional `label: str | None = Field(default=None, min_length=1, max_length=80)`) so existing versions can be labelled `prototype` / `target` / cleared without recreating them. Use Pydantic `model_fields_set` so omitting `profile_role` preserves the existing value (explicit `null` clears it) and omitting `label` preserves the existing label. Explicit `label: null` is invalid. Log `DesignVersionUpdated`.
- When forking a version (`mode="fork"`):
  - `profile_role` defaults to the requested `payload.profile_role` (default `None`, not silently copied from parent, so forking a `prototype` into a new `target` version is explicit).
  - If the parent version has an `economics/model.json`, copy it to the new version's `data_workspace_id`, remapping any `CapexItem.component_id` via the `old -> new` component ID map that `_fork_content` currently builds locally (change its return contract to expose that map), rewriting the payload `workspace_id` to the new data workspace, setting a fresh `updated_at`, resetting `written_by = "user"`, and excluding `economics_undo.json`. Validate the copied model, write it atomically, and remove the new workspace directory on any fork failure. When `mode="empty"`, start with no `model.json`.

### 2. Economics models & deterministic should-cost evaluation (`backend/app/modules/economics/`)

All new fields in `EconomicsModelInput` are optional with backward-compatible defaults so every existing `model.json` continues to load unchanged:

- **`CapexQuoteTier`**:
  - `unit_cost: float = Field(..., ge=0.0)`
  - `source: str = Field(default="", max_length=200)`
  - `quote_date: str | None = Field(default=None, max_length=32)` (validate a real ISO date in exact `YYYY-MM-DD` form, or `None`)
- **`CapexItem` additions**:
  - `sourcing_kind: Literal["off_the_shelf", "3d_printed", "custom_fabricated", "other"] | None = None`
  - `quote_1: CapexQuoteTier | None = None`
  - `quote_1k: CapexQuoteTier | None = None`
  - `quote_10k: CapexQuoteTier | None = None`
  - `active_volume_tier: Literal["1", "1k", "10k"] | None = None`
  - `material_density_kg_m3: float | None = Field(default=None, gt=0.0)`
  - `material_price_per_kg: float | None = Field(default=None, ge=0.0)`
  - `cad_volume_mm3_override: float | None = Field(default=None, gt=0.0)` (optional fallback when no CAD candidate is attached)
- **Effective unit cost resolution**:
  - If `active_volume_tier` is set (`"1"`, `"1k"`, or `"10k"`), use the corresponding `quote_*`'s `unit_cost`; if that tier quote is missing, record a `MissingCostItem(kind="missing_capex_unit_cost", ...)` instead of silently falling back to another tier.
  - Otherwise use `item.unit_cost` as in Spec 393.
- **Raw-material floor resolution**:
  - Keep `evaluate_economics(model, *, design_components=None, component_volumes_mm3: dict[str, float] | None = None)` pure (no `sqlite3.Connection` or disk I/O). Callers with a DB connection (`get_workspace_economics_response`, `PUT /economics`, `POST /economics/evaluate`) resolve `component_volumes_mm3` for the version and pass it in.
  - DB helper `resolve_workspace_component_volumes(connection, workspace_id)` resolves the version's `version_id` (via `design_project_versions.data_workspace_id` or `project_id + active = 1`) and joins `design_components` (scoped to `version_id`) → `design_component_geometry` (`component_id`) → `bluecad_candidates` (`id = candidate_id`) → latest `bluecad_attempts` row (`candidate_id = bluecad_candidates.id AND manifest_artifact_id IS NOT NULL`, ordered by `attempt_no DESC LIMIT 1`) → `artifacts` (`id = manifest_artifact_id AND workspace_id = bluecad_candidates.workspace_id`, so forked versions sharing a parent's `geometry_workspace_id` resolve accurately without cross-workspace leaks), confining `stored_path` to `build_paths().data_root` (matching `evidence_verdict.py::_resolve_stored_path`) and reading positive finite `manifest["assembly"]["total_volume_mm3"]`.
  - For each `CapexItem`, resolve solid volume in mm³:
    1. If `component_id` is present in `component_volumes_mm3` with a positive finite value, use it (`volume_source = "cad_manifest"`).
    2. Else if `cad_volume_mm3_override` is provided, use it (`volume_source = "manual_override"`).
    3. Else `volume_mm3 = None` (`volume_source = "missing"`).
  - When `volume_mm3`, `material_density_kg_m3`, and `material_price_per_kg` are all present:
    - `mass_kg_per_unit = (volume_mm3 * 1e-9) * material_density_kg_m3`
    - `raw_material_floor_unit = mass_kg_per_unit * material_price_per_kg`
    - `raw_material_floor_total = raw_material_floor_unit * item.quantity`
  - If `material_density_kg_m3` or `material_price_per_kg` is set but `volume_mm3` is missing, append a `MissingCostItem(kind="missing_cad_volume", ...)` and keep `raw_material_floor_unit = None`.
  - Extend `MissingCostItem.kind` `Literal[...]` with `"missing_cad_volume"` and `"missing_production_driver"`.
  - Compute the floor independently of whether a volume quote or unit cost is available, so the existing missing-cost early return does not hide a valid floor.
  - Extend `CapexItemBreakdown` with `sourcing_kind: str | None = None`, `active_volume_tier: str | None = None`, `volume_mm3: float | None = None`, `volume_source: Literal["cad_manifest", "manual_override", "missing"] | None = None`, `mass_kg_per_unit: float | None = None`, `raw_material_floor_unit: float | None = None`, and `raw_material_floor_total: float | None = None`.
  - Expose `total_raw_material_floor: float | None` on `EconomicsEvaluation` (sum across items that have a computed floor; `None` if no item has a floor).
- **Four production drivers with provenance**:
  - `DriverProvenance = Literal["assumed", "literature", "measured"]`
  - `ProvenancedDriver`: `value: float | None = Field(default=None, ge=0.0)`, `provenance: DriverProvenance = "assumed"`, `source_note: str = Field(default="", max_length=300)`, `sensitivity_pct: float = Field(default=20.0, gt=0.0, le=90.0)`
  - Reject non-finite numeric inputs and non-finite intermediate or final results for all new quote, volume, material, driver and sensitivity calculations; bound values where needed to prevent overflow.
  - `ProductionDrivers` on `EconomicsModelInput`:
    - `service_life_years: ProvenancedDriver` (`value` must be `> 0.0` when provided; when set, acts as `effective_default_life` for CAPEX items where `CapexItem.lifetime_years is None` and for contingency so baseline `annualized_capex` and sensitivity share the exact same basis; when `None`, `service_life_years` is reported as a missing production driver for €/kg while `annualized_capex` continues to use `assumptions.default_lifetime_years`).
    - `maintenance_hours_per_month: ProvenancedDriver` (`value >= 0.0`) + `maintenance_hourly_rate: float | None = Field(default=None, ge=0.0)` (adds `maintenance_hours_per_month * 12 * maintenance_hourly_rate` to `driver_maintenance_annual`; if `maintenance_hourly_rate` is `None`, report `missing_production_driver` instead of treating rate as `0`).
    - `areal_productivity_g_m2_day: ProvenancedDriver` (`value > 0.0` when provided) + `culture_area_m2: float | None = Field(default=None, gt=0.0)` + `operating_days_per_year: float = Field(default=300.0, gt=0.0, le=366.0)`
    - `specific_energy_kwh_per_kg: ProvenancedDriver` (`value >= 0.0`) + `electricity_price_per_kwh: float | None = Field(default=None, ge=0.0)` (if `electricity_price_per_kwh` is `None`, report `missing_production_driver` instead of treating price as `0`).
- **€/kg dry weight & sensitivity**:
  - Annual dry biomass output (when `areal_productivity_g_m2_day.value > 0` and `culture_area_m2 > 0`): `annual_dry_kg = (areal_productivity_g_m2_day / 1000.0) * culture_area_m2 * operating_days_per_year`.
  - Driver-linked annual costs (when drivers and their required rates are present):
    - `driver_maintenance_annual = maintenance_hours_per_month * 12.0 * maintenance_hourly_rate`
    - `driver_energy_annual = annual_dry_kg * specific_energy_kwh_per_kg * electricity_price_per_kwh`
  - Total annual cost for €/kg: `effective_annual_cost = total_annualized_cost + driver_maintenance_annual + driver_energy_annual` (all three itemized on `EconomicsEvaluation` alongside `annual_dry_kg`, `cost_per_kg_dry_weight`, and `driver_sensitivities`; note `periodic_maintenance_pct` in `EconomicsAssumptions` defaults to `3.0`, so the UI surfaces a hint when both `periodic_maintenance_pct > 0` and `maintenance_hours_per_month > 0` are active).
  - `cost_per_kg_dry_weight = effective_annual_cost / annual_dry_kg` (only computed when all four drivers and their required scale/rate fields—`service_life_years.value > 0`, `maintenance_hours_per_month.value >= 0`, `maintenance_hourly_rate >= 0`, `areal_productivity_g_m2_day.value > 0`, `culture_area_m2 > 0`, `specific_energy_kwh_per_kg.value >= 0`, `electricity_price_per_kwh >= 0`—are present; otherwise `None` with explicit `MissingCostItem(kind="missing_production_driver", ...)` entries).
  - **One-at-a-time sensitivity (`driver_sensitivities: list[DriverSensitivityRow]`)**:
    - Only computed when `cost_per_kg_dry_weight` is non-null. For each of the 4 drivers (`service_life_years`, `maintenance_hours_per_month`, `areal_productivity_g_m2_day`, `specific_energy_kwh_per_kg`), evaluate at `baseline * (1 - sensitivity_pct / 100)` (`cost_per_kg_at_minus_pct`) and `baseline * (1 + sensitivity_pct / 100)` (`cost_per_kg_at_plus_pct`). For `service_life_years`, perturb `effective_default_life` for CAPEX items with `CapexItem.lifetime_years is None` and contingency. Compute `cost_per_kg_min = min(at_minus, at_plus)`, `cost_per_kg_max = max(at_minus, at_plus)`, `delta_cost_per_kg_spread = cost_per_kg_max - cost_per_kg_min`, and record `provenance`. Sort descending by `delta_cost_per_kg_spread` (tornado order).

### 3. V0 vs V1 comparison via `GET /workspaces/{project_id}/design-versions/diff`

- In `backend/app/modules/workspaces/version_diff.py`:
  - Add `EconomicsDiffSummary` to `DesignVersionDiff` (`economics: EconomicsDiffSummary | None = None`), populated deterministically by evaluating both `base_version`'s and `target_version`'s economics models using `get_workspace_economics_response(connection, version.data_workspace_id)` on the existing `read_only=True` connection.
  - Include `base_profile_role`, `target_profile_role`, `base_total_capex_with_contingency`, `target_total_capex_with_contingency`, `capex_delta`, `capex_delta_pct`, `base_total_annual_opex`, `target_total_annual_opex`, `opex_delta`, `opex_delta_pct`, `base_total_annualized_cost`, `target_total_annualized_cost`, `annualized_delta`, `annualized_delta_pct`, `base_effective_annual_cost`, `target_effective_annual_cost`, `effective_annual_delta`, `effective_annual_delta_pct`, `base_raw_material_floor`, `target_raw_material_floor`, `base_cost_per_kg`, `target_cost_per_kg`, `cost_per_kg_delta`, `cost_per_kg_delta_pct`, and `base_is_complete` / `target_is_complete`.
  - Count economics changes in `has_changes` and `summary` when base and target differ.
- Clear `"GET /workspaces/{project_id}/design-versions/diff"` from `[backend_only]` in `backend/app/modules/workspaces/module.toml`.

### 4. Hermes AI tool updates (`backend/app/modules/agents/hermes/broker_mcp.py` & `economics_tool.py`)

- Update tool schemas in `broker_mcp.py` and dispatch in `economics_tool.py` (`dispatch_economics_read_tool`, `dispatch_economics_act_tool` calling `save_assistant_workspace_economics`):

- Extend `jarvis_economics_read` (no new top-level tool; stays within 7-tool budget):
  - Support `op="get"` (default, returns full evaluation including volume quotes, raw-material floor, drivers, €/kg, and sensitivities) and `op="compare_versions"` (takes `base_version_id` and `target_version_id`, resolves `project_id` from `design_project_versions WHERE data_workspace_id = ?` when `workspace_id` is a version's `data_workspace_id` or uses `workspace_id` directly when it is already a project ID, calls `diff_design_versions(connection, project_id, base_version_id, target_version_id)`, and returns the deterministic `economics` diff).
- Extend `jarvis_economics_act`:
  - Allow setting CAPEX `sourcing_kind`, `quote_1`/`quote_1k`/`quote_10k`, `active_volume_tier`, `material_density_kg_m3`, `material_price_per_kg`, `cad_volume_mm3_override`, and `set_production_drivers` (with provenance), preserving `"scritto dall'assistente"` provenance and one-click undo.

### 5. Frontend UI (`DesignProject.tsx`, `DesignEconomicsPanel.tsx`, `designProject.ts`, `economics.ts`)

- **Version selector (`DesignProject.tsx`)**:
  - Show `profile_role` badge (`prototype` / `target`) next to version labels in the existing version selector dropdown and allow choosing `profile_role` when creating a version or updating the active version's role via `PATCH /workspaces/{project_id}/design-versions/{version_id}`.
- **`DesignEconomicsPanel.tsx`**:
  - Show the active version's `profile_role` badge (`V0 · prototype` / `V1 · target` / unlabeled) with quick role selector.
  - Per CAPEX item: optional sourcing kind, volume quotes (`1`, `1k`, `10k` with unit cost, source, date) + active volume tier selector, material density (kg/m³), material price (€/kg), and displayed live CAD volume + computed raw-material floor (or `"Volume CAD mancante"`).
  - **Driver di produzione e €/kg** section: the 4 drivers with value, provenance (`assumed` | `literature` | `measured`), source note, auxiliary scale inputs (`culture_area_m2`, `operating_days_per_year`, `maintenance_hourly_rate`, `electricity_price_per_kwh`), UI hint when both `periodic_maintenance_pct > 0` and `maintenance_hours_per_month > 0` are active, computed **€/kg dry weight**, and tornado-ranked sensitivity table.
  - **Confronta versioni (V0 / V1)** section: select any two versions of the project (defaulting to the latest `prototype` vs latest `target` when present, falling back to the two most recent versions), call `GET /workspaces/{project_id}/design-versions/diff`, and display side-by-side CAPEX, OPEX, annualized/effective annual cost, raw-material floor, and €/kg deltas.

## Acceptance criteria

1. **Migration, version role & fork**: additive SQLite migration adds `profile_role` to both `CREATE TABLE design_project_versions` and `SCHEMA_MIGRATION_STATEMENTS` (leaving `BASE_CREATE_ONLY_SHA256` unchanged); legacy databases upgrade cleanly with existing versions intact (`profile_role = NULL`); `POST /design-versions` and `PATCH /design-versions/{version_id}` (with `expected_active_version_id` and `model_fields_set` partial-update semantics) validate and persist `prototype | target | null`; `mode="fork"` copies parent `economics/model.json` with remapped `component_id`s, `written_by="user"`, and no `economics_undo.json`.
2. **Volume quotes & sourcing kind**: CAPEX items accept `sourcing_kind`, `quote_1`/`quote_1k`/`quote_10k` (`unit_cost`, `source`, `quote_date`), and `active_volume_tier`; selecting a tier prices the item at that tier and flags missing tier quotes honestly.
3. **CAD raw-material floor**: linking a CAPEX item to a Design component with an attached `bluecad` candidate manifest computes `mass_kg = volume_mm3 * 1e-9 * density` and `raw_material_floor = mass_kg * price_per_kg` deterministically; missing CAD volume produces `null` + `missing_cad_volume` alert.
4. **Four drivers, €/kg, and sensitivity**: all four drivers store provenance (`assumed` | `literature` | `measured`); `cost_per_kg_dry_weight` and tornado-ordered sensitivity table compute deterministically; missing drivers keep `cost_per_kg_dry_weight = None` with explicit `missing_production_driver` items.
5. **V0 vs V1 diff wired**: `GET /workspaces/{project_id}/design-versions/diff` returns deterministic `economics` diff; wired in `DesignEconomicsPanel.tsx` and `jarvis_economics_read(op="compare_versions")`; `[backend_only]` entry in `workspaces/module.toml` cleared and `scripts/gen_modules.py --check` passes.
6. **Hermes tools & undo**: `jarvis_economics_act` can write V1 quotes/drivers with `"scritto dall'assistente"` provenance and one-click undo; `_turn_tools` remains ≤ 7 tools.
7. **Browser walk**: clean-profile Playwright walk (`e2e/econ_profiles_walk.mjs`) from `/` creates/labels V0 (`prototype`) and V1 (`target`) versions via the existing version selector, enters quotes/raw-material floor/drivers, verifies €/kg + sensitivity, and runs V0 vs V1 version comparison via visible controls only.

## Risk

**High** — adds an additive SQLite migration (`design_project_versions.profile_role`). Requires `test_migration_discipline.py` to pass (without modifying `BASE_CREATE_ONLY_SHA256`), legacy upgrade test, two independent full-diff reviews, CI green on exact head, and clean-profile browser walk before merge.

## Non-goals

- No supplier-quote request/approval workflow (only storing quote records).
- No separate profile entity or duplicate economics tables outside Design versions.
- No automatic promotion of V0/V1 decisions (Never 7).
- Spec 472 cost-column wiring is deferred to Spec 472.
