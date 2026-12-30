"""Level `package`: the functions of the installed open-source packages `fluids` and `ht`, read from their docstrings.

Nothing is listed by hand. Every public function whose docstring is in numpy style (Parameters, Returns, units in square
brackets) becomes an entry: inputs, outputs and units are what the docstring says, the range and the reference are quoted
from it, and the function itself stays the single source (``lib.source`` prints it, ``lib.calc`` calls it). A unit the
docstring does not give is never guessed. The index is built on first use (it imports the packages once) and cached on
disk, keyed by the package versions, by this file and by the curated functions.

Left out by a general rule: private names, functions that need an object, array, callable or string without a default,
functions with no numeric result, functions that read from the internet, functions whose docstring gives no physical unit anywhere (numerical helpers), and
functions that a curated entry already calls.
"""

from __future__ import annotations

import ast
import doctest
import hashlib
import importlib
import importlib.metadata
import inspect
import json
import os
import pkgutil
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

PACKAGES = ("fluids", "ht")
SKIP_MODULES = ("numba", "vectorized", "units", "optional", "nrlmsise00", "constants")
LEVEL_NOTE = "published open-source package, tested there, not re-read by this library"
RANGE_WORDS = re.compile(r"\b(valid|applicab\w*|range|limit\w*|restrict\w*|only for|only used|extrapolat\w*|should not|not recommended)\b|[<>]", re.I)
ACCURACY_WORDS = re.compile(r"\b(error|accura\w*|deviation|uncertain\w*|within \d|\d\s*%)", re.I)
SECTION = re.compile(r"^(Parameters|Returns|Notes|Examples|References|Other Parameters|See Also|Raises|Yields|Warns)\n-{3,}\s*$", re.M)
NETWORK = re.compile(r"\b(urlopen|urllib|requests|geopy|geocoder|socket)\b")
NUMERIC_TYPES = ("float", "floats", "int", "integer", "number")
GUESSES_NAME = re.compile(r"\b(fuzzy_match|nearest_material\w*)\(")
# Units the docstring prints wrong. Left as printed, a right input would be refused and a wrong unit repeated as fact.
UNIT_FIXES = {
    ("h_nucleic", "Tsat"): "K", ("Stephan_Abdelsalam", "Tsat"): "K",  # a temperature, printed [Pa]
    ("fin_efficiency_Kern_Kraus", "h"): "W/m^2/K",  # m = sqrt(2h/(k t)) is 1/m only with this unit, printed [W/K]
    ("h_nucleic", "gives h"): "W/m^2/K",  # returns what its correlations return, a coefficient, printed [W/m^2]
    ("SA_from_h", "gives SA"): "m^2",  # a surface area, printed [m^3]
    ("Cp_material", "gives Cp"): "J/kg/K", ("refractory_VDI_Cp", "gives Cp"): "J/kg/K",  # heat capacities, printed [W/m/K]
    ("bend_miter_Miller", "Re"): "1", ("bend_rounded_Miller", "Re"): "1",  # a Reynolds number, printed [m]
    ("contraction_conical", "Re"): "1", ("diffuser_conical", "Re"): "1",
}
CALLABLE = re.compile(r"\b(function|callable)\b", re.I)
TEXT_TYPES = ("str", "string")


def _sections(doc: str) -> dict[str, str]:
    matches = list(SECTION.finditer(doc))
    out = {"summary": doc[: matches[0].start()] if matches else doc}
    for number, match in enumerate(matches):
        end = matches[number + 1].start() if number + 1 < len(matches) else len(doc)
        out.setdefault(match.group(1), doc[match.end():end])
    return out


def _items(block: str) -> list[tuple[list[str], str, str]]:
    """``name : type`` lines with their indented description: (names, type text, description)."""
    items: list[tuple[list[str], str, list[str]]] = []
    for line in block.splitlines():
        head = re.match(r"^(\w+(?:\s*,?\s+or\s+\w+|\s*,\s*(?!or\b)\w+)*)\s*:\s*(.*)$", line) if line and not line[0].isspace() else None
        if head:
            items.append(([n for n in re.split(r"\s*,\s*or\s+|\s+or\s+|\s*,\s*", head.group(1)) if n], head.group(2).strip(), []))
        elif items and line.strip():
            items[-1][2].append(line.strip())
        elif line and not line[0].isspace() and line.strip():
            items.append(([], line.strip(), []))  # a type line without a name (some Returns)
    return [(names, kind, " ".join(lines)) for names, kind, lines in items]


def _unit(text: str) -> str | None:
    found = [u.strip() for u in re.findall(r"\[([^\[\]]+)\](?!_)", text) if not re.fullmatch(r"\d+", u.strip())]
    if not found:
        return None
    unit = found[-1]
    return "1" if unit in ("-", "") else unit


def _kind(type_text: str) -> str | None:
    if CALLABLE.search(type_text):
        return None
    base = re.split(r"[,\s(]", type_text.lower().rstrip(":"), maxsplit=1)[0]
    if base in NUMERIC_TYPES:
        return "number"
    return "flag" if base in ("bool", "boolean") else "text" if base in TEXT_TYPES else None


