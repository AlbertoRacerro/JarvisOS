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


def what_does_not_fit(given: dict[str, Any], schema: Any) -> str:
    """Why a tool refused these fields, read from the form it declares: the names and the limits, never the value given."""
    fields = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(fields, dict):
        return "these fields were refused"
    known = [name for name in fields if not name.endswith("grant_id")]
    wrong = [f"no field {str(name)[:40]} (its fields are: {', '.join(known)})" for name in given if name not in fields]
    wrong += [f"{name} is missing" for name in schema.get("required") or [] if name in known and name not in given]
    for name, value in given.items():
        form = fields.get(name)
        if not isinstance(form, dict):
            continue
        kind = form.get("type")
        if isinstance(kind, str) and kind in _KINDS and (not isinstance(value, _KINDS[kind]) or isinstance(value, bool)):
            wrong.append(f"{name} must be of type {kind}")
        elif form.get("enum") and value not in form["enum"]:
            wrong.append(f"{name} must be one of: {', '.join(str(item) for item in form['enum'][:40])}")
        elif isinstance(value, (int, float)) and not (form.get("minimum", value) <= value <= form.get("maximum", value)):
            wrong.append(f"{name} must be from {form.get('minimum', 'any')} to {form.get('maximum', 'any')}")
        elif isinstance(value, str) and not (form.get("minLength", 0) <= len(value) <= form.get("maxLength", len(value))):
            wrong.append(f"{name} must be {form.get('minLength', 0)} to {form.get('maxLength', 'any')} characters long")
    return "; ".join(wrong[:4]) or (
        "the fields are well formed, but do not go together or name something that is not here: list or search first")


def _read(text: str) -> Any:
    for reader in (json.loads, ast.literal_eval):
        try:
            return reader(text.strip())
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue
    return None
