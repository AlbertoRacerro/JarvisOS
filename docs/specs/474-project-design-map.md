# 474 — Project design map: open variables, horizon-tagged constraints and couplings

Status: draft
Depends on: none

## Goal

A workspace gets a design map in its project basis: the open design variables (each with its state, its candidate
range or options and its horizon), the constraints with their reason, horizon and scope, and the couplings between
variables, constraints and KPIs. Selecting a variable shows, deterministically, every constraint, KPI and other variable
a change to it reaches, with the path. The assistant reads the same map, so it starts from the stored configuration
instead of asking for facts already decided. Edits go through the existing Project Knowledge draft and approval path.

## Why

In design conversations most sizing questions depend on many others at once; handling them request by request loses
the connections, and facts decided weeks earlier get drawn wrong. The project basis already stores requirements,
stable constraints, boundary conditions, decisions and parameters with drafts, impact preview and approval, but it has
no notion of an open design variable, no horizon or scope on a constraint, and no link saying what affects what. This
slice adds those three pieces to the existing owner rather than a new store.

## Removes or replaces

Nothing.

## What you will see

In Memory → Project Basis una scheda "Mappa" elenca le variabili di progetto aperte (per esempio un diametro o un numero di moduli) con stato, intervallo o opzioni e orizzonte, e i vincoli con motivo, orizzonte e ambito.
Selezionando una variabile vedo quali vincoli, indicatori e altre variabili cambiano se la cambio, con il percorso dei legami; posso aggiungere variabili, legami e orizzonti direttamente lì.
L'assistente in chat legge la stessa mappa e dice "dal progetto: X (deciso il giorno)" invece di richiedermelo.

## Code facts checked at `c16d4a03`

- `backend/app/modules/project_knowledge/models.py` declares `OwnerKind` (`requirement`, `decision`, `assumption`, `parameter`, `model_spec`, `requirement_applicability`), `OperationKind` and the allowed fields per owner and operation; `backend/app/modules/project_knowledge/apply.py` dispatches each approved operation to `backend/app/modules/modeling/project_knowledge_owner.py` functions that run inside the approval transaction.
- `backend/app/modules/modeling/models.py::RequirementBasisKind` already distinguishes `project_objective`, `requirement`, `acceptance_criterion`, `stable_constraint`, `boundary_condition`, `standard_regulation` and `resource_capability_constraint`; requirements carry `rationale`, decisions carry `rationale` and `basis_lifecycle_state`.
- Requirements, decisions and parameters are tables in `backend/app/core/schema.py`, extended additively in `backend/app/core/project_knowledge_schema.py`; `backend/app/core/schema.py::CURRENT_SCHEMA_MIGRATION_ID` names the current migration.
- Memory → Project Basis is the `memory-project-basis` route in `frontend/src/App.tsx`, rendered by `FinalOperatorReadSurface` with kind `project-basis`; `frontend/src/components/fusion/ProjectKnowledgePanel.tsx` drives drafts and approval from `frontend/src/api/projectKnowledge.ts`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` exposes read-only views through `_ALLOWED_VIEWS_ORDER` (for example `project_revisions`, `kpi_preferences`).
- Spec 465 (ready) adds ledger columns to `decisions` and an in-transaction approval variant; spec 473 (ready) and spec 472 (ready) define per-check and per-criterion limits that later couple to this map.

## Scope

In scope:

- **Horizon and scope on constraints and decisions.** Two nullable columns on `requirements` and on `decisions`:
  `horizon` (`prototype`, `pilot`, `plant`, `long_term`) and `scope_note` (free text, at most 500 characters, for
  example "allowed in the prototype, not in the plant"). They are allowed fields for create and update of both owners,
  appear in impact preview and approval like the existing fields, and are null for existing rows (shown as
  "horizon not set", never guessed).
- **Design variables**, a new Project Knowledge owner kind `design_variable` with create, update and retire, in a new
  table: `name`, `unit` (optional), `state` (`open`, `bounded`, `decided`), `value_min`/`value_max` or `options`
  (a list of at most 20 short strings), `horizon`, `decision_id` (required when `state` is `decided`, a decision of the
  same workspace), `notes`. Validation: finite bounds with min ≤ max; `bounded` needs bounds or options; names unique
  among live variables of a workspace.
- **Couplings**, a new owner kind `coupling` with create and retire (no update; change is retire plus create), in a new
  table: `from_kind`/`from_id` (`design_variable`), `to_kind`/`to_id` (`design_variable`, `requirement`, or `kpi` with
  `to_id` the KPI name), `effect` (`increases`, `decreases`, `changes`, `unknown`), `explanation` (required, at most
  500 characters) and `source` (`user`, `literature`, `named_tool`, `assistant_estimate`) with an optional
  `source_ref`. Referenced variables and requirements must exist, be live and belong to the workspace; a coupling to
  itself is refused; duplicates of the same from, to and effect are refused.
- **Propagation.** A pure function over the live map: from one variable, a breadth-first walk along couplings returns
  each reached node once with its shortest path (ties broken by node kind then id), its depth and the effects along
  the path; cycles are walked once. Requirements reached carry their basis kind, horizon and scope note. The result
  also lists the decisions linked to decided variables on the path.
- **Read.** A route returns the workspace map (variables, horizon-tagged requirements and decisions, couplings) and
  the propagation for a variable; the assistant read tool exposes the same two results as a new view, from the same
  functions.
- **View.** A "Mappa" tab in Memory → Project Basis: variables with state, range or options and horizon; constraints
  with basis kind, reason, horizon and scope note; selecting a variable lists what it reaches with the path. Variables,
  couplings, horizons and scope notes are created and edited in the same tab through a Project Knowledge draft with
  the existing impact preview and approval.

Out of scope (binding non-goals):

- Assistant writes to the map (proposal cards follow the spec 465 pattern in a follow-on slice).
- Quantitative propagation (sensitivities, values flowing through couplings); couplings here are qualitative links.
- Automatic coupling discovery from Process drafts, CAD or studies.
- A graph drawing; the view is a list with paths.
- Changes to the assistant prompt rules (spec 464 owns them).

## Files likely touched

- `backend/app/core/project_knowledge_schema.py`, `backend/app/core/schema.py` (migration id),
  `backend/tests/test_migration_discipline.py` (digest/baseline)
- `backend/app/modules/project_knowledge/models.py`, `backend/app/modules/project_knowledge/apply.py`,
  `backend/app/modules/project_knowledge/service.py`, `backend/app/modules/project_knowledge/routes.py`
- `backend/app/modules/modeling/project_knowledge_owner.py`, `backend/app/modules/modeling/models.py`
- New `backend/app/modules/project_knowledge/design_map.py` (map read and propagation) and its offline tests
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` (new view)
- `frontend/src/api/projectKnowledge.ts`, a new map tab component under `frontend/src/components/fusion/`, its `.mjs`
  test (added to the `build` chain)
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts

## Design constraints

- Additive schema only, with a new `CURRENT_SCHEMA_MIGRATION_ID`; no existing row is rewritten.
- Every map write is a Project Knowledge operation approved through the existing path; nothing writes the map directly.
- Propagation is deterministic and qualitative; no model output creates, changes or ranks a coupling.
- A missing horizon is shown as not set, never defaulted.
- If spec 465 merges first, its decision columns and this slice's columns go in separate migrations in merge order.

## Acceptance criteria

1. Creating, updating and retiring a design variable and creating and retiring a coupling through a Project Knowledge
   draft show in impact preview and take effect only on approval; refused inputs (bounds, decided without decision,
   unknown or retired targets, self-coupling, duplicate) give a validation error naming the field.
2. Horizon and scope note can be set on a requirement and a decision through a draft; existing rows read with both
   null.
3. For variables A, B, C, a requirement R and a KPI K with couplings A→B, B→R, A→K, B→A and C→R, the propagation from A
   returns B (depth 1), K (depth 1) and R (depth 2, path A→B→R) once each, does not return C, and terminates on the
   A↔B cycle.
4. The route and the assistant view return the same map and propagation for the same workspace.
5. Migration discipline tests pass with the new migration id and baseline.
6. From a clean browser profile at `/`, visible controls lead to Memory → Project Basis → Mappa; the walk creates a
   variable and a coupling through a draft, approves it, selects the variable and sees the reached constraint with its
   path and horizon, and records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–5, including workspace isolation and retired-node exclusion.
- Frontend `.mjs` test for the tab labels, state and horizon labels and path rendering.
- The `e2e/` browser walk for the new tab, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; the
migration is proven on a copy of a data root; a full diff review by a second qualified session (migration risk) is
addressed; the registry row is updated and the follow-ons (assistant map proposals, quantitative couplings, discovery
from Process and CAD) are reported.
