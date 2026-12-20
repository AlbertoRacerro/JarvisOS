# 492 — FreeCAD Named-Parameter Spreadsheet Read and Write (`FREECAD-PARAMS-1`)

Status: ready
Depends on: none
Per il maintainer: legge e modifica i parametri nominati del foglio di calcolo di una parte in FreeCAD da schermo e chat, ricostruendo il modello in modo controllato.

## Goal

Extend the existing hash-pinned FreeCAD bridge (`freecad_bridge.py`, `freecad_relay.py`, `bluecad/routes.py`) so Jarvis—from the Design → CAD FreeCAD panel and from ordinary assistant turns—can list `Spreadsheet::Sheet` objects in an open FreeCAD document, read all aliased named parameters (alias, cell address, raw expression, evaluated value, unit), preview and apply bounded edits to named aliases with explicit FreeCAD `doc.recompute()`, staleness checks, automatic rollback on recompute or write failure, and audit logging.

## Why

Directive `L20261220080156-42df` item 4c and `L20261210100849-533c` Lane C item 2 establish the clean boundary between hand-modelled CAD parts and Jarvis: hand-modelled parts stay in FreeCAD; Jarvis (UI, AI, Process, screening) reads and writes only a named-parameter spreadsheet (`Spreadsheet::Sheet`) in the FreeCAD document through the existing Spec 326/361 bridge, and FreeCAD rebuilds the part. Today `freecad_bridge.py` only edits single raw object properties (`edit_object`) without `Spreadsheet::Sheet` alias enumeration, batch/named parameter updates, or recompute verification, and no ordinary-turn Hermes tool reaches it.

## Removes or replaces

Nothing is deleted. Existing Spec 326/361 single-property inspection/editing (`get_objects`, `get_object`, `edit_object`) and Spec 327 STEP/FCStd file reference upload remain intact.

## What you will see

