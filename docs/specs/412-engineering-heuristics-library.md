# 412 — ENGINEERING-HEURISTICS-LIBRARY-1

Status: in_review
Depends on: —

## Goal

Provide a deterministic, read-only engineering heuristics library that retrieves reusable reasoning notes by situation
before any external consult: combining a curated generic method-insights catalog with reusable prior accepted consult
answers stored in SQLite, exposed via a read-only consult route, a zero-new-property Hermes `jarvis_knowledge_read`
view, and a collapsed `"Libreria di euristiche"` section on the Memory Search screen.

## Why

Directive L20261127191802-5834, item 7 (Engineering heuristics library, first slice) and Behaviour #4 (Consult policy:
"Order: heuristics library first, then a zone A consult for reasoning"). Retrieving structured engineering method
insights and previously accepted generic consult answers by situation before escalating to a stronger model improves
local-model engineering judgement and decreases external consult egress over time.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/consult/service.py` already stores completed consult attempts (`consult_attempts`), verified
  answers (`consult_answers`), and user verdicts (`consult_feedback`) in SQLite. Reused directly as the read-only
  source of prior accepted consult takeaways; no schema migration is required for this first slice.
- `backend/app/modules/consult/routes.py` already mounts the `/consult` router (`read_consult_status`,
  `read_consult_feedback`). Reused to expose `GET /consult/heuristics`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` and `broker_mcp.py` already serve workspace/domain
  read-only views through `jarvis_knowledge_read` using existing `query`, `workspace_id`, and `limit` properties.
  Adding `"engineering_heuristics"` adds zero new MCP schema properties and preserves the Spec 368 `< 14,000` char
  compacted prompt budget.
- `frontend/src/pages/MemorySearch.tsx` already provides the workspace-scoped Memory Search page (`/memory/search`)
  and is the natural home for a collapsed `"Libreria di euristiche"` lookup panel.
- External: deterministic token/tag overlap ranking over a small curated catalog and bounded SQLite rows needs zero
  new dependencies.

## Code facts checked at `412082a4`

- `backend/app/modules/consult/service.py::request_consult` and `backend/app/modules/consult/service.py::read_answer`
  manage `consult_attempts` and `consult_answers` rows in SQLite.
