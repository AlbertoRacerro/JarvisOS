"""Hermes read-only access to the same Design datasheet returned by HTTP."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.modules.workspaces.design_datasheet import read_datasheet


def dispatch_design_datasheet_read_tool(call: Any, workspace_id: str, error: str) -> tuple[dict[str, Any] | None, str]:
    args = call.arguments
    project_id, version_id, component_id = args.get("project_id"), args.get("version_id"), args.get("component_id")
    if not isinstance(project_id, str) or not project_id or project_id != workspace_id:
        return None, "project_out_of_scope"
    if not isinstance(version_id, str) or not version_id:
        return None, "invalid_arguments"
    if component_id is not None and (not isinstance(component_id, str) or not component_id):
        return None, "invalid_arguments"
    try:
        return read_datasheet(project_id, version_id, component_id).model_dump(mode="json"), error
    except HTTPException as exc:
        return None, "design_identity_not_found" if exc.status_code == 404 else "datasheet_unavailable"
