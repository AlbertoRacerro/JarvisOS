# Future Improvements — advisory engineering parking lot

Status: advisory only; no implementation, queue, priority, dependency, readiness, merge, or roadmap authority.

`docs/specs/STATUS.md` is the sole live authority for JarvisOS work state and implementation authorization. An item in this file is not `planned`, `ready`, queued, prioritized, or approved for implementation. A parked item becomes executable only after the normal definition/specification/readiness/`STATUS.md` lifecycle grants that authority.

## Purpose

Preserve concrete, independently useful observations that are discovered during implementation, semantic review, or the bounded pre-merge quality check but are genuinely outside the accepted scope. This prevents useful evidence from being lost without contaminating the current slice or turning review into speculative refactoring.

This file is not a second backlog. Do not use it to sequence work, infer dependencies, reserve identifiers, justify implementation, or delay an otherwise valid merge.

## Pre-merge classification

For every observation that might affect the merge decision, classify it before acting:

1. **FIX** — a material correctness, security, maintainability, scope, or acceptance defect inside the current accepted correctness envelope. Repair the smallest causal issue now. A material defect may not be parked to bypass a merge gate.
2. **PARK** — a concrete, independently useful improvement that is genuinely outside the current accepted scope. Record it here if preserving it has clear future value; it does not block merge once current objective gates pass.
3. **DROP** — a vague idea, cosmetic preference, speculative refactor, elegance-only thought, or duplicate of live/parked work. Do not create registry noise.

After objective exact-head gates pass and no FIX item remains, the bounded semantic quality check should stop: PARK worthwhile out-of-scope improvements, DROP low-value ideas, and merge rather than chase perfection.

## Entry rules

Before adding an entry:

- deduplicate against this file and live `docs/specs/STATUS.md` / accepted specs;
- verify the observation against fresh enough repository evidence;
- do not assign priority, queue position, dependency semantics, readiness, or implementation authority;
- do not manufacture a dedicated PR solely to preserve a low-value note;
- prefer carrying a worthwhile entry only in an already-authorized bounded docs/reconciliation mutation.

Each entry must contain:

- stable short ID/title;
- origin: spec/PR/exact head or master context;
- concrete observation;
- why it is outside the accepted current scope;
- expected benefit or risk reduced;
- likely affected files/components when known;
- optional freshness invalidators.

## Entries

### F10 — calc_v0 artifact/proposal partial-finalization — PARK

- **Origin:** fresh master `23bee946c06307ef77087ce7f3212424033fa831`; accepted spec 043 / merged PR #52.
- **Observation:** `backend/app/modules/runner/service.py` intentionally registers and commits the validated `result.json` run artifact before calling the spec-040 batch facade that creates calc-origin Parameter proposals. If that later facade call fails, `_finish_failed(...)` marks the runner job and simulation run failed while the already-registered artifact remains queryable for that exact run.
- **Disposition:** PARK / non-blocking. This is the ordering explicitly frozen by spec 043: artifact registration precedes the memory-facade call, while the all-or-nothing guarantee applies to Parameter proposal creation. Fresh evidence does not prove a current accepted-requirement violation, current in-scope bypass, regression, or material P0/P1 correctness/security defect beyond that accepted ordering.
- **Expected benefit if revisited:** a future product requirement could choose stronger finalization/visibility semantics for failed calc runs, but that would be a new contract rather than a repair of accepted 043 behavior.
- **Likely surface:** `backend/app/modules/runner/service.py`, calc-run artifact visibility, and focused `backend/tests/test_python_runner_calc_v0.py` failure fixtures.
- **Freshness invalidators:** reopen only if a concrete consumer treats failed-run artifacts as successful/authoritative output, a new accepted contract requires transactional artifact+proposal finalization, or evidence shows stale artifacts can cross an existing authority/promotion boundary.

### F12 — restart-durable or cross-process resource leases — PARK

- **Origin:** spec 145 / FOUNDATION-CONTRACTS-1 resource-lease decision on base `b623fa863b0e58739a4664f7aadad0202f3f8126`.
- **Observation:** 145 freezes `RuntimeResourceSnapshot`, `ResourceReservationRequest`, `ResourceLease` and the pure `grant_lease`/`end_lease` generation+version CAS state machine in `backend/app/modules/local_ai/resource_contracts.py`, with no SQLite table. Every local GPU dispatch currently happens inside the single backend process through `run_ai_task`; after a restart the arbiter re-observes runtime truth rather than trusting surviving rows.
- **Disposition:** PARK / non-blocking. No accepted requirement needs a lease to outlive the backend process, and no existing owner arbitrates local GPU use.
- **Expected benefit if revisited:** correct admission if L-147/H-146 evidence shows admission spanning independent processes (for example a solver or worker that allocates GPU/RAM outside the backend) or restart-surviving occupancy that runtime observation cannot see.
- **Likely surface:** a K-owned additive migration storing exactly the frozen lease fields (id, request/owner/correlation, resources, snapshot generation, state, version, granted/expires/ended timestamps, release reason), with `WHERE id=? AND state=? AND version=?` transitions and startup reconciliation against observed runtime state.
- **Freshness invalidators:** reopen only with concrete L/H evidence of cross-process GPU/RAM admission or unobservable restart-surviving occupancy.

