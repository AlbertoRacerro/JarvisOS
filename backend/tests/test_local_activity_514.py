"""Private chat reads only the offline evidence in the activity panel and register."""
from __future__ import annotations

import json
import os
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NoReturn

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.coding import activity


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("An offline read requested a provider, network or process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(activity.provider_quota, "quotas_soon", forbidden)
    monkeypatch.setattr(activity, "read_waits", forbidden)


def test_activity_uses_only_bounded_states_and_replayed_counts() -> None:
    initialize_database()
    root = Path(os.environ["RELAY_CONTINUITY_DIR"])
    (root / "downloads").mkdir(parents=True)
    (root / "STOP").write_text("private-marker")
    now = datetime.now(UTC)
    (root / "downloads" / "test.json").write_text(json.dumps({
        "state": "running", "label": "private-file", "started_at": now.isoformat(),
    }))
    with open_sqlite_connection() as db:
        db.execute("INSERT INTO ai_flows (id, task_kind, state, created_at, updated_at) VALUES (?,?,?,?,?)",
                   ("private-flow", "chat", "running", now.isoformat(), now.isoformat()))
        for i in range(activity.MAX_ROWS + 1):
            db.execute("INSERT INTO ai_jobs (id, created_at, status, task_kind, route_reason_json) VALUES (?,?,?,?,?)",
                       (str(i), (now - timedelta(minutes=i+1)).isoformat(), "provider_error", "private-task", "{}"))
        db.commit()

    events = Path(os.environ["JARVIS_CONTROL_DIR"]) / "commitments" / "events.jsonl"
    events.parent.mkdir(parents=True)
    records = [
        {"op": "add", "kind": "rule", "id": "r", "text": "private-rule"},
        {"op": "intake", "directive_id": "private-directive"},
        *({"op": "add", "kind": "task", "id": name, "text": "private-question"} for name in "abcd"),
        {"op": "done", "id": "a"},
        {"op": "unverify", "id": "a"},
        {"op": "done", "id": "b"},
        {"op": "supersede", "replaces": ["c"], "new_id": "d"},
    ]
    events.write_text("".join(json.dumps(dict(item, schema="commitments.v1")) + "\n" for item in records))
    result = activity.local_evidence()
    assert "private-" not in json.dumps(result)
    panel = result["adesso"]
    assert panel["supervisor"] == "stopped"
    assert panel["running"] == 1 and panel["running_by_kind"] == {"generation": 1}
    assert panel["visible_rows"] == activity.MAX_ROWS
    assert panel["by_state"] == {"running": 1, "failed": activity.MAX_ROWS - 1}
    assert panel["downloads_by_state"] == {"running": 1}
    register = result["commitments"]
    assert register["available"] and not register["partial"]
    assert register["intakes"] == 1
    assert register["tasks_by_status"] == {"open": 1, "done": 1, "unverified": 1, "superseded": 1}
    assert register["rules_by_status"] == {"open": 1, "superseded": 0}
    with events.open("a") as out:
        out.write("private-malformed\n")
    (root / "STOP").unlink()
    with_gap = activity.local_evidence()
    assert with_gap["commitments"]["partial"] and "private-" not in json.dumps(with_gap)
    assert with_gap["adesso"]["supervisor"] == "unknown"


def test_unavailable_evidence_is_explicit() -> None:
    result = activity.local_evidence()
    assert result["commitments"] == {"available": False}
    panel = result["adesso"]
    assert panel["supervisor"] == "unknown"
    assert {"jobs", "supervisor", "downloads", "flows", "scripts", "ai_errors"} <= set(panel["unavailable_sources"])
