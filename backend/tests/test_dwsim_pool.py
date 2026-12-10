"""Spec 481 slice 2: warm DWSIM workers behind `with client:` sessions."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from app.modules.process_stack import dwsim_pool
from app.modules.process_stack.dwsim_mcp import DwsimProcessError, DwsimProtocolError, DwsimTimeout, DwsimToolError

DIGEST = "a" * 64
PATH = Path("/fake/dwsim-mcp")


class FakeProcess:
    def __init__(self) -> None:
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code


class FakeWorker:
    """Stands in for `DwsimMcpClient`; `fail` maps a tool name to the exception its next call raises."""

    starts: list[FakeWorker] = []

    def __init__(self, path: Path, digest: str) -> None:
        self._process: FakeProcess | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail: dict[str, BaseException] = {}
        self.ids = 0

    def __enter__(self) -> FakeWorker:
        self._process = FakeProcess()
        FakeWorker.starts.append(self)
        return self

    def __exit__(self, *exc: Any) -> None:
        self._process = None

    def call(self, name: str, arguments: dict[str, Any], timeout_s: float) -> Any:
        self.calls.append((name, arguments))
        if name in self.fail:
            raise self.fail.pop(name)
        if name in {"dwsim_flowsheet_load", "dwsim_flowsheet_create"}:
            self.ids += 1
            return {"flowsheet_id": f"flow-{self.ids}"}
        return {}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> dwsim_pool._Pool:
    FakeWorker.starts = []
    monkeypatch.delenv("JARVISOS_DWSIM_IDLE_S", raising=False)
    monkeypatch.delenv("JARVISOS_DWSIM_POOL_MAX", raising=False)
    created = dwsim_pool._Pool(clock=Clock(), factory=FakeWorker)  # type: ignore[arg-type]
    monkeypatch.setattr(created, "_ensure_reaper", lambda: None)
    return created


def _session(pool: dwsim_pool._Pool, digest: str = DIGEST) -> dwsim_pool.Session:
    return dwsim_pool.Session(PATH, digest, pool)


def _closes(worker: FakeWorker) -> list[str]:
    return [args["flowsheet_id"] for name, args in worker.calls if name == "dwsim_flowsheet_close"]


def test_consecutive_sessions_start_one_process_and_close_what_they_opened(pool: dwsim_pool._Pool) -> None:
    for _ in range(3):
        with _session(pool) as client:
            client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
    assert len(FakeWorker.starts) == 1
    assert _closes(FakeWorker.starts[0]) == ["flow-1", "flow-2", "flow-3"]
    assert pool.counts() == (1, 1)


def test_flowsheets_closed_by_the_caller_are_not_closed_again(pool: dwsim_pool._Pool) -> None:
    with _session(pool) as client:
        client.call("dwsim_flowsheet_create", {}, 60)
        client.call("dwsim_flowsheet_close", {"flowsheet_id": "flow-1"}, 60)
    assert _closes(FakeWorker.starts[0]) == ["flow-1"]


def test_flowsheets_are_closed_when_the_session_fails(pool: dwsim_pool._Pool) -> None:
    with pytest.raises(RuntimeError), _session(pool) as client:
        client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
        raise RuntimeError("caller failure")
    assert _closes(FakeWorker.starts[0]) == ["flow-1"]
    assert pool.counts() == (1, 1)


@pytest.mark.parametrize("error", [DwsimToolError("refused"), DwsimTimeout("hang")])
def test_a_close_that_fails_retires_the_worker(pool: dwsim_pool._Pool, error: BaseException) -> None:
    # The installed MCP answers an unknown or already closed flowsheet with {"closed": false}, so any failed close
    # may have left a flowsheet open.
    with _session(pool) as client:
        client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
        FakeWorker.starts[0].fail["dwsim_flowsheet_close"] = error
    assert pool.counts() == (0, 0)
    assert FakeWorker.starts[0]._process is None


@pytest.mark.parametrize("error", [DwsimProtocolError("id mismatch"), DwsimTimeout("slow"), DwsimProcessError("died")])
def test_any_transport_error_discards_the_worker(pool: dwsim_pool._Pool, error: BaseException) -> None:
    with pytest.raises(type(error)), _session(pool) as client:
        client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
        FakeWorker.starts[0].fail["dwsim_solve_run"] = error
        client.call("dwsim_solve_run", {}, 60)
    assert pool.counts() == (0, 0)
    with _session(pool):
        pass
    assert len(FakeWorker.starts) == 2


def test_a_tool_error_keeps_the_worker(pool: dwsim_pool._Pool) -> None:
    with pytest.raises(DwsimToolError), _session(pool) as client:
        FakeWorker.starts[0].fail["dwsim_solve_run"] = DwsimToolError("not converged")
        client.call("dwsim_solve_run", {}, 60)
    assert pool.counts() == (1, 1)


@pytest.mark.parametrize(("name", "arguments", "kept"), [
    ("dwsim_dynamics_inspect", {"detail": "full"}, True),
    ("dwsim_dynamics_state", {"action": "list"}, True),
    ("dwsim_dynamics_state", {"action": "save", "name": "s"}, False),
    ("dwsim_dynamics_run", {}, False),
    ("dwsim_scenario_snapshot", {"label": "x"}, False),
    ("dwsim_dynamics_setup", {"make_current": True}, False),
])
def test_state_changing_dynamics_and_scenario_calls_retire_the_worker(
    pool: dwsim_pool._Pool, name: str, arguments: dict[str, Any], kept: bool
) -> None:
    with _session(pool) as client:
        client.call(name, arguments, 60)
    assert pool.counts() == ((1, 1) if kept else (0, 0))


def test_a_warm_worker_found_dead_is_replaced_at_checkout(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pass
    FakeWorker.starts[0]._process.code = 1  # type: ignore[union-attr]
    with _session(pool) as client:
        client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
    assert len(FakeWorker.starts) == 2
    assert pool.counts() == (1, 1)


def test_a_warm_worker_dying_on_the_first_call_is_replaced_once(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pass
    FakeWorker.starts[0].fail["dwsim_flowsheet_load"] = DwsimProcessError("pipe closed")
    with _session(pool) as client:
        assert client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60) == {"flowsheet_id": "flow-1"}
    assert len(FakeWorker.starts) == 2


def test_a_process_error_after_the_first_call_is_not_retried(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pass
    with pytest.raises(DwsimProcessError), _session(pool) as client:
        client.call("dwsim_flowsheet_load", {"filepath": "case.dwxmz"}, 60)
        FakeWorker.starts[0].fail["dwsim_solve_run"] = DwsimProcessError("died")
        client.call("dwsim_solve_run", {}, 60)
    assert len(FakeWorker.starts) == 1


def test_at_the_cap_a_session_runs_ephemeral_without_waiting(pool: dwsim_pool._Pool,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DWSIM_POOL_MAX", "1")
    with _session(pool), _session(pool) as second:
        second.call("dwsim_flowsheet_create", {}, 60)
        assert pool.counts() == (1, 0)
    assert len(FakeWorker.starts) == 2
    assert FakeWorker.starts[1]._process is None
    assert pool.counts() == (1, 1)


def test_the_reaper_stops_idle_workers(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pass
    pool.clock.now = 299.0  # type: ignore[attr-defined]
    assert pool.reap() == 0
    pool.clock.now = 301.0  # type: ignore[attr-defined]
    assert pool.reap() == 1
    assert pool.counts() == (0, 0)


def test_idle_zero_turns_pooling_off(pool: dwsim_pool._Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DWSIM_IDLE_S", "0")
    for _ in range(2):
        with _session(pool):
            pass
    assert len(FakeWorker.starts) == 2
    assert all(worker._process is None for worker in FakeWorker.starts)
    assert pool.counts() == (0, 0)


def test_a_changed_digest_stops_idle_workers_of_the_old_one(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pass
    with _session(pool, "b" * 64):
        pass
    assert FakeWorker.starts[0]._process is None
    assert len(FakeWorker.starts) == 2


def test_shutdown_leaves_no_worker(pool: dwsim_pool._Pool) -> None:
    with _session(pool), _session(pool):
        pass
    pool.shutdown()
    assert pool.counts() == (0, 0)
    assert all(worker._process is None for worker in FakeWorker.starts)


def test_a_session_running_at_shutdown_stops_its_worker_at_release(pool: dwsim_pool._Pool) -> None:
    with _session(pool):
        pool.shutdown()
    assert pool.counts() == (0, 0)
    assert FakeWorker.starts[0]._process is None
    with _session(pool):
        pass
    assert pool.counts() == (1, 1)  # pooling resumes for sessions started after shutdown


def test_only_the_pool_builds_dwsim_clients() -> None:
    app = Path(__file__).resolve().parents[1] / "app"
    builders = sorted(
        str(path.relative_to(app)) for path in app.rglob("*.py")
        if re.search(r"\bDwsimMcpClient\(", path.read_text(encoding="utf-8"))
    )
    assert builders == []  # the pool builds workers through its factory; nothing else starts a process
