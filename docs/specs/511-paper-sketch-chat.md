# 511 — Paper Sketch Clarification in Chat

Status: ready
Depends on: 466
Per il maintainer: Jarvis chiede uno schizzo solo quando serve, lo ricostruisce in chat e aspetta conferma prima di creare una bozza.

## Goal

When a geometry, layout, or connection is materially ambiguous, Jarvis asks for a paper sketch with a specific requested view and the missing dimension or relationship. The user attaches a photo in the existing chat. A local vision-capable model interprets it, and chat shows a clean sketch with the dimensions it read, assumed, or could not read. No CAD or Process draft is created until the user confirms or corrects that interpretation; after confirmation, the confirmed structure can enter the normal CAD or Process draft path.

## Why

For geometry that cannot be inferred safely from text, a targeted sketch is a clearer next input than a guess or a chain of text questions. Marking uncertainty and asking for confirmation keeps the user's drawing as evidence while preserving the existing governed draft paths. The photo must stay on the local vision route by default.

## Removes or replaces

Nothing. This adds a conditional clarification and confirmation path to existing chat and draft flows.

## What you will see

In chat, Jarvis chiede uno schizzo su carta solo quando un'ambiguità precisa impedisce una bozza affidabile.
Dopo l'allegato della foto, la chat mostra uno schizzo pulito e distingue le dimensioni lette, ipotizzate e illeggibili.
Lo schizzo confermato può diventare una bozza CAD o una bozza di schema di processo.

## Code facts checked at `442e07aa`

