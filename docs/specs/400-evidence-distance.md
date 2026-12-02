# 400 — EVIDENCE-DISTANCE-1

Status: ready
Depends on: none

## Goal

For every tubular photobioreactor unit of a Design version, Jarvis measures its distance in dimensionless-group space
to the nearest validated case (an accepted passing case verdict) and derives a deterministic reliability band and
score, flagging regime changes and extrapolation before any number from that design is trusted.

## Why

Directive L20261127191802-5834, item 20 (distance from validated evidence: the distance, in dimensionless space, of
the current design from the nearest validated case gives a reliability score, and applies to every number, not only
to surrogates). Builds directly on spec 399 (`SIMILARITY-REGIME-1`), which introduced the pure dimensionless groups
for `PhotobioreactorT1` units, and spec 314 (`CASE-VERDICT-1`), which persists accepted passing validation verdicts.

### Reuse check (invariants 1 and 3)

- `process_stack/similarity.py::unit_groups` and `GROUP_ORDER` already compute the four SI dimensionless groups
  (`reynolds` with regime, `froude`, `aspect_ratio`, `oxygen_removal_number`) of a `PhotobioreactorT1` unit from
  CoolProp water properties. The distance calculation extends `similarity.py` directly; no second group evaluator.
- `workspaces/version_similarity.py::_groups` and `_version_workspace` already collect valid and invalid
  `PhotobioreactorT1` units for a workspace using `version_diff._collect_draft_units` and `pbr_unit._parameters`.
- `engineering/case_verdicts.py` (`case_verdicts` table) already persists `status = 'accepted'` and `verdict = 'pass'`
  records linking a validated case to its workspace and run id; `engineering/process_run_values.py::parse_process_reference`
  already parses `process:<draft_id>:<run_id>` references so we can read exact run-revision unit parameters when the
  verdict came from a process run.
- External: RMS log-ratio distance over four positive dimensionless numbers is a ten-line closed-form expression in
  standard-library `math`; no external library is needed.

## Code facts checked at `7cdb1661`

- `backend/app/modules/process_stack/similarity.py::GROUP_ORDER` is `("reynolds", "froude", "aspect_ratio", "oxygen_removal_number")`;
  `backend/app/modules/process_stack/similarity.py::unit_groups` returns `{name: {"value", "formula", "regime"}}`.
- `backend/app/modules/workspaces/version_similarity.py::_groups` returns `(groups_by_key, invalid_units)` for a workspace;
  `backend/app/modules/workspaces/version_similarity.py::_version_workspace` resolves a project's version to its `data_workspace_id` or raises 404.
- `backend/app/modules/workspaces/design_versions.py::post_design_version_similarity` is the read-only route pattern under
  `/workspaces/{project_id}/design-versions`.
