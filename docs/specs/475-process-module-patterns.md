# 475 — Process module patterns: named groups of units repeated N times

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer changed the operations: "Group into node" (select units, give the group a name) plus
"Duplicate" with the same values, usable in series or in parallel. These replace "repeat in series" and "sync copies".
Back to `planned` for a rewrite of the operations, scope and acceptance.

## Goal

In the Process editor the engineer marks a set of existing units and their internal streams as a named module (for
example a pump, a tube and a bend), declares where the module is entered and left, and repeats it N times in series.
The count stays editable: raising or lowering N adds or removes trailing copies, and "sync" copies the template's
settings onto every copy after a preview. The expansion is a deterministic draft operation into ordinary units and
streams, so the steady and dynamic engines, balances and every existing check run on the result unchanged.

## Why

How many modules a plant needs, and in which order unit types alternate, are open design questions answered by
comparing variants. Today each extra module is placed, connected and parameterised by hand, unit by unit, so a
variant with one more module costs minutes of clicking and invites copying mistakes. A generic module and repeat
operation serves every repeated layout: tube banks, stages of a cascade, alternating pump and reactor sections,
repeated heat-exchange or degassing sections, filtration trains. User-composed units from generic blocks and parallel
layouts build on this record in follow-on slices.

## Removes or replaces

Nothing.

## What you will see

Nell'ispettore di un'unità di Process c'è "Create module": scelgo con le caselle le unità che ne fanno parte, l'ingresso e l'uscita del modulo, e un nome.
Con "Repeat in series" indico quante copie voglio: Jarvis le aggiunge collegate una dopo l'altra, con gli stessi parametri; poi posso cambiare il numero di copie o premere "Sync copies" per riportare su tutte le impostazioni del modulo originale, vedendo prima cosa cambia.
Le copie sono unità normali: le apro, le modifico e le simulo come le altre.

## Code facts checked at `3125ab29`

- `backend/app/modules/process_stack/draft_models.py::DraftOp` is the discriminated union of draft operations; `PatchRequest` carries at most 64 operations; `MAX_OBJECTS` caps a draft at 60 objects; `TAG_PATTERN` limits tags to 32 characters.
- `backend/app/modules/process_stack/draft.py::apply_op` creates units (`AddUnit`, with registry defaults or a pinned Studio contract) and streams, and `Connect` refuses occupied ports and same-unit loops; `apply_ops` applies a patch atomically on a deep copy, so a failing operation leaves the draft unchanged.
- `backend/app/modules/process_stack/draft.py::empty_document` holds `objects` and `reactions`; `backend/app/modules/process_stack/draft.py::_content_projection` adds `schedules`, `controllers` and `scenarios` when absent before `content_digest`, so adding a key there would change the digest of every existing draft.
- `backend/app/modules/process_stack/draft.py::validate_document` produces the pre-run findings shown in the editor.
- `frontend/src/stages/ProcessDraftEditor.tsx` keeps a single selected object (`setSelectedId`) and renders the unit inspector in `renderUnitInspector`; draft edits go through its `apply` call with a list of operations. Its static test is `frontend/tests/155-process-draft.mjs`; backend draft tests start at `backend/tests/test_process_draft_155.py`.
- `backend/app/modules/process_stack/draft.py::projection` sends the editor an explicit list of document keys (`objects`, `reactions`, …), and counts as edits since a run every revision operation not in `backend/app/modules/process_stack/draft.py::LAYOUT_OPS` (`move`, `set_route`, `set_orientation`).
- Units store the hydraulics pin as `hydraulics_model`, the biological card or Studio pin as `model` (Studio units also carry `studio`), and orientation as `flip_x`/`flip_y`; streams store `x`, `y`, absolute `route` points and `spec` (feed specification and culture); `_content_projection` drops positions, routes and flips.
- `backend/app/modules/process_stack/draft_models.py` registers `Mixer` with three inlets and `Splitter` with three outlets, which limits parallel layouts and is why this slice is series only.

## Scope

In scope:

