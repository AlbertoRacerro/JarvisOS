"""Inserts in round tubes (twisted tape, wire coil), mixed convection and fins. SI arguments named by registry symbols.

Twisted tape (Manglik and Bergles 1993): tube diameter D, velocity and Reynolds number of the EMPTY tube, y = length of a
180-degree twist over D, delta_t = tape thickness. Friction factors are returned as Fanning (f_F) and Darcy (f_D = 4 f_F);
dP is added when rho, u and the length L are given.
"""

from __future__ import annotations

import math

PI = math.pi


def _blockage(D: float, delta_t: float) -> tuple[float, float]:
    phi = PI / (PI - 4.0 * delta_t / D)
    psi = (PI + 2.0 - 2.0 * delta_t / D) / (PI - 4.0 * delta_t / D)
    return phi, psi


def _with_pressure_drop(out: dict[str, float], f_F: float, D: float, rho: float | None, u: float | None,
                        L: float | None) -> dict[str, float]:
    if rho is not None and u is not None and L is not None:
        out["dP"] = 4.0 * f_F * (L / D) * rho * u * u / 2.0
    return out


def twisted_tape_laminar_friction(Re: float, D: float, y: float, delta_t: float, rho: float | None = None,
                                  u: float | None = None, L: float | None = None) -> dict[str, float]:
    phi, psi = _blockage(D, delta_t)
    k2 = 1.0 + (PI / (2.0 * y)) ** 2
    Sw = Re * phi * math.sqrt(k2 / y)
    f_F = 15.767 * psi**2 * (1.0 + 1e-6 * Sw**2.55) ** (1.0 / 6.0) * phi * k2 / Re
    return _with_pressure_drop({"f_F": f_F, "f_D": 4.0 * f_F, "Sw": Sw}, f_F, D, rho, u, L)


def twisted_tape_laminar_nusselt(Re: float, Pr: float, D: float, L: float, y: float, delta_t: float,
                                 mu_ratio: float = 1.0) -> dict[str, float]:
    phi, _ = _blockage(D, delta_t)
    k2 = 1.0 + (PI / (2.0 * y)) ** 2
    Sw = Re * phi * math.sqrt(k2 / y)
    Gz = PI / 4.0 * Re * Pr * D / L
    inner = (1.0 + 0.0951 * Gz**0.894) ** 2.5 + 6.413e-9 * (Sw * Pr**0.391) ** 3.835
    return {"Nu": 4.612 * (inner**2) ** 0.1 * mu_ratio**0.14, "Sw": Sw, "Gz": Gz}


def twisted_tape_uhf_local_nusselt(Re: float, Pr: float, y: float) -> float:
    return 5.172 * (1.0 + 5.484e-3 * Pr**0.7 * (Re / y) ** 1.25) ** 0.5


def twisted_tape_turbulent_friction(Re: float, D: float, y: float, delta_t: float, rho: float | None = None,
                                    u: float | None = None, L: float | None = None) -> dict[str, float]:
    phi, psi = _blockage(D, delta_t)
    f_D = 0.3164 / Re**0.25 * phi**1.75 * psi**1.25 * (1.0 + 2.752 / y**1.29)
    return _with_pressure_drop({"f_D": f_D, "f_F": f_D / 4.0}, f_D / 4.0, D, rho, u, L)


def twisted_tape_turbulent_nusselt(Re: float, Pr: float, D: float, y: float, delta_t: float, mu_ratio: float = 1.0,
                                   heating: float = 1.0) -> float:
    phi, psi = _blockage(D, delta_t)
    n = 0.3 - 0.12 * heating
    return 0.023 * Re**0.8 * Pr**0.4 * phi**0.8 * psi**0.2 * mu_ratio**n * (1.0 + 0.769 / y)


def wire_coil_friction(Re: float, D: float, p_coil: float, e_wire: float, rho: float | None = None,
                       u: float | None = None, L: float | None = None) -> dict[str, float]:
    f_F = 9.35 * (p_coil / e_wire) ** -1.16 * Re**-0.217
    out = {"f_F": f_F, "f_D": 4.0 * f_F, "p_e": p_coil / e_wire, "p_d": p_coil / D, "e_d": e_wire / D}
    return _with_pressure_drop(out, f_F, D, rho, u, L)


def wire_coil_nusselt(Re: float, Pr: float, D: float, p_coil: float) -> dict[str, float]:
    return {"Nu": 0.132 * (p_coil / D) ** -0.372 * Re**0.72 * Pr**0.37, "p_d": p_coil / D}


def wire_coil_nusselt_with_wire(Re: float, Pr: float, D: float, p_coil: float, e_wire: float) -> dict[str, float]:
    nu = 0.303 * (e_wire / D) ** 0.12 * (p_coil / D) ** -0.377 * Re**0.72 * Pr**0.37
    return {"Nu": nu, "p_d": p_coil / D, "e_d": e_wire / D}


def laminar_mixed_convection_nusselt(Ra: float) -> float:
    return 4.36 * (1.0 + (Ra / 18000.0) ** 4) ** 0.045


def fin_efficiency_strip(h: float, k_s: float, t_fin: float, L_fin: float) -> float:
    m = math.sqrt(2.0 * h / (k_s * t_fin))
    return math.tanh(m * L_fin) / (m * L_fin)
