"""Tables and digitised curves of books, read from the local data folder; nothing of them is stored in the repository.

The folder is ``<local_dir>/book`` (``$JARVISOS_DATA_ROOT/engineering_library/book`` in the app). Every ``*.json`` file in
it holds one item or a list of items. An absent folder means no items and no error. Two kinds of item:

* ``{"id", "title", "kind": "table", "source", "section", "columns": [{"name", "unit", "what"}], "rows": [[...]]}``
* ``{"id", "title", "kind": "curves", "source", "section", "x": {"name", "log"}, "y": {...},
  "curves": [{"label", "points": [[x, y], ...], "error": {"abs": v} or {"decades": v}}]}``

``section`` is a path written with `` / `` (it becomes the branch ``book/...``). A table is read whole, or at a row
(``row=<words>``) and at a value of one numeric column (linear interpolation of the other numeric columns). A curve is read
at ``x`` (interpolated in the axis's own scale); outside its range it answers with the nearest end and says so.
"""

from __future__ import annotations

import bisect
import json
import math
import re
from pathlib import Path
from typing import Any

from . import search

KINDS = ("table", "curves")
_cache: dict[tuple[str, tuple[tuple[str, int], ...]], tuple[list[dict[str, Any]], list[str]]] = {}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", search.normalize(text)).strip("-")


def _problems(item: Any) -> str:
    if not isinstance(item, dict) or not item.get("id") or not item.get("title") or item.get("kind") not in KINDS:
        return "needs id, title and kind table or curves"
    if item["kind"] == "table":
        if not item.get("columns") or not isinstance(item.get("rows"), list):
            return "a table needs columns and rows"
    elif not item.get("curves") or not all(c.get("label") and c.get("points") for c in item["curves"]):
        return "curves need a label and points"
    return ""


def load(local_dir: Path | None) -> tuple[list[dict[str, Any]], list[str]]:
    """The items of the book folder and what could not be read (file names with the reason)."""
    folder = Path(local_dir) / "book" if local_dir else None
    if folder is None or not folder.is_dir():
        return [], []
    files = sorted(folder.glob("*.json"))
    key = (str(folder), tuple((f.name, f.stat().st_mtime_ns) for f in files))
    if key not in _cache:
        items: list[dict[str, Any]] = []
        problems: list[str] = []
        for path in files:
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                problems.append(f"{path.name}: {error}")
                continue
            for item in document if isinstance(document, list) else [document]:
                if reason := _problems(item):
                    problems.append(f"{path.name}: {reason}")
                    continue
                parts = [_slug(p) for p in str(item.get("section", "")).split(" / ") if _slug(p)]
                items.append({**item, "branch": "/".join(["book", *parts]), "path": "/".join(["book", *parts, item["id"]])})
        _cache.clear()
        _cache[key] = (items, problems)
    return _cache[key]


def item(local_dir: Path | None, item_id: str) -> dict[str, Any] | None:
    return next((i for i in load(local_dir)[0] if i["id"] == item_id), None)


def _row_labels(entry: dict[str, Any]) -> list[str]:
    if entry["kind"] != "table":
        return []
    return sorted({cell for row in entry["rows"] for cell in row if isinstance(cell, str) and cell.strip()})


def _text(entry: dict[str, Any]) -> str:
    columns = " ".join(f"{c['name']} {c.get('what', '')}" for c in entry.get("columns", []))
    curves = " ".join(c["label"] for c in entry.get("curves", []))
    axes = " ".join(str(entry.get(a, {}).get("name", "")) for a in ("x", "y"))
    return " ".join([entry["title"], entry["title"], str(entry.get("section", "")), str(entry.get("words", "")),
                     entry["id"].replace("-", " "), columns, curves, axes, " ".join(_row_labels(entry))])


