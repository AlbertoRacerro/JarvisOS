#!/usr/bin/env python3
"""Bounded loopback MCP client for eight fixed FreeCAD scripts."""

from __future__ import annotations

import http.client
import json
import math
import re
import sys
import time
from typing import Any

FREECAD_ALLOWLIST = (
    "ping",
    "list_documents",
    "get_objects",
    "get_object",
    "edit_object",
    "list_spreadsheets",
    "get_spreadsheet_params",
    "set_spreadsheet_params",
)
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_SNAPSHOT_DIGEST_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}\Z")
ALLOWED_ERROR_CODES = frozenset({
    "FREECAD_ADDON_ERROR",
    "FREECAD_ADDON_NOT_RUNNING",
    "FREECAD_ALIAS_NOT_FOUND",
    "FREECAD_BRIDGE_PROTOCOL_ERROR",
    "FREECAD_CELL_EVAL_ERROR",
    "FREECAD_CROSS_DOCUMENT_REFUSED",
    "FREECAD_DOCUMENT_NOT_FOUND",
    "FREECAD_EDIT_EXPIRED",
    "FREECAD_INVALID_EDIT",
    "FREECAD_INVALID_EXPRESSION",
    "FREECAD_INVALID_IDENTIFIER",
    "FREECAD_INVALID_REQUEST",
    "FREECAD_MCP_DECLINED",
    "FREECAD_MCP_PENDING",
    "FREECAD_MCP_UNAUTHORIZED",
    "FREECAD_METHOD_NOT_ALLOWED",
    "FREECAD_OBJECT_NOT_FOUND",
    "FREECAD_PROPERTY_NOT_EDITABLE",
    "FREECAD_PROPERTY_UNIT_MISMATCH",
    "FREECAD_RECOMPUTE_FAILED",
    "FREECAD_ROLLBACK_FAILED",
    "FREECAD_SHEET_NOT_FOUND",
    "FREECAD_STALE_PREVIEW",
})
_HOST = "127.0.0.1"
_PORT = 39280
_PATH = "/mcp"
_VERSION = "2025-11-25"
_PREFIX = "JARVIS_FREECAD_RESULT:"
_MAX_BODY = 256 * 1024
_MAX_OUTPUT = 256 * 1024
_DEADLINE_S = 45.0
# A fixed edit refuses to run after this window, well before the relay stops waiting.
_EDIT_WINDOW_S = 30.0

_COMMON = '''import json
_params = json.loads(PARAMETERS)
def _document():
    return App.getDocument(_params["doc_name"])
def _object():
    doc = _document()
    if doc is None:
        raise ValueError("FREECAD_DOCUMENT_NOT_FOUND")
    obj = doc.getObject(_params["obj_name"])
    if obj is None:
        raise ValueError("FREECAD_OBJECT_NOT_FOUND")
    return obj
def _value(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
def _describe(obj):
    props = {}
    for name in obj.PropertiesList:
        props[name] = {"value": _value(getattr(obj, name)), "read_only": obj.getEditorMode(name) != 0}
    return {"Name": obj.Name, "Label": obj.Label, "TypeId": obj.TypeId, "Properties": props}
def _emit(result):
    print("JARVIS_FREECAD_RESULT:" + json.dumps(result, ensure_ascii=True, separators=(",", ":")))
'''

