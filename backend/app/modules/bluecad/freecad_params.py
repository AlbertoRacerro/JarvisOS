"""Shared FreeCAD named-parameter spreadsheet service for HTTP routes and Hermes tools (Spec 492)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Literal

import pint

from app.core.database import open_sqlite_connection
from app.modules.bluecad.freecad_bridge import (
    FreecadBridge,
    FreecadBridgeError,
    _validate_identifier,
    validate_spreadsheet_edits,
)
from app.modules.bluecad.freecad_relay import ALLOWED_ERROR_CODES, sanitize_spreadsheet_error_details
from app.modules.events.service import log_event

EVENT_TYPE_SPREADSHEET_APPLIED = "FreecadSpreadsheetParamsApplied"
_SNAPSHOT_DIGEST_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
_UREG: pint.UnitRegistry = pint.UnitRegistry()

# Failures that prove the fixed set_spreadsheet_params script did not mutate the document.
_FREECAD_EDIT_NOT_RUN = frozenset({
    "FREECAD_DOCUMENT_NOT_FOUND",
    "FREECAD_SHEET_NOT_FOUND",
    "FREECAD_ALIAS_NOT_FOUND",
    "FREECAD_INVALID_IDENTIFIER",
    "FREECAD_INVALID_EDIT",
    "FREECAD_INVALID_EXPRESSION",
    "FREECAD_CROSS_DOCUMENT_REFUSED",
    "FREECAD_PROPERTY_UNIT_MISMATCH",
    "FREECAD_STALE_PREVIEW",
    "FREECAD_EDIT_EXPIRED",
    "FREECAD_MCP_DECLINED",
    "FREECAD_MCP_UNAUTHORIZED",
    "FREECAD_BRIDGE_UNAVAILABLE",
    "FREECAD_BRIDGE_DIGEST_MISMATCH",
    "FREECAD_BRIDGE_DIGEST_UNCONFIGURED",
    "FREECAD_MCP_TOKEN_MISSING",
    "FREECAD_MCP_TOKEN_UNSAFE",
})


def require_workspace(workspace_id: str) -> None:
    """Verify the workspace exists; raises FreecadBridgeError(404) if missing."""
    with open_sqlite_connection(read_only=True) as connection:
        if connection.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
            raise FreecadBridgeError("WORKSPACE_NOT_FOUND", "Workspace not found.", 404)


def _get_bridge(bridge: FreecadBridge | None) -> FreecadBridge:
    return bridge if bridge is not None else FreecadBridge()


def _safe_error_code(raw: Any) -> str | None:
    if isinstance(raw, str) and raw in ALLOWED_ERROR_CODES:
        return raw
    return None


def _sanitize_param(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FreecadBridgeError(
            "FREECAD_BRIDGE_PROTOCOL_ERROR",
            "Formato parametro FreeCAD non valido.",
            502,
        )
    alias = raw.get("alias")
    cell = raw.get("cell")
    expression = raw.get("expression")
    if not isinstance(alias, str) or not isinstance(cell, str) or not isinstance(expression, str):
        raise FreecadBridgeError(
            "FREECAD_BRIDGE_PROTOCOL_ERROR",
            "Dati parametro FreeCAD incompleti.",
            502,
        )
    value = raw.get("value")
    if value is not None and not isinstance(value, (str, int, float, bool)):
        value = str(value)
    unit = raw.get("unit")
    unit_clean = str(unit) if isinstance(unit, str) and unit else None
    internal_value = raw.get("internal_value")
    internal_clean = (
        float(internal_value)
        if isinstance(internal_value, (int, float))
        and not isinstance(internal_value, bool)
        and math.isfinite(float(internal_value))
        else None
    )
    if isinstance(value, float) and not math.isfinite(value):
        value = None
    unit_signature = raw.get("unit_signature")
    sig_clean = str(unit_signature) if isinstance(unit_signature, str) and unit_signature else None
    return {
        "alias": alias,
        "cell": cell,
        "expression": expression,
        "value": value,
        "unit": unit_clean,
        "internal_value": internal_clean,
        "unit_signature": sig_clean,
        "recompute_error": _safe_error_code(raw.get("recompute_error")),
    }


def _sanitize_invalid_objects(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")[:128]
        type_id = str(item.get("type_id") or "")[:128]
        raw_state = item.get("state")
        states = [str(s)[:32] for s in raw_state[:16]] if isinstance(raw_state, list) else []
        if name:
            out.append({"name": name, "type_id": type_id, "state": states})
    return out


def _sanitize_failed_aliases(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:50]:
        if not isinstance(item, dict):
            continue
        alias = str(item.get("alias") or "")[:128]
        cell = item.get("cell")
        cell_clean = str(cell)[:32] if isinstance(cell, str) and cell else None
        error_code = _safe_error_code(item.get("error_code")) or "FREECAD_CELL_EVAL_ERROR"
        if alias:
            out.append({"alias": alias, "cell": cell_clean, "error_code": error_code})
    return out


def compute_snapshot_digest(parameters: list[dict[str, Any]]) -> str:
    """Compute a deterministic SHA-256 digest over the canonical sorted aliased cells."""
    canonical = sorted(
        (
            {
                "alias": item["alias"],
                "cell": item["cell"],
                "expression": item["expression"],
                "value": item["value"],
                "unit": item["unit"],
                "internal_value": item["internal_value"],
                "unit_signature": item["unit_signature"],
                "recompute_error": item["recompute_error"],
            }
            for item in parameters
        ),
        key=lambda row: (row["alias"], row["cell"]),
    )
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _check_literal_unit_compatibility(old_param: dict[str, Any], new_expression: str) -> None:
    """Best-effort preflight dimensional check for literal quantities during preview."""
    old_unit = old_param.get("unit")
    if not old_unit or new_expression.lstrip().startswith("="):
        return
    try:
        normalized_old = str(old_unit).replace("°", "deg")
        old_dim = _UREG.Quantity(1.0, normalized_old).dimensionality
        normalized_new = new_expression.replace("°", "deg")
        new_dim = _UREG.Quantity(normalized_new).dimensionality
    except Exception:
        return
    if old_dim != new_dim:
        raise FreecadBridgeError(
            "FREECAD_PROPERTY_UNIT_MISMATCH",
            "Il nuovo valore deve mantenere la stessa unità di misura.",
            409,
            details={
                "failed_aliases": [
                    {
                        "alias": old_param["alias"],
                        "cell": old_param.get("cell"),
                        "error_code": "FREECAD_PROPERTY_UNIT_MISMATCH",
                    }
                ]
            },
        )


def freecad_status(workspace_id: str, *, bridge: FreecadBridge | None = None) -> dict[str, Any]:
    """Return FreeCAD bridge configuration and connectivity status."""
    require_workspace(workspace_id)
    active = _get_bridge(bridge)
    configuration = active.configuration()
    if not configuration["configured"]:
        return {"configured": False, "connected": False, "code": configuration["code"]}
    try:
        active.request("ping")
    except FreecadBridgeError as exc:
        return {"configured": True, "connected": False, "code": exc.code}
    return {"configured": True, "connected": True, "code": None}


def list_documents(workspace_id: str, *, bridge: FreecadBridge | None = None) -> list[str]:
    """List open FreeCAD documents."""
    require_workspace(workspace_id)
    result = _get_bridge(bridge).request("list_documents")
    if not isinstance(result, list) or not all(isinstance(item, str) for item in result):
        raise FreecadBridgeError("FREECAD_BRIDGE_PROTOCOL_ERROR", "Elenco documenti non valido.", 502)
    return result


def list_spreadsheets(
    workspace_id: str,
    doc_name: str,
    *,
    bridge: FreecadBridge | None = None,
) -> list[dict[str, Any]]:
    """List Spreadsheet::Sheet objects in an open FreeCAD document."""
    require_workspace(workspace_id)
    _validate_identifier(doc_name)
    result = _get_bridge(bridge).request("list_spreadsheets", {"doc_name": doc_name})
    if not isinstance(result, list):
        raise FreecadBridgeError("FREECAD_BRIDGE_PROTOCOL_ERROR", "Elenco fogli FreeCAD non valido.", 502)
    sheets: list[dict[str, Any]] = []
    for item in result:
        if not isinstance(item, dict) or not isinstance(item.get("Name"), str):
            raise FreecadBridgeError("FREECAD_BRIDGE_PROTOCOL_ERROR", "Voce foglio FreeCAD non valida.", 502)
        alias_count = item.get("alias_count", 0)
        sheets.append({
            "Name": str(item["Name"]),
            "Label": str(item.get("Label") or item["Name"]),
            "TypeId": str(item.get("TypeId") or "Spreadsheet::Sheet"),
            "alias_count": int(alias_count) if isinstance(alias_count, int) and not isinstance(alias_count, bool) else 0,
        })
    return sheets


def get_spreadsheet_params(
    workspace_id: str,
    doc_name: str,
    sheet_name: str,
    *,
    bridge: FreecadBridge | None = None,
) -> dict[str, Any]:
    """Read all aliased parameters from a FreeCAD Spreadsheet::Sheet."""
    require_workspace(workspace_id)
    _validate_identifier(doc_name)
    _validate_identifier(sheet_name)
    raw = _get_bridge(bridge).request(
        "get_spreadsheet_params",
        {"doc_name": doc_name, "sheet_name": sheet_name},
    )
    if not isinstance(raw, list):
        raise FreecadBridgeError("FREECAD_BRIDGE_PROTOCOL_ERROR", "Elenco parametri FreeCAD non valido.", 502)
    parameters = sorted(
        (_sanitize_param(item) for item in raw),
        key=lambda row: (row["alias"], row["cell"]),
    )
    return {
        "document": doc_name,
        "sheet": sheet_name,
        "parameters": parameters,
        "snapshot_digest": compute_snapshot_digest(parameters),
    }


def preview_spreadsheet_params(
    workspace_id: str,
    doc_name: str,
    sheet_name: str,
    edits: list[dict[str, Any]],
    *,
    bridge: FreecadBridge | None = None,
) -> dict[str, Any]:
    """Validate proposed spreadsheet edits against live FreeCAD state and return a before/after preview."""
    require_workspace(workspace_id)
    _validate_identifier(doc_name)
    _validate_identifier(sheet_name)
    cleaned_edits = validate_spreadsheet_edits(edits, require_expected=False)
    live = get_spreadsheet_params(workspace_id, doc_name, sheet_name, bridge=bridge)
    by_alias = {item["alias"]: item for item in live["parameters"]}
    preview_rows: list[dict[str, Any]] = []
    for edit in cleaned_edits:
        alias = edit["alias"]
        if alias not in by_alias:
            raise FreecadBridgeError(
                "FREECAD_ALIAS_NOT_FOUND",
                f"Alias parametro '{alias}' non trovato nel foglio '{sheet_name}'.",
                404,
                details={
                    "failed_aliases": [
                        {
                            "alias": alias,
                            "cell": None,
                            "error_code": "FREECAD_ALIAS_NOT_FOUND",
                        }
                    ]
                },
            )
        current = by_alias[alias]
        _check_literal_unit_compatibility(current, edit["expression"])
        preview_rows.append({
            "alias": alias,
            "cell": current["cell"],
            "old_expression": current["expression"],
            "old_value": current["value"],
            "unit": current["unit"],
            "unit_signature": current["unit_signature"],
            "new_expression": edit["expression"],
        })
    return {
        "document": doc_name,
        "sheet": sheet_name,
        "snapshot_digest": live["snapshot_digest"],
        "edits": preview_rows,
    }


def validate_apply_inputs(
    doc_name: str,
    sheet_name: str,
    edits: list[dict[str, Any]],
    snapshot_digest: str | None = None,
) -> list[dict[str, str]]:
    """Validate apply inputs without contacting FreeCAD."""
    _validate_identifier(doc_name)
    _validate_identifier(sheet_name)
    if snapshot_digest is not None and (
        not isinstance(snapshot_digest, str) or _SNAPSHOT_DIGEST_RE.fullmatch(snapshot_digest) is None
    ):
        raise FreecadBridgeError("FREECAD_INVALID_EDIT", "snapshot_digest non valido.", 400)
    return validate_spreadsheet_edits(edits, require_expected=True)


def _log_spreadsheet_apply(
    workspace_id: str,
    *,
    doc_name: str,
    sheet_name: str,
    source: Literal["user", "chat"],
    edits: list[dict[str, Any]],
    outcome: dict[str, Any],
    document_unchanged: bool,
    invalid_objects: list[dict[str, Any]],
    failed_aliases: list[dict[str, Any]],
    snapshot_digest: str | None,
) -> None:
    actor = "local-user" if source == "user" else "local-agent"
    with open_sqlite_connection() as connection:
        log_event(
            connection,
            event_type=EVENT_TYPE_SPREADSHEET_APPLIED,
            actor=actor,
            target_type="FreeCADSpreadsheet",
            target_id=f"{doc_name}.{sheet_name}",
            workspace_id=workspace_id,
            payload={
                "document": doc_name,
                "sheet": sheet_name,
                "source": source,
                "snapshot_digest": snapshot_digest,
                "edits": edits,
                "outcome": outcome,
                "document_unchanged": document_unchanged,
                "invalid_objects": invalid_objects,
                "failed_aliases": failed_aliases,
            },
        )
        connection.commit()


def _sanitize_before_parameters(raw: Any, *, strict: bool) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:50]:
        try:
            out.append(_sanitize_param(item))
        except FreecadBridgeError:
            if strict:
                raise
    return out


def _build_logged_edits(
    cleaned_edits: list[dict[str, str]],
    before_params: list[dict[str, Any]],
    parameters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    before_by_alias = {item["alias"]: item for item in before_params}
    params_by_alias = {item["alias"]: item for item in parameters}
    logged_edits: list[dict[str, Any]] = []
    for item in cleaned_edits:
        before = before_by_alias.get(item["alias"])
        post = params_by_alias.get(item["alias"])
        entry: dict[str, Any] = {
            "alias": item["alias"],
            "expected_expression": item["expected_expression"],
            "expression": item["expression"],
            "before_expression": before["expression"] if before is not None else item["expected_expression"],
            "before_value": before["value"] if before is not None else None,
            "before_unit": before["unit"] if before is not None else None,
            "after_expression": post["expression"] if post is not None else None,
            "after_value": post["value"] if post is not None else None,
            "after_unit": post["unit"] if post is not None else None,
        }
        if before is not None:
            entry["cell"] = before["cell"]
        if post is not None:
            entry["cell"] = post["cell"]
            entry["applied_expression"] = post["expression"]
            entry["applied_value"] = post["value"]
            entry["unit"] = post["unit"]
        logged_edits.append(entry)
    return logged_edits


def apply_spreadsheet_params(
    workspace_id: str,
    doc_name: str,
    sheet_name: str,
    edits: list[dict[str, Any]],
    *,
    source: Literal["user", "chat"],
    snapshot_digest: str | None = None,
    bridge: FreecadBridge | None = None,
) -> dict[str, Any]:
    """Atomically apply spreadsheet parameter edits in one set_spreadsheet_params call and log audit history."""
    if source not in ("user", "chat"):
        raise ValueError("source must be 'user' or 'chat'")
    require_workspace(workspace_id)
    cleaned_edits = validate_apply_inputs(doc_name, sheet_name, edits, snapshot_digest=snapshot_digest)
    active = _get_bridge(bridge)
    request_payload: dict[str, Any] = {
        "doc_name": doc_name,
        "sheet_name": sheet_name,
        "edits": cleaned_edits,
    }
    if snapshot_digest is not None:
        request_payload["snapshot_digest"] = snapshot_digest
    try:
        raw_outcome = active.request("set_spreadsheet_params", request_payload)
    except FreecadBridgeError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}
        sanitized_details = sanitize_spreadsheet_error_details(exc.code, details)
        err_mutation = "unchanged" if exc.code in _FREECAD_EDIT_NOT_RUN else "unknown"
        if exc.code == "FREECAD_ROLLBACK_FAILED":
            err_mutation = "unknown"
        cause_code = (
            _safe_error_code(details.get("cause_error_code"))
            or _safe_error_code(sanitized_details.get("error_code"))
        )
        invalid_objects = sanitized_details.get("invalid_objects") or []
        failed_aliases = sanitized_details.get("failed_aliases") or []
        before_params = _sanitize_before_parameters(sanitized_details.get("before_parameters"), strict=False)
        err_edits = _build_logged_edits(cleaned_edits, before_params, [])
        err_outcome: dict[str, Any] = {
            "success": False,
            "mutation_outcome": err_mutation,
            "error_code": exc.code,
        }
        if cause_code is not None and cause_code != exc.code:
            err_outcome["cause_error_code"] = cause_code
            sanitized_details["cause_error_code"] = cause_code
        else:
            sanitized_details.pop("cause_error_code", None)
        exc.details = sanitized_details
        _log_spreadsheet_apply(
            workspace_id,
            doc_name=doc_name,
            sheet_name=sheet_name,
            source=source,
            edits=err_edits,
            outcome=err_outcome,
            document_unchanged=(err_mutation == "unchanged"),
            invalid_objects=invalid_objects,
            failed_aliases=failed_aliases,
            snapshot_digest=snapshot_digest,
        )
        raise

    if not isinstance(raw_outcome, dict):
        raise FreecadBridgeError("FREECAD_BRIDGE_PROTOCOL_ERROR", "Esito FreeCAD non valido.", 502)

    success = raw_outcome.get("success") is True
    raw_mutation = raw_outcome.get("mutation_outcome")
    mutation_outcome = (
        raw_mutation if raw_mutation in ("applied", "rolled_back", "unchanged", "unknown") else "unknown"
    )
    error_code = _safe_error_code(raw_outcome.get("error_code"))
    invalid_objects = _sanitize_invalid_objects(raw_outcome.get("invalid_objects"))
    failed_aliases = _sanitize_failed_aliases(raw_outcome.get("failed_aliases"))
    before_params = _sanitize_before_parameters(raw_outcome.get("before_parameters"), strict=True)
    raw_params = raw_outcome.get("parameters")
    parameters = (
        [_sanitize_param(item) for item in raw_params]
        if success and isinstance(raw_params, list)
        else []
    )
    outcome_summary = {
        "success": success,
        "mutation_outcome": mutation_outcome,
        **({"error_code": error_code} if error_code is not None else {}),
    }
    document_unchanged = (not success) and mutation_outcome in ("rolled_back", "unchanged")
    logged_edits = _build_logged_edits(cleaned_edits, before_params, parameters)

    _log_spreadsheet_apply(
        workspace_id,
        doc_name=doc_name,
        sheet_name=sheet_name,
        source=source,
        edits=logged_edits,
        outcome=outcome_summary,
        document_unchanged=document_unchanged,
        invalid_objects=invalid_objects,
        failed_aliases=failed_aliases,
        snapshot_digest=snapshot_digest,
    )

    result: dict[str, Any] = {
        "document": doc_name,
        "sheet": sheet_name,
        "source": source,
        "snapshot_digest": snapshot_digest,
        "edits": logged_edits,
        "parameters": parameters,
        "outcome": outcome_summary,
        "document_unchanged": document_unchanged,
        "invalid_objects": invalid_objects,
        "failed_aliases": failed_aliases,
    }
    if document_unchanged:
        result["message"] = "Il documento non è stato modificato; il foglio è tornato allo stato precedente."
    elif not success:
        result["message"] = "FreeCAD non ha confermato l'esito del ricalcolo: controlla il documento."
    return result


def list_spreadsheet_history(workspace_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """Return recent FreecadSpreadsheetParamsApplied audit entries for the workspace."""
    require_workspace(workspace_id)
    bounded = max(1, min(int(limit), 200))
    with open_sqlite_connection(read_only=True) as connection:
        rows = connection.execute(
            """
            SELECT id, actor, created_at, payload
            FROM events
            WHERE workspace_id = ? AND event_type = ?
            ORDER BY rowid DESC
            LIMIT ?
            """,
            (workspace_id, EVENT_TYPE_SPREADSHEET_APPLIED, bounded),
        ).fetchall()
    history: list[dict[str, Any]] = []
    for row in rows:
        payload = json.loads(row["payload"])
        history.append({
            "id": str(row["id"]),
            "created_at": str(row["created_at"]),
            "actor": str(row["actor"]),
            "document": payload.get("document"),
            "sheet": payload.get("sheet"),
            "source": payload.get("source"),
            "snapshot_digest": payload.get("snapshot_digest"),
            "edits": payload.get("edits") or [],
            "outcome": payload.get("outcome") or {},
            "document_unchanged": bool(payload.get("document_unchanged", False)),
            "invalid_objects": payload.get("invalid_objects") or [],
            "failed_aliases": payload.get("failed_aliases") or [],
        })
    return history
