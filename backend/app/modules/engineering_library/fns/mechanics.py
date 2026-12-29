# ruff: noqa: E741  (I is the symbol of the second moment of area throughout)
"""Mechanics of materials: beams, sections, columns, pressure vessels, shafts, combined stress, thermal stress.

SI arguments named by the registry symbols. Tension is positive.
"""

from __future__ import annotations

import math

PI = math.pi


def bending_stress(M: float, c: float, I: float) -> float:
    return M * c / I


def _beam(delta: float, M_max: float, V_max: float, I: float, c: float | None) -> dict[str, float]:
    out = {"delta_max": delta, "M_max": M_max, "V_max": V_max}
    if c is not None:
        out["sigma_max"] = M_max * c / I
    return out


def cantilever_point(F: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(F * Lb ** 3 / (3 * E * I), F * Lb, F, I, c)


def cantilever_udl(w: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(w * Lb ** 4 / (8 * E * I), w * Lb ** 2 / 2, w * Lb, I, c)


def simply_supported_point(F: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(F * Lb ** 3 / (48 * E * I), F * Lb / 4, F / 2, I, c)


def simply_supported_udl(w: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(5 * w * Lb ** 4 / (384 * E * I), w * Lb ** 2 / 8, w * Lb / 2, I, c)


def fixed_fixed_point(F: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(F * Lb ** 3 / (192 * E * I), F * Lb / 8, F / 2, I, c)


def fixed_fixed_udl(w: float, Lb: float, E: float, I: float, c: float | None = None) -> dict[str, float]:
    return _beam(w * Lb ** 4 / (384 * E * I), w * Lb ** 2 / 12, w * Lb / 2, I, c)


def section_rectangle(b: float, h_sec: float) -> dict[str, float]:
    I = b * h_sec ** 3 / 12
    return {"I": I, "S": I / (h_sec / 2), "A_sec": b * h_sec}


def section_circle(Do: float) -> dict[str, float]:
    I = PI * Do ** 4 / 64
    return {"I": I, "S": I / (Do / 2), "A_sec": PI * Do ** 2 / 4, "J": PI * Do ** 4 / 32}


def section_hollow_circle(Do: float, Dbore: float) -> dict[str, float]:
    I = PI * (Do ** 4 - Dbore ** 4) / 64
    return {"I": I, "S": I / (Do / 2), "A_sec": PI * (Do ** 2 - Dbore ** 2) / 4, "J": PI * (Do ** 4 - Dbore ** 4) / 32}


def section_hollow_rectangle(b: float, h_sec: float, b_in: float, h_in: float) -> dict[str, float]:
    I = (b * h_sec ** 3 - b_in * h_in ** 3) / 12
    return {"I": I, "S": I / (h_sec / 2), "A_sec": b * h_sec - b_in * h_in}


def section_triangle(b: float, h_sec: float) -> dict[str, float]:
    I = b * h_sec ** 3 / 36
    return {"I": I, "S": I / (2 * h_sec / 3), "A_sec": b * h_sec / 2}


def section_i_beam(b: float, h_sec: float, t_web: float, t_fl: float) -> dict[str, float]:
    I = (b * h_sec ** 3 - (b - t_web) * (h_sec - 2 * t_fl) ** 3) / 12
    return {"I": I, "S": I / (h_sec / 2), "A_sec": b * h_sec - (b - t_web) * (h_sec - 2 * t_fl)}


def parallel_axis(I_c: float, A_sec: float, d_off: float) -> float:
    return I_c + A_sec * d_off ** 2


def euler_load(E: float, I: float, Lb: float, K_eff: float) -> float:
    return PI ** 2 * E * I / (K_eff * Lb) ** 2


def euler_stress(E: float, lam_slender: float) -> float:
    return PI ** 2 * E / lam_slender ** 2


def thin_cylinder(P_int: float, D: float, t_wall: float) -> dict[str, float]:
    return {"sigma_hoop": P_int * D / (2 * t_wall), "sigma_axial": P_int * D / (4 * t_wall)}


def thin_sphere(P_int: float, D: float, t_wall: float) -> float:
    return P_int * D / (4 * t_wall)


def thick_cylinder(P_int: float, r_in: float, r_out: float, r_at: float) -> dict[str, float]:
    if not 0 < r_in < r_out:
        raise ValueError(f"r_out ({r_out:g} m) must be larger than r_in ({r_in:g} m), and r_in positive")
    if not r_in <= r_at <= r_out:
        raise ValueError(f"r_at ({r_at:g} m) must lie in the wall, between r_in ({r_in:g} m) and r_out ({r_out:g} m)")
    k = P_int * r_in ** 2 / (r_out ** 2 - r_in ** 2)
    return {"sigma_hoop": k * (1 + r_out ** 2 / r_at ** 2), "sigma_radial": k * (1 - r_out ** 2 / r_at ** 2),
            "sigma_axial": k}


def torsion_stress(Tq: float, Do: float, Dbore: float = 0.0) -> dict[str, float]:
    J = PI * (Do ** 4 - Dbore ** 4) / 32
    return {"tau_max": Tq * (Do / 2) / J, "J": J}


def twist_angle(Tq: float, Lb: float, G: float, Do: float, Dbore: float = 0.0) -> dict[str, float]:
    J = PI * (Do ** 4 - Dbore ** 4) / 32
    phi = Tq * Lb / (G * J)
    return {"phi": phi, "phi_deg": math.degrees(phi)}


def shaft_torque(Pw: float, N: float) -> float:
    return Pw / (2 * PI * N)


def von_mises_plane(sigma_x: float, sigma_y: float, tau_xy: float) -> float:
    return math.sqrt(sigma_x ** 2 - sigma_x * sigma_y + sigma_y ** 2 + 3 * tau_xy ** 2)


def von_mises_principal(sigma_1: float, sigma_2: float, sigma_3: float) -> float:
    return math.sqrt(0.5 * ((sigma_1 - sigma_2) ** 2 + (sigma_2 - sigma_3) ** 2 + (sigma_3 - sigma_1) ** 2))


def thermal_stress(E: float, alpha_exp: float, dT_th: float) -> float:
    return -E * alpha_exp * dT_th


def thermal_expansion(alpha_exp: float, Lb: float, dT_th: float) -> float:
    return alpha_exp * Lb * dT_th
