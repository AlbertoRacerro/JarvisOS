# 481 — Process latency: measure each segment, then a warm DWSIM worker if the numbers say so

Status: draft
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
warm worker (also in `dynamic_downstream.py`) and deletes the duplicate digest computation; no second client is kept.

## Code facts checked at `72cd4df2`

- `backend/app/modules/process_stack/dwsim_mcp.py::DwsimMcpClient.__enter__` hashes the executable
  (`_verify_executable`, full SHA-256 of the file), starts a new process and waits for `initialize`;
  `DwsimMcpClient.__exit__` stops it.
- `backend/app/modules/process_stack/dwsim.py::_configured_runtime` hashes the same executable again before every
  client is built (`backend/app/modules/process_stack/dwsim.py::_client`), so each `with client:` costs two full
  hashes plus one process start.
- `backend/app/modules/process_stack/editor.py::execute` runs two `with client:` blocks per edit: one to load, apply,
  save and verify, one more for the projection; `backend/app/modules/process_stack/editor.py::restore` does the same.
  `editor.py::create_case`, `import_case` and `projection` open one each.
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
- The PR states the measured table (median of 3 repeats per action) and the decision for slice 2 with its reason.

In scope (slice 2, only if the measured start+initialize+digest share of an edit is at least 30 %):
- A warm worker per case (draft runs keyed by draft), reached through one context manager that replaces every
  `_client()` use listed in the code facts:
  - one DWSIM process; executable digest checked once at start and on restart, against the configured digest (a
    changed path or digest stops the worker);
  - calls on one worker serialized by a lock;
  - every flowsheet id returned by `dwsim_flowsheet_load` or `dwsim_flowsheet_create` in a session is closed
    (`dwsim_flowsheet_close`) when the session ends, also on error; a failed close discards the worker; the next
    session loads the case from its revision file again, so no flowsheet state leaks between calls or cases;
  - a dead process (process error, timeout, closed pipe) is discarded and started once more for the same call; a
    second failure returns today's error;
  - idle shutdown (the clock starts when a session ends, so a long solve or dynamic run is never stopped by it), at
    most 4 live workers (least recently used stopped first), all stopped at backend shutdown.
- The same walk rerun; the PR compares before and after.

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
- `backend/app/main.py` (middleware registration) or the process router
- `e2e/process_latency_walk.mjs` (new)
- `backend/tests/test_process_timing.py` (new)

## Design constraints

- The header carries no identifiers, paths or values (AGENTS.md Never 6); span names come from a fixed vocabulary.
- No new dependency. Timing must cost microseconds and never change a response body.
- Tests are offline with a fake MCP peer (the pattern of `backend/tests/test_process_stack_107_dwsim.py`).
- The walk never uses port 8000 or the live data root.

## Acceptance criteria

1. An editor edit through the API returns a `Server-Timing` header listing digest, start, each tool call, save,
   revision write and projection spans; their names are from the fixed list and the header holds no path or id.
2. A draft run returns the same for its block.
3. The walk passes on the installed DWSIM and writes the per-action table (click → response → paint, median of 3).
4. The PR body holds that table and the slice 2 decision with its reason.
5. Slice 2 (if taken): one process start per case across consecutive edits (asserted with the fake peer), digest
   computed once per process, a crashed worker restarts, an idle worker stops, flowsheets opened in a session are
   closed at its end (also on error), at most the cap of workers are alive, shutdown leaves no DWSIM process, and the
   walk shows the change.

## Required tests

- Fake-peer tests for the recorder and header (span names, no identifiers, header absent on non-process routes).
- Slice 2: fake-peer tests for single start, digest once, crash restart, idle stop, close at session end and on error,
  worker cap, shutdown.

## Definition of done

Test gate green, acceptance criteria met with the walk evidence attached, row `merged`, and `docs/MODULES.md`
regenerated if a file is added.
