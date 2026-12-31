"""Checked-mesh, pinned OpenFOAM v2412 twoPhaseEulerFoam case execution (spec 502)."""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Event
from typing import Any, overload

import numpy as np

from app.modules.bluecad.cfd_pipe.bubble_regime import bubble_regime
from app.modules.bluecad.cfd_pipe.foam_dict import fmt_scalar, render
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    GenericFlowExecution,
    parse_foam_field,
    verify_checked_mesh,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    WALL_ROLES,
    GenericFlowSettingsAdmission,
    generic_flow_run_limits,
)
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry
from app.modules.bluecad.cfd_pipe.residuals import IterationResiduals
from app.modules.bluecad.cfd_pipe.snappy_execution import POLYMESH_FILES
from app.modules.bluecad.cfd_pipe.solver_execution import PARALLEL_TOOLS, drop_processor_copies, mpi_solver_args
from app.modules.bluecad.registry import ToolRegistryError, resolve_tool, run_tool

# Spec 522 Slice 4: twoPhaseEulerFoam cooperative checkpoint pause remains explicitly unsupported
# until restart-field continuity is proven.
CHECKPOINT_PAUSE_SUPPORTED = False
CHECKPOINT_PAUSE_UNSUPPORTED_CODE = "pause_checkpoint_unsupported"
CHECKPOINT_PAUSE_UNSUPPORTED_REASON = "restart-field continuity not yet proven"


def mesh_geometry(mesh: Mapping[str, Any], face_areas: np.ndarray, inlet: str,
                  gravity: tuple[float, float, float]) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Use owner-oriented boundary face areas for inward velocity, and project points against gravity."""
    start, count = mesh["patches"][inlet]
    area = np.sum(face_areas[start:start + count], axis=0)
    norm = float(np.linalg.norm(area))
    total_area = float(np.linalg.norm(face_areas[start:start + count], axis=1).sum())
    if norm <= 1e-12 or total_area <= 0 or norm / total_area < 0.9:
        raise ValueError("inlet patch has no stable inward normal")
    points = np.asarray(mesh["points"], dtype=float)
    if not np.isfinite(points).all():
        raise ValueError("mesh points are not finite")
    axis = -np.asarray(gravity, dtype=float)
    axis /= math.hypot(*axis)
    return -area / norm, points.min(axis=0), points.max(axis=0), total_area


def _foam_field(name: str, dims: str, internal: str, patches: Mapping[str, str],
                inlet: dict[str, Any], outlet: dict[str, Any], wall: dict[str, Any]) -> str:
    # No solid_wall patch without an internal body (spec 506).
    walls = {patches[role]: wall for role in WALL_ROLES if role in patches}
    boundary = {patches["inlet"]: inlet, patches["outlet"]: outlet, **walls,
                "background": {"type": "zeroGradient"}}
    return render("volVectorField" if name.startswith("U.") else "volScalarField", "0", name,
                  {"dimensions": dims, "internalField": internal, "boundaryField": boundary})


# kEpsilonSato: liquid k-epsilon plus the Sato bubble viscosity (Cmub), with the Lahey bubble source off (Cp 0): that
# source enters only the k equation in v2412 and diverges at start-up. The air model is the pair's counterpart, needed
# where the liquid fraction goes to zero; plain kEpsilon and kOmegaSSTSato divide by zero in a gas headspace.
_TURBULENCE_MODELS: dict[str, dict[str, tuple[str, dict[str, float]]]] = {
    "kEpsilonSato": {"air": ("continuousGasKEpsilon", {}), "water": ("LaheyKEpsilon", {"Cp": 0, "Cmub": 0.6})},
    "mixtureKEpsilon": {"air": ("mixtureKEpsilon", {}), "water": ("mixtureKEpsilon", {})},
}


def _turbulence_properties(choice: str, phase: str) -> dict[str, Any]:
    if choice == "laminar":
        return {"simulationType": "laminar"}
    model, coefficients = _TURBULENCE_MODELS[choice][phase]
    ras: dict[str, Any] = {"RASModel": model, "turbulence": "on", "printCoeffs": "on"}
    if coefficients:
        ras[f"{model}Coeffs"] = coefficients
    return {"simulationType": "RAS", "RAS": ras}


def euler_euler_dictionaries(admission: GenericFlowSettingsAdmission, patches: Mapping[str, str],
                             mesh: Mapping[str, Any], face_areas: np.ndarray) -> dict[str, str]:
    """Render the supported v2412 native controls, including arbitrary inlet orientation."""
    v = admission.values
    inward, _low, _high, _inlet_area = mesh_geometry(mesh, face_areas, patches["inlet"], v["gravity_m_s2"])
    if v["initial_liquid_fill_fraction"] < 1:
        _refuse_submerged_outlet(v, mesh, patches["outlet"])

    def vec(speed: float) -> str:
        return "uniform " + fmt_scalar(tuple(0.0 if abs(x * speed) < 1e-14 else float(x * speed) for x in inward))
    zero = "uniform (0 0 0)"
    p = fmt_scalar(v["outlet_pressure_pa"])
    temp = fmt_scalar(v["operating_temp_k"])
    files: dict[str, str] = {}
    files["0/alpha.air"] = _foam_field("alpha.air", "[0 0 0 0 0 0 0]", "uniform 0", patches,
        {"type": "fixedValue", "value": f"uniform {fmt_scalar(v['inlet_alpha_gas'])}"},
        {"type": "inletOutlet", "phi": "phi.air", "inletValue": "uniform 1", "value": "uniform 1"},
        {"type": "zeroGradient"})
    for phase, speed in (("air", v["inlet_gas_velocity_m_s"]), ("water", v["inlet_liquid_velocity_m_s"])):
        files[f"0/U.{phase}"] = _foam_field(f"U.{phase}", "[0 1 -1 0 0 0 0]", zero, patches,
            {"type": "fixedValue", "value": vec(speed)},
            {"type": "pressureInletOutletVelocity", "phi": f"phi.{phase}", "value": zero},
            {"type": "fixedValue", "value": zero})
        files[f"0/T.{phase}"] = _foam_field(f"T.{phase}", "[0 0 0 1 0 0 0]", f"uniform {temp}", patches,
            {"type": "fixedValue", "value": f"uniform {temp}"},
            {"type": "inletOutlet", "phi": f"phi.{phase}", "inletValue": f"uniform {temp}", "value": f"uniform {temp}"},
            {"type": "zeroGradient"})
        for field, dims, value in (("nut", "[0 2 -1 0 0 0 0]", "0"),
                                   ("alphat", "[1 -1 -1 0 0 0 0]", "0")):
            files[f"0/{field}.{phase}"] = _foam_field(f"{field}.{phase}", dims, f"uniform {value}", patches,
                {"type": "calculated", "value": f"uniform {value}"},
                {"type": "calculated", "value": f"uniform {value}"},
                ({"type": "nutkWallFunction", "value": f"uniform {value}"} if field == "nut" else
                 {"type": "alphatWallFunction", "Prt": 0.85, "value": f"uniform {value}"}))
            if field == "alphat":
                files[f"0/{field}.{phase}"] = files[f"0/{field}.{phase}"].replace(
                    "type alphatWallFunction;", "type compressible::alphatWallFunction;")
    files["0/p_rgh"] = _foam_field("p_rgh", "[1 -1 -2 0 0 0 0]", f"uniform {p}", patches,
        {"type": "fixedFluxPressure", "value": f"uniform {p}"},
        {"type": v["outlet_pressure_condition"],
         "p0" if v["outlet_pressure_condition"] == "prghTotalPressure" else "p": f"uniform {p}", "value": f"uniform {p}"},
        {"type": "fixedFluxPressure", "value": f"uniform {p}"})
    files["0/p"] = _foam_field("p", "[1 -1 -2 0 0 0 0]", f"uniform {p}", patches,
        {"type": "calculated", "value": f"uniform {p}"}, {"type": "calculated", "value": f"uniform {p}"},
        {"type": "calculated", "value": f"uniform {p}"})
    if v["two_phase_turbulence"] != "laminar":
        # Phase k/epsilon walls use the wall functions of the v2412 RAS bubbleColumn, consistent with nutkWallFunction.
        for field, dims, value, wall_type in (("k", "[0 2 -2 0 0 0 0]", "0.0001", "kqRWallFunction"),
                                              ("epsilon", "[0 2 -3 0 0 0 0]", "0.0001", "epsilonWallFunction")):
            for phase in ("air", "water"):
                files[f"0/{field}.{phase}"] = _foam_field(f"{field}.{phase}", dims, f"uniform {value}", patches,
                    {"type": "fixedValue", "value": f"uniform {value}"},
                    {"type": "inletOutlet", "phi": f"phi.{phase}", "inletValue": f"uniform {value}", "value": f"uniform {value}"},
                    {"type": wall_type, "value": f"uniform {value}"})
    if v["two_phase_turbulence"] == "mixtureKEpsilon":
        for field, dims in (("km", "[0 2 -2 0 0 0 0]"), ("epsilonm", "[0 2 -3 0 0 0 0]")):
            files[f"0/{field}"] = _foam_field(field, dims, "uniform 0.0001", patches,
                {"type": "fixedValue", "value": "uniform 0.0001"},
                {"type": "inletOutlet", "phi": "phim", "inletValue": "uniform 0.0001", "value": "uniform 0.0001"},
                {"type": "zeroGradient"})
        files["0/Theta"] = _foam_field("Theta", "[0 2 -2 0 0 0 0]", "uniform 0", patches,
            {"type": "fixedValue", "value": "uniform 1e-7"},
            {"type": "inletOutlet", "inletValue": "uniform 1e-7", "value": "uniform 1e-7"},
            {"type": "zeroGradient"})

    files["constant/g"] = render("uniformDimensionedVectorField", "constant", "g",
        {"dimensions": "[0 1 -2 0 0 0 0]", "value": tuple(v["gravity_m_s2"])})
    air_thermo = {"type": "heRhoThermo", "mixture": "pureMixture", "transport": "const", "thermo": "hConst",
                  "equationOfState": "perfectGas", "specie": "specie", "energy": "sensibleInternalEnergy"}
    water_thermo = {**air_thermo, "thermo": "eConst", "equationOfState": "perfectFluid"}
    files["constant/thermophysicalProperties.air"] = render("dictionary", "constant", "thermophysicalProperties.air", {
        "thermoType": air_thermo, "mixture": {"specie": {"molWeight": v["gas_mol_weight_g_mol"]},
        "thermodynamics": {"Cp": v["gas_cp_j_kg_k"], "Hf": 0},
        "transport": {"mu": v["gas_mu_pa_s"], "Pr": v["gas_pr"]}}})
    files["constant/thermophysicalProperties.water"] = render("dictionary", "constant", "thermophysicalProperties.water", {
        "thermoType": water_thermo, "mixture": {"specie": {"molWeight": 18},
        "equationOfState": {"R": 3000, "rho0": v["liquid_rho0_kg_m3"]},
        "thermodynamics": {"Cv": v["liquid_cv_j_kg_k"], "Hf": 0},
        "transport": {"mu": v["liquid_mu_pa_s"], "Pr": v["liquid_pr"]}}})
    for phase in ("air", "water"):
        files[f"constant/turbulenceProperties.{phase}"] = render("dictionary", "constant", f"turbulenceProperties.{phase}",
                                                                 _turbulence_properties(v["two_phase_turbulence"], phase))
    files["constant/phaseProperties"] = _phase_properties(v)
    if v["temperature_limiter"] == "limitTemperature":
        files["constant/fvOptions"] = _fv_options(v)
    files["system/fvSchemes"] = _fv_schemes()
    files["system/fvSolution"] = _fv_solution(v)
    files["system/controlDict"] = _control_dict(v)
    files["system/postProcessDict"] = _postprocess_dict(patches)
    if v["initial_liquid_fill_fraction"] < 1:
        files["system/setFieldsDict"] = _set_fields(v, mesh)
    if v["processors"] > 1:
        files["system/decomposeParDict"] = render("dictionary", "system", "decomposeParDict", {
            "numberOfSubdomains": v["processors"], "method": "scotch"})
    return files


def _phase_properties(v: Mapping[str, Any]) -> str:
    diameter = (f"diameterModel constant; constantCoeffs {{ d {fmt_scalar(v['bubble_diameter_m'])}; }}" if
                v["diameter_model"] == "constant" else
                f"diameterModel isothermal; isothermalCoeffs {{ d0 {fmt_scalar(v['bubble_diameter_m'])}; p0 1e5; }}")
    drag = v["drag_model"]
    # v2412 TomiyamaCorrelated requires A; 24 is the slightly-contaminated-water form.
    drag_coeffs = f"type {drag};" + (" A 24;" if drag == "TomiyamaCorrelated" else "")
    lift = ""
    if v["lift_model"] != "none":
        coeff = f"Cl {fmt_scalar(v['lift_coeff'])};" if v["lift_model"] == "constantCoefficient" else ""
        lift = f"(air in water) {{ type {v['lift_model']}; {coeff} }}"
    dispersion = "" if v["turbulent_dispersion_model"] == "none" else "(air in water) { type Burns; sigma 1; }"
    vm = "" if v["virtual_mass_coeff"] == 0 else (
        f"(air in water) {{ type constantCoefficient; Cvm {fmt_scalar(v['virtual_mass_coeff'])}; }} "
        f"(water in air) {{ type constantCoefficient; Cvm {fmt_scalar(v['virtual_mass_coeff'])}; }}")
    body = f"""phases (air water);
