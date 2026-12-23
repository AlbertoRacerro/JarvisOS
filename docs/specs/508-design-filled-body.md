# 508 — Direct Creation of Filled Bodies in Design

Status: ready
Depends on: 466, 506
Per il maintainer: creare e modificare un corpo pieno (cilindro, scatola, sfera) direttamente nella schermata CAD di Design, senza passare dalla chat, e usarlo nella CFD.

## Goal

In Design → Geometry the engineer adds a filled body (box, cylinder or sphere), types its dimensions, position and
direction, and rebuilds. The result is an ordinary attached geometry candidate holding the same `draft_body` part the
assistant already creates from a chat sketch, with the same parameters and the same validation. Each body shows whether
the user or the assistant made it (no badge when that cannot be established), every edit can be undone, and a candidate
holding one filled body (or two, for an enclosure plus an internal body) is accepted by Design → CFD → Mesh as a native
candidate.

## Why

Today a filled body can only come from an assistant chat sketch (Spec 466); the feature inspector builds hollow tube
parts only. A user who wants a one-part filled cylinder for the single-body CFD path (Spec 506 criterion 5) or an
enclosure and internal body (Specs 478, 491) must ask the chat and cannot then edit the numbers except through further
chat edits. This is the first step toward direct modelling in the CAD screen: a handful of exact primitives, edited with
visible controls, no new kernel.

Spec 506 is a hard dependency: the point of the walk is a single filled pipe made on screen and mapped in CFD, and the
mesh path on master refuses a one-part candidate.

## Removes or replaces

Nothing is removed. The inspector's "attached geometry has no editable feature list" fallback (a chat-made `draft_body`
candidate cannot be edited) is replaced by an editable list for candidates made only of filled bodies. The rule "a stored
feature history is always what the inspector shows" is narrowed for one case (see Scope, stored history). Spec 466's chat
paths (`render_sketch`, `create_draft`, `replace_part`) are unchanged.

## What you will see

1. In Design → Geometry c'è un pulsante "Add filled body": scegli scatola, cilindro o sfera e scrivi misure, posizione e direzione.
2. Ogni corpo mostra se l'ha fatto l'utente o l'assistente (senza etichetta se non si può stabilire); "Rebuild geometry" lo ricostruisce e "Undo" torna indietro.
3. In CFD → Mesh il corpo pieno compare come parte del candidato, pronto per assegnare ingresso, uscita e pareti.

## Code facts checked at `8e78e148`

Filled body (`draft_body`) as it exists:
- `backend/app/modules/bluecad/spec.py::SUPPORTED_PART_KINDS` includes `draft_body`.
- `backend/app/modules/bluecad/spec.py::_validate_draft_body` requires a `label` (1–60 printable, non-blank) and `params.shape` in `box` (`size_x`, `size_y`, `size_z`), `cylinder` (`diameter`, `length`) or `sphere` (`diameter`); no other keys; every dimension finite and between `_DRAFT_DIM_MIN` (0.1) and `_DRAFT_DIM_MAX` (100000) mm.
- `backend/app/modules/bluecad/spec.py::_validate_draft` accepts a top-level `draft` with only `note` (1–400 characters).
- `backend/app/modules/bluecad/spec.py::_validate_part` allows `label` only on `draft_body`; `_validate_connection` refuses a connection naming a `draft_body`; `_validate_frame` requires `origin` and a non-zero `direction`, both 3-number arrays.
- `backend/app/modules/bluecad/builders.py::_build_draft_body` builds the box centred on the origin, the cylinder centred with its axis along local x, the sphere centred, all in mm, with no ports.
- `backend/app/modules/bluecad/assembly.py::_frame_placement` returns a plain yaw angle when `direction[2] == 0`, else a full 3D rotation matrix (x axis = direction, z axis = global z projected perpendicular to it, global y when vertical).

