"""What a tool was given, in the shape its form declares: a small model sends a list or a number written as text."""
from __future__ import annotations

import ast
import json
from typing import Any

_KINDS: dict[str, type | tuple[type, ...]] = {"object": dict, "array": list, "number": (int, float), "integer": int}


def as_declared(value: Any, schema: Any) -> Any:
    """The same value with every text that stands for a list, a group of fields or a number read as such.

    What cannot be read stays as it came, and the tool refuses it with its reason."""
    if not isinstance(schema, dict):
        return value
    declared = schema.get("type")
    if isinstance(value, str) and isinstance(declared, str) and declared in _KINDS:
        read = _read(value)
        if isinstance(read, _KINDS[declared]) and not isinstance(read, bool):
            value = read
    if isinstance(value, dict):
        fields = schema.get("properties")
        return {key: as_declared(item, fields.get(key)) for key, item in value.items()} if isinstance(fields, dict) else value
    if isinstance(value, list):
        return [as_declared(item, schema.get("items")) for item in value]
    return value


def _read(text: str) -> Any:
    for reader in (json.loads, ast.literal_eval):
        try:
            return reader(text.strip())
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue
    return None
