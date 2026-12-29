"""Stirred vessels: impeller Reynolds number, power, tip speed, solids suspension, shear rate, blend time.

SI arguments named by the registry symbols; N is in revolutions per SECOND.
"""

from __future__ import annotations

import math

G = 9.80665


def impeller_reynolds(rho: float, N: float, Di: float, mu: float) -> float:
    return rho * N * Di ** 2 / mu


def impeller_power(Np: float, rho: float, N: float, Di: float) -> float:
    return Np * rho * N ** 3 * Di ** 5


def _typical(low: float, high: float, rho: float | None, N: float | None, Di: float | None) -> dict[str, float]:
    typical = (low + high) / 2.0
    out = {"Np": typical, "Np_min": low, "Np_max": high}
    if rho is not None and N is not None and Di is not None:
        out["Pw"] = typical * rho * N ** 3 * Di ** 5
    return out


def np_rushton(Re_i: float | None = None, rho: float | None = None, N: float | None = None,
               Di: float | None = None) -> dict[str, float]:
    return _typical(4.5, 5.5, rho, N, Di)


def np_pitched_blade(Re_i: float | None = None, rho: float | None = None, N: float | None = None,
                     Di: float | None = None) -> dict[str, float]:
    return _typical(1.0, 1.5, rho, N, Di)


def np_propeller(Re_i: float | None = None, rho: float | None = None, N: float | None = None,
                 Di: float | None = None) -> dict[str, float]:
    return _typical(0.3, 0.5, rho, N, Di)


def np_hydrofoil(Re_i: float | None = None, rho: float | None = None, N: float | None = None,
                 Di: float | None = None) -> dict[str, float]:
    return _typical(0.2, 0.35, rho, N, Di)


def np_laminar(Kp_lam: float, Re_i: float) -> float:
    return Kp_lam / Re_i


def tip_speed(N: float, Di: float) -> float:
    return math.pi * N * Di


def njs_zwietering(S_zw: float, nu: float, d_p: float, rho: float, rho_s: float, X_solids: float,
                   Di: float) -> dict[str, float]:
    n_js = S_zw * nu ** 0.1 * (G * (rho_s - rho) / rho) ** 0.45 * X_solids ** 0.13 * d_p ** 0.2 * Di ** -0.85
    return {"N_js": n_js, "N_js_rpm": 60.0 * n_js}


def shear_rate_mo(Ks_MO: float, N: float, K_cons: float | None = None, n_flow: float | None = None) -> dict[str, float]:
    gamma = Ks_MO * N
    out = {"gamma_avg": gamma}
    if K_cons is not None and n_flow is not None:
        out["mu_app"] = K_cons * gamma ** (n_flow - 1.0)
    return out


def impeller_reynolds_power_law(rho: float, N: float, Di: float, n_flow: float, K_cons: float, Ks_MO: float) -> float:
    return rho * N ** (2.0 - n_flow) * Di ** 2 / (K_cons * Ks_MO ** (n_flow - 1.0))


def blend_time_turbulent(rho: float, mu: float, N: float, Np: float, D_vessel: float, H_liq: float, Di: float,
                         homogeneity: float = 0.95) -> dict[str, float]:
    re_i = rho * N * Di ** 2 / mu
    theta = 5.2 * D_vessel ** 1.5 * H_liq ** 0.5 / (Np ** (1.0 / 3.0) * N * Di ** 2)
    theta *= math.log(1.0 - homogeneity) / math.log(0.05)
    return {"theta_mix": theta, "Re_i": re_i, "regime_constant": Np ** (1.0 / 3.0) * re_i, "H_over_T": H_liq / D_vessel}
