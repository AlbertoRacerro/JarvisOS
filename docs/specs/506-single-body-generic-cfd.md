# 506 — Generic CFD on a Single Body (No Internal Solid)

Status: in_review
Depends on: 491
Per il maintainer: studiare un tubo o una colonna vuoti senza dover aggiungere un corpo interno finto, con la stessa mesh verificata e gli stessi controlli.

## Goal

The generic CFD path (Design → CFD, Specs 478 and 491) can mesh and run a candidate that holds one closed solid only: the
enclosure. The fluid is the enclosure interior, the walls are the enclosure faces minus inlet and outlet, and no internal
body exists. A straight empty pipe, an empty column or an empty box become studyable on the user's own geometry. Every
existing two-solid mapping, digest and run stays valid and byte-identical.

## Why

Spec 478 admits only an enclosure plus one enclosed internal solid, so the most common bodies to study (an empty pipe, an
empty column) cannot be meshed. Users now add a fake second solid to get past the check (the Deen column validation adds a
sparger box that is not part of the case). Spec 504 criterion 2 (laminar pipe at Re 100) needs an empty pipe on this path.
A fake body also distorts the result: its wall, drag force and heat rate appear in the output.

## Removes or replaces

Removes the rule that a candidate holds exactly two solids and that `solid_id` and `solid_wall` always exist. Replaces it
with "one enclosure, plus zero or one internal solid". Nothing else is deleted; the two-solid code paths remain the
reference behaviour. The legacy smooth-pipe path (`domain.py::derive_fluid_domain`) stays as it is (see Code facts).

## What you will see

1. In Design → CFD → Mesh, con una sola parte nella geometria vedi "Nessun corpo interno" e assegni solo ingresso, uscita e pareti.
2. In Design → CFD → Physics non compaiono controlli di parete o forza del corpo interno; i risultati dicono che il corpo interno non c'è.
3. Dalla chat l'assistente legge la stessa configurazione e dice esplicitamente "senza corpo interno"; un tubo vuoto parte e gira.

## Code facts checked at `3792224a`

Every claim names its symbol. "Not checked" marks anything not read at this commit.

