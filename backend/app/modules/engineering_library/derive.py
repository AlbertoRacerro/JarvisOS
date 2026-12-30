"""Known values of a case -> one namespace of SI numbers, with the derived numbers (Re, Pr, Gz, L/D...) worked out.

Fluid properties come from CoolProp when a ``fluid`` and a temperature are given; every derivation is written in
``notes`` so the answer shows how each number was obtained.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from . import registry
from .units import TEMPERATURE_SYMBOLS, is_difference, to_unit

ALIASES = {
    "diameter": "D", "d": "D", "id": "D", "di": "D", "inside_diameter": "D", "inner_diameter": "D",
    "length": "L", "l": "L", "velocity": "u", "v": "u", "speed": "u", "flow": "Q", "flow_rate": "Q", "q": "Q",
    "density": "rho", "viscosity": "mu", "conductivity": "k", "thermal_conductivity": "k", "cp": "cp",
    "heat_capacity": "cp", "temperature": "T", "t": "T", "tw": "T_wall", "t_w": "T_wall", "wall": "T_wall",
    "wall_temperature": "T_wall", "t_wall": "T_wall", "tin": "T_in", "t_in": "T_in", "inlet": "T_in",
    "inlet_temperature": "T_in", "t_inlet": "T_in", "pressure": "P", "p": "P", "roughness": "eps",
    "epsilon": "eps", "coil_diameter": "Dc", "dc": "Dc", "reynolds": "Re", "re": "Re", "prandtl": "Pr", "pr": "Pr",
    "graetz": "Gz", "gz": "Gz", "ed": "eD", "e_d": "eD", "relative_roughness": "eD", "mu_w": "mu_w", "muw": "mu_w",
    "tape_thickness": "delta_t", "thickness": "delta_t", "twist_ratio": "y", "twist": "y", "wire_diameter": "e_wire",
    "wire_pitch": "p_coil", "fluid": "fluid", "liquid": "fluid", "pressure_drop": "dP", "span": "Lb", "load": "F", "force": "F",
}
FLUID_NAMES = {"water": "Water", "acqua": "Water", "air": "Air", "aria": "Air", "ethanol": "Ethanol",
               "etanolo": "Ethanol", "methanol": "Methanol", "glycerol": "Glycerol", "nitrogen": "Nitrogen",
               "azoto": "Nitrogen", "oxygen": "Oxygen", "ossigeno": "Oxygen", "co2": "CO2", "toluene": "Toluene",
               "propane": "Propane", "helium": "Helium", "hydrogen": "Hydrogen", "acetone": "Acetone"}
STANDARD_PRESSURE = 101325.0
DEFINITIONS = {"Re": "rho u D/mu", "Pr": "cp mu/k", "Gz": "(D/L) Re Pr", "L_D": "L/D", "mu_ratio": "mu/mu_w",
               "De": "Re sqrt(D/Dc)"}


@dataclass
class Resolution:
    values: dict[str, float] = field(default_factory=dict)  # SI numbers by symbol, given or derived
    raw: dict[str, Any] = field(default_factory=dict)  # values of symbols the registry does not know, as written
    given: dict[str, Any] = field(default_factory=dict)  # every value as the caller named it (a package function takes these)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unread: dict[str, str] = field(default_factory=dict)  # symbols that were given but could not be read, and why
    fluid: str | None = None


def canonical(name: str) -> str:
    key = re.sub(r"[\s-]+", "_", str(name).strip())
    if key in registry.variables() or key == "fluid":
        return key
    return ALIASES.get(key.lower(), key)


def fluid_properties(fluid: str, T: float, P: float, *, liquid_hint: bool = False) -> dict[str, float]:
    """rho, mu, cp, k of a pure fluid at (T, P). At or above saturation with a liquid known to be present, the
    saturated liquid at T is used (a wall at the boiling point does not turn the bulk into vapour)."""
    from CoolProp.CoolProp import PhaseSI, PropsSI

    def at(**state: float) -> dict[str, float]:
        if "Q" in state:
            args = ("T", T, "Q", state["Q"])
        else:
            args = ("T", T, "P", state["P"])
        return {"rho": PropsSI("D", *args, fluid), "mu": PropsSI("V", *args, fluid),
                "cp": PropsSI("C", *args, fluid), "k": PropsSI("L", *args, fluid)}

    if liquid_hint:
        try:
            phase = PhaseSI("T", T, "P", P, fluid)
        except Exception:
            phase = ""
        if phase in {"gas", "supercritical_gas", "twophase"} or phase == "":
            return at(Q=0)
    return at(P=P)


def resolve(known: dict[str, Any] | None) -> Resolution:  # noqa: C901 - one linear derivation table
    out = Resolution()
    variables = registry.variables()
    out.given = dict(known or {})
    for name, value in (known or {}).items():
        symbol = canonical(name)
        if symbol == "fluid":
            text = str(value).strip().lower()
            out.fluid = FLUID_NAMES.get(text, str(value).strip())
            continue
        if symbol in variables:
            try:
                out.values[symbol] = to_unit(value, variables[symbol]["unit"], temperature=symbol in TEMPERATURE_SYMBOLS,
                                             difference=is_difference(symbol, variables[symbol]["def"]))
            except ValueError as error:
                out.errors.append(str(error))
                out.unread[symbol] = str(error)
        else:
            out.raw[symbol] = value
    v = out.values
    if "T" not in v and "T_in" in v:
        v["T"] = v["T_in"]
        out.notes.append("properties taken at the inlet temperature (bulk temperature not given)")
    if out.fluid and "T" in v:
        pressure = v.get("P", STANDARD_PRESSURE)
        try:
            props = fluid_properties(out.fluid, v["T"], pressure)
            for name, value in props.items():
                v.setdefault(name, value)
            out.notes.append(f"{out.fluid} properties from CoolProp at {v['T'] - 273.15:.1f} C and {pressure:.0f} Pa")
            if "T_wall" in v and "mu_w" not in v:
                wall = fluid_properties(out.fluid, v["T_wall"], pressure, liquid_hint=True)
                v["mu_w"] = wall["mu"]
                out.notes.append(f"wall viscosity at {v['T_wall'] - 273.15:.1f} C (liquid state)")
        except Exception as error:
            out.errors.append(f"properties of {out.fluid} not available: {type(error).__name__}")
    for _ in range(6):  # a few passes settle the dependency order
        if "mu" in v and "mu_w" in v:
            v.setdefault("mu_ratio", v["mu"] / v["mu_w"])
        if {"cp", "mu", "k"} <= set(v):
            v.setdefault("Pr", v["cp"] * v["mu"] / v["k"])
        if "Q" in v and "D" in v and "u" not in v:
            v["u"] = 4.0 * v["Q"] / (math.pi * v["D"] ** 2)
            out.notes.append("u = 4Q/(pi D^2)")
        if "Q" in v and "rho" in v and "m_dot" not in v:
            v["m_dot"] = v["rho"] * v["Q"]
            out.notes.append("m_dot = rho Q")
        if "u" in v and "D" in v and "Q" not in v:
            v["Q"] = v["u"] * math.pi * v["D"] ** 2 / 4.0
        if {"rho", "u", "D", "mu"} <= set(v):
            v.setdefault("Re", v["rho"] * v["u"] * v["D"] / v["mu"])
        if "L" in v and "D" in v:
            v.setdefault("L_D", v["L"] / v["D"])
        if {"D", "L", "Re", "Pr"} <= set(v):
            v.setdefault("Gz", v["D"] / v["L"] * v["Re"] * v["Pr"])
        if "eps" in v and "D" in v:
            v.setdefault("eD", v["eps"] / v["D"])
        if "D" in v and "Dc" in v:
            v.setdefault("Di_Dc", v["D"] / v["Dc"])
        if "Re" in v and "Di_Dc" in v:
            v.setdefault("De", v["Re"] * math.sqrt(v["Di_Dc"]))
    for symbol in ("Re", "Pr", "Gz", "L_D", "mu_ratio", "De"):
        if symbol in v and symbol not in (known or {}) and not any(note.startswith(f"{symbol} worked out") for note in out.notes):
            out.notes.append(f"{symbol} worked out = {v[symbol]:.4g} ({DEFINITIONS[symbol]})")
    return out
