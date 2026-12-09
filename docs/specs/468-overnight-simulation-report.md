# 468 — Overnight simulation report

Status: ready
Depends on: none

## Goal

After starting an existing background simulation and leaving it to run, the engineer returns to a persistent report of what actually happened: completed results and their limits, or the real failure, stop or interruption. The first slice covers the existing Design CFD pipe case and Process steady and dynamic runs. It adds no future-time scheduler or new solver.

## Why

The existing runs already leave the request thread, but their evidence lives in separate screens and the Activity panel only shows recent work. A concise report on return makes a long run useful without pretending a model or solver finished when it did not.

## Removes or replaces

No solver path is deleted. This replaces the need to reconstruct an overnight outcome from Activity rows, run records and logs by hand. The runtime estimator remains advisory.

## What you will see

Avvii una simulazione dal suo schermo e puoi lasciare Jarvis mentre lavora.
Al ritorno apri Attività → Rapporti e trovi le esecuzioni concluse o interrotte.
Apri un rapporto per vedere i risultati disponibili, i parametri usati e gli errori con i link alle prove.

## Code facts checked at `d4805cef`

- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_run` queues a CFD case in an in-process executor and persists its contract and run record; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` returns state, contract, quality and measurement; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_events` returns bounded logs and residual events.
- `backend/app/modules/process_stack/solve_jobs.py::start` starts a Process steady solve; `backend/app/modules/process_stack/solve_jobs.py::status` reads its durable record and events.
- `backend/app/modules/process_stack/dynamic_jobs.py::start` queues a Process dynamic run and pins an input snapshot; `backend/app/modules/process_stack/dynamic_jobs.py::status` reads its state, and `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` reads a verified result manifest.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::recover_interrupted`, `backend/app/modules/process_stack/solve_jobs.py::recover_interrupted`, and `backend/app/modules/process_stack/dynamic_jobs.py::recover_interrupted` record interrupted work on backend restart; `backend/app/main.py::lifespan` calls them.
- `backend/app/modules/coding/activity.py::read` aggregates bounded recent work from several sources; `backend/app/modules/process_stack/dynamic_jobs.py::list_recent` reads only a limited set of dynamic records, and `frontend/src/components/ActivityPanel.tsx::ActivityControl` renders the global Attività panel.
- `backend/app/modules/engineering/runtime_estimator.py::scheduling_hint` labels estimates over 900 seconds `overnight`; it does not schedule or execute a run.

## Scope

In scope:

- Add a persistent, workspace-scoped **Rapporti** list reached from the global Attività panel. It opens for the active workspace, shows that workspace's name and allows an explicit workspace choice when none is active. The list covers the three existing background simulation kinds. Each row links to the original run and names its type, start and end times, terminal state and owning Design object. Runs still in progress are shown as in progress, never as completed.
- For a terminal run, assemble a deterministic report from that owner's existing read APIs: exact input/contract and settings where recorded, actual output and validity/quality flags, error, and availability of logs or events. Link to the original result, field, series or log view. Say explicitly when a field or log is not recorded, truncated, unreadable or inapplicable.
- Show a completion/failure/interruption notice on the next visit for runs that reached a terminal state since the last acknowledgement. Acknowledging a notice does not delete the report. The list and acknowledgement survive reload and backend restart.

Out of scope (binding non-goals):

- Future-time or recurring scheduling, waking a sleeping machine, restarting a stopped backend, automatic retries, external notifications and a universal job runner.
- FEM candidate-loop work (currently synchronous), new solver settings, AI-generated interpretation, paid model calls, fabricated validation, or a new numerical model.

## Files likely touched

Verify before implementation:

- `backend/app/modules/coding/activity.py` and its routes or a small read model beside it
- Existing CFD and Process job read APIs; no change to their execution contracts unless a concrete evidence gap requires it
- `frontend/src/components/ActivityPanel.tsx` and the run views it links to
- Focused backend and frontend tests and an `e2e/` browser walk

## Design constraints

- This is a read of existing run truth. Do not copy solver results into a second authority or make a failed/interrupted run look successful. Where an owner has no recorded settings, log or metric, say so. A report is not a scientific qualification. A shared report index may store run identifiers and acknowledgement state, but owner records remain authoritative for status, settings and results.
- Keep workspace isolation and output redaction, including secret and path scrubbing. Use each owner's existing status, digest and artifact verification; do not bypass it by reading raw files into the frontend.
- Notifications are derived from terminal run identity and acknowledged idempotently; repeated polling or restart cannot create duplicates. Preserve reports beyond Activity's recent, capped view with a bounded paginated list. Pagination must cover all indexed runs for that workspace, including more than 20 per owner and more than 50 in total, rather than inheriting the owners' default list caps. The first slice may index runs started after this feature is enabled; older runs remain accessible through their original screens.
- Backend restart currently interrupts in-process work. The report must show each owner's actual state and cause: CFD and Process steady report `interrupted`, while Process dynamic reports `failed` with `JOB_INTERRUPTED_BY_RESTART`. It must not imply automatic resumption. A sleeping or stopped host can prevent an overnight run; the product must state this near the existing start controls.
- Keep every native solver setting editable where already supported and show the exact settings/source already recorded by the run owner. This slice adds no new native solver setting. No model or external provider is called to create the report.

## Acceptance criteria

1. A CFD case, Process steady solve and Process dynamic run started through their existing visible controls each appear in Rapporti with workspace and owner links; a second workspace cannot read them.
2. A completed report shows only recorded input/settings, output, validity and evidence links. Missing or truncated data is labelled, and no inferred value appears as measured.
3. Failed, stopped and backend-interrupted runs show their owner's actual terminal state and safe error/log availability without a fabricated result; Process dynamic's restart failure is explained as interruption. A running run stays visibly running.
4. A terminal transition creates one notice on the next visit. Acknowledgement survives restart, and the report remains reachable beyond 24 hours.
5. The existing run controls and numerical paths are unchanged; `overnight` in the runtime estimate remains advice, and report creation invokes no AI or paid provider.

## Required tests

- Offline read-model tests with fake or recorded owner data for all three run types: success, failure, stop, interruption, active state, missing/truncated evidence, and cross-workspace refusal. Verify the report does not turn an absent measurement into zero or a failed run into success.
- Notice tests for terminal transition, repeated polling, acknowledgement, restart and Activity-window expiry. Verify one notice per run, workspace filtering, pagination beyond owner and Activity caps, and permanent report reachability.
- Frontend tests for Rapporti list, workspace choice, links, exact recorded settings, unavailable states and acknowledgement. Before maintainer review, walk from `/` through visible controls to all three Italian lines and the host-sleep warning near each supported start control in an isolated data root; attach browser evidence.
- Relevant lint, generated-contract, migration and document gates if their owners change; all tests offline.

## Definition of done

Coordinator review and ready registry state precede implementation (maintainer accepted 2026-12-09). Acceptance criteria, relevant tests, exact-head CI and browser walk pass before merge.
