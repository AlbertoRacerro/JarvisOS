# 514 — Local evidence for progress and reconciliation

Per il maintainer: La chat locale mostra il lavoro in corso e confronta i conteggi dei rapporti distinguendo le fonti e le fasi.

## Goal

Answer local status questions across the activity panel, commitment register and configured files. Distinguish observed work, proposals and recorded decisions. Check collection counts independently of the model.

## Why

An empty workspace search cannot establish absence from the computer. Equal totals need not describe the same population.

## Removes or replaces

Replace guessing progress from chat history and extrapolating totals from the first page. Reuse existing read models and private document isolation. No new index, model, background watcher or write permission.

## What you will see

Apri la chat locale e chiedi «Cosa mostra Adesso nel runtime?».
Chiedi quali materiali può leggere per un progetto, usando solo il nome del progetto.
Chiedi di confrontare i totali e controlla le fonti e le unità della risposta.

## Code facts checked at be4abbc2

- `backend/app/modules/coding/activity.py::read` supplies live activity.
- `backend/app/modules/ai/thread_service.py::_run_document_turn` scopes private turns.
- `backend/app/modules/agents/hermes/local_documents.py::read_documents` owns document access.

## Capability map entries touched

- `agents.hermes`, `ai` and existing `coding` read projections.

## Scope and design constraints

Use fresh bounded aggregates for explicit local runtime and work reporting, with no free text from logs, titles, user prompts or secrets. Keep private threads isolated and read-only. Count structured records and compare identifiers across supported collections in already authorised files. Distinguish incomplete evidence, units and overlap. Never infer absence or completion from a missing source. No general process inspection or disclosure to other routes.

Use only offline activity sources, excluding provider refreshes including quota waits. Reuse register replay without Git. Label window, current generation, overlapping counts and source gaps. Individual status needs matching evidence. Count rows separately from distinct IDs and groups, report duplicates and missing values, compare literal IDs only and require compatible domains for interpretation. Keep the existing private configuration prerequisite for the combined report.

A question about the materials or access of a named configured project must work without a path. Show a short, current directory tree for matching roots first, then let the existing reader expand one branch. No hardcoded projects, no data ingestion, no broadening of grants or workspace access. Keep ordinary engineering questions on their existing route.

## Acceptance criteria

1. Ask in Italian without a path about runtime or directive progress. The local assistant receives current activity, register coverage and folder discovery, with unavailable sources explicit.
2. A comparison can establish distinct counts, overlap and group reduction from actual identifiers, without a case-specific rule. Partial pages are distinguished from file counts.
3. Prove through clean browser entry and real local inference. Compare the answer with independent source counts.

4. Ask about a project by name from an unrelated workspace. Verify the matched directory branches on the host and show a real source in the answer. Preserve local-only isolation.

## Required tests

Offline routing, read isolation, unavailable sources, partial and malformed files, overlapping and disjoint identifiers and unrelated data.

## Definition of done

High-risk review, host evidence, exact-head CI and linked implementation PR.
