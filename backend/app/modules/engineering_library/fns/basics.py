"""Energy forms, drag, radiation between two bodies, plane and solid geometry, hydraulic diameters (SI, registry symbols)."""

from __future__ import annotations

import math

G = 9.80665
SIGMA_SB = 5.670374419e-8


def drag_force(C_D: float, A_perp: float, rho: float, v_inf: float) -> float:
    return C_D * A_perp * 0.5 * rho * v_inf ** 2


def bernoulli_energy(P: float, rho: float, z_h: float, u: float) -> float:
    return P / rho + G * z_h + 0.5 * u ** 2


def total_energy(u_int: float, u: float, z_h: float) -> float:
    return u_int + 0.5 * u ** 2 + G * z_h


def mechanical_energy(u: float, z_h: float) -> float:
    return 0.5 * u ** 2 + G * z_h


def radiation_net(A_1: float, e_eff: float, T_1: float, T_2: float) -> float:
    return A_1 * e_eff * SIGMA_SB * (T_1 ** 4 - T_2 ** 4)


def form_factor_reciprocal(F_12: float, A_1: float, A_2: float) -> float:
    return F_12 * A_1 / A_2


def effective_emission(emissivity_1: float, emissivity_2: float, A_1: float, A_2: float, F_12: float) -> float:
    return 1.0 / ((1.0 - emissivity_1) / emissivity_1 + (A_1 / A_2) * (1.0 - emissivity_2) / emissivity_2 + 1.0 / F_12)


def cylinder(D_g: float, H_g: float) -> dict[str, float]:
    return {"A_outer": math.pi * D_g * (D_g / 2.0 + H_g), "A_curved": math.pi * H_g * D_g, "V": 0.25 * math.pi * H_g * D_g ** 2}


def tube_volume(D_g: float, d_g: float, H_g: float) -> float:
    return 0.25 * math.pi * H_g * (D_g ** 2 - d_g ** 2)


def circle(D_g: float) -> dict[str, float]:
    return {"A": 0.25 * math.pi * D_g ** 2, "C": math.pi * D_g}


def sphere(D_g: float) -> dict[str, float]:
    return {"A": math.pi * D_g ** 2, "V": math.pi * D_g ** 3 / 6.0}


def hydraulic_diameter_rectangle(W_duct: float, B_duct: float) -> float:
    return 2.0 * W_duct * B_duct / (W_duct + B_duct)


def hydraulic_diameter_annulus(D_1: float, D_2: float) -> float:
    return D_2 - D_1


def hydraulic_diameter_partial_round(D_g: float, H_fill: float) -> dict[str, float]:
    theta = 2.0 * math.acos(1.0 - 2.0 * H_fill / D_g)
    return {"D_h": D_g * (theta - math.sin(theta)) / (theta + 2.0 * math.sin(theta / 2.0)),
            "A_wet": D_g ** 2 * (theta - math.sin(theta)) / 8.0,
            "S_wet": D_g * theta / 2.0 + D_g * math.sin(theta / 2.0)}


def momentum_force(m_dot: float, v_1: float, v_2: float) -> float:
    return m_dot * (v_2 - v_1)


def species_production(Q: float, conc_1: float, conc_2: float) -> float:
    return Q * (conc_2 - conc_1)


def energy_added(m_dot: float, e_1: float, e_2: float, p_1: float, p_2: float, rho_1: float, rho_2: float) -> float:
    return m_dot * (e_2 - e_1 + p_2 / rho_2 - p_1 / rho_1)
