# 475 — FLOWSHEET-GROUP-DUPLICATE-1: Group into node and Duplicate in series or parallel

Status: ready
Depends on: none

## Goal

In the Process editor the engineer can select a set of existing units (and their internal streams) and **Group into node** under a name, then **Duplicate** that group (or a single-inlet/single-outlet unit) with the exact same parameter values in **series** or in **parallel**. Every duplicated unit and stream is an ordinary, independently editable draft object, so the steady and dynamic solvers, balances, limits, and every existing check run unchanged on the expanded flowsheet.

## Why

Maintainer direction `L20261209133919-d5e0` (2026-12-09) replaced the earlier "Repeat in series" / "Sync copies" draft with two direct operations: **Group into node** (select units such as a pump/airlift and dosers, give the group a name) plus **Duplicate** with the same values, usable in **series** or in **parallel**. Directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475` so engineers can build and compare multi-train or multi-stage flowsheet variants without hand-copying units one by one.

## Removes or replaces

Replaces the earlier "Repeat in series" / "Sync copies" draft in this file. Nothing in live code is deleted; no database migration is added.

## What you will see

- Nell'editor di Process posso selezionare una o più unità (ad esempio una pompa, un dosatore e un reattore) e cliccare **"Group into node"** assegnando un nome: il gruppo compare come nodo nominato (espandibile o comprimibile sulla vista, senza cambiare il digest del modello o invalidare run esistenti).
- Su un gruppo o su una singola unità posso cliccare **"Duplicate"**, scegliere la modalità **in serie** o **in parallelo** e il numero di copie: Jarvis crea copie normali con gli stessi valori, opzioni, limiti e pin di modello, collegandole in serie o tramite `Splitter` e `Mixer` con ripartizione uniforme in parallelo (verificando prima il limite `MAX_OBJECTS = 60`).
- Le copie sono unità ordinarie: posso aprirle, modificarle singolarmente, ripristinare la revisione precedente dal pannello Revisions (o con Undo per le azioni dell'assistente) e simularle subito nei solver stazionario e dinamico. Anche l'assistente può leggere i gruppi, raggruppare e duplicare tramite `jarvis_process_read` e `jarvis_process_act`.

## Code facts checked at `d1dd16b3`

- `backend/app/modules/process_stack/draft_models.py::MAX_OBJECTS = 60`, `ID_PATTERN = r"^[a-z][a-z0-9_-]{0,39}$"` (40-char max), `TAG_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,31}$"` (32-char max), `DraftOp` discriminated union, and `PatchRequest` (max 64 ops).
- `backend/app/modules/process_stack/draft_models.py::UNIT_REGISTRY` registers `Mixer` with 3 material inlets (`("inlet 1", "inlet 2", "inlet 3")`, `required_inlets=2`, `energy_inlets=()`, `energy_outlets=()`, `culture_rule="mixer"`) and `Splitter` with 3 material outlets (`("outlet 1", "outlet 2", "outlet 3")`, `required_inlets=1`, `energy_inlets=()`, `energy_outlets=()`, `culture_rule="splitter"`, `modes={"split_ratios": ...}` with `split_ratio_1` and `split_ratio_2`, remainder on outlet 3). Material and energy ports on a unit are indexed separately from `0`.
- `backend/app/modules/process_stack/draft.py::apply_op` validates and applies ops on a deep copy inside `apply_ops` (atomic rollback on any `DraftError`); `LAYOUT_OPS = frozenset({"move", "set_route", "set_orientation"})` controls which ops do not mark runs stale.
- `backend/app/modules/process_stack/draft.py::_content_projection` strips `scan_settings` and layout keys (`x`, `y`, `route`, `flip_x`, `flip_y`) before `content_digest`; `projection` returns the draft document to the UI; `agent_view` builds the `jarvis_process_read` payload.
- `backend/app/modules/workspace_actions/models.py::ProcessAction`, `backend/app/modules/workspace_actions/service.py::_process_ops` & `surface_brief`, and `backend/app/modules/agents/hermes/broker_mcp.py::_PROCESS_ACT_TOOL` wire AI actions on Process drafts with revision-based `undo` via `draft.restore`.
- `frontend/src/stages/ProcessDraftEditor.tsx` owns canvas rendering, selection, Revisions drawer (`restoreDraftRevision`), and unit/stream inspectors; `frontend/src/api/processDraft.ts` defines `DraftProjection` and `DraftOp`.