_TEMPLATES = {
    "ping": '''# Jarvis FreeCAD: ping
_emit(True)
''',
    "list_documents": '''# Jarvis FreeCAD: list_documents
_emit(list(App.listDocuments().keys()))
''',
    "get_objects": '''# Jarvis FreeCAD: get_objects
doc = _document()
if doc is None:
    raise ValueError("FREECAD_DOCUMENT_NOT_FOUND")
_emit([_describe(obj) for obj in doc.Objects])
''',
    "get_object": '''# Jarvis FreeCAD: get_object
_emit(_describe(_object()))
''',
    "edit_object": '''# Jarvis FreeCAD: edit_object
import time
obj = _object()
name = _params["property"]
if name not in obj.PropertiesList or obj.getEditorMode(name) != 0:
    raise ValueError("FREECAD_PROPERTY_NOT_EDITABLE")
old = getattr(obj, name)
if time.time() > _params["expires_at"]:
    # Approved after Jarvis stopped waiting: never apply a late edit.
    _emit({"success": False, "code": "FREECAD_EDIT_EXPIRED", "mutation_outcome": "unchanged"})
elif _value(old) != _params["old_value"]:
    _emit({"success": False, "code": "FREECAD_STALE_PREVIEW", "mutation_outcome": "unchanged"})
else:
    try:
        setattr(obj, name, _params["value"])
    except Exception:
        try:
            setattr(obj, name, old)
            restored = _value(getattr(obj, name)) == _value(old)
        except Exception:
            restored = False
        if restored:
            _emit({"success": False, "mutation_outcome": "rolled_back"})
        else:
            _emit({"success": False, "code": "FREECAD_ROLLBACK_FAILED", "mutation_outcome": "unknown"})
    else:
        try:
            applied = _value(getattr(obj, name))
        except Exception:
            _emit({"success": True, "mutation_outcome": "applied"})
        else:
            _emit({"success": True, "mutation_outcome": "applied", "applied_value": applied})
''',
    "list_spreadsheets": '''# Jarvis FreeCAD: list_spreadsheets
def _run():
    doc = _document()
    if doc is None:
        _emit({"success": False, "code": "FREECAD_DOCUMENT_NOT_FOUND"})
        return
    sheets = []
    for obj in getattr(doc, "Objects", ()):
        if getattr(obj, "TypeId", None) != "Spreadsheet::Sheet":
            continue
        aliases_by_cell = {}
        for cell in obj.getUsedCells():
            try:
                alias = obj.getAlias(cell)
            except Exception:
                alias = None
            if isinstance(alias, str) and alias:
                aliases_by_cell[cell] = alias
        for prop in getattr(obj, "PropertiesList", ()):
            try:
                cell = obj.getCellFromAlias(prop)
            except Exception:
                cell = None
            if isinstance(cell, str) and cell and cell not in aliases_by_cell:
                aliases_by_cell[cell] = prop
        sheets.append({
            "Name": str(obj.Name),
            "Label": str(getattr(obj, "Label", obj.Name)),
            "TypeId": str(obj.TypeId),
            "alias_count": len(aliases_by_cell),
        })
    _emit(sheets)
_run()
''',
    "get_spreadsheet_params": '''# Jarvis FreeCAD: get_spreadsheet_params
import math
def _run():
    doc = _document()
    if doc is None:
        _emit({"success": False, "code": "FREECAD_DOCUMENT_NOT_FOUND"})
        return
    sheet = doc.getObject(_params["sheet_name"])
    if sheet is None or getattr(sheet, "TypeId", None) != "Spreadsheet::Sheet":
        _emit({"success": False, "code": "FREECAD_SHEET_NOT_FOUND"})
        return
    aliases_by_cell = {}
    for cell in sheet.getUsedCells():
        try:
            alias = sheet.getAlias(cell)
        except Exception:
            alias = None
        if isinstance(alias, str) and alias:
            aliases_by_cell[cell] = alias
    for prop in getattr(sheet, "PropertiesList", ()):
        try:
            cell = sheet.getCellFromAlias(prop)
        except Exception:
            cell = None
        if isinstance(cell, str) and cell and cell not in aliases_by_cell:
            aliases_by_cell[cell] = prop
    rows = []
    for cell, alias in sorted(aliases_by_cell.items(), key=lambda item: (item[1], item[0])):
        raw_expr = sheet.getContents(cell)
        expression = "" if raw_expr is None else str(raw_expr)
        value = None
        unit = None
        internal_value = None
        unit_signature = None
        recompute_error = None
        try:
            evaluated = sheet.get(cell)
        except Exception:
            evaluated = None
            recompute_error = "FREECAD_CELL_EVAL_ERROR"
        else:
            if evaluated is None or (expression == "" and evaluated == ""):
                recompute_error = "FREECAD_CELL_EVAL_ERROR"
            elif hasattr(evaluated, "Value") and hasattr(evaluated, "getUserPreferred") and hasattr(evaluated, "Unit"):
                try:
                    _user_str, factor, unit_str = evaluated.getUserPreferred()
                    raw_val = float(evaluated.Value)
                    fac = float(factor)
                    val = raw_val / fac if fac != 0.0 else raw_val
                    if not (math.isfinite(val) and math.isfinite(raw_val)):
                        recompute_error = "FREECAD_CELL_EVAL_ERROR"
                    else:
                        value = val
                        unit = str(unit_str)
                        internal_value = raw_val
                        unit_signature = str(evaluated.Unit.Signature)
                except Exception:
                    recompute_error = "FREECAD_CELL_EVAL_ERROR"
            elif isinstance(evaluated, bool):
                value = evaluated
            elif isinstance(evaluated, (int, float)):
                num = float(evaluated) if isinstance(evaluated, float) else evaluated
                if isinstance(num, float) and not math.isfinite(num):
                    recompute_error = "FREECAD_CELL_EVAL_ERROR"
                else:
                    value = num
            elif isinstance(evaluated, str):
                value = evaluated
            else:
                value = str(evaluated)
        rows.append({
            "alias": str(alias),
            "cell": str(cell),
            "expression": expression,
            "value": value,
            "unit": unit,
            "internal_value": internal_value,
            "unit_signature": unit_signature,
            "recompute_error": recompute_error,
        })
    _emit(rows)
_run()
''',
    "set_spreadsheet_params": '''# Jarvis FreeCAD: set_spreadsheet_params
import hashlib
import math
import time
def _is_invalid(obj):
    invalid_fn = getattr(obj, "isValid", None)
    try:
        valid = bool(invalid_fn()) if callable(invalid_fn) else True
    except Exception:
        valid = False
    states = getattr(obj, "State", ()) or ()
    return (not valid) or ("Invalid" in states) or ("Error" in states)
def _read_cell(sheet, cell, alias):
    raw_expr = sheet.getContents(cell)
    expression = "" if raw_expr is None else str(raw_expr)
    value = None
    unit = None
    internal_value = None
    unit_signature = None
    recompute_error = None
    try:
        evaluated = sheet.get(cell)
    except Exception:
        recompute_error = "FREECAD_CELL_EVAL_ERROR"
    else:
        if evaluated is None or (expression == "" and evaluated == ""):
            recompute_error = "FREECAD_CELL_EVAL_ERROR"
        elif hasattr(evaluated, "Value") and hasattr(evaluated, "getUserPreferred") and hasattr(evaluated, "Unit"):
            try:
                _user_str, factor, unit_str = evaluated.getUserPreferred()
                raw_val = float(evaluated.Value)
                fac = float(factor)
                val = raw_val / fac if fac != 0.0 else raw_val
                if not (math.isfinite(val) and math.isfinite(raw_val)):
                    recompute_error = "FREECAD_CELL_EVAL_ERROR"
                else:
                    value = val
                    unit = str(unit_str)
                    internal_value = raw_val
                    unit_signature = str(evaluated.Unit.Signature)
            except Exception:
                recompute_error = "FREECAD_CELL_EVAL_ERROR"
        elif isinstance(evaluated, bool):
            value = evaluated
        elif isinstance(evaluated, (int, float)):
            num = float(evaluated) if isinstance(evaluated, float) else evaluated
            if isinstance(num, float) and not math.isfinite(num):
                recompute_error = "FREECAD_CELL_EVAL_ERROR"
            else:
                value = num
        elif isinstance(evaluated, str):
            value = evaluated
        else:
            value = str(evaluated)
    return {
        "alias": str(alias),
        "cell": str(cell),
        "expression": expression,
        "value": value,
        "unit": unit,
        "internal_value": internal_value,
        "unit_signature": unit_signature,
        "recompute_error": recompute_error,
    }
def _sheet_snapshot_digest(sheet):
    aliases_by_cell = {}
    for cell in sheet.getUsedCells():
        try:
            alias = sheet.getAlias(cell)
        except Exception:
            alias = None
        if isinstance(alias, str) and alias:
            aliases_by_cell[cell] = alias
    for prop in getattr(sheet, "PropertiesList", ()):
        try:
            cell = sheet.getCellFromAlias(prop)
        except Exception:
            cell = None
        if isinstance(cell, str) and cell and cell not in aliases_by_cell:
            aliases_by_cell[cell] = prop
    canonical = []
    for cell, alias in sorted(aliases_by_cell.items(), key=lambda item: (item[1], item[0])):
        row = _read_cell(sheet, cell, alias)
        val = row["value"]
        if val is not None and not isinstance(val, (str, int, float, bool)):
            val = str(val)
        unit = row["unit"]
        internal_val = row["internal_value"]
        sig = row["unit_signature"]
        canonical.append({
            "alias": row["alias"],
            "cell": row["cell"],
            "expression": row["expression"],
            "value": val,
            "unit": str(unit) if isinstance(unit, str) and unit else None,
            "internal_value": float(internal_val) if isinstance(internal_val, (int, float)) and not isinstance(internal_val, bool) else None,
            "unit_signature": str(sig) if isinstance(sig, str) and sig else None,
            "recompute_error": row["recompute_error"],
        })
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
def _run():
    if time.time() > _params["expires_at"]:
        _emit({"success": False, "code": "FREECAD_EDIT_EXPIRED", "mutation_outcome": "unchanged"})
        return
    doc = _document()
    if doc is None:
        _emit({"success": False, "code": "FREECAD_DOCUMENT_NOT_FOUND", "mutation_outcome": "unchanged"})
        return
    sheet = doc.getObject(_params["sheet_name"])
    if sheet is None or getattr(sheet, "TypeId", None) != "Spreadsheet::Sheet":
        _emit({"success": False, "code": "FREECAD_SHEET_NOT_FOUND", "mutation_outcome": "unchanged"})
        return
    prior_invalid = {o.Name for o in getattr(doc, "Objects", ()) if _is_invalid(o)}
    units_mod = globals().get("FreeCAD")
    units_mod = getattr(units_mod, "Units", None) if units_mod is not None else None
    if units_mod is None:
        units_mod = getattr(App, "Units", None)
    plan = []
    before_params = []
    for edit in _params["edits"]:
        alias = edit["alias"]
        expected_expr = edit["expected_expression"]
        new_expr = edit["expression"]
        if (not isinstance(new_expr, str)) or (not new_expr.strip()) or len(new_expr) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in new_expr) or new_expr.lstrip().startswith("'"):
            _emit({"success": False, "code": "FREECAD_INVALID_EXPRESSION", "mutation_outcome": "unchanged", "failed_aliases": [{"alias": str(alias), "cell": None, "error_code": "FREECAD_INVALID_EXPRESSION"}]})
            return
        if "#" in new_expr or "<<" in new_expr or ">>" in new_expr:
            _emit({"success": False, "code": "FREECAD_CROSS_DOCUMENT_REFUSED", "mutation_outcome": "unchanged", "failed_aliases": [{"alias": str(alias), "cell": None, "error_code": "FREECAD_CROSS_DOCUMENT_REFUSED"}]})
            return
        try:
            cell = sheet.getCellFromAlias(alias)
        except Exception:
            cell = None
        if not isinstance(cell, str) or not cell:
            _emit({"success": False, "code": "FREECAD_ALIAS_NOT_FOUND", "mutation_outcome": "unchanged", "failed_aliases": [{"alias": str(alias), "cell": None, "error_code": "FREECAD_ALIAS_NOT_FOUND"}]})
            return
        raw_prior = sheet.getContents(cell)
        prior_expr = "" if raw_prior is None else str(raw_prior)
        if prior_expr != expected_expr:
            _emit({
                "success": False,
                "code": "FREECAD_STALE_PREVIEW",
                "mutation_outcome": "unchanged",
                "before_parameters": before_params + [_read_cell(sheet, cell, alias)],
                "failed_aliases": [{"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_STALE_PREVIEW"}],
            })
            return
        prior_unit = None
        try:
            prior_val = sheet.get(cell)
        except Exception:
            prior_val = None
        if prior_val is not None and hasattr(prior_val, "Unit"):
            prior_unit = prior_val.Unit
        if prior_unit is not None and not new_expr.lstrip().startswith("=") and units_mod is not None:
            try:
                cand_qty = units_mod.Quantity(new_expr)
                unit_ok = cand_qty.Unit == prior_unit
            except Exception:
                unit_ok = False
            if not unit_ok:
                _emit({
                    "success": False,
                    "code": "FREECAD_PROPERTY_UNIT_MISMATCH",
                    "mutation_outcome": "unchanged",
                    "before_parameters": before_params + [_read_cell(sheet, cell, alias)],
                    "failed_aliases": [{"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH"}],
                })
                return
        before_params.append(_read_cell(sheet, cell, alias))
        plan.append((alias, cell, prior_expr, prior_unit, new_expr))
    expected_digest = _params.get("snapshot_digest")
    if expected_digest is not None:
        if not isinstance(expected_digest, str):
            _emit({"success": False, "code": "FREECAD_INVALID_EDIT", "mutation_outcome": "unchanged", "before_parameters": before_params})
            return
        norm_expected = expected_digest if expected_digest.startswith("sha256:") else "sha256:" + expected_digest
        if _sheet_snapshot_digest(sheet) != norm_expected:
            _emit({"success": False, "code": "FREECAD_STALE_PREVIEW", "mutation_outcome": "unchanged", "before_parameters": before_params})
            return
    written = []
    failed_aliases = []
    failure_code = None
    for alias, cell, prior_expr, _prior_unit, new_expr in plan:
        written.append((alias, cell, prior_expr))
        try:
            sheet.set(cell, new_expr)
        except Exception:
            failed_aliases.append({"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_RECOMPUTE_FAILED"})
            failure_code = "FREECAD_RECOMPUTE_FAILED"
            break
    if failure_code is None:
        try:
            doc.recompute()
        except Exception:
            failure_code = "FREECAD_RECOMPUTE_FAILED"
    if failure_code is None:
        for alias, cell, _prior_expr, prior_unit, _new_expr in plan:
            try:
                evaluated = sheet.get(cell)
            except Exception:
                failed_aliases.append({"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_CELL_EVAL_ERROR"})
                if failure_code is None:
                    failure_code = "FREECAD_CELL_EVAL_ERROR"
                continue
            if evaluated is None or (isinstance(evaluated, str) and evaluated == ""):
                failed_aliases.append({"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_CELL_EVAL_ERROR"})
                if failure_code is None:
                    failure_code = "FREECAD_CELL_EVAL_ERROR"
                continue
            if isinstance(evaluated, float) and not math.isfinite(evaluated):
                failed_aliases.append({"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_CELL_EVAL_ERROR"})
                if failure_code is None:
                    failure_code = "FREECAD_CELL_EVAL_ERROR"
                continue
            if prior_unit is not None:
                if not hasattr(evaluated, "Unit") or evaluated.Unit != prior_unit:
                    failed_aliases.append({"alias": str(alias), "cell": str(cell), "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH"})
                    if failure_code is None:
                        failure_code = "FREECAD_PROPERTY_UNIT_MISMATCH"
    post_invalid_objs = [o for o in getattr(doc, "Objects", ()) if _is_invalid(o) and o.Name not in prior_invalid]
    invalid_objects_diag = [
        {"name": str(o.Name), "type_id": str(getattr(o, "TypeId", "")), "state": [str(s) for s in (getattr(o, "State", ()) or ())]}
        for o in post_invalid_objs
    ]
    if post_invalid_objs and failure_code is None:
        failure_code = "FREECAD_RECOMPUTE_FAILED"
    if failure_code is not None:
        rollback_ok = True
        try:
            for _alias, cell, prior_expr in reversed(written):
                sheet.set(cell, prior_expr)
            doc.recompute()
            for _alias, cell, prior_expr in written:
                raw_restored = sheet.getContents(cell)
                restored_expr = "" if raw_restored is None else str(raw_restored)
                if restored_expr != prior_expr:
                    rollback_ok = False
            post_rb_invalid = {o.Name for o in getattr(doc, "Objects", ()) if _is_invalid(o)}
            if not (post_rb_invalid <= prior_invalid):
                rollback_ok = False
                seen_invalid = {item["name"] for item in invalid_objects_diag}
                for o in getattr(doc, "Objects", ()):
                    if _is_invalid(o) and o.Name not in prior_invalid and o.Name not in seen_invalid:
                        seen_invalid.add(o.Name)
                        invalid_objects_diag.append({
                            "name": str(o.Name),
                            "type_id": str(getattr(o, "TypeId", "")),
                            "state": [str(s) for s in (getattr(o, "State", ()) or ())],
                        })
        except Exception:
            rollback_ok = False
        if rollback_ok:
            _emit({
                "success": False,
                "mutation_outcome": "rolled_back",
                "error_code": failure_code,
                "before_parameters": before_params,
                "invalid_objects": invalid_objects_diag,
                "failed_aliases": failed_aliases,
            })
        else:
            _emit({
                "success": False,
                "code": "FREECAD_ROLLBACK_FAILED",
                "mutation_outcome": "unknown",
                "error_code": failure_code,
                "before_parameters": before_params,
                "invalid_objects": invalid_objects_diag,
                "failed_aliases": failed_aliases,
            })
        return
    applied_params = [_read_cell(sheet, cell, alias) for alias, cell, _p, _u, _n in plan]
    _emit({
        "success": True,
        "mutation_outcome": "applied",
        "before_parameters": before_params,
        "parameters": applied_params,
        "invalid_objects": [],
        "failed_aliases": [],
    })
_run()
''',
}


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= 128 and _IDENTIFIER.fullmatch(value) is not None