Assistant path (the parameters the user must also get):
- `backend/app/modules/workspace_actions/models.py::CreateDraftAction` and `CadSketchPartInput` carry `part_id`, `kind`, `label`, `params`, `frame` and `source` (`stored` or `assumed`).
- `backend/app/modules/workspace_actions/bluecad_actions.py::_verify_and_build_draft_spec` adds a top-level `draft` note to every chat sketch and draft, so every chat-made filled body carries it (`create_draft_from_sketch` keeps or adds it).
- `backend/app/modules/workspace_actions/bluecad_actions.py::_create_candidate` inserts `origin='agent_action'` for every action-path candidate, including the UI buttons (`replace_part_in_candidate`, `create_draft_from_sketch`, `use_draft_as_starting_point`), which all pass `kind="local"`. The thread id (`ui-replace-part`, `sketch-promote`, `starting-point`) is not stored on the candidate; `notes` holds only `actor=<kind>` and the request digest. So neither `origin` nor the actor says who made a body.
- The other writers of `bluecad_candidates` are `backend/app/modules/bluecad/loop.py::create_bluecad_candidate` (`origin='ai'`, model output), `backend/app/modules/bluecad/template.py::create_template_candidate` (`'template'`, emits no `draft_body`) and `backend/app/modules/bluecad/feature_history.py::create_feature_history_candidate` (`'feature_history'`). No route lets a user author a raw spec.
- `backend/app/modules/workspace_actions/bluecad_actions.py::_transform` implements `set_part_param` (mm, cm, m), `move_part`, `delete_part` and `replace_part` on a derived child candidate; this is how the assistant edits an existing body.

Design inspector and candidate attachment:
- `backend/app/modules/bluecad/feature_history.py::FeatureStep` has `kind: Literal["tube_run","bend","manifold","serpentine"]`, `params`, optional `frame` and `connect_to`, `extra="forbid"`; `_PARAMS` lists the allowed param keys per kind and `_resolved` refuses any other set and any value that is not a finite number or a `$param` reference. `FeatureSequence.features` has no maximum length; `feature_id` must match `^[a-zA-Z0-9_-]+$`, while a spec `part_id` is any non-empty string (`CadSketchPartInput` caps it at 64 characters).
- `backend/app/modules/bluecad/feature_history.py::compile_feature_sequence` turns enabled features into parts and connections and canonicalises the spec (named `feature_history`); it never emits `draft` or `label`. The sequence digest is the sha256 of `seq.model_dump(mode="json")`.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` returns `None` for any single part whose kind is not `tube_run`, `bend` or `manifold`, so a chat-made `draft_body` candidate has no editable feature list.
- `backend/app/modules/bluecad/feature_history.py::create_feature_history_candidate` inserts a candidate with `origin='feature_history'` and builds it through `build_geometry_candidate`.
- `backend/app/modules/workspaces/design_components.py::put_component_feature_history` builds the candidate, attaches it to the component (`design_component_geometry`), upserts `design_component_feature_history` (stores `sequence_json`, `updated_by="local-user"`, bumps `revision`) and logs `DesignComponentFeatureHistoryApplied`. `get_component_feature_history` returns the stored row whenever one exists (flagged `stale_against_attached_candidate` when another candidate is attached) and synthesizes from the attached spec only when there is no row; it never reads `origin`. No column change is needed for a new feature kind (free JSON).
- `backend/app/modules/workspaces/design_components.py::attach_component_geometry` attaches any valid candidate; `_attached_geometry_spec` reads the attached candidate's raw spec.
- `frontend/src/pages/DesignFeatureInspector.tsx::DesignFeatureInspector` (default export) holds `KINDS` (four hollow kinds), `featureDraftProblem` (client ranges), `toSequence`, a session `undoStack` (each Undo re-PUTs the previous sequence) and per-feature position X/Y/Z plus plan heading only; a tilted `direction` is preserved but not editable. Its `CONNECTABLE` set holds the three connectable hollow kinds. `toSequence` turns every string param into a number and `featureDraftProblem` requires every string param to be numeric.
- `frontend/src/api/designProject.ts::FeatureKind` and `FeatureStep` type the sequence by hand; `putComponentFeatureHistory` sends it.
- `frontend/src/pages/DesignProject.tsx` mounts the inspector under the Geometry node and lists valid candidates in "Attach BlueCad candidate" (`listBluecadCandidates`, status `valid`), labelled by the first 80 characters of `brief_text`.
- `frontend/src/components/bluecad/BluecadWorkbench.tsx` shows "Replace with…" for a `draft_body` part in the CAD workbench sidecar.

Chat tools:
- `backend/app/modules/agents/hermes/broker_mcp.py`: `jarvis_cad_draft` offers only `render_sketch` and `create_draft` (`_CAD_DRAFT_TOOL`), so it cannot edit a candidate; `jarvis_cad_draft_read` lists only the five newest valid candidates (`_CAD_DRAFT_READ_TOOL`, `backend/app/modules/agents/hermes/supervisor.py::_cad_draft_tool`), whatever their origin.
- `set_part_param` is reached through `jarvis_bluecad_act` (`_BLUECAD_ACT_TOOL`) on a BLUECAD surface turn. `backend/app/modules/workspace_actions/service.py::surface_brief` builds it for route `design-bluecad` (the BlueCad workbench) on the selected candidate, or the newest valid one when none is selected. The child candidate is not attached to any component.

CFD usability (checked by reading, not by a run):
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::native_candidate_solids` canonicalises the spec, requires exactly two parts and no connections (Spec 506 relaxes it to one or two), assembles them and uses `_frame_placement` for the transform, so a `draft_body` with a 3D direction is already placed correctly.
- `backend/app/modules/workspaces/design_mesh.py::component_mesh_faces` calls `native_candidate_solids` on `_attached_geometry_spec`; neither this module nor `design_generic_cfd.py` refers to `draft_body` or the spec's `draft` key (grep found no match), so the generic path does not refuse a `draft_body`.
- Refusals that do name `draft_body` and stay as they are: `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` (legacy pipe path), `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` (Gmsh mesh/FEM), `backend/app/modules/bluecad/routes.py::_refuse_draft_or_placeholders` (promote and slicer hand-off). Their wording says "placeholders".
- `backend/app/modules/workspaces/design_components.py::_current_fluid_domain` therefore reports, for a filled body, "attached geometry is not a single smooth tube bore: … draft_body placeholders remain: Body 1", where the fluid domain or study templates are read. This is accepted: a filled body has no tube bore and the generic CFD path does not use this function; the "placeholders" wording belongs to the PARK item below.

