"""Check that the readable equation of an entry is the same as its function (used by the tests and the review script).

The equation text is parsed with sympy and compared numerically with the function around the worked examples. An
equation that cannot be parsed (piecewise, implicit, uses another entry) is declared ``equation_check = "reader"`` in the
entry, with a note; such an equation is checked by a reader only. Text format: ``target = expression`` then optional
``; helper = expression`` definitions. Powers are written ``^``, multiplication by a space.
"""

from __future__ import annotations

import math
import random
import re
from typing import Any

from . import registry

G = 9.80665
FLAGS = ("heating",)


def _namespace(sp: Any, symbols: list[str]) -> dict[str, Any]:
    local = {name: sp.Symbol(name) for name in symbols}
    local.update({"pi": sp.pi, "g": sp.Float(G), "sqrt": sp.sqrt, "tanh": sp.tanh, "sin": sp.sin,
                  "log10": lambda x: sp.log(x) / sp.log(10), "exp": sp.exp})
    return local


def parse(entry: dict[str, Any]) -> Any:
    """The right-hand side as a sympy expression in the input symbols, or None when the entry is reader-checked."""
    import sympy as sp  # type: ignore[import-untyped,import-not-found]
    from sympy.parsing.sympy_parser import (  # type: ignore[import-untyped,import-not-found]
        convert_xor,
        implicit_multiplication,
        parse_expr,
        standard_transformations,
    )

    if entry.get("equation_check") == "reader":
        return None
    text = entry["equation"]
    statements = [s.strip() for s in text.split(";")]
    first = statements[0]
    if " = " not in first:
        raise ValueError(f"{entry['id']}: equation is not 'name = expression'")
    helpers: dict[str, str] = {}
    for item in statements[1:]:
        name, _, rhs = item.partition(" = ")
        helpers[name.strip()] = rhs.split("   ")[0].strip()
    names = [i["symbol"] for i in entry["inputs"]] + list(helpers)
    local = _namespace(sp, names)
    transformations = standard_transformations + (convert_xor, implicit_multiplication)

    def to_expr(source: str) -> Any:
        source = re.sub(r"\s{2,}[\(\[].*$", "", source.strip())
        return parse_expr(source, local_dict=local, transformations=transformations, evaluate=True)

    rhs = to_expr(first.split(" = ", 1)[1])
    for _ in range(4):
        rhs = rhs.subs({local[name]: to_expr(expr) for name, expr in helpers.items()})
    unknown = {str(s) for s in rhs.free_symbols} - {i["symbol"] for i in entry["inputs"]}
    if unknown:
        raise ValueError(f"{entry['id']}: equation uses {sorted(unknown)} which are not inputs")
    return rhs


def _samples(entry: dict[str, Any], count: int, seed: int) -> list[dict[str, float]]:
    rng = random.Random(seed)
    base = dict(entry["examples"][0]["inputs"])
    rows = []
    for _ in range(count):
        row = {}
        for item in entry["inputs"]:
            symbol = item["symbol"]
            value = base.get(symbol, item.get("default", 1.0))
            if symbol in FLAGS:
                row[symbol] = float(rng.choice((0, 1)))
                continue
            value = float(value) * rng.uniform(0.8, 1.25)
            for rng_item in entry.get("ranges", []):
                if rng_item["on"] == symbol:
                    value = min(max(value, rng_item.get("min", -math.inf)), rng_item.get("max", math.inf))
            row[symbol] = value
        rows.append(row)
    return rows


def compare(entry: dict[str, Any], count: int = 25, seed: int = 7) -> dict[str, Any]:
    """``{"checked": "sympy"|"reader", "points": n, "max_rel_diff": x}``."""
    import sympy as sp  # type: ignore[import-untyped,import-not-found]

    expression = parse(entry)
    if expression is None:
        return {"checked": "reader", "points": 0, "max_rel_diff": None, "note": entry.get("equation_check_note", "")}
    function = registry.get_function(entry)
    symbols = [sp.Symbol(i["symbol"]) for i in entry["inputs"]]
    lam = sp.lambdify(symbols, expression, "math")
    target = entry["gives"][0]["name"]
    worst, used = 0.0, 0
    for row in _samples(entry, count, seed):
        try:
            got = function(**row)
            if isinstance(got, dict):
                got = got[target]
            want = lam(*[row[i["symbol"]] for i in entry["inputs"]])
        except (ValueError, ZeroDivisionError, OverflowError):
            continue
        if isinstance(want, complex) or not math.isfinite(float(got)) or not math.isfinite(float(want)):
            continue
        worst = max(worst, abs(float(got) - float(want)) / max(abs(float(want)), 1e-300))
        used += 1
    return {"checked": "sympy", "points": used, "max_rel_diff": worst}
