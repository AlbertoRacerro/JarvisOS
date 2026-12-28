"""Spec 491 Slice 1: generic flow & heat transfer execution, dictionaries, and observables, offline."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from threading import Event

import pytest

from app.modules.bluecad.cfd_pipe import generic_flow_execution
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    compute_incompressible_heat_flux,
    execute_generic_flow,
    generic_flow_dictionaries,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.residuals import converged, parse_log, required_fields
from app.modules.bluecad.registry import ToolRegistryError, ToolRunResult

HOST = HostReadings(64 * GIB, 500 * GIB, 1000 * GIB, "2026-12-20T00:00:00+00:00", "test", "test")
CANDIDATE_DIGEST = "bluecad_geometry_spec_v0_1:" + "a" * 64
MESH_SETUP_DIGEST = "sha256:" + "b" * 64
CUSTOM_PATCHES = {
    "inlet": "fluid_entry",
    "outlet": "fluid_exit",
    "enclosure_wall": "duct_casing",
    "solid_wall": "heated_insert",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_unit_cube_polymesh(polymesh_dir: Path, patches: dict[str, str] = CUSTOM_PATCHES) -> dict[str, str]:
    """Write a minimal valid 1-hex-cell OpenFOAM ASCII polyMesh with custom patch names + 0-face background."""
    polymesh_dir.mkdir(parents=True, exist_ok=True)
    # Unit cube [0,1]x[0,1]x[0,1]:
    # face 0 (inlet, x=0): outward normal (-1, 0, 0), area 1.0 -> (0 3 7 4)
    # face 1 (outlet, x=1): outward normal (+1, 0, 0), area 1.0 -> (1 5 6 2)
    # face 2,3,4 (enclosure_wall): y=0, y=1, z=0 -> 3 faces
    # face 5 (solid_wall): z=1 -> 1 face (outward normal +z, area 1.0)
    points_txt = (
        "FoamFile { version 2.0; format ascii; class vectorField; object points; }\n"
        "8\n(\n"
        "(0 0 0)\n(1 0 0)\n(1 1 0)\n(0 1 0)\n"
        "(0 0 1)\n(1 0 1)\n(1 1 1)\n(0 1 1)\n"
        ")\n"
    )
    faces_txt = (
        "FoamFile { version 2.0; format ascii; class faceList; object faces; }\n"
        "6\n(\n"
        "4(0 4 7 3)\n"
        "4(1 2 6 5)\n"
        "4(0 1 5 4)\n"
        "4(3 7 6 2)\n"
        "4(0 3 2 1)\n"
        "4(4 5 6 7)\n"
        ")\n"
    )
    owner_txt = (
        "FoamFile { version 2.0; format ascii; class labelList; object owner; }\n"
        "6\n(\n0\n0\n0\n0\n0\n0\n)\n"
    )
    neighbour_txt = (
        "FoamFile { version 2.0; format ascii; class labelList; object neighbour; }\n"
        "0\n(\n)\n"
    )
    boundary_txt = (
        "FoamFile { version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
        "5\n(\n"
        f"    {patches['inlet']}\n    {{\n        type patch;\n        nFaces 1;\n        startFace 0;\n    }}\n"
        f"    {patches['outlet']}\n    {{\n        type patch;\n        nFaces 1;\n        startFace 1;\n    }}\n"
        f"    {patches['enclosure_wall']}\n    {{\n        type wall;\n        nFaces 3;\n        startFace 2;\n    }}\n"
        f"    {patches['solid_wall']}\n    {{\n        type wall;\n        nFaces 1;\n        startFace 5;\n    }}\n"
        "    background\n    {\n        type patch;\n        nFaces 0;\n        startFace 6;\n    }\n"
        ")\n"
    )
    files = {
        "points": points_txt,
        "faces": faces_txt,
        "owner": owner_txt,
        "neighbour": neighbour_txt,
        "boundary": boundary_txt,
    }
    digests: dict[str, str] = {}
    for name, content in files.items():
        path = polymesh_dir / name
        path.write_text(content, encoding="utf-8")
        digests[name] = _sha(path.read_bytes())
    return digests


def _mesh_fixture(tmp_path: Path, patches: dict[str, str] = CUSTOM_PATCHES) -> tuple[dict, dict, Path]:
    mesh_case_dir = tmp_path / "mesh_run" / "case"
    digests = _write_unit_cube_polymesh(mesh_case_dir / "2" / "polyMesh", patches)
    mesh_setup = {
        "mapping": {
            "version": "bluecad_cfd_region_mapping_v1",
            "candidate_digest": CANDIDATE_DIGEST,
            "enclosure_id": "duct",
            "solid_id": "sphere",
            "inlet": {"name": patches["inlet"], "faces": ["duct:face:1"]},
            "outlet": {"name": patches["outlet"], "faces": ["duct:face:2"]},
            "enclosure_wall": {"name": patches["enclosure_wall"], "faces": ["duct:face:3"]},
            "solid_wall": {"name": patches["solid_wall"], "faces": ["sphere:face:1"]},
        }
    }
    mesh_run_record = {
        "run_id": "a" * 32,
        "kind": "mesh",
        "state": "finished",
        "candidate_digest": CANDIDATE_DIGEST,
        "setup_digest": MESH_SETUP_DIGEST,
        "setup_file_digest": _json_digest(mesh_setup),
        "mesh": {
            "status": "meshed",
            "cells": 1,
            "patch_faces": {
                patches["inlet"]: 1,
                patches["outlet"]: 1,
                patches["enclosure_wall"]: 3,
                patches["solid_wall"]: 1,
                "background": 0,
            },
            "polymesh_sha256": digests,
        },
    }
    return mesh_run_record, mesh_setup, mesh_case_dir


def _solver_log(iterations: int = 6, *, thermal: bool = False, turb: tuple[str, ...] = ("k", "omega"),
                residual: float = 1e-6) -> str:
    lines: list[str] = []
    for step in range(1, iterations + 1):
        lines.append(f"Time = {step}")
        for fld in ("Ux", "Uy", "Uz"):
            lines.append(f"smoothSolver:  Solving for {fld}, Initial residual = {residual}, Final residual = 1e-9, No Iterations 1")
        if thermal:
            lines.append(f"smoothSolver:  Solving for T, Initial residual = {residual}, Final residual = 1e-9, No Iterations 1")
            lines.append(f"GAMG:  Solving for p_rgh, Initial residual = {residual}, Final residual = 1e-9, No Iterations 1")
        else:
            lines.append(f"GAMG:  Solving for p, Initial residual = {residual}, Final residual = 1e-9, No Iterations 1")
        for fld in turb:
            lines.append(f"smoothSolver:  Solving for {fld}, Initial residual = {residual}, Final residual = 1e-9, No Iterations 1")
        lines.append(f"ExecutionTime = {step * 0.1:.2f} s  ClockTime = {step} s")
    lines.append("End")
    return "\n".join(lines) + "\n"


def _write_fake_postprocessing(
    case_dir: Path,
    *,
    final_time: str = "10",
    patches: dict[str, str] = CUSTOM_PATCHES,
    phi_in: float = -0.2,
    phi_out: float = 0.2,
    p_in_kin: float = 0.05,
    p_out_kin: float = 0.0,
    force_total: tuple[float, float, float] = (1.5, 0.0, 0.0),
    tau_kin_mag: float = 0.02,
    yplus_avg: float = 35.0,
    thermal: bool = False,
    t_in: float = 293.15,
    t_out: float = 293.20,
    t_solid_bc: str = "fixedGradient",
    t_solid_grad: float = 33400.0,
    t_solid_val: float = 313.15,
    t_cell: float = 303.15,
    alphat_solid: float = 0.0,
) -> None:
    def write_sfv(name: str, value: float) -> None:
        d = case_dir / "postProcessing" / name / "0"
        d.mkdir(parents=True, exist_ok=True)
        (d / "surfaceFieldValue.dat").write_text(f"# Time\tval\n{final_time}\t{value}\n", encoding="utf-8")

    write_sfv("inlet_flow", phi_in)
    write_sfv("outlet_flow", phi_out)
    write_sfv("inlet_pressure", p_in_kin)
    write_sfv("outlet_pressure", p_out_kin)

    fd = case_dir / "postProcessing" / "solid_forces" / "0"
    fd.mkdir(parents=True, exist_ok=True)
    # Match real OpenFOAM v2412 plain-scalar force.dat layout (time + 9 scalars without parentheses).
    (fd / "force.dat").write_text(
        "# Force\n"
        "# Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y viscous_z\n"
        f"{final_time} {force_total[0]} {force_total[1]} {force_total[2]} 1.0 0.0 0.0 0.5 0.0 0.0\n",
        encoding="utf-8",
    )

    ws = case_dir / "postProcessing" / "wall_shear_stress" / "0"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "wallShearStress.dat").write_text(
        "# Time patch min max\n"
        f"{final_time} {patches['enclosure_wall']} (0 0 0) ({tau_kin_mag * 0.5} 0 0)\n"
        f"{final_time} {patches['solid_wall']} (0 0 0) ({tau_kin_mag} 0 0)\n",
        encoding="utf-8",
    )

    yp = case_dir / "postProcessing" / "wall_y_plus" / "0"
    yp.mkdir(parents=True, exist_ok=True)
    (yp / "yPlus.dat").write_text(
        "# Time patch min max average\n"
        f"{final_time} {patches['enclosure_wall']} 10 50 {yplus_avg}\n"
        f"{final_time} {patches['solid_wall']} 10 50 {yplus_avg}\n",
        encoding="utf-8",
    )

    tdir = case_dir / final_time
    tdir.mkdir(parents=True, exist_ok=True)

    if thermal:
        write_sfv("inlet_temperature", t_in)
        write_sfv("outlet_temperature", t_out)
        solid_block = (
            f"type fixedGradient; gradient uniform {t_solid_grad};"
            if t_solid_bc == "fixedGradient"
            else f"type fixedValue; value uniform {t_solid_val};"
        )
        (tdir / "T").write_text(
            "FoamFile { version 2.0; format ascii; class volScalarField; object T; }\n"
            "dimensions [0 0 0 1 0 0 0];\n"
            f"internalField nonuniform List<scalar> 1 ( {t_cell} );\n"
            "boundaryField {\n"
            f"    {patches['inlet']} {{ type fixedValue; value uniform {t_in}; }}\n"
            f"    {patches['outlet']} {{ type inletOutlet; inletValue uniform {t_in}; value uniform {t_out}; }}\n"
            f"    {patches['enclosure_wall']} {{ type zeroGradient; }}\n"
            f"    {patches['solid_wall']} {{ {solid_block} }}\n"
            "    background { type zeroGradient; }\n"
            "}\n",
            encoding="utf-8",
        )
        (tdir / "alphat").write_text(
            "FoamFile { version 2.0; format ascii; class volScalarField; object alphat; }\n"
            "dimensions [0 2 -1 0 0 0 0];\n"
            "internalField uniform 0;\n"
            "boundaryField {\n"
            f"    {patches['inlet']} {{ type calculated; value uniform 0; }}\n"
            f"    {patches['outlet']} {{ type calculated; value uniform 0; }}\n"
            f"    {patches['enclosure_wall']} {{ type fixedValue; value uniform 0; }}\n"
            f"    {patches['solid_wall']} {{ type fixedValue; value uniform {alphat_solid}; }}\n"
            "    background { type calculated; value uniform 0; }\n"
            "}\n",
            encoding="utf-8",
        )


def test_residuals_required_fields_for_both_solvers() -> None:
    assert required_fields(()) == ("Ux", "Uy", "Uz", "p")
    assert required_fields(("k", "omega")) == ("Ux", "Uy", "Uz", "p", "k", "omega")
    assert required_fields((), solver_mode="buoyantBoussinesqSimpleFoam") == ("Ux", "Uy", "Uz", "p_rgh", "T")
    assert required_fields(("k", "epsilon"), solver_mode="buoyantBoussinesqSimpleFoam") == (
        "Ux", "Uy", "Uz", "p_rgh", "T", "k", "epsilon"
    )
    rows = parse_log(_solver_log(6, thermal=True, turb=("k", "omega"), residual=1e-6))
    assert converged(rows, required_fields(("k", "omega"), solver_mode="buoyantBoussinesqSimpleFoam"), 1e-4)
    # Missing p_rgh/T in an isothermal log fails thermal convergence check.
    iso_rows = parse_log(_solver_log(6, thermal=False, turb=("k", "omega"), residual=1e-6))
    assert not converged(iso_rows, required_fields(("k", "omega"), solver_mode="buoyantBoussinesqSimpleFoam"), 1e-4)


def test_dictionaries_for_simplefoam_and_buoyant_boussinesq_respect_spec_491_rules() -> None:
    # 1) Isothermal simpleFoam with volumetric flow rate & kEpsilon
    iso = admit_generic_flow_settings(
        {
            "solver_mode": "simpleFoam",
            "simulationType": "RAS",
            "RASModel": "kEpsilon",
            "inlet_spec": "volumetric_flow_rate",
            "volumetric_flow_rate_m3_s": 0.05,
            "outlet_pressure_pa": 1000.0,
            "rho_ref": 1000.0,
            "nNonOrthogonalCorrectors": 2,
            "processors": 4,
        },
        {k: "user" for k in (
            "solver_mode", "simulationType", "RASModel", "inlet_spec",
            "volumetric_flow_rate_m3_s", "outlet_pressure_pa", "rho_ref",
            "nNonOrthogonalCorrectors", "processors",
        )},
        host_readings=HOST,
    )
    iso_files = generic_flow_dictionaries(iso, CUSTOM_PATCHES, inlet_area_m2=0.25)
    assert "0/p_rgh" not in iso_files and "0/T" not in iso_files and "0/alphat" not in iso_files
    assert "constant/g" not in iso_files
    assert "system/decomposeParDict" in iso_files
    assert "numberOfSubdomains 4;" in iso_files["system/decomposeParDict"]
    assert "method scotch;" in iso_files["system/decomposeParDict"]
    assert "fluid_entry" in iso_files["0/U"] and "flowRateInletVelocity" in iso_files["0/U"]
    assert "fluid_exit" in iso_files["0/p"] and "value uniform 1;" in iso_files["0/p"]
    assert "background\n    {\n        type zeroGradient;" in iso_files["0/U"]
    assert "background\n    {\n        type zeroGradient;" in iso_files["0/p"]
    assert "background\n    {\n        type calculated;\n        value uniform 0;" in iso_files["0/nut"]
    assert "wallDist\n{\n    method meshWave;" in iso_files["system/fvSchemes"]
    assert "nNonOrthogonalCorrectors 2;" in iso_files["system/fvSolution"]
    assert "wallHeatFlux" not in iso_files["system/controlDict"]
    assert "grad_T" not in iso_files["system/controlDict"]
    assert "rho rhoInf;" in iso_files["system/controlDict"] and "rhoInf 1000;" in iso_files["system/controlDict"]
    assert "CofR (0 0 0);" in iso_files["system/controlDict"]
    assert "0/epsilon" in iso_files and "0/k" in iso_files and "0/nut" in iso_files

    # 2) Thermal buoyantBoussinesqSimpleFoam under RAS with mixed wall BCs
    thermal_ras = admit_generic_flow_settings(
        {
            "solver_mode": "buoyantBoussinesqSimpleFoam",
            "simulationType": "RAS",
            "RASModel": "kOmegaSST",
            "inlet_spec": "mean_velocity",
            "inlet_velocity_m_s": 0.30,
            "enclosure_wall_thermal_mode": "fixed_heat_flux",
            "enclosure_wall_heat_flux_w_m2": 5000.0,
            "solid_wall_thermal_mode": "fixed_temperature",
            "solid_wall_temperature_k": 313.15,
            "Prt": 0.85,
        },
        {k: "user" for k in (
            "solver_mode", "simulationType", "RASModel", "inlet_spec", "inlet_velocity_m_s",
            "enclosure_wall_thermal_mode", "enclosure_wall_heat_flux_w_m2",
            "solid_wall_thermal_mode", "solid_wall_temperature_k", "Prt",
        )},
        host_readings=HOST,
    )
    th_files = generic_flow_dictionaries(thermal_ras, CUSTOM_PATCHES, inlet_area_m2=1.0)
    assert "surfaceNormalFixedValue" in th_files["0/U"] and "refValue uniform -0.3;" in th_files["0/U"]
    assert "0/p_rgh" in th_files and "type fixedFluxPressure;\n        rho rhok;" in th_files["0/p_rgh"]
    assert "type calculated;" in th_files["0/p"]
    assert "constant/g" in th_files and "value (0 0 -9.81);" in th_files["constant/g"]
    # 0/alphat rule: alphatJayatillekeWallFunction ONLY on fixed_temperature wall under RAS; fixedValue 0 on flux/adiabatic.
    alphat = th_files["0/alphat"]
    assert "heated_insert\n    {\n        type alphatJayatillekeWallFunction;\n        Prt 0.85;" in alphat
    assert "duct_casing\n    {\n        type fixedValue;\n        value uniform 0;" in alphat
    assert "background\n    {\n        type calculated;\n        value uniform 0;" in alphat
    assert "p_rgh" in th_files["system/fvSolution"] and "\n    T\n" in th_files["system/fvSolution"]
    assert "weightedAverage" in th_files["system/controlDict"]
    assert "grad_T" in th_files["system/controlDict"]
    assert "type grad;" in th_files["system/controlDict"]
    assert "wallHeatFlux" not in th_files["system/controlDict"]

    # 3) Thermal laminar MUST still write 0/alphat with fixedValue uniform 0 on ALL walls (no wallDist)
    thermal_lam = admit_generic_flow_settings(
        {
            "solver_mode": "buoyantBoussinesqSimpleFoam",
            "simulationType": "laminar",
            "solid_wall_thermal_mode": "fixed_temperature",
            "solid_wall_temperature_k": 313.15,
        },
        {k: "user" for k in ("solver_mode", "simulationType", "solid_wall_thermal_mode", "solid_wall_temperature_k")},
        host_readings=HOST,
    )
    lam_files = generic_flow_dictionaries(thermal_lam, CUSTOM_PATCHES, inlet_area_m2=1.0)
    assert "0/alphat" in lam_files
    assert "alphatJayatillekeWallFunction" not in lam_files["0/alphat"]
    assert "heated_insert\n    {\n        type fixedValue;\n        value uniform 0;" in lam_files["0/alphat"]
    assert "wallDist" not in lam_files["system/fvSchemes"]
    assert "0/k" not in lam_files


@pytest.mark.parametrize(
    ("mutator", "expected_substr"),
    [
        (lambda rec, _setup, _dir: rec.update({"kind": "pipe"}), "kind != 'mesh'"),
        (lambda rec, _setup, _dir: rec.update({"state": "failed"}), "not finished"),
        (lambda rec, _setup, _dir: rec["mesh"].update({"status": "refused"}), "meshed"),
        (lambda rec, _setup, _dir: rec.update({"candidate_digest": "bluecad_geometry_spec_v0_1:" + "f" * 64}), "candidate_digest"),
        (lambda rec, _setup, _dir: rec.update({"setup_digest": "sha256:" + "f" * 64}), "setup_digest"),
        (lambda rec, _setup, _dir: rec.pop("setup_file_digest", None), "setup_file_digest"),
        (
            lambda _rec, setup, _dir: setup["mapping"].update({
                "inlet": {"name": CUSTOM_PATCHES["outlet"], "faces": ["duct:face:1"]},
                "outlet": {"name": CUSTOM_PATCHES["inlet"], "faces": ["duct:face:2"]},
            }),
            "setup_file_digest",
        ),
        (lambda _rec, _setup, mdir: (mdir / "2" / "polyMesh" / "points").write_text("tampered"), "digest mismatch"),
        (lambda _rec, _setup, mdir: (mdir / "2" / "polyMesh" / "boundary").unlink(), "missing"),
    ],
)
def test_mesh_verification_refuses_tampered_stale_or_unmeshed_inputs_fail_closed(
    monkeypatch, tmp_path: Path, mutator, expected_substr: str
) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    mutator(mesh_rec, mesh_setup, mesh_dir)

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not resolve")))
    monkeypatch.setattr(generic_flow_execution, "run_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not run")))

    admission = admit_generic_flow_settings(None, None, host_readings=HOST)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_case",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "refused"
    assert expected_substr in res.reasons[0]
    assert not (tmp_path / "flow_case").exists()


def test_expected_setup_digest_mismatch_refuses_fail_closed(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(generic_flow_execution, "run_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    admission = admit_generic_flow_settings(None, None, host_readings=HOST)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_case",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        expected_setup_digest="sha256:" + "9" * 64,
    )
    assert res.status == "refused" and "setup_digest mismatch" in res.reasons[0]


def test_incompressible_heat_flux_integration_for_flux_and_fixed_temperature(tmp_path: Path) -> None:
    polymesh_dir = tmp_path / "constant" / "polyMesh"
    _write_unit_cube_polymesh(polymesh_dir, CUSTOM_PATCHES)
    rho_ref, cp, nu, pr = 1000.0, 4000.0, 1e-6, 5.0
    k_fluid = rho_ref * cp * nu / pr  # 800 W/(m*K)

    # 1) fixedGradient (flux) with alphat = 0 -> Q_solid = q_flux * Area (Area=1.0 m2)
    t_flux = tmp_path / "T_flux"
    alphat_zero = tmp_path / "alphat_zero"
    q_flux = 20_000.0
    t_flux.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object T; }\n"
        "internalField uniform 295.0;\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type zeroGradient; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type fixedGradient; gradient uniform {q_flux / k_fluid}; }}\n"
        "}\n",
        encoding="utf-8",
    )
    alphat_zero.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object alphat; }\n"
        "internalField uniform 0;\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type fixedValue; value uniform 0; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type fixedValue; value uniform 0; }}\n"
        "}\n",
        encoding="utf-8",
    )
    q_res = compute_incompressible_heat_flux(
        polymesh_dir, t_flux, alphat_zero,
        {"enclosure_wall": CUSTOM_PATCHES["enclosure_wall"], "solid_wall": CUSTOM_PATCHES["solid_wall"]},
        rho_ref=rho_ref, cp_j_kg_k=cp, nu=nu, pr=pr,
    )
    assert q_res["enclosure_wall"] == 0.0
    assert q_res["solid_wall"] == pytest.approx(20_000.0, rel=1e-12)

    # 2) fixedValue (fixed_temperature) with turbulent alphat_f > 0:
    # Unit cube cell centre is at (0.5, 0.5, 0.5), solid_wall face is at z=1 -> d_perp = 0.5 m, Area = 1.0 m2.
    # Q = rho * cp * (nu/Pr + alphat_f) * ((T_wall - T_cell) / 0.5) * 1.0
    t_fixed = tmp_path / "T_fixed"
    alphat_turb = tmp_path / "alphat_turb"
    t_fixed.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object T; }\n"
        "internalField nonuniform List<scalar> 1 ( 300.0 );\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type zeroGradient; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type fixedValue; value uniform 310.0; }}\n"
        "}\n",
        encoding="utf-8",
    )
    alphat_turb.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object alphat; }\n"
        "internalField uniform 0;\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type fixedValue; value uniform 0; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type alphatJayatillekeWallFunction; value nonuniform List<scalar> 1 ( 1e-6 ); }}\n"
        "}\n",
        encoding="utf-8",
    )
    q_fixed = compute_incompressible_heat_flux(
        polymesh_dir, t_fixed, alphat_turb,
        {"enclosure_wall": CUSTOM_PATCHES["enclosure_wall"], "solid_wall": CUSTOM_PATCHES["solid_wall"]},
        rho_ref=rho_ref, cp_j_kg_k=cp, nu=nu, pr=pr,
    )
    expected_q = rho_ref * cp * (nu / pr + 1e-6) * ((310.0 - 300.0) / 0.5) * 1.0
    assert q_fixed["solid_wall"] == pytest.approx(expected_q, rel=1e-12)


def test_execute_isothermal_simplefoam_observables_scaling_and_coverage(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_iso"
    admission = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "rho_ref": 1000.0, "endTime": 10, "writeInterval": 10, "residual_target": 1e-4},
        {k: "user" for k in ("solver_mode", "rho_ref", "endTime", "writeInterval", "residual_target")},
        host_readings=HOST,
    )
    log_text = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6)
    seen_residuals: list[int] = []
    seen_logs: list[tuple[str, str]] = []

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        assert tool_id == "openfoam_simplefoam"
        assert args == ["-case", str(case_dir.resolve())]
        for line in log_text.splitlines(keepends=True):
            on_stdout(line)
        _write_fake_postprocessing(Path(cwd), final_time="10", phi_in=-0.2, phi_out=0.2,
                                   p_in_kin=0.05, p_out_kin=0.0, tau_kin_mag=0.02, thermal=False)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        on_log=lambda s, ln: seen_logs.append((s, ln)),
        on_residual=lambda row: seen_residuals.append(row.iteration),
    )
    assert res.status == "finished" and res.residual_converged is True
    assert len(seen_residuals) == 10 and len(seen_logs) > 0
    assert res.patches == CUSTOM_PATCHES
    assert (case_dir / "constant" / "polyMesh" / "points").is_file()
    assert res.observables["pressure_drop_kind"] == "static_delta_p"
    assert res.observables["pressure_drop_pa"] == pytest.approx(50.0)  # 0.05 * 1000
    assert res.observables["max_wall_shear_pa"] == pytest.approx(20.0)  # 0.02 * 1000
    assert res.observables["mass_flow_in_kg_s"] == pytest.approx(200.0)
    assert res.observables["mass_imbalance_rel"] == pytest.approx(0.0)
    assert res.observables["solid_drag_force_n"] == pytest.approx(1.5)
    assert res.observables["solid_total_force_mag_n"] == pytest.approx(1.5)
    assert res.observables["solid_drag_basis"] == "inlet_normal_projection"
    assert res.observables["mean_y_plus"] == pytest.approx(35.0)
    assert "inlet_temp_k" not in res.observables

    unmodelled_ids = {e["id"] for e in res.coverage["entries"] if e["category"] == "unmodelled_physics"}
    assert "unmodelled.conjugate_heat_transfer" in unmodelled_ids
    assert "unmodelled.heat_transfer" in unmodelled_ids
    assert "unmodelled.internal_bodies" not in unmodelled_ids


def test_execute_thermal_buoyant_mpi_energy_balance_and_coverage(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_thermal"
    prefix = tmp_path / "of_prefix"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "lib" / "mpich-3.3").mkdir(parents=True)
    (prefix / "lib" / "mpich-3.3" / "libPstream.so").write_bytes(b"so")

    rho_ref, cp, nu, pr = 998.2, 4182.0, 1.004e-6, 6.99
    k_fluid = rho_ref * cp * nu / pr
    q_flux = 20_000.0
    m_in = 2.0  # kg/s
    phi_in = -m_in / rho_ref
    t_in = 293.15
    t_out = t_in + q_flux / (m_in * cp)  # exact energy balance!

    admission = admit_generic_flow_settings(
        {
            "solver_mode": "buoyantBoussinesqSimpleFoam",
            "simulationType": "RAS",
            "RASModel": "kOmegaSST",
            "rho_ref": rho_ref,
            "cp_j_kg_k": cp,
            "nu": nu,
            "Pr": pr,
            "solid_wall_thermal_mode": "fixed_heat_flux",
            "solid_wall_heat_flux_w_m2": q_flux,
            "processors": 2,
            "endTime": 10,
            "writeInterval": 10,
        },
        {k: "user" for k in (
            "solver_mode", "simulationType", "RASModel", "rho_ref", "cp_j_kg_k", "nu", "Pr",
            "solid_wall_thermal_mode", "solid_wall_heat_flux_w_m2", "processors", "endTime", "writeInterval",
        )},
        host_readings=HOST,
    )
    log_text = _solver_log(10, thermal=True, turb=("k", "omega"), residual=1e-6)
    calls: list[str] = []

    monkeypatch.setattr(
        generic_flow_execution, "resolve_tool",
        lambda tid, _reg=None: {"version_pin": "v2412", "entrypoint": str(prefix / "bin" / "buoyantBoussinesqSimpleFoam")},
    )

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        calls.append(tool_id)
        if tool_id == "openfoam_postprocess":
            from tests.test_509_generic_cfd_fields import _write_generic_vtk_export

            assert "-latestTime" in args
            assert (case_dir / "system" / "postProcess3dDict").is_file()
            _write_generic_vtk_export(
                Path(cwd), time_name="10", solver_mode="buoyantBoussinesqSimpleFoam",
                patches=CUSTOM_PATCHES,
            )
        if tool_id == "openfoam_mpiexec":
            assert "-np" in args and "2" in args
            if on_stdout is not None:
                on_stdout(log_text)
            _write_fake_postprocessing(
                Path(cwd), final_time="10", phi_in=phi_in, phi_out=-phi_in,
                p_in_kin=0.1, p_out_kin=0.0, thermal=True, t_in=t_in, t_out=t_out,
                t_solid_bc="fixedGradient", t_solid_grad=q_flux / k_fluid,
            )
            return ToolRunResult(0, log_text, "")
        return ToolRunResult(0, f"{tool_id} ok\n", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "finished" and res.residual_converged is True
    assert calls == ["openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar", "openfoam_postprocess"]
    from app.modules.bluecad.cfd_pipe.field_export import read_generic_field_surfaces_3d

    export = read_generic_field_surfaces_3d(
        case_dir, solver_mode="buoyantBoussinesqSimpleFoam", simulation_type="RAS", patches=CUSTOM_PATCHES,
    )
    assert export["status"] == "available"
    assert res.observables["pressure_drop_kind"] == "piezometric_delta_p_rgh"
    assert res.observables["pressure_drop_pa"] == pytest.approx(0.1 * rho_ref)
    assert res.observables["wall_heat_rate_w"] == pytest.approx(0.0)
    assert res.observables["solid_heat_rate_w"] == pytest.approx(q_flux, rel=1e-9)
    assert res.observables["energy_imbalance_rel"] == pytest.approx(0.0, abs=1e-9)

    unmodelled_ids = {e["id"] for e in res.coverage["entries"] if e["category"] == "unmodelled_physics"}
    assert "unmodelled.conjugate_heat_transfer" in unmodelled_ids
    assert "unmodelled.heat_transfer" not in unmodelled_ids


def test_cancel_and_limit_refusals(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(None, None, host_readings=HOST)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    # 1) Pre-set cancel refuses before running tool
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(generic_flow_execution, "run_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    res_cancel = execute_generic_flow(
        admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "case_c",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST, cancel=cancel,
    )
    assert res_cancel.status == "refused" and res_cancel.reasons == ("CANCELLED",)

    # 2) Registry error refuses cleanly
    monkeypatch.setattr(
        generic_flow_execution, "resolve_tool",
        lambda *_a, **_k: (_ for _ in ()).throw(ToolRegistryError("TOOL_DISABLED", "disabled")),
    )
    res_reg = execute_generic_flow(
        admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "case_r",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_reg.status == "refused" and "TOOL_DISABLED" in res_reg.reasons[0]

    # 3) Run limit hit during solver is preserved honestly
    fired = {"name": "memory_bytes", "value": 6 * GIB, "measured": 7 * GIB}
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    monkeypatch.setattr(
        generic_flow_execution, "run_tool",
        lambda *a, **k: ToolRunResult(137, "", "", code="LIMIT", limit=fired),
    )
    res_lim = execute_generic_flow(
        admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "case_l",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_lim.status == "refused" and res_lim.limit == fired
    assert "LIMIT" in res_lim.reasons[0]
    assert math.isfinite(float(HOST.available_memory_bytes))


def test_polymesh_symlinks_refused_and_extra_files_not_copied(monkeypatch, tmp_path: Path) -> None:
    # 1) Symlink inside 2/polyMesh for any of POLYMESH_FILES must be refused fail-closed even if digest matches.
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path / "sym")
    points_path = mesh_dir / "2" / "polyMesh" / "points"
    real_points = tmp_path / "real_points"
    real_points.write_bytes(points_path.read_bytes())
    points_path.unlink()
    points_path.symlink_to(real_points)

    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not resolve")))
    monkeypatch.setattr(generic_flow_execution, "run_tool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not run")))

    admission = admit_generic_flow_settings(None, None, host_readings=HOST)
    res_sym = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "case_sym",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_sym.status == "refused"
    assert "symlink" in res_sym.reasons[0]
    assert not (tmp_path / "case_sym").exists()

    # 2) Extra unverified file in 2/polyMesh must NOT be copied into case_dir/constant/polyMesh.
    mesh_rec2, mesh_setup2, mesh_dir2 = _mesh_fixture(tmp_path / "extra")
    (mesh_dir2 / "2" / "polyMesh" / "unverified_extra.txt").write_text("do not copy", encoding="utf-8")
    case_dir2 = tmp_path / "case_extra"
    log_text = _solver_log(4, thermal=False, turb=("k", "omega"), residual=1e-6)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        _write_fake_postprocessing(Path(cwd), final_time="10", thermal=False)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res_extra = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec2["run_id"],
        mesh_run_record=mesh_rec2,
        mesh_setup=mesh_setup2,
        mesh_case_dir=mesh_dir2,
        case_dir=case_dir2,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_extra.status == "finished"
    assert not (case_dir2 / "constant" / "polyMesh" / "unverified_extra.txt").exists()
    assert "constant/polyMesh/unverified_extra.txt" not in res_extra.files
    for name in ("points", "faces", "owner", "neighbour", "boundary"):
        assert (case_dir2 / "constant" / "polyMesh" / name).is_file()


def test_postprocessing_readers_require_rows_matching_final_time(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "case_stale_pp"
    admission = admit_generic_flow_settings(
        {"solver_mode": "simpleFoam", "endTime": 100, "writeInterval": 100},
        {"solver_mode": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    log_text = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        cdir = Path(cwd)
        # Write postProcessing at time 100 for pressure_drop, but only time 50 for solid_forces,
        # inlet_flow, wall_shear_stress, and wall_y_plus.
        _write_fake_postprocessing(cdir, final_time="100", thermal=False)
        (cdir / "postProcessing" / "inlet_flow" / "0" / "surfaceFieldValue.dat").write_text(
            "# Time\tval\n50\t-0.2\n", encoding="utf-8",
        )
        (cdir / "postProcessing" / "solid_forces" / "0" / "force.dat").write_text(
            "# Force\n50 9.9 0.0 0.0 6.0 0.0 0.0 3.9 0.0 0.0\n",
            encoding="utf-8",
        )
        (cdir / "postProcessing" / "wall_shear_stress" / "0" / "wallShearStress.dat").write_text(
            f"# Time patch min max\n50 {CUSTOM_PATCHES['solid_wall']} (0 0 0) (0.02 0 0)\n",
            encoding="utf-8",
        )
        (cdir / "postProcessing" / "wall_y_plus" / "0" / "yPlus.dat").write_text(
            f"# Time patch min max average\n50 {CUSTOM_PATCHES['solid_wall']} 10 50 35.0\n",
            encoding="utf-8",
        )
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "finished"
    assert res.final_time == "100"
    assert res.observables["pressure_drop_pa"] == pytest.approx(0.05 * admission.values["rho_ref"])
    assert res.observables["mass_flow_in_kg_s"] is None
    assert res.observables["solid_drag_force_n"] is None
    assert res.observables["solid_force_vector_n"] is None
    assert res.observables["max_wall_shear_pa"] is None
    assert res.observables["mean_y_plus"] is None
    assert any("mass_flow:" in err and "100" in err for err in res.observable_errors)
    assert any("solid_forces:" in err and "100" in err for err in res.observable_errors)
    assert any("wall_shear_stress:" in err and "100" in err for err in res.observable_errors)
    assert any("y_plus:" in err and "100" in err for err in res.observable_errors)

    # Also verify no final time directory written leaves all observables None without reading stale rows.
    case_dir_none = tmp_path / "case_no_final"

    def fake_run_no_time(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        cdir = Path(cwd)
        _write_fake_postprocessing(cdir, final_time="50", thermal=False)
        # Remove the non-zero time directory so final_time is None.
        for f in (cdir / "50").glob("*"):
            f.unlink()
        (cdir / "50").rmdir()
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run_no_time)
    res_none = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir_none,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_none.final_time is None
    assert res_none.observables["pressure_drop_pa"] is None
    assert res_none.observables["mass_flow_in_kg_s"] is None
    assert any("no final time directory written" in err for err in res_none.observable_errors)


def test_non_orthogonal_heat_flux_recovers_exact_linear_field_with_grad_t(tmp_path: Path) -> None:
    polymesh_dir = tmp_path / "constant" / "polyMesh"
    polymesh_dir.mkdir(parents=True, exist_ok=True)
    # Skewed 1-hex cell via affine shear (x, y, z) -> (x + z, y + 0.5*z, z):
    # cell_centre = (1.0, 0.75, 0.5); top face solid_wall at z=1 has centre (1.5, 1.0, 1.0), Sf = (0, 0, 1).
    (polymesh_dir / "points").write_text(
        "FoamFile { version 2.0; format ascii; class vectorField; object points; }\n"
        "8\n(\n"
        "(0 0 0)\n(1 0 0)\n(1 1 0)\n(0 1 0)\n"
        "(1 0.5 1)\n(2 0.5 1)\n(2 1.5 1)\n(1 1.5 1)\n"
        ")\n",
        encoding="utf-8",
    )
    (polymesh_dir / "faces").write_text(
        "FoamFile { version 2.0; format ascii; class faceList; object faces; }\n"
        "6\n(\n"
        "4(0 4 7 3)\n4(1 2 6 5)\n4(0 1 5 4)\n4(3 7 6 2)\n4(0 3 2 1)\n4(4 5 6 7)\n"
        ")\n",
        encoding="utf-8",
    )
    (polymesh_dir / "owner").write_text(
        "FoamFile { version 2.0; format ascii; class labelList; object owner; }\n6\n(\n0\n0\n0\n0\n0\n0\n)\n",
        encoding="utf-8",
    )
    (polymesh_dir / "neighbour").write_text(
        "FoamFile { version 2.0; format ascii; class labelList; object neighbour; }\n0\n(\n)\n",
        encoding="utf-8",
    )
    (polymesh_dir / "boundary").write_text(
        "FoamFile { version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
        "5\n(\n"
        f"    {CUSTOM_PATCHES['inlet']} {{ type patch; nFaces 1; startFace 0; }}\n"
        f"    {CUSTOM_PATCHES['outlet']} {{ type patch; nFaces 1; startFace 1; }}\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type wall; nFaces 3; startFace 2; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type wall; nFaces 1; startFace 5; }}\n"
        "    background { type patch; nFaces 0; startFace 6; }\n"
        ")\n",
        encoding="utf-8",
    )

    # Exact linear temperature T(x, y, z) = 300 + 10*x + 20*y + 5*z -> grad_T = (10, 20, 5)
    # T_cell = 300 + 10*1.0 + 20*0.75 + 5*0.5 = 327.5; T_face = 300 + 10*1.5 + 20*1.0 + 5*1.0 = 340.0.
    rho_ref, cp, nu, pr, alphat = 1000.0, 4000.0, 1e-6, 5.0, 1e-6
    t_path = tmp_path / "T"
    t_path.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object T; }\n"
        "internalField nonuniform List<scalar> 1 ( 327.5 );\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type zeroGradient; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type fixedValue; value uniform 340.0; }}\n"
        "}\n",
        encoding="utf-8",
    )
    alphat_path = tmp_path / "alphat"
    alphat_path.write_text(
        "FoamFile { version 2.0; format ascii; class volScalarField; object alphat; }\n"
        "internalField uniform 0;\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type fixedValue; value uniform 0; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type alphatJayatillekeWallFunction; value uniform {alphat}; }}\n"
        "}\n",
        encoding="utf-8",
    )
    grad_t_path = tmp_path / "grad(T)"
    grad_t_path.write_text(
        "FoamFile { version 2.0; format ascii; class volVectorField; object grad(T); }\n"
        "internalField nonuniform List<vector> 1 ( (10 20 5) );\n"
        "boundaryField {\n"
        f"    {CUSTOM_PATCHES['enclosure_wall']} {{ type zeroGradient; }}\n"
        f"    {CUSTOM_PATCHES['solid_wall']} {{ type calculated; value uniform (10 20 5); }}\n"
        "}\n",
        encoding="utf-8",
    )

    patches = {"enclosure_wall": CUSTOM_PATCHES["enclosure_wall"], "solid_wall": CUSTOM_PATCHES["solid_wall"]}
    q_exact_with_grad = compute_incompressible_heat_flux(
        polymesh_dir, t_path, alphat_path, patches,
        rho_ref=rho_ref, cp_j_kg_k=cp, nu=nu, pr=pr, grad_t_path=grad_t_path,
    )
    expected_q = rho_ref * cp * (nu / pr + alphat) * 5.0  # grad_T_exact . Sf = 5.0
    assert q_exact_with_grad["solid_wall"] == pytest.approx(expected_q, rel=1e-12)

    # Confirm orthogonal-only fallback without grad(T) is wrong on this skewed face.
    q_ortho = compute_incompressible_heat_flux(
        polymesh_dir, t_path, alphat_path, patches,
        rho_ref=rho_ref, cp_j_kg_k=cp, nu=nu, pr=pr, grad_t_path=None,
    )
    assert q_ortho["solid_wall"] == pytest.approx(rho_ref * cp * (nu / pr + alphat) * 25.0, rel=1e-12)


def test_solid_drag_projects_onto_inlet_flow_direction_excluding_buoyancy(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_drag"
    admission = admit_generic_flow_settings(
        {"solver_mode": "buoyantBoussinesqSimpleFoam", "endTime": 10, "writeInterval": 10},
        {"solver_mode": "user", "endTime": "user", "writeInterval": "user"},
        host_readings=HOST,
    )
    log_text = _solver_log(4, thermal=True, turb=("k", "omega"), residual=1e-6)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        _write_fake_postprocessing(
            Path(cwd), final_time="10", force_total=(0.07, 0.0, 0.63), thermal=True,
        )
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "finished"
    # Inlet outward normal is (-1, 0, 0), so bulk inflow is (+1, 0, 0) -> drag = 0.07 N, not hypot(0.07, 0.63).
    assert res.observables["solid_drag_force_n"] == pytest.approx(0.07, rel=1e-12)
    assert res.observables["solid_total_force_mag_n"] == pytest.approx(math.hypot(0.07, 0.63), rel=1e-12)
    assert res.observables["solid_drag_basis"] == "inlet_normal_projection"


def test_verify_checked_mesh_parses_verified_bytes_not_source_dir(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    source_poly = (mesh_dir / "2" / "polyMesh").resolve()
    seen_dirs: list[Path] = []
    real_read = generic_flow_execution.read_polymesh

    def spy_read(path: Path):
        seen_dirs.append(Path(path).resolve())
        return real_read(path)

    monkeypatch.setattr(generic_flow_execution, "read_polymesh", spy_read)
    generic_flow_execution.verify_checked_mesh(
        mesh_rec,
        mesh_setup,
        mesh_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert len(seen_dirs) == 1
    assert seen_dirs[0] != source_poly


def test_read_forces_falls_back_to_forces_dat_when_force_dat_lacks_final_time(tmp_path: Path) -> None:
    force_dir = tmp_path / "postProcessing" / "solid_forces" / "0"
    force_dir.mkdir(parents=True)
    # force.dat only has stale time 50, while forces.dat has final time 100.
    (force_dir / "force.dat").write_text("# Time\n50 9.0 0.0 0.0 4.0 0.0 0.0 5.0 0.0 0.0\n", encoding="utf-8")
    (force_dir / "forces.dat").write_text(
        "# Time\n100 ((0.3 0.0 0.0) (0.2 0.0 0.0))\n",
        encoding="utf-8",
    )
    total, pressure, viscous = generic_flow_execution._read_forces(tmp_path, 100.0)
    assert total == pytest.approx([0.5, 0.0, 0.0])
    assert pressure == pytest.approx([0.3, 0.0, 0.0])
    assert viscous == pytest.approx([0.2, 0.0, 0.0])


def test_convergence_stop_rewrites_controldict_forward_dated_without_callbacks(monkeypatch, tmp_path: Path) -> None:
    """1caf #1: 10 consecutive converged iterations rewrite controlDict with stopAt writeNow and +3600s mtime."""
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_stop"
    admission = admit_generic_flow_settings(
        {"endTime": 500, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    log_text = _solver_log(12, thermal=False, turb=("k", "omega"), residual=1e-6)
    control_mtime_before: float | None = None
    control_mtime_after: float | None = None
    control_text_after: str = ""
    stop_calls = 0
    real_ask = generic_flow_execution._ask_safe_stop

    def spy_ask(*args, **kwargs):
        nonlocal stop_calls
        stop_calls += 1
        return real_ask(*args, **kwargs)

    monkeypatch.setattr(generic_flow_execution, "_ask_safe_stop", spy_ask)

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        nonlocal control_mtime_before, control_mtime_after, control_text_after
        assert on_stdout is not None, "handle_stdout must attach even when on_log and on_residual are None"
        ctrl = Path(cwd) / "system" / "controlDict"
        control_mtime_before = ctrl.stat().st_mtime
        for line in log_text.splitlines(keepends=True):
            on_stdout(line)
        control_mtime_after = ctrl.stat().st_mtime
        control_text_after = ctrl.read_text(encoding="utf-8")
        _write_fake_postprocessing(Path(cwd), final_time="12", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "finished" and res.residual_converged is True
    assert stop_calls == 1, "safe stop must be asked at most once per run"
    assert "stopAt          writeNow;" in control_text_after or "stopAt writeNow;" in " ".join(control_text_after.split())
    assert control_mtime_before is not None and control_mtime_after is not None
    assert control_mtime_after - control_mtime_before >= 3599.0


def test_convergence_stop_waits_for_full_window_and_thermal_field(monkeypatch, tmp_path: Path) -> None:
    """Fewer than STOP_WINDOW (10) iterations or unconverged T in Boussinesq must NOT ask safe stop."""
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})

    # 1) Only 9 converged iterations (< STOP_WINDOW=10) -> stopAt remains endTime
    admission_short = admit_generic_flow_settings(
        {"endTime": 500, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    log_9 = _solver_log(9, thermal=False, turb=("k", "omega"), residual=1e-6)

    def fake_run_short(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if on_stdout is not None:
            on_stdout(log_9)
        _write_fake_postprocessing(Path(cwd), final_time="9", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_9, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run_short)
    case_short = tmp_path / "flow_short"
    res_short = execute_generic_flow(
        admission_short,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_short,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_short.status == "finished"
    assert "writeNow" not in (case_short / "system" / "controlDict").read_text(encoding="utf-8")

    # 2) Boussinesq with 10 converged p/U/k/omega iterations but T above target -> no stop
    admission_th = admit_generic_flow_settings(
        {
            "solver_mode": "buoyantBoussinesqSimpleFoam",
            "endTime": 500,
            "writeInterval": 100,
            "residual_target": 1e-4,
            "enclosure_wall_thermal_mode": "fixed_heat_flux",
            "enclosure_wall_heat_flux_w_m2": 5000.0,
            "solid_wall_thermal_mode": "fixed_temperature",
            "solid_wall_temperature_k": 313.15,
        },
        {k: "user" for k in (
            "solver_mode", "endTime", "writeInterval", "residual_target",
            "enclosure_wall_thermal_mode", "enclosure_wall_heat_flux_w_m2",
            "solid_wall_thermal_mode", "solid_wall_temperature_k",
        )},
        host_readings=HOST,
    )
    # Build 10 iterations where p/U/k/omega are 1e-6 but T is 1e-2 (unconverged)
    lines = []
    for i in range(1, 11):
        lines.append(f"Time = {i}\n")
        for f in ("Ux", "Uy", "Uz", "p_rgh", "k", "omega"):
            lines.append(f"smoothSolver:  Solving for {f}, Initial residual = 1e-6, Final residual = 1e-7, No Iterations 1\n")
        lines.append("smoothSolver:  Solving for T, Initial residual = 1e-2, Final residual = 1e-3, No Iterations 1\n")
        lines.append(f"ExecutionTime = {i * 0.1:.2f} s  ClockTime = {i} s\n")
    lines.append("End\n")
    log_unconv_t = "".join(lines)

    def fake_run_th(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if on_stdout is not None:
            on_stdout(log_unconv_t)
        _write_fake_postprocessing(
            Path(cwd), final_time="10", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0,
            thermal=True, t_in=293.15, t_out=293.15,
        )
        return ToolRunResult(0, log_unconv_t, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run_th)
    case_th = tmp_path / "flow_th_unconv"
    res_th = execute_generic_flow(
        admission_th,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_th,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res_th.status == "finished" and res_th.residual_converged is False
    assert "writeNow" not in (case_th / "system" / "controlDict").read_text(encoding="utf-8")


def test_convergence_stop_oserror_does_not_abort_run(monkeypatch, tmp_path: Path) -> None:
    """An OSError while rewriting controlDict must not abort or refuse the run."""
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_oserr"
    admission = admit_generic_flow_settings(
        {"endTime": 500, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    monkeypatch.setattr(generic_flow_execution.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk busy")))

    log_text = _solver_log(11, thermal=False, turb=("k", "omega"), residual=1e-6)

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if on_stdout is not None:
            on_stdout(log_text)
        _write_fake_postprocessing(Path(cwd), final_time="11", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
    )
    assert res.status == "finished" and res.residual_converged is True




def test_keep_last_rewrites_control_dict_and_forces_residual_converged_false(monkeypatch, tmp_path: Path) -> None:
    """Cooperative keep-last stop rewrites controlDict with stopAt writeNow and marks residual_converged=False."""
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    case_dir = tmp_path / "flow_keep_last"
    admission = admit_generic_flow_settings(
        {"endTime": 500, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    keep_last = Event()
    log_text = _solver_log(11, thermal=False, turb=("k", "omega"), residual=1e-6)
    saw_write_now: list[bool] = []

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        ctrl = Path(cwd) / "system" / "controlDict"
        lines = log_text.splitlines(keepends=True)
        for idx, line in enumerate(lines):
            if idx == 1:
                keep_last.set()
            if on_stdout is not None:
                on_stdout(line)
            if idx >= 2:
                saw_write_now.append("writeNow" in ctrl.read_text(encoding="utf-8"))
        _write_fake_postprocessing(Path(cwd), final_time="11", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last,
    )
    assert res.status == "finished"
    assert res.user_stopped_kept is True
    assert res.residual_converged is False
    assert saw_write_now and all(saw_write_now)
    assert res.observables


def test_keep_last_controldict_failure_and_natural_end_preserve_convergence(monkeypatch, tmp_path: Path) -> None:
    """Failed controlDict rewrite or late keep_last at natural end must not set user_stopped_kept=True."""
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(
        {"endTime": 500, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    log_text = _solver_log(11, thermal=False, turb=("k", "omega"), residual=1e-6)

    # 1) controlDict rewrite fails during keep_last
    keep_last = Event()
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(generic_flow_execution, "_ask_safe_stop", lambda *args, **kwargs: False)

    def fake_run_fail(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        for idx, line in enumerate(log_text.splitlines(keepends=True)):
            if idx == 1:
                keep_last.set()
            if on_stdout is not None:
                on_stdout(line)
        _write_fake_postprocessing(Path(cwd), final_time="11", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run_fail)
    res_fail = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_fail_rewrite",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last,
        on_log=lambda tool, msg: logs.append((tool, msg)),
    )
    assert res_fail.status == "finished"
    assert res_fail.user_stopped_kept is False
    assert res_fail.residual_converged is True
    assert any("controlDict" in msg for _, msg in logs)

    # 2) keep_last set after stdout finishes (natural end)
    keep_last_late = Event()

    def fake_run_late(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        for line in log_text.splitlines(keepends=True):
            if on_stdout is not None:
                on_stdout(line)
        keep_last_late.set()
        _write_fake_postprocessing(Path(cwd), final_time="11", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log_text, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run_late)
    res_late = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_late_keep",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last_late,
    )
    assert res_late.status == "finished"
    assert res_late.user_stopped_kept is False
    assert res_late.residual_converged is True


def test_two_phase_euler_refuses_keep_last(tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(
        {"solver_mode": "twoPhaseEulerFoam"},
        {"solver_mode": "user"},
        host_readings=HOST,
    )
    keep_last = Event()
    keep_last.set()
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_euler_keep",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last,
    )
    assert res.status == "refused"
    assert any("keep_last" in r for r in res.reasons)


def test_buffered_full_generic_run_preserves_convergence(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings({"endTime": 10}, {"endTime": "user"}, host_readings=HOST)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    keep = Event()
    log = _solver_log(10)

    def run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        keep.set()  # Drain output after the full solver run has already finished.
        on_stdout(log)
        _write_fake_postprocessing(Path(cwd), final_time="10", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, log, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", run)
    result = execute_generic_flow(admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec,
                                  mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "flow",
                                  current_candidate_digest=CANDIDATE_DIGEST,
                                  current_mesh_setup_digest=MESH_SETUP_DIGEST, keep_last=keep)
    assert result.status == "finished"
    assert not result.user_stopped_kept and result.residual_converged


def test_two_phase_rejects_unset_event_but_delegates_without_one(monkeypatch, tmp_path: Path) -> None:
    from app.modules.bluecad.cfd_pipe import euler_euler_execution

    admission = admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam"}, {"solver_mode": "user"}, host_readings=HOST)
    called = []
    sentinel = object()
    monkeypatch.setattr(euler_euler_execution, "execute_euler_euler", lambda *args, **kwargs: called.append(True) or sentinel)
    kwargs = dict(mesh_run_id="mesh", mesh_run_record={}, mesh_setup={}, mesh_case_dir=tmp_path,
                  case_dir=tmp_path / "flow", current_candidate_digest="candidate", current_mesh_setup_digest="setup")
    result = execute_generic_flow(admission, keep_last=Event(), **kwargs)
    assert result.status == "refused" and "keep_last" in result.reasons[0]
    assert not called
    assert execute_generic_flow(admission, **kwargs) is sentinel
    assert called == [True]


def test_generic_keep_last_rewrites_controldict_when_solver_emits_no_further_stdout(monkeypatch, tmp_path: Path) -> None:
    import time

    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings({"endTime": 100, "writeInterval": 100}, {"endTime": "user", "writeInterval": "user"}, host_readings=HOST)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    keep_last = Event()
    case_dir = tmp_path / "flow_silent_keep"
    control = case_dir / "system" / "controlDict"
    part1 = _solver_log(1, thermal=False, turb=("k", "omega"), residual=1e-2).removesuffix("End\n")
    saw_rewrite_before_end = False

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        nonlocal saw_rewrite_before_end
        if on_stdout is not None:
            on_stdout(part1)
        keep_last.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if "stopAt writeNow;" in control.read_text(encoding="utf-8"):
                saw_rewrite_before_end = True
                break
            time.sleep(0.005)
        if on_stdout is not None:
            on_stdout("End\n")
        _write_fake_postprocessing(Path(cwd), final_time="1", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, part1 + "End\n", "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=case_dir,
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last,
    )
    assert saw_rewrite_before_end
    assert res.status == "finished"
    assert res.user_stopped_kept is True
    assert res.residual_converged is False


def test_generic_failed_auto_convergence_rewrite_does_not_suppress_later_keep_last(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    admission = admit_generic_flow_settings(
        {"endTime": 100, "writeInterval": 100, "residual_target": 1e-4},
        {"endTime": "user", "writeInterval": "user", "residual_target": "user"},
        host_readings=HOST,
    )
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    real_ask = generic_flow_execution._ask_safe_stop
    calls: list[bool] = []

    def flaky_ask(*args, **kwargs):
        if not calls:
            calls.append(False)
            return False
        ok = real_ask(*args, **kwargs)
        calls.append(ok)
        return ok

    monkeypatch.setattr(generic_flow_execution, "_ask_safe_stop", flaky_ask)
    keep_last = Event()
    part1 = _solver_log(10, thermal=False, turb=("k", "omega"), residual=1e-6).removesuffix("End\n")
    iter11 = _solver_log(11, thermal=False, turb=("k", "omega"), residual=1e-6).splitlines(keepends=True)
    tail = "".join(iter11[-8:])  # Time = 11 .. End

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if on_stdout is not None:
            on_stdout(part1)  # auto-convergence fires here and fails
        keep_last.set()
        if on_stdout is not None:
            on_stdout(tail)
        _write_fake_postprocessing(Path(cwd), final_time="11", phi_in=-0.2, phi_out=0.2, p_in_kin=0.05, p_out_kin=0.0)
        return ToolRunResult(0, part1 + tail, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    res = execute_generic_flow(
        admission,
        mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir,
        case_dir=tmp_path / "flow_retry_keep",
        current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST,
        keep_last=keep_last,
    )
    assert calls == [False, True]
    assert res.status == "finished"
    assert res.user_stopped_kept is True
    assert res.residual_converged is False