Mapping and geometry check:
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::RegionMapping` requires `solid_id: str` (`min_length=1`) and a `solid_wall: NamedPatch`; `NamedPatch.faces` needs at least one face. The model is `extra="forbid"` and frozen.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::native_candidate_solids` refuses with `source_unsupported` unless the canonical GeometrySpec has exactly two parts and no `connections`.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::mapped_native_sources` returns an `(enclosure, solid)` pair and refuses a changed `candidate_digest` with `source_mismatch`.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::check_region` requires distinct part ids, assigns every face of both solids to one of four patches, then builds `outer & inner`, the shell distance (`clearance`) and `outer - inner`. It refuses `containment_unverified` when clearance is within tolerance and `disconnected_fluid` unless the fluid is one solid with two shells (`len(fluid.shells()) == 2`). An enclosure alone has one shell, so this check as written refuses it.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::CheckedRegion` carries `solid`, `clearance_m` and `fluid_volume_m3` (the volume of `outer - inner`).

Surface export and meshing:
- `backend/app/modules/bluecad/export.py::export_cfd_region` loops the four roles, takes `solid` for `solid_wall`, derives the tessellation deflection from `checked.clearance_m`, runs the closed/oriented/volume check per source part, and writes a manifest with a `source` entry per part and `enclosure_valid`/`solid_valid` booleans in `checks`. Its manifest digest feeds the run evidence.
- `backend/app/modules/bluecad/cfd_pipe/snappy_settings.py::PATCH_ROLES` is the four-role tuple. `mesh_dictionaries` refuses any `patches` whose key set differs from it (`PATCHES_INVALID`) and writes one STL geometry, one feature file and one `refinementSurfaces` entry per role.
- `backend/app/modules/bluecad/cfd_pipe/snappy_execution.py::run_snappy_mesh` builds `patches` from `PATCH_ROLES`, calls `export_cfd_region(region.mapping, region.enclosure, region.solid, ...)` and runs `surfaceCheck` once per patch name.
- `backend/app/modules/bluecad/cfd_pipe/mesh_location.py::_fluid` computes `outer - inner` from `region.solid` for `select_location` (the `locationInMesh` point and its clearance).
- `backend/app/modules/bluecad/cfd_pipe/mesh_reading.py::read_mesh_against_cad` loops the four roles, takes `region.solid` for `solid_wall`, compares patch areas and `fluid_volume_m3`, and classifies cell centres against `_fluid(region)`.
- `backend/app/modules/bluecad/cfd_pipe/mesh_setup.py::admit_mesh_setup` calls `check_native_candidate` and `mesh_dictionaries` for the whole setup before any tool starts, building `patches = {role: getattr(region.mapping, role).name for role in PATCH_ROLES}`; with a null `solid_wall` this line raises `AttributeError`.
- `backend/app/modules/workspaces/design_mesh.py` calls `native_candidate_solids` at three sites (the faces read, the setup staleness check and the mesh run start, lines 93, 159 and 248 at this commit), so relaxing its two-part rule changes all three paths. The setup save response returns `region.clearance_m` (around line 222).
- `backend/app/modules/workspaces/design_mesh.py::component_mesh_faces` returns every solid of the candidate by part id (a list, so one part is already representable). `MeshSetupSet.mapping` is a `RegionMapping`; `record_mesh_setup` stores the setup digest of `payload.mapping.model_dump(mode="json")` plus settings and limits through `_setup_digest`. Because the digest is taken over the dumped mapping, a new key on `RegionMapping` would change every existing digest. An existing field becoming optional would not.

Solve and results:
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::resolve_patch_names` requires all four roles with unique names; `verify_checked_mesh` refuses when any mapped role patch has no faces.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_dictionaries` writes `solid_p` boundary conditions into `0/U`, `0/p`, `0/p_rgh`, `0/T`, `0/alphat`, `k`, `omega`/`epsilon` and `nut`, adds `solid_p` to the `wall_shear_stress` and `wall_y_plus` function objects, and defines a `solid_forces` `forces` function object on `(solid_p,)`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::parse_generic_flow_observables` fills the `solid_*` force observables from `solid_forces`, computes wall shear and y+ over `(enclosure_wall, solid_wall)`, and takes `solid_heat_rate_w` from `compute_incompressible_heat_flux` for the `solid_wall` role. `pressure_drop_pa` is the inlet minus outlet area average over the whole length.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_coverage` reads `mapping.get("solid_id", "solid")` and writes the text "enclosed internal solid" and "flow with internal body", plus `scope.domain.solid_id`, into the Spec 470 coverage.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` holds `solid_wall_thermal_mode`, `solid_wall_temperature_k` and `solid_wall_heat_flux_w_m2`; `WALL_ROLES` is `("enclosure_wall", "solid_wall")`, used by `admit_generic_flow_settings` to force `adiabatic` under `simpleFoam`. The admission takes no mapping.
- `backend/app/modules/workspaces/design_generic_cfd.py::record_generic_cfd_setup` is the setup save path for new values (`undo_component_generic_cfd_setup` restores a previous row directly; a restored row is caught by the run-start check): the Design route and `backend/app/modules/agents/hermes/generic_cfd_tool.py::dispatch_generic_cfd_act_tool` both call it, and it runs `admit_generic_flow_settings`. `start_component_generic_cfd_run` re-admits the stored settings with `admit_generic_flow_settings` at run start.
- `backend/app/modules/workspaces/design_generic_cfd.py::start_component_generic_cfd_run` only checks that the stored `mesh_setup["mapping"]` is a dict; the module does not name `solid_id`. `record_generic_cfd_setup` verifies the mesh run through `_verify_mesh_run_for_save` and has the run's `mesh_setup` available.
- `backend/app/modules/agents/hermes/generic_cfd_tool.py::dispatch_generic_cfd_read_tool` and `dispatch_generic_cfd_act_tool` do not reference `solid`, `solid_id` or the mapping (grep found no match). Whether another chat tool writes a mapping is not checked.

Frontend:
- `frontend/src/pages/cfdMeshSetup.ts` holds `MESH_ROLES` (four roles), `proposedParts` (takes two parts, the larger area becomes the enclosure), `draftFrom`, `rolesFor`, the swap helper and `draftProblems` (every role must have a face, the body needs at least one face), and builds the payload with `solid_id: draft.solidId`. `frontend/src/pages/CfdMeshPanel.tsx` shows "Enclosure … · Body …" and the per-face role select.
- `frontend/src/api/designProject.ts` types `mapping: { candidate_digest; enclosure_id; solid_id } & Record<MeshRole, {name; faces}>`.
- `frontend/src/pages/CfdGenericFlowPanel.tsx` shows "Domain parts: enclosure around solid" from `coverage.scope.domain`, the solid-wall thermal controls (`solid_wall_thermal_mode`) and a `simpleFoam` consistency note; `frontend/src/pages/cfdGenericFlowSetup.ts` lists the `solid_wall` section and the `solid_*` observables. The region-mapping controls themselves are in `CfdMeshPanel.tsx`, not in the generic flow panel.

