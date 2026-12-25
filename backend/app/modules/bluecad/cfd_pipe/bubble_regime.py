"""Advisory bubble shape regime and closure validity for a twoPhaseEulerFoam setup (spec 502).

Pure and deterministic. It states what the selected drag, lift, dispersion and turbulence models were made for; it never changes
a setting and never blocks a run. The model formulas are those of the installed OpenFOAM v2412 sources
(``phaseSystemModels/twoPhaseEuler/interfacialModels``), evaluated for one bubble (gas fraction zero).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

_R = 8314.46261815324  # J/(kmol K)
_WATER_MU_REF = 9.0e-4  # Pa s, reference viscosity of the Grace correlation
_SPHERICAL_ASPECT = 0.9
_CAP_EOTVOS, _CAP_REYNOLDS = 40.0, 1.2
_TOMIYAMA_A = 24.0  # slightly contaminated water; the value the case writer puts in phaseProperties
_LIFT_EO = (1.39, 5.74)
_LIFT_LOG_MO = (-5.5, -2.8)

REGIME_LIMITS = (
    "spherical: Re < 1, or aspect ratio of at least 0.9 by E = 1/(1 + 0.163 Eo^0.757); cap: Eo >= 40 and Re >= 1.2; "
    "distorted otherwise (Clift, Grace & Weber 1978; Wellek et al. 1966; limits not verified against the originals)"
)


def _fmt(value: float) -> str:
    return f"{value:.3g}"


def _cd_re_schiller_naumann(re: float, _eo: float) -> float:
    return 24.0 * (1.0 + 0.15 * re**0.687) if re < 1000.0 else 0.44 * re


def _cd_re_ishii_zuber(re: float, eo: float) -> float:
    viscous = _cd_re_schiller_naumann(re, eo)
    distorted = 0.6666 * math.sqrt(eo) * re
    return min(distorted, re * 2.66667) if distorted >= viscous else viscous


def _cd_re_tomiyama(re: float, eo: float) -> float:
    return max(_TOMIYAMA_A * min(1.0 + 0.15 * re**0.687, 3.0), 8.0 * eo * re / (3.0 * eo + 12.0))


DRAG_CD_RE: dict[str, Callable[[float, float], float]] = {
    "SchillerNaumann": _cd_re_schiller_naumann,
    "IshiiZuber": _cd_re_ishii_zuber,
    "TomiyamaCorrelated": _cd_re_tomiyama,
}


def _balance_velocity(cd_re: Callable[[float, float], float], *, d: float, rho: float, mu: float, drive: float,
                      eo: float) -> float:
    """Rise velocity where the model's drag, 0.75 CdRe mu U / d^2, equals the buoyancy ``drive`` = drho g."""
    low, high = 0.0, 1.0
    def drag(u: float) -> float:
        return 0.75 * cd_re(rho * u * d / mu, eo) * mu * u / d**2
    while drag(high) < drive and high < 1e6:
        high *= 2.0
    for _ in range(100):
        mid = (low + high) / 2.0
        low, high = (mid, high) if drag(mid) < drive else (low, mid)
    return high


def tomiyama_lift_coefficient(eo_h: float, re: float) -> float:
    """``liftModels::TomiyamaLift::Cl`` as installed."""
    f = 0.0010422 * eo_h**3 - 0.0159 * eo_h**2 - 0.0204 * eo_h + 0.474
    if eo_h < 4.0:
        return min(0.288 * math.tanh(0.121 * re), f)
    return f if eo_h < 10.7 else -0.288


def _closure(model: str, status: str, valid_range: str, reason: str) -> dict[str, str]:
    return {"model": model, "status": status, "range": valid_range, "reason": reason}


