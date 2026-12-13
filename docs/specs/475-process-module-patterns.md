# 475 — FLOWSHEET-GROUP-DUPLICATE-1: Group into node and Duplicate in series or parallel

Status: planned
Depends on: none

## Goal

In the Process editor the engineer can select a set of existing units (and their internal streams) and **Group into node** under a name, then **Duplicate** that group (or a single unit) with the exact same parameter values in **series** or in **parallel**. Every duplicated unit and stream is an ordinary, independently editable draft object, so the steady and dynamic solvers, balances, limits, and every existing check run unchanged on the expanded flowsheet.

## Why

Maintainer direction `L20261209133919-d5e0` (2026-12-09) replaced the earlier "Repeat in series" / "Sync copies" draft with two direct operations: **Group into node** (select units such as a pump/airlift and dosers, give the group a name) plus **Duplicate** with the same values, usable in **series** or in **parallel**. Directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475` so engineers can build and compare multi-train or multi-stage flowsheet variants without hand-copying units one by one.

## Removes or replaces

Replaces the earlier "Repeat in series" / "Sync copies" draft in this file. Nothing in live code is deleted; no database migration is added.

## What you will see

- Nell'editor di Process posso selezionare una o più unità (ad esempio una pompa, un dosatore e un reattore) e cliccare **"Group into node"** assegnando un nome: il gruppo compare come nodo nominato (espandibile o comprimibile sulla vista, senza cambiare il digest del modello o invalidare run esistenti).
- Su un gruppo o su una singola unità posso cliccare **"Duplicate"**, scegliere la modalità **in serie** o **in parallelo** e il numero di copie: Jarvis crea copie normali con gli stessi valori, opzioni, limiti e pin di modello, collegandole in serie o tramite `Splitter` e `Mixer` con ripartizione uniforme in parallelo (verificando prima il limite `MAX_OBJECTS = 60`).
- Le copie sono unità ordinarie: posso aprirle, modificarle singolarmente, annullare l'operazione con Undo e simularle subito nei solver stazionario e dinamico. Anche l'assistente può raggruppare e duplicare tramite `jarvis_process_act`.

## Code facts checked at `d1dd16b3`

- `backend/app/modules/process_stack/draft_models.py::MAX_OBJECTS = 60`, `TAG_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,31}$"`, `DraftOp` discriminated union, and `PatchRequest` (max 64 ops).
- `backend/app/modules/process_stack/draft_models.py::UNIT_REGISTRY` registers `Mixer` with 3 inlets (`("inlet 1", "inlet 2", "inlet 3")`, `required_inlets=2`, `culture_rule="mixer"`) and `Splitter` with 3 outlets (`("outlet 1", "outlet 2", "outlet 3")`, `required_inlets=1`, `culture_rule="splitter"`, `modes={"split_ratios": ...}` with `split_ratio_1` and `split_ratio_2`, remainder on outlet 3).
- `backend/app/modules/process_stack/draft.py::apply_op` validates and applies ops on a deep copy inside `apply_ops` (atomic rollback on any `DraftError`); `LAYOUT_OPS = frozenset({"move", "set_route", "set_orientation"})` controls which ops do not mark runs stale.
- `backend/app/modules/process_stack/draft.py::_content_projection` strips `scan_settings` and layout keys (`x`, `y`, `route`, `flip_x`, `flip_y`) before `content_digest`, and `projection` returns the draft document to the UI.
- `backend/app/modules/workspace_actions/models.py::ProcessAction`, `backend/app/modules/workspace_actions/service.py::_process_ops`, and `backend/app/modules/agents/hermes/broker_mcp.py::_PROCESS_ACT_TOOL` wire AI actions on Process drafts with revision-based Undo.
- `frontend/src/stages/ProcessDraftEditor.tsx` owns canvas rendering, selection, and unit/stream inspectors; `frontend/src/api/processDraft.ts` defines `DraftProjection` and `DraftOp`.

## Capability map entries touched

- `backend/app/modules/process_stack` (`groups.py` new, `draft_models.py`, `draft.py`, `module.toml`): `wired` (`group_units`, `ungroup_units`, `duplicate_group` draft ops, consumed by Process UI and `jarvis_process_act`).
- `backend/app/modules/workspace_actions` & `backend/app/modules/agents/hermes/broker_mcp.py`: `wired` (AI actions for grouping and series/parallel duplication, with Undo).

## Scope

In scope:

