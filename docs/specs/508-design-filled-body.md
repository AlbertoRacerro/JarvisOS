# 508 — Direct Creation of Filled Bodies in Design

Status: draft
Depends on: 466
Per il maintainer: creare e modificare un corpo pieno (cilindro, scatola, sfera) direttamente nella schermata CAD di Design, senza passare dalla chat, e usarlo nella CFD.

## Goal

In Design → Geometry the engineer adds a filled body (box, cylinder or sphere), types its dimensions, position and
direction, and rebuilds. The result is an ordinary attached geometry candidate holding the same `draft_body` part the
assistant already creates from a chat sketch, with the same parameters and the same validation. Each body shows whether
the user or the assistant made it, every edit can be undone, and a candidate holding one filled body (or two, for an
enclosure plus an internal body) is accepted by Design → CFD → Mesh as a native candidate.

## Why

Today a filled body can only come from an assistant chat sketch (Spec 466); the feature inspector builds hollow tube
parts only. A user who wants a one-part filled cylinder for the single-body CFD path (Spec 506 criterion 5) or an
enclosure and internal body (Specs 478, 491) must ask the chat and cannot then edit the numbers except through further
chat edits. This is the first step toward direct modelling in the CAD screen: a handful of exact primitives, edited with
visible controls, no new kernel.

## Removes or replaces

Nothing is removed. The inspector's "attached geometry has no editable feature list" fallback (a chat-made `draft_body`
candidate cannot be edited) is replaced by an editable list for candidates made only of filled bodies. Spec 466's chat
paths (`render_sketch`, `create_draft`, `replace_part`) are unchanged.

## What you will see

1. In Design → Geometry c'è un pulsante "Add filled body": scegli scatola, cilindro o sfera e scrivi misure, posizione e direzione.
2. Ogni corpo mostra se l'ha fatto l'utente o l'assistente; "Rebuild geometry" lo ricostruisce e "Undo" torna indietro.
3. In CFD → Mesh il corpo pieno compare come parte del candidato, pronto per assegnare ingresso, uscita e pareti.

## Code facts checked at `8e78e148`

Filled body (`draft_body`) as it exists:
- `backend/app/modules/bluecad/spec.py::SUPPORTED_PART_KINDS` includes `draft_body`.
- `backend/app/modules/bluecad/spec.py::_validate_draft_body` requires a `label` (1–60 printable, non-blank) and `params.shape` in `box` (`size_x`, `size_y`, `size_z`), `cylinder` (`diameter`, `length`) or `sphere` (`diameter`); no other keys; every dimension finite and between `_DRAFT_DIM_MIN` and `_DRAFT_DIM_MAX` mm (spec 466 states 0.1–100000; the constants were not re-read).
- `backend/app/modules/bluecad/spec.py::_validate_part` allows `label` only on `draft_body`; `_validate_connection` refuses a connection naming a `draft_body`; `_validate_frame` requires `origin` and a non-zero `direction`, both 3-number arrays.
- `backend/app/modules/bluecad/builders.py::_build_draft_body` builds the box centred on the origin, the cylinder centred with its axis along local x, the sphere centred, all in mm, with no ports.
- `backend/app/modules/bluecad/assembly.py::_frame_placement` returns a plain yaw angle when `direction[2] == 0`, else a full 3D rotation matrix (x axis = direction, z axis = global z projected perpendicular to it, global y when vertical).

Assistant path (the parameters the user must also get):
- `backend/app/modules/workspace_actions/models.py::CreateDraftAction` and `CadSketchPartInput` carry `part_id`, `kind`, `label`, `params`, `frame` and `source` (`stored` or `assumed`).
- `backend/app/modules/workspace_actions/bluecad_actions.py::create_draft_from_sketch` writes the spec with a top-level `draft` note through `_create_candidate`, which inserts a `bluecad_candidates` row with `origin='agent_action'` and notes `actor=<kind>`.
- `backend/app/modules/workspace_actions/bluecad_actions.py::_transform` implements `set_part_param` (mm, cm, m), `move_part`, `delete_part` and `replace_part` on a derived child candidate; this is how the assistant edits an existing body.

