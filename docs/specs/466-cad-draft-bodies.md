# 466 — CAD-DRAFT-BODIES-1

Status: ready
Depends on: none

## Goal

From any Jarvis conversation, the assistant can show a visual **"what I understood"** sketch directly in the chat — by default a quick **2D orthographic sketch (SVG)** or, when 3D helps, a **3D rendered view (SVG) plus a downloadable STL file** that opens in FreeCAD or any external CAD viewer — built from the typed parts the CAD screen already edits (tubes, bends, joints, manifolds, floats, …) plus labelled placeholder bodies (`draft_body`: box, cylinder, sphere) for anything without a typed part yet. Every part states where its numbers come from (`stored` from an existing valid candidate, or `assumed` by the assistant).

A **draft design in Design → CAD** is created **only when the engineer asks for it** (by asking in chat, or by clicking **"Salva come bozza in Design → CAD"** on a chat sketch card). When created, the CAD draft is built by `build123d`, shown in the existing CAD viewer with a "Draft" mark, and removed by Undo. "Use as starting point" turns a draft into an ordinary design; each placeholder can be replaced by a typed part (or deleted) via `replace_part` ("Replace with…") in Design → CAD and by the assistant. Analyses (CFD, mesh/FEM), promotion and print hand-off refuse a design that still holds placeholders.

## Why

Directive L20261208075023-3247 §2.2 (build123d first), directive L20261208181949-6c4c §2 rules 1 and 13 (draw the sketch from stored state; tag where every number comes from), and the maintainer's **2026-12-09 direction**: by default, "what I understood" belongs as a fast image (and STL when 3D) in the chat without cluttering Design → CAD with draft candidates; creating a Design → CAD draft is an explicit on-request step. Rendering must reuse an existing, fast open-source renderer already available in the CAD stack — no new drawing application and no new heavyweight rendering dependency.

## Renderer choice (checked against installed stack at `1e9c4f27`)

Checked in `backend/.venv`:
- **Installed**: `build123d 0.11.1`, `OCP 7.9.3.1`, `svgwrite 1.4.3`.
- **Not installed**: `matplotlib`, `trimesh`, `pyvista`, `vtk`, `cairosvg`, `PIL`.

**Selected renderer**: `build123d`'s built-in OpenCASCADE hidden-line-removal projection (`shape.project_to_viewport(viewport_origin)` returning visible + hidden edges) exported via `build123d.ExportSVG` (with `svgwrite` for clean dimension/label callouts if needed) plus `build123d.export_stl` (`backend/app/modules/bluecad/export.py`) for 3D STL export.
- Reuses the exact `build123d` solid builder (`backend/app/modules/bluecad/builders.py::build_part`) already used for CAD candidates — zero new dependencies, zero headless browser, zero GPU required, deterministic and sub-second for ≤60 parts.
- SVG previews are served as files via `<img src="...">` with `Content-Type: image/svg+xml`, `Content-Security-Policy: sandbox`, and `X-Content-Type-Options: nosniff` (never `dangerouslySetInnerHTML`).

## Removes or replaces

Nothing removed. Studio geometry scripts (`studio_draft`), Studio references (spec 194), and the AI brief-to-candidate loop (`loop.py`) keep their existing roles. No existing path becomes dead.

## What you will see

- Chiedi a Jarvis per esempio "disegnami come hai capito l'impianto": nella **chat** compare subito una scheda con l'**immagine dello schizzo** (vista 2D o vista 3D isometrica) e l'elenco dei pezzi con misure e origine dei numeri (dal progetto salvato o ipotesi). Se lo schizzo è 3D, nella stessa scheda c'è il pulsante **Scarica STL** per aprirlo in un viewer CAD esterno. Design → CAD non viene modificato.
- Se vuoi portarlo nel CAD, clicchi **Salva come bozza in Design → CAD** sulla scheda (oppure chiedi a Jarvis di creare una bozza nel CAD): in Design → CAD compare un progetto con l'etichetta **Draft**, fatto di parti tipizzate più blocchi semplici con il loro nome (es. "vasca"), annullabile con Undo.
- Nel CAD, selezionando un blocco semplice, **Replace with…** lo sostituisce con un pezzo vero nella stessa posizione; **Use as starting point** toglie l'etichetta Draft. Finché restano blocchi semplici, CFD, FEM, Promote e stampa rifiutano elencando i blocchi da sostituire.

