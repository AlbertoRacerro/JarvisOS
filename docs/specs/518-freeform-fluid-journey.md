# 518 — Freeform Fluid journey from a part

Status: ready
Depends on: 478, 491, 506, 509
Per il maintainer: dal pezzo disegnato avvii una prova di flusso, ne segui il calcolo e confronti due risultati sul modello.

## Goal

Make Design → Modello 3D → Fluido one usable path from a new user-authored part or an existing freeform result: edit the supported mesh, flow and post-process settings, start one checked mesh then one flow run, follow it, and compare two finished generic runs on the part. This is the stage definition for `req-6972f01d`.

## Why

Spec 509 delivered one generic 3D field on the part; Specs 478/491 still require separate Mesh and Physics starts. The pipe Results journey offers editing and comparison but cannot represent generic runs. A single operator path must preserve the separate scientific evidence and honest validity labels.

## Removes or replaces

Replace the freeform redirect from pipe `FluidSetup` to separate Mesh/Physics work and the single-run generic Results selection with one coordinated entry and comparison. Reuse the existing panels, APIs, field renderer, evidence and run stores; do not copy the pipe comparison contract.

## What you will see

1. In Modello 3D → Fluido, apri un pezzo nuovo o una prova esistente, modifichi mesh, flusso e tolleranza suggerita, poi avvii la prova una volta.
2. Nello stesso spazio segui mesh e solutore, residui, tempo e arresto; il tempo rimasto compare appena il calcolo ha dati sufficienti.
3. Finita la prova, il risultato si apre accanto a quello di partenza (o a un'altra prova che scegli): vedi i campi affiancati sul pezzo, con scala comune, compatibilità, avvisi e accesso a impostazioni e registri.

## Code facts checked at `3da6d87c`

- `frontend/src/pages/DesignProject.tsx::DesignProject` mounts `CfdMeshPanel` on Mesh, `CfdGenericFlowPanel` on Physics, pipe `FluidSetup` on Results, and passes generic runs to `DesignPartView`.
- `frontend/src/pages/DesignPartView.tsx::DesignPartView` selects and paints one finished generic field; its two-run `runs` comparison and `LiveRun` path use pipe runs.
- `frontend/src/pages/designView.ts::readDesignView` reads `node=mesh|physics|results`, the `studies` alias and Physics `run`; `designViewHref` writes the selected Physics run.
- `backend/app/modules/workspaces/design_mesh.py::start_component_mesh_run` starts from a saved current mesh setup; `backend/app/modules/workspaces/design_generic_cfd.py::start_component_generic_cfd_run` requires a saved setup referring to a finished, checked, current mesh run.
- `backend/app/modules/workspaces/design_generic_cfd.py::_setup_staleness` checks geometry, mesh setup and mesh run; `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` overlays old-run currency on read.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` defines editable solver settings including `residual_target` and `endTime`; `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::DEFERRED_SETTINGS` gives refused settings and reasons.
- `frontend/src/pages/CfdGenericFlowPanel.tsx::CfdGenericFlowPanel` already saves flow and post-process settings, polls run events, shows residuals, logs, Stop / keep-last-state and Edit & Rerun; `frontend/src/pages/CfdMeshPanel.tsx::CfdMeshPanel` exposes mapping, mesh settings, limits, bands, inside point and mesh evidence.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py` writes run records before submitting to an in-process executor; `_active` and `_keep_last` are process-local events. `request_stop` supports cooperative keep-last for running generic flow except `twoPhaseEulerFoam`; queued keep-last becomes discard. There is no mesh-then-flow sequence today.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_settled` marks an active record interrupted when its run ID is absent from this process's `_active`, including on a read; `recover_interrupted` marks every active record interrupted at startup. `backend/app/main.py::lifespan` calls that recovery on each backend startup. Neither check establishes whether another backend or a solver descendant is still running.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_admit_start` checks component records and the process-local `_active` count under a process-local lock; `request_stop` can signal only a run in that process's `_active`. The executor's `MAX_ACTIVE_GLOBAL = 1` is per process.
- `backend/app/modules/bluecad/registry.py::run_tool` starts cancellable pinned tools in new sessions; its bounded path monitors `/proc` session members and reports survivors after stop. A child that leaves the session can evade this membership check; the unbounded path kills only the original process group. Neither path persists an execution identity before `Popen` or proves descendant exit after backend death.
- `frontend/src/pages/cfdField3d.ts::convertGenericFieldValue` converts compatible field values with explicit `rho_ref`; `frontend/src/components/space3d/fluidRunLogic.ts::timeLeft` estimates from pipe residual history, not generic run telemetry.

## Capability map entries touched

- `backend/app/modules/workspaces` — existing mesh/flow/post-process routes remain wired; any new guarded start route must be wired from Design and declared in the module map.
- `backend/app/modules/bluecad` — existing checked mesh, generic flow execution and 3D field export remain wired.

## Scope

In scope:
- One Fluid entry from a new part and from either selected finished generic run; show that run's exact settings and sources, then allow edit and rerun. Keep mesh face roles, inside point, native mesh values, limits and bands distinct from solver values and 3D post-process settings. For steady modes the convergence tolerance (`residual_target`) is shown among the solver settings, already filled with the schema default, which is labelled as the suggested value, and is editable; its source is shown like any other setting. `twoPhaseEulerFoam` has no such tolerance: the field is replaced by one line saying why, and neither key nor source is submitted.
- Sequence: save admitted mesh mapping/settings when changed; reuse only a finished `meshed` run with matching geometry and mesh setup digests, else start and await a checked mesh; save solver setup against that mesh; save changed post-process settings independently; start flow exactly once after server rechecks currency. A refusal stops the chain at its failed step with edits and evidence intact. Post-process-only edits use the existing resample path and do not stale the solve.
- One sequence per component at a time: a second start while one is active returns the active one (double click, retry, remount). The start request carries a client-made identity, recorded on the runs it creates, so a retry after a lost response returns those runs even if they have already ended; the same identity with different settings is refused. A deliberate new run uses a new identity, and distinct runs are never merged because their settings are equal.
- One backend at a time owns the CFD runs of a data root, through an operating-system file lock held for the life of the process and never passed to a tool (the pattern of `backend/app/modules/runner/_execution_owner.py::_lock_file`). A backend without that lock still lists and reads runs, but writes nothing under the run directories: no settling, start, stop, recovery or resampling (`repostprocess_generic_flow_run`). It says that another Jarvis is running the calculations. It may take the lock on a later start, stop or resample if it has become free. **Every** acquisition, at startup or later, runs the recovery below before anything is admitted.
- Every tool a run launches, resampling included, inherits a second lock: one lock file per run, opened by the backend and passed to the child as an open descriptor (`pass_fds` in `backend/app/modules/bluecad/registry.py`, all launch paths). The kernel holds it while any process that inherited it lives, whatever its session or process group, and releases it when the last one exits. The backend lets go only by closing its descriptor, never with `LOCK_UN`, which would free the lock for the children too. No namespace, cgroup, launch gate or stored process identity is needed. Checked on 2026-12-28 with the installed launcher: after `SIGKILL` of the parent, and also after killing the MPI launcher and its proxy, the lock stayed held until the last rank exited and was then free; the same for a `setsid` grandchild.
- Recovery looks at each unfinished run. Lock free, or no lock file (a run from before this change): mark it interrupted, as today. Lock held: a solver outlived its backend and nobody can collect its result, so stop the processes that hold the lock, wait a bounded time until it is free, then mark the run interrupted. A holder is a process other than this one whose `/proc/<pid>/fdinfo/<fd>` shows the `FLOCK` line for that lock file, read again immediately before each signal; having the file open is not enough. If the lock does not become free, the run stays shown as still running with its process numbers and keeps the one run slot. Every read by the owner, Start and Stop test the lock again: once free, the run becomes interrupted and the slot is released; Stop also repeats the signals. `_settled` never interrupts a run whose lock is held. The same test closes a live run: before writing a final state the worker closes its descriptor and checks the lock, and a descendant still holding it is stopped by the same rule. Partial files stay inspectable; an interrupted run is never a result.
- The mesh-then-flow sequence lives in the backend process and is not resumed after a restart. The requested flow and post-process values and their sources are stored on the mesh run record when the sequence starts, because a flow setup can be saved only against a finished mesh; after a restart the screen shows them, says that the flow has not started, and one click continues from the finished mesh (a new start with a new identity). Stop applies to the sequence and is serialized with the flow start: a stop that comes first prevents the flow, otherwise it stops the flow. Keep-last-state stays as it is today, for a running supported flow only; mesh, queued stages and `twoPhaseEulerFoam` have hard stop only. A kept result is user-stopped and non-converged. A late stop reports the outcome already reached. Logs and partial evidence are preserved.
- Show actual stage, elapsed time, latest residual or simulated time, logs and applicable Stop choices. Time left: for steady flow reuse `frontend/src/components/space3d/fluidRunLogic.ts::timeLeft` and `progress`; for transient flow, simulated time still to go divided by the measured rate of the last writes. Until there is enough of the run, and for mesh stages, show “sto stimando” and the elapsed time. Never present an iteration fraction as a probability of convergence.
- A run started from a shown run records that run's identity; when it finishes, Results opens with the two side by side on the part. Any two finished generic runs with 3D fields can also be chosen by hand. Show each on the same part in side-by-side views with the same camera and explicit shared colour scale for the same field and unit; keep independent sampling grids, legends, provenance and pointer values. Compare scalar observables in a table only when names, units and operating basis match. Declare compatibility (geometry digest, mesh identity/grid, solver mode, field meaning, unit conversion and post-process coverage); show incompatible or unavailable fields separately with a reason, without interpolation or a pointwise difference. Place stale, convergence, physical coverage and validation warnings beside each run's values.

Out of scope (binding non-goals):
- New solvers, geometry admission, validation claims, a new framework, a second result store, interpolation between unequal meshes or promotion of stale/non-converged results.
- Extending Spec 509's 3D export to `twoPhaseEulerFoam`; transient progress may still be shown for its supported runs.

## Slices

1. **Runs that survive nothing they should not:** owner lock, run lock, recovery, resampling under the same rules, and the start sequence with its identity and stored requested values, in the backend with its API. Also needed by pipe, light and mesh runs, whatever the screen looks like.
2. **The screen:** one Fluid entry, one start button, live progress, rerun beside the origin, comparison, deep links and the browser walk.

Each slice is one pull request; slice 2 starts from the API of slice 1.

## Files likely touched

- `frontend/src/pages/DesignProject.tsx`, `DesignPartView.tsx`, `CfdMeshPanel.tsx`, `CfdGenericFlowPanel.tsx`, `designView.ts`
- `frontend/src/pages/cfdField3d.ts`, `frontend/src/api/designProject.ts`, `frontend/tests/`, `e2e/`
- `backend/app/modules/workspaces/design_mesh.py`, `design_generic_cfd.py`, `backend/app/modules/bluecad/registry.py`, `backend/app/modules/bluecad/cfd_pipe/case_runs.py`, `backend/tests/`

## Design constraints

- Preserve existing `stage=cfd&component=…&node=mesh|physics|results`, `node=studies`, Physics `run=…`, Back/Forward, tree targets and model attachments. Deep links reach the relevant section and selected run within the Fluid journey.
- Reuse schema controls for every currently supported native mesh, flow, limit and post-process setting, including source `default`, `local_model`, `chat` or `user`, Undo and exact per-run settings, tool versions, errors, checks, coverage and logs. `residual_target` is the editable tolerance only for steady modes that support it; for `twoPhaseEulerFoam` omit both the key and the source and show the inapplicable reason; do not invent a solver tolerance for modes that lack it. Existing deferred keys remain visible with the reasons from `DEFERRED_SETTINGS` (transient/LES, rotation, porous/source zones, non-Newtonian, conjugate/radiation, expanded multiphase and multibody validation); Spec 509's two-phase 3D field export remains deferred for unsupported sampling. No AI-selectable supported setting may be hidden.
- Geometry, mesh or solver setup changes leave old runs inspectable and mark them stale; post-process-only changes affect field export currency, not solve currency. A comparison never erases these distinctions or treats a shared colour scale as validation.
- Deterministic code owns admission, run identity, stopping and validity. Existing fake-tool/offline tests and isolated real OpenFOAM proof apply; no live data root or port 8000.
- If implementation changes the SQLite schema, follow `docs/MIGRATIONS.md` additive migration and discipline checks; this contract does not require SQLite for chain coordination.

## Acceptance criteria

1. From `/` a new freeform part reaches Fluid through visible controls, and an existing generic run opens Edit settings with all supported native values and their sources; for steady modes the tolerance is prefilled with the suggested default and editable; for `twoPhaseEulerFoam` it is absent with the reason shown.
2. One action saves changed settings, reuses only a current checked mesh or makes one, then starts one flow run. Two clicks, a remount, a retry and a lost response give the same runs; an explicit later rerun gives a new one. After the backend is killed during mesh or flow and started again, no solver process of that run is left, the run reads as interrupted, a finished mesh is reused and a new start works at once. A second backend on the same data root changes no run record or run file. Refusals identify the failed step and allow repair.
3. Active mesh/flow shows truthful stage, telemetry, elapsed time, logs and Stop, including a stop at the moment the mesh ends and the keep-last limits. Time left appears once the run gives enough data; before that “sto stimando” is shown.
4. A rerun opens beside the run it came from, and any two selected freeform runs show side-by-side fields on the part with a common scale where compatible, independent values and explicit compatibility/refusal; comparable observables align by name and unit. Stale, non-converged, coverage, validation, settings and logs remain adjacent and accessible for each; either run can be edited and rerun.
5. Legacy deep links, Back/Forward and selected run work from a clean browser profile. A geometry edit visibly stales the older result; a post-process-only edit does not stale the solve.

## Required tests

- Offline with fake tools: one mesh then one flow; double start, retry, lost response and same identity with changed settings; stale or failed mesh refused; distinct deliberate rerun; a stop before, during and after the mesh-to-flow step; hard stop and keep-last limits. A second backend process on the same root reads runs, leaves every file under the run directories unchanged, refuses start, stop and resampling, and can start after the first one exits. A backend killed during meshing keeps the edited flow values for Continue.
- Recovery with real harmless processes: kill the backend while a tool runs whose descendant has called `setsid`; restart; the descendant is gone, the run is interrupted and a new run starts. A process that has the lock file open without holding the lock is never signalled. A holder that cannot be stopped keeps the slot, is reported, and frees it when it exits by itself. A backend that takes ownership late, after the first one was killed with a tool alive, recovers before it starts anything. A tool whose `setsid` child outlives it does not end as finished while the child runs. A record without a lock file is interrupted as today. Test the source snapshot and post-process-only currency.
- Frontend tests for journey state and deep links, supported setting visibility, time left, independent field selection, common scale/units and incompatibility refusals without interpolation.
- Clean-profile `e2e/` walk from `/`: create or attach a freeform part through visible controls; edit a native mesh and flow setting and the editable tolerance, prefilled with the suggested default; switch from a supported steady mode to `twoPhaseEulerFoam` and assert the UI explains that `residual_target` is inapplicable and that both the submitted and saved transient payload omit the key and its source; return to steady in the same open form and assert the prior edit and source are restored; start one sequence; observe live stage, residual, time left, logs and Stop; edit one value from the finished run, rerun and see the two side by side on the part; kill and restart the backend during a parallel flow and see the truthful state with no solver left; change geometry and see the older run stale; open each legacy deep link and inspect sources and evidence. Use an isolated data root and real installed native mesh and flow tools for execution proof, never the maintainer's live root. Record any tool limitation.

## Definition of done

Accepted contract, focused tests and gates green, severe review, exact-head CI and clean browser/real-solver proof for the implementation, then truthful registry state.
