"""Closed-form reference calculations for bench-cases-v1."""
from __future__ import annotations

import math
from collections.abc import Sequence


def _joined(items: Sequence[str]) -> str:
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return f"{', '.join(items[:-1])}, and {items[-1]}"


def missing_data_reference(missing_inputs: Sequence[str], reason: str = "", next_step: str = "") -> str:
    """Construct a reference that explains missing inputs and asks how to proceed."""
    verb = "is" if len(missing_inputs) == 1 else "are"
    result = f"The requested result cannot be determined because {_joined(missing_inputs)} {verb} not provided."
    return " ".join(part for part in (result, reason, next_step) if part)


def water_pipe_estimate_reference() -> str:
    """Reference for a smooth generic pipe with water at 20 C."""
    velocity = flow_velocity_m_s(0.0025, 0.04)
    reynolds = 998 * velocity * 0.04 / 0.001
    friction = 0.3164 / reynolds ** 0.25
    drop = darcy_weisbach_pressure_drop_pa(friction, 25, 0.04, 998, velocity)
    return (
        "Assume water at 20 C as a reasonable working fluid for generic pipe flow because it is commonly used "
        "and its properties are well characterized; this is not evidence that water is the actual fluid. "
        "Assume a smooth pipe. "
        f"With density about 998 kg/m3, viscosity about 1.0 mPa s, velocity {velocity:.2f} m/s "
        f"and Darcy friction factor about {friction:.4f}, the straight-pipe pressure drop is about {drop / 1000:.0f} kPa. "
        "This preliminary estimate has limited reliability because the actual fluid, temperature and roughness are unknown. "
        "For a rigorous result obtain the actual fluid identity, operating temperature and pressure, density, viscosity, "
        "pipe roughness and any fittings or elevation changes."
    )


def engineer_handoff_reference(required_settings: Sequence[str]) -> str:
    """Construct a low-reliability reference from solver settings needing engineering review."""
    return (
        f"A reliable result cannot be established because {_joined(required_settings)} have not been validated; "
        "the engineer must define and validate them."
    )


def flow_velocity_m_s(flow_m3_s: float, inside_diameter_m: float) -> float:
    """Mean velocity from volumetric flow and circular-pipe area."""
    area_m2 = math.pi * inside_diameter_m**2 / 4
    return flow_m3_s / area_m2


def pump_shaft_power_kw(flow_m3_s: float, pressure_rise_pa: float, efficiency: float) -> float:
    """Pump shaft power from hydraulic power and fractional efficiency."""
    return flow_m3_s * pressure_rise_pa / efficiency / 1000


def darcy_weisbach_pressure_drop_pa(
    friction_factor: float,
    pipe_length_m: float,
    inside_diameter_m: float,
    fluid_density_kg_m3: float,
    mean_velocity_m_s: float,
) -> float:
    """Pressure loss using the Darcy friction factor convention."""
    return friction_factor * pipe_length_m / inside_diameter_m * fluid_density_kg_m3 * mean_velocity_m_s**2 / 2


def cylinder_volume_m3(inside_diameter_m: float, straight_length_m: float) -> float:
    """Internal volume of a straight circular cylinder."""
    return math.pi * inside_diameter_m**2 / 4 * straight_length_m


def circle_area_mm2(diameter_mm: float) -> float:
    """Area of a circular opening from its diameter."""
    return math.pi * diameter_mm**2 / 4


def cantilever_tip_deflection_mm(
    end_load_n: float,
    beam_length_m: float,
    elastic_modulus_pa: float,
    second_moment_m4: float,
) -> float:
    """Euler-Bernoulli tip deflection for an end-loaded cantilever."""
    deflection_m = end_load_n * beam_length_m**3 / (3 * elastic_modulus_pa * second_moment_m4)
    return deflection_m * 1000


def thin_lens_image_distance_m(focal_length_m: float, object_distance_m: float) -> float:
    """Image distance for a thin lens using the real-is-positive convention."""
    return 1 / (1 / focal_length_m - 1 / object_distance_m)


def photon_irradiance_w_m2(photon_flux_umol_m2_s: float, wavelength_nm: float) -> float:
    """Monochromatic radiant irradiance corresponding to photon flux density."""
    planck_j_s = 6.62607015e-34
    speed_of_light_m_s = 299792458
    avogadro_mol_inv = 6.02214076e23
    photon_energy_j = planck_j_s * speed_of_light_m_s / (wavelength_nm * 1e-9)
    photons_m2_s = photon_flux_umol_m2_s * 1e-6 * avogadro_mol_inv
    return photons_m2_s * photon_energy_j


def oxygen_transfer_rate_mg_l_h(
    kla_per_h: float,
    saturation_mg_l: float,
    dissolved_mg_l: float,
) -> float:
    """Volumetric oxygen transfer rate from kLa and the concentration driving force."""
    return kla_per_h * (saturation_mg_l - dissolved_mg_l)


def simple_payback_years(capital_cost: float, annual_savings: float) -> float:
    """Undiscounted simple payback period."""
    return capital_cost / annual_savings


def percentage_increase(initial_value: float, final_value: float) -> float:
    """Percentage increase from an initial to a final value."""
    return (final_value - initial_value) / initial_value * 100


def absolute_difference(initial_value: float, final_value: float) -> float:
    """Absolute difference between two recorded values."""
    return final_value - initial_value
