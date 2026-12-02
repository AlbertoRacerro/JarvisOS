# 399 — SIMILARITY-REGIME-1

Status: ready
Depends on: none

## Goal

For every tubular photobioreactor unit of a Design version, Jarvis computes a small set of dimensionless groups
from the declared parameters, labels the flow regime, and, given two versions (for example the prototype and the
full-scale design), says group by group which are preserved and which are not, in plain words ("the prototype
does not reproduce Re at full scale: laminar against turbulent"). The groups and the verdict come from code, so
"does the prototype say anything about the full-scale plant" starts from numbers.

## Why

Directive L20261127191802-5834, item 19 (regime detector on dimensionless groups, first slice: the groups the
current tubular unit already defines) and item 29 (scale-similarity check between prototype and full scale). The
two share one calculation: item 29 is a comparison of item 19's groups across two versions, so they are one spec.
Later slices add groups for gas exchange and free surface (Bond, Weber, bubble flow patterns) when the unit has a
gas phase, and the distance from validated evidence (item 20).

### Reuse check (invariants 1 and 3)

- `process_stack/pbr_unit.py::_parameters` already parses and validates the T1 unit's thirteen declared inputs
  (SI); `hydraulics` already computes Re from CoolProp water properties at `temperature_mean` and labels
  `laminar` / `transitional_regime` / `turbulent` with the 2040 / 4000 bounds of `engineering/process_basics.py`.
  The new code calls these; it does not re-parse parameters or re-derive properties.
- `workspaces/version_diff.py::_collect_draft_units` already lists every unit (draft name, tag, type, params) of a
  version's data workspace, keyed by (draft name, tag). It is reused to pair units across versions.
- `process_stack/pbr_validation.py::_hydraulics_findings` already raises a `transitional_regime` warning; the regime
  label here must agree with it.
- External: no library offers similarity analysis over this unit's parameters; Buckingham-π tools (for example
  `pint`'s dimensional analysis) derive groups from units, not the engineering groups wanted here. No dependency.

## Code facts checked at `0faf9414`

- `backend/app/modules/process_stack/pbr_unit.py::PARAMETERS` lists `tube_inner_diameter`, `tube_length`,
  `tube_count`, `liquid_velocity`, `oxygen_kla`, `temperature_mean` among the thirteen inputs;
  `_parameters(unit)` returns them as SI floats or raises `PbrFailure("PBR_PARAMETER_INVALID", ...)`.
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics(params, deadline_s, pin, workspace_id)` evaluates water
  `density` and `dynamic_viscosity` with `CoolPropPropertyEvaluator` and returns `reynolds_number` and `regime`
  (`laminar`, `transitional_regime`, `turbulent`, or the pinned reduced model's regime).
- `backend/app/modules/workspaces/version_diff.py::_collect_draft_units(workspace_id)` returns
  `{(draft_name_lower, tag_lower): {"draft_name", "unit_tag", "unit_type", "params"}}`.
- `backend/app/modules/workspaces/version_diff.py::diff_design_versions` is the project/version validation pattern
  (version must belong to the path's project, else 404); `backend/app/modules/workspaces/design_versions.py::get_design_version_diff` is the
  read-only route pattern.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` holds `version_diff` and (spec 398) `version_pareto`
  views; a new view follows them.
- `frontend/src/pages/DesignProject.tsx` renders the "Versions" fold, where spec 398's `VersionPareto` sits.

## Scope

In scope:
- New pure module `backend/app/modules/process_stack/similarity.py`:
  - `unit_groups(params: dict[str, float], props: dict[str, float]) -> dict` for one `PhotobioreactorT1` unit,
    returning each group with value, formula text and regime where one is defined:
    - `reynolds` = ρ·v·D/μ, regime `laminar` (< 2040), `transitional_regime` (2040 ≤ Re < 4000), `turbulent` (≥ 4000), the same
      bounds as `process_basics`;
    - `froude` = v/√(g·D) (no regime claimed);
    - `aspect_ratio` = L/D;
    - `oxygen_removal_number` = k_La·L/v (degassing achieved in one tube pass; no regime claimed).
    Light-dark cycling groups need a mixing model and are a later slice (photoperiod is day length, not cycling).
  - `compare_groups(reference: dict, candidate: dict, tolerance: float) -> list` — per group: both values, ratio
    candidate/reference, `preserved` when the ratio lies within [1/(1+tol), 1+tol] and, for groups with a regime,
    the regime is the same; a regime change is always "not preserved" and is reported first.
  - Plain message: "<k> of <n> groups preserved. Not preserved: <group> (<reason>), ..." where the reason names the
    ratio or the two regimes.
- Route `POST /workspaces/{project_id}/design-versions/similarity` (read-only), body
  `{ "reference_version_id": str, "candidate_version_id": str, "tolerance": float = 0.1 }` (0 < tolerance ≤ 1):
  - collects `PhotobioreactorT1` units of each version with `_collect_draft_units`, parses each with `_parameters`,
    gets ρ and μ through the same evaluator call `hydraulics` uses (a small shared helper, not a copy), and computes
    the groups;
  - pairs units by (draft name, tag); unpaired units and units whose parameters are invalid are listed with the
    reason (`only_in_reference`, `only_in_candidate`, `invalid_parameters` with the field list), never dropped;
  - when exactly one T1 unit exists in each version and they do not pair by name, they are paired and the response
    says so (`paired_by: "single_unit"`);
  - returns per pair the groups of both sides and the comparison, plus the plain message; refuses with 422 and a
    plain reason when no pair can be formed or tolerance is out of range; 404 for an unknown project or a version
    of another project. Writes nothing.
- Hermes: view `version_similarity` in `jarvis_knowledge_read` with the same inputs.
- Frontend: in the "Versions" fold, a collapsed "Similitudine di scala" section: two selects (reference, candidate,
  defaulting to the first and the active version), a tolerance field (percent, default 10), a "Confronta" button,
  then the message and, per unit pair, a table (group, reference, candidate, ratio, preserved / not preserved with
  the reason). New call in `frontend/src/api/designProject.ts`; a static test under `frontend/tests/` added to the
  build chain; a browser walk under `e2e/`.

Out of scope (binding non-goals):
- Gas-phase and free-surface groups (Bond, Weber, Eötvös, flow-pattern maps), Dean number (no bend radius is
  declared), Péclet (no dispersion coefficient is declared), optical depth (needs a stored biomass result), units
  other than `PhotobioreactorT1`: PARK with their trigger (a unit that declares the needed inputs).
- Distance from validated evidence (item 20), storing groups, running simulations, schema changes, new
  dependencies, changing `hydraulics` results or the existing `transitional_regime` finding.

## Files likely touched

- `backend/app/modules/process_stack/similarity.py` (new), `backend/app/modules/process_stack/pbr_unit.py` (only a
  small helper returning water ρ and μ, reused by `hydraulics`)
- `backend/app/modules/workspaces/design_versions.py` (route), `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`,
  `backend/tests/test_hermes_knowledge_read_343.py` (view list)
- `backend/tests/test_similarity_regime.py` (new)
- `frontend/src/pages/DesignProject.tsx`, `frontend/src/components/design/VersionSimilarity.tsx` (new),
  `frontend/src/api/designProject.ts`, `frontend/tests/399-version-similarity.mjs` (new), `frontend/package.json`
- `e2e/design_version_similarity_walk.mjs` (new); `docs/FUTURE_IMPROVEMENTS.md` (PARK item)

## Design constraints

- Deterministic and offline; no model call. Same input gives byte-identical JSON.
- Read-only: no row or file changes.
- The Re value and regime for a unit equal what `hydraulics` reports for the same parameters without a pinned
  CFD model (one source of truth).
- No paths in responses. Numbers are rounded only for display.
- The section is reachable from `/` with visible controls (Design, a component stage, Versions fold).

## Acceptance criteria

1. A prototype unit (D = 0.05 m, v = 0.03 m/s at 293 K, Re about 1500, laminar) and a full-scale unit (D = 0.2 m,
   v = 0.5 m/s, turbulent): the comparison lists `reynolds` first as not preserved, naming both regimes.
2. Two units with identical parameters preserve every group; scaling L and v by the same factor (k_La and D
   unchanged) preserves `oxygen_removal_number` and not `aspect_ratio`.
3. Tolerance is honoured: a ratio of 1.08 is preserved at 10 % and not at 5 %.
4. Units only in one version and units with invalid parameters are listed with their reason; with no pair the
   route refuses with 422 and a plain reason.
5. Re and regime equal `hydraulics(params)` for the same parameters (test calls both).
6. The route leaves the database and data root byte-identical; a version of another project is 404.
7. `jarvis_knowledge_read(view="version_similarity")` returns the same comparison as the route.
8. In the browser, from the Versions fold with two versions holding a T1 unit each, pressing "Confronta" shows the
   message and the group table.

## Required tests

- `backend/tests/test_similarity_regime.py`: criteria 1–7 (pure function and route), offline.
- `frontend/tests/399-version-similarity.mjs`: section markup, labels and API call.
- Browser walk `e2e/design_version_similarity_walk.mjs`: criterion 8, zero console and page errors.

## Definition of done

Criteria met; focused tests, ruff, mypy ratchet, generated-file checks and the frontend build pass; CI green on
the exact head; coordinator severe review of the diff; browser walk evidence at the exact head; STATUS row merged.
