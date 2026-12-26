"""The live Design sheet retains scope, provenance, failures, and read-only tool parity."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.main import app
from app.modules.agents.hermes import broker_mcp, supervisor
from app.modules.agents.hermes.design_datasheet_tool import dispatch_design_datasheet_read_tool
from app.modules.ai.thread_service import _turn_tools
from app.modules.workspaces import design_datasheet as sheet
from app.modules.workspaces import design_requirements as req


@pytest.fixture
def design(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    initialize_storage(seed_default=True)
    with open_sqlite_connection() as connection:
        version = connection.execute("SELECT id, project_id FROM design_project_versions LIMIT 1").fetchone()
        project, version_id = version["project_id"], version["id"]
        parts = ["twin-a", "twin-b"]
        for component_id in parts:
            connection.execute("INSERT INTO design_components "
                               "(id, project_id, version_id, parent_id, name, revision, created_at, updated_at) "
                               "VALUES (?, ?, ?, NULL, 'Twin', 1, '2026-01-01', '2026-01-01')",
                               (component_id, project, version_id))
        connection.commit()
    return project, version_id, parts


def _quiet_sources(monkeypatch):
    monkeypatch.setattr(sheet.case_runs, "list_runs", lambda *_args, **_kw: [])
    monkeypatch.setattr(sheet, "_list_generic_cfd_runs_internal", lambda *_, **_kw: [])
    monkeypatch.setattr(sheet.design_components, "component_reduced_models", lambda *_: [])
    monkeypatch.setattr(sheet.draft, "latest_draft_id", lambda *_, **_kw: None)
    monkeypatch.setattr(sheet.fem_service, "list_runs", lambda *_, **_kw: [])


def test_scope_and_version_wide_ambiguous_evidence(design, monkeypatch):
    project, version, parts = design
    numbers = [req.DesignNumber(key="structure/Twin/stress", source="structure", where="Twin",
                                label="Stress", value=4, unit="MPa"),
               req.DesignNumber(key="flow/Twin/pressure", source="flow", where="Twin", label="Pressure",
                                value=2, unit="Pa", component_id=parts[0], stale=True)]
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: (numbers, ["Impianto"]))
    _quiet_sources(monkeypatch)
    data = sheet.get_datasheet(project, version).model_dump(mode="json")
    assert any(route.path.endswith("/{version_id}/datasheet") for route in app.routes)
    assert broker_mcp._DESIGN_DATASHEET_READ_TOOL in broker_mcp._TOOLS
    assert "mcp__jarvis__jarvis_design_datasheet_read" in supervisor.HERMES_TOOL_ALLOWLIST
    assert "mcp__jarvis__jarvis_design_datasheet_read" in _turn_tools("versions")
    assert [item["component"]["id"] for item in data["components"]] == parts
    assert data["version_numbers"][0]["key"] == "structure/Twin/stress"
    assert data["components"][0]["numbers"][0]["stale"] is True
    assert data["components"][1]["numbers"] == []
    assert "Impianto" in data["unreadable"]
    selected = sheet.get_datasheet(project, version, parts[1])
    assert selected.scope == "component" and len(selected.components) == 1
    assert selected.version_numbers[0].component_id is None
    with pytest.raises(HTTPException) as foreign:
        sheet.get_datasheet(project, version, "foreign")
    assert foreign.value.status_code == 404
    with pytest.raises(HTTPException):
        sheet.get_datasheet(project, "foreign")


def test_duplicate_name_requirement_preserves_verdict_and_governance_level(design, monkeypatch):
    from app.modules.workspaces import design_governance as gov

    project, version, parts = design
    number = req.DesignNumber(key="flow/Twin/pressure", source="flow", where="Twin",
                              label="Pressure", value=5, unit="Pa", component_id=parts[0],
                              source_id="run-a", stale=False)
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: ([number], []))
    _quiet_sources(monkeypatch)
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO requirements (id, workspace_id, statement, status, created_at, updated_at, "
            "criterion_rule_version, criterion_output_name, criterion_operator, criterion_expected_value, "
            "criterion_expected_unit) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("requirement-a", project, "Pressure limit", "active", "2026-01-01", "2026-01-01",
             req.RULE, number.key, "<=", "3", "Pa"))
        connection.commit()

    req_res = req.read_requirements(project, version)
    assert req_res.requirements[0].verdict == "violated"
    gov_res = gov.read_governance(project, version)
    assert gov_res.validation_level.level == "L1_screening"
    result = sheet.get_datasheet(project, version)
    check = result.version_requirements[0]
    assert check.verdict == "violated"
    assert check.component_id is None
    assert result.components[0].requirements == []
    assert result.governance.validation_level.level == "L1_screening"
    assert result.components[0].numbers[0].source_id == "run-a"


def test_newer_failure_and_ordering(design, monkeypatch):
    project, version, parts = design
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: ([], []))
    _quiet_sources(monkeypatch)
    runs = [{"run_id": "old", "finished_at": "2026-01-01", "measurement": {"status": "measured"}},
            {"run_id": "z", "finished_at": "2026-01-02", "measurement": {"status": "failed"}},
            {"run_id": "a", "finished_at": "2026-01-02", "measurement": {"status": "failed"}}]
    monkeypatch.setattr(sheet.case_runs, "list_runs", lambda *_args, **_kw: runs)
    body = sheet.get_datasheet(project, version, parts[0]).model_dump(mode="json")
    family = body["components"][0]["pipe_cfd"]
    assert family["latest_run"]["run_id"] == "z"
    assert family["latest_result"]["run_id"] == "old"
    assert sheet._ordered([{"run_id": "b"}, {"run_id": "a"}])[0]["run_id"] == "b"
    call = SimpleNamespace(arguments={"project_id": project, "version_id": version, "component_id": parts[0]})
    tool, error = dispatch_design_datasheet_read_tool(call, project, "unavailable")
    assert error == "unavailable" and tool is not None
    tool.pop("read_at")
    body.pop("read_at")
    assert tool == body
    assert dispatch_design_datasheet_read_tool(call, "foreign", "unavailable") == (None, "project_out_of_scope")


def test_other_result_families_and_unreadable_sources(design, monkeypatch):
    project, version, parts = design
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: ([], []))
    _quiet_sources(monkeypatch)
    monkeypatch.setattr(sheet, "_list_generic_cfd_runs_internal", lambda *_, **_kw: [
        {"run_id": "generic-good", "finished_at": "2026-01-01", "state": "finished",
         "observables": {"pressure_drop_pa": 3}, "residual_converged": False, "stale": True},
        {"run_id": "generic-failed", "finished_at": "2026-01-02", "state": "failed"},
    ])
    monkeypatch.setattr(sheet.fem_service, "list_runs", lambda *_, **_kw: [
        {"run_id": "fem-good", "created_at": "2026-01-01", "status": "completed", "verdict": "pass"},
        {"run_id": "fem-failed", "created_at": "2026-01-02", "status": "failed"},
    ])
    monkeypatch.setattr(sheet.fem_service, "get_run", lambda *_args, **_kw: {
        "run_id": "fem-good", "status": "completed", "verdict": "pass",
        "results": {"max_von_mises": {"value_mpa": 4}},
    })
    monkeypatch.setattr(sheet.draft, "latest_draft_id", lambda *_, **_kw: "draft-1")
    monkeypatch.setattr(sheet.draft, "draft_dir", lambda *_, **_kw: None)
    monkeypatch.setattr(sheet.draft, "list_runs", lambda *_, **_kw: [
        {"run_id": "process-good", "started_at": "2026-01-01", "status": "completed",
         "outcome": {"state": "converged"}},
        {"run_id": "process-failed", "started_at": "2026-01-02", "status": "failed"},
    ])
    monkeypatch.setattr(sheet.design_components, "component_reduced_models", lambda *_: [
        sheet.design_components.ReducedModelStatus(model_version_id="model-1", node="Body",
                                                    attached_at="2026-01-01", status="obsolete",
                                                    obsolete_reasons=["geometry changed"]),
    ])
    body = sheet.get_datasheet(project, version, parts[0]).model_dump(mode="json")
    assert body["process"]["latest_run"]["run_id"] == "process-failed"
    assert body["process"]["latest_result"]["run_id"] == "process-good"
    assert body["structural_fem"]["latest_result"]["run_id"] == "fem-good"
    component = body["components"][0]
    assert component["generic_cfd"]["latest_run"]["run_id"] == "generic-failed"
    assert component["generic_cfd"]["latest_result"]["residual_converged"] is False
    assert component["generic_cfd"]["latest_result"]["stale"] is True
    assert component["reduced_models"][0]["obsolete_reasons"] == ["geometry changed"]
    monkeypatch.setattr(sheet, "_list_generic_cfd_runs_internal", lambda *_, **_kw: (_ for _ in ()).throw(ValueError()))
    unreadable = sheet.get_datasheet(project, version, parts[0]).components[0]
    assert unreadable.generic_cfd.status == "unreadable"
    assert "generic_cfd" in unreadable.unreadable


def test_live_process_and_geometry_parameters_keep_source_identity(design, monkeypatch):
    project, version, parts = design
    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute("SELECT * FROM design_components WHERE id = ?", (parts[0],)).fetchone()
        component = sheet.design_components._read_component(connection, row).model_copy(update={
            "source_draft_id": "draft-a", "source_unit_id": "unit-a", "geometry_candidate_id": "candidate-a",
            "geometry_workspace_id": "geometry-workspace",
        })
        monkeypatch.setattr(sheet.draft, "projection", lambda *_, **_kw: {
            "objects": [{"id": "unit-a", "kind": "unit", "params": {
                "diameter": {"si": 0.03, "unit": "m"},
                "fallback_si": {"value": None, "si": 0.05, "unit": "m"},
                "unknown": {"unit": "K"}}}],
        })
        monkeypatch.setattr(sheet.design_components, "_attached_geometry_spec",
                            lambda *_: ({"spec_id": "digest-a", "bodies": []}, None))
        values, unreadable = sheet._parameters(connection, component, "process-workspace")
    assert unreadable == []
    assert values[0].value == 0.03 and values[0].unit == "m"
    assert values[0].source_id == "unit-a" and values[0].workspace_id == "process-workspace"
    assert values[0].source_draft_id == "draft-a"
    assert values[1].key == "fallback_si" and values[1].value == 0.05 and values[1].status == "available"
    assert values[1].source_draft_id == "draft-a"
    assert values[2].status == "missing" and values[2].value is None
    assert values[3].source_id == "candidate-a" and values[3].workspace_id == "geometry-workspace"


def test_run_owners_do_not_settle_records_in_datasheet_mode(tmp_path, monkeypatch):
    cfd_root = tmp_path / "cfd"
    pipe = cfd_root / "pipe" / "run.json"
    pipe.parent.mkdir(parents=True)
    pipe.write_text(json.dumps({"run_id": "pipe", "state": "running", "kind": "pipe", "queued_at": "2026-01-01"}))
    monkeypatch.setattr(sheet.case_runs, "_component_dir", lambda *_: cfd_root)
    before_pipe = pipe.read_bytes()
    assert sheet.case_runs._records("workspace", "part", settle=False)[0]["state"] == "running"
    assert pipe.read_bytes() == before_pipe
    corrupt_pipe = cfd_root / "broken" / "run.json"
    corrupt_pipe.parent.mkdir()
    corrupt_pipe.write_text("{")
    with pytest.raises(sheet.case_runs.CaseRunError):
        sheet.case_runs._records("workspace", "part", settle=False)

    fem_root = tmp_path / "fem"
    fem = fem_root / "runs" / "femrun_aaaaaaaaaaaa" / "run.json"
    fem.parent.mkdir(parents=True)
    fem.write_text(json.dumps({"run_id": "femrun_aaaaaaaaaaaa", "status": "running", "created_at": "2026-01-01"}))
    monkeypatch.setattr(sheet.fem_service, "_root", lambda *_: fem_root)
    before_fem = fem.read_bytes()
    assert sheet.fem_service.list_runs("workspace", settle=False)[0]["status"] == "running"
    assert fem.read_bytes() == before_fem
    corrupt_fem = fem_root / "runs" / "femrun_bbbbbbbbbbbb" / "run.json"
    corrupt_fem.parent.mkdir()
    corrupt_fem.write_text("{")
    with pytest.raises(sheet.FemExecutionError):
        sheet.fem_service.list_runs("workspace", settle=False)


def test_queued_order_and_uncapped_older_result(design, monkeypatch):
    project, version, parts = design
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: ([], []))
    _quiet_sources(monkeypatch)
    runs = [{"run_id": "old", "queued_at": "2025", "finished_at": "2026-01-01",
             "measurement": {"status": "measured"}}]
    runs += [{"run_id": str(i), "queued_at": f"2026-02-{i:02}", "measurement": {"status": "failed"}}
             for i in range(1, 23)]
    def read(*_args, limit=20, **_kwargs):
        return sorted(runs, key=lambda row: row["queued_at"], reverse=True)[:limit]
    monkeypatch.setattr(sheet.case_runs, "list_runs", read)
    family = sheet.read_datasheet(project, version, parts[0]).components[0].pipe_cfd
    assert family.latest_run["run_id"] == "22"
    assert family.latest_result["run_id"] == "old"


def test_owner_provenance_unknown_convergence_and_desktop_dispatch(design, monkeypatch):
    from app.modules.agents.hermes import desktop_mcp

    project, version, parts = design
    number = req.DesignNumber(key="flow/Twin/pressure", source="flow", where="Twin", label="Pressure",
                              value=2, unit="Pa", component_id=parts[0], source_id="actual-run",
                              caution="residui non a convergenza")
    monkeypatch.setattr(req, "collect_numbers", lambda *_, **_kw: ([number], []))
    _quiet_sources(monkeypatch)
    monkeypatch.setattr(desktop_mcp, "_WORKSPACE", project)
    result, ok = desktop_mcp.call_tool("jarvis_design_datasheet_read", {"project_id": project, "version_id": version})
    assert ok
    value = result["components"][0]["numbers"][0]
    assert value["source_id"] == "actual-run" and value["converged"] is None and not value["reasons"]
    result, ok = desktop_mcp.call_tool("jarvis_design_datasheet_read", {"project_id": "foreign", "version_id": version})
    assert not ok and result["error"] == "project_out_of_scope"


def test_process_value_keeps_draft_and_run_identity(design):
    project, version, _ = design
    number = req.DesignNumber(key="process/unit/P/power", source="process", where="P",
                              label="Power", value=5, unit="W", source_id="run-a",
                              source_draft_id="draft-a")
    value = sheet._value(number, project, version, "workspace")
    assert value.source_id == "run-a" and value.source_draft_id == "draft-a"


def test_missing_residual_flag_stays_unknown(design, monkeypatch):
    project, version, parts = design
    monkeypatch.setattr(req.case_runs, "list_runs", lambda *_, **_kw: [
        {"run_id": "pipe-a", "measurement": {"status": "measured", "wall_shear_pa": 2}}])
    monkeypatch.setattr(req.case_runs, "read_run_contract", lambda *_, **_kw: (_ for _ in ()).throw(
        req.case_runs.CaseRunError("unavailable", "unavailable")))
    with open_sqlite_connection(read_only=True) as connection:
        numbers = req._flow_numbers(connection, project, [{"id": parts[0], "name": "Twin"}], settle=False)
    assert len(numbers) == 1
    assert numbers[0].source_id == "pipe-a"
    assert numbers[0].converged is None and numbers[0].caution is None
    assert sheet._value(numbers[0], project, version, project).converged is None


def test_aggregation_and_desktop_reads_do_not_change_data_root(design, monkeypatch):
    import os
    from pathlib import Path

    from app.modules.agents.hermes import desktop_mcp
    from app.modules.process_stack import draft as process_draft

    project, version, parts = design
    root = Path(get_settings().data_root)
    created = process_draft.create_draft(project, "Main")
    draft_id = created["draft_id"]
    process_draft.patch(project, draft_id, created["revision"], [
        process_draft.AddUnit(op="add_unit", id="unit-1", type="Heater", tag="H-1", x=0, y=0),
        process_draft.SetUnitParams(op="set_unit_params", unit="unit-1",
                                    values={"outlet_temperature": process_draft.DraftQuantity(value=310, unit="K")}),
    ])
    run_dir = root / "workspaces" / project / "process" / "drafts" / draft_id / "runs" / "run-1"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "run-1", "action": "run", "draft_revision": process_draft.projection(project, draft_id)["revision"],
        "status": "completed", "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:01:00Z",
        "outcome": {"state": "converged", "results_available": False},
    }))
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO design_component_units (component_id, version_id, draft_id, unit_id) VALUES (?, ?, ?, ?)",
            (parts[0], version, draft_id, "unit-1"),
        )
        connection.commit()

    wal_sidecars = {"jarvisos.db-shm", "jarvisos.db-wal"}

    def snapshot():
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file() and str(path.relative_to(root)) not in wal_sidecars
        }

    monkeypatch.setattr(desktop_mcp, "_WORKSPACE", project)
    db_path = root / "jarvisos.db"
    before = snapshot()
    os.chmod(db_path, 0o444)
    try:
        response = sheet.get_datasheet(project, version)
        assert response.project_id == project
        assert response.unreadable == []
        assert response.process.status == "available"
        assert "process_unit" not in response.components[0].unreadable
        assert response.components[0].parameters[0].key == "outlet_temperature"
        assert response.components[0].parameters[0].value == 310
        assert response.components[0].parameters[0].source_draft_id == draft_id
        result, ok = desktop_mcp.call_tool("jarvis_design_datasheet_read", {"project_id": project, "version_id": version})
        assert ok and result["project_id"] == project
        assert snapshot() == before
        # SQLite mode=ro on a WAL-mode database may create -shm and a 0-byte -wal without writing frames.
        wal = root / "jarvisos.db-wal"
        assert not wal.exists() or wal.read_bytes() == b""
    finally:
        os.chmod(db_path, 0o644)


def test_hermes_surface_grant_scoping_for_design_datasheet():
    from types import SimpleNamespace

    from app.modules.ai.thread_service import _install_surface_grants
    from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef

    for surface, route_id, question, expected in (
        ("none", None, "hello", False),
        ("process", "design-process", "check flowsheet", False),
        ("bluecad", "design-bluecad", "check tube", False),
        ("versions", "design-versions", "compare variants", True),
        ("none", "design-project", "hello", True),
        ("process", "design-process", "show the scheda tecnica", True),
        ("none", None, "read the engineering datasheet", True),
    ):
        worker = SimpleNamespace(live_grants={})
        brief = SurfaceBrief(surface=surface, route_id=route_id or "none", workspace_id="ws-510",
                             summary="test", text="test", digest="sha256:" + "a" * 64)
        ref = SurfaceRef(route_id=route_id) if route_id else None
        _install_surface_grants(worker, "ws-510", "thread-510", ref, brief, question=question)
        caps = {grant.capability_id for grant in worker.live_grants.values()}
        assert ("jarvis.design_datasheet_read" in caps) is expected
