# 466 — CAD-DRAFT-BODIES-1

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer accepted this spec with one change. By default the "what I understood" draft is an image in the
chat: a quick 2D sketch, or, when 3D helps, a rendered view plus an STL file that opens in a CAD viewer. A draft design
in Design → CAD is created only when the engineer asks for it. Rendering reuses an existing, quick open-source renderer;
no new drawing application. The revision must make the chat image and STL the default outcome, keep the CAD draft as the
on-request path, and pick the renderer after checking what the installed CAD stack already provides. Back to `planned`
until that revision is reviewed.

## Goal

From a Jarvis conversation the assistant can create a new CAD design marked as a draft: a 3D sketch of "what I
understood", made of the typed parts the CAD screen already edits (tubes, bends, joints, manifolds, floats, …) plus
labelled placeholder bodies (box, cylinder, sphere) for anything that has no typed part yet. Every part says where its
numbers come from: copied unchanged from a stored design, or assumed by the assistant. The draft is built by build123d,
shown in the existing CAD viewer with a "Draft" mark, and removed by Undo. "Use as starting point" turns a draft into an
ordinary design; each placeholder is then replaced by a typed part (or deleted) with a new edit op available to the
operator in the CAD screen and to the assistant. Analyses, promotion and print hand-off refuse a design that still
holds placeholders.

## Why

Directive L20261208075023-3247 §2.2 (maintainer's choice: build123d first) and directive L20261208181949-6c4c §2 rules
1 and 13 (draw the sketch from stored state; tag where every number comes from): in the role-play scripts the drawn
sketch was the only thing that surfaced divergent mental models. Spec 464 gives the textual "what I understood"; this
slice gives the 3D one. The family is any early shape question: a plant layout, a new joint, an insert, a vessel
placement, a frame, a basin. It is not one case.

## Removes or replaces

Nothing removed. The assistant's other free-shape route, a Studio geometry script (`studio_draft`), needs a sandboxed
Test run and is not editable in the CAD screen; it stays for shapes that need a script. Studio references (spec 194)
are visual-only and attach to an existing design, so they cannot become the starting point the directive asks for. The
AI brief-to-candidate loop (`loop.py`) runs its own provider call with its own budget; a Hermes turn already holds the
spec, so a deterministic submission is the smaller path. No existing path becomes dead.

## Answer to adversarial review (terra call 1 NO-GO, 7 major and 6 minor points, all accepted; gate call 2 NO-GO on two points, both fixed)

1. Placeholder to real part: new op `replace_part` (below), operator control and assistant op; the last part may be
   replaced, never deleted. Placeholder dimensions are length parameters for `set_part_param`.
2. Refusal now names the two conversion points a candidate's GeometrySpec goes through before a solver. (Gate call 2:
   the mesh/FEM point is the manifest read in `mesh_analysis_spec`, which carries kind and label; FEM needs a mesh
   result, so no FEM path bypasses it. Connection-to-placeholder refusal is runtime-only.)
3. Promotion and print hand-off refuse drafts and placeholders; STEP/STL/GLB files are still produced (the viewer
   needs the GLB) and their download is unchanged.
4. Outside Design → CAD a draft is a proposal (confirm tier, Apply on the card); immediate with Undo only on the CAD
   route, as today. Bounded parts, existing build timeout, existing per-interaction duplicate check.
5. Source contract: each part carries `source`; a `stored` source is checked deterministically against the named
   candidate. A bounded read op lists stored designs from any conversation.
6. Draft state lives in the spec (`draft` key), so every edit child keeps it; confirmation acts on the selected revision.
7. Build failure after acceptance and duplicates are specified.
8. Code fact corrected.
9. Trade-off recorded in "Removes or replaces".
10. Confirmation is a state change in the spec (draft key removed) through the existing child derivation, not a new
    origin.
11–13. Label, orientation, ports and connection rules specified; criteria and STATUS row rewritten.

## What you will see

- Chiedi a Jarvis per esempio "disegnami come hai capito l'impianto": nella scheda vedi ogni pezzo con le misure e da dove vengono (dal progetto salvato o ipotesi), premi Apply e in Design → CAD compare un progetto con l'etichetta "Draft", fatto di tubi, curve e giunti veri più blocchi semplici con il loro nome (per esempio "vasca").
- Undo sulla scheda toglie la bozza; nel CAD, selezionando un blocco semplice, "Replace with…" lo sostituisce con un pezzo vero (tubo, curva, giunto…) nella stessa posizione.
- "Use as starting point" toglie l'etichetta Draft e ne fa un progetto normale; finché restano blocchi semplici, CFD, FEM, Promote e stampa ti dicono quali vanno sostituiti.

## Code facts checked at `e753ed56`

- `backend/app/modules/bluecad/spec.py::canonicalize_geometry_spec` validates a GeometrySpec; `SUPPORTED_PART_KINDS`
  lists the eight typed kinds; `_validate_frame` validates a part frame (origin and direction).
- `backend/app/modules/bluecad/builders.py::build_part` dispatches each kind to a build123d builder returning a
  `BuiltPart`.
