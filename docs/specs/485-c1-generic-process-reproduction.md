# 485 — C1 generic Process reproduction

Status: ready
Depends on: none

Per il maintainer: rifare un caso pubblicato con i dati estratti dall'articolo, il meteo reale e le unità di processo generiche.

## Goal

Redo the existing public C1 literature acceptance case as a traceable reproduction using Jarvis-extracted PDF facts, real weather for the paper's year and place, and generic Process units. A frontier model performs the first walk through the product's screens and tools. Completion requires an executed model and a comparison with an accepted, located source datum. A diagnostic walk that finds missing evidence or physics is recorded but does not close the reproduction.

## Why

The case should exercise the user's actual research and engineering workflow, including extraction and model construction. A scripted transcription and surrogate forcing cannot establish that Jarvis can reproduce the paper.

## Removes or replaces

Replace the C1 walk's pretyped fact and surrogate-weather route with PDF extraction and fetched series. Remove any existing case card actually superseded by a generic unit in the same implementation PR, including its callers and tests; do not remove a card merely because its subject resembles the case. Other cases retain their valid paths.

## What you will see

Apri la fonte in Letteratura e controlla i dati estratti dal PDF con le loro pagine.
Apri Process e costruisci il modello con unità generiche e il meteo dell'anno e del luogo dello studio.
Apri i risultati Dynamic e confronta il calcolo con il dato pubblicato, le ipotesi e i limiti.

## Code facts checked at `b39a8c4d`

- `e2e/case_walk.mjs::tomlToJson` loads pack definitions and walk input; `e2e/case_walk.mjs::runDynamicWalk` fills a fixed dynamic route from that input.
- `backend/app/modules/memory/literature_ingest.py::ingest_source` starts existing PDF ingestion; `backend/app/modules/memory/literature_ingest.py::validate_proposal` checks located proposals against page text and a bounded generic quantity vocabulary.
- `backend/app/modules/memory/literature_service.py::create_literature_entry` and `backend/app/modules/memory/literature_service.py::accept_literature_entry` own literature entries and acceptance.
- `backend/app/modules/environment/weather_fetch.py::fetch_weather_profile` fetches and stores a weather profile; `frontend/src/stages/EnvironmentPanel.tsx::EnvironmentPanel` exposes environment controls.
- `backend/app/modules/process_stack/dynamic_engine.py::prepare` resolves draft, scenario and immutable profile inputs and rejects dynamic `StudioUnit`; `backend/app/modules/process_stack/dynamic_engine.py::run` executes the dynamic model.
- `frontend/src/stages/ProcessDraftEditor.tsx::ProcessDraftEditor` exposes the Process editor; `frontend/src/pages/LiteratureKnowledge.tsx::LiteratureKnowledge` exposes literature.
- `backend/app/modules/engineering/readiness_board.py::_validate_case_entry` reads the published comparison value from case TOML; `backend/app/modules/engineering/readiness_board.py::_compare_step` chooses a usable bench run or the newest Process/dynamic output by quantity. Neither binds the comparison to a selected accepted source datum and run. `backend/app/modules/engineering/bench_cards.py::run_card` executes catalog cards.
- `backend/app/modules/agents/hermes/paper_pdf_tool.py::execute_paper_pdf_read` reads available public PDF excerpts; existing assistant tool definitions include Process and environment operations.

## Capability map entries touched

- `backend/app/modules/memory`: wired, for any needed extension of existing located PDF extraction and review.
- `backend/app/modules/process_stack`: wired, for any generic unit or input/output support actually needed by the reproduction.
- `backend/app/modules/environment`: wired, reuse fetched profile and provenance.
- `backend/app/modules/engineering`: wired, for a traceable comparison if the existing board cannot express it.
- `backend/app/modules/workspace_actions`: wired, only as needed for the same visible Process and environment operations through assistant tools.

## Scope

In scope:
- Inspect the actual paper through the authorized product workflow and determine the minimum required facts, model, forcing and output. Reuse existing ingestion, Process units, tools and comparison wherever sufficient; extend only demonstrated gaps.
- Extract required facts from the PDF through Jarvis with page locators and supporting text, including the comparison datum. For a table, retain the row and column meaning with the selected value; a number appearing on a page alone does not establish that meaning. Show missing, ambiguous or unsupported extraction for review; do not substitute coordinator-transcribed values. Bind usable facts to inputs with provenance and distinguish assumptions.
- Fetch the paper's year and place via the existing weather capability. Record provider, requested and resolved grid location, period, channels and profile provenance; bind the actual series to the scenario. Disclose resolution, conversion and coverage limitations; missing data or failed fetch is a visible blocker, never silently replaced by synthetic weather.
- Build the minimal generic Process flowsheet and calculate using supported physics. The chosen unit path must execute with the fetched profile over the required interval and produce the compared quantity. If a necessary physical operation is absent, implement only a reusable generic unit with declared inputs, units, validity range and limitations. A steady-only Studio unit cannot stand in for a dynamic unit. An unsupported operation is a diagnostic blocker, not a completed case. No case-specific card or fabricated output.
- Compare the computed quantity and published datum on a compatible basis and unit, with a justified explicit tolerance, source and limitations. The comparison resolves the accepted PDF datum and the selected current scenario/run by identity; case TOML may name a quantity but cannot provide the authoritative comparison number. Reject stale, unrelated or ambiguous runs. Missing facts, unsupported physics or incomparable output must not produce a success verdict.