- **Module record.** A draft gains an optional top-level `patterns` map, written only when the first module is created
  and removed when the last one goes. It is added to `projection` and to `DraftProjection` in
  `frontend/src/api/processDraft.ts`, and stripped in `_content_projection`, so module bookkeeping never changes the
  content digest: only the units and streams a module operation adds, removes or changes do. A module has `id`, `name`
  (1–60 characters, unique in the draft), `members` (template unit ids, 1–12), `entry` and `exit` (a member unit and a
  port index of its inlets or outlets), `count` (the template is copy 1), and per later copy `objects` (template object
  id → copy object id) and `join` (the id of the stream joining the previous copy's exit to this copy's entry).
- **Copied set.** The module's streams are every material or energy stream with at least one end on a member and no
  end on a non-member unit (internal streams, feeds and product or duty streams with an open end), except the stream on
  the entry port (it stays the template's inlet; copies receive joins) and the stream on the exit port (the outgoing
  stream). `create_module` refuses with `module_boundary_stream` any other stream with one end on a member and one on a
  non-member.
- **Operations** added to `DraftOp`; each is validated in full before any change and applied inside `apply_ops`:
  - `create_module` (`name`, `members`, `entry`, `exit`). A bookkeeping operation: added beside `LAYOUT_OPS` to the
    set that does not count as an edit since a run.
  - `set_module_count` (`module`, `count` ≥ 1). The upper bound is `min(20, count + floor(free objects / objects per
    copy))` with `MAX_OBJECTS` = 60; a larger count is refused with `draft_too_large`, stating the objects needed and
    left. Raising appends copies. Each copy deep-copies every member unit and module stream except `id`, `tag`, `x`,
    `y` and `route` (dropped; the editor draws the default path); it keeps `flip_x`/`flip_y`, mode, parameters with
    their quantity sources, options, reactions, `model`, `hydraulics_model`, `studio` and stream `spec`. Copy ids are
    `{template id}_m{n}`, tags `{template tag}-{n}`; the join stream has id `{module id}_j{n}` and tag
    `{module name}-J{n}`, a material stream (or energy, matching the exit port) placed at the midpoint between the
    joined ports. Ids longer than `ID_PATTERN` allows, tags longer than 32 characters and any existing id or tag are
    refused with `id_conflict` or `tag_conflict` naming the object. Positions offset the template by its bounding-box
    width plus 80 units times `n - 1`. Whatever stream occupies the last copy's exit port and is not a join (with or
    without a target) moves to the new last copy's exit. Lowering deletes the trailing copies' objects and joins and
    moves that stream back to the new last copy's exit.
  - `sync_module` (`module`, `expected_revision`, optional `fields` from `settings` (mode, parameters and options as
    one), `reactions`, `model`, `hydraulics_model`; all when absent) overwrites those fields on every copy unit with
    the template's values. For Studio units `model` and `studio` are never synced; the preview lists them as "needs
    re-pin" through the existing `update_studio_unit`. Stream specifications and culture are not synced.
  - `delete_module` (`module`, `keep_copies`): removes the record; copies and joins stay as ordinary objects when
    `keep_copies` is true and are deleted otherwise.
- **Refusal codes**, each a `DraftError` naming its field: `module_not_found`, `module_name_conflict`,
  `module_member_invalid` (unknown, non-unit, duplicate or already in a module), `module_port_invalid` (entry or exit
  unit not a member, or port index out of range), `module_boundary_stream`, `module_count_invalid`, `draft_too_large`,
  `id_conflict`, `tag_conflict`, `module_revision_stale` (sync preview revision no longer the head).
