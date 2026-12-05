# 434 — Per-view constrained tool-call schema for local Hermes

Status: ready
Depends on: —

## Goal

Tighten the JSON-schema grammar passed to `llama-server` for `jarvis_knowledge_read` so invalid view/argument combinations (such as passing `solver_kind` to `limiting_factors`, or omitting `base_version_id`/`target_version_id` on `version_diff`) are prevented at decode time rather than failing at dispatch.

## Code facts checked at `1c1eb23d`

- `backend/app/modules/agents/hermes/supervisor.py::tool_response_schema` builds the constrained `oneOf` JSON schema (`{"answer": ...}` or `{"tool_calls": [...]}`) sent to `llama-server` as `response_format: {type: "json_schema", strict: True}`.
- `backend/app/modules/agents/hermes/broker_mcp.py::_JARVIS_KNOWLEDGE_READ_TOOL` defines a single flat `inputSchema` with 27 views and 26 optional properties and only `required: ["grant_id", "view"]`, so the grammar permits any property on any view and permits omitting view-required keys.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_ALLOWED_KEYS` already defines the exact allowed argument keys per view, and `backend/app/modules/agents/hermes/knowledge_read_tool.py::knowledge_argument_problem` reports refused view/key mismatches after dispatch.
- `backend/app/modules/ai/providers/local_llamacpp_adapter.py::_is_schema_rejection` falls back once without `response_format` if `llama-server` rejects an overly complex schema, and records `json_schema_fallback: True` in adapter metadata.

## Scope

1. **Per-view discriminated schema in `tool_response_schema`.** Add a pure helper `knowledge_read_view_branches(parameters)` that expands a `jarvis_knowledge_read` tool's scoped `view` enum into per-view `anyOf` branches inside `tool_response_schema`. Each branch pins `"view": {"const": view_name}`, restricts `"properties"` to `{"grant_id", *(_VIEW_ALLOWED_KEYS[view_name])}` (preserving each property's existing schema), sets `"additionalProperties": False`, and requires `"grant_id"`, `"view"`, plus any view-mandatory keys (e.g., `base_version_id` and `target_version_id` for `version_diff`; `reference_version_id` and `candidate_version_id` for `version_similarity`; `node_ref` for `change_impact`, `upstream_levers`, `parameter_elasticity`).
2. **Keep the prompt schema compact and `llama-server`-compatible.** Apply per-view expansion only to the constrained `response_format` schema in `tool_response_schema` (do not bloat the text tool prompt sent to the model, keeping spec 368 size guards intact). Keep `anyOf` branches flat and strictly standard JSON Schema draft-7 (`const`, `properties`, `required`, `additionalProperties: False`) so `llama-server` compiles the grammar without triggering `json_schema_fallback`.
3. **Preserve dispatch-time validation.** `dispatch_knowledge_read_tool` and `knowledge_argument_problem` remain the authoritative server-side validator; the grammar is an earlier decode-time constraint only.

## Boundaries

- Do not alter the set of allowed views or their semantics, grant checks, workspace isolation, or cloud egress boundaries.
- Do not add a new dependency or schema migration.
- Real local embedder provisioning/wiring and progressive tool disclosure are separate specs.

## Acceptance

- Focused offline tests prove that `tool_response_schema` rejects invalid view/key combinations (e.g., `limiting_factors` + `solver_kind`, `version_diff` missing `base_version_id`/`target_version_id`, `economics_summary` + `draft_id`) and accepts valid calls for every view in `_VIEW_ALLOWED_KEYS`.
- Existing spec 368 / 416 prompt-size and Hermes tests pass with zero regressions.
- Lint (`ruff`), `gen_modules.py`, `check_spec_status.py`, `check_architecture_enforcement.py`, and exact-head CI pass. Medium risk: coordinator diff review before merge.
