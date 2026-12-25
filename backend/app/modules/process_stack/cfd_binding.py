"""CFD observable to Process parameter binding (spec 505).

The binding lives on the Process unit (``unit["cfd_bindings"][param_key]``), is written only here and its
currency is recomputed on every read and solve, never stored. A new observable is one ``OBSERVABLES`` row;
the record shape does not change.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_generic_flow_observables
from app.modules.engineering.refs import Quantity
from app.modules.process_stack import draft
from app.modules.process_stack._common import EvaluationRefusal, magnitude
from app.modules.process_stack.draft_models import (
    QUANTITY_UNITS,
    UNIT_REGISTRY,
    BindCfdRequest,
    RemoveCfdBinding,
    SetCfdBinding,
)

SCHEMA_VERSION = "cfd_observable_binding_v1"
# No code records a public-case result per setup yet, so the label is a constant and never "validated".
LABEL = "unvalidated"
MASS_IMBALANCE_LIMIT = 0.01
OPERATING_POINT_THRESHOLD = 0.10


@dataclass(frozen=True)
class Observable:
    key: str
    kind: str  # quantity kind of the target parameter
    unit: str  # declared here: the run record carries no unit
    producer: Callable[..., Any]
    discriminator: tuple[str, str]  # (run observable field, required value)
    solver_modes: tuple[str, ...]
    error_prefix: str
    targets: dict[tuple[str, str], str]  # (unit type, parameter) -> unit mode that uses it


OBSERVABLES: dict[str, Observable] = {
    "pressure_drop_pa": Observable(
        key="pressure_drop_pa", kind="pressure_difference", unit="Pa", producer=parse_generic_flow_observables,
        discriminator=("pressure_drop_kind", "static_delta_p"), solver_modes=("simpleFoam",),
        error_prefix="pressure_drop:", targets={("Valve", "pressure_drop"): "pressure_drop"},
    ),
}

MESSAGES = {
    "CFD_BINDING_DIGEST_INVALID": "The stored CFD binding fails its digest check; unbind and bind again.",
    "CFD_BINDING_RUN_CHANGED": "The linked CFD run is missing, not finished or no longer matches the binding.",
    "CFD_BINDING_STALE": "The CFD component changed after the linked run; rerun and rebind.",
    "CFD_BINDING_VERSION_MISMATCH": "The binding belongs to another Design version; rebind in this one.",
    "CFD_BINDING_NO_DESIGN_VERSION": "This Process draft has no Design project version.",
    "CFD_BINDING_INACTIVE_MODE": "The unit mode no longer uses the linked parameter.",
}


def _sha(value: Any) -> str:
    return hashlib.sha256(draft.canonical(value).encode()).hexdigest()


def _refuse(code: str, message: str, status: int = 422, **detail: Any) -> draft.DraftError:
    return draft.DraftError(code, message, status, **detail)


def _finite(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def design_scope(workspace_id: str | None) -> tuple[str, str] | None:
    """(project_id, version_id) of the Design version whose data workspace holds the draft."""
    if workspace_id is None:
        return None
    with open_sqlite_connection() as connection:
        row = connection.execute("SELECT id, project_id FROM design_project_versions WHERE data_workspace_id = ?",
                                 (workspace_id,)).fetchone()
    return (row["project_id"], row["id"]) if row else None


def _version_exists(project_id: str, version_id: str) -> bool:
    with open_sqlite_connection() as connection:
        return connection.execute("SELECT 1 FROM design_project_versions WHERE id = ? AND project_id = ?",
                                  (version_id, project_id)).fetchone() is not None


def _run_currency(project_id: str, version_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    from app.modules.workspaces.design_generic_cfd import generic_run_currency

    current = generic_run_currency(project_id, version_id, component_id, run_id)
    return current if current["run"] is None or _readable(current["run"]) else {**current, "run": None}


def _readable(run: dict[str, Any]) -> bool:
    """A run file with the wrong shape counts as missing: a draft must open whatever its CFD files contain."""
    coverage = run.get("coverage") or {}
    settings = run.get("settings") or {}
    if not all(isinstance(item, dict) for item in (run.get("observables") or {}, settings, coverage)):
        return False
    entries = coverage.get("entries") or []
    return (isinstance(settings.get("values") or {}, dict) and isinstance(run.get("observable_errors") or [], list)
            and isinstance(entries, list)
            and all(isinstance(entry, dict) and isinstance(entry.get("affected_outputs", []), list) for entry in entries))


def _runs(workspace_id: str, component_id: str) -> list[dict[str, Any]]:
    return [run for run in case_runs.list_generic_flow_runs(workspace_id, component_id) if _readable(run)]


# ---------------------------------------------------------------- the run side


def _gates(run: dict[str, Any], row: Observable) -> list[tuple[str, str, Any, bool, str]]:
    """(refusal code, gate, recorded value, passed, message) in refusal order; missing data never passes."""
    observables = run.get("observables") or {}
    value = observables.get(row.key)
    field, wanted = row.discriminator
    errors = [item for item in run.get("observable_errors") or [] if str(item).startswith(row.error_prefix)]
    imbalance = observables.get("mass_imbalance_rel")
    coverage = run.get("coverage")
    covered = isinstance(coverage, dict) and isinstance(coverage.get("entries"), list)
    return [
        ("CFD_BINDING_RUN_NOT_FINISHED", "run_state", run.get("state"), run.get("state") == "finished",
         "The CFD run is not finished."),
        ("CFD_BINDING_RUN_NOT_FINISHED", "execution_status", run.get("status"), run.get("status") == "finished",
         "The CFD execution is not finished."),
        ("CFD_BINDING_SOLVER_MODE_UNSUPPORTED", "solver_mode", run.get("solver_mode"),
         run.get("solver_mode") in row.solver_modes, f"Only {', '.join(row.solver_modes)} runs can be linked."),
        ("CFD_BINDING_PRESSURE_KIND_MISMATCH", field, observables.get(field), observables.get(field) == wanted,
         f"The observable is not {wanted}."),
        ("CFD_BINDING_RESIDUALS_NOT_CONVERGED", "residual_converged", run.get("residual_converged"),
         run.get("residual_converged") is True, "The CFD residuals did not converge."),
        ("CFD_BINDING_OBSERVABLE_MISSING", "observable_present", value, value is not None,
         f"The run has no {row.key}."),
        ("CFD_BINDING_OBSERVABLE_NONFINITE", "observable_finite", value, _finite(value), f"{row.key} is not finite."),
        ("CFD_BINDING_OBSERVABLE_ERROR", "observable_errors", errors, not errors,
         f"The run recorded an error for {row.key}: {'; '.join(map(str, errors))}"),
        ("CFD_BINDING_MASS_IMBALANCE", "mass_imbalance_rel", imbalance,
         _finite(imbalance) and 0.0 <= float(imbalance or 0.0) <= MASS_IMBALANCE_LIMIT,
         f"Mass imbalance is missing or above {MASS_IMBALANCE_LIMIT:g}."),
        ("CFD_BINDING_COVERAGE_MISSING", "coverage_present", covered, covered, "The run has no coverage manifest."),
        ("CFD_BINDING_NEGATIVE_VALUE", "non_negative", value, _finite(value) and float(value or 0.0) >= 0.0,
         f"{row.key} is negative; it is not flipped."),
    ]


def _refusal(run: dict[str, Any], row: Observable) -> tuple[str, str] | None:
    return next(((code, message) for code, _gate, _value, passed, message in _gates(run, row) if not passed), None)


def _capture(run: dict[str, Any], row: Observable) -> dict[str, Any]:
    """Every binding field taken from the run record; comparing them again detects a changed run."""
    observables = run.get("observables") or {}
    settings = run.get("settings") or {}
    values = settings.get("values") or {}
    coverage = run.get("coverage") or {}
    value = observables.get(row.key)
    spec, rho = values.get("inlet_spec"), values.get("rho_ref")
    mass = observables.get("mass_flow_in_kg_s")
    mass = mass if _finite(mass) else None
    declared = "volumetric_flow_rate_m3_s" if spec == "volumetric_flow_rate" else "inlet_velocity_m_s"
    flow = None
    if mass is not None and _finite(rho) and float(rho or 0.0) > 0:
        flow = mass / float(rho or 1.0)
    elif spec == "volumetric_flow_rate":
        flow = values.get("volumetric_flow_rate_m3_s")
    return {
        "value_si": float(value) if _finite(value) else None,  # type: ignore[arg-type]
        "mesh_run_id": run.get("mesh_run_id"),
        "candidate_digest": run.get("candidate_digest"),
        "mesh_setup_digest": run.get("mesh_setup_digest"),
        "setup_digest": run.get("setup_digest"),
        "solver_mode": run.get("solver_mode"),
        "tool_versions": run.get("tool_versions"),
        "final_time": run.get("final_time"),
        "settings": {"values": values, "sources": settings.get("sources") or {}},
        "inlet": {"inlet_spec": spec, declared: values.get(declared), "mass_flow_in_kg_s": mass,
                  "volumetric_flow_m3_s": flow},
        "rho_ref": rho,
        "nu": values.get("nu"),
        "gates": [{"gate": gate, "value": gate_value, "passed": passed}
                  for _code, gate, gate_value, passed, _message in _gates(run, row)],
        "skipped_effects": [entry for entry in coverage.get("entries") or []
                            if entry.get("status") == "skipped" and row.key in entry.get("affected_outputs", [])],
        "coverage_sha256": _sha(coverage),
        "events": {"count": run.get("events"), "truncated": run.get("events_truncated")},
    }


# ---------------------------------------------------------------- currency


@dataclass(frozen=True)
class Currency:
    reasons: list[str]  # refusal codes, highest precedence first
    stale_reasons: list[str]
    run: dict[str, Any] | None


def bindings(document: dict[str, Any]) -> list[tuple[dict[str, Any], str, dict[str, Any]]]:
    return [(unit, key, binding)
            for _id, unit in sorted(document["objects"].items()) if unit["kind"] == "unit"
            for key, binding in sorted((unit.get("cfd_bindings") or {}).items())]


def _intact(binding: dict[str, Any], unit: dict[str, Any], param_key: str) -> bool:
    body = {key: value for key, value in binding.items() if key != "binding_digest"}
    stored = (unit.get("params") or {}).get(param_key) or {}
    return (binding.get("binding_digest") == _sha(body) and binding.get("observable") in OBSERVABLES
            and binding.get("unit_id") == unit["id"] and binding.get("param_key") == param_key
            and stored.get("si") == binding.get("value_si")
            and (stored.get("source") or {}).get("ref_id") == binding.get("binding_id"))


def check(binding: dict[str, Any], unit: dict[str, Any], param_key: str, workspace_id: str | None) -> Currency:
    if not _intact(binding, unit, param_key):
        return Currency(["CFD_BINDING_DIGEST_INVALID"], [], None)  # tampered fields are not worth comparing
    bound = (binding["project_id"], binding["version_id"])
    scope = design_scope(workspace_id)
    if workspace_id is None:
        return Currency(["CFD_BINDING_NO_DESIGN_VERSION"], [], None)
    # A deleted bound version also leaves no derivable scope: that one goes to the resolver (source_missing).
    if scope != bound and (scope is not None or _version_exists(*bound)):
        code = "CFD_BINDING_VERSION_MISMATCH" if scope else "CFD_BINDING_NO_DESIGN_VERSION"
        return Currency([code], [], None)  # the resolver would only describe the other version
    row = OBSERVABLES[binding["observable"]]
    current = _run_currency(*bound, binding["component_id"], binding["run_id"])
    run = current["run"]
    reasons: list[str] = []
    if run is None or run.get("state") != "finished" or any(
            binding.get(key) != value for key, value in _capture(run, row).items()):
        reasons.append("CFD_BINDING_RUN_CHANGED")
    stale = list(current["stale_reasons"])
    if stale and run is not None:
        reasons.append("CFD_BINDING_STALE")
    if unit.get("mode") != row.targets.get((unit["type"], param_key)):
        reasons.append("CFD_BINDING_INACTIVE_MODE")
    return Currency(reasons, stale, run)


def currency(document: dict[str, Any], workspace_id: str | None) -> list[dict[str, Any]]:
    """What every fingerprint hashes; empty for a document without bindings."""
    rows = []
    for unit, key, binding in bindings(document):
        state = check(binding, unit, key, workspace_id)
        rows.append({"unit_id": unit["id"], "param_key": key, "binding_digest": binding.get("binding_digest"),
                     "reasons": state.reasons, "stale_reasons": state.stale_reasons})
    return rows


def not_current(document: dict[str, Any], workspace_id: str | None) -> list[dict[str, Any]]:
    return [row for row in currency(document, workspace_id) if row["reasons"]]


def _message(code: str, stale_reasons: list[str]) -> str:
    detail = f" ({', '.join(stale_reasons)})" if code == "CFD_BINDING_STALE" else ""
    return MESSAGES[code] + detail


def refuse_non_current(document: dict[str, Any], workspace_id: str) -> None:
    """The solve gate: raise before a model with a stale or inactive linked value is evaluated."""
    rows = not_current(document, workspace_id)
    if not rows:
        return
    order = list(MESSAGES)
    first = min(rows, key=lambda row: order.index(row["reasons"][0]))
    code = first["reasons"][0]
    raise _refuse(code, _message(code, first["stale_reasons"]), 409, unit_id=first["unit_id"],
                  field=first["param_key"], reasons=first["reasons"], stale_reasons=first["stale_reasons"])


# ---------------------------------------------------------------- read views


def _inlet_flow(document: dict[str, Any], unit: dict[str, Any], run: dict[str, Any] | None) -> float | None:
    """The unit inlet volumetric flow DWSIM reported on a current run, else unknown (never derived)."""
    if run is None:
        return None
    for stream in document["objects"].values():
        if (stream["kind"] == "stream" and stream["type"] != "EnergyStream"
                and (stream.get("target") or {}).get("unit") == unit["id"]):
            result = (run.get("streams") or {}).get(stream["tag"]) or {}
            reported = (result.get("display") or {}).get("volumetric_flow")
            if not reported:
                return None
            try:
                return magnitude(Quantity(value=reported["value"], unit=reported["unit"]), "m**3/s")
            except (EvaluationRefusal, ValueError):
                return None
    return None


def _operating_point(binding: dict[str, Any], document: dict[str, Any], unit: dict[str, Any],
                     solved: dict[str, Any] | None) -> dict[str, Any]:
    cfd = (binding.get("inlet") or {}).get("volumetric_flow_m3_s")
    process = _inlet_flow(document, unit, solved)
    status = "not_checked"
    if _finite(cfd) and cfd and process is not None:
        status = "mismatch" if abs(process - cfd) / abs(cfd) > OPERATING_POINT_THRESHOLD else "within_range"
    return {"status": status, "cfd_volumetric_flow_m3_s": cfd, "process_volumetric_flow_m3_s": process}


def _newer_run(binding: dict[str, Any], workspace_id: str, bound: dict[str, Any] | None) -> dict[str, Any] | None:
    row = OBSERVABLES[binding["observable"]]
    since = str((bound or {}).get("queued_at") or binding["created_at"])
    for run in _runs(workspace_id, binding["component_id"]):
        if (run["run_id"] != binding["run_id"] and str(run.get("queued_at") or "") > since
                and _refusal(run, row) is None
                and not _run_currency(binding["project_id"], binding["version_id"], binding["component_id"],
                                      run["run_id"])["stale_reasons"]):
            return {"run_id": run["run_id"], "queued_at": run.get("queued_at"),
                    "value_si": float(run["observables"][row.key]), "unit": row.unit, "proposal": "rebind"}
    return None


def _links(binding: dict[str, Any]) -> dict[str, str]:
    run = (f"/workspaces/{binding.get('project_id')}/design-versions/{binding.get('version_id')}/components/"
           f"{binding.get('component_id')}/generic-cfd-runs/{binding.get('run_id')}")
    return {"run": run, "events": f"{run}/events"}


def views(document: dict[str, Any], workspace_id: str, solved: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Provenance of each bound parameter with its read-time status; ``solved`` is a current run, if any."""
    rows = []
    for unit, key, binding in bindings(document):
        state = check(binding, unit, key, workspace_id)
        inactive = {"CFD_BINDING_INACTIVE_MODE", "CFD_BINDING_VERSION_MISMATCH", "CFD_BINDING_NO_DESIGN_VERSION"}
        status = "current" if not state.reasons else "inactive" if set(state.reasons) <= inactive else "stale"
        source_resolved = not {"CFD_BINDING_DIGEST_INVALID", "CFD_BINDING_VERSION_MISMATCH",
                               "CFD_BINDING_NO_DESIGN_VERSION"} & set(state.reasons)
        rows.append({
            **binding,
            "unit_id": unit["id"], "unit_tag": unit["tag"], "param_key": key, "label": LABEL, "status": status,
            "reasons": [{"code": code, "message": _message(code, state.stale_reasons)} for code in state.reasons],
            "stale_reasons": state.stale_reasons,
            "operating_point": _operating_point(binding, document, unit, None if state.reasons else solved),
            "links": _links(binding),
            "run": None if state.run is None else {name: state.run.get(name) for name in
                                                   ("state", "queued_at", "finished_at", "coverage",
                                                    "observable_errors")},
            "newer_run": _newer_run(binding, workspace_id, state.run) if source_resolved else None,
        })
    return rows


def findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for row in rows:
        def add(severity: str, code: str, message: str, row: dict[str, Any] = row) -> None:
            result.append({"severity": severity, "code": code, "object": row["unit_tag"], "field": row["param_key"],
                           "message": message, "source": "jarvis"})

        if row["reasons"]:
            add("blocker", row["reasons"][0]["code"], row["reasons"][0]["message"])
        point = row["operating_point"]
        if point["status"] == "mismatch":
            add("warning", "CFD_BINDING_OPERATING_POINT_MISMATCH",
                f"Process inlet flow {point['process_volumetric_flow_m3_s']:.4g} m3/s differs from the CFD flow "
                f"{point['cfd_volumetric_flow_m3_s']:.4g} m3/s by more than 10%.")
    return result


# ---------------------------------------------------------------- user actions


def eligible_runs(workspace_id: str, draft_id: str, observable: str = "pressure_drop_pa") -> list[dict[str, Any]]:
    """Every generic flow run of every component of the draft's Design version, with why it can or cannot bind."""
    draft.draft_dir(workspace_id, draft_id)
    row = OBSERVABLES.get(observable)
    if row is None:
        raise _refuse("CFD_BINDING_TARGET_UNSUPPORTED", f"{observable!r} cannot be linked.")
    scope = design_scope(workspace_id)
    if scope is None:
        raise _refuse("CFD_BINDING_NO_DESIGN_VERSION", MESSAGES["CFD_BINDING_NO_DESIGN_VERSION"])
    with open_sqlite_connection() as connection:
        components = connection.execute(
            "SELECT id, name FROM design_components WHERE project_id = ? AND version_id = ? ORDER BY name, id",
            scope).fetchall()
    result = []
    for component in components:
        for run in _runs(workspace_id, component["id"]):
            refusal = _refusal(run, row)
            stale: list[str] = []
            if refusal is None:
                stale = _run_currency(*scope, component["id"], run["run_id"])["stale_reasons"]
                if stale:
                    refusal = ("CFD_BINDING_STALE", _message("CFD_BINDING_STALE", stale))
            value = (run.get("observables") or {}).get(row.key)
            result.append({
                "component_id": component["id"], "component_name": component["name"], "run_id": run["run_id"],
                "queued_at": run.get("queued_at"), "finished_at": run.get("finished_at"), "state": run.get("state"),
                "solver_mode": run.get("solver_mode"), "value_si": value if _finite(value) else None,
                "unit": row.unit, "label": LABEL, "eligible": refusal is None,
                "refusal": None if refusal is None else
                {"code": refusal[0], "message": refusal[1], "stale_reasons": stale},
            })
    return result