- `backend/app/modules/consult/routes.py::read_consult_status` and
  `backend/app/modules/consult/routes.py::read_consult_feedback` expose read-only `/consult` routes.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` defines the admitted `jarvis_knowledge_read`
  views and dispatches read-only queries.
- `backend/app/modules/agents/hermes/broker_mcp.py::_KNOWLEDGE_READ_TOOL` declares the `jarvis_knowledge_read` MCP tool
  schema (`view`, `workspace_id`, `query`, `limit`).
- `frontend/src/pages/MemorySearch.tsx::MemorySearch` renders the Memory Search page.

## Scope

### 1. Deterministic heuristics catalog and retrieval (`backend/app/modules/consult/heuristics.py`)

- Pure curated catalog `BUILTIN_HEURISTICS` of at least 8 generic, domain-neutral engineering method insights covering:
  1. `model-choice-over-parameters`: structural model choice and governing equations can matter more than parameter
     tuning.
  2. `active-constraint-first`: identify the active constraint or limiting factor before optimizing secondary variables.
  3. `sensitivity-times-uncertainty`: value of information scales with sensitivity × uncertainty; prioritize measuring
     or refining inputs that are both influential and uncertain.
  4. `controllable-vs-imposed`: separate controllable design levers from imposed environmental or regulatory conditions.
  5. `dimensionless-regime-before-scale`: check dimensionless groups and regime crossings before scaling or
     extrapolating.
  6. `balance-closure-before-interpretation`: verify mass, species, and energy balance closure before interpreting KPIs.
  7. `coarse-screening-before-field`: screen many variants with fast reduced/1D models and reserve 3D CFD/FEM for top
     candidates.
  8. `order-of-magnitude-sanity`: check order-of-magnitude bounds and physical conservation limits before trusting a
     numerical output.
- Each built-in item carries: `id`, `source="builtin"`, `title`, `domain`, `situation_tags` (tuple of keywords),
  `summary`, and `checklist` (2–4 concrete verification bullets).
- `search_heuristics(connection, *, query="", domain=None, workspace_id=None, limit=5) -> dict`:
  - Scores built-in catalog items deterministically by normalized token/tag overlap against `query` plus optional exact
    `domain` filter.
  - Queries SQLite `consult_answers` joined with `consult_attempts` (where `consult_attempts.state = 'sent'`,
    optionally scoped to `workspace_id` when provided, and excluding any attempt whose latest `consult_feedback.verdict`
    is `'rejected'`).
  - Redacts filesystem paths and secret-like tokens from consult excerpts and caps excerpts at 400 characters.
  - Gives `'accepted'` feedback entries a deterministic boost over unrated `'sent'` entries.
  - Ranks deterministically (score descending, source priority, stable id tie-break), bounded to `1 <= limit <= 20`
    (default 5).
  - Never mutates state, never calls external providers, and works cleanly when `consult_answers` is empty or absent.
- Keep `backend/app/modules/consult/module.toml` accurate (`heuristics.py` added to entrypoints).

### 2. Read-only HTTP endpoint (`backend/app/modules/consult/routes.py`)

- `GET /consult/heuristics` accepting query parameters `query: str = ""`, `domain: str | None = None`,
  `workspace_id: str | None = None`, `limit: int = 5` (clamped/validated `1..20`).
- Returns JSON `{ query, domain, workspace_id, count, builtin_count, consult_count, items: [...] }`.
- Path-free response; no secrets or raw filesystem paths.

### 3. Hermes `jarvis_knowledge_read` view (`engineering_heuristics`)

- Register `"engineering_heuristics"` in `knowledge_read_tool.py::_ALLOWED_VIEWS` and `broker_mcp.py::_KNOWLEDGE_READ_TOOL`
  using existing `view`, `workspace_id`, `query`, and `limit` properties (zero new schema properties).
- Verify `backend/tests/test_hermes_local_budget_368.py` passes (`len(prompt) < 14000` on all surfaces).

### 4. UI surface (`frontend/src/pages/MemorySearch.tsx` + `frontend/src/components/memory/HeuristicsLibrary.tsx`)

- Add a collapsed `<details>` section titled `"Libreria di euristiche"` on `MemorySearch.tsx`.
- Lets the user filter by situation text (`Cerca per situazione`) and optional domain selector (`Tutti`, `process`,
  `cfd`, `cad`, `economics`, `general`), calls `GET /consult/heuristics`, and renders each matching heuristic with its
  source badge (`Metodo` vs `Consulto salvato`), title, summary, and verification checklist.
- Zero stale-request race on rapid query/domain/workspace switches (monotonic sequence ref).
- Add a focused static `.mjs` test in `frontend/tests/` wired into `frontend/package.json` `build`.

## Out of scope

- Automatic LLM-driven summarization/extraction of consult answers into a new persistent table (later slice if needed).
- Writing or editing custom user heuristics from chat or UI.
- Changing consult egress gates or sensitivity classification.

## Risk and verification

- **Risk**: Medium (read-only feature code + UI + Hermes read view, zero schema migration, zero egress change).
- **Backend tests**: `backend/tests/test_engineering_heuristics_412.py` covering built-in catalog completeness (all 4
  required method insights + screening rules), situation matching and domain filtering, accepted vs unrated vs rejected
  consult reuse, path/secret redaction, workspace scoping, `/consult/heuristics` route, `jarvis_knowledge_read`
  `engineering_heuristics` view, and `test_hermes_local_budget_368.py` passing.
- **Frontend tests**: static `.mjs` test + `npm run build` (`tsc` + `vite`).
- **Browser walk**: clean-profile software-rendered Chromium walk from `/` -> `Memory` -> expand `"Libreria di
  euristiche"` -> query a situation -> verify matching method insight and checklist render with zero console/page/HTTP
  errors.
