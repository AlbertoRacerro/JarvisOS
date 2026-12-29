"""What a tool was given, in the shape its form declares: a small model sends a list or a number written as text.

A call is never lost for its form. How much to read is no reason to refuse a reading, nor is a field the tool does not
know: the number becomes one the tool can do, the field is left out, and the answer says so."""
from __future__ import annotations

import ast
import difflib
import json
from typing import Any

# How much to read or how long to wait. A physical quantity out of its range is a mistake to tell, never to move.
_HOW_MUCH = frozenset({"limit", "max_lines", "days", "last", "max_points", "timeout_s", "token_budget"})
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


# A remark on the call, which says nothing of what to do.
_REMARKS = frozenset({"reason", "why", "description", "explanation", "comment", "note", "nota", "purpose", "thought", "title"})
_OTHER_NAMES = {"cwd": ("workdir", "working_dir", "working_directory", "directory", "dir"), "command": ("cmd",),
                "timeout_s": ("timeout",)}


class NotUnderstood(ValueError):
    """A field of a call that does something: without it the tool would do something else."""


def reads_only(tool: str) -> bool:
    return tool.endswith(("_read", "_search", "_query", "_plan", "_discover", "_preview"))


def _meant(key: str, fields: dict[str, Any], given: dict[str, Any]) -> str | None:
    free = [name for name in fields if name not in given]
    return next((name for name in free if key in _OTHER_NAMES.get(name, ())), None) \
        or next(iter(difflib.get_close_matches(key, free, n=1, cutoff=0.85)), None)


def fitted(given: dict[str, Any], schema: Any, *, acts: bool = False) -> tuple[dict[str, Any], list[str]]:
    """The call as the tool can take it, and what was changed to get there, in words.

    A reading answers without a field it does not know; what `acts` waits for the right one."""
    fields = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(fields, dict):
        return given, []
    told: list[str] = []
    fit: dict[str, Any] = {}
    names = {name.casefold().replace("-", "_"): name for name in fields}
    required = schema.get("required") or []
    for key, value in given.items():
        plain = str(key).casefold().replace("-", "_")
        name = key if key in fields else names.get(plain) or _meant(plain, fields, given)
        if name is None:
            if acts and schema.get("additionalProperties") is False and plain not in _REMARKS:
                raise NotUnderstood(what_does_not_fit({**dict.fromkeys(required), **given}, {**schema, "required": []}))
            if schema.get("additionalProperties") is False:
                told.append(f"no field {str(key)[:40]}: left out")
            else:
                fit[key] = value
            continue
        form = fields[name]
        if value is None and name not in required and not _takes_nothing(form):
            continue
        if isinstance(form, dict):
            kind = form.get("type")
            if kind == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
                value = str(value)
            if kind == "boolean" and isinstance(value, str) and value.strip().casefold() in {"true", "false"}:
                value = value.strip().casefold() == "true"
            if kind == "integer" and isinstance(value, float) and value.is_integer():
                value = int(value)
            choices = form.get("enum")
            if isinstance(choices, list) and isinstance(value, str) and value not in choices:
                same = [item for item in choices if isinstance(item, str) and item.casefold() == value.strip().casefold()]
                value = same[0] if len(same) == 1 else value
            if name in _HOW_MUCH and isinstance(value, (int, float)) and not isinstance(value, bool):
                nearest = min(max(value, form.get("minimum", value)), form.get("maximum", value))
                if nearest != value:
                    told.append(f"{name} {value}: used {nearest}")
                    value = nearest
        fit[name] = value
    return fit, told


def _takes_nothing(form: Any) -> bool:
    if not isinstance(form, dict):
        return True
    kind = form.get("type")
    return (kind is None or kind == "null" or isinstance(kind, list) and "null" in kind)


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
        "one of the names or ids is not here: listing or searching shows the ones that are")


def _read(text: str) -> Any:
    for reader in (json.loads, ast.literal_eval):
        try:
            return reader(text.strip())
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue
    return None
