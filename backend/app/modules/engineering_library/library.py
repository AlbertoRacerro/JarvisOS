"""Level `library`: every function of `fluids` and `ht` not curated yet, found from its docstring.

Shown after the curated entries with name, signature and source, never with a value or a validity claim.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
from functools import lru_cache
from typing import Any

from .search import normalize, stem

PACKAGES = ("fluids", "ht")
SKIP_MODULES = ("numba", "vectorized", "units", "optional", "nrlmsise00", "constants")
MAX_LISTED = 10


@lru_cache(maxsize=1)
def _functions() -> tuple[dict[str, Any], ...]:
    rows = []
    for package_name in PACKAGES:
        try:
            package = importlib.import_module(package_name)
        except ImportError:
            continue
        for info in pkgutil.iter_modules(package.__path__):
            if any(skip in info.name for skip in SKIP_MODULES):
                continue
            try:
                module = importlib.import_module(f"{package_name}.{info.name}")
            except Exception:
                continue
            for name, function in inspect.getmembers(module, inspect.isfunction):
                if name.startswith("_") or function.__module__ != module.__name__ or not function.__doc__:
                    continue
                doc = inspect.cleandoc(function.__doc__)
                summary = re.split(r"\n\s*\n", doc)[0].replace("\n", " ")[:220]
                reference = re.search(r"\.\. \[1\]_?\s*(.{10,160}?)(?:\n\s*\.\.|\n\n|$)", doc, re.S)
                try:
                    signature = str(inspect.signature(function))
                except (TypeError, ValueError):
                    signature = "(...)"
                spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ")
                text = f"{spaced} {summary}"
                rows.append({"name": f"{package_name}.{info.name}.{name}", "signature": signature[:200],
                             "what": summary,
                             "source": re.sub(r"\s+", " ", reference.group(1)).strip() if reference else "not stated",
                             "bag": frozenset(stem(t) for t in normalize(text).split() if len(t) > 2)})
    return tuple(rows)


def search(query_tokens: list[str]) -> tuple[list[dict[str, Any]], int]:
    """Library functions sharing at least two stems with the request (one when the request is a single word), and
    how many matched in all."""
    wanted = set(query_tokens)
    need = 1 if len(wanted) <= 1 else 2
    hits = []
    for row in _functions():
        shared = len(wanted & row["bag"])
        if shared >= need:
            hits.append((shared, row))
    hits.sort(key=lambda item: (-item[0], item[1]["name"]))
    shown = [{"level": "library", **{k: v for k, v in row.items() if k != "bag"}} for _, row in hits[:MAX_LISTED]]
    return shown, len(hits)
