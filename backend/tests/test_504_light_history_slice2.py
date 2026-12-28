"""Spec 504 Slice 2: velocity_record wiring, openfoam_postprocess tool entry, routes, lifecycle, staleness, and Hermes tools."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes.supervisor import HermesSupervisor, dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.bluecad.cfd_pipe import case_runs, generic_flow_execution, light_execution, streamline_case
from app.modules.bluecad.cfd_pipe.generic_flow_execution import execute_generic_flow
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.snappy_execution import FINAL_TIME, POLYMESH_FILES, SnappyMeshExecution
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces import design_generic_cfd, design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _mapping
from tests.test_491_generic_flow_execution import (
    CANDIDATE_DIGEST,
    MESH_SETUP_DIGEST,
    _mesh_fixture,
    _solver_log,
    _write_fake_postprocessing,
)
from tests.test_506_single_body_mapping import face_mapping, pipe_spec

FIXTURE = Path(__file__).parent / "fixtures" / "light_history"
RECORDED = json.loads((FIXTURE / "recorded.json").read_text(encoding="utf-8"))
HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-20T00:00:00+00:00", "test meminfo", "test disk")


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    record: dict = {}
    while time.time() < deadline:
        record = client.get(url).json()
        if record.get("state") in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def _write_light_fixture_polymesh(mesh_dir: Path) -> tuple[dict[str, str], dict[str, int]]:
    poly_dst = mesh_dir / str(FINAL_TIME) / "polyMesh"
    poly_dst.mkdir(parents=True, exist_ok=True)
    digests = {}
    for name in POLYMESH_FILES:
        data = (FIXTURE / "polyMesh" / name).read_bytes()
        (poly_dst / name).write_bytes(data)
        digests[name] = hashlib.sha256(data).hexdigest()
    return digests, {"inlet": 16, "outlet": 16, "walls": 96, "background": 0}


def _setup_mesh_and_flow(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
    *,
    with_velocity: bool = True,
    converged: bool = True,
    solver_mode: str = "simpleFoam",
) -> tuple[str, str, str, str, str]:
    project_id, base, component_id = _project(client, slug)
    _add_candidate(project_id, f"cand-{slug}", pipe_spec())
    _attach(client, base, project_id, component_id, "geometry", candidate_id=f"cand-{slug}")

    faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
    rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
    mapping = face_mapping(faces)
    mapping["enclosure_wall"]["name"] = "walls"
    assert client.put(
        f"{base}/{component_id}/cfd-mesh/setup",
        json={
            "mapping": mapping,
            "expected_revision": rev,
            "expected_active_version_id": project_id,
        },
    ).status_code == 200

    def fake_snappy(_region, _settings, _limits, case_dir: Path, **_kw):
        digests, patch_faces = _write_light_fixture_polymesh(case_dir)
        return SnappyMeshExecution(
            status="meshed",
            settings={"values": {}},
            limits={"values": {}},
            cells=96,
            polymesh_sha256=digests,
            patch_faces=patch_faces,
        )

    monkeypatch.setattr(case_runs, "run_snappy_mesh", fake_snappy)
    mesh_run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
    mesh_done = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{mesh_run_id}", {"finished", "failed"})
    assert mesh_done["state"] == "finished"

    rev_now = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
    assert client.put(
        f"{base}/{component_id}/generic-cfd-setup",
        json={
            "mesh_run_id": mesh_run_id,
            "settings": {
                "values": {"solver_mode": solver_mode, "inlet_velocity_m_s": 0.01},
                "sources": {"solver_mode": "user", "inlet_velocity_m_s": "user"},
            },
            "expected_revision": rev_now,
            "expected_active_version_id": project_id,
        },
    ).status_code == 200

    def fake_flow(admission, **kwargs):
        case_dir = Path(kwargs["case_dir"])
        case_dir.mkdir(parents=True, exist_ok=True)
        vel = None
        if with_velocity:
            (case_dir / "1").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FIXTURE / "U", case_dir / "1" / "U")
            vel = streamline_case.velocity_record(
                case_dir, "1", kwargs["mesh_run_record"]["mesh"]["polymesh_sha256"]
            )
        return generic_flow_execution.GenericFlowExecution(
            status="finished",
            solver_mode=admission.values["solver_mode"],
            settings={"values": dict(admission.values), "sources": dict(admission.sources)},
            setup_digest=admission.setup_digest,
            mesh_run_id=kwargs["mesh_run_id"],
            candidate_digest=kwargs["current_candidate_digest"],
            mesh_setup_digest=kwargs["current_mesh_setup_digest"],
            patches={"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "walls"},
            residual_converged=converged,
            final_time="1",
            velocity=vel,
            observables={"pressure_drop_pa": 1.0},
        )

    monkeypatch.setattr(case_runs, "execute_generic_flow", fake_flow)
    flow_run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
    flow_done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{flow_run_id}", {"finished", "failed"})
    assert flow_done["state"] == "finished"
    return project_id, base, component_id, mesh_run_id, flow_run_id


def _recorded_postprocess(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []

    def run_tool(tool_id, args, cwd, timeout, registry_path=None, *, cancel=None, on_stdout=None, limits=None):
        assert tool_id == "openfoam_postprocess"
        calls.append(Path(cwd))
        if on_stdout is not None:
            on_stdout("End\n")
        name = f"rays_{Path(cwd).name}.vtp" if Path(cwd).name.startswith("beam") else "tracks.vtp"
        output = Path(cwd) / "postProcessing" / "sets" / "tracks" / "1"
        output.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE / name, output / "track0.vtp")
        return ToolRunResult(0, "End\n", "")

    monkeypatch.setattr(light_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})
    monkeypatch.setattr(light_execution, "run_tool", run_tool)
    return calls


# --- 1. bluecad_tools.yaml & velocity_record wiring --------------------------------------------------------------------
def test_openfoam_postprocess_in_bluecad_tools_yaml() -> None:
    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "configs" / "bluecad_tools.yaml").read_text())
    entry = next(t for t in cfg["tools"] if t["id"] == "openfoam_postprocess")
    assert entry["integration_mode"] == "subprocess"
    assert entry["version_pin"] == "v2412"
    assert entry["license"]["boundary"] == "C"
    assert {"two_phase_field_observables", "streamline_tracks", "collimated_light_rays"} <= set(entry["capabilities"])


def test_execute_generic_flow_records_velocity_only_after_reconstruct_and_when_final_time_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Serial run records U digest
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path / "serial")
    case_serial = tmp_path / "flow_serial"
    admission = admit_generic_flow_settings({"endTime": 10, "writeInterval": 10}, {"endTime": "user", "writeInterval": "user"}, host_readings=HOST)
    log_text = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})

    def fake_serial(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        _write_fake_postprocessing(Path(cwd), final_time="10", thermal=False)
        (Path(cwd) / "10" / "U").write_bytes(b"serial-U-field")
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_serial)
    res_s = execute_generic_flow(
        admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=case_serial,
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_s.status == "finished"
    assert res_s.velocity is not None
    assert res_s.velocity["time"] == "10"
    assert res_s.velocity["sha256"] == hashlib.sha256(b"serial-U-field").hexdigest()
    assert res_s.velocity["polymesh_sha256"] == mesh_rec["mesh"]["polymesh_sha256"]

    # Parallel run records U only AFTER reconstructPar completes
    mesh_rec2, mesh_setup2, mesh_dir2 = _mesh_fixture(tmp_path / "mpi")
    prefix = tmp_path / "of_prefix"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "lib" / "mpich-3.3").mkdir(parents=True)
    (prefix / "lib" / "mpich-3.3" / "libPstream.so").write_bytes(b"so")
    monkeypatch.setattr(
        generic_flow_execution, "resolve_tool",
        lambda *_: {"version_pin": "v2412", "entrypoint": str(prefix / "bin" / "simpleFoam")},
    )
    admission_mpi = admit_generic_flow_settings(
        {"processors": 2, "endTime": 10, "writeInterval": 10},
        {"processors": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    events: list[str] = []

    def fake_mpi(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        events.append(tool_id)
        cdir = Path(cwd)
        if tool_id == "openfoam_mpiexec":
            _write_fake_postprocessing(cdir, final_time="10", thermal=False)
            (cdir / "processor0" / "10").mkdir(parents=True, exist_ok=True)
            (cdir / "processor0" / "10" / "U").write_bytes(b"proc0-U")
            return ToolRunResult(0, log_text, "")
        if tool_id == "openfoam_reconstructpar":
            (cdir / "10" / "U").write_bytes(b"reconstructed-U")
        return ToolRunResult(0, f"{tool_id} ok\n", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_mpi)
    res_p = execute_generic_flow(
        admission_mpi, mesh_run_id=mesh_rec2["run_id"], mesh_run_record=mesh_rec2, mesh_setup=mesh_setup2,
        mesh_case_dir=mesh_dir2, case_dir=tmp_path / "flow_mpi",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_p.status == "finished"
    assert events == ["openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar", "openfoam_postprocess"]
    assert res_p.velocity is not None
    assert res_p.velocity["sha256"] == hashlib.sha256(b"reconstructed-U").hexdigest()

    # final_time is None -> velocity_record must NOT be called
    called_vr = False

    def fail_vr(*_a, **_kw):
        nonlocal called_vr
        called_vr = True
        raise AssertionError("velocity_record must not be called when final_time is None")

    monkeypatch.setattr(generic_flow_execution, "velocity_record", fail_vr)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})

    def fake_no_time(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_no_time)
    res_none = execute_generic_flow(
        admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "flow_notime",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_none.final_time is None and res_none.velocity is None and not called_vr


# --- 2. Routes, lifecycle, threshold rerun, and per-stage staleness -----------------------------------------------------
def test_light_history_routes_lifecycle_threshold_rerun_and_staleness(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id, flow_run_id = _setup_mesh_and_flow(client, monkeypatch, "lh-routes")

        # Schema endpoint
        schema_resp = client.get(f"{base}/{component_id}/light-history-schema")
        assert schema_resp.status_code == 200
        schema_body = schema_resp.json()
        assert schema_body["algorithm"] == "504-light-v1"
        assert "seeds" in schema_body["fields"] and "dark_threshold_w_m2" in schema_body["fields"]
        assert schema_body["read_only_settings"]["ray_nSubCycle"]["value"] == 2
        assert "scattering" in schema_body["not_included"]

        assert client.get(f"{base}/{component_id}/light-history-setup").json() is None

        # Refuses legacy flow run lacking velocity digest
        _, base2, comp2, _, legacy_flow_id = _setup_mesh_and_flow(client, monkeypatch, "lh-legacy", with_velocity=False)
        rev2 = client.get(base2).json()[0]["revision"]
        legacy_put = client.put(
            f"{base2}/{comp2}/light-history-setup",
            json={
                "flow_run_id": legacy_flow_id,
                "tracks": {"values": {"seeds": [[0.01, 0.02, 0.02]]}, "sources": {"seeds": "user"}},
                "expected_revision": rev2,
                "expected_active_version_id": base2.split("/")[4],
            },
        )
        assert legacy_put.status_code == 409
        assert legacy_put.json()["detail"]["code"] == "VELOCITY_NOT_RECORDED"

        # Test opaque internal-body window refusal on a separate 2-solid component
        _add_candidate(project_id, "cand-opaque", SPEC)
        comp_op_id = client.post(
            base,
            json={"name": "opaque-part", "parent_id": None, "expected_active_version_id": project_id},
        ).json()["id"]
        rev_op1 = next(c for c in client.get(base).json() if c["id"] == comp_op_id)["revision"]
        assert client.put(
            f"{base}/{comp_op_id}/geometry",
            json={"candidate_id": "cand-opaque", "expected_revision": rev_op1, "expected_active_version_id": project_id},
        ).status_code == 200
        faces_2 = client.get(f"{base}/{comp_op_id}/cfd-mesh/faces").json()
        mapping_2 = _mapping(faces_2)
        solid_patch = mapping_2["solid_wall"]["name"]
        rev_op2 = next(c for c in client.get(base).json() if c["id"] == comp_op_id)["revision"]
        assert client.put(
            f"{base}/{comp_op_id}/cfd-mesh/setup",
            json={"mapping": mapping_2, "expected_revision": rev_op2, "expected_active_version_id": project_id},
        ).status_code == 200

        def fake_snappy_4patch(_region, _settings, _limits, case_dir: Path, **_kw):
            poly_dst = case_dir / str(FINAL_TIME) / "polyMesh"
            poly_dst.mkdir(parents=True, exist_ok=True)
            digests = {}
            for name in POLYMESH_FILES:
                if name == "boundary":
                    data = (
                        b"FoamFile { version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
                        b"4\n(\n"
                        b"    inlet { type patch; nFaces 16; startFace 240; }\n"
                        b"    outlet { type patch; nFaces 16; startFace 256; }\n"
                        b"    wall { type wall; nFaces 64; startFace 272; }\n"
                        b"    body_wall { type wall; nFaces 32; startFace 336; }\n"
                        b")\n"
                    )
                else:
                    data = (FIXTURE / "polyMesh" / name).read_bytes()
                (poly_dst / name).write_bytes(data)
                digests[name] = hashlib.sha256(data).hexdigest()
            return SnappyMeshExecution(
                status="meshed", settings={"values": {}}, limits={"values": {}},
                cells=96, polymesh_sha256=digests,
                patch_faces={"inlet": 16, "outlet": 16, "wall": 64, "body_wall": 32, "background": 0},
            )

        monkeypatch.setattr(case_runs, "run_snappy_mesh", fake_snappy_4patch)
        m_op = client.post(f"{base}/{comp_op_id}/cfd-mesh-runs").json()["run_id"]
        _wait(client, f"{base}/{comp_op_id}/cfd-mesh-runs/{m_op}", {"finished", "failed"})
        rev_op3 = next(c for c in client.get(base).json() if c["id"] == comp_op_id)["revision"]
        assert client.put(
            f"{base}/{comp_op_id}/generic-cfd-setup",
            json={"mesh_run_id": m_op, "settings": {"values": {}, "sources": {}}, "expected_revision": rev_op3, "expected_active_version_id": project_id},
        ).status_code == 200

        def fake_flow_4patch(admission, **kwargs):
            cdir = Path(kwargs["case_dir"])
            (cdir / "1").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FIXTURE / "U", cdir / "1" / "U")
            vel = streamline_case.velocity_record(cdir, "1", kwargs["mesh_run_record"]["mesh"]["polymesh_sha256"])
            return generic_flow_execution.GenericFlowExecution(
                status="finished", solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest, mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"], mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                patches={"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "wall", "solid_wall": "body_wall"},
                residual_converged=True, final_time="1", velocity=vel, observables={"pressure_drop_pa": 1.0},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", fake_flow_4patch)
        f_op = client.post(f"{base}/{comp_op_id}/generic-cfd-runs").json()["run_id"]
        _wait(client, f"{base}/{comp_op_id}/generic-cfd-runs/{f_op}", {"finished", "failed"})
        rev_op4 = next(c for c in client.get(base).json() if c["id"] == comp_op_id)["revision"]
        opaque_put = client.put(
            f"{base}/{comp_op_id}/light-history-setup",
            json={
                "flow_run_id": f_op,
                "tracks": {"values": {"seeds": [[0.012, 0.02, 0.02]]}, "sources": {"seeds": "user"}},
                "light": {
                    "values": {
                        "window_patches": [solid_patch],
                        "beams": [{"direction": [1, 0, 0], "flux_w_m2": 100.0}],
                        "absorption_coefficient_1_m": 20.0,
                    },
                    "sources": {"window_patches": "user", "beams": "user", "absorption_coefficient_1_m": "user"},
                },
                "expected_revision": rev_op4,
                "expected_active_version_id": project_id,
            },
        )
        assert opaque_put.status_code == 422
        assert opaque_put.json()["detail"]["code"] == "WINDOW_OPAQUE"

        # Save tracks-only setup first -> run tracks before light exists
        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        tracks_only_put = client.put(
            f"{base}/{component_id}/light-history-setup",
            json={
                "flow_run_id": flow_run_id,
                "tracks": {
                    "values": {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"]},
                    "sources": {"seeds": "user", "nSubCycle": "user"},
                },
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        )
        assert tracks_only_put.status_code == 200, tracks_only_put.text
        assert tracks_only_put.json()["light_digest"] is None

        calls = _recorded_postprocess(monkeypatch)
        tracks_run = client.post(f"{base}/{component_id}/light-history-runs")
        assert tracks_run.status_code == 202, tracks_run.text
        t_run_id = tracks_run.json()["run_id"]
        t_done = _wait(client, f"{base}/{component_id}/light-history-runs/{t_run_id}", {"finished", "failed"})
        assert t_done["state"] == "finished", f"{t_done.get('reasons')} | {t_done.get('message')}"
        assert t_done["tracks_only"] is True
        assert len(calls) == 1

        # Save full setup (tracks + light + exposure)
        rev_now = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        full_put = client.put(
            f"{base}/{component_id}/light-history-setup",
            json={
                "flow_run_id": flow_run_id,
                "tracks": {
                    "values": {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"]},
                    "sources": {"seeds": "user", "nSubCycle": "user"},
                },
                "light": {
                    "values": {
                        "window_patches": RECORDED["window_patches"],
                        "beams": RECORDED["beams"],
                        "absorption_coefficient_1_m": RECORDED["absorption_coefficient_1_m"],
                    },
                    "sources": {"window_patches": "user", "beams": "user", "absorption_coefficient_1_m": "user"},
                },
                "exposure": {"values": {"dark_threshold_w_m2": 10.0}, "sources": {"dark_threshold_w_m2": "user"}},
                "expected_revision": rev_now,
                "expected_active_version_id": project_id,
            },
        )
        assert full_put.status_code == 200, full_put.text

        # Tracks-only run now sees light_setup_changed & exposure_setup_changed, but NOT tracks_setup_changed
        t_detail = client.get(f"{base}/{component_id}/light-history-runs/{t_run_id}").json()
        assert t_detail["stage_stale"]["tracks"] is False
        assert t_detail["stage_stale"]["light"] is True

        calls.clear()
        full_run = client.post(f"{base}/{component_id}/light-history-runs")
        assert full_run.status_code == 202, full_run.text
        f_run_id = full_run.json()["run_id"]
        f_done = _wait(client, f"{base}/{component_id}/light-history-runs/{f_run_id}", {"finished", "failed"})
        assert f_done["state"] == "finished", f_done
        assert len(calls) == 3  # 1 tracks + 2 beams

        detail = client.get(f"{base}/{component_id}/light-history-runs/{f_run_id}?include_field=true").json()
        assert detail["distribution"]["included"] == 2
        assert detail["distribution"]["excluded_reasons"] == {"patch": 1, "seed_dropped": 1}
        assert detail["field_summary"]["available"] is True and detail["field_summary"]["count"] == 96
        assert len(detail["field_g_w_m2"]) == 96
        assert detail["stale"] is False

        # Threshold-only rerun preserves tracks and G, changes only exposure + provenance
        calls.clear()
        rerun_resp = client.post(
            f"{base}/{component_id}/light-history-runs/{f_run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 80.0, "source": "user"},
        )
        assert rerun_resp.status_code == 201, rerun_resp.text
        assert calls == []  # zero OpenFOAM calls!
        rerun = rerun_resp.json()
        assert rerun["threshold_rerun_of"] == f_run_id
        assert rerun["stale"] is False
        assert rerun["stage_stale"] == {"tracks": False, "light": False, "exposure": False}
        assert rerun["coverage"]["scope"]["physics"]["exposure"] is True
        assert rerun["tracks_digest"] == detail["tracks_digest"]
        assert rerun["light_digest"] == detail["light_digest"]
        assert rerun["exposure_digest"] != detail["exposure_digest"]
        # Bool threshold must be rejected (not coerced to 1.0)
        bool_resp = client.post(
            f"{base}/{component_id}/light-history-runs/{f_run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": True, "source": "user"},
        )
        assert bool_resp.status_code == 422
        assert [t["g_w_m2"] for t in rerun["results"]["tracks"]] == [t["g_w_m2"] for t in detail["results"]["tracks"]]
        assert [t["points"] for t in rerun["results"]["tracks"]] == [t["points"] for t in detail["results"]["tracks"]]
        assert [t["exposure"]["dose_j_m2"] for t in rerun["results"]["tracks"]] == [
            t["exposure"]["dose_j_m2"] for t in detail["results"]["tracks"]
        ]
        assert rerun["results"]["tracks"][0]["exposure"]["dark_time_s"] >= detail["results"]["tracks"][0]["exposure"]["dark_time_s"]

        # Changing only dark_threshold_w_m2 in setup marks only exposure stale on f_done
        rev_exp = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        assert client.put(
            f"{base}/{component_id}/light-history-setup",
            json={
                "flow_run_id": flow_run_id,
                "tracks": {
                    "values": {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"]},
                    "sources": {"seeds": "user", "nSubCycle": "user"},
                },
                "light": {
                    "values": {
                        "window_patches": RECORDED["window_patches"],
                        "beams": RECORDED["beams"],
                        "absorption_coefficient_1_m": RECORDED["absorption_coefficient_1_m"],
                    },
                    "sources": {"window_patches": "user", "beams": "user", "absorption_coefficient_1_m": "user"},
                },
                "exposure": {"values": {"dark_threshold_w_m2": 50.0}, "sources": {"dark_threshold_w_m2": "user"}},
                "expected_revision": rev_exp,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200
        f_after_exp = client.get(f"{base}/{component_id}/light-history-runs/{f_run_id}").json()
        assert f_after_exp["stage_stale"] == {"tracks": False, "light": False, "exposure": True}

        # Geometry change marks tracks, light, and exposure stale
        _add_candidate(project_id, "cand-lh-changed", pipe_spec(diameter=24.0))
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-lh-changed")
        setup_after_geom = client.get(f"{base}/{component_id}/light-history-setup").json()
        assert setup_after_geom["stale"] is True
        assert "geometry_changed" in setup_after_geom["stale_reasons"]
        f_after_geom = client.get(f"{base}/{component_id}/light-history-runs/{f_run_id}").json()
        assert f_after_geom["stage_stale"] == {"tracks": True, "light": True, "exposure": True}
        assert client.post(f"{base}/{component_id}/light-history-runs").status_code == 409


# --- 3. Hermes chat tools parity, chat attribution, undo, and refusal telemetry ----------------------------------------
def test_hermes_light_history_tools_parity_chat_attribution_and_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, _mesh_run_id, flow_run_id = _setup_mesh_and_flow(client, monkeypatch, "lh-tool")

        worker = HermesSupervisor(sys.executable)
        brief = SurfaceBrief(
            surface="none", route_id="none", workspace_id=project_id,
            summary="none", text="", digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(
            worker, project_id, "thread-504", SurfaceRef(route_id="none"), brief,
            question="Set streamline particle tracer seeds, irradiance beams, and dark threshold",
        )
        read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_read")
        act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_act")
        session = AgentSessionRef(
            jarvis_thread_id="thread-504", hermes_session_id="hermes-504", profile_id="isaac",
            workspace_id=project_id, generation=1, upstream_revision="test",
        )
        now = datetime.now(UTC)

        def call_tool(cap: str, grant_id: str, arguments: dict, call_id: str):
            return dispatch_tool(
                StructuredToolCall(
                    call_id=call_id, capability_id=cap, grant_id=grant_id, correlation_id=f"corr-{call_id}",
                    session_ref=session, arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60),
                ),
                live_grants=worker.live_grants,
                ai_job_id="ai-job-504",
            )

        # Read schema & empty setup
        r_schema = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_light_schema"}, "r1")
        assert r_schema.status == "succeeded" and "dark_threshold_w_m2" in r_schema.result["fields"]

        r_setup = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_light_setup"}, "r2")
        assert r_setup.status == "succeeded" and r_setup.result["setup"] is None
        assert [f["run_id"] for f in r_setup.result["eligible_flow_runs"]] == [flow_run_id]

        # Refusal telemetry on unknown setting
        a_bad = call_tool(
            "jarvis.generic_cfd_act", act_grant.grant_id,
            {"op": "set_light_setup", "flow_run_id": flow_run_id, "tracks": {"seeds": [[0.01, 0.02, 0.02]], "trackLength": 1.0}},
            "a1",
        )
        assert a_bad.status == "refused" and a_bad.error_code == "setting_read_only"

        # User saves seeds & nSubCycle first, then chat updates dark_threshold_w_m2 & light -> preserves user sources
        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        assert client.put(
            f"{base}/{component_id}/light-history-setup",
            json={
                "flow_run_id": flow_run_id,
                "tracks": {
                    "values": {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"]},
                    "sources": {"seeds": "user", "nSubCycle": "user"},
                },
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        a_chat = call_tool(
            "jarvis.generic_cfd_act", act_grant.grant_id,
            {
                "op": "set_light_setup",
                "light": {
                    "window_patches": RECORDED["window_patches"],
                    "beams": RECORDED["beams"],
                    "absorption_coefficient_1_m": RECORDED["absorption_coefficient_1_m"],
                },
                "exposure": {"dark_threshold_w_m2": 10.0},
            },
            "a2",
        )
        assert a_chat.status == "succeeded", a_chat
        assert a_chat.result["undo_token"]
        assert a_chat.result["settings"]["tracks"]["sources"]["seeds"] == "user"
        assert a_chat.result["settings"]["light"]["sources"]["beams"] == "chat"
        assert a_chat.result["settings"]["exposure"]["sources"]["dark_threshold_w_m2"] == "chat"

        # Start light run via chat tool and wait for completion
        _recorded_postprocess(monkeypatch)
        a_start = call_tool("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "start_light_run"}, "a3")
        assert a_start.status == "succeeded", a_start
        run_id = a_start.result["run_id"]

        r_run = call_tool(
            "jarvis.generic_cfd_read", read_grant.grant_id,
            {"op": "get_light_run", "run_id": run_id, "wait_seconds": 10}, "r3",
        )
        assert r_run.status == "succeeded" and r_run.result["run"]["state"] == "finished", (
            f"{r_run.result['run'].get('reasons')} | {r_run.result['run'].get('message')}"
        )
        assert r_run.result["run"]["results"]["distribution"]["included"] == 2

        r_list = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "list_light_runs"}, "r4")
        assert [r["run_id"] for r in r_list.result["runs"]] == [run_id]

        # Threshold rerun via chat tool
        a_rerun = call_tool(
            "jarvis.generic_cfd_act", act_grant.grant_id,
            {"op": "rerun_light_threshold", "run_id": run_id, "dark_threshold_w_m2": 80.0}, "a4",
        )
        assert a_rerun.status == "succeeded", a_rerun
        assert a_rerun.result["threshold_rerun_of"] == run_id
        assert a_rerun.result["source"] == "agent"
        assert a_rerun.result["settings"]["exposure"]["sources"]["dark_threshold_w_m2"] == "chat"

        # Threshold rerun updated the saved setup with its own undo token, superseding a_chat's token
        assert a_rerun.result["undo_token"]
        superseded_resp = client.post(f"{base}/{component_id}/light-history-setup/undo/{a_chat.result['undo_token']}")
        assert superseded_resp.status_code == 409
        assert superseded_resp.json()["detail"]["code"] == "undo_superseded"

        # Undoing a_rerun restores the pre-rerun setup (dark_threshold_w_m2=10.0, user seeds intact)
        undo_resp = client.post(f"{base}/{component_id}/light-history-setup/undo/{a_rerun.result['undo_token']}")
        assert undo_resp.status_code == 200
        restored = undo_resp.json()["setup"]
        assert restored["settings"]["exposure"]["values"]["dark_threshold_w_m2"] == 10.0
        assert restored["settings"]["tracks"]["sources"]["seeds"] == "user"

        # Strict argument validation & refusal telemetry (P2 #6)
        from types import SimpleNamespace

        from app.modules.agents.hermes import cfd_steps
        from app.modules.agents.hermes.generic_cfd_tool import dispatch_generic_cfd_read_tool
        from app.modules.agents.hermes.refusals import take_refusal

        bad_cases = [
            ("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_light_run", "run_id": run_id, "include_samples": "false"}, "bad-bool", "invalid_arguments"),
            ("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_light_run", "run_id": "0" * 32}, "missing-read-run", "cfd_run_not_found"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "set_light_setup", "dark_threshold_w_m2": 20.0}, "bad-top-thr", "invalid_arguments"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "rerun_light_threshold", "run_id": run_id, "exposure": "20"}, "bad-exp-type", "invalid_arguments"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "rerun_light_threshold", "run_id": run_id, "exposure": {"dark_threshold_w_m2": 20.0, "extra": 1}}, "bad-exp-extra", "invalid_arguments"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "rerun_light_threshold", "run_id": run_id, "settings": {"dark_threshold_w_m2": 20.0, "extra": 1}}, "bad-set-extra", "invalid_arguments"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "stop_light_run", "run_id": "0" * 32}, "missing-stop-run", "cfd_run_not_found"),
            ("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "rerun_light_threshold", "run_id": "0" * 32, "dark_threshold_w_m2": 20.0}, "missing-rerun", "cfd_run_not_found"),
        ]
        for cap, gid, arguments, cid, expected_err in bad_cases:
            res = call_tool(cap, gid, arguments, cid)
            assert res.status == "refused", (cid, res)
            assert res.error_code == expected_err, (cid, res)
            assert take_refusal(cid), f"missing note_refusal telemetry for {cid}"

        for bad_wait, cid in ((float("nan"), "bad-nan"), (float("inf"), "bad-inf")):
            with pytest.raises(cfd_steps.StepRefused):
                cfd_steps._check_wait(bad_wait)
            out, err = dispatch_generic_cfd_read_tool(
                SimpleNamespace(call_id=cid, arguments={"op": "get_light_run", "run_id": run_id, "wait_seconds": bad_wait}),
                project_id,
                "",
            )
            assert out is None and err == "invalid_arguments"
            assert take_refusal(cid), f"missing note_refusal telemetry for {cid}"


def test_light_history_threshold_rerun_guards_atomicity_and_start_active_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.database import open_sqlite_connection
    from app.modules.ai.thread_service import _has_generic_cfd_keywords

    # P3 #8: chat keyword routing matches light-history vocabulary
    for kw in ("exposure", "absorption", "dark", "luce", "esposizione", "assorbimento"):
        assert _has_generic_cfd_keywords(f"Check {kw} along tracks")

    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, _mesh_run_id, flow_run_id = _setup_mesh_and_flow(
            client, monkeypatch, "lh-guards"
        )
        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        assert client.put(
            f"{base}/{component_id}/light-history-setup",
            json={
                "flow_run_id": flow_run_id,
                "tracks": {
                    "values": {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"]},
                    "sources": {"seeds": "user", "nSubCycle": "user"},
                },
                "light": {
                    "values": {
                        "window_patches": RECORDED["window_patches"],
                        "beams": RECORDED["beams"],
                        "absorption_coefficient_1_m": RECORDED["absorption_coefficient_1_m"],
                    },
                    "sources": {"window_patches": "user", "beams": "user", "absorption_coefficient_1_m": "user"},
                },
                "exposure": {"values": {"dark_threshold_w_m2": 10.0}, "sources": {"dark_threshold_w_m2": "user"}},
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        _recorded_postprocess(monkeypatch)
        run_id = client.post(f"{base}/{component_id}/light-history-runs").json()["run_id"]
        done = _wait(client, f"{base}/{component_id}/light-history-runs/{run_id}", {"finished", "failed"})
        assert done["state"] == "finished"

        # Successful threshold rerun emits DesignComponentLightHistorySetupSet log_event
        ok_rerun = client.post(
            f"{base}/{component_id}/light-history-runs/{run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 25.0, "source": "user"},
        )
        assert ok_rerun.status_code == 201, ok_rerun.text
        with open_sqlite_connection(read_only=True) as conn:
            events = conn.execute(
                "SELECT payload FROM events WHERE event_type = 'DesignComponentLightHistorySetupSet' "
                "AND target_id = ? ORDER BY rowid DESC",
                (component_id,),
            ).fetchall()
            assert any(json.loads(ev["payload"]).get("threshold_rerun_of") == run_id for ev in events)

        # P1 #1a: Stale-parent setup mismatch refusal (concurrent tracks_digest change before BEGIN IMMEDIATE)
        # Also verify disk directory created before DB commit is cleaned up on failure.
        runs_dir = Path(case_runs._component_dir(project_id, component_id))
        before_dirs = {p.name for p in runs_dir.iterdir()}
        orig_rerun = case_runs.rerun_light_history_threshold

        def mutate_setup_after_disk(*args, **kwargs):
            res = orig_rerun(*args, **kwargs)
            with open_sqlite_connection() as conn:
                conn.execute(
                    "UPDATE design_component_light_setups SET tracks_digest = 'sha256:stale' WHERE component_id = ?",
                    (component_id,),
                )
                conn.commit()
            return res

        monkeypatch.setattr(case_runs, "rerun_light_history_threshold", mutate_setup_after_disk)
        stale_resp = client.post(
            f"{base}/{component_id}/light-history-runs/{run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 30.0, "source": "user"},
        )
        assert stale_resp.status_code == 409
        assert stale_resp.json()["detail"]["code"] == "light_run_stale"
        assert {p.name for p in runs_dir.iterdir()} == before_dirs

        # Restore tracks_digest and verify upfront stale-parent setup mismatch refusal
        upfront_stale = client.post(
            f"{base}/{component_id}/light-history-runs/{run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 30.0, "source": "user"},
        )
        assert upfront_stale.status_code == 409
        assert upfront_stale.json()["detail"]["code"] == "light_run_stale"

        with open_sqlite_connection() as conn:
            conn.execute(
                "UPDATE design_component_light_setups SET tracks_digest = ? WHERE component_id = ?",
                (done["tracks_digest"], component_id),
            )
            conn.commit()

        # Create an inactive v2 first so activating v2 leaves v1 inactive with an active sibling
        v2_resp = client.post(
            f"/workspaces/{project_id}/design-versions",
            json={"label": "v2", "mode": "empty", "expected_active_version_id": project_id},
        )
        assert v2_resp.status_code == 201, v2_resp.text
        v2_id = next(v["id"] for v in v2_resp.json()["versions"] if v["id"] != project_id)

        # P1 #1b: Concurrent inactive-version refusal during threshold rerun cleans up disk dir
        def deactivate_after_disk(*args, **kwargs):
            res = orig_rerun(*args, **kwargs)
            with open_sqlite_connection() as conn:
                conn.execute(
                    "UPDATE design_project_versions SET active = 0 WHERE project_id = ? AND id = ?",
                    (project_id, project_id),
                )
                conn.execute(
                    "UPDATE design_project_versions SET active = 1 WHERE project_id = ? AND id = ?",
                    (project_id, v2_id),
                )
                conn.commit()
            return res

        monkeypatch.setattr(case_runs, "rerun_light_history_threshold", deactivate_after_disk)
        inactive_rerun = client.post(
            f"{base}/{component_id}/light-history-runs/{run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 35.0, "source": "user"},
        )
        assert inactive_rerun.status_code == 409
        assert {p.name for p in runs_dir.iterdir()} == before_dirs

        # Upfront inactive-version refusal on threshold-rerun AND synchronous active-version gate on start (P2 #4)
        monkeypatch.setattr(case_runs, "rerun_light_history_threshold", orig_rerun)
        assert client.post(
            f"{base}/{component_id}/light-history-runs/{run_id}/threshold-rerun",
            json={"dark_threshold_w_m2": 35.0, "source": "user"},
        ).status_code == 409

        start_called = False

        def fail_if_start_called(*_a, **_kw):
            nonlocal start_called
            start_called = True
            raise AssertionError("start_light_history_run must not be called for an inactive version")

        monkeypatch.setattr(case_runs, "start_light_history_run", fail_if_start_called)
        start_inactive = client.post(f"{base}/{component_id}/light-history-runs")
        assert start_inactive.status_code == 409
        assert start_called is False
        assert {p.name for p in runs_dir.iterdir()} == before_dirs