- `frontend/src/components/ai/chatComposer.tsx::AttachButton` exposes image attachment in the existing chat composer.
- `frontend/src/components/ai/chatAttachments.tsx::readImage` reads image files, downscales to `MAX_IMAGE_SIDE` (1600) and encodes JPEG; `useChatAttachments` limits images to `MAX_CHAT_IMAGES` (2) and clears sent images for the next turn.
- `frontend/src/components/ai/useJarvisSidecar.tsx::useChatAttachments` submits attached image data in `images[]` and displays a warning when `activeModel.reads_images` is false.
- `backend/app/modules/ai/thread_ui_context.py::validate_images` and `decode_image` validate at most two PNG/JPEG data URLs, with a 6 MB decoded-image limit.
- `backend/app/modules/ai/image_dispatch.py::image_dispatch_snapshot` (called via `backend/app/modules/ai/thread_service.py::_image_snapshot`) allows image input only for a local `local_llamacpp` binding when `active_model_reads_images()` is true; `_record_turn_extras` records turn image state and `_retain_images` stores uploaded images as workspace artifacts under `bubu_images/<sha256>`.
- `backend/app/modules/ai/providers/local_llamacpp_adapter.py::LocalLlamaCppAdapter.complete` sends image data as multimodal `image_url` content to the local adapter.
- `backend/app/modules/local_ai/runtime/model_registry.py::ModelEntry.vision` and `active_model_reads_images` expose whether the active local model reads images.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn` receives images, sets `active_turn_images`, and adds the `jarvis:attached-images` context note. At inference, `is_local_route(selected_route)` currently controls whether a general task receives those images; `_cad_draft_tool` dispatches CAD sketch and draft actions and can submit model-supplied parts directly.
- `backend/app/modules/agents/hermes/broker_mcp.py::_CAD_DRAFT_TOOL` offers `render_sketch` and `create_draft`; its current description says to ask whether to proceed, but does not require confirmation of paper-sketch interpretation or identify unreadable dimensions.
- `backend/app/modules/workspace_actions/models.py::RenderSketchAction` and `CreateDraftAction` define typed CAD sketch and draft requests; `backend/app/modules/bluecad/sketch_render.py::render_sketch` renders a CAD sketch.
- `backend/app/modules/workspace_actions/bluecad_actions.py::create_draft_from_sketch` promotes stored sketch geometry without a confirmation revision check; `backend/app/modules/bluecad/routes.py::promote_sketch_to_draft_endpoint` exposes that path.
- `frontend/src/components/ai/WorkspaceActionCards.tsx::CadSketchCard` displays a rendered CAD sketch and posts directly to its `promote_url` for draft promotion.
- `backend/app/modules/agents/hermes/broker_mcp.py::_PROCESS_ACT_TOOL` accepts independently supplied unit/connection actions and `run=true`; no paper-sketch confirmation handoff is present.
- `backend/app/modules/workspace_actions/models.py::CadSketchPartInput` has concrete parameters and part-level `stored` or `assumed` source, but no per-dimension unreadable state; `backend/app/modules/bluecad/sketch_render.py::render_sketch` canonicalizes geometry before rendering.

## Capability map entries touched

- `backend/app/modules/ai`: wired — local-only image interpretation and the chat clarification turn.
- `backend/app/modules/workspace_actions`: wired — confirmed CAD and Process draft handoffs.

## Scope

In scope:
- Add guidance to the default and drawing-related chat instructions and tool descriptions: request a paper sketch only when an unresolved geometry, layout, or connection ambiguity blocks a reliable result; state the needed view and the missing dimension or relationship.
- Reuse image attachment in the current conversation. Preserve the existing local-only gate: a paper image is provided to a local vision-capable model only. If that route is unavailable, clearly ask for another input or wait; do not send the image to a cloud route.
- Interpret the paper image into structured sketch data and render it in chat using the Spec 466 `render_sketch` / `CadSketchCard` path.
- Represent each dimension as a typed value and unit with provenance `read_from_sketch`, `assumed` (with basis), `unreadable` (no value), or `user_corrected` (with the corrected value and unit). Identify which values each destination requires. Show a visible unreadable marker, never a placeholder measurement. For an incomplete sketch, render a labeled, nonmetric diagram or overlay without passing invented numeric geometry to the existing canonical renderer.
- Require a deterministic user confirmation action carrying the displayed immutable interpretation revision and explicit CAD or Process destination. Free-text assent and model output cannot confirm. A correction creates a new revision, updates the visible interpretation, and invalidates earlier confirmation. The user must correct every unreadable destination-required value before handoff; confirmation alone cannot resolve it.
- Support follow-up corrections without requiring the user to attach the same photo again, by retaining a bounded structured sketch summary and/or referencing the retained local image artifact within the existing conversation.
- On handoff, derive the CAD draft or Process actions from the confirmed stored revision, with the chosen destination explicit to the user. For Process, the supported interpretation is explicitly typed units (type, tag) and directed material connections (source/target tags and ports), plus optional explicit feed/product endpoints; compile only these to `add_unit`, `connect`, `add_feed`, and `add_product` against a named Process base revision. Reject unsupported, incomplete, duplicate, or ambiguous topology instead of filling gaps.

Out of scope (binding non-goals):
- A new screen, route, or conversation surface.
- Automatic promotion, execution, or downstream analysis from a photo.
- Cloud image interpretation, automatic cloud fallback, or a change to existing image privacy rules.
- Guessing missing dimensions, treating unreadable dimensions as confirmed, or creating either draft before confirmation.
- General image understanding, arbitrary document extraction, or replacing existing CAD/Process editors.

## Files likely touched

- `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/ai/thread_service.py`
- `backend/app/modules/workspace_actions/models.py`
- `backend/app/modules/workspace_actions/bluecad_actions.py`
- `backend/app/modules/workspace_actions/service.py`
- `backend/app/modules/bluecad/sketch_render.py`
- `frontend/src/api/workspaceActions.ts`
- `frontend/src/components/ai/WorkspaceActionCards.tsx`
- `frontend/src/components/ai/useJarvisSidecar.tsx`
- `frontend/tests/`
- `backend/tests/`
- `e2e/`

## Design constraints

- Check the effective provider binding (`local_llamacpp`, no network) and current vision capability again at the actual image-bearing inference dispatch; fail closed if route or model changed after submission. The image must never be passed to a non-local provider, including a Hermes role resolved to a cloud route.
- Mark photo-derived interpretations and their conversation/tool context server-side; a model cannot relabel them as ordinary drafts. At every applicable CAD mutation entry point, including direct sketch promotion and model `create_draft`, require user confirmation bound to workspace, conversation, immutable interpretation revision, and destination. Build photo-derived drafts from that revision, never fresh tool-supplied parts. Keep unrelated ordinary CAD sketch behavior available. Code cannot tell whether a photo is a hand drawing, so a turn whose photo reached the model makes no direct CAD or Process draft at all, and its refusal says to confirm the sketch or to send the request again without the photo; a photo no model saw gates nothing.
- Atomically compare the displayed revision, current conversation revision, destination, confirmation, and (for Process) current base revision when applying a handoff. A correction racing a handoff, a second tab with an old revision, a replayed confirmation or handoff, or a stale Process base is rejected without mutation; show the current interpretation for renewed review. Do not infer confirmation from chat text.
- Preserve each dimension's original reading and provenance alongside any user correction; do not collapse read, assumed, unreadable, and user-corrected states.
- Reuse Spec 466 rendering and CAD promotion behavior where it fits. At the Process tool and owner boundary, validate that the applied actions exactly match the confirmed typed nodes and edges, then apply them atomically against the checked base revision. Reject extra, missing, or changed actions. Enforce draft-only at the server boundary: photo-derived handoff rejects `run=true` or any solve/execution request, including direct tool calls.
- Retain only the context needed for corrections, bound its lifetime and size, and use the existing workspace artifact policy for any retained image. Never place raw image content in logs or chat events.
- Keep the chat image attachment limits and image-format validation unless implementation evidence requires an additive, locally justified change.

## Acceptance criteria

1. In a default/drawing chat prompt, when an ambiguity blocks a reliable result Jarvis asks for a paper sketch and names the needed view plus the missing dimension or connection. For an unambiguous request, it does not ask for a sketch as a routine step.
2. The user can attach a photo in the existing conversation and the photo reaches only a local vision-capable model. With no active local vision-capable route, no cloud provider receives the photo and the user gets a clear explanation of the available next step.
3. For an invented public hand-drawn sketch, the local model result is shown as a clean chat sketch with each dimension explicitly marked read, assumed, unreadable, or user corrected. A legible value has its read number and unit; at least one unreadable required value stays visibly unresolved without numeric geometry until the user supplies its number and unit.
4. The user can correct a read or assumed dimension in a later turn without re-uploading the photo. The revised clean sketch and dimension provenance reflect the correction and invalidate any earlier confirmation.
5. Before confirmation and correction of all destination-required unreadable values, neither CAD nor Process draft creation is invoked. The explicit user action confirms the exact displayed revision and destination; the resulting draft contains only the confirmed structure and provenance. Stale, replayed, or racing actions produce no second or divergent draft.
6. Backend tests cover final-dispatch local binding and vision checks (including cloud-resolved Hermes roles, unavailable vision, and route/model changes), typed dimension provenance, correction retention, direct CAD promotion and model-tool bypasses, stale/replayed revisions, concurrent correction and handoff, exact Process topology compilation, stale Process bases, and rejection of `run=true`. Frontend tests cover provenance labels, incomplete rendering, explicit destination and revision confirmation, and blocked handoff until required corrections.
7. Before running a real local vision model on an invented public hand-drawn sketch, record the expected legible values and units and which required value is unreadable. Record each observed reading alongside its predeclared expectation and preserve all misreadings without altering results to fit expectations.
8. A clean-profile browser walk starting at `/` uses visible controls only to show: request for the named missing view/dimension, photo attachment, clean sketch with read dimensions and one required dimension marked unreadable, user correction with value and unit, confirmation of the revised sketch and destination, and the resulting selected draft handoff. The walk records screenshots and step evidence.

## Required tests

- Offline backend tests with fake/local adapter fixtures for the final image dispatch, dimension provenance and incomplete rendering, multi-turn correction, atomic confirmation and handoff at all CAD/Process server mutation paths, exact Process mapping and base-revision conflicts, and no draft call before required corrections and confirmation.
- Frontend tests for the chat sketch card's dimension provenance, correction/confirmation state, and CAD/Process destination actions.
- No paid provider is required. The real local-model run and browser walk are separate acceptance evidence and must use an invented public sketch and a temporary data root.

## Definition of done

The relevant tests and lint pass, the real local-model and clean-profile browser evidence meet the acceptance criteria, the capability map and spec status are updated, and the implementation summary is recorded.
