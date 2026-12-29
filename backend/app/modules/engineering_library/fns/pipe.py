"""Single-phase pipe flow: friction factors, pressure drop, loss coefficients, dimensionless numbers, entry lengths.

Every function takes SI keyword arguments named by the variable registry and returns a number or a dict.
"""

from __future__ import annotations

import math


def darcy_laminar(Re: float) -> float:
    from fluids.friction import friction_laminar

    return friction_laminar(Re)


def colebrook(Re: float, eD: float = 0.0) -> float:
    from fluids.friction import Colebrook

    return Colebrook(Re, eD)


def haaland(Re: float, eD: float = 0.0) -> float:
    from fluids.friction import Haaland

    return Haaland(Re, eD)


def swamee_jain(Re: float, eD: float = 0.0) -> float:
    from fluids.friction import Swamee_Jain_1976

    return Swamee_Jain_1976(Re, eD)


def blasius(Re: float) -> float:
    from fluids.friction import Blasius

    return Blasius(Re)


def mcadams(Re: float) -> float:
    return 0.184 * Re ** -0.20  # Darcy factor: the book gives 4f = 0.184 Re^-0.20 with f the Fanning factor


def prandtl_karman(Re: float) -> float:
    from fluids.friction import Prandtl_von_Karman_Nikuradse

    return Prandtl_von_Karman_Nikuradse(Re)


def friction_any_regime(Re: float, eD: float = 0.0) -> float:
    from fluids.friction import friction_factor

    return friction_factor(Re=Re, eD=eD)


def pressure_drop_straight(rho: float, u: float, D: float, L: float, mu: float, eps: float = 0.0) -> dict[str, float]:
    from fluids.friction import friction_factor

    Re = rho * u * D / mu
    f_D = friction_factor(Re=Re, eD=eps / D)
    return {"dP": f_D * (L / D) * rho * u * u / 2.0, "f_D": f_D, "Re": Re}


def reynolds(rho: float, u: float, D: float, mu: float) -> float:
    return rho * u * D / mu


def prandtl(cp: float, mu: float, k: float) -> float:
    return cp * mu / k


def graetz(D: float, L: float, Re: float, Pr: float) -> float:
    return D / L * Re * Pr


def entry_length_hydrodynamic_laminar(Re: float, D: float) -> float:
    return 0.0575 * Re * D


def entry_length_thermal_laminar(Re: float, Pr: float, D: float) -> float:
    return 0.05 * Re * Pr * D


def entry_length_hydrodynamic_turbulent(Re: float, D: float) -> float:
    return 1.359 * D * Re ** 0.25


def flow_area_velocity(Q: float, D: float) -> float:
    return 4.0 * Q / (math.pi * D * D)
