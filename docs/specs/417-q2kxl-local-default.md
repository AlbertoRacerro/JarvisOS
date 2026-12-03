# 417 — Q2KXL-LOCAL-DEFAULT-1: Per-entry llama.cpp build selection and Q2_K_XL local default switch

Status: merged
Depends on: —

## Goal

Allow a `llama_cpp` model entry in the local model registry to specify its own validated `llama-server` binary,
library directories, build id, and served alias so Inkling GSQ-RCO Q2_K_XL can run on `llama.cpp` b12651 (or later)
as Jarvis's local default without breaking the existing Gemma entry or violating the one-hot-model GPU invariant, and
complete the host speed-tuning and default switch under directive `L20261202194958-8ea4`.

## Why

Directive `L20261202194958-8ea4` (amending point 3 of `L20261128070512-d328`): on the 8-task hard agent bench
(`k=2`), Q2_K_XL scored 13.83/16 against 8.23/16 for Strata SQ-10 (faster decode ~40 vs ~30 tok/s, slower wall time
504 s vs 309 s due to `-ub 32` prefill and effort switches invalidating the prompt cache). The maintainer decided to
tune Q2_K_XL for speed and make it Jarvis's local default without waiting for the large bench, keeping SQ-10 and
Gemma as fallbacks.

Today `llama_cpp.json` holds a single global `binary_path`, `library_dirs`, and `pinned_build_id`. Running Q2_K_XL on
`llama.cpp` b12651+ without risking the Gemma entry requires optional per-entry runtime overrides on `ModelEntry`.

## Code facts checked at `233046cf`

- `backend/app/modules/local_ai/runtime/model_registry.py::ModelEntry` supports `ctx_size`, `n_gpu_layers`,
  `extra_args`, `thinking`, `temperature`, `top_p`, `top_k`, `min_p`, `reasoning_effort_analysis`, and
  `reasoning_effort_final`, but has no per-entry `binary_path`, `library_dirs`, or `pinned_build_id`.
- `backend/app/modules/local_ai/runtime/model_registry.py::config_for_entry` copies `model_path`, `model_sha256`,
  `ctx_size`, `n_gpu_layers`, `extra_args`, and `thinking` into `LlamaCppRuntimeConfig`, and sets `model_id` only
  when `entry.qualification != "default"`.
- `backend/app/modules/local_ai/runtime/model_registry.py::read_registry` validates `llama_cpp` and `strata` entries
  and requires exactly one `default` entry.
- `backend/app/modules/local_ai/runtime/model_registry.py::list_models` returns path-free model metadata (`id`,
  `label`, `runtime`, `qualification`, `model_file`, `installed`, `digest_state`, `state`).
- `backend/app/modules/local_ai/runtime/model_registry.py::activate_model` enforces stop-first across `strata` and
  `llama_cpp` entries.
- `backend/app/modules/local_ai/runtime/llama_cpp.py::LlamaCppRuntimeConfig` already has `binary_path`,
  `library_dirs`, and `pinned_build_id`, and `backend/app/modules/local_ai/runtime/llama_cpp.py::LlamaCppRuntimeOwner.start`
  launches `config.binary_path` with `config.library_dirs` in `LD_LIBRARY_PATH` and refuses to start if
  `LlamaCppRuntimeOwner._any_strata_answering` is true (`STRATA_ACTIVE`).
- `backend/app/modules/ai/providers/local_llamacpp_adapter.py::LocalLlamaCppAdapter` already sends
  `reasoning_effort_analysis` and `reasoning_effort_final` from the active `ModelEntry`; setting both to the same
  value keeps reasoning effort fixed within a multi-step Hermes task so llama.cpp's prompt cache is preserved.
- Codebase reuse and logprob check (`8ea4` point 3): zero files under `backend/app/` or `scripts/` request `logprobs`
  or `top_logprobs`, so no Jarvis product feature depends on the logprob decision test that returned an empty token
  on 2026-11-27.

## Scope

