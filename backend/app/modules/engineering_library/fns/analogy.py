"""Heat and mass transfer correlations of the heat-species analogy, and the numbers that go with them (SI, registry symbols).

The same correlation holds for heat (Nu, Pr, Ra_L) and for a species (Sh, Sc, Ra_m); each pair of functions below only
differs in the names of its arguments, which are those of the registry. Numbers with no argument are printed constants.
"""

from __future__ import annotations

import math


# ---- conduction (or diffusion) only
def nu_sphere_conduction() -> float:
    return 2.0


def sh_sphere_diffusion() -> float:
    return 2.0


def nu_plate_conduction() -> float:
    return 1.0


def sh_plate_diffusion() -> float:
    return 1.0


def _annulus(D_1: float, D_2: float) -> float:
    if D_2 <= D_1:
        raise ValueError("D_2 must be larger than D_1")
    return 2.0 / math.log(D_2 / D_1)


def nu_annulus_conduction(D_1: float, D_2: float) -> float:
    return _annulus(D_1, D_2)


def sh_annulus_diffusion(D_1: float, D_2: float) -> float:
    return _annulus(D_1, D_2)


def nu_long_term() -> dict[str, float]:
    return {"Nu_plate": 4.93, "Nu_sphere": 6.6, "Nu_cylinder": 5.8}


def sh_long_term() -> dict[str, float]:
    return {"Sh_plate": 4.93, "Sh_sphere": 6.6, "Sh_cylinder": 5.8}


# ---- laminar flow in tubes (Gz here is the inverse Graetz number x/(D Re Pr) of the source)
def nu_tube_developing_local(Gz_inv: float) -> float:
    return 1.08 * Gz_inv ** (-1.0 / 3.0)


def sh_tube_developing_local(Gz_m_inv: float) -> float:
    return 1.08 * Gz_m_inv ** (-1.0 / 3.0)


def nu_tube_developing_average(Gz_inv: float) -> float:
    return 1.62 * Gz_inv ** (-1.0 / 3.0)


def sh_tube_developing_average(Gz_m_inv: float) -> float:
    return 1.62 * Gz_m_inv ** (-1.0 / 3.0)


def sh_tube_developed() -> float:
    return 3.66


# ---- forced convection
def nu_tube_turbulent(Re: float, Pr: float) -> float:
    return 0.027 * Re ** 0.8 * Pr ** (1.0 / 3.0)


def sh_tube_turbulent(Re: float, Sc: float) -> float:
    return 0.027 * Re ** 0.8 * Sc ** (1.0 / 3.0)


def nu_plate_local(Re: float, Pr: float) -> float:
    return 0.332 * Re ** 0.5 * Pr ** (1.0 / 3.0)


def sh_plate_local(Re: float, Sc: float) -> float:
    return 0.332 * Re ** 0.5 * Sc ** (1.0 / 3.0)


def nu_cylinder_crossflow(Re: float, Pr: float) -> float:
    return 0.57 * Re ** 0.5 * Pr ** (1.0 / 3.0)


def sh_cylinder_crossflow(Re: float, Sc: float) -> float:
    return 0.42 * Sc ** 0.2 + 0.57 * Re ** 0.5 * Sc ** (1.0 / 3.0)


def nu_sphere_flow(Re: float, Pr: float) -> float:
    return 2.0 + 0.66 * Re ** 0.5 * Pr ** (1.0 / 3.0)


def sh_sphere_flow(Re: float, Sc: float) -> float:
    return 2.0 + 0.66 * Re ** 0.5 * Sc ** (1.0 / 3.0)


# ---- free convection
def nu_vertical_plate_laminar(Ra_L: float) -> float:
    return 0.52 * Ra_L ** 0.25


def sh_vertical_plate_laminar(Ra_m: float) -> float:
    return 0.55 * Ra_m ** 0.25


def nu_vertical_plate_turbulent(Ra_L: float) -> float:
    return 0.12 * Ra_L ** (1.0 / 3.0)


def sh_vertical_plate_turbulent(Ra_m: float) -> float:
    return 0.13 * Ra_m ** (1.0 / 3.0)


def nu_horizontal_plates_conduction(Ra_L: float) -> float:  # Ra_L only serves the range check
    return 1.0


def sh_horizontal_plates_conduction(Ra_m: float) -> float:  # Ra_m only serves the range check
    return 1.0


def nu_horizontal_plates_laminar(Ra_L: float) -> float:
    return 0.15 * Ra_L ** 0.25


def nu_horizontal_plates_turbulent(Ra_L: float) -> float:
    return 0.17 * Ra_L ** (1.0 / 3.0)


def sh_horizontal_plates_turbulent(Ra_m: float) -> float:
    return 0.17 * Ra_m ** (1.0 / 3.0)


def nu_above_hot_plate(Ra_L: float) -> float:
    return 0.17 * Ra_L ** (1.0 / 3.0)


def sh_above_plate_laminar(Ra_m: float) -> float:
    return 0.54 * Ra_m ** 0.25


def sh_above_plate_turbulent(Ra_m: float) -> float:
    return 0.15 * Ra_m ** (1.0 / 3.0)


# ---- numbers and relations of the analogy
def chilton_colburn(h: float, rho: float, cp: float, Le: float) -> float:
    return h / (rho * cp) * Le ** (-2.0 / 3.0)


def schmidt(nu: float, D_diff: float) -> float:
    return nu / D_diff


def lewis(a_th: float, D_diff: float) -> float:
    return a_th / D_diff


def sherwood_from_k(k_m: float, l_char: float, D_diff: float) -> float:
    return k_m * l_char / D_diff


def fourier_heat(a_th: float, t_time: float, l_char: float) -> float:
    return a_th * t_time / l_char ** 2


def fourier_species(D_diff: float, t_time: float, l_char: float) -> float:
    return D_diff * t_time / l_char ** 2


def henry_law(p_i: float, x_i: float) -> float:
    return p_i / x_i