- **Membership upkeep** inside existing operations: deleting a copy object or a join dissolves that copy and every later
  copy into ordinary objects (the record's `count` drops accordingly) and adds a finding; deleting a template member
  removes it from `members` (a module with no members is removed); renaming is free and tags are not re-derived.
- **Sync preview.** A read in `draft_routes.py` returns the head revision and, per copy and field, the values
  `sync_module` would change; `sync_module` carries that revision and is refused with `module_revision_stale` if the
  head moved.
- **Findings.** `validate_document` warns per module whose copies differ from the template in a syncable field, naming
  copies and fields.
- **View.** In the unit inspector, "Create module" opens a form with a checkbox per unit, entry and exit selectors and a
  name; a module member shows "Repeat in series" with a count field and its allowed maximum, "Sync copies" with the
  preview, and "Delete module" with a keep-copies choice. Labels are English like the rest of the editor.

Out of scope (binding non-goals):

- Parallel layouts and shared utilities feeding every copy (they need splitters and mixers beyond three ports).
- A library of modules reused across drafts or workspaces, and user-composed units from generic blocks with their own
  balance model.
- Assistant proposals that create or repeat modules (they follow the existing workspace action pattern later).
- Copying schedules, controllers or scenarios that reference template units; syncing stream specifications.
- Changes to the steady or dynamic engines; they see only expanded units and streams.

## Files likely touched

- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py` and a new
  `backend/app/modules/process_stack/modules.py` (expansion, sync preview), its offline tests
- `backend/app/modules/process_stack/draft_routes.py` (sync preview read), `backend/app/modules/process_stack/module.toml`
  (entrypoint `modules.py`), `frontend/src/api/processDraft.ts`
- `frontend/src/stages/ProcessDraftEditor.tsx`, a new `frontend/src/components/process/ModuleInspector.tsx`, their
  `.mjs` test (a new file is added to the `build` chain in `frontend/package.json`)
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts

## Design constraints

- Expansion is deterministic: the same draft and operation give the same ids, tags, positions and digests.
- Each operation is applied inside `apply_ops`, so a refusal at any step leaves the draft unchanged.
- No engine, compiler or balance code changes; the expanded draft must compile exactly as if drawn by hand.
- No schema migration: drafts are files under the data root and the new key is optional.
- Fixtures and tests use generic unit types and names only.

## Acceptance criteria

1. A module of a `Pump`, a `PhotobioreactorT1` and a `Valve` with two internal streams, a feed on the entry and a
   product stream with an open end on the exit, repeated to count 3, yields copies with ids `{id}_m2`, `{id}_m3`, tags
   `-2`, `-3`, identical settings and sources, joins `{module}_j2`, `{module}_j3`, and the product stream leaving copy
   3; compile output and findings equal those of a hand-built twin fixture.
2. Lowering the count from 3 to 2 deletes copy 3 and its join and moves the product stream back to copy 2; raising it
   again reproduces criterion 1 exactly; with an object tagged like a copy added in between, raising is refused with
   `tag_conflict` and the revision is unchanged.
3. `create_module` and `delete_module` with `keep_copies` leave the content digest unchanged and a converged run
   current; a draft without modules keeps its digest; restore and fork carry the module record.
4. Changing a template parameter makes `validate_document` warn about the copies; the preview lists exactly the changed
   fields per copy; `sync_module` clears the warning; a directly edited copy keeps its edit until synced; a Studio
   member's pin is listed as "needs re-pin" and not overwritten; a stale preview revision is refused.
5. Each refusal code in Scope is returned with its field and leaves the revision unchanged; `draft_too_large` is tested
   at the exact boundary (60 objects accepted, 61 refused).
6. Deleting a unit of copy 2 dissolves copies 2 and 3 into ordinary objects with a finding; deleting a template member
   shrinks `members`.
7. From a clean browser profile at `/`, visible controls lead to Process, create a module from three units, repeat it
   to three copies, change a template parameter, preview and apply "Sync copies", and the walk records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–6, including a Studio unit member and an energy stream.
- Frontend `.mjs` test for the module controls and labels.
- The `e2e/` browser walk for criterion 7, with its evidence directory, before maintainer review.

## Definition of done

Risk is medium (feature code with tests, no migration): acceptance criteria and offline tests pass on the
implementation head; exact-head CI and the browser walk pass; one severe review of the diff is addressed; the registry
row is updated and the follow-ons (parallel layouts and shared utilities, cross-draft module library, user-composed
units, assistant proposals) are reported.
