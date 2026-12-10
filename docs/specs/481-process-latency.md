# 481 — Process latency: measure each segment, then a warm DWSIM worker if the numbers say so

Status: ready
Depends on: none

## Goal

Every DWSIM-backed Process request returns how long each of its segments took (executable digest, process start and
`initialize`, each tool call, case load, save and read-back, projection, response), and a browser walk adds the
React render time after the response. The PR reports the measured numbers for the editor and solve actions on the
installed DWSIM. If process start or digest checks are a large share, a second slice keeps one warm DWSIM worker per
case instead of starting a new process for every `with client:` block.

## Why

Directive 533c Lane A item 2: Process feels slow; measure before fixing. The code suggests where the time goes (see
code facts), but nothing measures it, so a fix now would be a guess.

## Removes or replaces

Nothing in slice 1. Slice 2 replaces the per-block process start in `editor.py`, `draft.py` and `dwsim.py` with the
checkout pool (also in `dynamic_downstream.py`) and deletes the third executable hash in `DwsimEvaluator.evaluate`
(it uses the digest already checked at acquire); no second client is kept.

## Review

Sonnet adversarial review (NO-GO, 11 findings) answered by revision: keyless checkout pool instead of per-case
workers with locks, discard on any protocol error, state rule for dynamics and scenario tools, retry only when dead at
acquire, acquire in `perform`, digest checked at every acquire, timing of asynchronous solves in the run record, fake
peer and injectable clock, walk-only items marked, `JARVISOS_DWSIM_IDLE_S=0` rollback switch.

## Code facts checked at `72cd4df2`

- `backend/app/modules/process_stack/dwsim_mcp.py::DwsimMcpClient.__enter__` hashes the executable
  (`_verify_executable`, full SHA-256 of the file), starts a new process and waits for `initialize`;
  `DwsimMcpClient.__exit__` stops it.
- `backend/app/modules/process_stack/dwsim.py::_configured_runtime` hashes the same executable again before every
  client is built (`backend/app/modules/process_stack/dwsim.py::_client`), so each `with client:` costs two full
  hashes plus one process start.
- `backend/app/modules/process_stack/editor.py::execute` runs two `with client:` blocks per edit: one to load, apply,
  save and verify, one more for the projection; `backend/app/modules/process_stack/editor.py::restore` does the same.
  `backend/app/modules/process_stack/editor.py::create_case`, `import_case` and `projection` open one each.
- `backend/app/modules/process_stack/draft.py::perform` opens one block per draft run;
  `backend/app/modules/process_stack/dwsim.py::DwsimEvaluator.evaluate` opens one and hashes the executable a third
  time (`_sha256(executable)`). `backend/app/modules/process_stack/dynamic_downstream.py` builds its own client through
  `backend/app/modules/process_stack/dwsim.py::_client` as well.
- First measurement (coordinator probe through `DwsimMcpClient` on the installed DWSIM MCP 10.2.9, small two-stream mixer
  case, 3 runs): digest 0.001 s (the executable is a small launcher, so hashing is cheap here), process start plus
  `initialize` 1.32–1.78 s, case load 0.31–0.45 s, solve 0.09–0.13 s, object read-back 0.002 s, stop 0.016 s. Start
  plus `initialize` is 70–75 % of one block, and an edit pays it twice. The walk must confirm this end to end.
- The editor route handlers in `backend/app/modules/process_stack/editor_routes.py` are synchronous, so FastAPI runs
  them in the threadpool; nothing in the product adds a `Server-Timing` header today.

## Capability map entries touched

- `backend/app/modules/process_stack` routes under `/workspaces/{workspace_id}/process/dwsim/...` and the draft run
  routes: stay `ui`; they gain a response header only. No new route, file state or AI capability.

## Scope

In scope (slice 1, measurement):
- A small timing recorder (a context variable holding named spans for the current request, `time.perf_counter`) used
  by `DwsimMcpClient` (digest, start+initialize, each `tools/call` by tool name, stop) and by the editor and draft
  functions (case load, save, revision write, projection).