def _validate_expression(value: Any) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("FREECAD_INVALID_EXPRESSION")
    if any(ord(char) < 32 or ord(char) == 127 for char in value) or value.lstrip().startswith("'"):
        raise ValueError("FREECAD_INVALID_EXPRESSION")
    if "#" in value or "<<" in value or ">>" in value:
        raise ValueError("FREECAD_CROSS_DOCUMENT_REFUSED")


def _validate(method: str, params: dict[str, Any]) -> None:
    if method not in FREECAD_ALLOWLIST:
        raise ValueError("FREECAD_METHOD_NOT_ALLOWED")
    required = {
        "ping": (),
        "list_documents": (),
        "get_objects": ("doc_name",),
        "get_object": ("doc_name", "obj_name"),
        "edit_object": ("doc_name", "obj_name", "property", "old_value", "value"),
        "list_spreadsheets": ("doc_name",),
        "get_spreadsheet_params": ("doc_name", "sheet_name"),
        "set_spreadsheet_params": ("doc_name", "sheet_name", "edits"),
    }[method]
    if method == "set_spreadsheet_params":
        if not ({"doc_name", "sheet_name", "edits"} <= set(params) <= {"doc_name", "sheet_name", "edits", "snapshot_digest"}):
            raise ValueError("FREECAD_INVALID_REQUEST")
    elif set(params) != set(required):
        raise ValueError("FREECAD_INVALID_REQUEST")
    for key in ("doc_name", "obj_name", "property", "sheet_name"):
        if key in params and not _identifier(params[key]):
            raise ValueError("FREECAD_INVALID_IDENTIFIER")
    if method == "edit_object":
        for key in ("old_value", "value"):
            if type(params[key]) not in (str, int, float, bool) or len(str(params[key])) > 4096:
                raise ValueError("FREECAD_INVALID_EDIT")
            if isinstance(params[key], float) and not math.isfinite(params[key]):
                raise ValueError("FREECAD_INVALID_EDIT")
    elif method == "set_spreadsheet_params":
        if "snapshot_digest" in params and params["snapshot_digest"] is not None:
            sd = params["snapshot_digest"]
            if not isinstance(sd, str) or _SNAPSHOT_DIGEST_RE.fullmatch(sd) is None:
                raise ValueError("FREECAD_INVALID_EDIT")
        edits = params["edits"]
        if not isinstance(edits, list) or not (1 <= len(edits) <= 50):
            raise ValueError("FREECAD_INVALID_EDIT")
        seen_aliases: set[str] = set()
        for item in edits:
            if not isinstance(item, dict) or set(item) != {"alias", "expected_expression", "expression"}:
                raise ValueError("FREECAD_INVALID_EDIT")
            alias = item["alias"]
            if not _identifier(alias):
                raise ValueError("FREECAD_INVALID_IDENTIFIER")
            if alias in seen_aliases:
                raise ValueError("FREECAD_INVALID_EDIT")
            seen_aliases.add(alias)
            expected = item["expected_expression"]
            if not isinstance(expected, str) or len(expected) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in expected):
                raise ValueError("FREECAD_INVALID_EXPRESSION")
            _validate_expression(item["expression"])


