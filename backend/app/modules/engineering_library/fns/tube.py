"""Energy balance of a tube with an isothermal wall, and the fouled coefficient."""

from __future__ import annotations

import math


def outlet_temperature_isothermal(h: float, D: float, L: float, m_dot: float, cp: float, T_in: float,
                                  T_wall: float) -> dict[str, float]:
    ntu = h * math.pi * D * L / (m_dot * cp)
    T_out = T_wall - (T_wall - T_in) * math.exp(-ntu)
    return {"T_out": T_out, "Qdot": m_dot * cp * (T_out - T_in)}


def fouled_coefficient(h: float, Rf: float) -> float:
    return 1.0 / (1.0 / h + Rf)