## Capability map entries touched

- `backend/app/modules/bluecad/feature_history.py`: `wired` (same consumers; one new feature kind).
- `PUT .../components/{component_id}/geometry/feature-history` and `GET` of the same path: `wired`; the payload accepts the new kind and `GET` follows the stored-history rule below.
- `jarvis_cad_draft_read` and `jarvis_bluecad_read` / `jarvis_bluecad_act`: `wired`, unchanged (see criterion 7).

## Scope

In scope:
- A new feature kind `filled_body` in `feature_sequence_v1`, compiled to one `draft_body` part. Its `params` hold `label`, `shape` and the dimensions of that shape. `label` and `shape` are literal strings; a dimension is a number or an mm `$param`. The compiler only resolves `$param` references and leaves every other check (keys, shape, ranges, label, frame) to `canonicalize_geometry_spec`: no second validator, so the messages are the chat path's.
- The inspector control "Add filled body" with these editable parameters, all of them, and nothing hidden:
  - `label`: text, 1–60 printable characters (the part label; default `Body 1`, `Body 2`, …).
  - `shape`: select `box`, `cylinder`, `sphere`.
  - box: `size_x`, `size_y`, `size_z` (mm); cylinder: `diameter`, `length` (mm); sphere: `diameter` (mm). Range as `_validate_draft_body` (client message shows the server range).
  - `origin` X, Y, Z (mm): the body centre.
  - `direction` X, Y, Z (non-zero vector): the cylinder axis and the box local x. The inspector shows the full vector for a filled body, not only a plan heading, with the rule beside it (box local z is global z projected perpendicular to the direction, global y when vertical).
  - `enabled` (as for every feature).
  - `part_id` is the `feature_id`, shown, not editable after creation.
  - Not editable, with reasons: `connect_to` and ports (a filled body has no ports and the spec refuses connections to it); the `draft` note (below); `declared` (not part of a direct body).
