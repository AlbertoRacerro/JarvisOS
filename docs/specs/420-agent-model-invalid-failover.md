# 420 — A rejected agent model name fails over instead of holding

Status: ready
Depends on: none

## Goal

When the installed `agy` CLI rejects a model name before a turn starts, the run is classified as "model unavailable",
not as a harness error or an unparseable turn. The mission owner fails over to another agent, the way it does for a
quota, instead of holding. Worker routing stops offering models the account rejects. The dead `gemini-3.8-flash-*`
names are removed from routing.

## Why

Point 5 of directive L20261203071716-4576. A turn that failed before starting, because the installed `agy` rejected
its model name (0 turns, 0 s, no effects), held the owner overnight with `output_unparseable`. The same class of
failure now hits workers. On 2026-12-03 `agy` rejects every `gemini-3.8-flash-*` name
(`invalid model selection ... is not recognized`) but accepts `gemini-4-neon-*`, `gemini-4-hydrogen-*` and
`gemini-4-carbon-*`. `worker_routing.py pick` keeps returning `flash-high`, and `agy_worker.py` reports the failure as
`harness`, which advises retrying the same model. Two spec 419 worker runs failed in 0 s this way.

## Code facts checked at `8e36cac6`

- `scripts/worker_routing.py::bare_command` builds the `agy_worker.py run --model <key>` launch line. The routing table
  has `flash`, `flash-medium` and `flash-high` rows mapped to `gemini-3.8-flash-low|medium|high`.
- `scripts/agy_worker.py::resolve_model` maps worker keys to exact `agy` model ids. Its `FIXED_MODELS` holds the
  `gemini-3.8-flash-*` ids.
- `scripts/agy_worker.py::failure_class` returns `harness` for `stream_status_*` reasons. A rejected model name ends with
  `stream_status_ERROR`, so it is reported as harness.
- `scripts/relay_argon.py::native_error` and `scripts/relay_argon.py::harness_cause` parse `agy` stderr into a cause.
  Neither recognises the rejected-model message.
- `scripts/relay_continuity_turns.py::classify_argon_turn` classifies `agy` mission turns, and
  `scripts/relay_continuity_turns.py::gate` turns `bad_lines` into the `output_unparseable` hold.
- `scripts/relay_continuity_supervisor.py::Supervisor.set_cooldown` is the existing per-agent cooldown that makes the
  owner fail over. `OUTCOMES` in `scripts/relay_continuity_common.py` lists the turn outcomes.

## Scope

In scope:
1. **Recognise the rejection.** `relay_argon.harness_cause` (or a sibling helper used by both callers) recognises the
   `agy` message `invalid model selection` / `is not recognized as a known model` as cause `model_invalid`.
2. **Workers.** `agy_worker.failure_class` returns a new class `model_unavailable` for it, with the advice "this model
   name is not available on this account: route to another worker". `worker_routing.py pick` skips a model with a
   `model_unavailable` record newer than 24 h and lists it under `skipped` as `model_unavailable`.
3. **Mission turns.** A mission turn whose only evidence is that rejection (no tool call, no effect, 0 turns) gets the
   new outcome `model_invalid`, not the `output_unparseable` gate. The supervisor treats it like a quota with a fixed
   6 h cooldown for that agent and no reset time. It fails over to the next usable agent and sends one Italian
   notification naming the agent. If there are effects or tool calls, the existing gate rules apply unchanged.
4. **Names.** Remove the `flash`, `flash-medium` and `flash-high` routing rows and their `FIXED_MODELS` ids. Update the
   tier list that `pick` prints, and fix any test or doc that names them, except frozen `*_conformance.py` tests. Do not
   add Carbon rows in this slice.

Out of scope (binding non-goals):
- Adding new worker models, changing tier assignments of the remaining models, or quota-reader changes.
- Changing the effects rules or any other hold reason.

## Files likely touched

- `scripts/relay_argon.py`, `scripts/agy_worker.py`, `scripts/worker_routing.py`
- `scripts/relay_continuity_common.py`, `scripts/relay_continuity_turns.py`, `scripts/relay_continuity_supervisor.py`
- Their offline tests under `scripts/tests/` or `backend/tests/`

## Design constraints

- Detection matches the stable message text only. It never treats an unknown error as `model_invalid`.
- A `model_invalid` cooldown is per agent and never per pool, and it expires by itself.
- No change to how `quota`, `auth` or `transient` outcomes behave.

## Acceptance criteria

1. Fake stderr containing the rejected-model message yields `harness_cause` → `model_invalid`, and
   `failure_class` → `model_unavailable`. Other stream errors still yield `harness`.
2. With a fake record file, `pick` skips a model whose recent run was `model_unavailable` and returns the next eligible
   worker.
3. A fake mission turn with only the rejection gets outcome `model_invalid`, sets a 6 h cooldown for that agent, does
   not hold, and the next decision picks another agent. A turn with a tool call or effect plus the same text still goes
   through the existing gate.
4. `pick` never returns `flash`, `flash-medium` or `flash-high`.

## Required tests

- Offline unit tests for each acceptance criterion, with fake stderr, a fake record file and the existing supervisor
  test host with a fake clock.

## Definition of done

High risk (supervisor/relay code): CI green on the exact head, a coordinator severe review and a second qualified
session's full diff review. Host proof: after the owner release is installed, `pick --difficulty medium --risk high`
returns a worker that starts.