- `backend/app/modules/engineering/case_verdicts.py::list_verdicts` queries `case_verdicts` (`id`, `workspace_id`, `case_id`, `run_id`, `deviation`, `verdict`, `status`).
- `backend/app/modules/engineering/process_run_values.py::parse_process_reference` parses `process:<draft_id>:<run_id>` references.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` registers `version_similarity` alongside `version_pareto` and `version_diff`.
- `frontend/src/pages/DesignProject.tsx` renders `VersionPareto` and `VersionSimilarity` inside the Versions fold.

## Scope

In scope:
- Pure distance functions added to `backend/app/modules/process_stack/similarity.py`:
  - `group_distance(reference: dict, candidate: dict) -> dict`:
    - For each group in `GROUP_ORDER` present in both dicts:
      - If both values > 0: `ratio = cand / ref`, `log_distance = abs(math.log(ratio))`.
      - If both values == 0: `ratio = 1.0`, `log_distance = 0.0`.
      - Otherwise (one is 0, the other > 0, or non-finite): `ratio = None`, `log_distance = None`, `comparable = False`.
      - `regime_changed = ref.get("regime") is not None and ref.get("regime") != cand.get("regime")`.
    - When all compared groups are comparable and at least one group is compared:
      - `rms_log_distance = math.sqrt(sum(d**2 for d in log_distances) / len(log_distances))`
      - `effective_factor = math.exp(rms_log_distance)`
      - `score = math.exp(-rms_log_distance)` (in `(0, 1]`, 1.0 for exact match).
    - When any group is uncomparable or no groups are compared:
      - `rms_log_distance = None`, `effective_factor = None`, `score = 0.0`.
    - Deterministic reliability band:
      - `"extrapolated"` if `regime_changed` or any group uncomparable or `rms_log_distance > math.log(2.0)` (factor > 2x);
      - `"near_validated"` if `not regime_changed` and `rms_log_distance <= math.log(1.25)` (factor <= 1.25x);
      - `"moderate_extrapolation"` otherwise (factor in `(1.25x, 2x]` with same regime).
    - `largest_gap_group`: the regime-changed group first (in `GROUP_ORDER`), else the uncomparable group, else the group with maximum `log_distance`.
  - `nearest_validated(candidate: dict, references: list[dict]) -> dict`:
    - Given candidate unit groups and a list of validated reference dicts (`{"case_id", "verdict_id", "workspace_name", "unit", "run_id", "deviation", "groups"}`), picks the nearest reference by `(has_uncomparable, regime_changed, rms_log_distance_or_inf, case_id, unit, verdict_id)`.
    - When `references` is empty, returns `reliability = "unvalidated"`, `score = None`, `rms_log_distance = None`, `effective_factor = None`, `nearest_case = None`, `group_distances = []`, and a plain message stating no validated cases with tubular photobioreactor units were found.
- New read-only service `backend/app/modules/workspaces/evidence_distance.py`:
  - `evidence_distance_for_version(connection, project_id: str, version_id: str | None = None) -> dict`:
    - Validates `project_id` exists (`status != 'design_version'`, else 404).
    - Resolves `version_id` (defaulting to the project's active Design version when `None`; 404 if not in project).
    - Collects candidate `PhotobioreactorT1` units via `version_similarity._groups(version_ws)`.
    - Collects validated reference units from all accepted passing rows in `case_verdicts` (`status = 'accepted' AND verdict = 'pass'`, joined with `workspaces.name`, ordered deterministically by `case_id, id`):
      - If `run_id` parses via `parse_process_reference(run_id)` and the recorded run's `draft_revision` document is readable on disk, extracts its valid `PhotobioreactorT1` units; otherwise falls back to `version_similarity._groups(verdict.workspace_id)`.
    - Evaluates `nearest_validated` for every valid candidate unit.
    - Computes `overall_reliability` as the worst band across evaluated units (`unvalidated` if no valid candidate units or no validated cases; else worst of `extrapolated` > `moderate_extrapolation` > `near_validated`) and a plain summary `message`.
    - Returns `{project_id, version_id, version_label, validated_case_count, overall_reliability, message, units, invalid_parameters}`. Writes nothing; no filesystem paths in response.
- Route `GET /workspaces/{project_id}/design-versions/evidence-distance` with optional query param `version_id: str | None = None` on `backend/app/modules/workspaces/design_versions.py`.
- Hermes: view `evidence_distance` in `jarvis_knowledge_read` (`workspace_id`, optional `version_id`) and `broker_mcp.py` schema/description, respecting existing cloud IP boundary and scrubbing.
- Frontend: in the "Versions" fold of `DesignProject.tsx`, a collapsed `"Distanza dalle prove"` (`data-evidence-distance`) section (`frontend/src/components/design/EvidenceDistance.tsx`) visible whenever the project has at least one version:
  - version select (defaulting to the active version) and `"Verifica distanza"` button (nothing fetched until clicked);
  - displays the overall reliability badge, plain message, and per-unit card showing nearest validated case, score, effective factor, and group-by-group distance table.
  - New API function `getDesignVersionEvidenceDistance` in `frontend/src/api/designProject.ts`.
  - Static test `frontend/tests/400-evidence-distance.mjs` added to `frontend/package.json` build chain.
  - Browser walk `e2e/design_evidence_distance_walk.mjs` proving reachability from `/` through visible controls.

Out of scope (binding non-goals):
- Experimental CSV datasets, non-T1 unit types, and converged CFD runs without dimensionless operating-point metadata: PARK in `docs/FUTURE_IMPROVEMENTS.md` with their trigger.
- Surrogate models, schema migrations, storing distance snapshots, running simulations, or new dependencies.

## Files likely touched

- `backend/app/modules/process_stack/similarity.py`
- `backend/app/modules/workspaces/evidence_distance.py` (new)
- `backend/app/modules/workspaces/design_versions.py`, `backend/app/modules/workspaces/module.toml`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/tests/test_hermes_knowledge_read_343.py`
- `backend/tests/test_evidence_distance.py` (new)
- `frontend/src/api/designProject.ts`, `frontend/src/components/design/EvidenceDistance.tsx` (new), `frontend/src/pages/DesignProject.tsx`, `frontend/tests/400-evidence-distance.mjs` (new), `frontend/package.json`
- `e2e/design_evidence_distance_walk.mjs` (new); `docs/FUTURE_IMPROVEMENTS.md` (PARK item); `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline; no model call, no schema migration, no new dependency.
- Same database and draft state produces byte-identical JSON.
- Only `case_verdicts` with `status = 'accepted'` AND `verdict = 'pass'` count as validated references; `recorded`, `superseded`, or `fail` verdicts are never treated as validated evidence.
- No filesystem paths in API or Hermes responses.
- UI section is reachable from `/` using visible controls only and fetches only when the user clicks `"Verifica distanza"`.

## Acceptance criteria

1. A candidate unit identical to a validated case's `PhotobioreactorT1` unit yields `rms_log_distance = 0.0`, `effective_factor = 1.0`, `score = 1.0`, `regime_changed = false`, and `reliability = "near_validated"`.
2. A candidate unit within 1.15x on each group in the same turbulent regime yields `reliability = "near_validated"`; a candidate unit at 1.6x in the same regime yields `"moderate_extrapolation"`; a candidate unit at 3.0x or with a `reynolds` regime change (`laminar` vs `turbulent`) yields `"extrapolated"` and names the regime change or largest gap group in its message.
3. When two accepted passing validated cases exist, `nearest_validated` selects the closer one deterministically; `recorded`, `superseded`, or `fail` verdicts are ignored.
4. When no accepted passing validated case with a valid `PhotobioreactorT1` unit exists, the endpoint returns 200 with `validated_case_count = 0`, `overall_reliability = "unvalidated"`, and an honest message.
5. `GET /workspaces/{project_id}/design-versions/evidence-distance` returns 404 for an unknown project or a version belonging to another project, and defaults to the active version when `version_id` is omitted.
6. `jarvis_knowledge_read(view="evidence_distance", workspace_id=...)` returns the same payload scrubbed and gated by the cloud IP boundary.
7. Clean-profile browser walk `e2e/design_evidence_distance_walk.mjs` reaches `"Distanza dalle prove"` from `/` via visible controls, clicks `"Verifica distanza"`, verifies the reliability result renders with zero console/page/HTTP errors.

## Risk

Medium (new read-only engineering metric, API route, Hermes read view, and Design Versions UI section; no migrations, no security/egress/supervisor mutation). Requires CI green on exact head, one coordinator severe diff review, and a passing exact-head clean-profile browser walk.
