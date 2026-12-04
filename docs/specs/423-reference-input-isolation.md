# 423 — Isolated public reference inputs for agent evaluations

Status: ready
Depends on: 418, 422

## Goal

A cloud reference arm can inspect the same public benchmark starting data that Jarvis exposes, through a read-only file view confined to a disposable public snapshot. The case question stays bare. The runner refuses to start if the reference can read host application data or execute commands. This makes the reference a usable comparator for questions about a seeded workspace.

## Why

The existing reference CLI has two observed access conditions: an older invocation exposed ambient command and file tools; the current invocation disables all tools, so it cannot inspect the starting project. Neither condition measures answer quality with a controlled, comparable source. Spec 418 needs a controlled reference before its four-arm conclusion can be trusted. Reuse the current public seeder, knowledge view dispatch, agent evaluation runner and case grader.

## Code facts checked at `ae234775`

- `scripts/benchmarks/agent_eval/runner.py::execute_claude_cli` invokes the reference CLI with built-in and MCP tools disabled in the current runner.
- `scripts/benchmarks/agent_eval/runner.py::run_eval` records each reference repetition and its task-file hash in the ordinary result format.
- `scripts/benchmarks/agent_eval/new_functions_seed.py::seed_new_functions_workspace` creates the deterministic public workspace in an isolated data root.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` resolves the read-only knowledge views from that data root.

## Scope

In scope:

- An opt-in reference access mode for the public `new_functions_v1` set that exports the relevant seeded read-only view results into a bounded JSON snapshot, with a manifest of source task SHA-256, seed identity, view names and snapshot SHA-256. No answer key or grading checks are in the snapshot.
- A clean disposable directory containing only that snapshot. Reject symlinks and untracked files. The task prompt remains exactly the case question; a common context instruction names the snapshot location and says how to read it, without task-specific hints.
- The reference CLI is confined by an OS filesystem boundary plus restricted read-only built-in tools. It has no command execution, web fetch, MCP server, write tool, live API access or ambient working tree access. If the boundary or CLI capability check fails, the mode fails closed.
- The same k and bare task set as the Jarvis arms. Record the access mode and snapshot hash in results, and reject resume when either differs. Existing no-tools reference runs keep their own label and provenance.
- A one-case host canary before the full run: the reference must read a permitted public value and must fail to read a sentinel outside the disposable snapshot. Preserve the observed CLI command, canary transcript and access-denial evidence in the private control ledger, without copying host paths or contents into the repository.

Out of scope:

- Changing Jarvis tool permissions, task answers, grading rubrics, or any production AI route.
- Giving the reference the answer key or private pack data.
- Repeating already completed Jarvis arms.

## Files likely touched

- `scripts/benchmarks/agent_eval/runner.py`
- `scripts/benchmarks/agent_eval/new_functions_seed.py` or a small sibling snapshot helper
- `backend/tests/test_agent_eval_runner.py` and focused benchmark tests

## Design constraints

- Reuse the public workspace seeder and read-only view dispatcher; do not make a parallel data model or new dependency. Use the already installed Linux filesystem isolation facility and fail closed if unavailable.
- The reference receives only public/generic data. No live data root, local user state, credentials in model-readable files, or repository control directories may be mounted into its read surface. Provider authentication may be available to the CLI process but must be outside the model-readable roots.
- A no-tools arm remains available as a separate access condition. Never silently combine outputs from different access conditions in one score.
- The model may read only the snapshot. A case must not need a shell or code execution to access its starting data.

## Acceptance criteria

1. A clean run at k=3 can answer all 14 bare prompts using the public snapshot and emits normal per-repetition results tagged with the snapshot hash and access mode.
2. A fake-provider offline test rejects absolute, relative, symlink and environment-based paths outside the snapshot, and proves no command, network or write tools are offered.
3. The host canary demonstrates a permitted public read and a denied read of a host sentinel in the real CLI process before any full reference run. If it fails, no model batch starts.
4. Snapshot generation is deterministic for the same public seed and task SHA, and contains no case answers, checks, private data or host-specific paths. A test compares its schema and hash across two independent temp data roots.
5. Resume refuses a changed task SHA, snapshot hash, access mode or model. Partial results from a timed-out run are preserved, and only missing repetitions resume.
6. The four-arm report labels this new reference access condition explicitly, retains the older conditions as separate historical evidence, and states any remaining comparability limits before giving a conclusion.

## Required tests

- Focused offline runner tests with fake CLI and temp public seed: snapshot determinism, path denial, tool allowlist, provenance and resume mismatch.
- One real host canary of the CLI and filesystem boundary, with public-only inputs, before a bounded full benchmark job.
- Exact-head CI and a severe diff review; high-risk egress boundary also gets a second qualified session's full diff review and the real host proof.

## Definition of done

The safety canary and tests pass, the new reference k=3 result is complete on the unchanged bare task set, its answers receive the same coordinator review, the spec 418 report names the access condition and its limits, and the spec status is reconciled. The cloud reference run is registered as a durable bounded job and reuses any completed repetitions from its own access condition.