def _record(workspace_id: str, document: dict[str, Any], request: BindCfdRequest) -> dict[str, Any]:
    unit = draft._object(document, request.unit_id, "unit")
    row = OBSERVABLES.get(request.observable)
    mode = row.targets.get((unit["type"], request.param_key)) if row else None
    if row is None or mode is None:
        raise _refuse("CFD_BINDING_TARGET_UNSUPPORTED",
                      f"{request.observable} cannot be linked to {unit['type']}.{request.param_key}.")
    param = next(item for item in UNIT_REGISTRY[unit["type"]].params if item.key == request.param_key)
    si_unit = QUANTITY_UNITS[param.kind][0]
    if row.unit != si_unit:
        raise _refuse("CFD_BINDING_UNIT_MISMATCH",
                      f"{row.key} is in {row.unit!r} but {param.label} is stored in {si_unit!r}; nothing is converted.")
    if unit.get("mode") != mode:
        raise _refuse("CFD_BINDING_VALVE_MODE_REQUIRED", f"Set {unit['tag']} to mode {mode!r} before linking.")
    scope = design_scope(workspace_id)
    if scope is None:
        raise _refuse("CFD_BINDING_NO_DESIGN_VERSION", MESSAGES["CFD_BINDING_NO_DESIGN_VERSION"])
    project_id, version_id = scope
    if request.project_id not in {None, project_id} or request.version_id not in {None, version_id}:
        raise _refuse("CFD_BINDING_IDENTITY_MISMATCH",
                      "The project or Design version differs from the one that owns this draft.", 409)
    current = _run_currency(project_id, version_id, request.component_id, request.run_id)
    run = current["run"]
    if run is None:
        raise _refuse("CFD_BINDING_SOURCE_NOT_FOUND", "The CFD run, component or Design version was not found.", 404)
    refusal = _refusal(run, row)
    if refusal is not None:
        raise _refuse(*refusal)
    if current["stale_reasons"]:
        raise _refuse("CFD_BINDING_STALE", _message("CFD_BINDING_STALE", current["stale_reasons"]), 409,
                      stale_reasons=current["stale_reasons"])
    previous = (unit.get("cfd_bindings") or {}).get(request.param_key)
    body = {
        "schema_version": SCHEMA_VERSION,
        "binding_id": _sha([request.component_id, request.run_id, unit["id"], request.param_key]),
        "unit_id": unit["id"], "param_key": request.param_key,
        "observable": row.key, "observable_kind": row.discriminator[1], "unit": row.unit,
        "project_id": project_id, "version_id": version_id,
        "component_id": request.component_id, "run_id": request.run_id,
        **_capture(run, row),
        "created_by": "user", "created_at": draft._now(),
        "supersedes": previous["binding_digest"] if previous else None,
    }
    return {**body, "binding_digest": _sha(body)}


def bind(workspace_id: str, draft_id: str, request: BindCfdRequest) -> dict[str, Any]:
    directory = draft.draft_dir(workspace_id, draft_id)
    revision = draft._head(directory)["revision"]
    if request.expected_revision != revision:
        raise _refuse("revision_conflict", "Expected revision is stale", 409, current_revision=revision)
    document = draft.load_revision(directory, revision)["document"]
    record = _record(workspace_id, document, request)
    # ``patch`` re-checks the revision under the draft lock, so the validated document is the one written.
    return draft.patch(workspace_id, draft_id, revision, [SetCfdBinding(
        op="set_cfd_binding", unit=request.unit_id, param_key=request.param_key, binding=record)])


def unbind(workspace_id: str, draft_id: str, unit_id: str, param_key: str, expected_revision: str) -> dict[str, Any]:
    return draft.patch(workspace_id, draft_id, expected_revision, [
        RemoveCfdBinding(op="remove_cfd_binding", unit=unit_id, param_key=param_key)])