## Capability map entries touched

- `backend/app/modules/process_stack` (`groups.py` new, `draft_models.py`, `draft.py`, `module.toml`): `wired` (`group_units`, `ungroup_units`, `toggle_group_collapsed`, `duplicate_group` draft ops, consumed by Process UI and `jarvis_process_act`).
- `backend/app/modules/workspace_actions` & `backend/app/modules/agents/hermes/broker_mcp.py`: `wired` (AI actions for grouping and series/parallel duplication, with Undo, plus `groups` in `draft.agent_view` and `surface_brief`).

## Scope

In scope:

1. **Group record (`groups` map on draft document)**:
   - Optional top-level `groups: dict[str, dict[str, Any]]` written only when a group exists (removed when empty).
   - Stripped in `draft.py::_content_projection` so grouping/ungrouping/collapsing never changes `content_digest` or invalidates a converged run.
   - Included in `draft.py::projection`, `draft.py::agent_view` (`jarvis_process_read`), `workspace_actions/service.py::surface_brief`, and `frontend/src/api/processDraft.ts::DraftProjection`.
   - Group schema:
     `{id: str, name: str (1..60 chars, unique in draft), members: list[str] (1..12 unique unit IDs), entry: {unit: str, port: int, kind: Literal["material", "energy"]}, exit: {unit: str, port: int, kind: Literal["material", "energy"]}, collapsed: bool}`.
   - Disjoint membership: a unit may belong to at most one group; duplicate unit IDs in `members` or a unit already belonging to another group are refused with `group_member_invalid`.
   - Boundary rule:
     - **Internal streams**: both endpoints on members of the group.
     - **Open-ended utility/side streams**: attached to a member on a port *other* than `entry`/`exit` with the opposite endpoint `None`.
     - **External boundary streams**: any stream attached to the declared `entry` inlet port (same unit, port, and kind) or `exit` outlet port (same unit, port, and kind) — whether connected to a non-member unit or open-ended (`source=None` / `target=None`).
     - Any stream with one end on a member and the other end on a non-member *other* than the declared `entry` inlet or `exit` outlet is refused on `group_units` with `group_boundary_stream`.
   - Lifecycle upkeep:
     - `Delete`: deleting a member unit that is the group's `entry.unit`, `exit.unit`, or the last remaining member removes the group record (leaving any remaining member units and streams intact as ordinary draft objects); deleting any other member shrinks `members`.
     - `Connect`: connecting a stream between a member unit and a non-member unit on any port other than the group's declared `entry` inlet or `exit` outlet refuses with `group_boundary_stream`.

