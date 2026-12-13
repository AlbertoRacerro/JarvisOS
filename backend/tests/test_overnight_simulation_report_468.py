"""Offline tests for Spec 468: Overnight simulation report."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.core.paths import build_paths
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.coding import simulation_reports
from app.modules.process_stack import draft
from app.modules.workspaces import service as workspace_service
from app.modules.workspaces.models import WorkspaceCreate


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def _make_cfd_run(
    ws: str,
    comp_id: str,
    run_id: str,
    *,
    state: str = "finished",
    queued_at: str = "2026-12-01T10:00:00Z",
    finished_at: str | None = "2026-12-01T10:30:00Z",
    with_contract: bool = True,
    measurement: dict[str, Any] | None = None,
    events_lines: list[dict[str, Any]] | None = None,
    events_truncated: bool = False,
    message: str | None = None,
) -> None:
    run_dir = build_paths().workspaces_dir / ws / "design_cfd_runs" / comp_id / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if with_contract:
        _write_json(
            run_dir / "contract.json",
            {
                "contract_version": "cfd_pipe_study_v1",
                "domain": {
                    "source_part_id": "part-1",
                    "geometry_digest": f"sha256:{'0' * 64}",
                    "inner_diameter_m": 0.02,
                    "length_m": 2.0,
                },
                "fluid": {"name": "water_20C", "density_kg_m3": 998.2, "dynamic_viscosity_pa_s": 1.002e-3},
                "inlet": {"mean_velocity_m_s": 0.025},
                "outlet_pressure_pa": 0.0,
                "regime": "laminar",
                "wall_treatment": "resolved",
                "mesh_level": 1,
                "solver": {"max_iterations": 2000, "residual_target": 1e-6, "wall_time_limit_s": 1800},
            },
        )
    record: dict[str, Any] = {
        "run_id": run_id,
        "component_id": comp_id,
        "regime": "laminar",
        "state": state,
        "processors": 2,
        "source": "user",
        "queued_at": queued_at,
        "started_at": queued_at,
        "contract_digest": "sha256:contract123",
        "template_digest": "sha256:tpl123",
        "geometry_digest": "sha256:geom123",
        "qualifies_publication": False,
        "residual_converged": state == "finished",
        "iterations": 120 if state == "finished" else 0,
        "mesh_status": "meshed" if state == "finished" else None,
        "solver_status": "converged" if state == "finished" else None,
        "events": len(events_lines or []),
        "events_truncated": events_truncated,
    }
    if finished_at is not None and state in {"finished", "failed", "stopped", "interrupted"}:
        record["finished_at"] = finished_at
    if measurement is not None:
        record["measurement"] = measurement
    if message is not None:
        record["message"] = message
    _write_json(run_dir / "run.json", record)
    if events_lines is not None:
        (run_dir / "events.jsonl").write_text(
            "".join(json.dumps(ev) + "\n" for ev in events_lines),
            encoding="utf-8",
        )


def _make_steady_solve(
    ws: str,
    draft_id: str,
    run_id: str,
    *,
    state: str = "finished",
    status: str | None = "converged",
    started_at: str = "2026-12-01T11:00:00Z",
    finished_at: str | None = "2026-12-01T11:20:00Z",
    with_run_result: bool = True,
    solver: dict[str, Any] | None = None,
    message: str | None = None,
    events_truncated: bool = False,
) -> None:
    draft_dir = build_paths().workspaces_dir / ws / "process" / "drafts" / draft_id
    run_dir = draft_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    solve_rec: dict[str, Any] = {
        "run_id": run_id,
        "draft_id": draft_id,
        "draft_revision": "rev-1",
        "state": state,
        "started_at": started_at,
        "iterations_observable": True,
        "solver": solver if solver is not None else {"max_iterations": 50, "tolerance": 1e-6},
        "events": 2,
        "events_truncated": events_truncated,
    }
    if status is not None:
        solve_rec["status"] = status
    if finished_at is not None and state in {"finished", "failed", "interrupted"}:
        solve_rec["finished_at"] = finished_at
    if message is not None:
        solve_rec["message"] = message
    _write_json(run_dir / "solve.json", solve_rec)
    _write_json(
        run_dir / "events.jsonl" if False else run_dir / "dummy.json",
        {},
    )
    (run_dir / "events.jsonl").write_text(
        json.dumps({"seq": 1, "iteration": 1, "max_normalized_residual": 0.1}) + "\n"
        + json.dumps({"seq": 2, "iteration": 2, "max_normalized_residual": 1e-7}) + "\n",
        encoding="utf-8",
    )
    if with_run_result:
        _write_json(
            run_dir / "run.json",
            {
                "run_id": run_id,
                "action": "run",
                "status": status or "converged",
                "streams": {"S1": {}, "S2": {}},
                "units": {"U1": {}},
                "mixed_solve": {
                    "method": "wegstein",
                    "reason": "converged",
                    "results_label": "current",
                    "history": [
                        {"iteration": 1, "max_normalized_residual": 0.1},
                        {"iteration": 2, "max_normalized_residual": 1e-7},
                    ],
                },
            },
        )


def _make_dynamic_job(
    ws: str,
    draft_id: str,
    job_id: str,
    *,
    status: str = "succeeded",
    created_at: str = "2026-12-01T12:00:00Z",
    finished_at: str | None = "2026-12-01T12:45:00Z",
    error: dict[str, Any] | None = None,
    with_artifacts: bool = True,
    corrupt_manifest: bool = False,
) -> None:
    job_dir = build_paths().data_root / "process_dynamic" / ws / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "job_id": job_id,
        "workspace_id": ws,
        "draft_id": draft_id,
        "scenario_id": "scen-overnight",
        "status": status,
        "progress": 1.0 if status == "succeeded" else 0.4,
        "created_at": created_at,
        "started_at": created_at,
        "snapshot_digest": "sha256:snap123",
        "identity": {
            "workspace_id": ws,
            "draft_id": draft_id,
            "draft_revision": "rev-2",
            "snapshot_digest": "sha256:snap123",
        },
    }
    if finished_at is not None and status in {"succeeded", "failed", "cancelled"}:
        record["finished_at"] = finished_at
    if error is not None:
        record["error"] = error
    if with_artifacts:
        npz_path = job_dir / "series.npz"
        np.savez_compressed(npz_path, t_s=np.array([0.0, 10.0], dtype=np.float64))
        manifest_path = job_dir / "manifest.json"
        _write_json(manifest_path, {"duration_s": 10.0, "solver": "rk45"})
        manifest_sha = "sha256_wrong" if corrupt_manifest else hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        record["artifacts"] = {
            "series_sha256": hashlib.sha256(npz_path.read_bytes()).hexdigest(),
            "manifest_sha256": manifest_sha,
            "rows": 2,
        }
    _write_json(job_dir / "job.json", record)


@pytest.fixture(autouse=True)
def _init_db() -> None:
    initialize_database()


def _create_ws(name: str) -> str:
    return workspace_service.create_workspace(WorkspaceCreate(name=name, slug=name.lower().replace(" ", "-"))).id


def test_all_three_run_types_states_and_honest_missing_fields() -> None:
    ws = _create_ws("WS Alpha")
    # 1. CFD finished (measured) + CFD unmeasured + CFD active + CFD interrupted
    cfd_ok = "a" * 32
    cfd_unmeas = "b" * 32
    cfd_run = "c" * 32
    cfd_int = "d" * 32

    _make_cfd_run(
        ws,
        "comp-1",
        cfd_ok,
        state="finished",
        measurement={
            "status": "measured",
            "pressure_gradient_pa_m": 12.5,
            "wall_shear_pa": 0.0625,
            "wall_shear_method": "developed_pipe_force_balance",
            "reynolds": 500.0,
            "cells": 4000,
            "mesh_level": "medium",
            "tool_versions": {"openfoam_simplefoam": "v2312"},
        },
        events_lines=[{"seq": 1, "kind": "log", "stream": "stdout", "line": "Converged in 120 iterations"}],
    )
    _make_cfd_run(
        ws,
        "comp-1",
        cfd_unmeas,
        state="finished",
        with_contract=False,
        measurement={"status": "unmeasured", "reason": "probe files missing"},
        events_lines=[{"seq": 1, "kind": "log", "stream": "stderr", "line": "Warning: api_key=supersecret /home/user/case"}],
        events_truncated=True,
    )
    _make_cfd_run(ws, "comp-1", cfd_run, state="running", finished_at=None)
    # Note: because cfd_run is not in case_runs._active, _settled marks it interrupted on read!
    # Keep a genuine active run in case_runs._active to verify running stays running:
    import threading
    case_runs._active[cfd_int] = threading.Event()
    try:
        _make_cfd_run(ws, "comp-1", cfd_int, state="running", finished_at=None)

        # 2. Process steady: finished converged, failed, missing run.json
        draft_id = draft.create_draft(ws, "Bozza Alpha")["draft_id"]
        st_ok = "1" * 32
        st_fail = "2" * 32
        _make_steady_solve(ws, draft_id, st_ok, state="finished", status="converged")
        _make_steady_solve(
            ws,
            draft_id,
            st_fail,
            state="failed",
            status="runtime_failed",
            with_run_result=False,
            message="Solver crashed at /opt/secret/path token=abc123",
        )

        # 3. Process dynamic: succeeded, JOB_INTERRUPTED_BY_RESTART, corrupt artifact, cancelled
        dyn_ok = "dyn-ok-1"
        dyn_int = "dyn-int-1"
        dyn_corrupt = "dyn-corrupt-1"
        dyn_stop = "dyn-stop-1"
        _make_dynamic_job(ws, draft_id, dyn_ok, status="succeeded")
        _make_dynamic_job(
            ws,
            draft_id,
            dyn_int,
            status="failed",
            with_artifacts=False,
            error={"code": "JOB_INTERRUPTED_BY_RESTART", "message": "Dynamic run was interrupted by process restart"},
        )
        _make_dynamic_job(ws, draft_id, dyn_corrupt, status="succeeded", corrupt_manifest=True)
        _make_dynamic_job(ws, draft_id, dyn_stop, status="cancelled", with_artifacts=False)

        listing = simulation_reports.list_reports(ws, limit=50)
        assert listing.total == 10

        # Active run stays visibly running
        active_rep = simulation_reports.get_report(ws, "cfd_pipe", cfd_int)
        assert active_rep.is_running is True
        assert active_rep.state == "running"
        assert active_rep.outputs_status == "missing"

        # Settled CFD run without _active is truthfully interrupted
        settled_int = simulation_reports.get_report(ws, "cfd_pipe", cfd_run)
        assert settled_int.state == "interrupted"
        assert settled_int.is_running is False
        assert settled_int.outputs_status == "missing"

        # CFD finished measured
        rep_cfd_ok = simulation_reports.get_report(ws, "cfd_pipe", cfd_ok)
        assert rep_cfd_ok.state == "finished"
        assert rep_cfd_ok.inputs_status == "available"
        assert rep_cfd_ok.inputs["inner_diameter_m"] == 0.02
        assert rep_cfd_ok.outputs["pressure_gradient_pa_m"] == 12.5
        assert "dP/dx=12.5 Pa/m" in rep_cfd_ok.summary
        assert rep_cfd_ok.logs.status == "available"
        assert any(link.kind == "field" for link in rep_cfd_ok.links)

        # CFD unmeasured + missing contract + truncated & scrubbed log
        rep_unmeas = simulation_reports.get_report(ws, "cfd_pipe", cfd_unmeas)
        assert rep_unmeas.inputs_status == "missing"
        assert rep_unmeas.outputs_status == "missing"
        assert "pressure_gradient_pa_m" not in rep_unmeas.outputs  # never turns absent measurement into 0
        assert rep_unmeas.logs.status == "truncated"
        assert "supersecret" not in "\n".join(rep_unmeas.logs.tail_lines)
        assert "/home/user/case" not in "\n".join(rep_unmeas.logs.tail_lines)

        # Process steady failed: scrubbed error, no fabricated result
        rep_st_fail = simulation_reports.get_report(ws, "process_steady", st_fail)
        assert rep_st_fail.state == "failed"
        assert rep_st_fail.outputs_status == "missing"
        assert rep_st_fail.error is not None
        assert "abc123" not in rep_st_fail.error
        assert "/opt/secret/path" not in rep_st_fail.error

        # Process dynamic JOB_INTERRUPTED_BY_RESTART explained as interruption
        rep_dyn_int = simulation_reports.get_report(ws, "process_dynamic", dyn_int)
        assert rep_dyn_int.owner_state == "failed"
        assert rep_dyn_int.state == "interrupted"
        assert rep_dyn_int.explanation is not None
        assert "JOB_INTERRUPTED_BY_RESTART" in rep_dyn_int.explanation
        assert rep_dyn_int.logs.status == "inapplicable"

        # Process dynamic corrupt manifest is rejected via digest verification
        rep_dyn_corrupt = simulation_reports.get_report(ws, "process_dynamic", dyn_corrupt)
        assert rep_dyn_corrupt.outputs_status == "unreadable"
        assert rep_dyn_corrupt.validity_status == "invalid"

        # Process dynamic cancelled is stopped
        rep_dyn_stop = simulation_reports.get_report(ws, "process_dynamic", dyn_stop)
        assert rep_dyn_stop.state == "stopped"
    finally:
        case_runs._active.pop(cfd_int, None)


def test_cross_workspace_isolation() -> None:
    ws_one = _create_ws("WS One")
    ws_two = _create_ws("WS Two")
    run_id = "e" * 32
    _make_cfd_run(ws_one, "comp-1", run_id, state="finished")

    list_two = simulation_reports.list_reports(ws_two)
    assert list_two.total == 0

    with pytest.raises(simulation_reports.SimulationReportError) as exc_info:
        simulation_reports.get_report(ws_two, "cfd_pipe", run_id)
    assert exc_info.value.status == 404


def test_notice_lifecycle_idempotence_ack_and_beyond_24h() -> None:
    ws = _create_ws("WS Notices")
    old_time = (datetime.now(UTC) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_end = (datetime.now(UTC) - timedelta(hours=47)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = "f" * 32
    _make_cfd_run(ws, "comp-1", run_id, state="finished", queued_at=old_time, finished_at=old_end)

    # First poll: 1 notice, report reachable even though > 24h old
    r1 = simulation_reports.list_reports(ws)
    assert r1.total == 1
    assert r1.unacknowledged_count == 1
    assert len(r1.unacknowledged_notices) == 1

    # Repeated polling is idempotent: still 1 notice, no duplicates
    r2 = simulation_reports.list_reports(ws)
    assert r2.unacknowledged_count == 1
    assert len(r2.unacknowledged_notices) == 1

    # Acknowledge notice: count drops to 0, report is NOT deleted
    ack = simulation_reports.acknowledge_notices(ws)
    assert ack.acknowledged_count == 1
    assert ack.unacknowledged_count == 0

    # Idempotent re-ack
    ack2 = simulation_reports.acknowledge_notices(ws)
    assert ack2.acknowledged_count == 0
    assert ack2.unacknowledged_count == 0

    # Report remains reachable and unacknowledged_count stays 0 across subsequent reads
    r3 = simulation_reports.list_reports(ws)
    assert r3.total == 1
    assert r3.unacknowledged_count == 0
    assert r3.items[0].acknowledged is True


def test_pagination_beyond_owner_and_activity_caps() -> None:
    ws = _create_ws("WS Many")
    draft_id = draft.create_draft(ws, "Bozza Many")["draft_id"]
    # 25 CFD runs + 25 Process steady runs + 10 Process dynamic runs = 60 runs total (>20 per owner, >50 total)
    for i in range(25):
        _make_cfd_run(
            ws,
            "comp-1",
            f"{i:032x}",
            state="finished",
            queued_at=f"2026-12-01T10:{i:02d}:00Z",
            finished_at=f"2026-12-01T10:{i:02d}:30Z",
        )
        _make_steady_solve(
            ws,
            draft_id,
            f"{(100 + i):032x}",
            state="finished",
            started_at=f"2026-12-01T11:{i:02d}:00Z",
            finished_at=f"2026-12-01T11:{i:02d}:30Z",
        )
    for i in range(10):
        _make_dynamic_job(
            ws,
            draft_id,
            f"dyn-{i:03d}",
            status="succeeded",
            created_at=f"2026-12-01T12:{i:02d}:00Z",
            finished_at=f"2026-12-01T12:{i:02d}:30Z",
        )

    p1 = simulation_reports.list_reports(ws, limit=20, offset=0)
    p2 = simulation_reports.list_reports(ws, limit=20, offset=20)
    p3 = simulation_reports.list_reports(ws, limit=20, offset=40)
    assert p1.total == 60
    assert len(p1.items) == 20 and p1.has_more is True
    assert len(p2.items) == 20 and p2.has_more is True
    assert len(p3.items) == 20 and p3.has_more is False
    all_keys = {item.key for page in (p1, p2, p3) for item in page.items}
    assert len(all_keys) == 60


def test_http_routes_and_zero_ai_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _create_ws("WS HTTP")
    run_id = "9" * 32
    _make_cfd_run(ws, "comp-1", run_id, state="finished")

    # Verify zero AI/provider calls
    def forbid_ai(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Report creation must never invoke AI tasks")

    monkeypatch.setattr("app.modules.ai.execution.run_ai_task", forbid_ai)

    client = TestClient(app)
    res_list = client.get(f"/api/coding/simulation-reports?workspace_id={ws}")
    assert res_list.status_code == 200
    body = res_list.json()
    assert body["total"] == 1
    assert body["unacknowledged_count"] == 1

    res_detail = client.get(f"/api/coding/simulation-reports/{ws}/cfd_pipe/{run_id}")
    assert res_detail.status_code == 200
    assert res_detail.json()["state"] == "finished"

    res_ack = client.post(f"/api/coding/simulation-reports/{ws}/acknowledge", json={})
    assert res_ack.status_code == 200
    assert res_ack.json()["acknowledged_count"] == 1

    res_missing = client.get(f"/api/coding/simulation-reports/{ws}/cfd_pipe/{'0' * 32}")
    assert res_missing.status_code == 404
