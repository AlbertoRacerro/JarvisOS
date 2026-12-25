"""Hermes ``jarvis_generic_cfd_read`` and ``jarvis_generic_cfd_act`` tools (spec 491)."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.modules.agents.hermes import cfd_steps
from app.modules.agents.hermes.refusals import note_refusal
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    NO_INTERNAL_BODY,
    generic_flow_schema,
    generic_flow_setting_active,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitError, read_host
from app.modules.workspaces import design_components
from app.modules.workspaces.design_generic_cfd import (
    GenericCfdSetupSet,
    SourcedValues,
    _explicit_values_and_sources,
    get_component_generic_cfd_run,
    get_component_generic_cfd_schema,
    get_component_generic_cfd_setup,
    list_component_generic_cfd_runs,
    record_generic_cfd_setup,
    start_component_generic_cfd_run,
    stop_component_generic_cfd_run,
)
from app.modules.workspaces.design_mesh import get_component_mesh_setup

_READ_OPS = frozenset({"get_schema", "get_setup", "list_runs", "get_run"})
_READ_ALLOWED_KEYS = frozenset({"op", "component_id", "run_id"})
_ACT_OPS = frozenset({"set_setup", "start_run", "stop_run"})
_ACT_ALLOWED_KEYS = frozenset({"op", "component_id", "mesh_run_id", "settings", "run_id"})
_STEP_KEYS = {
    "list_parts": set(), "get_tube": set(), "get_mesh": set(), "start_mesh": set(),
    "get_tube_run": {"run_id", "wait_seconds"}, "get_mesh_run": {"run_id", "wait_seconds"},
    "set_tube_study": {"study", "settings"}, "start_tube_run": {"regime", "processors", "study", "settings", "wait_seconds"}, "stop_tube_run": {"run_id"},
    "set_mesh": {"mesh"},
}


def _resolve_active_version(
    connection: sqlite3.Connection,
    workspace_id: str,
) -> tuple[str, str] | None:
    """Resolve ``workspace_id`` (project id or active version data_workspace_id) to ``(project_id, active_version_id)``."""
    row = connection.execute(
        "SELECT project_id, id, active FROM design_project_versions WHERE data_workspace_id = ? LIMIT 1",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        if int(row["active"]) == 1:
            return str(row["project_id"]), str(row["id"])
        return None
    row = connection.execute(
        "SELECT project_id, id FROM design_project_versions WHERE project_id = ? AND active = 1 LIMIT 1",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        return str(row["project_id"]), str(row["id"])
    return None


def _resolve_component(
    connection: sqlite3.Connection,
    project_id: str,
    version_id: str,
    requested_component_id: str | None,
) -> tuple[str | None, int | None, str | None]:
    if requested_component_id is not None:
        row = connection.execute(
            "SELECT id, revision FROM design_components WHERE id = ? AND project_id = ? AND version_id = ?",
            (requested_component_id, project_id, version_id),
        ).fetchone()
        if row is None:
            return None, None, "component_not_found"
        return str(row["id"]), int(row["revision"]), None

    rows = connection.execute(
        "SELECT id, revision FROM design_components WHERE project_id = ? AND version_id = ? "
        "ORDER BY created_at ASC, id ASC",
        (project_id, version_id),
    ).fetchall()
    if not rows:
        return None, None, "component_not_found"
    if len(rows) > 1:
        return None, None, "ambiguous_component"
    return str(rows[0]["id"]), int(rows[0]["revision"]), None


def _tube_or_mesh_run(args: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    """A run is asked for by its number: which of the three kinds it is, Jarvis knows."""
    try:
        with open_sqlite_connection(read_only=True) as connection:
            target = _resolve_active_version(connection, workspace_id)
            if target is None:
                return args
            owner = cfd_steps.run_owner(connection, design_components._data_workspace_id(connection, *target), *target,
                                        args.get("run_id"))
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        return args
    op = {"pipe": "get_tube_run", "mesh": "get_mesh_run"}.get(owner[1]) if owner else None
    return {**args, "op": op, "component_id": owner[0]} if owner and op else args


def _step(call: StructuredToolCall, args: dict[str, Any], workspace_id: str, error: str,
          ai_job_id: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """The tube study and the mesh, on the part named or on the only one there is."""
    op = args["op"]
    named = args.get("component_id")
    # A run named where none is needed changes nothing; anything else that would be lost is said.
    extra = set(args) - {"op", "component_id", "run_id", "mesh_run_id"} - _STEP_KEYS[op]
    if extra or (named is not None and (not isinstance(named, str) or not named.strip())):
        note_refusal(call.call_id, f"{op} does not take {', '.join(sorted(extra))}: it takes component_id"
                     + "".join(f", {key}" for key in sorted(_STEP_KEYS[op])) if extra
                     else "component_id is one of those in list_parts")
        return None, "invalid_arguments"
    try:
        with open_sqlite_connection(read_only=True) as connection:
            target = _resolve_active_version(connection, workspace_id)
            if target is None:
                return None, "design_version_not_found"
            project_id, version_id = target
            data_workspace_id = design_components._data_workspace_id(connection, project_id, version_id)
            if op == "list_parts":
                return cfd_steps.list_parts(connection, data_workspace_id, project_id, version_id), error
            owner = None if named else cfd_steps.run_owner(connection, data_workspace_id, project_id, version_id, args.get("run_id"))
            component_id, revision, why = _resolve_component(
                connection, project_id, version_id, named.strip() if named else owner[0] if owner else None)
            if why == "ambiguous_component" and op in cfd_steps.READ_OPS:
                return {**cfd_steps.list_parts(connection, data_workspace_id, project_id, version_id),
                        "notice": "The project has several parts: ask again with the component_id of one."}, error
            if why is not None or component_id is None or revision is None:
                parts = cfd_steps.list_parts(connection, data_workspace_id, project_id, version_id)["parts"]
                note_refusal(call.call_id, "give the component_id of one of: " + "; ".join(
                    f"{item['component_id']} ({item['name']})" for item in parts[:6]))
                return None, why or "component_not_found"
        scope = {"project_id": project_id, "version_id": version_id, "component_id": component_id}
        if op in cfd_steps.READ_OPS:
            return {**scope, **cfd_steps.read_step(op, args, project_id, version_id, component_id)}, error
        actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
        return {**scope, **cfd_steps.act_step(op, args, project_id, version_id, component_id, revision, actor)}, error
    except HTTPException as exc:
        note_refusal(call.call_id, exc)
        return None, _http_error_code(exc)
    except cfd_steps.StepRefused as exc:
        note_refusal(call.call_id, str(exc))
        return None, "invalid_arguments"
    except (ValueError, sqlite3.Error, OSError):
        return None, "generic_cfd_unavailable"


def _http_error_code(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, dict) and isinstance(detail.get("code"), str) and detail["code"].strip():
        return detail["code"].strip().lower()
    if exc.status_code == 404:
        return "not_found"
    if exc.status_code == 409:
        return "conflict"
    if exc.status_code == 422:
        return "invalid_arguments"
    return "generic_cfd_unavailable"


def _domain(project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    """Whether the saved mesh setup maps an internal body, stated in words for the chat (spec 506)."""
    setup = get_component_mesh_setup(project_id, version_id, component_id)
    if setup is None or setup["stale"]:
        why = "no mesh setup is saved" if setup is None else setup["stale_reason"]
        return {"internal_body": None, "enclosure_id": None, "solid_id": None,
                "statement": f"domain not known until the mesh setup is saved again ({why}); whether solid_wall "
                             "settings and solid_* results apply is not known"}
    mapping = setup["mapping"]
    if mapping["solid_id"] is None:
        return {"internal_body": False, "enclosure_id": mapping["enclosure_id"], "solid_id": None,
                "statement": f"{NO_INTERNAL_BODY}; the fluid is the enclosure interior and solid_wall settings "
                             "and solid_* results do not apply"}
    return {"internal_body": True, "enclosure_id": mapping["enclosure_id"], "solid_id": mapping["solid_id"],
            "statement": f"enclosure {mapping['enclosure_id']} around internal solid {mapping['solid_id']}"}


def dispatch_generic_cfd_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read generic CFD schema, saved setup, or flow/heat runs in an ordinary turn."""
    args = dict(call.arguments or {})
    if args.get("op") == "get_run":
        args = _tube_or_mesh_run(args, workspace_id)
    if args.get("op") in cfd_steps.READ_OPS:
        return _step(call, args, workspace_id, error)
    args.pop("wait_seconds", None)  # only the runs above can be waited for
    if not set(args) <= _READ_ALLOWED_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _READ_OPS:
        return None, "invalid_arguments"
    req_component_id = args.get("component_id")
    if req_component_id is not None and (not isinstance(req_component_id, str) or not req_component_id.strip()):
        return None, "invalid_arguments"
    req_run_id = args.get("run_id")
    if op == "get_run":
        if not isinstance(req_run_id, str) or not req_run_id.strip():
            return None, "invalid_arguments"
    elif "run_id" in args:
        return None, "invalid_arguments"

    try:
        with open_sqlite_connection(read_only=True) as connection:
            version_target = _resolve_active_version(connection, workspace_id)
            if version_target is None:
                is_inactive_version = connection.execute(
                    "SELECT 1 FROM design_project_versions WHERE data_workspace_id = ? LIMIT 1",
                    (workspace_id,),
                ).fetchone()
                if is_inactive_version is None and op == "get_schema" and req_component_id is None:
                    try:
                        return generic_flow_schema(read_host(get_settings().data_root)), error
                    except (MeshLimitError, OSError) as host_err:
                        schema = generic_flow_schema(None)
                        schema["host_ceilings"] = {"unavailable": str(host_err)}
                        return schema, error
                return None, "design_version_not_found"
            project_id, version_id = version_target
            component_id, component_revision, comp_err = _resolve_component(
                connection,
                project_id,
                version_id,
                req_component_id.strip() if isinstance(req_component_id, str) else None,
            )
            if comp_err is not None:
                if op == "get_schema" and req_component_id is None and comp_err in {"component_not_found", "ambiguous_component"}:
                    try:
                        return generic_flow_schema(read_host(get_settings().data_root)), error
                    except (MeshLimitError, OSError) as host_err:
                        schema = generic_flow_schema(None)
                        schema["host_ceilings"] = {"unavailable": str(host_err)}
                        return schema, error
                return None, comp_err

        assert component_id is not None
        if op == "get_schema":
            return get_component_generic_cfd_schema(project_id, version_id, component_id), error
        if op == "get_setup":
            setup = get_component_generic_cfd_setup(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "revision": component_revision,
                "setup": setup,
                "domain": _domain(project_id, version_id, component_id),
            }, error
        if op == "list_runs":
            runs = list_component_generic_cfd_runs(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "runs": runs,
                **cfd_steps.other_runs((project_id, version_id, component_id)),
            }, error
        run = get_component_generic_cfd_run(project_id, version_id, component_id, req_run_id.strip())  # type: ignore[union-attr]
        return {
            "project_id": project_id,
            "version_id": version_id,
            "component_id": component_id,
            "run": run,
        }, error
    except HTTPException as exc:
        note_refusal(call.call_id, exc)
        return None, _http_error_code(exc)
    except (ValueError, sqlite3.Error, OSError):
        return None, "generic_cfd_unavailable"


