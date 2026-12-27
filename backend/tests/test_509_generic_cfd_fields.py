"""Spec 509: Generic CFD 3D surface & cutting-plane export, bounded VTK reader, routes, and Hermes tool."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes import broker_mcp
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


@pytest.mark.parametrize("bad_export", ["vtp", "cell_data", "extra_array"])
def test_generic_vtk_rejects_unexpected_content(tmp_path: Path, bad_export: str) -> None:
    case_dir = tmp_path / "case"
    _write_generic_vtk_export(case_dir, patches=PATCHES_SINGLE_BODY)
    flow_dir = case_dir / "postProcessing" / "generic_fields_3d_flow" / "100"
    if bad_export == "vtp":
        (flow_dir / "extra.vtp").write_text("<VTKFile/>", encoding="utf-8")
    else:
        file = flow_dir / "inlet.vtk"
        text = file.read_text(encoding="utf-8")
        if bad_export == "cell_data":
            text += "CELL_DATA 1\nSCALARS p float 1\nLOOKUP_TABLE default\n1\n"
        else:
            text += "SCALARS surprise float 1\nLOOKUP_TABLE default\n1\n2\n3\n"
        file.write_text(text, encoding="utf-8")
    result = field_export.read_generic_field_surfaces_3d(
        case_dir, solver_mode="simpleFoam", simulation_type="RAS", patches=PATCHES_SINGLE_BODY,
    )
    assert result["status"] == "unavailable"


def test_field_reader_waits_for_resample_and_failed_resample_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "run"
    path.mkdir()
    case_dir = path / "case"
    _write_generic_vtk_export(case_dir, patches=PATCHES_SINGLE_BODY)
    adm = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}, internal_body=False)
    post = admit_generic_flow_postprocess_settings(None, None)
    record = {
        "kind": "generic_flow", "state": "finished", "solver_mode": "simpleFoam", "final_time": "100",
        "settings": {"values": adm.values, "sources": adm.sources}, "setup_digest": adm.setup_digest,
        "postprocess_settings": {"values": post.values, "sources": post.sources},
        "postprocess_setup_digest": "old-digest", "patches": PATCHES_SINGLE_BODY,
    }
    case_runs._write(path / "run.json", record)
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_args: path)
    started = threading.Event()
    release = threading.Event()

    def _slow_resample(*_args, **_kwargs):
        (case_dir / "postProcessing" / "generic_fields_3d_flow" / "100" / "inlet.vtk").write_text(
            "partial", encoding="utf-8",
        )
        started.set()
        assert release.wait(5)
        _write_generic_vtk_export(case_dir, patches=PATCHES_SINGLE_BODY)
        return {
            "status": "finished", "postprocess_settings": {"values": post.values, "sources": post.sources},
            "postprocess_setup_digest": post.postprocess_setup_digest, "tool_runs": [], "tool_versions": {},
        }

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _slow_resample)
    writer = threading.Thread(target=lambda: case_runs.repostprocess_generic_flow_run("w", "c", "r", post))
    writer.start()
    assert started.wait(5)
    read_result: list[dict] = []
    reader = threading.Thread(target=lambda: read_result.append(case_runs.read_generic_flow_run_fields_3d("w", "c", "r")))
    reader.start()
    time.sleep(0.05)
    assert reader.is_alive()
    release.set()
    writer.join(5)
    reader.join(5)
    assert not writer.is_alive() and not reader.is_alive()
    assert read_result[0]["status"] == "available"
    assert read_result[0]["postprocess_setup_digest"] == post.postprocess_setup_digest

    def _failed_resample(*_args, **_kwargs):
        (case_dir / "postProcessing" / "generic_fields_3d_flow" / "100" / "inlet.vtk").write_text(
            "partial", encoding="utf-8",
        )
        return {"status": "refused", "reason": "tool failed", "tool_runs": [], "tool_versions": {}}

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _failed_resample)
    with pytest.raises(case_runs.CaseRunError, match="tool failed"):
        case_runs.repostprocess_generic_flow_run("w", "c", "r", post)
    failed = case_runs.read_generic_flow_run_fields_3d("w", "c", "r")
    assert failed["status"] == "unavailable"
    assert failed["source_files"] == []
    assert case_runs._read(path)["postprocess_export_valid"] is False

    # Older run records predate the validity marker, but a failed tool run still invalidates them.
    _write_generic_vtk_export(case_dir, patches=PATCHES_SINGLE_BODY)
    legacy = case_runs._read(path)
    legacy.pop("postprocess_export_valid")
    legacy["tool_runs"] = [{"tool": "openfoam_postprocess", "returncode": 1}]
    case_runs._write(path / "run.json", legacy)
    assert case_runs.read_generic_flow_run_fields_3d("w", "c", "r")["status"] == "unavailable"


def test_repostprocess_cleans_stale_vtk_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "100").mkdir(parents=True)
    control_path = case_dir / "system" / "controlDict"
    control_path.parent.mkdir(parents=True, exist_ok=True)
    original_control = "// original controlDict\n"
    control_path.write_text(original_control, encoding="utf-8")
    observable_file = case_dir / "postProcessing" / "wall_shear_stress" / "100" / "wallShearStress.dat"
    observable_file.parent.mkdir(parents=True, exist_ok=True)
    observable_file.write_text("# observable\n", encoding="utf-8")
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
        assert "-dict" in args
        assert args[args.index("-dict") + 1] == "system/postProcess3dDict"
        assert "-time" in args and "100" in args
        dict_text = (cwd / "system" / "postProcess3dDict").read_text(encoding="utf-8")
        assert "generic_fields_3d_flow" in dict_text
        assert "generic_fields_3d_wall" in dict_text
        assert "plane_new_plane" in dict_text
        # Stale directory must already be cleaned before tool runs, while solver observables stay intact
        assert not stale_vtk.exists()
        assert observable_file.is_file()
        _write_generic_vtk_export(cwd, time_name="100", patches=PATCHES_SINGLE_BODY, cutting_planes=["new_plane"])
        return ToolRunResult(returncode=0, stdout="postProcess ok\n", stderr="", code=None, limit=None, usage={}, survivors=())

    monkeypatch.setattr(generic_flow_execution, "run_tool", _fake_run_tool)
    res = repostprocess_generic_flow(adm, pp_new, patches=PATCHES_SINGLE_BODY, case_dir=case_dir, final_time="100")
    assert res["status"] == "finished"
    assert res["postprocess_setup_digest"] == pp_new.postprocess_setup_digest
    assert control_path.read_text(encoding="utf-8") == original_control
    assert observable_file.read_text(encoding="utf-8") == "# observable\n"
    assert (case_dir / res["tool_runs"][0]["log"]).is_file()
    assert not stale_vtk.exists()
    assert (case_dir / "postProcessing" / "generic_fields_3d_flow" / "100" / "plane_new_plane.vtk").is_file()


@pytest.mark.parametrize("unsafe_path", ["parent_link", "output_link", "cleanup_error"])
def test_repostprocess_refuses_unsafe_or_unclean_outputs_before_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsafe_path: str,
) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "100").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.vtk"
    marker.write_text("old", encoding="utf-8")
    post_root = case_dir / "postProcessing"
    if unsafe_path == "parent_link":
        post_root.symlink_to(outside, target_is_directory=True)
    elif unsafe_path == "output_link":
        post_root.mkdir()
        (post_root / "generic_fields_3d_flow").symlink_to(outside, target_is_directory=True)
    else:
        stale = post_root / "generic_fields_3d_flow" / "100" / "plane_same.vtk"
        stale.parent.mkdir(parents=True)
        stale.write_text("old", encoding="utf-8")

        real_rmtree = generic_flow_execution.shutil.rmtree

        def _failed_cleanup(*args, **kwargs) -> None:
            if kwargs.get("dir_fd") is None:
                return real_rmtree(*args, **kwargs)
            raise PermissionError(13, "denied", str(outside))

        monkeypatch.setattr(generic_flow_execution.shutil, "rmtree", _failed_cleanup)

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})

    def _no_tool(*_args, **_kwargs):
        pytest.fail("post-process tool ran before safe cleanup")

    monkeypatch.setattr(generic_flow_execution, "run_tool", _no_tool)
    admission = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"})
    postprocess = admit_generic_flow_postprocess_settings(None, None)
    result = repostprocess_generic_flow(
        admission, postprocess, patches=PATCHES_SINGLE_BODY, case_dir=case_dir, final_time="100",
    )
    assert result["status"] == "refused"
    assert "cleanup failed" in result["reason"]
    assert str(outside) not in result["reason"]
    assert marker.read_text(encoding="utf-8") == "old"
    if unsafe_path == "cleanup_error":
        assert stale.read_text(encoding="utf-8") == "old"


def test_repostprocess_accepts_missing_output_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "100").mkdir()
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})
    calls = []

    def _run(*_args, **_kwargs):
        calls.append("postprocess")
        return ToolRunResult(0, "ok", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", _run)
    result = repostprocess_generic_flow(
        admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}),
        admit_generic_flow_postprocess_settings(None, None),
        patches=PATCHES_SINGLE_BODY, case_dir=case_dir, final_time="100",
    )
    assert result["status"] == "finished"
    assert calls == ["postprocess"]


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


def test_parse_legacy_vtk_rejects_negative_polygon_indices_and_combined_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    neg_vtk = _vtk_polydata(
        polygons=[(0, -1, 2)],
        scalars={"p": [1.0, 2.0, 3.0]},
        vectors={"U": [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]},
    )
    with pytest.raises(field_export.FieldExportError, match="degenerate or indexes a missing point"):
        field_export.parse_legacy_vtk(neg_vtk)

    case_dir = tmp_path / "case"
    _write_generic_vtk_export(case_dir, time_name="100", patches=PATCHES_SINGLE_BODY)
    flow_files = list((case_dir / "postProcessing" / "generic_fields_3d_flow" / "100").glob("*.vtk"))
    max_single = max(f.stat().st_size for f in flow_files)
    total_all = sum(
        f.stat().st_size
        for sub in ("generic_fields_3d_flow", "generic_fields_3d_wall")
        for f in (case_dir / "postProcessing" / sub / "100").glob("*.vtk")
    )
    assert max_single < total_all
    # Cap above every individual file yet below the combined total must trigger too_large
    monkeypatch.setattr(field_export, "MAX_FILE_BYTES", max_single + 1)
    combined_cap = field_export.read_generic_field_surfaces_3d(
        case_dir, solver_mode="simpleFoam", simulation_type="RAS", patches=PATCHES_SINGLE_BODY
    )
    assert combined_cap["status"] == "too_large"
    assert combined_cap["surfaces"]


def test_postprocess_undo_concurrency_actor_locks_failures_and_broker_docs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for op in ("get_postprocess_schema", "get_postprocess_setup", "get_fields_3d"):
        assert op in broker_mcp._GENERIC_CFD_READ_TOOL["description"]
    for op in ("set_postprocess_setup", "repostprocess_run"):
        assert op in broker_mcp._GENERIC_CFD_ACT_TOOL["description"]

    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-509-fixes")
        _add_candidate(project_id, "cand-509-fixes", SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-509-fixes")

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
        assert client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {"solver_mode": "simpleFoam"}, "sources": {"solver_mode": "user"}},
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        def _fake_exec(admission, *, mesh_run_id, mesh_run_record, mesh_setup, mesh_case_dir, case_dir,
                       current_candidate_digest, current_mesh_setup_digest, expected_setup_digest=None,
                       postprocess=None, **_kw):
            (case_dir / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
            (case_dir / "100").mkdir(parents=True, exist_ok=True)
            _write_generic_vtk_export(case_dir, time_name="100", patches=PATCHES_TWO_BODY)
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
                residual_converged=True,
                final_time="100",
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", _fake_exec)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished"})["state"] == "finished"

        # Ad-hoc override when NO saved postprocess row exists must mark fields-3d stale against default digest
        monkeypatch.setattr(
            generic_flow_execution, "resolve_tool",
            lambda tid, _reg=None: {"tool_id": tid, "version_pin": "openfoam-2412"},
        )
        monkeypatch.setattr(
            generic_flow_execution, "run_tool",
            lambda _tid, _args, cwd, *_a, **_kw: (
                _write_generic_vtk_export(cwd, time_name="100", patches=PATCHES_TWO_BODY, cutting_planes=["adhoc"]),
                ToolRunResult(returncode=0, stdout="ok\n", stderr="", code=None, limit=None, usage={}, survivors=()),
            )[1],
        )
        now = datetime.now(UTC)

        def _tc(cid: str, cap: str, arguments: dict) -> StructuredToolCall:
            return StructuredToolCall(
                call_id=cid, capability_id=cap, grant_id="grant-509-fix",
                correlation_id=f"corr-{cid}", arguments=arguments,
                requested_at=now, deadline_at=now + timedelta(seconds=60),
            )

        repost_adhoc, err = dispatch_generic_cfd_act_tool(
            _tc("c-adhoc", "jarvis.generic_cfd_act", {
                "op": "repostprocess_run",
                "component_id": component_id,
                "run_id": run_id,
                "settings": {"cutting_planes": [{"name": "adhoc", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}]},
            }),
            project_id,
            "",
            ai_job_id="job-509-actor",
        )
        assert err == "" and repost_adhoc is not None
        f3d_adhoc = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/fields-3d").json()
        assert f3d_adhoc["stale"] is True
        assert "postprocess_setup_changed" in f3d_adhoc["stale_reasons"]

        # Verify real actor was recorded on repostprocess event
        with open_sqlite_connection(read_only=True) as conn:
            ev = conn.execute(
                "SELECT actor FROM events WHERE target_id = ? AND event_type = 'DesignComponentGenericCfdRunRepostprocessed' "
                "ORDER BY rowid DESC LIMIT 1",
                (component_id,),
            ).fetchone()
            assert ev is not None and ev["actor"] == "agent:local:job-509-actor"

        # Optimistic concurrency & Undo support on set_postprocess_setup
        rev_before = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        stale_put = client.put(
            f"{base}/{component_id}/generic-cfd-postprocess-setup",
            json={
                "settings": {"values": {"surfaces_enabled": False}, "sources": {"surfaces_enabled": "user"}},
                "expected_revision": rev_before - 1,
                "expected_active_version_id": project_id,
            },
        )
        assert stale_put.status_code == 409

        act_pp, err = dispatch_generic_cfd_act_tool(
            _tc("c-pp", "jarvis.generic_cfd_act", {
                "op": "set_postprocess_setup",
                "component_id": component_id,
                "settings": {"cutting_planes": [{"name": "u1", "point_m": [0, 0, 0.1], "normal": [0, 0, 1]}]},
            }),
            project_id,
            "",
            ai_job_id="job-509-actor",
        )
        assert err == "" and act_pp is not None
        undo_token = act_pp["undo_token"]
        assert act_pp["revision"] == rev_before + 1
        assert client.get(f"{base}/{component_id}/generic-cfd-postprocess-setup").json()["active_undo_token"] == undo_token

        undone = client.post(f"{base}/{component_id}/generic-cfd-postprocess-setup/undo/{undo_token}")
        assert undone.status_code == 200
        assert undone.json()["undone"] is True
        assert undone.json()["revision"] == rev_before + 2
        assert client.get(f"{base}/{component_id}/generic-cfd-postprocess-setup").json()["saved"] is False
        # Double undo refused
        assert client.post(f"{base}/{component_id}/generic-cfd-postprocess-setup/undo/{undo_token}").status_code == 409

        # Per-run lock serializes concurrent repostprocess_generic_flow_run calls
        in_flight = 0
        max_concurrent = 0
        gate = threading.Lock()
        pp_default = admit_generic_flow_postprocess_settings(None, None)

        def _slow_repost(*_a, **_kw):
            nonlocal in_flight, max_concurrent
            with gate:
                in_flight += 1
                max_concurrent = max(max_concurrent, in_flight)
            time.sleep(0.05)
            with gate:
                in_flight -= 1
            return {
                "status": "finished",
                "postprocess_settings": {"values": pp_default.values, "sources": pp_default.sources},
                "postprocess_setup_digest": pp_default.postprocess_setup_digest,
                "tool_versions": {"openfoam_postprocess": "openfoam-2412"},
                "tool_runs": [{"tool": "openfoam_postprocess", "returncode": 0}],
            }

        monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _slow_repost)
        errors: list[Exception] = []

        def _worker() -> None:
            try:
                case_runs.repostprocess_generic_flow_run(project_id, component_id, run_id, pp_default)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert not errors
        assert max_concurrent == 1

        # Failed openfoam_postprocess persists tool_runs to run.json and returns 409
        monkeypatch.undo()
        monkeypatch.setattr(
            generic_flow_execution, "resolve_tool",
            lambda tid, _reg=None: {"tool_id": tid, "version_pin": "openfoam-2412"},
        )
        monkeypatch.setattr(
            generic_flow_execution, "run_tool",
            lambda *_a, **_kw: ToolRunResult(
                returncode=1, stdout="", stderr="boom\n", code=None, limit=None, usage={}, survivors=()
            ),
        )
        before_tool_runs = len(client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}").json()["tool_runs"])
        fail_resp = client.post(f"{base}/{component_id}/generic-cfd-runs/{run_id}/postprocess")
        assert fail_resp.status_code == 409
        after_tool_runs = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}").json()["tool_runs"]
        assert len(after_tool_runs) == before_tool_runs + 1
        assert after_tool_runs[-1]["returncode"] == 1

        # Malformed patches in run.json returns HTTP 409 (CaseRunError), not 500
        run_json_path = case_runs._run_dir(project_id, component_id, run_id) / "run.json"
        rec = json.loads(run_json_path.read_text(encoding="utf-8"))
        rec["patches"] = ["not-a-dict"]
        run_json_path.write_text(json.dumps(rec), encoding="utf-8")
        assert client.post(f"{base}/{component_id}/generic-cfd-runs/{run_id}/postprocess").status_code == 409
        rec["patches"] = {"inlet": "only_one_role"}
        run_json_path.write_text(json.dumps(rec), encoding="utf-8")
        assert client.post(f"{base}/{component_id}/generic-cfd-runs/{run_id}/postprocess").status_code == 409


def test_509_parse_legacy_vtk_allows_openfoam_fielddata_timevalue_and_rejects_other_dataset_fields() -> None:
    from app.modules.bluecad.cfd_pipe.field_export import FieldExportError, parse_legacy_vtk

    vtk_with_timevalue = """# vtk DataFile Version 2.0