air {{ {diameter} residualAlpha {fmt_scalar(v['gas_residual_alpha'])}; }}
water {{ diameterModel constant; constantCoeffs {{ d 1e-4; }} residualAlpha {fmt_scalar(v['liquid_residual_alpha'])}; }}
blending {{ default {{ type linear; maxFullyDispersedAlpha.air 0.3; maxPartlyDispersedAlpha.air 0.5;
 maxFullyDispersedAlpha.water 0.3; maxPartlyDispersedAlpha.water 0.5; }} }}
sigma ((air and water) {fmt_scalar(v['surface_tension_n_m'])});
aspectRatio ((air in water) {{ type constant; E0 1; }} (water in air) {{ type constant; E0 1; }});
drag ((air in water) {{ {drag_coeffs} residualRe 1e-3; swarmCorrection {{ type none; }} }}
 (water in air) {{ {drag_coeffs} residualRe 1e-3; swarmCorrection {{ type none; }} }}
 (air and water) {{ type segregated; m 0.5; n 8; swarmCorrection {{ type none; }} }});
virtualMass ({vm});
heatTransfer ((air in water) {{ type RanzMarshall; residualAlpha 1e-4; }}
 (water in air) {{ type RanzMarshall; residualAlpha 1e-4; }});
lift ({lift});
wallLubrication ();
turbulentDispersion ({dispersion});
pMin {fmt_scalar(v['p_min_pa'])};
"""
    return render("dictionary", "constant", "phaseProperties", {}) + body


def temperature_limits(v: Mapping[str, Any]) -> tuple[float, float]:
    """limitTemperature min/max: operating_temp_k ± temperature_limit_band_k (both phases)."""
    band = float(v["temperature_limit_band_k"])
    return float(v["operating_temp_k"]) - band, float(v["operating_temp_k"]) + band


def _fv_options(v: Mapping[str, Any]) -> str:
    low, high = temperature_limits(v)
    options = {f"{phase}TemperatureLimit": {"type": "limitTemperature", "active": "yes", "selectionMode": "all",
                                            "min": low, "max": high, "phase": phase} for phase in ("air", "water")}
    return render("dictionary", "constant", "fvOptions", options)


_TEMPERATURE_LIMIT = re.compile(
    r"^limitTemperature=(\w+)TemperatureLimit, Type=(Lower|Upper), LimitedCells=(\d+)"
    r"(?:.*?Unlimited(?:Tmin|Tmax)=([-+]?(?:nan|inf)|[0-9.eE+-]+))?", re.MULTILINE | re.IGNORECASE)


def temperature_limit_counts(text: str) -> dict[str, dict[str, Any]]:
    """Per phase: most cells clamped in one report line, report lines that clamped any cell, and the unlimited
    temperature extremes (lowest UnlimitedTmin, highest UnlimitedTmax: the closest approach to each bound). A nan or
    inf extreme is counted in nonfinite_events and kept out of the extremes."""
    counts: dict[str, dict[str, Any]] = {}
    for match in _TEMPERATURE_LIMIT.finditer(text):
        cells = int(match.group(3))
        entry = counts.setdefault(match.group(1), {"max_limited_cells": 0, "clamp_events": 0,
                                                   "unlimited_tmin_k": None, "unlimited_tmax_k": None,
                                                   "nonfinite_events": 0})
        entry["max_limited_cells"] = max(entry["max_limited_cells"], cells)
        entry["clamp_events"] += 1 if cells else 0
        if match.group(4) is not None:
            value = float(match.group(4))
            if not math.isfinite(value):
                entry["nonfinite_events"] += 1
                continue
            key, pick = ("unlimited_tmin_k", min) if match.group(2) == "Lower" else ("unlimited_tmax_k", max)
            entry[key] = value if entry[key] is None else pick(entry[key], value)
    return counts


def _fv_schemes() -> str:
    # Expressions mirror the pinned v2412 RAS/bubbleColumn tutorial.
    return render("dictionary", "system", "fvSchemes", {}) + r'''ddtSchemes { default Euler; }
gradSchemes { default Gauss linear; }
divSchemes {
 default none;
 div(phi,alpha.air) Gauss vanLeer;
 div(phir,alpha.air) Gauss vanLeer;
 "div\(alphaRhoPhi.*,U.*\)" Gauss limitedLinearV 1;
 "div\(phi.*,U.*\)" Gauss limitedLinearV 1;
 "div\(alphaRhoPhi.*,(h|e).*\)" Gauss limitedLinear 1;
 "div\(alphaRhoPhi.*,K.*\)" Gauss limitedLinear 1;
 "div\(alphaPhi.*,p\)" Gauss limitedLinear 1;
 "div\(alphaRhoPhi.*,(k|epsilon).*\)" Gauss limitedLinear 1;
 "div\(phim,(k|epsilon)m\)" Gauss limitedLinear 1;
 "div\(\(\(\(alpha.*\*thermo:rho.*\)\*nuEff.*\)\*dev2\(T\(grad\(U.*\)\)\)\)\)" Gauss linear;
}
laplacianSchemes { default Gauss linear uncorrected; }
interpolationSchemes { default linear; }
snGradSchemes { default uncorrected; }
'''


def _fv_solution(v: Mapping[str, Any]) -> str:
    return render("dictionary", "system", "fvSolution", {}) + f'''solvers {{
 alpha.air {{ nAlphaCorr 1; nAlphaSubCycles {v["n_alpha_subcycles"]}; nLimiterIter {v["n_limiter_iterations"]}; }}
 p_rgh {{ solver GAMG; smoother DIC; tolerance 1e-8; relTol 0; }}
 p_rghFinal {{ $p_rgh; relTol 0; }}
 "U.*" {{ solver smoothSolver; smoother symGaussSeidel; tolerance 1e-7; relTol 0; minIter 1; }}
 "e.*" {{ solver smoothSolver; smoother symGaussSeidel; tolerance 1e-7; relTol 0; minIter 1; }}
 "(k|epsilon|Theta).*" {{ solver smoothSolver; smoother symGaussSeidel; tolerance 1e-7; relTol 0; minIter 1; }}
}}
PIMPLE {{ faceMomentum {v["face_momentum"]}; nOuterCorrectors {v["n_outer_correctors"]}; nCorrectors {v["n_correctors"]}; nNonOrthogonalCorrectors 0; }}
relaxationFactors {{ equations {{ ".*" 1; }} }}
'''


def _control_dict(v: Mapping[str, Any]) -> str:
    return render("dictionary", "system", "controlDict", {
        "application": "twoPhaseEulerFoam", "startFrom": "startTime", "startTime": 0,
        "stopAt": "endTime", "endTime": v["end_time_s"], "deltaT": v["delta_t_s"],
        "writeControl": "runTime", "writeInterval": v["write_interval_s"],
        "writeFormat": "ascii", "timeFormat": "general", "runTimeModifiable": "yes",
        "adjustTimeStep": v["adjust_time_step"], "maxCo": v["max_co"], "maxDeltaT": v["max_delta_t_s"],
    })


def _postprocess_dict(patches: Mapping[str, str]) -> str:
    functions = ['gasHoldup { type volFieldValue; libs (fieldFunctionObjects); writeFields false; operation volAverage; fields (alpha.air); writeControl writeTime; }']
    functions.append('liquidFraction { type volFieldValue; libs (fieldFunctionObjects); writeFields false; operation volAverage; fields (alpha.water); writeControl writeTime; }')
    functions.append('magLiquidVelocity { type mag; libs (fieldFunctionObjects); field U.water; result magUwater; writeControl writeTime; }')
    # Plain volume average: v2412 volFieldValue aborts the whole postProcess when a weightField such as
    # alpha.water is missing at a written time, so the basis is reported instead (headspace included).
    functions.append('liquidSpeedAverage { type volFieldValue; libs (fieldFunctionObjects); writeFields false; operation volAverage; fields (magUwater); writeControl writeTime; }')
    for role in ("inlet", "outlet"):
        patch = patches[role]
        for field, operation in (("phi.air", "sum"), ("phi.water", "sum"),
                                 ("alpha.air", "areaAverage"), ("p_rgh", "areaAverage")):
            name = role + field.replace(".", "_")
            functions.append(f'{name} {{ type surfaceFieldValue; libs (fieldFunctionObjects); writeFields false;'
                             f' regionType patch; name {patch}; operation {operation}; fields ({field});'
                             ' writeControl writeTime; }')
    return render("dictionary", "system", "postProcessDict", {}) + "functions {\n" + "\n".join(functions) + "\n}\n"


def _liquid_level(v: Mapping[str, Any], points: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Anti-gravity axis, point projections on it, and the initial liquid-level threshold along it."""
    gravity = np.asarray(v["gravity_m_s2"], dtype=float)
    axis = -gravity / math.hypot(*gravity)
    projections = points @ axis
    threshold = float(projections.min() + v["initial_liquid_fill_fraction"] * np.ptp(projections))
    return axis, projections, threshold


