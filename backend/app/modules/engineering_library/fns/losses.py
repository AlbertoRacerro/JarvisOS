"""Local (minor) losses, pump heads and cavitation: loss coefficients of fittings, NPSH, pump power, affinity laws.

SI arguments named by the registry symbols. Loss coefficients K refer to the velocity stated in each entry.
"""

from __future__ import annotations

G = 9.80665


def minor_loss(K: float, rho: float, u: float) -> dict[str, float]:
    return {"dP": K * rho * u * u / 2.0, "h_loss": K * u * u / (2.0 * G)}


def k_exit() -> float:
    return 1.0


def k_entrance_sharp() -> dict[str, float]:
    from fluids.fittings import entrance_sharp

    return {"K": entrance_sharp(method="Crane"), "K_rennels": entrance_sharp(method="Rennels")}


def k_entrance_rounded(D: float, r_round: float) -> float:
    from fluids.fittings import entrance_rounded

    return entrance_rounded(Di=D, rc=r_round, method="Rennels")


def _check_diameters(D_small: float, D_large: float) -> None:
    if not D_large > D_small:
        raise ValueError(f"D_large ({D_large:g} m) must be larger than D_small ({D_small:g} m): the large pipe is the bigger one")


def k_sudden_expansion(D_small: float, D_large: float) -> float:
    _check_diameters(D_small, D_large)
    return (1.0 - (D_small / D_large) ** 2) ** 2


def k_sudden_contraction(D_small: float, D_large: float) -> float:
    from fluids.fittings import contraction_sharp

    _check_diameters(D_small, D_large)
    return contraction_sharp(Di1=D_large, Di2=D_small, method="Rennels")


def k_bend_rennels(D: float, r_bend: float, bend_angle: float, Re: float) -> dict[str, float]:
    from fluids.fittings import bend_rounded

    return {"K": bend_rounded(Di=D, angle=bend_angle, rc=r_bend, Re=Re, method="Rennels"), "r_over_D": r_bend / D}


def k_bend_crane(D: float, r_bend: float, bend_angle: float) -> dict[str, float]:
    from fluids.fittings import bend_rounded_Crane

    # fluids holds r/D at the ends of the table (1 and 20) outside it; the range of the entry flags such a case
    return {"K": bend_rounded_Crane(Di=D, angle=bend_angle, rc=r_bend), "r_over_D": r_bend / D}


def _f_t(D: float, f_D: float | None) -> float:
    from fluids.fittings import ft_Crane

    return ft_Crane(D) if f_D is None else f_D


def ft_crane(D: float) -> float:
    return _f_t(D, None)


def k_gate_open(D: float, f_D: float | None = None) -> float:
    return 8.0 * _f_t(D, f_D)


def k_globe_open(D: float, f_D: float | None = None) -> float:
    return 340.0 * _f_t(D, f_D)


def k_ball_open(D: float, f_D: float | None = None) -> float:
    return 3.0 * _f_t(D, f_D)


def k_swing_check(D: float, f_D: float | None = None) -> dict[str, float]:
    f_t = _f_t(D, f_D)
    return {"K": 50.0 * f_t, "K_angled": 100.0 * f_t}


def equivalent_length(K: float, D: float, f_D: float) -> float:
    return K * D / f_D


def npsh_available(P: float, p_v: float, rho: float, h_s: float, h_f: float = 0.0) -> float:
    return (P - p_v) / (rho * G) + h_s - h_f


def pump_power(rho: float, Q: float, H_head: float, eta: float | None = None) -> dict[str, float]:
    hydraulic = rho * G * Q * H_head
    out = {"P_hyd": hydraulic}
    if eta is not None:
        out["P_shaft"] = hydraulic / eta
    return out


def affinity_speed(Q: float, H_head: float, N: float, N_2: float, Pw: float | None = None) -> dict[str, float]:
    ratio = N_2 / N
    out = {"Q_2": Q * ratio, "H_2": H_head * ratio ** 2}
    if Pw is not None:
        out["P_2"] = Pw * ratio ** 3
    return out


def affinity_similar(Q: float, H_head: float, N: float, N_2: float, Di: float, Di_2: float,
                     Pw: float | None = None) -> dict[str, float]:
    speed, size = N_2 / N, Di_2 / Di
    out = {"Q_2": Q * speed * size ** 3, "H_2": H_head * speed ** 2 * size ** 2}
    if Pw is not None:
        out["P_2"] = Pw * speed ** 3 * size ** 5
    return out


def thoma(NPSH_a: float, H_head: float) -> float:
    return NPSH_a / H_head


def cavitation_number(P: float, p_v: float, rho: float, u: float) -> float:
    return (P - p_v) / (0.5 * rho * u * u)
