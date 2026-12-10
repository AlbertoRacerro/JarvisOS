# 454 — PROCESS-PROFILES-SERVER-1

Status: in_review
Depends on: none

## Goal

The Process results screen shows the flowsheet segment profiles and worst points computed once, by the backend, from
the run's saved inputs, delivered inside the existing run results response. The browser copy of that calculation and
the now unused separate profiles route are deleted. Worst points compare only values of the same basis and unit.

## Why

Two implementations of the same engineering calculation disagree today (fallback streams, O2 key choice, ordering),
and both pick the "worst" gas point across dissolved O2 and vapor fraction as if they were one quantity. Clean-up before
the literature-case walks: one owner, a correct comparison, less code.

## Removes or replaces

- Removes the browser model, ordering, quantity extraction and worst-point selection in
  `frontend/src/components/process/RunResults.tsx` (roughly lines 262–416 at `9c912d2e`; the net figure is measured in
  the PR, rendering is adapted, not removed).
- Removes the `/runs/{run_id}/profiles` route and `getRunProfiles`: after this spec no screen or tool calls them (the
  assistant calls `segment_profiles.run_profiles` directly).
- Replaces both with a `profiles` field in the existing run results response.

## What you will see

- In Design → Process, dopo un run, la sezione "Profili lungo il flowsheet" sotto i risultati, nello stesso caricamento
  dei risultati del run.
- La stessa tabella (segmento, corrente, da → a, gas/O2, pH, T, P); i "punti peggiori" confrontano solo valori dello
  stesso tipo (per il gas: O2 disciolto e frazione di vapore separati).
- Dove un valore manca vedi il motivo; i valori sono calcolati dagli input salvati del run.

## Code facts checked at `9c912d2e`

- `backend/app/modules/process_stack/draft.py::run_results` builds the results view of one run against its own revision.
- `backend/app/modules/process_stack/segment_profiles.py::build_segment_profiles` recomputes ordering, per-segment
  quantities and worst points from a run and its revision document on each call (not persisted).
- `backend/app/modules/process_stack/segment_profiles.py::run_profiles` is called by
  `backend/app/modules/agents/hermes/knowledge_read_tool.py` and by
  `backend/app/modules/process_stack/draft_routes.py::run_profiles`.
- `frontend/src/api/processDraft.ts::getRunProfiles` has no screen caller.
- `frontend/src/components/process/RunResults.tsx::buildClientSegmentProfiles` and
  `frontend/src/components/process/RunResults.tsx::FlowsheetProfilesSection` recompute ordering and worst points.

## Scope

In scope:
- `draft.run_results` adds `profiles` from `build_segment_profiles(run, document)`.
- Worst points group by basis and unit: gas reports one worst point per basis present; temperature and pressure compare
  only values with one unit, otherwise the worst point is unavailable with a reason.
- The profiles section renders `view.profiles`: segments, worst points, `has_recycle`, and each unavailable reason; an
  empty or unsolved run shows the backend's reason instead of hiding the section.
- Delete the client calculation, the profiles route and `getRunProfiles`; regenerate frontend contracts.

Out of scope (binding non-goals):
- Persisting or versioning the projection (it stays computed from saved inputs).
- Other result sections, the native DWSIM editor, the Dynamic stage.

## Design constraints

- One request: profiles arrive with the results view of the same run, so they can never belong to another run.
- Keep the markup hooks `results-profiles`, `results-profiles-worst`, `results-profiles-table`, `data-profile-prop`
  and the stream/unit selection links.
- The assistant tool keeps its output shape apart from the per-basis gas worst point.

## Acceptance criteria

1. No profile ordering or worst-point calculation remains in the frontend; the profiles route and helper are gone.
2. Backend tests: a run mixing dissolved O2 and vapor fraction yields separate gas worst points; mixed units for T or P
   yield an unavailable worst point with a reason; a recycle run and an unsolved run carry the expected reasons.
3. The results response of run A never carries profiles of run B (test with two runs on one draft).
4. Browser walk: open two runs in turn and check the three "What you will see" lines on each.

## Required tests

- Extend `backend/tests/test_flowsheet_segment_profiles_407.py` for criteria 2 and 3.
- Update `frontend/tests/407-flowsheet-segment-profiles.mjs` for the removed client code and the rendered reasons.
- Browser walk from `e2e/` over Design → Process results.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, spec status updated.