def dispatch_generic_cfd_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Save generic CFD setup (attributed to ``chat`` with Undo), start a run, or stop a run."""
    args = dict(call.arguments or {})
    if args.get("op") in cfd_steps.ACT_OPS:
        return _step(call, args, workspace_id, error, ai_job_id)
    if not set(args) <= _ACT_ALLOWED_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _ACT_OPS:
        return None, "invalid_arguments"
    req_component_id = args.get("component_id")
    if req_component_id is not None and (not isinstance(req_component_id, str) or not req_component_id.strip()):
        return None, "invalid_arguments"

    try:
        with open_sqlite_connection(read_only=True) as connection:
            version_target = _resolve_active_version(connection, workspace_id)
            if version_target is None:
                return None, "design_version_not_found"
            project_id, version_id = version_target
            component_id, component_revision, comp_err = _resolve_component(
                connection,
                project_id,
                version_id,
                req_component_id.strip() if isinstance(req_component_id, str) else None,
            )
            if comp_err is not None or component_id is None or component_revision is None:
                return None, comp_err or "component_not_found"

        if op == "set_setup":
            if "run_id" in args:
                return None, "invalid_arguments"
            raw_settings = args.get("settings")
            if raw_settings is not None and not isinstance(raw_settings, dict):
                return None, "invalid_arguments"
            raw_mesh_run_id = args.get("mesh_run_id")
            if raw_mesh_run_id is not None and (not isinstance(raw_mesh_run_id, str) or not raw_mesh_run_id.strip()):
                return None, "invalid_arguments"
            if raw_settings is None and raw_mesh_run_id is None:
                return None, "invalid_arguments"

            existing = get_component_generic_cfd_setup(project_id, version_id, component_id)
            target_mesh_run_id = (
                raw_mesh_run_id.strip()
                if isinstance(raw_mesh_run_id, str)
                else (str(existing["mesh_run_id"]) if existing is not None else None)
            )
            if not target_mesh_run_id:
                return None, "mesh_run_missing"

            if existing is not None:
                values, sources = _explicit_values_and_sources(existing["settings"])
            else:
                values, sources = {}, {}

            for key, val in (raw_settings or {}).items():
                values[key] = val
                sources[key] = "chat"
            target_mode = values.get("solver_mode", "simpleFoam")
            target_diameter_model = values.get("diameter_model", "constant")
            if isinstance(target_mode, str):
                diameter_arg = target_diameter_model if isinstance(target_diameter_model, str) else None
                for key in list(values):
                    if key not in (raw_settings or {}) and not generic_flow_setting_active(key, target_mode, diameter_arg):
                        values.pop(key)
                        sources.pop(key, None)

            payload = GenericCfdSetupSet(
                mesh_run_id=target_mesh_run_id,
                settings=SourcedValues(values=values, sources=sources),
                expected_revision=component_revision,
                expected_active_version_id=version_id,
            )
            actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
            saved = record_generic_cfd_setup(
                project_id,
                version_id,
                component_id,
                payload,
                actor=actor,
                create_undo=True,
            )
            return {
                "project_id": project_id,
                "version_id": version_id,
                **saved,
            }, error

        if op == "start_run":
            if "settings" in args or "mesh_run_id" in args or "run_id" in args:
                return None, "invalid_arguments"
            started = start_component_generic_cfd_run(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                **started,
            }, error

        # op == "stop_run"
        if "settings" in args or "mesh_run_id" in args:
            return None, "invalid_arguments"
        req_run_id = args.get("run_id")
        if not isinstance(req_run_id, str) or not req_run_id.strip():
            return None, "invalid_arguments"
        stopped = stop_component_generic_cfd_run(project_id, version_id, component_id, req_run_id.strip())
        return {
            "project_id": project_id,
            "version_id": version_id,
            **stopped,
        }, error
    except HTTPException as exc:
        note_refusal(call.call_id, exc)
        return None, _http_error_code(exc)
    except ValidationError as exc:
        note_refusal(call.call_id, exc)
        return None, "invalid_arguments"
    except (ValueError, sqlite3.Error, OSError):
        return None, "generic_cfd_unavailable"
