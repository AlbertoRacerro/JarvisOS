# 511 — Paper Sketch Clarification in Chat

Status: draft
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

## Code facts checked at `66f452a5`

- `frontend/src/components/ai/chatComposer.tsx::AttachButton` exposes image attachment in the existing chat composer.
- `frontend/src/components/ai/chatAttachments.tsx::readImage` reads image files, downscales to `MAX_IMAGE_SIDE` (1600) and encodes JPEG; `useChatAttachments` limits images to `MAX_CHAT_IMAGES` (2) and clears sent images for the next turn.
- `frontend/src/components/ai/useJarvisSidecar.tsx::useChatAttachments` submits attached image data in `images[]` and displays a warning when `activeModel.reads_images` is false.
- `backend/app/modules/ai/thread_ui_context.py::validate_images` and `decode_image` validate at most two PNG/JPEG data URLs, with a 6 MB decoded-image limit.
- `backend/app/modules/ai/thread_service.py::_route_accepts_images` allows image input only for a local `local_llamacpp` binding when `active_model_reads_images()` is true; `_record_turn_extras` records turn image state and `_retain_images` stores uploaded images as workspace artifacts under `bubu_images/<sha256>`.
- `backend/app/modules/ai/providers/local_llamacpp_adapter.py::LocalLlamaCppAdapter.complete` sends image data as multimodal `image_url` content to the local adapter.
- `backend/app/modules/local_ai/runtime/model_registry.py::ModelEntry.vision` and `active_model_reads_images` expose whether the active local model reads images.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn` receives images, sets `active_turn_images`, and adds the `jarvis:attached-images` context note; module functions `is_local_route` and `_cad_draft_tool` guard image use to a local route and dispatch CAD sketch and draft actions.
- `backend/app/modules/agents/hermes/broker_mcp.py::_CAD_DRAFT_TOOL` offers `render_sketch` and `create_draft`; its current description says to ask whether to proceed, but does not require confirmation of paper-sketch interpretation or identify unreadable dimensions.
- `backend/app/modules/workspace_actions/models.py::RenderSketchAction` and `CreateDraftAction` define typed CAD sketch and draft requests; `backend/app/modules/bluecad/sketch_render.py::render_sketch` renders a CAD sketch.
- `backend/app/modules/workspace_actions/bluecad_actions.py::create_draft_from_sketch` promotes a rendered sketch to a CAD draft.
- `frontend/src/components/ai/WorkspaceActionCards.tsx::CadSketchCard` displays a rendered CAD sketch and currently offers draft promotion.
- `backend/app/modules/agents/hermes/broker_mcp.py::_PROCESS_ACT_TOOL` defines a governed workspace action for Process units, but no paper-sketch confirmation handoff is present.

## Capability map entries touched

- `backend/app/modules/ai`: wired — local-only image interpretation and the chat clarification turn.
- `backend/app/modules/workspace_actions`: wired — confirmed CAD and Process draft handoffs.

## Scope

In scope:
- Add guidance to the default and drawing-related chat instructions and tool descriptions: request a paper sketch only when an unresolved geometry, layout, or connection ambiguity blocks a reliable result; state the needed view and the missing dimension or relationship.
- Reuse image attachment in the current conversation. Preserve the existing local-only gate: a paper image is provided to a local vision-capable model only. If that route is unavailable, clearly ask for another input or wait; do not send the image to a cloud route.
- Interpret the paper image into structured sketch data and render it in chat using the Spec 466 `render_sketch` / `CadSketchCard` path.
- Represent each dimension with explicit provenance: `read_from_sketch`, `assumed`, or `unreadable`. Show the measured/read value and unit where legible, the assumption and its basis where used, and a visible unreadable marker where it is not. Do not silently substitute an assumed value for an unreadable one.
- Require a clear user confirmation of the displayed interpretation before either creating a CAD draft or applying a Process flowsheet draft. A correction updates the structured interpretation and rendered sketch and requires confirmation of that revision before any draft action.
- Support follow-up corrections without requiring the user to attach the same photo again, by retaining a bounded structured sketch summary and/or referencing the retained local image artifact within the existing conversation.
- On confirmation, hand the confirmed structured sketch to the existing Spec 466 CAD `create_draft` path or to a Process flowsheet draft path, with the chosen destination explicit to the user.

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

- Keep image interpretation behind the existing `local_llamacpp` route and active-model vision gate. The image must never be passed to a non-local provider, including a Hermes role resolved to a cloud route.
- Keep model output as a proposal. A deterministic confirmation state tied to the exact sketch revision gates both draft handoffs; any correction invalidates the earlier confirmation.
- Preserve the original value and provenance of each dimension in the structured interpretation. A dimension is either read from the sketch, assumed with an explicit basis and user-visible label, or unreadable; do not collapse these states.
- Reuse Spec 466 rendering and CAD promotion behavior where it fits. The Process handoff must create or update only a draft through its existing owner and must not run or execute the flowsheet.
- Retain only the context needed for corrections, bound its lifetime and size, and use the existing workspace artifact policy for any retained image. Never place raw image content in logs or chat events.
- Keep the chat image attachment limits and image-format validation unless implementation evidence requires an additive, locally justified change.

## Acceptance criteria

1. In a default/drawing chat prompt, when an ambiguity blocks a reliable result Jarvis asks for a paper sketch and names the needed view plus the missing dimension or connection. For an unambiguous request, it does not ask for a sketch as a routine step.
2. The user can attach a photo in the existing conversation and the photo reaches only a local vision-capable model. With no active local vision-capable route, no cloud provider receives the photo and the user gets a clear explanation of the available next step.
3. For an invented public hand-drawn sketch, the local model result is shown as a clean chat sketch with each dimension explicitly marked read, assumed, or unreadable. At least one unreadable dimension is reported as unreadable, not invented or presented as confirmed.
4. The user can correct a read or assumed dimension in a later turn without re-uploading the photo. The revised clean sketch and dimension provenance reflect the correction and invalidate any earlier confirmation.
5. Before confirmation, neither CAD nor Process draft creation is invoked. Confirmation applies to the exact displayed sketch revision and exposes an explicit CAD or Process draft destination; the resulting draft contains the confirmed structure and provenance.
6. Backend tests prove local-only image routing, unreadable/assumed/read provenance validation, correction retention, and confirmation gating for both draft destinations. Frontend tests prove the provenance labels and that the draft actions are gated until confirmation.
7. A real local vision model is run on an invented public hand-drawn sketch. Evidence records what it read correctly and any misreadings without altering results to fit expectations.
8. A clean-profile browser walk starting at `/` uses visible controls only to show: request for the named missing view/dimension, photo attachment, clean sketch with read dimensions and one dimension marked unreadable, correction or confirmation, and the resulting selected draft handoff. The walk records screenshots and step evidence.

## Required tests

- Offline backend tests with fake/local adapter fixtures for image routing, dimension provenance, multi-turn correction, and no draft call before confirmation for both CAD and Process destinations.
- Frontend tests for the chat sketch card's dimension provenance, correction/confirmation state, and CAD/Process destination actions.
- No paid provider is required. The real local-model run and browser walk are separate acceptance evidence and must use an invented public sketch and a temporary data root.

## Definition of done

The relevant tests and lint pass, the real local-model and clean-profile browser evidence meet the acceptance criteria, the capability map and spec status are updated, and the implementation summary is recorded.