1. **Group record (`groups` map on draft document)**:
   - Optional top-level `groups: dict[str, dict[str, Any]]` written only when a group exists (removed when empty).
   - Stripped in `draft.py::_content_projection` so grouping/ungrouping never changes `content_digest` or invalidates a converged run.
   - Included in `draft.py::projection` and `frontend/src/api/processDraft.ts::DraftProjection`.
   - Group schema: `{id: str, name: str (1..60 chars, unique in draft), members: list[str] (1..12 unit IDs), entry: {unit: str, port: int}, exit: {unit: str, port: int}, collapsed: bool}`.
   - Boundary rule: all internal streams (both ends on members) and open-ended utility/side streams attached to members are part of the group; any stream with one end on a member and one end on a non-member *other* than the declared `entry` inlet and `exit` outlet is refused on `group_units` with `group_boundary_stream`.
   - Deleting a member unit shrinks `members` (and removes the group when empty).

2. **Draft operations (`DraftOp` in `draft_models.py`, logic in new `process_stack/groups.py`, dispatched in `draft.py::apply_op`)**:
   - `group_units` (`name`, `members`, `entry`, `exit`, `collapsed=False`): validates membership, ports, unique name, and boundary streams; adds group record. Added beside `LAYOUT_OPS` (does not count as semantic edit).
   - `ungroup_units` (`group_id`): removes the group record while leaving all member units and streams intact. Added beside `LAYOUT_OPS`.
   - `toggle_group_collapsed` (`group_id`, `collapsed: bool`): updates `collapsed` visual flag. Added beside `LAYOUT_OPS`.
   - `duplicate_group` (`source_group_id: str | None`, `source_unit_id: str | None`, `mode: Literal["series", "parallel"]`, `copies: int` (`>= 1`)):
     - Exactly one of `source_group_id` or `source_unit_id` must be provided (a single unit is treated as a 1-member group with its primary inlet/outlet).
     - Deep-copies every member unit (preserving `mode`, `params` with quantity sources, `options`, `limits`, `reactions`, `model`, `hydraulics_model`, `studio`, `flip_x`/`flip_y`) and every internal/open-ended stream (preserving `spec` and `limits`, dropping `route`).
     - Deterministic IDs (`{orig_id}_c{k}`) and tags (`{orig_tag}-{k}`, validated against `TAG_PATTERN` 32-char limit and existing tags; collisions or length overflow refuse cleanly with `id_conflict` / `tag_conflict` before mutating).
     - Checks exact object count needed (copied units + copied internal streams + join/header streams + any parallel Splitter/Mixer units) against `MAX_OBJECTS = 60` before mutating; refuses with `draft_too_large` naming objects needed and remaining slots.
     - **`series` mode**: chains copy `1..copies` after the source exit via material (or energy, matching exit port) join streams; moves any existing non-join outgoing stream from the source exit to the last copy's exit; offsets copy positions horizontally by template bounding-box width + 80.
     - **`parallel` mode**: creates `total = copies + 1` parallel branches (original + `copies` new branches) using existing 3-port `Splitter` and `Mixer` units:
       - For `total in {2, 3}`: inserts 1 `Splitter` before the branches (`split_ratios`: `0.5/0.5` for 2 branches; `1/3, 1/3` with remainder `1/3` on outlet 3 for 3 branches) and 1 `Mixer` after the branches.
       - For `total >= 4`: inserts a deterministic balanced cascade of 3-port `Splitter` units at the inlet and 3-port `Mixer` units at the outlet with exact per-node `split_ratios` so every branch receives `1 / total` of the inlet flow (subject to `MAX_OBJECTS = 60`).
       - Rewires any existing incoming stream on the source entry to the head `Splitter` inlet, and any existing outgoing stream on the source exit to the tail `Mixer` outlet.
       - Offsets parallel branches vertically by template bounding-box height + 80.
     - **Ordinary copies**: duplicated units are NOT linked back to the source group; no sync mechanism exists. Each copy can be edited, re-grouped, or deleted independently.

3. **Refusal codes** (each a `DraftError` leaving revision unchanged):
   `group_not_found`, `group_name_conflict`, `group_member_invalid`, `group_port_invalid`, `group_boundary_stream`, `duplicate_source_invalid`, `duplicate_count_invalid`, `draft_too_large`, `id_conflict`, `tag_conflict`.

4. **AI tool wiring (`workspace_actions`, `broker_mcp.py`)**:
   - Add `GroupUnitsAction`, `UngroupUnitsAction`, `DuplicateGroupAction` to `ProcessAction` and `_PROCESS_ACT_TOOL` schema (targeting by unit tags / group name), applied via `draft.apply_ops` so every AI action is recorded and undoable.
   - Expose `groups` summary in `surface_brief` (`jarvis_process_read`).

