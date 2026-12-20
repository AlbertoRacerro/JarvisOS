# 492 — FreeCAD Named-Parameter Spreadsheet Read and Write (`FREECAD-PARAMS-1`)

Status: ready
Depends on: none
Per il maintainer: legge e modifica i parametri nominati del foglio di calcolo di una parte in FreeCAD da schermo e chat, ricostruendo il modello in modo controllato.

## Goal

Extend the existing hash-pinned FreeCAD bridge (`freecad_bridge.py`, `freecad_relay.py`, `bluecad/routes.py`) so Jarvis—from the Design → CAD FreeCAD panel and from ordinary assistant turns—can list `Spreadsheet::Sheet` objects in an open FreeCAD document, read all aliased named parameters (alias, cell address, raw expression, evaluated value, user-preferred unit, unit signature), preview and apply bounded edits to named aliases with explicit FreeCAD `doc.recompute()`, staleness checks, verified automatic rollback on recompute or write failure, and persisted audit history visible in the UI.

## Why

Directive `L20261220080156-42df` item 4c and `L20261210100849-533c` Lane C item 2 establish the clean boundary between hand-modelled CAD parts and Jarvis: hand-modelled parts stay in FreeCAD; Jarvis (UI, AI, Process, screening) reads and writes only a named-parameter spreadsheet (`Spreadsheet::Sheet`) in the FreeCAD document through the existing Spec 326/361 bridge, and FreeCAD rebuilds the part. Today `freecad_bridge.py` only edits single raw object properties (`edit_object`) without `Spreadsheet::Sheet` alias enumeration, batch/named parameter updates, recompute verification, or edit history, and no ordinary-turn Hermes tool reaches it.

## Removes or replaces

Nothing is deleted. Existing Spec 326/361 single-property inspection/editing (`get_objects`, `get_object`, `edit_object`) and Spec 327 STEP/FCStd file reference upload remain intact. `doc.recompute()` is placed strictly inside the `set_spreadsheet_params` template, never in `_COMMON`, preserving the existing `test_bluecad_freecad_bridge_326.py` invariant on the original five scripts.

## What you will see

