"""Entry format, loading and the rule that ties a level to the checks on record.

Two kinds of entry live in the repository, one readable TOML file per branch of the tree:

* a formula (``[[entry]]``): executable, with inputs, validity ranges, source, worked examples and recorded checks;
* a problem type (``[[problem]]``): an aid listing the usual steps, checks and mistakes of a recurring task, and the
  ids of the formulas it uses. The formula/problem link is stored ONLY on the problem type; the other direction is
  computed here, so the text is never written twice.

Levels kept in the repository are ``official`` and ``reviewed``. ``draft`` entries and the list of searches without a
result live in the local data folder (see ``local.py``). ``package`` entries are not stored anywhere: they are read from
the docstrings of the installed packages (``packages.py``) and rank below the others.

This package must not import anything from ``app``: it is also mounted read-only inside the calculation sandbox.
"""

from __future__ import annotations

import importlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import packages

DATA_DIR = Path(__file__).resolve().parent / "entries"
CHECKS_DIR = DATA_DIR / "_checks"
REPO_LEVELS = ("reviewed", "official")
CHECK_KINDS = ("example_reproduced", "source_read", "independent_rewrite_compared")
FACETS = ("quantity", "geometry", "regime", "phase")
REQUIRED_ENTRY_FIELDS = ("id", "title", "level", "author", "basis", "gives", "filters", "equation", "function",
                         "inputs", "ranges", "accuracy", "source", "words_en", "words_it", "pitfalls", "examples",
                         "checks")
BASES = ("definition", "law", "theory", "semi-empirical", "regression", "data")
EXAMPLE_KINDS = ("exact", "published", "by-hand")  # the expected value never comes from our own function
PLANNED_BRANCHES = ("properties", "phase-equilibrium")  # room for thermo / chemicals later
REQUIRED_PROBLEM_FIELDS = ("id", "title", "words_en", "words_it", "steps", "mistakes", "magnitudes", "formulas")
PROBLEM_STEPS = (3, 6)  # compact on purpose: long notes were measured to hurt
PROBLEM_NOTE = "Optional help; the data of your question win."
MIN_COMPARE_POINTS = 50


@dataclass
class Catalog:
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: dict[str, dict[str, Any]] = field(default_factory=dict)
    serves: dict[str, list[str]] = field(default_factory=dict)  # formula id -> problem type ids (computed)


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else ([] if value in (None, "") else [value])


def facet_values(entry: dict[str, Any], facet: str) -> list[str]:
    return [str(item) for item in _as_list((entry.get("filters") or {}).get(facet))]


def entry_problems(entry: dict[str, Any]) -> list[str]:
    """Everything wrong with the format of a formula entry (empty list when it is well formed)."""
    found = [f"missing field {name}" for name in REQUIRED_ENTRY_FIELDS if entry.get(name) in (None, "", [], {})
             and name not in ("ranges", "inputs")]
    if "ranges" not in entry:
        found.append("missing field ranges")
    for item in entry.get("gives", []):
        if not {"name", "unit", "what"} <= set(item):
            found.append("gives items need name, unit, what")
    if entry.get("basis") not in BASES:
        found.append(f"basis must be one of {BASES}")
    for item in entry.get("inputs", []):
        if not {"symbol", "unit", "def"} <= set(item):
            found.append(f"input {item.get('symbol')} needs symbol, unit, def")
    for item in entry.get("requires", []):
        if "on" not in item or "note" not in item or not ({"min", "max", "above"} & set(item)):
            found.append("requires items need on, min, max or above, note")
    for item in entry.get("source", []):
        if not {"author", "year", "title", "ref", "opened"} <= set(item):
            found.append("source items need author, year, title, ref, opened")
    for item in entry.get("examples", []):
        if not {"inputs", "expect", "tol", "origin", "kind"} <= set(item) or item.get("kind") not in EXAMPLE_KINDS:
            found.append(f"examples need inputs, expect, tol, origin and a kind in {EXAMPLE_KINDS}")
    for facet in (entry.get("filters") or {}):
        if facet not in FACETS:
            found.append(f"unknown filter {facet}")
    if entry.get("equation_check") == "reader" and not entry.get("equation_check_note"):
        found.append("equation_check = reader needs equation_check_note")
    if entry.get("equation_check") not in (None, "reader"):
        found.append("equation_check can only be reader (otherwise the equation is parsed and compared)")
    for check in entry.get("checks", []):
        if check.get("kind") not in CHECK_KINDS:
            found.append(f"unknown check kind {check.get('kind')}")
        elif not (check.get("who") and check.get("when") and check.get("how")):
            found.append("a check needs who, when, how")
    return found


