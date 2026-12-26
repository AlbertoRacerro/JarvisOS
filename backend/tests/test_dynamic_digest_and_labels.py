from __future__ import annotations

import copy
import time
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.process_stack import draft, dynamic_jobs


def _sample_doc() -> dict[str, Any]:
    return {
        "name": "dyn-digest-test",
        "objects": {
            "u1": {"id": "u1", "kind": "unit", "type": "PhotobioreactorT1", "tag": "PBR1", "x": 10, "y": 20},
            "s1": {"id": "s1", "kind": "stream", "tag": "Feed1", "source": None, "target": {"unit": "u1", "port": 0}},
        },
        "schedules": {
            "sched1": {"id": "sched1", "events": [{"time_s": 0.0, "kind": "note", "value": "start"}]},
        },
        "controllers": {
            "ctrl1": {"id": "ctrl1", "unit": "PBR1", "measurement": "PBR1.X", "actuator": "feed:Feed1"},
        },
        "scenarios": {
            "s1": {
                "id": "s1",
                "units": ["PBR1"],
                "schedule_id": "sched1",
                "controllers": ["ctrl1"],
                "initial": {"PBR1": {"X": 0.5, "N": 0.1, "O2": 0.008}},
            },
        },
    }


def _save_doc(workspace_id: str, draft_id: str, doc: dict[str, Any]) -> None:
    directory = draft.draft_dir(workspace_id, draft_id)
    head = draft._head(directory)
    draft._write_revision(directory, doc, parent=head["revision"], actor="test", ops=[])


def test_scenario_content_digest_ignores_unrelated_scenarios_and_schedules() -> None:
    base = _sample_doc()
    d0 = draft.scenario_content_digest(base, "s1")
    assert d0 is not None

    # Layout-only changes do not affect scenario digest.
    layout_changed = copy.deepcopy(base)
    layout_changed["objects"]["u1"]["x"] = 999
    layout_changed["scan_settings"] = {"foo": "bar"}
    assert draft.scenario_content_digest(layout_changed, "s1") == d0

    # Adding scenario 2, schedule 2, and controller 2 leaves s1 digest unchanged.
    with_s2 = copy.deepcopy(base)
    with_s2["schedules"]["sched2"] = {"id": "sched2", "events": [{"time_s": 60.0, "kind": "note", "value": "s2"}]}
    with_s2["controllers"]["ctrl2"] = {"id": "ctrl2", "unit": "PBR1", "measurement": "PBR1.N", "actuator": "feed:Feed1"}
    with_s2["scenarios"]["s2"] = {
        "id": "s2",
        "units": ["PBR1"],
        "schedule_id": "sched2",
        "controllers": ["ctrl2"],
        "initial": {"PBR1": {"X": 1.0, "N": 0.2, "O2": 0.008}},
    }
    assert draft.scenario_content_digest(with_s2, "s1") == d0

    # Editing scenario 2 or schedule 2 leaves s1 digest unchanged.
    edited_s2 = copy.deepcopy(with_s2)
    edited_s2["scenarios"]["s2"]["initial"]["PBR1"]["X"] = 2.5
    edited_s2["schedules"]["sched2"]["events"][0]["time_s"] = 120.0
    assert draft.scenario_content_digest(edited_s2, "s1") == d0

    # Editing a unit, stream, s1, sched1, or ctrl1 invalidates s1 digest.
    for mutator in (
        lambda d: d["objects"]["u1"].update({"tag": "PBR_A"}),
        lambda d: d["objects"]["s1"].update({"tag": "FeedA"}),
        lambda d: d["scenarios"]["s1"]["initial"]["PBR1"].update({"X": 0.9}),
        lambda d: d["schedules"]["sched1"]["events"][0].update({"time_s": 30.0}),
        lambda d: d["controllers"]["ctrl1"].update({"measurement": "PBR1.O2"}),
    ):
        mutated = copy.deepcopy(with_s2)
        mutator(mutated)
        assert draft.scenario_content_digest(mutated, "s1") != d0

    # Deleting s1 returns None.
    deleted_s1 = copy.deepcopy(with_s2)
    del deleted_s1["scenarios"]["s1"]
    assert draft.scenario_content_digest(deleted_s1, "s1") is None


def test_dynamic_jobs_current_uses_scenario_digest_and_legacy_fallback() -> None:
    initialize_database()
    with TestClient(app) as client:
        ws = client.post("/workspaces", json={"name": "dyn-digest", "slug": f"dd-{time.time_ns()}"})
        ws.raise_for_status()
        wid = ws.json()["id"]
        created = client.post(f"/workspaces/{wid}/process/drafts", json={"name": "digest draft"})
        created.raise_for_status()
        did = created.json()["draft_id"]

    doc = _sample_doc()
    _save_doc(wid, did, doc)
    full_digest = draft.content_digest(doc)
    scoped_digest = draft.scenario_content_digest(doc, "s1")
    assert scoped_digest is not None

    record_scoped = {
        "job_id": "job-scoped",
        "workspace_id": wid,
        "draft_id": did,
        "scenario_id": "s1",
        "identity": {"content_digest": full_digest, "run_content_digest": scoped_digest},
    }
    record_legacy = {
        "job_id": "job-legacy",
        "workspace_id": wid,
        "draft_id": did,
        "scenario_id": "s1",
        "identity": {"content_digest": full_digest},
    }

    assert dynamic_jobs._current(wid, did, record_scoped) is True
    assert dynamic_jobs._current(wid, did, record_legacy) is True

    # Adding scenario 2 + schedule 2 keeps scoped run current, while legacy fallback becomes stale.
    doc_s2 = copy.deepcopy(doc)
    doc_s2["schedules"]["sched2"] = {"id": "sched2", "events": []}
    doc_s2["scenarios"]["s2"] = {"id": "s2", "units": ["PBR1"], "schedule_id": "sched2"}
    _save_doc(wid, did, doc_s2)
    assert dynamic_jobs._current(wid, did, record_scoped) is True
    assert dynamic_jobs._current(wid, did, record_legacy) is False

    # Editing scenario 2 keeps scoped run current.
    doc_s2_edit = copy.deepcopy(doc_s2)
    doc_s2_edit["scenarios"]["s2"]["units"] = ["PBR1", "T1"]
    _save_doc(wid, did, doc_s2_edit)
    assert dynamic_jobs._current(wid, did, record_scoped) is True

    # Editing a unit marks scoped run stale.
    doc_unit_edit = copy.deepcopy(doc_s2_edit)
    doc_unit_edit["objects"]["u1"]["tag"] = "PBR_RENAMED"
    _save_doc(wid, did, doc_unit_edit)
    assert dynamic_jobs._current(wid, did, record_scoped) is False

    # Editing s1 itself marks scoped run stale.
    doc_s1_edit = copy.deepcopy(doc_s2_edit)
    doc_s1_edit["scenarios"]["s1"]["initial"]["PBR1"]["X"] = 1.2
    _save_doc(wid, did, doc_s1_edit)
    assert dynamic_jobs._current(wid, did, record_scoped) is False

    # Deleting s1 marks scoped run stale.
    doc_s1_del = copy.deepcopy(doc_s2_edit)
    del doc_s1_del["scenarios"]["s1"]
    _save_doc(wid, did, doc_s1_del)
    assert dynamic_jobs._current(wid, did, record_scoped) is False
