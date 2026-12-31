"""Typed native OpenFOAM v2412 settings contract for generic flow and heat transfer (spec 491).

One contract serves the UI, the assistant (Hermes tools), and the execution runner:
every editable setting has native-domain bounds, a unit, its OpenFOAM dictionary
target, and per-field source attribution (``default``, ``local_model``, ``chat``,
``user``). Deferred native OpenFOAM settings are explicitly refused for both user and
AI with reasons until their own validation contracts land in later slices.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.modules.bluecad.cfd_pipe.casegen import MAX_PROCESSORS
from app.modules.bluecad.cfd_pipe.mesh_limits import (
    LIMIT_FIELDS,
    MIB,
    SOURCES,
    HostReadings,
    host_ceilings,
)
from app.modules.bluecad.cfd_pipe.snappy_settings import LABEL_MAX, PATCH_ROLES
from app.modules.bluecad.registry import RunLimits

GENERIC_FLOW_SETTINGS_VERSION = "bluecad_generic_flow_settings_v1"
SOLVER_MODES = ("simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam")
SIMULATION_TYPES = ("laminar", "RAS")
RAS_MODELS = ("kOmegaSST", "kEpsilon")
INLET_SPECS = ("volumetric_flow_rate", "mean_velocity")
THERMAL_MODES = ("adiabatic", "fixed_temperature", "fixed_heat_flux")
CONVECTION_SCHEMES = ("bounded Gauss upwind", "bounded Gauss linearUpwind grad(U)")
WALL_ROLES = ("enclosure_wall", "solid_wall")

Check = Callable[[Any], bool]


def _any_finite(_value: float) -> bool:
    return True


def _gt(low: float) -> Check:
    return lambda value: value > low


def _ge(low: float) -> Check:
    return lambda value: value >= low


def _closed(low: float, high: float) -> Check:
    return lambda value: low <= value <= high


def _half_open_hi(low: float, high: float) -> Check:
    return lambda value: low < value <= high


@dataclass(frozen=True)
class GenericFlowField:
    section: str
    dictionary: str
    default: Any
    unit: str
    kind: str  # "enum", "int", "real", "real3"
    domain: str
    valid: Check
    choices: tuple[str, ...] | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    applies_when: dict[str, Any] | None = None
    description: str | None = None


SETTING_FIELDS: dict[str, GenericFlowField] = {
    # Solver & turbulence
    "solver_mode": GenericFlowField(
        "solver", "system/controlDict", "simpleFoam", "solver", "enum",
        "simpleFoam, buoyantBoussinesqSimpleFoam, or twoPhaseEulerFoam", lambda v: v in SOLVER_MODES, choices=SOLVER_MODES,
    ),
    "simulationType": GenericFlowField(
        "turbulence", "constant/turbulenceProperties", "RAS", "mode", "enum",
        "laminar or RAS", lambda v: v in SIMULATION_TYPES, choices=SIMULATION_TYPES,
    ),
    "RASModel": GenericFlowField(
        "turbulence", "constant/turbulenceProperties", "kOmegaSST", "model", "enum",
        "kOmegaSST or kEpsilon", lambda v: v in RAS_MODELS, choices=RAS_MODELS,
        applies_when={"simulationType": "RAS"},
    ),
    "inlet_turbulence_intensity": GenericFlowField(
        "turbulence", "0/k", 0.05, "dimensionless", "real",
        "0.001 to 0.5", _closed(0.001, 0.5), minimum=0.001, maximum=0.5,
        applies_when={"simulationType": "RAS"},
    ),
    "inlet_mixing_length_m": GenericFlowField(
        "turbulence", "0/omega, 0/epsilon", 0.01, "m", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"simulationType": "RAS"},
    ),
    # Fluid & Boussinesq reference scalars
    "nu": GenericFlowField(
        "fluid", "constant/transportProperties", 1.004e-6, "m2/s", "real",
        "> 0", _gt(0.0), minimum=0.0,
    ),
    "rho_ref": GenericFlowField(
        "fluid", "postProcessing/forces", 998.2, "kg/m3", "real",
        "> 0", _gt(0.0), minimum=0.0,
    ),
    "cp_j_kg_k": GenericFlowField(
        "fluid", "postProcessing/heatFlux", 4182.0, "J/(kg*K)", "real",
        "> 0", _gt(0.0), minimum=0.0,
    ),
    "beta": GenericFlowField(
        "fluid", "constant/transportProperties", 2.07e-4, "1/K", "real",
        ">= 0", _ge(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "TRef": GenericFlowField(
        "fluid", "constant/transportProperties", 293.15, "K", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "Pr": GenericFlowField(
        "fluid", "constant/transportProperties", 6.99, "dimensionless", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "Prt": GenericFlowField(
        "fluid", "constant/transportProperties", 0.85, "dimensionless", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "gravity_m_s2": GenericFlowField(
        "fluid", "constant/g", (0.0, 0.0, -9.81), "m/s2", "real3",
        "3 finite numbers", _any_finite,
        applies_when={"solver_mode": ["buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam"]},
    ),
    # Inlet patch BCs
    "inlet_spec": GenericFlowField(
        "inlet", "0/U", "mean_velocity", "mode", "enum",
        "volumetric_flow_rate or mean_velocity", lambda v: v in INLET_SPECS, choices=INLET_SPECS,
    ),
    "volumetric_flow_rate_m3_s": GenericFlowField(
        "inlet", "0/U", 1e-4, "m3/s", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"inlet_spec": "volumetric_flow_rate"},
    ),
    "inlet_velocity_m_s": GenericFlowField(
        "inlet", "0/U", 0.2, "m/s", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"inlet_spec": "mean_velocity"},
    ),
    "inlet_temperature_k": GenericFlowField(
        "inlet", "0/T", 293.15, "K", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    # Outlet patch BCs
    "outlet_pressure_pa": GenericFlowField(
        "outlet", "0/p, 0/p_rgh", 0.0, "Pa", "real",
        "finite number", _any_finite,
    ),
    # Enclosure wall patch BCs
    "enclosure_wall_thermal_mode": GenericFlowField(
        "enclosure_wall", "0/T, 0/alphat", "adiabatic", "mode", "enum",
        "adiabatic, fixed_temperature, or fixed_heat_flux", lambda v: v in THERMAL_MODES, choices=THERMAL_MODES,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "enclosure_wall_temperature_k": GenericFlowField(
        "enclosure_wall", "0/T", 293.15, "K", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam", "enclosure_wall_thermal_mode": "fixed_temperature"},
    ),
    "enclosure_wall_heat_flux_w_m2": GenericFlowField(
        "enclosure_wall", "0/T", 0.0, "W/m2", "real",
        "finite number", _any_finite,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam", "enclosure_wall_thermal_mode": "fixed_heat_flux"},
    ),
    # Solid wall patch BCs
    "solid_wall_thermal_mode": GenericFlowField(
        "solid_wall", "0/T, 0/alphat", "adiabatic", "mode", "enum",
        "adiabatic, fixed_temperature, or fixed_heat_flux", lambda v: v in THERMAL_MODES, choices=THERMAL_MODES,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "solid_wall_temperature_k": GenericFlowField(
        "solid_wall", "0/T", 313.15, "K", "real",
        "> 0", _gt(0.0), minimum=0.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_temperature"},
    ),
    "solid_wall_heat_flux_w_m2": GenericFlowField(
        "solid_wall", "0/T", 0.0, "W/m2", "real",
        "finite number", _any_finite,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux"},
    ),
    # Numerics
    "endTime": GenericFlowField(
        "numerics", "system/controlDict", 1000, "iterations", "int",
        ">= 1", _ge(1), minimum=1, maximum=LABEL_MAX,
    ),
    "writeInterval": GenericFlowField(
        "numerics", "system/controlDict", 1000, "iterations", "int",
        ">= 1", _ge(1), minimum=1, maximum=LABEL_MAX,
    ),
    "nNonOrthogonalCorrectors": GenericFlowField(
        "numerics", "system/fvSolution", 1, "iterations", "int",
        ">= 0", _ge(0), minimum=0, maximum=LABEL_MAX,
    ),
    "convection_scheme": GenericFlowField(
        "numerics", "system/fvSchemes", "bounded Gauss linearUpwind grad(U)", "scheme", "enum",
        "bounded Gauss upwind or bounded Gauss linearUpwind grad(U)",
        lambda v: v in CONVECTION_SCHEMES, choices=CONVECTION_SCHEMES,
    ),
    "relax_p": GenericFlowField(
        "numerics", "system/fvSolution", 0.3, "dimensionless", "real",
        "> 0 and <= 1", _half_open_hi(0.0, 1.0), minimum=0.0, maximum=1.0,
    ),
    "relax_U": GenericFlowField(
        "numerics", "system/fvSolution", 0.7, "dimensionless", "real",
        "> 0 and <= 1", _half_open_hi(0.0, 1.0), minimum=0.0, maximum=1.0,
    ),
    "relax_T": GenericFlowField(
        "numerics", "system/fvSolution", 0.7, "dimensionless", "real",
        "> 0 and <= 1", _half_open_hi(0.0, 1.0), minimum=0.0, maximum=1.0,
        applies_when={"solver_mode": "buoyantBoussinesqSimpleFoam"},
    ),
    "relax_turb": GenericFlowField(
        "numerics", "system/fvSolution", 0.7, "dimensionless", "real",
        "> 0 and <= 1", _half_open_hi(0.0, 1.0), minimum=0.0, maximum=1.0,
        applies_when={"simulationType": "RAS"},
    ),
    "residual_target": GenericFlowField(
        "numerics", "system/fvSolution", 1e-4, "dimensionless", "real",
        "1e-10 to 1e-1", _closed(1e-10, 1e-1), minimum=1e-10, maximum=1e-1,
    ),
    # Run limits & execution resources
    "wall_seconds": GenericFlowField(
        "limits", "run_limits", float(LIMIT_FIELDS["wall_seconds"].default), "s", "real",
        "10 to 43200", _closed(float(LIMIT_FIELDS["wall_seconds"].minimum), float(LIMIT_FIELDS["wall_seconds"].maximum or 43_200.0)),
        minimum=float(LIMIT_FIELDS["wall_seconds"].minimum), maximum=float(LIMIT_FIELDS["wall_seconds"].maximum or 43_200.0),
    ),
    "memory_mb": GenericFlowField(
        "limits", "run_limits", int(LIMIT_FIELDS["memory_bytes"].default) // MIB, "MiB", "int",
        ">= 256 and <= host ceiling", _ge(256), minimum=256,
    ),
    "disk_mb": GenericFlowField(
        "limits", "run_limits", int(LIMIT_FIELDS["disk_bytes"].default) // MIB, "MiB", "int",
        ">= 64 and <= host ceiling", _ge(64), minimum=64,
    ),
    "processors": GenericFlowField(
        "limits", "system/decomposeParDict", 1, "ranks", "int",
        f"1 to {MAX_PROCESSORS}", _closed(1, MAX_PROCESSORS), minimum=1, maximum=MAX_PROCESSORS,
    ),
}

# Added after the original fields so the old modes retain their canonical values and digests.
_EULER = {"solver_mode": "twoPhaseEulerFoam"}


def _euler_field(section: str, dictionary: str, default: Any, unit: str, kind: str,
                 domain: str, valid: Check, *, choices: tuple[str, ...] | None = None,
                 minimum: float | int | None = None, maximum: float | int | None = None,
                 applies_when: dict[str, Any] | None = None,
                 description: str | None = None) -> GenericFlowField:
    return GenericFlowField(section, dictionary, default, unit, kind, domain, valid, choices,
                            minimum, maximum, applies_when or _EULER, description)


SETTING_FIELDS.update({
    "gas_mol_weight_g_mol": _euler_field("phases", "constant/thermophysicalProperties.air", 28.9, "g/mol", "real", "> 0", _gt(0), minimum=0),
    "gas_mu_pa_s": _euler_field("phases", "constant/thermophysicalProperties.air", 1.84e-5, "Pa*s", "real", "> 0", _gt(0), minimum=0),
    "gas_cp_j_kg_k": _euler_field("phases", "constant/thermophysicalProperties.air", 1007.0, "J/(kg*K)", "real", "> 0", _gt(0), minimum=0),
    "gas_pr": _euler_field("phases", "constant/thermophysicalProperties.air", 0.7, "dimensionless", "real", "> 0", _gt(0), minimum=0),
    "liquid_rho0_kg_m3": _euler_field("phases", "constant/thermophysicalProperties.water", 998.2, "kg/m3", "real", "> 0", _gt(0), minimum=0),
    "liquid_mu_pa_s": _euler_field("phases", "constant/thermophysicalProperties.water", 1.002e-3, "Pa*s", "real", "> 0", _gt(0), minimum=0),
    "liquid_cv_j_kg_k": _euler_field("phases", "constant/thermophysicalProperties.water", 4182.0, "J/(kg*K)", "real", "> 0", _gt(0), minimum=0),
    "liquid_pr": _euler_field("phases", "constant/thermophysicalProperties.water", 7.0, "dimensionless", "real", "> 0", _gt(0), minimum=0),
    "surface_tension_n_m": _euler_field("phases", "constant/phaseProperties", 0.072, "N/m", "real", "> 0", _gt(0), minimum=0),
    "diameter_model": _euler_field("phases", "constant/phaseProperties", "constant", "model", "enum", "constant, isothermal, or IATE", lambda v: v in ("constant", "isothermal", "IATE"), choices=("constant", "isothermal", "IATE")),
    "bubble_diameter_m": _euler_field("phases", "constant/phaseProperties", 0.004, "m", "real", "0.0001 to 0.05", _closed(1e-4, .05), minimum=1e-4, maximum=.05),
    "iate_d_max_m": _euler_field("phases", "constant/phaseProperties", 0.01, "m", "real", "0.001 to 0.05", _closed(1e-3, .05), minimum=1e-3, maximum=.05, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_d_min_m": _euler_field("phases", "constant/phaseProperties", 1e-4, "m", "real", "1e-5 to 0.01", _closed(1e-5, 1e-2), minimum=1e-5, maximum=1e-2, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_residual_alpha": _euler_field("phases", "constant/phaseProperties", 1e-6, "dimensionless", "real", "1e-9 to 0.001", _closed(1e-9, 1e-3), minimum=1e-9, maximum=1e-3, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_source_wake_entrainment": _euler_field("phases", "constant/phaseProperties", "yes", "switch", "enum", "yes or no", lambda v: v in ("yes", "no"), choices=("yes", "no"), applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_source_random_coalescence": _euler_field("phases", "constant/phaseProperties", "yes", "switch", "enum", "yes or no", lambda v: v in ("yes", "no"), choices=("yes", "no"), applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_source_turbulent_breakup": _euler_field("phases", "constant/phaseProperties", "yes", "switch", "enum", "yes or no", lambda v: v in ("yes", "no"), choices=("yes", "no"), applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_cwe": _euler_field("phases", "constant/phaseProperties", 0.002, "dimensionless", "real", "0 to 0.1", _closed(0.0, 0.1), minimum=0.0, maximum=0.1, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_crc": _euler_field("phases", "constant/phaseProperties", 0.04, "dimensionless", "real", "0 to 1", _closed(0.0, 1.0), minimum=0.0, maximum=1.0, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_c": _euler_field("phases", "constant/phaseProperties", 3.0, "dimensionless", "real", "0 to 30", _closed(0.0, 30.0), minimum=0.0, maximum=30.0, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_alpha_max": _euler_field("phases", "constant/phaseProperties", 0.75, "dimensionless", "real", "0.1 to 0.95", _closed(0.1, 0.95), minimum=0.1, maximum=0.95, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_cti": _euler_field("phases", "constant/phaseProperties", 0.085, "dimensionless", "real", "0 to 1", _closed(0.0, 1.0), minimum=0.0, maximum=1.0, applies_when={**_EULER, "diameter_model": "IATE"}),
    "iate_we_cr": _euler_field("phases", "constant/phaseProperties", 6.0, "dimensionless", "real", "1 to 100", _closed(1.0, 100.0), minimum=1.0, maximum=100.0, applies_when={**_EULER, "diameter_model": "IATE"}),
    "gas_residual_alpha": _euler_field("phases", "constant/phaseProperties", 0.01, "dimensionless", "real", "1e-6 to 0.1", _closed(1e-6, .1), minimum=1e-6, maximum=.1),
    "liquid_residual_alpha": _euler_field("phases", "constant/phaseProperties", 0.01, "dimensionless", "real", "1e-6 to 0.1", _closed(1e-6, .1), minimum=1e-6, maximum=.1),
    "drag_model": _euler_field("interphase", "constant/phaseProperties", "IshiiZuber", "model", "enum", "SchillerNaumann, IshiiZuber, or TomiyamaCorrelated", lambda v: v in ("SchillerNaumann", "IshiiZuber", "TomiyamaCorrelated"), choices=("SchillerNaumann", "IshiiZuber", "TomiyamaCorrelated")),
    "lift_model": _euler_field("interphase", "constant/phaseProperties", "Tomiyama", "model", "enum", "none, constantCoefficient, or Tomiyama", lambda v: v in ("none", "constantCoefficient", "Tomiyama"), choices=("none", "constantCoefficient", "Tomiyama")),
    "lift_coeff": _euler_field("interphase", "constant/phaseProperties", 0.5, "dimensionless", "real", "-0.5 to 0.5", _closed(-.5, .5), minimum=-.5, maximum=.5, applies_when={**_EULER, "lift_model": "constantCoefficient"}),
    "virtual_mass_coeff": _euler_field("interphase", "constant/phaseProperties", 0.5, "dimensionless", "real", "0 to 1", _closed(0, 1), minimum=0, maximum=1),
    "turbulent_dispersion_model": _euler_field("interphase", "constant/phaseProperties", "Burns", "model", "enum", "none or Burns", lambda v: v in ("none", "Burns"), choices=("none", "Burns")),
    "p_min_pa": _euler_field("interphase", "constant/phaseProperties", 10000.0, "Pa", "real", "1000 to 90000", _closed(1000, 90000), minimum=1000, maximum=90000),
    "two_phase_turbulence": _euler_field("phases", "constant/turbulenceProperties.air,water", "kEpsilonSato", "model", "enum", "laminar, kEpsilonSato, or mixtureKEpsilon", lambda v: v in ("laminar", "kEpsilonSato", "mixtureKEpsilon"), choices=("laminar", "kEpsilonSato", "mixtureKEpsilon")),
    "inlet_alpha_gas": _euler_field("two_phase_bc", "0/alpha.air", .5, "dimensionless", "real", "> 0 and <= 1", _half_open_hi(0, 1), minimum=0, maximum=1),
    "inlet_gas_velocity_m_s": _euler_field("two_phase_bc", "0/U.air", .02, "m/s", "real", "> 0", _gt(0), minimum=0),
    "inlet_liquid_velocity_m_s": _euler_field("two_phase_bc", "0/U.water", 0.0, "m/s", "real", ">= 0", _ge(0), minimum=0),
    # prghPressure gives gas that re-enters through the outlet free kinetic energy: a headspace vortex then grows without
    # bound and the time step collapses (Spec 502, Deen column after 21 s). prghTotalPressure takes it back.
    "outlet_pressure_condition": _euler_field("two_phase_bc", "0/p_rgh", "prghTotalPressure", "model", "enum", "prghTotalPressure or prghPressure", lambda v: v in ("prghTotalPressure", "prghPressure"), choices=("prghTotalPressure", "prghPressure")),
    "initial_liquid_fill_fraction": _euler_field("two_phase_bc", "system/setFieldsDict", .85, "fraction", "real", "> 0.1 and <= 1", _half_open_hi(.1, 1), minimum=.1, maximum=1),
    "operating_temp_k": _euler_field("two_phase_bc", "0/T.air,water", 293.15, "K", "real", "273.15 to 373.15", _closed(273.15, 373.15), minimum=273.15, maximum=373.15),
    "end_time_s": _euler_field("transient_numerics", "system/controlDict", 10.0, "s", "real", "> 0", _gt(0), minimum=0),
    "delta_t_s": _euler_field("transient_numerics", "system/controlDict", .005, "s", "real", "> 0 and <= end_time_s", _gt(0), minimum=0),
    "adjust_time_step": _euler_field("transient_numerics", "system/controlDict", "yes", "switch", "enum", "yes or no", lambda v: v in ("yes", "no"), choices=("yes", "no")),
    "max_co": _euler_field("transient_numerics", "system/controlDict", .5, "dimensionless", "real", "0.05 to 1", _closed(.05, 1), minimum=.05, maximum=1),
    "max_delta_t_s": _euler_field("transient_numerics", "system/controlDict", .05, "s", "real", ">= delta_t_s and <= end_time_s", _gt(0), minimum=0),
    "write_interval_s": _euler_field("transient_numerics", "system/controlDict", 1.0, "s", "real", "> 0 and <= end_time_s", _gt(0), minimum=0),
    "averaging_start_s": _euler_field("transient_numerics", "system/controlDict", 5.0, "s", "real", ">= 0 and < end_time_s", _ge(0), minimum=0),
    "n_outer_correctors": _euler_field("transient_numerics", "system/fvSolution", 3, "iterations", "int", "1 to 10", _closed(1, 10), minimum=1, maximum=10),
    "n_correctors": _euler_field("transient_numerics", "system/fvSolution", 1, "iterations", "int", "1 to 5", _closed(1, 5), minimum=1, maximum=5),
    "face_momentum": _euler_field("transient_numerics", "system/fvSolution", "yes", "switch", "enum", "yes or no", lambda v: v in ("yes", "no"), choices=("yes", "no")),
    "n_alpha_subcycles": _euler_field("transient_numerics", "system/fvSolution", 2, "iterations", "int", "1 to 8", _closed(1, 8), minimum=1, maximum=8),
    # MULES flux-limiter sweeps. OpenFOAM's own default of 3 leaves the limiter unconverged and alpha.air undershoots 0.
    "n_limiter_iterations": _euler_field("transient_numerics", "system/fvSolution", 10, "iterations", "int", "1 to 50", _closed(1, 50), minimum=1, maximum=50),
    # Phase energy is solved although the contract is isothermal; limitTemperature keeps both phase temperatures
    # within operating_temp_k ± the band so a spurious energy excursion cannot drive T.air (and perfectGas rho) negative.
    "iate_convection_scheme": _euler_field(
        "transient_numerics", "system/fvSchemes", "upwind", "scheme", "enum", "upwind or vanLeer",
        lambda v: v in ("upwind", "vanLeer"), choices=("upwind", "vanLeer"),
        applies_when={**_EULER, "diameter_model": "IATE"},
        description=("Convection scheme of the bubble-area field kappai.air. upwind never makes it negative but "
                     "smooths it more (first order); vanLeer, the scheme of the OpenFOAM tutorial, is sharper and "
                     "can diverge where there is almost no gas."),
    ),
    "temperature_limiter": _euler_field("transient_numerics", "constant/fvOptions", "limitTemperature", "model", "enum", "limitTemperature or none", lambda v: v in ("limitTemperature", "none"), choices=("limitTemperature", "none")),
    "temperature_limit_band_k": _euler_field("transient_numerics", "constant/fvOptions", 10.0, "K", "real", "0.1 to 100", _closed(.1, 100), minimum=.1, maximum=100, applies_when={**_EULER, "temperature_limiter": "limitTemperature"}),
})
_LOG = LIMIT_FIELDS["output_bytes"]
_LOG_MIN_MB, _LOG_MAX_MB = int(_LOG.minimum) // MIB, int(_LOG.maximum or 256 * MIB) // MIB
SETTING_FIELDS["log_mb"] = _euler_field(
    "limits", "run_limits", int(_LOG.default) // MIB, "MiB", "int", f"{_LOG_MIN_MB} to {_LOG_MAX_MB}",
    _closed(_LOG_MIN_MB, _LOG_MAX_MB), minimum=_LOG_MIN_MB, maximum=_LOG_MAX_MB,
)
EULER_FIELD_NAMES = frozenset(name for name, field in SETTING_FIELDS.items() if field.section in {
    "phases", "interphase", "two_phase_bc", "transient_numerics",
}) | {"log_mb"}
_EULER_SHARED = frozenset({"solver_mode", "gravity_m_s2", "outlet_pressure_pa",
                           "wall_seconds", "memory_mb", "disk_mb", "processors"})


def generic_flow_setting_active(name: str, solver_mode: str, diameter_model: str | None = None) -> bool:
    """Whether the selected solver consumes an editable native setting."""
    if name.startswith("iate_"):
        return solver_mode == "twoPhaseEulerFoam" and diameter_model == "IATE"
    if solver_mode == "twoPhaseEulerFoam":
        return name in EULER_FIELD_NAMES or name in _EULER_SHARED
    return name not in EULER_FIELD_NAMES

# Deferred OpenFOAM capabilities from Spec 491 Scope: refused for both user and AI.
DEFERRED_SETTINGS: dict[str, str] = {
    **{key: "Polydisperse population balances require the dedicated population-balance validation contract."
       for key in ("populationBalance", "velocityGroup", "coalescence", "breakup")},
    **{key: "Gas-liquid mass transfer and reacting species require a separate validation contract."
       for key in ("reactingTwoPhaseEulerFoam", "interphaseMassTransfer", "Higbie", "kLa")},
    **{key: "Free-surface VOF requires its own interface-tracking validation contract."
       for key in ("interFoam", "interIsoFoam")},
    **{key: "Wall lubrication and more than two phases require separate validation contracts."
       for key in ("wallLubrication", "Antal", "Frank", "multiphaseEulerFoam")},
    "multiphase_LES": "Multiphase LES requires a separate mesh-resolution and turbulence validation contract.",
    "non_isothermal_heat_transfer": "Gas-liquid heat-transfer validation requires a dedicated thermal contract.",
    "pimpleFoam": "Transient solvers require time-step and Courant-limit validation in a later 477 slice.",
    "buoyantPimpleFoam": "Transient thermal solvers require time-step and Courant-limit validation in a later 477 slice.",
    "LES": "LES/DES turbulence requires its own subgrid and mesh-resolution contract in a later 477 slice.",
    "DES": "LES/DES turbulence requires its own subgrid and mesh-resolution contract in a later 477 slice.",
    "LESModel": "LES/DES turbulence requires its own subgrid and mesh-resolution contract in a later 477 slice.",
    "MRFProperties": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "SRFProperties": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "MRF": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "SRF": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "omega_rad_s": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "rotation": "MRF/SRF rotating frames require frame-zone validation in a later 477 slice.",
    "fvOptions": "Free-form fvOptions and source zones are not editable; only the Euler temperature limiter writes "
                 "constant/fvOptions (temperature_limiter, temperature_limit_band_k). Porous or source zones need "
                 "their own source-zone contract in a later 477 slice.",
    "porosity": "Porous zones and fvOptions require their own source-zone contract in a later 477 slice.",
    "porousZones": "Porous zones and fvOptions require their own source-zone contract in a later 477 slice.",
    "transportModel": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "non_newtonian": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "CrossPowerLaw": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "HerschelBulkley": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "BirdCarreau": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "PowerLaw": "Non-Newtonian viscosity models require rheology validation in a later 477 slice.",
    "buoyantSimpleFoam": "Compressible buoyantSimpleFoam requires thermophysical validation in a later 477 slice.",
    "thermophysicalProperties": "Compressible thermophysical models require their own contract in a later 477 slice.",
    "chtMultiRegionSimpleFoam": "Conjugate solid-region heat transfer requires multi-region meshing in a later 477 slice.",
    "solid_region": "Conjugate solid-region heat transfer requires multi-region meshing in a later 477 slice.",
    "fvDOM": "Thermal radiation (fvDOM) requires radiative property and view-factor validation in a later 477 slice.",
    "radiation": "Thermal radiation (fvDOM) requires radiative property and view-factor validation in a later 477 slice.",
    "radiationProperties": "Thermal radiation (fvDOM) requires radiative property and view-factor validation in a later 477 slice.",
    "nutkRoughWallFunction": "Wall roughness functions require roughness-height validation in a later 477 slice.",
    "roughness_m": "Wall roughness functions require roughness-height validation in a later 477 slice.",
    "Ks": "Wall roughness functions require roughness-height validation in a later 477 slice.",
    "Cs": "Wall roughness functions require roughness-height validation in a later 477 slice.",
    "multi_body": "Arbitrary multi-body (>1 enclosed solid) meshes require multi-solid mapping in a later 477 slice.",
    "regions": "Multi-region meshes require conjugate/multi-body mapping in a later 477 slice.",
}


class GenericFlowSettingError(ValueError):
    """A setting value, source, or host ceiling that refuses admission; ``field`` names the setting."""

    def __init__(self, code: str, field: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {field}: {message}")
        self.code = code
        self.field = field
        self.detail = detail or {}


@dataclass(frozen=True)
class GenericFlowSettingsAdmission:
    values: dict[str, Any]
    sources: dict[str, str]
    setup_digest: str
    ceilings: dict[str, Any] | None = None


def _finite_number(name: str, value: Any, integer: bool) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int if integer else int | float):
        kind = "an integer" if integer else "a finite number"
        raise GenericFlowSettingError("SETTING_WRONG_TYPE", name, f"must be {kind}", {"value": value})
    if not integer:
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise GenericFlowSettingError("SETTING_NOT_FINITE", name, "must be finite", {"value": value})
        return float(value) + 0.0
    if value > LABEL_MAX:
        raise GenericFlowSettingError(
            "SETTING_OUT_OF_DOMAIN", name, f"exceeds the OpenFOAM label maximum {LABEL_MAX}", {"value": value}
        )
    return int(value)


def _checked_field(name: str, value: Any, spec: GenericFlowField) -> Any:
    if spec.kind == "enum":
        if not isinstance(value, str):
            raise GenericFlowSettingError("SETTING_WRONG_TYPE", name, "must be a string", {"value": value})
        if value in DEFERRED_SETTINGS:
            raise GenericFlowSettingError("SETTING_DEFERRED", name, DEFERRED_SETTINGS[value], {"value": value})
        if not spec.valid(value):
            raise GenericFlowSettingError(
                "SETTING_OUT_OF_DOMAIN", name, f"must be {spec.domain}", {"value": value, "choices": list(spec.choices or ())}
            )
        return value
    if spec.kind == "real3":
        if not isinstance(value, list | tuple) or len(value) != 3:
            raise GenericFlowSettingError("SETTING_WRONG_TYPE", name, "must be 3 finite numbers", {"value": value})
        return tuple(_finite_number(name, item, False) for item in value)
    integer = spec.kind == "int"
    number = _finite_number(name, value, integer)
    if not spec.valid(number):
        raise GenericFlowSettingError(
            "SETTING_OUT_OF_DOMAIN", name, f"must be {spec.domain} ({spec.unit})", {"value": number, "domain": spec.domain}
        )
    return number


def _canonical_value(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_canonical_value(item) for item in value]
    if isinstance(value, float):
        return 0.0 if value == 0.0 else value
    return value


def generic_flow_setup_digest(values: Mapping[str, Any]) -> str:
    """Deterministic SHA-256 digest of the canonical admitted generic flow settings."""
    canonical = {key: _canonical_value(values[key]) for key in sorted(values)}
    payload = json.dumps(
        {"version": GENERIC_FLOW_SETTINGS_VERSION, "values": canonical},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def admit_generic_flow_settings(
    values: Mapping[str, Any] | None,
    sources: Mapping[str, str] | None,
    *,
    host_readings: HostReadings | None = None,
    admitted_memory_bytes: int = 0,
    internal_body: bool = True,
    recorded: Mapping[str, Any] | None = None,
) -> GenericFlowSettingsAdmission:
    """Validate every native setting and run limit against bounds, cross-rules, and optional host ceilings.

    ``recorded`` (from ``recorded_defaults``) stands in for today's default of a setting that is not set.
    """
    values = dict(values or {})
    sources = dict(sources or {})
    keys = sorted(set(values) | set(sources))
    for key in keys:
        if key in DEFERRED_SETTINGS:
            raise GenericFlowSettingError("SETTING_DEFERRED", key, DEFERRED_SETTINGS[key], {"reason": DEFERRED_SETTINGS[key]})
        if key not in SETTING_FIELDS:
            raise GenericFlowSettingError("SETTING_UNKNOWN", key, "is not an editable generic CFD setting")
    mode = values.get("solver_mode", SETTING_FIELDS["solver_mode"].default)
    diameter_model = (
        values.get("diameter_model", (recorded or {}).get("diameter_model", SETTING_FIELDS["diameter_model"].default))
        if mode == "twoPhaseEulerFoam"
        else None
    )
    for key in keys:
        if not generic_flow_setting_active(key, mode, diameter_model):
            reason = (
                "is only consumed when solver_mode is twoPhaseEulerFoam and diameter_model is IATE"
                if key.startswith("iate_")
                else f"is not consumed by solver_mode {mode}"
            )
            raise GenericFlowSettingError("SETTING_INCONSISTENT", key, reason)

    ceilings = host_ceilings(host_readings, admitted_memory_bytes) if host_readings is not None else None
    admitted: dict[str, Any] = {}
    origin: dict[str, str] = {}
    for name, spec in SETTING_FIELDS.items():
        if not generic_flow_setting_active(name, mode, diameter_model):
            continue
        source = sources.get(name, "default" if name not in values else None)
        if source not in SOURCES or (source == "default") != (name not in values):
            raise GenericFlowSettingError(
                "SETTING_SOURCE_INVALID", name,
                "a set value needs its source: user, chat or local_model", {"source": source},
            )
        default = 101325.0 if name == "outlet_pressure_pa" and mode == "twoPhaseEulerFoam" else spec.default
        if recorded and name in recorded:
            default = recorded[name]
        admitted[name] = _checked_field(name, values.get(name, default), spec)
        origin[name] = source

    if not internal_body:  # before the cross-rules, so this refusal wins in every solver mode
        refuse_solid_wall_without_body(admitted)

    if ceilings is not None:
        memory_ceiling_mb = int(ceilings["memory_bytes"]) // MIB
        if admitted["memory_mb"] > memory_ceiling_mb:
            raise GenericFlowSettingError(
                "LIMIT_ABOVE_HOST_CEILING", "memory_mb",
                f"must be between {SETTING_FIELDS['memory_mb'].minimum} and {memory_ceiling_mb} MiB",
                {"value": admitted["memory_mb"], "minimum": SETTING_FIELDS["memory_mb"].minimum,
                 "maximum": memory_ceiling_mb},
            )
        disk_ceiling_mb = int(ceilings["disk_bytes"]) // MIB
        if admitted["disk_mb"] > disk_ceiling_mb:
            raise GenericFlowSettingError(
                "LIMIT_ABOVE_HOST_CEILING", "disk_mb",
                f"must be between {SETTING_FIELDS['disk_mb'].minimum} and {disk_ceiling_mb} MiB",
                {"value": admitted["disk_mb"], "minimum": SETTING_FIELDS["disk_mb"].minimum,
                 "maximum": disk_ceiling_mb},
            )

    if admitted["solver_mode"] == "simpleFoam":
        for role in WALL_ROLES:
            field = f"{role}_thermal_mode"
            if admitted[field] != "adiabatic":
                raise GenericFlowSettingError(
                    "SETTING_INCONSISTENT", field,
                    f"simpleFoam is isothermal and requires {field} == 'adiabatic'",
                    {"solver_mode": admitted["solver_mode"], field: admitted[field]},
                )

    if admitted["solver_mode"] == "twoPhaseEulerFoam":
        checks = (
            ("outlet_pressure_pa", admitted["outlet_pressure_pa"] > admitted["p_min_pa"], "must exceed p_min_pa"),
            ("delta_t_s", admitted["delta_t_s"] <= admitted["max_delta_t_s"], "must not exceed max_delta_t_s"),
            ("max_delta_t_s", admitted["max_delta_t_s"] <= admitted["end_time_s"], "must not exceed end_time_s"),
            ("write_interval_s", admitted["write_interval_s"] <= admitted["end_time_s"], "must not exceed end_time_s"),
            ("averaging_start_s", admitted["averaging_start_s"] < admitted["end_time_s"], "must be less than end_time_s"),
            ("gravity_m_s2", 0 < math.hypot(*admitted["gravity_m_s2"]) < math.inf,
             "must have a finite non-zero magnitude"),
        )
        for field, valid, message in checks:
            if not valid:
                raise GenericFlowSettingError("SETTING_INCONSISTENT", field, message)
        if admitted["diameter_model"] == "IATE":
            iate_checks = (
                ("iate_d_min_m", admitted["iate_d_min_m"] < admitted["iate_d_max_m"],
                 "must be less than iate_d_max_m"),
                ("bubble_diameter_m",
                 admitted["iate_d_min_m"] <= admitted["bubble_diameter_m"] <= admitted["iate_d_max_m"],
                 "must lie within [iate_d_min_m, iate_d_max_m] for IATE"),
            )
            for field, valid, message in iate_checks:
                if not valid:
                    raise GenericFlowSettingError("SETTING_INCONSISTENT", field, message)

    return GenericFlowSettingsAdmission(
        values=admitted,
        sources=origin,
        setup_digest=generic_flow_setup_digest(admitted),
        ceilings=ceilings,
    )


def recorded_defaults(settings: Mapping[str, Any], solver_mode: Any) -> dict[str, Any]:
    """The values a stored setup recorded for settings left at default; a later default change must not move them.

    Empty for another solver mode, whose settings the stored setup never held.
    """
    values, sources = settings.get("values") or {}, settings.get("sources") or {}
    if values.get("solver_mode") != solver_mode:
        return {}
    return {name: value for name, value in values.items() if sources.get(name) == "default"}


SOLID_WALL_FIELDS = tuple(name for name, spec in SETTING_FIELDS.items() if spec.section == "solid_wall")
NO_INTERNAL_BODY = "no internal body: the mesh setup maps the enclosure only"


def solid_wall_settings_without_body(values: Mapping[str, Any]) -> list[str]:
    """The ``solid_wall_*`` settings holding a value other than their default (spec 506).

    Without an internal body these settings cannot apply; a default value is inert and accepted.
    """
    return [name for name in SOLID_WALL_FIELDS
            if name in values and _canonical_value(values[name]) != _canonical_value(SETTING_FIELDS[name].default)]


def refuse_solid_wall_without_body(values: Mapping[str, Any]) -> None:
    """Raise ``SOLID_WALL_NOT_APPLICABLE`` for the first non-default ``solid_wall_*`` setting."""
    for name in solid_wall_settings_without_body(values):
        raise GenericFlowSettingError(
            "SOLID_WALL_NOT_APPLICABLE", name, f"does not apply: {NO_INTERNAL_BODY}",
            {"value": values[name], "default": _canonical_value(SETTING_FIELDS[name].default),
             "reason": NO_INTERNAL_BODY},
        )


def generic_flow_schema(host_readings: HostReadings | None = None, admitted_memory_bytes: int = 0) -> dict[str, Any]:
    """Machine-readable schema of all editable generic CFD settings, bounds, sources, and deferred keys."""
    ceilings: dict[str, Any] | None = None
    if host_readings is not None:
        raw_ceilings = host_ceilings(host_readings, admitted_memory_bytes)
        ceilings = {
            **raw_ceilings,
            "memory_mb": int(raw_ceilings["memory_bytes"]) // MIB,
            "disk_mb": int(raw_ceilings["disk_bytes"]) // MIB,
        }
    settings = {}
    for name, spec in SETTING_FIELDS.items():
        entry: dict[str, Any] = {
            "section": spec.section,
            "dictionary": spec.dictionary,
            "default": _canonical_value(spec.default),
            "unit": spec.unit,
            "kind": spec.kind,
            "domain": spec.domain,
        }
        if spec.choices is not None:
            entry["choices"] = list(spec.choices)
        if spec.minimum is not None:
            entry["minimum"] = spec.minimum
        if spec.maximum is not None:
            entry["maximum"] = spec.maximum
        if spec.applies_when is not None:
            entry["applies_when"] = dict(spec.applies_when)
        if spec.description is not None:
            entry["description"] = spec.description
        if name == "outlet_pressure_pa":
            entry["solver_defaults"] = {"twoPhaseEulerFoam": 101325.0}
        if name not in EULER_FIELD_NAMES and name not in _EULER_SHARED and "solver_mode" not in entry.get("applies_when", {}):
            entry["applies_when"] = {**entry.get("applies_when", {}),
                                     "solver_mode": ["simpleFoam", "buoyantBoussinesqSimpleFoam"]}
        settings[name] = entry
    return {
        "version": GENERIC_FLOW_SETTINGS_VERSION,
        "settings": settings,
        "patch_roles": list(PATCH_ROLES),
        "deferred_settings": dict(DEFERRED_SETTINGS),
        "sources": sorted(SOURCES),
        "host_ceilings": ceilings,
    }


def generic_flow_run_limits(
    admission: GenericFlowSettingsAdmission, case_dir: Path, remaining_wall_seconds: float | None = None
) -> RunLimits:
    """Convert admitted limits into registry ``RunLimits``."""
    wall = float(admission.values.get("wall_seconds", LIMIT_FIELDS["wall_seconds"].default))
    effective_wall = wall if remaining_wall_seconds is None else min(wall, float(remaining_wall_seconds))
    return RunLimits(
        wall_seconds=effective_wall,
        memory_bytes=int(admission.values.get("memory_mb", int(LIMIT_FIELDS["memory_bytes"].default) // MIB)) * MIB,
        disk_bytes=int(admission.values.get("disk_mb", int(LIMIT_FIELDS["disk_bytes"].default) // MIB)) * MIB,
        output_bytes=int(admission.values.get("log_mb", int(LIMIT_FIELDS["output_bytes"].default) // MIB)) * MIB,
        disk_path=case_dir,
    )


# --- Spec 509: Separate 3D post-process settings (excluded from solver setup_digest) -----------------------------

GENERIC_FLOW_POSTPROCESS_SETTINGS_VERSION = "bluecad_generic_flow_postprocess_settings_v1"
GENERIC_FIELDS_3D_FLOW_FUNCTION = "generic_fields_3d_flow"
GENERIC_FIELDS_3D_WALL_FUNCTION = "generic_fields_3d_wall"
MAX_CUTTING_PLANES = 6
CUTTING_PLANE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_POSTPROCESS_KEYS = ("surfaces_enabled", "cutting_planes")


@dataclass(frozen=True)
class GenericFlowPostprocessAdmission:
    values: dict[str, Any]
    sources: dict[str, str]
    postprocess_setup_digest: str


def _canonical_cutting_plane(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": str(item["name"]),
        "point_m": [_canonical_value(float(c)) for c in item["point_m"]],
        "normal": [_canonical_value(float(c)) for c in item["normal"]],
    }


def generic_flow_postprocess_setup_digest(values: Mapping[str, Any]) -> str:
    """Deterministic SHA-256 digest of the canonical admitted 3D post-process settings."""
    canonical = {
        "surfaces_enabled": bool(values["surfaces_enabled"]),
        "cutting_planes": [_canonical_cutting_plane(p) for p in values["cutting_planes"]],
    }
    payload = json.dumps(
        {"version": GENERIC_FLOW_POSTPROCESS_SETTINGS_VERSION, "values": canonical},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def admit_generic_flow_postprocess_settings(
    values: Mapping[str, Any] | None,
    sources: Mapping[str, str] | None,
    *,
    reserved_patch_names: Iterable[str] = (),
) -> GenericFlowPostprocessAdmission:
    """Validate 3D post-process settings (surfaces_enabled, cutting_planes) independently of solver setup_digest."""
    raw_values = dict(values or {})
    raw_sources = dict(sources or {})
    for key in sorted(raw_values):
        if key not in _POSTPROCESS_KEYS:
            raise GenericFlowSettingError("SETTING_UNKNOWN", key, "unknown generic CFD post-process setting")
    for key in sorted(raw_sources):
        if key not in _POSTPROCESS_KEYS:
            raise GenericFlowSettingError("SETTING_UNKNOWN", key, "unknown generic CFD post-process setting source")

    admitted_sources: dict[str, str] = {}
    for key in _POSTPROCESS_KEYS:
        src = raw_sources.get(key, "default")
        if not isinstance(src, str) or src not in SOURCES:
            raise GenericFlowSettingError(
                "SETTING_BAD_SOURCE", key, f"source must be one of {sorted(SOURCES)}", {"source": src}
            )
        admitted_sources[key] = src

    surfaces_enabled = raw_values.get("surfaces_enabled", True)
    if not isinstance(surfaces_enabled, bool):
        raise GenericFlowSettingError(
            "SETTING_WRONG_TYPE", "surfaces_enabled", "must be a boolean", {"value": surfaces_enabled}
        )

    raw_planes = raw_values.get("cutting_planes", [])
    if not isinstance(raw_planes, list | tuple):
        raise GenericFlowSettingError(
            "SETTING_WRONG_TYPE", "cutting_planes", "must be a list of cutting planes", {"value": raw_planes}
        )
    if len(raw_planes) > MAX_CUTTING_PLANES:
        raise GenericFlowSettingError(
            "SETTING_OUT_OF_DOMAIN", "cutting_planes",
            f"at most {MAX_CUTTING_PLANES} cutting planes are supported",
            {"count": len(raw_planes), "maximum": MAX_CUTTING_PLANES},
        )

    reserved = {str(p) for p in reserved_patch_names if p}
    seen_names: set[str] = set()
    admitted_planes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_planes):
        if not isinstance(item, Mapping):
            raise GenericFlowSettingError(
                "SETTING_WRONG_TYPE", "cutting_planes", f"cutting plane #{idx + 1} must be an object", {"index": idx}
            )
        expected_keys = {"name", "point_m", "normal"}
        if set(item.keys()) != expected_keys:
            raise GenericFlowSettingError(
                "SETTING_WRONG_TYPE", "cutting_planes",
                f"cutting plane #{idx + 1} must have exact keys {sorted(expected_keys)}",
                {"index": idx, "keys": sorted(str(k) for k in item.keys())},
            )
        name = item["name"]
        if not isinstance(name, str):
            raise GenericFlowSettingError(
                "SETTING_WRONG_TYPE", "cutting_planes", f"cutting plane #{idx + 1} name must be a string",
                {"index": idx, "name": name},
            )
        if not CUTTING_PLANE_NAME_RE.fullmatch(name):
            raise GenericFlowSettingError(
                "SETTING_OUT_OF_DOMAIN", "cutting_planes",
                "cutting plane name must match [A-Za-z][A-Za-z0-9_]* (1 to 64 chars)",
                {"index": idx, "name": name},
            )
        if name in seen_names:
            raise GenericFlowSettingError(
                "SETTING_OUT_OF_DOMAIN", "cutting_planes",
                f"duplicate cutting plane name {name!r}",
                {"index": idx, "name": name},
            )
        of_name = f"plane_{name}"
        if of_name in reserved or name in reserved:
            raise GenericFlowSettingError(
                "SETTING_OUT_OF_DOMAIN", "cutting_planes",
                f"cutting plane {name!r} collides with mapped patch name",
                {"index": idx, "name": name, "openfoam_name": of_name},
            )
        seen_names.add(name)

        point_raw = item["point_m"]
        if not isinstance(point_raw, list | tuple) or len(point_raw) != 3:
            raise GenericFlowSettingError(
                "SETTING_WRONG_TYPE", "cutting_planes",
                f"cutting plane {name!r} point_m must be 3 finite numbers [x, y, z] in m",
                {"index": idx, "name": name},
            )
        point_m = [_finite_number("cutting_planes", c, False) for c in point_raw]

        normal_raw = item["normal"]
        if not isinstance(normal_raw, list | tuple) or len(normal_raw) != 3:
            raise GenericFlowSettingError(
                "SETTING_WRONG_TYPE", "cutting_planes",
                f"cutting plane {name!r} normal must be 3 finite numbers [nx, ny, nz]",
                {"index": idx, "name": name},
            )
        normal = [_finite_number("cutting_planes", c, False) for c in normal_raw]
        if math.sqrt(sum(c * c for c in normal)) <= 0.0:
            raise GenericFlowSettingError(
                "SETTING_OUT_OF_DOMAIN", "cutting_planes",
                f"cutting plane {name!r} normal must be non-zero",
                {"index": idx, "name": name, "normal": normal},
            )
        admitted_planes.append({"name": name, "point_m": point_m, "normal": normal})

    admitted_values: dict[str, Any] = {
        "surfaces_enabled": surfaces_enabled,
        "cutting_planes": admitted_planes,
    }
    return GenericFlowPostprocessAdmission(
        values=admitted_values,
        sources=admitted_sources,
        postprocess_setup_digest=generic_flow_postprocess_setup_digest(admitted_values),
    )


def generic_flow_postprocess_schema() -> dict[str, Any]:
    """Machine-readable schema of editable and fixed 3D post-process settings (spec 509)."""
    return {
        "version": GENERIC_FLOW_POSTPROCESS_SETTINGS_VERSION,
        "settings": {
            "surfaces_enabled": {
                "section": "postprocess",
                "dictionary": "system/controlDict",
                "default": True,
                "unit": "boolean",
                "kind": "bool",
                "domain": "true or false",
            },
            "cutting_planes": {
                "section": "postprocess",
                "dictionary": "system/controlDict",
                "default": [],
                "unit": "m",
                "kind": "cutting_plane_list",
                "domain": f"0 to {MAX_CUTTING_PLANES} cutting planes",
                "max_items": MAX_CUTTING_PLANES,
                "item_schema": {
                    "name": {"kind": "string", "domain": "[A-Za-z][A-Za-z0-9_]* (prefixed plane_ in OpenFOAM)"},
                    "point_m": {"kind": "real3", "unit": "m", "domain": "3 finite numbers [x, y, z]"},
                    "normal": {"kind": "real3", "unit": "dimensionless", "domain": "3 finite numbers with non-zero norm"},
                },
            },
        },
        "fixed_settings": {
            "interpolationScheme": {
                "value": "cellPoint",
                "interpolate": True,
                "dictionary": "system/controlDict",
                "reason": "SpaceCanvas vertex-color rendering and barycentric pointer probing require POINT_DATA.",
            },
            "surfaceFormat": {
                "value": "vtk",
                "formatOptions": {"vtk": {"legacy": True, "format": "ascii"}},
                "dictionary": "system/controlDict",
                "reason": "parse_legacy_vtk is strict text-only ASCII legacy VTK.",
            },
            "fields_and_patches": {
                "value": "all_active_fields_and_mapped_patches",
                "dictionary": "system/controlDict",
                "reason": "All active-solver fields are exported on all mapped patches and toggled client-side.",
            },
        },
        "sources": sorted(SOURCES),
    }