2. **Draft operations (`DraftOp` in `draft_models.py`, logic in new `process_stack/groups.py`, dispatched in `draft.py::apply_op`)**:
   - `group_units` (`name`, `members`, `entry`, `exit`, `collapsed=False`): validates disjoint unique membership, port bounds & `kind` (`"material"` or `"energy"`), unique name, and boundary streams; adds group record. Added beside `LAYOUT_OPS` (does not count as semantic edit).
   - `ungroup_units` (`group_id`): removes the group record while leaving all member units and streams intact. Added beside `LAYOUT_OPS`.
   - `toggle_group_collapsed` (`group_id`, `collapsed: bool`): updates `collapsed` visual flag. Added beside `LAYOUT_OPS`.
   - `duplicate_group` (`source_group_id: str | None`, `source_unit_id: str | None`, `mode: Literal["series", "parallel"]`, `copies: int` (`>= 1`)):
     - Exactly one of `source_group_id` or `source_unit_id` must be provided.
     - **Single-unit shorthand (`source_unit_id`)**: accepted only when the unit has `required_inlets <= 1` and `required_outlets <= 1` (using material inlet `0` and material outlet `0`) and has no connected non-member streams on secondary ports; multi-port units (`Mixer`, `HeatExchanger`, `Flash`, `SpecifiedSeparator`, `DistillationColumn`, or multi-port `StudioUnit`) refuse with `duplicate_source_invalid` instructing the user to group the unit with its connected sub-network first.
     - **Port-kind compatibility**:
       - `series` mode requires `entry.kind == exit.kind` (refuses with `group_port_invalid` otherwise) and creates join streams of that matching kind (`MaterialStream` or `EnergyStream`).
       - `parallel` mode requires `entry.kind == "material"` and `exit.kind == "material"` (since `Splitter` and `Mixer` only have material ports; refuses with `group_port_invalid` otherwise).
     - **Copied objects**: deep-copies every member unit (preserving `mode`, `params` with quantity sources, `options`, `limits`, `reactions`, `model`, `hydraulics_model`, `studio`, `flip_x`/`flip_y`), every internal stream, and every open-ended utility/side stream on non-entry/non-exit ports (preserving `spec` and `limits`, dropping `route`). Streams attached to `entry` or `exit` (including open-ended feed/product streams) are **excluded** from per-copy cloning so they never collide with `series`/`parallel` wiring (`port_occupied`).
     - **Deterministic non-colliding IDs and tags (supports repeated duplication)**:
       - For each copy, scan `n = 1, 2, ...` to pick the lowest unused suffix such that `{orig_id}_c{n}` and `{orig_tag}-{n}` do not collide with any existing or already-allocated ID/tag in the draft.
       - Synthesized wiring objects use the same lowest-unused sequential index `n >= 1`: join streams `s_join_{n}` / `J-{n}`; parallel `Splitter`s `u_psplit_{n}` / `PS-{n}`; parallel `Mixer`s `u_pmix_{n}` / `PM-{n}`; parallel header/branch streams `s_pbr_{n}` / `PB-{n}`.
       - Validate every generated ID against `ID_PATTERN` (40-char max; overflow refuses with `id_invalid_length`) and every generated tag against `TAG_PATTERN` (32-char max; overflow refuses with `tag_invalid_length`) before mutating.
     - **Exact `MAX_OBJECTS = 60` budget check (pre-mutation)**:
       - `needed = copies * (len(members) + len(internal_streams) + len(utility_side_streams)) + wiring_objects`
       - Where `wiring_objects = copies` for `series` (the `copies` join streams), and for `parallel` with `N = copies + 1` total branches:
         `num_splitters = _cascade_node_count(N)` (recursive balanced 3-way partition matching the cascade below), `num_mixers = num_splitters`, `num_header_branch_streams = 2 * (N + num_splitters - 1)`, so `wiring_objects = num_splitters + num_mixers + num_header_branch_streams` (`N=2 -> 6`, `N=3 -> 8`, `N=4 -> 14`, `N=5 -> 20`, `N=6 -> 26`, `N=7 -> 28`).
       - If `current_objects + needed > MAX_OBJECTS`, refuse with `draft_too_large` naming `needed` and remaining slots.
     - **`series` mode**: chains copy `1..copies` after the source exit via join streams matching `exit.kind`; moves any existing outgoing stream from the source exit to the last copy's exit; offsets copy positions horizontally by template bounding-box width + 80.
     - **`parallel` mode**: creates `N = copies + 1` parallel branches (original + `copies` new branches) using an exact deterministic **ternary-first cascade** of 3-port `Splitter` units at the inlet and mirrored 3-port `Mixer` units at the outlet:
       - `N = 2`: 1 `Splitter` (`split_ratio_1 = 0.5, split_ratio_2 = 0.5`) and 1 `Mixer` (2 inlets used).
       - `N = 3`: 1 `Splitter` (`split_ratio_1 = 1/3, split_ratio_2 = 1/3`, remainder `1/3` on outlet 3) and 1 `Mixer` (3 inlets used).
       - `N >= 4`: partition `N` recursively into 3 child subtrees of sizes `s_i = N // 3 + (1 if i < N % 3 else 0)` for `i in (0, 1, 2)` with `split_ratio_1 = s_0 / N`, `split_ratio_2 = s_1 / N` (remainder `s_2 / N`); any child with `s_i == 1` connects directly to a branch, and any child with `s_i >= 2` recurses (e.g. `N = 4` partitions as `[2, 1, 1]`: root Splitter `0.5 / 0.25 / 0.25` + one 2-way child Splitter `0.5 / 0.5` -> exact `0.25` per branch; mirrored 2 Mixers at the outlet).
       - Rewires any existing incoming stream on the source entry to the head `Splitter` inlet (leaving it open if none existed, where normal `UNIT_INLET_MISSING` validation prompts the engineer to connect a feed) and any existing outgoing stream on the source exit to the tail `Mixer` outlet.
       - Offsets parallel branches vertically by template bounding-box height + 80.
     - **Ordinary copies**: duplicated units are NOT linked back to the source group; no sync mechanism exists. Each copy can be edited, re-grouped, or deleted independently. (Dynamic scenario per-unit overrides are not auto-synthesised for new copies; existing `dynamic_engine.py` topology rules apply unchanged.)

