"""Engineering library: formulas, correlations and problem types found and used in one step.

In a calculation script (one import, one call)::

    import engineering_library as lib
    nu = lib.calc("nu-gnielinski", Re=5e4, Pr=7)      # a float that also carries .warnings
    print(lib.source("nu-gnielinski"))                  # the function itself, to adapt it to an unusual case
    f = lib.fn("nu-gnielinski")                         # the plain Python function (SI arguments, no unit parsing)

Inside the backend the same functions serve the ``jarvis_formulas`` tool. This package imports nothing from ``app``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import book, local, reading, registry, search
from .derive import resolve
from .evaluate import evaluate as _evaluate

__all__ = ["calc", "card", "find", "browse", "suggest", "use", "fn", "source", "Value"]
NOT_IN_LIBRARY = "The library does not have this (search words recorded in the local missing list)."
NOTHING_WHOLE = "No entry covers the whole request; the ones under weaker_matches share part of its words: open those that fit with id=<name>."
PROBLEM_NOTE = registry.PROBLEM_NOTE


def _sig(value: float) -> float:
    return float(f"{value:.6g}")


def _valid_text(entry: dict[str, Any]) -> str:
    parts = []
    for item in entry.get("ranges", []):
        low, high = item.get("min"), item.get("max")
        span = f"{low:g}..{high:g}" if low is not None and high is not None else (f">={low:g}" if low is not None else f"<={high:g}")
        parts.append(f"{item['on']} {span}")
    return "; ".join(parts) or entry.get("valid_text") or "not limited"


def _gives_text(entry: dict[str, Any]) -> str:
    return ", ".join(f"{g['name']} [{g['unit']}]" for g in entry["gives"])


def _line(entry: dict[str, Any], level: str, result: dict[str, Any] | None) -> dict[str, Any]:
    row: dict[str, Any] = {"id": entry["id"], "title": entry["title"], "level": level, "gives": _gives_text(entry),
                           "valid": _valid_text(entry), "regime": ", ".join(registry.facet_values(entry, "regime")) or "-",
                           "geometry": ", ".join(registry.facet_values(entry, "geometry")) or "-", "basis": entry["basis"]}
    if result is None:
        return row
    status = result["status"]
    if status == "ok":
        row["value"] = {v["name"]: _sig(v["value"]) for v in result["values"]}
        if not result["in_range"]:
            row["outside_range"] = [f"{o['on']}={_sig(o['value'])} outside {o['min']}..{o['max']}" for o in result["outside_range"]]
        if result["assumed"]:
            row["assumed"] = result["assumed"]
        if not result["range_checked"]:
            row["range_checked"] = False
    elif status == "missing":
        row["needs"] = [f"{m['symbol']} [{m['unit']}]" for m in result["missing"]]
    elif status == "impossible":
        row["impossible"] = [f"{o['on']}={_sig(o['value'])}: {o['note']}" for o in result["impossible"]]
    else:
        row["error"] = result.get("error", "")
    return row


def _differences(lines: list[dict[str, Any]]) -> list[str]:
    """What tells the listed formulas apart (regime, geometry, valid range, basis); the rest is identical and not repeated."""
    if len(lines) < 2:
        return []
    return [key for key in ("regime", "geometry", "valid", "basis") if len({line[key] for line in lines}) > 1]


def _spread(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[tuple[str, float]]] = {}
    for line in lines:
        if "value" in line and "outside_range" not in line and line.get("range_checked", True):
            for name, value in line["value"].items():
                groups.setdefault(name, []).append((line["id"], value))
    out = []
    for name, items in groups.items():
        values = [v for _, v in items]
        if len(values) >= 2 and min(values) > 0:
            out.append({"quantity": name, "among": [i for i, _ in items], "min": min(values), "max": max(values),
                        "spread_pct": round(100.0 * (max(values) - min(values)) / min(values), 1)})
    return out


def subjects() -> list[str]:
    """The areas of the library (first level of the tree) with how many entries each, for the tool description.

    Grouped by area, not by branch: the text stays the same size however many branches are added.
    """
    counts: dict[str, int] = {}
    for entry in registry.load().entries.values():
        area = entry["branch"].split("/")[0].replace("-", " ")
        counts[area] = counts.get(area, 0) + 1
    return [f"{area} ({n})" for area, n in sorted(counts.items())]


def find(q: str, known: dict[str, Any] | None = None, local_dir: Path | None = None, weaker: bool = False) -> dict[str, Any]:
    """Everything in the library that applies to the request (see search.py), calculated when ``known`` is enough."""
    catalog = registry.load()
    reports = local.open_problems(local_dir) if local_dir else []
    found = search.match(q)
    resolution = resolve(known) if known else None
    if resolution is not None and "Re" in resolution.values:  # rank the entries valid at this Re first
        found = search.match(q, known_re=resolution.values["Re"])
    rows, drafts = [], []
    for entry_id in found["ids"]:
        entry = catalog.entries[entry_id]
        level = registry.effective_level(entry, reports)
        if level == "draft":
            drafts.append({"title": entry["title"], "source": _source_short(entry), "level": "draft",
                           "note": "a problem was reported on this entry; not offered as a formula until rechecked"})
            continue
        rows.append((entry, level))
    curated = [row for row in rows if row[1] != "package"]
    out: dict[str, Any] = {"request": {"filters": found["filters"], "typos_fixed": found["typos"]}}
    # Entries read from package docstrings come after the curated ones; when they would make the list too long they are
    # grouped by branch with their names, and the curated entries are still listed one by one.
    listed = rows if len(rows) <= search.BROAD else (curated if len(curated) <= search.BROAD else [])
    lines = [_line(entry, level, _evaluate(entry, resolution) if resolution else None) for entry, level in listed]
    out["found"], out["shown"] = len(rows), len(lines)
    if rows and not listed:
        out["too_broad"] = (f"{len(rows)} entries apply; none listed one by one. Go down with branch=<name> "
                            "or add what is wanted (geometry, regime, quantity).")
        out["branches"] = search.branch_counts([entry["id"] for entry, _ in rows], name_them=True)
    elif rows:
        lines.sort(key=lambda row: ("outside_range" in row or "needs" in row or "impossible" in row or "error" in row, ))
        differ = _differences(lines)
        for line in lines:  # only what differs is kept on each line; the full record is one call away
            for key in ("regime", "geometry", "valid", "basis"):
                if key not in differ:
                    line.pop(key, None)
        out["entries"] = lines
        if differ:
            out["they_differ_by"] = differ + ["(read each title: it states the assumption)"]
        if resolution:
            out["spread_among_valid"] = _spread(lines)
        if len(listed) < len(rows):
            out["package_functions"] = {"found": len(rows) - len(curated),
                                        "note": "published open-source package functions, not re-read by us; open one with id=<name>",
                                        "branches": search.branch_counts([e["id"] for e, level in rows if level == "package"], name_them=True)}
    if found["weaker"]:  # nothing the words touch is hidden: counted here, named when asked for
        out["weaker_matches"] = {"found": len(found["weaker"]), "note": "they share only part of the words", **(
            {"branches": search.branch_counts(found["weaker"], name_them=True)} if weaker or not rows  # with no better answer they are the answer
            else {"list_them": "the same search with weaker=true"})}
    if found["ambiguous"]:
        words = " and ".join(f"'{w}'" for w in found["ambiguous"])
        out["ambiguous"] = (f"{words} alone does not say which device: wire coil inside a straight tube, helically coiled tube "
                            "or twisted tape. Entries of all the groups that fit are shown; say which one is meant to narrow it.")
    left_out = search.not_listed(catalog, found["filters"], set(found["ids"]))
    if left_out:
        out["not_listed"] = left_out
    if resolution and resolution.notes:
        out["derived"] = resolution.notes
    if resolution and resolution.errors:
        out["input_errors"] = resolution.errors
    if found["problems"]:
        out["problem_types"] = [{"id": p, "title": catalog.problems[p]["title"]} for p in found["problems"]]
        out["problem_note"] = PROBLEM_NOTE
    if local_dir:
        drafts += local.find_drafts(local_dir, found["tokens"])
    if drafts:
        out["drafts_found"] = drafts
    book_hits = book.match(local_dir, found["tokens"]) if local_dir else []
    if book_hits:
        out["book"] = _book_answer(book_hits)
    if local_dir and book.load(local_dir)[1]:
        out["book_problems"] = book.load(local_dir)[1]
    if not rows and not book_hits:
        out["answer"] = NOTHING_WHOLE if found["weaker"] else NOT_IN_LIBRARY
        out["missing_recorded"] = True
        if local_dir:
            local.record_missing(local_dir, q)
    return out


def _book_answer(hits: list[tuple[dict[str, Any], list[str]]]) -> dict[str, Any]:
    """Tables and curves of the local book folder that apply: one line each, or the branches with counts and names when many."""
    note = "tables and curves kept in the local data folder, not re-read by this library; open one with id=<id>"
    if len(hits) <= search.BROAD:
        return {"found": len(hits), "note": note, "entries": [book.line(entry, rows) for entry, rows in hits]}
    return {"found": len(hits), "note": note, "branches": book.branch_counts([entry for entry, _ in hits])}


def _source_short(entry: dict[str, Any]) -> str:
    first = entry["source"][0]
    return f"{first['author']} {first['year']}, {first['title']}"


def card(entry_id: str, local_dir: Path | None = None, known: dict[str, Any] | None = None,
         history: bool = False) -> dict[str, Any]:
    """One entry or problem type: definitions, equation, ranges, pitfalls, source and a ready call; ``history`` adds the checks."""
    catalog = registry.load()
    if entry_id in catalog.problems:
        problem = catalog.problems[entry_id]
        return {"kind": "problem_type", "id": entry_id, "title": problem["title"], "note": PROBLEM_NOTE,
                "steps": problem["steps"], "common_mistakes": problem["mistakes"],
                "orders_of_magnitude": problem["magnitudes"],
                "formulas": [{"id": f, "title": catalog.entries[f]["title"], "level": catalog.entries[f]["level"]}
                             for f in problem["formulas"] if f in catalog.entries],
                "method_sheet": problem.get("method_sheet")}
    entry = catalog.entries.get(entry_id)
    if entry is None:
        return {"error": f"unknown id {entry_id}", "hint": "use find or browse"}
    reports = local.open_problems(local_dir) if local_dir else []
    served = [{"id": p, "title": catalog.problems[p]["title"]} for p in catalog.serves.get(entry_id, [])]
    return reading.formula_card(entry, registry.effective_level(entry, reports), known, history=history, problem_types=served)


def use(entry_id: str, known: dict[str, Any] | None = None, local_dir: Path | None = None,
        history: bool = False) -> dict[str, Any]:
    table = book.item(local_dir, entry_id) if entry_id not in registry.load().entries else None
    if table is not None:
        return book.read(table, known)
    out = card(entry_id, local_dir, known, history)
    entry = registry.load().entries.get(entry_id)
    if entry is not None and out.get("level") != "draft":
        result = _evaluate(entry, resolve(known)) if known else None
        if result is not None:
            out["result"] = _line(entry, out["level"], result)
            if result.get("unused"):
                out["result"]["not_used"] = result["unused"]
            gives = {g["name"] for g in entry["gives"]}  # what the entry works out itself is not shown a second way
            out["derived"] = [note for note in resolve(known).notes if note.split(" ", 1)[0] not in gives]
    return out


def fn(entry_id: str) -> Any:
    """The plain Python function of an entry (SI arguments named by the registry symbols)."""
    return registry.get_function(registry.load().entries[entry_id])


def source(entry_id: str) -> str:
    """The source text of the entry's function, to read it or to adapt it. A modified copy is simply your own code."""
    import inspect

    return inspect.getsource(fn(entry_id))