def _script(method: str, params: dict[str, Any], expires_at: float | None = None) -> str:
    _validate(method, params)
    if method in ("edit_object", "set_spreadsheet_params"):
        if expires_at is None:
            raise ValueError("FREECAD_INVALID_EDIT")
        params = {**params, "expires_at": expires_at}
    # This is the only parameter-bearing literal in the source sent to FreeCAD.
    literal = json.dumps(json.dumps(params, ensure_ascii=True), ensure_ascii=True)
    return _COMMON.replace("PARAMETERS", literal, 1) + _TEMPLATES[method]


def _http_call(token: str, name: str, arguments: dict[str, Any], deadline: float) -> dict[str, Any]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("FREECAD_MCP_PENDING")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode("utf-8")
    connection = http.client.HTTPConnection(_HOST, _PORT, timeout=min(5.0, remaining))
    try:
        connection.request("POST", _PATH, body=body, headers={
            "Host": f"{_HOST}:{_PORT}", "Authorization": "Bearer " + token,
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": _VERSION,
        })
        if getattr(connection, "sock", None) is not None:
            connection.sock.settimeout(max(0.1, deadline - time.monotonic()))
        try:
            response = connection.getresponse()
        except TimeoutError as exc:
            raise ValueError("FREECAD_MCP_PENDING") from exc
        if response.status == 401:
            raise ValueError("FREECAD_MCP_UNAUTHORIZED")
        if response.status != 200:
            raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
        content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        try:
            raw = response.read(_MAX_BODY + 1)
        except TimeoutError as exc:
            raise ValueError("FREECAD_MCP_PENDING") from exc
        if len(raw) > _MAX_BODY:
            raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
    finally:
        connection.close()
    if content_type == "application/json":
        envelope = json.loads(raw)
    elif content_type == "text/event-stream":
        data = [line[5:].strip() for line in raw.decode("utf-8").splitlines() if line.startswith("data:")]
        envelope = json.loads(data[-1]) if data else None
    else:
        raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
    if not isinstance(envelope, dict) or envelope.get("id") != 1 or envelope.get("jsonrpc") != "2.0":
        raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
    result = envelope.get("result")
    if "error" in envelope or not isinstance(result, dict):
        raise ValueError("FREECAD_ADDON_ERROR")
    blocks = result.get("content")
    if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(blocks[0], dict) or blocks[0].get("type") != "text":
        raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
    page = json.loads(blocks[0]["text"])
    if not isinstance(page, dict) or not isinstance(page.get("page"), list) or not isinstance(page.get("has_more"), bool):
        raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
    if result.get("isError") or page.get("error"):
        error = str(page.get("error", "")).lower()
        declined = any(term in error for term in ("declin", "don't run", "not run", "refus", "cancel", "denied"))
        raise ValueError("FREECAD_MCP_DECLINED" if declined else "FREECAD_ADDON_ERROR")
    return page