3. **Refusal codes** (each a `DraftError` leaving revision unchanged):
   `group_not_found`, `group_name_conflict`, `group_member_invalid`, `group_port_invalid`, `group_boundary_stream`, `duplicate_source_invalid`, `duplicate_count_invalid`, `draft_too_large`, `id_conflict`, `id_invalid_length`, `tag_conflict`, `tag_invalid_length`.

4. **AI tool wiring (`workspace_actions`, `broker_mcp.py`, `draft.py`)**:
   - Add `GroupUnitsAction`, `UngroupUnitsAction`, `DuplicateGroupAction` to `ProcessAction`, `_process_ops`, `service.py` action list/examples, and `_PROCESS_ACT_TOOL` schema (targeting by unit tags / group name), applied via `draft.apply_ops` so every AI action is recorded and undoable via `draft.restore`.
   - Expose `groups` summary in BOTH `draft.py::agent_view` (`jarvis_process_read`) and `workspace_actions/service.py::surface_brief`.

5. **Frontend UI**:
   - `frontend/src/components/process/GroupDuplicatePanel.tsx` (new) wired into `ProcessDraftEditor.tsx`:
     - "Group into node" control: checkbox list of units, group name, entry/exit port selectors (pre-filled when unambiguous), and create/ungroup/collapse buttons.
     - Collapsed group renders a single named group node on the canvas showing member count and expand button, anchoring external streams entering `entry` to the collapsed node's left inlet handle and external streams leaving `exit` to its right outlet handle; expanded group shows member units normally with a group frame/badge.
     - "Duplicate" control on any group or single unit: mode toggle (`Series` / `Parallel`), copy count (`NumericInput`), live object-budget preview (`needed / 60` using the exact formula above), and apply button.
   - Regenerate `frontend/src/api/generated` and `docs/MODULES.md`.

Out of scope (binding non-goals):
- "Sync copies" or live template-to-copy links (explicitly replaced by maintainer directive `L20261209133919-d5e0`).
- Cross-draft or cross-workspace reusable module libraries.
- Custom N-port (>3) DWSIM Splitter/Mixer unit types (parallel >3 branches uses the exact ternary-first cascade of existing 3-port `Splitter`/`Mixer` units).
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

