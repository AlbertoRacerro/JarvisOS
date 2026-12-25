"""Per-run reliability label of a CFD case run, derived on read from its own record and contract (spec 394).

Pure and deterministic: nothing is stored, and a malformed record yields ``not_evaluated`` or ``fail`` checks with a
plain reason, never an exception. The label vocabulary is the shared evaluator ``Verdict``.

Spec 470: the result also carries a ``coverage`` manifest (``run_coverage``): the narrow study the saved contract
declares and what it does not cover. It is separate from numerical convergence, but a coverage that is unknown or out
of range keeps the label from ever being ``usable`` or ``usable_with_warnings``, whatever the residuals did.
"""

from __future__ import annotations

from typing import Any

from app.modules.bluecad.cfd_pipe.contract import PipeStudyContract
from app.modules.bluecad.cfd_pipe.run_coverage import coverage_manifest
from app.modules.engineering.evaluator_contracts import Verdict

ACTIVE_STATES = {"queued", "running", "stopping"}
REASON_LIMIT = 200
REQUIRED = ("run_state", "mesh_check", "residual_convergence", "measurement", "coverage")


def _text(value: Any, fallback: str) -> str:
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else fallback


def _check(check_id: str, status: str, detail: str) -> dict[str, str]:
    return {"id": check_id, "status": status, "detail": detail[:REASON_LIMIT]}


def _run_state(record: dict[str, Any]) -> dict[str, str]:
    state = record.get("state")
    if state == "finished":
        return _check("run_state", "pass", "the run finished")
    if state in ACTIVE_STATES:
        return _check("run_state", "not_evaluated", f"the run is {state}")
    return _check("run_state", "fail", f"the run is {_text(state, 'in an unknown state')}; it did not finish")


def _mesh_check(record: dict[str, Any]) -> dict[str, str]:
    status = record.get("mesh_status")
    if status == "accepted":
        return _check("mesh_check", "pass", "the mesh passed the mesh check")
    if status == "refused":
        return _check("mesh_check", "fail", f"mesh refused: {_text(record.get('mesh_reason'), 'no reason recorded')}")
    return _check("mesh_check", "not_evaluated", "no mesh check result is recorded for this run")


def _residual(record: dict[str, Any], contract: PipeStudyContract | None) -> dict[str, str]:
    if record.get("solver_mode") == "twoPhaseEulerFoam":
        return _check("residual_convergence", "not_applicable",
                      "transient run: judged by its completion, alpha-bound and conservation checks, not by residuals")
    converged = record.get("residual_converged")
    if not isinstance(converged, bool):
        return _check("residual_convergence", "not_evaluated", "no residual convergence result is recorded for this run")
    if converged:
        return _check("residual_convergence", "pass", "the residual target was met")
    if record.get("state") != "finished":
        return _check("residual_convergence", "not_evaluated", "the run did not finish; convergence was not judged")
    if contract is None:
        return _check("residual_convergence", "fail",
                      "the residual target was not met; the run contract is unreadable, so the target is unknown")
    iterations = record.get("iterations")
    done = iterations if isinstance(iterations, int) and not isinstance(iterations, bool) else "an unrecorded number of"
    solver = contract.solver
    return _check("residual_convergence", "fail",
                  f"residual target {solver.residual_target:g} not met after {done} of {solver.max_iterations} iterations")


def _measurement(record: dict[str, Any]) -> dict[str, str]:
    measurement = record.get("measurement")
    if isinstance(measurement, dict) and measurement.get("status") == "measured":
        return _check("measurement", "pass", "the run was measured")
    if record.get("state") in ACTIVE_STATES:
        return _check("measurement", "not_evaluated", "the run is not finished; nothing is measured yet")
    reason = measurement.get("reason") if isinstance(measurement, dict) else None
    return _check("measurement", "fail", f"not measured: {_text(reason, 'no reason recorded')}")


def _coverage_check(coverage: dict[str, Any]) -> dict[str, str]:
    if coverage["state"] == "known":
        return _check("coverage", "pass", "physical coverage: the saved contract declares a narrow smooth-tube study; "
                      "other bodies and unmodelled effects are listed in the coverage manifest")
    detail = f"physical coverage unknown: {coverage['reason']}"
    out_of_range = any(entry["status"] == "out_of_range" for entry in coverage["entries"])
    return _check("coverage", "fail" if out_of_range else "not_evaluated", detail)


def run_quality(record: dict[str, Any], contract: PipeStudyContract | None,
                contract_failure: dict[str, str] | None = None) -> dict[str, Any]:
    """``contract_failure`` is ``run_coverage.contract_failure`` of the read error when ``contract`` is ``None``."""
    coverage = coverage_manifest(record, contract, contract_failure)
    checks = [_run_state(record), _mesh_check(record), _residual(record, contract), _measurement(record),
              _check("mesh_independence", "not_evaluated",
                     "no mesh-independence study recorded for this run; a published reduced model runs one"),
              _coverage_check(coverage)]
    failed = [c for c in checks if c["status"] == "fail"]
    pending = [c for c in checks if c["status"] == "not_evaluated"]
    label: Verdict
    if failed:
        label = "not_usable"
    elif any(c["status"] == "not_evaluated" and c["id"] in REQUIRED for c in checks):
        label = "unchecked"
    elif any(c["id"] == "mesh_independence" for c in pending):
        label = "usable_with_warnings"
    else:
        label = "usable"
    return {"label": label, "reasons": [c["detail"] for c in failed + pending], "checks": checks, "coverage": coverage}
