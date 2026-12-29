"""Bounded broker adapter for the existing guarded public search path."""

from __future__ import annotations

import ipaddress
import re
from html import unescape
from typing import Any
from urllib.parse import urlsplit

from app.core import packs
from app.modules.agents.hermes.ip_boundary import sanitize_text
from app.modules.agents.hermes.refusals import NO_INTERNET
from app.modules.consult.mcp_server import execute_web_search
from app.modules.consult.zone_c_guard import REFUSAL_MESSAGES, evaluate_zone_c_request, url_decoded_variants

RESULT_COUNT = 5
SNIPPET_CHARS = 1200  # prices and specifications often stand here, and save opening the page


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
    if not isinstance(args, dict) or set(args) - {"query"}:
        return None, "invalid_arguments"
    query = args.get("query")
    if (not isinstance(query, str) or not query.strip() or len(query) > 2000):
        return None, "invalid_arguments"
    tokens = {workspace_id, call.grant_id, getattr(grant, "grant_id", "")}
    if call.session_ref:
        tokens.update((call.session_ref.jarvis_thread_id, call.session_ref.hermes_session_id))
    if live_grants:
        tokens.update(live_grants)
    if any(token and token in variant for token in tokens for variant in url_decoded_variants(query)):
        return {"status": "blocked", "reason": "Remove private IDs and search using public terms.", "results": []}, default_error

    raw = execute_web_search(query, count=RESULT_COUNT, opener=opener, workspace_id=workspace_id)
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
    for item in raw_results[:RESULT_COUNT]:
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
        snippet = unescape(re.sub(r"<[^>]*>", "", snippet))[:SNIPPET_CHARS]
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
    if not raw_results:
        engines = [
            name for name in raw.get("unresponsive_engines") or []
            if not packs.mentions_pack_term(name) and sanitize_text(name) == name
            and not any(token and token in name for token in tokens)
        ]
        if any(name.lower().startswith("wikipedia") for name in engines):  # it never blocks a computer: nothing is reached
            return {"status": "unavailable", "reason": NO_INTERNET, "results": []}, default_error
        if engines:
            return {
                "status": "unavailable",
                "reason": (
                    "The public search engines are temporarily unavailable. Repeating the same search now will not "
                    "help; continue with scholarly search, a known page, or a stated assumption."
                ),
                "engines_unavailable": engines,
                "results": [],
            }, default_error
    changed: dict[str, Any] = {key: raw[key] for key in ("searched_as", "removed") if key in raw}
    return {"status": "ok" if results else "empty", "results": results, "count": len(results), **changed}, default_error
