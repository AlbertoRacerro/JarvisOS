"""What the local model is doing right now, as reported by its own server."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import suppress
from typing import Any

from pydantic import BaseModel

from app.modules.local_ai.runtime import live_requests

_running: dict[str, RunningRequest] = {}
_turns: dict[str, tuple[str, list[RunningRequest]]] = {}  # each conversation's latest turn and its steps
_KEPT_TURNS = 8
_efforts: dict[str, tuple[str, str]] = {}  # the level the model chose for that turn
_steps: dict[str, str] = {}  # what the latest tools were asked, for who is watching: a private chat never stores it
_KEPT_STEPS = 400
_guard = threading.Lock()


def chat_session(thread_id: str) -> str:
    """Name of one conversation's requests at the model server, so a control request reaches only those."""
    return f"jarvis-{thread_id}"


def side_session(session: str) -> str:
    """The requests a conversation makes beside its answer, such as the summary of its oldest part."""
    return f"{session}-side"


class RunningRequest:
    """Makes one conversation's request to the model server stoppable while it runs."""

    def __init__(self, session: str) -> None:
        self.session = session
        self.aborted = False
        self.concluding = False  # the user wants the answer from what was thought so far
        self.thinks_at_most: int | None = None
        self.concluded = False  # once only: what follows is the answer
        self.connection: socket.socket | None = None
        self.thinking: list[str] = []
        self.pieces = 0
        self.first_piece_at: float | None = None

    def __enter__(self) -> RunningRequest:
        with _guard:
            if self.aborted:  # stopped between its two requests: the second is not made
                raise ConnectionAbortedError("stopped")
            before = _running.get(self.session)
            if before is not None and before is not self:
                # A conversation asks one thing at a time: nobody is waiting for the older answer any more.
                before.aborted = True
                before.hang_up()
            _running[self.session] = self
            steps = _turns.setdefault(self.session, ("", []))[1]
            if self not in steps:  # the same step may ask a second time
                steps.append(self)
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

    def read(self, received: Iterable[bytes]) -> dict[str, Any] | None:
        """Collect a streamed answer into the shape of a whole one, keeping the reasoning readable meanwhile.

        None: it was asked to conclude while it was still thinking; what it thought is in `thinking`.
        """
        body: dict[str, Any] = {}
        message: dict[str, Any]
        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        finish: str | None = None
        for line in _lines(received):
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                message = {"role": "assistant", "content": "".join(content), "reasoning_content": "".join(self.thinking)}
                if calls:
                    message["tool_calls"] = [{"function": call} for _, call in sorted(calls.items())]
                return {**body, "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
            chunk = json.loads(data)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise ValueError("the model server reported an error while writing")
            body.update({key: chunk[key] for key in ("usage", "timings") if chunk.get(key)})
            for choice in (chunk.get("choices") or [])[:1]:
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    self.thinking.append(delta["reasoning_content"])
                    if len(self.thinking) % 200 == 0 and (whole := before_the_loop("".join(self.thinking))) is not None:
                        # The same words again and again are no longer thinking: it concludes from what came before.
                        self.thinking = [whole]
                        message = {"role": "assistant", "content": "", "reasoning_content": whole}
                        return {**body, "choices": [{"index": 0, "message": message, "finish_reason": "length"}]}
                if delta.get("content"):
                    content.append(delta["content"])
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(_index(part, calls), {"name": "", "arguments": ""})
                    for key, value in (part.get("function") or {}).items():
                        if key in call and isinstance(value, str):
                            call[key] += value
                if delta.get("reasoning_content") or delta.get("content") or delta.get("tool_calls"):
                    self.pieces += 1
                    self.first_piece_at = self.first_piece_at or time.monotonic()
                finish = choice.get("finish_reason") or finish
            if self.thinking and not (self.concluded or finish or calls or "".join(content).strip()) and (
                    self.concluding or (self.thinks_at_most is not None and self.pieces >= self.thinks_at_most)):
                self.concluded = True
                return None
        raise ValueError("the model server stopped before the end of the answer")

    def hang_up(self) -> None:
        if self.connection is not None:
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)


def _index(part: dict[str, Any], calls: dict[int, dict[str, str]]) -> int:
    """Which call a piece belongs to; without a number, a piece with a name begins the next one."""
    if isinstance(part.get("index"), int):
        return int(part["index"])
    starts = bool((part.get("function") or {}).get("name"))
    return len(calls) if starts or not calls else max(calls)


