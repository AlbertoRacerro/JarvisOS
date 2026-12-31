"""Bounded generic turbulent flow and Boussinesq heat transfer execution (spec 491).

Consumes a checked Spec 478 surface-conforming mesh run (``kind="mesh"``,
``state="finished"``, ``mesh.status="meshed"``), fails closed on any mesh digest,
candidate digest, or setup digest mismatch, writes OpenFOAM v2412 dictionaries for
``simpleFoam`` or ``buoyantBoussinesqSimpleFoam`` using user-chosen ``RegionMapping``
patch names, executes the pinned GPL-3.0 solver under shared ``RunLimits``, parses
observables with kinematic-to-Pa scaling, computes incompressible boundary heat flux
without compressible ``wallHeatFlux``, and emits a Spec 470 physical coverage manifest.
Without an internal body (spec 506) the case has three patches: no ``solid_wall`` boundary
condition, no ``solid_forces``, no ``solid_*`` observables, and the coverage says so.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import tempfile
import time
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from app.modules.bluecad.cfd_pipe.calc_watch_checkpoint import (
    CHECKPOINT_UNSUPPORTED_CODE,
    prepare_latest_time_resume,
    request_write_now,
    verify_checkpoint_manifest,
    write_checkpoint_manifest,
)
from app.modules.bluecad.cfd_pipe.foam_dict import fmt_scalar, render
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GENERIC_FIELDS_3D_FLOW_FUNCTION,
    GENERIC_FIELDS_3D_WALL_FUNCTION,
    GenericFlowPostprocessAdmission,
    GenericFlowSettingsAdmission,
    admit_generic_flow_postprocess_settings,
    generic_flow_run_limits,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import LIMIT_FIELDS
from app.modules.bluecad.cfd_pipe.mesh_reading import (
    MeshReadingError,
    cell_geometry,
    face_geometry,
    read_polymesh,
)
from app.modules.bluecad.cfd_pipe.residuals import (
    IterationResiduals,
    LogParseError,
    ResidualStream,
    converged,
    required_fields,
)
from app.modules.bluecad.cfd_pipe.snappy_execution import FINAL_TIME, POLYMESH_FILES
from app.modules.bluecad.cfd_pipe.snappy_settings import ENCLOSURE_ONLY_ROLES, PATCH_ROLES
from app.modules.bluecad.cfd_pipe.solver_execution import (
    PARALLEL_TOOLS,
    STOP_WINDOW,
    drop_processor_copies,
    mpi_solver_args,
)
from app.modules.bluecad.cfd_pipe.streamline_case import VelocityError, velocity_record
from app.modules.bluecad.registry import ToolRegistryError, resolve_tool, run_tool

C_MU = 0.09
# Same pinned-v2412 transpose defect workaround as smooth-pipe casegen.py.
CACHED_FIELDS = ("grad(U)",)
_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_FLOAT_TOKEN = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_VECTOR_RE = re.compile(rf"\(\s*({_FLOAT_TOKEN})\s+({_FLOAT_TOKEN})\s+({_FLOAT_TOKEN})\s*\)")

UNMODELLED_COMMON: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("compressibility", "compressible flow", "incompressible solver with constant reference density",
     ("pressure_drop_pa", "mass_flow", "wall_shear", "velocity_field")),
    ("multiphase_gas", "multiphase or gas flow", "single-phase fluid; no gas, bubbles, or second phase",
     ("pressure_drop_pa", "mass_flow", "wall_shear", "velocity_field")),
    ("free_surface", "free surface", "fully filled fluid domain; no free surface is solved",
     ("pressure_drop_pa", "mass_flow", "wall_shear", "velocity_field")),
    ("wall_roughness", "wall roughness", "smooth wall treatment only; roughness inputs are deferred",
     ("pressure_drop_pa", "wall_shear", "y_plus")),
    ("transient_effects", "transient effects", "steady RANS/laminar solver; unsteadiness and vortex shedding are averaged or suppressed",
     ("pressure_drop_pa", "wall_shear", "solid_drag_force_n", "heat_transfer")),
    ("non_newtonian_rheology", "non-Newtonian rheology", "constant kinematic viscosity (Newtonian)",
     ("pressure_drop_pa", "wall_shear", "velocity_field")),
    ("radiation", "thermal radiation", "radiative transfer is not modelled",
     ("wall_heat_rate_w", "solid_heat_rate_w", "temperature_field")),
    ("conjugate_heat_transfer", "conjugate solid-region heat transfer",
     "fluid region only; solid internal conduction is not solved",
     ("solid_heat_rate_w", "wall_heat_rate_w", "temperature_field")),
)
UNMODELLED_ISOTHERMAL: tuple[str, str, str, tuple[str, ...]] = (
    "heat_transfer",
    "heat transfer",
    "isothermal simpleFoam; no energy equation or buoyancy is solved",
    ("temperature_field", "wall_heat_rate_w", "solid_heat_rate_w"),
)


def judged_complete(record: Mapping[str, Any]) -> bool:
    """Steady solvers are judged by residual convergence; a finished transient Euler run, which only finishes
    after its completion, alpha-bound and conservation checks passed, is judged by those. Callers must check
    that the run finished first: this reads only the record, not the run state (`classify_cause` passes
    outputs without state)."""
    return record.get("solver_mode") == "twoPhaseEulerFoam" or record.get("residual_converged") is True


class GenericFlowExecution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["finished", "paused", "refused"]
    reasons: tuple[str, ...] = ()
    limit: dict[str, Any] | None = None
    solver_mode: str
    settings: dict[str, Any] = {}
    setup_digest: str
    postprocess_settings: dict[str, Any] = {}
    postprocess_setup_digest: str | None = None
    postprocess_export_valid: bool | None = None
    postprocess_export_error: str | None = None
    mesh_run_id: str
    candidate_digest: str
    mesh_setup_digest: str
    patches: dict[str, str] = {}
    tool_versions: dict[str, str] = {}
    tool_runs: tuple[dict[str, Any], ...] = ()
    files: dict[str, str] = {}
    iterations: list[IterationResiduals] = []
    residual_converged: bool = False
    user_stopped_kept: bool = False
    checkpoint_paused: bool = False
    checkpoint_manifest_path: str | None = None
    checkpoint_time: str | None = None
    pause_method: str | None = None
    pause_unsupported_reason: str | None = None
    final_time: str | None = None
    velocity: dict[str, Any] | None = None
    observables: dict[str, Any] = {}
    observable_errors: tuple[str, ...] = ()
    coverage: dict[str, Any] = {}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _solver_tool_id(solver_mode: str) -> str:
    if solver_mode == "simpleFoam":
        return "openfoam_simplefoam"
    if solver_mode == "buoyantBoussinesqSimpleFoam":
        return "openfoam_buoyantboussinesqsimplefoam"
    raise ValueError(f"unsupported solver_mode {solver_mode!r}")


def _turbulence_fields(values: Mapping[str, Any]) -> tuple[str, ...]:
    if values["simulationType"] == "laminar":
        return ()
    return ("k", "omega") if values["RASModel"] == "kOmegaSST" else ("k", "epsilon")


def resolve_patch_names(mesh_setup: Mapping[str, Any]) -> dict[str, str]:
    """Extract and validate the user-chosen OpenFOAM patch names from a Spec 478 mesh setup.

    Four roles with an internal solid; three when ``solid_id`` and ``solid_wall`` are both null.
    """
    mapping = mesh_setup.get("mapping")
    if not isinstance(mapping, Mapping):
        raise ValueError("mesh_setup lacks mapping")
    if "solid_id" not in mapping or "solid_wall" not in mapping:
        raise ValueError("mesh_setup mapping lacks solid_id or solid_wall (null when there is no internal body)")
    if (mapping["solid_id"] is None) != (mapping["solid_wall"] is None):
        raise ValueError("mesh_setup mapping solid_id and solid_wall must both be set or both be null")
    roles = ENCLOSURE_ONLY_ROLES if mapping["solid_id"] is None else PATCH_ROLES
    patches: dict[str, str] = {}
    for role in roles:
        entry = mapping.get(role)
        if not isinstance(entry, Mapping) or not isinstance(entry.get("name"), str):
            raise ValueError(f"mesh_setup mapping lacks patch name for role {role!r}")
        name = entry["name"]
        if not _WORD.fullmatch(name) or name == "background":
            raise ValueError(f"invalid patch name {name!r} for role {role!r}")
        patches[role] = name
    if len(set(patches.values())) != len(roles):
        raise ValueError("mapped patch names must be unique across roles")
    return patches


def verify_checked_mesh(
    mesh_run_record: Mapping[str, Any],
    mesh_setup: Mapping[str, Any],
    mesh_case_dir: Path,
    *,
    current_candidate_digest: str,
    current_mesh_setup_digest: str,
) -> tuple[dict[str, str], dict[str, Any], np.ndarray, np.ndarray, dict[str, bytes]]:
    """Fail-closed verification of a Spec 478 mesh run and its 2/polyMesh files on disk.

    Returns ``(patches, polymesh, face_centres, face_areas, verified_polymesh_bytes)`` when verified;
    raises ``ValueError`` otherwise.
    """
    if mesh_run_record.get("kind") != "mesh":
        raise ValueError("referenced run is not a Spec 478 mesh run (kind != 'mesh')")
    if mesh_run_record.get("state") != "finished":
        raise ValueError(f"mesh run is not finished (state={mesh_run_record.get('state')!r})")
    mesh_info = mesh_run_record.get("mesh")
    if not isinstance(mesh_info, Mapping) or mesh_info.get("status") != "meshed":
        raise ValueError("mesh run did not achieve mesh.status == 'meshed'")
    if mesh_run_record.get("candidate_digest") != current_candidate_digest:
        raise ValueError("mesh run candidate_digest does not match current geometry")
    if mesh_run_record.get("setup_digest") != current_mesh_setup_digest:
        raise ValueError("mesh run setup_digest does not match current mesh setup")

    setup_file_digest = mesh_run_record.get("setup_file_digest")
    if not isinstance(setup_file_digest, str) or not setup_file_digest:
        raise ValueError("mesh setup does not match mesh run setup_file_digest")
    try:
        actual_setup_file_digest = _json_digest(mesh_setup)
    except (TypeError, ValueError) as exc:
        raise ValueError("mesh setup does not match mesh run setup_file_digest") from exc
    if actual_setup_file_digest != setup_file_digest:
        raise ValueError("mesh setup does not match mesh run setup_file_digest")

    patches = resolve_patch_names(mesh_setup)
    mapping = mesh_setup.get("mapping")
    assert isinstance(mapping, Mapping)
    if mapping.get("candidate_digest") != current_candidate_digest:
        raise ValueError("mesh setup mapping candidate_digest does not match current geometry")

    recorded_sha = mesh_info.get("polymesh_sha256")
    if not isinstance(recorded_sha, Mapping):
        raise ValueError("mesh run lacks polymesh_sha256 digests")
    time_raw_dir = Path(mesh_case_dir).resolve() / str(FINAL_TIME)
    polymesh_raw_dir = time_raw_dir / "polyMesh"
    if time_raw_dir.is_symlink() or polymesh_raw_dir.is_symlink():
        raise ValueError(f"{FINAL_TIME}/polyMesh must not be a symlink")
    polymesh_dir = polymesh_raw_dir.resolve()
    if not polymesh_dir.is_dir():
        raise ValueError(f"{FINAL_TIME}/polyMesh directory is missing")
    verified_polymesh_bytes: dict[str, bytes] = {}
    for filename in POLYMESH_FILES:
        expected = recorded_sha.get(filename)
        if not isinstance(expected, str) or not expected:
            raise ValueError(f"mesh run lacks polymesh_sha256 for {filename}")
        raw_target = polymesh_dir / filename
        if raw_target.is_symlink():
            raise ValueError(f"{FINAL_TIME}/polyMesh/{filename} must not be a symlink")
        target = raw_target.resolve()
        if not target.is_relative_to(polymesh_dir) or not target.is_file():
            raise ValueError(f"{FINAL_TIME}/polyMesh/{filename} is missing")
        data = target.read_bytes()
        actual = _sha(data)
        if actual != expected:
            raise ValueError(f"{FINAL_TIME}/polyMesh/{filename} digest mismatch (mesh tampered or stale)")
        verified_polymesh_bytes[filename] = data

    try:
        with tempfile.TemporaryDirectory(prefix="jarvis_verified_polymesh_") as tmp_dir:
            tmp_poly = Path(tmp_dir)
            for filename in POLYMESH_FILES:
                (tmp_poly / filename).write_bytes(verified_polymesh_bytes[filename])
            mesh = read_polymesh(tmp_poly)
        face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
    except (MeshReadingError, OSError, ValueError) as exc:
        raise ValueError(f"{FINAL_TIME}/polyMesh could not be parsed: {exc}") from exc

    patch_bounds = mesh["patches"]
    for role, patch_name in patches.items():
        if patch_name not in patch_bounds or patch_bounds[patch_name][1] <= 0:
            raise ValueError(f"mesh boundary lacks faces for mapped {role} patch {patch_name!r}")
    if patch_bounds.get("background", (0, 0))[1] != 0:
        raise ValueError("mesh background patch must have 0 faces")
    inlet_start, inlet_count = patch_bounds[patches["inlet"]]
    inlet_area = float(np.linalg.norm(face_areas[inlet_start:inlet_start + inlet_count], axis=1).sum())
    if not math.isfinite(inlet_area) or inlet_area <= 0.0:
        raise ValueError("inlet patch has non-positive surface area")
    return patches, mesh, face_centres, face_areas, verified_polymesh_bytes


def _field(name: str, dims: str, internal: str, boundary: dict[str, dict[str, Any]],
           foam_class: str = "volScalarField") -> str:
    return render(foam_class, "0", name, {"dimensions": dims, "internalField": internal, "boundaryField": boundary})


def _inlet_turbulence(values: Mapping[str, Any], inlet_area_m2: float) -> dict[str, float]:
    if values["inlet_spec"] == "mean_velocity":
        u_ref = float(values["inlet_velocity_m_s"])
    else:
        u_ref = float(values["volumetric_flow_rate_m3_s"]) / inlet_area_m2
    k = 1.5 * (float(values["inlet_turbulence_intensity"]) * u_ref) ** 2
    ell = float(values["inlet_mixing_length_m"])
    return {
        "k": k,
        "epsilon": C_MU**0.75 * k**1.5 / ell,
        "omega": math.sqrt(k) / (C_MU**0.25 * ell),
    }


def _wall_thermal_bc(mode: str, temp_k: float, heat_flux_w_m2: float, k_fluid: float) -> dict[str, Any]:
    if mode == "adiabatic":
        return {"type": "zeroGradient"}
    if mode == "fixed_temperature":
        return {"type": "fixedValue", "value": f"uniform {fmt_scalar(temp_k)}"}
    if mode == "fixed_heat_flux":
        grad = heat_flux_w_m2 / k_fluid
        return {"type": "fixedGradient", "gradient": f"uniform {fmt_scalar(grad)}"}
    raise ValueError(f"unsupported thermal mode {mode!r}")


def _wall_alphat_bc(simulation_type: str, thermal_mode: str, prt: float) -> dict[str, Any]:
    # Spec 491: alphatJayatillekeWallFunction only on fixed_temperature walls under RAS;
    # fixedValue uniform 0 on fixed_heat_flux, adiabatic, and all walls under laminar.
    if simulation_type == "RAS" and thermal_mode == "fixed_temperature":
        return {"type": "alphatJayatillekeWallFunction", "Prt": prt, "value": "uniform 0"}
    return {"type": "fixedValue", "value": "uniform 0"}


def _generic_3d_surface_functions(
    solver_mode: str,
    sim_type: str,
    patches: Mapping[str, str],
    resolved_post: GenericFlowPostprocessAdmission,
) -> dict[str, Any]:
    """Build OpenFOAM v2412 ``generic_fields_3d_flow`` and ``generic_fields_3d_wall`` function objects."""
    if not isinstance(patches, Mapping) or set(patches) not in (set(PATCH_ROLES), set(ENCLOSURE_ONLY_ROLES)):
        raise ValueError(f"patches must map exactly {PATCH_ROLES} or {ENCLOSURE_ONLY_ROLES}")
    for role, patch_name in patches.items():
        if not isinstance(patch_name, str) or not _WORD.fullmatch(patch_name) or patch_name == "background":
            raise ValueError(f"invalid patch name {patch_name!r} for role {role!r}")
    if solver_mode not in {"simpleFoam", "buoyantBoussinesqSimpleFoam"} or not resolved_post.values["surfaces_enabled"]:
        return {}

    inlet_p = patches["inlet"]
    outlet_p = patches["outlet"]
    enc_p = patches["enclosure_wall"]
    solid_p = patches.get("solid_wall")
    wall_patches = (enc_p,) if solid_p is None else (enc_p, solid_p)
    flow_patches = (enc_p, inlet_p, outlet_p) if solid_p is None else (enc_p, solid_p, inlet_p, outlet_p)
    thermal = solver_mode == "buoyantBoussinesqSimpleFoam"
    flow_fields = ("p_rgh", "U", "T") if thermal else ("p", "U")
    flow_surfaces: list[dict[str, Any]] = [
        {patch_name: {"type": "patch", "patches": (patch_name,), "interpolate": "true"}}
        for patch_name in flow_patches
    ]
    for plane in resolved_post.values["cutting_planes"]:
        plane_name = f"plane_{plane['name']}"
        flow_surfaces.append({
            plane_name: {
                "type": "cuttingPlane",
                "planeType": "pointAndNormal",
                "interpolate": "true",
                "pointAndNormalDict": {
                    "basePoint": tuple(plane["point_m"]),
                    "normalVector": tuple(plane["normal"]),
                },
            }
        })
    wall_fields = ("wallShearStress", "yPlus") if sim_type == "RAS" else ("wallShearStress",)
    wall_surfaces: list[dict[str, Any]] = [
        {patch_name: {"type": "patch", "patches": (patch_name,), "interpolate": "true"}}
        for patch_name in wall_patches
    ]
    return {
        GENERIC_FIELDS_3D_FLOW_FUNCTION: {
            "type": "surfaces",
            "libs": ('"libsampling.so"',),
            "surfaceFormat": "vtk",
            "formatOptions": {"vtk": {"legacy": "true", "format": "ascii"}},
            "interpolationScheme": "cellPoint",
            "interpolate": "true",
            "writeControl": "writeTime",
            "fields": flow_fields,
            "surfaces": flow_surfaces,
        },
        GENERIC_FIELDS_3D_WALL_FUNCTION: {
            "type": "surfaces",
            "libs": ('"libsampling.so"',),
            "surfaceFormat": "vtk",
            "formatOptions": {"vtk": {"legacy": "true", "format": "ascii"}},
            "interpolationScheme": "cellPoint",
            "interpolate": "true",
            "writeControl": "writeTime",
            "fields": wall_fields,
            "surfaces": wall_surfaces,
        },
    }


def generic_flow_dictionaries(
    admission: GenericFlowSettingsAdmission,
    patches: Mapping[str, str],
    inlet_area_m2: float,
    *,
    stop_now: bool = False,
    postprocess: GenericFlowPostprocessAdmission | None = None,
) -> dict[str, str]:
    """Render all ``0/*``, ``constant/*``, and ``system/*`` OpenFOAM v2412 dictionaries.

    Without an internal solid ``patches`` has no ``solid_wall`` and no entry is written for it.
    """
    if set(patches) not in (set(PATCH_ROLES), set(ENCLOSURE_ONLY_ROLES)):
        raise ValueError(f"patches must map exactly {PATCH_ROLES} or {ENCLOSURE_ONLY_ROLES}")
    if not math.isfinite(inlet_area_m2) or inlet_area_m2 <= 0.0:
        raise ValueError("inlet_area_m2 must be positive and finite")

    v = admission.values
    solver_mode = v["solver_mode"]
    thermal = solver_mode == "buoyantBoussinesqSimpleFoam"
    sim_type = v["simulationType"]
    turb = _turbulence_fields(v)
    inlet_p = patches["inlet"]
    outlet_p = patches["outlet"]
    enc_p = patches["enclosure_wall"]
    solid_p = patches.get("solid_wall")  # None: no internal body

    def solid(entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """The solid-wall boundary entry, in its place after the enclosure wall; none without a body."""
        return {} if solid_p is None else {solid_p: entry}

    files: dict[str, str] = {}

    # 0/U
    if v["inlet_spec"] == "volumetric_flow_rate":
        inlet_u: dict[str, Any] = {
            "type": "flowRateInletVelocity",
            "volumetricFlowRate": f"constant {fmt_scalar(v['volumetric_flow_rate_m3_s'])}",
            "value": "uniform (0 0 0)",
        }
    else:
        inlet_u = {
            "type": "surfaceNormalFixedValue",
            "refValue": f"uniform {fmt_scalar(-float(v['inlet_velocity_m_s']))}",
        }
    files["0/U"] = _field("U", "[0 1 -1 0 0 0 0]", "uniform (0 0 0)", {
        inlet_p: inlet_u,
        outlet_p: {"type": "inletOutlet", "inletValue": "uniform (0 0 0)", "value": "uniform (0 0 0)"},
        enc_p: {"type": "noSlip"},
        **solid({"type": "noSlip"}),
        "background": {"type": "zeroGradient"},
    }, foam_class="volVectorField")

    # 0/p (and 0/p_rgh, 0/T, 0/alphat when thermal)
    p_kin = f"uniform {fmt_scalar(float(v['outlet_pressure_pa']) / float(v['rho_ref']))}"
    if thermal:
        files["0/p_rgh"] = _field("p_rgh", "[0 2 -2 0 0 0 0]", p_kin, {
            inlet_p: {"type": "fixedFluxPressure", "rho": "rhok", "value": p_kin},
            outlet_p: {"type": "fixedValue", "value": p_kin},
            enc_p: {"type": "fixedFluxPressure", "rho": "rhok", "value": p_kin},
            **solid({"type": "fixedFluxPressure", "rho": "rhok", "value": p_kin}),
            "background": {"type": "zeroGradient"},
        })
        files["0/p"] = _field("p", "[0 2 -2 0 0 0 0]", p_kin, {
            inlet_p: {"type": "calculated", "value": p_kin},
            outlet_p: {"type": "calculated", "value": p_kin},
            enc_p: {"type": "calculated", "value": p_kin},
            **solid({"type": "calculated", "value": p_kin}),
            "background": {"type": "zeroGradient"},
        })
        t_in = f"uniform {fmt_scalar(v['inlet_temperature_k'])}"
        k_fluid = float(v["rho_ref"]) * float(v["cp_j_kg_k"]) * float(v["nu"]) / float(v["Pr"])
        files["0/T"] = _field("T", "[0 0 0 1 0 0 0]", t_in, {
            inlet_p: {"type": "fixedValue", "value": t_in},
            outlet_p: {"type": "inletOutlet", "inletValue": t_in, "value": t_in},
            enc_p: _wall_thermal_bc(
                v["enclosure_wall_thermal_mode"],
                float(v["enclosure_wall_temperature_k"]),
                float(v["enclosure_wall_heat_flux_w_m2"]),
                k_fluid,
            ),
            **solid(_wall_thermal_bc(
                v["solid_wall_thermal_mode"],
                float(v["solid_wall_temperature_k"]),
                float(v["solid_wall_heat_flux_w_m2"]),
                k_fluid,
            )),
            "background": {"type": "zeroGradient"},
        })
        files["0/alphat"] = _field("alphat", "[0 2 -1 0 0 0 0]", "uniform 0", {
            inlet_p: {"type": "calculated", "value": "uniform 0"},
            outlet_p: {"type": "calculated", "value": "uniform 0"},
            enc_p: _wall_alphat_bc(sim_type, v["enclosure_wall_thermal_mode"], float(v["Prt"])),
            **solid(_wall_alphat_bc(sim_type, v["solid_wall_thermal_mode"], float(v["Prt"]))),
            "background": {"type": "calculated", "value": "uniform 0"},
        })
    else:
        files["0/p"] = _field("p", "[0 2 -2 0 0 0 0]", p_kin, {
            inlet_p: {"type": "zeroGradient"},
            outlet_p: {"type": "fixedValue", "value": p_kin},
            enc_p: {"type": "zeroGradient"},
            **solid({"type": "zeroGradient"}),
            "background": {"type": "zeroGradient"},
        })

    # Turbulence fields when RAS
    if sim_type == "RAS":
        t_inlets = _inlet_turbulence(v, inlet_area_m2)
        k_str = f"uniform {fmt_scalar(t_inlets['k'])}"
        files["0/k"] = _field("k", "[0 2 -2 0 0 0 0]", k_str, {
            inlet_p: {"type": "fixedValue", "value": k_str},
            outlet_p: {"type": "inletOutlet", "inletValue": k_str, "value": k_str},
            enc_p: {"type": "kqRWallFunction", "value": k_str},
            **solid({"type": "kqRWallFunction", "value": k_str}),
            "background": {"type": "zeroGradient"},
        })
        if v["RASModel"] == "kOmegaSST":
            w_str = f"uniform {fmt_scalar(t_inlets['omega'])}"
            files["0/omega"] = _field("omega", "[0 0 -1 0 0 0 0]", w_str, {
                inlet_p: {"type": "fixedValue", "value": w_str},
                outlet_p: {"type": "inletOutlet", "inletValue": w_str, "value": w_str},
                enc_p: {"type": "omegaWallFunction", "value": w_str},
                **solid({"type": "omegaWallFunction", "value": w_str}),
                "background": {"type": "zeroGradient"},
            })
        else:
            e_str = f"uniform {fmt_scalar(t_inlets['epsilon'])}"
            files["0/epsilon"] = _field("epsilon", "[0 2 -3 0 0 0 0]", e_str, {
                inlet_p: {"type": "fixedValue", "value": e_str},
                outlet_p: {"type": "inletOutlet", "inletValue": e_str, "value": e_str},
                enc_p: {"type": "epsilonWallFunction", "value": e_str},
                **solid({"type": "epsilonWallFunction", "value": e_str}),
                "background": {"type": "zeroGradient"},
            })
        files["0/nut"] = _field("nut", "[0 2 -1 0 0 0 0]", "uniform 0", {
            inlet_p: {"type": "calculated", "value": "uniform 0"},
            outlet_p: {"type": "calculated", "value": "uniform 0"},
            enc_p: {"type": "nutkWallFunction", "value": "uniform 0"},
            **solid({"type": "nutkWallFunction", "value": "uniform 0"}),
            "background": {"type": "calculated", "value": "uniform 0"},
        })

    # constant/*
    transport: dict[str, Any] = {"transportModel": "Newtonian", "nu": float(v["nu"])}
    if thermal:
        transport.update({
            "beta": float(v["beta"]),
            "TRef": float(v["TRef"]),
            "Pr": float(v["Pr"]),
            "Prt": float(v["Prt"]),
        })
        files["constant/g"] = render(
            "uniformDimensionedVectorField", "constant", "g",
            {"dimensions": "[0 1 -2 0 0 0 0]", "value": tuple(float(x) for x in v["gravity_m_s2"])},
        )
    files["constant/transportProperties"] = render("dictionary", "constant", "transportProperties", transport)
    turbulence: dict[str, Any] = (
        {"simulationType": "laminar"}
        if sim_type == "laminar"
        else {"simulationType": "RAS", "RAS": {"RASModel": v["RASModel"], "turbulence": "on", "printCoeffs": "on"}}
    )
    files["constant/turbulenceProperties"] = render("dictionary", "constant", "turbulenceProperties", turbulence)

    # system/fvSchemes
    div_schemes: dict[str, Any] = {
        "default": "none",
        "div(phi,U)": v["convection_scheme"],
        "div((nuEff*dev2(T(grad(U)))))": "Gauss linear",
    }
    if thermal:
        div_schemes["div(phi,T)"] = "bounded Gauss upwind"
    for field_name in turb:
        div_schemes[f"div(phi,{field_name})"] = "bounded Gauss limitedLinear 1"
    fv_schemes: dict[str, Any] = {
        "ddtSchemes": {"default": "steadyState"},
        "gradSchemes": {"default": "Gauss linear"},
        "divSchemes": div_schemes,
        "laplacianSchemes": {"default": "Gauss linear corrected"},
        "interpolationSchemes": {"default": "linear"},
        "snGradSchemes": {"default": "corrected"},
    }
    if sim_type == "RAS":
        fv_schemes["wallDist"] = {"method": "meshWave"}
    files["system/fvSchemes"] = render("dictionary", "system", "fvSchemes", fv_schemes)

    # system/fvSolution
    tol = float(v["residual_target"])
    p_name = "p_rgh" if thermal else "p"
    solvers: dict[str, Any] = {
        p_name: {
            "solver": "GAMG",
            "smoother": "DICGaussSeidel",
            "nCellsInCoarsestLevel": 50,
            "directSolveCoarsest": "true",
            "tolerance": tol * 1e-2,
            "relTol": 0.1,
        },
        '"(' + "|".join(("U", *turb)) + ')"': {
            "solver": "smoothSolver",
            "smoother": "symGaussSeidel",
            "tolerance": tol * 1e-2,
            "relTol": 0.1,
        },
    }
    equations: dict[str, Any] = {"U": float(v["relax_U"])}
    if thermal:
        solvers["T"] = {
            "solver": "smoothSolver",
            "smoother": "symGaussSeidel",
            "tolerance": tol * 1e-2,
            "relTol": 0.1,
        }
        equations["T"] = float(v["relax_T"])
    if turb:
        equations['"(' + "|".join(turb) + ')"'] = float(v["relax_turb"])
    fv_solution: dict[str, Any] = {
        "solvers": solvers,
        "SIMPLE": {"nNonOrthogonalCorrectors": int(v["nNonOrthogonalCorrectors"]), "consistent": "yes"},
        "relaxationFactors": {
            "fields": {p_name: float(v["relax_p"])},
            "equations": equations,
        },
        "cache": {name: "yes" for name in CACHED_FIELDS},
    }
    files["system/fvSolution"] = render("dictionary", "system", "fvSolution", fv_solution)

    # system/decomposeParDict when processors > 1
    if int(v["processors"]) > 1:
        files["system/decomposeParDict"] = render(
            "dictionary", "system", "decomposeParDict",
            {"numberOfSubdomains": int(v["processors"]), "method": "scotch"},
        )

    # system/controlDict with OpenFOAM v2412 incompressible functionObjects (never wallHeatFlux)
    wall_patches = (enc_p,) if solid_p is None else (enc_p, solid_p)
    functions: dict[str, Any] = {
        "inlet_flow": {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": inlet_p,
            "operation": "sum",
            "fields": ("phi",),
        },
        "outlet_flow": {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": outlet_p,
            "operation": "sum",
            "fields": ("phi",),
        },
        "inlet_pressure": {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": inlet_p,
            "operation": "areaAverage",
            "fields": (p_name,),
        },
        "outlet_pressure": {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": outlet_p,
            "operation": "areaAverage",
            "fields": (p_name,),
        },
        "wall_shear_stress": {
            "type": "wallShearStress",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "true",
            "log": "false",
            "patches": wall_patches,
        },
        "wall_y_plus": {
            "type": "yPlus",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "true",
            "log": "false",
            "patches": wall_patches,
        },
    }
    if solid_p is not None:
        functions["solid_forces"] = {
            "type": "forces",
            "libs": ('"libforces.so"',),
            "writeControl": "writeTime",
            "log": "false",
            "patches": (solid_p,),
            "rho": "rhoInf",
            "rhoInf": float(v["rho_ref"]),
            "CofR": (0.0, 0.0, 0.0),
        }
    if thermal:
        functions["inlet_temperature"] = {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": inlet_p,
            "operation": "weightedAverage",
            "weightField": "phi",
            "fields": ("T",),
        }
        functions["outlet_temperature"] = {
            "type": "surfaceFieldValue",
            "libs": ('"libfieldFunctionObjects.so"',),
            "writeControl": "writeTime",
            "writeFields": "false",
            "log": "false",
            "regionType": "patch",
            "name": outlet_p,
            "operation": "weightedAverage",
            "weightField": "phi",
            "fields": ("T",),
        }
        functions["grad_T"] = {
            "type": "grad",
            "libs": ('"libfieldFunctionObjects.so"',),
            "field": "T",
            "writeControl": "writeTime",
            "log": "false",
        }

    resolved_post = (
        admit_generic_flow_postprocess_settings(None, None, reserved_patch_names=patches.values())
        if postprocess is None
        else postprocess
    )
    functions.update(_generic_3d_surface_functions(solver_mode, sim_type, patches, resolved_post))

    control = {
        "application": solver_mode,
        "startFrom": "startTime",
        "startTime": 0,
        "stopAt": "writeNow" if stop_now else "endTime",
        "endTime": int(v["endTime"]),
        "deltaT": 1,
        "writeControl": "timeStep",
        "writeInterval": int(v["writeInterval"]),
        "purgeWrite": 1,
        "writeFormat": "ascii",
        "writePrecision": 12,
        "writeCompression": "off",
        "timeFormat": "general",
        "timePrecision": 8,
        "runTimeModifiable": "true",
        "functions": functions,
    }
    files["system/controlDict"] = render("dictionary", "system", "controlDict", control)
    return dict(sorted(files.items()))


# --- OpenFOAM ASCII field & postProcessing parsers ---------------------------------------------------------------

def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.DOTALL)


def _find_matching_brace(text: str, open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        if text[idx] == "{":
            depth += 1
        elif text[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise ValueError("unclosed '{' in OpenFOAM dictionary")


def _parse_field_value(raw: str, vector: bool) -> tuple[str, Any]:
    stripped = raw.strip()
    if stripped.startswith("uniform"):
        rest = stripped.removeprefix("uniform").strip()
        if vector:
            match = _VECTOR_RE.fullmatch(rest)
            if match is None:
                raise ValueError(f"invalid uniform vector value: {rest!r}")
            return "uniform", np.array([float(match.group(i)) for i in (1, 2, 3)], dtype=float)
        val = float(rest)
        if not math.isfinite(val):
            raise ValueError(f"non-finite scalar value: {rest!r}")
        return "uniform", val
    match = re.match(r"^nonuniform\s+List<(scalar|vector)>\s+(\d+)\s*\((.*)\)\s*$", stripped, flags=re.DOTALL)
    if match is None:
        raise ValueError(f"unsupported field value expression: {stripped[:80]!r}")
    kind, count, body = match.group(1), int(match.group(2)), match.group(3)
    if (kind == "vector") != vector:
        raise ValueError(f"field List<{kind}> does not match expected vector={vector}")
    if count == 0:
        return "nonuniform", np.empty((0, 3) if vector else (0,), dtype=float)
    if vector:
        items = _VECTOR_RE.findall(body)
        if len(items) != count:
            raise ValueError(f"expected {count} vectors, found {len(items)}")
        arr = np.array([[float(x), float(y), float(z)] for x, y, z in items], dtype=float)
    else:
        tokens = body.split()
        if len(tokens) != count:
            raise ValueError(f"expected {count} scalars, found {len(tokens)}")
        arr = np.array([float(tok) for tok in tokens], dtype=float)
    if not np.isfinite(arr).all():
        raise ValueError("field list contains non-finite values")
    return "nonuniform", arr


def _split_top_statements(block: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    idx, n = 0, len(block)
    while idx < n:
        while idx < n and block[idx].isspace():
            idx += 1
        if idx >= n:
            break
        key_start = idx
        while idx < n and not block[idx].isspace() and block[idx] not in "{};":
            idx += 1
        key = block[key_start:idx]
        while idx < n and block[idx].isspace():
            idx += 1
        if idx >= n or not key:
            break
        if block[idx] == "{":
            end = _find_matching_brace(block, idx)
            entries[key] = block[idx + 1:end]
            idx = end + 1
        else:
            semi = block.find(";", idx)
            if semi < 0:
                break
            entries[key] = block[idx:semi].strip()
            idx = semi + 1
    return entries


def parse_foam_field(text: str, *, vector: bool = False) -> dict[str, Any]:
    """Parse an ASCII OpenFOAM ``volScalarField`` or ``volVectorField``."""
    clean = _strip_comments(text)
    if "FoamFile" in clean:
        foam_idx = clean.index("FoamFile")
        brace = clean.index("{", foam_idx)
        clean = clean[_find_matching_brace(clean, brace) + 1:]
    top = _split_top_statements(clean)
    internal = _parse_field_value(top["internalField"], vector=vector) if "internalField" in top else None
    patches: dict[str, dict[str, Any]] = {}
    if "boundaryField" in top:
        for patch_name, body in _split_top_statements(top["boundaryField"]).items():
            items = _split_top_statements(body)
            parsed: dict[str, Any] = {"type": items.get("type", "")}
            if "value" in items:
                parsed["value"] = _parse_field_value(items["value"], vector=vector)
            if "gradient" in items:
                parsed["gradient"] = _parse_field_value(items["gradient"], vector=vector)
            patches[patch_name] = parsed
    return {"internalField": internal, "boundaryField": patches}


def _patch_values_array(entry: Mapping[str, Any], key: str, count: int) -> np.ndarray | None:
    if key not in entry:
        return None
    kind, val = entry[key]
    if kind == "uniform":
        return np.full(count, float(val), dtype=float)
    arr = np.asarray(val, dtype=float)
    if len(arr) != count:
        raise ValueError(f"patch {key} length {len(arr)} != {count} faces")
    return arr


def _patch_vectors_array(entry: Mapping[str, Any], key: str, count: int) -> np.ndarray | None:
    if key not in entry:
        return None
    kind, val = entry[key]
    if kind == "uniform":
        return np.broadcast_to(np.asarray(val, dtype=float), (count, 3)).copy()
    arr = np.asarray(val, dtype=float)
    if arr.shape != (count, 3):
        raise ValueError(f"patch {key} shape {arr.shape} != ({count}, 3)")
    return arr


def compute_incompressible_heat_flux(
    polymesh_dir: Path,
    t_field_path: Path,
    alphat_field_path: Path,
    patch_names: Mapping[str, str],
    *,
    rho_ref: float,
    cp_j_kg_k: float,
    nu: float,
    pr: float,
    grad_t_path: Path | None = None,
) -> dict[str, float]:
    """Integrate ``Q_patch = sum(rho_ref * cp * (nu/Pr + alphat_f) * (grad_T_f dot S_f))`` over wall patches."""
    mesh = read_polymesh(polymesh_dir)
    face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
    cell_centres, _ = cell_geometry(mesh, face_centres, face_areas)
    n_cells = len(cell_centres)

    t_data = parse_foam_field(t_field_path.read_text(encoding="utf-8"), vector=False)
    alphat_data = parse_foam_field(alphat_field_path.read_text(encoding="utf-8"), vector=False)
    grad_t_data = (
        parse_foam_field(grad_t_path.read_text(encoding="utf-8"), vector=True)
        if grad_t_path is not None and grad_t_path.is_file()
        else None
    )

    t_internal: np.ndarray | None = None
    if t_data["internalField"] is not None:
        kind, val = t_data["internalField"]
        t_internal = np.full(n_cells, float(val), dtype=float) if kind == "uniform" else np.asarray(val, dtype=float)
        if len(t_internal) != n_cells:
            raise ValueError(f"T internalField length {len(t_internal)} != {n_cells} cells")

    alphat_internal: np.ndarray | None = None
    if alphat_data["internalField"] is not None:
        kind, val = alphat_data["internalField"]
        alphat_internal = np.full(n_cells, float(val), dtype=float) if kind == "uniform" else np.asarray(val, dtype=float)
        if len(alphat_internal) != n_cells:
            raise ValueError(f"alphat internalField length {len(alphat_internal)} != {n_cells} cells")

    grad_t_internal: np.ndarray | None = None
    if grad_t_data is not None and grad_t_data["internalField"] is not None:
        kind, val = grad_t_data["internalField"]
        grad_t_internal = (
            np.broadcast_to(np.asarray(val, dtype=float), (n_cells, 3)).copy()
            if kind == "uniform"
            else np.asarray(val, dtype=float)
        )
        if grad_t_internal.shape != (n_cells, 3):
            raise ValueError(f"grad(T) internalField shape {grad_t_internal.shape} != ({n_cells}, 3)")

    alpha_laminar = float(nu) / float(pr)
    owner = mesh["owner"]
    results: dict[str, float] = {}

    for role, patch_name in patch_names.items():
        start, count = mesh["patches"][patch_name]
        if count == 0:
            results[role] = 0.0
            continue
        owners = owner[start:start + count]
        fc = face_centres[start:start + count]
        sf = face_areas[start:start + count]
        mag_sf = np.linalg.norm(sf, axis=1)

        alphat_entry = alphat_data["boundaryField"].get(patch_name, {})
        alphat_f = _patch_values_array(alphat_entry, "value", count)
        if alphat_f is None:
            if alphat_internal is not None:
                alphat_f = alphat_internal[owners]
            else:
                raise ValueError(f"alphat patch {patch_name!r} has no value")

        grad_t_boundary = (
            _patch_vectors_array(grad_t_data["boundaryField"].get(patch_name, {}), "value", count)
            if grad_t_data is not None
            else None
        )
        t_entry = t_data["boundaryField"].get(patch_name, {})
        bc_type = t_entry.get("type", "")
        if bc_type == "zeroGradient":
            grad_dot_s = np.zeros(count, dtype=float)
        elif bc_type == "fixedGradient":
            grad_vals = _patch_values_array(t_entry, "gradient", count)
            if grad_vals is None:
                raise ValueError(f"T fixedGradient patch {patch_name!r} lacks gradient")
            grad_dot_s = grad_vals * mag_sf
        elif bc_type == "fixedValue":
            t_face = _patch_values_array(t_entry, "value", count)
            if t_face is not None and t_internal is not None and grad_t_internal is not None:
                d_vec = fc - cell_centres[owners]
                d_dot_sf = np.einsum("ij,ij->i", d_vec, sf)
                non_deg = d_dot_sf > 1e-30
                safe_d_dot_sf = np.where(non_deg, d_dot_sf, 1.0)
                delta_coeff = np.where(non_deg, (mag_sf ** 2) / safe_d_dot_sf, 0.0)
                k_vec = sf - delta_coeff[:, None] * d_vec
                corrected_flux = (
                    (t_face - t_internal[owners]) * delta_coeff
                    + np.einsum("ij,ij->i", k_vec, grad_t_internal[owners])
                )
                degenerate_flux = np.einsum("ij,ij->i", grad_t_internal[owners], sf)
                grad_dot_s = np.where(non_deg, corrected_flux, degenerate_flux)
            elif grad_t_boundary is not None:
                grad_dot_s = np.einsum("ij,ij->i", grad_t_boundary, sf)
            elif grad_t_internal is not None:
                grad_dot_s = np.einsum("ij,ij->i", grad_t_internal[owners], sf)
            elif t_face is not None and t_internal is not None:
                d_vec = fc - cell_centres[owners]
                d_perp = np.einsum("ij,ij->i", d_vec, sf) / np.maximum(mag_sf, 1e-30)
                fallback = np.maximum(np.linalg.norm(d_vec, axis=1), 1e-30)
                d_eff = np.where(d_perp > 1e-30, d_perp, fallback)
                grad_dot_s = ((t_face - t_internal[owners]) / d_eff) * mag_sf
            else:
                raise ValueError(f"T fixedValue patch {patch_name!r} lacks T internalField/value and grad(T)")
        elif grad_t_boundary is not None:
            grad_dot_s = np.einsum("ij,ij->i", grad_t_boundary, sf)
        elif grad_t_internal is not None:
            grad_dot_s = np.einsum("ij,ij->i", grad_t_internal[owners], sf)
        else:
            raise ValueError(f"T patch {patch_name!r} BC {bc_type!r} cannot be integrated without grad(T)")

        q_faces = float(rho_ref) * float(cp_j_kg_k) * (alpha_laminar + alphat_f) * grad_dot_s
        results[role] = float(np.sum(q_faces))
    return results


def _latest_time_dir(base: Path, *, allow_zero: bool = False) -> Path | None:
    if not base.is_dir():
        return None
    candidates: list[tuple[float, Path]] = []
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        try:
            value = float(entry.name)
        except ValueError:
            continue
        if math.isfinite(value) and (allow_zero or value > 0.0):
            candidates.append((value, entry))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _find_time_matching_rows(base_dir: Path, filename: str, expected_time: float) -> list[str]:
    if not base_dir.is_dir():
        raise FileNotFoundError(f"{base_dir.name} has no time directory")
    time_dirs: list[tuple[float, Path]] = []
    for entry in base_dir.iterdir():
        if not entry.is_dir():
            continue
        try:
            value = float(entry.name)
        except ValueError:
            continue
        if math.isfinite(value):
            time_dirs.append((value, entry))
    if not time_dirs:
        raise FileNotFoundError(f"{base_dir.name} has no time directory")
    time_dirs.sort(key=lambda item: item[0], reverse=True)
    saw_file = False
    for _t_dir, time_dir in time_dirs:
        dat = time_dir / filename
        if not dat.is_file():
            continue
        saw_file = True
        matched: list[str] = []
        for raw_line in dat.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.lstrip().startswith("#"):
                continue
            parts = line.split()
            try:
                row_time = float(parts[0])
            except ValueError:
                continue
            if math.isfinite(row_time) and math.isclose(row_time, expected_time, rel_tol=1e-6, abs_tol=1e-9):
                matched.append(line)
        if matched:
            return matched
    if not saw_file:
        raise FileNotFoundError(f"missing {filename} under {base_dir.name}")
    raise ValueError(f"{filename} has no row matching final_time {expected_time:g}")


def _read_surface_field_value(case_dir: Path, func_name: str, expected_time: float) -> float:
    base_dir = case_dir / "postProcessing" / func_name
    rows = _find_time_matching_rows(base_dir, "surfaceFieldValue.dat", expected_time)
    parts = rows[-1].split()
    if len(parts) < 2:
        raise ValueError("malformed surfaceFieldValue row in surfaceFieldValue.dat")
    value = float(parts[1])
    if not math.isfinite(value):
        raise ValueError("non-finite surfaceFieldValue in surfaceFieldValue.dat")
    return value


def _read_forces(case_dir: Path, expected_time: float) -> tuple[list[float], list[float], list[float]]:
    base_dir = case_dir / "postProcessing" / "solid_forces"
    if not base_dir.is_dir():
        raise FileNotFoundError("postProcessing/solid_forces has no time directory")
    last_value_error: ValueError | None = None
    last_missing: FileNotFoundError | None = None
    for filename in ("force.dat", "forces.dat"):
        try:
            rows = _find_time_matching_rows(base_dir, filename, expected_time)
        except FileNotFoundError as exc:
            last_missing = exc
            continue
        except ValueError as exc:
            last_value_error = exc
            continue
        line = rows[-1]
        vectors = [[float(x), float(y), float(z)] for x, y, z in _VECTOR_RE.findall(line)]
        if filename == "force.dat" and len(vectors) >= 3:
            total, pressure, viscous = vectors[0], vectors[1], vectors[2]
        elif len(vectors) >= 2:
            pressure, viscous = vectors[0], vectors[1]
            total = [pressure[i] + viscous[i] for i in range(3)]
        else:
            # OpenFOAM v2412 force.dat writes whitespace-separated scalars without parentheses:
            # Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y viscous_z
            tokens = line.split()
            if filename == "force.dat" and len(tokens) >= 10:
                nums = [float(tok) for tok in tokens[1:10]]
                total, pressure, viscous = nums[0:3], nums[3:6], nums[6:9]
            else:
                raise ValueError(f"malformed force row in {filename}")
        if not all(math.isfinite(val) for vec in (total, pressure, viscous) for val in vec):
            raise ValueError(f"non-finite force values in {filename}")
        return total, pressure, viscous
    if last_value_error is not None:
        raise last_value_error
    if last_missing is not None:
        raise last_missing
    raise FileNotFoundError("missing force.dat/forces.dat under postProcessing/solid_forces")


def _read_wall_shear_pa(
    case_dir: Path, final_dir: Path | None, mesh: Mapping[str, Any], wall_patches: tuple[str, ...],
    rho_ref: float, expected_time: float,
) -> float:
    if final_dir is not None and (final_dir / "wallShearStress").is_file():
        field = parse_foam_field((final_dir / "wallShearStress").read_text(encoding="utf-8"), vector=True)
        max_kin = 0.0
        found = False
        for patch_name in wall_patches:
            _, count = mesh["patches"][patch_name]
            if count == 0:
                continue
            vecs = _patch_vectors_array(field["boundaryField"].get(patch_name, {}), "value", count)
            if vecs is not None and len(vecs) > 0:
                max_kin = max(max_kin, float(np.linalg.norm(vecs, axis=1).max()))
                found = True
        if found:
            return max_kin * rho_ref

    rows = _find_time_matching_rows(case_dir / "postProcessing" / "wall_shear_stress", "wallShearStress.dat", expected_time)
    by_patch: dict[str, float] = {}
    for line in rows:
        dat_vecs = _VECTOR_RE.findall(line)
        prefix = _VECTOR_RE.sub("", line).split()
        if len(prefix) >= 2 and dat_vecs:
            patch_name = prefix[1]
            if patch_name in wall_patches:
                by_patch[patch_name] = max(math.hypot(float(x), float(y), float(z)) for x, y, z in dat_vecs)
    if not by_patch:
        raise ValueError("wallShearStress.dat has no wall patch rows")
    return max(by_patch.values()) * rho_ref


def _read_mean_y_plus(
    case_dir: Path, final_dir: Path | None, mesh: Mapping[str, Any], wall_patches: tuple[str, ...],
    expected_time: float,
) -> float:
    if final_dir is not None and (final_dir / "yPlus").is_file():
        field = parse_foam_field((final_dir / "yPlus").read_text(encoding="utf-8"), vector=False)
        weighted_sum = 0.0
        total_faces = 0
        for patch_name in wall_patches:
            _, count = mesh["patches"][patch_name]
            if count == 0:
                continue
            vals = _patch_values_array(field["boundaryField"].get(patch_name, {}), "value", count)
            if vals is not None and len(vals) > 0:
                weighted_sum += float(np.sum(vals))
                total_faces += len(vals)
        if total_faces > 0:
            return weighted_sum / total_faces

    rows = _find_time_matching_rows(case_dir / "postProcessing" / "wall_y_plus", "yPlus.dat", expected_time)
    by_patch: dict[str, float] = {}
    for line in rows:
        parts = line.split()
        if len(parts) >= 5 and parts[1] in wall_patches:
            avg = float(parts[4])
            if not math.isfinite(avg):
                raise ValueError("non-finite yPlus average")
            by_patch[parts[1]] = avg
    if not by_patch:
        raise ValueError("yPlus.dat has no wall patch rows")
    weighted_sum = sum(avg * mesh["patches"][p][1] for p, avg in by_patch.items())
    total_faces = sum(mesh["patches"][p][1] for p in by_patch)
    return weighted_sum / total_faces if total_faces > 0 else sum(by_patch.values()) / len(by_patch)


def parse_generic_flow_observables(
    case_dir: Path,
    admission: GenericFlowSettingsAdmission,
    patches: Mapping[str, str],
    mesh: Mapping[str, Any],
    *,
    face_areas: np.ndarray | None = None,
) -> tuple[str | None, dict[str, Any], tuple[str, ...]]:
    """Parse final-time observables with kinematic-to-Pa scaling and incompressible heat flux.

    Without an internal body (no ``solid_wall`` patch) the ``solid_*`` observables are absent,
    not zero: they do not apply.
    """
    v = admission.values
    internal_body = "solid_wall" in patches
    solver_mode = v["solver_mode"]
    thermal = solver_mode == "buoyantBoussinesqSimpleFoam"
    rho_ref = float(v["rho_ref"])
    cp = float(v["cp_j_kg_k"])
    nu = float(v["nu"])
    pr = float(v["Pr"])

    final_dir = _latest_time_dir(case_dir, allow_zero=False)
    final_time = final_dir.name if final_dir is not None else None
    expected_time: float | None = float(final_time) if final_time is not None else None
    errors: list[str] = []

    obs: dict[str, Any] = {
        "pressure_drop_kind": "piezometric_delta_p_rgh" if thermal else "static_delta_p",
        "pressure_drop_label": (
            "Piezometric driving pressure drop Δp_rgh (Pa)" if thermal else "Static pressure drop Δp (Pa)"
        ),
        "pressure_drop_pa": None,
        "inlet_pressure_pa": None,
        "outlet_pressure_pa": None,
        "mass_flow_in_kg_s": None,
        "mass_flow_out_kg_s": None,
        "mass_imbalance_rel": None,
        "solid_drag_force_n": None,
        "solid_total_force_mag_n": None,
        "solid_drag_basis": None,
        "solid_force_vector_n": None,
        "solid_pressure_force_vector_n": None,
        "solid_viscous_force_vector_n": None,
        "max_wall_shear_pa": None,
        "mean_y_plus": None,
    }
    if thermal:
        obs.update({
            "inlet_temp_k": None,
            "outlet_temp_k": None,
            "wall_heat_rate_w": None,
            "solid_heat_rate_w": None,
            "energy_imbalance_rel": None,
        })
    if not internal_body:
        obs = {key: value for key, value in obs.items() if not key.startswith("solid_")}

    if expected_time is None:
        errors.append("no final time directory written")
        return final_time, obs, tuple(errors)

    if face_areas is None and "points" in mesh and "faces" in mesh:
        _, face_areas = face_geometry(mesh["points"], mesh["faces"])

    try:
        phi_in = _read_surface_field_value(case_dir, "inlet_flow", expected_time)
        phi_out = _read_surface_field_value(case_dir, "outlet_flow", expected_time)
        m_in = -phi_in * rho_ref
        m_out = phi_out * rho_ref
        obs["mass_flow_in_kg_s"] = m_in
        obs["mass_flow_out_kg_s"] = m_out
        obs["mass_imbalance_rel"] = abs(phi_in + phi_out) / max(abs(phi_in), 1e-15)
    except (OSError, ValueError) as exc:
        errors.append(f"mass_flow: {exc}")

    try:
        p_in_kin = _read_surface_field_value(case_dir, "inlet_pressure", expected_time)
        p_out_kin = _read_surface_field_value(case_dir, "outlet_pressure", expected_time)
        obs["inlet_pressure_pa"] = p_in_kin * rho_ref
        obs["outlet_pressure_pa"] = p_out_kin * rho_ref
        obs["pressure_drop_pa"] = (p_in_kin - p_out_kin) * rho_ref
    except (OSError, ValueError) as exc:
        errors.append(f"pressure_drop: {exc}")

    if internal_body:  # no forces function object exists without an internal body
        try:
            total_f, press_f, visc_f = _read_forces(case_dir, expected_time)
            obs["solid_force_vector_n"] = total_f
            obs["solid_pressure_force_vector_n"] = press_f
            obs["solid_viscous_force_vector_n"] = visc_f
            total_mag = math.sqrt(sum(c * c for c in total_f))
            obs["solid_total_force_mag_n"] = total_mag
            inlet_patch = patches.get("inlet")
            inlet_bounds = mesh.get("patches", {}).get(inlet_patch) if inlet_patch is not None else None
            if face_areas is not None and inlet_bounds is not None and inlet_bounds[1] > 0:
                inlet_start, inlet_count = inlet_bounds
                inlet_s = face_areas[inlet_start:inlet_start + inlet_count].sum(axis=0)
                inflow = -inlet_s
                inflow_norm = float(np.linalg.norm(inflow))
                if math.isfinite(inflow_norm) and inflow_norm > 1e-15:
                    flow_dir = inflow / inflow_norm
                    obs["solid_drag_force_n"] = float(sum(total_f[i] * float(flow_dir[i]) for i in range(3)))
                    obs["solid_drag_basis"] = "inlet_normal_projection"
                else:
                    obs["solid_drag_force_n"] = total_mag
                    obs["solid_drag_basis"] = "total_force_magnitude"
            else:
                obs["solid_drag_force_n"] = total_mag
                obs["solid_drag_basis"] = "total_force_magnitude"
        except (OSError, ValueError) as exc:
            errors.append(f"solid_forces: {exc}")

    wall_roles = ("enclosure_wall", "solid_wall") if internal_body else ("enclosure_wall",)
    wall_patches = tuple(patches[role] for role in wall_roles)
    try:
        obs["max_wall_shear_pa"] = _read_wall_shear_pa(case_dir, final_dir, mesh, wall_patches, rho_ref, expected_time)
    except (OSError, ValueError) as exc:
        errors.append(f"wall_shear_stress: {exc}")

    try:
        obs["mean_y_plus"] = _read_mean_y_plus(case_dir, final_dir, mesh, wall_patches, expected_time)
    except (OSError, ValueError) as exc:
        errors.append(f"y_plus: {exc}")

    if thermal:
        try:
            obs["inlet_temp_k"] = _read_surface_field_value(case_dir, "inlet_temperature", expected_time)
            obs["outlet_temp_k"] = _read_surface_field_value(case_dir, "outlet_temperature", expected_time)
        except (OSError, ValueError) as exc:
            errors.append(f"temperature_probes: {exc}")

        if final_dir is None:
            errors.append("heat_flux: no final time directory written")
        else:
            t_path = final_dir / "T"
            alphat_path = final_dir / "alphat"
            grad_t_path = final_dir / "grad(T)"
            if not t_path.is_file() or not alphat_path.is_file():
                errors.append(f"heat_flux: missing {final_dir.name}/T or {final_dir.name}/alphat")
            else:
                try:
                    q_by_role = compute_incompressible_heat_flux(
                        case_dir / "constant" / "polyMesh",
                        t_path,
                        alphat_path,
                        {role: patches[role] for role in wall_roles},
                        rho_ref=rho_ref,
                        cp_j_kg_k=cp,
                        nu=nu,
                        pr=pr,
                        grad_t_path=grad_t_path,
                    )
                    obs["wall_heat_rate_w"] = q_by_role["enclosure_wall"]
                    if internal_body:
                        obs["solid_heat_rate_w"] = q_by_role["solid_wall"]
                except (MeshReadingError, OSError, ValueError) as exc:
                    errors.append(f"heat_flux: {exc}")

        solid_q = obs["solid_heat_rate_w"] if internal_body else 0.0
        if (
            obs["mass_flow_in_kg_s"] is not None
            and obs["inlet_temp_k"] is not None
            and obs["outlet_temp_k"] is not None
            and obs["wall_heat_rate_w"] is not None
            and solid_q is not None
        ):
            q_total = float(obs["wall_heat_rate_w"]) + float(solid_q)
            q_fluid = float(obs["mass_flow_in_kg_s"]) * cp * (float(obs["outlet_temp_k"]) - float(obs["inlet_temp_k"]))
            obs["energy_imbalance_rel"] = abs(q_fluid - q_total) / max(abs(q_total), 1e-9)

    return final_time, obs, tuple(errors)


def _coverage_entry(
    entry_id: str, category: str, label: str, state: str, status: str, detail: str, source: str,
    affected: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": entry_id,
        "category": category,
        "label": label,
        "state": state,
        "status": status,
        "detail": detail,
        "source": source,
        "affected_outputs": list(affected),
    }


def generic_flow_coverage(
    *,
    mesh_run_id: str,
    mesh_run_record: Mapping[str, Any],
    mesh_setup: Mapping[str, Any],
    admission: GenericFlowSettingsAdmission,
    patches: Mapping[str, str],
) -> dict[str, Any]:
    """Emit a Spec 470 physical coverage manifest for a generic flow/thermal run."""
    v = admission.values
    solver_mode = v["solver_mode"]
    thermal = solver_mode == "buoyantBoussinesqSimpleFoam"
    sim_type = v["simulationType"]
    regime = "laminar" if sim_type == "laminar" else f"turbulent RANS ({v['RASModel']})"
    mesh_info = mesh_run_record.get("mesh") or {}
    cells = mesh_info.get("cells")
    mapping = mesh_setup.get("mapping") or {}
    solid_id = mapping["solid_id"]  # null without an internal body; never defaulted
    internal_body = solid_id is not None
    enclosure_id = mapping.get("enclosure_id", "enclosure")
    roles = PATCH_ROLES if internal_body else ENCLOSURE_ONLY_ROLES
    body_text = f"around enclosed internal solid {solid_id}" if internal_body else "with no internal body"
    flow_text = "flow with internal body" if internal_body else "flow with no internal body"
    walls_text = (f"enclosure_wall={v['enclosure_wall_thermal_mode']}, solid_wall={v['solid_wall_thermal_mode']}"
                  if internal_body else f"enclosure_wall={v['enclosure_wall_thermal_mode']}")

    entries: list[dict[str, Any]] = [
        _coverage_entry(
            "solved_domain", "solved_domain", "solved domain", "known", "covered",
            f"checked Spec 478 surface-conforming fluid mesh {mesh_run_id} ({cells or 'unknown'} cells) "
            f"for enclosure {enclosure_id} {body_text} "
            f"(patches: {', '.join(patches[r] for r in roles)})",
            f"mesh_run_id {mesh_run_id}; candidate_digest {mesh_run_record.get('candidate_digest')}",
        ),
        _coverage_entry(
            "modelled_physics", "modelled_physics", "modelled physics", "known", "covered",
            (
                f"single-phase, steady, incompressible, {regime} {flow_text} and Boussinesq heat transfer "
                f"({walls_text})"
                if thermal else
                f"single-phase, steady, incompressible, isothermal {regime} {flow_text}"
            ),
            f"generic_flow_settings {admission.setup_digest}; solver {solver_mode}",
        ),
    ]

    unmodelled = list(UNMODELLED_COMMON)
    if not thermal:
        unmodelled.append(UNMODELLED_ISOTHERMAL)
    for effect, label, detail, outputs in unmodelled:
        if not internal_body:  # the solid_* outputs do not exist without an internal body
            outputs = tuple(name for name in outputs if not name.startswith("solid_"))
        entries.append(_coverage_entry(
            f"unmodelled.{effect}", "unmodelled_physics", label, "known", "skipped",
            detail, f"generic_flow_settings v1; solver {solver_mode}", outputs,
        ))

    entries.append(_coverage_entry(
        "wider_component", "wider_component", "wider component", "unknown", "missing",
        "only the mapped fluid enclosure and enclosed solid boundary are solved; unmapped bodies and upstream/downstream piping are excluded"
        if internal_body else
        "only the mapped fluid enclosure is solved, with no internal body; upstream/downstream piping is excluded",
        f"candidate_digest {mesh_run_record.get('candidate_digest')}",
    ))
    entries.append(_coverage_entry(
        "required_inputs", "required_inputs", "required inputs", "known", "none",
        "all native solver, fluid, boundary, numeric, and run-limit inputs validated against generic_flow_settings",
        f"setup_digest {admission.setup_digest}",
    ))
    validity_detail = (
        f"steady {regime}; Boussinesq approximation assumes small density variations around TRef={v['TRef']} K"
        if thermal else f"steady isothermal {regime} incompressible flow"
    )
    entries.append(_coverage_entry(
        "validity_range", "validity_range", "solver regime and modelling assumptions", "known", "covered",
        validity_detail, f"generic_flow_settings; solver {solver_mode}",
    ))

    domain: dict[str, Any] = {
        "kind": "checked_spec_478_mesh",
        "mesh_run_id": mesh_run_id,
        "enclosure_id": enclosure_id,
        "solid_id": solid_id,
        "cells": cells,
        "patches": dict(patches),
    }
    if not internal_body:  # only the enclosure-only coverage gains keys; two-solid coverage is unchanged
        domain["internal_body"] = False
        domain["statement"] = "no internal body: the fluid is the enclosure interior"
    return {
        "state": "known",
        "reason": None,
        "basis": "verified",
        "scope": {
            "domain": domain,
            "physics": {
                "phase": "single_phase",
                "time": "steady",
                "compressibility": "incompressible",
                "solver_mode": solver_mode,
                "simulationType": sim_type,
                "RASModel": v["RASModel"] if sim_type == "RAS" else None,
                "heat_transfer": thermal,
                "boussinesq": thermal,
            },
        },
        "entries": entries,
    }


def _ask_safe_stop(
    admission: GenericFlowSettingsAdmission,
    patches: Mapping[str, str],
    inlet_area_m2: float,
    case_dir: Path,
    postprocess: GenericFlowPostprocessAdmission | None = None,
) -> bool:
    """Ask OpenFOAM to write fields and stop cleanly between iterations.

    OpenFOAM ignores a controlDict whose mtime is within ``fileModificationSkew`` (10 s) of the
    last read, so the rewrite is dated +3600 s forward and atomically swapped in. Returns True if
    the rewrite succeeded, False otherwise.
    """
    path = case_dir / "system" / "controlDict"
    rewrite = path.with_suffix(".stop")
    try:
        stop_dict = generic_flow_dictionaries(
            admission, patches, inlet_area_m2, stop_now=True, postprocess=postprocess
        )["system/controlDict"]
        rewrite.write_text(stop_dict, encoding="utf-8")
        later = path.stat().st_mtime + 3600
        os.utime(rewrite, (later, later))
        os.replace(rewrite, path)
        return True
    except OSError:
        rewrite.unlink(missing_ok=True)
        return False


def _clean_generic_3d_surface_outputs(case_dir: Path) -> None:
    """Remove only the two managed exports, refusing links and failed cleanup."""
    post_root = case_dir / "postProcessing"
    if post_root.is_symlink():
        raise OSError("postProcessing is a symlink")
    try:
        post_fd = os.open(post_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        for func_name in (GENERIC_FIELDS_3D_FLOW_FUNCTION, GENERIC_FIELDS_3D_WALL_FUNCTION):
            try:
                mode = os.stat(func_name, dir_fd=post_fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(mode):
                raise OSError(f"postProcessing/{func_name} is not a real directory")
            shutil.rmtree(func_name, dir_fd=post_fd)
    finally:
        os.close(post_fd)


def execute_generic_flow(
    admission: GenericFlowSettingsAdmission,
    *,
    mesh_run_id: str,
    mesh_run_record: Mapping[str, Any],
    mesh_setup: Mapping[str, Any],
    mesh_case_dir: Path,
    case_dir: Path,
    current_candidate_digest: str,
    current_mesh_setup_digest: str,
    expected_setup_digest: str | None = None,
    postprocess: GenericFlowPostprocessAdmission | None = None,
    registry_path: Path | None = None,
    cancel: Event | None = None,
    keep_last: Event | None = None,
    checkpoint_pause: Event | None = None,
    resume_from_checkpoint: bool = False,
    manifest_dir: Path | None = None,
    on_log: Callable[[str, str], None] | None = None,
    on_residual: Callable[[IterationResiduals], None] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> GenericFlowExecution:
    """Verify a Spec 478 mesh run fail-closed, generate the OpenFOAM case, execute the solver, and parse results."""
    if admission.values["solver_mode"] == "twoPhaseEulerFoam":
        if keep_last is not None:
            return GenericFlowExecution(
                status="refused",
                reasons=("keep_last is not supported for twoPhaseEulerFoam",),
                solver_mode="twoPhaseEulerFoam",
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=mesh_run_id,
                candidate_digest=current_candidate_digest,
                mesh_setup_digest=current_mesh_setup_digest,
            )
        if resume_from_checkpoint:
            return GenericFlowExecution(
                status="refused",
                reasons=("restart-field continuity not yet proven",),
                solver_mode="twoPhaseEulerFoam",
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=mesh_run_id,
                candidate_digest=current_candidate_digest,
                mesh_setup_digest=current_mesh_setup_digest,
                pause_unsupported_reason=CHECKPOINT_UNSUPPORTED_CODE,
            )
        from app.modules.bluecad.cfd_pipe.euler_euler_execution import execute_euler_euler

        return execute_euler_euler(
            admission, mesh_run_id=mesh_run_id, mesh_run_record=mesh_run_record,
            mesh_setup=mesh_setup, mesh_case_dir=mesh_case_dir, case_dir=case_dir,
            current_candidate_digest=current_candidate_digest,
            current_mesh_setup_digest=current_mesh_setup_digest,
            expected_setup_digest=expected_setup_digest, registry_path=registry_path,
            cancel=cancel, on_log=on_log, on_residual=on_residual, on_progress=on_progress,
        )
    case_dir = Path(case_dir).resolve()
    v = admission.values
    solver_mode = v["solver_mode"]
    processors = int(v["processors"])
    settings_payload = {"values": dict(v), "sources": dict(admission.sources)}

    def refused(*reasons: str, **extra: Any) -> GenericFlowExecution:
        return GenericFlowExecution(
            status="refused",
            reasons=reasons,
            solver_mode=solver_mode,
            settings=settings_payload,
            setup_digest=admission.setup_digest,
            mesh_run_id=mesh_run_id,
            candidate_digest=current_candidate_digest,
            mesh_setup_digest=current_mesh_setup_digest,
            **extra,
        )

    if expected_setup_digest is not None and admission.setup_digest != expected_setup_digest:
        return refused("setup_digest mismatch: settings changed since requested")
    if resume_from_checkpoint:
        if not case_dir.is_dir():
            return refused(
                "case directory is missing; cannot resume from checkpoint",
                pause_unsupported_reason="case_dir_missing",
            )
        verified_cp = verify_checkpoint_manifest(
            case_dir,
            manifest_dir=manifest_dir,
            expected_solver_mode=solver_mode,
        )
        if not verified_cp["ok"]:
            detail = "; ".join(verified_cp["details"]) or str(verified_cp["reason"])
            return refused(
                f"checkpoint verification failed: {verified_cp['reason']}: {detail}",
                pause_unsupported_reason=str(verified_cp["reason"]),
            )
    elif case_dir.exists() and any(case_dir.iterdir()):
        return refused("case directory is not empty; execution requires a fresh case directory")

    try:
        patches, mesh, _face_centres, face_areas, verified_polymesh_bytes = verify_checked_mesh(
            mesh_run_record,
            mesh_setup,
            mesh_case_dir,
            current_candidate_digest=current_candidate_digest,
            current_mesh_setup_digest=current_mesh_setup_digest,
        )
    except ValueError as exc:
        return refused(str(exc))

    try:
        resolved_postprocess = admit_generic_flow_postprocess_settings(
            None if postprocess is None else postprocess.values,
            None if postprocess is None else postprocess.sources,
            reserved_patch_names=patches.values(),
        )
    except ValueError as exc:
        return refused(str(exc), patches=patches)
    postprocess_payload = {
        "values": dict(resolved_postprocess.values),
        "sources": dict(resolved_postprocess.sources),
    }

    coverage = generic_flow_coverage(
        mesh_run_id=mesh_run_id,
        mesh_run_record=mesh_run_record,
        mesh_setup=mesh_setup,
        admission=admission,
        patches=patches,
    )

    solver_tool_id = _solver_tool_id(solver_mode)
    needed_tools: tuple[str, ...] = (solver_tool_id,)
    if processors > 1:
        needed_tools += PARALLEL_TOOLS
        if resolved_postprocess.values["surfaces_enabled"]:
            needed_tools += ("openfoam_postprocess",)
    try:
        resolved_tools = {tid: resolve_tool(tid, registry_path) for tid in needed_tools}
    except ToolRegistryError as exc:
        return refused(f"{exc.code}: {exc}", patches=patches, coverage=coverage)

    tool_versions = {tid: info["version_pin"] for tid, info in resolved_tools.items()}
    solver_info = resolved_tools[solver_tool_id]
    if processors > 1:
        mpi_args = mpi_solver_args(solver_info, processors, case_dir)
        if not Path(mpi_args[2]).is_file():
            return refused("MPI Pstream library is missing", patches=patches, tool_versions=tool_versions, coverage=coverage)
    else:
        mpi_args = []

    if (cancel is not None and cancel.is_set()) or (keep_last is not None and keep_last.is_set()):
        return refused("CANCELLED", patches=patches, tool_versions=tool_versions, coverage=coverage)

    inlet_start, inlet_count = mesh["patches"][patches["inlet"]]
    inlet_area_m2 = float(np.linalg.norm(face_areas[inlet_start:inlet_start + inlet_count], axis=1).sum())

    if resume_from_checkpoint:
        prep_ok, prep_err = prepare_latest_time_resume(
            case_dir,
            expected_solver_mode=solver_mode,
            end_time=int(v["endTime"]),
        )
        if not prep_ok:
            return refused(
                f"checkpoint resume preparation failed: {prep_err}",
                patches=patches, tool_versions=tool_versions, coverage=coverage,
                pause_unsupported_reason=str(prep_err or "control_dict_write_failed"),
            )
    else:
        # Write ONLY the 5 verified polyMesh files -> constant/polyMesh in the fresh case directory
        dst_polymesh = case_dir / "constant" / "polyMesh"
        dst_polymesh.mkdir(parents=True, exist_ok=True)
        recorded_sha = mesh_run_record["mesh"]["polymesh_sha256"]
        for filename in POLYMESH_FILES:
            dst_file = dst_polymesh / filename
            dst_file.write_bytes(verified_polymesh_bytes[filename])
            if _sha(dst_file.read_bytes()) != recorded_sha[filename]:
                return refused(f"constant/polyMesh/{filename} digest mismatch after copy")

        dictionaries = generic_flow_dictionaries(admission, patches, inlet_area_m2, postprocess=resolved_postprocess)
        for relative, text in dictionaries.items():
            path = case_dir / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    files = {
        path.relative_to(case_dir).as_posix(): _sha(path.read_bytes())
        for path in sorted(case_dir.rglob("*"))
        if path.is_file()
    }

    wall = float(v["wall_seconds"])
    started = time.monotonic()
    wall_warned = False
    tool_runs: list[dict[str, Any]] = []
    req_fields = required_fields(_turbulence_fields(v), solver_mode=solver_mode)
    residual_target = float(v["residual_target"])

    def remaining_wall() -> float:
        return wall - (time.monotonic() - started)

    def run_step(
        tool_id: str,
        args: list[str],
        log_name: str,
        *,
        parse_residuals: bool,
        allow_keep_last: bool = False,
        allow_checkpoint_pause: bool = False,
    ) -> tuple[Any, list[IterationResiduals], str | None, bool, bool]:
        nonlocal wall_warned
        elapsed = time.monotonic() - started
        rem = remaining_wall()
        if rem <= 0 and not wall_warned:
            wall_warned = True
            if on_log is not None:
                on_log(tool_id, f"warning: elapsed {elapsed:.1f}s reached {wall:g}s (continuing; no clock-triggered stop)")
        warn_after = rem if rem > 0 else wall
        stream = ResidualStream() if parse_residuals else None
        recent: deque[IterationResiduals] = deque(maxlen=STOP_WINDOW)
        stop_rewritten = False
        auto_stop_attempted = False
        user_stop_attempted = False
        user_stopped_kept = False
        checkpoint_pause_attempted = False
        checkpoint_pause_written = False
        live_parse_failed = False
        stop_lock = Lock()
        step_exited = False
        step_done = Event()

        def _try_checkpoint_pause() -> None:
            nonlocal stop_rewritten, checkpoint_pause_attempted, checkpoint_pause_written
            if not allow_checkpoint_pause or checkpoint_pause is None:
                return
            with stop_lock:
                if (
                    step_exited
                    or (stream is not None and stream.solver_reported_end)
                    or stop_rewritten
                    or checkpoint_pause_attempted
                    or not checkpoint_pause.is_set()
                ):
                    return
                checkpoint_pause_attempted = True
                wrote, err_code = request_write_now(case_dir, expected_solver_mode=solver_mode)
                if wrote:
                    stop_rewritten = True
                    checkpoint_pause_written = True
                elif on_log is not None:
                    on_log(
                        tool_id,
                        f"warning: cooperative checkpoint writeNow refused ({err_code}); continuing untouched",
                    )

        def _try_keep_last_stop() -> None:
            nonlocal stop_rewritten, user_stop_attempted, user_stopped_kept
            if not allow_keep_last or keep_last is None:
                return
            with stop_lock:
                if (
                    step_exited
                    or (stream is not None and stream.solver_reported_end)
                    or stop_rewritten
                    or user_stop_attempted
                    or not keep_last.is_set()
                ):
                    return
                user_stop_attempted = True
                if _ask_safe_stop(admission, patches, inlet_area_m2, case_dir, resolved_postprocess):
                    stop_rewritten = True
                    user_stopped_kept = True
                elif on_log is not None:
                    on_log(tool_id, "warning: failed to rewrite controlDict for cooperative stop; continuing to endTime")

        def _try_auto_stop() -> None:
            nonlocal stop_rewritten, auto_stop_attempted
            with stop_lock:
                if step_exited or (stream is not None and stream.solver_reported_end) or stop_rewritten or auto_stop_attempted:
                    return
                auto_stop_attempted = True
                if _ask_safe_stop(admission, patches, inlet_area_m2, case_dir, resolved_postprocess):
                    stop_rewritten = True

        def handle_stdout(chunk: str) -> None:
            nonlocal live_parse_failed
            _try_checkpoint_pause()
            _try_keep_last_stop()
            if tool_id == "openfoam_decomposepar" and keep_last is not None and keep_last.is_set() and cancel is not None:
                cancel.set()
            if on_log is not None:
                on_log(tool_id, chunk)
            if stream is not None and not live_parse_failed:
                try:
                    with stop_lock:
                        parsed = stream.feed(chunk)
                except LogParseError:
                    live_parse_failed = True
                    return
                for row in parsed:
                    if on_residual is not None:
                        on_residual(row)
                    recent.append(row)
                    if not stop_rewritten and not auto_stop_attempted and converged(
                        recent, req_fields, residual_target, window=STOP_WINDOW
                    ):
                        _try_auto_stop()

        cb = (
            handle_stdout
            if (
                on_log is not None
                or parse_residuals
                or allow_keep_last
                or allow_checkpoint_pause
                or tool_id == "openfoam_decomposepar"
            )
            else None
        )
        watcher: Thread | None = None
        if (allow_keep_last and keep_last is not None) or (allow_checkpoint_pause and checkpoint_pause is not None):
            def _watch_cooperative_requests() -> None:
                while not step_done.is_set():
                    if allow_checkpoint_pause and checkpoint_pause is not None and checkpoint_pause.is_set():
                        _try_checkpoint_pause()
                        if checkpoint_pause_written or checkpoint_pause_attempted:
                            if not (allow_keep_last and keep_last is not None):
                                return
                    if allow_keep_last and keep_last is not None and keep_last.is_set():
                        _try_keep_last_stop()
                        return
                    step_done.wait(timeout=0.02)

            watcher = Thread(target=_watch_cooperative_requests, daemon=True)
            watcher.start()
        try:
            step_kwargs: dict[str, Any] = {
                "cancel": cancel,
                "on_stdout": cb,
                "limits": generic_flow_run_limits(admission, case_dir, warn_after),
            }
            if on_log is not None:
                step_kwargs["on_wall_warning"] = lambda threshold, measured, tool_id=tool_id: on_log(
                    tool_id, f"warning: elapsed {measured:.1f}s reached {threshold:g}s (continuing; no clock-triggered stop)"
                )
            result = run_tool(tool_id, args, case_dir, warn_after, registry_path, **step_kwargs)
        finally:
            with stop_lock:
                step_exited = True
            step_done.set()
            if watcher is not None:
                watcher.join()
        output = result.stdout + result.stderr
        (case_dir / log_name).write_text(output, encoding="utf-8")
        tool_runs.append({
            "tool": tool_id,
            "log": log_name,
            "log_sha256": _sha(output.encode("utf-8")),
            "returncode": result.returncode,
            "code": result.code,
            "usage": result.usage,
            "survivors": list(result.survivors),
        })
        return result, [], None, user_stopped_kept, checkpoint_pause_written

    if processors > 1 and not resume_from_checkpoint:
        res_dec, _, err_dec, _, _ = run_step("openfoam_decomposepar", ["-case", str(case_dir)], "decomposePar.log", parse_residuals=False)
        if err_dec is not None:
            return refused(
                err_dec, patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, coverage=coverage,
                limit={"name": "wall_seconds", "value": wall, "measured": round(time.monotonic() - started, 3)},
            )
        if res_dec.limit is not None or res_dec.code is not None or res_dec.returncode != 0:
            return refused(
                f"openfoam_decomposepar: {res_dec.code or f'exit_{res_dec.returncode}'}",
                patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, limit=res_dec.limit, coverage=coverage,
            )
        if res_dec.survivors:
            return refused(
                f"openfoam_decomposepar: processes {', '.join(map(str, res_dec.survivors))} were left in its session",
                patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, coverage=coverage,
            )

    if (cancel is not None and cancel.is_set()) or (keep_last is not None and keep_last.is_set()):
        return refused(
            "CANCELLED", patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
            files=files, coverage=coverage,
        )

    exec_tool = "openfoam_mpiexec" if processors > 1 else solver_tool_id
    exec_args = mpi_args if processors > 1 else ["-case", str(case_dir)]
    solver_log_name = f"{solver_mode}.log"
    res_sol, _, err_sol, solver_user_stopped_kept, solver_checkpoint_paused = run_step(
        exec_tool,
        exec_args,
        solver_log_name,
        parse_residuals=True,
        allow_keep_last=True,
        allow_checkpoint_pause=True,
    )
    if err_sol is not None:
        return refused(
            err_sol, patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
            files=files, coverage=coverage,
            limit={"name": "wall_seconds", "value": wall, "measured": round(time.monotonic() - started, 3)},
        )

    log_text = res_sol.stdout + res_sol.stderr
    final_stream = ResidualStream()
    try:
        rows = final_stream.feed(log_text)
        rows.extend(final_stream.close())
    except LogParseError:
        return refused(
            "solver residual log is invalid", patches=patches, tool_versions=tool_versions,
            tool_runs=tuple(tool_runs), files=files, coverage=coverage,
        )

    if res_sol.limit is not None or res_sol.code is not None or res_sol.returncode != 0:
        return refused(
            f"{exec_tool}: {res_sol.code or f'exit_{res_sol.returncode}'}",
            patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
            files=files, iterations=rows, limit=res_sol.limit, coverage=coverage,
        )
    if res_sol.survivors:
        return refused(
            f"{exec_tool}: processes {', '.join(map(str, res_sol.survivors))} were left in its session",
            patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
            files=files, iterations=rows, coverage=coverage,
        )
    if final_stream.fatal:
        return refused(
            "solver reported a fatal error", patches=patches, tool_versions=tool_versions,
            tool_runs=tuple(tool_runs), files=files, iterations=rows, coverage=coverage,
        )
    if not rows or not final_stream.solver_reported_end:
        return refused(
            "solver log has no completed end", patches=patches, tool_versions=tool_versions,
            tool_runs=tuple(tool_runs), files=files, iterations=rows, coverage=coverage,
        )

    if solver_checkpoint_paused and max(row.iteration for row in rows) < int(v["endTime"]):
        manifest_res = write_checkpoint_manifest(
            case_dir,
            solver_mode=solver_mode,
            simulation_type=str(v.get("simulationType", "RAS")),
            ras_model=v.get("RASModel"),
            manifest_dir=manifest_dir,
        )
        if not manifest_res["ok"]:
            detail = "; ".join(manifest_res["details"]) or str(manifest_res["reason"])
            return refused(
                f"checkpoint verification failed after writeNow: {manifest_res['reason']}: {detail}",
                patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, iterations=rows, coverage=coverage,
                pause_unsupported_reason=str(manifest_res["reason"]),
            )
        return GenericFlowExecution(
            status="paused",
            solver_mode=solver_mode,
            settings=settings_payload,
            setup_digest=admission.setup_digest,
            postprocess_settings=postprocess_payload,
            postprocess_setup_digest=resolved_postprocess.postprocess_setup_digest,
            mesh_run_id=mesh_run_id,
            candidate_digest=current_candidate_digest,
            mesh_setup_digest=current_mesh_setup_digest,
            patches=patches,
            tool_versions=tool_versions,
            tool_runs=tuple(tool_runs),
            files=files,
            iterations=rows,
            residual_converged=False,
            user_stopped_kept=False,
            checkpoint_paused=True,
            checkpoint_manifest_path=manifest_res["manifest_path"],
            checkpoint_time=manifest_res["manifest"]["checkpoint_time"],
            pause_method="checkpoint",
            final_time=manifest_res["manifest"]["checkpoint_time"],
            coverage=coverage,
        )

    postprocess_export_valid: bool | None = None
    postprocess_export_error: str | None = None
    if processors > 1:
        res_rec, _, err_rec, _, _ = run_step(
            "openfoam_reconstructpar", ["-latestTime", "-case", str(case_dir)],
            "reconstructPar.log", parse_residuals=False,
        )
        if err_rec is not None:
            return refused(
                err_rec, patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, iterations=rows, coverage=coverage,
                limit={"name": "wall_seconds", "value": wall, "measured": round(time.monotonic() - started, 3)},
            )
        if res_rec.limit is not None or res_rec.code is not None or res_rec.returncode != 0:
            return refused(
                f"openfoam_reconstructpar: {res_rec.code or f'exit_{res_rec.returncode}'}",
                patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, iterations=rows, limit=res_rec.limit, coverage=coverage,
            )
        if res_rec.survivors:
            return refused(
                f"openfoam_reconstructpar: processes {', '.join(map(str, res_rec.survivors))} were left in its session",
                patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                files=files, iterations=rows, coverage=coverage,
            )
        drop_processor_copies(case_dir)

        if resolved_postprocess.values["surfaces_enabled"] and _latest_time_dir(case_dir, allow_zero=False) is not None:
            sim_type_str = str(v.get("simulationType", "RAS"))
            functions = _generic_3d_surface_functions(
                solver_mode, sim_type_str, patches, resolved_postprocess,
            )
            post_fields = (
                *functions[GENERIC_FIELDS_3D_FLOW_FUNCTION]["fields"],
                *functions[GENERIC_FIELDS_3D_WALL_FUNCTION]["fields"],
            )
            dict_path = case_dir / "system" / "postProcess3dDict"
            dict_path.write_text(
                render("dictionary", "system", "postProcess3dDict", {"functions": functions}),
                encoding="utf-8",
            )
            try:
                _clean_generic_3d_surface_outputs(case_dir)
            except OSError:
                postprocess_export_error = "openfoam_postprocess: unsafe output path or cleanup failed"
            if postprocess_export_error is None:
                res_post, _, err_post, _, _ = run_step(
                    "openfoam_postprocess",
                    [
                        "-case", str(case_dir),
                        "-dict", "system/postProcess3dDict",
                        "-latestTime",
                        "-fields", f"({' '.join(post_fields)})",
                    ],
                    "postProcess3d.log", parse_residuals=False,
                )
                if res_post is not None and res_post.survivors:
                    return refused(
                        f"openfoam_postprocess: processes {', '.join(map(str, res_post.survivors))} were left in its session",
                        patches=patches, tool_versions=tool_versions, tool_runs=tuple(tool_runs),
                        files=files, iterations=rows, limit=res_post.limit, coverage=coverage,
                    )
                if err_post is not None:
                    postprocess_export_error = f"openfoam_postprocess: {err_post}"
                elif res_post.limit is not None or res_post.code is not None or res_post.returncode != 0:
                    post_error = (
                        res_post.code
                        or (str(res_post.limit.get("name", "limit")) if res_post.limit else f"exit_{res_post.returncode}")
                    )
                    postprocess_export_error = f"openfoam_postprocess: {post_error}"
            postprocess_export_valid = postprocess_export_error is None

    kept_stop = solver_user_stopped_kept and max(row.iteration for row in rows) < int(v["endTime"])
    passed = False if kept_stop else converged(rows, req_fields, residual_target)
    final_time, observables, obs_errors = parse_generic_flow_observables(
        case_dir, admission, patches, mesh, face_areas=face_areas
    )
    velocity: dict[str, Any] | None = None
    if final_time is not None:
        try:
            velocity = velocity_record(case_dir, final_time, mesh_run_record["mesh"]["polymesh_sha256"])
        except VelocityError as exc:
            if exc.code != "VELOCITY_MISSING":
                return refused(
                    str(exc), patches=patches, tool_versions=tool_versions,
                    tool_runs=tuple(tool_runs), files=files, iterations=rows, coverage=coverage,
                )

    return GenericFlowExecution(
        status="finished",
        solver_mode=solver_mode,
        settings=settings_payload,
        setup_digest=admission.setup_digest,
        postprocess_settings=postprocess_payload,
        postprocess_setup_digest=resolved_postprocess.postprocess_setup_digest,
        postprocess_export_valid=postprocess_export_valid,
        postprocess_export_error=postprocess_export_error,
        mesh_run_id=mesh_run_id,
        candidate_digest=current_candidate_digest,
        mesh_setup_digest=current_mesh_setup_digest,
        patches=patches,
        tool_versions=tool_versions,
        tool_runs=tuple(tool_runs),
        files=files,
        iterations=rows,
        residual_converged=passed,
        user_stopped_kept=kept_stop,
        final_time=final_time,
        velocity=velocity,
        observables=observables,
        observable_errors=obs_errors,
        coverage=coverage,
    )


def repostprocess_generic_flow(
    admission: GenericFlowSettingsAdmission,
    postprocess: GenericFlowPostprocessAdmission,
    *,
    patches: Mapping[str, str],
    case_dir: Path,
    final_time: str | None,
    registry_path: Path | None = None,
    before_run: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Re-sample 3D surfaces on a finished, reconstructed steady generic CFD case via ``openfoam_postprocess``."""
    solver_mode = str(admission.values.get("solver_mode", ""))
    if solver_mode not in {"simpleFoam", "buoyantBoussinesqSimpleFoam"}:
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": f"3D surface post-process re-sampling is not supported for {solver_mode}.",
        }
    case_dir = Path(case_dir).resolve()
    if not (case_dir / "constant" / "polyMesh").is_dir():
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": "Case directory has no constant/polyMesh.",
        }
    if not final_time or not (case_dir / str(final_time)).is_dir():
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": "Case has no reconstructed final_time directory for post-process re-sampling.",
        }

    if not isinstance(patches, Mapping):
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": "Run record patches must be a mapping.",
        }
    try:
        resolved_post = admit_generic_flow_postprocess_settings(
            postprocess.values,
            postprocess.sources,
            reserved_patch_names=patches.values(),
        )
        sim_type = str(admission.values.get("simulationType", "RAS"))
        surface_functions = _generic_3d_surface_functions(solver_mode, sim_type, patches, resolved_post)
        postprocess_dict_text = (
            render("dictionary", "system", "postProcess3dDict", {"functions": surface_functions})
            if surface_functions
            else None
        )
    except ValueError as exc:
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": f"Invalid patches or post-process settings: {exc}",
        }

    postprocess_payload = {
        "values": dict(resolved_post.values),
        "sources": dict(resolved_post.sources),
    }

    try:
        tool_info = resolve_tool("openfoam_postprocess", registry_path)
    except ToolRegistryError as exc:
        safe_msg = re.sub(r"(?:[A-Za-z]:[\\/][^\s'\"]+|/[^\s'\"]+)", "<path>", exc.message)
        return {
            "status": "refused",
            "precondition_failed": True,
            "reason": f"{exc.code}: {safe_msg}",
        }

    tool_versions = {"openfoam_postprocess": tool_info["version_pin"]}
    if postprocess_dict_text is not None:
        dict_path = case_dir / "system" / "postProcess3dDict"
        dict_path.parent.mkdir(parents=True, exist_ok=True)
        dict_path.write_text(postprocess_dict_text, encoding="utf-8")

    # Preconditions passed: notify caller right before touching existing 3D surface exports.
    if before_run is not None:
        before_run()

    try:
        _clean_generic_3d_surface_outputs(case_dir)
    except OSError:
        return {"status": "refused", "reason": "openfoam_postprocess: unsafe output path or cleanup failed"}

    tool_runs: list[dict[str, Any]] = []
    if resolved_post.values["surfaces_enabled"]:
        wall_seconds = float(
            admission.values.get("wall_seconds", LIMIT_FIELDS["wall_seconds"].default)
        )
        post_fields = (
            *surface_functions[GENERIC_FIELDS_3D_FLOW_FUNCTION]["fields"],
            *surface_functions[GENERIC_FIELDS_3D_WALL_FUNCTION]["fields"],
        )
        args = [
            "-case", str(case_dir),
            "-dict", "system/postProcess3dDict",
            "-time", str(final_time),
            "-fields", f"({' '.join(post_fields)})",
        ]
        result = run_tool(
            "openfoam_postprocess",
            args,
            case_dir,
            wall_seconds,
            registry_path,
            limits=generic_flow_run_limits(admission, case_dir, wall_seconds),
        )
        output = result.stdout + result.stderr
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="postProcess3d-", suffix=".log",
            dir=case_dir, delete=False,
        ) as log_file:
            log_file.write(output)
            log_name = Path(log_file.name).name
        tool_runs.append({
            "tool": "openfoam_postprocess",
            "log": log_name,
            "log_sha256": _sha(output.encode("utf-8")),
            "returncode": result.returncode,
            "code": result.code,
            "usage": result.usage,
            "survivors": list(result.survivors),
        })
        if result.limit is not None or result.code is not None or result.returncode != 0:
            return {
                "status": "refused",
                "reason": f"openfoam_postprocess: {result.code or f'exit_{result.returncode}'}",
                "tool_versions": tool_versions,
                "tool_runs": tool_runs,
            }
        if result.survivors:
            return {
                "status": "refused",
                "reason": f"openfoam_postprocess: processes {', '.join(map(str, result.survivors))} were left in its session",
                "tool_versions": tool_versions,
                "tool_runs": tool_runs,
            }

    return {
        "status": "finished",
        "postprocess_settings": postprocess_payload,
        "postprocess_setup_digest": resolved_post.postprocess_setup_digest,
        "tool_versions": tool_versions,
        "tool_runs": tool_runs,
    }