- Deterministic IDs, tags, split ratios, cascade topology, and layout positions.
- Atomic patch application via `apply_ops`; every refusal leaves revision and digest unchanged.
- Grouping/ungrouping/collapsing never alters `content_digest` or marks converged runs stale.
- Duplicated copies are ordinary units/streams with identical initial values and zero hidden coupling.
- Generic public fixtures only.

## Acceptance criteria

1. `group_units` creates a named group of units with valid disjoint members and typed (`material`/`energy`) entry/exit ports, leaves `content_digest` unchanged and converged runs current, refuses invalid/overlapping members, invalid ports, boundary streams, or duplicate names without mutating the draft, removes the group when `entry`/`exit` or last member is deleted, and refuses `Connect` violating the group boundary.
2. `duplicate_group` in `series` mode on a multi-unit group (e.g. `Pump` + `PhotobioreactorT1` + `Valve`) creates `copies` ordinary copies preserving parameters, quantity sources, options, limits, model/hydraulics pins, internal streams, and non-entry/exit open-ended utility streams (excluding entry/exit boundary streams from cloning), connects them in series, supports repeated duplication with advancing `_c{n}`/`-{n}` suffixes, and moves any outgoing exit stream to the last copy; steady compile output matches a hand-built twin.
3. `duplicate_group` in `parallel` mode creates 2 branches (1 Splitter 0.5/0.5 + 1 Mixer), 3 branches (1 Splitter 1/3, 1/3, 1/3 + 1 Mixer), and 4 branches (ternary-first `[2, 1, 1]` cascade: 2 Splitters + 2 Mixers + 10 header/branch streams = 14 wiring objects, exact 0.25 flow per branch), rewiring inlet/outlet streams cleanly and refusing energy-port parallel or multi-port single-unit shorthand; steady compile output matches a hand-built twin.
4. `draft_too_large` refuses cleanly at the exact `MAX_OBJECTS = 60` boundary (60 accepted, 61 refused, counting utility/side streams and exact cascade wiring), and `id_invalid_length` (40-char) / `tag_invalid_length` (32-char) refuse cleanly without mutating the draft.
5. Duplicated units can be edited or deleted independently without affecting the original group or other copies; `ungroup_units` removes only the group record.
6. `jarvis_process_read` (`draft.agent_view`) and `surface_brief` expose `groups`; `jarvis_process_act` executes `group_units`, `duplicate_group` (series and parallel), and `ungroup_units`, and revision Undo (`draft.restore`) restores the prior draft cleanly.
7. Clean-profile AI browser walk (`e2e/process_group_duplicate_walk.mjs`) from `/` via visible controls groups units into a named node, collapses/expands it (with boundary streams anchored to the collapsed node), duplicates in series and in parallel, edits one copy independently, and verifies zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_process_group_duplicate_475.py`: all refusal codes, digest invariance on group/ungroup/collapse, entry/exit deletion & `Connect` boundary upkeep, series duplication + repeated duplication + hand-built compile parity, parallel 2/3/4-branch ternary-first cascade + exact split-ratio flow parity, energy-port refusal & multi-port single-unit refusal, `MAX_OBJECTS=60` exact boundary, `id_invalid_length`/`tag_invalid_length`, independent copy editing, and `jarvis_process_read` + `jarvis_process_act` + Undo.
- `frontend/tests/475-group-duplicate.mjs`: static assertions for `GroupDuplicatePanel`, `Group into node`, `Duplicate`, `Series`/`Parallel` controls, collapsed-node anchoring, and `ProcessDraftEditor` wiring.
- `e2e/process_group_duplicate_walk.mjs`: clean-profile browser walk with screenshots and summary JSON.

## Definition of done

Risk is medium (feature code with tests, no migration): acceptance criteria and offline tests pass, exact-head CI and browser walk pass, severe diff review GO, STATUS row updated.