- `backend/app/modules/bluecad/candidate_build.py::build_geometry_candidate` builds, exports (STEP/STL/GLB) and
  validates a candidate from a spec, and parks it on failure; template, feature-history and agent-action candidates
  use it, while `backend/app/modules/bluecad/loop.py::create_bluecad_candidate` builds inside its own AI attempt loop.
- `backend/app/modules/bluecad/models.py::BluecadCandidateRead` carries `origin`; `CandidateOrigin` is a Python
  `Literal` only (the `bluecad_candidates.origin` column has no CHECK), so a new origin needs no schema migration.
- `backend/app/modules/workspace_actions/bluecad_actions.py::apply_bluecad_request` applies the four typed edit ops to
  an existing valid candidate and `_create_candidate` derives a child candidate (origin `agent_action`);
  `backend/app/modules/workspace_actions/service.py::undo` archives the child for the BLUECAD surface.
- `backend/app/modules/workspace_actions/models.py::BluecadAction` is the discriminated union of BLUECAD ops;
  `backend/app/modules/agents/hermes/broker_mcp.py::_BLUECAD_ACT_TOOL` is its tool schema.
- `backend/app/modules/ai/thread_service.py::_install_surface_grants` issues `jarvis.bluecad_read`/`_act` only on the
  Design → CAD route; `backend/app/modules/workspace_actions/bluecad_actions.py::_transform` refuses deleting the last part and knows length parameters
  through `_LENGTH_PARAMS`.
- `backend/app/modules/bluecad/routes.py::promote_candidate_endpoint` promotes any valid candidate to a decision;
  `backend/app/modules/bluecad/routes.py::open_bluecad_artifact_in_slicer` hands an artifact to the slicer.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` is where a candidate's GeometrySpec becomes CFD
  input (called from `backend/app/modules/workspaces/design_components.py`). Mesh/FEM never see a candidate: both
  callers (`backend/app/modules/bluecad/loop.py::_analysis_spec_with_geometry` and
  `backend/app/modules/engineering/bench.py::_run_bluecad_mesh`) pass a STEP path and the build manifest, and
  `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` always reads that manifest, whose per-part entry
  (`backend/app/modules/bluecad/models.py::BuiltPart.manifest_entry`) carries the part `kind`. FEM
  (`backend/app/modules/engineering/bench.py::_run_bluecad_fem`) runs only from an earlier mesh result.
- `backend/app/modules/workspace_actions/service.py::find_local_duplicate` returns the earlier outcome of an identical
  request from the same local interaction.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` returns no feature sequence
  for kinds outside tube, bend and manifold; the CAD screen still shows and edits such parts by parameters.

## Scope

In scope:
- **Placeholder part kind** `draft_body` in GeometrySpec (JSON schema and runtime validator agree): part-level `label`
  (1–60 printable characters, allowed only on this kind), `params.shape` one of `box` (`size_x`, `size_y`, `size_z`),
  `cylinder` (`diameter`, `length`) or `sphere` (`diameter`); dimensions in mm, finite, 0.1–100000; no other keys.
  Placement by the existing `frame`: origin is the body centre; `direction` is the cylinder axis and the box local x;
  the box local z is the global z projected perpendicular to `direction` (global y when `direction` is vertical), so no
  roll parameter. Placeholders have no ports; a connection naming one is refused. Overlap with other parts is allowed
  and not checked. The label travels in the spec artifact and the scene binding, and shows in the parts list and on
  selection (not as a permanent 3D text).
- **Draft state in the spec**: optional top-level `draft` object `{"note": "<what I understood, ≤400 chars>"}`. A
  candidate is shown with the "Draft" mark iff its spec has `draft`. Every edit child copies the spec and so keeps it.
- **Number sources**: every part in a draft request carries `source`: `{"stored": {"candidate_id", "part_id"}}` or
  `{"assumed": "<reason ≤200 chars>"}`. A stored source must name a valid candidate of the same workspace whose part
  has the same kind, params and frame (canonical comparison); otherwise the request is refused. Sources are stored in
  the outcome and shown on the card; they are not GeometrySpec keys.
- **Assistant tools** (grant `jarvis.bluecad_draft`, scoped to the workspace and the interaction, issued in every Hermes
  interaction in a workspace): `jarvis_cad_draft_read` lists the five newest valid candidates with their parts
  (kind, params, frame, label), at most 60 parts each; `jarvis_cad_draft` submits op `create_draft` with `base_revision`
  the literal `new`, a name, the `draft.note` and at most 60 parts plus connections. On the Design → CAD route a local
  request is immediate with Undo (archive), as today's BLUECAD ops; elsewhere it is a proposal written only on Apply.
  The grant can only create new drafts; it cannot edit, archive, promote or confirm.
