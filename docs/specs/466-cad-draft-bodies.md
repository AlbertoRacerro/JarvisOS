# 466 — CAD-DRAFT-BODIES-1

Status: planned
Depends on: none

## Goal

From a Jarvis conversation the assistant can create a new CAD design marked as a draft: a 3D sketch of "what I
understood", made of the typed parts the CAD screen already edits (tubes, bends, joints, manifolds, floats, …) plus
simple placeholder bodies (box, cylinder, sphere) for anything that has no typed part yet. The draft is built by the
existing build123d path, shown in the existing CAD viewer with a visible "Draft" mark and the label of every
placeholder, and removed by Undo. The operator confirms a draft with "Use as starting point", which creates an ordinary
(non-draft) design from it that the CAD screen edits as usual. Analyses refuse a design while it still contains
placeholder bodies.

## Why

Directive L20261208075023-3247 §2.2 (maintainer's choice: build123d first) and directive L20261208181949-6c4c §2 rule 1
(draw the sketch from the stored configuration): in the role-play scripts the drawn sketch was the only thing that
surfaced divergent mental models. Spec 464 gives the textual "what I understood"; this slice gives the 3D one. The
family is any early shape question: a plant layout, a new joint, an insert, a vessel placement, a frame, the water level
of a basin. It is not one case.

## Removes or replaces

Nothing removed. The assistant's free-shape route today is a Studio geometry script (`studio_draft`), which needs a
sandboxed Test run and is not editable in the CAD screen; it stays for shapes that need a script. This slice adds the
fast, CAD-editable route the directive asks for; no existing path becomes dead.

## What you will see

- Chiedi a Jarvis per esempio "disegnami come hai capito l'impianto": in Design → CAD compare un nuovo progetto con l'etichetta "Draft", fatto di tubi, curve e giunti veri più blocchi semplici con il loro nome (per esempio "vasca", "telaio").
- Nella scheda dell'assistente vedi l'elenco di cosa ha disegnato con le misure, e Undo toglie la bozza.
- Se la bozza è giusta premi "Use as starting point": nasce un progetto normale che modifichi nel CAD come gli altri; se ci sono ancora blocchi semplici, CFD e FEM ti dicono quali vanno sostituiti prima di partire.

## Code facts checked at `e753ed56`

- `backend/app/modules/bluecad/spec.py::canonicalize_geometry_spec` validates a GeometrySpec; `SUPPORTED_PART_KINDS`
  lists the eight typed kinds; `_validate_frame` validates a part frame (origin and direction).
- `backend/app/modules/bluecad/builders.py::build_part` dispatches each kind to a build123d builder returning a
  `BuiltPart`.
- `backend/app/modules/bluecad/candidate_build.py::build_geometry_candidate` builds, exports (STEP/STL/GLB) and
  validates a candidate from a spec; it is the path every candidate origin uses.
- `backend/app/modules/bluecad/models.py::BluecadCandidateRead` carries `origin`; `CandidateOrigin` is a Python
  `Literal` only (the `bluecad_candidates.origin` column has no CHECK), so a new origin needs no schema migration.
- `backend/app/modules/workspace_actions/bluecad_actions.py::apply_bluecad_request` applies the four typed edit ops to
  an existing valid candidate and `_create_candidate` derives a child candidate (origin `agent_action`);
  `backend/app/modules/workspace_actions/service.py::undo` archives the child for the BLUECAD surface.
- `backend/app/modules/workspace_actions/models.py::BluecadAction` is the discriminated union of BLUECAD ops;
  `backend/app/modules/agents/hermes/broker_mcp.py::_BLUECAD_ACT_TOOL` is its tool schema.
- `backend/app/modules/ai/thread_service.py::_install_surface_grants` issues `jarvis.bluecad_read`/`_act` only on the
  Design → CAD route.
- `backend/app/modules/bluecad/routes.py::promote_candidate_endpoint` promotes a valid candidate to a decision; it is a
  different act from "use as starting point" and is not changed.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` returns no feature sequence
  for kinds outside tube, bend and manifold; the CAD screen still shows and edits such parts by parameters.

## Scope

In scope:
- **Placeholder part kind** `draft_body` in GeometrySpec: `shape` one of `box` (`size_x`, `size_y`, `size_z`),
  `cylinder` (`diameter`, `length`) or `sphere` (`diameter`), all in mm and positive; a required `label` (1–60
  characters, shown in the viewer and the parts list); the existing part `frame` places and orients it. Built by a
  build123d builder beside the others. No booleans, sketches or fillets: a shape needing those is a Studio script
  or a typed part.
- **Draft origin**: candidates created by this path have origin `assistant_draft` and are listed and shown with a
  "Draft" mark in Design → CAD.
- **Assistant op** `create_draft` on the BLUECAD surface: a name, a one-line "what I understood" note and a full
  GeometrySpec (typed parts and `draft_body` parts, connections allowed). It creates a new candidate (no base
  candidate required; the request's `base_revision` is the literal `new`), immediate for a local origin with Undo
  (archive), confirm-tier for a relay origin, as the existing BLUECAD ops are. The card lists every part with kind,
  label and main dimensions. Validation failures are refused before anything is written, with the validator message.
- **Where the assistant may draw**: a `jarvis_cad_draft` tool with a `jarvis.bluecad_draft` grant issued in every
  Hermes interaction in a workspace (the sketch is asked for in any conversation, spec 464 rule 1); it can only
  create new draft candidates, never edit or archive existing ones. The Design → CAD route keeps its current grants and
  also gets this one.
- **Use as starting point**: a button on a valid draft creates a new candidate with origin `draft_confirmed`, parent
  the draft, same spec; the draft stays as history. Placeholder bodies are carried over and keep their label.
- **Placeholder refusal**: the mesh/FEM and CFD entry points that take a candidate refuse one whose spec contains any
  `draft_body`, listing the labels to replace (family F1: no result computed over a stand-in body).
- The assistant's instruction text for the tool says: draw from stored project state, use typed parts where a typed
  kind exists, use a labelled placeholder otherwise, and ask "procediamo con quello che ho capito?" after drawing.

Out of scope (binding non-goals):
- Direct-modelling tools in the CAD screen (sketch, extrude, cut, fillet) for the operator; placeholder bodies are not
  that capability.
- Editing an existing design through `create_draft`; the four existing ops stay the edit path.
- Converting a placeholder into a typed part automatically.
- The external GPL modeller named in the directive (evaluated only if build123d drafts prove inadequate).
- Any change to Studio, promotion to decisions, or CFD/FEM physics.

## Files likely touched

- `backend/app/modules/bluecad/spec.py`, `builders.py`, `models.py`, `routes.py` (starting-point endpoint)
- `backend/app/modules/bluecad/mesh_adapter.py`, `cfd_adapter.py` or their callers (placeholder refusal)
- `backend/app/modules/workspace_actions/models.py`, `bluecad_actions.py`, `service.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `tool_disclosure.py`; `backend/app/modules/ai/thread_service.py`
- `schemas/bluecad_geometry_spec_v0_1.schema.json`
- `frontend/src/components/bluecad/` (Draft mark, placeholder labels, "Use as starting point"),
  `frontend/src/api/generated` (regenerated), `frontend/tests/`

## Design constraints

- A draft is built by the same `build_geometry_candidate` path as every candidate; no second build path.
- The draft grant is create-only: it cannot read beyond what the existing read tools allow, edit, archive or promote.
- `draft_body` is a GeometrySpec kind like the others (validated, canonicalised, exported), not a viewer-only overlay,
  so a confirmed draft keeps it until the operator replaces or deletes it with the existing edit ops.
- No schema migration: origins are Python literals and the spec lives in the artifact.
- Limits: at most 60 parts per draft and the existing build timeout; over the limit is refused, not truncated.
- Safe defaults unchanged; tests use the fake provider only.

## Acceptance criteria

1. A GeometrySpec with each `draft_body` shape validates, builds and exports; a missing or non-positive dimension, an
   unknown shape or a missing label is refused with a path-specific message.
2. `create_draft` from a local origin creates a valid candidate with origin `assistant_draft` and a card listing every
   part; Undo archives it. From a relay origin it is a proposal until Apply.
3. A request whose spec fails validation or exceeds 60 parts writes nothing and returns the validator message.
4. Every Hermes interaction in a workspace holds the `jarvis.bluecad_draft` grant; the tool refuses any op other than
   `create_draft` and any `base_revision` other than `new`.
5. "Use as starting point" on a valid draft creates a candidate with origin `draft_confirmed`, parent the draft and the
   same canonical spec; on a non-draft or non-valid candidate it is refused.
6. Mesh/FEM and CFD on a candidate containing a `draft_body` are refused with the list of placeholder labels; on a
   candidate without one they behave as before.
7. Design → CAD shows the Draft mark on draft candidates, the label of every placeholder in the parts list and the
   viewer selection, and the "Use as starting point" button only on valid drafts.
8. A browser walk from a clean profile at `/` with the fake provider's scripted draft shows the three lines of "What you
   will see".

## Required tests

- Spec validation and build for each `draft_body` shape and each refusal (backend, offline).
- Workspace action submit/apply/undo for `create_draft`, local and relay origins, over-limit and invalid specs.
- Grant issuance on Design and non-Design routes; tool refusal of other ops and of a non-`new` base.
- Starting-point endpoint success and refusals.
- Placeholder refusal on the mesh/FEM and CFD entry points.
- Frontend `.mjs` tests for the Draft mark, placeholder labels and the button.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, STATUS row updated.
