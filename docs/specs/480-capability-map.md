# 480 — Capability map generated from the code

Status: merged
Depends on: none

## Goal

`scripts/gen_modules.py` derives, from the code, which backend capabilities have a consumer: every HTTP route with the
frontend call sites that reach it, every AI tool with the backend files its dispatcher reaches, and every backend module
file with its state (`wired`, `backend-only`, `orphan`) and the shortest import chain that proves it. `docs/MODULES.md`
shows this per module instead of the hand-written entrypoint lists, and CI fails a PR that adds a route or a module file
with neither a frontend nor an AI-tool consumer unless the owning `module.toml` declares it backend-only with a reason.

## Why

Directive 533c Lane A item 1 ("wire, don't delete"): an unconnected capability is a defect (`docs/PROCESS.md` section 3
rule 6), but today nothing measures it, and hand surveys of orphans are wrong (see code facts: economics, runtime
estimator). The map gives the maintainer one true orphan list to decide on and stops new orphans at the PR.

## Removes or replaces

- The hand-written `entrypoints` field of every `backend/app/modules/*/module.toml` and its column in `docs/MODULES.md`
  (replaced by generated routes and AI tools). `purpose`, `status` and `owner` stay hand-written: the code cannot tell
  them. Non-backend directories (frontend, e2e, configs, tests, eval) keep their manifests as they are.
- No new document: the map is the generated `docs/MODULES.md`; the full per-file map is printed by `--json` on demand.
- Not reused: `backend/app/modules/coding/capability_provenance.py::trace_capability` is a keyword search over
  specs, files and git history for one query; it does not resolve routes, callers or imports, so it cannot classify.

## Code facts checked at `7cf58cd5`

- `scripts/gen_modules.py::render` builds `docs/MODULES.md` from manifests only; `scripts/gen_modules.py::load_manifest`
  requires `entrypoints`; CI runs `gen_modules.py` then `git diff --exit-code`.
- `backend/app/main.py::create_app` includes 36 routers; the route table is enumerable from the created app.
- `backend/app/modules/agents/hermes/supervisor.py::dispatch_tool` dispatches every AI tool by `call.capability_id` in one
  if/elif chain, mostly through function-local imports (`dispatch_bench_tool`, `dispatch_knowledge_read_tool`,
  `dispatch_calc_run_tool`, ...); the eight `jarvis.*_read`/`*_act` workspace tools go through
  `backend/app/modules/agents/hermes/supervisor.py::_workspace_action_tool` into `app.modules.workspace_actions.service`.
- The tool names the model sees are declared in `backend/app/modules/agents/hermes/broker_mcp.py::_TOOLS` and mapped to capability ids in `supervisor.py` (`"jarvis_process_act": "jarvis.process_act"`, ...).
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` imports
  `app.modules.economics.service`, `engineering.bench_cards`, `engineering.elasticity_sweep` and
  `engineering.runtime_estimator`: these are AI-reachable today (read only for economics).
- `backend/app/modules/workspaces/version_pareto.py::_version_kpis` reads `get_workspace_economics_response`, and the
  frontend calls `/workspaces/{id}/engineering/runtime-estimate`: economics is read in the UI (Pareto, site compare) but
  has no editing view; the route `/workspaces/{workspace_id}/economics` has no frontend caller (inferred from grep,
  the generator decides).
- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` is imported by no file under `backend/app`.
- Frontend calls are string or template literals beginning `/` in `frontend/src/api/*.ts` and components, with
  `${...}` interpolations for path parameters and an optional `?query` tail.

## Scope

In scope:
- **Routes:** method, path and endpoint file of every route of `create_app()` (excluding FastAPI's own docs routes and
  the static frontend mount). A route is `ui` when any string or template literal starting with `/` anywhere in
  `frontend/src/**/*.{ts,tsx}` (not tests, not `generated/`; call-site literals passed to helpers such as `getJson(path)`
  count, as do `EventSource`/`WebSocket` URLs) matches it: cut at `?`, each `${...}` matches one `{param}` segment, other
  segments equal. A leading `${x}` whose `x` is a module-local `const` or a one-expression arrow/function returning a
  template literal (the `base(workspaceId)` helpers in `frontend/src/api/*.ts`) is inlined. A literal whose leading
  interpolation stays unresolved counts as `ui-probable` for every route whose path ends with its static tail; it is a
  consumer for the gate and is shown as probable. The PR states the resolved, probable and unmatched counts.
  Literals in `e2e/` and `scripts/` are scanned the same way and make a route `backend-only (e2e|script)`.
- **AI tools:** for each capability id compared in a branch condition of `dispatch_tool` (`==` or `in {...}`), the files
  imported inside that branch body (function-local imports included) and the functions it calls in the same file
  (`_workspace_action_tool`, whose own imports then count). Capability ids only; tool names are not listed.