def _plain(text: str) -> str:
    """The docstring text without its reStructuredText markup (roles, reference marks, backticks)."""
    text = re.sub(r":\w+:`([^`]*)`", r"\1", text)
    text = re.sub(r"\[(\d+)\]_", r"ref. \1", text)
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def _no_unit(text: str) -> str:
    return re.sub(r"\[[^\[\]]*\]\s*\.?\s*$", "", text.strip()).rstrip(" ,")


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\.\. math::.*?(?:\n\s*\n|$)", " ", text, flags=re.S)
    return [s.strip() for s in re.split(r"(?<=[.;])\s+", _plain(text)) if s.strip()]


def _equation(doc: str) -> str:
    match = re.search(r"\.\. math::\s*\n((?:[ \t]+.*\n?|\n(?=[ \t]))+)", doc)
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _references(block: str) -> list[str]:
    refs = [re.sub(r"\s+", " ", r).strip() for r in re.split(r"^\.\. \[\d+\]_?\s*", block, flags=re.M)[1:]]
    return [r for r in refs if r]


def _example(name: str, block: str, params: list[str]) -> dict[str, Any]:
    """The first doctest call with literal arguments: its inputs by name, and the value printed under it."""
    try:
        examples = doctest.DocTestParser().get_examples(block)
    except ValueError:  # a malformed Examples section
        return {}
    for example in examples:
        try:
            call = ast.parse(example.source.strip(), mode="eval").body
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != name:
                continue
            inputs = {params[i]: ast.literal_eval(arg) for i, arg in enumerate(call.args)}
            inputs.update({k.arg: ast.literal_eval(k.value) for k in call.keywords if k.arg})
        except (SyntaxError, ValueError, IndexError):
            continue  # not a plain call with literal values: the next one may be
        if not all(isinstance(v, (int, float, str)) for v in inputs.values()):
            continue
        try:  # +SKIP: the authors themselves do not check the printed value
            expect = None if example.options.get(doctest.SKIP) else float(example.want)
        except ValueError:
            expect = None
        return {"inputs": inputs, "expect": expect}
    return {}


def _curated_calls() -> set[str]:
    """Names of package functions that the curated entries already call (their fns/ source imports them)."""
    found: set[str] = set()
    for path in (Path(__file__).parent / "fns").glob("*.py"):
        for match in re.finditer(r"from (?:fluids|ht)[\w.]* import ([\w, ()\s]+)", path.read_text(encoding="utf-8")):
            found.update(re.findall(r"\w+", match.group(1)))
    return found


def _entry(package: str, module: Any, name: str, function: Any, version: str) -> dict[str, Any] | None:
    doc = inspect.cleandoc(function.__doc__)
    parts = _sections(doc)
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return None
    documented = {n: (kind, text) for names, kind, text in _items(parts.get("Parameters", "")) for n in names}
    inputs: list[dict[str, Any]] = []
    any_unit = False
    for param in signature.parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            return None
        optional = param.default is not inspect.Parameter.empty
        kind_text, text = documented.get(param.name, ("", ""))
        kind = "flag" if isinstance(param.default, bool) else "text" if isinstance(param.default, str) else _kind(kind_text)  # the default says what the function takes
        if kind is None:
            if optional:
                continue  # the function's own default applies; the user is not offered what the docstring does not type
            return None
        unit = UNIT_FIXES.get((name, param.name)) or _unit(text)
        any_unit = any_unit or unit is not None
        default: dict[str, Any] = {"default": param.default} if isinstance(param.default, (int, float, str)) else {}
        inputs.append({"symbol": param.name, "unit": unit or "not stated", "kind": kind, "optional": optional, **default, "integer": kind_text.lower().startswith("int"),
                       "def": _plain(_no_unit(text)) + ("" if unit else " (unit not given in the docstring)")})
    gives, solves_for = [], []
    for names, kind_text, text in _items(parts.get("Returns", "")):
        if _kind(kind_text) != "number":
            return None
        if len(names) > 1:  # "Q, P1, P2, D, or L : float": the function returns the one that was left out
            solves_for = names
            by_symbol = {i["symbol"]: i for i in inputs}
            if not set(names) <= set(by_symbol):
                return None
            gives += [{"name": n, "unit": by_symbol[n]["unit"], "what": by_symbol[n]["def"] + " (when it is the one left out)"} for n in names]
            continue
        label = (names or ["result"])[0]
        unit = UNIT_FIXES.get((name, f"gives {label}")) or _unit(text)
        any_unit = any_unit or unit is not None
        gives.append({"name": label, "unit": unit or "not stated", "what": _plain(_no_unit(text))})
    if not gives or not any_unit or not parts["summary"].strip():
        return None
    first_paragraph = _plain(re.split(r"\n\s*\n", parts["summary"].strip())[0])
    summary = _plain(re.split(r"(?<=\.)\s", first_paragraph)[0])
    sentences = _sentences(parts["summary"] + " " + parts.get("Notes", ""))
    refs = _references(parts.get("References", ""))
    year = re.search(r"\b(1[89]\d\d|20[0-2]\d)\b", refs[0]) if refs else None
    source = [{"author": _plain(ref) if refs else "not stated in the docstring", "year": year.group(1) if year else "n/d",
               "title": _plain(ref),
               "ref": f"docstring of {package}.{module.__name__.split('.')[-1]}.{name}, {package} {version}", "opened": False}
              for ref in refs or ["the docstring gives no reference"]]
    example = _example(name, parts.get("Examples", ""), list(signature.parameters))
    if example and not set(example["inputs"]) <= {i["symbol"] for i in inputs}:
        example = {}  # the doctest uses an argument that is not offered here: its printed value would not be ours
    if GUESSES_NAME.search(inspect.getsource(function)):
        sentences.insert(0, "A name that is not in the table is replaced, without a warning, by the one spelled most like it, which can be "
                            "another material: check that the exact name is in the table (lib.source shows where it is).")
    result = next((n for n in solves_for if n not in example.get("inputs", {})), gives[0]["name"])
    short = module.__name__.split(".")[-1]
    return {
        "id": f"{package}.{short}.{name}", "title": summary, "level": "package", "author": f"{package} {version}",
        **({"solves_for": solves_for} if solves_for else {}),
        "basis": "not classified (published package function)", "gives": gives, "filters": {},
        "equation": _equation(doc) or "see the function: lib.source(id)", "equation_check": "reader",
        "equation_check_note": "the package's own docstring; not parsed here",
        "function": "", "call": f"{package}.{short}.{name}", "inputs": inputs, "ranges": [],
        "valid_text": "; ".join(s for s in sentences if RANGE_WORDS.search(s)) or "range not stated in the docstring",
        "accuracy": "; ".join(s for s in sentences if ACCURACY_WORDS.search(s)) or "not stated in the docstring",
        "source": source, "words_en": " ".join(f"{g['name']} {g['what']}" for g in gives), "words_it": "",
        "pitfalls": " ".join(sentences) or "the docstring has no notes",
        "examples": [{"inputs": example.get("inputs", {}), "expect": {result: example["expect"]} if example.get("expect") is not None else {},
                      "tol": 1e-9, "kind": "published",
                      "origin": "doctest of the package: the value is printed by the package itself, not an independent check"}],
        "checks": [{"kind": "tested_in_package", "who": f"{package} maintainers", "when": version,
                    "how": f"{LEVEL_NOTE}; the library did not re-read the source"}],
        "branch": f"packages/{package}/{short}", "path": f"packages/{package}/{short}/{package}.{short}.{name}",
        "branch_title": f"{package}.{short} (published open-source package)",
    }