def _refuse_submerged_outlet(v: Mapping[str, Any], mesh: Mapping[str, Any], outlet: str) -> None:
    points = np.asarray(mesh["points"], dtype=float)
    axis, projections, threshold = _liquid_level(v, points)
    start, count = mesh["patches"][outlet]
    vertices = {index for face in mesh["faces"][start:start + count] for index in face}
    if not vertices or min(projections[list(vertices)]) < threshold - 1e-9 * float(np.ptp(projections)):
        raise ValueError(
            "outlet patch lies partly below the initial liquid level along gravity; the outlet must be the "
            "degassing patch in the gas headspace: point gravity_m_s2 along the column axis toward the inlet, "
            "or change initial_liquid_fill_fraction so the liquid level stays below the outlet")


def _set_fields(v: Mapping[str, Any], mesh: Mapping[str, Any]) -> str:
    points = np.asarray(mesh["points"], dtype=float)
    axis, projections, threshold = _liquid_level(v, points)
    if np.ptp(projections) <= 0:
        raise ValueError("mesh has no span along the anti-gravity axis")
    # Use the tutorial's boxToCell for axis-aligned gravity. v2412 clipPlaneToCell
    # selects cell centres on the normal side for an oblique gravity vector.
    dominant = int(np.argmax(np.abs(axis)))
    if not np.isclose(abs(axis[dominant]), 1.0, rtol=0, atol=1e-12):
        point = tuple(float(x * threshold) for x in axis)
        normal = tuple(float(-x) for x in axis)
        return render("dictionary", "system", "setFieldsDict", {}) + (
            "defaultFieldValues (volScalarFieldValue alpha.air 1);\n"
            f"regions (clipPlaneToCell {{ point {fmt_scalar(point)}; normal {fmt_scalar(normal)};"
            " fieldValues (volScalarFieldValue alpha.air 0); });\n")
    low, high = points.min(axis=0).copy(), points.max(axis=0).copy()
    if axis[dominant] > 0:
        high[dominant] = threshold
    else:
        low[dominant] = -threshold
    span = points.max(axis=0) - points.min(axis=0)
    pad = np.maximum(span * 1e-6, 1e-9)
    low -= pad
    high += pad
    return render("dictionary", "system", "setFieldsDict", {}) + (
        "defaultFieldValues (volScalarFieldValue alpha.air 1);\n"
        f"regions (boxToCell {{ box {fmt_scalar(tuple(low))} {fmt_scalar(tuple(high))};"
        " fieldValues (volScalarFieldValue alpha.air 0); });\n")