Out of scope (binding non-goals):
- Other acceptance cases, general extraction or solver platforms, case-specific physics, private data in the repository, and claims that the case has already succeeded.

## Files likely touched

- `e2e/case_walk.mjs` and an appropriate new or adapted walk in `e2e/`
- `backend/app/modules/memory/literature_ingest.py`, `backend/app/modules/memory/literature_service.py`, and `frontend/src/pages/LiteratureKnowledge.tsx`
- `backend/app/modules/process_stack/`, `frontend/src/stages/ProcessDraftEditor.tsx`, and `backend/app/modules/workspace_actions/`
- `backend/app/modules/environment/weather_fetch.py`, `frontend/src/stages/EnvironmentPanel.tsx`, and `backend/app/modules/engineering/readiness_board.py` only where a demonstrated gap requires it
- Relevant backend and frontend tests and, if a card is superseded, `backend/app/modules/engineering/bench_cards.py` and its evaluator and callers

## Design constraints

- Model proposals retain existing validation, policy and promotion boundaries; product AI calls use `run_ai_task` and its job ledger. No automatic external provider execution via `auto`; retain safe defaults and existing egress, privacy and spending controls.
- Preserve PDF source identity, locator and quote, units, conditions, uncertainty and review state. A locator or extracted number must not be manufactured. Handle tables, unavailable text and unsupported quantities honestly; widen the existing extractor only where evidence requires it.
- Expose every supported native setting to both user and AI, its source, run settings, errors and logs, and allow edits and reruns. Identify any unsupported settings and reasons in implementation evidence. No hidden AI-selectable setting.
- Keep real paper content and run artifacts outside the public repository. Use synthetic fixtures offline; no private paths, paper values, organism or geometry in committed artifacts. Respect data-root isolation and no port 8000.
- The current board's declared numeric comparison and bench-first selection may not establish that the selected output and paper datum belong to this reproduction. Resolve identity, provenance, basis, zero-value tolerance and stale runs explicitly before treating its verdict as evidence.

## Acceptance criteria

1. A frontier model performs the first real-backend walk from `/` with a clean browser profile, using visible controls and product tools; the evidence identifies the model, its chosen actions and tool results, any human intervention, and actual outcomes. It is not a replay of `case_walk.mjs` with prefilled facts or model inputs. Provider authorization and budget remain governed by existing policy.
2. Required PDF facts and the comparison datum are traceable to the registered PDF and page locators, with validated or visibly flagged extraction. Assumptions are explicit, editable and separate from paper facts; missing facts block a supported comparison.
3. The scenario uses fetched real series for the study's year and place, with visible source, grid, coverage, channel and conversion provenance. Failure or unsuitable coverage is reported, not masked.
4. Generic Process units yield a reproducible computed output with run identity, settings, sources, errors and limitations from the fetched profile and required interval. If this fails, the UI and evidence name the missing operation or input, and the spec stays open. No per-case card supplies missing physics.
5. The comparison resolves the selected current run and accepted, located PDF datum, with compatible quantity, units and basis, explicit justified tolerance, deviation and scientific limits. A stale or unrelated run, TOML-only target, mismatch, missing evidence or unsupported calculation cannot be presented as an accepted reproduction; a mismatch is investigated and reported as a failed comparison.
6. Any card superseded by a generic unit is removed in the implementation PR; unrelated cards remain. The three Italian direction lines are demonstrated by the closing walk. C1 is closed as reproduced only when the comparison is supported and inside its justified acceptance band; a red diagnostic walk is retained as interim evidence.

## Required tests

- Offline synthetic PDF and fake model tests for located extraction, unsupported and ambiguous facts, validation, provenance, and no fabricated acceptance; use existing ingestion tests where possible.
- Mock weather transport for request year/place, grid, channels, provenance, coverage and failure; prove the selected profile reaches the dynamic run.
- Deterministic generic-unit and comparison tests for physical validity, units, assumptions, run identity, tolerance, failure and unsupported cases, plus relevant UI/tool tests for shared editable settings and errors.
- A real-backend browser walk on an isolated data-root copy and clean profile from `/`, reached through visible controls, with a frontier model driving the first walk and evidence for the three direction lines. Record model/tool action provenance and actual fetch, execution and comparison results. A precise blocker is interim evidence and leaves the spec open; offline mocks do not replace this proof. Do not expose private content in committed evidence.

## Definition of done

Acceptance criteria and applicable tests pass, including the real walk and risk-appropriate review and CI evidence in `AGENTS.md`; implementation status is updated by the coordinator. A blocked or mismatched result remains visible and the case stays open for diagnosis; it is never labelled reproduced merely because the walk ran.
Risk: high if the accepted-datum/run binding adds or changes SQLite state; require the full diff review and real mutation proof in that case.
