# 462 — TWISTED-TAPE-TUBE-1

Status: cancelled — superseded by Spec 477 after the maintainer rejected an insert-specific product template.
Depends on: none

## Goal

The CAD feature editor can author a straight tube carrying a full-width twisted-tape insert, continuous or cut into
segments, with every dimension editable. The insert is a real solid in the built geometry, and a see-through view lets the
engineer see it inside the tube. This is a bounded parametric twisted-tape capability, not a framework for every insert.

## Why

Directive 8676 makes a coarse CFD comparison of a smooth tube, a continuous twisted tape and a segmented tape mandatory
for alpha. Its first missing link is geometry: today the editor offers only tube, bend, manifold and serpentine. The
insert is generic parametric content from the heat-transfer literature, not a fixed project design.

## Removes or replaces

Nothing is removed. The new feature kind reuses the tube feature path and the existing viewer; no new editor, store or
execution path is added. Spec 460 must merge first so a CFD run refuses this geometry instead of reporting a smooth-tube
result for it.

## What you will see

- In Design → CAD, nell'editor delle feature aggiungi "Tube with twisted tape", imposti spessore, passo, lunghezza dei segmenti e degli spazi, e premi "Rebuild geometry".
- Attivi "See-through" nella vista 3D e vedi il nastro elicoidale dentro il tubo: continuo se il segmento è lungo quanto il tubo, a pezzi altrimenti.
- In Design → CFD, se provi a salvare uno studio o a premere Run con questa geometria, vedi che il tubo con inserto non è ancora supportato.

## Code facts checked at `10e1bbbf`

- `backend/app/modules/bluecad/spec.py::validate_geometry_spec` validates each part kind against a fixed parameter set
  through `backend/app/modules/bluecad/spec.py::_validate_positive_params`.
- `backend/app/modules/bluecad/builders.py::build_part` dispatches on part kind; `backend/app/modules/bluecad/builders.py::_build_tube_run`
  computes analytic volume and ports beside a build123d shape, importing the kernel inside the build, so analytic
  volume is not available offline today.
- `backend/app/modules/bluecad/feature_history.py::compile_feature_sequence` compiles `feature_sequence_v1` steps to
  GeometrySpec parts; `backend/app/modules/bluecad/feature_history.py::FeatureStep` restricts `kind` to four literals and
  `backend/app/modules/bluecad/feature_history.py::FeatureParameter` requires values > 0.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` rebuilds a sequence from a
  single-part spec or the exact serpentine pattern.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` canonicalizes the spec, then refuses every part
  kind except one `tube_run` with `geometry_unsupported`.
- `backend/app/modules/workspaces/design_components.py::record_study_template` refuses a template whose domain cannot be
  derived from the attached geometry.
- `frontend/src/pages/DesignFeatureInspector.tsx::featureDraftProblem` refuses values ≤ 0; the inspector's `KINDS`,
  `LABELS` and `RANGES` tables define kinds, labels and client bounds; its rebuild button reads "Rebuild geometry".
- `frontend/src/components/BluecadGlbViewer.tsx::BluecadGlbViewer` renders the built GLB with opaque materials and has
  no see-through control.

## Geometry contract

Units mm. Literature convention (Manglik and Bergles 1993, J. Heat Transfer 115, Parts I and II): H is the axial length
of a 180° twist, d the tube inner diameter, twist ratio y = H/d, tape width equal to d, tape thickness δ; their
correlations use y and δ/d for snug full-width tapes. The editor labels H "Half-turn pitch (180°)" and shows y.

- Parameters: `outer_d_mm`, `wall_t_mm`, `length_mm` (as the tube), `tape_thickness_mm` (δ), `half_pitch_mm` (H),
  `segment_length_mm` (s), `gap_length_mm` (g). All strictly positive and finite. d = outer_d − 2 wall_t.
