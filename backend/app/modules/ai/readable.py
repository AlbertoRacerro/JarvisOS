"""Data as any model reads it best: the same facts, said once.

A list of records repeats in every row what is the same in all of them. Nothing here knows which tool answered: a new
one is told as briefly as the others, and no value is lost or rounded, because some are given back exactly as read.
"""
from __future__ import annotations

import json
from typing import Any

_ROWS = 3  # fewer rows than this are clearer whole
_WORTH = 80  # characters saved, below which the plain list is clearer


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def said_once(value: Any) -> Any:
    """The same data, with what every row of a list shares told once in `in_every_row`."""
    if isinstance(value, dict):
        return {name: said_once(item) for name, item in value.items()}
    if not isinstance(value, list):
        return value
    rows = [said_once(item) for item in value]
    if len(rows) < _ROWS or not all(isinstance(row, dict) for row in rows):
        return rows
    # Compared as written, so that 1, 1.0 and true stay three different things.
    shared = {name: item for name, item in rows[0].items()
              if all(name in row and _text(row[name]) == _text(item) for row in rows)}
    if len(shared) == len(rows[0]) or len(_text(shared)) * (len(rows) - 1) < _WORTH:
        return rows
    return {"in_every_row": shared, "rows": [{name: item for name, item in row.items() if name not in shared} for row in rows]}
