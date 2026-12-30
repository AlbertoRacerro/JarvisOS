"""Offline tests for Spec 507 validation driver evidence, checkpointing, budget, and slab guards."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import sys
import types
from argparse import Namespace
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

_MAIN_ENV_KEYS = (
    "JARVISOS_DATA_ROOT",
    "JARVISOS_BLUECAD_TOOL_REGISTRY",
    "XDG_STATE_HOME",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
)


@contextmanager
def _isolate_main_env() -> Iterator[None]:
    """Restore environment keys mutated by ``euler_iate_validation.main()`` on all exits."""
    saved = {key: os.environ.get(key) for key in _MAIN_ENV_KEYS}
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _load_iate_val():
    e2e_dir = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e_dir not in sys.path:
        sys.path.insert(0, e2e_dir)
    return importlib.import_module("euler_iate_validation")


def _write_minimal_polymesh(poly: Path, *, z_edges: list[float]) -> None:
    """Create a 1x1xN Cartesian polyMesh with an ``inlet`` (z=min) and ``outlet`` (z=max)."""
    poly.mkdir(parents=True, exist_ok=True)
    nz = len(z_edges) - 1
    pts: list[tuple[float, float, float]] = []
    for k in range(nz + 1):
        z = z_edges[k]
        pts.extend([(0.0, 0.0, z), (1.0, 0.0, z), (1.0, 1.0, z), (0.0, 1.0, z)])

    def p(i: int, j: int, k: int) -> int:
        return k * 4 + {(0, 0): 0, (1, 0): 1, (1, 1): 2, (0, 1): 3}[(i, j)]

    faces: list[tuple[int, ...]] = []
    owners: list[int] = []
    neighbours: list[int] = []
    for k in range(1, nz):
        faces.append((p(0, 0, k), p(1, 0, k), p(1, 1, k), p(0, 1, k)))
        owners.append(k - 1)
        neighbours.append(k)
    n_internal = len(faces)
    patches: list[tuple[str, int, int]] = []

    inlet_start = len(faces)
    faces.append((p(0, 0, 0), p(0, 1, 0), p(1, 1, 0), p(1, 0, 0)))
    owners.append(0)
    patches.append(("inlet", inlet_start, 1))

    outlet_start = len(faces)
    faces.append((p(0, 0, nz), p(1, 0, nz), p(1, 1, nz), p(0, 1, nz)))
    owners.append(nz - 1)
    patches.append(("outlet", outlet_start, 1))

    walls_start = len(faces)
    for k in range(nz):
        faces.append((p(0, 0, k), p(1, 0, k), p(1, 0, k + 1), p(0, 0, k + 1)))
        owners.append(k)
        faces.append((p(0, 1, k), p(0, 1, k + 1), p(1, 1, k + 1), p(1, 1, k)))
        owners.append(k)
        faces.append((p(0, 0, k), p(0, 0, k + 1), p(0, 1, k + 1), p(0, 1, k)))
        owners.append(k)
        faces.append((p(1, 0, k), p(1, 1, k), p(1, 1, k + 1), p(1, 0, k + 1)))
        owners.append(k)
    patches.append(("walls", walls_start, len(faces) - walls_start))

    (poly / "points").write_text(
        f"{len(pts)}\n(\n" + "\n".join(f"({x} {y} {z})" for x, y, z in pts) + "\n)\n",
        encoding="utf-8",
    )
    (poly / "faces").write_text(
        f"{len(faces)}\n(\n" + "\n".join(f"{len(f)}({' '.join(map(str, f))})" for f in faces) + "\n)\n",
        encoding="utf-8",
    )
    (poly / "owner").write_text(f"{len(owners)}\n(\n" + "\n".join(map(str, owners)) + "\n)\n", encoding="utf-8")
    (poly / "neighbour").write_text(
        f"{len(neighbours)}\n(\n" + "\n".join(map(str, neighbours)) + "\n)\n", encoding="utf-8"
    )
    boundary_lines = [
        f"{len(patches)}",
        "(",
        *[f"    {name} {{ type patch; nFaces {count}; startFace {start}; }}" for name, start, count in patches],
        ")",
    ]
    (poly / "boundary").write_text("\n".join(boundary_lines) + "\n", encoding="utf-8")
    assert n_internal == nz - 1


def _args(**overrides: Any) -> Namespace:
    base = {
        "processors": 1,
        "timeout_s": 120.0,
        "suite_budget_s": None,
        "log_mb": 64,
        "disk_mb": 1024,
        "skip_other_flows": False,
    }
    base.update(overrides)
    return Namespace(**base)


def _fake_detail(
    *,
    run_id: str,
    component_id: str = "comp-1",
    mesh_run_id: str = "mesh-1",
    state: str = "finished",
    status: str = "finished",
    reasons: list[str] | None = None,
    observable_errors: list[str] | None = None,
    limit: dict[str, Any] | None = None,
    tool_runs: list[dict[str, Any]] | None = None,
    observables: dict[str, Any] | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "component_id": component_id,
        "mesh_run_id": mesh_run_id,
        "setup_digest": f"sha256:setup-{run_id}",
        "candidate_digest": "sha256:cand-1",
        "mesh_setup_digest": "sha256:mesh-setup-1",
        "state": state,
        "status": status,
        "reasons": reasons or [],
        "observable_errors": observable_errors or [],
        "limit": limit,
        "tool_runs": tool_runs or [],
        "message": message,
        "observables": observables or {},
        "started_at": "2026-12-27T10:00:00Z",
        "finished_at": "2026-12-27T10:00:05Z",
    }


def _write_clean_euler_log(case_dir: Path, *, end_time: float = 40.0) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "twoPhaseEulerFoam.log").write_text(
        f"Time = {end_time:g}\ndeltaT = 0.01\nCourant Number mean: 0.1 max: 0.3\n"
        "Phase-1 volume fraction = 0.02 Min(alpha.air) = 0 Max(alpha.air) = 1.0\nEnd\n",
        encoding="utf-8",
    )


def test_c3_and_all_failed_evaluations_preserve_safe_bounded_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    huge_text = "x" * 2000
    secret_reason = "failed with Bearer super_secret_token_999 and api_key=my_raw_secret_val"
    secret_obs_err = f"obs fail password=topsecret https://alice:s3cr3t@example.org/x {huge_text}"
    many_reasons = [secret_reason, *[f"reason-{i}" for i in range(30)]]

    def fake_setup_and_mesh(**kwargs: Any) -> tuple[dict[str, Any], str]:
        label = kwargs["label"]
        return {"id": f"comp-{label}", "revision": 1}, f"mesh-{label}"

    call_idx = 0

    def fake_run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        nonlocal call_idx
        call_idx += 1
        case_dir = tmp_path / f"case_{call_idx}"
        case_dir.mkdir(parents=True, exist_ok=True)
        detail = _fake_detail(
            run_id=f"run-{call_idx}",
            component_id=kwargs["component"]["id"],
            mesh_run_id=kwargs["mesh_id"],
            state="failed",
            status="refused",
            reasons=many_reasons,
            observable_errors=[secret_obs_err],
            limit={"name": "wall_seconds", "value": 120, "note": "token=abc123hidden"},
            tool_runs=[
                {
                    "tool": "openfoam_twophaseeulerfoam",
                    "returncode": 1,
                    "code": "SOLVER_FAILED",
                    "log": "twoPhaseEulerFoam.log",
                    "log_sha256": "deadbeef",
                    "stdout": "RAW_SOLVER_LOG_MUST_NOT_LEAK " + huge_text,
                    "stderr": "RAW_STDERR_MUST_NOT_LEAK",
                    "survivors": [4321],
                }
            ],
            message="solver failed gh" + f"p_secretTokenValue1234567890 {huge_text}",
            observables={"final_time_s": 5.0, "max_gas_holdup": 0.9},
        )
        return detail, case_dir

    monkeypatch.setattr(val, "_setup_and_mesh", fake_setup_and_mesh)
    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd)

    # 1. C3 failure preserves every step's safe bounded metadata and top-level failure details
    c3 = val._run_c3("proj", "ver", "ws", _args())
    assert c3["passed"] is False
    assert c3["failed_at"] == "tutorial_defaults"
    assert c3["used_step"] is None
    assert c3["sources_off_passed"] is False
    assert [entry["step"] for entry in c3["history"]] == ["tutorial_defaults", "diagnosis_sources_off"]
    for entry in (c3, *c3["history"]):
        assert entry["run_identifiers"]["run_id"] in {"run-1", "run-2"}
        assert entry["run_identifiers"]["component_id"] == "comp-c3_deen_iate"
        assert entry["run_identifiers"]["mesh_run_id"] == "mesh-c3_deen_iate"
        assert entry["run_identifiers"]["setup_digest"].startswith("sha256:setup-")
        assert len(entry["failure_reasons"]) == val.MAX_DIAG_LIST_ITEMS
        assert all(len(r) <= val.MAX_DIAG_TEXT_LEN for r in entry["failure_reasons"])
        assert len(entry["observable_errors"]) == 1
        assert len(entry["observable_errors"][0]) <= val.MAX_DIAG_TEXT_LEN
        assert entry["termination"]["state"] == "failed"
        assert entry["termination"]["status"] == "refused"
        assert entry["termination"]["limit"]["name"] == "wall_seconds"
        assert entry["termination"]["tool_runs"][0]["tool"] == "openfoam_twophaseeulerfoam"
        assert entry["termination"]["tool_runs"][0]["returncode"] == 1
        assert "stdout" not in entry["termination"]["tool_runs"][0]
        assert "stderr" not in entry["termination"]["tool_runs"][0]
    serialized = json.dumps(c3)
    for forbidden in (
        "super_secret_token_999",
        "my_raw_secret_val",
        "topsecret",
        "s3cr3t",
        "abc123hidden",
        "RAW_SOLVER_LOG_MUST_NOT_LEAK",
        "RAW_STDERR_MUST_NOT_LEAK",
        "secretTokenValue1234567890",
    ):
        assert forbidden not in serialized

    # 2. C2 and preflight failures preserve run_identifiers, failure_reasons, observable_errors, termination
    c2 = val._run_c2("proj", "ver", "ws", _args())
    assert c2["passed"] is False
    assert len(c2["runs"]) == 2
    for run_entry in c2["runs"]:
        assert run_entry["verdict"]["attribution"] == "solver_check_failed"
        assert run_entry["run_identifiers"]["run_id"] is not None
        assert len(run_entry["failure_reasons"]) == val.MAX_DIAG_LIST_ITEMS
        assert len(run_entry["observable_errors"]) == 1
        assert run_entry["termination"]["limit"]["name"] == "wall_seconds"

    pre = val._run_preflight("proj", "ver", "ws", _args())
    assert pre["passed"] is False
    assert pre["run_identifiers"]["run_id"] is not None
    assert len(pre["failure_reasons"]) == val.MAX_DIAG_LIST_ITEMS
    assert len(pre["observable_errors"]) == 1
    assert pre["termination"]["state"] == "failed"
    assert pre["ras_deen_brief_check"]["run_identifiers"]["run_id"] is not None
    assert len(pre["ras_deen_brief_check"]["failure_reasons"]) == val.MAX_DIAG_LIST_ITEMS


def test_c4_atomic_checkpoint_per_iteration_trial_and_retain_on_interruption(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    checkpoint_path = tmp_path / "c4_checkpoint.json"

    def fake_setup_and_mesh(**kwargs: Any) -> tuple[dict[str, Any], str]:
        label = kwargs["label"]
        return {"id": f"comp-{label}", "revision": 1}, f"mesh-{label}"

    call_log: list[dict[str, Any]] = []
    snapshots_seen_before_next_call: list[dict[str, Any]] = []

    def fake_run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        # Observe checkpoint state BEFORE executing this call (after first call completed)
        if checkpoint_path.is_file():
            snapshots_seen_before_next_call.append(json.loads(checkpoint_path.read_text(encoding="utf-8")))
        call_no = len(call_log) + 1
        call_log.append(dict(kwargs["values"]))
        if call_no == 4:
            raise KeyboardInterrupt("simulated user interruption on trial 2 iter 1")
        case_dir = tmp_path / f"c4_case_{call_no}"
        case_dir.mkdir(parents=True, exist_ok=True)
        return (
            _fake_detail(
                run_id=f"c4-run-{call_no}",
                component_id=kwargs["component"]["id"],
                mesh_run_id=kwargs["mesh_id"],
                state="finished",
                status="finished",
                observables={"dispersion_gas_holdup": 0.02, "liquid_volume_drift_rel": 0.001, "final_time_s": 60.0},
            ),
            case_dir,
        )

    # First 2 calls: flow 40 base needs 2 fit iterations (miss then match);
    # Call 3: flow 40 fine iter 0 misses; Call 4: flow 40 fine iter 1 raises KeyboardInterrupt.
    plane_seq = iter([
        {"central_d32_m": 0.002500, "half_window_rel_diff": 0.01},  # call 1 @ 0.20 m (off target -> 2nd iter)
        {"central_d32_m": 0.002355, "half_window_rel_diff": 0.01},  # call 2 @ 0.20 m (matches)
        {"central_d32_m": 0.002704, "half_window_rel_diff": 0.01},  # call 2 @ 0.70 m
        {"central_d32_m": 0.002600, "half_window_rel_diff": 0.01},  # call 3 @ 0.20 m (off target -> 2nd iter)
    ])

    monkeypatch.setattr(val, "_setup_and_mesh", fake_setup_and_mesh)
    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd)
    monkeypatch.setattr(val, "_plane_d32", lambda *_a, **_kw: next(plane_seq))
    monkeypatch.setattr(val, "_c4_case_error", lambda *_a: None)

    with pytest.raises(KeyboardInterrupt):
        val._run_c4("proj", "ver", "ws", _args(), checkpoint_path=checkpoint_path)

    # Before call 2 started, iteration 0 of flow_40_base was already checkpointed on disk
    assert len(snapshots_seen_before_next_call) >= 3
    snap_before_call2 = snapshots_seen_before_next_call[0]
    assert snap_before_call2["active_trial"]["trial_id"] == "flow_40_base"
    assert len(snap_before_call2["active_trial"]["fit_iterations"]) == 1
    iter0 = snap_before_call2["active_trial"]["fit_iterations"][0]
    assert iter0["settings"]["bubble_diameter_m"] == pytest.approx(0.002355)
    assert iter0["identifiers"]["run_id"] == "c4-run-1"
    assert iter0["d32_020_m"] == pytest.approx(0.002500)

    # Before call 3 started, flow_40_base was committed to completed_trials
    snap_before_call3 = snapshots_seen_before_next_call[1]
    assert len(snap_before_call3["completed_trials"]) == 1
    assert snap_before_call3["completed_trials"][0]["trial_id"] == "flow_40_base"
    assert len(snap_before_call3["completed_trials"][0]["fit_iterations"]) == 2
    assert snap_before_call3["completed_trials"][0]["measured"]["plane_070"]["central_d32_m"] == pytest.approx(0.002704)

    # After KeyboardInterrupt, checkpoint is retained with completed trial + active trial's completed iter 0
    final_ckpt = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert final_ckpt["partial"] is True
    assert final_ckpt["passed"] is False
    assert final_ckpt["status"] == "interrupted"
    assert final_ckpt["stopped_reason"] == "KeyboardInterrupt"
    assert len(final_ckpt["completed_trials"]) == 1
    assert final_ckpt["completed_trials"][0]["trial_id"] == "flow_40_base"
    assert final_ckpt["active_trial"]["trial_id"] == "flow_40_fine"
    assert len(final_ckpt["active_trial"]["fit_iterations"]) == 1
    assert final_ckpt["active_trial"]["fit_iterations"][0]["identifiers"]["run_id"] == "c4-run-3"
    # No leftover .tmp files
    assert list(tmp_path.glob("*.tmp")) == []


def test_suite_budget_per_call_ceiling_honest_partial_stop_and_never_partial_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()

    now = [100.0]

    def fake_clock() -> float:
        return now[0]

    # 1. SuiteBudget math: per-call ceiling & remaining cap
    budget = val.SuiteBudget(overall_budget_s=25.0, per_call_ceiling_s=15.0, clock=fake_clock)
    assert budget.next_call_timeout_s(40.0) == pytest.approx(15.0)
    now[0] = 118.0
    assert budget.next_call_timeout_s(40.0) == pytest.approx(7.0)
    now[0] = 125.0
    assert budget.exhausted() is True
    with pytest.raises(val.SuiteBudgetExhausted):
        budget.next_call_timeout_s(40.0)

    # 2. C4 stops honestly on budget exhaustion after flow 40 passes (flow 100 never ran -> passed MUST be False)
    now[0] = 0.0
    c4_budget = val.SuiteBudget(overall_budget_s=30.0, per_call_ceiling_s=20.0, clock=fake_clock)
    ckpt = tmp_path / "c4_budget_ckpt.json"

    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )

    timeouts_seen: list[float] = []

    def fake_run_cfd_budget(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        timeouts_seen.append(float(kwargs["timeout_s"]))
        # First 8 calls (flow 40 base, fine, ctrl, 5 sensitivities) take 3s each = 24s; 9th call takes 6s -> hits 30s!
        now[0] += 3.0 if len(timeouts_seen) <= 8 else 6.0
        case_dir = tmp_path / f"bcase_{len(timeouts_seen)}"
        case_dir.mkdir(parents=True, exist_ok=True)
        return (
            _fake_detail(
                run_id=f"brun-{len(timeouts_seen)}",
                component_id=kwargs["component"]["id"],
                mesh_run_id=kwargs["mesh_id"],
                state="finished",
                status="finished",
                observables={"dispersion_gas_holdup": 0.02, "liquid_volume_drift_rel": 0.001, "final_time_s": 60.0},
            ),
            case_dir,
        )

    def fake_plane_d32(case_dir: Path, z_plane_m: float, *_a: Any, **_kw: Any) -> dict[str, Any]:
        # Call 3 is flow 40 control_sources_off -> give 0.002373 at 0.70m so flow 40 passes!
        if z_plane_m == val.PRADES_PLANE_070_M and case_dir.name == "bcase_3":
            return {"central_d32_m": 0.002373, "half_window_rel_diff": 0.01}
        if z_plane_m == val.PRADES_PLANE_070_M:
            return {"central_d32_m": 0.002704, "half_window_rel_diff": 0.01}
        return {"central_d32_m": 0.002355, "half_window_rel_diff": 0.01}

    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd_budget)
    monkeypatch.setattr(val, "_plane_d32", fake_plane_d32)
    monkeypatch.setattr(val, "_c4_case_error", lambda *_a: None)

    res = val._run_c4(
        "proj",
        "ver",
        "ws",
        _args(timeout_s=20.0, suite_budget_s=30.0),
        checkpoint_path=ckpt,
        budget=c4_budget,
    )
    assert res["partial"] is True
    assert res["passed"] is False
    assert res["stopped_reason"] == "suite_budget_exhausted"
    assert res["flows"][40]["verdict"] == "pass"
    assert 100 not in res["flows"]
    # Per-call ceiling & remaining budget capped later calls
    assert max(timeouts_seen) <= 20.0
    assert min(timeouts_seen) < 20.0
    ckpt_disk = json.loads(ckpt.read_text(encoding="utf-8"))
    assert ckpt_disk["partial"] is True
    assert ckpt_disk["passed"] is False
    assert len(ckpt_disk["completed_trials"]) == 8
    assert ckpt_disk["active_trial"]["trial_id"] == "flow_100_base"
    assert len(ckpt_disk["active_trial"]["fit_iterations"]) == 1


def test_run_cfd_enforces_per_call_ceiling_and_budget_on_hung_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    now = [0.0]
    budget = val.SuiteBudget(overall_budget_s=50.0, per_call_ceiling_s=12.0, clock=lambda: now[0])
    stopped_calls: list[tuple[str, str, str, str]] = []
    saved_wall_seconds: list[int] = []

    fake_design_comps = types.ModuleType("app.modules.workspaces.design_components")
    fake_design_comps.list_design_components = lambda _p, _v: [
        types.SimpleNamespace(id="comp-1", model_dump=lambda: {"id": "comp-1", "revision": 2})
    ]

    fake_generic_cfd = types.ModuleType("app.modules.workspaces.design_generic_cfd")

    class _FakeSetupSet:
        @staticmethod
        def model_validate(payload: dict[str, Any]) -> dict[str, Any]:
            saved_wall_seconds.append(int(payload["settings"]["values"]["wall_seconds"]))
            return payload

    fake_generic_cfd.GenericCfdSetupSet = _FakeSetupSet
    fake_generic_cfd.set_component_generic_cfd_setup = lambda *_a: None
    fake_generic_cfd.start_component_generic_cfd_run = lambda *_a: {"run_id": "hung-run-1"}

    def fake_get_run(*_a: Any) -> dict[str, Any]:
        now[0] += 7.0
        return {"state": "running", "reasons": []}

    fake_generic_cfd.get_component_generic_cfd_run = fake_get_run
    fake_generic_cfd.stop_component_generic_cfd_run = lambda p, v, c, r: stopped_calls.append((p, v, c, r))

    fake_case_runs = types.ModuleType("app.modules.bluecad.cfd_pipe.case_runs")
    fake_case_runs._run_dir = lambda _ws, comp_id, run_id: tmp_path / comp_id / run_id

    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_components", fake_design_comps)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_generic_cfd", fake_generic_cfd)
    monkeypatch.setitem(sys.modules, "app.modules.bluecad.cfd_pipe.case_runs", fake_case_runs)
    monkeypatch.setattr(val, "open_data_ws", lambda _p, _v: _NullWsCtx("ws-1"))
    monkeypatch.setattr(val.time, "sleep", lambda _s: None)

    with val._budget_scope(budget):
        detail, _ = val._run_cfd(
            project_id="p1",
            version_id="v1",
            component={"id": "comp-1", "revision": 1},
            mesh_id="mesh-1",
            values={"wall_seconds": 999},
            timeout_s=30.0,
        )
    assert saved_wall_seconds == [12]  # capped by per_call_ceiling_s=12
    assert stopped_calls == [("p1", "v1", "comp-1", "hung-run-1")]
    assert detail["state"] == "failed"
    assert detail["run_id"] == "hung-run-1"
    assert detail["limit"] == {"name": "per_call_ceiling_s", "value": 12.0}
    assert any("per_call_ceiling_exceeded" in r for r in detail["reasons"])

    # Now exhaust overall suite budget while polling -> raises SuiteBudgetExhausted
    now[0] = 45.0
    with val._budget_scope(budget), pytest.raises(val.SuiteBudgetExhausted):
        val._run_cfd(
            project_id="p1",
            version_id="v1",
            component={"id": "comp-1", "revision": 2},
            mesh_id="mesh-1",
            values={"wall_seconds": 999},
            timeout_s=30.0,
        )


class _NullWsCtx:
    def __init__(self, ws: str) -> None:
        self.ws = ws

    def __enter__(self) -> str:
        return self.ws

    def __exit__(self, *_args: object) -> None:
        return None


def test_main_cli_suite_budget_partial_stop_and_invalid_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    reg = tmp_path / "reg.yaml"
    reg.write_text("tools: {}\n", encoding="utf-8")
    ev_dir = tmp_path / "evidence"

    # Invalid --suite-budget-s is refused by parser
    monkeypatch.setattr(sys, "argv", ["prog", str(ev_dir), "--registry", str(reg), "--suite-budget-s", "0"])
    with _isolate_main_env(), pytest.raises(SystemExit) as exc_info:
        val.main()
    assert exc_info.value.code != 0

    # Valid --suite-budget-s stops honestly between suites when budget runs out
    fake_db = types.ModuleType("app.core.database")
    fake_db.initialize_database = lambda: None

    class _FakeConn:
        def execute(self, *_a: Any) -> Any:
            return types.SimpleNamespace(fetchone=lambda: ("data-ws-1",))

        def __enter__(self) -> _FakeConn:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    fake_db.open_sqlite_connection = lambda **_kw: _FakeConn()

    fake_limits = types.ModuleType("app.modules.bluecad.cfd_pipe.mesh_limits")
    fake_limits.read_host = lambda _p: types.SimpleNamespace(available_memory_bytes=16 * 1024**3)
    fake_limits.host_ceilings = lambda _r: {"memory_bytes": 4 * 1024**3}

    fake_versions = types.ModuleType("app.modules.workspaces.design_versions")
    fake_versions.list_design_versions = lambda _ws_id: types.SimpleNamespace(
        model_dump=lambda: {"active_version_id": "ver-1"}
    )
    fake_ws_models = types.ModuleType("app.modules.workspaces.models")
    fake_ws_models.WorkspaceCreate = lambda **kw: kw
    fake_ws_routes = types.ModuleType("app.modules.workspaces.routes")
    fake_ws_routes.create_workspace_endpoint = lambda _req: types.SimpleNamespace(model_dump=lambda: {"id": "ws-1"})

    monkeypatch.setitem(sys.modules, "app.core.database", fake_db)
    monkeypatch.setitem(sys.modules, "app.modules.bluecad.cfd_pipe.mesh_limits", fake_limits)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_versions", fake_versions)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.models", fake_ws_models)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.routes", fake_ws_routes)

    now = [0.0]
    monkeypatch.setattr(val.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(val, "check_host_memory", lambda *_a: None)

    def fake_preflight(*_a: Any, **_kw: Any) -> dict[str, Any]:
        now[0] += 12.0  # exceeds 10s suite budget during preflight -> c2/c3/c4 must not run
        return {"passed": True, "partial": False}

    called_c2 = []
    monkeypatch.setattr(val, "_run_preflight", fake_preflight)
    monkeypatch.setattr(val, "_run_c2", lambda *_a, **_kw: called_c2.append(1) or {"passed": True})
    monkeypatch.setattr(
        sys,
        "argv",
        ["prog", str(ev_dir), "--registry", str(reg), "--suite", "all", "--timeout-s", "15", "--suite-budget-s", "10"],
    )

    with _isolate_main_env():
        rc = val.main()
    assert rc == 1
    assert called_c2 == []
    summary = json.loads((ev_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["partial"] is True
    assert summary["passed"] is False
    assert summary["stopped_reason"] == "suite_budget_exhausted"
    assert "preflight" in summary["results"]
    assert "criterion_2" not in summary["results"]


def test_empty_bubbly_slab_guards_in_rho_c2_and_plane_d32(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()

    # 1. _measure_rho_in_out with no bubbly cells in the comparison slab raises ValueError cleanly
    case_dir = tmp_path / "rho_empty_slab"
    _write_minimal_polymesh(case_dir / "constant" / "polyMesh", z_edges=[0.0, 0.5, 1.0, 1.5, 2.0])
    (case_dir / "constant" / "thermophysicalProperties.air").write_text("molWeight 28.96;\n", encoding="utf-8")
    for t_int in range(25, 41):
        tdir = case_dir / str(t_int)
        tdir.mkdir(parents=True)
        # Slab at z_fs=2.0, z_in=0.0 -> z_slab=1.8 (cell 3, z in [1.5, 2.0]). Put alpha=0.0 in cell 3 (no bubbles)!
        (tdir / "alpha.air").write_text(
            "internalField nonuniform List<scalar> 4(0.1 0.1 0.1 0.0);\n"
            "boundaryField { inlet { type fixedValue; value uniform 0.5; } }\n",
            encoding="utf-8",
        )
        (tdir / "p").write_text(
            "internalField uniform 101325;\n"
            "boundaryField { inlet { type calculated; value uniform 110000; } }\n",
            encoding="utf-8",
        )
        (tdir / "T.air").write_text(
            "internalField uniform 293.15;\n"
            "boundaryField { inlet { type fixedValue; value uniform 293.15; } }\n",
            encoding="utf-8",
        )
    with pytest.raises(ValueError, match="no bubbly-region cells"):
        val._measure_rho_in_out(case_dir, "inlet", 2.0, 0.0, 0.15, 25.0, 40.0, 10.0)
    with pytest.raises(ValueError, match="free surface height"):
        val._measure_rho_in_out(case_dir, "inlet", None, 0.0, 0.15, 25.0, 40.0, 10.0)
    with pytest.raises(ValueError, match="0.1 H < D"):
        val._measure_rho_in_out(case_dir, "inlet", 2.0, 0.0, 0.3, 25.0, 40.0, 10.0)

    # 2. _run_c2 handles empty bubbly slab cleanly as slab_unavailable with preserved diagnostics
    _write_clean_euler_log(case_dir, end_time=40.0)
    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )
    monkeypatch.setattr(
        val,
        "_run_cfd",
        lambda **kw: (
            _fake_detail(
                run_id=f"c2-{kw['mesh_id']}",
                component_id=kw["component"]["id"],
                mesh_run_id=kw["mesh_id"],
                state="finished",
                status="finished",
                observables={
                    "final_time_s": 40.0,
                    "max_gas_holdup": 0.5,
                    "inlet_sauter_diameter_m": 0.004,
                    "comparison_slab_d32_m": 0.0041,
                    "free_surface_height_m": 2.0,
                    "slice_thickness_d_m": 0.15,
                },
            ),
            case_dir,
        ),
    )
    c2 = val._run_c2("proj", "ver", "ws", _args())
    assert c2["passed"] is False
    assert all(r["verdict"]["attribution"] == "slab_unavailable" for r in c2["runs"])
    assert all("no bubbly-region cells" in r["verdict"]["reason"] for r in c2["runs"])
    assert all(r["run_identifiers"]["run_id"] is not None for r in c2["runs"])

    # 3. _plane_d32 handles empty bubbly slab & non-positive d.air without ZeroDivisionError or NaN
    plane_case = tmp_path / "plane_empty"
    _write_minimal_polymesh(plane_case / "constant" / "polyMesh", z_edges=[0.0, 0.5, 1.0])
    pt = plane_case / "30"
    pt.mkdir(parents=True)
    (pt / "alpha.air").write_text("internalField uniform 0.0;\n", encoding="utf-8")
    (pt / "d.air").write_text("internalField uniform 0.003;\n", encoding="utf-8")
    res_empty = val._plane_d32(plane_case, 0.25, 0.5, 20.0, 60.0)
    assert res_empty["central_d32_m"] is None
    assert res_empty["central_empty"] is True
    assert res_empty["slab_reason"] == "empty_bubbly_slab"

    # Invalid d_slice <= 0
    res_bad_slice = val._plane_d32(plane_case, 0.25, 0.0, 20.0, 60.0)
    assert res_bad_slice["central_d32_m"] is None
    assert res_bad_slice["slab_reason"] == "invalid_slice_thickness"


def test_c3_sources_off_never_passes_and_budget_stop_is_honest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )

    now = [0.0]

    def run_seq(results: list[dict[str, Any]]):
        idx = 0

        def _fake(**kwargs: Any) -> tuple[dict[str, Any], Path]:
            nonlocal idx
            idx += 1
            now[0] += 6.0
            case_dir = tmp_path / f"c3case_{idx}_{int(now[0])}"
            _write_clean_euler_log(case_dir, end_time=40.0)
            spec = results[idx - 1]
            return (
                _fake_detail(
                    run_id=f"c3-run-{idx}",
                    component_id=kwargs["component"]["id"],
                    mesh_run_id=kwargs["mesh_id"],
                    **spec,
                ),
                case_dir,
            )

        return _fake

    # 1. Tutorial defaults fail and only the sources-off diagnosis passes -> C3 does not pass
    monkeypatch.setattr(
        val,
        "_run_cfd",
        run_seq([
            {"state": "failed", "status": "refused", "reasons": ["kappai diverged"], "observables": {"final_time_s": 5.0}},
            {
                "state": "finished",
                "status": "finished",
                "observables": {
                    "final_time_s": 40.0,
                    "max_gas_holdup": 0.4,
                    "dispersion_gas_holdup": 0.02,
                    "liquid_volume_drift_rel": 0.005,
                    "mean_upward_liquid_velocity_m_s": 0.08,
                },
            },
        ]),
    )
    c3_ok = val._run_c3("proj", "ver", "ws", _args())
    assert c3_ok["passed"] is False
    assert c3_ok["used_step"] is None
    assert c3_ok["sources_off_passed"] is True
    assert "not a pass of criterion 3" in c3_ok["diagnosis"]
    assert c3_ok["failure_reasons"] == ["kappai diverged"]
    assert c3_ok["convection_scheme"] == "upwind"
    assert val._suite_outcome({"criterion_3": c3_ok}) == "completed_miss"
    assert c3_ok["history"][0]["failure_reasons"] == ["kappai diverged"]
    assert c3_ok["history"][0]["run_identifiers"]["run_id"] == "c3-run-1"
    assert c3_ok["history"][1]["run_identifiers"]["run_id"] == "c3-run-2"

    # 2. Budget runs out after tutorial_defaults fails -> stops honestly before the diagnosis run
    now[0] = 0.0
    budget = val.SuiteBudget(overall_budget_s=5.0, per_call_ceiling_s=10.0, clock=lambda: now[0])
    monkeypatch.setattr(
        val,
        "_run_cfd",
        run_seq([
            {"state": "failed", "status": "refused", "reasons": ["kappai diverged"], "observables": {"final_time_s": 5.0}},
        ]),
    )
    c3_partial = val._run_c3("proj", "ver", "ws", _args(suite_budget_s=5.0), budget=budget)
    assert c3_partial["passed"] is False
    assert c3_partial["partial"] is True
    assert c3_partial["stopped_reason"] == "suite_budget_exhausted"
    assert len(c3_partial["history"]) == 1
    assert c3_partial["failed_at"] == "diagnosis_sources_off"
    assert c3_partial["history"][0]["failure_reasons"] == ["kappai diverged"]
    assert c3_partial["run_identifiers"]["run_id"] is None
    assert c3_partial["termination"]["state"] == "not_started"


def test_c3_budget_stop_during_diagnosis_reports_active_run(monkeypatch: pytest.MonkeyPatch) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(val, "_setup_and_mesh", lambda **_kw: ({"id": "c3-comp"}, "c3-mesh"))
    calls = [0]

    def fake_run(**_kw: Any) -> tuple[dict[str, Any], Path]:
        calls[0] += 1
        if calls[0] == 2:
            raise val.SuiteBudgetExhausted("budget", active_context={
                "kind": "cfd", "identifiers": {"run_id": "active-c3"},
                "failure_reasons": ["budget"], "observable_errors": [],
                "termination": {"state": "cancelled", "active": False},
            })
        return {"run_id": f"old-{calls[0]}"}, Path()

    monkeypatch.setattr(val, "_run_cfd", fake_run)
    monkeypatch.setattr(val, "_check_euler_run", lambda detail, *_a, **_kw: {
        "passed": False, "state": "failed", "checks": {}, "alpha_min": 0,
        "final_time_s": 1.0, "obs": {}, "run_identifiers": {"run_id": detail["run_id"]},
        "failure_reasons": ["previous failure"], "observable_errors": [], "termination": {"state": "failed"},
    })
    result = val._run_c3("proj", "ver", "ws", _args())
    assert result["failed_at"] == "diagnosis_sources_off"
    assert [item["step"] for item in result["history"]] == ["tutorial_defaults"]
    assert result["run_identifiers"] == {"run_id": "active-c3"}
    assert result["termination"]["state"] == "cancelled"


def test_c4_partial_during_other_flows_never_counts_as_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    now = [0.0]
    # 40 L/min (8 calls) + 100 L/min (base, fine, ctrl, 5 sens = 8 calls -> 16 calls * 2s = 32s; other_flows hits 33s)
    # Note: 100 L/min sensitivities run when base d_070 is within 6% of edge (e.g. target_070 = 0.003212).
    budget = val.SuiteBudget(overall_budget_s=32.0, per_call_ceiling_s=10.0, clock=lambda: now[0])
    ckpt = tmp_path / "c4_other_partial.json"

    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )

    call_no = 0

    def fake_run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        nonlocal call_no
        call_no += 1
        now[0] += 2.0
        case_dir = tmp_path / f"ofcase_{call_no}"
        case_dir.mkdir(parents=True, exist_ok=True)
        return (
            _fake_detail(
                run_id=f"ofrun-{call_no}",
                component_id=kwargs["component"]["id"],
                mesh_run_id=kwargs["mesh_id"],
                state="finished",
                status="finished",
                observables={"dispersion_gas_holdup": 0.02, "liquid_volume_drift_rel": 0.001, "final_time_s": 60.0},
            ),
            case_dir,
        )

    def fake_plane(case_dir: Path, z_plane_m: float, *_a: Any, **_kw: Any) -> dict[str, Any]:
        idx = int(case_dir.name.split("_")[1])
        is_flow_100 = idx > 8
        if z_plane_m == val.PRADES_PLANE_020_M:
            return {"central_d32_m": 0.003255 if is_flow_100 else 0.002355, "half_window_rel_diff": 0.01}
        if idx == 3:
            return {"central_d32_m": 0.002373, "half_window_rel_diff": 0.01}
        return {"central_d32_m": 0.003212 if is_flow_100 else 0.002704, "half_window_rel_diff": 0.01}

    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd)
    monkeypatch.setattr(val, "_plane_d32", fake_plane)
    monkeypatch.setattr(val, "_c4_case_error", lambda *_a: None)

    res = val._run_c4(
        "proj",
        "ver",
        "ws",
        _args(timeout_s=10.0, suite_budget_s=32.0),
        include_other_flows=True,
        checkpoint_path=ckpt,
        budget=budget,
    )
    assert res["flows"][40]["verdict"] == "pass"
    assert res["flows"][100]["verdict"] == "pass"
    assert res["partial"] is True
    assert res["passed"] is False
    assert res["stopped_reason"] == "suite_budget_exhausted"


def test_fit_inlet_diameter_exhausted_nonconvergent_changing_guess_returns_executed_diameter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    target_020 = 0.002355
    executed_diameters: list[float] = []

    def fake_run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        idx = len(executed_diameters) + 1
        d_val = float(kwargs["values"]["bubble_diameter_m"])
        executed_diameters.append(d_val)
        case_dir = tmp_path / f"fit_case_{idx}"
        case_dir.mkdir(parents=True, exist_ok=True)
        return (
            _fake_detail(
                run_id=f"fit-run-{idx}",
                component_id=kwargs["component"]["id"],
                mesh_run_id=kwargs["mesh_id"],
                state="finished",
                status="finished",
                observables={"dispersion_gas_holdup": 0.02, "liquid_volume_drift_rel": 0.001, "final_time_s": 60.0},
            ),
            case_dir,
        )

    def fake_plane_d32(case_dir: Path, z_plane_m: float, *_a: Any, **_kw: Any) -> dict[str, Any]:
        idx = int(case_dir.name.split("_")[-1])
        d_used = executed_diameters[idx - 1]
        if z_plane_m == val.PRADES_PLANE_020_M:
            # Stay >5% below target_020 while nudging upward so every iteration generates a new next_guess.
            return {"central_d32_m": round(0.00220 + 0.00001 * (idx - 1), 7), "half_window_rel_diff": 0.01}
        return {"central_d32_m": round(d_used + 0.0004, 7), "half_window_rel_diff": 0.01}

    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd)
    monkeypatch.setattr(val, "_plane_d32", fake_plane_d32)
    monkeypatch.setattr(val, "_c4_case_error", lambda *_a: None)

    base_settings = val._prades_base_settings(40, _args())
    fit = val._fit_inlet_diameter(
        project_id="p1",
        version_id="v1",
        component={"id": "comp-fit", "revision": 1},
        mesh_id="mesh-fit",
        base_settings=base_settings,
        target_020=target_020,
        d_slice=0.02,
        timeout_s=120.0,
        max_iters=3,
    )

    assert fit["converged"] is False
    assert len(fit["history"]) == 3
    assert len(set(executed_diameters)) == 3
    pairs = [(item["bubble_diameter_m"], item["d32_020_m"]) for item in fit["history"]]
    unexecuted_next = val._next_diameter_guess(pairs, target_020)
    assert unexecuted_next != executed_diameters[-1]
    assert fit["bubble_diameter_m"] == pytest.approx(executed_diameters[-1])
    assert fit["bubble_diameter_m"] == pytest.approx(fit["history"][-1]["bubble_diameter_m"])
    assert fit["plane_020"]["central_d32_m"] == pytest.approx(fit["history"][-1]["d32_020_m"])

    # Also verify _run_c4 records the actual executed diameter in trial settings & fitted_bubble_diameter_m.
    executed_diameters.clear()
    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )
    orig_fit = val._fit_inlet_diameter
    monkeypatch.setattr(val, "_fit_inlet_diameter", lambda **kw: orig_fit(**{**kw, "max_iters": 3}))
    ckpt = tmp_path / "nonconv_ckpt.json"
    res = val._run_c4("proj", "ver", "ws", _args(), include_other_flows=False, checkpoint_path=ckpt)
    assert res["passed"] is False
    first_trial = res["completed_trials"][0]
    assert first_trial["fit_converged"] is False
    assert len(first_trial["fit_iterations"]) == 3
    last_exec_d = first_trial["fit_iterations"][-1]["bubble_diameter_m"]
    assert first_trial["fitted_bubble_diameter_m"] == pytest.approx(last_exec_d)
    assert first_trial["settings"]["bubble_diameter_m"] == pytest.approx(last_exec_d)
    assert first_trial["measured"]["plane_020"]["central_d32_m"] == pytest.approx(
        first_trial["fit_iterations"][-1]["d32_020_m"]
    )


@pytest.mark.parametrize("post_stop_state", ["stopped", "stopping"])
def test_c4_suite_expiry_mid_cfd_first_iteration_preserves_active_ids_settings_termination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, post_stop_state: str
) -> None:
    val = _load_iate_val()
    now = [0.0]
    budget = val.SuiteBudget(overall_budget_s=10.0, per_call_ceiling_s=10.0, clock=lambda: now[0])
    ckpt = tmp_path / f"c4_first_iter_{post_stop_state}.json"
    stopped_calls: list[tuple[str, str, str, str]] = []

    monkeypatch.setattr(
        val,
        "_setup_and_mesh",
        lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"),
    )

    fake_design_comps = types.ModuleType("app.modules.workspaces.design_components")
    fake_design_comps.list_design_components = lambda _p, _v: [
        types.SimpleNamespace(id="comp-c4_prades_base", model_dump=lambda: {"id": "comp-c4_prades_base", "revision": 2})
    ]

    fake_generic_cfd = types.ModuleType("app.modules.workspaces.design_generic_cfd")

    class _FakeSetupSet:
        @staticmethod
        def model_validate(payload: dict[str, Any]) -> dict[str, Any]:
            return payload

    poll_count = 0

    def fake_get_run(*_a: Any) -> dict[str, Any]:
        nonlocal poll_count
        poll_count += 1
        if poll_count == 1:
            now[0] += 12.0  # exhaust 10s overall suite budget during first CFD poll
            return {"run_id": "cfd-iter0-run", "state": "running", "reasons": []}
        return {"run_id": "cfd-iter0-run", "state": post_stop_state, "reasons": []}

    def fake_stop_run(p: str, v: str, c: str, r: str) -> dict[str, Any]:
        stopped_calls.append((p, v, c, r))
        return {
            "run_id": r,
            "component_id": c,
            "state": "stopping",
            "stop": "requested",
            "stop_mode": "discard",
            "stop_requested_at": "2026-12-27T11:00:00Z",
        }

    fake_generic_cfd.GenericCfdSetupSet = _FakeSetupSet
    fake_generic_cfd.set_component_generic_cfd_setup = lambda *_a: None
    fake_generic_cfd.start_component_generic_cfd_run = lambda _p, _v, comp_id: {
        "run_id": "cfd-iter0-run",
        "component_id": comp_id,
        "mesh_run_id": "mesh-c4_prades_base",
        "setup_digest": "sha256:setup-iter0",
        "candidate_digest": "sha256:cand-iter0",
        "mesh_setup_digest": "sha256:mesh-setup-iter0",
        "state": "queued",
        "started_at": "2026-12-27T10:59:55Z",
    }
    fake_generic_cfd.get_component_generic_cfd_run = fake_get_run
    fake_generic_cfd.stop_component_generic_cfd_run = fake_stop_run

    fake_case_runs = types.ModuleType("app.modules.bluecad.cfd_pipe.case_runs")
    fake_case_runs._run_dir = lambda _ws, comp_id, run_id: tmp_path / comp_id / run_id

    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_components", fake_design_comps)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_generic_cfd", fake_generic_cfd)
    monkeypatch.setitem(sys.modules, "app.modules.bluecad.cfd_pipe.case_runs", fake_case_runs)
    monkeypatch.setattr(val, "open_data_ws", lambda _p, _v: _NullWsCtx("ws-1"))
    monkeypatch.setattr(val.time, "sleep", lambda _s: None)

    res = val._run_c4(
        "proj",
        "ver",
        "ws",
        _args(timeout_s=10.0, suite_budget_s=10.0),
        include_other_flows=False,
        checkpoint_path=ckpt,
        budget=budget,
    )
    assert stopped_calls == [("proj", "ver", "comp-c4_prades_base", "cfd-iter0-run")]
    assert res["partial"] is True
    assert res["passed"] is False
    assert res["stopped_reason"] == "suite_budget_exhausted"

    disk = json.loads(ckpt.read_text(encoding="utf-8"))
    assert disk["completed_trials"] == []
    active = disk["active_trial"]
    assert active["trial_id"] == "flow_40_base"
    assert active["fit_iterations"] == []
    assert active["identifiers"] == {
        "run_id": "cfd-iter0-run",
        "component_id": "comp-c4_prades_base",
        "mesh_run_id": "mesh-c4_prades_base",
        "setup_digest": "sha256:setup-iter0",
        "candidate_digest": "sha256:cand-iter0",
        "mesh_setup_digest": "sha256:mesh-setup-iter0",
    }
    assert active["settings"]["bubble_diameter_m"] == pytest.approx(0.002355)
    assert active["settings"]["wall_seconds"] == 10
    assert active["termination"]["state"] == post_stop_state
    assert active["termination"]["stop_requested"] is True
    assert active["termination"]["stop_status"] == "requested"
    assert active["termination"]["stop_mode"] == "discard"
    assert active["termination"]["limit"] == {"name": "suite_budget_s", "value": 10.0}
    assert active["active_iteration"]["iter"] == 0
    assert active["active_iteration"]["identifiers"] == active["identifiers"]
    assert active["active_iteration"]["settings"]["bubble_diameter_m"] == pytest.approx(0.002355)
    assert active["active_iteration"]["termination"]["state"] == post_stop_state
    if post_stop_state == "stopping":
        assert active["termination"]["active"] is True
        assert any("remains active" in item for item in disk["limitations"])
    else:
        assert active["termination"]["active"] is False


def _install_fake_mesh_modules(
    monkeypatch: pytest.MonkeyPatch,
    *,
    get_mesh_fn: Any,
    stop_fn: Any | None = None,
    saved_limits_out: list[dict[str, Any]] | None = None,
    mesh_run_id: str = "mesh-run-1",
) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(val, "build_candidate", lambda *_a, **_kw: "cand-1")
    monkeypatch.setattr(val.time, "sleep", lambda _s: None)

    fake_design_comps = types.ModuleType("app.modules.workspaces.design_components")
    fake_design_comps.ComponentCreate = lambda **kw: kw
    fake_design_comps.GeometryAttachment = lambda **kw: kw
    fake_design_comps.create_design_component = lambda _p, _v, _req: types.SimpleNamespace(
        model_dump=lambda: {"id": "comp-mesh-1", "revision": 1}
    )
    fake_design_comps.attach_component_geometry = lambda _p, _v, comp_id, _req: types.SimpleNamespace(
        model_dump=lambda: {"id": comp_id, "revision": 2}
    )
    fake_design_comps.list_design_components = lambda _p, _v: [
        types.SimpleNamespace(id="comp-mesh-1", model_dump=lambda: {"id": "comp-mesh-1", "revision": 3})
    ]
    if stop_fn is not None:
        fake_design_comps.stop_component_cfd_run = stop_fn

    fake_design_mesh = types.ModuleType("app.modules.workspaces.design_mesh")

    class _FakeMeshSetupSet:
        @staticmethod
        def model_validate(payload: dict[str, Any]) -> dict[str, Any]:
            if saved_limits_out is not None:
                saved_limits_out.append(dict(payload["limits"]["values"]))
            return payload

    fake_design_mesh.MeshSetupSet = _FakeMeshSetupSet
    fake_design_mesh.component_mesh_faces = lambda *_a: {
        "candidate_digest": "sha256:cand-mesh-1",
        "solids": [
            {
                "part_id": "column",
                "faces": [
                    {"id": "col-bot", "center": [0.0, 0.0, 0.0]},
                    {"id": "col-top", "center": [0.0, 0.0, 1.0]},
                ],
            },
            {
                "part_id": "sparger",
                "faces": [
                    {"id": "sp-bot", "center": [0.0, 0.0, 0.04]},
                    {"id": "sp-top", "center": [0.0, 0.0, 0.06]},
                ],
            },
        ],
    }
    fake_design_mesh.set_component_mesh_setup = lambda *_a: None
    fake_design_mesh.start_component_mesh_run = lambda _p, _v, comp_id: {
        "run_id": mesh_run_id,
        "component_id": comp_id,
        "state": "queued",
        "setup_digest": "sha256:mesh-setup-1",
        "candidate_digest": "sha256:cand-mesh-1",
    }
    fake_design_mesh.get_component_mesh_run = get_mesh_fn

    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_components", fake_design_comps)
    monkeypatch.setitem(sys.modules, "app.modules.workspaces.design_mesh", fake_design_mesh)


def test_setup_and_mesh_poll_happy_path_and_timeout_supported_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    val = _load_iate_val()
    now = [0.0]

    # 1. Happy-path poll: queued -> running -> finished, with wall_seconds bound saved
    happy_states = iter([
        {"run_id": "mesh-ok", "state": "queued"},
        {"run_id": "mesh-ok", "state": "running"},
        {"run_id": "mesh-ok", "state": "finished", "mesh": {"status": "meshed"}},
    ])
    saved_limits: list[dict[str, Any]] = []
    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=lambda *_a: next(happy_states),
        stop_fn=lambda *_a: {"state": "stopped"},
        saved_limits_out=saved_limits,
        mesh_run_id="mesh-ok",
    )
    happy_budget = val.SuiteBudget(overall_budget_s=100.0, per_call_ceiling_s=100.0, clock=lambda: now[0])
    with val._budget_scope(happy_budget):
        comp, mid = val._setup_and_mesh(
            data_ws="ws-1",
            project_id="p1",
            version_id="v1",
            geometry=val._prades_geometry(),
            label="happy_mesh",
            blocks=[10, 10, 10],
        )
    assert comp["id"] == "comp-mesh-1"
    assert mid == "mesh-ok"
    assert saved_limits[0]["wall_seconds"] == pytest.approx(100.0)

    # 2. Timeout with supported cancellation transitioning to "stopped" (no overall budget exhausted)
    now[0] = 0.0
    stopped_calls: list[tuple[str, str, str, str]] = []
    poll_idx = 0

    def timeout_poll(*_a: Any) -> dict[str, Any]:
        nonlocal poll_idx
        poll_idx += 1
        if poll_idx == 1:
            now[0] += 1900.0  # exceeds 1800s mesh ceiling
            return {"run_id": "mesh-to-stop", "state": "running"}
        return {"run_id": "mesh-to-stop", "state": "stopped", "stop_mode": "discard"}

    def ok_stop(p: str, v: str, c: str, r: str) -> dict[str, Any]:
        stopped_calls.append((p, v, c, r))
        return {"run_id": r, "state": "stopping", "stop": "requested", "stop_mode": "discard"}

    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=timeout_poll,
        stop_fn=ok_stop,
        mesh_run_id="mesh-to-stop",
    )
    per_call_budget = val.SuiteBudget(overall_budget_s=5000.0, per_call_ceiling_s=5000.0, clock=lambda: now[0])
    with val._budget_scope(per_call_budget), pytest.raises(val.MeshRunTimeoutError) as exc_info:
        val._setup_and_mesh(
            data_ws="ws-1",
            project_id="p1",
            version_id="v1",
            geometry=val._prades_geometry(),
            label="timeout_mesh",
            blocks=[10, 10, 10],
        )
    assert isinstance(exc_info.value, RuntimeError)
    assert stopped_calls == [("p1", "v1", "comp-mesh-1", "mesh-to-stop")]
    ctx = exc_info.value.active_context
    assert ctx is not None
    assert ctx["active"] is False
    assert ctx["state"] == "stopped"
    assert ctx["stop_requested"] is True
    assert ctx["identifiers"]["mesh_run_id"] == "mesh-to-stop"
    assert ctx["identifiers"]["component_id"] == "comp-mesh-1"


def test_setup_and_mesh_timeout_active_mesh_and_unavailable_stop_reports_limitation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    val = _load_iate_val()

    # 1. Mesh remains active ("stopping") after supported stop request -> reports limitation & active IDs
    now = [0.0]
    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=lambda *_a: (now.__setitem__(0, now[0] + 2000.0), {"run_id": "mesh-stuck", "state": "running"})[1]
        if now[0] == 0.0
        else {"run_id": "mesh-stuck", "state": "stopping"},
        stop_fn=lambda _p, _v, _c, r: {"run_id": r, "state": "stopping", "stop": "requested"},
        mesh_run_id="mesh-stuck",
    )
    budget1 = val.SuiteBudget(overall_budget_s=5000.0, per_call_ceiling_s=5000.0, clock=lambda: now[0])
    with val._budget_scope(budget1), pytest.raises(val.MeshRunTimeoutError) as exc1:
        val._setup_and_mesh(
            data_ws="ws-1",
            project_id="p1",
            version_id="v1",
            geometry=val._prades_geometry(),
            label="stuck_mesh",
            blocks=[10, 10, 10],
        )
    ctx1 = exc1.value.active_context
    assert ctx1 is not None
    assert ctx1["active"] is True
    assert ctx1["state"] == "stopping"
    assert ctx1["stop_requested"] is True
    assert ctx1["identifiers"]["mesh_run_id"] == "mesh-stuck"
    assert ctx1["identifiers"]["component_id"] == "comp-mesh-1"
    assert any("no OS process killed" in item for item in ctx1["limitations"])

    # 2. Stop endpoint fails/unavailable AND remaining budget < 10s (wall_seconds minimum clamp)
    now[0] = 0.0
    saved_limits: list[dict[str, Any]] = []

    def broken_stop(*_a: Any) -> dict[str, Any]:
        raise RuntimeError("stop route unavailable")

    def always_running(*_a: Any) -> dict[str, Any]:
        now[0] += 5.0
        return {"run_id": "mesh-unavail", "state": "running"}

    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=always_running,
        stop_fn=broken_stop,
        saved_limits_out=saved_limits,
        mesh_run_id="mesh-unavail",
    )
    budget2 = val.SuiteBudget(overall_budget_s=4.0, per_call_ceiling_s=10.0, clock=lambda: now[0])
    with val._budget_scope(budget2), pytest.raises(val.SuiteBudgetExhausted) as exc2:
        val._setup_and_mesh(
            data_ws="ws-1",
            project_id="p1",
            version_id="v1",
            geometry=val._prades_geometry(),
            label="unavail_mesh",
            blocks=[10, 10, 10],
        )
    assert saved_limits[0]["wall_seconds"] == pytest.approx(10.0)
    ctx2 = exc2.value.active_context
    assert ctx2 is not None
    assert ctx2["active"] is True
    assert ctx2["state"] == "running"
    assert ctx2["stop_requested"] is False
    assert "stop route unavailable" in (ctx2["stop_error"] or "")
    assert ctx2["identifiers"]["mesh_run_id"] == "mesh-unavail"
    assert ctx2["identifiers"]["component_id"] == "comp-mesh-1"
    assert any("wall_seconds minimum" in item for item in ctx2["limitations"])
    assert any("cancellation unavailable or failed" in item for item in ctx2["limitations"])


def test_c4_mesh_budget_expiry_preserves_active_mesh_and_ids_in_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    now = [0.0]
    ckpt = tmp_path / "c4_mesh_expiry_ckpt.json"

    def poll_mesh(*_a: Any) -> dict[str, Any]:
        if now[0] == 0.0:
            now[0] += 15.0  # exceeds 12s budget during c4_prades_base mesh
            return {"run_id": "mesh-c4-exp", "state": "running"}
        return {"run_id": "mesh-c4-exp", "state": "stopping"}

    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=poll_mesh,
        stop_fn=lambda _p, _v, _c, r: {"run_id": r, "state": "stopping", "stop": "requested"},
        mesh_run_id="mesh-c4-exp",
    )
    budget = val.SuiteBudget(overall_budget_s=12.0, per_call_ceiling_s=12.0, clock=lambda: now[0])
    res = val._run_c4(
        "proj",
        "ver",
        "ws",
        _args(timeout_s=12.0, suite_budget_s=12.0),
        include_other_flows=False,
        checkpoint_path=ckpt,
        budget=budget,
    )
    assert res["partial"] is True
    assert res["passed"] is False
    assert res["stopped_reason"] == "suite_budget_exhausted"
    assert res["active_mesh"]["active"] is True
    assert res["active_mesh"]["state"] == "stopping"
    assert res["active_mesh"]["identifiers"]["mesh_run_id"] == "mesh-c4-exp"
    assert res["active_mesh"]["identifiers"]["component_id"] == "comp-mesh-1"
    assert any("remains active" in item for item in res["limitations"])

    disk = json.loads(ckpt.read_text(encoding="utf-8"))
    assert disk["active_mesh"]["active"] is True
    assert disk["active_mesh"]["identifiers"]["mesh_run_id"] == "mesh-c4-exp"
    assert disk["active_mesh"]["termination"]["limit"] == {"name": "suite_budget_s", "value": 12.0}


def test_c4_clears_active_mesh_after_clean_mesh_before_mid_cfd_expiry(
    monkeypatch, tmp_path: Path
) -> None:
    """A finished mesh must not linger as stale active_mesh when a later CFD run hits budget expiry."""
    val = _load_iate_val()
    ckpt = tmp_path / "c4_checkpoint.json"
    now = [0.0]

    _install_fake_mesh_modules(
        monkeypatch,
        get_mesh_fn=lambda _p, _v, _c, r: {
            "run_id": r,
            "state": "finished",
            "mesh": {"status": "meshed"},
        },
        stop_fn=lambda _p, _v, _c, r: {"run_id": r, "state": "finished", "stop": "noop"},
        mesh_run_id="mesh-clean-1",
    )

    def fake_cfd_budget_expiry(**kwargs):
        now[0] += 50.0
        raise val.SuiteBudgetExhausted(
            "suite time budget exhausted during CFD run (run_id=cfd-mid-1)",
            active_context={
                "kind": "cfd",
                "active": False,
                "state": "cancelled",
                "identifiers": {"run_id": "cfd-mid-1", "component_id": "comp-mesh-1", "mesh_run_id": "mesh-clean-1"},
                "settings": {"bubble_diameter_m": 0.004},
                "failure_reasons": ["suite_budget_exhausted: 30s"],
                "observable_errors": [],
                "termination": {"state": "cancelled", "active": False},
            },
        )

    monkeypatch.setattr(val, "_run_cfd", fake_cfd_budget_expiry)
    budget = val.SuiteBudget(overall_budget_s=30.0, per_call_ceiling_s=30.0, clock=lambda: now[0])
    res = val._run_c4(
        "proj",
        "ver",
        "ws",
        _args(timeout_s=30.0, suite_budget_s=30.0),
        include_other_flows=False,
        checkpoint_path=ckpt,
        budget=budget,
    )
    assert res["partial"] is True
    assert res["stopped_reason"] == "suite_budget_exhausted"
    assert "active_mesh" not in res
    assert res["active_run"]["identifiers"]["run_id"] == "cfd-mid-1"

    disk = json.loads(ckpt.read_text(encoding="utf-8"))
    assert "active_mesh" not in disk
    assert disk["active_run"]["identifiers"]["run_id"] == "cfd-mid-1"



@pytest.mark.parametrize(
    ("base", "fine", "control", "control_fit", "sensitivities", "expected"),
    [
        (1.20, 1.30, 1.0, True, None, "miss"),
        (0.80, 1.20, 1.0, True, None, "does not decide"),
        (1.00, 1.20, 1.0, True, "complete", "does not decide"),
        (1.00, 1.00, None, True, "complete", "does not decide"),
        (1.00, 1.00, 1.0, False, "complete", "does not decide"),
        (None, 1.00, 1.0, True, None, "does not decide"),
        (1.00, 1.00, 1.0, True, None, "does not decide"),
        (1.00, 1.00, 1.0, True, "complete", "pass"),
    ],
)
def test_c4_verdict_mesh_control_and_sensitivity_requirements(
    base, fine, control, control_fit, sensitivities, expected,
):
    val = _load_iate_val()
    plane = lambda value: {"central_d32_m": value, "half_window_rel_diff": 0.01}  # noqa: E731
    sensitivity_set = (
        {f"s{i}": {"fit_converged": True, "rel_shift_from_base": 0.01} for i in range(5)}
        if sensitivities else None
    )
    result = val._criterion4_flow_verdict(
        flow=100, target_070=1.0, fit_base_ok=True, fit_fine_ok=True,
        p070_base=plane(base), p070_fine=plane(fine), control_d32_070=control,
        control_fit_ok=control_fit, sensitivities=sensitivity_set,
    )
    assert result["verdict"] == expected


class _FakeC4:
    """A deterministic Criterion 4 product chain: every trial fits in two iterations."""

    def __init__(self, val: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.val, self.monkeypatch, self.tmp_path = val, monkeypatch, tmp_path
        self.calls = 0
        self.suite = ""
        self.stop_at_run: int | None = None
        self.stop_at_070: int | None = None
        self.mesh_overrides: dict[str, str] = {}
        monkeypatch.setattr(val, "_setup_and_mesh",
                            lambda **kw: ({"id": f"comp-{kw['label']}", "revision": 1}, f"mesh-{kw['label']}"))
        monkeypatch.setattr(val, "_current_mesh", self.current_mesh)
        monkeypatch.setattr(val, "_run_cfd", self.run_cfd)
        monkeypatch.setattr(val, "_plane_d32", self.plane)
        monkeypatch.setattr(val, "_case_complete", lambda case, _settings: (case / "meta.json").is_file())
        from app.modules.bluecad.cfd_pipe import euler_euler_execution, mesh_reading
        monkeypatch.setattr(mesh_reading, "read_polymesh", lambda _path: {})
        monkeypatch.setattr(euler_euler_execution, "validate_iate_written_fields", lambda *_args: [])

    def current_mesh(self, _p: str, _v: str, _component: Any, mesh_id: str) -> dict[str, Any]:
        return {"candidate_digest": f"sha256:cand-{mesh_id}",
                "mesh_setup_digest": self.mesh_overrides.get(mesh_id, f"sha256:setup-{mesh_id}"), "cells": 1000}

    def run_cfd(self, **kwargs: Any) -> tuple[dict[str, Any], Path]:
        self.calls += 1
        if self.calls == self.stop_at_run:
            raise KeyboardInterrupt
        run_id = f"{self.suite}-run-{self.calls}"
        component_id, mesh_id, values = kwargs["component"]["id"], kwargs["mesh_id"], kwargs["values"]
        case = self.tmp_path / self.suite / "data/workspaces/ws/design_cfd_runs" / component_id / run_id / "case"
        case.mkdir(parents=True)
        (case / "meta.json").write_text(json.dumps({
            "d": values["bubble_diameter_m"], "off": values.get("iate_source_wake_entrainment") == "no",
            "call": self.calls,
        }), encoding="utf-8")
        mesh = self.current_mesh("p", "v", None, mesh_id)
        detail = _fake_detail(run_id=run_id, component_id=component_id, mesh_run_id=mesh_id,
                              observables={"dispersion_gas_holdup": 0.02, "final_time_s": 60.0})
        detail.update(candidate_digest=mesh["candidate_digest"], mesh_setup_digest=mesh["mesh_setup_digest"],
                      setup_digest=self.val._expected_setup_digest(values))
        return detail, case

    def plane(self, case: Path, z: float, *_a: Any, **_kw: Any) -> dict[str, Any]:
        meta = json.loads((case / "meta.json").read_text(encoding="utf-8"))
        if z == self.val.PRADES_PLANE_020_M:
            return {"central_d32_m": meta["d"] * 1.05, "half_window_rel_diff": 0.01}
        if meta["call"] == self.stop_at_070:
            raise KeyboardInterrupt
        flow_100 = meta["d"] > 0.0028
        value = 0.003212 if flow_100 else (0.002373 if meta["off"] else 0.002704)
        return {"central_d32_m": value, "half_window_rel_diff": 0.01}

    def run(self, suite: str, *, resume: Any = None, args: Namespace | None = None) -> dict[str, Any]:
        self.suite, self.calls = suite, 0
        evidence = self.tmp_path / suite / "evidence"
        self.monkeypatch.setenv("JARVISOS_DATA_ROOT", str(self.tmp_path / suite / "data"))
        self.monkeypatch.setattr(self.val, "_git_head", lambda: f"head-{suite}")
        return self.val._run_c4("proj", "ver", "ws", args or _args(),
                                checkpoint_path=evidence / "c4_checkpoint.json", resume=resume)

    def interrupted(self, suite: str, *, run: int | None = None, plane_070_of_run: int | None = None) -> Path:
        self.stop_at_run, self.stop_at_070 = run, plane_070_of_run
        with pytest.raises(KeyboardInterrupt):
            self.run(suite)
        self.stop_at_run = self.stop_at_070 = None
        return self.tmp_path / suite / "evidence"


def _tree(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def _verdicts(result: dict[str, Any]) -> dict[int, tuple[str, str]]:
    return {flow: (item["verdict"], item["reason"]) for flow, item in result["flows"].items()}


def test_c4_resume_reuses_matching_runs_without_writing_to_the_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    reference = fake.run("whole")
    total = fake.calls
    assert total == 40  # 16 deciding trials, 3 supporting flows and the vanLeer comparison, two iterations each
    assert reference["passed"] is True
    assert reference["outcome"] == "completed_pass"

    # Base and fine are complete; the control is interrupted in its second fit iteration.
    earlier = fake.interrupted("first", run=6)
    source_checkpoint = json.loads((earlier / "c4_checkpoint.json").read_text(encoding="utf-8"))
    assert source_checkpoint["partial"] is True
    assert source_checkpoint["data_root"] == str(tmp_path / "first/data")
    before = _tree(tmp_path / "first")

    resumed = fake.run("second", resume=val.ResumeSource(earlier))
    assert fake.calls == total - 5, resumed["resume"]["rerun"][:3]  # the interrupted iteration runs again
    assert _tree(tmp_path / "first") == before
    assert _verdicts(resumed) == _verdicts(reference)
    assert resumed["passed"] is reference["passed"]
    assert resumed["outcome"] == reference["outcome"]
    assert resumed["partial"] is False

    summary = resumed["resume"]
    assert summary["from"] == "evidence"
    assert summary["reused_iterations"] == 5
    assert summary["reused_trials"] == ["flow_40_base", "flow_40_fine"]
    assert summary["heads"] == ["head-first", "head-second"]
    assert summary["rerun"][0] == {"trial_id": "flow_40_control_sources_off", "iter": 1,
                                   "reason": "no finished run is recorded for this iteration"}

    trials = {trial["trial_id"]: trial for trial in resumed["completed_trials"]}
    base, source_base = trials["flow_40_base"], source_checkpoint["completed_trials"][0]
    assert base["reused_from"] == {"evidence": "evidence", "head": "head-first"}
    assert base["completed_at"] == source_base["completed_at"]
    assert base["plane_070_from"] == "retained_case"
    for new, old in zip(base["fit_iterations"], source_base["fit_iterations"], strict=True):
        assert new["identifiers"] == old["identifiers"]
        assert new["checkpointed_at"] == old["checkpointed_at"]
        assert new["head"] == "head-first"
        assert new["data_root"] == str(tmp_path / "first/data")
        assert new["fields_from"] == "retained_case"
    control = trials["flow_40_control_sources_off"]
    assert control["reused_iterations"] == 1
    assert "reused_from" not in control
    assert control["fit_iterations"][1]["head"] == "head-second"


@pytest.mark.parametrize("diagnostic", ["reasons", "observable_errors"])
def test_c4_finished_run_with_diagnostics_cannot_decide(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, diagnostic: str,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    original = fake.run_cfd

    def diagnosed(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        detail, case = original(**kwargs)
        if fake.calls == 1:
            detail[diagnostic] = ["invalid early write"]
        return detail, case

    monkeypatch.setattr(val, "_run_cfd", diagnosed)
    result = fake.run("diagnosed")
    base = result["completed_trials"][0]
    assert base["fit_converged"] is False
    assert base["fit_iterations"][0]["state"] == "finished"
    assert base["fit_iterations"][0]["d32_020_m"] is None
    assert base["fit_iterations"][0]["failure_reasons" if diagnostic == "reasons" else diagnostic]
    assert result["flows"][40]["verdict"] == "does not decide"


@pytest.mark.parametrize("case_error", ["incomplete averaging window", "invalid IATE fields: d.air malformed"])
def test_c4_fresh_bad_writes_cannot_decide(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case_error: str,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    original = val._c4_case_error

    def incomplete(case: Path, settings: Mapping[str, Any]) -> str | None:
        return case_error if "run-1" in str(case) else original(case, settings)

    monkeypatch.setattr(val, "_c4_case_error", incomplete)
    result = fake.run("incomplete")
    first = result["completed_trials"][0]["fit_iterations"][0]
    assert first["failure_reasons"] == [f"c4_case:{case_error}"]
    assert result["flows"][40]["verdict"] == "does not decide"


def test_c4_resume_rejects_finished_run_with_recorded_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    earlier = fake.interrupted("first", run=5)
    path = earlier / "c4_checkpoint.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    checkpoint["completed_trials"][0]["fit_iterations"][0]["observable_errors"] = ["invalid early write"]
    path.write_text(json.dumps(checkpoint), encoding="utf-8")

    resumed = fake.run("second", resume=val.ResumeSource(earlier))
    assert resumed["resume"]["rerun"][0] == {
        "trial_id": "flow_40_base", "iter": 0,
        "reason": "the recorded run has failure reasons or observable errors",
    }
    assert resumed["completed_trials"][0]["fit_iterations"][0].get("reused_from") is None


def test_c4_nominal_run_digest_ignores_elapsed_budget_but_keeps_settings_identity() -> None:
    val = _load_iate_val()
    now = [0.0]
    budget = val.SuiteBudget(overall_budget_s=90.0, per_call_ceiling_s=120.0, clock=lambda: now[0])
    values = val._prades_base_settings(40, _args(timeout_s=120.0))
    first = val._nominal_run_values(values, timeout_s=120.0, budget=budget)
    first_digest = val._expected_setup_digest(values, timeout_s=120.0, budget=budget)
    now[0] = 50.0
    assert budget.next_call_timeout_s(120.0) == pytest.approx(40.0)
    assert val._nominal_run_values(values, timeout_s=120.0, budget=budget) == first
    assert val._expected_setup_digest(values, timeout_s=120.0, budget=budget) == first_digest
    changed = {**values, "processors": 2}
    assert val._expected_setup_digest(changed, timeout_s=120.0, budget=budget) != first_digest


def test_c4_resume_runs_again_whatever_does_not_match_by_digest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    earlier = fake.interrupted("first", run=5)  # base and fine complete, same trial names on resume

    fake.mesh_overrides = {"mesh-c4_prades_base": "sha256:another-mesh-setup"}
    resumed = fake.run("second", resume=val.ResumeSource(earlier))
    assert resumed["resume"]["reused_trials"] == ["flow_40_fine"]
    assert resumed["resume"]["reused_iterations"] == 2
    assert resumed["resume"]["rerun"][0] == {"trial_id": "flow_40_base", "iter": 0,
                                             "reason": "mesh setup digest differs"}
    fake.mesh_overrides = {}

    changed = fake.run("third", resume=val.ResumeSource(earlier), args=_args(processors=2))
    assert changed["resume"]["reused_iterations"] == 0
    assert fake.calls == 40
    assert changed["resume"]["rerun"][0]["reason"] == "run setup digest differs (settings: processors)"


def test_c4_resume_requires_retained_fields_even_with_complete_recorded_numbers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    # Interrupted while reading the 0.70 m plane of the control: its converged iteration is recorded without it.
    earlier = fake.interrupted("first", plane_070_of_run=6)

    retained = fake.run("second", resume=val.ResumeSource(earlier))
    assert retained["resume"]["reused_iterations"] == 6
    assert fake.calls == 40 - 6

    shutil.rmtree(tmp_path / "first/data")
    gone = fake.run("third", resume=val.ResumeSource(earlier))
    assert gone["resume"]["reused_iterations"] == 0
    assert gone["resume"]["rerun"][0] == {
        "trial_id": "flow_40_base", "iter": 0,
        "reason": "the case is not retained; written fields cannot be validated",
    }
    base = gone["completed_trials"][0]
    assert "reused_from" not in base
    assert base["measured"]["plane_070"]["central_d32_m"] == pytest.approx(0.002704)
    assert _verdicts(gone) == _verdicts(retained)


def test_c4_resume_older_evidence_data_root_and_unfinished_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    earlier = fake.interrupted("first", run=5)
    path = earlier / "c4_checkpoint.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    del checkpoint["data_root"], checkpoint["head"]
    for trial in checkpoint["completed_trials"]:
        for record in trial["fit_iterations"]:
            del record["data_root"], record["head"]
    checkpoint["completed_trials"][1]["fit_iterations"][1]["state"] = "failed"
    path.write_text(json.dumps(checkpoint), encoding="utf-8")
    (earlier / "summary.json").write_text(json.dumps({"head": "head-old"}), encoding="utf-8")

    without = fake.run("second", resume=val.ResumeSource(earlier))
    assert without["resume"]["reused_iterations"] == 0
    assert without["resume"]["rerun"][0]["reason"] == "the case is not retained; written fields cannot be validated"

    found = fake.run("third", resume=val.ResumeSource(earlier, tmp_path / "first/data"))
    first = found["completed_trials"][0]["fit_iterations"][0]
    assert first["fields_from"] == "retained_case"
    assert first["reused_from"]["head"] == "head-old"
    assert found["resume"]["source_head"] == "head-old"
    assert found["resume"]["rerun"][0] == {
        "trial_id": "flow_40_fine", "iter": 1, "reason": "the recorded run did not finish (state failed)",
    }


def test_case_complete_requires_mesh_and_the_whole_averaging_window(tmp_path: Path) -> None:
    val = _load_iate_val()
    settings = val._prades_base_settings(40, _args())
    case = tmp_path / "case"
    (case / "constant/polyMesh").mkdir(parents=True)
    (case / "constant/polyMesh/points").write_text("", encoding="utf-8")
    for index in range(40, 121):
        directory = case / f"{index * 0.5:g}"
        directory.mkdir()
        (directory / "alpha.air").write_text("", encoding="utf-8")
        (directory / "d.air").write_text("", encoding="utf-8")
    assert val._case_complete(case, settings) is True
    for missing in ("60", "40.5", "20"):
        (case / missing / "d.air").unlink()
        assert val._case_complete(case, settings) is False
        (case / missing / "d.air").write_text("", encoding="utf-8")


def test_case_complete_tolerates_bounded_runtime_write_jitter(tmp_path: Path) -> None:
    val = _load_iate_val()
    settings = val._prades_base_settings(40, _args())
    assert settings["averaging_start_s"] == 20.0
    assert settings["end_time_s"] == 60.0
    assert settings["write_interval_s"] == 0.5
    assert settings["max_delta_t_s"] == 0.02

    def build_case(name: str, times: list[float]) -> Path:
        case = tmp_path / name
        (case / "constant/polyMesh").mkdir(parents=True)
        (case / "constant/polyMesh/points").write_text("", encoding="utf-8")
        for t in times:
            directory = case / f"{t:.6f}"
            directory.mkdir()
            (directory / "alpha.air").write_text("", encoding="utf-8")
            (directory / "d.air").write_text("", encoding="utf-8")
        return case

    base = [20.0 + index * 0.5 for index in range(81)]
    jittered = [
        19.997 if idx == 0 else (60.002 if idx == 80 else t + (0.005 if idx % 2 else -0.005))
        for idx, t in enumerate(base)
    ]
    complete = build_case("jittered", jittered)
    assert val._case_complete(complete, settings) is True

    # Missing a single intermediate write must still fail.
    missing_mid = build_case("missing_mid", [t for idx, t in enumerate(jittered) if idx != 41])
    assert val._case_complete(missing_mid, settings) is False

    # Missing alpha.air or polyMesh/points must still fail.
    missing_alpha = build_case("missing_alpha", jittered)
    (missing_alpha / f"{jittered[41]:.6f}" / "alpha.air").unlink()
    assert val._case_complete(missing_alpha, settings) is False
    (complete / "constant/polyMesh/points").unlink()
    assert val._case_complete(complete, settings) is False

    # Truncated window (missing start or end) must still fail.
    assert val._case_complete(build_case("no_start", jittered[1:]), settings) is False
    assert val._case_complete(build_case("no_end", jittered[:-1]), settings) is False

    # Jitter exceeding max_delta_t_s (and even the 0.25 * interval cap) must fail.
    excess = list(jittered)
    excess[41] = base[41] + 0.2
    excess_case = build_case("excess_jitter", excess)
    assert val._case_complete(excess_case, settings) is False
    assert val._case_complete(excess_case, {**settings, "max_delta_t_s": 0.5}) is False


def test_plane_d32_includes_jittered_boundary_writes_within_time_tol(tmp_path: Path) -> None:
    val = _load_iate_val()
    settings = val._prades_base_settings(40, _args())
    case = tmp_path / "case"
    _write_minimal_polymesh(case / "constant/polyMesh", z_edges=[0.0, 0.5, 1.0])
    # Center the mesh on (0, 0) so cell centers fall inside the central +/-0.10 m box.
    points_path = case / "constant/polyMesh/points"
    shifted = points_path.read_text(encoding="utf-8")
    for old, new in (("(0.0 0.0 ", "(-0.5 -0.5 "), ("(1.0 0.0 ", "(0.5 -0.5 "),
                     ("(1.0 1.0 ", "(0.5 0.5 "), ("(0.0 1.0 ", "(-0.5 0.5 ")):
        shifted = shifted.replace(old, new)
    points_path.write_text(shifted, encoding="utf-8")
    # Place one write just before start (19.997) and one just after end (60.002).
    for t_name, d_val in (("19.997", "0.004"), ("60.002", "0.008")):
        tdir = case / t_name
        tdir.mkdir()
        (tdir / "alpha.air").write_text("internalField uniform 0.05;\n", encoding="utf-8")
        (tdir / "d.air").write_text(f"internalField uniform {d_val};\n", encoding="utf-8")

    tol = val._window_write_tol(settings)
    strict = val._plane_d32(case, 0.25, 0.1, 20.0, 60.0)
    assert strict["central_d32_m"] is None
    assert strict["slab_reason"] == "no_time_samples"

    tolerant = val._plane_d32(case, 0.25, 0.1, 20.0, 60.0, time_tol=tol)
    assert tolerant["half1_d32_m"] == pytest.approx(0.004)
    assert tolerant["half2_d32_m"] == pytest.approx(0.008)
    assert tolerant["central_d32_m"] is not None
    assert tolerant["slab_reason"] is None


@pytest.mark.parametrize(("name", "bad_value"), [("kappai.air", "-1"), ("d.air", "0")])
def test_resume_rejects_invalid_inlet_field_even_with_matching_digests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, bad_value: str,
) -> None:
    val = _load_iate_val()
    case = tmp_path / "case"
    _write_minimal_polymesh(case / "constant/polyMesh", z_edges=[0.0, 1.0])
    for field in ("kappai.air", "d.air"):
        value = bad_value if field == name else "1"
        (case / "1").mkdir(exist_ok=True)
        (case / "1" / field).write_text(
            "internalField uniform 1; boundaryField { inlet { type fixedValue; value uniform "
            f"{value}; }} }}\n", encoding="utf-8",
        )
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    record = {"state": "finished", "generation": val._generation_fingerprint(), "identifiers": {
        "candidate_digest": "c", "mesh_setup_digest": "m", "setup_digest": "s",
    }, "plane_020": {"central_d32_m": 0.003, "half_window_rel_diff": 0.01}}
    (evidence / "c4_checkpoint.json").write_text(json.dumps({
        "completed_trials": [{"trial_id": "trial", "fit_iterations": [record], "measured": {
            "plane_070": {"central_d32_m": 0.003, "half_window_rel_diff": 0.01},
        }}],
    }), encoding="utf-8")
    source = val.ResumeSource(evidence)
    monkeypatch.setattr(source, "_find_case", lambda _record: (case, tmp_path))
    monkeypatch.setattr(val, "_case_complete", lambda *_args: True)
    hit, reason = source.reuse(trial_id="trial", iteration=0, digests=("c", "m", "s"),
                               settings=val._prades_base_settings(40, _args()),
                               d_slice=0.1, cells=1)
    assert hit is None
    assert reason is not None and f"{name} inlet patch" in reason


def test_main_partial_until_complete_outcome_and_resume_usage_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    val = _load_iate_val()
    reg = tmp_path / "reg.yaml"
    reg.write_text("tools: {}\n", encoding="utf-8")

    class _Conn:
        def execute(self, *_a: Any) -> Any:
            return types.SimpleNamespace(fetchone=lambda: ("data-ws-1",))

        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    def dumped(**values: Any) -> Any:
        return types.SimpleNamespace(model_dump=lambda: values)

    for name, members in (
        ("app.core.database", {"initialize_database": lambda: None, "open_sqlite_connection": lambda **_kw: _Conn()}),
        ("app.modules.bluecad.cfd_pipe.mesh_limits", {
            "read_host": lambda _p: types.SimpleNamespace(available_memory_bytes=1),
            "host_ceilings": lambda _r: {"memory_bytes": 1}}),
        ("app.modules.workspaces.design_versions",
         {"list_design_versions": lambda _w: dumped(active_version_id="ver-1")}),
        ("app.modules.workspaces.models", {"WorkspaceCreate": lambda **kw: kw}),
        ("app.modules.workspaces.routes", {"create_workspace_endpoint": lambda _r: dumped(id="ws-1")}),
    ):
        module = types.ModuleType(name)
        module.__dict__.update(members)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(val, "check_host_memory", lambda *_a: None)
    for key in _MAIN_ENV_KEYS:
        monkeypatch.setenv(key, "before")

    def main(evidence: Path, *extra: str) -> int:
        monkeypatch.setattr(sys, "argv", ["prog", str(evidence), "--registry", str(reg), *extra])
        with _isolate_main_env():
            return val.main()

    seen: dict[str, Any] = {}
    verdict = ["miss"]

    def fake_c4(*_a: Any, **_kw: Any) -> dict[str, Any]:
        seen.update(json.loads((tmp_path / "ev/summary.json").read_text(encoding="utf-8")))
        return {"passed": False, "partial": False, "flows": {40: {"verdict": verdict[0]}}}

    monkeypatch.setattr(val, "_run_c4", fake_c4)
    for flow_verdict, outcome in (("miss", "completed_miss"), ("does not decide", "completed_undecided")):
        verdict[0] = flow_verdict
        assert main(tmp_path / "ev", "--suite", "c4") == 1
        assert (seen["partial"], seen["outcome"]) == (True, "incomplete")  # what a killed suite leaves on disk
        assert seen["data_root"] and "head" in seen
        summary = json.loads((tmp_path / "ev/summary.json").read_text(encoding="utf-8"))
        assert (summary["partial"], summary["outcome"], summary["resumed"]) == (False, outcome, False)

    def broken(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("mesh failed")

    monkeypatch.setattr(val, "_run_c4", broken)
    assert main(tmp_path / "broken", "--suite", "c4") == 1
    failed = json.loads((tmp_path / "broken/summary.json").read_text(encoding="utf-8"))
    assert (failed["partial"], failed["outcome"]) == (True, "incomplete")

    earlier = tmp_path / "earlier"
    earlier.mkdir()
    (earlier / "c4_checkpoint.json").write_text(json.dumps({"data_root": str(tmp_path / "old")}), encoding="utf-8")
    before = _tree(earlier)
    resume = ("--resume-from", str(earlier))
    for evidence, extra in (
        (tmp_path / "u1", ("--suite", "c3", *resume)),
        (tmp_path / "u2", ("--suite", "all", *resume)),
        (tmp_path / "u3", ("--suite", "c4", "--resume-data-root", str(tmp_path))),
        (tmp_path / "u4", ("--suite", "c4", "--resume-from", str(tmp_path / "nothing"))),
        (earlier, ("--suite", "c4", *resume)),
        (tmp_path / "old/inside", ("--suite", "c4", *resume)),
    ):
        with pytest.raises(SystemExit) as stopped:
            main(evidence, *extra)
        assert stopped.value.code == 2, extra
    assert _tree(earlier) == before
    assert not (tmp_path / "old").exists()


def test_main_fixtures_do_not_leak_env_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Causal regression: neither val.main() test fixture may leak mutated env keys on exit."""
    for key in _MAIN_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "sentinel-data"))
    monkeypatch.setenv("LANG", "C.UTF-8")
    before = {key: os.environ.get(key) for key in _MAIN_ENV_KEYS}

    for idx, test_fn in enumerate((
        test_main_cli_suite_budget_partial_stop_and_invalid_budget,
        test_main_partial_until_complete_outcome_and_resume_usage_errors,
    )):
        case_dir = tmp_path / f"case_{idx}"
        case_dir.mkdir()
        with pytest.MonkeyPatch.context() as mp:
            test_fn(mp, case_dir)
        after = {key: os.environ.get(key) for key in _MAIN_ENV_KEYS}
        assert after == before, f"{test_fn.__name__} leaked env keys: {before!r} -> {after!r}"

    # Verify _isolate_main_env restores all keys on exception / SystemExit too.
    with pytest.raises(RuntimeError, match="boom"):
        with _isolate_main_env():
            for key in _MAIN_ENV_KEYS:
                os.environ[key] = "leaked"
            raise RuntimeError("boom")
    assert {key: os.environ.get(key) for key in _MAIN_ENV_KEYS} == before