_TIME = re.compile(r"^Time = ([0-9.eE+-]+)$", re.MULTILINE)
_DELTA_T = re.compile(r"^deltaT = ([0-9.eE+-]+)$", re.MULTILINE)
_COURANT = re.compile(r"Courant Number mean: [^\s]+ max: ([0-9.eE+-]+)")
_ALPHA = re.compile(r"(?:Phase-1|alpha\.air) volume fraction.*?Min\(alpha.air\) = ([^\s]+)\s+Max\(alpha.air\) = ([^\s]+)")
_RESIDUAL = re.compile(r"Solving for ([\w.]+), Initial residual = ([^,\s]+), Final residual = ([^,\s]+)")


# Coarse backend boundedness gate (Spec 502 observable max_gas_holdup, documented as [-0.001, 1.001]). MULES
# leaves round-off of about 1e-20 around [0, 1]; the strict Deen criterion (alpha >= -1e-12) is enforced by the
# validation harness, not by this gate.
ALPHA_MIN, ALPHA_MAX = -0.001, 1.001
# Conservation bands. The liquid-volume band is the Spec 502 acceptance band (3 %). The spec states no gas
# mass-balance band, so this one is an engineering limit on the time-averaged patch balance.
MAX_LIQUID_VOLUME_DRIFT = 0.03
MAX_GAS_MASS_IMBALANCE = 0.10
# Cells with a liquid fraction below this are headspace, where water is a vanishing phase and U.water is not a
# liquid velocity.
MIN_LIQUID_ALPHA_FOR_VELOCITY = 0.5


def _reached_end(text: str, final_time: float, end: float, delta_t: float) -> bool:
    """OpenFOAM stops once less than half of the current step is left (Time::running), so an adaptive run
    ends up to half of its last step, not of its first one, short of endTime."""
    steps = _DELTA_T.findall(text)
    try:
        last = float(steps[-1]) if steps else delta_t
    except ValueError:
        return False
    return math.isfinite(last) and final_time >= end - max(1e-8, 0.5 * last * (1 + 1e-6))


def parse_euler_log(text: str, on_progress: Callable[[dict[str, Any]], None] | None = None,
                    on_residual: Callable[[IterationResiduals], None] | None = None,
                    iteration_offset: int = 0) -> tuple[float | None, float | None, float | None, float | None, list[IterationResiduals], bool]:
    """Accept fractional transient times and report only finite, observed telemetry."""
    rows: list[IterationResiduals] = []
    max_co: float | None = None
    min_alpha: float | None = None
    max_alpha: float | None = None
    blocks = list(_TIME.finditer(text))
    for index, match in enumerate(blocks):
        try:
            t = float(match.group(1))
            if not math.isfinite(t) or t < 0:
                continue
            end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
            block = text[match.end():end]
            progress: dict[str, Any] = {"time_s": t}
            co = _COURANT.search(block)
            if co:
                value = float(co.group(1))
                if math.isfinite(value):
                    max_co = value if max_co is None else max(max_co, value)
                    progress["courant_max"] = value
            for alpha in _ALPHA.finditer(block):
                try:
                    amin, amax = float(alpha.group(1)), float(alpha.group(2))
                except ValueError:
                    amin = amax = math.nan
                if not (math.isfinite(amin) and math.isfinite(amax)):
                    amin, amax = -math.inf, math.inf  # fail closed: a nonfinite sample is a bound violation
                min_alpha = amin if min_alpha is None else min(min_alpha, amin)
                max_alpha = amax if max_alpha is None else max(max_alpha, amax)
                progress["alpha_min"] = min(amin, progress.get("alpha_min", amin))
                progress["alpha_max"] = max(amax, progress.get("alpha_max", amax))
            initial: dict[str, float] = {}
            final: dict[str, float] = {}
            for solve in _RESIDUAL.finditer(block):
                a, b = float(solve.group(2)), float(solve.group(3))
                if math.isfinite(a) and math.isfinite(b):
                    initial.setdefault(solve.group(1), a)
                    final[solve.group(1)] = b
            if initial:
                row = IterationResiduals(iteration=iteration_offset + index + 1, initial=initial, final=final)
                rows.append(row)
                if on_residual:
                    on_residual(row)
            if on_progress:
                on_progress(progress)
        except ValueError:
            continue
    last_time = float(blocks[-1].group(1)) if blocks else None
    final_time = last_time if last_time is not None and math.isfinite(last_time) else None
    complete = bool(re.search(r"^End\s*$", text, re.MULTILINE)) and not bool(re.search(r"FOAM FATAL|sigFpe::sigHandler|\b[Nn]a[Nn]\b|\bnan\b", text))
    return final_time, max_co, min_alpha, max_alpha, rows, complete


def _function_samples(case_dir: Path, function: str, filename: str, start: float,
                      end: float) -> list[tuple[float, float]]:
    base = case_dir / "postProcessing" / function
    values: dict[float, float] = {}
    if base.is_dir():
        for directory in base.iterdir():
            path = directory / filename
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("#"):
                    continue
                parts = line.split()
                if len(parts) < 2:
                    continue
                try:
                    t, value = float(parts[0]), float(parts[1])
                except ValueError:
                    continue
                if start <= t <= end and math.isfinite(value):
                    values[t] = value
    return sorted(values.items())


