# 446 — SEARCH-ENGINE-OUTAGE-1

Status: ready
Depends on: none

## Goal

When the local metasearch proxy answers with no results because its upstream engines are suspended (rate limit, CAPTCHA,
access denied), Jarvis's web search tool reports that outage to the model as `unavailable` with the engine names and a
plain instruction not to repeat the search now, instead of a bare `empty` result that the model keeps retrying.

## Why

Directives on general web search and answer quality want the model to use web search freely and, when a datum is
missing, to state an assumption or take another route. On the long-chain web case the model made 26–45 web calls per
repetition because suspended engines returned zero results that looked like "nothing found for this query". Telling the
model the real cause lets it fall back (scholarly search, page reader, stated assumption) and stops it hammering engines
that are already rate-limiting the host.

## Code facts checked at `bfb94ecf`

- `backend/app/modules/consult/mcp_server.py::execute_web_search` reads the guard proxy JSON and returns only
  `query`, `results` and `count`; the proxy response also carries SearXNG's `unresponsive_engines` list of
  `[engine_name, reason]` pairs, which is dropped today.
- `backend/app/modules/agents/hermes/web_search_tool.py::dispatch_web_search_tool` returns status `ok` or `empty` from the
  filtered results, and `unavailable` with a reason only for proxy transport or format errors.
- `backend/tests/test_web_search_430.py::_Opener` is the offline fake proxy used by the existing web-search tests.

## Scope

In scope:
- `execute_web_search` also returns `unresponsive_engines`: a list of engine names (strings only, at most 10, each at
  most 40 characters, control characters rejected) taken from the proxy's `unresponsive_engines` when present and well
  formed; absent or malformed input yields an empty list. Upstream reason texts are not forwarded.
- `dispatch_web_search_tool`: when the raw result list is empty and `unresponsive_engines` is non-empty, return status
  `unavailable` with `engines_unavailable` (the names) and a reason telling the model that the public search engines are
  temporarily unavailable, that repeating the same search now will not help, and to continue with scholarly search, a
  known page, or a stated assumption. All other paths keep today's behaviour.

Out of scope (binding non-goals):
- No retry, backoff, cache or engine selection inside Jarvis; SearXNG engine configuration is a host matter.
- No change to the query guard, sanitisation, URL filters or result filtering.
- No change to the consult MCP server's own `web_search` tool output beyond the extra field in the shared helper.

## Files likely touched

- `backend/app/modules/consult/mcp_server.py`
- `backend/app/modules/agents/hermes/web_search_tool.py`
- `backend/tests/test_web_search_430.py`

## Design constraints

- Engine names are inbound public metadata; pass them through `packs.mentions_pack_term` and the same private-token check
  as result text and drop any that match.
- The tool's result shape stays a dict with `status`, `reason`, `results`; `engines_unavailable` is added only on the new
  outage path.
- Results that exist are never discarded because some engines were unresponsive.

## Acceptance criteria

1. Proxy response `{"results": [], "unresponsive_engines": [["brave", "too many requests"]]}` → tool status
   `unavailable`, `engines_unavailable == ["brave"]`, reason says not to repeat the search now.
2. Proxy response with results and unresponsive engines → status `ok` with the results, unchanged from today.
3. Proxy response with no results and no (or malformed) `unresponsive_engines` → status `empty`, unchanged from today.
4. Upstream reason strings never appear in the tool result.

## Required tests

- Offline tests in `backend/tests/test_web_search_430.py` for criteria 1–4, using the existing fake opener extended to
  return `unresponsive_engines`.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated.
