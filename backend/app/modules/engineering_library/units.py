"""Values with units to coherent SI. A plain number is taken to be already in the unit the entry or registry states."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

_CELSIUS = re.compile(r"(?i)(\d)\s*(?:°\s*c|deg\s*c|degc|celsius|c)\s*$")
_FAHRENHEIT = re.compile(r"(?i)(\d)\s*(?:°\s*f|deg\s*f|degf|fahrenheit|f)\s*$")
TEMPERATURE_SYMBOLS = {"T", "T_in", "T_wall", "T_out"}


@lru_cache(maxsize=1)
def _registry() -> Any:
    import pint

    return pint.UnitRegistry(autoconvert_offset_to_baseunit=True)


def to_unit(value: Any, unit: str, *, temperature: bool = False) -> float:
    """``value`` (number or text such as ``"0.5 L/min"``) expressed in ``unit``. Raises ValueError when impossible."""
    if isinstance(value, bool):
        raise ValueError("a flag is not a number")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", ".")
    if re.fullmatch(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text):
        return float(text)
    if temperature or unit == "K":
        text = _CELSIUS.sub(r"\1 degC", text)
        text = _FAHRENHEIT.sub(r"\1 degF", text)
    registry = _registry()
    try:
        quantity = registry.Quantity(text)
        if unit == "1":
            return float(quantity.to("dimensionless").magnitude)
        return float(quantity.to(unit).magnitude)
    except Exception as error:  # pint raises several kinds
        raise ValueError(f"cannot read {value!r} as {unit}: {type(error).__name__}") from None