Design inspector and candidate attachment:
- `backend/app/modules/bluecad/feature_history.py::FeatureStep` has `kind: Literal["tube_run","bend","manifold","serpentine"]`, `params`, optional `frame` and `connect_to`, `extra="forbid"`; `_PARAMS` lists the allowed param keys per kind and `_resolved` refuses any other set.
- `backend/app/modules/bluecad/feature_history.py::compile_feature_sequence` turns enabled features into parts and connections and canonicalises the spec; it never emits `draft` or `label`.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` returns `None` for any single part whose kind is not `tube_run`, `bend` or `manifold`, so a chat-made `draft_body` candidate has no editable feature list.
- `backend/app/modules/bluecad/feature_history.py::create_feature_history_candidate` inserts a candidate with `origin='feature_history'` and builds it through `build_geometry_candidate`.
- `backend/app/modules/workspaces/design_components.py::put_component_feature_history` builds the candidate, attaches it to the component (`design_component_geometry`), upserts `design_component_feature_history` (stores `sequence_json`, `updated_by="local-user"`, bumps `revision`) and logs `DesignComponentFeatureHistoryApplied`. `get_component_feature_history` returns the stored or synthesized sequence. No column change is needed for a new feature kind (free JSON).
- `backend/app/modules/workspaces/design_components.py::attach_component_geometry` attaches any valid candidate; `_attached_geometry_spec` reads the attached candidate's raw spec.
- `frontend/src/pages/DesignFeatureInspector.tsx::DesignFeatureInspector` (default export) holds `KINDS` (four hollow kinds), `featureDraftProblem` (client ranges), `toSequence`, a session `undoStack` (each Undo re-PUTs the previous sequence) and per-feature position X/Y/Z plus plan heading only; a tilted `direction` is preserved but not editable. Its `CONNECTABLE` set holds the three connectable hollow kinds.
- `frontend/src/api/designProject.ts::FeatureKind` and `FeatureStep` type the sequence by hand; `putComponentFeatureHistory` sends it.
- `frontend/src/pages/DesignProject.tsx` mounts the inspector under the Geometry node and lists valid candidates in "Attach BlueCad candidate" (`listBluecadCandidates`, status `valid`), labelled by the first 80 characters of `brief_text`.
- `frontend/src/components/bluecad/BluecadWorkbench.tsx` shows "Replace with…" for a `draft_body` part in the CAD workbench sidecar.

CFD usability (checked by reading, not by a run):
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::native_candidate_solids` canonicalises the spec, requires exactly two parts and no connections (Spec 506 relaxes it to one or two), assembles them and uses `_frame_placement` for the transform, so a `draft_body` with a 3D direction is already placed correctly.
- `backend/app/modules/workspaces/design_mesh.py::component_mesh_faces` calls `native_candidate_solids` on `_attached_geometry_spec`; neither this module nor `design_generic_cfd.py` refers to `draft_body` or the spec's `draft` key (grep found no match), so the generic path does not refuse a `draft_body`.
- Refusals that do name `draft_body` and stay as they are: `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` (legacy pipe path), `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` (Gmsh mesh/FEM), `backend/app/modules/bluecad/routes.py::_refuse_draft_or_placeholders` (promote and slicer hand-off). Their wording says "placeholders".

Not checked: the numeric values of `_DRAFT_DIM_MIN`/`_DRAFT_DIM_MAX`; whether the Process-linked component path reads the attached spec through `derive_fluid_domain` in a way that surfaces an error for a filled body (`_current_fluid_domain` in `design_components.py`); whether the chat read tool lists feature-history candidates by `origin`.

## Capability map entries touched

- `backend/app/modules/bluecad/feature_history.py`: `wired` (same consumers; one new feature kind).
- `PUT .../components/{component_id}/geometry/feature-history` and `GET` of the same path: `wired`; the payload accepts the new kind.
- `jarvis_cad_draft_read` (lists candidates with their parts): `wired`, unchanged; it must list a user-made filled body like any candidate (see criterion 7).

## Scope

In scope:
- A new feature kind `filled_body` in `feature_sequence_v1`, compiled to one `draft_body` part with the same validation as the chat path (the compiler calls `canonicalize_geometry_spec`; no second validator).
- The inspector control "Add filled body" with these editable parameters, all of them, and nothing hidden:
  - `label`: text, 1–60 printable characters (the part label; default `Body 1`, `Body 2`, …).
  - `shape`: select `box`, `cylinder`, `sphere`.
  - box: `size_x`, `size_y`, `size_z` (mm); cylinder: `diameter`, `length` (mm); sphere: `diameter` (mm). Range as `_validate_draft_body` (client message shows the server range).
  - `origin` X, Y, Z (mm): the body centre.
  - `direction` X, Y, Z (non-zero vector): the cylinder axis and the box local x. The inspector shows the full vector for a filled body, not only a plan heading, with the rule beside it (box local z is global z projected perpendicular to the direction, global y when vertical).
  - `enabled` (as for every feature).
  - `part_id` is the `feature_id` (same rule as other features, `^[a-zA-Z0-9_-]+$`), shown, not editable after creation.
  - Not editable, with reasons: `connect_to` and ports (a filled body has no ports and the spec refuses connections to it); spec-level `draft` note and `declared` (not part of a direct body; the user-made candidate carries no `draft`).