- Draft mark: editing a chat-made body keeps its draft mark until "Use as starting point" (Spec 466), so a rebuild never silently promotes a draft. The sequence gets an optional `draft_note`, filled by synthesis from `draft.note` (filled-body lists only) and emitted by the compiler as `draft`; the inspector drops it when the last body it came with is removed. The inspector shows "Draft" and the note, read-only. It is removed only by "Use as starting point" in the BlueCad workbench followed by attaching that child. A body made in the inspector from nothing has no `draft_note`.
- Provenance: each filled-body feature has an optional `created_by` (`user` or `assistant`; unset shows no badge) stored in the sequence only, never in the GeometrySpec. A body added in the inspector is `user`; a stored value is kept across edits (the badge says who made the body, not who edited it last). A rebuild records the user in the history row's `updated_by` and revision. When `GET` synthesizes a list from attached candidate C, it follows `parent_candidate_id` from C and sets each body by the first rule that applies:
  1. No candidate in that chain has `origin='feature_history'`: `assistant`. A `draft_body` can only be authored by a model or by the inspector, and the UI buttons only copy, strip or replace existing parts, so the actor and thread are not needed.
  2. The nearest `feature_history` candidate in the chain, starting from C itself, is the stored row's `candidate_id`, and its sequence has a filled body with the same `feature_id`: that body's `created_by`. A row further up the chain does not count, because the inspector reuses freed ids.
  3. Otherwise unset. Never guess.
  A chat `create_draft` that copies a stored user body (`source.stored`) starts a new lineage and reads "Assistant": the assistant made that body, with the user's numbers.
- New optional fields and identity: `created_by` (refused on other kinds) and `draft_note` are left out of `model_dump` when unset, so a sequence without them dumps, and digests, exactly as before.
- Stored history: `GET` returns the synthesized filled-body list (`persisted: false`, from the attached candidate) instead of the stored row when the attached candidate differs from the row's and its spec synthesizes to filled bodies. Every other case returns the row as today. So a chat-made body attached to a component with a stored hollow history is shown and editable. Rebuilding it replaces the row; the hollow candidate stays in "Attach BlueCad candidate", and session Undo re-applies what the inspector showed, not the replaced history. A synthesized list holds literal values only: disabled bodies and `$param` links of the earlier sequence are not in the attached candidate and do not come back, and the inspector says so.
- Editing and undo: edit, remove and add use the existing inspector flow (rebuild → new candidate attached, parent kept as `parent_candidate_id`), and the existing session Undo re-applies the previous sequence.
- Synthesis: `synthesize_feature_sequence_from_spec` returns a list of literal-valued `filled_body` features for a spec made only of `draft_body` parts with no connections and no `declared` (any count; the compiler sets no limit). It returns `None` for a mix with hollow parts, and when a `part_id` does not match the `feature_id` pattern (ids are never renamed). The user then sees today's line "The attached geometry has no editable feature list; rebuilding replaces it.", or, with a stored row, the row marked stale.
- CFD use: a candidate of one or two filled bodies attaches to the component and is read by Design → CFD → Mesh (`component_mesh_faces`) with no change to the CFD modules in this spec (one part: Spec 506; two: Specs 478 and 491).
- Assistant parity, limited to the existing tools: `jarvis_cad_draft_read` lists a user-made filled body while its candidate is among the five newest valid ones; on the BlueCad workbench with that candidate selected, `jarvis_bluecad_act` `set_part_param` / `move_part` derives a valid child (same part shape as today). The user attaches the child in Design to see it in the inspector. `jarvis_cad_draft` cannot edit an existing body.

