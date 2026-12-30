"""Values with units to coherent SI. A plain number is taken to be already in the unit the entry or registry states."""

from __future__ import annotations

import re
from functools import cache, lru_cache
from typing import Any

_CELSIUS = re.compile(r"(?i)(\d)\s*(?:°\s*c|deg\s*c|degc|celsius|c)\s*$")
_FAHRENHEIT = re.compile(r"(?i)(\d)\s*(?:°\s*f|deg\s*f|degf|fahrenheit|f)\s*$")
_TURNS_PER_MINUTE = re.compile(r"(?i)\b(revs?|giri|r)\s*/\s*min\b")
_TURNS = re.compile(r"(?i)\b(revs?|giri|giro)\b")
TEMPERATURE_SYMBOLS = {"T", "T_in", "T_wall", "T_out"}
DIFFERENCE = re.compile(r"(?i)^(excess\b|temperature (difference|change|rise|drop)\b)")


def is_difference(symbol: str, definition: str) -> bool:
    """A temperature difference: 5 degC of it are 5 K, not 278 K."""
    return symbol.startswith("dT") or bool(DIFFERENCE.search(definition.strip()))


@cache
def same_unit(one: str, other: str) -> bool:
    """``W/(m*K)`` and ``W/m/K`` are one unit written in two ways."""
    if one == other:
        return True
    registry = _registry()
    try:
        first, second = registry.Quantity(1.0, one), registry.Quantity(1.0, other)
        return bool(first.units.dimensionality == second.units.dimensionality and abs(first.to(other).magnitude - 1.0) < 1e-12)
    except Exception:  # a unit the docstring writes in words is the same only when written the same
        return False


@lru_cache(maxsize=1)
def _registry() -> Any:
    import pint

    return pint.UnitRegistry(autoconvert_offset_to_baseunit=True)


def _per_time(registry: Any, unit: str) -> bool:
    """A plain "per time" unit, with no angle in it."""
    try:
        return str(registry.Quantity(1.0, unit).to_root_units().units) == "1 / second"
    except Exception:
        return False


def to_unit(value: Any, unit: str, *, temperature: bool = False, difference: bool = False) -> float:
    """``value`` (number or text such as ``"0.5 L/min"``) expressed in ``unit``. Raises ValueError when impossible."""
    if isinstance(value, bool):
        raise ValueError("a flag is not a number")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", ".")
    if re.fullmatch(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text):
        return float(text)
    text = _TURNS.sub("revolution", _TURNS_PER_MINUTE.sub("rpm", text))
    if temperature or unit == "K":
        text = _CELSIUS.sub(r"\1 degC", text)
        text = _FAHRENHEIT.sub(r"\1 degF", text)
    if difference:
        text = text.replace("degC", "delta_degC").replace("degF", "delta_degF")
    registry = _registry()
    try:
        quantity = registry.Quantity(text)
        if _per_time(registry, unit) and "radian" in str(quantity.to_root_units().units):
            unit = "revolution/s" if unit == "1/s" else f"revolution*{unit}"  # a speed asked in turns: 60 rpm is 1 per second, not 2 pi
        if unit == "1":
            return float(quantity.to("dimensionless").magnitude)
        return float(quantity.to(unit).magnitude)
    except Exception as error:  # pint raises several kinds
        raise ValueError(f"cannot read {value!r} as {unit}: {type(error).__name__}") from None
