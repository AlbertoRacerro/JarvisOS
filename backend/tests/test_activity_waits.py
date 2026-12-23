"""What the Runtime screen says is being waited for, and the recorder other programs use to say so."""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

from app.modules.coding import waits

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def later(**amount: float) -> str:
    return (NOW + timedelta(**amount)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def track(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("track_activity", SCRIPTS / "track_activity.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_supervisor_says_what_it_waits_for() -> None:
    quota = waits.supervisor_waits({"state": "waiting", "wait_kind": "quota", "waiting_since": later(hours=-1),
                                    "wait_until": later(hours=2)})
    assert [(w.title, w.needs, w.until) for w in quota] == [("Aspetta che torni la quota", "time", later(hours=2))]
    off = waits.supervisor_waits({"state": "stopped", "roadmap": {"paused": "maintainer_stop"},
                                  "open_questions": [{"id": "q", "at": later(days=-1)}]})
    assert [(w.title, w.needs) for w in off] == [
        ("Una domanda aspetta la tua risposta", "you"), ("Fermo: lo fai ripartire tu", "you")]
    assert waits.supervisor_waits({"state": "running"}) == []


def test_only_quotas_that_run_out_have_a_clock() -> None:
    def window(kind: str, left: float, until: str | None) -> dict[str, object]:
        return {"id": kind, "kind": kind, "remaining_percent": left, "resets_at": until}

    found = waits.quota_waits({"providers": [{"provider": "claude", "label": "Claude", "windows": [
        window("five_hour", 18, later(hours=3)), window("weekly", 59, later(days=5))]},
        {"provider": "codex", "label": "Codex", "windows": [window("weekly", 0, later(days=3)), window("five_hour", 0, later(hours=-1)),
                                                         window("pool", 0, None)]}]}, NOW)
    assert [(w.title, w.note) for w in found] == [("Claude · 5 ore", "resta il 18%"), ("Codex · settimana", "finita")]


def test_recorded_waits_end_with_their_clock_or_their_program(tmp_path: Path) -> None:
    folder = tmp_path / "waits"
    folder.mkdir()
    records = {"clock": {"until": later(minutes=5)}, "past": {"until": later(minutes=-5)}, "watched": {"watched": True},
               "done": {"state": "succeeded", "watched": True}}
    for name, extra in records.items():
        (folder / f"{name}.json").write_text(json.dumps({"label": name, "by": "Claude", "state": "running", **extra}))
    (folder / "broken.json").write_text("{")
    written = datetime.now(UTC)
    assert {w.title for w in waits.recorded_waits(tmp_path, written)} == {"watched"}
    assert {w.title for w in waits.recorded_waits(tmp_path, NOW)} >= {"clock"}
    assert waits.recorded_waits(tmp_path, written + timedelta(minutes=3)) == []


def test_a_download_is_followed_until_all_its_bytes_are_there(track: ModuleType, tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    pieces = tmp_path / "model.bin.parts"
    pieces.mkdir()
    (pieces / "0.bin").write_bytes(b"x" * 40)
    (tmp_path / "model.bin.tmp").write_bytes(b"x" * 40)
    assert track.arrived(target) == 40
    (pieces / "link.bin").symlink_to(pieces / "0.bin")
    assert track.arrived(target) == 40
    end = threading.Timer(0.15, lambda: (pieces / "1.bin").write_bytes(b"x" * 60))
    end.start()
    assert track.follow_download("Model", target, 100, "Claude", poll=0.02) == 0
    record = json.loads(next((tmp_path / "downloads").glob("*.json")).read_text())
    assert (record["state"], record["bytes_done"], record["by"]) == ("succeeded", 100, "Claude")
    assert str(tmp_path) not in json.dumps(record)
    assert track.follow_download("Never", tmp_path / "none", 5, "Claude", poll=0.01, give_up=0.05) == 1


def test_a_wait_shows_its_program_and_returns_its_code(track: ModuleType, tmp_path: Path) -> None:
    assert track.main(["wait", "Controlli", "--", sys.executable, "-c", "raise SystemExit(3)"]) == 3
    assert track.main(["wait", "Sveglia", "--minutes", "5"]) == 0
    records = {r["label"]: r for r in (json.loads(p.read_text()) for p in (tmp_path / "waits").glob("*.json"))}
    assert records["Controlli"]["state"] == "failed" and records["Sveglia"]["state"] == "running"
    assert [w.title for w in waits.recorded_waits(tmp_path, datetime.now(UTC))] == ["Sveglia"]


def test_speed_counts_the_last_seconds_only(track: ModuleType) -> None:
    rate = track.Rate(window=10)
    assert rate.add(0, 0) is None
    assert rate.add(5, 500) == 100
    for moment in (10, 15, 20, 25):
        last = rate.add(moment, 500)
    assert last == 0



def test_a_slow_quota_reading_never_holds_the_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.coding import provider_quota

    gate = threading.Event()
    calls: list[int] = []

    def slow() -> dict[str, object]:
        calls.append(1)
        gate.wait(5)
        return {"providers": [len(calls)]}

    monkeypatch.setattr(provider_quota, "quotas", slow)
    soon = provider_quota._Soon()
    assert soon.get(0.02) == {} and soon.get(0.02) == {} and calls == [1]
    gate.set()
    assert soon.get(2) == {"providers": [1]}
