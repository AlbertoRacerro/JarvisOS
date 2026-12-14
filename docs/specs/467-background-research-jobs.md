# 467 — Background research jobs

Status: ready
Depends on: none

## Goal

Let a user request a bounded research brief on an engineering question, continue working while it runs, and return to its persistent status, result or error through a completion notice. This is one horizontal capability, independent of any particular engineering domain.

## Why

Research can take longer than a conversation turn. A durable, traceable brief lets the user inspect evidence and uncertainty without turning generated findings into engineering facts.

## Removes or replaces

Replaces the need to keep a research conversation open while waiting for its answer. It does not remove interactive paper search or literature ingestion: they serve existing workflows and are not durable research jobs.

## What you will see

Nella conversazione con Jarvis chiedi una ricerca e avvii il lavoro in secondo piano.
Apri Ricerche nella stessa conversazione per vedere stato, errori e rapporti precedenti.
Quando compare l'avviso di completamento, lo apri per leggere il rapporto e le sue fonti.

## Code facts checked at `d4805cef`

- `backend/app/modules/ai/thread_service.py::_turn_tools` selects paper search and PDF reading for research turns; `backend/app/modules/agents/hermes/supervisor.py::_workspace_action_tool` dispatches workspace action proposals.
- `backend/app/modules/agents/hermes/paper_search_tool.py::execute_paper_search` performs bounded public metadata searches with egress checks and reports source errors; `backend/app/modules/memory/literature_search.py::search_literature_sources` searches existing workspace literature.
- `backend/app/modules/agents/hermes/paper_pdf_tool.py::execute_paper_pdf_read` and `backend/app/modules/agents/hermes/browser_page_tool.py::execute_browser_page_read` read allowed source bodies under their respective guards; a search result alone does not prove a full-text read.
- `backend/app/modules/memory/literature_routes.py::_ingest_in_background` triggers source ingestion with FastAPI background tasks; `backend/app/modules/memory/literature_ingest.py::ingest_source` processes backed sources and `backend/app/modules/memory/literature_ingest.py::acknowledge_batch` acknowledges its batch notice.
- `backend/app/modules/memory/literature_service.py::accept_literature_entry` is an explicit acceptance path; ingestion batch notices concern flagged values, not research completion.
- `backend/app/modules/ai/execution.py::run_ai_task` is the product model execution path; `backend/app/modules/ai/execution.py::_write_ai_job` records AI jobs.
- `backend/app/modules/process_stack/dynamic_jobs.py::recover_interrupted` marks interrupted simulation jobs failed; `backend/app/main.py::lifespan` invokes startup recovery. This is a recovery example, not a research queue.
- `backend/app/modules/coding/activity.py::read` aggregates recent activity into a 24-hour, 50-row bounded panel and `frontend/src/components/ActivityPanel.tsx::ActivityControl` displays it; `backend/app/modules/project_knowledge/sim_results.py::list_simulation_result_notifications` exposes domain-specific batch notices.

## Scope

In scope:
- From the assistant conversation, explicitly submit a question to a workspace-scoped background research queue, with a durable link back to the originating conversation. A **Ricerche** control in the conversation opens a paginated, persistent workspace job list and the selected job; recent work also appears in Attività. The list remains reachable after acknowledgement or the Activity panel's 24-hour window.
- Persist queued, running, completed, failed and interrupted states, the question, result or safe error, and completion notice. Opening a notice reaches the job and its brief; acknowledge it without deleting the job. A failure remains visible with its reason.
- Produce a brief with sections: state of the art, energy, cost, maturity, who has tried it, open gap, and adjacent fields. Every displayed candidate identifies its source and evidence basis: full text, PDF pages read, abstract only, stored workspace claim, or company claim; title-only records are metadata only. Model-selected excerpts are candidates requiring review; section selection and citation IDs alone never establish support. Until support is independently established, sections remain explicitly unavailable even when they display candidates. Do not invent evidence or label an uninspected source body as read.
- Persist an evidence record for each cited source: stable source identifier or URL, locator when available, what was actually retrieved (metadata only, abstract, stored claim, page, or PDF/full text), retrieval or extraction method, and any truncation or source error. The evidence label is assigned from the retrieval record, never from the model's claim. A workspace literature entry without a retrieved source body is a **stored claim**, not an abstract. Public metadata without an abstract is **metadata only**; a retrieved abstract supports at most **abstract only**. **Full text** requires a successfully read source body, and **company claim** names the source company and its retrieved claim page.
- Reuse existing workspace literature search and, where allowed, public paper search and available source-reading/ingestion facilities. Preserve citations, source identifiers and locators where available; record source failures and coverage limits. Existing ingestion validation and acceptance rules remain its own, and research findings remain proposals.

