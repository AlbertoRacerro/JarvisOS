"""Offline tests for Spec 402 — RUNTIME-ESTIMATOR-1."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import create_app
from app.modules.engineering.runtime_estimator import (
    RuntimeSample,
    collect_samples,
    estimate_runtime,
    fit_and_predict,
    format_duration,
    scheduling_hint,
)
from app.modules.workspaces.service import create_workspace, default_workspace_payload


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    data_root = tmp_path / "jarvis_data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    initialize_database()
    ws = create_workspace(default_workspace_payload())
    return {"data_root": data_root, "workspace_id": ws.id}


def test_format_duration_and_scheduling_hint() -> None:
    assert format_duration(0.25) == "< 1 s"
    assert format_duration(42.0) == "~42 s"
    assert format_duration(89.4) == "~89 s"
    assert format_duration(150.0) == "~2.5 min"
    assert format_duration(5399.0) == "~90.0 min"
    assert format_duration(5400.0) == "~1.5 h"
    assert format_duration(7560.0) == "~2.1 h"

    assert scheduling_hint(0.5) == "interactive"
    assert scheduling_hint(60.0) == "interactive"
    assert scheduling_hint(60.1) == "short_background"
    assert scheduling_hint(900.0) == "short_background"
    assert scheduling_hint(900.1) == "overnight"


def test_fit_and_predict_power_law_scaling() -> None:
    # t = 0.001 * N^1.5 for N = 1000, 4000, 16000, 64000
    sizes = [1000, 4000, 16000, 64000]
    samples = [
        RuntimeSample(
            duration_s=0.001 * (n ** 1.5),
            size=float(n),
            solver_kind="cfd",
            physics_key="laminar",
            run_id=f"run-{i}",
        )
        for i, n in enumerate(sizes)
    ]

    in_range = fit_and_predict(samples, target_size=25000)
    exact_25k = 0.001 * (25000 ** 1.5)
    assert in_range["status"] == "ok"
    assert in_range["method"] == "power_law_scaling"
    assert abs(in_range["exponent"] - 1.5) <= 0.05
    assert abs(in_range["estimated_seconds"] - exact_25k) / exact_25k <= 0.05
    assert in_range["extrapolated"] is False
    assert in_range["low_seconds"] < in_range["estimated_seconds"] < in_range["high_seconds"]
    assert in_range["scheduling_hint"] == "overnight"
    assert "power-law scaling" in in_range["message"]

    extrap = fit_and_predict(samples, target_size=200000)
    assert extrap["status"] == "ok"
    assert extrap["method"] == "power_law_scaling"
    assert extrap["extrapolated"] is True
    assert "extrapolated beyond observed sizes" in extrap["message"]


def test_fit_and_predict_exponent_clamping_and_spread_cap() -> None:
    # Steep growth t ~ N^5 -> exponent clamped to 3.0 and intercept recomputed
    steep_samples = [
        RuntimeSample(duration_s=1.0, size=10.0, solver_kind="cfd", physics_key="laminar", run_id="r1"),
        RuntimeSample(duration_s=32.0, size=20.0, solver_kind="cfd", physics_key="laminar", run_id="r2"),
        RuntimeSample(duration_s=1024.0, size=40.0, solver_kind="cfd", physics_key="laminar", run_id="r3"),
    ]
    res_steep = fit_and_predict(steep_samples, target_size=20.0)
    assert res_steep["exponent"] == 3.0
    mean_log_x = sum(math.log(s.size) for s in steep_samples if s.size) / 3.0
    mean_log_y = sum(math.log(s.duration_s) for s in steep_samples) / 3.0
    expected_a = mean_log_y - 3.0 * mean_log_x
    assert math.isclose(res_steep["estimated_seconds"], math.exp(expected_a + 3.0 * math.log(20.0)), rel_tol=1e-4)

    # Flat/negative slope -> exponent clamped to 0.2
    flat_samples = [
        RuntimeSample(duration_s=100.0, size=10.0, solver_kind="cfd", physics_key="laminar", run_id="r1"),
        RuntimeSample(duration_s=10.0, size=100.0, solver_kind="cfd", physics_key="laminar", run_id="r2"),
        RuntimeSample(duration_s=1.0, size=1000.0, solver_kind="cfd", physics_key="laminar", run_id="r3"),
    ]
    res_flat = fit_and_predict(flat_samples, target_size=100.0)
    assert res_flat["exponent"] == 0.2
    # High residual triggers spread cap at 5.0
    assert math.isclose(res_flat["high_seconds"] / res_flat["estimated_seconds"], 5.0, rel_tol=1e-3)


def test_fit_and_predict_linear_median_and_insufficient() -> None:
    # 1-2 sized samples -> linear_scaling
    one_sample = [RuntimeSample(duration_s=20.0, size=1000.0, solver_kind="dynamic", physics_key="prescribed_off", run_id="d1")]
    res_one = fit_and_predict(one_sample, target_size=3000.0)
    assert res_one["method"] == "linear_scaling"
    assert math.isclose(res_one["estimated_seconds"], 60.0, rel_tol=1e-4)
    assert res_one["extrapolated"] is True
    assert res_one["scheduling_hint"] == "interactive"

    two_samples = [
        RuntimeSample(duration_s=20.0, size=1000.0, solver_kind="dynamic", physics_key="prescribed_off", run_id="d1"),
        RuntimeSample(duration_s=60.0, size=2000.0, solver_kind="dynamic", physics_key="prescribed_off", run_id="d2"),
    ]
    res_two = fit_and_predict(two_samples, target_size=1500.0)
    assert res_two["method"] == "linear_scaling"
    assert math.isclose(res_two["estimated_seconds"], 37.5, rel_tol=1e-4)
    assert res_two["extrapolated"] is False

    # Same size >= 3 samples (only 1 distinct size) -> falls back to linear_scaling
    same_size = [
        RuntimeSample(duration_s=10.0, size=500.0, solver_kind="fem", physics_key="static", run_id="f1"),
        RuntimeSample(duration_s=20.0, size=500.0, solver_kind="fem", physics_key="static", run_id="f2"),
        RuntimeSample(duration_s=30.0, size=500.0, solver_kind="fem", physics_key="static", run_id="f3"),
    ]
    res_same = fit_and_predict(same_size, target_size=1000.0)
    assert res_same["method"] == "linear_scaling"
    assert math.isclose(res_same["estimated_seconds"], 40.0, rel_tol=1e-4)

    # Unsized samples -> median
    unsized = [
        RuntimeSample(duration_s=100.0, size=None, solver_kind="runner", physics_key="calc", run_id="u1"),
        RuntimeSample(duration_s=200.0, size=None, solver_kind="runner", physics_key="calc", run_id="u2"),
        RuntimeSample(duration_s=400.0, size=None, solver_kind="runner", physics_key="calc", run_id="u3"),
    ]
    res_med = fit_and_predict(unsized, target_size=5000.0)
    assert res_med["method"] == "median"
    assert math.isclose(res_med["estimated_seconds"], 200.0, rel_tol=1e-4)
    assert res_med["low_seconds"] == 150.0
    assert res_med["high_seconds"] == 300.0
    assert res_med["scheduling_hint"] == "short_background"

    # Single unsized sample -> +/- 20% band
    res_single_med = fit_and_predict(unsized[:1])
    assert res_single_med["method"] == "median"
    assert res_single_med["low_seconds"] == 80.0
    assert res_single_med["high_seconds"] == 120.0

    # 0 valid samples (including filtering non-positive/NaN durations) -> insufficient_data
    invalid_only = [
        RuntimeSample(duration_s=0.0, size=100.0, solver_kind="cfd", physics_key="laminar", run_id="bad1"),
        RuntimeSample(duration_s=-5.0, size=100.0, solver_kind="cfd", physics_key="laminar", run_id="bad2"),
        RuntimeSample(duration_s=float("nan"), size=100.0, solver_kind="cfd", physics_key="laminar", run_id="bad3"),
    ]
    empty_res = fit_and_predict(invalid_only, target_size=100.0)
    assert empty_res["status"] == "insufficient_data"
    assert empty_res["sample_count"] == 0
    assert empty_res["method"] == "none"
    assert empty_res["estimated_seconds"] is None
    assert empty_res["message"] == "No completed past runs for this solver/physics yet"


def _write_cfd_run(
    base_dir: Path,
    run_id: str,
    *,
    state: str,
    regime: str,
    duration_s: float,
    cells: int | None = None,
    contract_mesh_cells: int | None = None,
) -> None:
    run_dir = base_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    t0 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=duration_s)
    payload: dict[str, Any] = {
        "run_id": run_id,
        "state": state,
        "regime": regime,
        "started_at": t0.isoformat().replace("+00:00", "Z"),
        "finished_at": t1.isoformat().replace("+00:00", "Z"),
    }
    if cells is not None:
        payload["measurement"] = {"status": "measured", "cells": cells}
    if contract_mesh_cells is not None:
        payload["contract"] = {"mesh": {"cell_count": contract_mesh_cells}}
    (run_dir / "run.json").write_text(json.dumps(payload), encoding="utf-8")


def test_collect_samples_cfd_and_dynamic(isolated_env: dict[str, Any]) -> None:
    ws_id = isolated_env["workspace_id"]
    paths = build_paths()

    # CFD runs across design_cfd_runs and cfd_runs; ignore failed/running/non-positive
    cfd_comp = paths.workspaces_dir / ws_id / "design_cfd_runs" / "comp-a"
    _write_cfd_run(cfd_comp, "cfd-ok-1", state="finished", regime="laminar", duration_s=12.0, cells=1000)
    _write_cfd_run(cfd_comp, "cfd-ok-2", state="finished", regime="turbulent_rans", duration_s=45.0, contract_mesh_cells=5000)
    _write_cfd_run(cfd_comp, "cfd-fail", state="failed", regime="laminar", duration_s=20.0, cells=1000)
    _write_cfd_run(cfd_comp, "cfd-running", state="running", regime="laminar", duration_s=20.0, cells=1000)
    _write_cfd_run(cfd_comp, "cfd-zero", state="finished", regime="laminar", duration_s=0.0, cells=1000)

    # Dynamic runs under process_dynamic
    dyn_root = paths.data_root / "process_dynamic" / ws_id
    t0 = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)
    for job_id, status, dur, thermal, carbon, sim_h, n_units in (
        ("dyn-ok-1", "succeeded", 15.0, "state", "state", 24.0, 2),
        ("dyn-ok-2", "succeeded", 8.0, "prescribed", "off", 12.0, 1),
        ("dyn-fail", "failed", 30.0, "state", "state", 24.0, 2),
        ("dyn-neg", "succeeded", -3.0, "state", "state", 24.0, 2),
    ):
        jdir = dyn_root / job_id
        jdir.mkdir(parents=True, exist_ok=True)
        (jdir / "job.json").write_text(
            json.dumps({
                "job_id": job_id,
                "workspace_id": ws_id,
                "status": status,
                "started_at": t0.isoformat().replace("+00:00", "Z"),
                "finished_at": (t0 + timedelta(seconds=dur)).isoformat().replace("+00:00", "Z"),
            }),
            encoding="utf-8",
        )
        (jdir / "input.json").write_text(
            json.dumps({
                "start_epoch": 1000.0,
                "end_epoch": 1000.0 + sim_h * 3600.0,
                "units": [{"tag": f"U{i}"} for i in range(n_units)],
                "scenario": {"thermal_mode": thermal, "carbon_mode": carbon},
            }),
            encoding="utf-8",
        )

    with open_sqlite_connection(read_only=True) as conn:
        all_cfd = collect_samples(conn, ws_id, "cfd")
        assert [s.run_id for s in all_cfd] == ["cfd-ok-1", "cfd-ok-2"]
        assert all_cfd[0].size == 1000.0
        assert all_cfd[1].size == 5000.0

        lam_cfd = collect_samples(conn, ws_id, "cfd", physics_key="laminar")
        assert [s.run_id for s in lam_cfd] == ["cfd-ok-1"]

        all_dyn = collect_samples(conn, ws_id, "dynamic")
        assert [s.run_id for s in all_dyn] == ["dyn-ok-1", "dyn-ok-2"]
        assert all_dyn[0].physics_key == "state_state"
        assert math.isclose(all_dyn[0].size or 0.0, 48.0)

        filtered_dyn = collect_samples(conn, ws_id, "dynamic", physics_key="state_state")
        assert [s.run_id for s in filtered_dyn] == ["dyn-ok-1"]


def _insert_runner_row(
    conn,
    *,
    ws_id: str,
    run_id: str,
    job_id: str,
    runner_type: str,
    status: str,
    duration_s: float,
    in_payload: dict[str, Any] | None = None,
    out_payload: dict[str, Any] | None = None,
) -> None:
    t0 = datetime(2026, 11, 21, 9, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=duration_s)
    t0_iso = t0.isoformat().replace("+00:00", "Z")
    t1_iso = t1.isoformat().replace("+00:00", "Z")
    conn.execute(
        """
        INSERT INTO simulation_runs (
            id, workspace_id, run_label, status, input_payload, output_payload,
            started_at, completed_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            ws_id,
            run_id,
            status,
            json.dumps(in_payload or {}),
            json.dumps(out_payload or {}),
            t0_iso,
            t1_iso,
            t0_iso,
        ),
    )
    conn.execute(
        """
        INSERT INTO runner_jobs (
            id, workspace_id, simulation_run_id, runner_type, status,
            script_path, script_sha256, implementation_kind, working_dir, output_dir,
            timeout_seconds, max_stdout_bytes, max_stderr_bytes,
            max_output_json_bytes, max_artifact_bytes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'script.py', 'sha', ?, '.', '.', 60, 1024, 1024, 1024, 1024, ?, ?)
        """,
        (job_id, ws_id, run_id, runner_type, status, runner_type, t0_iso, t1_iso),
    )


