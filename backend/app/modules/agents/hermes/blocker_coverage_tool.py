"""Broker tool implementation for jarvis_blocker_coverage_act (Spec 479)."""
from __future__ import annotations

import sqlite3
from typing import Any

from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.project_knowledge import blocker_coverage as pk_blocker

_ALLOWED_OPS = frozenset({
    "create_blocker",
    "update_blocker",
    "retire_blocker",
    "link_evidence",
    "unlink_evidence",
    "propose_measurement",
    "update_measurement",
    "remove_measurement",
})

_BLOCKER_CREATE_FIELDS = (
    "title",
    "description",
    "test_article",
    "priority",
    "status",
    "linked_variable_id",
    "linked_requirement_id",
    "kpi_category",
    "kpi_name",
    "kpi_estimate_value",
    "kpi_estimate_min",
    "kpi_estimate_max",
    "kpi_estimate_unit",
    "kpi_estimate_source",
    "residual_doubt_kind",
    "residual_doubt_note",
)
_MEASUREMENT_FIELDS = (
    "sensor_or_channel",
    "measurement_point",
    "duration_note",
    "rationale",
    "discriminating_score",
    "discriminating_job_ids",
)
_LINK_FIELDS = (
    "evidence_kind",
    "component_id",
    "draft_id",
    "run_id",
    "validation_case_ref",
    "summary_note",
)


def _req_str(args: dict[str, Any], key: str) -> str | None:
    raw = args.get(key)
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip()


def _subset(args: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: args[key] for key in keys if key in args}


def dispatch_blocker_coverage_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"

    args = call.arguments
    if not isinstance(args, dict):
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _ALLOWED_OPS:
        return None, "invalid_arguments"

    with open_sqlite_connection() as connection:
        try:
            if op == "create_blocker":
                payload = pk_blocker.BlockerCreateRequest.model_validate(
                    _subset(args, _BLOCKER_CREATE_FIELDS)
                )
                res = pk_blocker.create_blocker(
                    connection, workspace_id, payload, written_by="assistant"
                )
            elif op == "update_blocker":
                blocker_id = _req_str(args, "blocker_id")
                if blocker_id is None:
                    return None, "invalid_arguments"
                payload_u = pk_blocker.BlockerUpdateRequest.model_validate(
                    _subset(args, _BLOCKER_CREATE_FIELDS)
                )
                res = pk_blocker.update_blocker(
                    connection, workspace_id, blocker_id, payload_u, written_by="assistant"
                )
            elif op == "retire_blocker":
                blocker_id = _req_str(args, "blocker_id")
                if blocker_id is None:
                    return None, "invalid_arguments"
                res = pk_blocker.update_blocker(
                    connection,
                    workspace_id,
                    blocker_id,
                    pk_blocker.BlockerUpdateRequest(lifecycle_state="retired"),
                    written_by="assistant",
                )
            elif op == "link_evidence":
                blocker_id = _req_str(args, "blocker_id")
                if blocker_id is None:
                    return None, "invalid_arguments"
                payload_l = pk_blocker.CoverageLinkCreateRequest.model_validate(
                    _subset(args, _LINK_FIELDS)
                )
                res = pk_blocker.create_coverage_link(
                    connection, workspace_id, blocker_id, payload_l, written_by="assistant"
                )
            elif op == "unlink_evidence":
                blocker_id = _req_str(args, "blocker_id")
                link_id = _req_str(args, "link_id")
                if blocker_id is None or link_id is None:
                    return None, "invalid_arguments"
                res = pk_blocker.retire_coverage_link(
                    connection, workspace_id, blocker_id, link_id, written_by="assistant"
                )
            elif op == "propose_measurement":
                blocker_id = _req_str(args, "blocker_id")
                if blocker_id is None:
                    return None, "invalid_arguments"
                payload_m = pk_blocker.MeasurementCreateRequest.model_validate(
                    _subset(args, _MEASUREMENT_FIELDS)
                )
                res = pk_blocker.create_measurement(
                    connection, workspace_id, blocker_id, payload_m, written_by="assistant"
                )
            elif op == "update_measurement":
                blocker_id = _req_str(args, "blocker_id")
                measurement_id = _req_str(args, "measurement_id")
                if blocker_id is None or measurement_id is None:
                    return None, "invalid_arguments"
                payload_mu = pk_blocker.MeasurementUpdateRequest.model_validate(
                    _subset(args, _MEASUREMENT_FIELDS)
                )
                res = pk_blocker.update_measurement(
                    connection,
                    workspace_id,
                    blocker_id,
                    measurement_id,
                    payload_mu,
                    written_by="assistant",
                )
            else:  # remove_measurement
                blocker_id = _req_str(args, "blocker_id")
                measurement_id = _req_str(args, "measurement_id")
                if blocker_id is None or measurement_id is None:
                    return None, "invalid_arguments"
                res = pk_blocker.retire_measurement(
                    connection, workspace_id, blocker_id, measurement_id, written_by="assistant"
                )
            connection.commit()
        except ValidationError:
            connection.rollback()
            return None, "invalid_arguments"
        except pk_blocker.BlockerCoverageError as exc:
            connection.rollback()
            return None, exc.code
        except sqlite3.IntegrityError:
            connection.rollback()
            return None, "persistence_conflict"

    out: dict[str, Any] = {
        "status": "succeeded",
        "op": op,
        "written_by": "assistant",
        "undo_token": res.undo_token,
    }
    if res.blocker is not None:
        out["blocker"] = res.blocker.model_dump(mode="json")
    if res.coverage_link is not None:
        out["coverage_link"] = res.coverage_link.model_dump(mode="json")
    if res.measurement is not None:
        out["measurement"] = res.measurement.model_dump(mode="json")
    return out, error
