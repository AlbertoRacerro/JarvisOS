"""Per-request timing spans for DWSIM-backed Process work (names and durations only)."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])

_TOOLS = (
    "dwsim_dynamics_check", "dwsim_dynamics_controller", "dwsim_dynamics_event", "dwsim_dynamics_inspect",
    "dwsim_dynamics_properties", "dwsim_dynamics_run", "dwsim_dynamics_series", "dwsim_dynamics_setup",
    "dwsim_dynamics_state", "dwsim_dynamics_status", "dwsim_flowsheet_check", "dwsim_flowsheet_close",
    "dwsim_flowsheet_create", "dwsim_flowsheet_list_objects", "dwsim_flowsheet_load", "dwsim_flowsheet_save",
    "dwsim_flowsheet_summary", "dwsim_graphic_edit", "dwsim_object_rename", "dwsim_scenario_compare",
    "dwsim_scenario_snapshot", "dwsim_solve_run", "dwsim_stream_add_energy", "dwsim_stream_add_material",
    "dwsim_stream_get_results", "dwsim_stream_set_conditions", "dwsim_thermo_add_compounds",
    "dwsim_thermo_list_property_packages", "dwsim_thermo_set_property_package", "dwsim_unitop_add",
    "dwsim_unitop_connect", "dwsim_unitop_get_results", "dwsim_unitop_set",
)

SPAN_NAMES = frozenset(
    {"digest", "start", "stop", "call_other", "case_load", "save", "revision_write", "projection", "total"}
    | {f"call_{tool}" for tool in _TOOLS}
)

_spans: ContextVar[list[tuple[str, float]] | None] = ContextVar("process_timing_spans", default=None)


@contextmanager
def recording() -> Iterator[list[tuple[str, float]]]:
    """Install a fresh span list for the current context; the list object is shared with copied contexts."""
    spans: list[tuple[str, float]] = []
    token = _spans.set(spans)
    try:
        yield spans
    finally:
        _spans.reset(token)


@contextmanager
def span(name: str) -> Iterator[None]:
    """Record the duration of the block under a vocabulary name; a no-op outside `recording()`."""
    spans = _spans.get()
    if spans is None or name not in SPAN_NAMES:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        spans.append((name, time.perf_counter() - started))


def timed(name: str) -> Callable[[_F], _F]:
    """Decorator form of `span(name)`."""

    def decorate(function: _F) -> _F:
        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with span(name):
                return function(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorate


def call_span_name(tool: object) -> str:
    name = f"call_{tool}"
    return name if name in SPAN_NAMES else "call_other"


def server_timing(spans: list[tuple[str, float]]) -> str:
    """Standard `Server-Timing` value; a repeated name is summed into one metric."""
    return ", ".join(f"{name};dur={seconds * 1000:.1f}" for name, seconds in as_record(spans).items())


def as_record(spans: list[tuple[str, float]]) -> dict[str, float]:
    """Span name to summed seconds, in first-seen order."""
    record: dict[str, float] = {}
    for name, seconds in spans:
        record[name] = record.get(name, 0.0) + seconds
    return record


class ProcessTimingMiddleware:
    """Pure ASGI middleware: `Server-Timing` on `/process/` routes that recorded at least one DWSIM span."""

    def __init__(self, app: Any, allow_origins: list[str] | None = None) -> None:
        self.app = app
        self._allow_origin = ", ".join(allow_origins or [])

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or "/process/" not in scope["path"]:
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        with recording() as spans:

            async def send_with_timing(message: Any) -> None:
                if message["type"] == "http.response.start" and spans:
                    metrics = [*spans, ("total", time.perf_counter() - started)]
                    headers = [*message.get("headers", []), (b"server-timing", server_timing(metrics).encode("ascii"))]
                    if self._allow_origin:
                        headers.append((b"timing-allow-origin", self._allow_origin.encode("ascii")))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_timing)