def _drag(model: str, shape: str, eo: float, mo: float, re: float, own: float, expected: float) -> dict[str, str]:
    gives = f"its drag gives a {_fmt(own)} m/s rise against {_fmt(expected)} m/s expected"
    if model == "SchillerNaumann":
        inside = shape == "spherical" and re <= 1000.0
        why = (f"Rigid-sphere drag, and these bubbles are {shape}: {gives}." if not inside
               else f"These bubbles are spherical and behave as rigid spheres: {gives}.")
        return _closure(model, "inside" if inside else "outside",
                        "rigid spheres, Re up to about 1000 (Schiller & Naumann 1933; limit not verified)", why)
    if model == "IshiiZuber":
        return _closure(model, "inside",
                        "spherical, distorted and cap regimes, switching by itself (Ishii & Zuber 1979; no numeric "
                        "limits published, not verified)", f"Follows the {shape} regime: {gives}.")
    inside = 0.01 < eo < 1000.0 and 1e-14 < mo < 1e7 and 0.001 < re < 1e5
    return _closure(model, "inside" if inside else "outside",
                    "0.01 < Eo < 1000, 1e-14 < Mo < 1e7, 0.001 < Re < 1e5 (Tomiyama et al. 1998; limits not verified "
                    "against the original); A = 24, slightly contaminated water",
                    f"Single-bubble correlation for every shape: {gives}.")


def _lift(model: str, coeff: float | None, shape: str, eo: float, log_mo: float, re: float,
          aspect: float) -> dict[str, str]:
    installed = tomiyama_lift_coefficient(eo, re)  # the case writes aspect ratio 1, so Eo_H = Eo
    if model == "none":
        return _closure(model, "off", "no lift force", "Sideways migration of bubbles in shear is not modelled.")
    if model == "constantCoefficient":
        value = 0.0 if coeff is None else coeff
        inside = shape == "spherical" and value * installed >= 0
        return _closure(model, "inside" if inside else "outside",
                        "one constant for every size; 0.5 is the inviscid sphere value (Auton 1987, not verified)",
                        f"Cl = {_fmt(value)} is fixed; Tomiyama's correlation gives {_fmt(installed)} at this size.")
    outside = [name for name, value, (low, high) in (("Eo", eo, _LIFT_EO), ("log10 Mo", log_mo, _LIFT_LOG_MO))
               if not low <= value <= high]
    push = "toward the walls" if installed > 0 else "toward the column core"
    reason = f"Cl = {_fmt(installed)}, pushing bubbles {push}"
    reason += (f"; {' and '.join(outside)} outside the measured range, so this is an extrapolation" if outside
               else "")
    deformed = tomiyama_lift_coefficient(eo * aspect ** (-2.0 / 3.0), re)
    if deformed * installed < 0:
        reason += (f"; with the deformed bubble width Cl would be {_fmt(deformed)}, but the case keeps aspect "
                   "ratio 1")
    return _closure(model, "extrapolated" if outside else "inside",
                    f"{_LIFT_EO[0]} <= Eo <= {_LIFT_EO[1]}, {_LIFT_LOG_MO[0]} <= log10 Mo <= {_LIFT_LOG_MO[1]}, "
                    "glycerol-water (Tomiyama et al. 2002; limits not verified against the original)",
                    reason + ".")


def _turbulence(model: str, shape: str) -> dict[str, str]:
    if model == "laminar":
        return _closure(model, "off", "no turbulence model",
                        "Only molecular viscosity: any eddy the mesh does not resolve is missing, and Burns "
                        "dispersion adds nothing.")
    if model == "kEpsilonSato":
        return _closure(model, "extrapolated" if shape == "cap" else "inside",
                        "dispersed bubbles at gas fraction up to about 0.2, turbulence driven by liquid shear or "
                        "circulation; Sato viscosity 0.6 d alpha u_r (Sato & Sadatomi 1981, as the installed source cites it; limits not "
                        "verified against the original)",
                        "Liquid k-epsilon with wall functions plus a bubble viscosity of bubble-size length scale. "
                        "Turbulent energy made by bubble wakes is not modelled, so k is low where the mean shear is "
                        "weak.")
    return _closure(model, "caution",
                    "mixture k-epsilon with a bubble source, made to cover any gas fraction (Behzadi, Issa & Rusche "
                    "2004; limits not verified against the original)",
                    "In OpenFOAM v2412 the dissipation it solves gets no wall function, so wall dissipation is lost; "
                    "in a narrow column the eddy viscosity then comes out high and can hold a plume still.")


def _dispersion(model: str, turbulence: str) -> dict[str, str]:
    if model == "none":
        return _closure(model, "off", "no turbulent dispersion", "Liquid eddies do not spread the bubbles.")
    valid = "needs a Reynolds-averaged liquid (k-epsilon); no bubble-size limit published (not verified)"
    if turbulence == "laminar":
        return _closure(model, "outside", valid, "The liquid is laminar, so there is no eddy viscosity and Burns "
                                                 "adds nothing.")
    return _closure(model, "inside", valid, f"Spreads bubbles with the eddy viscosity of {turbulence}.")