def _lines(received: Iterable[bytes]) -> Iterator[str]:
    """Only a newline ends a line: other separators may stand inside the text the model writes."""
    rest = b""
    for part in received:
        *whole, rest = (rest + part).split(b"\n")
        for line in whole:
            yield line.decode().rstrip("\r")
    if rest:
        yield rest.decode()


def abort_request(session: str) -> bool:
    """Hang up: the model server stops writing when its reader leaves."""
    with _guard:
        request = _running.get(session)
        if request is None:
            return False
        request.aborted = True
        request.hang_up()
    return True


def conclude(session: str) -> bool:
    """The request being written stops thinking and goes on to its answer."""
    with _guard:
        request = _running.get(session)
        if request is None:
            return False
        request.concluding = True
    return True


def begin_turn(session: str, turn_id: str) -> None:
    """A new question: the reasoning of the previous one is no longer the live one."""
    with _guard:
        if _turns.get(session, ("", []))[0] == turn_id:  # the same question goes on
            return
        _turns.pop(session, None)
        _turns[session] = (turn_id, [])
        while len(_turns) > _KEPT_TURNS:
            oldest = next(iter(_turns))
            del _turns[oldest]
            _efforts.pop(oldest, None)


def note_step(call_id: str, arguments: dict[str, Any]) -> None:
    told = next((str(arguments[key]) for key in ("command", "path", "query", "url", "question", "code", "op")
                 if arguments.get(key)), "")
    with _guard:
        _steps[call_id] = " ".join(told.split())[:200]
        while len(_steps) > _KEPT_STEPS:
            del _steps[next(iter(_steps))]


def step_detail(call_id: str) -> str | None:
    with _guard:
        return _steps.get(call_id) or None


def note_effort(session: str, turn_id: str, effort: str) -> None:
    with _guard:
        _efforts[session] = (turn_id, effort)


def chosen_effort(session: str, turn_id: str) -> str | None:
    with _guard:
        known, effort = _efforts.get(session, ("", ""))
    return effort if effort and known == turn_id else None


def requests_made(session: str) -> int:
    """How many requests the running turn has made so far."""
    with _guard:
        return len(_turns.get(session, ("", []))[1])


def thinking_since(session: str, first: int) -> str:
    """The reasoning of the running turn from its request number `first` on."""
    with _guard:
        steps = list(_turns.get(session, ("", []))[1][first:])
    return "\n\n".join(part for step in steps if (part := "".join(step.thinking).strip()))


class ThinkingRead(BaseModel):
    """The reasoning of the running turn, from where the reader had arrived; `end` is where to go on from."""

    start: int
    end: int
    text: str
    repeating: bool = False


def before_the_loop(text: str) -> str | None:
    """The reasoning without its endless part, when the last lines were already written word for word four times."""
    tail, recent = text[-240:], text[-16_000:]
    if len(set(tail.split())) < 15 or recent.count(tail) < 4:
        return None
    return text[:text.index(tail) + len(tail)]


def _repeats(text: str) -> bool:
    """The last sentence or so was already written several times just before."""
    tail = text[-160:]
    return len(tail) == 160 and text[-8000:].count(tail) >= 3


def turn_thinking(session: str, turn_id: str, start: int = 0) -> ThinkingRead | None:
    with _guard:
        known, running = _turns.get(session, ("", []))
        steps = list(running)
    if known != turn_id:
        return None
    text = "\n\n".join(part for step in steps if (part := "".join(step.thinking).strip("\n")))
    if not text:
        return None
    start = start if 0 <= start <= len(text) else 0
    return ThinkingRead(start=start, end=len(text), text=text[start:], repeating=_repeats("".join(steps[-1].thinking)))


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
    thinking: ThinkingRead | None = None
    # The reasoning level the model chose for this turn; none when the user chose it.
    effort: str | None = None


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


def _counted_here(session: str | None) -> EngineUsageRead | None:
    """For a server that does not describe its running request: what has arrived so far."""
    with _guard:
        request = _running.get(session) if session else None
    if request is None or request.first_piece_at is None:
        return None
    seconds = time.monotonic() - request.first_piece_at
    return EngineUsageRead(state="writing", reading_tokens=0, prompt_tokens=0, generated_tokens=request.pieces,
                           tokens_per_second=request.pieces / seconds if seconds > 1 else None)


def engine_usage(session: str | None = None) -> EngineUsageRead | None:
    slot = live_requests.running_slot()
    if slot is None:
        return _counted_here(session)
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
    session = chat_session(thread_id)
    return live_requests.answer_now(session) or conclude(session)  # not every model server can do it by itself
