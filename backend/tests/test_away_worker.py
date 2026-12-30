"""The supervisor's local model takes the card only while the chat is quiet, and the chat's model always comes back.

The models are changed by the real code; only the host that starts and stops them is played here."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.modules.local_ai.runtime import away_worker as away
from app.modules.local_ai.runtime import host_start
from app.modules.local_ai.runtime import model_registry as registry


def entry(name: str, port: int, qualification: str) -> Any:
    return SimpleNamespace(id=name, runtime="strata", served_model=name.title(), host="127.0.0.1", port=port,
                           unit=f"{name}.service", qualification=qualification, model_path=None, model_sha256=None)


class Desk:
    """A computer with one card: what the user does, and a host that starts and stops the models."""

    def __init__(self, tmp_path: Path) -> None:
        self.clock, self.chat, self.free = 1_000_000.0, 9999.0, True
        self.models = [entry("qwen", 1, "default"), entry("nano", 2, "qualified")]
        self.loaded: str | None = "qwen"
        self.broken: set[str] = set()
        self.host_down = False
        self.spool = tmp_path / "spool"
        (self.spool / "requests").mkdir(parents=True)
        (self.spool / "receipts").mkdir()
        self.restart()

    def restart(self) -> None:
        """JarvisOS starts again: it only knows what is on file."""
        self.owner = SimpleNamespace(active_model_id="qwen", stop=lambda: None, start=lambda: None, status=lambda: {})
        self.controller = host_start.StrataRuntimeController(
            probe_fn=lambda _host, _port, served: self.loaded is not None and served == self.loaded.title(),
            clock_fn=lambda: self.clock, sleep_fn=self.host, port_silence_probe_fn=lambda _h, _p: True)
        away._loan.update({**away._NO_LOAN, "failed_at": None})

    def host(self, seconds: float = 1) -> None:
        self.clock += max(seconds, 1)
        if self.host_down:
            return
        for path in sorted((self.spool / "requests").glob("*.json"), key=lambda p: p.stat().st_mtime_ns):
            asked = json.loads(path.read_text(encoding="utf-8"))
            name = asked["args"]["unit"].removesuffix(".service")
            if asked["args"]["action"] == "stop":
                self.loaded = None if self.loaded == name else self.loaded
            elif name not in self.broken:
                self.loaded = name
            receipt = {"schema": host_start.RECEIPT_SCHEMA, "request_id": asked["id"], "outcome": "ok", "error": None}
            (self.spool / "receipts" / path.name).write_text(json.dumps(receipt), encoding="utf-8")
            path.unlink()

    def tick(self, seconds: float = 15) -> str:
        self.clock += seconds
        done = away.tick(now=lambda: self.clock, no_chat=lambda: self.chat, card_is_free=lambda: self.free)
        self.host()
        return done

    def lend(self) -> None:
        ask()
        assert self.tick() == "lent" and self.loaded == "nano"
        assert self.tick() == "lent" and away._loan["ready"]

    def until_back(self, ticks: int = 12) -> None:
        for _ in range(ticks):
            if self.tick() == "returned":
                break
        assert self.loaded == "qwen" and self.owner.active_model_id == "qwen"
        assert not away.on_loan() and not away.loan_path().exists() and not pause().get("paused")


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Desk:
    it = Desk(tmp_path)
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(tmp_path))
    monkeypatch.setenv("JARVISOS_HOSTOPS_SPOOL", str(it.spool))
    monkeypatch.setattr(registry, "read_registry", lambda: (it.models, True))
    monkeypatch.setattr(registry, "read_stored_model_choice", lambda: "qwen")
    monkeypatch.setattr(registry, "save_model_choice", lambda _id: pytest.fail("the user's choice is never rewritten"))
    monkeypatch.setattr(registry, "get_llama_cpp_runtime_owner", lambda: it.owner)
    monkeypatch.setattr(registry, "list_models", lambda: {"models": []})
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: it.controller)
    return it


def ask(at: datetime | None = None, model: str = "Nano") -> None:
    stamp = (at or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    away.request_path().write_text(json.dumps({"worker": "local-nano", "model": model, "at": stamp}), encoding="utf-8")


def pause() -> dict[str, Any]:
    return registry._read_pause_raw(registry.local_workers_pause_path())


def user_frees_the_card() -> None:
    registry._write_pause_file(registry.local_workers_pause_path(), {"paused": True, "reason": "operator_pause"})
    registry.unload_active_model()


def work(tmp_path: Path) -> Any:
    (tmp_path / "local-worker-active.json").write_text(json.dumps({"worker": "local-nano", "pid": 99999999}), encoding="utf-8")
    handle = (tmp_path / "local-worker-active.lock").open("wb")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def test_the_card_is_lent_only_when_asked_and_the_chat_is_quiet(desk: Desk) -> None:
    assert desk.tick() == "idle"  # nobody asked
    ask(at=datetime(2026, 1, 1, tzinfo=UTC))
    assert desk.tick() == "idle"  # asked long ago
    ask()
    for name, value in (("chat", 30.0), ("free", False)):
        before = getattr(desk, name)
        setattr(desk, name, value)
        assert desk.tick() == "present" and desk.loaded == "qwen"
        setattr(desk, name, before)
    assert desk.tick() == "lent" and desk.loaded == "nano"


def test_a_chat_message_takes_the_model_back_and_the_worker_saves_first(desk: Desk, tmp_path: Path) -> None:
    desk.lend()
    worker = work(tmp_path)
    desk.chat = 2
    assert desk.tick() == "lent"  # one look is not a return
    assert desk.tick() == "leaving"
    assert pause()["paused"] is True and pause()["reason"] == away.BACK_REASON and desk.loaded == "nano"
    worker.close()
    desk.until_back()


def test_the_user_does_not_wait_for_a_long_step_and_the_worker_still_finds_the_pause(desk: Desk, tmp_path: Path) -> None:
    desk.lend()
    worker = work(tmp_path)
    desk.chat = 2
    for _ in range(8):
        desk.tick()
    assert desk.loaded == "qwen" and pause()["reason"] == away.BACK_REASON
    worker.close()
    desk.until_back()


def test_a_reply_under_way_is_not_cut(desk: Desk) -> None:
    desk.lend()
    desk.chat = 0.0
    for _ in range(6):
        desk.tick()
    assert desk.loaded == "nano"
    desk.chat = 5.0
    desk.until_back()


def test_without_more_work_the_model_goes_home(desk: Desk) -> None:
    desk.lend()
    away.request_path().unlink()
    desk.until_back()


def test_a_model_that_does_not_start_goes_back_and_is_not_retried_at_once(desk: Desk) -> None:
    ask()
    desk.broken = {"nano"}
    assert desk.tick() == "lent" and desk.loaded is None
    assert desk.tick(away.START_S) == "failed"
    desk.until_back()
    assert desk.tick() == "idle"


def test_one_missed_answer_does_not_stop_a_working_model(desk: Desk) -> None:
    desk.lend()
    desk.clock += away.START_S
    for missed in (1, 3):
        desk.loaded = None
        for _ in range(missed):
            assert desk.tick() == "lent"
        desk.loaded = "nano"
        assert desk.tick() == "lent"
    desk.loaded = None  # it is gone for good
    assert [desk.tick() for _ in range(4)][-1] == "failed"
    desk.until_back()


def test_the_keyboard_is_not_asked_and_does_not_matter(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("nothing probes the keyboard"))
    desk.lend()  # whoever is reading PDFs, the chat is quiet: the model is lent and stays lent
    assert [desk.tick() for _ in range(5)] == ["lent"] * 5


def test_no_loan_within_ten_minutes_of_a_chat_message(desk: Desk) -> None:
    ask()
    desk.chat = away.AWAY_S - 1
    assert desk.tick() == "present" and desk.loaded == "qwen"
    desk.chat = away.AWAY_S + 1
    assert desk.tick() == "lent" and desk.loaded == "nano"


def test_the_model_the_chat_already_has_is_used_without_a_swap(desk: Desk) -> None:
    ask(model="Qwen")
    assert desk.tick() == "idle" and desk.loaded == "qwen" and not away.on_loan()
    assert not list((desk.spool / "requests").glob("*.json")) and not pause().get("paused")


def test_a_host_that_is_late_does_not_stop_the_chat_afterwards(desk: Desk) -> None:
    ask()
    desk.host_down = True
    assert desk.tick() == "failed" and desk.loaded == "qwen"
    desk.host_down = False
    desk.until_back()
    desk.host()
    assert desk.loaded == "qwen", "the stop asked before is not carried out now"


def test_freeing_the_card_keeps_it_free_and_the_chat_model_starts_afterwards(desk: Desk) -> None:
    desk.lend()
    user_frees_the_card()
    assert desk.loaded is None and [desk.tick(), desk.tick()] == ["waiting"] * 2 and desk.loaded is None
    registry.set_local_worker_pause(paused=False)
    registry.start_configured_model()
    desk.host()
    assert desk.tick() == "ended" and desk.loaded == "qwen"


def test_the_card_freed_while_the_models_change_stays_free(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    ask()
    change = registry.activate_model
    monkeypatch.setattr(registry, "activate_model", lambda *a, **k: (user_frees_the_card(), change(*a, **k)))
    desk.tick()
    desk.tick()
    assert desk.loaded is None and pause()["reason"] == "operator_pause"


@pytest.mark.parametrize("leaving", [False, True])
def test_a_restart_during_the_loan_takes_it_up_again(desk: Desk, tmp_path: Path, leaving: bool) -> None:
    desk.lend()
    worker = work(tmp_path)
    if leaving:
        desk.chat = 2
        desk.tick()
        assert desk.tick() == "leaving"
    desk.restart()
    assert away.recover() is True and desk.owner.active_model_id == "nano"
    if not leaving:
        assert desk.tick() == "lent" and desk.loaded == "nano"
        desk.chat = 2
    worker.close()
    desk.until_back()


def test_a_start_without_a_loan_clears_only_its_own_pause(desk: Desk) -> None:
    for reason, left in ((away.BACK_REASON, False), ("operator_pause", True)):
        registry.set_local_worker_pause(paused=True, reason=reason)
        assert away.recover() is False
        assert pause()["paused"] is left


def test_a_registry_that_cannot_be_read_does_not_stop_the_start(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.lend()

    def unreadable() -> Any:
        raise HTTPException(status_code=500, detail="broken")

    monkeypatch.setattr(registry, "read_registry", unreadable)
    assert away.recover() is False


def test_a_missed_answer_at_the_restart_still_lets_the_worker_save(desk: Desk, tmp_path: Path) -> None:
    desk.lend()
    worker = work(tmp_path)
    desk.loaded = None
    desk.restart()
    assert away.recover() is True
    desk.loaded = "nano"
    assert desk.tick() == "leaving" and pause()["reason"] == away.BACK_REASON
    worker.close()
    desk.until_back()


def test_a_pause_without_unloading_does_not_leave_the_lent_model_on_the_card(desk: Desk) -> None:
    desk.lend()
    registry.set_local_worker_pause(paused=True)
    desk.tick()
    assert desk.loaded is None and desk.owner.active_model_id == "qwen"


def test_the_card_freed_during_the_return_stays_free(desk: Desk) -> None:
    from app.modules.local_ai.runtime.routes import unload_local_model

    desk.lend()
    desk.chat = 2
    desk.tick()
    desk.tick()
    unload_local_model()
    assert not pause().get("paused") and [desk.tick() for _ in range(3)] == ["present"] * 3 and desk.loaded is None


def test_the_spare_model_of_the_chat_is_left_alone(desk: Desk) -> None:
    desk.lend()
    desk.chat, desk.broken = 2, {"qwen"}
    for _ in range(4):
        desk.tick()
    desk.owner.active_model_id = desk.owner._automatic_fallback_id = "spare"
    assert desk.tick() == "returned" and desk.owner.active_model_id == "spare" and not pause().get("paused")


def test_a_chat_model_of_the_other_engine_does_not_lend_the_card(desk: Desk) -> None:
    ask()
    desk.models[0].runtime = "llama_cpp"
    assert desk.tick() == "idle" and desk.loaded == "qwen"


def test_a_consult_that_borrows_the_card_does_not_end_the_loan(desk: Desk) -> None:
    desk.lend()
    desk.owner.active_model_id = "sage"
    assert desk.tick() == "waiting"
    desk.owner.active_model_id = "nano"
    desk.chat = 2
    desk.until_back()


def test_a_worker_in_the_sandbox_is_seen_by_its_lock(desk: Desk, tmp_path: Path) -> None:
    worker = work(tmp_path)  # its process number does not exist out here
    assert registry._read_active_local_worker() is not None
    worker.close()
    assert registry._read_active_local_worker() is None


def test_a_reply_being_written_counts_as_the_user_being_there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.core import database

    path = tmp_path / "chat.db"
    monkeypatch.setattr(database, "open_sqlite_connection", lambda **_k: closing(sqlite3.connect(path)))
    old, cut = (datetime.now(UTC) - timedelta(minutes=20)).isoformat(), (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE ai_thread_interactions (updated_at TEXT, persistence_state TEXT)")
        db.executemany("INSERT INTO ai_thread_interactions VALUES (?, ?)", [(old, "captured"), (cut, "dispatching")])
        db.commit()
        assert 1190 < away.seconds_without_chat() < 1300
        db.execute("UPDATE ai_thread_interactions SET persistence_state = 'dispatching'")
        db.commit()
    assert away.seconds_without_chat() == 0.0