### F13 — BLUECAD logical-design version history UX — PARK

- **Origin:** maintainer product direction, 2026-10-03; master `f46122db` after 171 reconciliation.
- **Observation:** iterative Jarvis edits should update one logical design in the left navigation, showing only its current/latest artifact there. The design needs `View history`, open/restore of earlier immutable revisions, automatic viewer switching to a newly generated revision, and a safe `Delete superseded versions` action that preserves the current and referenced revisions.
- **Disposition:** PARK; outside the accepted 168 mixed solve and 170 PBR unit contracts. No implementation authority is implied.
- **Expected benefit:** a usable revision workflow without clutter or accidental deletion of referenced designs.
- **Likely surface:** BLUECAD artifact/revision owner and workbench navigation/viewer.

### F14 — end-to-end cancellation of active AI requests — PARK

- **Origin:** maintainer product direction, 2026-10-03; master `f46122db` after 171 reconciliation.
- **Observation:** `Stop while generating` must abort local inference, terminate Relay where supported, and stop subsequent tool/action steps. It must preserve emitted transcript and provenance, report a truthful cancelled state, and prevent post-cancel workspace mutation unless an action crossed a recorded apply/commit boundary before cancellation.
- **Disposition:** PARK; outside the accepted 168 and 170 contracts. A frontend-only stop affordance would not satisfy this outcome.
- **Expected benefit:** real operator control over active model work and its downstream actions.
- **Likely surface:** Sidecar UI, AI job/execution spine, Relay/local provider adapters, action loop and apply ledger.

### F15 — Sidecar file and image ingestion after 180 — PARK

- **Origin:** maintainer product direction, 2026-10-03; master `f46122db` after 171 reconciliation.
- **Observation:** after 180, Sidecar should accept images, PDFs, papers, spreadsheets and documents for the current turn under policy and persist originals, digests, metadata, extracted representations, provenance, trust state and conversation links. Scientific papers belong in Literature/evidence; project files belong in workspace/project context. Upload never automatically verifies literature. The UI should show storage location and support inspect, reclassify, detach and delete.
- **Disposition:** PARK; outside the accepted 168 and 170 contracts, with no current implementation authority.
- **Expected benefit:** durable, inspectable context with explicit trust and ownership.
- **Likely surface:** Sidecar upload/context UI, files/knowledge/literature owners, conversation attachment records and policy enforcement.

### F16 — Studio contract edits after the scaffold — PARK

- **Origin:** spec 188 delivery, 2026-10-13; master `b1b32824`.
- **Observation:** the scaffold is generated once, at creation. When the operator later adds, renames or removes a contract variable, the `evaluate` signature and the `main` wrapper in the source are not updated, and the first sign is a failing Test. An explicit "regenerate signature" action or a contract-versus-signature diagnostic, both computed with `ast` and never executing the source, would close this.
- **Disposition:** PARK; outside the accepted 188 contract, with no current implementation authority.
- **Expected benefit:** contract edits stop failing late and for a non-obvious reason.
- **Likely surface:** `backend/app/modules/studio` (scaffold, derive), Studio Contract and Code tabs.

### F17 — Canonical Parameter edit from a separate frontend origin — PARK

- **Origin:** spec 188 browser proof, 2026-10-13; master `b1b32824`.
- **Observation:** backend CORS allows GET, POST, PUT and DELETE. The canonical Parameter edit uses PATCH, so it works when the backend serves the built frontend and fails preflight from a separate Vite dev origin. Spec 188 used PUT for its own draft save rather than widening the policy.
- **Disposition:** PARK; a CORS policy change needs its own accepted decision.
- **Expected benefit:** Engineering Data edits work in the development setup as they do when deployed.
- **Likely surface:** `backend/app/main.py` CORS configuration, or the Parameter edit route method.

### F18 — Acyclic mixed-solve summary wording — PARK

- **Origin:** spec 190 real-browser acceptance on repaired code HEAD `a4aa37013863ce2e50f09936294dc2ff70b16021`, 2026-10-14.
- **Observation:** an acyclic StudioUnit → Heater solve converged with closed balances, but its summary called it a “culture-only loop.” The wording misstates the graph shape; the calculation and detailed results were correct.
- **Disposition:** PARK; a label correction is outside the accepted 190 outcome and does not block its delivery.
- **Expected benefit:** operators can read the solve summary without inferring a recycle loop that is absent.
- **Likely surface:** Process mixed-solve result summary formatting.

### F19 — CFD field-slice plane label — PARK