1. In Design → CAD → FreeCAD scegli un documento aperto e il suo foglio parametri (`Spreadsheet`), vedendo tutti i parametri nominati con cella, formula, valore calcolato e unità.
2. Modifichi uno o più parametri (oppure lo fa l'assistente dalla chat con conferma e etichetta "chat"), controlli l'anteprima prima/dopo, applichi e FreeCAD ricalcola la parte; se il ricalcolo fallisce il foglio torna allo stato precedente verificato.
3. Ogni modifica resta registrata nello storico visibile nel pannello FreeCAD con valori prima/dopo, sorgente (`user` / `chat`), stato del ricalcolo ed eventuali errori tipizzati.

## Code facts checked at `5a0c5335`

- `backend/app/modules/bluecad/freecad_bridge.py::FREECAD_ALLOWLIST` currently permits only `("ping", "list_documents", "get_objects", "get_object", "edit_object")`; `FreecadBridge.request` validates `("doc_name", "obj_name", "property")` and executes `backend/app/modules/bluecad/freecad_relay.py` via the SHA-256-pinned `JARVISOS_FREECAD_PYTHON_PATH` runtime with the `0600` token from `JARVISOS_FREECAD_MCP_TOKEN_FILE`.
- `backend/app/modules/bluecad/freecad_relay.py::_TEMPLATES` holds the five fixed loopback MCP scripts sent to `127.0.0.1:39280/mcp` with `_EDIT_WINDOW_S = 30.0`, `expires_at` injection in `_script()`, and `_call()` lifting typed codes from `_emit(...)`.
- `backend/app/modules/bluecad/routes.py::freecad_status_endpoint`, `freecad_documents_endpoint`, `freecad_objects_endpoint`, `freecad_edit_preview_endpoint`, and `freecad_edit_apply_endpoint` expose the Spec 326/361 routes under `/workspaces/{workspace_id}/bluecad/freecad/*` and log edits via `_log_freecad_edit`.
- `frontend/src/components/bluecad/FreecadPanel.tsx::FreecadPanel` renders FreeCAD connection status, document/object selectors, property preview/apply controls, Ask-mode script list, and `.FCStd` reference upload inside `frontend/src/components/bluecad/BluecadWorkbench.tsx`; `frontend/tests/freecadPanel.test.mjs` asserts its markup.
- `backend/app/modules/ai/thread_service.py::_install_surface_grants` and `_TOOL_ACTIVITY`, plus `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/supervisor.py::HERMES_TOOL_ALLOWLIST`, `backend/app/modules/agents/hermes/worker_shim.py`, `backend/app/modules/agents/hermes/tool_disclosure.py::TOOL_AREAS` (area `cad_fem`), and `backend/app/modules/agents/hermes/provenance.py` govern ordinary-turn Hermes tool grants and disclosure.

## Capability map entries touched

- `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets`: new, `wired` (called via `frontend/src/api/client.ts` by `FreecadPanel.tsx`).
- `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets/{sheet}/parameters`: new, `wired` (called via `frontend/src/api/client.ts` by `FreecadPanel.tsx`).
- `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview`: new, `wired` (called via `frontend/src/api/client.ts` by `FreecadPanel.tsx`).
- `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply`: new, `wired` (called via `frontend/src/api/client.ts` by `FreecadPanel.tsx`).
- `GET /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history`: new, `wired` (called via `frontend/src/api/client.ts` by `FreecadPanel.tsx`).
- `backend/app/modules/agents/hermes/freecad_params_tool.py`: new, `wired` (`jarvis_freecad_params_read` and `jarvis_freecad_params_act` exposed in ordinary assistant turns via `thread_service.py` grants and invoking the shared Python service functions in `bluecad`).

## Scope

In scope:
- **Bridge allowlist & relay scripts (`freecad_relay.py`, `freecad_bridge.py`):**
  - Add three fixed, allowlisted, non-arbitrary-code methods to `FREECAD_ALLOWLIST` and `_TEMPLATES` (keeping `doc.recompute()` strictly inside `set_spreadsheet_params`, never in `_COMMON`):
    1. `list_spreadsheets` (`doc_name`): returns `[{"Name", "Label", "TypeId", "alias_count"}]` for all `Spreadsheet::Sheet` objects in `doc_name` (emitting typed `FREECAD_DOCUMENT_NOT_FOUND` via `_emit` if missing).
    2. `get_spreadsheet_params` (`doc_name`, `sheet_name`): enumerates all aliased cells in the `Spreadsheet::Sheet` by combining `sheet.getUsedCells()` (checking `sheet.getAlias(cell)`) with `sheet.PropertiesList` filtered through `sheet.getCellFromAlias(prop)` so empty aliased cells are never missed; deduplicates by cell coordinate and sorts deterministically by `(alias, cell)`. Cells without aliases are never exposed or writable. For each aliased cell:
       - reads `expression = sheet.getContents(cell)`
       - evaluates `sheet.get(cell)` inside `try/except`: on error or empty cell sets `value = None, unit = None, internal_value = None, unit_signature = None, recompute_error = "FREECAD_CELL_EVAL_ERROR"`; on `FreeCAD.Units.Quantity`, computes `(user_str, factor, unit_str) = qty.getUserPreferred()` and emits `value = float(qty.Value) / float(factor)` (falling back to `float(qty.Value)` if `factor == 0`), `unit = str(unit_str)`, `internal_value = float(qty.Value)`, `unit_signature = str(qty.Unit.Signature)` so `1 m` is reported as `value=1.0, unit="m"` (never `1000` with unit `m`); on plain `int`/`float`/`str`, emits `value` with `unit = None`.
    3. `set_spreadsheet_params` (`doc_name`, `sheet_name`, `edits`, `expires_at`):
       - `freecad_relay._script()` injects `expires_at = time.time() + _EDIT_WINDOW_S` and `_validate()` / `FreecadBridge.request()` validate `doc_name`, `sheet_name`, and every `edits[*].alias` (rejecting duplicate aliases in the batch with `FREECAD_INVALID_EDIT`).
       - Verifies `time.time() <= expires_at` (`FREECAD_EDIT_EXPIRED`), resolves `cell = sheet.getCellFromAlias(alias)` for every edit (never passing an alias string directly to `sheet.set(cell, expr)`; missing alias emits `FREECAD_ALIAS_NOT_FOUND`), verifies `sheet.getContents(cell) == expected_expression` for every edit (`FREECAD_STALE_PREVIEW`), and records prior `expression`, prior `Quantity.Unit` (if any), and `prior_invalid = {o.Name for o in doc.Objects if not o.isValid() or "Invalid" in o.State or "Error" in o.State}`.
       - For each edit, validates `expression` (rejecting control characters `\x00-\x1f`/`\x7f`, newlines, leading `'` force-text coercion, length `> 256`, and cross-document link syntax `#` or `<<...>>` with `FREECAD_INVALID_EXPRESSION` / `FREECAD_CROSS_DOCUMENT_REFUSED`; allowing both plain quantities like `"10mm"` / `"1 m"` and single-document formulas starting with `=`). For literal quantities where the prior cell held a `Quantity`, checks `FreeCAD.Units.Quantity(expr).Unit == prior_unit` before writing (`FREECAD_PROPERTY_UNIT_MISMATCH`).
       - Writes each cell via `sheet.set(cell, expr)`, runs `doc.recompute()`, verifies every edited cell evaluates cleanly via `sheet.get(cell)` AND preserves `qty.Unit == prior_unit` (catching formula unit-dimension mismatches post-recompute), and verifies `new_invalid = {o.Name for o in doc.Objects if not o.isValid() or "Invalid" in o.State or "Error" in o.State} - prior_invalid` is empty.
       - On any write error, unit-dimension mismatch, cell evaluation error, or non-empty `new_invalid`, restores every edited cell via `sheet.set(cell, prior_expr)`, re-runs `doc.recompute()`, and verifies BOTH `sheet.getContents(cell) == prior_expr` for every edited cell AND that post-rollback invalid objects are a subset of `prior_invalid`. Only when both checks pass does it report `mutation_outcome = "rolled_back"`; otherwise it emits `FREECAD_ROLLBACK_FAILED` (`mutation_outcome = "unknown"`).
       - Returns only structured, path-free diagnostics: `invalid_objects: [{name, type_id, state}]`, `failed_aliases: [{alias, cell, error_code}]`, never raw `obj.getStatusString()`, `doc.getErrorDescription(obj)`, tracebacks, or host file paths.
  - `_call()` in `freecad_relay.py` lifts all typed `FREECAD_*` error codes emitted via `_emit({"code": ...})` (including `FREECAD_DOCUMENT_NOT_FOUND`, `FREECAD_SHEET_NOT_FOUND`, `FREECAD_ALIAS_NOT_FOUND`, `FREECAD_INVALID_EXPRESSION`, `FREECAD_CROSS_DOCUMENT_REFUSED`, `FREECAD_PROPERTY_UNIT_MISMATCH`, `FREECAD_STALE_PREVIEW`, `FREECAD_EDIT_EXPIRED`, `FREECAD_ROLLBACK_FAILED`).
  - **Editable native settings & source attribution (`AGENTS.md` External engineering tools):** every named parameter alias in the chosen `Spreadsheet::Sheet` is readable and editable with the exact same validation contract for both UI (`source="user"`) and chat (`source="chat"`). No hidden AI-only parameter or expression bypass. Deferred native Spreadsheet features and reasons:
    - Creating/deleting cells or aliases: deferred because renaming/removing aliases alters document topology and belongs in interactive FreeCAD authoring.
    - Editing non-aliased cells: deferred because unaliased cells may hold scratch notes or intermediate helper calculations not intended as design parameters.
    - Cross-document links (`Doc#Obj.Prop` / `<<Doc>>#...`): refused to prevent one document edit from silently mutating external files outside the active workspace scope.
    - Arbitrary Python macros & automatic STEP re-export: deferred to keep the bridge strictly allowlisted and decoupled from export/meshing pipelines.
- **Shared service & Backend API routes (`backend/app/modules/bluecad/routes.py` + helper module if clean):**
  - `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets`
  - `GET /workspaces/{workspace_id}/bluecad/freecad/documents/{doc}/spreadsheets/{sheet}/parameters`
  - `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/preview`: validates `doc`, `sheet`, and `edits` (`list[{alias, expression}]`, length `1..50`, unique aliases) against live sheet state; returns before/after preview (`alias`, `cell`, `old_expression`, `old_value`, `unit`, `new_expression`) plus `snapshot_digest` (SHA-256 over the canonical sorted list of all aliased cells on the sheet).
  - `POST /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/apply`: requires `edits` (`list[{alias, expected_expression, expression}]`, length `1..50`, unique aliases) and optional `snapshot_digest`; executes the atomic pre-write staleness check and recompute in a single `set_spreadsheet_params` call (avoiding Ask-mode double confirmation). HTTP UI requests ALWAYS fix `source="user"` server-side (never accepting `source` from the HTTP request body). Logs `FreecadSpreadsheetParamsApplied` in the workspace event ledger (before/after values, `source`, recompute status, `mutation_outcome`, typed diagnostics) and returns post-recompute read-back values and structured diagnostics.
  - `GET /workspaces/{workspace_id}/bluecad/freecad/spreadsheets/history`: returns recent `FreecadSpreadsheetParamsApplied` ledger entries for the workspace (timestamp, `doc_name`, `sheet_name`, before/after edits, `source`, `mutation_outcome`, typed diagnostics) so the UI displays exact settings, source, errors, and logs per `AGENTS.md`.
- **Ordinary-turn Hermes tools (`backend/app/modules/agents/hermes/freecad_params_tool.py`):**
  - `jarvis_freecad_params_read` (`op` in `{"status", "list_documents", "list_spreadsheets", "get_parameters", "history"}`).
  - `jarvis_freecad_params_act` (`op` in `{"preview", "apply"}`, calling the shared Python service with `source="chat"` fixed server-side and requiring per-edit `expected_expression` on `apply`; `apply` runs at `confirm` tier consistent with Directive `24dc` §4 ask-before-acting for CAD actions).
  - Wired in `backend/app/modules/ai/thread_service.py` (`_install_surface_grants` issuing grants on ordinary assistant turns across surfaces, plus `_TOOL_ACTIVITY`), `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py` (`cad_fem` area), and `provenance.py`.
- **Frontend UI (`frontend/src/components/bluecad/FreecadPanel.tsx` & `frontend/src/api/client.ts`):**
  - Add a "Parametri nominati (Spreadsheet)" section inside `FreecadPanel.tsx`: document & spreadsheet selector, table of all aliased parameters (alias, cell, current expression, evaluated value, unit, editable input), Preview diff before/after, Apply & Recompute button, explicit error/rollback banner, post-recompute read-back, and a "Storico modifiche parametri" log table showing before/after, source badge (`user`/`chat`), and `mutation_outcome`.
  - Update `FreecadPanel.tsx` Ask-mode script list text and `freecad_relay.py` docstring to reflect the 8 fixed scripts while keeping `frontend/tests/freecadPanel.test.mjs` green.
  - Clean-profile Playwright browser walk `e2e/freecad_params_walk.mjs` (using an isolated stubbed bridge in test mode to verify UI reachability and preview/apply/rollback/history controls from `/`).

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
- `backend/app/modules/ai/thread_service.py`
- `frontend/src/api/client.ts` and `frontend/src/api/generated/*`
- `frontend/src/components/bluecad/FreecadPanel.tsx`
- `backend/tests/test_492_freecad_params.py` (new)
- `frontend/tests/freecad_params_ui.test.mjs` (new) and `frontend/package.json`
- `e2e/freecad_params_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Strict allowlist & zero arbitrary execution:** only fixed script templates in `freecad_relay.py::_TEMPLATES` are sent over loopback `127.0.0.1:39280/mcp` with the `0600` token and SHA-256-verified Python runtime. Identifiers (`doc_name`, `sheet_name`, `alias`) match `[A-Za-z_][A-Za-z0-9_]*` (`<= 128` chars); expressions reject control characters, newlines, leading `'`, cross-document syntax (`#`, `<<...>>`), and length `> 256`; unit-dimension compatibility is enforced via FreeCAD `Quantity.Unit` (pre-write for literals, post-recompute with rollback for formulas).
- **Fail-closed staleness & verified rollback:** `apply` refuses if any alias changed since preview (`FREECAD_STALE_PREVIEW`), if the confirmation window expired (`FREECAD_EDIT_EXPIRED`), or if a cell evaluation or new document recompute error occurs (restoring all prior expressions, re-running `doc.recompute()`, verifying restored contents and validity before reporting `"rolled_back"`, else `"unknown"` with `FREECAD_ROLLBACK_FAILED`).
- **Zero secrets / local path leakage:** only typed outcomes, object names/types/states, and closed-enum `FREECAD_*` error codes leave `freecad_relay.py` / `freecad_bridge.py` (never raw `getStatusString()`, `getErrorDescription()`, tracebacks, or Windows/Linux host paths).
- **Risk: High** (external CAD bridge mutation + MCP security boundary). Requires independent cross-family full-diff review, exact-head CI green, and clean-profile browser walk before merge.

## Acceptance criteria

1. `freecad_relay.py` and `freecad_bridge.py` allowlist `list_spreadsheets`, `get_spreadsheet_params`, and `set_spreadsheet_params`, using `sheet.getCellFromAlias(alias)` + `sheet.set(cell, expr)`, accurate `Quantity.getUserPreferred()` reporting, pre/post recompute state diffing, verified rollback, and typed error propagation without touching `_COMMON` or breaking `test_bluecad_freecad_bridge_326.py`.
2. The five `/workspaces/{workspace_id}/bluecad/freecad/...` spreadsheet routes validate inputs identically for UI (fixed server-side `source="user"`) and chat (`source="chat"` via shared service), log applied edits with before/after values and `mutation_outcome`, expose edit history, and return typed diagnostics without leaking host paths.
3. `jarvis_freecad_params_read` and `jarvis_freecad_params_act` are wired into ordinary assistant turns (`thread_service.py`, `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py` `cad_fem`, `provenance.py`) and share the exact validation contract.
4. `FreecadPanel.tsx` exposes spreadsheet selection, named-parameter table, preview diff, apply & recompute, error/rollback feedback, and edit history with source badges; `e2e/freecad_params_walk.mjs` passes from a clean browser profile at `/`.
5. `docs/MODULES.md` capability map marks all five routes and `freecad_params_tool.py` as `wired` (zero new orphans).

## Required tests

- Offline unit and API tests in `backend/tests/test_492_freecad_params.py` covering: allowlist enforcement, identifier/expression/cross-doc/duplicate-alias validation, `getCellFromAlias` + `sheet.set(cell, expr)` script structure, `Quantity` unit reporting and unit-dimension mismatch refusal, pre-existing vs newly invalid object diffing, `FREECAD_STALE_PREVIEW`, `FREECAD_EDIT_EXPIRED`, verified rollback (`rolled_back` and `FREECAD_ROLLBACK_FAILED`), no host-path leakage, HTTP `source="user"` enforcement, history route, and ordinary-turn `jarvis_freecad_params_read` / `jarvis_freecad_params_act` with `thread_service.py` grants.
- Existing `backend/tests/test_bluecad_freecad_bridge_326.py` remains green without weakening assertions.
- Frontend `.mjs` tests in `frontend/tests/freecad_params_ui.test.mjs` wired into `frontend/package.json` + existing `frontend/tests/freecadPanel.test.mjs` green.
- Clean-profile Playwright walk `e2e/freecad_params_walk.mjs`.

## Definition of done

Test gate green (`AGENTS.md`), exact-head CI green, independent high-risk cross-family full-diff review passed, clean-profile browser walk passed, `docs/MODULES.md` and `docs/specs/STATUS.md` reconciled.