- **New edit op** `replace_part` on the BLUECAD surface: replaces one `draft_body` by a typed part of a given kind and
  params, keeping its `part_id` and frame; validated by the existing kind rules. Available to the assistant through
  `jarvis_bluecad_act` and to the operator as "Replace with…" on a selected placeholder in Design → CAD (kind picker and
  that kind's parameter fields).
- **Use as starting point**: operator button on the selected valid draft revision; derives a child through the existing
  child path with the spec minus `draft` (origin `agent_action`, parent the selected revision; the draft stays as
  history). Repeating it on the same revision returns the existing child.
- **Refusals with the placeholder labels listed**: `derive_fluid_domain` (CFD) and `mesh_analysis_spec` (mesh, and
  therefore FEM; the manifest entry of a `draft_body` gains its `label`) refuse a spec with any `draft_body`, before any solver starts; promotion and slicer
  hand-off refuse a candidate whose spec has `draft` or any `draft_body`.
- **Failures**: invalid input is refused at submit and writes nothing. A build failure after Apply parks the new
  candidate (`agent_action_failed`, as the existing path) and the outcome is `refused` with the build message; nothing
  else changes. An identical request from the same interaction returns the earlier outcome (`find_local_duplicate`).
- The tool description tells the assistant: read stored designs first, copy stored parts with a stored source, use
  typed parts where a typed kind exists, placeholders otherwise, and ask "procediamo con quello che ho capito?".

Out of scope (binding non-goals):
- Operator direct-modelling tools (sketch, extrude, cut, fillet); placeholders are not that capability.
- Editing an existing design through `create_draft`.
- Reading the Process flowsheet into the draft tool (Process is read by its own tools on its route).
- The external GPL modeller named in the directive (evaluated only if build123d drafts prove inadequate).
- Any change to Studio, decisions, or CFD/FEM physics.

## Files likely touched

- `backend/app/modules/bluecad/spec.py`, `builders.py`, `models.py`, `routes.py`, `mesh_adapter.py`,
  `cfd_pipe/domain.py`
- `backend/app/modules/workspace_actions/models.py`, `bluecad_actions.py`, `service.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `tool_disclosure.py`; `backend/app/modules/ai/thread_service.py`
- `schemas/bluecad_geometry_spec_v0_1.schema.json`
- `frontend/src/components/bluecad/`, `frontend/src/pages/DesignFeatureInspector.tsx` or the CAD parts panel,
  `frontend/src/api/generated` (regenerated), `frontend/tests/`

## Design constraints

- Drafts are built by `build_geometry_candidate`; no second build path, no second viewer.
- No schema migration: draft state and labels live in the spec artifact; sources in the action outcome.
- The draft grant is create-only and workspace-scoped; cross-workspace stored sources are refused.
- Safe defaults unchanged; tests use the fake provider only.

## Acceptance criteria

1. Each `draft_body` shape validates, builds and exports with the stated orientation; missing, non-finite or
   out-of-range dimensions, unknown shapes, a missing or overlong label and a label on another kind are refused by
   both the JSON schema and the runtime validator; a connection to a placeholder is refused by the runtime validator;
   each with a path-specific message.
2. `create_draft` on the CAD route (local) creates a valid candidate whose spec has `draft` and a card listing every
   part with kind, label, main dimensions and source; Undo archives it. Off the CAD route it is a proposal until Apply.
3. Invalid input, more than 60 parts, or a stored source that does not match its candidate part writes nothing; a
   build failure after Apply parks the candidate and refuses the outcome; an identical request returns the earlier
   outcome.
4. Every Hermes interaction in a workspace holds `jarvis.bluecad_draft`; the draft tool refuses any op other than
   `create_draft`, any `base_revision` other than `new`, and stored sources from another workspace.
5. `replace_part` turns a placeholder into a valid typed part at the same frame, including when it is the only part;
   it refuses a non-placeholder target and invalid params. `set_part_param` accepts placeholder dimensions in mm/cm/m.
6. "Use as starting point" on a valid draft revision creates one child without `draft`; repeating it returns the same
   child; on a non-draft or non-valid candidate it is refused. An edited draft keeps the Draft mark.
7. CFD (`derive_fluid_domain`), mesh (`mesh_analysis_spec`, from both the candidate loop and the bench), promotion and slicer hand-off refuse a
   candidate with placeholders (and promotion/hand-off one with `draft`) listing the labels, before any solver or
   decision write; without them behaviour is unchanged.
8. A browser walk from a clean profile at `/`, fake provider scripted with a draft whose parts copy a stored design plus
   two placeholders, shows the three lines of "What you will see", including Replace with… and a parameter edit on the
   confirmed design.

## Required tests

- Schema/runtime agreement and build for each shape and each refusal (backend, offline).
- Submit/apply/undo for `create_draft` on and off the CAD route; over-limit, invalid, mismatched-source, build-failure
  and duplicate requests.
- Grant issuance on Design and non-Design routes; tool refusals.
- `replace_part` and placeholder `set_part_param`; starting-point success, repeat and refusals; Draft mark kept on an
  edit child.
- Refusal at each named analysis, promotion and hand-off point.
- Frontend `.mjs` tests for the Draft mark, labels, Replace with… and the button.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, STATUS row updated.