@overload
def _window_mean(samples: list[tuple[float, float]], start: float, end: float,
                 interval: float) -> float | None: ...


@overload
def _window_mean(samples: list[tuple[float, np.ndarray]], start: float, end: float,
                 interval: float) -> np.ndarray | None: ...


def _window_mean(samples: list[tuple[float, float]] | list[tuple[float, np.ndarray]],
                 start: float, end: float, interval: float) -> float | np.ndarray | None:
    """Integrate observed values over the declared window, refusing sparse output."""
    if len(samples) < 2 or end <= start:
        return None
    times = [t for t, _ in samples]
    tolerance = max(1e-8, end * 1e-8)
    if (times[0] - start > interval + tolerance or end - times[-1] > interval + tolerance
            or times[-1] - times[0] < 0.8 * (end - start) - tolerance
            or any(b - a > interval + tolerance for a, b in zip(times, times[1:], strict=False))):
        return None
    # Endpoint values extend only across the bounded edge gaps checked above.
    points = [(start, samples[0][1]), *samples, (end, samples[-1][1])]
    total: float | np.ndarray = 0.0
    for (a_t, a_v), (b_t, b_v) in zip(points, points[1:], strict=False):
        total = total + (b_t - a_t) * (a_v + b_v) / 2
    return total / (end - start)


def _gas_mass_samples(case_dir: Path, time_dirs: list[Path], patch: str, count: int,
                      start: float, end: float) -> list[tuple[float, float]]:
    """Integrate face gas volume flux against face density from the written case."""
    thermo = (case_dir / "constant" / "thermophysicalProperties.air").read_text(encoding="utf-8")
    match = re.search(r"\bmolWeight\s+([0-9.eE+-]+)\s*;", thermo)
    if match is None or float(match.group(1)) <= 0:
        raise ValueError("air molWeight is missing or invalid")
    gas_constant = 8314.46261815324 / float(match.group(1))  # J/(kg K), molWeight in g/mol
    result = []
    for directory in time_dirs:
        t = _numeric_dir(directory)
        if t is None or not start <= t <= end or not (directory / "phi.air").is_file():
            continue  # time 0 holds no phi.air: sample only written times that carry the needed fields
        def patch_values(name: str, directory: Path = directory, t: float = t) -> np.ndarray:
            parsed = parse_foam_field((directory / name).read_text(encoding="utf-8"))
            entry = parsed["boundaryField"].get(patch, {})
            if "value" not in entry:
                raise ValueError(f"{name} lacks {patch} patch values at time {t}")
            kind, data = entry["value"]
            values = np.full(count, data, dtype=float) if kind == "uniform" else np.asarray(data, dtype=float)
            if values.shape != (count,) or not np.isfinite(values).all():
                raise ValueError(f"{name} has invalid {patch} patch values at time {t}")
            return values
        phi = patch_values("phi.air")
        alpha = patch_values("alpha.air")
        pressure = patch_values("p")
        temperature = patch_values("T.air")
        if (temperature <= 0).any() or (pressure <= 0).any():
            raise ValueError(f"nonphysical air density inputs at time {t}")
        result.append((t, float(np.sum(phi * alpha * pressure / (gas_constant * temperature)))))
    return result


