"""Deterministic closed-form reference calculations for Spec 437 long-chain benchmark cases."""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

# CODATA 2018 exact defining constants
PLANCK_J_S = 6.62607015e-34
SPEED_OF_LIGHT_M_S = 299792458.0
AVOGADRO_MOL_INV = 6.02214076e23

# IUPAC standard atomic weights -> CO2 molar mass (C + 2*O)
ATOMIC_MASS_C_G_MOL = 12.011
ATOMIC_MASS_O_G_MOL = 15.999

# Standard liquid water properties at 20 C, 1 atm (NIST / IAPWS-95)
WATER_20C_DENSITY_KG_M3 = 998.2
WATER_20C_VISCOSITY_PA_S = 0.001002


def _pipe_velocity_m_s(flow_m3_s: float, diameter_m: float) -> float:
    area_m2 = math.pi * diameter_m**2 / 4.0
    return flow_m3_s / area_m2


def _reynolds_number(density_kg_m3: float, velocity_m_s: float, diameter_m: float, viscosity_pa_s: float) -> float:
    return density_kg_m3 * velocity_m_s * diameter_m / viscosity_pa_s


def _blasius_friction_factor(reynolds: float) -> float:
    return 0.3164 * (reynolds ** -0.25)


def _darcy_weisbach_drop_pa(
    friction_factor: float,
    length_m: float,
    diameter_m: float,
    density_kg_m3: float,
    velocity_m_s: float,
) -> float:
    return friction_factor * (length_m / diameter_m) * density_kg_m3 * (velocity_m_s**2) / 2.0


def ref_lc_pipe_pump_selection() -> dict[str, Any]:
    """Case 1: unit conversion -> velocity & Re -> Darcy drop -> 3-pump choice -> annual energy cost."""
    flow_m3_h = 18.0
    flow_m3_s = flow_m3_h / 3600.0
    diameter_m = 50.0 / 1000.0
    length_m = 60.0
    density_kg_m3 = 1000.0
    viscosity_pa_s = 0.001
    efficiency = 0.65
    hours_per_year = 4000.0
    tariff_eur_kwh = 0.18
    pump_options_pa = {"Pump A": 40_000.0, "Pump B": 85_000.0, "Pump C": 140_000.0}

    velocity_m_s = _pipe_velocity_m_s(flow_m3_s, diameter_m)
    reynolds = _reynolds_number(density_kg_m3, velocity_m_s, diameter_m, viscosity_pa_s)
    friction_factor = _blasius_friction_factor(reynolds)
    pressure_drop_pa = _darcy_weisbach_drop_pa(
        friction_factor, length_m, diameter_m, density_kg_m3, velocity_m_s
    )
    passing = [(name, cap) for name, cap in pump_options_pa.items() if cap >= pressure_drop_pa]
    chosen_pump = min(passing, key=lambda item: item[1])[0]
    electrical_power_kw = (flow_m3_s * pressure_drop_pa / efficiency) / 1000.0
    annual_energy_kwh = electrical_power_kw * hours_per_year
    annual_cost_eur = annual_energy_kwh * tariff_eur_kwh

    return {
        "flow_m3_s": flow_m3_s,
        "velocity_m_s": velocity_m_s,
        "reynolds": reynolds,
        "friction_factor": friction_factor,
        "pressure_drop_pa": pressure_drop_pa,
        "chosen_pump": chosen_pump,
        "electrical_power_kw": electrical_power_kw,
        "annual_energy_kwh": annual_energy_kwh,
        "annual_cost_eur": annual_cost_eur,
    }


def ref_lc_version_tradeoff_sizing() -> dict[str, Any]:
    """Case 2: seeded workspace memory reads -> robust baseline -> upgrade payback -> keep vs upgrade."""
    # Values from scripts/benchmarks/agent_eval/new_functions_seed.py (bench-loop-v1)
    ver_v1_worst_productivity = 5.0
    seeded_total_capex_eur = 65_000.0
    electricity_rate_eur_kwh = 0.20
    annual_electricity_kwh = 100_000.0
    savings_fraction = 0.15
    upgrade_capex_eur = 12_000.0
    max_payback_years = 3.0

    baseline_elec_cost_eur = annual_electricity_kwh * electricity_rate_eur_kwh
    annual_savings_eur = baseline_elec_cost_eur * savings_fraction
    payback_years = upgrade_capex_eur / annual_savings_eur
    decision = "approve" if payback_years <= max_payback_years else "keep_baseline"

    return {
        "robust_version": "ver-v1",
        "worst_case_productivity": ver_v1_worst_productivity,
        "total_capex_installed_eur": seeded_total_capex_eur,
        "annual_savings_eur": annual_savings_eur,
        "payback_years": payback_years,
        "decision": decision,
    }


