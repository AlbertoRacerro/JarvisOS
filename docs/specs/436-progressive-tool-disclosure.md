# 436 — Progressive tool disclosure (tree and search variants)

Status: ready
Depends on: 433, 434

## Goal

Stop loading every tool's full schema up front on step 1. Provide an opt-in, deterministic progressive tool disclosure layer (`tree` and `search` modes) in the Hermes relay so the model starts with a small always-loaded core (`jarvis_python`, `jarvis_retrieval_query`, `jarvis_knowledge_read`, `jarvis_web_search`, plus a read-only `jarvis_tool_discover` tool) and loads specialized tool schemas on demand during the turn—supporting a direct paired benchmark comparison of `off` vs `tree` vs `search` before choosing the default.

## Code facts checked at `2dad4f62`

- `backend/app/modules/agents/hermes/broker_mcp.py::_TOOLS` defines 25 `jarvis_*` tools whose full schemas are passed into `backend/app/modules/agents/hermes/supervisor.py::compact_tool_schemas` and `backend/app/modules/agents/hermes/supervisor.py::tool_response_schema` whenever admitted for a turn.
- `backend/app/modules/agents/hermes/supervisor.py::_local_tool_prompt` renders every admitted tool's description, parameters and required keys into the local model prompt on every step.
- `backend/app/modules/agents/hermes/supervisor.py::HERMES_TOOL_ALLOWLIST` and `backend/app/modules/agents/hermes/worker_shim.py::Worker` enforce the broker-admitted tool allowlist and per-turn tool relay.

## Scope

1. **Progressive disclosure catalog (`backend/app/modules/agents/hermes/tool_disclosure.py`).**
   - Define `CORE_ALWAYS_LOADED_TOOLS`: `jarvis_python`, `jarvis_retrieval_query`, `jarvis_knowledge_read`, `jarvis_web_search`, `jarvis_tool_discover` (plus their `mcp__jarvis__` prefixed forms).
   - Define `TOOL_AREAS`: 7 concise engineering areas mapping every deferred `jarvis_*` tool to one area with a one-line description:
     - `physics_calc` (`jarvis_bench_read`, `jarvis_bench_run`)
     - `cad_fem` (`jarvis_bluecad_read`, `jarvis_bluecad_act`)
     - `process` (`jarvis_process_read`, `jarvis_process_act`, `jarvis_studio_read`, `jarvis_studio_act`)
     - `costs_versions` (`jarvis_versions_read`, `jarvis_versions_act`, `jarvis_decide`)
     - `literature_web` (`jarvis_paper_search`, `jarvis_paper_pdf_read`, `jarvis_patent_read`, `jarvis_browser_page_read`)
     - `project_memory` (`jarvis_context_preview`, `jarvis_turn_plan`, `jarvis_consult`, `jarvis_consult_read`)
     - `code_dev` (`jarvis_dev_read`, `jarvis_repo_read`)
   - Pure helpers:
     - `disclosure_mode()` reading `JARVIS_TOOL_DISCLOSURE_MODE` (`off` default, `tree`, `search`; invalid values fall back to `off`).
     - `filter_turn_tools(tools, unlocked_names, mode)` returning only always-loaded + already-unlocked tools when `mode in {"tree", "search"}`, and returning `tools` unchanged when `mode == "off"`.
     - `disclosure_index_prompt(tools, unlocked_names, mode)` returning a compact prompt block listing either (a) in `tree` mode, the non-empty areas with one-line descriptions and tool counts, or (b) in `search` mode (Claude Code `ToolSearch` pattern), the deferred tool names only.
     - `discover_tools(admitted_tools, *, area=None, query=None, select=None)` returning the matching tools (name, area, one-line description, compact parameter summary) and the set of newly unlocked tool names (strictly intersected with `admitted_tools` so discovery can never grant an unadmitted tool).
2. **Brokered `jarvis_tool_discover` tool & per-turn unlock state (`broker_mcp.py`, `supervisor.py`, `worker_shim.py`).**
   - Add read-only `jarvis_tool_discover` (`area`, `query`, `select` optional fields, `additionalProperties: False`) to `broker_mcp.py`, `HERMES_TOOL_ALLOWLIST`, and `supervisor.py` (no grant required beyond active turn session, strictly read-only over the turn's already-admitted tools).
   - Track `self.turn_unlocked_tools: set[str]` per turn in `HermesSupervisor` (reset at turn start). When `disclosure_mode() != "off"`, filter `tools` on each step via `filter_turn_tools(tools, self.turn_unlocked_tools, mode)` and append `disclosure_index_prompt(...)` to the tool protocol text. Calling `jarvis_tool_discover` adds matched admitted tools to `self.turn_unlocked_tools` so they appear in full on the very next step's prompt and `tool_response_schema` grammar.
3. **Offline tests (`backend/tests/test_progressive_tool_disclosure_436.py`).**
   - Prove `mode="off"` leaves tools and prompts byte-for-byte unchanged.
   - Prove `mode="tree"` hides deferred tools on step 1, exposes the area tree, and unlocks tools in an opened area on step 2 (strictly bounded by already-admitted tools).
   - Prove `mode="search"` lists deferred tools by name only on step 1 and unlocks matching tools via `query` or `select` on step 2.
   - Prove `jarvis_tool_discover` cannot unlock any tool not already admitted by the turn's grants/allowlist.

## Boundaries

- Default remains `JARVIS_TOOL_DISCLOSURE_MODE=off` until paired benchmark evidence selects the winning mode (`tree` vs `search` vs `off`).
- Discovery never widens capability grants, workspace scope, or egress rules.
- No schema migration, no new dependency, no frontend changes in this slice.

## Acceptance

- Focused offline tests prove `off`, `tree`, and `search` modes, strict grant-bounded unlocking, and reduced step-1 tool prompt size in `tree`/`search` modes.
- Existing Hermes and spec 368/416/433/434 tests pass with zero regressions.
- Lint (`ruff`), `gen_modules.py`, `check_spec_status.py`, `check_code_facts.py`, `check_architecture_enforcement.py`, and exact-head CI pass. Medium risk: coordinator diff review before merge.