def parse_euler_observables(case_dir: Path, admission: GenericFlowSettingsAdmission,
                            patches: Mapping[str, str], mesh: Mapping[str, Any],
                            face_areas: np.ndarray, log_text: str) -> tuple[str | None, dict[str, Any], tuple[str, ...]]:
    v = admission.values
    final_time, max_co, min_alpha, max_alpha, _rows, _complete = parse_euler_log(log_text)
    keys = ("mean_gas_holdup", "max_gas_holdup", "superficial_gas_velocity_m_s",
            "mean_liquid_velocity_m_s", "max_liquid_velocity_m_s", "gas_mass_flow_in_kg_s",
            "gas_mass_flow_out_kg_s", "gas_mass_imbalance_rel", "liquid_volume_drift_rel",
            "pressure_drop_pa", "final_time_s", "max_courant_number",
            "dispersion_gas_holdup", "mean_upward_liquid_velocity_m_s")
    obs: dict[str, Any] = dict.fromkeys(keys)
    errors: list[str] = []
    obs["final_time_s"] = final_time
    obs["max_courant_number"] = max_co
    obs["max_gas_holdup"] = max_alpha
    # The spec's reference (cross-section/sparger area) is not defined for an arbitrary checked mesh, so this is
    # the input patch flux, labelled as derived from the inputs and not measured.
    obs["superficial_gas_velocity_m_s"] = v["inlet_alpha_gas"] * v["inlet_gas_velocity_m_s"]
    obs["superficial_gas_velocity_basis"] = ("derived from inputs (inlet_alpha_gas × inlet_gas_velocity_m_s "
                                             "on the inlet patch); not measured")
    if v["temperature_limiter"] == "limitTemperature":
        low, high = temperature_limits(v)
        # Disclosed, not hidden: how often the isothermal temperature bound actually clamped energy.
        phases = temperature_limit_counts(log_text)
        obs["temperature_limit"] = {"min_k": low, "max_k": high, "phases": phases}
        # An active clamp changes the energy solution, and absent telemetry must never read as zero clamps.
        for phase in ("air", "water"):
            entry = phases.get(phase)
            if entry is None:
                errors.append(f"limitTemperature is on but the solver log has no limitTemperature lines for phase "
                              f"{phase}; clamp counts are unknown")
            elif entry["nonfinite_events"] > 0:
                errors.append(f"limitTemperature reported a non-finite unlimited temperature for phase {phase} in "
                              f"{entry['nonfinite_events']} report lines; the energy solution diverged")
            elif entry["clamp_events"] > 0:
                errors.append(f"limitTemperature clamped phase {phase} temperatures in {entry['clamp_events']} "
                              f"report lines (max {entry['max_limited_cells']} limited cells); the energy solution "
                              f"was altered by the bound")
    obs["pressure_drop_kind"] = "p_rgh"
    obs["pressure_drop_label"] = "Time-averaged inlet-to-outlet p_rgh drop"
    if max_co is None:
        errors.append("solver log has no Courant-number maximum")
    if min_alpha is not None and (min_alpha < ALPHA_MIN or max_alpha is not None and max_alpha > ALPHA_MAX):
        errors.append("alpha.air exceeded the physical [-0.001, 1.001] bound")
    if final_time is None:
        errors.append("solver log has no final simulated time")
        return None, obs, tuple(errors)
    start, end = float(v["averaging_start_s"]), float(v["end_time_s"])
    interval = float(v["write_interval_s"]) + float(v["max_delta_t_s"])
    def samples(func: str, filename: str) -> tuple[list[tuple[float, float]], float | None]:
        measured = _function_samples(case_dir, func, filename, start, end)
        return measured, _window_mean(measured, start, end, interval)
    holdup, holdup_mean = samples("gasHoldup", "volFieldValue.dat")
    if holdup_mean is not None:
        obs["mean_gas_holdup"] = holdup_mean
        if not all(ALPHA_MIN <= value <= ALPHA_MAX for _, value in holdup):
            errors.append("time-averaged gasHoldup samples exceeded physical bounds")
    else:
        errors.append("time-averaged gasHoldup postProcessing samples are missing or have insufficient coverage")
    _liquid_speed, liquid_speed_mean = samples("liquidSpeedAverage", "volFieldValue.dat")
    if liquid_speed_mean is not None:
        obs["mean_liquid_velocity_m_s"] = liquid_speed_mean
        obs["mean_liquid_velocity_basis"] = "volume average of |U.water| over the whole domain, headspace included"
    else:
        errors.append("time-averaged liquid speed samples are missing or have insufficient coverage")
    _inlet_p, inlet_p_mean = samples("inletp_rgh", "surfaceFieldValue.dat")
    _outlet_p, outlet_p_mean = samples("outletp_rgh", "surfaceFieldValue.dat")
    if inlet_p_mean is not None and outlet_p_mean is not None:
        obs["pressure_drop_pa"] = inlet_p_mean - outlet_p_mean
    else:
        errors.append("time-averaged inlet/outlet p_rgh samples are missing or have insufficient coverage")
    # Field values at the reconstructed final time are measured using checked cell volumes.
    time_dirs = sorted((p for p in case_dir.iterdir() if p.is_dir() and _numeric_dir(p) is not None),
                       key=lambda p: _numeric_dir(p) or 0)
    final_dir = time_dirs[-1] if time_dirs else None
    field_time = _numeric_dir(final_dir) if final_dir is not None else None
    if final_dir is None or field_time is None:
        if min_alpha is None:
            errors.append("alpha.air bounds unavailable: solver log has no alpha telemetry and written fields are unavailable")
        errors.append("latest written volume fields are missing")
        return str(final_time), obs, tuple(errors)
    obs["field_sample_time_s"] = field_time
    centres, areas = face_geometry(mesh["points"], mesh["faces"])
    _cells, volumes = cell_geometry(dict(mesh), centres, areas)
    def field(name: str, *, vector: bool = False, base: Path = final_dir) -> np.ndarray:
        parsed = parse_foam_field((base / name).read_text(encoding="utf-8"), vector=vector)["internalField"]
        if parsed is None:
            raise ValueError(f"{name} lacks internalField")
        kind, data = parsed
        arr = np.asarray(data, dtype=float)
        if kind == "uniform":
            arr = np.broadcast_to(arr, (len(volumes), 3) if vector else (len(volumes),))
        if arr.shape != ((len(volumes), 3) if vector else (len(volumes),)):
            raise ValueError(f"{name} cell count mismatch")
        return arr
    try:
        alpha_dirs = [directory for directory in time_dirs if (directory / "alpha.air").is_file()]
        if min_alpha is None and not alpha_dirs:
            errors.append("alpha.air bounds unavailable: solver log has no alpha telemetry or written fields")
        else:
            obs["alpha_bounds_basis"] = ("solver log alpha.air minimum and maximum and all written alpha.air internal fields"
                                         if min_alpha is not None else
                                         "all written alpha.air internal fields (solver log has no alpha telemetry)")
        for directory in alpha_dirs:
            written_alpha = field("alpha.air", base=directory)
            if not np.isfinite(written_alpha).all() or (written_alpha < ALPHA_MIN).any() or (written_alpha > ALPHA_MAX).any():
                errors.append(f"alpha.air field at time {directory.name} exceeds [-0.001, 1.001] or is non-finite")
        if field_time > final_time + 1e-8 or final_time - field_time > interval + 1e-8:
            errors.append("latest written volume fields are outside the write interval")
            return str(final_time), obs, tuple(errors)
        alpha = field("alpha.air")
        water = field("U.water", vector=True)
        if (alpha < ALPHA_MIN).any() or (alpha > ALPHA_MAX).any():
            errors.append("final alpha.air field exceeds [-0.001, 1.001]")
        obs["max_gas_holdup"] = float(max(max_alpha or 0, np.max(alpha)))
        speeds = np.linalg.norm(water, axis=1)
        alpha_water = 1 - alpha
        liquid_weight = volumes * (1 - alpha)
        liquid_cells = alpha_water >= MIN_LIQUID_ALPHA_FOR_VELOCITY
        if liquid_cells.any():
            obs["max_liquid_velocity_m_s"] = float(np.max(speeds[liquid_cells]))
            obs["max_liquid_velocity_basis"] = f"cells with alpha.water >= {MIN_LIQUID_ALPHA_FOR_VELOCITY}"
        # Written fields are integrated with the same window and coverage rule as function samples.
        def mean_field(name: str, *, vector: bool = False) -> np.ndarray:
            measured = [(t, field(name, vector=vector, base=directory))
                        for directory in time_dirs if (t := _numeric_dir(directory)) is not None
                        and start <= t <= end]
            averaged = _window_mean(measured, start, end, interval)
            if averaged is None:
                raise ValueError(f"{name} written fields have insufficient averaging-window coverage")
            return averaged
        mean_alpha = mean_field("alpha.air")
        mean_water = mean_field("U.water", vector=True)
        mean_p_rgh = mean_field("p_rgh")
        obs["mean_p_rgh_pa"] = float(np.average(mean_p_rgh, weights=volumes))
        dispersion = mean_alpha < 0.5
        if dispersion.any():
            weights = volumes[dispersion]
            obs["dispersion_gas_holdup"] = float(np.average(mean_alpha[dispersion], weights=weights))
            g = np.asarray(v["gravity_m_s2"], dtype=float)
            upward = mean_water[dispersion] @ (-g / np.linalg.norm(g))
            rising = upward > 0
            liquid = weights * (1 - mean_alpha[dispersion])
            if rising.any():
                obs["mean_upward_liquid_velocity_m_s"] = float(np.average(upward[rising], weights=liquid[rising]))
        initial = field("alpha.air", base=case_dir / "0")
        initial_liquid = float(np.dot(volumes, 1 - initial))
        if initial_liquid > 0:
            obs["liquid_volume_drift_rel"] = float((liquid_weight.sum() - initial_liquid) / initial_liquid)
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f"volume-field observables unavailable: {exc}")
    try:
        inlet_patch = patches["inlet"]
        outlet_patch = patches["outlet"]
        inlet_mass_mean = _window_mean(_gas_mass_samples(case_dir, time_dirs, inlet_patch,
            mesh["patches"][inlet_patch][1], start, end), start, end, interval)
        outlet_mass_mean = _window_mean(_gas_mass_samples(case_dir, time_dirs, outlet_patch,
            mesh["patches"][outlet_patch][1], start, end), start, end, interval)
    except (OSError, ValueError, KeyError) as exc:
        inlet_mass_mean = outlet_mass_mean = None
        errors.append(f"gas mass flux unavailable: {exc}")
    if inlet_mass_mean is not None and outlet_mass_mean is not None:
        incoming, outgoing = -inlet_mass_mean, outlet_mass_mean
        obs["gas_mass_flow_in_kg_s"] = incoming
        obs["gas_mass_flow_out_kg_s"] = outgoing if outgoing >= 0 else None
        if outgoing < 0:
            errors.append("outlet gas backflow: time-averaged outlet gas mass flow is negative")
        if incoming > 0 and outgoing >= 0:
            obs["gas_mass_imbalance_rel"] = (incoming - outgoing) / incoming
        if incoming <= 0:
            errors.append("inlet gas mass flux does not establish a positive inflow")
        obs["gas_mass_flow_basis"] = ("time-weighted sum of written phi.air × alpha.air × "
                                      "p/(R_specific × T.air) per patch face; molWeight from case thermophysicalProperties.air")
    else:
        errors.append("inlet/outlet written gas mass-flux samples are missing or have insufficient coverage")
    drift, imbalance = obs["liquid_volume_drift_rel"], obs["gas_mass_imbalance_rel"]
    if drift is not None and math.isfinite(drift) and abs(drift) > MAX_LIQUID_VOLUME_DRIFT:
        errors.append(f"liquid volume drift {drift:.3g} is outside the ±{MAX_LIQUID_VOLUME_DRIFT:g} conservation band")
    if imbalance is not None and math.isfinite(imbalance) and abs(imbalance) > MAX_GAS_MASS_IMBALANCE:
        errors.append(f"gas mass imbalance {imbalance:.3g} is outside the ±{MAX_GAS_MASS_IMBALANCE:g} conservation band")
    required = ("mean_gas_holdup", "max_gas_holdup", "mean_liquid_velocity_m_s",
                "max_liquid_velocity_m_s", "gas_mass_flow_in_kg_s", "gas_mass_flow_out_kg_s",
                "gas_mass_imbalance_rel", "liquid_volume_drift_rel", "pressure_drop_pa",
                "final_time_s", "max_courant_number")
    for key in required:
        value = obs[key]
        if value is None or not math.isfinite(value):
            errors.append(f"required measurement {key} is missing or non-finite")
    return str(final_time), obs, tuple(errors)


