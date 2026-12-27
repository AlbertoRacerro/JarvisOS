# 515 — Local job progress and result discovery

Per il maintainer: La chat locale trova i risultati dei lavori per nome e distingue l’avanzamento osservato dallo stato del processo.

## Goal

Answer work status and result questions without requiring a path. Link the current activity snapshot to declared outputs and let the existing reader open the relevant reports.

## Why

Relay records inputs and execution state. An independent producer can leave a report without a job record. A file alone cannot prove that a process is alive or succeeded.

## Removes or replaces

Replace guessing paths from chat history and repeating broad folder searches with producer declarations and operator mappings. Reuse the private reader and existing activity snapshot. No new service, process scan or index.

## What you will see

Apri Jarvis e chiedi «Quali lavori sono in corso e dove sono i risultati?».
Chiedi il risultato di un’analisi per nome, senza dare il percorso.
Chiedi «E adesso?» per rileggere i dati aggiornati.

## Code facts checked at f2ca2774

- `backend/app/modules/coding/activity.py::local_evidence` reads local activity without quota refresh.
- `backend/app/modules/agents/hermes/local_documents.py::read_documents` owns the bounded reader.
- `backend/app/modules/ai/thread_service.py::_run_document_turn` supplies private context.
- `scripts/relay_jobs.py::start` records job state and inputs.

## Capability map entries touched

Existing coding, agents.hermes and ai read surfaces.

## Scope and design constraints

Keep local document isolation and workspace boundaries. Surface bounded job references, progress where available and declared output locations. Permit optional output declarations on compute jobs without changing admission or execution. Support operator associations for standalone work and count valid complete JSONL records on demand. No arbitrary commands, logs, raw job labels, credentials, undisclosed absolute paths, new grants, file writes from chat or changes to supervisor state. Only use configured aliases, safe descriptor-relative checks and the established reader. Distinguish missing, partial and unverified evidence. A declaration is a locator, not proof of authorship.

## Acceptance criteria

1. A status question shows current registered work and available progress, scoped native result references and declared local outputs. Older records still work.
2. A named external report is discoverable without a path. Follow-up reads current counts. A missing report or incomplete record does not establish completion.
3. Prove through clean browser entry with real local inference. Compare the answer with the source files and demonstrate the same mechanism on independent data.

## Required tests

Offline coverage of intent, scoping, output declarations, missing or unsafe paths, partial records, fresh progress, and no provider refresh or writes.

## Definition of done

High-risk review, host evidence, exact-head CI and linked implementation PR.