- **Origin:** spec 229 operator discovery walk, 2026-10-28.
- **Observation:** every stored C1 CFD run returns its field slice with plane `symmetry_z` and normal `[0, 0, 1]`, but the slice points lie on y = 0 (spans 2.6 m in x, 0 in y, 0.023 m in z). The Design viewport followed the declared normal and drew a zero-height line. Spec 229 made the frontend project on the axis the points are flat along; no value changes.
- **Disposition:** PARK; correcting the backend plane metadata (or the patch the case samples) is a 216 backend change outside the 229 frontend scope.
- **Expected benefit:** other readers of the field payload get a plane label that matches the data.
- **Likely surface:** `backend/app/modules/bluecad/cfd_pipe/casegen.py` (`FIELD_SURFACE`, symmetry patch faces) and `field_export.py`.

### F20 — Cross-version candidate lineage after a Design fork — PARK

- **Origin:** spec 234 independent review of PR #10, 2026-11-04.
- **Observation:** a forked Design version inherits the parent version's attached BlueCAD candidate, which lives in the parent's data workspace. The fork's first feature-history regeneration therefore records `parent_candidate_id = NULL` instead of the inherited candidate, because the workspace lineage graph (`flowsheet/service.py`) only resolves edges inside one data workspace and would report a `dangling_reference`. The copied `design_component_feature_history` row still records the inherited candidate, and in-version lineage is complete.
- **Disposition:** PARK; a cross-workspace lineage edge needs a graph/authority decision outside the 234 scope.
- **Expected benefit:** candidate ancestry can be followed across Design versions.
- **Likely surface:** `backend/app/modules/workspaces/design_components.py` (`put_component_feature_history` parent selection) and the workspace graph builder in `backend/app/modules/flowsheet/service.py`.

### F21 — Slack answer confirmation durability and watch-state pruning — PARK

- **Origin:** spec 244 independent re-review of PR #41, 2026-11-05.
- **Observation:** the watcher records a Slack answer in the ledger before it queues a failed "Ricevuto" confirmation in its observation state, which is saved later in the watch loop; a crash in between loses that one confirmation (the answer itself is recorded). Answered questions also stay in `sent_questions` and `slack_cursors`, so the watch state grows by one small entry per question.
- **Disposition:** PARK; both are P2 with no authority or correctness effect on recorded answers.
- **Expected benefit:** a confirmation survives a watcher crash; the watch state stays bounded.
- **Likely surface:** `poll_slack_questions` in `scripts/relay_continuity.py` and `observe_step` in `scripts/relay_observe.py`.

### F22 — Local evaluator checkout private to the sandboxed run — PARK