def test_c3_attempt_list_and_only_defaults_can_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(val, "_setup_and_mesh", lambda **_kw: ({"id": "comp", "revision": 1}, "mesh"))
    sources = ("iate_source_wake_entrainment", "iate_source_random_coalescence", "iate_source_turbulent_breakup")
    seen: list[tuple[tuple[str | None, ...], str, bool]] = []
    passing_call = [1]

    def fake_run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        values = kwargs["values"]
        seen.append((tuple(values.get(key) for key in sources), values["iate_convection_scheme"],
                     bool({"iate_residual_alpha", "gas_residual_alpha"} & set(values))))
        return _fake_detail(run_id=f"r{len(seen)}"), tmp_path

    monkeypatch.setattr(val, "_run_cfd", fake_run_cfd)
    monkeypatch.setattr(val, "_check_euler_run", lambda detail, *_a, **_kw: {
        "passed": detail["run_id"] == f"r{passing_call[0]}", "state": "finished", "checks": {}, "alpha_min": 0,
        "final_time_s": 40.0, "obs": {}, "run_identifiers": {"run_id": detail["run_id"]}, "failure_reasons": [],
        "observable_errors": [], "termination": {},
    })
    defaults = ((None,) * 3, "upwind", False)
    result = val._run_c3("proj", "ver", "ws", _args())
    assert seen == [defaults]
    assert result["passed"] is True
    assert result["used_step"] == "tutorial_defaults"
    assert result["convection_scheme"] == "upwind"

    for passing, sources_off_passed in ((2, True), (0, False)):
        seen.clear()
        passing_call[0] = passing
        failed = val._run_c3("proj", "ver", "ws", _args())
        assert seen == [defaults, (("no",) * 3, "upwind", False)]
        assert failed["passed"] is False
        assert failed["used_step"] is None
        assert failed["sources_off_passed"] is sources_off_passed
        assert failed["run_identifiers"] == {"run_id": "r1"}


