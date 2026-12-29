"""External convection, natural convection, radiation and conduction in cylinder walls (SI, registry symbols)."""

from __future__ import annotations

import math

G = 9.80665
SIGMA_SB = 5.670374419e-8


def nu_churchill_bernstein(Re: float, Pr: float) -> dict[str, float]:
    from ht.conv_external import Nu_cylinder_Churchill_Bernstein

    return {"Nu": Nu_cylinder_Churchill_Bernstein(Re=Re, Pr=Pr), "RePr": Re * Pr}


def nu_plate_laminar(Re: float, Pr: float) -> float:
    return 0.664 * Re ** 0.5 * Pr ** (1.0 / 3.0)


def nu_plate_turbulent_schlichting(Re: float, Pr: float) -> float:
    from ht.conv_external import Nu_horizontal_plate_turbulent_Schlichting

    return Nu_horizontal_plate_turbulent_Schlichting(Re=Re, Pr=Pr)


def rayleigh(beta_exp: float, dT_film: float, L_c: float, nu: float, Pr: float) -> dict[str, float]:
    gr = G * beta_exp * dT_film * L_c ** 3 / nu ** 2
    return {"Ra_L": gr * Pr, "Gr_L": gr}


def nu_churchill_chu_cylinder(Ra_L: float, Pr: float) -> float:
    from ht.conv_free_immersed import Nu_horizontal_cylinder_Churchill_Chu

    return Nu_horizontal_cylinder_Churchill_Chu(Pr=Pr, Gr=Ra_L / Pr)


def nu_churchill_chu_plate(Ra_L: float, Pr: float) -> float:
    from ht.conv_free_immersed import Nu_vertical_plate_Churchill

    return Nu_vertical_plate_Churchill(Pr=Pr, Gr=Ra_L / Pr)


def radiation_small_body(emissivity: float, A_s: float, T_s: float, T_surr: float) -> dict[str, float]:
    flux = emissivity * SIGMA_SB * (T_s ** 4 - T_surr ** 4)
    h_rad = emissivity * SIGMA_SB * (T_s + T_surr) * (T_s ** 2 + T_surr ** 2)
    return {"q_net": flux * A_s, "q_flux": flux, "h_rad": h_rad}


def conduction_cylinder(k_s: float, L_cyl: float, r_in: float, r_out: float, T_1: float, T_2: float) -> dict[str, float]:
    resistance = math.log(r_out / r_in) / (2 * math.pi * k_s * L_cyl)
    return {"q_cyl": (T_1 - T_2) / resistance, "R_cyl": resistance}


def critical_radius(k_s: float, h_out: float) -> dict[str, float]:
    return {"r_cr": k_s / h_out, "r_cr_sphere": 2 * k_s / h_out}