- **Origin:** spec 243 independent review of PR #43, 2026-11-05.
- **Observation:** `local_eval.run` extracts the evaluator checkout under `~/src/worktrees`, which sandboxed agents can write. The host compares the checkout with the extracted archive's hashes before and after the prompt export and refuses any difference, but an agent that changes a file and restores it while the export runs is not detected. More broadly, `bench.run` and `local_eval.run` use the interpreter in `~/src/JarvisOS/backend/.venv`, which sandboxed agents can also write. The host checks therefore catch accidental or stale trees, not a deliberately adversarial agent running as the same user.
- **Disposition:** PARK; closing it needs the launcher to bind the checkout and the interpreter read-only (or outside the agents' view) for that one run, a sandbox launcher change outside the 243 scope.
- **Expected benefit:** the prompt export runs exactly the reviewed commit, with no race window.
- **Likely surface:** `op_local_eval_run` and `_run_benchmark` in `scripts/host_ops.py`; the `jarvis-sandbox` launcher.

### F23 — Host executor unit names bound to one user manager — PARK

- **Origin:** spec 262 criterion 8 planning, 2026-11-15.
- **Observation:** `scripts/host_ops.py` hard-codes the unit names `jarvisos-hostops.service`, `jarvisos-relay-watch.service` and `jarvisos-mission-owner.service`, and `systemctl --user` reaches the same user manager whatever `HOME` is set to. A second executor (a rehearsal or a proof on a temporary home) therefore cannot run under the maintainer's own user without replacing the live units; the real-environment proof has to use a separate throwaway Linux user.
- **Disposition:** PARK; one executor per host is the intended setup and the throwaway-user procedure works, so a unit-name prefix is not needed now.
- **Expected benefit:** host rehearsals without a second Linux user.
- **Likely surface:** `SERVICE_UNIT`, `UNIT_TEMPLATES` and the unit constants in `scripts/host_ops.py`.

### F24 — FreeCAD beside Jarvis (directive step 2, docking) — PARK

- **Origin:** directive L20261119070313-84a6 step 2, planned by the coordinator on 2026-11-19 after specs 326 and 327 merged.
- **Observation:** placing the FreeCAD window beside the browser and bringing it back to the front on returning to Design
  is a Windows window-management action. It cannot be proven from a Linux session, and the bridge it builds on (spec 326)
  still owes its live proof on the maintainer's FreeCAD with the add-on running. FreeCAD keeps its open documents while it
  stays open, so "same document and state" needs no Jarvis state; only window placement does.
- **Disposition:** PARK until the spec 326 live proof exists and the bridge is used in practice. Until then the documented
  manual layout is Windows Snap: the browser with `Win+Left`, FreeCAD with `Win+Right`.
- **Expected benefit:** one click in the FreeCAD panel puts FreeCAD beside Jarvis on the same monitor and in front.
- **Likely surface:** a fixed standard-library script run by the already pinned FreeCAD `python.exe` (the
  `freecad_relay.py` pattern) that restores and positions FreeCAD's main window through `user32`; one route in
  `backend/app/modules/bluecad/routes.py`; one button in `frontend/src/components/bluecad/FreecadPanel.tsx`. Needs a
  Windows execution proof and its own spec.

### F25 — Hermes view of the residual analysis — PARK

- **Origin:** spec 396 non-goal, 2026-11-30.
- **Observation:** the residual analysis (`POST .../runs/{job_id}/residual-analysis`) takes measured rows in the request and stores nothing, so Hermes has no measured dataset to point at and no stable analysis to show.
- **Disposition:** PARK until a measured-data store exists; a Hermes view then reads the stored dataset and the same pure `residual_analysis.analyse`.
- **Expected benefit:** the diagnosis ("the model misses when light is high") appears where the run is discussed, without re-pasting rows.
- **Likely surface:** a Hermes view over `backend/app/modules/process_stack/residual_analysis.py` plus the future measured-data store.

### F26 — Hermes knowledge view for CFD runs — PARK

- **Origin:** spec 394 (CFD-RUN-QUALITY-LABEL-1), out of scope there.
- **Idea:** a Hermes view of a component's CFD runs that carries each run's reliability label, checks and reasons.
- **Disposition:** PARK until the per-run `quality` label has shipped, so the view can carry it; needs its own spec.

### F27 — Hypothesis runs from parameter overrides and condition optimisation — PARK

- **Origin:** spec 397 (DISCRIMINATING-EXPERIMENT-1), 2026-12-01.
- **Observation:** the discriminating experiment ranks already-computed, succeeded runs. It cannot create a competing run from a parameter override or search for experimental conditions that maximise separation.
- **Disposition:** PARK until a measured-data store and a sweep/condition-optimisation owner exist; both capabilities are binding non-goals of spec 397 and need their own accepted contract.
- **Expected benefit:** compare explicit parameter hypotheses and propose optimized future conditions without confusing predictions from existing runs with a new simulation.
- **Likely surface:** dynamic run creation and sweep ownership, with the pure ranking in `backend/app/modules/process_stack/discriminating_experiment.py`.

### F28 — Hermes view of discriminating-experiment rankings — PARK

- **Origin:** spec 397 (DISCRIMINATING-EXPERIMENT-1), 2026-12-01.
- **Observation:** the read-only ranking is computed from selected completed runs and is not stored, so Hermes has no durable result to reference or display.
- **Disposition:** PARK until a stable analysis/result store exists; this view is outside spec 397 and needs its own accepted contract.
- **Expected benefit:** make the recommended measurement and pair separations available in the discussion of the relevant runs.
- **Likely surface:** a Hermes view over the dynamic run result/analysis owner and `backend/app/modules/process_stack/discriminating_experiment.py`.

### F29 — Scenario-envelope robustness for the version Pareto — PARK

- **Origin:** spec 398 (VERSION-PARETO-1) non-goal, 2026-12-01.
- **Observation:** the version comparison ranks each version on its latest stored KPI values only; how a variant behaves across seasons and site profiles (worst case, percentiles) is not measured.
- **Disposition:** PARK until each version can be run dynamically on several environment profiles and those runs store per-profile KPIs; needs its own spec.
- **Expected benefit:** "which variant is best" also answers "which variant stays acceptable in the worst season".
- **Likely surface:** `backend/app/modules/workspaces/version_pareto.py` (add a robust aggregate per KPI before ranking) over the environment profiles module.
### F30 — Further dimensionless groups for scale similarity — PARK

- **Origin:** spec 399 (SIMILARITY-REGIME-1), 2026-12-01.
- **Observation:** the similarity check covers only the four groups the tubular `PhotobioreactorT1` unit already defines (Reynolds, Froude, aspect ratio, oxygen removal number). Bond, Weber, Eötvös and flow-pattern maps need a gas phase or free surface; Dean needs a bend radius; Péclet needs a dispersion coefficient; optical depth needs a stored biomass result; light-dark cycling needs a mixing model. No unit declares these inputs, and other unit types are not compared.
- **Disposition:** PARK until a unit declares the needed inputs (gas phase, bend radius, dispersion coefficient, stored biomass result) or a mixing model exists; each is a binding non-goal of spec 399. Distance from validated evidence (directive item 20) needs its own contract.
- **Expected benefit:** say whether a prototype reproduces gas exchange, free-surface and mixing behaviour at full scale, not only the hydraulic regime.
- **Likely surface:** `backend/app/modules/process_stack/similarity.py` (new groups) and the "Similitudine di scala" section in the Versions fold.

### F31 — Experimental CSV datasets, non-T1 units, and metadata-less CFD runs in evidence distance — PARK

- **Origin:** spec 400 (EVIDENCE-DISTANCE-1) non-goal, 2026-12-01.
- **Observation:** `evidence_distance_for_version` only measures dimensionless-group distance between candidate `PhotobioreactorT1` units and accepted passing `case_verdicts` backed by `PhotobioreactorT1` process drafts/runs. Experimental CSV datasets, non-T1 unit types, and converged CFD runs lacking dimensionless operating-point metadata cannot be positioned in dimensionless-group space.
- **Disposition:** PARK until a measured-data CSV store exists, additional unit types expose dimensionless group evaluators, or CFD runs persist dimensionless operating-point metadata; each is a binding non-goal of spec 400 and needs its own accepted contract.
- **Expected benefit:** extend reliability scoring beyond tubular `PhotobioreactorT1` units to experimental bench datasets, CFD-only studies, and other unit models.
- **Likely surface:** `backend/app/modules/process_stack/similarity.py`, `backend/app/modules/workspaces/evidence_distance.py`, and `frontend/src/components/design/EvidenceDistance.tsx`.

### F32 — Axial spatial limiting-factor profiles within a single unit — PARK

- **Origin:** spec 401 (LIMITING-FACTOR-MAP-1) non-goal, 2026-12-01.
- **Observation:** `PhotobioreactorT1` integrates lumped 0-D unit states (`X`, `N`, `O2`, `T`, `DIC`, `Alk`), so `limiting_factors.analyse_run` diagnoses limiting factors over time per unit rather than along axial tube coordinates.
- **Disposition:** PARK until spatial/axial dynamic PBR models exist; adding spatial discretization or axial O2/light profiles is a binding non-goal of spec 401 and requires its own accepted contract.
- **Expected benefit:** locate axial O2 buildup, CO2 depletion, or shading bottlenecks along long serpentine or tubular loops.
- **Likely surface:** future spatial dynamic PBR engine, `backend/app/modules/process_stack/limiting_factors.py`, and `frontend/src/components/dynamic/RunResultsView.tsx`.

### F33 — Automatic job scheduling, overnight queue execution, and cross-machine hardware calibration — PARK

- **Origin:** spec 402 (RUNTIME-ESTIMATOR-1) non-goal, 2026-12-01.
- **Observation:** `runtime_estimator.py` predicts solver wall-clock runtime and emits a read-only `scheduling_hint` (`interactive`, `short_background`, `overnight`) from completed workspace runs on the local machine. It does not automatically enqueue or defer jobs into an overnight execution queue, nor does it calibrate predictions across differing host hardware profiles.
- **Disposition:** PARK until an overnight batch queue / job-scheduler owner and hardware-profile normalization model are accepted; both capabilities are binding non-goals of spec 402 and need their own accepted contracts.
- **Expected benefit:** defer heavy solver runs automatically to off-peak windows and normalize duration histories when projects move between workstations.
- **Likely surface:** `backend/app/modules/engineering/runtime_estimator.py`, `backend/app/modules/runner/`, and future background queue / hardware-profile owners.

### F34 — Live GitHub API PR-diff crawling and cross-repository private pack provenance — PARK

- **Origin:** spec 403 (CAPABILITY-PROVENANCE-1) non-goal, 2026-12-01.
- **Observation:** `trace_capability` inspects only the local public repository (`docs/specs/STATUS.md`, `docs/specs/*.md`, `frontend/src/`, `backend/app/modules/`, and local `git log`) deterministically offline; it does not crawl live GitHub PR diffs or trace capabilities across private pack repositories.
- **Disposition:** PARK / non-blocking. Live GitHub API PR-diff crawling and cross-repository private pack provenance are binding non-goals of spec 403 and require their own accepted contract and egress/IP-boundary design.
- **Expected benefit:** trace capabilities across remote PR diffs and separate private pack repositories without weakening the public-only offline guarantees of `trace_capability`.
- **Likely surface:** `backend/app/modules/coding/capability_provenance.py` and `backend/app/modules/agents/hermes/repo_read_tool.py`.

### F35 — Commercial catalogues, pack pipe tables, pump efficiency curves, NPSH, and automatic flowsheet snapping — PARK

- **Origin:** spec 404 (STANDARD-SIZE-OPERATING-POINT-1) non-goal, 2026-12-01.
- **Observation:** `standard_sizes.py` provides deterministic bench cards for snapping a diameter to `fluids.piping.nearest_pipe` schedules and intersecting a 3-point quadratic pump curve with a Darcy-Weisbach system curve. Commercial catalogue items with price and availability, pack-supplied size tables (such as clear plastic tubes not in `fluids` schedules), variable pump efficiency curves, NPSH cavitation checks, and automatic pipe snapping inside flowsheet runs are not included.
- **Disposition:** PARK until pack catalogue/size-table contracts and flowsheet-level pump/pipe sizing contracts are accepted; each is a binding non-goal of spec 404.
- **Expected benefit:** connect bench sizing directly to purchasable pack catalogues, cavitation margins, and automated flowsheet pipe selection.
- **Likely surface:** `backend/app/modules/process_stack/standard_sizes.py`, `backend/app/core/packs.py`, and flowsheet unit models.

### F36 — Persistent FMEA sign-off and domain-supplied catalogs — PARK

- **Origin:** spec 405 (FMEA-REGULATION-LINKS-1) binding non-goals, 2026-12-01.
- **Observation:** the first slice exposes a deterministic generic engineering checklist and read-only regulation matching; it does not persist review sign-offs or risk-priority-number tables and does not load domain-specific FMEA or regulatory catalogs from packs.
- **Disposition:** PARK / non-blocking. Persistent FMEA records and pack-supplied domain catalogs are explicitly outside spec 405 and require their own accepted contracts.
- **Expected benefit:** retain component-level review evidence and extend generic matching with approved domain-specific failure modes and regulatory libraries.
- **Likely surface:** future engineering FMEA persistence and pack/catalog owners.

### F37 — Multi-parameter global sensitivity (Sobol/Morris/FAST) and flowsheet/dynamic elasticity sweeps — PARK

- **Origin:** spec 406 (PARAMETER-ELASTICITY-SWEEP-1) binding non-goals, 2026-12-01.
- **Observation:** `elasticity_sweep.py` provides deterministic one-at-a-time log-log elasticities and explicit `×k`/`÷k` scaling summaries over the fast in-memory bench correlation cards. Multi-parameter global sensitivity methods (Sobol, Morris, FAST) and full process-flowsheet or dynamic-simulation parameter sweeps are not included.
- **Disposition:** PARK / non-blocking. Global sensitivity and flowsheet/dynamic sweeps are explicitly outside spec 406 and require their own accepted contracts, compute budgets, and artifact/study models.
- **Expected benefit:** quantify interaction effects across coupled design variables and automate sensitivity sweeps over DWSIM flowsheets and dynamic plant runs.
- **Likely surface:** `backend/app/modules/engineering/elasticity_sweep.py`, `backend/app/modules/engineering/studies.py`, and flowsheet/dynamic runner owners.

### F38 — Intra-unit axial discretization and 2D flowsheet profile charts — PARK

- **Origin:** spec 407 (FLOWSHEET-SEGMENT-PROFILES-1) binding non-goals, 2026-12-01.
- **Observation:** `segment_profiles.py` profiles quantities at flowsheet stream boundaries (ordered flow-path segments from feed to product). Sub-discretizing inside a single continuous reactor/pipe unit along its axial coordinate and rendering interactive 2D profile charts or canvas overlays on the flowsheet diagram are out of scope.
- **Disposition:** PARK / non-blocking until an intra-unit axial discretization contract and 2D profile visualization spec are accepted.
- **Expected benefit:** expose axial gradients inside continuous PBR/tubular units and plot multi-segment profiles directly on the flowsheet canvas.
- **Likely surface:** `backend/app/modules/process_stack/segment_profiles.py`, `backend/app/modules/process_stack/dynamic_engine.py`, and `frontend/src/components/process/RunResults.tsx`.

### F39 — Resizable panel layout memory across non-Design workspace surfaces — PARK

- **Origin:** spec 408 (`PUBLIC-THEME-LOADER-1`), 2026-12-01.
- **Observation:** `frontend/src/components/shell/panelWidths.ts` and `Layout.tsx` already persist desktop navigator and sidecar pixel widths per browser in `localStorage`, while dock height, per-route layout memory, and reset-all layout controls remain outside spec 408's theme-loader, text-scaling, semantic-token, and presence-slot scope.
- **Disposition:** PARK / non-blocking. Per-surface layout memory and dock/splitter persistence extensions are outside spec 408 and need their own bounded UI specification if desired.
- **Expected benefit:** remember operator-preferred split proportions per workspace surface (including analysis dock sizing) without disturbing the shared shell defaults.
- **Likely surface:** `frontend/src/components/shell/panelWidths.ts`, `frontend/src/components/shell/AnalysisDock.tsx`, and `frontend/src/components/Layout.tsx`.

### F40 — Automatic data reconciliation and custom molecular formula registries — PARK

- **Origin:** spec 409 (BALANCE-CLOSURE-1) binding non-goals, 2026-12-01.
- **Observation:** `balance_closure.py` performs deterministic read-only mass, species, elemental (using standard IUPAC molar masses for recognized process compounds), and energy closure checks, flagging unclosed results before anyone reads them. Automatic least-squares data reconciliation/adjustment of unclosed streams and user-defined molecular formula registries for arbitrary proprietary compounds are out of scope.
- **Disposition:** PARK / non-blocking until dedicated reconciliation and compound-formula registry contracts are accepted.
- **Expected benefit:** support plant data reconciliation workflows and elemental closure checks on custom proprietary compounds.
- **Likely surface:** `backend/app/modules/process_stack/balance_closure.py` and workspace compound/pack metadata.

### F41 — Global default KPI weights and first-save undo — PARK

- **Origin:** spec 410 (KPI-PREFERENCES-MEMORY-1) binding non-goals and review, 2026-12-01.
- **Observation:** KPI objectives are stored per Design project in the append-only `design_kpi_preferences` history. A new project starts with no saved set, and the very first chat save has no undo because the append-only history has no earlier revision to restore (an explicit "cleared" revision would be needed).
- **Disposition:** PARK / non-blocking until the maintainer uses per-project weights enough to show which defaults repeat across projects.
- **Expected benefit:** a new project starts ranked by the user's usual weights, and every chat change, including the first, can be undone.
- **Likely surface:** `backend/app/modules/workspaces/kpi_preferences.py`, `backend/app/modules/workspace_actions/service.py`, `frontend/src/components/design/VersionPareto.tsx`.

### F42 — Mesh setup form undo, refusal text and evidence table polish — PARK

- **Origin:** spec 478 (GENERIC-CFD-GEOMETRY-MESHING-1) second severe review of the Design Mesh node, 2026-12-10.
- **Observation:** the Mesh node has no undo for unsaved form edits (leaving the node is the only way back to the saved setup); a server setting refusal repeats the field name (`…: includedAngle: … (includedAngle)`); refusal highlights on roles and faces stay until the next save attempt; the run-evidence tables do not scroll sideways in a narrow inspector; the run evidence shows user-set bands rather than the effective bands.
- **Disposition:** PARK / non-blocking: all settings, sources, refusals and run evidence are shown and editable; these are usability refinements.
- **Expected benefit:** quicker recovery from form mistakes and cleaner refusal and evidence reading.
- **Likely surface:** `frontend/src/pages/CfdMeshPanel.tsx`, `frontend/src/pages/cfdMeshSetup.ts`, `backend/app/modules/workspaces/design_mesh.py`.

### F43 — Real-run 10x FEM comparison for structural screening — PARK

- **Origin:** spec 501 (structural screening) severe reviews, 2026-12-21.
- **Observation:** the 10x FEM cross-check compares only load cases the solver actually ran. BLUECAD v0 decks carry bore pressure only, `tube_run` exposes only end ports (box-selected surfaces), and fixed end faces restrain axial strain while the screening's `open_end` assumes zero axial stress. Genuine runs therefore report `not_evaluated`.
- **Disposition:** PARK / non-blocking: the check fails closed with its reason; nothing is misreported.
- **Expected benefit:** the back-of-envelope screening is checked against real CalculiX runs of ordinary (not neutrally buoyant) tubes.
- **Likely surface:** a bore-surface port in `backend/app/modules/bluecad/builders.py` and `mesh_adapter.py`; a pressure-only screening stress and axial-restraint matching in `backend/app/modules/bluecad/structural_screening.py`; gravity load in the FEM deck.

### F44 — Fluid-filled bend solid for generic CFD — PARK

- **Origin:** spec 506 (single-body generic CFD) non-goals.
- **Observation:** a one-part `draft_body` covers box, cylinder and sphere. There is no CAD source solid for a fluid-filled bend, and `tube_run` is a hollow tube, so a bend cannot be studied on the generic path. Whether the `bend` part kind yields a fluid-filled solid is not checked.
- **Disposition:** PARK / non-blocking: straight pipes, columns and boxes are covered; nothing is misreported.
- **Expected benefit:** flow through bends can be meshed and run like a straight empty pipe.
- **Likely surface:** a filled-bend part kind in `backend/app/modules/bluecad/spec.py` and `builders.py`.

### F45 — Separate deliberate filled bodies from placeholders — PARK

- **Origin:** spec 508 (direct creation of filled bodies) non-goals.
- **Observation:** a filled body made on purpose in Design is the same `draft_body` part as a sketch placeholder, so Gmsh meshing, promote, the slicer hand-off and the tube-bore fluid domain refuse it with "placeholders" wording. A spec-level marker would let these paths tell the two apart.
- **Disposition:** PARK / non-blocking: the generic CFD path accepts these bodies; the refusals are explicit.
- **Expected benefit:** clearer refusal wording and, if decided, use of deliberate bodies on those paths.
- **Likely surface:** `backend/app/modules/bluecad/spec.py`, `routes.py`, `mesh_adapter.py`, `cfd_pipe/domain.py`.

### F46 — Viewport drag handle for filled bodies — PARK

- **Origin:** spec 508 non-goals.
- **Observation:** the viewport placement marker handles position and plan heading only, so a filled body is placed with its numeric position and direction fields.
- **Disposition:** PARK / non-blocking: every value is editable in the inspector.
- **Expected benefit:** drag placement and full 3D rotation of filled bodies.
- **Likely surface:** `frontend/src/components/BluecadGlbViewer.tsx`, `frontend/src/pages/DesignFeatureInspector.tsx`.

### F47 — Editable Gmsh high-order and other mesh defaults for FreeCAD static FEM — PARK

- **Origin:** spec 503 real validation on FreeCAD 1.1.4 (Case B).
- **Observation:** with FreeCAD's defaults the 10 mm mesh of a 3 mm tube wall has inverted second-order elements and CalculiX refuses it. The worker now fixes `HighOrderOptimize` to `Optimization` for second-order meshes, `OptimizeStd` on, `OptimizeNetgen` off and the Gmsh threads to `solver_cpus`, and records them with each run, but neither user nor AI can change them. `MeshSizeFromCurvature` keeps FreeCAD's default and is not selectable.
- **Disposition:** PARK: spec 503 section 5 keeps other Gmsh options out of the editable list; promoting one is a contract change.
- **Expected benefit:** every native mesh setting visible and editable, as `AGENTS.md` requires for external tools.
- **Likely surface:** `backend/app/modules/bluecad/freecad_fem/settings.py`, `backend/workers/freecad_fem_worker.py`, the Design FEM section.

### F48 — Euler-Euler circulation measure and progress-event volume — PARK

- **Origin:** spec 502 (Euler-Euler bubbly flow) independent review, 2026-12-22.
- **Observation:** the mean upward liquid velocity averages only cells with positive vertical velocity, so a stagnant but noisy column can still pass a minimum-circulation band; one progress event is written per solver time step, so a long transient run writes tens of thousands of events; the mean liquid speed is a whole-domain volume average that includes the headspace (a liquid-weighted mean must be computed from the written fields, because v2412 aborts postProcess on a missing weightField).
- **Disposition:** PARK / non-blocking: the circulation band is one of several acceptance checks next to hold-up and conservation, and event volume affects storage, not correctness.
- **Expected benefit:** a circulation measure that needs net upflow in the riser and downflow elsewhere; bounded event storage for long runs.
- **Likely surface:** `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py` (`mean_upward_liquid_velocity_m_s`), `backend/app/modules/bluecad/cfd_pipe/case_runs.py` (progress emission).

### F49 — Run memory limit does not cover MPI ranks — PARK

- **Origin:** spec 502 validation runs, 2026-12-24.
- **Observation:** the run monitor sums resident memory over the tool's process session; MPI ranks leave that session, so a parallel solver run records a few MiB (the launcher) and `memory_mb` never applies to the ranks. A 16-rank `twoPhaseEulerFoam` probe held about 3 GiB resident in total.
- **Disposition:** PARK: the host is shared with other programs, so this deserves its own slice; the validation scripts check the available memory for the ranks themselves.
- **Expected benefit:** the memory limit and recorded peak describe parallel runs.
- **Likely surface:** `backend/app/modules/bluecad/registry.py` (`_session_processes`, the run monitor).

### F50 — Default surface refinement makes cells smaller than the bubbles — PARK

- **Origin:** spec 502 temperature-clamp analysis, 2026-12-24.
- **Observation:** the mesh default `surfaceLevel [2,2]` refines every wall twice; on the Case 1 column the wall cells are about 2.5 mm for 4 mm bubbles, below what an Euler-Euler model allows. In that run all written gas velocities above 1 m/s were in such wall cells holding no gas, and every temperature clamp followed a relative-velocity spike (location of the spikes themselves not observed).
- **Disposition:** PARK until the unrefined Case 3 runs show whether spikes persist without refinement.
- **Expected benefit:** the bubble advisory compares cell size with bubble diameter, and Euler-Euler meshes start without sub-bubble wall refinement.
- **Likely surface:** `backend/app/modules/bluecad/cfd_pipe/bubble_regime.py`, `snappy_settings.py`.

### F51 — Native Jarvis-styled Galaxy and System Structure graph views in Coding → Repository — PARK

- **Origin:** maintainer product direction, 2026-12-27; post-Alpha after installing `codebase-memory-mcp 0.13.0` (`CBM Lens Beta` on `http://127.0.0.1:9749`).
- **Observation:** `CBM Lens Beta` renders a dark-mode 3D Galaxy and System Structure graph of the repository, but its standalone web UI uses an external black/neon-green chrome and sends `CSP: frame-ancestors 'none'`, so it cannot be cleanly iframed inside JarvisOS. For Alpha, `Coding → Repository` exposes a lightweight `Grafo 3D ↗` link to port `9749`.
- **Disposition:** PARK (post-Alpha). Building a native Three.js/WebGL Galaxy + System Structure canvas inside JarvisOS (dark graph surface matching the JarvisOS theme, reading structured node/edge/community data from `codebase-memory-mcp` without CBM Lens's surrounding UI chrome) is outside Alpha scope and needs its own bounded spec after Alpha.
- **Expected benefit:** interactive architectural overview (Galaxy + System Structure) embedded directly in `Coding → Repository` with JarvisOS visual coherence.
- **Likely surface:** `frontend/src/pages/CodingWorkbench.tsx`, a dedicated graph canvas component, and a read-only backend adapter over the `codebase-memory-mcp` SQLite/JSON graph index.