- Provenance: each filled-body feature stores `created_by` (`user` or `assistant`) in the sequence only (never in the GeometrySpec). A body made in the inspector is `user`. When the inspector opens a candidate that came from the assistant (`origin='agent_action'`) and holds only `draft_body` parts, the synthesized feature list marks them `assistant`; the first rebuild keeps that mark per body and the history row's `updated_by` and revision record the user rebuild. The inspector shows a "You" or "Assistant" badge per body and the candidate origin in the lineage line.
- Editing and undo: edit, remove and add use the existing inspector flow (rebuild → new candidate attached, parent kept as `parent_candidate_id`), and the existing session Undo re-applies the previous sequence.
- Synthesis: `synthesize_feature_sequence_from_spec` returns a feature list for a spec made only of `draft_body` parts with no connections (any count up to the existing feature limits), so a chat-made body becomes editable from the inspector. A mix of `draft_body` and hollow parts keeps today's behaviour (no editable list).
- CFD use: a candidate of one or two filled bodies attaches to the component and is read by Design → CFD → Mesh (`component_mesh_faces`) with no change to the CFD modules. With Spec 506 merged, one filled cylinder is a one-part enclosure; without it, two filled bodies (enclosure and internal body) are mappable under Specs 478 and 491 as today.
- Assistant parity: the chat read tool shows a user-made filled body with its parameters, and a chat `set_part_param` / `move_part` edit works on it (same part shape as today).

Out of scope (binding non-goals):
- Sketch, extrude, cut, fillet, boolean operations, imported solids, any new CAD kernel or dependency.
- More primitive shapes (cone, torus, polygonal prisms) and more than the three `draft_body` shapes.
- Changing the CFD, mesh or FEM modules, the legacy `derive_fluid_domain`, and the existing "placeholder" refusals for Gmsh meshing, promote and slicer hand-off. A filled body made on purpose is still refused there with the placeholder wording; PARK in `docs/FUTURE_IMPROVEMENTS.md` the question of separating a placeholder from a deliberate body (a spec-level marker) and of letting these paths accept deliberate bodies.
- The viewport drag handle for filled bodies (the current marker handles heading only); PARK it.
- A SQLite migration, a new column or table, new routes, and changes to the chat tools' schemas.
- Windows launchers, and any `_conformance` test.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing. About 6 source files and 5 test files.

- `backend/app/modules/bluecad/feature_history.py` (`FeatureStep`, `_PARAMS`, `compile_feature_sequence`, `synthesize_feature_sequence_from_spec`)
- `backend/app/modules/workspaces/design_components.py` (only if the read must expose the candidate origin; otherwise untouched)
- `frontend/src/pages/DesignFeatureInspector.tsx`, `frontend/src/api/designProject.ts`
- `frontend/src/api/generated` (regenerated by `scripts/generate_frontend_contracts.py` if the request model feeds it)
- `frontend/tests/` (the existing `235_feature_inspector.test.mjs` literals, plus one new file added to the `build` chain in `frontend/package.json`)
- `backend/tests/test_234_geometry_feature_history.py` or a new `test_508_filled_body_feature.py`
- `e2e/design_filled_body_walk.mjs` (new walk), `e2e/README.md` row
- `docs/MODULES.md` (generated), the touched `module.toml` files if their purpose text changes

## Design constraints

- One validator: the compiler produces a spec and `canonicalize_geometry_spec` validates it. The inspector's client ranges mirror, never replace, the server refusals; a refusal shows the server message.
- Identity: sequences and candidates with no `filled_body` feature compile to byte-identical specs and digests as before; an existing stored `design_component_feature_history` row loads unchanged. `FeatureStep.params` for the four hollow kinds is untouched.
- A user-made body is a geometry-spec `draft_body` with `label` and `frame`; the spec carries no `draft` key, so it has no "Draft" mark and no "Use as starting point" step is needed.
- Units are mm throughout; the inspector shows the unit on every dimension label. No implicit conversion.
- Provenance is data, not decoration: `created_by` is stored in `sequence_json`, shown in the UI, and never inferred from a name. A missing value on an old row reads as `user` only for a sequence that contains a `filled_body` feature, which cannot exist before this spec.
- No new dependency, no schema change (`sequence_json` is free JSON); confirm by running `backend/tests/test_migration_discipline.py` unchanged.
- Native settings rule (`AGENTS.md`): every parameter the assistant can set on a `draft_body` is editable in the inspector (list above); nothing AI-selectable is hidden.
- Public repository: generic names only (`Body 1`, `column`, `pipe`); no private project content.