Out of scope (binding non-goals):
- Overnight simulations, periodic Process events, scheduling recurring research, automatic promotion to accepted knowledge, and a general-purpose job platform.
- New paid research services, automatic paid research, unrestricted browsing or source access, and a new notification platform.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `backend/app/modules/ai/` and `backend/app/modules/agents/hermes/` — assistant entry and model/tool boundaries.
- `backend/app/modules/memory/` — literature reuse and research ownership.
- `backend/app/core/` and `backend/app/main.py` — persistence, migration and startup recovery.
- `backend/app/modules/coding/activity.py`, `frontend/src/components/ActivityPanel.tsx`, frontend API and tests — visible status and notice.

## Design constraints

- A user action explicitly starts each job; an assistant proposal alone cannot start it. Enqueue and return promptly; bound concurrency and work so multiple requests do not create unbounded execution. Persist state before acknowledging submission and isolate jobs by workspace.
- Persist a queued record before returning from submission. Claim it as running durably before any external search or model call; on restart, only untouched queued records may start, while every running record becomes interrupted and never replays automatically. The user may request a new job after inspecting that state. Persist terminal state and notice together or reconcile them by a unique job key; one notice per terminal job, including failure. This conservative recovery avoids duplicate execution or charges when an external call's outcome is uncertain.
- Every model call uses `run_ai_task` and creates its AI job record. Enforce existing provider, sensitivity, egress and budget gates at execution, including after restart; `auto` never executes an external provider. Defaults remain fake, paid disabled and budget zero. A background request grants no new permission or spending: paid execution requires the existing explicit authorization and budget checks, otherwise show the block as a visible error. No silent paid fallback.
- Search and source reads must also obey their existing egress and privacy guards; unavailable or blocked sources are reported, not bypassed. Do not expose secrets in status, errors, notices or results.
- The brief is advisory, with traceable citations and evidence basis per item; a model's assertion is not evidence that a source was read. Do not automatically create accepted literature entries or promote values. Show uncertainty and conflicting evidence when present. Source text and evidence records stay workspace-scoped and obey existing size, sensitivity and secret boundaries.
- Reuse the existing Activity surface and notification patterns where suitable; the existing ingestion notice is only for flagged batches, so a research completion notice needs its own durable state. Do not treat developer Relay jobs as product jobs. Follow additive migration discipline if persistence changes schema.

## Acceptance criteria

1. A user can submit a research question from the assistant and immediately continue; Ricerche in that conversation opens the workspace's persistent paginated list and each job's question, status and result or error after restart and after the Activity window expires. Attività shows recent status.
2. A completed job has the seven named sections. Each displayed candidate cites a stored evidence record with source, locator where available, retrieved scope, method, and accurate evidence-basis label; missing or truncated evidence is explicit. Metadata-only search never yields an abstract or full-text label, and neither a stored claim nor model section assignment establishes verified section support. No generated finding is silently accepted as a fact.
3. Completion or failure creates one persistent, actionable notice; opening it reaches the matching result or error and acknowledgement survives restart. Repeated recovery cannot duplicate it.
4. Restart may dispatch an untouched queued job, but turns a running job into visible interrupted state without repeating any uncertain search or model call. No job remains indefinitely running solely because its worker died.
5. Denied egress, provider, or budget and source/worker failure are visible without unauthorized calls; enabled execution uses the existing gates and AI job ledger. No paid call occurs merely because a job was queued.

## Required tests

- Offline API/service tests with fake providers and source fixtures: submit two workspace-isolated jobs, observe state transitions, inspect all seven sections, evidence records, labels, citations, missing/truncated evidence and source errors; verify metadata-only sources cannot be labelled full text and no accepted entries are created.
- Restart tests with persisted queued, running and terminal records, including interrupted external work and a crash at terminal/notice persistence; assert safe recovery, no repeated uncertain call and exactly one durable notice and acknowledgement.
- Mock provider, egress and budget denials and a paid adapter: assert no forbidden call, visible error, `run_ai_task`/AI ledger use on model work, and no paid execution without existing explicit authorization.
- Frontend tests for assistant submission, status/error, notice opening and acknowledgement. Before maintainer review, an offline AI browser walk from `/` through visible controls proves the three Italian lines, with evidence directory attached.

## Definition of done

Acceptance criteria and relevant offline tests pass; required migration and repository gates pass, and the UI browser walk supplies evidence. The coordinator completed review; the maintainer accepted it on 2026-12-09, and updates the registry as work progresses.
