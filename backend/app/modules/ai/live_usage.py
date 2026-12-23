"""What the local model is doing right now, as reported by its own server."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
from contextlib import suppress
from typing import Any

import httpx
from pydantic import BaseModel

_running: dict[str, RunningRequest] = {}
_guard = threading.Lock()


def chat_session(thread_id: str) -> str:
    """Name of one conversation's requests at the model server, so a control request reaches only those."""
    return f"jarvis-{thread_id}"


class RunningRequest:
    """Makes one conversation's request to the model server stoppable while it runs."""

    def __init__(self, session: str) -> None:
        self.session = session
        self.aborted = False
        self.connection: socket.socket | None = None

    def __enter__(self) -> RunningRequest:
        with _guard:
            _running[self.session] = self
        return self

    def __exit__(self, *_: object) -> None:
        with _guard:
            if _running.get(self.session) is self:  # the next turn may already have its own
                del _running[self.session]

    def trace(self, event: str, info: dict[str, Any]) -> None:
        """httpx trace hook: remember the connection the answer will come back on."""
        if event != "connection.connect_tcp.complete":
            return
        connection = info["return_value"].get_extra_info("socket")
        if isinstance(connection, socket.socket):
            with _guard:
                self.connection = connection
                if self.aborted:  # stopped while it was connecting
                    self.hang_up()

    def hang_up(self) -> None:
        if self.connection is not None:
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)


def abort_request(session: str) -> bool:
    """Hang up: the model server stops writing when its reader leaves."""
    with _guard:
        request = _running.get(session)
        if request is None:
            return False
        request.aborted = True
        request.hang_up()
    return True


class TurnUsageRead(BaseModel):
    """Tokens of every step of a turn, as counted by the model server."""

    steps: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    # The longest step: how much of the model's window the conversation needs.
    context_tokens: int


class EngineUsageRead(BaseModel):
    state: str
    reading_tokens: int
    prompt_tokens: int
    generated_tokens: int
    tokens_per_second: float | None = None
    context_window: int | None = None


class LiveUsageRead(BaseModel):
    engine: EngineUsageRead | None = None
    turn: TurnUsageRead | None = None


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def turn_usage(connection: sqlite3.Connection, interaction_id: str) -> TurnUsageRead | None:
    try:
        rows = connection.execute(
            "SELECT payload FROM events WHERE event_type = 'hermes.step_measurement' AND target_id = ? ORDER BY rowid",
            (interaction_id,)).fetchall()
        steps: list[dict[str, Any]] = [json.loads(row["payload"] or "{}") for row in rows]
    except (sqlite3.OperationalError, ValueError):
        return None
    if not steps:
        return None
    return TurnUsageRead(
        steps=len(steps),
        input_tokens=sum(_count(step.get("input_tokens")) for step in steps),
        output_tokens=sum(_count(step.get("output_tokens")) for step in steps),
        reasoning_tokens=sum(_count(step.get("reasoning_tokens")) for step in steps),
        context_tokens=max(_count(step.get("input_tokens")) + _count(step.get("output_tokens")) for step in steps),
    )


def _engine_url() -> str | None:
    from app.modules.local_ai.runtime.model_registry import get_active_model_entry

    active = get_active_model_entry()
    if active is None or active.runtime != "strata" or active.host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    host = f"[{active.host}]" if ":" in active.host else active.host
    return f"http://{host}:{active.port or 8080}"


def engine_usage() -> EngineUsageRead | None:
    url = _engine_url()
    if url is None:
        return None
    try:
        slots = httpx.get(f"{url}/slots", timeout=1.0).json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(slots, list):
        return None
    slot = next((item for item in slots if isinstance(item, dict) and item.get("is_processing")), None)
    if slot is None:
        return None
    speed = slot.get("tok_s")
    return EngineUsageRead(
        state=str(slot.get("state") or "working")[:40],
        reading_tokens=_count(slot.get("prefill_done")), prompt_tokens=_count(slot.get("prompt_tokens")),
        generated_tokens=_count(slot.get("generated")),
        tokens_per_second=float(speed) if isinstance(speed, (int, float)) and not isinstance(speed, bool) else None,
        context_window=_count(slot.get("n_ctx")) or None,
    )


def answer_now(thread_id: str) -> bool:
    """End the running reply's reasoning so the model answers with what it has."""
    url = _engine_url()
    if url is None:
        return False
    try:
        return httpx.post(f"{url}/v1/answer_now", json={"session_id": chat_session(thread_id)}, timeout=2.0).is_success
    except httpx.HTTPError:
        return False