## Acceptance criteria

1. **Compile.** A `filled_body` feature of each shape (box, cylinder, sphere) with a frame compiles to a `draft_body` part whose `label`, `params` and `frame` equal the inputs; invalid dimensions, an unknown shape, a missing or overlong label, a zero direction, extra param keys and a `connect_to` on a filled body are refused with the same messages and paths the chat path gives.
2. **Direct creation.** From Design → Geometry, with visible controls only, a user adds a cylinder (diameter 10 mm, length 300 mm), rebuilds, and the component has an attached valid candidate whose spec holds one `draft_body` cylinder with those values; the 3D viewer shows it.
3. **Every parameter editable.** Each parameter listed in Scope is a visible control with its unit; changing one and rebuilding creates a new candidate (the previous one stays as its parent) and the viewer shows the change; a tilted direction (`direction[2] != 0`) is editable and rebuilt through `_frame_placement`.
4. **Undo.** After a rebuild, "Undo" re-attaches the previous sequence; adding, editing and removing a body are each undone in order within the session.
5. **Provenance.** A body made in the inspector shows "You"; a chat-made `draft_body` candidate attached to the component shows its bodies as "Assistant" and becomes editable; after the user rebuilds it, each body keeps its own badge and the history revision and `updated_by` change.
6. **Identity.** Existing feature-history rows and sequences without `filled_body` compile to the same spec JSON and digest as on master (a pinned literal recorded before the change).
7. **Assistant parity.** The chat read tool lists the user-made body with the same part fields as a chat-made body, and a chat `set_part_param` of its `diameter` derives a valid child candidate.
8. **CFD candidate.** The attached one-cylinder candidate is read by `GET .../cfd-mesh/faces` without a refusal (when Spec 506 is merged it returns the one solid with its three faces; before 506 it is refused with the existing `source_unsupported` for the part count, which is the known limit and is recorded, not worked around). A two-body (box enclosure plus internal box) candidate made in the inspector is accepted by the same call today.
9. **Browser walk from `/`.** From a clean profile at `/`, using visible controls only: open Design, add a component, open Geometry, add a filled body of shape cylinder with diameter 10 mm and length 300 mm along an axis, rebuild, see the viewer and the "You" badge, change the length, Undo, then open CFD → Mesh and see the body's faces and map inlet, outlet and wall for it (the full mesh run needs Spec 506 and is covered by its walk). The walk checks the three "What you will see" lines, zero page errors and zero HTTP 5xx, and its evidence directory is attached before the maintainer is asked to look.

## Required tests

Offline, with the fake pack and no provider.

- `backend/tests/test_234_geometry_feature_history.py` or `test_508_filled_body_feature.py`: compile of each shape; every refusal in criterion 1; frame with `direction[2] != 0`; two filled bodies in one sequence; `connect_to` refused; `created_by` kept and required for `filled_body`; a pinned golden spec/digest for a sequence without `filled_body` (criterion 6).
- Synthesis: a spec of only `draft_body` parts yields a feature list that recompiles to the same spec; a mix with hollow parts yields `None`; a chat-made candidate (`origin='agent_action'`) marks bodies `assistant`.
- Route test with the real sqlite fixture: `PUT .../geometry/feature-history` with a `filled_body` attaches a valid candidate, bumps `revision`, writes the event, and a second PUT keeps the previous candidate as `parent_candidate_id`; a failing build leaves the previous geometry attached.
- `test_cad_draft_bodies_466.py`-style: a `set_part_param` chat edit of a feature-history candidate holding a `draft_body` derives a valid child; the 466 refusals (promote, slicer, mesh, legacy fluid domain) still fire for it, with the same messages.
- CFD read: `component_mesh_faces` on an attached two-filled-body candidate returns both solids with faces and a digest; on one body it returns the existing refusal until Spec 506 lands.
- Frontend `.mjs`: `featureDraftProblem` (or its successor) accepts and refuses filled-body values with the server ranges; the strings "Add filled body", "You", "Assistant", the unit labels and the direction fields; `toSequence` writes `created_by`; the new file is in the `package.json` `build` chain; `235_feature_inspector.test.mjs` literals updated.
- Real-environment evidence (not a unit test): the criterion 9 walk.

## Definition of done

Test gate green (see `AGENTS.md`), including `scripts/gen_modules.py` and `scripts/generate_frontend_contracts.py --check`; acceptance criteria met with the walk; one severe review of the diff (Medium: no migration, no solver or egress change); spec status updated.
