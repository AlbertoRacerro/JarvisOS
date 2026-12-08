# 475 — Process module patterns: named groups of units repeated N times

Status: draft
Depends on: none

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

Nell'ispettore di un'unità di Process c'è "Crea modulo": scelgo con le caselle le unità che ne fanno parte, l'ingresso e l'uscita del modulo, e un nome.
Con "Ripeti in serie" indico quante copie voglio: Jarvis le aggiunge collegate una dopo l'altra, con gli stessi parametri; poi posso cambiare il numero di copie o premere "Allinea copie" per riportare su tutte le impostazioni del modulo originale, vedendo prima cosa cambia.
Le copie sono unità normali: le apro, le modifico e le simulo come le altre.

## Code facts checked at `3125ab29`

- `backend/app/modules/process_stack/draft_models.py::DraftOp` is the discriminated union of draft operations; `PatchRequest` carries at most 64 operations; `MAX_OBJECTS` caps a draft at 60 objects; `TAG_PATTERN` limits tags to 32 characters.
- `backend/app/modules/process_stack/draft.py::apply_op` creates units (`AddUnit`, with registry defaults or a pinned Studio contract) and streams, and `Connect` refuses occupied ports and same-unit loops; `apply_ops` applies a patch atomically on a deep copy, so a failing operation leaves the draft unchanged.
- `backend/app/modules/process_stack/draft.py::empty_document` holds `objects` and `reactions`; `draft.py::_content_projection` adds `schedules`, `controllers` and `scenarios` when absent before `content_digest`, so adding a key there would change the digest of every existing draft.
- `backend/app/modules/process_stack/draft.py::validate_document` produces the pre-run findings shown in the editor.
- `frontend/src/stages/ProcessDraftEditor.tsx` keeps a single selected object (`setSelectedId`) and renders the unit inspector in `renderUnitInspector`; draft edits go through its `apply` call with a list of operations. Its static test is `frontend/tests/155-process-draft.mjs`; backend draft tests start at `backend/tests/test_process_draft_155.py`.
- `backend/app/modules/process_stack/draft_models.py` registers `Mixer` with three inlets and `Splitter` with three outlets, which limits parallel layouts and is why this slice is series only.

## Scope

In scope:

- **Module record.** A draft gains an optional top-level `patterns` map, written only when the first module is created
  and removed when the last one is deleted, so drafts without modules keep their content digest. A module has `id`,
  `name` (1–60 characters, unique in the draft), `members` (template unit ids, 1–12), `entry` and `exit` (each a member
  unit and a port index of that unit's inlets or outlets), `count` (1–20, the template counts as copy 1) and `copies`
  (for each copy after the first, a map from template object id to copy object id).
- **Operations** added to `DraftOp`, each validated before any change:
  - `create_module` (`name`, `members`, `entry`, `exit`): members must be units of the draft not already in a module;
    entry must be a free inlet port and exit an outlet port of members. Internal streams are the streams whose two ends
    are both members; they belong to the template.
  - `set_module_count` (`module`, `count`): raising the count appends copies in series. Each copy deep-copies every
    template unit and internal stream except `id`, `tag` and position: mode, parameters with their quantity sources,
    options, reactions, model and hydraulics pins, Studio pins and stream specifications. Tags are the template tag
    plus `-{n}` (refused with `tag_conflict` if taken or longer than 32 characters); positions offset the template by
    the template's bounding-box width plus a fixed gap times the copy index. A new stream joins the previous copy's
    exit port to the new copy's entry port. If the previous last copy's exit had an outgoing stream to a unit outside
    the module, that stream is moved to the new last copy's exit. Lowering the count deletes the trailing copies with
    their internal streams and joining streams and moves the outgoing stream back to the new last copy. The template
    is never deleted by a count change.
  - `sync_module` (`module`, optional `fields` from `params`, `options`, `reactions`, `model`, `hydraulics`, `mode`;
    all when absent): overwrites those fields on every copy with the template's values. Studio pins are synced only by
    re-pinning through the existing `update_studio_unit` rule.
  - `delete_module` (`module`, `keep_copies`): removes the record; copies stay as ordinary units when `keep_copies`
    is true and are deleted with their internal and joining streams otherwise.
- **Refusals**, each a `DraftError` naming its field: unknown or duplicate member, member already in a module, entry or
  exit port that does not exist or is occupied inside the module, `count` out of range, a count change that would
  exceed `MAX_OBJECTS` (the message states how many objects the change needs and how many are left), a tag conflict,
  and an unknown module.
- **Membership upkeep.** Deleting a template or copy unit through the existing `delete` operation removes it from the
  module record; a module left with no template member is removed with a finding. Editing a copy directly is allowed
  and is not overwritten until an explicit `sync_module`.
- **Preview of a sync.** A read in `draft.py` returns, per copy and field, the values `sync_module` would change, and
  the editor shows it before applying.
- **Findings.** `validate_document` adds a warning per module whose copies differ from the template in any synced
  field, naming the copies and fields, so a stale copy is visible before a run.
- **View.** In the unit inspector, "Crea modulo" opens a form with a checkbox per unit, entry and exit selectors and a
  name; a module's members show "Ripeti in serie" with a count field, "Allinea copie" (with the preview) and "Elimina
  modulo" with the keep-copies choice. Labels are added to `frontend/tests/155-process-draft.mjs` or a new `.mjs`
  test added to the `build` chain.

Out of scope (binding non-goals):

- Parallel layouts and shared utilities feeding every copy (they need splitters and mixers beyond three ports).
- A library of modules reused across drafts or workspaces, and user-composed units from generic blocks with their own
  balance model.
- Assistant proposals that create or repeat modules (they follow the existing workspace action pattern later).
- Copying schedules, controllers or scenarios that reference template units.
- Changes to the steady or dynamic engines; they see only expanded units and streams.

## Files likely touched

- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py` and a new
  `backend/app/modules/process_stack/modules.py` (expansion, sync preview), its offline tests
- `backend/app/modules/process_stack/draft_routes.py` (sync preview read), `frontend/src/api/processDraft.ts`
- `frontend/src/stages/ProcessDraftEditor.tsx`, a new `frontend/src/components/process/ModuleInspector.tsx`, their
  `.mjs` test
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts

## Design constraints

- Expansion is deterministic: the same draft and operation give the same ids, tags, positions and digests.
- Each operation is applied inside `apply_ops`, so a refusal at any step leaves the draft unchanged.
- No engine, compiler or balance code changes; the expanded draft must compile exactly as if drawn by hand.
- No schema migration: drafts are files under the data root and the new key is optional.
- Fixtures and tests use generic unit types and names only.

## Acceptance criteria

1. A module of a `Pump`, a `PhotobioreactorT1` and a `Valve` with two internal streams, repeated to count 3, yields two copies with
   tags `-2` and `-3`, identical parameters and sources, two joining streams, and the template's former outgoing
   stream leaving copy 3; the draft validates and compiles with the same findings as the same layout drawn by hand.
2. Lowering the count from 3 to 2 deletes copy 3 with its streams and moves the outgoing stream back to copy 2;
   raising it again reproduces the ids and tags of criterion 1.
3. Changing a template parameter makes `validate_document` warn about the copies; the sync preview lists exactly the
   changed fields per copy; `sync_module` clears the warning; a directly edited copy keeps its edit until synced.
4. Each refusal in Scope returns its code and field and leaves the draft revision unchanged, including a count that
   would exceed `MAX_OBJECTS`.
5. A draft without modules keeps its content digest; deleting a module with `keep_copies` leaves ordinary units and
   removes `patterns` when it was the last module.
6. From a clean browser profile at `/`, visible controls lead to Process, create a module from three units, repeat it
   to three copies, change a template parameter, preview and apply "Allinea copie", and the walk records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–5, including a Studio unit member and a stream with a feed
  specification.
- Frontend `.mjs` test for the module controls and labels.
- The `e2e/` browser walk for criterion 6, with its evidence directory, before maintainer review.

## Definition of done

Risk is medium (feature code with tests, no migration): acceptance criteria and offline tests pass on the
implementation head; exact-head CI and the browser walk pass; one severe review of the diff is addressed; the registry
row is updated and the follow-ons (parallel layouts and shared utilities, cross-draft module library, user-composed
units, assistant proposals) are reported.
