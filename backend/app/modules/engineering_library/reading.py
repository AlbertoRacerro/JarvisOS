"""What opening one formula entry shows: what a reader needs to use it, not the story of how it was checked.

The history (checks, notes on misprints and re-derivations, the worked example) is one argument away: it invited the
reader to work the formula out by hand instead of calling the function that was already checked against the source.
"""

from __future__ import annotations

from typing import Any

from .derive import resolve
from .evaluate import package_input

CHECKED = ("Already checked against its source: call it as printed with your values; do not work the formula out by hand "
           "(lib.source shows the code, history=true the record of the checks).")
PUBLISHED = ("From a published open-source package, tested there and not re-read by this library: call it as printed with your values; "
             "do not work the formula out by hand (lib.source shows the code).")
LEVEL_WORDS = {"official": "checked by two readers and an independent rewrite", "reviewed": "checked against its source",
               "draft": "a problem was reported; not offered as a formula",
               "package": "function of a published open-source package, not re-read by this library"}


def _number(value: float) -> float:
    return float(f"{value:.6g}")


def _source_line(entry: dict[str, Any]) -> str:
    if entry["level"] == "package":  # every reference of the docstring, numbered as its text numbers them
        return "; ".join(f"ref. {n}: {s['title']}" for n, s in enumerate(entry["source"], 1)) + f" ({entry['source'][0]['ref']})"
    first = entry["source"][0]
    return f"{first['author']} {first['year']}, {first['title']}, {first['ref']}"


def ready_call(entry: dict[str, Any], known: dict[str, Any] | None = None) -> str:
    """A call with every input by name: the user's values where there are any, the entry's worked example otherwise."""
    given = resolve(known) if known else None
    example = entry["examples"][0]["inputs"]
    lines: list[str] = []
    optional: list[str] = []
    needed: list[str] = []
    solves = entry.get("solves_for", [])
    for item in entry["inputs"]:
        symbol = item["symbol"]
        own = package_input(item, given) if given is not None and entry["level"] == "package" else None
        if own is not None:
            value, mark = own, ""
        elif given is not None and entry["level"] != "package" and symbol in given.values:
            value, mark = _number(given.values[symbol]), ""
        elif given is not None and entry["level"] != "package" and symbol in given.raw:
            value, mark = given.raw[symbol], ""
        elif symbol in example and not (given is not None and symbol in solves):
            value, mark = example[symbol], "  # example value"
        elif item.get("default") is not None:
            value, mark = item["default"], "  # default"
        else:
            (needed if item.get("optional") is False else optional).append(f"{symbol} [{item['unit']}]")
            continue
        lines.append(f"    {symbol}={value!r},{mark}")
    if needed:
        lines.append(f"    # still needed: {', '.join(needed)}")
    if optional:
        words = "optional" if entry["level"] == "package" else "optional, give together"
        lines.append(f"    # {words}: {', '.join(optional)}")
    if solves:
        lines.append(f"    # give all but one of {', '.join(solves)}: the one left out is the result")
    return f"import engineering_library as lib\nlib.calc({entry['id']!r},\n" + "\n".join(lines) + "\n)"


def formula_card(entry: dict[str, Any], level: str, known: dict[str, Any] | None = None, *, history: bool = False,
                 problem_types: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    card: dict[str, Any] = {
        "kind": "formula", "id": entry["id"], "title": entry["title"],
        "level": level, "level_means": LEVEL_WORDS.get(level, level),
        "gives": entry["gives"], "equation": entry["equation"],
        "inputs": [{k: item[k] for k in ("symbol", "unit", "def") if k in item} for item in entry["inputs"]],
        "valid": entry["ranges"], "accuracy": entry["accuracy"],
        "pitfalls": entry["pitfalls"], "source": _source_line(entry),
        "call": ready_call(entry, known), "note": PUBLISHED if level == "package" else CHECKED,
    }
    if history:
        card.update(
            path=entry["path"], requires=entry.get("requires", []), basis=entry["basis"], sources=entry["source"], example=entry["examples"][0],
            equation_checked=("by the reader only: " + entry["equation_check_note"] if entry.get("equation_check") == "reader"
                              else "numerically against the function"),
            checks=[{k: c.get(k) for k in ("kind", "who", "when", "how")} for c in entry["checks"]],
            problem_types=problem_types or [])
    return card


__all__ = ["formula_card", "ready_call"]
