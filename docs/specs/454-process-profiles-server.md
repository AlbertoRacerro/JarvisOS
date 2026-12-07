# 454 — PROCESS-PROFILES-SERVER-1

Status: draft
Depends on: none

## Goal

The Process results screen shows the flowsheet segment profiles and worst points that the backend already computes for
the saved run, instead of recomputing them in the browser. One owner for the calculation; the unused API helper gets
its caller.

## Why

Two implementations of the same engineering calculation can disagree (recycle ordering, unavailable values), and only
the backend one is tied to the run's saved revision and read by the assistant. Clean-up before the literature-case walks:
delete the superseded copy, connect the useful route.

## Removes or replaces

- Removes the browser stream ordering and worst-point selection in `RunResults.tsx` (about 150 lines).
- Replaces them with the existing backend route; `getRunProfiles` stops being dead code.

## What you will see

- In Design → Process, dopo un run, la sezione "Profili lungo il flowsheet" sotto i risultati.
- Stessa tabella di prima (segmento, corrente, da → a, gas/O2, pH, T, P) e gli stessi quattro "punti peggiori".
- I valori ora arrivano dal calcolo salvato del run: dove un valore manca, vedi il motivo invece di "non calcolato".

## Code facts checked at `9c912d2e`

- `backend/app/modules/process_stack/segment_profiles.py::build_segment_profiles` orders streams and computes gas/O2,
  pH, temperature, pressure per segment and the worst points for a persisted run.
- `backend/app/modules/process_stack/draft_routes.py::run_profiles` serves it at `/runs/{run_id}/profiles`.
- `frontend/src/api/processDraft.ts::getRunProfiles` calls that route; no screen calls it.
- `frontend/src/components/process/RunResults.tsx::buildClientSegmentProfiles` and
  `frontend/src/components/process/RunResults.tsx::FlowsheetProfilesSection` recompute ordering and worst points in the
  browser from the results view.
- `frontend/src/stages/ProcessDraftEditor.tsx::ProcessDraftEditor` fetches `getRunResults` for the viewed run.

## Scope

In scope:
- Fetch the profiles for the viewed run next to the results and pass them to the profiles section.
- Render the server `segments`, `worst_points` and `has_recycle`; show each unavailable value's `reason`.
- Delete the browser ordering and worst-point code.

Out of scope (binding non-goals):
- Any change to the backend calculation or route.
- Other result sections, the native DWSIM editor, the Dynamic stage.

## Design constraints

- Keep the section's markup hooks (`results-profiles`, `results-profiles-worst`, `results-profiles-table`,
  `data-profile-prop`) and its stream/unit selection links.
- A failed or absent profiles fetch hides the section; it never shows stale profiles of another run.

## Acceptance criteria

1. No profile ordering or worst-point calculation remains in the frontend.
2. The rendered segments and worst points equal the route response for a run with a recycle and for one with an
   unavailable quantity.
3. Switching the viewed run shows that run's profiles only.

## Required tests

- Update `frontend/tests/407-flowsheet-segment-profiles.mjs` to assert the screen uses `getRunProfiles` and no longer
  contains the client calculation.
- Existing `backend/tests/test_flowsheet_segment_profiles_407.py` stays green.
- Browser walk over Design → Process results checking the three "What you will see" lines.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, spec status updated.
