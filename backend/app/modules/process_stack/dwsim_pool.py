"""Warm DWSIM MCP workers behind the existing ``with client:`` sessions (spec 481 slice 2).

``session(path, digest)`` returns a handle whose ``__enter__`` checks out an idle worker (or starts one) and whose
``__exit__`` closes the flowsheets the session left open and returns the worker. A worker is never shared by two
sessions, so no caller waits for another caller's call. The caller already checked the configured digest before it
asked for a session; a changed ``(path, digest)`` stops the idle workers of the old one.

Rules (spec 481): a worker is discarded after any protocol, process or timeout error, after any failed close (the MCP
answers an unknown or already closed flowsheet with ``{"closed": false}``, not an error), and after a session that used dynamics or scenario tools or ``make_current``,
whose process-wide state closing a flowsheet may not clear. Only a worker found dead when checked out, or failing with
a process error on the first call of a session, is replaced once. At the cap of live workers a session runs on an
ephemeral process exactly as before. ``JARVISOS_DWSIM_IDLE_S=0`` turns pooling off.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.modules.process_stack.dwsim_mcp import DwsimMcpClient, DwsimProcessError, DwsimToolError

_DEFAULT_IDLE_S = 300.0
# cap: spec 481 (docs/specs/481-process-latency.md) warm DWSIM subprocess pool size; overflow runs ephemeral processes, never dropped
_DEFAULT_MAX = 4
_STATEFUL_PREFIXES = ("dwsim_dynamics_", "dwsim_scenario_")
# Dynamics tools that only read; `controller` and `state` read only with action "list".
_READ_ONLY = {"dwsim_dynamics_inspect", "dwsim_dynamics_check", "dwsim_dynamics_properties",
              "dwsim_dynamics_status", "dwsim_dynamics_series"}
_LISTING = {"dwsim_dynamics_controller", "dwsim_dynamics_state"}
_OPENING_TOOLS = {"dwsim_flowsheet_load", "dwsim_flowsheet_create"}
_CLOSE_TIMEOUT_S = 30.0

Key = tuple[str, str]


def _idle_s() -> float:
    try:
        return max(0.0, float(os.environ.get("JARVISOS_DWSIM_IDLE_S", _DEFAULT_IDLE_S)))
    except ValueError:
        return _DEFAULT_IDLE_S


def _max_workers() -> int:
    try:
        return max(0, int(os.environ.get("JARVISOS_DWSIM_POOL_MAX", _DEFAULT_MAX)))
    except ValueError:
        return _DEFAULT_MAX


def _alive(worker: DwsimMcpClient) -> bool:
    process = worker._process
    return process is not None and process.poll() is None


class _Pool:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 factory: Callable[[Path, str], DwsimMcpClient] = DwsimMcpClient) -> None:
        self.clock = clock
        self.factory = factory
        self._lock = threading.Lock()
        self._idle: list[tuple[DwsimMcpClient, Key, float]] = []
        self._live = 0
        self._generation = 0  # bumped by shutdown: a worker checked out before it is stopped at release
        self._born: dict[int, int] = {}
        self._reaper: threading.Thread | None = None

    def _start(self, path: Path, digest: str) -> DwsimMcpClient:
        worker = self.factory(path, digest)
        worker.__enter__()
        return worker

    def acquire(self, path: Path, digest: str) -> tuple[DwsimMcpClient, bool, bool]:
        """Return ``(worker, pooled, warm)``; ``pooled`` False means an ephemeral process stopped at release."""
        key: Key = (str(path), digest)
        stale: list[DwsimMcpClient] = []
        warm: DwsimMcpClient | None = None
        pooled = False
        with self._lock:
            if _idle_s() > 0:
                kept = []
                for worker, worker_key, used in self._idle:
                    if worker_key != key or not _alive(worker):
                        stale.append(worker)
                        self._live -= 1
                    elif warm is None:
                        warm = worker
                    else:
                        kept.append((worker, worker_key, used))
                self._idle = kept
                if warm is None and self._live < _max_workers():
                    self._live += 1
                    pooled = True
                self._ensure_reaper()
        for worker in stale:
            worker.__exit__(None, None, None)
        if warm is not None:
            self._mark(warm)
            return warm, True, True
        try:
            worker = self._start(path, digest)
        except BaseException:
            if pooled:
                with self._lock:
                    self._live -= 1
            raise
        if pooled:
            self._mark(worker)
        return worker, pooled, False

    def _mark(self, worker: DwsimMcpClient) -> None:
        with self._lock:
            self._born[id(worker)] = self._generation

    def release(self, worker: DwsimMcpClient, path: Path, digest: str, *, pooled: bool, reuse: bool) -> None:
        with self._lock:
            current = self._born.pop(id(worker), None) == self._generation
            if pooled and reuse and current and _alive(worker) and _idle_s() > 0:
                self._idle.append((worker, (str(path), digest), self.clock()))
                return
            if pooled:
                self._live -= 1
        worker.__exit__(None, None, None)

    def reap(self) -> int:
        """Stop workers idle longer than ``JARVISOS_DWSIM_IDLE_S``; return how many stopped."""
        limit, now = _idle_s(), self.clock()
        with self._lock:
            expired = [entry for entry in self._idle if limit <= 0 or now - entry[2] >= limit]
            self._idle = [entry for entry in self._idle if entry not in expired]
            self._live -= len(expired)
        for worker, _, _ in expired:
            worker.__exit__(None, None, None)
        return len(expired)

    def shutdown(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
            self._live -= len(idle)
            self._generation += 1
        for worker, _, _ in idle:
            worker.__exit__(None, None, None)

    def counts(self) -> tuple[int, int]:
        with self._lock:
            return self._live, len(self._idle)

    def _ensure_reaper(self) -> None:
        if self._reaper is None or not self._reaper.is_alive():
            self._reaper = threading.Thread(target=self._reap_forever, name="dwsim-pool-reaper", daemon=True)
            self._reaper.start()

    def _reap_forever(self) -> None:
        while True:
            time.sleep(max(1.0, min(30.0, (_idle_s() or 60.0) / 4)))
            self.reap()


_POOL = _Pool()


def _changes_process_state(name: str, arguments: dict[str, Any]) -> bool:
    if arguments.get("make_current"):
        return True
    if not name.startswith(_STATEFUL_PREFIXES) or name in _READ_ONLY:
        return False
    return not (name in _LISTING and arguments.get("action") == "list")


class Session:
    """A ``DwsimMcpClient``-shaped handle; each ``with`` block is one session on one worker."""

    def __init__(self, path: Path, digest: str, pool: _Pool | None = None) -> None:
        self.executable = Path(path)
        self.expected_sha256 = digest
        self._pool = pool or _POOL
        self._worker: DwsimMcpClient | None = None
        self._pooled = False
        self._warm = False
        self._open: list[str] = []
        self._calls = 0
        self._reuse = True

    def __enter__(self) -> Session:
        if self._worker is not None:
            raise RuntimeError("a DWSIM session is already open on this handle")
        worker, pooled, warm = self._pool.acquire(self.executable, self.expected_sha256)
        self._worker, self._pooled, self._warm = worker, pooled, warm
        self._open, self._calls, self._reuse = [], 0, True
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        worker, self._worker = self._worker, None
        if worker is None:
            return
        try:
            if self._reuse:
                for flow in list(self._open):
                    try:
                        worker.call("dwsim_flowsheet_close", {"flowsheet_id": flow}, _CLOSE_TIMEOUT_S)
                    except Exception:  # noqa: BLE001 - a flowsheet may be left open: retire the worker
                        self._reuse = False
                        break
        finally:
            self._pool.release(worker, self.executable, self.expected_sha256,
                               pooled=self._pooled, reuse=self._reuse)

    def call(self, name: str, arguments: dict[str, Any], timeout_s: float) -> Any:
        if self._worker is None:
            raise DwsimProcessError("DWSIM MCP client is not connected")
        if _changes_process_state(name, arguments):
            self._reuse = False
        first = self._calls == 0
        self._calls += 1
        try:
            result = self._worker.call(name, arguments, timeout_s)
        except DwsimToolError:
            raise
        except DwsimProcessError:
            if not (first and self._warm):
                self._reuse = False
                raise
            self._replace()
            try:
                result = self._worker.call(name, arguments, timeout_s)
            except DwsimToolError:
                raise
            except BaseException:
                self._reuse = False
                raise
        except BaseException:
            self._reuse = False
            raise
        if name in _OPENING_TOOLS and isinstance(result, dict) and isinstance(result.get("flowsheet_id"), str):
            self._open.append(result["flowsheet_id"])
        elif name == "dwsim_flowsheet_close":
            flow = arguments.get("flowsheet_id")
            if flow in self._open:
                self._open.remove(flow)
        return result

    def _replace(self) -> None:
        """A warm worker died before this session used it: start one fresh process in its place, once."""
        dead = self._worker
        assert dead is not None
        self._pool.release(dead, self.executable, self.expected_sha256, pooled=self._pooled, reuse=False)
        self._worker = None
        worker, pooled, _ = self._pool.acquire(self.executable, self.expected_sha256)
        self._worker, self._pooled, self._warm = worker, pooled, False


def session(path: Path, digest: str) -> Session:
    return Session(path, digest)


def reap() -> int:
    return _POOL.reap()


def shutdown() -> None:
    _POOL.shutdown()
