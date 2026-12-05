"""Bounded broker adapter for the existing guarded public search path."""

from __future__ import annotations

import ipaddress
import re
from html import unescape
from typing import Any
from urllib.parse import urlsplit

from app.core import packs
from app.modules.agents.hermes.ip_boundary import sanitize_text
from app.modules.consult.mcp_server import execute_web_search
from app.modules.consult.zone_c_guard import REFUSAL_MESSAGES, evaluate_zone_c_request


def _public_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 1024 or any(ord(char) < 32 for char in value):
        return None
    try:
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or "@" in url.netloc or url.port not in (None, 443)):
            return None
        if url.hostname.rstrip(".").lower() in {"localhost", "local"} or url.hostname.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(url.hostname).is_global:
                return None
        except ValueError:
            pass
    except ValueError:
        return None
    return value


def dispatch_web_search_tool(
    call: Any, workspace_id: str, default_error: str, *, grant: Any = None,
    opener: Any = None, live_grants: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    args = call.arguments
    if not isinstance(args, dict) or set(args) - {"query", "count"}:
        return None, "invalid_arguments"
    query = args.get("query")
    count = args.get("count", 5)
    if (not isinstance(query, str) or not query.strip() or len(query) > 300
            or not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 5):
        return None, "invalid_arguments"
    tokens = {workspace_id, call.grant_id, getattr(grant, "grant_id", "")}
    if call.session_ref:
        tokens.update((call.session_ref.jarvis_thread_id, call.session_ref.hermes_session_id))
    if live_grants:
        tokens.update(live_grants)
    if any(token and token in query for token in tokens):
        return {"status": "blocked", "reason": "Remove private IDs and search using public terms.", "results": []}, default_error

    raw = execute_web_search(query, count=count, opener=opener)
    if raw.get("error"):
        error = str(raw["error"])
        if error.startswith("search_guard_blocked:"):
            reason = error.partition(":")[2]
            return {"status": "blocked", "reason": REFUSAL_MESSAGES.get(reason, "Request blocked by the local search guard."), "results": []}, default_error
        return {"status": "unavailable", "reason": "Local search proxy unavailable; check SearXNG and the search guard, then retry.", "results": []}, default_error

    results: list[dict[str, str]] = []
    raw_results = raw.get("results")
    if not isinstance(raw_results, list):
        return {"status": "unavailable", "reason": "Search proxy returned an invalid response; check the proxy and retry.", "results": []}, default_error
    for item in raw_results[:count]:
        if not isinstance(item, dict):
            continue
        url = _public_url(item.get("url"))
        if (not url or any(token and token in url for token in tokens)
                or not evaluate_zone_c_request("read_page", "", target_url=url).allowed):
            continue
        title = item.get("title")
        snippet = item.get("content")
        if not isinstance(title, str) or not isinstance(snippet, str):
            continue
        title = unescape(re.sub(r"<[^>]*>", "", title))[:180]
        snippet = unescape(re.sub(r"<[^>]*>", "", snippet))[:400]
        # Inbound public text: drop only pack terms, secrets and private ids, not ordinary words such as
        # "confidential" that a public page may contain.
        if any(
            packs.mentions_pack_term(text) or sanitize_text(text) != text
            or any(token and token in text for token in tokens)
            for text in (title, snippet)
        ):
            continue
        results.append({
            "title": title,
            "url": url,
            "snippet": snippet,
            "retrieval_status": "search_result",
        })
    return {"status": "ok" if results else "empty", "results": results, "count": len(results)}, default_error