@pytest.mark.parametrize("comparison_end", ["runs", "diverges", "raises", "budget"])
def test_c4_vanleer_comparison_never_decides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, comparison_end: str
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    run_cfd = fake.run_cfd
    schemes: list[str] = []

    def run(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        schemes.append(kwargs["values"]["iate_convection_scheme"])
        if schemes[-1] == "vanLeer":
            if comparison_end == "raises":
                raise RuntimeError("solver refused")
            if comparison_end == "budget":
                raise val.SuiteBudgetExhausted("budget", active_context={"kind": "generic_flow", "active": False})
        detail, case = run_cfd(**kwargs)
        if schemes[-1] == "vanLeer" and comparison_end == "diverges":
            detail.update(state="failed", status="refused", reasons=["kappai negative"])
        return detail, case

    monkeypatch.setattr(val, "_run_cfd", run)
    result = fake.run("cmp")

    first = schemes.index("vanLeer")
    assert set(schemes[:first]) == {"upwind"} and set(schemes[first:]) == {"vanLeer"}
    assert result["partial"] is False and result["passed"] is True
    assert _verdicts(result)[40][0] == "pass" and _verdicts(result)[100][0] == "pass"
    assert len(result["flows"][40]["sensitivities"]) == 5
    comparison = result["scheme_comparison"]
    assert comparison["decides"] is False
    checkpoint = json.loads((tmp_path / "cmp/evidence/c4_checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["status"] == "completed" and checkpoint["active_trial"] is None
    if comparison_end == "runs":
        assert comparison["rel_shift_from_upwind"] == 0.0
    elif comparison_end == "diverges":
        assert comparison["failure_reasons"] and comparison["fit_converged"] is False
    else:
        assert comparison["error"].startswith(("RuntimeError", "SuiteBudgetExhausted"))
        assert comparison["interrupted_trial"]["variant"] == "convection_vanleer"



@pytest.mark.parametrize("recorded", [None, "sha256:other-code"])
def test_c4_resume_refuses_runs_of_unknown_or_different_generation_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, recorded: str | None,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    earlier = fake.interrupted("first", run=5)
    path = earlier / "c4_checkpoint.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    for trial in checkpoint["completed_trials"]:
        for record in trial["fit_iterations"]:
            record.pop("generation")
            if recorded:
                record["generation"] = recorded
    path.write_text(json.dumps(checkpoint), encoding="utf-8")

    resumed = fake.run("second", resume=val.ResumeSource(earlier))
    assert resumed["resume"]["reused_iterations"] == 0
    assert fake.calls == 40
    assert resumed["resume"]["rerun"][0]["reason"].startswith("the generation code or tool registry differs")


def test_c4_run_is_not_reusable_when_the_code_changes_while_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    original = fake.run_cfd

    def edited_during_second_run(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        monkeypatch.setattr(val, "_generation_fingerprint", lambda: "sha256:after" if fake.calls == 2 else "sha256:at")
        return original(**kwargs)

    monkeypatch.setattr(val, "_generation_fingerprint", lambda: "sha256:at")
    monkeypatch.setattr(val, "_run_cfd", edited_during_second_run)
    result = fake.run("edited")
    records = [item for trial in result["completed_trials"] for item in trial["fit_iterations"]]
    assert [item.get("generation") for item in records[:4]] == ["sha256:at", None, "sha256:at", "sha256:at"]


def test_generation_fingerprint_follows_code_and_tool_registry_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    app = tmp_path / "backend/app/modules"
    (app / "bluecad/cfd_pipe").mkdir(parents=True)
    (app / "workspaces").mkdir()
    for name in ("design_components.py", "design_mesh.py", "design_generic_cfd.py"):
        (app / "workspaces" / name).write_text("", encoding="utf-8")
    generator = app / "bluecad/cfd_pipe/generator.py"
    generator.write_text("a = 1\n", encoding="utf-8")
    registry = tmp_path / "registry.yaml"
    registry.write_text("pin: 1\n", encoding="utf-8")
    monkeypatch.setattr(val, "ROOT", tmp_path)
    monkeypatch.setenv("JARVISOS_BLUECAD_TOOL_REGISTRY", str(registry))

    first = val._generation_fingerprint()
    (tmp_path / "unrelated.md").write_text("new commit", encoding="utf-8")
    copy = tmp_path / "copy.yaml"
    copy.write_bytes(registry.read_bytes())
    monkeypatch.setenv("JARVISOS_BLUECAD_TOOL_REGISTRY", str(copy))
    assert val._generation_fingerprint() == first
    generator.write_text("a = 2\n", encoding="utf-8")
    changed_code = val._generation_fingerprint()
    assert changed_code != first
    copy.write_text("pin: 2\n", encoding="utf-8")
    assert val._generation_fingerprint() != changed_code


def test_c4_supporting_flows_are_required_to_be_shown_but_their_values_do_not_decide(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    shown = fake.run("shown")
    # The fake's supporting values are far from the measured ones and the flows still pass.
    assert shown["passed"] is True and shown["partial"] is False
    assert any(abs(item["rel_deviation"]) > val.PRADES_BAND_REL for item in shown["other_flows"].values())

    fake.suite, fake.calls = "skipped", 0
    checkpoint = tmp_path / "skipped/c4_checkpoint.json"
    skipped = val._run_c4("proj", "ver", "ws", _args(), include_other_flows=False, checkpoint_path=checkpoint)
    assert _verdicts(skipped) == _verdicts(shown)
    for result in (skipped, json.loads(checkpoint.read_text(encoding="utf-8"))):
        assert result["passed"] is False and result["partial"] is True
        assert result["outcome"] == "incomplete"
        assert result["stopped_reason"] == "supporting_flows_not_shown"
        assert result["supporting_flows_not_shown"] == [20, 60, 80]


def test_c4_supporting_flow_without_a_value_leaves_the_criterion_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    original = fake.run_cfd

    def failing_60(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        detail, case = original(**kwargs)
        if kwargs["values"]["inlet_gas_velocity_m_s"] == val._prades_base_settings(60, _args())["inlet_gas_velocity_m_s"]:
            detail["reasons"] = ["solver failed"]
        return detail, case

    monkeypatch.setattr(val, "_run_cfd", failing_60)
    result = fake.run("failing")
    assert result["supporting_flows_not_shown"] == [60]
    assert result["passed"] is False and result["outcome"] == "incomplete"
    assert [item["verdict"] for item in result["flows"].values()] == ["pass", "pass"]


def test_c4_supporting_flow_with_upper_value_but_unfitted_lower_plane_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    val = _load_iate_val()
    fake = _FakeC4(val, monkeypatch, tmp_path)
    original_run, original_plane = fake.run_cfd, fake.plane
    velocity_60 = val._prades_base_settings(60, _args())["inlet_gas_velocity_m_s"]

    def run_cfd(**kwargs: Any) -> tuple[dict[str, Any], Path]:
        detail, case = original_run(**kwargs)
        if kwargs["values"]["inlet_gas_velocity_m_s"] == velocity_60:
            meta = json.loads((case / "meta.json").read_text(encoding="utf-8"))
            meta["flow_60"] = True
            (case / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return detail, case

    def plane(case: Path, z: float, *args: Any, **kwargs: Any) -> dict[str, Any]:
        meta = json.loads((case / "meta.json").read_text(encoding="utf-8"))
        if meta.get("flow_60") and z == val.PRADES_PLANE_020_M:
            return {"central_d32_m": val.PRADES_DATA[60]["d32_020_mm"] / 1000 * 1.02,
                    "half_window_rel_diff": 0.01}
        return original_plane(case, z, *args, **kwargs)

    monkeypatch.setattr(val, "_run_cfd", run_cfd)
    monkeypatch.setattr(val, "_plane_d32", plane)
    result = fake.run("unfitted")
    supporting = result["other_flows"][60]
    assert supporting["fit_converged"] is False
    assert supporting["comparison_status"] == "unfitted"
    assert supporting["rel_deviation"] is not None
    assert supporting["verdict"] == "does not decide"
    assert result["supporting_flows_not_shown"] == []
    assert result["supporting_flows_unfitted"] == [60]
    assert result["stopped_reason"] == "supporting_flows_incomplete"
    assert result["partial"] is True and result["passed"] is False and result["outcome"] == "incomplete"
    assert [item["verdict"] for item in result["flows"].values()] == ["pass", "pass"]


@pytest.mark.parametrize("invalid_cells", [None, True])
def test_c2_gci_requires_checked_mesh_cell_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, invalid_cells: int | bool | None,
) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(val, "_setup_and_mesh", lambda **kw: ({"id": "comp", "revision": 1}, "mesh"))
    counts: list[int | bool | None] = [1000, invalid_cells]

    def run_cfd(**_kwargs: Any) -> tuple[dict[str, Any], Path]:
        detail = _fake_detail(run_id="c2", observables={
            "inlet_sauter_diameter_m": 0.004, "comparison_slab_d32_m": 0.0041,
            "free_surface_height_m": 1.8, "slice_thickness_d_m": 0.1,
        })
        cells = counts.pop(0)
        if cells is not None:
            detail["coverage"] = {"scope": {"domain": {"cells": cells}}}
        return detail, tmp_path

    monkeypatch.setattr(val, "_run_cfd", run_cfd)
    monkeypatch.setattr(val, "_check_euler_run", lambda *_a, **_kw: {
        "passed": True, "run_identifiers": {}, "failure_reasons": [], "observable_errors": [], "termination": {},
    })
    monkeypatch.setattr(val, "_measure_rho_in_out", lambda *_a: (1.1, 1.0, 0.0))
    from app.modules.bluecad.cfd_pipe import euler_euler_execution
    monkeypatch.setattr(euler_euler_execution, "criterion2_verdict", lambda *_a, **_kw: {
        "passed": True, "observed_ratio": 1.02,
    })
    result = val._run_c2("proj", "ver", "ws", _args())
    assert [run["verdict"]["passed"] for run in result["runs"]] == [True, True]
    assert result["gci"] is None and result["gci_details"]["ref_ratio"] is None
    assert result["gci_details"]["cells_fine"] is None
    assert result["passed"] is False


def test_c2_fine_mesh_refines_every_direction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    val = _load_iate_val()
    blocks: dict[str, list[int]] = {}

    def setup(**kwargs: Any) -> tuple[dict[str, Any], str]:
        blocks[kwargs["label"]] = kwargs["blocks"]
        return {"id": "comp", "revision": 1}, "mesh"

    monkeypatch.setattr(val, "_setup_and_mesh", setup)
    monkeypatch.setattr(val, "_run_cfd", lambda **_kw: (_fake_detail(run_id="r", state="failed"), tmp_path))
    val._run_c2("proj", "ver", "ws", _args())

    ratios = {fine / base for base, fine in zip(blocks["c2_base"], blocks["c2_fine"], strict=True)}
    assert ratios == {1.5}
    preflight = val._run_preflight("proj", "ver", "ws", _args())
    assert blocks["preflight_c2_col"] == blocks["c2_base"]
    assert preflight["c2_fine_est_cells"] == pytest.approx(preflight["c2_base_cells"] * 1.5**3, abs=1)
    assert preflight["c2_fine_est_cells"] < preflight["cell_budget"]


@pytest.mark.parametrize(("encoding", "accepted"), [("empty_list", True), ("zero_coefficients", False)])
def test_preflight_tells_an_accepted_empty_list_from_the_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, encoding: str, accepted: bool,
) -> None:
    val = _load_iate_val()
    monkeypatch.setattr(val, "_setup_and_mesh", lambda **_kw: ({"id": "comp", "revision": 1}, "mesh"))
    monkeypatch.setattr(val, "_run_cfd", lambda **_kw: (
        _fake_detail(run_id="r", observables={"iate_sources_encoding": encoding}), tmp_path))
    monkeypatch.setattr(val, "_check_euler_run", lambda *_a, **_kw: {
        "passed": True, "state": "finished", "checks": {}, "alpha_min": 0.0, "final_time_s": 12.0,
        "run_identifiers": {}, "failure_reasons": [], "observable_errors": [], "termination": {},
    })
    monkeypatch.setattr(val, "_measure_gas_rise_velocity", lambda *_a: 0.25)

    preflight = val._run_preflight("proj", "ver", "ws", _args())
    assert preflight["sources_encoding"] == encoding
    assert preflight["empty_sources_accepted"] is accepted
    assert preflight["rise_velocity_m_s"] == 0.25 and preflight["passed"] is True
