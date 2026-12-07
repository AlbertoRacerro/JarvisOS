# 456 — Closed specs keep their name and state on the Coding page

Status: ready
Depends on: none

## Goal

Every Coding-page projection that joins a spec id to `docs/specs/STATUS.md` (recent work, coordinator plan, upcoming
queue dependencies, and the assistant's `dev_read` recent work and plan) still shows a title and a state when the
spec's row has been pruned: the title comes from the spec file at the same git ref, the state from git. Activity rows
get the title too.

## Why

Rule 7 of `docs/PROCESS.md` §3 prunes closed rows from STATUS.md. The readers above took the name and state only from
those rows, so since the 2026-12-07 prune every recent merge shows "Spec not in registry" and a queue entry whose
dependency was pruned is wrongly listed as waiting. The prune was right; this reconnects the readers (maintainer
directive d1ea §1).

## Removes or replaces

Replaces the "Not in registry" / "no registry state" wording and the null-status join for specs that have a spec file.
Removes nothing else: the STATUS row stays the first source when it exists.

## Code facts checked at `6823f22e`

- `backend/app/modules/coding/control_room.py::_registry_entry` returns `name`, `title`, `status` as `None` when the id
  has no registry row.
- `backend/app/modules/coding/control_room.py::recent_work_items` and
  `backend/app/modules/coding/control_room.py::plan_projection` join spec ids only through `_registry_entry`.
- `backend/app/modules/coding/control_room.py::upcoming_queue` gives an absent dependency `status: None`, so
  `dependencies_merged` is false and a `dependency_absent` warning is emitted.
- `backend/app/modules/coding/control_room.py::ControlRoomProjection.project` reads STATUS.md and the first-parent log
  at the resolved target-ref sha through its injectable git runner.
- `backend/app/modules/coding/control_room.py::branch_spec_ids` reads spec ids from merged branch names.
- `backend/app/modules/coding/activity.py::_spec_row` looks a spec up only in the working-tree STATUS registry.
- `backend/app/modules/agents/hermes/dev_read_tool.py::_handle_recent_work` and
  `backend/app/modules/agents/hermes/dev_read_tool.py::_handle_plan` join through the same control-room helpers.

## Scope

In scope:
- One shared resolver in `control_room.py` for ids with no STATUS row.
  - File: the single `docs/specs/<id>-*.md` whose name starts with the exact id followed by `-` (ids such as `164a`
    match the same way); none or several: no fallback.
  - Title: the first line, `# ` then optional `Spec `, the id, an optional dash (`—`, `–`, `-`) or `:`, then the
    title text, passed through `short_title` like registry names. An unparsable heading gives no fallback.
  - State: `merged` when a first-parent merge on the target ref came from an `impl/` branch whose `branch_spec_ids`
    contain the id; otherwise `closed`. The spec files' own `Status:` lines are not used: 97 of 210 still say `ready`.
  - No fallback: the entry keeps `None` as today.
- A pruned dependency counts as merged for queue readiness only when it resolves to `merged`; then no
  `dependency_absent` warning. `closed` keeps it waiting (a cancelled spec must not unblock its dependents).
- `CodingWorkbench.tsx` shows the resolved title and state; with no state at all it says "closed", never "not in
  registry" (lines for recent work, spec details, and dependency strings).
- `dev_read` recent work and plan use the same resolver. Activity, which reads the working-tree registry, takes only the
  title from the working-tree spec file; pruned specs get no PR links there.

Out of scope (binding non-goals):
- The relay continuity probes, roadmap and other turn scripts (directive d5de §6 freezes them; the prune already keeps
  rows a pending mission still checks).
- Restoring pruned rows, changing STATUS.md format, or any new endpoint, cache, table or dependency.
- Capability provenance (already scans spec files) and `pipeline_state.py` (associates open PRs, whose specs keep
  their rows).
- A `source` field: title and state are enough for the UI and tests.

## Files likely touched

- `backend/app/modules/coding/control_room.py`
- `backend/app/modules/coding/activity.py`
- `backend/app/modules/agents/hermes/dev_read_tool.py`
- `frontend/src/pages/CodingWorkbench.tsx`
- `backend/tests/test_coding_control_room_164.py`, `backend/tests/test_hermes_dev_read_341.py`
- `frontend/tests/140-coding-frontend-integration.mjs`

## Design constraints

- A STATUS row always wins over the spec file.
- Bounded git reads per projection: one `ls-tree` of `docs/specs`, one `show` per unresolved id shown, and one
  `log --first-parent --merges --format=%s` capped at 5000 entries for the merged lookup, all memoised within the call.
  A git failure degrades the entry to today's `None`, never fails the projection.
- No secrets or paths beyond the repository-relative spec path in responses.

## Acceptance criteria

1. With a STATUS that lacks rows for ids named by recent `impl/` merges, `recent_work.items[*].specs[*]` carries the
   spec-file title and state `merged`.
2. An id with a spec file but no `impl/` merge naming it (only a `docs/` merge, or none) resolves to state `closed`.
3. An id with neither row nor matching file, or an unparsable heading, keeps `title`/`status` `None`; headings in the
   `# Spec 080 — …` and `# 100c FINAL-…` forms parse.
4. A queue row whose dependency was pruned and resolves `merged` is `dependencies_merged: true` with no
   `dependency_absent` warning; one resolving `closed` stays waiting.
5. A STATUS row present for an id still determines its title and state.
6. `dev_read` recent work and plan show the same resolved entries; activity rows title pruned specs.
7. The Coding page never renders "Not in registry" or "no registry state"; it renders the title and "Closed" or
   "Merged".
8. An AI browser walk of the Coding page shows names and states for specs merged on 2026-12-07 and for an older
   closed spec.

## Required tests

- Control-room unit tests with a fake git runner covering criteria 1–5, including the heading forms.
- `dev_read` test for criterion 6.
- Frontend `.mjs` source assertions for criterion 7.
