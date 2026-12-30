"""Run one entry on a case: pick its inputs from the resolved namespace, call it, check `requires` and `valid`."""

from __future__ import annotations

import math
from typing import Any

from . import registry
from .derive import Resolution, canonical, resolve
from .units import TEMPERATURE_SYMBOLS, is_difference, same_unit, to_unit

FLAGS = {"true": True, "yes": True, "si": True, "1": True, "false": False, "no": False, "0": False}


def package_input(item: dict[str, Any], res: Resolution) -> Any:
    """What the printed call shows for one input of a package function: the user's own text or number, or the derived value."""
    if item["symbol"] in res.given:
        return res.given[item["symbol"]]
    value = _package_value(item, res)
    return None if value is None else float(f"{value:.6g}")


def _violations(items: list[dict[str, Any]], namespace: dict[str, float]) -> tuple[list[dict[str, Any]], list[str]]:
    broken, unchecked = [], []
    for item in items:
        value = namespace.get(item["on"])
        if value is None:
            unchecked.append(item["on"])
            continue
        low, high = item.get("min"), item.get("max")
        above = item.get("above")  # strictly greater: a diffusion coefficient of 1e-10 is small, not impossible
        if (low is not None and value < low) or (high is not None and value > high) or (above is not None and value <= above):
            broken.append({"on": item["on"], "value": value, "min": low if above is None else above, "max": high, "note": item.get("note", "")})
    return broken, unchecked


def _package_value(item: dict[str, Any], res: Resolution) -> Any:
    """What a package function receives for one input: the value under the name the function uses, in the unit its
    docstring states (a text with units is converted; a bare number is taken as given), or a derived value only when the
    registry symbol has exactly that unit. Nothing is guessed."""
    symbol = item["symbol"]
    if symbol in res.given:
        value = res.given[symbol]
        if item["kind"] == "flag":
            word = str(value).strip().lower().replace("ì", "i")
            if word not in FLAGS:
                raise ValueError(f"{symbol} is true or false, not {value!r}")
            return FLAGS[word]
        if item["kind"] == "text":
            return value
        number = to_unit(value, item["unit"], temperature=item["unit"] == "K", difference=is_difference(symbol, item["def"]))
        return int(number) if item.get("integer") and number.is_integer() else number  # a count the docstring types as int
    known = registry.variables().get(symbol)
    if known and symbol in res.values and same_unit(known["unit"], item["unit"]):
        return res.values[symbol]
    return None


def _unused(entry: dict[str, Any], res: Resolution, args: dict[str, Any]) -> list[str]:
    """Inputs the caller gave that changed nothing: a misspelt name must not pass for a value that was used."""
    looked_at = {item["on"] for key in ("ranges", "requires") for item in entry.get(key, [])}
    names = {name: canonical(name) for name in res.given}
    derived = any(symbol not in res.given and symbol not in names.values() for symbol in args)
    return [name for name, symbol in names.items() if not {name, symbol} & (set(args) | looked_at) and (symbol in res.raw or not derived)]


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def evaluate(entry: dict[str, Any], res: Resolution) -> dict[str, Any]:
    """Result of one entry. ``status``: ``ok`` (value given), ``missing`` (names what is needed), ``impossible``
    (an input that cannot occur, see ``requires``) or ``error``."""
    out: dict[str, Any] = {"id": entry["id"], "title": entry["title"], "level": entry["level"]}
    namespace = dict(res.values)
    args: dict[str, float] = {}
    missing, assumed = [], []
    for item in entry["inputs"]:
        symbol = item["symbol"]
        if entry["level"] == "package":
            try:
                value = _package_value(item, res)
            except ValueError as error:
                out.update(status="error", error=str(error))
                return out
            if value is not None:
                args[symbol] = value
            elif item.get("default") is not None:
                assumed.append(f"{symbol} = {item['default']} assumed (default of the function)")
            elif not item.get("optional"):
                missing.append({"symbol": symbol, "unit": item["unit"], "def": item["def"]})
            continue
        if symbol in res.values:
            args[symbol] = res.values[symbol]
        elif symbol in res.raw:
            try:
                args[symbol] = to_unit(res.raw[symbol], item["unit"], temperature=symbol in TEMPERATURE_SYMBOLS,
                                       difference=is_difference(symbol, item["def"]))
            except ValueError as error:
                out.update(status="error", error=str(error))
                return out
        elif item.get("optional"):
            continue  # not needed for the main result; the function leaves its extra output out
        elif "default" in item:
            args[symbol] = float(item["default"])
            assumed.append(f"{symbol} = {item['default']:g} assumed")
        else:
            missing.append({"symbol": symbol, "unit": item["unit"], "def": item["def"]})
    unread = [f"{item['symbol']}: {res.unread[item['symbol']]}" for item in entry["inputs"]
              if entry["level"] != "package" and item["symbol"] in res.unread and item["symbol"] not in args]
    if unread:  # given, but not understood: saying "missing" would send the caller to look for what they already gave
        out.update(status="error", error="; ".join(unread))
        return out
    if missing:
        out.update(status="missing", missing=missing)
        return out
    solved = [name for name in entry.get("solves_for", []) if name not in args]
    if entry.get("solves_for") and len(solved) != 1:
        out.update(status="error", error=f"give all but one of {', '.join(entry['solves_for'])}: the one left out is the result")
        return out
    namespace.update(args)
    impossible, _ = _violations(entry.get("requires", []), namespace)
    if impossible:
        out.update(status="impossible", impossible=impossible)
        return out
    try:
        result = registry.get_function(entry)(**args)
    except Exception as error:  # a library raising on a point is reported, never hidden
        out.update(status="error", error=f"{type(error).__name__}: {error}")
        return out
    gives = [g for g in entry["gives"] if g["name"] in solved] if solved else entry["gives"]
    if isinstance(result, (tuple, list)) and len(result) == len(gives):
        result = {g["name"]: v for g, v in zip(gives, result, strict=True)}  # several results, in the order of the docstring
    values = result if isinstance(result, dict) else {gives[0]["name"]: result}
    unit_of = {item["name"]: item["unit"] for item in gives}
    numbers = {k: _number(v) for k, v in values.items()}
    if any(v is None for v in numbers.values()):
        out.update(status="error", error="the function returned a value that is not a finite number")
        return out
    values = numbers
    namespace.update(values)
    outside, unchecked = _violations(entry.get("ranges", []), namespace)
    out.update(status="ok", values=[{"name": n, "value": v, "unit": unit_of.get(n, "")} for n, v in values.items()],
               in_range=not outside, outside_range=outside, unchecked=sorted(set(unchecked)), assumed=assumed,
               unused=_unused(entry, res, args), range_checked=entry["level"] != "package")
    return out


def run(entry: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    return evaluate(entry, resolve(known))


def example_problems(entry: dict[str, Any]) -> list[str]:
    """The worked examples that the function does not reproduce within their stated tolerance."""
    found = []
    for number, example in enumerate(entry["examples"], 1):
        result = run(entry, example["inputs"])
        if result["status"] != "ok":
            found.append(f"example {number}: {result['status']}")
            continue
        got = {item["name"]: item["value"] for item in result["values"]}
        for name, expected in example["expect"].items():
            value = got.get(name)
            scale = abs(expected) if expected else 1.0
            if value is None or abs(value - expected) > example["tol"] * scale:
                found.append(f"example {number}: {name} = {value}, expected {expected}")
    return found