def match(local_dir: Path | None, query_tokens: list[str]) -> list[tuple[dict[str, Any], list[str]]]:
    """Items that answer the words of the request (60 % of the word groups, at least two when there are two or more), best
    first, each with the row names of a table that carry words of the request."""
    items = load(local_dir)[0]
    groups = [{t, *search.tokens(search.SAME_AS.get(t, ""))} for t in dict.fromkeys(query_tokens)]
    if not items or not groups:
        return []
    need = max(min(2, len(groups)), math.ceil(0.6 * len(groups)))
    wanted = {t for g in groups for t in g}
    found = []
    for entry in items:
        bag = set(search.tokens(_text(entry)))
        covered = [g & bag for g in groups if g & bag]
        if len(covered) < need:
            continue
        title = set(search.tokens(entry["title"] + " " + str(entry.get("section", ""))))
        rows = [label for label in _row_labels(entry) if wanted & set(search.tokens(label))]
        found.append((sum(1.5 if g & title else 1.0 for g in covered) + 0.5 * bool(rows), entry, rows))
    found.sort(key=lambda row: (-row[0], row[1]["id"]))
    return [(entry, rows) for _, entry, rows in found]


def line(entry: dict[str, Any], rows: list[str] | None = None) -> dict[str, Any]:
    """One line of a list: what the item is, where it comes from and what it holds."""
    holds = ([f"{c['name']} [{c['unit']}]" if c.get("unit") else c["name"] for c in entry["columns"]]
             if entry["kind"] == "table" else [c["label"] for c in entry["curves"]])
    out = {"id": entry["id"], "title": entry["title"], "level": "book", "kind": entry["kind"], "branch": entry["branch"],
           "source": entry.get("source", ""), "holds": holds}
    if rows:
        out["matching_rows"] = rows
    return out


def branch_counts(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, list[str]] = {}
    for entry in entries:
        counts.setdefault(entry["branch"], []).append(entry["id"])
    return sorted(({"branch": b, "entries": len(ids), "ids": ids} for b, ids in counts.items()),
                  key=lambda row: (-row["entries"], row["branch"]))


def browse(local_dir: Path | None, prefix: str) -> dict[str, Any] | None:
    """Sub-branches with counts, or the items, of a branch that starts with ``book``; None for any other branch."""
    items = load(local_dir)[0]
    if not items or not (prefix == "book" or prefix.startswith("book/")):
        return None
    here = [i for i in items if i["branch"] == prefix]
    below: dict[str, int] = {}
    for entry in items:
        if entry["branch"].startswith(prefix + "/"):
            name = entry["branch"][len(prefix) + 1:].split("/")[0]
            below[name] = below.get(name, 0) + 1
    if not here and not below:
        return None
    out: dict[str, Any] = {"branch": prefix, "sub_branches": [{"name": n, "entries": c} for n, c in sorted(below.items())]}
    if here:
        out["entries"] = [{"id": e["id"], "title": e["title"], "kind": e["kind"], "level": "book"} for e in here]
    return out


def _numbers(values: list[Any]) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)


def _interpolate(xs: list[float], ys: list[float], x: float, log_x: bool, log_y: bool) -> float:
    log_x, log_y = log_x and xs[0] > 0, log_y and min(ys) > 0
    fx = math.log10 if log_x else float
    fy = math.log10 if log_y else float
    i = min(max(bisect.bisect_right(xs, x), 1), len(xs) - 1)
    x0, x1, y0, y1 = fx(xs[i - 1]), fx(xs[i]), fy(ys[i - 1]), fy(ys[i])
    if x1 == x0:
        return ys[i]
    y = y0 + (y1 - y0) * (fx(x) - x0) / (x1 - x0)
    return 10 ** y if log_y else y


def _error_text(error: dict[str, Any] | None) -> str:
    if not error:
        return "not stated"
    if "abs" in error:
        return f"+-{error['abs']:.3g} in y"
    return f"+-{(10 ** error['decades'] - 1) * 100:.3g} % of y ({error['decades']:g} decades)"