def level_problems(entry: dict[str, Any]) -> list[str]:
    """Why the recorded checks do not support the level the entry claims (empty list when they do)."""
    level = entry.get("level")
    if level not in REPO_LEVELS:
        return [f"level {level!r} cannot live in the repository"]
    checks = entry.get("checks", [])
    by_kind: dict[str, list[dict[str, Any]]] = {kind: [] for kind in CHECK_KINDS}
    for check in checks:
        by_kind.get(check.get("kind"), []).append(check)
    found = []
    if not by_kind["example_reproduced"]:
        found.append("no recorded check that the worked example was reproduced")
    readers = {check.get("who") for check in by_kind["source_read"] if check.get("who")}
    if not readers:
        found.append("not checked against the source by anyone")
    if not all(item.get("opened") for item in entry.get("source", [])):
        found.append("a source listed as not opened")
    if level == "official":
        if len(readers) < 2:  # the author's own reading counts as the first; a different reader is the second
            found.append("official needs two readers (fresh contexts) of the source, one of them not the author")
        compared = [c for c in by_kind["independent_rewrite_compared"]
                    if c.get("points", 0) >= MIN_COMPARE_POINTS
                    and c.get("max_rel_diff", 1.0) <= c.get("tolerance", 0.0)]
        if not compared:
            found.append("official needs a numeric comparison with an independent rewrite over the validity range")
        elif any(c.get("who") in {entry.get("author")} for c in compared):
            found.append("the independent rewrite cannot be the author's")
    return found


def problem_format(problem: dict[str, Any]) -> list[str]:
    found = [f"missing field {name}" for name in REQUIRED_PROBLEM_FIELDS if problem.get(name) in (None, "", [])]
    steps = problem.get("steps", [])
    if not PROBLEM_STEPS[0] <= len(steps) <= PROBLEM_STEPS[1]:
        found.append(f"a problem type has {PROBLEM_STEPS[0]}-{PROBLEM_STEPS[1]} short steps")
    text = " ".join(str(s) for s in steps) + " " + " ".join(str(m) for m in problem.get("mistakes", []))
    if len(text) > 1500:
        found.append("problem type text too long (1500 characters at most)")
    if re.search(r"\b(must|always|never|before finishing|mandatory)\b", text, re.I):
        found.append("problem types describe, they do not command: no must/always/never/mandatory")
    return found


def _sidecar_checks() -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    if CHECKS_DIR.is_dir():
        for path in sorted(CHECKS_DIR.glob("*.json")):
            found[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return found


@lru_cache(maxsize=1)
def variables() -> dict[str, dict[str, Any]]:
    """The one registry of variables: a symbol has one unit and one definition everywhere."""
    document = tomllib.loads((DATA_DIR / "_variables.toml").read_text(encoding="utf-8"))
    return {item["symbol"]: item for item in document.get("variable", [])}


def _with_registry(item: dict[str, Any], registry: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """An input naming a registered variable takes its unit and definition; it may add a note, never redefine."""
    known = registry.get(item["symbol"])
    if known is None:
        return dict(item)
    extra = f" {item['def']}" if item.get("def") else ""
    return {**item, "unit": known["unit"], "def": f"{known['def']}{extra}"}


@lru_cache(maxsize=1)
def load() -> Catalog:
    catalog = Catalog()
    registry = variables()
    sidecar = _sidecar_checks()
    for path in sorted(DATA_DIR.rglob("*.toml")):
        relative = path.relative_to(DATA_DIR)
        if relative.parts[0].startswith("_"):
            continue
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        branch = "/".join(relative.with_suffix("").parts)
        shared = document.get("checks", {}).get("item", [])
        for raw in document.get("entry", []):
            entry = dict(raw)
            entry["branch"] = branch
            entry["path"] = f"{branch}/{entry['id']}"
            entry["branch_title"] = document.get("branch", {}).get("title", branch)
            entry["inputs"] = [_with_registry(item, registry) for item in raw.get("inputs", [])]
            entry["checks"] = [*raw.get("checks", shared), *sidecar.get(entry["id"], [])]
            if entry["id"] in catalog.entries or entry["id"] in catalog.problems:
                raise ValueError(f"duplicate id {entry['id']}")
            catalog.entries[entry["id"]] = entry
        for raw in document.get("problem", []):
            problem = dict(raw)
            problem["branch"] = branch
            problem["path"] = f"{branch}/{problem['id']}"
            if problem["id"] in catalog.entries or problem["id"] in catalog.problems:
                raise ValueError(f"duplicate id {problem['id']}")
            catalog.problems[problem["id"]] = problem
    for entry in packages.entries():
        catalog.entries.setdefault(entry["id"], entry)  # a package function never replaces an entry of the repository
    for problem in catalog.problems.values():
        for formula_id in problem.get("formulas", []):
            catalog.serves.setdefault(formula_id, []).append(problem["id"])
    return catalog


def get_function(entry: dict[str, Any]) -> Any:
    if entry.get("level") == "package":
        return packages.function(entry)
    module_name, _, name = str(entry["function"]).partition(".")
    return getattr(importlib.import_module(f"{__package__}.fns.{module_name}"), name)


def effective_level(entry: dict[str, Any], problems: list[dict[str, Any]] | None = None) -> str:
    """The level shown to the user: a problem reported on an entry brings it one step back (official -> reviewed,
    reviewed -> draft, which is never offered as a formula)."""
    level = str(entry.get("level"))
    open_reports = [p for p in (problems or []) if p.get("id") == entry.get("id") and not p.get("closed")]
    if open_reports:
        return "reviewed" if level == "official" else "draft"
    return level