## Code facts checked at `1e9c4f27`

- `backend/app/modules/bluecad/spec.py::canonicalize_geometry_spec` validates a GeometrySpec; `SUPPORTED_PART_KINDS` lists the eight typed kinds; `_validate_frame` validates a part frame (origin and direction).
- `backend/app/modules/bluecad/builders.py::build_part` dispatches each kind to a `build123d` builder returning a `BuiltPart`.
- `backend/app/modules/bluecad/export.py` already calls `bd.export_stl(shape, out_dir / "model.stl")` and `bd.export_gltf(...)`.
- `backend/app/modules/bluecad/candidate_build.py::build_geometry_candidate` builds, exports (STEP/STL/GLB) and validates a candidate from a spec, and parks it on failure.
- `backend/app/modules/bluecad/routes.py::get_bluecad_artifact_content` serves workspace-scoped CAD artifacts via `FileResponse`; `promote_candidate_endpoint` and `open_bluecad_artifact_in_slicer` own promotion and print hand-off.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` converts a candidate's GeometrySpec to CFD input; `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` reads the build manifest (`BuiltPart.manifest_entry`, which carries part `kind`) before meshing and FEM.
- `backend/app/modules/workspace_actions/bluecad_actions.py::apply_bluecad_request` applies typed edit ops to an existing valid candidate and `_create_candidate` derives a child candidate; `backend/app/modules/workspace_actions/service.py::undo` archives the child; `backend/app/modules/workspace_actions/service.py::find_local_duplicate` deduplicates identical requests per interaction.
- `backend/app/modules/workspace_actions/models.py::BluecadAction` is the discriminated union of BLUECAD ops; `backend/app/modules/agents/hermes/broker_mcp.py::_BLUECAD_ACT_TOOL` is its tool schema.
- `backend/app/modules/ai/thread_service.py::_install_surface_grants` issues `jarvis.bluecad_read`/`_act` on Design → CAD.
- `frontend/src/components/ai/WorkspaceActionCards.tsx` renders action cards inside the Jarvis chat sidecar (already supports rich surface-specific cards like `studioProposal(action)`).

## Scope

In scope:
- **Placeholder part kind** `draft_body` in GeometrySpec (JSON schema and runtime validator agree): part-level `label` (1–60 printable characters, allowed only on this kind), `params.shape` one of `box` (`size_x`, `size_y`, `size_z`), `cylinder` (`diameter`, `length`) or `sphere` (`diameter`); dimensions in mm, finite, 0.1–100000; no other keys. Placement by the existing `frame`: origin is the body centre; `direction` is the cylinder axis and the box local x; box local z is global z projected perpendicular to `direction` (global y when vertical). Extend `bluecad/assembly.py::_frame_placement` and `bluecad/models.py::BuiltPart.placed` (plus `_transform_bbox`) to apply full 3D orthonormal frame orientation when `direction[2] != 0`, preserving exact existing 2D Z-rotation behavior when `direction[2] == 0`. Placeholders have no ports; connections naming one are refused. Overlap is allowed and not checked.
- **Number sources**: every part in a sketch or draft request carries `source`: `{"stored": {"candidate_id", "part_id"}}` or `{"assumed": "<reason ≤200 chars>"}`. A stored source must name a valid candidate of the same workspace whose part has the same kind, params and frame (canonical comparison); otherwise the request is refused and writes nothing. Sources are stored in the sketch metadata / action outcome and shown on the chat card; they are not GeometrySpec keys.
- **Default path — Chat sketch (`op = "render_sketch"`)**:
  - Builds the geometry in a spawned subprocess with `DEFAULT_TIMEOUT_SECONDS = 30.0` (matching `build_geometry_spec`) via `build_part` (up to 60 parts; does NOT create a `bluecad_candidates` row or touch Design → CAD).
  - Supports `mode`: `"2d"` (orthographic projection: `view` in `{"top", "front", "side"}`, default `"top"`, rendered via `build123d.project_to_viewport` with explicit `viewport_up=(0, 1, 0)` for `top` and `(0, 0, 1)` for `front`/`side` + `ExportSVG` with part labels/legend) or `"3d"` (isometric projection via `project_to_viewport((1, 1, 1), viewport_up=(0, 0, 1))` + `ExportSVG`, PLUS `model.stl` exported via `build123d.export_stl`).
  - Stores the sketch artifacts under `data_root / workspaces / <workspace_id> / bluecad_sketches / <sketch_id>/` (`sketch.json` containing the canonical spec + sources + note + mode, `preview.svg`, and `model.stl` when `mode="3d"`). `sketch_id` is a server-generated UUID4 hex string; failed renders remove their partial directory before raising; keep at most 100 newest sketch directories per workspace (pruning oldest on write). No SQLite migration.
  - Exposes workspace-scoped read and promote routes, all validating strict UUID-hex `sketch_id` format and `.resolve().relative_to(sketches_dir.resolve())`:
    - `GET /workspaces/{workspace_id}/bluecad/sketches/{sketch_id}/preview.svg` (`FileResponse`, `media_type="image/svg+xml"`, headers `Content-Security-Policy: sandbox` and `X-Content-Type-Options: nosniff`);
    - `GET /workspaces/{workspace_id}/bluecad/sketches/{sketch_id}/model.stl` (`FileResponse`, `media_type="model/stl"`, attachment download; 404 when `mode="2d"`);
    - `POST /workspaces/{workspace_id}/bluecad/sketches/{sketch_id}/promote-draft` (creates the on-request CAD draft candidate from saved `sketch.json`).
  - Executes immediately (`tier="immediate"`, `undo_available=False` since no CAD candidate is created to archive) on any route. Deduplicated per interaction via `find_local_duplicate`.
  - `ActionOutcome` (preserving `_STRICT = ConfigDict(extra="forbid")`) gains an optional typed `sketch: CadSketchOutcome | None = None` field carrying `sketch_id`, `mode`, `preview_url`, `stl_url: str | None`, `draft_note`, `parts` (with `kind`, `label`, `dimensions`, `source`), and `promote_url`.
  - Rendered inside `WorkspaceActionCards.tsx` via a dedicated sketch card branch (analogous to `studioProposal(action)`): shows `<img src={sketch.preview_url} alt={sketch.draft_note} />`, the parts list with kind/label/dimensions/source, **Scarica STL** link when `sketch.stl_url` is present, and a **"Salva come bozza in Design → CAD"** button that invokes `POST /workspaces/{workspace_id}/bluecad/sketches/{sketch_id}/promote-draft` to create the CAD draft on explicit user click.
- **On-request path — CAD Draft in Design → CAD (`op = "create_draft"`)**:
  - Invoked only when the engineer explicitly asks for a CAD draft in Design → CAD or clicks **"Salva come bozza in Design → CAD"** on a chat sketch card.
  - `workspace_actions/models.py::ActionRequest.actions_match_surface` admits `render_sketch`, `create_draft`, and `replace_part` on `surface="bluecad"`, allowing `base_revision="new"` only for `render_sketch` and `create_draft`. `workspace_actions/service.py` (`submit` and `apply`) branches on `base_revision == "new"` for those ops (skipping the `get_candidate` staleness lookup), and `bluecad_actions.py::_create_candidate` inserts `parent_candidate_id = None` (never `"new"`) to satisfy the `bluecad_candidates` FK constraint.
  - Stores optional top-level `draft` object `{"note": "<what I understood, ≤400 chars>"}` in the GeometrySpec; a candidate shows the "Draft" mark iff its spec has `draft`, and edit children keep it.
  - Built by `build_geometry_candidate` (STEP/STL/GLB + manifest). On the Design → CAD route a local request is immediate with Undo (archive); off the CAD route it is a proposal written only on Apply (or immediate when triggered directly by the user clicking "Salva come bozza in Design → CAD").
  - Build failure after Apply parks the candidate (`agent_action_failed`) and returns `refused` with the build message.
- **Assistant tools** (grant `jarvis.bluecad_draft`, scoped to the workspace and interaction, issued in every Hermes interaction in a workspace):
  - `jarvis_cad_draft_read` lists the five newest valid candidates with their parts (kind, params, frame, label), at most 60 parts each.
  - `jarvis_cad_draft` supports `op = "render_sketch"` (default) and `op = "create_draft"` (only when the user asked for a CAD draft in Design → CAD), with `base_revision = "new"`, name, `draft_note`, `mode` (`"2d"` or `"3d"`), and at most 60 parts plus connections. The grant cannot edit, archive, promote or confirm existing candidates.
  - Wired through `broker_mcp.py`, `supervisor.py` (`HERMES_TOOL_ALLOWLIST`, `_TOOL_TO_CAPABILITY`, `_CAPABILITY_REGISTRY`, and a dedicated dispatch handler for `jarvis_cad_draft` instead of `_workspace_action_tool` so it works on any route including `surface="none"` with `base_revision="new"`), `worker_shim.py` (`ADMITTED_TOOLS`, `mcp_servers.jarvis.tools.include`), `provenance.py`, and `tool_disclosure.py` (placed in `TOOL_AREAS["cad_fem"]`, keeping `CORE_ALWAYS_LOADED_TOOLS` unchanged).
  - In `thread_service.py::_install_surface_grants`, issue `jarvis.bluecad_draft` before the early return for non-surface routes (alongside `jarvis.calc_run`) and preserve its `grant_id` line when `compact=True` slices the grant block.
  - Tool description instructs the assistant: read stored designs first, copy stored parts with `stored` source, use typed parts where available and `draft_body` otherwise, **default to `render_sketch` (`mode="2d"` for flat/layout sketches, `mode="3d"` with STL when 3D helps)**, use `create_draft` only when the engineer asks to save a draft in Design → CAD, and ask "procediamo con quello che ho capito?".
- **CAD draft editing & refusals**:
  - New edit op `replace_part` on the BLUECAD surface (`jarvis_bluecad_act` + "Replace with…" in Design → CAD): replaces one `draft_body` by a typed part keeping `part_id` and `frame` (allowed even when it is the only part); `set_part_param` accepts placeholder dimensions in mm/cm/m.
  - **"Use as starting point"** button on a valid draft revision derives a child via the existing child path without `draft` (idempotent on repeat; draft remains in history).
  - `derive_fluid_domain` (CFD) and `mesh_analysis_spec` (mesh/FEM; `BuiltPart.manifest_entry` gains `label` for `draft_body`) refuse any spec containing `draft_body` listing the placeholder labels; `promote_candidate_endpoint` and `open_bluecad_artifact_in_slicer` refuse any candidate with `draft` or `draft_body`. In `open_bluecad_artifact_in_slicer` (`bluecad/routes.py`), the `draft`/`draft_body` refusal runs *before* `open_in_slicer`'s `_check_gates()` (WSL/flag/dir) so offline Linux tests exercise the refusal directly instead of hitting `print_handoff_disabled`.

Out of scope (binding non-goals):
- Operator direct-modelling tools (sketch, extrude, cut, fillet).
- Editing an existing design through `jarvis_cad_draft`.
- New drawing application or external rendering dependencies (`matplotlib`, `pyvista`, `vtk`, `trimesh`, headless browser).
- Any change to Studio, decisions, or CFD/FEM physics.

## Files likely touched

- `backend/app/core/paths.py` (workspace `bluecad_sketches` directory helper)
- `backend/app/modules/bluecad/spec.py`, `assembly.py`, `builders.py`, `models.py`, `routes.py`, `mesh_adapter.py`, `cfd_pipe/domain.py`, new `sketch_render.py` (`build123d` HLR SVG + STL export)
- `backend/app/modules/workspace_actions/models.py`, `bluecad_actions.py`, `service.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`; `backend/app/modules/ai/thread_service.py`
- `schemas/bluecad_geometry_spec_v0_1.schema.json`
- `frontend/src/components/ai/WorkspaceActionCards.tsx`, `frontend/src/components/bluecad/`, `frontend/src/pages/DesignFeatureInspector.tsx` (or CAD parts panel), `frontend/src/api/generated` (regenerated), `frontend/tests/`

## Design constraints

- Default chat sketch uses `build123d` HLR SVG + STL (`sketch_render.py`) and creates zero `bluecad_candidates` rows.
- On-request CAD drafts are built by `build_geometry_candidate`; no second build path, no second viewer.
- No SQLite schema migration: sketch files live under `data_root/workspaces/<id>/bluecad_sketches/<sketch_id>/`; draft state and labels live in the spec artifact; sources in the sketch metadata / action outcome.
- SVG served with `Content-Security-Policy: sandbox` and rendered via `<img src>` only (no inline raw SVG HTML injection).
- `jarvis.bluecad_draft` is create/sketch-only and workspace-scoped; cross-workspace stored sources are refused.
- Safe defaults unchanged; tests use the fake provider only.

## Acceptance criteria

1. **Default chat sketch (2D & 3D + STL)**: `render_sketch` with `mode="2d"` produces a valid `preview.svg` (and no `model.stl`) with zero rows added to `bluecad_candidates`; `mode="3d"` produces both `preview.svg` and a valid non-empty `model.stl` downloadable via the workspace route. Both routes enforce workspace scoping, path safety, and `Content-Security-Policy: sandbox` on SVG.
2. **Placeholder validation**: each `draft_body` shape (`box`, `cylinder`, `sphere`) validates, builds and projects/exports with the stated orientation; invalid dimensions, unknown shapes, missing/overlong label, label on non-placeholder, and connections to placeholders are refused by schema/runtime validators with path-specific messages.
3. **Sources, bounds & dedup**: invalid input, >60 parts, or a `stored` source that does not match its valid same-workspace candidate writes nothing; an identical request in the same interaction returns the earlier outcome (`find_local_duplicate`).
4. **On-request CAD draft**: `create_draft` (via chat when requested, or via "Salva come bozza in Design → CAD" on a sketch card) creates a valid candidate whose spec has `draft` and appears in Design → CAD with the "Draft" mark; Undo archives it. Off the CAD route, assistant-initiated `create_draft` is a proposal until Apply.
5. **Grants & tool rules**: every Hermes interaction in a workspace holds `jarvis.bluecad_draft`; `jarvis_cad_draft` accepts only `render_sketch` and `create_draft` with `base_revision="new"` and refuses cross-workspace stored sources.
6. **CAD editing & confirmation**: `replace_part` replaces a `draft_body` with a valid typed part at the same frame (including as the only part); `set_part_param` edits placeholder dimensions; "Use as starting point" creates one child without `draft` (idempotent on repeat), while ordinary edits preserve `draft`.
7. **Safety refusals**: `derive_fluid_domain`, `mesh_analysis_spec`, `promote_candidate_endpoint`, and `open_bluecad_artifact_in_slicer` refuse candidates with `draft_body` (and promotion/slicer refuse `draft`), listing the placeholder labels before any solver or decision write.
8. **Browser walk**: clean-profile Playwright walk from `/`, fake provider scripted to return a 3D chat sketch copying a stored part plus two placeholders, verifies the rendered image and STL download link appear in chat with zero CAD candidates created, then clicks "Salva come bozza in Design → CAD", verifies the Draft mark in Design → CAD, runs "Replace with…" and "Use as starting point", and confirms zero page errors and zero HTTP 5xx.

## Evidence and risk

Medium: offline backend tests for 2D/3D SVG+STL sketch rendering, security headers, schema/runtime validation, stored-source verification, on-request `create_draft`/Undo, `replace_part`, starting-point confirmation, and all four refusal points; frontend `.mjs` tests + build; severe diff review; exact-head CI; clean-profile Playwright browser walk.