def test_collect_samples_fem_and_runner_and_api_route(isolated_env: dict[str, Any]) -> None:
    ws_id = isolated_env["workspace_id"]
    with open_sqlite_connection() as conn:
        _insert_runner_row(
            conn,
            ws_id=ws_id,
            run_id="fem-1",
            job_id="job-fem-1",
            runner_type="calculix_fem",
            status="succeeded",
            duration_s=120.0,
            in_payload={"physics_key": "static_linear"},
            out_payload={"node_count": 20000},
        )
        _insert_runner_row(
            conn,
            ws_id=ws_id,
            run_id="fem-fail",
            job_id="job-fem-fail",
            runner_type="calculix_fem",
            status="failed",
            duration_s=50.0,
            out_payload={"node_count": 20000},
        )
        _insert_runner_row(
            conn,
            ws_id=ws_id,
            run_id="runner-1",
            job_id="job-runner-1",
            runner_type="python_calc",
            status="succeeded",
            duration_s=5.0,
            in_payload={"dof_count": 100},
        )
        conn.commit()

    with open_sqlite_connection(read_only=True) as conn:
        fem_samples = collect_samples(conn, ws_id, "fem")
        assert [s.run_id for s in fem_samples] == ["fem-1"]
        assert fem_samples[0].size == 20000.0

        runner_samples = collect_samples(conn, ws_id, "runner")
        assert [s.run_id for s in runner_samples] == ["fem-1", "runner-1"]

        est1 = estimate_runtime(conn, ws_id, "fem", physics_key="static_linear", target_size=40000.0)
        est2 = estimate_runtime(conn, ws_id, "fem", physics_key="static_linear", target_size=40000.0)
        assert est1 == est2
        assert est1["method"] == "linear_scaling"
        assert math.isclose(est1["estimated_seconds"], 240.0, rel_tol=1e-4)

    with TestClient(create_app()) as client:
        resp = client.get(
            f"/workspaces/{ws_id}/engineering/runtime-estimate",
            params={"solver_kind": "fem", "physics_key": "static_linear", "target_size": 40000},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["solver_kind"] == "fem"
        assert math.isclose(body["estimated_seconds"], 240.0, rel_tol=1e-4)
        assert str(isolated_env["data_root"]) not in json.dumps(body)

        # Invalid solver_kind -> 422
        bad_kind = client.get(
            f"/workspaces/{ws_id}/engineering/runtime-estimate",
            params={"solver_kind": "invalid_solver"},
        )
        assert bad_kind.status_code == 422

        # Non-positive target_size -> 422
        bad_size = client.get(
            f"/workspaces/{ws_id}/engineering/runtime-estimate",
            params={"solver_kind": "fem", "target_size": 0},
        )
        assert bad_size.status_code == 422

        # Missing workspace -> 404
        missing_ws = client.get(
            "/workspaces/nonexistent-ws/engineering/runtime-estimate",
            params={"solver_kind": "fem"},
        )
        assert missing_ws.status_code == 404