1. In Design → CAD → FreeCAD scegli un documento aperto e il suo foglio parametri (`Spreadsheet`), vedendo tutti i parametri nominati con formula, valore calcolato e unità.
2. Modifichi uno o più parametri (oppure lo fa l'assistente dalla chat con etichetta "chat"), controlli l'anteprima prima/dopo, applichi e FreeCAD ricalcola la parte; se il ricalcolo fallisce il foglio torna allo stato precedente.
3. Ogni modifica resta registrata nello storico con valori prima/dopo, sorgente e stato del ricalcolo.

## Code facts checked at `cd80f04c`

- `backend/app/modules/bluecad/freecad_bridge.py::FREECAD_ALLOWLIST` currently permits only `("ping", "list_documents", "get_objects", "get_object", "edit_object")`; `FreecadBridge.request` executes `backend/app/modules/bluecad/freecad_relay.py` via the SHA-256-pinned `JARVISOS_FREECAD_PYTHON_PATH` runtime with the `0600` token from `JARVISOS_FREECAD_MCP_TOKEN_FILE`.
- `backend/app/modules/bluecad/freecad_relay.py::_TEMPLATES` holds the five fixed loopback MCP scripts sent to `127.0.0.1:39280/mcp` with a `_EDIT_WINDOW_S = 30.0` expiry guard, `FREECAD_STALE_PREVIEW` check, and rollback reporting (`mutation_outcome` in `{"applied", "rolled_back", "unchanged", "unknown"}`).
- `backend/app/modules/bluecad/routes.py::freecad_status_endpoint`, `freecad_documents_endpoint`, `freecad_objects_endpoint`, `freecad_edit_preview_endpoint`, and `freecad_edit_apply_endpoint` expose the Spec 326/361 routes under `/workspaces/{workspace_id}/bluecad/freecad/*` and log edits via `_log_freecad_edit`.
- `frontend/src/components/bluecad/FreecadPanel.tsx::FreecadPanel` renders FreeCAD connection status, document/object selectors, property preview/apply controls, and `.FCStd` reference upload inside `frontend/src/components/bluecad/BluecadWorkbench.tsx`.
- `backend/app/modules/agents/hermes/broker_mcp.py::_BLUECAD_READ_TOOL`, `backend/app/modules/agents/hermes/supervisor.py::HERMES_TOOL_ALLOWLIST`, `backend/app/modules/agents/hermes/worker_shim.py`, `backend/app/modules/agents/hermes/tool_disclosure.py::_TOOL_TO_AREA`, and `backend/app/modules/agents/hermes/provenance.py` govern ordinary-turn Hermes tool availability; no FreeCAD bridge tool is currently wired.

## Capability map entries touched

- `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets`: new, `wired` (called by `FreecadPanel.tsx` and `jarvis_freecad_params_read`).
- `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets/{sheet}/parameters`: new, `wired` (called by `FreecadPanel.tsx` and `jarvis_freecad_params_read`).
- `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview`: new, `wired` (called by `FreecadPanel.tsx` and `jarvis_freecad_params_act`).
- `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply`: new, `wired` (called by `FreecadPanel.tsx` and `jarvis_freecad_params_act`).
- `backend/app/modules/agents/hermes/freecad_params_tool.py`: new, `wired` (`jarvis_freecad_params_read` and `jarvis_freecad_params_act` exposed in ordinary assistant turns).

## Scope

In scope:
- **Bridge allowlist & relay scripts (`freecad_relay.py`, `freecad_bridge.py`):**
  - Add three fixed, allowlisted, non-arbitrary-code methods to `FREECAD_ALLOWLIST` and `_TEMPLATES`:
    1. `list_spreadsheets` (`doc_name`): returns `[{"Name", "Label", "TypeId", "alias_count"}]` for all `Spreadsheet::Sheet` objects in `doc_name`.
    2. `get_spreadsheet_params` (`doc_name`, `sheet_name`): enumerates all aliased cells in the `Spreadsheet::Sheet` (`alias`, `cell`, `expression`, `value`, `unit`, `read_only`, `recompute_error`). Cells without aliases are never exposed or writable.
    3. `set_spreadsheet_params` (`doc_name`, `sheet_name`, `edits`, `expires_at`): validates every alias exists on the sheet, verifies `time.time() <= expires_at` (`FREECAD_EDIT_EXPIRED`), checks every alias's current `expression` matches `expected_expression` (`FREECAD_STALE_PREVIEW`), snapshots prior expressions, writes each new expression via `sheet.set(alias, expr)` (rejecting formula-injection / non-literal control characters and preserving declared unit compatibility), runs `doc.recompute()`, and inspects `doc.Objects` / `sheet.State` for recompute errors (`Invalid` / `Error`). If any write or recompute fails, restores all prior expressions, re-runs `doc.recompute()`, and reports `mutation_outcome` (`"rolled_back"` or `"unknown"` with `FREECAD_ROLLBACK_FAILED`).
  - **Editable native settings & source attribution (`AGENTS.md` External engineering tools):** every named parameter alias in the chosen `Spreadsheet::Sheet` is readable and editable with the exact same validation contract for both UI (`source="user"`) and chat (`source="chat"`). No hidden AI-only parameter or expression bypass. Deferred native Spreadsheet features (creating/deleting cells or aliases, editing non-aliased cells, arbitrary Python macros, cross-document links, automatic STEP re-export) are explicitly refused for both user and AI.
- **Backend API routes (`backend/app/modules/bluecad/routes.py`):**
  - `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets`
  - `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets/{sheet}/parameters`
  - `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview`: validates `doc`, `sheet`, and `edits` (`list[{alias, expression}]`, bounded length `1..50`) against live sheet state; returns before/after preview (`old_expression`, `old_value`, `unit`, `new_expression`, `snapshot_digest`).
  - `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply`: requires `expected_expressions` (or `snapshot_digest` + per-alias `old_expression`) from preview, `source` in `{"user", "chat"}`, re-validates live state fail-closed (`FREECAD_STALE_PREVIEW` on drift), calls `set_spreadsheet_params`, logs the event in the workspace event ledger (`FreecadSpreadsheetParamsApplied` with before/after values, source, recompute status, and `mutation_outcome`), and returns the read-back post-recompute values and recompute diagnostics.
- **Ordinary-turn Hermes tools (`backend/app/modules/agents/hermes/freecad_params_tool.py`):**
  - `jarvis_freecad_params_read` (`op` in `{"status", "list_documents", "list_spreadsheets", "get_parameters"}`).
  - `jarvis_freecad_params_act` (`op` in `{"preview", "apply"}`, forcing `source="chat"` and requiring `expected_expressions` on `apply`, using the exact same validation and rollback path as the UI).
  - Wired in `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py` (`bluecad` family), and `provenance.py`.
- **Frontend UI (`frontend/src/components/bluecad/FreecadPanel.tsx` & `frontend/src/api/client.ts`):**
  - Add a "Parametri nominati (Spreadsheet)" section inside `FreecadPanel.tsx`: document & spreadsheet selector, table of all aliased parameters (alias, cell, current expression, evaluated value, unit, editable input), Preview diff before/after, Apply & Recompute button, explicit error/rollback banner, and post-recompute read-back.
  - Clean-profile Playwright browser walk `e2e/freecad_params_walk.mjs` (using the documented stubbed/fake bridge in isolated test mode to verify UI reachability and preview/apply/rollback controls from `/`).

Out of scope (binding non-goals):
- Creating or deleting FreeCAD documents, bodies, sketches, or spreadsheet aliases; editing unaliased cells.
- Synchronizing build123d code with hand-modelled FreeCAD features (explicitly excluded by `533c` Lane C item 2).
- FreeCAD FEM workbench integration, FreeCAD skin/stylesheet, and Qt desktop host app (separate Lane C specs).
- Storing or modifying `.FCStd` files directly on disk without FreeCAD's recompute engine.

## Files likely touched

- `backend/app/modules/bluecad/freecad_relay.py`
- `backend/app/modules/bluecad/freecad_bridge.py`
- `backend/app/modules/bluecad/routes.py`
- `backend/app/modules/agents/hermes/freecad_params_tool.py` (new)
- `backend/app/modules/agents/hermes/broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, `provenance.py`
- `frontend/src/api/client.ts` and `frontend/src/api/generated/*`
- `frontend/src/components/bluecad/FreecadPanel.tsx`
- `backend/tests/test_492_freecad_params.py` (new)
- `frontend/tests/freecad_params_ui.test.mjs` (new) and `frontend/package.json`
- `e2e/freecad_params_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Strict allowlist & zero arbitrary execution:** only fixed script templates in `freecad_relay.py::_TEMPLATES` are sent over loopback `127.0.0.1:39280/mcp` with the `0600` token and SHA-256-verified Python runtime. Identifiers (`doc_name`, `sheet_name`, `alias`) match `[A-Za-z_][A-Za-z0-9_]*` (`<= 128` chars); expressions reject control characters, newlines, and excessive length (`<= 256` chars), and preserve declared unit compatibility when an existing parameter carries a unit.
- **Fail-closed staleness & rollback:** `apply` refuses if any alias changed since preview (`FREECAD_STALE_PREVIEW`), if the confirmation window expired (`FREECAD_EDIT_EXPIRED`), or if a recompute error occurs (restoring all prior expressions and reporting `mutation_outcome` honestly; never claiming success on recompute failure).
- **Zero secrets / local path leakage:** only typed outcomes and error codes leave `freecad_bridge.py` (never raw add-on tracebacks or Windows/Linux host paths).
- **Risk: High** (external CAD bridge mutation + MCP security boundary). Requires independent cross-family full-diff review, exact-head CI green, and clean-profile browser walk before merge.

## Acceptance criteria

1. `freecad_relay.py` and `freecad_bridge.py` allowlist `list_spreadsheets`, `get_spreadsheet_params`, and `set_spreadsheet_params`, rejecting non-identifier names, unknown aliases, unit mismatches, stale previews, expired edit windows, and recompute failures with full rollback reporting.
2. The four `/workspaces/{workspace_id}/bluecad/freecad/...` spreadsheet routes validate inputs identically for UI (`user`) and chat (`chat`), log applied edits with before/after values and `mutation_outcome`, and return typed errors without leaking host paths.
3. `jarvis_freecad_params_read` and `jarvis_freecad_params_act` are wired into ordinary assistant turns (`broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, `provenance.py`) and share the exact validation contract.
4. `FreecadPanel.tsx` exposes spreadsheet selection, named-parameter table, preview diff, apply & recompute, and error/rollback feedback; `e2e/freecad_params_walk.mjs` passes from a clean browser profile at `/`.
5. `docs/MODULES.md` capability map marks all four routes and `freecad_params_tool.py` as `wired` (zero new orphans).

## Required tests

- Offline unit and API tests in `backend/tests/test_492_freecad_params.py` covering: allowlist enforcement, identifier/expression validation, unit-mismatch refusal, `list_spreadsheets` / `get_spreadsheet_params`, preview & apply happy path with recompute, `FREECAD_STALE_PREVIEW` refusal, `FREECAD_EDIT_EXPIRED` refusal, recompute-failure rollback (`rolled_back` and `FREECAD_ROLLBACK_FAILED`), no host-path leakage, and ordinary-turn `jarvis_freecad_params_read` / `jarvis_freecad_params_act`.
- Frontend `.mjs` tests in `frontend/tests/freecad_params_ui.test.mjs` wired into `frontend/package.json`.
- Clean-profile Playwright walk `e2e/freecad_params_walk.mjs`.

## Definition of done

Test gate green (`AGENTS.md`), exact-head CI green, independent high-risk cross-family full-diff review passed, clean-profile browser walk passed, `docs/MODULES.md` and `docs/specs/STATUS.md` reconciled.
