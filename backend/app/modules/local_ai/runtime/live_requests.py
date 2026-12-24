"""The active model server's running requests: reading them, and asking one to answer now. This computer only."""

from __future__ import annotations

from typing import Any

import httpx

from app.modules.local_ai.runtime.model_registry import get_active_model_entry


def _engine_url() -> str | None:
    active = get_active_model_entry()
    if active is None or active.runtime != "strata" or active.host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    host = f"[{active.host}]" if ":" in active.host else active.host
    return f"http://{host}:{active.port or 8080}"


def running_slot() -> dict[str, Any] | None:
    """The request the model is working on, as its server describes it."""
    url = _engine_url()
    if url is None:
        return None
    try:
        slots = httpx.get(f"{url}/slots", timeout=1.0).json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(slots, list):
        return None
    return next((item for item in slots if isinstance(item, dict) and item.get("is_processing")), None)


def answer_now(session: str) -> bool:
    """End the reasoning of one session's running reply so the model answers with what it has."""
    url = _engine_url()
    if url is None:
        return False
    try:
        return httpx.post(f"{url}/v1/answer_now", json={"session_id": session}, timeout=2.0).is_success
    except httpx.HTTPError:
        return False
