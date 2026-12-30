"""Loss coefficients of fittings and junctions as printed in the transport phenomena data book (SI, registry symbols).

K is always tied to the velocity the entry names. A coefficient that the source reads from a chart (K_phi, A, A1, B1, C1,
K') is an INPUT here: no chart or table of the book is stored in the library.
"""

from __future__ import annotations

import math


def k_sudden_expansion_laminar(Re: float) -> float:
    return 26.0 / Re


def k_sudden_contraction_laminar(Re: float) -> float:
    return 27.0 / Re


def k_sudden_contraction_turbulent(beta_01: float) -> float:
    return 0.5 * (1.0 - beta_01)


def k_orifice(K_phi: float, A_or: float, beta_01: float, beta_02: float) -> float:
    return K_phi + A_or * (0.707 * math.sqrt(1.0 - beta_01) + 1.0 - beta_02) ** 2


def k_orifice_high_re(beta_01: float, beta_02: float) -> float:
    return k_orifice(0.0, 1.0, beta_01, beta_02)


def k_contraction(K_prime: float, beta_01: float) -> float:
    return K_prime * (1.0 - beta_01)


def k_pipe_exit_laminar() -> float:
    return 2.0


def k_pipe_exit_smooth() -> float:
    return 0.0


def k_bend(A1: float, B1: float, C1: float) -> float:
    return A1 * B1 * C1


def k_tee_13_converging(r_Dj: float, Q2_Q3: float) -> float:
    s = math.sqrt(r_Dj)
    return 0.045 + (1.38 - 1.94 * s + 1.34 * r_Dj) * Q2_Q3 - (0.90 - 0.95 * s + 1.23 * r_Dj) * Q2_Q3 ** 2


def k_tee_23_converging(r_Dj: float, Q1_Q3: float) -> float:
    s = math.sqrt(r_Dj)  # the printed first bracket has (Q1/Q3)^2 where the traced curves need the first power
    return (1.09 - 0.80 * s) - (0.53 + 1.27 * s - 1.86 * r_Dj) * Q1_Q3 - (1.48 - 2.28 * s + 1.80 * r_Dj) * Q1_Q3 ** 2


def k_tee_31_diverging_low(Q2_Q3: float) -> float:
    return 1.55 * (0.22 - Q2_Q3) ** 2 - 0.03


def k_tee_31_diverging_high(Q2_Q3: float) -> float:
    return 0.65 * (Q2_Q3 - 0.22) ** 2 - 0.03


def k_tee_32_diverging(r_Dj: float, Q2_Q3: float) -> float:
    s = math.sqrt(r_Dj)
    return (0.99 - 0.23 * s) - (0.82 + 0.29 * s + 0.30 * r_Dj) * Q2_Q3 + (1.02 - 0.64 * s + 0.76 * r_Dj) * Q2_Q3 ** 2


def energy_dissipation(f_F: float, L: float, D_h: float, u: float, K: float) -> float:
    """Specific energy dissipated by one duct (Fanning factor) and one local restriction (loss factor K), both on u."""
    return 4.0 * f_F * (L / D_h) * 0.5 * u ** 2 + K * 0.5 * u ** 2