Out of scope (binding non-goals):
- Sketch, extrude, cut, fillet, boolean operations, imported solids, any new CAD kernel or dependency.
- More primitive shapes (cone, torus, polygonal prisms) and more than the three `draft_body` shapes.
- Changing the CFD, mesh or FEM modules, the legacy `derive_fluid_domain`, and the existing "placeholder" refusals for Gmsh meshing, promote and slicer hand-off. A filled body made on purpose is still refused there with the placeholder wording; PARK in `docs/FUTURE_IMPROVEMENTS.md` the question of separating a placeholder from a deliberate body (a spec-level marker) and of letting these paths accept deliberate bodies.
- The viewport drag handle for filled bodies (the current marker handles heading only); PARK it.
- A SQLite migration, a new column or table, new routes, and changes to the chat tools or their schemas.
- Windows launchers, and any `_conformance` test.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing. About 6 source files and 5 test files.

- `backend/app/modules/bluecad/feature_history.py` (`FeatureStep`, `FeatureSequence`, `compile_feature_sequence`, `synthesize_feature_sequence_from_spec`)
- `backend/app/modules/workspaces/design_components.py` (`get_component_feature_history`: stored-history rule and `created_by` from the parent chain)
- `frontend/src/pages/DesignFeatureInspector.tsx`, `frontend/src/api/designProject.ts`
- `frontend/src/api/generated` (regenerated by `scripts/generate_frontend_contracts.py` if the request model feeds it)
- `frontend/tests/` (the existing `235_feature_inspector.test.mjs` literals, plus one new file added to the `build` chain in `frontend/package.json`)
- `backend/tests/test_234_geometry_feature_history.py` or a new `test_508_filled_body_feature.py`
- `e2e/design_filled_body_walk.mjs` (new walk), `e2e/README.md` row
- `docs/MODULES.md` (generated), the touched `module.toml` files if their purpose text changes

## Design constraints

- One validator: the compiler produces a spec and `canonicalize_geometry_spec` validates it. The inspector's client ranges mirror, never replace, the server refusals; a refusal shows the server message.
- Identity: sequences with no `filled_body` feature compile to byte-identical specs and digests as before; an existing stored `design_component_feature_history` row loads unchanged. `FeatureStep.params` for the four hollow kinds is untouched.
- A body made in the inspector is a geometry-spec `draft_body` with `label` and `frame` and no `draft` key, so no "Draft" mark and no "Use as starting point" step.
- Units are mm throughout; the inspector shows the unit on every dimension label. No implicit conversion.
- Provenance is data, not decoration: `created_by` is stored in `sequence_json`, shown in the UI, and never inferred from a name, `origin='agent_action'` alone or the actor. A missing value stays missing.
- No new dependency, no schema change (`sequence_json` is free JSON); confirm by running `backend/tests/test_migration_discipline.py` unchanged.
- Native settings rule (`AGENTS.md`): every parameter the assistant can set on a `draft_body` is editable in the inspector (list above); nothing AI-selectable is hidden.
- Public repository: generic names only (`Body 1`, `column`, `pipe`); no private project content.

## Acceptance criteria

