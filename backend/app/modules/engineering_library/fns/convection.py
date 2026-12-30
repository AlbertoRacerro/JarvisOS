"""Internal convection in circular tubes (straight and helical): Nusselt numbers on the inside diameter."""

from __future__ import annotations

import math


def nu_laminar_const_T() -> float:
    from ht.conv_internal import laminar_T_const

    return laminar_T_const()


def nu_laminar_const_flux() -> float:
    from ht.conv_internal import laminar_Q_const

    return laminar_Q_const()


def nu_hausen_laminar(Re: float, Pr: float, L: float, D: float) -> float:
    from ht.conv_internal import laminar_entry_thermal_Hausen

    return laminar_entry_thermal_Hausen(Re=Re, Pr=Pr, L=L, Di=D)


def nu_baehr_stephan(Re: float, Pr: float, L: float, D: float) -> float:
    from ht.conv_internal import laminar_entry_Baehr_Stephan

    return laminar_entry_Baehr_Stephan(Re=Re, Pr=Pr, L=L, Di=D)


def nu_seider_tate_laminar(Re: float, Pr: float, L: float, D: float, mu_ratio: float = 1.0) -> float:
    from ht.conv_internal import laminar_entry_Seider_Tate

    return laminar_entry_Seider_Tate(Re=Re, Pr=Pr, L=L, Di=D, mu=mu_ratio, mu_w=1.0)


def nu_dittus_boelter(Re: float, Pr: float, heating: float = 1.0) -> float:
    from ht.conv_internal import turbulent_Dittus_Boelter

    return turbulent_Dittus_Boelter(Re=Re, Pr=Pr, heating=bool(round(heating)))


def nu_gnielinski(Re: float, Pr: float, eD: float = 0.0) -> float:
    from fluids.friction import friction_factor
    from ht.conv_internal import turbulent_Gnielinski

    return turbulent_Gnielinski(Re=Re, Pr=Pr, fd=friction_factor(Re=Re, eD=eD))


def nu_sieder_tate_turbulent(Re: float, Pr: float, mu_ratio: float = 1.0) -> float:
    from ht.conv_internal import turbulent_Sieder_Tate

    return turbulent_Sieder_Tate(Re=Re, Pr=Pr, mu=mu_ratio, mu_w=1.0)


def nu_petukhov(Re: float, Pr: float, eD: float = 0.0) -> float:
    from fluids.friction import friction_factor
    from ht.conv_internal import turbulent_Petukhov_Kirillov_Popov

    return turbulent_Petukhov_Kirillov_Popov(Re=Re, Pr=Pr, fd=friction_factor(Re=Re, eD=eD))


def nu_petukhov_plain(Re: float, Pr: float) -> float:
    """Petukhov-Kirillov-Popov with the plain 1.07 denominator (Incropera eq 8.62) and the smooth-tube factor."""
    f = (0.790 * math.log(Re) - 1.64) ** -2
    return (f / 8) * Re * Pr / (1.07 + 12.7 * math.sqrt(f / 8) * (Pr ** (2 / 3) - 1))


def nu_colburn(Re: float, Pr: float) -> float:
    from ht.conv_internal import turbulent_Colburn

    return turbulent_Colburn(Re=Re, Pr=Pr)


def nu_hausen_turbulent_entry(Re: float, Pr: float, D: float, L: float) -> float:
    from ht.conv_internal import turbulent_entry_Hausen

    return turbulent_entry_Hausen(Re=Re, Pr=Pr, Di=D, x=L)


def h_from_nu(Nu: float, k: float, D: float) -> float:
    return Nu * k / D


def dean(Re: float, D: float, Dc: float) -> float:
    from fluids.core import Dean

    return Dean(Re, D, Dc)


def helical_re_crit_schmidt(D: float, Dc: float) -> float:
    from fluids.friction import helical_transition_Re_Schmidt

    return helical_transition_Re_Schmidt(D, Dc)


def helical_re_crit_ito(D: float, Dc: float) -> float:
    from fluids.friction import helical_transition_Re_Ito

    return helical_transition_Re_Ito(D, Dc)


def helical_fd_laminar_schmidt(Re: float, D: float, Dc: float) -> float:
    from fluids.friction import helical_laminar_fd_Schmidt

    return helical_laminar_fd_Schmidt(Re, D, Dc)


def helical_fd_laminar_mori_nakayama(Re: float, D: float, Dc: float) -> float:
    from fluids.friction import helical_laminar_fd_Mori_Nakayama

    return helical_laminar_fd_Mori_Nakayama(Re, D, Dc)


def helical_fd_turbulent_schmidt(Re: float, D: float, Dc: float, eps: float = 0.0) -> float:
    from fluids.friction import helical_turbulent_fd_Schmidt

    return helical_turbulent_fd_Schmidt(Re, D, Dc, roughness=eps)


def helical_fd_turbulent_mori_nakayama(Re: float, D: float, Dc: float) -> float:
    from fluids.friction import helical_turbulent_fd_Mori_Nakayama

    return helical_turbulent_fd_Mori_Nakayama(Re, D, Dc)


def helical_nu_schmidt(Re: float, Pr: float, D: float, Dc: float) -> float:
    from ht.conv_internal import helical_turbulent_Nu_Schmidt

    return helical_turbulent_Nu_Schmidt(Re, Pr, D, Dc)


def helical_nu_mori_nakayama(Re: float, Pr: float, D: float, Dc: float) -> float:
    from ht.conv_internal import helical_turbulent_Nu_Mori_Nakayama

    return helical_turbulent_Nu_Mori_Nakayama(Re, Pr, D, Dc)


def helical_nu_xin_ebadian(Re: float, Pr: float, D: float, Dc: float) -> float:
    from ht.conv_internal import helical_turbulent_Nu_Xin_Ebadian

    return helical_turbulent_Nu_Xin_Ebadian(Re, Pr, D, Dc)
