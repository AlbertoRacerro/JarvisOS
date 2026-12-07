# 457 — Remove unused assistant registries and injection hooks

Status: ready
Depends on: none

## Goal

Remove assistant and tool scaffolding that has no production or test caller, and remove unused process-wide opener and runner override hooks from the literature and browser tools. The live Hermes broker, per-call test injection and DNS test overrides continue to work.

## Why

The assistant path has two unused registries alongside its real broker and tool contracts. The unused global hooks add mutable process state to network tools without serving a caller. Removing both makes the active path easier to inspect before the case walks.

## Removes or replaces

Delete `backend/app/modules/agents/{base,registry}.py` and the entire `backend/app/modules/tools/` scaffold. Delete unused process-wide opener and browser-runner setters/overrides and their backing globals. Remove the now-resolved F11 PARK entry. Preserve the active `bluecad.registry`, per-call opener/runner arguments, and DNS override hooks used by offline tests.

## Code facts checked at `debfe600`

- `backend/app/modules/agents/registry.py::AgentRegistry` is referenced only by its own file; the protocol it imports is likewise unused outside the scaffold.
- `backend/app/modules/tools/registry.py::ToolRegistry` is referenced only by its own file; its `Tool` and `ToolResult` are separate from the live BlueCAD registry and `StructuredToolResult`.
- `backend/app/modules/agents/hermes/paper_search_tool.py::_get_opener` supports the per-call `opener` argument and falls back to a redirect-denying opener.
- `backend/app/modules/agents/hermes/patent_read_tool.py::_get_opener` supports the same per-call path.
- `backend/app/modules/agents/hermes/paper_pdf_tool.py::_get_opener` supports the same per-call path; its DNS override is called by offline tests.
- `backend/app/modules/agents/hermes/paper_pdf_tool.py::_build_pinned_opener` is the production fallback for the separate redirect-fetch path, which also reads `_DEFAULT_OPENER` directly today.
- `backend/app/modules/agents/hermes/browser_page_tool.py::execute_browser_page_read` supports the per-call `runner` argument; its DNS override is called by offline tests.

## Scope

In scope:
- Delete the four unused registry/protocol files and the empty `tools` module metadata/package.
- Delete only opener and runner setters, overrides and globals whose names have no caller in the repository; simplify their private lookup functions accordingly.
- Update the agents module metadata, generated module index and F11 PARK entry to reflect the deletion.
- Treat repository imports and declared module entrypoints as the supported extension surface. This cleanup does not promise compatibility for undeclared external imports of the deleted names.

Out of scope:
- Tool admission lists, consult reachability, role options and the second chat page.
- DNS override hooks, network validation, provider policy and any change to the live broker or BlueCAD registry.

## Files likely touched

- `backend/app/modules/agents/base.py`, `backend/app/modules/agents/registry.py`, `backend/app/modules/agents/module.toml`
- `backend/app/modules/tools/`
- `backend/app/modules/agents/hermes/{paper_search_tool,patent_read_tool,paper_pdf_tool,browser_page_tool}.py`
- `docs/FUTURE_IMPROVEMENTS.md`, generated `docs/MODULES.md`

## Design constraints

- No change to network destinations, redirect policy, DNS pinning, response bounds, grant checks or returned data.
- Keep per-call injection used by offline tests. Keep both DNS override context managers used by offline tests.
- The PDF redirect-fetch path must retain its `_build_pinned_opener` default when no opener is supplied. Do not route it through the generic metadata opener.

## Acceptance criteria

1. The unused scaffold and listed opener/runner override hooks are absent, with no dangling imports or module metadata.
2. The per-call opener/runner and DNS test paths still pass their focused offline tests.
3. The generated module index and F11 PARK entry reflect the removed code.

## Required tests

- Run focused paper-search, patent-read, paper-PDF and browser-page tests with the existing offline fixtures, including no-injection default paths, redirect denial, PDF DNS pinning, browser default-runner selection, proxy containment and rebinding refusal. Add only causal tests missing from those paths.
- Run Ruff on changed Python paths, `scripts/gen_modules.py`, the generated-file diff check and the applicable CI checks on the exact head.
- Because this touches egress code, obtain an independent full-diff review and prove the default path in an isolated real backend environment before merge.

## Definition of done

The accepted deletions, focused tests and exact-head CI pass. A coordinator reviews the full diff and reconciles the registry after merge.
