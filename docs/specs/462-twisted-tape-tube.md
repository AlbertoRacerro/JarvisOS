# 462 — TWISTED-TAPE-TUBE-1

Status: planned
Depends on: 460

## Goal

The CAD feature editor can author a straight tube that carries a literature-type twisted-tape insert, continuous or cut
into segments, with every dimension editable and referenced to the tube bore. The insert is a real solid in the built
geometry, so the CAD view, the volume checks and later studies see the same body.

## Why

Directive 8676 makes a coarse CFD comparison of a smooth tube, a continuous twisted tape and a segmented tape mandatory
for alpha. Its first missing link is geometry: today the editor offers only tube, bend, manifold and serpentine. The
insert must be authored as generic parametric content, not as a fixed design in the core.

## Removes or replaces

Nothing is removed. The new feature kind reuses the tube feature path; no new editor, store or execution path is added.
Spec 460 must be merged first so a CFD study refuses this geometry instead of reporting a smooth-tube result for it.

## What you will see

- In Design → CAD, nell'editor delle feature aggiungi "Tube with twisted tape" e imposti spessore, passo, lunghezza dei segmenti e degli spazi.
- Premi Apply e il modello 3D mostra il nastro elicoidale dentro il tubo, continuo se lo spazio è 0, a pezzi altrimenti.
- Se apri Design → CFD con questa geometria, premi Run e vedi che lo studio con inserto non è ancora supportato.

## Code facts checked at `10e1bbbf`

- `backend/app/modules/bluecad/spec.py::validate_geometry_spec` validates each part kind against a fixed parameter set.
- `backend/app/modules/bluecad/builders.py::build_part` dispatches on part kind; `backend/app/modules/bluecad/builders.py::_build_tube_run`
  returns analytic volume, bounding box and `port_a`/`port_b` frames beside the build123d shape.
- `backend/app/modules/bluecad/feature_history.py::compile_feature_sequence` compiles `feature_sequence_v1` steps to
  GeometrySpec parts; `backend/app/modules/bluecad/feature_history.py::FeatureStep` restricts `kind` to four literals.
- `backend/app/modules/bluecad/feature_history.py::synthesize_feature_sequence_from_spec` rebuilds a sequence from a
  single-part spec for the editor.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` refuses every part kind except one `tube_run`.
- `frontend/src/pages/DesignFeatureInspector.tsx::featureDraftProblem` and its `KINDS`, `LABELS` and `RANGES` tables
  define the editable kinds, labels and client-side bounds.

## Scope

In scope:
- GeometrySpec part kind `twisted_tape_tube` and feature kind of the same name, with parameters (mm unless stated):
  `outer_d_mm`, `wall_t_mm`, `length_mm` (as the tube); `tape_thickness_mm`; `twist_pitch_mm`, the axial length of a
  180° turn (twist ratio y = pitch / bore is shown, not stored); `segment_length_mm`; `gap_length_mm` (0 allowed).
  Tape width equals the bore. Segments repeat (segment, gap) from `port_a`; the helix phase is continuous along the
  axis, so gap 0 is exactly one continuous tape. The last segment is truncated at the tube end.
- Builder: tube solid plus one helicoid strip per segment, unioned with the tube wall where they touch; analytic volume
  = tube annulus volume + tape thickness × bore × total tape axial length (a twisted strip keeps its axial
  cross-section). Ports and bounding box as `tube_run`; the part connects like a tube.
- Feature editor: the new kind with labels and ranges; validation refuses thickness ≥ bore / 2, pitch < bore / 2,
  segment length ≤ 0, gap < 0, and a segment longer than the tube with gap > 0.
- Round trip through `synthesize_feature_sequence_from_spec` for a single-part spec.

Out of scope (binding non-goals):
- Any CFD meshing, domain or study for inserts; 460 keeps refusing it. A later spec of the 8676 chain adds the domain,
  snappyHexMesh path and the Manglik–Bergles pressure-drop check.
- Tape-to-wall clearance, segment phase offset between segments and tape materials: not editable yet, because the
  literature correlations the chain validates against assume a full-width tape with continuous phase. Each is a
  parameter later, not a hidden constant.
- Direct 3D modelling tools and any change to other part kinds.

## Files likely touched

- `backend/app/modules/bluecad/spec.py`, `builders.py`, `feature_history.py`
- `frontend/src/pages/DesignFeatureInspector.tsx`, `frontend/src/api/designProject.ts`
- `backend/tests/` focused BlueCAD tests; `frontend/tests/` for the inspector strings
- `docs/MODULES.md` only if `module.toml` changes (regenerated)

## Design constraints

- Existing specs and digests are unchanged: `tube_run` keeps its parameters and canonical form.
- The builder stays behind the lazy build123d import; schema and volume tests run without the CAD kernel.
- Refusals are explicit `feature_geometry_invalid` / `SPEC_INVALID` errors, never a silently clipped tape.

## Acceptance criteria

1. A feature sequence with one `twisted_tape_tube` compiles to a spec whose analytic volume matches the formula above
   for gap 0 and gap > 0 (relative tolerance 1e-9), and the kernel volume matches it within the existing build tolerance
   where build123d is installed.
2. Invalid thickness, pitch, segment or gap values are refused with the named error and no candidate is created.
3. `tube_run` specs, digests and existing tests are unchanged.
4. `derive_fluid_domain` refuses the new kind with `geometry_unsupported`.
5. A browser walk from `/` through visible controls checks the three Italian lines above.

## Required tests

- Focused offline tests for spec validation, analytic volume, compile and synthesize round trip, and refusals.
- One kernel test, skipped only where build123d is absent, comparing kernel and analytic volume for both cases.
- Frontend `.mjs` test updates for the new labels; `npm run build`.
- Browser walk on a temporary data-root copy; exact-head CI; severe diff review.

## Readiness and direction

Planned. Ready after the two-call adversarial review. Build waits for the direction-check answer and for 460 to merge.
