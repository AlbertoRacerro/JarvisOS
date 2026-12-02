# 403 — CAPABILITY-PROVENANCE-1

Status: in_review
Depends on: none

## Goal

Trace any Jarvis capability, panel, route, or spec deterministically through `docs/specs/STATUS.md`, spec files,
backend and frontend code/UI registration, and recent git history (commits and PR numbers) to answer "why isn't X in
the panel anymore?" or "was this already built?" with real repository evidence and zero host path leaks.

## Why

Directive L20261127191802-5834, item 33 (Capability provenance tracer: for "why isn't X in the panel anymore" or "was
this already built": a deterministic trace through specs and STATUS, PRs, commits, files and UI registration, with the
last change that touched it). Prevents engineers and local/cloud agents from guessing or re-implementing capabilities
that already exist, were renamed, or were superseded.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/coding/runtime_routes.py::router` (`/api/coding`) already hosts read-only Coding workbench
  endpoints (runtime truth, repository truth, control room, pipeline state, relay monitor, provider quota).
- `backend/app/modules/coding/relay_monitor.py::relay_repo` already resolves the local repository root for read-only
  inspection.
- `backend/app/modules/agents/hermes/repo_read_tool.py` already provides `jarvis_repo_read` with `_repo_root()`,
  `query`, `limit`, and the cloud IP boundary / secret-scrubbing helpers (`ip_boundary.py`).
- `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` already renders collapsible `<details>` inspection panels
  under Coding -> Runtime.
- External: `docs/specs/STATUS.md` markdown parsing, bounded literal file scanning, and read-only `git log` via
  `subprocess.run` (~250 lines of stdlib Python) require no external dependency.

## Code facts checked at `eb9c4f5c`

- `backend/app/modules/coding/runtime_routes.py::router` has prefix `/api/coding`.
- `backend/app/modules/coding/relay_monitor.py::relay_repo` returns the `Path` to the repository root.
- `backend/app/modules/agents/hermes/broker_mcp.py::_REPO_READ_TOOL` exposes `jarvis_repo_read` with
  `op` in `["list", "search", "read"]`, `query`, and `limit`.
- `backend/app/modules/agents/hermes/repo_read_tool.py::dispatch_repo_read_tool` dispatches `jarvis_repo_read`.
- `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` renders `<details className="coding-proposal-tools">` in
  the Development pipeline panel.

## Scope

In scope:
- New read-only deterministic module `backend/app/modules/coding/capability_provenance.py`:
  - `trace_capability(repo_root: Path, query: str, *, limit: int = 10) -> dict[str, Any]`:
    - Validates `query` (non-empty stripped string, max 200 chars; rejects control chars) and clamps `limit` to
      `[1, 30]`.
    - **Spec & STATUS trace**: parses `docs/specs/STATUS.md` table rows and matches `query` (case-insensitive substring
      or exact spec ID) against spec ID, code/title, PR column, and description. Returns matched rows with `spec_id`,
      `status`, `prs`, `title`, `dependencies`, `spec_path` (repo-relative when present).
    - **UI registration trace**: scans `frontend/src/app/`, `frontend/src/pages/`, and `frontend/src/components/`
      (bounded by `limit`, skipping hidden/build dirs, repo-relative paths only) for case-insensitive matches of `query`
      (and any matched spec titles/identifiers), recording `{path, line, excerpt, kind}` where `kind` distinguishes
      `"navigation_or_target"` (`frontend/src/app/`), `"page"` (`frontend/src/pages/`), and `"component"`
      (`frontend/src/components/`).
    - **Backend & module trace**: scans `backend/app/modules/` (`module.toml`, routes, services) for matching files and
      symbols, returning `{path, line, excerpt, kind}` (repo-relative paths only, bounded by `limit`).
    - **Git history trace**: runs bounded read-only `git log` (no shell, `timeout=5`, `--` separator before paths) on
      matched repo-relative paths (and falls back to `git log --grep` when no files matched) to extract recent commits
      (`sha`, `short_sha`, `date`, `subject`, `pr_numbers` parsed from `(#NNN)` in subject), plus `last_change`
      (most recent commit touching the matched capability, or `None` when git is unavailable or no commit matched).
      Gracefully degrades with `git_status: "unavailable"` if `repo_root` is not a git repo (never crashes).
    - **Deterministic verdict**:
      - `"present_and_registered"` when both backend/spec and UI matches exist;
      - `"present_in_code_not_ui_registered"` when backend/spec matches exist without UI registration matches;
      - `"ui_only"` when UI matches exist without spec/backend matches;
      - `"spec_only_not_implemented"` when only `STATUS.md` / spec matches exist;
      - `"not_found"` when nothing matches.
    - Returns path-free-of-host-root JSON (only repo-relative paths, never `repo_root` or `Path.home()`).
- Route `GET /api/coding/capability-provenance` on `backend/app/modules/coding/runtime_routes.py`:
  - Accepts `query: str = Query(..., min_length=1, max_length=200)` and `limit: int = Query(default=10, ge=1, le=30)`.
  - Uses `relay_monitor.relay_repo().resolve()` and calls `trace_capability(...)`.
- Hermes:
  - Add `"provenance"` to `jarvis_repo_read`'s `op` enum in `backend/app/modules/agents/hermes/broker_mcp.py` and
    `_ALLOWED_OPS` / `_OP_ALLOWED_KEYS` in `backend/app/modules/agents/hermes/repo_read_tool.py` (accepting `op`,
    `query`, optional `limit`; public repo only, refusing `scope="pack"` for provenance so private packs are never
    mixed into public capability traces), scrubbed and gated by the existing cloud IP boundary.
- Frontend:
  - New component `frontend/src/components/CapabilityProvenancePanel.tsx` rendered inside `RuntimeSurface` in
    `frontend/src/pages/CodingWorkbench.tsx`:
    - Collapsed `<details className="coding-provenance" data-capability-provenance><summary>Traccia origine funzionalità</summary>`.
    - Text input (`aria-label="Cerca funzionalità o spec"`) and `"Traccia"` button (fetches `GET /api/coding/capability-provenance`
      only on click/submit, never on mount).
    - Displays verdict badge (`data-provenance-verdict`), plain-language summary (`data-provenance-summary`), matched
      specs/STATUS rows, UI/backend registration list, and last change commit/PR.
  - Static test `frontend/tests/403-capability-provenance.mjs` added to `frontend/package.json` build chain.
  - Browser walk: extend `e2e/coding_supervisor_walk.mjs` with a step opening `"Traccia origine funzionalità"`,
    searching a known capability (e.g. `"runtime-estimate"` or `"402"`), clicking `"Traccia"`, and verifying
    `[data-provenance-verdict]` and `[data-provenance-summary]` render with zero console/page/HTTP errors.

Out of scope (binding non-goals):
- Live GitHub API PR-diff crawling or cross-repository private pack provenance: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Schema migrations, LLM calls, GPU work, or new dependencies.

## Files likely touched

- `backend/app/modules/coding/capability_provenance.py` (new)
- `backend/app/modules/coding/runtime_routes.py`, `backend/app/modules/coding/module.toml`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/repo_read_tool.py`,
  `backend/tests/test_hermes_repo_read_342.py` (or existing repo_read test file)
- `backend/tests/test_capability_provenance.py` (new)
- `frontend/src/components/CapabilityProvenancePanel.tsx` (new), `frontend/src/pages/CodingWorkbench.tsx`,
  `frontend/src/api/coding.ts` (or existing coding API helper), `frontend/tests/403-capability-provenance.mjs` (new),
  `frontend/package.json`
- `e2e/coding_supervisor_walk.mjs`; `docs/FUTURE_IMPROVEMENTS.md` (PARK item); `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline; no model call, no schema migration, no new dependency.
- No host filesystem paths (`repo_root`, `Path.home()`) in API or Hermes responses; only repo-relative paths.
- `subprocess.run` for `git log` uses argument list (`shell=False`), `--` before paths, and bounded timeout.
- UI section is reachable from `/` via visible controls only and fetches only when the user clicks `"Traccia"`.

## Acceptance criteria

1. On a synthetic temporary git repository with `docs/specs/STATUS.md`, a backend module file, a frontend page/component
   file, and commits referencing `(#123)`, `trace_capability` returns `verdict = "present_and_registered"`, the matched
   STATUS row, repo-relative backend and UI matches, `last_change` with commit SHA and `pr_numbers = [123]`, and zero
   occurrences of the temporary root path.
2. When a query matches only a `STATUS.md` row (no code/UI matches), `verdict = "spec_only_not_implemented"`; when it
   matches nothing, `verdict = "not_found"`; when run on a non-git directory, it still returns spec/code/UI matches with
   `git_status = "unavailable"`.
3. `GET /api/coding/capability-provenance?query=...` returns 200 with the provenance payload (and 422 on empty query or
   out-of-range limit).
4. `jarvis_repo_read(op="provenance", query=...)` returns the scrubbed payload gated by the cloud IP boundary and
   refuses `scope="pack"` or invalid arguments.
5. `test_hermes_local_budget_368.py` stays green (prompt budget under 14,000 chars).
6. Clean-profile browser walk `e2e/coding_supervisor_walk.mjs` reaches `"Traccia origine funzionalità"` from `/` via
   visible controls, submits a query, and verifies `[data-provenance-verdict]` and `[data-provenance-summary]` render
   with zero console/page/HTTP errors.

## Risk

Medium (new read-only Coding provenance tracer, API route, Hermes repo_read op, and Coding UI panel; no migrations, no
security/egress/supervisor mutation). Requires CI green on exact head, one coordinator severe diff review, and a
passing exact-head clean-profile browser walk.