class _RelayError(ValueError):
    """ValueError carrying sanitized structured evidence for spreadsheet errors."""

    def __init__(self, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.details = details or {}


def _is_safe_text(value: Any, *, max_len: int, allow_slash: bool = False) -> bool:
    if not isinstance(value, str) or len(value) > max_len:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    if not allow_slash and ("/" in value or "\\" in value):
        return False
    return True


def _has_host_path(value: str) -> bool:
    """Return True if value looks like an absolute, home-relative, URI, or Windows filesystem path."""
    if "\\" in value or "://" in value:
        return True
    if re.search(r"(?<![A-Za-z0-9_])(?:[A-Za-z]:/|~/)", value):
        return True
    if re.search(r"(?:^|[\s=\"'(\[,])/[^\s/]", value):
        return True
    return bool(re.search(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value))


def sanitize_spreadsheet_error_details(code: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Extract only bounded, path-free, allowlisted diagnostics from a spreadsheet error payload."""
    if not isinstance(raw, dict):
        return {}
    if code == "FREECAD_ROLLBACK_FAILED":
        mutation_outcome = "unknown"
    else:
        raw_mutation = raw.get("mutation_outcome")
        mutation_outcome = raw_mutation if raw_mutation in ("unchanged", "unknown", "rolled_back") else "unknown"
    details: dict[str, Any] = {"mutation_outcome": mutation_outcome}

    raw_error_code = raw.get("error_code")
    if isinstance(raw_error_code, str) and raw_error_code in ALLOWED_ERROR_CODES:
        details["error_code"] = raw_error_code

    raw_before = raw.get("before_parameters")
    if isinstance(raw_before, list):
        before_parameters: list[dict[str, Any]] = []
        for item in raw_before[:50]:
            if not isinstance(item, dict):
                continue
            alias = item.get("alias")
            cell = item.get("cell")
            expression = item.get("expression")
            if (
                not _identifier(alias)
                or not _is_safe_text(cell, max_len=32)
                or not cell
                or not _is_safe_text(expression, max_len=1024, allow_slash=True)
                or (isinstance(expression, str) and _has_host_path(expression))
            ):
                continue
            val = item.get("value")
            if isinstance(val, float) and not math.isfinite(val):
                val = None
            elif isinstance(val, str):
                val = val[:256] if _is_safe_text(val, max_len=256) else None
            elif val is not None and not isinstance(val, (bool, int, float)):
                val = None
            unit = item.get("unit")
            unit_clean = (
                unit
                if isinstance(unit, str)
                and unit
                and _is_safe_text(unit, max_len=64, allow_slash=True)
                and not _has_host_path(unit)
                else None
            )
            internal_val = item.get("internal_value")
            internal_clean = (
                float(internal_val)
                if isinstance(internal_val, (int, float)) and not isinstance(internal_val, bool) and math.isfinite(float(internal_val))
                else None
            )
            unit_sig = item.get("unit_signature")
            sig_clean = unit_sig if _is_safe_text(unit_sig, max_len=64) and unit_sig else None
            recompute_err = item.get("recompute_error")
            recompute_clean = recompute_err if isinstance(recompute_err, str) and recompute_err in ALLOWED_ERROR_CODES else None
            before_parameters.append({
                "alias": alias,
                "cell": cell,
                "expression": expression,
                "value": val,
                "unit": unit_clean,
                "internal_value": internal_clean,
                "unit_signature": sig_clean,
                "recompute_error": recompute_clean,
            })
        if before_parameters:
            details["before_parameters"] = before_parameters

    raw_invalid = raw.get("invalid_objects")
    if isinstance(raw_invalid, list):
        invalid_objects: list[dict[str, Any]] = []
        for item in raw_invalid[:100]:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not _is_safe_text(name, max_len=128) or not name or ":" in name:
                continue
            type_id = item.get("type_id")
            type_clean = type_id if _is_safe_text(type_id, max_len=128) else ""
            raw_states = item.get("state")
            states = [
                s for s in (raw_states[:16] if isinstance(raw_states, list) else ())
                if _is_safe_text(s, max_len=32) and s
            ]
            invalid_objects.append({"name": name, "type_id": type_clean, "state": states})
        if invalid_objects:
            details["invalid_objects"] = invalid_objects

    raw_failed = raw.get("failed_aliases")
    if isinstance(raw_failed, list):
        failed_aliases: list[dict[str, Any]] = []
        for item in raw_failed[:50]:
            if not isinstance(item, dict):
                continue
            alias = item.get("alias")
            if not _identifier(alias):
                continue
            cell = item.get("cell")
            cell_clean = cell if _is_safe_text(cell, max_len=32) and cell else None
            err_code = item.get("error_code")
            code_clean = err_code if isinstance(err_code, str) and err_code in ALLOWED_ERROR_CODES else "FREECAD_CELL_EVAL_ERROR"
            failed_aliases.append({"alias": alias, "cell": cell_clean, "error_code": code_clean})
        if failed_aliases:
            details["failed_aliases"] = failed_aliases

    return details


def _call(method: str, params: dict[str, Any], token: str) -> Any:
    # The relay runs on the FreeCAD host, so both sides read the same wall clock.
    script = _script(method, params, expires_at=time.time() + _EDIT_WINDOW_S)
    deadline = time.monotonic() + _DEADLINE_S
    page = _http_call(token, "execute_python", {"code": script}, deadline)
    output = ""
    next_page = 0
    while True:
        for chunk in page["page"]:
            if not isinstance(chunk, dict) or not isinstance(chunk.get("text"), str):
                raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
            if chunk.get("stream", "stdout") == "stdout":
                output += chunk["text"]
            if len(output) > _MAX_OUTPUT:
                raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
        if not page["has_more"]:
            break
        job_token = page.get("job_token")
        if not isinstance(job_token, str) or not job_token or len(job_token) > 128:
            raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
        if isinstance(page.get("page_no"), int):
            next_page = page["page_no"] + 1
        if time.monotonic() >= deadline:
            raise ValueError("FREECAD_MCP_PENDING")
        page = _http_call(token, "get_output_page", {"job_token": job_token, "page_no": next_page}, deadline)
    # The fixed script prints its result last; earlier lines may come from object hooks.
    for line in reversed(output.splitlines()):
        if line.startswith(_PREFIX):
            result = json.loads(line[len(_PREFIX):])
            if isinstance(result, dict) and "code" in result and result.get("code") is not None:
                code = result.get("code")
                if isinstance(code, str) and code in ALLOWED_ERROR_CODES:
                    if method == "set_spreadsheet_params":
                        raise _RelayError(code, sanitize_spreadsheet_error_details(code, result))
                    raise ValueError(code)
                raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")
            return result
    raise ValueError("FREECAD_BRIDGE_PROTOCOL_ERROR")


def main() -> None:
    for line in sys.stdin:
        request: dict[str, Any] = {}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get("id"), (str, int)):
                raise ValueError("FREECAD_INVALID_REQUEST")
            method, params, token = request.get("method"), request.get("params"), request.get("token")
            if not isinstance(method, str) or not isinstance(params, dict) or not isinstance(token, str) or not token:
                raise ValueError("FREECAD_INVALID_REQUEST")
            result = _call(method, params, token)
            response = {"id": request["id"], "ok": True, "result": result}
        except (TimeoutError, ConnectionRefusedError, ConnectionError, OSError):
            response = {"id": request.get("id"), "ok": False, "error": {"code": "FREECAD_ADDON_NOT_RUNNING"}}
        except Exception as exc:
            code = str(exc) if str(exc) in ALLOWED_ERROR_CODES else "FREECAD_BRIDGE_PROTOCOL_ERROR"
            error_payload: dict[str, Any] = {"code": code}
            if isinstance(exc, _RelayError) and code == exc.code and exc.details:
                error_payload["details"] = exc.details
            response = {"id": request.get("id"), "ok": False, "error": error_payload}
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