In scope:
1. **Per-entry `llama_cpp` binary/build overrides (`model_registry.py`)**:
   - Add optional fields to `ModelEntry`: `binary_path: str | None = None`, `library_dirs: tuple[str, ...] | None = None`,
     `pinned_build_id: str | None = None`.
   - Validate in `read_registry`:
     - Allowed only on `runtime == "llama_cpp"` entries (non-null values on `strata` entries fail closed with 503).
     - `binary_path`, when present, must be a non-empty absolute path string with no NUL/newline characters.
     - `library_dirs`, when present, must be a list of non-empty absolute path strings with no NUL/newline characters.
     - `pinned_build_id`, when present, must be a non-empty string (<= 128 chars, no `/`, `\`, `\r`, `\n`).
     - `served_model`, when present on a `llama_cpp` entry, must be a non-empty string (<= 128 chars, no `/`, `\`,
       `\r`, `\n`).
   - Forward `binary_path`, `library_dirs`, and `pinned_build_id` in `config_for_entry(entry)` when set (leaving the
     shared `llama_cpp.json` values untouched when omitted so existing entries such as Gemma behave identically).
   - When `entry.served_model` is set on a `llama_cpp` entry, `config_for_entry(entry)` sets `model_id = entry.served_model`
     even when `entry.qualification == "default"` (preserving existing `entry.qualification != "default"` fallback when
     `served_model` is omitted).
   - Never expose `binary_path` or `library_dirs` in `list_models()` or any HTTP response (path-free boundary).
2. **Host speed tuning and default switch (host execution after merge, per `8ea4` points 1, 4, 5)**:
   - Measure one change at a time on the 8-task hard set through the existing `scripts/benchmarks/agent_eval` harness:
     32k context, larger `-ub` (64/128/256) without shared-memory spill, fixed reasoning effort within a task
     (`reasoning_effort_analysis == reasoning_effort_final`), and DSpark drafter on/off.
   - Keep the fastest setting that does not lose points on the 8 tasks.
   - Verify normal chat completion and Hermes tool-call turn on Q2_K_XL return non-empty output (no empty-token
     template regression).
   - Register the tuned Q2_K_XL entry on the host (`qualification: "default"`, `binary_path` pointing to `llama.cpp`
     b12651+, SQ-10 and Gemma as `"qualified"` fallbacks), set stored choice to Q2_K_XL, stop Strata SQ-10, restart
     the app, prove only Q2_K_XL is loaded on GPU and answering in chat, and post the plain-Italian before/after
     report on Slack.

Out of scope (binding non-goals):
- Building a parallel benchmark harness (reuse `scripts/benchmarks/agent_eval`).
- Changing the Gemma entry's binary or parameters, or breaking `test_local_model_switch_250.py`.
- Adding a new schema migration, dependency, or UI screen.
- Running the 150–200 task large bench (`L20261125082433-0dec`) or area-by-area Inkling vs Haiku comparison
  (`L20261202194334-f484`), which follow after the switch.

## Files likely touched

- `backend/app/modules/local_ai/runtime/model_registry.py`
- `backend/tests/test_q2kxl_local_default_417.py` (new)

## Design constraints

- One model on the GPU at a time: `activate_model` stop-first and `LlamaCppRuntimeOwner._any_strata_answering`
  fail-closed guards remain intact.
- Path-free API responses: `list_models()` never returns `binary_path`, `library_dirs`, or `model_path`.
- Backward compatibility: existing registries without `binary_path`/`library_dirs`/`pinned_build_id`/`served_model`
  behave byte-for-byte as before.
- High risk (local model runtime + executable path validation): requires coordinator full-diff review, independent
  second-session review, and host proof.

## Acceptance criteria

1. `read_registry` accepts valid optional `binary_path`, `library_dirs`, `pinned_build_id`, and `served_model` on
   `llama_cpp` entries and rejects relative paths, invalid types, control characters, or any of the first three on
   `strata` entries (HTTP 503).
2. `config_for_entry` applies per-entry `binary_path`, `library_dirs`, `pinned_build_id`, and `served_model` when set,
   while an entry without them (e.g., Gemma) continues to inherit `llama_cpp.json` unchanged.
3. `LlamaCppRuntimeOwner.start` launches the per-entry `binary_path` and `LD_LIBRARY_PATH` when switching between two
   `llama_cpp` entries with different binaries, and refuses to start if a registered Strata model is answering.
4. `list_models()` does not expose `binary_path` or `library_dirs`.
5. Existing local-model tests (`test_local_model_switch_250.py`, `test_sage_default_302.py`,
   `test_inkling_sq10_default_351.py`, `test_default_local_health_359.py`, `test_strata_slow_start_415.py`) stay green.
6. Host proof (owed after merge on the GPU host): speed-tuning results on the 8-task set, non-empty chat/tool-call
   check, app restart with only Q2_K_XL loaded on GPU and answering in chat, and plain-Italian Slack summary.

## Required tests

- `backend/tests/test_q2kxl_local_default_417.py`, offline:
  - Validation of `binary_path`, `library_dirs`, `pinned_build_id`, and `served_model` (valid + rejected cases,
    including rejection on `strata` entries).
  - `config_for_entry` isolation between a `default` Q2_K_XL entry with custom binary/build/alias and a `qualified`
    Gemma entry inheriting the shared binary.
  - `activate_model` switching between Q2_K_XL (`llama_cpp` b12651), Gemma (`llama_cpp` shared), and SQ-10 (`strata`)
    preserving stop-first and spawning the right `binary_path` + `LD_LIBRARY_PATH`.
  - `list_models()` path-free assertion (no `binary_path` or `library_dirs` leaked).

## Definition of done

Implementation PR merged with green CI on exact head, coordinator full-diff review, and independent second-session
review. Host speed tuning, switch, GPU restart proof, and Italian Slack report completed on the main host.
