"""Spec 509: Generic CFD 3D surface & cutting-plane export, bounded VTK reader, routes, and Hermes tool."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes.generic_cfd_tool import (
    dispatch_generic_cfd_act_tool,
    dispatch_generic_cfd_read_tool,
)
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.cfd_pipe import case_runs, field_export, generic_flow_execution
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    generic_flow_dictionaries,
    repostprocess_generic_flow,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GenericFlowSettingError,
    admit_generic_flow_postprocess_settings,
    admit_generic_flow_settings,
    generic_flow_postprocess_schema,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspaces import design_generic_cfd, design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _changed, _mapping

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-20T00:00:00+00:00", "test meminfo", "test disk")
PATCHES_TWO_BODY = {
    "enclosure_wall": "enclosure_wall",
    "solid_wall": "solid_wall",
    "inlet": "inlet",
    "outlet": "outlet",
}
PATCHES_SINGLE_BODY = {
    "enclosure_wall": "enclosure_wall",
    "inlet": "inlet",
    "outlet": "outlet",
}


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _vtk_polydata(
    *,
    points: list[tuple[float, float, float]] | None = None,
    polygons: list[tuple[int, ...]] | None = None,
    scalars: dict[str, list[float]] | None = None,
    vectors: dict[str, list[tuple[float, float, float]]] | None = None,
    cell_scalars: dict[str, list[float]] | None = None,
) -> str:
    pts = points or [(0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.1, 0.2, 0.3)]
    polys = polygons or [(0, 1, 2)]
    lines = [
        "# vtk DataFile Version 2.0",
        "generic_fields_3d",
        "ASCII",
        "DATASET POLYDATA",
        f"POINTS {len(pts)} float",
        *[f"{x} {y} {z}" for x, y, z in pts],
        f"POLYGONS {len(polys)} {sum(1 + len(p) for p in polys)}",
        *[f"{len(p)} " + " ".join(str(i) for i in p) for p in polys],
    ]
    if scalars or vectors:
        lines.append(f"POINT_DATA {len(pts)}")
        for name, vals in (scalars or {}).items():
            lines.append(f"SCALARS {name} float 1")
            lines.append("LOOKUP_TABLE default")
            lines.extend(str(v) for v in vals)
        for name, vecs in (vectors or {}).items():
            lines.append(f"VECTORS {name} float")
            lines.extend(f"{vx} {vy} {vz}" for vx, vy, vz in vecs)
    if cell_scalars:
        lines.append(f"CELL_DATA {len(polys)}")
        for name, vals in cell_scalars.items():
            lines.append(f"SCALARS {name} float 1")
            lines.append("LOOKUP_TABLE default")
            lines.extend(str(v) for v in vals)
    return "\n".join(lines) + "\n"


def _write_generic_vtk_export(
    case_dir: Path,
    *,
    time_name: str = "100",
    solver_mode: str = "simpleFoam",
    simulation_type: str = "RAS",
    patches: dict[str, str] = PATCHES_TWO_BODY,
    cutting_planes: list[str] = (),
) -> None:
    flow_dir = case_dir / "postProcessing" / "generic_fields_3d_flow" / time_name
    wall_dir = case_dir / "postProcessing" / "generic_fields_3d_wall" / time_name
    flow_dir.mkdir(parents=True, exist_ok=True)
    wall_dir.mkdir(parents=True, exist_ok=True)

    wall_names = [patches["enclosure_wall"]]
    if "solid_wall" in patches:
        wall_names.append(patches["solid_wall"])
    flow_names = [*wall_names, patches["inlet"], patches["outlet"], *(f"plane_{n}" for n in cutting_planes)]

    for name in flow_names:
        scalars = {"p_rgh": [1.0, 2.0, 3.0], "T": [293.0, 294.0, 295.0]} if solver_mode == "buoyantBoussinesqSimpleFoam" else {"p": [0.5, 1.0, 1.5]}
        vectors = {"U": [(1.0, 0.0, 0.0), (0.0, 2.0, 0.0), (0.0, 0.0, 3.0)]}
        (flow_dir / f"{name}.vtk").write_text(_vtk_polydata(scalars=scalars, vectors=vectors), encoding="utf-8")

    for name in wall_names:
        scalars = {"yPlus": [1.2, 2.4, 3.6]} if simulation_type == "RAS" else {}
        vectors = {"wallShearStress": [(0.01, 0.0, 0.0), (0.0, 0.02, 0.0), (0.0, 0.0, 0.03)]}
        (wall_dir / f"{name}.vtk").write_text(_vtk_polydata(scalars=scalars, vectors=vectors), encoding="utf-8")


def test_postprocess_settings_validation_and_digest_separation() -> None:
    solver_adm = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"})
    pp_default = admit_generic_flow_postprocess_settings(None, None)
    assert pp_default.values == {"surfaces_enabled": True, "cutting_planes": []}
    assert pp_default.sources == {"surfaces_enabled": "default", "cutting_planes": "default"}

    pp_planes = admit_generic_flow_postprocess_settings(
        {
            "surfaces_enabled": True,
            "cutting_planes": [
                {"name": "mid_z", "point_m": [0.0, 0.0, 0.1], "normal": [0.0, 0.0, 1.0]},
            ],
        },
        {"cutting_planes": "user"},
        reserved_patch_names=PATCHES_TWO_BODY.values(),
    )
    assert pp_planes.postprocess_setup_digest != pp_default.postprocess_setup_digest
    # Solver setup_digest is completely invariant to post-process settings
    solver_adm_again = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"})
    assert solver_adm_again.setup_digest == solver_adm.setup_digest

    schema = generic_flow_postprocess_schema()
    assert schema["settings"]["cutting_planes"]["max_items"] == 6
    assert "interpolationScheme" in schema["fixed_settings"]

    # Domain checks: >6 planes, zero normal, invalid name, collision with mapped patch
    too_many = [{"name": f"p{i}", "point_m": [0, 0, 0], "normal": [1, 0, 0]} for i in range(7)]
    with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
        admit_generic_flow_postprocess_settings({"cutting_planes": too_many}, None)

    with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
        admit_generic_flow_postprocess_settings(
            {"cutting_planes": [{"name": "zero_n", "point_m": [0, 0, 0], "normal": [0.0, 0.0, 0.0]}]}, None
        )

    with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
        admit_generic_flow_postprocess_settings(
            {"cutting_planes": [{"name": "1bad", "point_m": [0, 0, 0], "normal": [1, 0, 0]}]}, None
        )

    with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
        admit_generic_flow_postprocess_settings(
            {"cutting_planes": [{"name": "foo", "point_m": [0, 0, 0], "normal": [1, 0, 0]}]},
            None,
            reserved_patch_names=["plane_foo", "inlet", "outlet", "enclosure_wall"],
        )


def test_dictionaries_emit_flow_and_wall_surfaces_with_gating() -> None:
    pp = admit_generic_flow_postprocess_settings(
        {"surfaces_enabled": True, "cutting_planes": [{"name": "slice_x", "point_m": [0.2, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]}]},
        {"cutting_planes": "user"},
    )
    # 1. simpleFoam RAS two-body: p, U on flow patches + plane_slice_x; wallShearStress, yPlus on walls only
    adm_ras = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "simulationType": "RAS"},
        {"solver_mode": "user", "simulationType": "user"},
    )
    cd_ras = generic_flow_dictionaries(adm_ras, PATCHES_TWO_BODY, 0.01, postprocess=pp)["system/controlDict"]
    assert "generic_fields_3d_flow" in cd_ras
    assert "generic_fields_3d_wall" in cd_ras
    assert "plane_slice_x" in cd_ras
    assert "basePoint" in cd_ras and "normalVector" in cd_ras
    assert "wallShearStress" in cd_ras and "yPlus" in cd_ras

    # 2. buoyantBoussinesqSimpleFoam laminar single-body: p_rgh, U, T; no yPlus; no solid_wall
    adm_lam = admit_generic_flow_settings(
        {"solver_mode": "buoyantBoussinesqSimpleFoam", "simulationType": "laminar"},
        {"solver_mode": "user", "simulationType": "user"},
        internal_body=False,
    )
    cd_lam = generic_flow_dictionaries(adm_lam, PATCHES_SINGLE_BODY, 0.01, postprocess=pp)["system/controlDict"]
    assert "generic_fields_3d_flow" in cd_lam
    assert "generic_fields_3d_wall" in cd_lam
    assert "p_rgh" in cd_lam
    assert "solid_wall" not in cd_lam
    wall_block = cd_lam.split("generic_fields_3d_wall", 1)[1]
    assert "yPlus" not in wall_block
    assert "plane_slice_x" not in wall_block

    # 3. surfaces_enabled=False omits both function objects
    pp_off = admit_generic_flow_postprocess_settings({"surfaces_enabled": False}, {"surfaces_enabled": "user"})
    cd_off = generic_flow_dictionaries(adm_ras, PATCHES_TWO_BODY, 0.01, postprocess=pp_off)["system/controlDict"]
    assert "generic_fields_3d_flow" not in cd_off
    assert "generic_fields_3d_wall" not in cd_off


def test_bounded_vtk_reader_fields_units_bounds_and_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = tmp_path / "case"
    _write_generic_vtk_export(
        case_dir,
        time_name="250",
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=PATCHES_TWO_BODY,
        cutting_planes=["mid_z"],
    )
    res = field_export.read_generic_field_surfaces_3d(
        case_dir,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=PATCHES_TWO_BODY,
        cutting_planes=[{"name": "mid_z", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}],
    )
    assert res["status"] == "available"
    assert res["time"] == "250"
    assert res["coordinate_frame"] == "cad_z_up_m"
    assert "reflection_operators" not in res
    assert set(res["exported_fields"]) == {"p_rgh", "U", "T", "wallShearStress", "yPlus"}

    by_name = {s["name"]: s for s in res["surfaces"]}
    assert set(by_name) == {"enclosure_wall", "solid_wall", "inlet", "outlet", "plane_mid_z"}
    assert by_name["plane_mid_z"]["kind"] == "section"
    assert by_name["enclosure_wall"]["fields"]["p_rgh"]["units"] == "m2/s2"
    assert by_name["enclosure_wall"]["fields"]["T"]["units"] == "K"
    assert by_name["enclosure_wall"]["fields"]["wallShearStress"]["units"] == "m2/s2"
    assert by_name["enclosure_wall"]["fields"]["yPlus"]["units"] == "dimensionless"
    # Wall fields are never attached to cuttingPlane, inlet, or outlet
    for non_wall in ("inlet", "outlet", "plane_mid_z"):
        assert "wallShearStress" not in by_name[non_wall]["fields"]
        assert "yPlus" not in by_name[non_wall]["fields"]

    # twoPhaseEulerFoam unsupported
    euler_res = field_export.read_generic_field_surfaces_3d(
        case_dir, solver_mode="twoPhaseEulerFoam", simulation_type="RAS", patches=PATCHES_TWO_BODY
    )
    assert euler_res["status"] == "unavailable"
    assert "twoPhaseEulerFoam" in euler_res["reason"]

    # Unexpected file fails closed
    (case_dir / "postProcessing" / "generic_fields_3d_flow" / "250" / "rogue.vtk").write_text(_vtk_polydata(), encoding="utf-8")
    unexp = field_export.read_generic_field_surfaces_3d(
        case_dir,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=PATCHES_TWO_BODY,
        cutting_planes=[{"name": "mid_z", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}],
    )
    assert unexp["status"] == "unavailable"
    assert "unexpected" in unexp["reason"]
    (case_dir / "postProcessing" / "generic_fields_3d_flow" / "250" / "rogue.vtk").unlink()

    # Missing surface fails closed
    (case_dir / "postProcessing" / "generic_fields_3d_flow" / "250" / "plane_mid_z.vtk").unlink()
    missing = field_export.read_generic_field_surfaces_3d(
        case_dir,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=PATCHES_TWO_BODY,
        cutting_planes=[{"name": "mid_z", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}],
    )
    assert missing["status"] == "unavailable"
    assert "plane_mid_z" in missing["reason"]

    # too_large bounds
    _write_generic_vtk_export(
        case_dir, time_name="250", solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS", patches=PATCHES_TWO_BODY, cutting_planes=["mid_z"],
    )
    monkeypatch.setattr(field_export, "MAX_POINTS", 4)
    too_large = field_export.read_generic_field_surfaces_3d(
        case_dir,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=PATCHES_TWO_BODY,
        cutting_planes=[{"name": "mid_z", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}],
    )
    assert too_large["status"] == "too_large"
    assert too_large["surfaces"]


def test_repostprocess_cleans_stale_vtk_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "100").mkdir(parents=True)
    _write_generic_vtk_export(case_dir, time_name="100", patches=PATCHES_SINGLE_BODY, cutting_planes=["old_plane"])
    stale_vtk = case_dir / "postProcessing" / "generic_fields_3d_flow" / "100" / "plane_old_plane.vtk"
    assert stale_vtk.exists()

    adm = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}, internal_body=False)
    pp_new = admit_generic_flow_postprocess_settings(
        {"surfaces_enabled": True, "cutting_planes": [{"name": "new_plane", "point_m": [0, 0, 0.5], "normal": [0, 0, 1]}]},
        {"cutting_planes": "user"},
        reserved_patch_names=PATCHES_SINGLE_BODY.values(),
    )

    monkeypatch.setattr(
        generic_flow_execution,
        "resolve_tool",
        lambda tid, _reg=None: {"tool_id": tid, "version_pin": "openfoam-2412"},
    )

    def _fake_run_tool(tool_id: str, args: list[str], cwd: Path, *_a, **_kw) -> ToolRunResult:
        assert tool_id == "openfoam_postprocess"
        assert "-time" in args and "100" in args
        # Stale directory must already be cleaned before tool runs
        assert not stale_vtk.exists()
        _write_generic_vtk_export(cwd, time_name="100", patches=PATCHES_SINGLE_BODY, cutting_planes=["new_plane"])
        return ToolRunResult(returncode=0, stdout="postProcess ok\n", stderr="", code=None, limit=None, usage={}, survivors=())

    monkeypatch.setattr(generic_flow_execution, "run_tool", _fake_run_tool)
    res = repostprocess_generic_flow(adm, pp_new, patches=PATCHES_SINGLE_BODY, case_dir=case_dir, final_time="100")
    assert res["status"] == "finished"
    assert res["postprocess_setup_digest"] == pp_new.postprocess_setup_digest
    assert (case_dir / "postProcess3d.log").is_file()
    assert not stale_vtk.exists()
    assert (case_dir / "postProcessing" / "generic_fields_3d_flow" / "100" / "plane_new_plane.vtk").is_file()


def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    record: dict = {}
    while time.time() < deadline:
        record = client.get(url).json()
        if record.get("state") in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def test_routes_staleness_repostprocess_and_hermes_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-509")
        _add_candidate(project_id, "cand-509", SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-509")

        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        assert client.put(
            f"{base}/{component_id}/cfd-mesh/setup",
            json={
                "mapping": _mapping(faces),
                "settings": {"values": {"surfaceLevel": [2, 3]}, "sources": {"surfaceLevel": "user"}},
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        monkeypatch.setattr(
            case_runs,
            "run_snappy_mesh",
            lambda *_a, **_kw: SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=4200),
        )
        mesh_run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        assert _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{mesh_run_id}", {"finished"})["state"] == "finished"

        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        setup_resp = client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {"solver_mode": "simpleFoam", "rho_ref": 998.0}, "sources": {"solver_mode": "user", "rho_ref": "user"}},
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        )
        assert setup_resp.status_code == 200
        solver_digest = setup_resp.json()["setup_digest"]

        # Save post-process setup via route; solver setup_digest must remain unchanged
        rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        pp_resp = client.put(
            f"{base}/{component_id}/generic-cfd-postprocess-setup",
            json={
                "settings": {
                    "values": {
                        "surfaces_enabled": True,
                        "cutting_planes": [{"name": "mid_z", "point_m": [0.0, 0.0, 0.05], "normal": [0.0, 0.0, 1.0]}],
                    },
                    "sources": {"surfaces_enabled": "user", "cutting_planes": "user"},
                },
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        )
        assert pp_resp.status_code == 200, pp_resp.text
        pp_digest_1 = pp_resp.json()["postprocess_setup_digest"]
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json()["setup_digest"] == solver_digest

        # Fake solver execution writing VTK surfaces
        def _fake_exec(admission, *, mesh_run_id, mesh_run_record, mesh_setup, mesh_case_dir, case_dir,
                       current_candidate_digest, current_mesh_setup_digest, expected_setup_digest=None,
                       postprocess=None, **_kw):
            (case_dir / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
            (case_dir / "100").mkdir(parents=True, exist_ok=True)
            planes = [p["name"] for p in (postprocess.values.get("cutting_planes") if postprocess else [])]
            _write_generic_vtk_export(case_dir, time_name="100", patches=PATCHES_TWO_BODY, cutting_planes=planes)
            return generic_flow_execution.GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                postprocess_settings={"values": dict(postprocess.values), "sources": dict(postprocess.sources)} if postprocess else {},
                postprocess_setup_digest=postprocess.postprocess_setup_digest if postprocess else None,
                mesh_run_id=mesh_run_id,
                candidate_digest=current_candidate_digest,
                mesh_setup_digest=current_mesh_setup_digest,
                patches=PATCHES_TWO_BODY,
                tool_versions={"openfoam_simplefoam": "openfoam-2412"},
                residual_converged=False,
                user_stopped_kept=True,
                final_time="100",
                coverage={"unmodelled": [{"id": "compressibility", "title": "compressible flow"}]},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", _fake_exec)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished"})["state"] == "finished"

        f3d = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/fields-3d")
        assert f3d.status_code == 200
        body = f3d.json()
        assert body["status"] == "available"
        assert body["coordinate_frame"] == "cad_z_up_m"
        assert body["rho_ref_kg_m3"] == 998.0
        assert body["postprocess_setup_digest"] == pp_digest_1
        assert body["user_stopped_kept"] is True
        assert body["residual_converged"] is False
        assert body["stale"] is False
        assert body["coverage"]["unmodelled"][0]["id"] == "compressibility"

        # Hermes read tool
        now = datetime.now(UTC)
        def _tc(cid: str, cap: str, arguments: dict) -> StructuredToolCall:
            return StructuredToolCall(
                call_id=cid,
                capability_id=cap,
                grant_id="grant-509",
                correlation_id=f"corr-{cid}",
                arguments=arguments,
                requested_at=now,
                deadline_at=now + timedelta(seconds=60),
            )

        read_pp, err = dispatch_generic_cfd_read_tool(
            _tc("c1", "jarvis.generic_cfd_read",
                {"op": "get_fields_3d", "component_id": component_id, "run_id": run_id}),
            project_id,
            "",
        )
        assert err == ""
        assert read_pp is not None and read_pp["status"] == "available"
        assert "surfaces" in read_pp

        # Hermes act tool updates postprocess setup (attributed to 'chat'), marking fields-3d stale but NOT the solver run
        act_pp, err = dispatch_generic_cfd_act_tool(
            _tc("c2", "jarvis.generic_cfd_act", {
                "op": "set_postprocess_setup",
                "component_id": component_id,
                "settings": {"cutting_planes": [{"name": "chat_plane", "point_m": [0.1, 0, 0], "normal": [1, 0, 0]}]},
            }),
            project_id,
            "",
        )
        assert err == ""
        assert act_pp is not None and act_pp["settings"]["sources"]["cutting_planes"] == "chat"
        assert client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}").json()["stale"] is False
        f3d_stale = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/fields-3d").json()
        assert f3d_stale["stale"] is True
        assert "postprocess_setup_changed" in f3d_stale["stale_reasons"]

        # Re-sample via Hermes repostprocess_run
        monkeypatch.setattr(
            generic_flow_execution, "resolve_tool",
            lambda tid, _reg=None: {"tool_id": tid, "version_pin": "openfoam-2412"},
        )
        monkeypatch.setattr(
            generic_flow_execution, "run_tool",
            lambda _tid, _args, cwd, *_a, **_kw: (
                _write_generic_vtk_export(cwd, time_name="100", patches=PATCHES_TWO_BODY, cutting_planes=["chat_plane"]),
                ToolRunResult(returncode=0, stdout="ok\n", stderr="", code=None, limit=None, usage={}, survivors=()),
            )[1],
        )
        repost, err = dispatch_generic_cfd_act_tool(
            _tc("c3", "jarvis.generic_cfd_act",
                {"op": "repostprocess_run", "component_id": component_id, "run_id": run_id}),
            project_id,
            "",
        )
        assert err == ""
        assert repost is not None
        f3d_fresh = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/fields-3d").json()
        assert f3d_fresh["stale"] is False
        assert any(s["name"] == "plane_chat_plane" for s in f3d_fresh["surfaces"])

        # Changing CAD marks run + fields-3d stale
        _add_candidate(project_id, "cand-509-v2", _changed())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-509-v2")
        f3d_cad_stale = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/fields-3d").json()
        assert f3d_cad_stale["stale"] is True
        assert "geometry_changed" in f3d_cad_stale["stale_reasons"]
