# 474 — Project design map: open variables, horizon-tagged constraints and couplings

Status: ready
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

## Code facts checked at `c547b815`

- `backend/app/modules/project_knowledge/models.py` declares `OwnerKind` (`requirement`, `decision`, `assumption`, `parameter`, `model_spec`, `requirement_applicability`), `OperationKind`, the allowed fields per owner and operation, and refuses `create` for any owner other than `requirement` and `decision`.
- Owner kinds are also enumerated in `backend/app/modules/project_knowledge/apply.py::_OWNER_TABLES`, `backend/app/modules/project_knowledge/service.py::_owner_token` and `backend/app/modules/project_knowledge/service.py::_snapshot_owner_manifest`; a kind missing from them fails with `owner_kind_unsupported` or, on a reconciled parent, `snapshot_owner_missing`. `apply.py` resolves same-draft provisional refs (`draft:{id}:op:{n}`) and dispatches to `backend/app/modules/modeling/project_knowledge_owner.py`, whose INSERT and UPDATE column lists are hard-coded.
- `backend/app/modules/modeling/models.py::RequirementBasisKind` distinguishes `project_objective`, `requirement`, `acceptance_criterion`, `stable_constraint`, `boundary_condition`, `standard_regulation` and `resource_capability_constraint`; requirements carry `rationale`, decisions carry `rationale` and `basis_lifecycle_state`; `DecisionCreate`, `RequirementCreate` and their project update models validate those fields.
- Tables live in `backend/app/core/schema.py`, extended additively in `backend/app/core/project_knowledge_schema.py`; `CURRENT_SCHEMA_MIGRATION_ID` names the current migration; `backend/tests/test_migration_discipline.py::MIGRATION_ONLY_COLUMNS` lists columns added only by migration.
- KPIs are not rows: they are `kpi` names inside `design_kpi_preferences.objectives_json`, per design project and revision (`backend/app/modules/workspaces/kpi_preferences.py::KpiObjective`, `resolve_design_project_id`).
- Memory → Project Basis is the `memory-project-basis` route in `frontend/src/App.tsx`, rendered by `frontend/src/components/fusion/FinalOperatorReadSurface.tsx` (kind `project-basis`), which shows record groups and then one `ProjectKnowledgePanel`; there is no tab structure, and `ProjectKnowledgePanel` owns the draft state and approval calls (`frontend/src/api/projectKnowledge.ts`).
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` registers a view in `_ALLOWED_VIEWS_ORDER`, `_VIEW_ALLOWED_KEYS` and a `_VIEW_GROUPS` group; per-turn selection offers only views of the selected groups.
- Spec 465 (ready) adds decision columns and a migration on the same owner; spec 473 and spec 472 (ready) define per-check and per-criterion limits that later couple to this map.
- `backend/app/modules/project_knowledge/module.toml` exists (entrypoints `/project-knowledge`, `service.py`).

## Scope

In scope:

- **Horizon and scope on constraints and decisions.** Two nullable columns on `requirements` and on `decisions`:
  `horizon` (`Literal["prototype", "pilot", "plant", "long_term"]`) and `scope_note` (at most 500 characters, for
  example "allowed in the prototype, not in the plant"). Added by migration only (listed in `MIGRATION_ONLY_COLUMNS`),
  allowed for create and update of both owners in `project_knowledge/models.py`, validated in `DecisionCreate`,
  `RequirementCreate` and the project update models, and written by the INSERT and UPDATE lists in
  `project_knowledge_owner.py`. Existing rows read null ("horizon not set", never guessed).
- **Design variables**, owner kind `design_variable` with create, update and retire, in a new table
  `design_variables`: `id`, `workspace_id`, `name` (1–120 characters), `unit` (optional), `state` (`open`,
  `bounded`, `decided`), `value_min`/`value_max` or `options` (at most 20 strings of at most 80 characters),
  `horizon`, `decision_id`, `notes` (at most 2000 characters), `lifecycle_state` (`live`, `retired`), `created_at`,
  `updated_at` (the revision token). Refusals, each naming its field: non-finite bounds or min > max (`value_min`);
  both bounds and options (`options`); `bounded` without bounds or options (`state`); `decided` without a live
  decision of the same workspace (`decision_id`); a name equal, after trimming and case-folding, to a live variable of
  the workspace (`name`).
- **Couplings**, owner kind `coupling` with create and retire (change is retire plus create), in a new table
  `design_couplings`: `id`, `workspace_id`, `from_id` (a design variable), `to_kind` (`design_variable`,
  `requirement`, `kpi`), `to_id`, `effect` (`increases`, `decreases`, `changes`, `unknown`), `explanation` (required,
  at most 500 characters), `source` (`user`, `literature`, `named_tool`, `assistant_estimate`), `source_ref`
  (optional), `lifecycle_state`, `created_at`, `updated_at`. `from_id` and a variable or requirement `to_id` take a
  canonical id or a `draft:` ref to an earlier create in the same draft; preview validates kind, workspace, liveness
  and ordering, so a bad endpoint fails at preview, not at approval, and the stored row holds the canonical id. A KPI
  `to_id` is the trimmed, case-folded KPI name, normalised at write time; identity is per workspace, cross-project
  identity is out of scope. Refusals: unknown, retired or other-workspace endpoint (`from_id`/`to_id`), self-coupling
  (`to_id`), a live duplicate of the same from, to and effect (`effect`).
- **Owner registration.** Both kinds are added to `OwnerKind`, the create restriction in `models.py`,
  `_OWNER_TABLES`, `_owner_token`, `_snapshot_owner_manifest` (so reconciled snapshots carry them) and the TypeScript
  owner-kind union in `frontend/src/api/projectKnowledge.ts`.
- **Retire.** No cascade writes. A coupling with a retired endpoint stays stored but is excluded from the map and
  propagation and listed as dangling in the map read. The impact preview of retiring a variable or requirement lists
  the couplings it would leave dangling. Retiring a decision linked by a `decided` variable is refused
  (`decision_id`) unless the same draft updates or retires that variable.
- **Propagation.** A pure function over the live map in new `backend/app/modules/project_knowledge/design_map.py`:
  from one variable, a breadth-first walk follows couplings from `from` to `to` only, expands only variables
  (requirements and KPIs are leaves), and visits outgoing edges ordered by (`to_kind`, `to_id`, `effect`, coupling
  `id`); the first discovery of a node wins and fixes its depth and path. Each reached node is returned once with its
  depth, its path and the effect of every hop (no composed sign), plus every live coupling that reaches it from a node
  on an earlier depth (parallel effects). Requirements carry basis kind, horizon and scope note; KPI nodes absent from
  the latest KPI preferences of the workspace's design project are flagged `kpi_not_in_preferences`. The result also
  lists the decisions linked to `decided` variables on any returned path.
- **Read.** `GET /project-knowledge/workspaces/{workspace_id}/design-map` returns variables, horizon-tagged
  requirements and decisions, live couplings and dangling couplings; `.../design-map/propagation/{variable_id}`
  returns the propagation. The assistant view `design_map` is registered in `_ALLOWED_VIEWS_ORDER`,
  `_VIEW_ALLOWED_KEYS` and the `general` group (so every surface sees the stored configuration), calls the same
  functions, and is bounded to 100 variables, 200 couplings and 200 requirements or decisions with a `truncated` flag.
- **View.** `FinalOperatorReadSurface` gets a two-button switch "Record" / "Mappa" for kind `project-basis`.
  `ProjectKnowledgePanel` keeps the single draft state and gains a map mode rendered by a new
  `DesignMapView` component: variables with state, range or options and horizon; constraints with basis kind, reason,
  horizon and scope note; selecting a variable lists what it reaches with path and per-hop effects. "Nuova
  variabile", "Nuovo legame" and the horizon fields add operations to the panel's current draft, so map edits use the
  existing preview and approval controls.

Out of scope (binding non-goals):

- Assistant writes to the map (proposal cards follow the spec 465 pattern in a follow-on slice).
- Quantitative propagation (sensitivities, values flowing through couplings); couplings here are qualitative links.
- Automatic coupling discovery from Process drafts, CAD or studies.
- A graph drawing; the view is a list with paths.
- Changes to the assistant prompt rules (spec 464 owns them).

## Files likely touched

- `backend/app/core/project_knowledge_schema.py`, `backend/app/core/schema.py` (migration id),
  `backend/tests/test_migration_discipline.py` (digest, baseline, `MIGRATION_ONLY_COLUMNS`)
- `backend/app/modules/project_knowledge/models.py`, `apply.py`, `service.py`, `routes.py`, `module.toml`
  (entrypoint `design_map.py`)
- `backend/app/modules/modeling/project_knowledge_owner.py`, `backend/app/modules/modeling/models.py`
- New `backend/app/modules/project_knowledge/design_map.py` and its offline tests
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `frontend/src/api/projectKnowledge.ts`, `frontend/src/components/fusion/FinalOperatorReadSurface.tsx`,
  `frontend/src/components/fusion/ProjectKnowledgePanel.tsx`, new `frontend/src/components/fusion/DesignMapView.tsx`,
  their `.mjs` tests (a new file added to the `build` chain)
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts

## Design constraints

- Additive schema only, with a new `CURRENT_SCHEMA_MIGRATION_ID`; no existing row is rewritten.
- Every map write is a Project Knowledge operation approved through the existing path; nothing writes the map directly.
- Map writes leave requirement validations and parameter value history unchanged.
- Propagation is deterministic and qualitative; no model output creates, changes or ranks a coupling.
- A missing horizon is shown as not set, never defaulted.
- Spec 465 touches the same decision models and migration list. Whichever merges second rebases onto the first one's
  migration id and digest baseline and adds a round-trip test that sets both specs' decision fields in one draft.
- Fixtures and tests use generic names only.

## Acceptance criteria

1. A draft creating a design variable shows it in impact preview and writes it only on approval; each variable refusal
   in Scope returns a validation error naming its field.
2. A draft updating and then one retiring a design variable take effect only on approval; a stale revision token is
   refused; a retire preview lists the couplings it would leave dangling.
3. A draft creating a variable and a coupling from it (by `draft:` ref) previews without error and stores the canonical
   id; each coupling refusal in Scope fails at preview naming its field, including a cross-workspace endpoint.
4. Retiring a decision linked by a `decided` variable is refused unless the same draft updates that variable.
5. Horizon and scope note round-trip on a requirement and a decision through create and update drafts; existing rows
   read both null; an invalid horizon and a 501-character scope note are refused.
6. Update and retire of a variable work under both a working and a reconciled parent revision, and the reconciled
   snapshot manifest contains the new tables' rows.
7. For variables A, B, C, D, a requirement R and a KPI K with couplings A→B, B→R, A→K, B→A, C→R, A→D, D→R (diamond)
   and a second A→B with a different effect (parallel), the propagation from A returns B, D and K at depth 1 and R once
   at depth 2 with path A→B→R and both B→R and D→R listed as reaching couplings, B with both A→B effects, never C, and
   terminates on the A↔B cycle. A coupling to a retired variable is listed as dangling and not walked.
8. Map writes leave the workspace's requirement validation rows and parameter value history unchanged.
9. The route and the assistant view return the same map and propagation; the view is offered in the general group
   and sets `truncated` past its bounds.
10. Migration discipline tests pass with the new migration id, baseline and migration-only columns, and an existing data
    root copy opens with all prior rows intact.
11. From a clean browser profile at `/`, visible controls lead to Memory → Project Basis → "Mappa"; the walk creates a
    variable and a coupling to a requirement with "Nuova variabile" and "Nuovo legame", approves the draft, selects
    the variable and sees the requirement with its path and horizon, and records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–10, including workspace isolation.
- Frontend `.mjs` tests for the switch, the map labels, state and horizon labels and path rendering.
- The `e2e/` browser walk for criterion 11, with its evidence directory, before maintainer review.

## Definition of done

Risk is high (schema migration, new owner kinds in the approval path): acceptance criteria and offline tests pass on
the implementation head; exact-head CI and the browser walk pass; the migration is proven on a copy of a data root; a
full diff review by a second qualified session is addressed; the registry row is updated and the follow-ons
(assistant map proposals, quantitative couplings, discovery from Process and CAD) are reported.