Tests and neighbours:
- `backend/tests/test_478_cfd_region_mapping.py`, `test_478_mesh_setup.py`, `test_478_snappy_settings.py`, `test_478_mesh_reading.py`, `test_478_mesh_location.py`, `test_491_generic_flow_execution.py`, `test_491_design_generic_cfd.py` and `test_491_generic_cfd_tool.py` build two-solid mappings (`solid_id` literals). None is a `_conformance` test.
- `e2e/euler_deen_validation.py` (on branch `fix/624-deen`, not on master at this commit) builds two `draft_body` boxes, the column and a 30 mm sparger box, sets `solid_id: "sparger"` and uses the sparger top face as the inlet. The sparger sits one cell above the floor so containment passes. This is the workaround: the second solid exists only to satisfy `native_candidate_solids`.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` accepts exactly one `tube_run` part and returns a `FluidDomain` (bore diameter and length from the parameters: `outer_d - 2 wall_t`). It builds no solid, faces, named patches or mesh input, and the bore is a number derived from a hollow tube part. Nothing in it can be reused for a named-face enclosure, so it is not reused. The one-part idea is already accepted there, which supports the same rule on the generic path.
- `backend/app/modules/bluecad/spec.py::SUPPORTED_PART_KINDS` includes `draft_body` (shape `box`, `cylinder`, `sphere`), each one closed solid. A one-part candidate holding a cylinder `draft_body` is a straight empty pipe whose end caps are the inlet and outlet faces. Whether the `bend` and `tube_run` kinds yield a fluid-filled solid is not checked; `tube_run` is a hollow tube, so a bend is out of scope here.
- Spec 502's `euler_euler_execution.py` is not on master at this commit. Whether it also reads `solid_id` or `solid_wall` is not checked; the implementation must check it before merge.

## Capability map entries touched

- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py`, `export.py`, `snappy_settings.py`, `mesh_reading.py`, `mesh_location.py`: `wired` (same consumers as today; behaviour widened).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`: `wired` (same consumers).
- `GET .../components/{component_id}/cfd-mesh/faces`: `wired`; payload shape unchanged.
- `PUT .../components/{component_id}/cfd-mesh/setup` (mesh setup write): `wired`; accepts a mapping with no internal body.
- `jarvis_generic_cfd_read` / `jarvis_generic_cfd_act`: `wired`; the read result states whether an internal body exists.

## Scope

In scope:
- A candidate with one native solid is admitted as an enclosure-only candidate. A candidate with two solids behaves exactly as today.
- `RegionMapping.solid_id` and `RegionMapping.solid_wall` become optional together: both set (today) or both null (no internal body). Any other combination is refused. A null pair is written explicitly in new mappings, never inferred from a missing key. No new key is added to the model, so the dumped mapping and `_setup_digest` of every existing mapping stay identical.
- Enclosure-only geometry checks: the enclosure is one valid closed solid; the fluid is the enclosure interior (one solid, one shell); every enclosure face is assigned to inlet, outlet or enclosure wall; no containment or clearance check applies. The same face-ambiguity, unit, transform, tolerance and digest checks run.
- Surface export, `surfaceCheck`, `blockMesh`, `snappyHexMesh`, `checkMesh` and the CAD-vs-mesh reading run with three patches. The mesh quality limits, mesh bands, cell limits, `locationInMesh` admission and staleness checks (`candidate_digest`, `setup_digest`) are the same as for two solids. The surface manifest records that no internal body exists.
- Solve with three patches: no `solid_wall` boundary condition, no `solid_forces`, wall shear and y+ over the enclosure wall only. Coverage and results state "no internal body". The `solid_*` observables are absent, shown as "not applicable: no internal body" in the UI, never as zero.
- Settings that cannot apply without an internal body (`solid_wall_*`) are refused with `SOLID_WALL_NOT_APPLICABLE` (HTTP 422, the same detail shape as the existing `SETTING_*` refusals) when a value other than the default is stored; an explicit value equal to the default is accepted. The refusal lives in `record_generic_cfd_setup`, so the Design route and `jarvis_generic_cfd_act` enforce it identically, and is repeated in `start_component_generic_cfd_run`: a stored flow setup with non-default `solid_wall_*` whose mesh setup has since become enclosure-only is refused at run start and its read shows the stale reason `solid_wall_settings_without_body`, never silently ignored. In the UI they are shown as "not applicable" with the reason, so no hidden setting stays active.
- `mesh_setup.py::admit_mesh_setup` and the three `native_candidate_solids` call sites in `design_mesh.py` accept a one-part candidate. For an enclosure-only region the save response carries `clearance_m: null`, and the surface manifest carries `internal_body: false`, `clearance_m: null`, `enclosure_solid_triangle_intersection: null` and its `checks` carry `enclosure_valid` only, with no `solid_valid`; a two-solid manifest carries no `internal_body` key, so its digest is unchanged.
- UI and chat state "no internal body" explicitly and accept it: the Mesh panel with one part, the Physics panel domain line and thermal sections, the chat read result.

Out of scope (binding non-goals):
- More than one internal body, porous media, moving parts, multiple inlets or outlets.
- New part kinds (a fluid-filled bend or column solid) and deriving a fluid domain from a hollow `tube_run`. A bend needs a CAD source solid first; PARK it in `docs/FUTURE_IMPROVEMENTS.md`.
- Changing the legacy `PipeStudyContract` path, `domain.py::derive_fluid_domain`, Windows launchers or any `_conformance` test.
- A migration of stored mapping records. Old records are read as they are.
- Inventing new solver controls, pressure probes or pipe-specific logic in product code (see criterion 1: the section pressure drop is computed by the validation harness).

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing. About 15 files and 8 test files.

- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py`
- `backend/app/modules/bluecad/export.py`
- `backend/app/modules/bluecad/cfd_pipe/snappy_settings.py`
- `backend/app/modules/bluecad/cfd_pipe/snappy_execution.py`
- `backend/app/modules/bluecad/cfd_pipe/mesh_setup.py`
- `backend/app/modules/bluecad/cfd_pipe/mesh_location.py`
- `backend/app/modules/bluecad/cfd_pipe/mesh_reading.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py` (only if the refusal lives there)
- `backend/app/modules/workspaces/design_generic_cfd.py` (refusal in `record_generic_cfd_setup` and at run start)
- `backend/app/modules/workspaces/design_mesh.py` (the three `native_candidate_solids` call sites and the save response `clearance_m`)
- `backend/app/modules/agents/hermes/generic_cfd_tool.py` (read result wording)
- `frontend/src/pages/cfdMeshSetup.ts`, `CfdMeshPanel.tsx`, `CfdGenericFlowPanel.tsx`, `cfdGenericFlowSetup.ts`, `frontend/src/api/designProject.ts`
- `frontend/tests/` (the existing `.mjs` tests that assert the changed literals, plus one new file added to the `build` chain)
- `e2e/506_single_body_cfd_walk.mjs`, `e2e/generic_cfd_single_pipe_validation.py` (validation harness)
- `backend/tests/` (see Required tests), `docs/MODULES.md` (generated), the touched `module.toml` files if their purpose text changes