- Axis: +x from `port_a` (x = 0) to `port_b` (x = L), as `tube_run`. Cross-section of the tape at station x: the strip
  |−y sin θ + z cos θ| ≤ δ/2 intersected with the bore disk y² + z² ≤ (d/2)², with θ(x) = π x / H (right-handed about
  +x, θ = 0 puts the strip's long axis along +y). The tape is that cross-section swept over its axial intervals; it
  is clipped by the bore and does not overlap the wall, touching it only on the bore surface.
- Segments: intervals [k(s+g), k(s+g)+s] ∩ [0, L] for k = 0, 1, …; phase is θ(x) for all of them, so cuts never
  rotate a piece. s ≥ L gives one continuous tape over the whole tube (g then has no effect, and the editor says so).
  A truncated last piece shorter than 1 mm is dropped; the analytic volume follows the same rule.
- Volume: strip-in-disk area A = 2[a√(R²−a²) + R² asin(a/R)] with a = δ/2, R = d/2, is the same at every θ, so
  tape volume = A × total tape axial length. Part volume = tube annulus volume + tape volume (no overlap).
- Bounds, enforced in the backend and mirrored in the editor: tube bounds as `tube_run`; 0.1 ≤ δ ≤ min(20, d/4);
  d ≤ H ≤ 5000 (y ≥ 1); 1 ≤ s ≤ 5000; 1 ≤ g ≤ 5000; at most 64 tape pieces and at most 200 half-turns over the tube.
- Not editable yet, with reasons: tape-to-wall clearance, handedness, initial phase and a phase jump between segments
  (the validation correlations assume a snug, single-phase tape; pressure drop of a straight tube does not depend on
  handedness); tape material (no structural use in this slice). Each becomes a parameter when a study needs it.

Representation choice: one GeometrySpec part kind `twisted_tape_tube`. A separate insert part needs a containment
relation the connection model lacks; an optional insert on `tube_run` changes that kind's contract and risks an inserted
tube being treated as smooth. The insert stays identifiable because its parameters fully define it: the later CFD step
derives the bore and tape surfaces from them as separate named patches, not from the fused CAD solid.

## Scope

In scope:
- Spec validation, a kernel-independent analytic volume function, the builder and the feature kind for
  `twisted_tape_tube`; synthesize–compile round trip for a single-part spec.
- Editor: kind, labels, bounds, the y readout and the "gap has no effect" note.
- Viewer: a "See-through" toggle that renders all meshes semi-transparent; off by default, no other viewer change.
- A build123d feasibility check, done first in the implementation: build continuous and segmented cases at y = 1, 2.5
  and 10 with the pinned kernel; each piece must be one valid solid inside the bore, kernel volume within 1e-3
  relative of the analytic volume. If the kernel cannot meet this, the implementer stops and reports; no approximate
  geometry is substituted.

Out of scope (binding non-goals):
- Any CFD domain, meshing or study for inserts (next 8676 step, which adds the domain, snappyHexMesh surfaces and the
  pressure-drop check against the literature). Other insert families. Direct 3D modelling tools.

## Files likely touched

- `backend/app/modules/bluecad/spec.py`, `builders.py`, `feature_history.py`
- `frontend/src/pages/DesignFeatureInspector.tsx`, `frontend/src/components/BluecadGlbViewer.tsx`,
  `frontend/src/api/designProject.ts`
- focused tests in `backend/tests/` and `frontend/tests/`

## Design constraints

- `tube_run` parameters, canonical form and digests are unchanged.
- The builder keeps the lazy build123d import; the analytic volume function is pure and tested offline.
- Refusals are explicit `feature_geometry_invalid` / `SPEC_INVALID` errors naming the parameter, never a silently
  clipped or resized tape.

## Acceptance criteria

1. Analytic volume matches the formula for a continuous case, a segmented case, an exact period boundary and a dropped
   sub-millimetre remainder (relative 1e-12), offline.
2. Where build123d is installed, each feasibility case is valid, one solid per piece, inside the bore, and its volume
   is within 1e-3 relative of the analytic value.
3. Out-of-bound, non-finite, boolean and too-many-pieces or too-many-turns inputs are refused with the named error and
   no candidate is created.
4. `tube_run` specs, digests and existing tests are unchanged; the round trip of a single `twisted_tape_tube` spec
   compiles back to the same spec.
5. `derive_fluid_domain` returns `geometry_unsupported` for the new kind; saving a CFD template with it is refused.
6. A browser walk from `/` through visible controls, on a temporary data-root copy, checks the three Italian lines for
   a continuous and a segmented tape, with screenshots in See-through mode.

## Required tests

- Offline tests for validation, bounds, analytic volume, compile and round trip, and the CFD refusal.
- The kernel feasibility test, skipped only where build123d is absent.
- Frontend `.mjs` updates for the new labels and toggle; `npm run build`.
- Browser walk; exact-head CI; severe diff review.

## Disposition

This former ready contract is historical. The maintainer rejected a product template for one insert type; Spec 477 supersedes it with user-authored geometry in a generic CFD chain. The earlier adversarial review does not authorize implementation.

## Adversarial review response

Call 1 (REVISE, no P0, seven P1, three P2). Accepted: exact solid, clipping and volume (2); kernel feasibility gate with
tolerance (3); executable phase, segments and remainder (4); bounds and resource limits (5); zero gap removed by
defining continuity as s ≥ L (6); real control names, See-through toggle and CFD refusal path (7); narrower claim
(8); Manglik–Bergles definitions (9); corrected code facts (10). Partly accepted (1): one part kind stays, because a
separate insert needs a containment relation the model lacks; insert identity comes from its parameters, which the
later CFD step turns into separate named surfaces.
Call 2: GO, no remaining P0 or P1.