def _read_curves(entry: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"x": entry["x"], "y": entry["y"]}
    if "x" not in known:
        out["curves"] = [{"label": c["label"], "points": c["points"], "reading_error": _error_text(c.get("error"))}
                         for c in entry["curves"]]
        out["how_to_read"] = "give known={'x': value} to read every curve at x (and 'curve': words to choose one)"
        return out
    try:
        x = float(known["x"])
    except (TypeError, ValueError):
        return {**out, "error": f"x must be a number, got {known['x']!r}"}
    wanted = set(search.tokens(str(known.get("curve", ""))))
    log_x, log_y = bool(entry["x"].get("log")), bool(entry["y"].get("log"))
    reads = []
    for curve in entry["curves"]:
        if wanted and not wanted <= set(search.tokens(curve["label"])):
            continue
        points = sorted(curve["points"])
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        row: dict[str, Any] = {"curve": curve["label"], "x": x, "reading_error": _error_text(curve.get("error"))}
        if x < xs[0] or x > xs[-1]:
            end = 0 if x < xs[0] else -1
            row["value"] = ys[end]
            row["note"] = f"x={x:g} is outside the curve ({xs[0]:g}..{xs[-1]:g}); the value is the end of the curve at x={xs[end]:g}"
        else:
            row["value"] = _interpolate(xs, ys, x, log_x, log_y)
        reads.append(row)
    out["read"] = reads
    if not reads:
        out["error"] = f"no curve has all the words {known.get('curve')!r}: " + "; ".join(c["label"] for c in entry["curves"])
    return out


def _read_table(entry: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    names = [c["name"] for c in entry["columns"]]
    out: dict[str, Any] = {"columns": entry["columns"]}
    rows = [list(r) for r in entry["rows"]]
    if "row" in known:
        wanted = set(search.tokens(str(known["row"])))
        rows = [r for r in rows if wanted <= {t for cell in r if isinstance(cell, str) for t in search.tokens(cell)}]
        if not rows:
            return {**out, "error": f"no row has all the words {known['row']!r}", "rows_available": _row_labels(entry)}
    axes = [k for k in known if k in names]
    if not axes:
        out["rows"] = rows
        return out
    axis = names.index(axes[0])
    try:
        value = float(known[axes[0]])
    except (TypeError, ValueError):
        return {**out, "error": f"{axes[0]} must be a number, got {known[axes[0]]!r}", "rows": rows}
    rows = sorted((r for r in rows if _numbers([r[axis]])), key=lambda r: r[axis])
    xs = [r[axis] for r in rows]
    if not rows or len(set(xs)) < len(xs):
        return {**out, "error": f"{axes[0]} is not a single-valued numeric axis here (choose a row with row=<words>)", "rows": rows}
    out["at"] = {axes[0]: value}
    if value < xs[0] or value > xs[-1]:
        out["row"] = rows[0] if value < xs[0] else rows[-1]
        out["note"] = f"{axes[0]}={value:g} is outside the table ({xs[0]:g}..{xs[-1]:g}); the row shown is the nearest end"
        return out
    i = min(max(bisect.bisect_right(xs, value), 1), len(rows) - 1)
    low, high = rows[i - 1], rows[i]
    t = (value - xs[i - 1]) / (xs[i] - xs[i - 1])
    out["row"] = [value if j == axis else (a + (b - a) * t if _numbers([a, b]) else a if a == b else f"{a} / {b}")
                  for j, (a, b) in enumerate(zip(low, high, strict=True))]
    out["note"] = f"linear interpolation between {axes[0]}={xs[i - 1]:g} and {xs[i]:g}"
    return out


def read(entry: dict[str, Any], known: dict[str, Any] | None) -> dict[str, Any]:
    """The item with what was asked of it: the whole table or curves, or the value at ``row`` / a column value / ``x``."""
    head = {"kind": entry["kind"], "id": entry["id"], "path": entry["path"], "title": entry["title"], "level": "book",
            "source": entry.get("source", ""), "note": entry.get("note", "")}
    body = _read_curves(entry, known or {}) if entry["kind"] == "curves" else _read_table(entry, known or {})
    return {**head, **body}
