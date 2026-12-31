"""Spec 522 Slice 4: proven cooperative checkpoint pause & resume (offline).

Covers:
1. ``simpleFoam`` and ``buoyantBoussinesqSimpleFoam`` cooperative ``writeNow`` pause -> atomic
   SHA-256 ``checkpoint_manifest.json`` -> tamper / NaN / Inf / missing-field / symlink /
   empty-file detection (fail-closed refusal on resume) -> clean ``latestTime`` resume preserving
   ``.timing.json`` ``active_elapsed_s`` and ``paused_elapsed_s``.
2. ``runTimeModifiable false`` refusal (no controlDict mutation, no signalling).
3. Parallel ``processor0`` / ``processor1`` time-directory consistency checks (matching succeeds;
   mismatched latest time or non-contiguous rank dirs fail closed).
4. Independence from delegated cgroup v2 availability (``pause_whole_job(None)`` refuses cleanly
   while ``pause_checkpoint`` succeeds).
5. Explicitly unsupported solvers/tools (``twoPhaseEulerFoam``, ``calculix``, ``gmsh``,
   ``freecad_fem``, ``mesh``, ``snappyHexMesh``) returning ``pause_checkpoint_unsupported``,
   leaving runs untouched, and emitting the explicit safe Italian unsupported alert.
6. End-to-end ``execute_generic_flow`` cooperative pause & ``latestTime`` resume for both
   ``simpleFoam`` and ``buoyantBoussinesqSimpleFoam``.
7. ``case_runs`` owner integration and ``calc_watch_ai.deliver_proposal_to_owner`` policy-gated
   ``pause_checkpoint`` handoff (policy off, policy on independent of cgroup v2, stale evidence
   refused, unsupported solver refused with Italian alert).
8. Static AST check confirming ``calc_watch_checkpoint.py`` contains no bare numeric ``os.kill``,
   ``killpg``, subprocess, or ``/proc/<pid>`` scanning.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.modules.bluecad import registry
from app.modules.bluecad.cfd_pipe import (
    calc_watch_ai,
    calc_watch_alerts,
    calc_watch_checkpoint,
    case_runs,
    euler_euler_execution,
    generic_flow_execution,
    run_ownership,
    run_timing,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspaces import design_generic_cfd

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST = HostReadings(64 * GIB, 500 * GIB, 1000 * GIB, "2026-12-31T00:00:00+00:00", "test", "test")
CANDIDATE_DIGEST = "bluecad_geometry_spec_v0_1:" + "a" * 64
MESH_SETUP_DIGEST = "sha256:" + "b" * 64
PATCHES = {
    "inlet": "fluid_entry",
    "outlet": "fluid_exit",
    "enclosure_wall": "duct_casing",
    "solid_wall": "heated_insert",
}


def _load_notify() -> Any:
    name = "relay_continuity_notify"
    if name in sys.modules:
        return sys.modules[name]
    path = REPO_ROOT / "scripts" / "relay_continuity_notify.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


notify = _load_notify()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _control_dict(solver_mode: str, *, run_time_modifiable: str = "true", start_from: str = "startTime", stop_at: str = "endTime", end_time: int = 100) -> str:
    return (
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class dictionary;\n"
        '    location "system";\n    object controlDict;\n}\n\n'
        f"application {solver_mode};\n"
        f"startFrom {start_from};\n"
        "startTime 0;\n"
        f"stopAt {stop_at};\n"
        f"endTime {end_time};\n"
        "deltaT 1;\n"
        f"runTimeModifiable {run_time_modifiable};\n"
        "functions\n{\n    keep_me { type yPlus; stopAt ignored_nested; }\n}\n"
    )


def _field_text(name: str, *, vector: bool = False, value: str | None = None) -> str:
    cls = "volVectorField" if vector else "volScalarField"
    internal = value if value is not None else ("uniform (1 0 0)" if vector else "uniform 1.5")
    return (
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n"
        f"    class {cls};\n    object {name};\n}}\n\n"
        "dimensions [0 0 0 0 0 0 0];\n"
        f"internalField {internal};\n"
        "boundaryField\n{\n    fluid_entry { type zeroGradient; }\n}\n"
    )


def _write_checkpoint_fields(
    time_dir: Path,
    solver_mode: str,
    *,
    simulation_type: str = "RAS",
    ras_model: str | None = "kOmegaSST",
    overrides: dict[str, str] | None = None,
) -> None:
    time_dir.mkdir(parents=True, exist_ok=True)
    req = calc_watch_checkpoint.required_checkpoint_fields(
        solver_mode,
        simulation_type=simulation_type,
        ras_model=ras_model,
    )
    for field_name in req:
        content = (
            overrides[field_name]
            if overrides and field_name in overrides
            else _field_text(field_name, vector=(field_name == "U"))
        )
        (time_dir / field_name).write_text(content, encoding="utf-8")


def _reset_case_runs(monkeypatch: pytest.MonkeyPatch, data_root: Path) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    from app.core.config import get_settings

    get_settings.cache_clear()
    case_runs._active.clear()
    case_runs._keep_last.clear()
    case_runs._checkpoint_pause.clear()
    case_runs._held.clear()
    case_runs._reserved.clear()
    case_runs._run_fds.clear()
    case_runs._start_mono.clear()
    case_runs._refused_roots.clear()
    case_runs._recovered_root = None
    run_ownership._owner = None


def _write_unit_cube_polymesh(polymesh_dir: Path) -> dict[str, str]:
    polymesh_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "points": (
            "FoamFile { version 2.0; format ascii; class vectorField; object points; }\n"
            "8\n(\n(0 0 0)\n(1 0 0)\n(1 1 0)\n(0 1 0)\n(0 0 1)\n(1 0 1)\n(1 1 1)\n(0 1 1)\n)\n"
        ),
        "faces": (
            "FoamFile { version 2.0; format ascii; class faceList; object faces; }\n"
            "6\n(\n4(0 4 7 3)\n4(1 2 6 5)\n4(0 1 5 4)\n4(3 7 6 2)\n4(0 3 2 1)\n4(4 5 6 7)\n)\n"
        ),
        "owner": (
            "FoamFile { version 2.0; format ascii; class labelList; object owner; }\n"
            "6\n(\n0\n0\n0\n0\n0\n0\n)\n"
        ),
        "neighbour": (
            "FoamFile { version 2.0; format ascii; class labelList; object neighbour; }\n0\n(\n)\n"
        ),
        "boundary": (
            "FoamFile { version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
            "5\n(\n"
            f"    {PATCHES['inlet']} {{ type patch; nFaces 1; startFace 0; }}\n"
            f"    {PATCHES['outlet']} {{ type patch; nFaces 1; startFace 1; }}\n"
            f"    {PATCHES['enclosure_wall']} {{ type wall; nFaces 3; startFace 2; }}\n"
            f"    {PATCHES['solid_wall']} {{ type wall; nFaces 1; startFace 5; }}\n"
            "    background { type patch; nFaces 0; startFace 6; }\n"
            ")\n"
        ),
    }
    digests: dict[str, str] = {}
    for name, content in files.items():
        target = polymesh_dir / name
        target.write_text(content, encoding="utf-8")
        digests[name] = _sha(target.read_bytes())
    return digests


def _mesh_fixture(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path]:
    mesh_case_dir = tmp_path / "mesh_run" / "case"
    digests = _write_unit_cube_polymesh(mesh_case_dir / "2" / "polyMesh")
    mesh_setup = {
        "mapping": {
            "version": "bluecad_cfd_region_mapping_v1",
            "candidate_digest": CANDIDATE_DIGEST,
            "enclosure_id": "duct",
            "solid_id": "sphere",
            "inlet": {"name": PATCHES["inlet"], "faces": ["duct:face:1"]},
            "outlet": {"name": PATCHES["outlet"], "faces": ["duct:face:2"]},
            "enclosure_wall": {"name": PATCHES["enclosure_wall"], "faces": ["duct:face:3"]},
            "solid_wall": {"name": PATCHES["solid_wall"], "faces": ["sphere:face:1"]},
        }
    }
    mesh_record = {
        "run_id": "a" * 32,
        "kind": "mesh",
        "state": "finished",
        "candidate_digest": CANDIDATE_DIGEST,
        "setup_digest": MESH_SETUP_DIGEST,
        "setup_file_digest": _json_digest(mesh_setup),
        "mesh": {"status": "meshed", "polymesh_sha256": digests},
    }
    return mesh_record, mesh_setup, mesh_case_dir


def _corroborated_pause_proposal(action: str = "pause_checkpoint") -> tuple[dict[str, Any], dict[str, Any]]:
    signal_report = {
        "signal_names": ["courant_spike"],
        "numeric_summary": {"courant_max_seen": 18.5, "iterations_seen": 42},
    }
    proposal = {
        "classification": "courant_instability",
        "confidence": 0.91,
        "evidence_refs": {"courant_max_seen": 18.5, "signal_courant_spike": True},
        "reasoning_it": "Numero di Courant elevato; opportuna pausa cooperativa verificata.",
        "proposed_action": action,
        "advisory_only": True,
    }
    return proposal, signal_report


def _solver_log(start_iter: int, end_iter: int, fields: tuple[str, ...]) -> str:
    blocks = []
    for it in range(start_iter, end_iter + 1):
        solves = "\n".join(
            f"Solving for {name}, Initial residual = 0.001, Final residual = 1e-05, No Iterations 3"
            for name in fields
        )
        blocks.append(f"Time = {it}\n{solves}\nExecutionTime = {it * 0.1:.2f} s\n")
    blocks.append("End\n")
    return "\n".join(blocks)


# ---------------------------------------------------------------------------
# 1. simpleFoam & buoyantBoussinesqSimpleFoam pause -> manifest -> tamper -> resume
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("solver_mode", ["simpleFoam", "buoyantBoussinesqSimpleFoam"])
def test_cooperative_checkpoint_pause_manifest_and_resume_preserves_timing(tmp_path: Path, solver_mode: str) -> None:
    case_dir = tmp_path / "case"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    control_path.write_text(_control_dict(solver_mode, end_time=120), encoding="utf-8")
    before_mtime = control_path.stat().st_mtime

    run_id = "1" * 32
    run_timing.write_timing(
        run_dir,
        run_id,
        {
            "active_elapsed_s": 0.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": "2026-12-31T08:00:00Z",
            "last_observed_at": "2026-12-31T08:00:00Z",
            "ended_at": None,
            "run_started_mono": 100.0,
            "run_boot_id": "boot-a",
        },
    )

    exited_calls: list[bool] = []

    def _simulate_solver_exit() -> bool:
        exited_calls.append(True)
        # Verify stopAt writeNow was atomically written and mtime bumped past fileModificationSkew.
        settings = calc_watch_checkpoint.read_control_dict_settings(control_path)
        assert settings["stopAt"] == "writeNow"
        assert control_path.stat().st_mtime >= before_mtime + 3500
        # Nested functionObjects stopAt must stay untouched.
        assert "stopAt ignored_nested;" in control_path.read_text(encoding="utf-8")
        _write_checkpoint_fields(case_dir / "50", solver_mode)
        return True

    paused = calc_watch_checkpoint.pause_with_checkpoint(
        case_dir,
        run_id=run_id,
        solver_mode=solver_mode,
        manifest_dir=run_dir,
        timing_dir=run_dir,
        timing_id=run_id,
        wait_for_exit=_simulate_solver_exit,
        paused_at_mono=115.0,
    )
    # Match boot_id independently by forcing a second timing test with explicit mono values below.
    assert exited_calls == [True]
    assert paused["paused"] is True
    assert paused["pause_method"] == "checkpoint"
    assert paused["checkpoint_time"] == "50"
    manifest_path = run_dir / "checkpoint_manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["solver_mode"] == solver_mode
    assert manifest["parallel"] is False
    assert manifest["processor_count"] == 1
    assert manifest["checkpoint_time"] == "50"
    expected_req = calc_watch_checkpoint.required_checkpoint_fields(solver_mode)
    for fname in expected_req:
        rel = f"50/{fname}"
        assert rel in manifest["files"]
        assert manifest["files"][rel]["sha256"] == _sha((case_dir / rel).read_bytes())

    # Record deterministic timing cycle explicitly with matching boot_id so active/paused math is exact.
    boot_id = calc_watch_checkpoint._read_boot_id()
    run_timing.write_timing(
        run_dir,
        run_id,
        {
            "active_elapsed_s": 0.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": "2026-12-31T08:00:00Z",
            "last_observed_at": "2026-12-31T08:00:00Z",
            "ended_at": None,
            "run_started_mono": 100.0,
            "run_boot_id": boot_id,
        },
    )
    run_timing.record_pause_started(run_dir, run_id, paused_at_mono=125.0, boot_id=boot_id)

    resumed = calc_watch_checkpoint.resume_from_checkpoint(
        case_dir,
        solver_mode=solver_mode,
        manifest_dir=run_dir,
        timing_dir=run_dir,
        timing_id=run_id,
        resumed_at_mono=165.0,
    )
    assert resumed["resumed"] is True
    assert resumed["checkpoint_time"] == "50"
    settings_after = calc_watch_checkpoint.read_control_dict_settings(control_path)
    assert settings_after["startFrom"] == "latestTime"
    assert settings_after["stopAt"] == "endTime"
    timing_after = run_timing.read_timing(run_dir, run_id)
    assert timing_after["active_elapsed_s"] == pytest.approx(25.0)
    assert timing_after["paused_elapsed_s"] == pytest.approx(40.0)


@pytest.mark.parametrize("tamper_mode", ["modified_bytes", "nan_value", "inf_value", "missing_field", "empty_file", "symlink_field"])
def test_resume_fails_closed_on_tamper_nonfinite_or_missing_field(tmp_path: Path, tamper_mode: str) -> None:
    case_dir = tmp_path / "case"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    control_path.write_text(_control_dict("simpleFoam"), encoding="utf-8")
    _write_checkpoint_fields(case_dir / "25", "simpleFoam")
    written = calc_watch_checkpoint.write_checkpoint_manifest(
        case_dir,
        solver_mode="simpleFoam",
        manifest_dir=run_dir,
    )
    assert written["ok"] is True

    target_field = case_dir / "25" / "p"
    if tamper_mode == "modified_bytes":
        target_field.write_text(_field_text("p", value="uniform 9.99"), encoding="utf-8")
    elif tamper_mode == "nan_value":
        target_field.write_text(_field_text("p", value="uniform nan"), encoding="utf-8")
    elif tamper_mode == "inf_value":
        target_field.write_text(_field_text("p", value="uniform -inf"), encoding="utf-8")
    elif tamper_mode == "missing_field":
        target_field.unlink()
    elif tamper_mode == "empty_file":
        target_field.write_text("", encoding="utf-8")
    elif tamper_mode == "symlink_field":
        external = tmp_path / "outside_p"
        external.write_text(target_field.read_text(encoding="utf-8"), encoding="utf-8")
        target_field.unlink()
        target_field.symlink_to(external)

    resumed = calc_watch_checkpoint.resume_from_checkpoint(
        case_dir,
        solver_mode="simpleFoam",
        manifest_dir=run_dir,
    )
    assert resumed["resumed"] is False
    assert resumed["reason"] is not None
    # controlDict must NOT have been switched to latestTime when verification failed.
    assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "startTime"


def test_request_write_now_refuses_when_run_time_modifiable_false(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    original = _control_dict("simpleFoam", run_time_modifiable="false")
    control_path.write_text(original, encoding="utf-8")

    ok, reason = calc_watch_checkpoint.request_write_now(case_dir, expected_solver_mode="simpleFoam")
    assert ok is False
    assert reason == "run_time_modifiable_false"
    assert control_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# 2. Parallel processor0 / processor1 consistency
# ---------------------------------------------------------------------------


def test_parallel_processor_time_consistency_verified_and_mismatch_refused(tmp_path: Path) -> None:
    case_dir = tmp_path / "par_case"
    run_dir = tmp_path / "par_run"
    run_dir.mkdir()
    (case_dir / "system").mkdir(parents=True)
    (case_dir / "system" / "controlDict").write_text(_control_dict("buoyantBoussinesqSimpleFoam"), encoding="utf-8")
    _write_checkpoint_fields(case_dir / "processor0" / "40", "buoyantBoussinesqSimpleFoam")
    _write_checkpoint_fields(case_dir / "processor1" / "40", "buoyantBoussinesqSimpleFoam")

    ok_manifest = calc_watch_checkpoint.write_checkpoint_manifest(
        case_dir,
        solver_mode="buoyantBoussinesqSimpleFoam",
        manifest_dir=run_dir,
    )
    assert ok_manifest["ok"] is True
    assert ok_manifest["manifest"]["parallel"] is True
    assert ok_manifest["manifest"]["processor_count"] == 2
    assert ok_manifest["manifest"]["checkpoint_time"] == "40"

    verified = calc_watch_checkpoint.verify_checkpoint_manifest(
        case_dir,
        manifest_dir=run_dir,
        expected_solver_mode="buoyantBoussinesqSimpleFoam",
    )
    assert verified["ok"] is True

    # Introduce mismatched latest time directory on processor1 -> must fail closed.
    _write_checkpoint_fields(case_dir / "processor1" / "45", "buoyantBoussinesqSimpleFoam")
    mismatch = calc_watch_checkpoint.verify_checkpoint_manifest(
        case_dir,
        manifest_dir=run_dir,
        expected_solver_mode="buoyantBoussinesqSimpleFoam",
    )
    assert mismatch["ok"] is False
    assert mismatch["reason"] == "processor_time_mismatch"

    # Non-contiguous processor directories (processor0 + processor2) must also fail closed.
    non_contig = tmp_path / "non_contig"
    (non_contig / "system").mkdir(parents=True)
    (non_contig / "system" / "controlDict").write_text(_control_dict("simpleFoam"), encoding="utf-8")
    _write_checkpoint_fields(non_contig / "processor0" / "10", "simpleFoam")
    _write_checkpoint_fields(non_contig / "processor2" / "10", "simpleFoam")
    bad = calc_watch_checkpoint.inspect_checkpoint(non_contig, solver_mode="simpleFoam")
    assert bad["ok"] is False
    assert bad["reason"] == "processor_layout_invalid"


# ---------------------------------------------------------------------------
# 3. Independence from delegated cgroup v2 availability
# ---------------------------------------------------------------------------


def test_checkpoint_pause_succeeds_when_delegated_cgroup_v2_unavailable(tmp_path: Path) -> None:
    sent_alerts: list[str] = []
    # Whole-tree cgroup v2 pause explicitly unavailable on this host/job.
    cg_result = registry.pause_whole_job(
        None,
        job_id="job-no-cgroup",
        notify_sender=lambda text: sent_alerts.append(text),
    )
    assert cg_result["paused"] is False
    assert cg_result["frozen_confirmed"] is False
    assert cg_result["pause_unsupported_reason"] == "cgroup_v2_not_delegated"

    # Cooperative checkpoint pause succeeds completely independently of cgroup v2.
    case_dir = tmp_path / "case_indep"
    run_dir = tmp_path / "run_indep"
    run_dir.mkdir()
    (case_dir / "system").mkdir(parents=True)
    (case_dir / "system" / "controlDict").write_text(_control_dict("simpleFoam"), encoding="utf-8")

    def _finish_clean() -> bool:
        _write_checkpoint_fields(case_dir / "12", "simpleFoam")
        return True

    cp_result = calc_watch_checkpoint.pause_with_checkpoint(
        case_dir,
        run_id="2" * 32,
        solver_mode="simpleFoam",
        manifest_dir=run_dir,
        wait_for_exit=_finish_clean,
    )
    assert cp_result["paused"] is True
    assert cp_result["pause_method"] == "checkpoint"
    assert cp_result["checkpoint_time"] == "12"
    assert (run_dir / "checkpoint_manifest.json").is_file()


# ---------------------------------------------------------------------------
# 4. Unsupported solvers fail closed and emit safe Italian alerts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "solver_mode",
    ["twoPhaseEulerFoam", "calculix", "gmsh", "freecad_fem", "mesh", "snappyHexMesh"],
)
def test_unsupported_solvers_fail_closed_untouched_with_italian_alert(tmp_path: Path, solver_mode: str) -> None:
    assert euler_euler_execution.CHECKPOINT_PAUSE_SUPPORTED is False
    assert euler_euler_execution.CHECKPOINT_PAUSE_UNSUPPORTED_CODE == "pause_checkpoint_unsupported"
    assert "restart-field continuity" in euler_euler_execution.CHECKPOINT_PAUSE_UNSUPPORTED_REASON

    case_dir = tmp_path / f"case_{solver_mode}"
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    original = _control_dict(solver_mode)
    control_path.write_text(original, encoding="utf-8")
    sent_alerts: list[str] = []

    res = calc_watch_checkpoint.pause_with_checkpoint(
        case_dir,
        run_id=f"run-{solver_mode}",
        solver_mode=solver_mode,
        notify_sender=lambda text: sent_alerts.append(text),
    )
    assert res["paused"] is False
    assert res["pause_unsupported_reason"] == "pause_checkpoint_unsupported"
    assert res["alert_sent"] is True
    assert len(sent_alerts) == 1
    assert "Pausa sicura non supportata" in sent_alerts[0]
    assert "calcolo lasciato attivo senza interruzione" in sent_alerts[0]
    assert "pause_checkpoint_unsupported" in sent_alerts[0]
    # controlDict must remain completely untouched, and no manifest written.
    assert control_path.read_text(encoding="utf-8") == original
    assert not (case_dir / "checkpoint_manifest.json").exists()


# ---------------------------------------------------------------------------
# 5. End-to-end execute_generic_flow cooperative pause & latestTime resume
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("solver_mode", "fields"),
    [
        ("simpleFoam", ("Ux", "Uy", "Uz", "p", "k", "omega")),
        ("buoyantBoussinesqSimpleFoam", ("Ux", "Uy", "Uz", "p_rgh", "T", "k", "omega")),
    ],
)
def test_execute_generic_flow_cooperative_pause_and_latest_time_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    solver_mode: str,
    fields: tuple[str, ...],
) -> None:
    mesh_record, mesh_setup, mesh_case_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / f"exec_{solver_mode}"
    manifest_dir = tmp_path / f"manifest_{solver_mode}"
    manifest_dir.mkdir()
    admission = admit_generic_flow_settings(
        {"solver_mode": solver_mode, "endTime": 100},
        {"solver_mode": "user", "endTime": "user"},
        host_readings=HOST,
    )
    pause_event = threading.Event()
    calls: list[dict[str, Any]] = []

    def _fake_resolve(tool_id: str, registry_path: Path | None = None) -> dict[str, Any]:
        return {"id": tool_id, "version_pin": "v2412", "entrypoint": "/fake/bin"}

    def _fake_run_tool(tool_id: str, args: list[str], cwd: Path, timeout: float, registry_path: Path | None = None, **kwargs: Any) -> ToolRunResult:
        cd = calc_watch_checkpoint.read_control_dict_settings(cwd / "system" / "controlDict")
        calls.append({"tool_id": tool_id, "startFrom": cd["startFrom"], "stopAt": cd["stopAt"]})
        if len(calls) == 1:
            # First run: pause event fires mid-solve -> wait until controlDict updated to writeNow.
            pause_event.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if calc_watch_checkpoint.read_control_dict_settings(cwd / "system" / "controlDict")["stopAt"] == "writeNow":
                    break
                time.sleep(0.01)
            assert calc_watch_checkpoint.read_control_dict_settings(cwd / "system" / "controlDict")["stopAt"] == "writeNow"
            _write_checkpoint_fields(cwd / "30", solver_mode)
            log = _solver_log(1, 30, fields)
            if kwargs.get("on_stdout"):
                kwargs["on_stdout"](log)
            return ToolRunResult(returncode=0, stdout=log, stderr="")

        # Resumed run: must startFrom latestTime and stopAt endTime.
        assert cd["startFrom"] == "latestTime"
        assert cd["stopAt"] == "endTime"
        log = _solver_log(31, 100, fields)
        return ToolRunResult(returncode=0, stdout=log, stderr="")

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", _fake_resolve)
    monkeypatch.setattr(generic_flow_execution, "run_tool", _fake_run_tool)

    paused_exec = generic_flow_execution.execute_generic_flow(
        admission,
        mesh_run_id=mesh_record["run_id"],
        mesh_run_record=mesh_record,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_case_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        checkpoint_pause=pause_event,
        manifest_dir=manifest_dir,
    )
    assert paused_exec.status == "paused"
    assert paused_exec.checkpoint_paused is True
    assert paused_exec.pause_method == "checkpoint"
    assert paused_exec.checkpoint_time == "30"
    assert paused_exec.checkpoint_manifest_path is not None
    assert Path(paused_exec.checkpoint_manifest_path).is_file()

    # Tampering a field must refuse resume BEFORE calling the solver again.
    p_path = case_dir / "30" / "p"
    orig_p = p_path.read_text(encoding="utf-8")
    p_path.write_text(_field_text("p", value="uniform nan"), encoding="utf-8")
    refused_resume = generic_flow_execution.execute_generic_flow(
        admission,
        mesh_run_id=mesh_record["run_id"],
        mesh_run_record=mesh_record,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_case_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        resume_from_checkpoint=True,
        manifest_dir=manifest_dir,
    )
    assert refused_resume.status == "refused"
    assert len(calls) == 1

    # Restore exact original bytes -> resume succeeds cleanly from latestTime.
    p_path.write_text(orig_p, encoding="utf-8")
    resumed_exec = generic_flow_execution.execute_generic_flow(
        admission,
        mesh_run_id=mesh_record["run_id"],
        mesh_run_record=mesh_record,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_case_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        resume_from_checkpoint=True,
        manifest_dir=manifest_dir,
    )
    assert resumed_exec.status == "finished"
    assert len(calls) == 2
    assert calls[1]["startFrom"] == "latestTime"


# ---------------------------------------------------------------------------
# 6. Deterministic owner & calc_watch_ai.deliver_proposal_to_owner integration
# ---------------------------------------------------------------------------


def test_case_runs_owner_and_deliver_proposal_to_owner_pause_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_case_runs(monkeypatch, tmp_path / "data_root")
    ws_id, comp_id = "ws-522", "comp-522"
    run_id = "3" * 32
    run_dir = case_runs._run_dir(ws_id, comp_id, run_id)
    run_dir.mkdir(parents=True)
    (run_dir / "run.lock").touch()
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "kind": "generic_flow",
                "solver_mode": "simpleFoam",
                "state": "running",
                "started_at": "2026-12-31T09:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    cp_event = threading.Event()
    stop_event = threading.Event()
    case_runs._active[run_id] = stop_event
    case_runs._checkpoint_pause[run_id] = cp_event
    case_runs.recover_interrupted()

    proposal, signal_report = _corroborated_pause_proposal("pause_checkpoint")

    # Policy OFF -> records policy_off without setting checkpoint_pause event.
    off_res = case_runs.deliver_ai_pause_proposal(
        ws_id,
        comp_id,
        run_id,
        proposal,
        fresh_signal_report=signal_report,
        ai_pause_policy="off",
    )
    assert off_res["decision"] == "policy_off"
    assert off_res["pause_executed"] is False
    assert not cp_event.is_set()
    assert not stop_event.is_set()

    # Stale / uncorroborated evidence -> refused cleanly.
    stale_res = case_runs.deliver_ai_pause_proposal(
        ws_id,
        comp_id,
        run_id,
        proposal,
        fresh_signal_report={"signal_names": [], "numeric_summary": {"courant_max_seen": 0.2}},
        ai_pause_policy="allow_reversible_pause",
    )
    assert stale_res["decision"] == "refused"
    assert stale_res["reason"] == "stale_or_uncorroborated_evidence"
    assert not cp_event.is_set()

    # Policy ON + corroborated evidence -> executes cooperative pause_checkpoint independently of cgroup v2!
    on_res = case_runs.deliver_ai_pause_proposal(
        ws_id,
        comp_id,
        run_id,
        proposal,
        fresh_signal_report=signal_report,
        ai_pause_policy="allow_reversible_pause",
        whole_job_pauser=lambda: {
            "paused": False,
            "frozen_confirmed": False,
            "pause_unsupported_reason": "cgroup_v2_not_delegated",
        },
    )
    assert on_res["decision"] == "executed"
    assert on_res["pause_executed"] is True
    assert on_res["pause_method"] == "checkpoint"
    assert cp_event.is_set()
    assert not stop_event.is_set()

    # Direct deliver_proposal_to_owner with unsupported twoPhaseEulerFoam emits safe Italian alert once.
    euler_id = "4" * 32
    euler_dir = case_runs._run_dir(ws_id, comp_id, euler_id)
    euler_dir.mkdir(parents=True)
    (euler_dir / "run.lock").touch()
    (euler_dir / "run.json").write_text(
        json.dumps(
            {
                "run_id": euler_id,
                "kind": "generic_flow",
                "solver_mode": "twoPhaseEulerFoam",
                "state": "running",
                "started_at": "2026-12-31T09:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    euler_stop = threading.Event()
    case_runs._active[euler_id] = euler_stop
    alerts: list[str] = []
    euler_ai_res = case_runs.deliver_ai_pause_proposal(
        ws_id,
        comp_id,
        euler_id,
        proposal,
        fresh_signal_report=signal_report,
        ai_pause_policy="allow_reversible_pause",
        notify_sender=lambda text: alerts.append(text),
    )
    assert euler_ai_res["decision"] == "refused"
    assert euler_ai_res["reason"] == "pause_unsupported"
    assert euler_ai_res["alert_sent"] is True
    assert not euler_stop.is_set()
    assert len(alerts) == 1
    assert "Pausa sicura non supportata" in alerts[0]
    assert "calcolo lasciato attivo senza interruzione" in alerts[0]

    # Mesh run via owner request_checkpoint_pause also refuses untouched with Italian alert.
    mesh_id = "5" * 32
    mesh_dir = case_runs._run_dir(ws_id, comp_id, mesh_id)
    mesh_dir.mkdir(parents=True)
    (mesh_dir / "run.lock").touch()
    (mesh_dir / "run.json").write_text(
        json.dumps({"run_id": mesh_id, "kind": "mesh", "state": "running"}),
        encoding="utf-8",
    )
    mesh_stop = threading.Event()
    case_runs._active[mesh_id] = mesh_stop
    mesh_alerts: list[str] = []
    mesh_res = case_runs.request_checkpoint_pause(
        ws_id,
        comp_id,
        mesh_id,
        notify_sender=lambda text: mesh_alerts.append(text),
    )
    assert mesh_res["paused"] is False
    assert mesh_res["pause_unsupported_reason"] == "pause_checkpoint_unsupported"
    assert mesh_res["alert_sent"] is True
    assert not mesh_stop.is_set()
    assert len(mesh_alerts) == 1
    assert "Pausa sicura non supportata" in mesh_alerts[0]

    # Direct call to calc_watch_ai.deliver_proposal_to_owner avoids double-posting when pauser alerts.
    direct_alerts: list[str] = []
    direct_res = calc_watch_ai.deliver_proposal_to_owner(
        proposal,
        run_id=euler_id,
        run_state="running",
        fresh_signal_report=signal_report,
        ai_pause_policy="allow_reversible_pause",
        checkpoint_available=True,
        checkpoint_pauser=lambda: case_runs.request_checkpoint_pause(
            ws_id,
            comp_id,
            euler_id,
            notify_sender=lambda text: direct_alerts.append(text),
        ),
        notify_sender=lambda text: direct_alerts.append(text),
    )
    assert direct_res["decision"] == "refused"
    assert direct_res["pause_unsupported_reason"] == "pause_checkpoint_unsupported"
    assert len(direct_alerts) == 1

    # Verify alert sanitization helper is properly wired.
    assert calc_watch_alerts.is_pager_watch_event("watch_pause_unsupported") is True


@pytest.mark.parametrize("reboot", [False, True])
def test_case_runs_resume_checkpoint_preserves_timing_and_refuses_tamper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reboot: bool,
) -> None:
    _reset_case_runs(monkeypatch, tmp_path / "data_root")
    ws_id, comp_id = "ws-resume", "comp-resume"
    run_id = "6" * 32
    run_dir = case_runs._run_dir(ws_id, comp_id, run_id)
    case_dir = run_dir / "case"
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    control_path.write_text(_control_dict("simpleFoam"), encoding="utf-8")
    _write_checkpoint_fields(case_dir / "15", "simpleFoam")
    written = calc_watch_checkpoint.write_checkpoint_manifest(case_dir, solver_mode="simpleFoam", manifest_dir=run_dir)
    assert written["ok"] is True

    boot_id = calc_watch_checkpoint._read_boot_id()
    run_timing.write_timing(
        run_dir,
        run_id,
        {
            "active_elapsed_s": 18.0,
            "paused_elapsed_s": 5.0,
            "unobserved_gap_s": 0.0,
            "started_at": "2026-12-31T08:00:00Z",
            "last_observed_at": "2026-12-31T08:00:18Z",
            "ended_at": None,
            "run_started_mono": 200.0,
            "run_boot_id": boot_id,
            "pause_started_mono": 223.0,
            "pause_boot_id": boot_id,
        },
    )
    (run_dir / "run.lock").touch()
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "kind": "generic_flow",
                "solver_mode": "simpleFoam",
                "state": "paused",
                "checkpoint_time": "15",
            }
        ),
        encoding="utf-8",
    )
    case_runs.recover_interrupted()

    # Tamper -> fail-closed CaseRunError without advancing timing or modifying controlDict.
    submissions: list[str] = []
    monkeypatch.setattr(case_runs, "_submit", lambda _path, submitted_id, *_args: submissions.append(submitted_id))
    resume_inputs = {"mesh_run_record": {}, "mesh_setup": {}, "mesh_case_dir": case_dir}
    p_path = case_dir / "15" / "p"
    orig_p = p_path.read_text(encoding="utf-8")
    p_path.write_text(_field_text("p", value="uniform 123.0"), encoding="utf-8")
    with pytest.raises(case_runs.CaseRunError) as exc_info:
        case_runs.resume_checkpoint_run(ws_id, comp_id, run_id, resumed_at_mono=253.0, **resume_inputs)
    assert exc_info.value.code == "cfd_checkpoint_invalid"
    assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "startTime"
    assert run_timing.read_timing(run_dir, run_id)["paused_elapsed_s"] == pytest.approx(5.0)

    # Restore -> clean latestTime resume preserving active_elapsed_s + adding pause cycle.
    p_path.write_text(orig_p, encoding="utf-8")
    with pytest.raises(case_runs.CaseRunError) as missing:
        case_runs.resume_checkpoint_run(ws_id, comp_id, run_id)
    assert missing.value.code == "cfd_checkpoint_inputs_missing"
    assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "startTime"
    assert run_timing.read_timing(run_dir, run_id)["pause_started_mono"] == 223.0

    with monkeypatch.context() as refused:
        refused.setattr(case_runs, "_admit_start", lambda *_args: (_ for _ in ()).throw(
            case_runs.CaseRunError("cfd_run_active", "slot occupied", 409)
        ))
        with pytest.raises(case_runs.CaseRunError) as occupied:
            case_runs.resume_checkpoint_run(ws_id, comp_id, run_id, **resume_inputs)
    assert occupied.value.code == "cfd_run_active"
    assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "startTime"
    assert run_timing.read_timing(run_dir, run_id)["pause_started_mono"] == 223.0

    with monkeypatch.context() as failed_submit:
        failed_submit.setattr(case_runs, "_submit", lambda *_args: (_ for _ in ()).throw(RuntimeError("refused")))
        with pytest.raises(RuntimeError, match="refused"):
            case_runs.resume_checkpoint_run(ws_id, comp_id, run_id, **resume_inputs)
    assert case_runs.read_generic_flow_run(ws_id, comp_id, run_id)["state"] == "paused"
    assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "startTime"
    assert run_timing.read_timing(run_dir, run_id)["pause_started_mono"] == 223.0

    with monkeypatch.context() as clock:
        resume_mono = 10.0 if reboot else 253.0
        if reboot:
            clock.setattr(calc_watch_checkpoint, "_read_boot_id", lambda: "new-boot")
            clock.setattr(case_runs.time, "monotonic", lambda: 10.0)
        res = case_runs.resume_checkpoint_run(ws_id, comp_id, run_id, resumed_at_mono=resume_mono, **resume_inputs)
        assert res["resumed"] is True
        assert submissions == [run_id]
        assert calc_watch_checkpoint.read_control_dict_settings(control_path)["startFrom"] == "latestTime"
        timing_after = run_timing.read_timing(run_dir, run_id)
        assert timing_after["active_elapsed_s"] == pytest.approx(18.0)
        assert timing_after["paused_elapsed_s"] == pytest.approx(5.0 if reboot else 35.0)
        if reboot:
            assert timing_after["unobserved_gap_s"] > 0.0
            case_runs._start_mono[run_id] = timing_after["run_started_mono"]
            clock.setattr(case_runs.time, "monotonic", lambda: 11.0)
            case_runs._touch_timing(run_dir, run_id)
            assert run_timing.read_timing(run_dir, run_id)["active_elapsed_s"] == pytest.approx(19.0)
            case_runs._start_mono.pop(run_id, None)


def test_manifest_rejects_control_dict_change(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "system").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    control_path.write_text(_control_dict("simpleFoam"), encoding="utf-8")
    _write_checkpoint_fields(case_dir / "15", "simpleFoam")
    assert calc_watch_checkpoint.write_checkpoint_manifest(case_dir, solver_mode="simpleFoam")["ok"]
    control_path.write_text(_control_dict("simpleFoam").replace("deltaT 1;", "deltaT 2;"), encoding="utf-8")
    result = calc_watch_checkpoint.verify_checkpoint_manifest(case_dir, expected_solver_mode="simpleFoam")
    assert result["ok"] is False
    assert result["reason"] == "control_dict_sha256_mismatch"


def test_timing_after_reboot_preserves_active_and_records_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = "7" * 32
    run_timing.write_timing(tmp_path, run_id, {
        "active_elapsed_s": 18.0, "paused_elapsed_s": 5.0, "unobserved_gap_s": 0.0,
        "started_at": "2026-12-31T08:00:00Z", "last_observed_at": "2026-12-31T08:00:18Z",
        "run_started_mono": 200.0, "run_boot_id": "old-boot",
        "pause_started_mono": 223.0, "pause_boot_id": "old-boot",
    })
    monkeypatch.setattr(calc_watch_checkpoint, "_read_boot_id", lambda: "new-boot")
    run_timing.record_unobserved_gap(tmp_path, run_id)
    resumed = run_timing.record_pause_resumed(tmp_path, run_id, resumed_at_mono=10.0, boot_id="new-boot")
    assert resumed["active_elapsed_s"] == 18.0
    assert resumed["paused_elapsed_s"] == 5.0
    assert resumed["unobserved_gap_s"] > 0.0
    case_runs._start_mono[run_id] = 200.0
    monkeypatch.setattr(case_runs.time, "monotonic", lambda: 11.0)
    case_runs._touch_timing(tmp_path, run_id)
    assert run_timing.read_timing(tmp_path, run_id)["active_elapsed_s"] == 18.0
    case_runs._start_mono.pop(run_id, None)


def test_generic_product_routes_resolve_owned_mesh_for_checkpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = {route.path for route in design_generic_cfd.router.routes}
    assert any(path.endswith("/{run_id}/checkpoint-pause") for path in paths)
    assert any(path.endswith("/{run_id}/checkpoint-resume") for path in paths)
    record = {
        "kind": "generic_flow", "state": "paused", "mesh_run_id": "mesh-id",
        "candidate_digest": "geometry", "mesh_setup_digest": "mesh-setup", "setup_digest": "flow-setup",
    }
    current = {
        "candidate_digest": "geometry", "mesh_setup_digest": "mesh-setup",
        "setup_digest": "flow-setup", "mesh_run_id": "mesh-id", "geometry_error": None,
    }
    monkeypatch.setattr(design_generic_cfd, "_owned_generic_run_scope", lambda *_args: "workspace")
    monkeypatch.setattr(design_generic_cfd, "_generic_run_context", lambda *_args: ("workspace", current))
    monkeypatch.setattr(case_runs, "read_generic_flow_run", lambda *_args: record)
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(case_runs, "request_checkpoint_pause", lambda *args: seen.append(args) or {"pause": "requested"})
    assert design_generic_cfd.pause_component_generic_cfd_run("project", "version", "component", "run") == {
        "pause": "requested"
    }
    assert seen == [("workspace", "component", "run")]
    mesh = {"setup": {"mapping": {}}}
    monkeypatch.setattr(design_generic_cfd, "_verify_mesh_run_for_save", lambda *args, **kwargs: mesh)
    monkeypatch.setattr(case_runs, "resume_checkpoint_run", lambda *args, **kwargs: seen.append((args, kwargs)) or {
        "resumed": True
    })
    assert design_generic_cfd.resume_component_generic_cfd_run("project", "version", "component", "run") == {
        "resumed": True
    }
    assert seen[-1] == (("workspace", "component", "run"), {
        "mesh_run_record": mesh, "mesh_setup": mesh["setup"],
    })


# ---------------------------------------------------------------------------
# 7. Static invariant: no bare numeric kill / killpg / subprocess / proc scan
# ---------------------------------------------------------------------------


def test_checkpoint_module_has_no_kill_or_proc_scanning() -> None:
    module_path = REPO_ROOT / "backend" / "app" / "modules" / "bluecad" / "cfd_pipe" / "calc_watch_checkpoint.py"
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden_imports = {"subprocess", "signal"}
    forbidden_attrs = {"kill", "killpg", "pidfd_open", "pidfd_send_signal", "system", "popen"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                assert node.module.split(".")[0] not in forbidden_imports
        elif isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_attrs
    # Only kernel boot_id may be read from /proc; never scan /proc/<pid> entries.
    assert "/proc/" not in source.replace("/proc/sys/kernel/random/boot_id", "")