def _assess(v: Mapping[str, Any]) -> dict[str, Any]:
    d = float(v["bubble_diameter_m"])
    rho = float(v["liquid_rho0_kg_m3"])
    mu = float(v["liquid_mu_pa_s"])
    sigma = float(v["surface_tension_n_m"])
    g = math.hypot(*v["gravity_m_s2"])
    rho_gas = float(v["outlet_pressure_pa"]) * float(v["gas_mol_weight_g_mol"]) / (_R * float(v["operating_temp_k"]))
    drho = abs(rho - rho_gas)
    eo = g * drho * d**2 / sigma
    mo = g * mu**4 * drho / (rho**2 * sigma**3)
    log_mo = math.log10(mo)

    h = 4.0 / 3.0 * eo * mo**-0.149 * (mu / _WATER_MU_REF) ** -0.14
    u_grace = 0.0
    if mo < 1e-3 and eo < 40.0 and h > 2.0:
        j = 0.94 * h**0.757 if h <= 59.3 else 3.42 * h**0.441
        u_grace = mu / (rho * d) * mo**-0.149 * (j - 0.857)
    if u_grace * rho * d / mu > 0.1:
        u, method = u_grace, "Grace et al. 1976 correlation for contaminated water (not verified against the original)"
    else:
        u = _balance_velocity(_cd_re_ishii_zuber, d=d, rho=rho, mu=mu, drive=drho * g, eo=eo)
        method = "Ishii-Zuber force balance (these bubbles are outside the Grace correlation's range)"
    re = rho * u * d / mu

    aspect = 1.0 / (1.0 + 0.163 * eo**0.757)
    if re < 1.0 or aspect >= _SPHERICAL_ASPECT:
        shape = "spherical"
    elif eo >= _CAP_EOTVOS and re >= _CAP_REYNOLDS:
        shape = "cap"
    else:
        shape = "distorted"

    turbulence = str(v["two_phase_turbulence"])
    drag = str(v["drag_model"])
    own = _balance_velocity(DRAG_CD_RE[drag], d=d, rho=rho, mu=mu, drive=drho * g, eo=eo)
    size = f"{_fmt(d * 1000.0)} mm"
    if v["diameter_model"] == "isothermal":
        size += " (reference size; it follows the pressure)"
    elif v["diameter_model"] == "IATE":
        size += " (inlet/initial size; local mean diameter varies via IATE)"
    fit_dispersion = "none" if turbulence == "laminar" else "Burns"
    return {
        "available": True,
        "summary": (f"{size} bubbles: {shape} (Eo {_fmt(eo)}, Mo {_fmt(mo)}), rise {_fmt(u)} m/s, Re {_fmt(re)}."),
        "eotvos": eo, "morton": mo, "terminal_velocity_m_s": u, "reynolds": re, "regime": shape,
        "velocity_method": method, "regime_limits": REGIME_LIMITS, "gas_density_kg_m3": rho_gas,
        "fit": {"drag_model": "IshiiZuber", "lift_model": "Tomiyama", "turbulent_dispersion_model": fit_dispersion,
                "two_phase_turbulence": "kEpsilonSato",
                "text": (f"Fits {shape} bubbles: IshiiZuber drag (changes regime by itself), Tomiyama lift (follows "
                         f"Eo), {'no dispersion for a laminar liquid' if fit_dispersion == 'none' else 'Burns dispersion'}"
                         ", kEpsilonSato turbulence at low gas fraction.")},
        "closures": {
            "drag_model": _drag(drag, shape, eo, mo, re, own, u),
            "lift_model": _lift(str(v["lift_model"]), v.get("lift_coeff"), shape, eo, log_mo, re, aspect),
            "turbulent_dispersion_model": _dispersion(str(v["turbulent_dispersion_model"]), turbulence),
            "two_phase_turbulence": _turbulence(turbulence, shape),
        },
    }


def bubble_regime(values: Mapping[str, Any]) -> dict[str, Any]:
    """Regime numbers and closure ranges for the admitted settings of one twoPhaseEulerFoam setup."""
    try:
        return _assess(values)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        # Advisory only: settings have open-ended domains, and an extreme property must not break the setup view.
        return {"available": False, "summary": "The bubble regime cannot be computed from these properties."}