def ref_lc_thermal_heat_exchanger_chain() -> dict[str, Any]:
    """Case 3: flow/temp unit conversion -> duty -> LMTD -> required UA -> area comparison -> option."""
    flow_m3_h = 7.2
    density_kg_m3 = 980.0
    cp_kj_kg_k = 4.18
    t_hot_in_c = 85.0
    t_hot_out_c = 45.0
    t_cold_in_c = 20.0
    t_cold_out_c = 35.0
    u_options_w_m2_k = {"Option 1": 800.0, "Option 2": 2400.0}
    max_area_m2 = 5.0

    mass_flow_kg_s = (flow_m3_h / 3600.0) * density_kg_m3
    duty_kw = mass_flow_kg_s * cp_kj_kg_k * (t_hot_in_c - t_hot_out_c)
    duty_w = duty_kw * 1000.0
    dt1_k = t_hot_in_c - t_cold_out_c
    dt2_k = t_hot_out_c - t_cold_in_c
    lmtd_k = (dt1_k - dt2_k) / math.log(dt1_k / dt2_k)
    required_ua_w_k = duty_w / lmtd_k
    areas_m2 = {name: required_ua_w_k / u_val for name, u_val in u_options_w_m2_k.items()}
    passing = [(name, area) for name, area in areas_m2.items() if area <= max_area_m2]
    chosen_option = min(passing, key=lambda item: item[1])[0]

    return {
        "mass_flow_kg_s": mass_flow_kg_s,
        "duty_kw": duty_kw,
        "lmtd_k": lmtd_k,
        "required_ua_w_k": required_ua_w_k,
        "area_option_1_m2": areas_m2["Option 1"],
        "area_option_2_m2": areas_m2["Option 2"],
        "chosen_area_m2": areas_m2[chosen_option],
        "chosen_option": chosen_option,
    }


def ref_lc_structural_beam_material_choice() -> dict[str, Any]:
    """Case 4: section inertia -> tip deflection & bending stress -> stiffness/SF -> lightest passing."""
    width_mm = 40.0
    height_mm = 60.0
    length_m = 1.2
    load_n = 1500.0
    max_deflection_mm = 6.0
    min_safety_factor = 2.0

    inertia_mm4 = width_mm * (height_mm**3) / 12.0
    inertia_m4 = inertia_mm4 * 1e-12
    moment_n_m = load_n * length_m
    c_m = (height_mm / 1000.0) / 2.0
    max_stress_pa = moment_n_m * c_m / inertia_m4
    max_stress_mpa = max_stress_pa / 1e6

    materials = {
        "Aluminum 6061-T6": {"E_pa": 69e9, "yield_mpa": 276.0, "density_kg_m3": 2700.0},
        "Structural Steel A36": {"E_pa": 200e9, "yield_mpa": 250.0, "density_kg_m3": 7850.0},
    }
    results: dict[str, dict[str, float | bool]] = {}
    for name, props in materials.items():
        deflection_m = load_n * (length_m**3) / (3.0 * props["E_pa"] * inertia_m4)
        deflection_mm = deflection_m * 1000.0
        sf = props["yield_mpa"] / max_stress_mpa
        passes = deflection_mm <= max_deflection_mm and sf >= min_safety_factor
        results[name] = {
            "deflection_mm": deflection_mm,
            "safety_factor": sf,
            "density_kg_m3": props["density_kg_m3"],
            "passes": passes,
        }

    passing = [(name, r["density_kg_m3"]) for name, r in results.items() if r["passes"]]
    chosen_material = min(passing, key=lambda item: float(item[1]))[0]

    return {
        "inertia_mm4": inertia_mm4,
        "max_stress_mpa": max_stress_mpa,
        "deflection_al_mm": float(results["Aluminum 6061-T6"]["deflection_mm"]),
        "deflection_steel_mm": float(results["Structural Steel A36"]["deflection_mm"]),
        "sf_al": float(results["Aluminum 6061-T6"]["safety_factor"]),
        "sf_steel": float(results["Structural Steel A36"]["safety_factor"]),
        "chosen_material": chosen_material,
    }


def ref_lc_optics_area_power_chain() -> dict[str, Any]:
    """Case 5: PPFD to irradiance -> incident power -> optical & LED efficiency -> daily energy -> sufficiency."""
    ppfd_umol_m2_s = 400.0
    wavelength_nm = 660.0
    area_m2 = 2.5
    photoperiod_h_day = 14.0
    wall_transmittance = 0.90
    fouling_factor = 0.85
    led_efficiency = 0.55
    available_bank_w = 450.0

    photon_energy_j = PLANCK_J_S * SPEED_OF_LIGHT_M_S / (wavelength_nm * 1e-9)
    irradiance_w_m2 = ppfd_umol_m2_s * 1e-6 * AVOGADRO_MOL_INV * photon_energy_j
    internal_optical_power_w = irradiance_w_m2 * area_m2
    net_transmittance = wall_transmittance * fouling_factor
    emitted_optical_power_w = internal_optical_power_w / net_transmittance
    required_electrical_power_w = emitted_optical_power_w / led_efficiency
    daily_energy_kwh = (required_electrical_power_w / 1000.0) * photoperiod_h_day
    is_sufficient = required_electrical_power_w <= available_bank_w

    return {
        "irradiance_w_m2": irradiance_w_m2,
        "internal_optical_power_w": internal_optical_power_w,
        "required_electrical_power_w": required_electrical_power_w,
        "daily_energy_kwh": daily_energy_kwh,
        "is_sufficient": is_sufficient,
    }