def browse(branch: str = "", local_dir: Path | None = None) -> dict[str, Any]:
    prefix = branch.strip("/ ")
    shown = book.browse(local_dir, prefix)
    if shown is not None:
        return shown
    out = search.browse(branch)
    items = book.load(local_dir)[0]
    if not prefix and items:  # the local book folder is one more branch of the root
        out["sub_branches"] = sorted([*out["sub_branches"], {"name": "book", "entries": len(items)}], key=lambda row: row["name"])
    return out


def suggest(text: str) -> dict[str, Any]:
    return search.suggest(text)


class Value(float):
    """A calculated number that remembers how it was obtained."""

    warnings: list[str]
    entry: str
    unit: str

    def __new__(cls, value: float, entry: str, unit: str, warnings: list[str]) -> Value:
        obj = super().__new__(cls, value)
        obj.warnings, obj.entry, obj.unit = warnings, entry, unit
        return obj


def calc(entry_id: str, **known: Any) -> Any:
    """The value of an entry for the given inputs (numbers in SI or text with units such as ``"10 mm"``).

    One quantity: a float (a ``Value`` with ``.warnings``). Several: a dict of such floats. Outside the validity range
    it still calculates and the warning says so. Missing or impossible inputs raise ``ValueError`` naming them.
    """
    catalog = registry.load()
    if entry_id not in catalog.entries:
        raise ValueError(f"unknown id {entry_id!r}: use lib.find(...) or lib.browse(...)")
    entry = catalog.entries[entry_id]
    result = _evaluate(entry, resolve(known))
    if result["status"] == "missing":
        raise ValueError("missing inputs: " + ", ".join(f"{m['symbol']} [{m['unit']}] {m['def']}" for m in result["missing"]))
    if result["status"] == "impossible":
        raise ValueError("impossible inputs: " + "; ".join(f"{o['on']}={o['value']}: {o['note']}" for o in result["impossible"]))
    if result["status"] != "ok":
        raise ValueError(result.get("error", "calculation failed"))
    warnings = [f"{o['on']}={o['value']:.4g} is outside the valid range {o['min']}..{o['max']}" for o in result["outside_range"]]
    warnings += result["assumed"] + [f"{name} was given but this function does not use it" for name in result["unused"]]
    if not result["range_checked"]:
        warnings.append(f"range not checked: {_valid_text(entry)}")
    values = {v["name"]: Value(v["value"], entry_id, v["unit"], warnings) for v in result["values"]}
    return next(iter(values.values())) if len(values) == 1 else values
