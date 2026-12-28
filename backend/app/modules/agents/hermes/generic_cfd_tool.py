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
from app.modules.bluecad.cfd_pipe import light_settings
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    NO_INTERNAL_BODY,
    generic_flow_postprocess_schema,
    generic_flow_schema,
    generic_flow_setting_active,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitError, read_host
from app.modules.bluecad.cfd_pipe.streamline_case import SINGLE_PHASE_SOLVERS
from app.modules.workspaces import design_components
from app.modules.workspaces.design_generic_cfd import (
    GenericCfdPostprocessRerunRequest,
    GenericCfdPostprocessSetupSet,
    GenericCfdSetupSet,
    LightHistorySetupSet,
    LightThresholdRerunRequest,
    SourcedValues,
    _explicit_values_and_sources,
    get_component_generic_cfd_postprocess_schema,
    get_component_generic_cfd_postprocess_setup,
    get_component_generic_cfd_run,
    get_component_generic_cfd_run_fields_3d,
    get_component_generic_cfd_schema,
    get_component_generic_cfd_setup,
    get_component_light_history_run,
    get_component_light_history_schema,
    get_component_light_history_setup,
    get_generic_cfd_run_fields_3d_availability,
    light_history_schema,
    list_component_generic_cfd_runs,
    list_component_light_history_runs,
    perform_light_history_threshold_rerun,
    perform_repostprocess_component_generic_cfd_run,
    record_generic_cfd_postprocess_setup,
    record_generic_cfd_setup,
    record_light_history_setup,
    start_component_generic_cfd_run,
    start_component_light_history_run,
    stop_component_generic_cfd_run,
    stop_component_light_history_run,
)
from app.modules.workspaces.design_mesh import get_component_mesh_setup

_READ_OPS = frozenset({
    "get_schema", "get_setup", "list_runs", "get_run",
    "get_postprocess_schema", "get_postprocess_setup", "get_fields_3d",
    "get_light_schema", "get_light_setup", "list_light_runs", "get_light_run",
})
_READ_ALLOWED_KEYS = frozenset({"op", "component_id", "run_id", "wait_seconds", "include_samples"})
_ACT_OPS = frozenset({
    "set_setup", "start_run", "stop_run",
    "set_postprocess_setup", "repostprocess_run",
    "set_light_setup", "start_light_run", "stop_light_run", "rerun_light_threshold",
})
_ACT_ALLOWED_KEYS = frozenset({
    "op", "component_id", "mesh_run_id", "settings", "run_id",
    "flow_run_id", "tracks", "light", "exposure", "limits", "dark_threshold_w_m2",
})
_ACT_OP_KEYS: dict[str, frozenset[str]] = {
    "set_setup": frozenset({"op", "component_id", "mesh_run_id", "settings"}),
    "start_run": frozenset({"op", "component_id"}),
    "stop_run": frozenset({"op", "component_id", "run_id"}),
    "set_postprocess_setup": frozenset({"op", "component_id", "settings"}),
    "repostprocess_run": frozenset({"op", "component_id", "run_id", "settings"}),
    "set_light_setup": frozenset({
        "op", "component_id", "flow_run_id", "tracks", "light", "exposure", "limits", "settings",
    }),
    "start_light_run": frozenset({"op", "component_id"}),
    "stop_light_run": frozenset({"op", "component_id", "run_id"}),
    "rerun_light_threshold": frozenset({
        "op", "component_id", "run_id", "dark_threshold_w_m2", "exposure", "settings",
    }),
}


def _refuse(call_id: str, code: str, reason: str) -> tuple[None, str]:
    note_refusal(call_id, reason)
    return None, code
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


def _compact_light_run(run: dict[str, Any], *, include_samples: bool = False) -> dict[str, Any]:
    if include_samples:
        return run
    out = dict(run)
    results = out.get("results")
    if isinstance(results, dict):
        out["results"] = {
            "dropped_seeds": results.get("dropped_seeds"),
            "stagnation_floor_m_s": results.get("stagnation_floor_m_s"),
            "distribution": results.get("distribution"),
            "field": results.get("field"),
            "tracks": out.get("track_summaries") or [],
        }
    return out