def ref_lc_memory_balance_fmea_chain() -> dict[str, Any]:
    """Case 6: seeded workspace memory reads -> balance/limiting/FMEA/site_delta synthesis -> priority action."""
    # Values from scripts/benchmarks/agent_eval/new_functions_seed.py (bench-loop-v1)
    site_alpha_ghi = (300.0, 700.0)
    site_beta_ghi = (450.0, 900.0)
    alpha_mean = sum(site_alpha_ghi) / len(site_alpha_ghi)
    beta_mean = sum(site_beta_ghi) / len(site_beta_ghi)
    ghi_shift_pct = abs(beta_mean - alpha_mean) / alpha_mean * 100.0

    return {
        "balance_verdict": "closed",
        "primary_limiting_factor": "light",
        "fmea_component_type": "pump",
        "site_delta_channel": "ghi",
        "site_delta_shift_pct": ghi_shift_pct,
        "priority_option": "Option B",
    }


def ref_lc_web_water_viscosity_pump_chain() -> dict[str, Any]:
    """Case 7 (web): water density & viscosity at 20 C -> Re & Darcy drop -> hydraulic power vs 150 W limit."""
    flow_l_s = 3.0
    flow_m3_s = flow_l_s / 1000.0
    diameter_m = 50.0 / 1000.0
    length_m = 40.0
    motor_limit_w = 150.0

    velocity_m_s = _pipe_velocity_m_s(flow_m3_s, diameter_m)
    reynolds = _reynolds_number(WATER_20C_DENSITY_KG_M3, velocity_m_s, diameter_m, WATER_20C_VISCOSITY_PA_S)
    friction_factor = _blasius_friction_factor(reynolds)
    pressure_drop_pa = _darcy_weisbach_drop_pa(
        friction_factor, length_m, diameter_m, WATER_20C_DENSITY_KG_M3, velocity_m_s
    )
    hydraulic_power_w = flow_m3_s * pressure_drop_pa
    within_limit = hydraulic_power_w <= motor_limit_w

    return {
        "density_kg_m3": WATER_20C_DENSITY_KG_M3,
        "viscosity_pa_s": WATER_20C_VISCOSITY_PA_S,
        "velocity_m_s": velocity_m_s,
        "reynolds": reynolds,
        "friction_factor": friction_factor,
        "pressure_drop_pa": pressure_drop_pa,
        "hydraulic_power_w": hydraulic_power_w,
        "within_limit": within_limit,
    }


def ref_lc_web_co2_molar_mass_dosing_chain() -> dict[str, Any]:
    """Case 8 (web): IUPAC CO2 molar mass -> mass flow at 80% eff -> 7-day 20 kg cylinder -> manifold choice."""
    molar_mass_g_mol = ATOMIC_MASS_C_G_MOL + 2.0 * ATOMIC_MASS_O_G_MOL
    net_uptake_mol_day = 45.0
    transfer_efficiency = 0.80
    campaign_days = 7.0
    cylinder_capacity_kg = 20.0

    supplied_mol_day = net_uptake_mol_day / transfer_efficiency
    daily_mass_kg_day = supplied_mol_day * (molar_mass_g_mol / 1000.0)
    seven_day_mass_kg = daily_mass_kg_day * campaign_days
    cylinders_needed = math.ceil(seven_day_mass_kg / cylinder_capacity_kg)
    manifold_choice = f"{cylinders_needed}-cylinder"

    return {
        "molar_mass_g_mol": molar_mass_g_mol,
        "supplied_mol_day": supplied_mol_day,
        "daily_mass_kg_day": daily_mass_kg_day,
        "seven_day_mass_kg": seven_day_mass_kg,
        "cylinders_needed": cylinders_needed,
        "manifold_choice": manifold_choice,
    }


LONG_CHAIN_REFERENCES: dict[str, Callable[[], dict[str, Any]]] = {
    "lc_pipe_pump_selection": ref_lc_pipe_pump_selection,
    "lc_version_tradeoff_sizing": ref_lc_version_tradeoff_sizing,
    "lc_thermal_heat_exchanger_chain": ref_lc_thermal_heat_exchanger_chain,
    "lc_structural_beam_material_choice": ref_lc_structural_beam_material_choice,
    "lc_optics_area_power_chain": ref_lc_optics_area_power_chain,
    "lc_memory_balance_fmea_chain": ref_lc_memory_balance_fmea_chain,
    "lc_web_water_viscosity_pump_chain": ref_lc_web_water_viscosity_pump_chain,
    "lc_web_co2_molar_mass_dosing_chain": ref_lc_web_co2_molar_mass_dosing_chain,
}
