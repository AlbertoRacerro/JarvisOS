"""The supervisor's local model takes the card only while the user is away, and gives it back."""

from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.local_ai.runtime import away_worker as away
from app.modules.local_ai.runtime import model_registry as registry

QWEN = SimpleNamespace(id="qwen", runtime="strata", served_model="Qwen", host="127.0.0.1", port=1)
NANO = SimpleNamespace(id="nano", runtime="strata", served_model="Nano", host="127.0.0.1", port=2)


class Desk:
    """A computer with one card: what the user does, and what is loaded."""

    def __init__(self) -> None:
        self.clock, self.idle, self.chat, self.free, self.ready = 1000.0, 5.0, 9999.0, True, True
        self.owner = SimpleNamespace(active_model_id="qwen")
        self.broken = self.stuck = False

    def activate(self, model_id: str, persist_choice: bool = True) -> None:
        assert persist_choice is False, "the user's choice is never rewritten"
        if self.stuck and model_id == "qwen":
            raise RuntimeError("still stopping")
        if model_id == "nano" and self.broken:
            self.owner.active_model_id = None
            raise RuntimeError("no memory")
        self.owner.active_model_id = model_id

    def tick(self, seconds: float = 15) -> str:
        self.clock += seconds
        return away.tick(now=lambda: self.clock, no_input=lambda: self.idle, no_chat=lambda: self.chat,
                         card_is_free=lambda: self.free)


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Desk:
    it = Desk()
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(tmp_path))
    monkeypatch.setattr(registry, "read_registry", lambda: ([QWEN, NANO], True))
    monkeypatch.setattr(registry, "_configured_model_entry", lambda _entries: QWEN)
    monkeypatch.setattr(registry, "get_llama_cpp_runtime_owner", lambda: it.owner)
    monkeypatch.setattr(registry, "activate_model", it.activate)
    monkeypatch.setattr(registry, "list_models", lambda: {"models": []})
    monkeypatch.setattr(away, "_answers", lambda _entry: it.ready)
    away._loan.update(id=None, since=0.0, back=0, leaving=None, failed_at=None)
    return it


def ask(model: str = "Nano", at: datetime | None = None) -> None:
    stamp = (at or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    away.request_path().write_text(json.dumps({"worker": "local-nano", "model": model, "at": stamp}), encoding="utf-8")


def work(tmp_path: Path) -> Any:
    (tmp_path / "local-worker-active.json").write_text(json.dumps({"worker": "local-nano", "pid": 99999999}), encoding="utf-8")
    handle = (tmp_path / "local-worker-active.lock").open("wb")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def test_the_card_is_lent_only_when_asked_and_nobody_is_there(desk: Desk) -> None:
    desk.idle = 9999
    assert desk.tick() == "idle"  # nobody asked
    ask(at=datetime(2026, 1, 1, tzinfo=UTC))
    assert desk.tick() == "idle"  # asked long ago
    ask()
    for name, value in (("idle", 30.0), ("idle", None), ("chat", 30.0), ("free", False)):
        before = getattr(desk, name)
        setattr(desk, name, value)
        assert desk.tick() == "present" and desk.owner.active_model_id == "qwen"
        setattr(desk, name, before)
    assert desk.tick() == "lent" and desk.owner.active_model_id == "nano"


def test_the_user_comes_back_and_the_worker_saves_first(desk: Desk, tmp_path: Path) -> None:
    ask()
    desk.idle = float("inf")
    assert desk.tick() == "lent"
    worker = work(tmp_path)
    desk.idle = 2
    assert desk.tick() == "lent"  # one touch of the mouse is not a return
    assert desk.tick() == "leaving"
    pause = json.loads(registry.local_workers_pause_path().read_text(encoding="utf-8"))
    assert pause["paused"] is True and pause["reason"] == away.BACK_REASON
    assert desk.owner.active_model_id == "nano"
    worker.close()
    assert desk.tick() == "returned" and desk.owner.active_model_id == "qwen"
    assert json.loads(registry.local_workers_pause_path().read_text(encoding="utf-8"))["paused"] is False


def test_the_user_does_not_wait_for_a_long_step(desk: Desk, tmp_path: Path) -> None:
    ask()
    desk.idle = 9999
    desk.tick()
    worker = work(tmp_path)
    desk.idle = 2
    desk.tick()
    assert desk.tick() == "leaving"
    assert desk.tick(away.CHECKPOINT_S + 1) == "returned" and desk.owner.active_model_id == "qwen"
    worker.close()


def test_without_more_work_the_model_goes_home(desk: Desk) -> None:
    ask()
    desk.idle = 9999
    assert desk.tick() == "lent"
    away.request_path().unlink()
    assert desk.tick() == "returned" and desk.owner.active_model_id == "qwen"


@pytest.mark.parametrize("broken", [True, False])
def test_a_model_that_does_not_start_goes_back_and_is_not_retried_at_once(desk: Desk, broken: bool) -> None:
    ask()
    desk.idle, desk.broken, desk.ready = 9999, broken, False
    assert desk.tick() == ("failed" if broken else "lent")
    if not broken:
        assert desk.tick() == "lent"
        assert desk.tick(away.START_S) == "failed"
    assert desk.owner.active_model_id == "qwen"
    assert desk.tick() == "idle"


def test_the_model_of_the_chat_is_brought_back_until_it_is_there(desk: Desk) -> None:
    ask()
    desk.idle, desk.broken, desk.stuck = 9999, True, True
    with pytest.raises(RuntimeError):
        desk.tick()
    desk.stuck = False
    assert desk.tick() == "returned" and desk.owner.active_model_id == "qwen"
    assert desk.tick() == "idle", "and it is not tried again at once"


def test_freeing_the_card_or_choosing_a_model_ends_the_loan(desk: Desk) -> None:
    ask()
    desk.idle = 9999
    desk.tick()
    registry._write_pause_file(registry.local_workers_pause_path(), {"paused": True, "reason": "operator_pause"})
    assert desk.tick() == "ended" and not away.on_loan()
    assert desk.tick() == "idle", "a card the user freed is not taken"


def test_a_worker_in_the_sandbox_is_seen_by_its_lock(desk: Desk, tmp_path: Path) -> None:
    worker = work(tmp_path)  # its process number does not exist out here
    assert registry._read_active_local_worker() is not None
    worker.close()
    assert registry._read_active_local_worker() is None