1. **Compile.** A `filled_body` feature of each shape (box, cylinder, sphere) with a frame compiles to a `draft_body` part whose `label`, `params` and `frame` equal the inputs; invalid dimensions, an unknown shape, a missing or overlong label, a zero direction, extra param keys and a `connect_to` from a filled body to a valid earlier feature are refused with the message and path `canonicalize_geometry_spec` gives the chat path.
2. **Direct creation.** From Design → Geometry, with visible controls only, a user adds a cylinder (diameter 10 mm, length 300 mm), rebuilds, and the component has an attached valid candidate whose spec holds one `draft_body` cylinder with those values; the 3D viewer shows it.
3. **Every parameter editable.** Each parameter listed in Scope is a visible control with its unit; changing one and rebuilding creates a new candidate (the previous one stays as its parent) and the viewer shows the change; a tilted direction (`direction[2] != 0`) is editable and rebuilt through `_frame_placement`.
4. **Undo.** After a rebuild, "Undo" re-attaches the previous sequence; adding, editing and removing a body are each undone in order within the session.
5. **Provenance and draft.** A body made in the inspector shows "You". A chat-made `draft_body` candidate attached to a component, including one that already has a stored hollow history, lists its bodies (not the hollow features) as "Assistant" with the "Draft" mark; after the user rebuilds it, each body keeps its badge, the candidate keeps the draft note, the history revision increments and `updated_by` is `local-user`. A lineage that rule 3 covers shows no badge.
6. **Identity.** Existing feature-history rows and sequences without `filled_body` compile to the same spec JSON and digest as on master (a pinned literal recorded before the change).
7. **Assistant parity.** `jarvis_cad_draft_read` lists the newest user-made body with the same part fields as a chat-made body, and `jarvis_bluecad_act` `set_part_param` of its `diameter`, on a BLUECAD surface turn (`design-bluecad`) with that candidate selected, derives a valid child candidate.
8. **One-body CFD candidate.** For the attached one-cylinder candidate, `GET .../cfd-mesh/faces` returns 200 with exactly that one solid and its three faces.
9. **Browser walk from `/`.** From a clean profile at `/`, using visible controls only: open Design, add a component, open Geometry, add a filled body of shape cylinder with diameter 10 mm and length 300 mm along an axis, rebuild, see the viewer and the "You" badge, change the length and rebuild, change the direction to (1, 0, 1) and rebuild and see the tilted body, Undo (direction back on the axis), then open CFD → Mesh, see the body's faces, assign inlet, outlet and wall, run the mesh, open Physics, run the flow, see the results and the "no internal body" statements, change a setting and rerun. This is the complete walk that Spec 506 criterion 5 leaves to this spec (its walk seeds the chat proposal because Design had no filled-body control), so the mesh and flow runs use the real solver. The walk checks the three "What you will see" lines, zero page errors and zero HTTP 5xx, and its evidence directory is attached before the maintainer is asked to look.
10. **Two-body CFD candidate.** A box enclosure plus an internal box made in the inspector is returned by the same faces call as two solids.

## Required tests

Offline, with the fake pack and no provider.

- `backend/tests/test_234_geometry_feature_history.py` or `test_508_filled_body_feature.py`: compile of each shape; every refusal in criterion 1; frame with `direction[2] != 0`; two filled bodies in one sequence; `connect_to` refused; `created_by` kept, allowed unset, refused on hollow kinds; `draft_note` emitted as `draft`; a pinned golden spec/digest for a sequence without `filled_body` (criterion 6).
- Synthesis: a spec of only `draft_body` parts yields a feature list that recompiles to the same parts, connections and `draft` (`name` and `spec_id` differ); a mix with hollow parts, a `declared` block or a non-matching `part_id` yields `None`.
- Provenance and stored history (route level): each of the three `created_by` rules, including a candidate made by a UI button on a user-made lineage (never "assistant") and a reused `feature_id` whose stored row is not the nearest `feature_history` ancestor (no badge); a chat-made body attached over a stored hollow row is returned as the synthesized list.
- Route test with the real sqlite fixture: `PUT .../geometry/feature-history` with a `filled_body` attaches a valid candidate, bumps `revision`, writes the event, and a second PUT keeps the previous candidate as `parent_candidate_id`; a failing build leaves the previous geometry attached.
- `test_cad_draft_bodies_466.py`-style: a `set_part_param` action on a feature-history candidate holding a `draft_body` derives a valid child; the 466 refusals (promote, slicer, mesh, legacy fluid domain) still fire for it, with the same messages.
- CFD read: `component_mesh_faces` on an attached one-filled-body and two-filled-body candidate returns every solid with faces and a digest.
- Frontend `.mjs`: `featureDraftProblem` (or its successor) accepts and refuses filled-body values with the server ranges; the strings "Add filled body", "You", "Assistant", the unit labels and the direction fields; `toSequence` writes `created_by`, keeps `draft_note`, and keeps `label` and `shape` as strings (no `Number()` on them) while converting dimensions, and `featureDraftProblem` does not require them to be numeric; the new file is in the `package.json` `build` chain; `235_feature_inspector.test.mjs` literals updated.
- Real-environment evidence (not a unit test): the criterion 9 walk.

## Definition of done

Test gate green (see `AGENTS.md`), including `scripts/gen_modules.py` and `scripts/generate_frontend_contracts.py --check`; acceptance criteria met with the walk; one severe review of the diff (Medium: no migration, no solver or egress change); spec status updated.
