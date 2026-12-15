# 489 — Lessons tied to the run that taught them; computation failures kept apart from results

Status: in_review
Depends on: none

## Goal

Every finished, failed or interrupted simulation run (CFD, Process steady, Process dynamic) carries one deterministic
cause class: it produced a result that can confirm or refute an idea, it failed for a computational reason (mesh,
timeout, non-convergence, interruption, internal error), the user stopped it, or the cause is not determined. An
assumption the assistant proposes from a run is stored with a checked link to that run, and it can be promoted only
while that run still holds a result: a run that failed for a computational reason cannot support or refute a lesson.

## Why

Item 2b of the maintainer's 2026-12-14 queue change (`L20261214071923-156a`): memory tied to evidence, each lesson
linked to the raw trace it came from, promoted only after a check, solver/mesh/timeout failures kept apart from a wrong
hypothesis; corrected on 2026-12-15 (`L20261214232337-98c7` §2) to build on what exists (memory promotion, flowsheet
lineage, project knowledge). The same addendum queues, at the end, "classify each failed run as wrong hypothesis or
computation failure" (§3a); the cause class is one mechanism for both, built once here. A good design idea must not be
discarded because a mesh or a timeout failed.

Literature (abstracts checked 2026-12-15; claims are the authors', not verified here): WikiTrace (arXiv 2611.14320)
links each stored insight to its source trajectory and a summary of why it succeeded or failed; FGSE (arXiv 2611.14326)
commits a lesson only after falsification and regression probes; DEC-MEM (arXiv 2612.14007) keeps hypotheses demoted
by a confounded negative outcome open for re-examination. This slice takes the link and the confound separation; the
falsification probe is a later slice.

## Removes or replaces

Nothing removed. The free-text `source_ref` of an assumption proposal that names a run is replaced by a checked
reference to the simulation report key; other `source_ref` values are unchanged.

## What you will see

- Nel resoconto delle simulazioni ogni esecuzione conclusa dice se ha prodotto un risultato o se è fallita per un
  motivo di calcolo (mesh, tempo scaduto, mancata convergenza, interruzione), con il motivo.
- Una lezione proposta da Jarvis mostra da quale esecuzione viene e si apre il suo resoconto con un clic.
- Promuovere una lezione nata da un'esecuzione fallita per motivi di calcolo viene rifiutato, con la spiegazione.

## Code facts checked at `b431953b`

- `backend/app/modules/coding/simulation_reports.py::SimulationReportDetail` exposes `state`, `validity_status`,
  `error` and `explanation` per run; `_assemble_cfd`, `_assemble_steady` and `_assemble_dynamic` derive them from the
  owner records (CFD `message` / `solver_reason` / `mesh_reason` and `residual_converged`; steady solve `status`;
  dynamic error `code`, including `JOB_INTERRUPTED_BY_RESTART`).
- `backend/app/modules/coding/simulation_reports.py::_run_key` keys a report as `<kind>:<run_id>`;
  `get_report` returns one report by workspace and key.
- `backend/app/modules/memory/models.py::MemoryProposalCreate` has a free `source_ref` and `source_ai_job_id`;
  assumption, parameter and decision proposals share it.
- `backend/app/modules/ai/execution.py` creates proposals from a model's records block through
  `backend/app/modules/memory/service.py::create_proposal`, with `source_ai_job_id` set to the AI job.
- `backend/app/modules/memory/service.py::_transition` promotes any `proposed` record to `accepted` with no evidence
  check (only parameter replacements have their own path, `promote_parameter_replacement`).
- `backend/app/modules/ai/record_capture.py::_validate_record_with_schema` accepts only the keys declared for each kind
  in `schemas/jarvis_records_v0.schema.json` (an assumption has `statement`, `scope`, `confidence`, `source_ref`,
  `notes`); capture runs only for task kinds in `backend/app/modules/ai/execution.py::RECORD_CAPTURE_TASK_KINDS`
  (`decision_support`).
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::scope_knowledge_views` lists the assistant's read views
  (`calc_runs` among them); no view lists simulation reports, so today the assistant cannot see or cite a CFD or
  Process run.
- `backend/app/modules/ai/temporal_graph_memory.py` expands retrieval over flowsheet lineage; it is not changed here.
- `frontend/src/stages/ReviewStage.tsx` lists and promotes proposals; `frontend/src/components/ActivityPanel.tsx`
  shows the simulation reports.

## Capability map entries touched

- `knowledge_read` (AI capability, wired): gains the read-only `simulation_reports` view; stays wired.
- Existing simulation report and memory proposal routes gain fields; no new route or module.

## Scope

In scope:
1. **Cause class.** A pure function in `simulation_reports.py` maps an assembled report to `cause_class` ∈
   `result | computation | user_stopped | undetermined | running`, with `cause_reason` (short Italian text from the
   existing error/explanation, scrubbed as today). `result`: finished with outputs available (CFD also converged;
   steady solve converged). `computation`: interrupted (restart), failed or stopped by the system with a mesh, solver,
   timeout, non-convergence or internal error signal, or finished without usable outputs. `user_stopped`: stopped by
   the user. `undetermined`: failed with no recognised signal; it is never shown or counted as a wrong hypothesis.
   The class is added to summary and detail and shown in `ActivityPanel` next to the state.
2. **Checked run link.** A proposal may carry `source_run` (`<kind>:<run_id>`); creation checks that the report exists in
   the proposal's workspace and stores it in `source_ref` as `simulation_run:<kind>:<run_id>`. An unknown run refuses the
   proposal with a reason. The assumption definition in `schemas/jarvis_records_v0.schema.json` gains the optional
   `source_run` key, so the records block the assistant writes accepts it.
3. **Promotion gate.** Promoting an assumption whose `source_ref` names a run re-reads that report at promotion time:
   `result` promotes; `computation`, `user_stopped`, `undetermined` or a missing report refuses with a stated reason
   ("l'esecuzione da cui viene non ha prodotto un risultato: …"). The record stays `proposed`, so it can be promoted
   later from a run that succeeds; it is never auto-rejected.
4. **The assistant can see runs.** `knowledge_read` gains a read-only `simulation_reports` view (workspace-scoped,
   bounded like `calc_runs`): per run the report key, kind, owner label, state, cause class and reason, newest first.
   No logs, no raw payloads; the existing scrubbing applies.
5. **Review view.** `ReviewStage` shows, for a proposal with a run link, the run's label, cause class and a link that
   opens its report; the refusal reason is shown inline. Copy in Italian, empty states as usual.

Out of scope (binding non-goals):
- No falsification or regression probe run (FGSE-style); a later slice, decided after this one is used.
- No model call to classify causes; the class is deterministic from owner records.
- No schema migration: the link lives in the existing `source_ref` column.
- No change to parameter or decision promotion, to `temporal_graph_memory`, or to retrieval defaults.
- No automatic rejection or deletion of any record.

## Files likely touched

- `backend/app/modules/coding/simulation_reports.py`
- `backend/app/modules/memory/models.py`, `backend/app/modules/memory/service.py`
- `schemas/jarvis_records_v0.schema.json` (assumption `source_run`)
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` (`simulation_reports` view)
- `frontend/src/api/coding.ts`, `frontend/src/api/memory.ts` (regenerated contracts where generated)
- `frontend/src/components/ActivityPanel.tsx`, `frontend/src/stages/ReviewStage.tsx`
- `backend/tests/` (cause class table, link check, promotion gate), `frontend/tests/` (copy and source patterns)

## Design constraints

- The cause class is a total function of fields the report already reads; every branch is covered by a table test.
- A computation failure never makes a lesson look refuted, and `undetermined` never counts as either outcome.
- Report text keeps today's scrubbing; no ids, SHA or file paths in the primary copy (ids only in test attributes).
- Promotion re-reads the report at promotion time; a cached class is never trusted.

## Acceptance criteria

1. Every terminal report from the three owners has a `cause_class`; the table test covers interrupted-by-restart,
   mesh failure, solver non-convergence, timeout, user stop, failed-without-signal and finished-with-outputs.
2. A proposal with an unknown or cross-workspace `source_run` is refused with a reason; a valid one stores
   `simulation_run:<kind>:<run_id>`.
3. `knowledge_read` with view `simulation_reports` returns the runs of the calling workspace only, with their cause
   class, and refuses another workspace.
4. Promoting an assumption linked to a `computation` run is refused and the record stays `proposed`; the same record
   linked to a `result` run is promoted.
5. A browser walk from `/` (clean profile) shows the cause class in the activity reports and the run link and refusal
   reason in Review.

## Required tests

- Offline table test of the cause class over fake owner records; proposal link validation (API and records block);
  the `simulation_reports` view (scope, bounds); promotion gate both ways;
  frontend `.mjs` tests for the new copy; one `e2e/` walk.

## Definition of done

Test gate green, acceptance criteria met, browser walk evidence attached, STATUS row updated.