def _numeric_dir(path: Path) -> float | None:
    try:
        value = float(path.name)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _native_turbulence(choice: str) -> str:
    if choice not in _TURBULENCE_MODELS:
        return ""
    return " (" + ", ".join(
        f"{phase} {model}" + "".join(f" {key} {value:g}" for key, value in coefficients.items())
        for phase, (model, coefficients) in _TURBULENCE_MODELS[choice].items()) + ")"


def euler_coverage(admission: GenericFlowSettingsAdmission, mesh_run_id: str,
                   mesh_run_record: Mapping[str, Any], mesh_setup: Mapping[str, Any],
                   patches: Mapping[str, str]) -> dict[str, Any]:
    v = admission.values
    mapping = mesh_setup.get("mapping") or {}
    body = "" if mapping.get("solid_id") else ", no internal body"
    domain = {"kind": "checked_spec_478_mesh", "mesh_run_id": mesh_run_id,
              "cells": (mesh_run_record.get("mesh") or {}).get("cells"), "patches": dict(patches),
              "enclosure_id": mapping.get("enclosure_id"), "solid_id": mapping.get("solid_id")}
    modelled = ("transient Euler-Euler air-water flow with isothermal initial and boundary temperatures; "
                f"drag={v['drag_model']}, virtual mass Cvm={v['virtual_mass_coeff']}, "
                f"lift={v['lift_model']}, turbulent dispersion={v['turbulent_dispersion_model']}, "
                f"turbulence={v['two_phase_turbulence']}{_native_turbulence(v['two_phase_turbulence'])}; phase heat transfer is not validated; "
                + (f"phase temperatures bounded by limitTemperature to [{temperature_limits(v)[0]:g}, "
                   f"{temperature_limits(v)[1]:g}] K" if v["temperature_limiter"] == "limitTemperature"
                   else "phase temperatures unbounded"))
    regime = bubble_regime(v)
    closures = regime.get("closures", {})
    outside = any(item["status"] == "outside" for item in closures.values())
    ranges = " ".join(f"{name.removesuffix('_model').replace('_', ' ')} {item['model']}: {item['status']} "
                      f"(range: {item['range']})." for name, item in closures.items())
    validity = ("two Newtonian phases; one fixed bubble size; bubble break-up and coalescence are not modelled "
                f"(Spec 507); no validated interphase heat or mass transfer. {regime['summary']} {ranges}").strip()
    entries = [
        {"id": "solved_domain", "category": "solved_domain", "label": "solved domain", "state": "known",
         "status": "covered", "detail": f"checked Spec 478 mesh {mesh_run_id}{body}; patches {dict(patches)}",
         "source": f"candidate_digest {mesh_run_record.get('candidate_digest')}", "affected_outputs": []},
        {"id": "modelled_physics", "category": "modelled_physics", "label": "modelled physics", "state": "known",
         "status": "covered", "detail": modelled, "source": admission.setup_digest, "affected_outputs": []},
    ]
    for effect in ("population_balance_polydispersity", "interphase_mass_transfer",
                   "free_surface_interface_tracking", "thermal_heat_transfer", "wall_roughness",
                   "non_newtonian_rheology", "radiation", "conjugate_heat_transfer"):
        entries.append({"id": f"unmodelled.{effect}", "category": "unmodelled_physics",
                        "label": effect.replace("_", " "), "state": "known", "status": "skipped",
                        "detail": f"{effect} is outside this isothermal two-phase solver contract",
                        "source": admission.setup_digest, "affected_outputs": []})
    entries.extend((
        {"id": "wider_component", "category": "wider_component", "label": "wider component", "state": "unknown",
         "status": "missing", "detail": "unmapped bodies and connected piping are excluded from the checked fluid mesh",
         "source": f"mesh_run_id {mesh_run_id}", "affected_outputs": []},
        {"id": "required_inputs", "category": "required_inputs", "label": "required inputs", "state": "known",
         "status": "none", "detail": "supported native settings and run limits were validated before execution",
         "source": admission.setup_digest, "affected_outputs": []},
        {"id": "validity_range", "category": "validity_range", "label": "solver assumptions", "state": "known",
         "status": "out_of_range" if outside else "covered", "detail": validity,
         "source": admission.setup_digest, "affected_outputs": []},
    ))
    return {"state": "known", "reason": None, "basis": "verified", "scope": {
        "domain": domain, "physics": {"phase": "gas_liquid_two_phase", "time": "transient",
        "solver_mode": "twoPhaseEulerFoam", "simulationType": v["two_phase_turbulence"],
        "heat_transfer": False}}, "entries": entries}


