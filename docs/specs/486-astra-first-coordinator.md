# 486 — Codex on the newest GPT Astra model as first roadmap coordinator

Status: ready
Depends on: none

## Goal

Roadmap missions start on Codex running the newest `gpt-astra` model in the account catalog, ahead of Claude. When no
Astra model is in the catalog, the catalog cannot be read, or the Codex pool is in cooldown or out of room, the owner
falls back to the existing order (claude, neon, argon, agy_opus, then the current fallbacks) and records which
coordinator ran and why, so a fallback is never silent.

## Why

Item 1 of the maintainer's 2026-12-14 queue change (`L20261214071923-156a`), kept by the 2026-12-15 addendum
(`L20261214232337-98c7`). Today Astra exists only as a per-mission `coordinator_profile: specialist` that no roadmap
cycle uses, and Codex is not in `PREFERRED_AGENTS`, so it runs only as a last-resort fallback on the older Sol family.

## Removes or replaces

Replaces the fixed `PREFERRED = "claude"` default for roadmap missions. Nothing is deleted: the `specialist` profile
stays and becomes the roadmap default.

## Code facts checked at `a9166c67`

- `scripts/relay_continuity_common.py::PREFERRED_AGENTS` is `("claude", "neon", "argon", "agy_opus")` and
  `scripts/relay_continuity_common.py::PREFERRED` is `"claude"`; Codex is reached only as a fallback inside `_choose`.
- `scripts/relay_continuity_supervisor.py::Supervisor._choose` keeps `current` while it is available with room, then
  orders the other `PREFERRED_AGENTS` by measured room, then `codex`, then `hydrogen` (or hydrogen first in spend-down).
- `scripts/relay_continuity_missions.py::serve_step` seeds a new mission's agent with the last completed agent when it
  is in `PREFERRED_AGENTS`, else `PREFERRED` (spec 269).
- `scripts/relay_continuity_roadmap.py::submit_mission` writes `coordinator_profile` only when it is not `standard`;
  roadmap cycles are submitted through it with the default `standard`.
- `scripts/account_model_resolution.py::coordinator_role_name` maps `codex` + `specialist` to the role
  `coordinator_codex_specialist` (`gpt-astra` family); other agents have no specialist role and keep their standard one.
- `scripts/relay_continuity_adapters.py::RelayAdapter.start` refuses any `_specialist` role with `CatalogRefused`
  unless `scripts/account_model_resolution.py::enabled` is true, and with that flag on it refuses every non-native
  agent other than Codex (so Claude could not coordinate). The running owner does not set the flag today.
- `scripts/relay_continuity_adapters.py::RelayAdapter.limits` drops `codex` from the reading under `specialist` when
  the flag is off or when the Astra role does not resolve.
- `scripts/relay_continuity_supervisor.py::Supervisor._launch` turns `CatalogRefused` into a `quota` outcome for that
  agent, which the normal cooldown and `_choose` path then replaces.

## Capability map entries touched

none

## Scope

In scope:
1. **Order.** Under `specialist` the order is `("codex", "claude", "neon", "argon", "agy_opus")`, and `_choose` does
   not list `codex` again among the fallbacks; `hydrogen` stays the last fallback (first under spend-down, as today).
   Amendment 1 (implementation): `PREFERRED_AGENTS` and `PREFERRED` stay unchanged for `standard` missions, so a
   mission without the Astra role never puts Codex on Sol first; the new order is `SPECIALIST_PREFERRED_AGENTS`.
2. **Seeding.** A new roadmap mission starts on `PREFERRED` whenever Codex is available with room; spec 269
   stickiness to the last completed agent applies only when Codex is not available. Non-roadmap missions keep spec 269
   seeding unchanged.
3. **Profile.** Roadmap cycles are submitted with `coordinator_profile: specialist`. The profile changes only the Codex
   role; other agents keep their standard roles.
4. **Catalog resolution for Codex only.** Under `specialist`, the Codex launch and its limits reading resolve the Astra
   role through the account catalog whether or not the global account-model flag is set; the flag keeps its present
   meaning for every other agent, so Claude stays usable as coordinator with the flag off. The newest catalog member of
   the family is chosen by the existing resolver; no model id is hard-coded.
5. **Fallback.** No Astra model, an unreadable or stale catalog, a resume-model mismatch, a Codex cooldown, or Codex
   below `min_free_percent` makes Codex unavailable for that choice, and the next agent in the order runs. Codex is
   never launched on the Sol family or an older Astra id as a silent substitute under `specialist`.
6. **Saying so.** Every switch away from Codex or back to it already records a `decision` and a `provider_switched`
   notification; their text names the reason class (`no_astra_in_catalog`, `catalog_unavailable`, `cooldown`,
   `low_room`) and, for Codex launches, the resolved model id is kept in the turn's `selected-model.json` as today.
   The digest (directive item 3) reads these records; this spec does not change the Slack transport.

Out of scope (binding non-goals):
- No change to worker routing, cooldown lengths, hold reasons, the wait/hold path or spec 390 auth failover.
- No quota or quality claim about Astra; spend per accepted task is measured after a week from existing records.
- No change to the Slack digest or pager (directive item 3, later).

## Files likely touched

- `scripts/relay_continuity_common.py`
- `scripts/relay_continuity_supervisor.py`
- `scripts/relay_continuity_missions.py`
- `scripts/relay_continuity_roadmap.py`
- `scripts/relay_continuity_adapters.py`
- `backend/tests/test_relay_continuity.py` (and the adapter tests that pin the order)
- `docs/implementation/relay-continuity-runbook.md` (the order and the fallback, one paragraph)

## Design constraints

- Fail closed on the catalog: a refused or ambiguous resolution never launches Codex under `specialist`.
- Coordinator-family independence: the implementation is reviewed by a model family other than its author's.
- The owner service is restarted after merge so the running process loads the change; that restart is recorded.

## Acceptance

1. Tests pin the order: with every agent available and roomy, a new roadmap mission launches `codex` with
   `coordinator_profile: specialist`, and the launch argument carries the catalog-resolved `gpt-*-astra` id.
2. Tests pin the fallback: catalog with no Astra member, unreadable catalog, Codex cooldown, and Codex below
   `min_free_percent` each choose `claude` (or the next available), record a decision naming the reason class, and
   never launch Codex on another family.
3. Tests pin that Claude still launches with the account-model flag off under `specialist`, and that non-roadmap
   missions keep spec 269 seeding.
4. After merge and owner restart, the next roadmap cycle's session shows Codex on the newest Astra id, or a recorded
   fallback reason; this is checked on the real owner, not inferred.
