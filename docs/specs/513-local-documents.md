# 513 — Local document exploration in chat

Per il maintainer: La chat locale cerca e legge i documenti del computer e indica i file su cui basa la risposta.

## Goal

Let the operator ask about existing documents on the workstation, including mounted drives, without copying files into a project or sending them to an external service.

## Why

The repository and pack reader cannot reach other project directories. Quoting a report in chat is no proof that the assistant inspected the underlying files.

## Removes or replaces

Removes the need to manually attach each local source. Keeps the existing attachment and repository features for their own consumers.

## What you will see

Apri una conversazione nella chat locale e scrivi «File locali, quali cartelle puoi leggere?».
Chiedi di cercare un documento o indica il percorso e chiedi un riepilogo con le fonti.
Continua nella stessa conversazione per approfondire i file. Aprine una nuova per il web o le modifiche.

## Code facts checked at 8a651ebf

- `backend/app/modules/agents/hermes/repo_read_tool.py::dispatch_repo_read_tool` handles public and pack scopes.
- `backend/app/modules/ai/thread_service.py::_run_work_turn` installs the tools for a work turn.
- `backend/app/modules/ai/thread_attachments.py::extract_file` extracts office documents and PDF text.

## Capability map entries touched

- `agents.hermes` and `ai` remain wired through chat. No new endpoint.

## Scope

Read-only local chat with operator-named folders, listing, filename and content search, bounded reads with source references. Plain text, code, structured text, PDF text, DOCX and XLSX. No shell, writes, ingestion, OCR, background scan, cloud route or wider desktop integration.

## Design constraints

Off without private server configuration. Use the existing broker and a distinct chat grant. Respect actual local compute routing, isolate document conversations from web, external consults and mutation tools across turns. Treat file contents as untrusted. Keep paths relative in results. Exclude credentials, secret-like content, traversal, links, nonregular files and system areas. Bound work and report partial results. Support offsets past attachment limits in structured text. Do not log document arguments or project private thread texts into shared retrieval. Check this at both indexing and retrieval.

## Acceptance criteria

1. An ordinary local chat request naming a configured location or using the explicit file phrase can discover, search and read files, including large structured reports in slices. Follow-ups still work.
2. Missing or mismatched grants and nonlocal callers cannot access documents. A document cannot trigger a write or network request through chat tools.
3. Prove from the normal browser entry with real local inference and files from both native and mounted locations. Verify tool use and answers against independent file evidence.

## Required tests

Offline containment, secret filtering, limits, route and tool isolation, discovery, search, reading and follow-up. Existing repository reads and attachments still work.

## Definition of done

High-risk review, real host proof, exact-head CI and implementation PR recorded.