def _eligible_flow_runs_summary(project_id: str, version_id: str, component_id: str) -> list[dict[str, Any]]:
    runs = list_component_generic_cfd_runs(project_id, version_id, component_id)
    out = []
    for r in runs:
        if (
            r.get("state") == "finished"
            and r.get("status") == "finished"
            and r.get("residual_converged") is True
            and r.get("solver_mode") in SINGLE_PHASE_SOLVERS
            and not r.get("stale")
            and isinstance(r.get("velocity"), dict)
            and r["velocity"].get("sha256")
        ):
            out.append({
                "run_id": r["run_id"],
                "solver_mode": r["solver_mode"],
                "final_time": r.get("final_time"),
                "velocity": r.get("velocity"),
                "patches": r.get("patches"),
            })
    return out


def dispatch_generic_cfd_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read generic CFD schema, saved setup, flow/heat runs, or Spec 504 light history in an ordinary turn."""
    args = dict(call.arguments or {})
    if args.get("op") == "get_run":
        args = _tube_or_mesh_run(args, workspace_id)
    if args.get("op") in cfd_steps.READ_OPS:
        return _step(call, args, workspace_id, error)
    if not set(args) <= _READ_ALLOWED_KEYS:
        extra = sorted(set(args) - _READ_ALLOWED_KEYS)
        return _refuse(call.call_id, "invalid_arguments", f"unexpected argument(s): {', '.join(extra)}")
    op = args.get("op")
    if not isinstance(op, str) or op not in _READ_OPS:
        return _refuse(
            call.call_id,
            "invalid_arguments",
            f"op must be one of: {', '.join(sorted(_READ_OPS | cfd_steps.READ_OPS))}",
        )
    if op != "get_light_run":
        args.pop("wait_seconds", None)  # only the runs above and get_light_run can be waited for
        if "include_samples" in args:
            return _refuse(call.call_id, "invalid_arguments", "include_samples is only valid for op='get_light_run'")
    req_component_id = args.get("component_id")
    if req_component_id is not None and (not isinstance(req_component_id, str) or not req_component_id.strip()):
        return _refuse(call.call_id, "invalid_arguments", "component_id must be a non-empty string")
    req_run_id = args.get("run_id")
    if op in {"get_run", "get_light_run", "get_fields_3d"}:
        if not isinstance(req_run_id, str) or not req_run_id.strip():
            return _refuse(call.call_id, "invalid_arguments", f"{op} requires a non-empty run_id")
    elif "run_id" in args:
        return _refuse(call.call_id, "invalid_arguments", f"run_id is not valid for op='{op}'")

    try:
        with open_sqlite_connection(read_only=True) as connection:
            version_target = _resolve_active_version(connection, workspace_id)
            if version_target is None:
                is_inactive_version = connection.execute(
                    "SELECT 1 FROM design_project_versions WHERE data_workspace_id = ? LIMIT 1",
                    (workspace_id,),
                ).fetchone()
                if is_inactive_version is None and op in {"get_schema", "get_light_schema", "get_postprocess_schema"} and req_component_id is None:
                    if op == "get_postprocess_schema":
                        return generic_flow_postprocess_schema(), error
                    try:
                        readings = read_host(get_settings().data_root)
                        return (
                            generic_flow_schema(readings) if op == "get_schema" else light_history_schema(readings)
                        ), error
                    except (MeshLimitError, OSError) as host_err:
                        schema = generic_flow_schema(None) if op == "get_schema" else light_history_schema(None)
                        schema["host_ceilings"] = {"unavailable": str(host_err)}
                        return schema, error
                return _refuse(call.call_id, "design_version_not_found", "No active design version was found.")
            project_id, version_id = version_target
            component_id, component_revision, comp_err = _resolve_component(
                connection,
                project_id,
                version_id,
                req_component_id.strip() if isinstance(req_component_id, str) else None,
            )
            if comp_err is not None:
                if (
                    op in {"get_schema", "get_light_schema", "get_postprocess_schema"}
                    and req_component_id is None
                    and comp_err in {"component_not_found", "ambiguous_component"}
                ):
                    if op == "get_postprocess_schema":
                        return generic_flow_postprocess_schema(), error
                    try:
                        readings = read_host(get_settings().data_root)
                        return (
                            generic_flow_schema(readings) if op == "get_schema" else light_history_schema(readings)
                        ), error
                    except (MeshLimitError, OSError) as host_err:
                        schema = generic_flow_schema(None) if op == "get_schema" else light_history_schema(None)
                        schema["host_ceilings"] = {"unavailable": str(host_err)}
                        return schema, error
                return _refuse(
                    call.call_id,
                    comp_err,
                    "Multiple components exist; pass component_id."
                    if comp_err == "ambiguous_component"
                    else "Component was not found in the active design version.",
                )

        assert component_id is not None
        if op == "get_schema":
            return get_component_generic_cfd_schema(project_id, version_id, component_id), error
        if op == "get_postprocess_schema":
            return get_component_generic_cfd_postprocess_schema(project_id, version_id, component_id), error
        if op == "get_postprocess_setup":
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "revision": component_revision,
                "postprocess_setup": get_component_generic_cfd_postprocess_setup(project_id, version_id, component_id),
            }, error
        if op == "get_light_schema":
            return get_component_light_history_schema(project_id, version_id, component_id), error
        if op == "get_setup":
            setup = get_component_generic_cfd_setup(project_id, version_id, component_id)
            postprocess_setup = get_component_generic_cfd_postprocess_setup(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "revision": component_revision,
                "setup": setup,
                "postprocess_setup": postprocess_setup,
                "domain": _domain(project_id, version_id, component_id),
            }, error
        if op == "get_light_setup":
            setup = get_component_light_history_setup(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "revision": component_revision,
                "setup": setup,
                "eligible_flow_runs": _eligible_flow_runs_summary(project_id, version_id, component_id),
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
        if op == "list_light_runs":
            runs = list_component_light_history_runs(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "runs": runs,
            }, error
        if op == "get_light_run":
            include_samples = args.get("include_samples", False)
            if not isinstance(include_samples, bool):
                return _refuse(call.call_id, "invalid_arguments", "include_samples must be a boolean")
            wait_seconds = args.get("wait_seconds")
            if wait_seconds is not None:
                cfd_steps._check_wait(wait_seconds)
                assert isinstance(wait_seconds, (int, float))
                import time

                until = time.monotonic() + min(float(wait_seconds), cfd_steps.MAX_WAIT_S)
                run = get_component_light_history_run(project_id, version_id, component_id, req_run_id.strip())  # type: ignore[union-attr]
                while run.get("state") in {"queued", "running", "stopping"} and time.monotonic() < until:
                    time.sleep(1)
                    run = get_component_light_history_run(project_id, version_id, component_id, req_run_id.strip())  # type: ignore[union-attr]
            else:
                run = get_component_light_history_run(project_id, version_id, component_id, req_run_id.strip())  # type: ignore[union-attr]
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                "run": _compact_light_run(run, include_samples=include_samples),
            }, error
        if op == "get_fields_3d":
            payload = get_component_generic_cfd_run_fields_3d(
                project_id, version_id, component_id, req_run_id.strip()  # type: ignore[union-attr]
            )
            surface_summaries = []
            for surf in payload.get("surfaces") or ():
                field_ranges = {}
                for fname, fobj in (surf.get("fields") or {}).items():
                    if fname.startswith("|"):
                        continue
                    if "min" in fobj and "max" in fobj:
                        field_ranges[fname] = {"min": fobj["min"], "max": fobj["max"], "units": fobj.get("units")}
                    elif "magnitude_min" in fobj and "magnitude_max" in fobj:
                        field_ranges[fname] = {
                            "magnitude_min": fobj["magnitude_min"],
                            "magnitude_max": fobj["magnitude_max"],
                            "units": fobj.get("units"),
                        }
                surface_summaries.append({
                    "name": surf.get("name"),
                    "kind": surf.get("kind"),
                    "point_count": surf.get("point_count"),
                    "cell_count": surf.get("cell_count"),
                    "field_ranges": field_ranges,
                })
            compact: dict[str, Any] = {
                key: payload[key]
                for key in (
                    "status", "reason", "run_id", "solver_mode", "time", "final_time",
                    "coordinate_frame", "point_count", "cell_count", "exported_fields",
                    "rho_ref_kg_m3", "mesh_run_id", "candidate_digest", "mesh_setup_digest",
                    "setup_digest", "postprocess_setup_digest", "postprocess_settings",
                    "tool_versions", "source_files", "residual_converged", "user_stopped_kept",
                    "stale", "stale_reasons", "coverage",
                )
                if key in payload
            }
            if surface_summaries:
                compact["surfaces"] = surface_summaries
            return {
                "project_id": project_id,
                "version_id": version_id,
                "component_id": component_id,
                **compact,
            }, error
        run = get_component_generic_cfd_run(project_id, version_id, component_id, req_run_id.strip())  # type: ignore[union-attr]
        fields_3d = get_generic_cfd_run_fields_3d_availability(
            project_id, version_id, component_id, req_run_id.strip()  # type: ignore[union-attr]
        )
        return {
            "project_id": project_id,
            "version_id": version_id,
            "component_id": component_id,
            "run": run,
            "fields_3d_availability": {
                k: fields_3d[k]
                for k in ("status", "reason", "exported_fields", "postprocess_setup_digest", "stale", "stale_reasons")
                if k in fields_3d
            },
        }, error
    except HTTPException as exc:
        note_refusal(call.call_id, exc)
        return None, _http_error_code(exc)
    except cfd_steps.StepRefused as exc:
        note_refusal(call.call_id, str(exc))
        return None, "invalid_arguments"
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
        extra = sorted(set(args) - _ACT_ALLOWED_KEYS)
        return _refuse(call.call_id, "invalid_arguments", f"unexpected argument(s): {', '.join(extra)}")
    op = args.get("op")
    if not isinstance(op, str) or op not in _ACT_OPS:
        return _refuse(
            call.call_id,
            "invalid_arguments",
            f"op must be one of: {', '.join(sorted(_ACT_OPS | cfd_steps.ACT_OPS))}",
        )
    extra_for_op = sorted(set(args) - _ACT_OP_KEYS[op])
    if extra_for_op:
        return _refuse(
            call.call_id,
            "invalid_arguments",
            f"{op} does not take {', '.join(extra_for_op)}; allowed arguments: {', '.join(sorted(_ACT_OP_KEYS[op]))}",
        )
    req_component_id = args.get("component_id")
    if req_component_id is not None and (not isinstance(req_component_id, str) or not req_component_id.strip()):
        return _refuse(call.call_id, "invalid_arguments", "component_id must be a non-empty string")

    try:
        with open_sqlite_connection(read_only=True) as connection:
            version_target = _resolve_active_version(connection, workspace_id)
            if version_target is None:
                return _refuse(call.call_id, "design_version_not_found", "No active design version was found.")
            project_id, version_id = version_target
            component_id, component_revision, comp_err = _resolve_component(
                connection,
                project_id,
                version_id,
                req_component_id.strip() if isinstance(req_component_id, str) else None,
            )
            if comp_err is not None or component_id is None or component_revision is None:
                return _refuse(
                    call.call_id,
                    comp_err or "component_not_found",
                    "Multiple components exist; pass component_id."
                    if comp_err == "ambiguous_component"
                    else "Component was not found in the active design version.",
                )

        if op == "set_setup":
            raw_settings = args.get("settings")
            if raw_settings is not None and not isinstance(raw_settings, dict):
                return _refuse(call.call_id, "invalid_arguments", "settings must be an object")
            raw_mesh_run_id = args.get("mesh_run_id")
            if raw_mesh_run_id is not None and (not isinstance(raw_mesh_run_id, str) or not raw_mesh_run_id.strip()):
                return _refuse(call.call_id, "invalid_arguments", "mesh_run_id must be a non-empty string")
            if raw_settings is None and raw_mesh_run_id is None:
                return _refuse(call.call_id, "invalid_arguments", "set_setup requires settings or mesh_run_id")

            existing = get_component_generic_cfd_setup(project_id, version_id, component_id)
            target_mesh_run_id = (
                raw_mesh_run_id.strip()
                if isinstance(raw_mesh_run_id, str)
                else (str(existing["mesh_run_id"]) if existing is not None else None)
            )
            if not target_mesh_run_id:
                return _refuse(
                    call.call_id,
                    "mesh_run_missing",
                    "mesh_run_id is required when no generic CFD setup is saved yet",
                )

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
            started = start_component_generic_cfd_run(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                **started,
            }, error

        if op == "set_postprocess_setup":
            raw_settings = args.get("settings")
            if not isinstance(raw_settings, dict):
                return _refuse(call.call_id, "invalid_arguments", "settings must be an object")
            existing_pp = get_component_generic_cfd_postprocess_setup(project_id, version_id, component_id)
            values, sources = _explicit_values_and_sources(existing_pp["settings"])
            for key, val in raw_settings.items():
                values[key] = val
                sources[key] = "chat"
            pp_payload = GenericCfdPostprocessSetupSet(
                settings=SourcedValues(values=values, sources=sources),
                expected_revision=component_revision,
                expected_active_version_id=version_id,
            )
            actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
            saved = record_generic_cfd_postprocess_setup(
                project_id,
                version_id,
                component_id,
                pp_payload,
                actor=actor,
                create_undo=True,
            )
            return {
                "project_id": project_id,
                "version_id": version_id,
                **saved,
            }, error

        if op == "repostprocess_run":
            req_run_id = args.get("run_id")
            if not isinstance(req_run_id, str) or not req_run_id.strip():
                return _refuse(call.call_id, "invalid_arguments", "repostprocess_run requires a non-empty run_id")
            raw_settings = args.get("settings")
            if raw_settings is not None and not isinstance(raw_settings, dict):
                return _refuse(call.call_id, "invalid_arguments", "settings must be an object")
            body = None
            if raw_settings is not None:
                existing_pp = get_component_generic_cfd_postprocess_setup(project_id, version_id, component_id)
                values, sources = _explicit_values_and_sources(existing_pp["settings"])
                for key, val in raw_settings.items():
                    values[key] = val
                    sources[key] = "chat"
                body = GenericCfdPostprocessRerunRequest(settings=SourcedValues(values=values, sources=sources))
            actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
            updated = perform_repostprocess_component_generic_cfd_run(
                project_id, version_id, component_id, req_run_id.strip(), body, actor=actor
            )
            return {
                "project_id": project_id,
                "version_id": version_id,
                **updated,
            }, error

        if op == "set_light_setup":
            raw_flow_run_id = args.get("flow_run_id")
            if raw_flow_run_id is not None and (not isinstance(raw_flow_run_id, str) or not raw_flow_run_id.strip()):
                return _refuse(call.call_id, "invalid_arguments", "flow_run_id must be a non-empty string")
            existing = get_component_light_history_setup(project_id, version_id, component_id)
            target_flow_run_id = (
                raw_flow_run_id.strip()
                if isinstance(raw_flow_run_id, str)
                else (str(existing["flow_run_id"]) if existing is not None else None)
            )
            if not target_flow_run_id:
                return _refuse(
                    call.call_id,
                    "flow_run_missing",
                    "flow_run_id is required when no light history setup is saved yet",
                )

            raw_tracks = args.get("tracks")
            raw_light = args.get("light")
            raw_exposure = args.get("exposure")
            raw_limits = args.get("limits")
            raw_settings = args.get("settings")
            for key_name, obj in (
                ("tracks", raw_tracks),
                ("light", raw_light),
                ("exposure", raw_exposure),
                ("limits", raw_limits),
                ("settings", raw_settings),
            ):
                if obj is not None and not isinstance(obj, dict):
                    return _refuse(call.call_id, "invalid_arguments", f"{key_name} must be an object")
            if all(obj is None for obj in (raw_tracks, raw_light, raw_exposure, raw_limits, raw_settings)) and raw_flow_run_id is None:
                return _refuse(
                    call.call_id,
                    "invalid_arguments",
                    "set_light_setup requires flow_run_id or at least one setting group",
                )

            existing_settings = (existing or {}).get("settings") or {}
            t_vals, t_srcs = _explicit_values_and_sources(existing_settings.get("tracks") or {})
            l_vals, l_srcs = _explicit_values_and_sources(existing_settings.get("light") or {})
            e_vals, e_srcs = _explicit_values_and_sources(existing_settings.get("exposure") or {})
            lim_vals, lim_srcs = _explicit_values_and_sources(existing_settings.get("limits") or {})

            by_group = {"tracks": (t_vals, t_srcs), "light": (l_vals, l_srcs), "exposure": (e_vals, e_srcs)}
            for group_name, raw_group in (("tracks", raw_tracks), ("light", raw_light), ("exposure", raw_exposure)):
                if isinstance(raw_group, dict) and raw_group:
                    g_vals, g_srcs = by_group[group_name]
                    for key, val in raw_group.items():
                        g_vals[key] = val
                        g_srcs[key] = "chat"
            if isinstance(raw_limits, dict) and raw_limits:
                for key, val in raw_limits.items():
                    lim_vals[key] = val
                    lim_srcs[key] = "chat"
            if isinstance(raw_settings, dict) and raw_settings:
                for key, val in raw_settings.items():
                    spec = light_settings.EDITABLE_FIELDS.get(key)
                    group_name = spec.group if spec is not None else "tracks"
                    g_vals, g_srcs = by_group[group_name]
                    g_vals[key] = val
                    g_srcs[key] = "chat"

            light_payload = LightHistorySetupSet(
                flow_run_id=target_flow_run_id,
                tracks=SourcedValues(values=t_vals, sources=t_srcs),
                light=SourcedValues(values=l_vals, sources=l_srcs),
                exposure=SourcedValues(values=e_vals, sources=e_srcs),
                limits=SourcedValues(values=lim_vals, sources=lim_srcs),
                expected_revision=component_revision,
                expected_active_version_id=version_id,
            )
            actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
            saved = record_light_history_setup(
                project_id,
                version_id,
                component_id,
                light_payload,
                actor=actor,
                create_undo=True,
            )
            return {
                "project_id": project_id,
                "version_id": version_id,
                **saved,
            }, error

        if op == "start_light_run":
            started = start_component_light_history_run(project_id, version_id, component_id)
            return {
                "project_id": project_id,
                "version_id": version_id,
                **started,
            }, error

        if op == "stop_light_run":
            req_run_id = args.get("run_id")
            if not isinstance(req_run_id, str) or not req_run_id.strip():
                return _refuse(call.call_id, "invalid_arguments", "stop_light_run requires a non-empty run_id")
            stopped = stop_component_light_history_run(project_id, version_id, component_id, req_run_id.strip())
            return {
                "project_id": project_id,
                "version_id": version_id,
                **stopped,
            }, error

        if op == "rerun_light_threshold":
            req_run_id = args.get("run_id")
            if not isinstance(req_run_id, str) or not req_run_id.strip():
                return _refuse(call.call_id, "invalid_arguments", "rerun_light_threshold requires a non-empty run_id")
            raw_exp_arg = args.get("exposure")
            if raw_exp_arg is not None:
                if not isinstance(raw_exp_arg, dict) or set(raw_exp_arg) != {"dark_threshold_w_m2"}:
                    return _refuse(
                        call.call_id,
                        "invalid_arguments",
                        "exposure in rerun_light_threshold must be an object with only dark_threshold_w_m2",
                    )
            raw_set_arg = args.get("settings")
            if raw_set_arg is not None:
                if not isinstance(raw_set_arg, dict) or set(raw_set_arg) != {"dark_threshold_w_m2"}:
                    return _refuse(
                        call.call_id,
                        "invalid_arguments",
                        "settings in rerun_light_threshold must be an object with only dark_threshold_w_m2",
                    )
            candidates = [
                val
                for val in (
                    args.get("dark_threshold_w_m2"),
                    raw_exp_arg.get("dark_threshold_w_m2") if raw_exp_arg is not None else None,
                    raw_set_arg.get("dark_threshold_w_m2") if raw_set_arg is not None else None,
                )
                if val is not None
            ]
            if len(candidates) > 1 and any(
                type(val) is not type(candidates[0]) or val != candidates[0] for val in candidates[1:]
            ):
                return _refuse(
                    call.call_id,
                    "invalid_arguments",
                    "conflicting dark_threshold_w_m2 values provided",
                )
            threshold: Any = candidates[0] if candidates else None
            actor = f"agent:local:{ai_job_id}" if isinstance(ai_job_id, str) and ai_job_id.strip() else "agent:local:hermes"
            rerun = perform_light_history_threshold_rerun(
                project_id,
                version_id,
                component_id,
                req_run_id.strip(),
                LightThresholdRerunRequest(dark_threshold_w_m2=threshold, source="chat"),
                actor=actor,
                create_undo=threshold is not None,
            )
            return {
                "project_id": project_id,
                "version_id": version_id,
                **_compact_light_run(rerun, include_samples=False),
            }, error

        # op == "stop_run"
        req_run_id = args.get("run_id")
        if not isinstance(req_run_id, str) or not req_run_id.strip():
            return _refuse(call.call_id, "invalid_arguments", "stop_run requires a non-empty run_id")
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
