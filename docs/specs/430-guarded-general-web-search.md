# 430 — Guarded general web search for Jarvis

Status: in_review
Depends on: 353, 358, 380

## Goal

The model in a Jarvis conversation can search the general public web, read a returned public page, and cite the source when a question needs general knowledge. Search works on local and cloud answer routes and across conversation surfaces. Queries use the existing pack and vault egress guard and the installed local SearXNG proxy.

## Why

Scientific-paper search and reading a known URL do not let the model discover a general source. A generic question about a typical property, method, definition, or recent fact currently invites an answer from memory or an unnecessary refusal. The maintainer directed Jarvis to search freely when general knowledge is needed, with quality first and protected egress.

## Code facts checked at `63883f75`

- `backend/app/modules/agents/hermes/worker_shim.py::DISABLED_TOOLSETS` disables Hermes's `web` and `search` toolsets; `ADMITTED_TOOLS` and `pinned_config` admit only brokered Jarvis tools. Enabling Hermes's own web tools would bypass Jarvis's capability broker, so this slice adds a broker tool.
- `backend/app/modules/consult/mcp_server.py::execute_web_search` already calls the loopback search-guard proxy, with `evaluate_search_guard` before the call. Reuse this function or its bounded request path rather than adding a second search client.
- `scripts/search_guard.py::SearchGuardHandler.do_GET` checks every forwarded query parameter through `evaluate_zone_c_request` and returns empty results on blocked searches.
- `backend/app/modules/agents/hermes/browser_page_tool.py::execute_browser_page_read` reads a bounded public HTTPS page and refuses private addresses and sensitive URLs.
- `backend/app/modules/agents/hermes/broker_mcp.py::_TOOLS`, `backend/app/modules/agents/hermes/supervisor.py::HERMES_TOOL_ALLOWLIST`, `backend/app/modules/agents/hermes/worker_shim.py::ADMITTED_TOOLS`, and `backend/app/modules/ai/thread_service.py::_turn_tools` each participate in making a tool visible and callable. `_turn_tools` currently offers at most seven selected tools.
- `backend/app/modules/agents/hermes/worker_shim.py::RESEARCH_TOOLS` and `backend/app/modules/agents/hermes/supervisor.py::RESEARCH_TOOLS` currently count read/search calls toward an eight-call research budget. A new search tool must not be silently unavailable after that cap.

## Scope

1. Add one model-visible `jarvis_web_search` read tool to the existing Jarvis MCP broker. Its input is a public query and bounded result count. Its result has concise title, source URL, snippet and retrieval status per result. Empty and blocked searches are distinguishable; no raw HTML or unbounded SearXNG fields reach the model.
2. Reuse the guarded `execute_web_search` path and the existing page reader. Search queries and returned URLs pass the existing egress checks; rejected queries expose a corrective, non-sensitive reason. Preserve private-address refusal and no-redirect behavior.
3. Admit, grant and route the tool through the same broker capability path on local and cloud conversation routes. Offer it when general knowledge is needed on every conversation surface; it must not depend solely on the literal word “web” in the question. Do not enable Hermes's native web/search toolsets.
4. Add a concise standing instruction: search and inspect sources for general facts, typical values, methods and recent information; cite the retrieved source; state and justify assumptions with reliability and a route to rigor. If no reasonable assumption applies, explain why and ask how to proceed with concrete options. Search is a tool the model may use, not a requirement for project records already in Jarvis.
5. Do not apply a separate arbitrary search quota. Keep deterministic repeated-call protection and bounded tool results. The existing per-turn research and step limits must allow a useful search followed by page reading, and must not veto an otherwise allowed query for budget reasons. Record tool use and network condition for later benchmark comparisons.
6. Add 2–5 public benchmark cases whose answer requires checkable general web knowledge. Re-run the Jarvis arms with guarded web available on the same case set and k as the pre-web arms; label network conditions and preserve saved earlier outputs. Compare quality first, then time and tokens.

## Boundaries

- No direct provider/browser/network access from the frontend or from an unbrokered Hermes tool.
- No private pack terms, workspace values, credentials or sensitive context in a query or citation. The guard owns the egress decision; never turn a blocked query into a less specific query automatically without a new guard check.
- No new search service, dependency or second query policy. No changes to the separately isolated Claude Code reference arm.

## Acceptance criteria

1. With an offline fake search proxy, a safe general query returns bounded source records that the model can read and cite, including from a conversation whose text lacks the word “web.”
2. A query containing a protected term, a secret, or a protected combination never reaches the fake upstream. A blocked query gives the model a usable refusal reason without echoing the sensitive text.
3. The model can follow a returned HTTPS URL through the existing guarded page reader. Private/loopback URLs and redirects remain refused.
4. Local and cloud routes have the same admitted tool and read grant. The tool is visible in the selected toolset on the main conversation surfaces and remains usable after ordinary earlier reads.
5. Saved benchmark results identify web availability; a paired public evaluation covers the new search cases and does not report a quality regression as a success.
6. High-risk gate: second qualified diff review, exact-head CI, and a real host proof that the local SearXNG and guard path work with a safe query and block a sensitive test query without leaking it.

## Required tests

- Offline broker/grant/routing tests with a fake proxy and page reader, including both local and cloud tool schemas.
- Guard regression tests for blocked queries and returned URL handling.
- Focused benchmark case/reference tests. Full suite in CI.