openfoam surface
ASCII
DATASET POLYDATA
FIELD FieldData 1
TimeValue 1 1 float
100.0
POINTS 3 float
0 0 0
1 0 0
0 1 0
POLYGONS 1 4
3 0 1 2
POINT_DATA 3
SCALARS p float
LOOKUP_TABLE default
1.0 2.0 3.0
"""
    parsed = parse_legacy_vtk(
        vtk_with_timevalue,
        expected_arrays={"p": 1},
        strict_arrays=True,
        allow_cell_data=False,
    )
    assert parsed["point"]["p"] == [[1.0], [2.0], [3.0]]

    vtk_with_unexpected_dataset_field = vtk_with_timevalue.replace("TimeValue 1 1 float", "BogusMeta 1 1 float")
    with pytest.raises(FieldExportError, match="unexpected VTK dataset field array"):
        parse_legacy_vtk(
            vtk_with_unexpected_dataset_field,
            expected_arrays={"p": 1},
            strict_arrays=True,
            allow_cell_data=False,
        )


def test_509_p2_fixes_paths_collision_newline_parallel_and_get_run_lightweight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. P2-5: trailing newline in cutting plane name is rejected
    with pytest.raises(GenericFlowSettingError, match="SETTING_OUT_OF_DOMAIN"):
        admit_generic_flow_postprocess_settings(
            {"cutting_planes": [{"name": "mid_z\n", "point_m": [0, 0, 0], "normal": [0, 0, 1]}]},
            None,
        )

    # 2. P2-4: patch names colliding with <other>_<field> (wall + wall_T, inlet + inlet_p) match exact patch first
    collision_patches = {
        "enclosure_wall": "wall",
        "solid_wall": "wall_T",
        "inlet": "inlet",
        "outlet": "inlet_p",
    }
    coll_case = tmp_path / "coll_case"
    _write_generic_vtk_export(
        coll_case,
        time_name="50",
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=collision_patches,
    )
    coll_res = field_export.read_generic_field_surfaces_3d(
        coll_case,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=collision_patches,
    )
    assert coll_res["status"] == "available"
    assert {s["name"] for s in coll_res["surfaces"]} == {"wall", "wall_T", "inlet", "inlet_p"}

    # 3. P2-1: OSError and ToolRegistryError never leak host filesystem paths
    orig_read_text = Path.read_text

    def _boom_read_text(self: Path, *args, **kwargs) -> str:
        if self.name == "inlet.vtk":
            raise PermissionError(13, "Permission denied", "/home/secret/host/data/inlet.vtk")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _boom_read_text)
    io_err = field_export.read_generic_field_surfaces_3d(
        coll_case,
        solver_mode="buoyantBoussinesqSimpleFoam",
        simulation_type="RAS",
        patches=collision_patches,
    )
    assert io_err["status"] == "unavailable"
    assert "/home/secret" not in io_err["reason"]
    monkeypatch.undo()

    from app.modules.bluecad.registry import ToolRegistryError

    (coll_case / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
    (coll_case / "50").mkdir(parents=True, exist_ok=True)
    adm = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}, internal_body=True)
    pp = admit_generic_flow_postprocess_settings(None, None)

    def _missing_registry(*_a, **_kw):
        raise ToolRegistryError("REGISTRY_NOT_FOUND", "Registry not found: /home/secret/host/bluecad_tools.yaml")

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", _missing_registry)
    reg_err = repostprocess_generic_flow(
        adm, pp, patches=PATCHES_TWO_BODY, case_dir=coll_case, final_time="50",
    )
    assert reg_err["status"] == "refused"
    assert "/home/secret" not in reg_err["reason"]
    assert reg_err["reason"].count("REGISTRY_NOT_FOUND") == 1

    # Also through case_runs.repostprocess_generic_flow_run
    run_path = tmp_path / "run_p2_1"
    run_path.mkdir()
    (run_path / "case" / "constant" / "polyMesh").mkdir(parents=True)
    (run_path / "case" / "50").mkdir(parents=True)
    case_runs._write(run_path / "run.json", {
        "kind": "generic_flow", "state": "finished", "solver_mode": "simpleFoam", "final_time": "50",
        "settings": {"values": adm.values, "sources": adm.sources}, "setup_digest": adm.setup_digest,
        "patches": PATCHES_TWO_BODY,
    })
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_args: run_path)
    with pytest.raises(case_runs.CaseRunError) as exc_info:
        case_runs.repostprocess_generic_flow_run("w", "c", "r", pp)
    assert "/home/secret" not in exc_info.value.message
    monkeypatch.undo()

    # 4. P2-2: parallel run with endTime < writeInterval and no convergence skips openfoam_postprocess
    from tests.test_491_generic_flow_execution import _mesh_fixture, _solver_log

    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    par_adm = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "processors": 2, "endTime": 1, "writeInterval": 10},
        {"solver_mode": "user", "processors": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    prefix = tmp_path / "ompi"
    (prefix / "lib" / "mpich-3.3").mkdir(parents=True)
    (prefix / "bin").mkdir(parents=True)
    (prefix / "lib" / "mpich-3.3" / "libPstream.so").write_bytes(b"so")
    monkeypatch.setattr(
        generic_flow_execution, "resolve_tool",
        lambda tid, _reg=None: {"version_pin": "v2412", "entrypoint": str(prefix / "bin" / "simpleFoam")},
    )
    par_calls: list[str] = []
    unconv_log = _solver_log(1, thermal=False, turb=("k", "omega"), residual=1e-1)

    def _par_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        par_calls.append(tool_id)
        if tool_id == "openfoam_mpiexec" and on_stdout is not None:
            on_stdout(unconv_log)
            return ToolRunResult(0, unconv_log, "")
        return ToolRunResult(0, "ok\n", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", _par_run)
    par_case = tmp_path / "par_no_write"
    par_res = generic_flow_execution.execute_generic_flow(
        par_adm,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=par_case,
        current_candidate_digest=mesh_rec["candidate_digest"],
        current_mesh_setup_digest=mesh_rec["setup_digest"],
    )
    assert par_res.status == "finished"
    assert par_res.final_time is None
    assert par_calls == ["openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar"]
    assert field_export.read_generic_field_surfaces_3d(
        par_case, solver_mode="simpleFoam", simulation_type="RAS", patches=PATCHES_TWO_BODY,
    )["status"] == "unavailable"


def test_509_hermes_get_run_validates_vtk_without_returning_geometry(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-509-getrun")
        _add_candidate(project_id, "cand-509-gr", SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-509-gr")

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
        assert client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {"solver_mode": "simpleFoam"}, "sources": {"solver_mode": "user"}},
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        def _fake_exec(admission, *, mesh_run_id, mesh_run_record, mesh_setup, mesh_case_dir, case_dir,
                       current_candidate_digest, current_mesh_setup_digest, expected_setup_digest=None,
                       postprocess=None, **_kw):
            (case_dir / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
            (case_dir / "100").mkdir(parents=True, exist_ok=True)
            _write_generic_vtk_export(case_dir, time_name="100", patches=PATCHES_TWO_BODY)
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
                residual_converged=True,
                final_time="100",
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", _fake_exec)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished"})["state"] == "finished"

        now = datetime.now(UTC)
        tc = StructuredToolCall(
            call_id="c-getrun",
            capability_id="jarvis.generic_cfd_read",
            grant_id="grant-509-gr",
            correlation_id="corr-509-gr",
            arguments={"op": "get_run", "component_id": component_id, "run_id": run_id},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        )
        res, err = dispatch_generic_cfd_read_tool(tc, project_id, "")
        assert err == "" and res is not None
        assert res["fields_3d_availability"]["status"] == "available"
        assert "surfaces" not in res["fields_3d_availability"]
        assert set(res["fields_3d_availability"]["exported_fields"]) == {"p", "U", "wallShearStress", "yPlus"}


@pytest.mark.parametrize("problem", ["binary", "missing_u", "points", "cells"])
def test_availability_validates_same_content_as_fields(tmp_path, monkeypatch, problem):
    _write_generic_vtk_export(tmp_path, patches=PATCHES_SINGLE_BODY)
    file = tmp_path / "postProcessing/generic_fields_3d_flow/100/inlet.vtk"
    if problem == "binary":
        file.write_text(file.read_text().replace("ASCII", "BINARY"))
    elif problem == "missing_u":
        file.write_text(_vtk_polydata(scalars={"p": [1, 2, 3]}))
    elif problem == "points":
        monkeypatch.setattr(field_export, "MAX_POINTS", 2)
    else:
        monkeypatch.setattr(field_export, "MAX_CELLS", 0)
    kwargs = dict(solver_mode="simpleFoam", simulation_type="RAS", patches=PATCHES_SINGLE_BODY)
    full = field_export.read_generic_field_surfaces_3d(tmp_path, **kwargs)
    availability = field_export.read_generic_field_surfaces_3d(tmp_path, include_geometry=False, **kwargs)
    assert full["status"] == availability["status"] == ("too_large" if problem in {"points", "cells"} else "unavailable")


def test_repostprocess_preserves_each_log(tmp_path, monkeypatch):
    (tmp_path / "constant/polyMesh").mkdir(parents=True)
    (tmp_path / "100").mkdir()
    admission = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}, internal_body=False)
    post = admit_generic_flow_postprocess_settings(None, None)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {"version_pin": "test"})
    outputs = iter(["first output", "second output"])
    monkeypatch.setattr(generic_flow_execution, "run_tool", lambda *_a, **_kw: ToolRunResult(
        returncode=0, stdout=next(outputs), stderr="", code=None, limit=None, usage={}, survivors=()))
    records = [repostprocess_generic_flow(admission, post, patches=PATCHES_SINGLE_BODY,
                                         case_dir=tmp_path, final_time="100")["tool_runs"][0] for _ in range(2)]
    assert records[0]["log"] != records[1]["log"]
    for record, expected in zip(records, ("first output", "second output"), strict=True):
        data = (tmp_path / record["log"]).read_bytes()
        assert data == expected.encode()
        assert hashlib.sha256(data).hexdigest() == record["log_sha256"]


@pytest.mark.parametrize("failure", ["exit", "limit", "survivors"])
def test_parallel_export_failure_keeps_solved_run_and_blocks_partial_fields(tmp_path, monkeypatch, failure):
    from tests.test_491_generic_flow_execution import (
        CUSTOM_PATCHES,
        _mesh_fixture,
        _solver_log,
        _write_fake_postprocessing,
    )

    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "processors": 2, "endTime": 10, "writeInterval": 10},
        {"solver_mode": "user", "processors": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    prefix = tmp_path / "ompi"
    (prefix / "lib" / "mpich-3.3").mkdir(parents=True)
    (prefix / "bin").mkdir()
    (prefix / "lib" / "mpich-3.3" / "libPstream.so").write_bytes(b"so")
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {
        "version_pin": "v2412", "entrypoint": str(prefix / "bin" / "simpleFoam"),
    })
    log = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6)
    calls = []

    def _run(tool_id, _args, cwd, _timeout, _registry, *, cancel, on_stdout, limits):
        calls.append(tool_id)
        if tool_id == "openfoam_mpiexec":
            if on_stdout is not None:
                on_stdout(log)
            _write_fake_postprocessing(Path(cwd), final_time="10")
            return ToolRunResult(0, log, "")
        if tool_id == "openfoam_postprocess":
            _write_generic_vtk_export(Path(cwd), time_name="10", patches=CUSTOM_PATCHES)
            if failure == "exit":
                return ToolRunResult(1, "partial export", "")
            if failure == "limit":
                return ToolRunResult(0, "partial export", "", limit={"name": "disk_bytes"})
            return ToolRunResult(0, "partial export", "", survivors=(123,))
        return ToolRunResult(0, "ok", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", _run)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    result = generic_flow_execution.execute_generic_flow(
        admission, mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record,
        mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=run_dir / "case",
        current_candidate_digest=mesh_record["candidate_digest"],
        current_mesh_setup_digest=mesh_record["setup_digest"],
    )
    assert calls == ["openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar", "openfoam_postprocess"]
    if failure == "survivors":
        assert result.status == "refused"
        assert "processes 123 were left in its session" in result.reasons[0]
        assert result.tool_runs[-1]["tool"] == "openfoam_postprocess"
        return
    assert result.status == "finished"
    assert result.final_time == "10"
    assert result.observables["pressure_drop_pa"] is not None
    assert result.postprocess_export_valid is False
    assert "openfoam_postprocess" in result.postprocess_export_error
    assert result.tool_runs[-1]["tool"] == "openfoam_postprocess"
    case_runs._write(run_dir / "run.json", {"kind": "generic_flow", "state": "finished", **result.model_dump(mode="json")})
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_: run_dir)
    fields = case_runs.read_generic_flow_run_fields_3d("w", "c", "r")
    assert fields["status"] == "unavailable"
    assert fields["source_files"] == []
    assert "openfoam_postprocess" in fields["reason"]

    post = admit_generic_flow_postprocess_settings(None, None)
    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", lambda *_args, **_kwargs: {
        "status": "finished", "postprocess_settings": {"values": post.values, "sources": post.sources},
        "postprocess_setup_digest": post.postprocess_setup_digest, "tool_runs": [], "tool_versions": {},
    })
    recovered = case_runs.repostprocess_generic_flow_run("w", "c", "r", post)
    assert recovered["state"] == "finished"
    assert recovered["postprocess_export_valid"] is True
    assert recovered["postprocess_export_error"] is None
    assert case_runs.read_generic_flow_run_fields_3d("w", "c", "r")["status"] == "available"


@pytest.mark.parametrize("unsafe_path", ["cleanup_error", "parent_link"])
def test_parallel_export_cleanup_failure_keeps_solver_and_invalidates_fields(tmp_path, monkeypatch, unsafe_path):
    from tests.test_491_generic_flow_execution import _mesh_fixture, _solver_log, _write_fake_postprocessing

    mesh_record, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "processors": 2, "endTime": 10, "writeInterval": 10},
        {"solver_mode": "user", "processors": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    prefix = tmp_path / "ompi"
    (prefix / "lib" / "mpich-3.3").mkdir(parents=True)
    (prefix / "bin").mkdir()
    (prefix / "lib" / "mpich-3.3" / "libPstream.so").write_bytes(b"so")
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *_: {
        "version_pin": "v2412", "entrypoint": str(prefix / "bin" / "simpleFoam"),
    })
    log = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6)
    calls = []
    stale_file = tmp_path / "case" / "postProcessing" / "generic_fields_3d_flow" / "10" / "plane_same.vtk"

    def _run(tool_id, _args, cwd, _timeout, _registry, *, cancel, on_stdout, limits):
        calls.append(tool_id)
        if tool_id == "openfoam_mpiexec":
            if on_stdout is not None:
                on_stdout(log)
            _write_fake_postprocessing(Path(cwd), final_time="10")
            stale_file.parent.mkdir(parents=True)
            stale_file.write_text("old", encoding="utf-8")
            if unsafe_path == "parent_link":
                post_root = Path(cwd) / "postProcessing"
                outside = tmp_path / "outside"
                post_root.rename(outside)
                post_root.symlink_to(outside, target_is_directory=True)
            return ToolRunResult(0, log, "")
        if tool_id == "openfoam_postprocess":
            pytest.fail("post-process tool ran after failed cleanup")
        return ToolRunResult(0, "ok", "")

    real_rmtree = generic_flow_execution.shutil.rmtree

    def _failed_cleanup(*args, **kwargs) -> None:
        if kwargs.get("dir_fd") is None:
            return real_rmtree(*args, **kwargs)
        raise PermissionError(13, "denied", str(tmp_path / "private"))

    monkeypatch.setattr(generic_flow_execution, "run_tool", _run)
    if unsafe_path == "cleanup_error":
        monkeypatch.setattr(generic_flow_execution.shutil, "rmtree", _failed_cleanup)
    result = generic_flow_execution.execute_generic_flow(
        admission, mesh_run_id=mesh_record["run_id"], mesh_run_record=mesh_record,
        mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "case",
        current_candidate_digest=mesh_record["candidate_digest"],
        current_mesh_setup_digest=mesh_record["setup_digest"],
    )
    assert calls == ["openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar"]
    assert result.status == "finished"
    assert result.final_time == "10"
    assert result.observables["pressure_drop_pa"] is not None
    assert result.postprocess_export_valid is False
    assert "cleanup failed" in result.postprocess_export_error
    assert str(tmp_path) not in result.postprocess_export_error
    assert stale_file.read_text(encoding="utf-8") == "old"
    assert all(run["tool"] != "openfoam_postprocess" for run in result.tool_runs)
    case_runs._write(tmp_path / "run.json", {"kind": "generic_flow", "state": "finished", **result.model_dump(mode="json")})
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_: tmp_path)
    fields = case_runs.read_generic_flow_run_fields_3d("w", "c", "r")
    assert fields["status"] == "unavailable"
    assert fields["source_files"] == []


@pytest.mark.parametrize("include_geometry", [False, True])
def test_fields_staleness_uses_locked_export_snapshot(monkeypatch, include_geometry):
    current = {"candidate_digest": "geometry", "geometry_error": None, "mesh_setup_digest": "mesh",
               "setup_digest": "setup", "mesh_run_id": "run", "postprocess_setup_digest": "new"}
    monkeypatch.setattr(design_generic_cfd, "_generic_run_context", lambda *_: ("workspace", current))
    monkeypatch.setattr(case_runs, "read_generic_flow_run", lambda *_: {
        **current, "postprocess_setup_digest": "old",
    })
    monkeypatch.setattr(case_runs, "read_generic_flow_run_fields_3d", lambda *_, **__: {
        **current, "status": "available",
    })
    result = design_generic_cfd._generic_cfd_run_fields_3d_payload(
        "project", "version", "component", "run", include_geometry=include_geometry,
    )
    assert result["postprocess_setup_digest"] == "new"
    assert result["stale_reasons"] == []
    assert result["stale"] is False


@pytest.mark.parametrize("include_geometry", [False, True])
def test_fields_refresh_current_state_after_waiting_for_export(monkeypatch, include_geometry):
    current = {"candidate_digest": "geometry", "geometry_error": None, "mesh_setup_digest": "mesh",
               "setup_digest": "setup", "mesh_run_id": "mesh-run", "postprocess_setup_digest": "post"}
    changed = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(design_generic_cfd, "_generic_run_context", lambda *_: ("workspace", dict(current)))

    def _read_fields(*_args, **_kwargs):
        changed.set()
        assert release.wait(5)
        return {**current, "candidate_digest": "geometry", "mesh_setup_digest": "mesh",
                "setup_digest": "setup", "postprocess_setup_digest": "post", "status": "available"}

    monkeypatch.setattr(case_runs, "read_generic_flow_run_fields_3d", _read_fields)
    result: list[dict] = []
    reader = threading.Thread(target=lambda: result.append(design_generic_cfd._generic_cfd_run_fields_3d_payload(
        "project", "version", "component", "run", include_geometry=include_geometry,
    )))
    reader.start()
    try:
        assert changed.wait(5)
        current.update(candidate_digest="new-geometry", mesh_setup_digest="new-mesh",
                       setup_digest="new-setup", postprocess_setup_digest="new-post")
    finally:
        release.set()
        reader.join(5)
    assert not reader.is_alive()
    assert result[0]["stale_reasons"] == ["geometry_changed", "mesh_setup_changed", "setup_changed",
                                          "postprocess_setup_changed"]


@pytest.mark.parametrize("include_geometry", [False, True])
def test_fields_require_export_at_recorded_final_time(tmp_path, monkeypatch, include_geometry):
    path = tmp_path / "run"
    path.mkdir()
    _write_generic_vtk_export(path / "case", patches=PATCHES_SINGLE_BODY)
    record = {"kind": "generic_flow", "state": "finished", "solver_mode": "simpleFoam",
              "final_time": "200", "patches": PATCHES_SINGLE_BODY}
    case_runs._write(path / "run.json", record)
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_: path)
    result = case_runs.read_generic_flow_run_fields_3d("w", "c", "r", include_geometry=include_geometry)
    assert result["status"] == "unavailable"
    assert "final solver time" in result["reason"]
    record["final_time"] = "1e2"
    case_runs._write(path / "run.json", record)
    assert case_runs.read_generic_flow_run_fields_3d("w", "c", "r", include_geometry=include_geometry)["status"] == "available"
    record["final_time"] = None
    case_runs._write(path / "run.json", record)
    assert case_runs.read_generic_flow_run_fields_3d("w", "c", "r", include_geometry=include_geometry)["status"] == "unavailable"


def test_repostprocess_precondition_refusal_keeps_valid_export_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit 94786c P2 #1: precondition failures leave an existing valid 3D export untouched."""
    from types import SimpleNamespace

    from app.modules.bluecad.registry import ToolRegistryError

    path = tmp_path / "run_precond"
    path.mkdir()
    case_dir = path / "case"
    (case_dir / "constant" / "polyMesh").mkdir(parents=True)
    (case_dir / "100").mkdir(parents=True)
    _write_generic_vtk_export(case_dir, patches=PATCHES_SINGLE_BODY)

    adm = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"}, internal_body=False)
    post = admit_generic_flow_postprocess_settings(None, None)
    record = {
        "kind": "generic_flow",
        "state": "finished",
        "solver_mode": "simpleFoam",
        "final_time": "100",
        "settings": {"values": adm.values, "sources": adm.sources},
        "setup_digest": adm.setup_digest,
        "postprocess_settings": {"values": post.values, "sources": post.sources},
        "postprocess_setup_digest": post.postprocess_setup_digest,
        "postprocess_export_valid": True,
        "postprocess_export_error": None,
        "patches": PATCHES_SINGLE_BODY,
    }
    case_runs._write(path / "run.json", record)
    monkeypatch.setattr(case_runs, "_run_dir", lambda *_args: path)

    # 1. Missing openfoam_postprocess tool in registry -> refused before invalidating export.
    def _missing_tool(*_args, **_kwargs):
        raise ToolRegistryError("TOOL_NOT_FOUND", "openfoam_postprocess not registered")

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", _missing_tool)
    with pytest.raises(case_runs.CaseRunError, match="TOOL_NOT_FOUND"):
        case_runs.repostprocess_generic_flow_run("w", "c", "r", post)
    assert case_runs._read(path)["postprocess_export_valid"] is True
    assert case_runs._read(path)["postprocess_export_error"] is None
    assert case_runs.read_generic_flow_run_fields_3d("w", "c", "r")["status"] == "available"

    # 2. Missing final_time directory -> refused before invalidating export.
    monkeypatch.setattr(
        generic_flow_execution, "resolve_tool",
        lambda *_args, **_kwargs: {"version_pin": "v2412"},
    )
    case_runs._write(path / "run.json", {**record, "final_time": "999"})
    with pytest.raises(case_runs.CaseRunError, match="final_time"):
        case_runs.repostprocess_generic_flow_run("w", "c", "r", post)
    assert case_runs._read(path)["postprocess_export_valid"] is True
    assert case_runs._read(path)["postprocess_export_error"] is None

    # 3. Missing wall_seconds in admission.values uses safe default fallback, and tool failure
    # persists postprocess_export_error and marks postprocess_export_valid False.
    values_no_wall = {k: v for k, v in adm.values.items() if k != "wall_seconds"}
    case_runs._write(path / "run.json", {
        **record,
        "settings": {"values": values_no_wall, "sources": adm.sources},
    })

    def _fail_tool(*_args, **_kwargs):
        return SimpleNamespace(stdout="", stderr="boom", returncode=2, code=None, limit=None, usage={}, survivors=())

    monkeypatch.setattr(generic_flow_execution, "run_tool", _fail_tool)
    with pytest.raises(case_runs.CaseRunError, match="exit_2"):
        case_runs.repostprocess_generic_flow_run("w", "c", "r", post)
    failed = case_runs._read(path)
    assert failed["postprocess_export_valid"] is False
    assert "exit_2" in (failed.get("postprocess_export_error") or "")