## Design constraints

- Identity: the `RegionMapping` of a two-solid setup dumps to the same JSON, the same `_setup_digest`, the same `candidate_digest`, the same patch names, the same generated `system/` dictionaries, the same surface manifest digest and the same `generic_flow_setup_digest` as before. A pinned golden value taken on master before the change is the proof.
- Enclosure-only is explicit: a one-part candidate needs a mapping with `solid_id: null` and `solid_wall: null`. A two-part candidate with a null pair is refused with a repairable code (every part of the candidate must be mapped); a one-part candidate with a `solid_id` is refused (`source_mismatch`). The two-part null-pair refusal code is `internal_body_unmapped`.
- Tessellation deflection: two-solid regions keep `min(1e-3, clearance_m / 4)` (`export.py::export_cfd_region`). An enclosure-only region uses `min(1e-3, b_min / 40)` m, where `b_min` is the smallest edge of the enclosure's axis-aligned bounding box; the value and its rule are recorded in the manifest. Tolerance and mesh bands use the same rules as two solids.
- `RegionMapping.solid_id` and `solid_wall` are nullable but required: no default, a missing key is refused by the model. `generic_flow_coverage` and the manifest read them without a fallback value (today `mapping.get("solid_id", "solid")` must go).
- Every refusal keeps `RegionMappingError(code, identities, message)` and the HTTP detail shape.
- No new dependency, no schema change. Mapping JSON is stored inside the existing mesh-setup row; confirm no column change is needed (not checked).
- Native settings: no setting that the model or the chat can change is hidden from the user. Settings inactive without an internal body are shown as "not applicable" with the reason, not removed from the schema, so existing setups stay valid.
- Public repository: use only generic names (`pipe`, `enclosure`); no private project content.