def execute_euler_euler(
    admission: GenericFlowSettingsAdmission, *, mesh_run_id: str,
    mesh_run_record: Mapping[str, Any], mesh_setup: Mapping[str, Any],
    mesh_case_dir: Path, case_dir: Path, current_candidate_digest: str,
    current_mesh_setup_digest: str, expected_setup_digest: str | None = None,
    registry_path: Path | None = None, cancel: Event | None = None,
    on_log: Callable[[str, str], None] | None = None,
    on_residual: Callable[[IterationResiduals], None] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> GenericFlowExecution:
    """Use the Spec 491 mesh trust boundary and shared limits for every pinned tool."""
    case_dir = Path(case_dir).resolve()
    v = admission.values
    identity: dict[str, Any] = {"solver_mode": "twoPhaseEulerFoam", "settings": {"values": dict(v), "sources": dict(admission.sources)},
                "setup_digest": admission.setup_digest, "mesh_run_id": mesh_run_id,
                "candidate_digest": current_candidate_digest, "mesh_setup_digest": current_mesh_setup_digest}
    def refused(*reasons: str, **extras: Any) -> GenericFlowExecution:
        return GenericFlowExecution(status="refused", reasons=reasons, **identity, **extras)
    if expected_setup_digest is not None and admission.setup_digest != expected_setup_digest:
        return refused("setup_digest mismatch: settings changed since requested")
    if case_dir.exists() and any(case_dir.iterdir()):
        return refused("case directory is not empty; execution requires a fresh case directory")
    try:
        patches, mesh, _centres, face_areas, verified = verify_checked_mesh(
            mesh_run_record, mesh_setup, mesh_case_dir,
            current_candidate_digest=current_candidate_digest,
            current_mesh_setup_digest=current_mesh_setup_digest)
        dictionaries = euler_euler_dictionaries(admission, patches, mesh, face_areas)
    except ValueError as exc:
        return refused(str(exc))
    coverage = euler_coverage(admission, mesh_run_id, mesh_run_record, mesh_setup, patches)
    processors = int(v["processors"])
    needed = ["openfoam_twophaseeulerfoam", "openfoam_postprocess"]
    if v["initial_liquid_fill_fraction"] < 1:
        needed.append("openfoam_setfields")
    if processors > 1:
        needed.extend(PARALLEL_TOOLS)
    try:
        resolved = {name: resolve_tool(name, registry_path) for name in needed}
    except ToolRegistryError as exc:
        return refused(f"{exc.code}: {exc}", patches=patches, coverage=coverage)
    versions = {name: info["version_pin"] for name, info in resolved.items()}
    mpi_args = mpi_solver_args(resolved["openfoam_twophaseeulerfoam"], processors, case_dir) if processors > 1 else []
    if processors > 1 and not Path(mpi_args[2]).is_file():
        return refused("MPI Pstream library is missing", patches=patches, coverage=coverage, tool_versions=versions)
    if cancel is not None and cancel.is_set():
        return refused("CANCELLED", patches=patches, coverage=coverage, tool_versions=versions)
    dst = case_dir / "constant" / "polyMesh"
    dst.mkdir(parents=True, exist_ok=True)
    for name in POLYMESH_FILES:
        (dst / name).write_bytes(verified[name])
        if hashlib.sha256((dst / name).read_bytes()).digest() != hashlib.sha256(verified[name]).digest():
            return refused(f"constant/polyMesh/{name} digest mismatch after copy")
    for relative, content in dictionaries.items():
        target = case_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    files = {path.relative_to(case_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(case_dir.rglob("*")) if path.is_file()}
    wall = float(v["wall_seconds"])
    started = time.monotonic()
    wall_warned = False
    tool_runs: list[dict[str, Any]] = []
    def run_step(tool_id: str, args: list[str], log_name: str) -> tuple[Any, str]:
        nonlocal wall_warned
        elapsed = time.monotonic() - started
        remaining = wall - elapsed
        if remaining <= 0 and not wall_warned:
            wall_warned = True
            if on_log is not None:
                on_log(tool_id, f"warning: elapsed {elapsed:.1f}s reached {wall:g}s (continuing; no clock-triggered stop)")
        warn_after = remaining if remaining > 0 else wall
        pending = ""
        current_block = ""
        live_step = 0

        def emit_block() -> None:
            nonlocal current_block, live_step
            if _TIME.search(current_block):
                parse_euler_log(current_block, on_progress, on_residual, iteration_offset=live_step)
                live_step += 1
            current_block = ""

        def forward(chunk: str) -> None:
            nonlocal pending, current_block
            if on_log:
                on_log(tool_id, chunk)
            if tool_id not in {"openfoam_twophaseeulerfoam", "openfoam_mpiexec"}:
                return
            pending += chunk
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                if line.startswith("Time = ") and current_block:
                    emit_block()
                current_block += line + "\n"
                if line.strip() == "End":
                    emit_block()

        step_kwargs: dict[str, Any] = {
            "cancel": cancel,
            "on_stdout": forward,
            "limits": generic_flow_run_limits(admission, case_dir, warn_after),
        }
        if on_log is not None:
            step_kwargs["on_wall_warning"] = lambda threshold, measured, tool_id=tool_id: on_log(
                tool_id, f"warning: elapsed {measured:.1f}s reached {threshold:g}s (continuing; no clock-triggered stop)"
            )
        result = run_tool(tool_id, args, case_dir, warn_after, registry_path, **step_kwargs)
        if pending:
            current_block += pending
        if current_block:
            emit_block()
        output = result.stdout + result.stderr
        (case_dir / log_name).write_text(output, encoding="utf-8")
        tool_runs.append({"tool": tool_id, "log": log_name,
                          "log_sha256": hashlib.sha256(output.encode()).hexdigest(),
                          "returncode": result.returncode, "code": result.code,
                          "usage": result.usage, "survivors": list(result.survivors)})
        return result, output
    def failure(result: Any, tool_id: str) -> str | None:
        if result.limit is not None or result.code is not None or result.returncode != 0:
            return f"{tool_id}: {result.code or f'exit_{result.returncode}'}"
        if result.survivors:
            return f"{tool_id}: processes remained in its session"
        if cancel is not None and cancel.is_set():
            return "CANCELLED"
        return None
    common = {"patches": patches, "coverage": coverage, "tool_versions": versions,
              "tool_runs": tuple(tool_runs), "files": files}
    try:
        if v["initial_liquid_fill_fraction"] < 1:
            res, _ = run_step("openfoam_setfields", ["-case", str(case_dir)], "setFields.log")
            if reason := failure(res, "openfoam_setfields"):
                return refused(reason, **{**common, "tool_runs": tuple(tool_runs), "limit": res.limit})
            alpha_file = case_dir / "0" / "alpha.air"
            files["0/alpha.air"] = hashlib.sha256(alpha_file.read_bytes()).hexdigest()
        if processors > 1:
            res, _ = run_step("openfoam_decomposepar", ["-case", str(case_dir)], "decomposePar.log")
            if reason := failure(res, "openfoam_decomposepar"):
                return refused(reason, **{**common, "tool_runs": tuple(tool_runs), "limit": res.limit})
        tool = "openfoam_mpiexec" if processors > 1 else "openfoam_twophaseeulerfoam"
        args = mpi_args if processors > 1 else ["-case", str(case_dir)]
        res, log_text = run_step(tool, args, "twoPhaseEulerFoam.log")
        final_time, max_co, alpha_min, alpha_max, rows, complete = parse_euler_log(log_text)
        if reason := failure(res, tool):
            return refused(reason, **{**common, "tool_runs": tuple(tool_runs), "limit": res.limit,
                                      "iterations": rows, "observable_errors": (reason,)})
        if not complete or final_time is None or not _reached_end(
                log_text, final_time, float(v["end_time_s"]), float(v["delta_t_s"])):
            return refused("solver did not report completed end_time_s", **{**common, "tool_runs": tuple(tool_runs),
                           "iterations": rows})
        if alpha_min is not None and (alpha_min < ALPHA_MIN or alpha_max is not None and alpha_max > ALPHA_MAX):
            return refused("alpha.air exceeded physical bounds", **{**common, "tool_runs": tuple(tool_runs),
                           "iterations": rows})
        if processors > 1:
            res, _ = run_step("openfoam_reconstructpar", ["-case", str(case_dir)], "reconstructPar.log")
            if reason := failure(res, "openfoam_reconstructpar"):
                return refused(reason, **{**common, "tool_runs": tuple(tool_runs), "limit": res.limit,
                                          "iterations": rows})
            drop_processor_copies(case_dir)
        res, _ = run_step("openfoam_postprocess", ["-case", str(case_dir), "-dict", "system/postProcessDict",
            "-fields", "(alpha.air alpha.water U.water p_rgh phi.air phi.water)"], "postProcess.log")
        if reason := failure(res, "openfoam_postprocess"):
            return refused(reason, **{**common, "tool_runs": tuple(tool_runs), "limit": res.limit,
                                      "iterations": rows, "observable_errors": (reason,)})
    except TimeoutError as exc:
        return refused(str(exc), **{**common, "tool_runs": tuple(tool_runs),
                                    "limit": {"name": "wall_seconds", "value": wall}})
    final_label, obs, errors = parse_euler_observables(case_dir, admission, patches, mesh, face_areas, log_text)
    if max_co is not None:
        obs["max_courant_number"] = max_co
    if errors:
        return refused(*errors, **{**common, "tool_runs": tuple(tool_runs), "iterations": rows,
                                   "observables": obs, "observable_errors": errors})
    return GenericFlowExecution(status="finished", **identity, patches=patches,
                                tool_versions=versions, tool_runs=tuple(tool_runs), files=files,
                                iterations=rows, final_time=final_label, observables=obs,
                                observable_errors=errors, coverage=coverage)