5. **Frontend UI**:
   - `frontend/src/components/process/GroupDuplicatePanel.tsx` (new) wired into `ProcessDraftEditor.tsx`:
     - "Group into node" control: checkbox list of units, group name, entry/exit port selectors (pre-filled when unambiguous), and create/ungroup/collapse buttons.
     - Collapsed group renders a single named group node on the canvas showing member count and expand button; expanded group shows member units normally with a group frame/badge.
     - "Duplicate" control on any group or single unit: mode toggle (`Series` / `Parallel`), copy count (`NumericInput`), live object-budget preview (`needed / 60`), and apply button.
   - Regenerate `frontend/src/api/generated` and `docs/MODULES.md`.

Out of scope (binding non-goals):
- "Sync copies" or live template-to-copy links (explicitly replaced by maintainer directive `L20261209133919-d5e0`).
- Cross-draft or cross-workspace reusable module libraries.
- Custom N-port (>3) DWSIM Splitter/Mixer unit types (parallel >3 branches uses a deterministic cascade of existing 3-port `Splitter`/`Mixer` units).
- Changes to steady/dynamic solver equations or SQLite schema migrations.

## Files likely touched

- `backend/app/modules/process_stack/groups.py` (new)
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`, `backend/app/modules/agents/hermes/broker_mcp.py`
- `frontend/src/api/processDraft.ts`, `frontend/src/api/generated` (regenerated)
- `frontend/src/stages/ProcessDraftEditor.tsx`, `frontend/src/components/process/GroupDuplicatePanel.tsx` (new)
- `backend/tests/test_process_group_duplicate_475.py` (new)
- `frontend/tests/475-group-duplicate.mjs` (new, registered in `frontend/package.json`)
- `e2e/process_group_duplicate_walk.mjs` (new)

## Design constraints

- Deterministic IDs, tags, split ratios, and layout positions.
- Atomic patch application via `apply_ops`; every refusal leaves revision and digest unchanged.
- Grouping/ungrouping/collapsing never alters `content_digest` or marks converged runs stale.
- Duplicated copies are ordinary units/streams with identical initial values and zero hidden coupling.
- Generic public fixtures only.

## Acceptance criteria

1. `group_units` creates a named group of units with valid entry/exit ports, leaves `content_digest` unchanged and converged runs current, and refuses invalid members/ports/boundary streams/duplicate names without mutating the draft.
2. `duplicate_group` in `series` mode on a multi-unit group (e.g. `Pump` + `PhotobioreactorT1` + `Valve`) creates `copies` ordinary copies preserving parameters, quantity sources, options, limits, model/hydraulics pins, and internal streams, connects them in series, and moves any outgoing exit stream to the last copy; steady compile output matches a hand-built twin.
3. `duplicate_group` in `parallel` mode creates 2 branches (1 Splitter 0.5/0.5 + 1 Mixer), 3 branches (1 Splitter 1/3, 1/3, 1/3 + 1 Mixer), and 4 branches (cascaded 3-port Splitters/Mixers with exact 0.25 flow per branch), rewiring inlet/outlet streams cleanly; steady compile output matches a hand-built twin.
4. `draft_too_large` refuses cleanly at the exact `MAX_OBJECTS = 60` boundary (60 accepted, 61 refused), and `tag_conflict` / 32-char tag overflow refuse cleanly without mutating the draft.
5. Duplicated units can be edited or deleted independently without affecting the original group or other copies; `ungroup_units` removes only the group record.
6. `jarvis_process_act` executes `group_units`, `duplicate_group` (series and parallel), and `ungroup_units`, and revision Undo restores the prior draft cleanly.
7. Clean-profile AI browser walk (`e2e/process_group_duplicate_walk.mjs`) from `/` via visible controls groups units into a named node, collapses/expands it, duplicates in series and in parallel, edits one copy independently, and verifies zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_process_group_duplicate_475.py`: all refusal codes, digest invariance on group/ungroup/collapse, series duplication + hand-built compile parity, parallel 2/3/4-branch duplication + exact split-ratio flow parity, `MAX_OBJECTS=60` exact boundary, independent copy editing, and `jarvis_process_act` + Undo.
- `frontend/tests/475-group-duplicate.mjs`: static assertions for `GroupDuplicatePanel`, `Group into node`, `Duplicate`, `Series`/`Parallel` controls, and `ProcessDraftEditor` wiring.
- `e2e/process_group_duplicate_walk.mjs`: clean-profile browser walk with screenshots and summary JSON.

## Definition of done

Risk is medium (feature code with tests, no migration): acceptance criteria and offline tests pass, exact-head CI and browser walk pass, severe diff review GO, STATUS row updated.