## Acceptance criteria

1. **Empty pipe, laminar Re 100, against Hagen–Poiseuille.** A candidate with one cylinder `draft_body` (nominal diameter D = 10 mm, length L = 30 D, axis along one coordinate axis) is mapped with no internal body, meshed (checked Spec 478 mesh, status `meshed`) and solved with `simpleFoam`, `laminar`, `volumetric_flow_rate` at the Q that gives Re = 4Q/(π ν D) = 100 on the installed OpenFOAM v2412, with these settings changed from the Spec 491 defaults and nothing else: `simulationType` `laminar`, `inlet_spec` `volumetric_flow_rate` with the Q above, the fluid viscosity, and `endTime` large enough that the residual target is reached before it (convergence requirement: residual target reached, and the section dp changes by less than 0.1 % over the last 100 iterations; a run that does not converge fails the criterion, it is not tuned). The compared section runs from 10 D after the inlet to 2 D before the outlet (L_s = 18 D), well past the development length of a uniform inlet profile at Re 100 (about 0.06 Re D ≈ 6 D; Durst et al. 2005). The reference uses the effective diameter D_eff = sqrt(4 A/π), where A is the cross-section area of the checked mesh averaged over the compared section; A is measured from the mesh and recorded before any solver field is read, and the nominal D is reported beside it. References (Bird, Stewart and Lightfoot, section 2.3): dp = 128 μ L_s Q/(π D_eff⁴) and τ_w,ref = dp_ref · A/(P · L_s), where P is the wall perimeter from the mesh wall area of the section divided by L_s, so the hydraulic diameter D_h = 4A/P of the mesh is used and no circular perimeter is assumed. The validation harness computes the area-averaged static pressure on cross-sections and the wall shear averaged over the section from the final-time fields. Band, declared here before any run: three meshes with a refinement ratio of about 1.5 are run, and the Roache grid convergence index GCI_fine (safety factor 1.25, observed order p computed and bounded to [1, 2]) is computed on the normalised ratios dp/dp_ref and τ_w/τ_w,ref, each mesh with its own A and P; non-monotone or divergent convergence across the three meshes fails the criterion; acceptance is |dp_fine − dp_ref| / dp_ref ≤ max(2 %, 2·GCI_fine) with GCI_fine ≤ 2 %, and the same for τ_w with 3 % in place of 2 %. These numbers are never changed after a result. The full-length `pressure_drop_pa` observable is not the compared quantity (it includes the developing region). The harness reports nominal and effective diameter, the references, the observed values, the discrepancies, GCI, the mesh cells, the settings with their sources and the logs. Result: see "Criterion 1 result" below.
2. **Two-solid identity.** For a pinned two-solid fixture, the dumped mapping, `_setup_digest`, generated mesh dictionaries, surface manifest digest and `generic_flow_setup_digest` equal literal values recorded from master before the change; an existing stored two-solid record loads and validates unchanged.
3. **Same checks.** An enclosure-only run still refuses on a bad mesh (mesh quality limit, area/volume band, disconnected region or cell outside the fluid), on a changed candidate (`candidate_digest`), on a changed setup (`setup_digest`) and on a stale mesh, exactly as two-solid runs do.
4. **Explicit "no internal body".** The Mesh panel with one part shows "No internal body" and offers only inlet, outlet and enclosure wall; the Physics panel and results state "no internal body" and show no solid-wall controls or `solid_*` observables as active; the chat read result carries the same fact. A saved setting that would apply only to an internal body is refused with its reason.
5. **Browser walk from `/`** (`e2e/506_single_body_cfd_walk.mjs`). From a clean profile at `/`: author the one-cylinder candidate through the existing chat-sketch path (only the model's proposal is seeded; every later step uses visible controls), attach it in Design, open CFD → Mesh, map inlet, outlet and wall, run the mesh, open Physics, run the flow, see the results and the "no internal body" statements, change a setting and rerun. The evidence directory is attached before the maintainer is asked to look. Scope split (coordinator decision): Design has no filled-body control yet, so the complete walk from `/` with visible controls only, including authoring in Design, the mesh run and the flow run, is Spec 508 criterion 9, not this criterion.

### Criterion 1 result

Run with `e2e/generic_cfd_single_pipe_validation.py` on the installed OpenFOAM v2412.

- **Passed series** (head `277b502d`): all three meshes converged; dp discrepancy 0.104 % (band 2 %), τ_w discrepancy 0.109 % (band 3 %), GCI_fine 0.19 % for both; observed order 2.41, with 2.0 used; refinement ratios 1.49 and 1.49; 77,703 / 257,950 / 854,112 cells.
- **The first complete series failed** (head `89c8f336`, product-default mesh refinement): mesh ratios 1.35 and 1.28, so the refinement was not systematic; GCI divergent; fine-mesh dp error 1.71 %. After that result and before the rerun, the harness declared that the actual ratios must lie in [1.3, 1.7] or no GCI is computed. An earlier attempt at `162cecb6` stopped before solving, on the host memory ceiling. No band or GCI cap was changed.
- **Limit of the passing series:** it uses uniform meshes (`surfaceLevel` 0 0, `featureLevel` 0, `padding_fraction` 0.005), only the background block counts changing. It therefore does not validate the product-default mesh refinement.
- **Run settings used beyond those listed above** (user-sourced): `processors` 8, `wall_seconds` 7200, `writeInterval` 100. `endTime` was 2000, with a second run at 1900 for the 100-iteration dp change.

## Required tests

Offline, with the fake pack and no provider.

- `backend/tests/test_478_cfd_region_mapping.py` (or a new `test_506_single_body_mapping.py`): one-part candidate accepted; null pair valid; `solid_id` without `solid_wall` (and the reverse) refused; one part with a `solid_id` refused; two parts with a null pair refused; fluid shell count 1 for enclosure-only; face ambiguity, units, transform and digest checks unchanged.
- Golden identity test: a two-solid mapping dumps to the same JSON and `_setup_digest`, and `mesh_dictionaries`, `export_cfd_region` manifest and `generic_flow_dictionaries` output equal pinned strings from master.
- `test_478_snappy_settings.py`-style: three-patch `mesh_dictionaries` has no `solid_wall` geometry, feature or refinement surface; the four-patch output is unchanged; a patch map with neither exact shape is refused.
- Export and mesh reading: `export_cfd_region` writes three STL patches and a manifest with the one source and no `solid_valid`; `read_mesh_against_cad` over a three-patch fixture mesh checks the fluid volume against the enclosure volume.
- `test_491_generic_flow_execution.py`-style: `generic_flow_dictionaries` for three patches has no `solid_p` entries and no `solid_forces`; observables omit the `solid_*` keys as not applicable; coverage text and `scope.domain.solid_id` say no internal body.
- `test_491_design_generic_cfd.py`: a non-default `solid_wall_*` setting is refused with `SOLID_WALL_NOT_APPLICABLE` when the mesh setup has no internal body, both through the Design route and through `jarvis_generic_cfd_act`, and accepted when it has one; a stored flow setup with non-default `solid_wall_*` on a mesh setup that became enclosure-only is refused at run start and reads stale with `solid_wall_settings_without_body` among its reasons (together with `geometry_changed` or `mesh_setup_changed`).
- Mapping shape: a mapping missing the `solid_id` or `solid_wall` key is refused (nullable but required); a two-part candidate with a null pair is refused with `internal_body_unmapped`; `admit_mesh_setup` admits a three-patch setup; the three `design_mesh.py` paths (faces, staleness, run) accept a one-part candidate; the save response has `clearance_m: null`.
- `test_491_generic_cfd_tool.py`: the read result names no internal body for an enclosure-only setup.
- Frontend `.mjs`: `cfdMeshSetup.ts` proposes no internal body for one part and refuses a missing patch role; the panel strings "No internal body", "not applicable" and the existing literals; the new file is in the `package.json` `build` chain.
- Real-environment evidence (not a unit test): criterion 1 run on the installed OpenFOAM v2412 (`e2e/generic_cfd_single_pipe_validation.py`), and criterion 5 walk.

## Definition of done

Test gate green (see `AGENTS.md`), including `scripts/gen_modules.py` and `scripts/generate_frontend_contracts.py --check`; acceptance criteria met with the real run and the walk; one severe review of the diff, plus a second qualified reviewer because the change touches the identity of stored mapping records and the solver case writer; spec status updated; Spec 502 impact checked against `euler_euler_execution.py`.