def _build() -> tuple[list[dict[str, Any]], bool]:
    """The entries, and whether every module could be read (a partial index is used, never cached)."""
    skip = _curated_calls()
    rows, whole = [], True
    for package_name in PACKAGES:
        try:
            package = importlib.import_module(package_name)
        except ImportError:
            continue
        version = str(getattr(package, "__version__", ""))
        for info in pkgutil.iter_modules(package.__path__):
            if any(word in info.name for word in SKIP_MODULES):
                continue
            try:
                module = importlib.import_module(f"{package_name}.{info.name}")
            except Exception:
                whole = False
                continue
            for name, function in inspect.getmembers(module, inspect.isfunction):
                if name.startswith("_") or function.__module__ != module.__name__ or not function.__doc__ or name in skip:
                    continue
                if NETWORK.search(inspect.getsource(function)):
                    continue
                try:
                    entry = _entry(package_name, module, name, function, version)
                except Exception:  # a docstring in an unexpected shape leaves that function out, never the index
                    entry = None
                if entry:
                    rows.append(entry)
    return rows, whole


def _versions() -> str:
    parts = []
    for name in PACKAGES:
        try:
            parts.append(f"{name}={importlib.metadata.version(name)}")
        except Exception:
            continue
    return ",".join(parts)


def _cache_file() -> Path:
    root = os.environ.get("JARVISOS_DATA_ROOT")
    folder = Path(root) / "engineering_library" if root else Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "jarvisos"
    here = Path(__file__)
    read = [here, *sorted((here.parent / "fns").glob("*.py"))]  # the functions a curated entry already calls are left out
    key = hashlib.sha1((_versions() + "".join(p.read_text(encoding="utf-8") for p in read)).encode()).hexdigest()[:12]
    return folder / f"package_index_{key}.json"


@lru_cache(maxsize=1)
def entries() -> tuple[dict[str, Any], ...]:
    """All package entries: from the disk cache when it exists, else built (one import of the packages) and cached."""
    if not _versions():
        return ()
    path = _cache_file()
    try:
        return tuple(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    rows, whole = _build()
    if not whole:
        return tuple(rows)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows), encoding="utf-8")
        for old in path.parent.glob("package_index_*.json"):
            if old != path:
                old.unlink(missing_ok=True)
    except OSError:
        pass  # a read-only folder (the sandbox): the index is simply built again next time
    return tuple(rows)


def function(entry: dict[str, Any]) -> Any:
    module_name, _, name = str(entry["call"]).rpartition(".")
    return getattr(importlib.import_module(module_name), name)