- **Files:** every non-test `.py` file under `backend/app/modules/` (excluding `__init__.py` without code). Import graph
  from the AST, including function-local imports and resolved relative imports. Also edges: a string naming a sibling
  file through `Path(__file__).with_name("x.py")` (or `.parent / "x.py"`), a string constant passed to
  `importlib.import_module`, and a `"-m", "app...."` argument. Reachability is computed from roots, so cycles and islands
  cannot hide an orphan:
  - `wired`: reachable from a route file with a `ui`/`ui-probable` route, or from an AI tool branch;
  - `backend-only`: reachable only from other roots — route files without UI callers, `backend/app/main.py` (including
    its lifespan tasks), `backend/app/core`, files imported by `scripts/` or `e2e/` — or declared in the manifest;
  - `orphan`: reachable from no root.
  Each `wired`/`backend-only` file carries its shortest chain from the consumer (for example
  `version_routes.py → version_pareto.py → economics/service.py`).
- **Declarations:** a module's `module.toml` may contain a `[backend_only]` table, key = file path relative to the module
  or `"METHOD /path"`, value = non-empty reason. Every item that is `backend-only` or `orphan` at merge time is declared in
  its manifest with the reason `pending maintainer decision (480)`, so the existing set is explicit and ratchets down.
- **Gate:** `gen_modules.py --check` (already in CI) also fails when a route without a UI, AI, e2e or script consumer,
  or an `orphan` file, exists undeclared; and when a declaration names an item that no longer exists or is now
  `wired` (stale declaration).
- **MODULES.md:** per backend module: hand `purpose` and `status`, generated routes (count, how many `ui`), AI capability
  ids that reach it, and file counts by state; then one section listing every `backend-only`/`orphan` item with its
  reason or derived consumer (script, e2e, startup) and the chain from its root.
- **Spec rule:** `docs/specs/SPEC_TEMPLATE.md` gains a section "Capability map entries touched"; specs from 481 cite the
  MODULES.md entries they add or change.

Out of scope (binding non-goals):
- Wiring or deleting any orphan; the decisions go to the maintainer as one questionnaire after merge.
- Frontend component or page reachability (e2e walks own that), method-level call graphs, runtime tracing.
- Classifying the `planned` spec rows; they join the same questionnaire from `STATUS.md`, not from this generator.
- A separate baseline file, a database table, a route or a UI for the map.

## Files likely touched

- `scripts/gen_modules.py`
- `backend/app/modules/*/module.toml`
- `docs/MODULES.md` (regenerated)
- `docs/specs/SPEC_TEMPLATE.md`
- `backend/tests/test_gen_modules_capability_map.py` (new)

## Design constraints

- Deterministic, offline, stdlib plus the backend's installed packages (the `gen-check` CI job installs
  `backend/requirements.txt`); output sorted; no timestamps.
- Routes come from the created app (decorator parsing misses dynamic prefixes and `include_in_schema=False` routes), with
  `JARVISOS_DATA_ROOT` set to a temporary directory and provider mode `fake` before `create_app()`, and the backend put on
  `sys.path` as `scripts/generate_frontend_contracts.py` does. Imports come from `ast`, never by importing modules.
- `scripts/gen_modules.py` is in the mypy ratchet: the change adds no mypy error.
- `--check` stays one CI step; runtime under 20 s on CI.
- Precision is coarse by design and stated in the MODULES.md header: reaching a file by import counts, even if the
  called function is never used. `wired` can over-report; `orphan` must not: a false orphan is a bug.

## Acceptance criteria

1. `python scripts/gen_modules.py` regenerates `docs/MODULES.md` with the per-module columns above and the declared
   list; `--check` passes on the merge head; `--json` prints routes, AI tools and files with state and chain.
2. No backend `module.toml` keeps `entrypoints`; the loader no longer requires it for them.
3. Adding a route file with a route no frontend literal or AI dispatcher reaches makes `--check` fail with the item named;
   declaring it in `[backend_only]` with a reason makes it pass; an empty reason fails.
4. A stale declaration (item gone or now `wired`) fails `--check`.
5. Fixture tests cover every classification rule; on the real tree a file launched only by `with_name` or `-m` is not
   `orphan`.
6. The PR body states, for each item the directive named (economics, `centrifugal_pump_shear.py`, the five engineering
   files, the FEM adapter), its computed state and chain.

## Required tests

Fixture trees only for classification, so a later product change cannot fail them for the wrong reason.

- Fixture tree tests (temporary directory with a fake `backend/app/modules`, fake frontend literals, fake dispatcher):
  route literal matching including `${...}`, `?query`, const and `base(id)` arrow prefixes, `ui-probable`; function-local,
  relative, `with_name`, `importlib` and `-m` edges; an import island of two files is `orphan`; backend-only via script
  and e2e; declaration, empty reason and stale declaration failures.
- A test that the real repository's `--check` passes.

## Definition of done

Test gate green, acceptance criteria met, row `merged`, and after merge one `devctx.py note question` holding the
maintainer questionnaire (Italian, multiple choice, one decision per declared item or group: wire / replace with a generic
unit / delete), followed by the `planned` rows parked on 2026-10-15.
