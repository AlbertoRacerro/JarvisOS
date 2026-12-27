"""Private live activity, producer references and standalone report progress."""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes.document_chat import document_request
from app.modules.agents.hermes.work_results import work_results
from app.modules.coding import activity


def test_work_intent_without_paths(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("JARVISOS_DOCUMENT_ROOTS", json.dumps({"reports": str(tmp_path)}))
    for prompt in ("Quali lavori sono in corso e dove sono i risultati?", "Cosa sta succedendo?",
                   "Qual è il risultato dell’analisi delle direttive?", "A che punto è la simulazione?"):
        assert document_request(prompt)
    monkeypatch.setenv("JARVISOS_WORK_REPORTS", '{"Atlas":{"files":["reports/trace.jsonl"]}}')
    for prompt in ("Mostrami il risultato di Atlas", "Come procede Atlas?", "A che punto è Atlas?", "Esito di Atlas?"):
        assert document_request(prompt)
    assert document_request("Stato di j-20261226T120000Z-abcdef")
    assert not document_request("Calcola il lavoro del gas fra due stati")
    monkeypatch.delenv("JARVISOS_DOCUMENT_ROOTS")
    assert not document_request("Quali lavori sono in corso?")


def test_progress_is_fresh_and_never_promotes_a_report(monkeypatch, tmp_path: Path):
    root = tmp_path / "reports"
    root.mkdir()
    f = root / "batch.jsonl"
    f.write_text('{"id":1}\n{"id":2}\n{"id":')
    reports = {"Analisi campioni": {"files": ["local/batch.jsonl", "local/final.md"],
                                      "progress": "local/batch.jsonl", "expected": 3}}
    monkeypatch.setenv("JARVISOS_WORK_REPORTS", json.dumps(reports))

    def observe():
        return work_results({"local": root}, {"work_items": []}, "campioni")["external_reports"][0]

    from app.modules.agents.hermes.work_results import _progress

    assert _progress('{"id":NaN}') == {"observed_records": 0, "partial": True}
    first = observe()
    assert first["process_state"] == "unknown"
    assert first["files"][0]["observed_records"] == 2 and first["files"][0]["partial"]
    assert not first["files"][1]["available"]
    f.write_text('{"id":1}\n{"id":2}\n{"id":3}\n')
    (root / "final.md").write_text("private body")
    second = observe()
    assert second["files"][0]["observed_records"] == 3 and not second["files"][0]["partial"]
    assert second["process_state"] == "unknown" and second["files"][1]["present"]
    assert "private body" not in str(second)


def test_scope_and_unsafe_outputs(monkeypatch, tmp_path: Path):
    initialize_database()
    root = Path(os.environ["RELAY_CONTINUITY_DIR"])
    root.mkdir(exist_ok=True)
    (root / "STOP").write_text("")
    monkeypatch.setenv("JARVISOS_WORK_REPORTS", "{}")
    rj = activity.relay_monitor.observe().rc.relay_jobs
    jid = "j-20261226T120000Z-abcdef"
    now = datetime.now(UTC).isoformat()
    (tmp_path / "report.md").write_text("secret body")
    (tmp_path / "shortcut.md").symlink_to(tmp_path / "report.md")
    rj.write_json_atomic(rj.job_path(jid, root), {
        "schema": rj.SCHEMA, "id": jid, "status": "succeeded", "label": "private title",
        "created_at": now, "ended_at": now, "outputs": [
            "reports/report.md", "reports/shortcut.md", "reports/../escape.md",
            "reports/password.md", str(tmp_path / "report.md"), "other/input.md"],
    })
    visible = "12345678-1234-abcd-1234-123456789abc"
    monkeypatch.setattr(activity.dynamic_jobs, "list_recent", lambda limit: [
        {"workspace_id": ws, "job_id": name, "status": "running", "created_at": now, "progress": 0.3}
        for ws, name in (("current", visible), ("another", "abcdefab-1234-abcd-1234-123456789abc"), ("current", "hidden"))])
    from app.modules.memory import research_jobs

    monkeypatch.setattr(research_jobs, "list_recent_for_activity", lambda limit: [
        {"workspace_id": ws, "job_id": name, "status": "completed", "created_at": now, "brief": {"k": 1}}
        for ws, name in (("current", "res-123456789abcdef0"), ("another", "res-abcdef0123456789"))])
    snapshot = activity.local_evidence("current")
    assert "research" not in snapshot["adesso"]["unavailable_sources"]
    result = work_results({"reports": tmp_path}, snapshot, "lavori")
    assert "hidden" not in str(result) and "private" not in str(result)
    assert str(tmp_path) not in str(result) and "password" not in str(result)
    items = {item["id"]: item for item in result["work_items"]}
    assert len(items) == 3
    assert items["res-123456789abcdef0"]["recorded_result"] == "research brief"
    assert items[visible]["progress_percent"] == 30
    assert items[jid]["state"] == "done"
    outputs = items[jid]["declared_outputs"]
    assert outputs[0]["present"] and all(not row.get("present") for row in outputs[1:])
    assert "outputs" not in str(activity._job_rows(datetime.now(UTC), {})[0].model_dump())


def test_producer_declaration_is_metadata_only(monkeypatch, tmp_path: Path):
    rj = activity.relay_monitor.observe().rc.relay_jobs
    monkeypatch.setattr(rj, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(rj, "ledger", lambda *a, **k: None)
    root = tmp_path / "control"
    params = dict(label="compute", authority="test", cwd=tmp_path, wall_hours=1, root=root,
                  spawn=lambda cmd: None, wait=0)
    for ref in ("../escape.md", "/tmp/file.json", "folder/../../file", "folder/.env"):
        with pytest.raises(ValueError):
            rj.start(["true"], outputs=[ref], **params)
    job = rj.start(["true"], outputs=["reports/result.json"], **params)
    assert rj.load(job["id"], root)["outputs"] == ["reports/result.json"]
    assert job["inputs"] == {} and not (tmp_path / "reports").exists()
