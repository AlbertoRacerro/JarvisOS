# 415 — STRATA-SLOW-START-1

Status: ready
Depends on: none

## Goal

A slow start of the configured Strata model is reported as `loading`, not `failed`, until the real startup limit. The
llama.cpp fallback is never started while that model is starting or loading. When the fallback is running and the
configured Strata model becomes ready, Jarvis returns to it and stops the fallback without changing the stored model
choice. The launcher's readiness message names the model that is actually active.

## Why

Directive L20261202175237-4942. A host-ops `service.control start` gives up after about 60 s with outcome `timeout`,
while the configured Strata model takes from about 40 s to about 3 min to load (unit limit 600 s). The backend turned
that receipt into `failed`, started the llama.cpp fallback, and both models then shared the GPU, so the Strata model
loaded degraded and the fallback stayed the active model. Only one local model may be on the GPU.

## Code facts checked at `daba3008`

- `backend/app/modules/local_ai/runtime/host_start.py::StrataRuntimeController.get_state` turns any start receipt whose
  outcome is not `ok` or `refused` into `failed`, including `timeout`.
- `backend/app/modules/local_ai/runtime/host_start.py::StrataRuntimeController.start` applies the same rule to a receipt
  already present right after the request.
- `backend/app/modules/local_ai/runtime/host_start.py::DEFAULT_STARTUP_TIMEOUT_S` is 600 s and is the controller's
  `timeout_s`; `get_state` already reports `failed` with "Model startup timed out." past it.
- `scripts/host_ops.py::op_service_control` runs `systemctl --user start` through `scripts/host_ops.py::_systemctl`
  with a 60 s timeout, so a slow model unit yields a `timeout` receipt while the unit is still activating.
- `backend/app/modules/local_ai/runtime/model_registry.py::determine_fallback` returns the fallback when the configured
  Strata model is `failed`, its port is silent and the probe fails; a Strata model that is still loading has a silent
  port.
- `backend/app/modules/local_ai/runtime/model_registry.py::_ensure_fallback_started` sets the owner's
  `active_model_id` to the fallback and starts it.
- `backend/app/modules/local_ai/runtime/model_registry.py::get_active_model_entry` keeps returning the owner's
  `active_model_id` when it is a llama.cpp entry, so nothing returns to the configured Strata model once it is ready.
- `backend/app/modules/local_ai/runtime/llama_cpp.py::LlamaCppRuntimeOwner.stop` stops the managed llama-server.
- `scripts/jarvisos_launcher.py::readiness` builds "Local model ... loaded" from the `local:llamacpp` route's
  `model_id` and runtime flags, not from the model that is actually active.

## Scope

In scope:
- In `StrataRuntimeController`, a start receipt with outcome `timeout` means "not confirmed yet": the model stays
  `loading` (with elapsed seconds) until it probes ready or the startup limit passes. Outcomes `failed`, `cancelled`
  and `interrupted` stay real failures; `refused` keeps its current handling.
- The fallback is never chosen or started while the configured Strata model is `loading`. This must hold in
  `determine_fallback` and in `_ensure_fallback_started`, as a guard of its own, so that no caller can start it then.
- Recovery: when the owner's active model is the fallback and the configured Strata model probes ready, stop the
  managed fallback llama-server (only when Jarvis manages it), set the active model back to the configured one, and
  leave the stored registry choice unchanged. Reached from the existing read paths (`get_active_model_entry`,
  `list_models`), with no new background thread.
- Launcher: the readiness message names the active model id reported by the backend (the configured Strata model when
  it is active, the fallback only when the fallback is really active). Use a field the backend already returns where
  one exists; otherwise add the active model id to the existing conversation-options availability payload.

Out of scope (binding non-goals):
- Changes to `scripts/host_ops.py`, its policy, systemd units or the Windows launchers.
- Polling `service.status` to detect a unit that failed before the limit (PARK: refinement once the host policy allows
  `service.status` for model units).
- Spec 384 fast switching (PR #349), which rebases on top of this spec.
- Any change to which model is stored as the default.

## Files likely touched

- `backend/app/modules/local_ai/runtime/host_start.py`
- `backend/app/modules/local_ai/runtime/model_registry.py`
- `scripts/jarvisos_launcher.py`
- `backend/tests/test_strata_slow_start_415.py` (new)
- existing launcher tests under `backend/tests/` that assert the readiness text

## Design constraints

- One local model on the GPU: no path may start the fallback while the configured Strata model is starting, loading
  or answering its probe.
- Fail closed on the limit: past `timeout_s` with no ready probe the state is `failed` and the existing fallback rules
  apply unchanged.
- Recovery never writes the registry file or the stored model choice, and never stops a llama-server Jarvis does not
  manage.
- No new dependency, thread, schema change or host-ops operation.
- Messages stay honest: `loading` reports elapsed seconds; nothing claims a model is loaded that is not.

## Acceptance criteria

1. A `timeout` start receipt with the port silent and elapsed time below `timeout_s` gives state `loading`, and
   `determine_fallback` returns no fallback.
2. A `failed` (or `cancelled`, `interrupted`) start receipt still gives `failed` and the fallback is chosen when the
   port is silent.
3. A `timeout` receipt with elapsed time above `timeout_s` and no ready probe gives `failed` and the fallback is chosen.
4. `_ensure_fallback_started` does not start or select the fallback while the configured Strata model is `loading`.
5. With the fallback active and managed, once the configured Strata model probes ready, `get_active_model_entry` returns
   the configured model, the fallback owner's `stop` was called once, and the registry file is byte-identical.
6. The launcher readiness message names the active model id, and never the fallback when the configured Strata model
   is active.

## Required tests

- `backend/tests/test_strata_slow_start_415.py`, offline, with a fake host-ops spool (receipt files), a fake clock, a
  fake probe/port-silence function and a fake llama.cpp owner: criteria 1–5, including Strata becoming ready while the
  fallback runs.
- A launcher test with a fake backend response for criterion 6.
- Existing Strata/fallback tests (`test_local_model_switch_250.py`, `test_default_local_health_359.py` and any test of
  `determine_fallback`) stay green unchanged.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, CI green on the exact head, one severe review of the diff,
STATUS updated. After merge, the coordinator owes the host proof named by the directive: an app restart with the
configured Strata model ends with only that model loaded, all experts in VRAM and no llama-server; record timestamps
and GPU memory only.