- A middleware on the process routes that writes the spans as a standard `Server-Timing` response header (names and
  durations only: no paths, case names or values) and `Timing-Allow-Origin` for the local frontend origin.
- An e2e walk (`e2e/process_latency_walk.mjs`) on a temporary data-root copy, the proof port and the installed DWSIM:
  create a case, add and edit a unit, run a steady solve and one dynamic run of a draft, and for each action record
  click → response (from `PerformanceResourceTiming` and `Server-Timing`) → next paint of the changed element. It writes
  a JSON and a short table to the evidence directory.
- Draft solves started through `solve_jobs` return before the work runs on the executor thread, so they carry no
  header: their spans are written into the run record (`solve.json`, a `timing` object of span name to seconds) and
  shown in the run details. The recorder crosses `run_in_threadpool` through the copied context variable and is
  started explicitly inside the executor task. Synchronous routes (editor actions, `draft.execute`) carry the header.
- The PR states the measured table (median of 3 repeats per action) and the decision for slice 2 with its reason.

In scope (slice 2, only if the measured start+initialize+digest share of an edit is at least 30 %):
- A keyless checkout pool in a new `backend/app/modules/process_stack/dwsim_pool.py`, reached through one context
  manager `session()` that replaces every client construction site: `editor.py` `create_case`, `import_case`,
  `projection`, `restore` (both sessions) and `execute` (both sessions); `dwsim.py::DwsimEvaluator.evaluate`;
  `draft.py::perform`; `dynamic_downstream.py` (the sample and its retry, one `session()` each). An architecture test
  fails if any module other than `dwsim_pool` builds `DwsimMcpClient`.
  - Pool identity is `(executable path, configured digest)`. Every `session()` acquire runs today's
    `_configured_runtime` check (it costs about 1 ms and keeps today's `DWSIM_MCP_DIGEST_MISMATCH` refusal); a
    changed identity stops all idle workers of the old one.
  - `session()` takes an idle worker or starts one, and returns it on exit. A worker serves one session at a time.
    When the cap of live workers (`JARVISOS_DWSIM_POOL_MAX`, default 4) is reached, `session()` uses an ephemeral,
    non-pooled client exactly as today; it never waits for another caller's call. Only idle workers are evicted.
  - Draft runs acquire in `perform`, on the solve executor thread, never in `prepare`: `PreparedRun` carries the
    runtime digest and version only, so a queued or refused run holds no worker.
  - The caller gets a facade with the client's `call` only; its `__enter__`/`__exit__` are no-ops, so a leftover
    `with client:` cannot stop a pooled worker. `mixed_runtime._ClosingClient` and `dynamic_downstream` keep working
    through it (tested).
  - A worker is a new `DwsimMcpClient` per process (the client is not re-enterable).
  - Discard rule: the worker is stopped and not returned after any `DwsimProtocolError`, `DwsimTimeout`,
    `DwsimProcessError` or any exception other than a clean `DwsimToolError`, so a stale response can never answer a
    later request.
  - State rule: the facade records every flowsheet id returned by `dwsim_flowsheet_load` or `dwsim_flowsheet_create`
    and every id the caller closed; at session end it closes the rest. A close answered "unknown or already closed" is
    fine; any other close failure discards the worker. A session that called any `dwsim_dynamics_*` or
    `dwsim_scenario_*` tool, or passed `make_current`, discards its worker instead of returning it, because whether
    closing a flowsheet clears that process-wide state in the external binary is not known. Each next session loads
    the case from its revision file, as today.
  - Retry rule: a worker found dead at acquire, or failing with `DwsimProcessError` on the first call of a session, is
    replaced once. Never retried: a `DwsimTimeout`, or any failure after a state-changing call; those fail the
    session with today's error.
  - Idle stop: a daemon reaper thread with an injectable clock stops workers idle longer than `JARVISOS_DWSIM_IDLE_S`
    (default 300; the clock starts when a session ends, so a long run is never stopped by it). `JARVISOS_DWSIM_IDLE_S=0`
    turns pooling off (every session ephemeral, today's behaviour) as the rollback switch.
  - `main.py` `lifecycle.shutdown()` stops the pool. The PR states, from a real check, whether the DWSIM MCP exits on
    stdin EOF after a backend crash; if not, the pool writes its worker PIDs under the data root and stops leftovers
    at the next start.
  - `session()` does not change any per-call timeout.
  - `editor.execute` keeps its second, separate session for the projection (the fresh-load proof stays); merging them
    is a later decision on measured numbers.
- The same walk rerun on the installed DWSIM; the PR compares before and after, shows resident memory of a worker over
  20 sessions, and proves no state leak: dynamics run on case A, then a session on case B sees no runs, states or
  current schedule of A.

Out of scope (binding non-goals):
- Rust, a DWSIM rewrite, or translating a numeric kernel (directive: only after measurement, with the current solver
  as a differential oracle, in a later spec).
- Timing for non-DWSIM routes, a metrics store, a dashboard, or persistence of timings.
- Changing what any Process action computes.

## Files likely touched

- `backend/app/modules/process_stack/dwsim_mcp.py`
- `backend/app/modules/process_stack/dwsim.py`
- `backend/app/modules/process_stack/editor.py`, `editor_routes.py`
- `backend/app/modules/process_stack/draft.py`, `dynamic_downstream.py`
- `backend/app/modules/process_stack/dwsim_pool.py` (new, slice 2), `mixed_runtime.py`
- `backend/app/main.py` (middleware registration, pool shutdown) or the process router
- `e2e/process_latency_walk.mjs` (new)
- `backend/tests/test_process_timing.py`, `backend/tests/test_dwsim_pool.py` (new)

## Design constraints

- The header carries no identifiers, paths or values (AGENTS.md Never 6); span names come from a fixed vocabulary.
- No new dependency. Timing must cost microseconds and never change a response body.
- Tests are offline with a fake MCP peer (the pattern of `backend/tests/test_process_stack_107_dwsim.py`).
- The walk never uses port 8000 or the live data root.

## Acceptance criteria

1. An editor edit through the API returns a `Server-Timing` header listing digest, start, each tool call, save,
   revision write and projection spans; their names are from the fixed list and the header holds no path or id.
2. A synchronous draft validate returns the same header; an asynchronous draft solve stores the same spans in its run
   record and the run details show them.
3. The walk passes on the installed DWSIM and writes the per-action table (click → response → paint, median of 3)
   (walk evidence, not a gate test).
4. The PR body holds that table and the slice 2 decision with its reason.
5. Slice 2 (if taken), offline: consecutive edits start one process (fake start log); the digest check runs at every
   acquire and a changed digest refuses as today and stops idle workers; a worker that dies at acquire or on the first
   call is replaced once, a timeout is not retried; any protocol error discards the worker (injected id mismatch);
   flowsheets opened in a session are closed at its end, also on error, and ids the caller already closed are skipped;
   a session that used dynamics, scenario or `make_current` tools does not return its worker; at the cap a new
   session runs ephemeral without waiting; the reaper stops an idle worker (injectable clock); `IDLE_S=0` gives no
   pooling; shutdown leaves no worker; no module outside `dwsim_pool` builds `DwsimMcpClient`.
6. Slice 2, walk evidence on the installed DWSIM: start+initialize paid once across consecutive edits, before/after
   table, worker memory over 20 sessions, and the no-leak check of case A dynamics against case B.

## Required tests

- Fake-peer tests for the recorder and header (span names, no identifiers, header absent on non-process routes) and
  for the spans stored in an asynchronous solve record.
- Slice 2: a new fake MCP peer that appends one line to a log file per process start, hands out unique flowsheet ids,
  logs closes, and has modes `die_after_n_calls`, `bad_id`, `close_fails` and `hang`; tests for every offline item of
  acceptance criterion 5. Offline, "no state leak" is proven only as "close was called and dynamics sessions discard";
  the real leak check is the walk.

## Definition of done

Test gate green, acceptance criteria met with the walk evidence attached, row `merged`, and `docs/MODULES.md`
regenerated if a file is added.
