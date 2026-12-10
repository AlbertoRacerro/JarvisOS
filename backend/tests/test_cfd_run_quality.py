"""Spec 394: the per-run reliability label is derived on read from the run record and its contract."""

from __future__ import annotations

import json

import pytest

from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.contract import contract_digest
from app.modules.bluecad.cfd_pipe.run_quality import run_quality
from tests.cfd_run_fixtures import run_dir, write_run
from tests.test_216_reduced_model import turbulent

CONTRACT = turbulent(1e4)


def _record(**fields):
    base = {"state": "finished", "mesh_status": "accepted", "residual_converged": True, "iterations": 400,
            "measurement": {"status": "measured", "reason": None}, "contract_digest": contract_digest(CONTRACT),
            "geometry_digest": CONTRACT.domain.geometry_digest}
    return {**base, **fields}


def _status(quality, check_id):
    return next(c["status"] for c in quality["checks"] if c["id"] == check_id)


def test_unconverged_finished_run_is_not_usable_and_names_the_target():
    quality = run_quality(_record(residual_converged=False, iterations=300), CONTRACT)
    solver = CONTRACT.solver
    assert quality["label"] == "not_usable"
    assert quality["reasons"][0] == (f"residual target {solver.residual_target:g} not met after 300 of "
                                     f"{solver.max_iterations} iterations")
    assert _status(quality, "residual_convergence") == "fail"


def test_converged_measured_run_is_usable_with_the_mesh_independence_warning():
    quality = run_quality(_record(), CONTRACT)
    assert quality["label"] == "usable_with_warnings"
    assert quality["reasons"] == ["no mesh-independence study recorded for this run; a published reduced model runs one"]
    assert [c["id"] for c in quality["checks"]] == ["run_state", "mesh_check", "residual_convergence", "measurement",
                                                    "mesh_independence", "coverage"]
    assert quality["coverage"]["state"] == "known"


@pytest.mark.parametrize("state", ["failed", "stopped", "interrupted"])
def test_settled_non_finished_runs_are_not_usable(state):
    assert run_quality(_record(state=state), CONTRACT)["label"] == "not_usable"


@pytest.mark.parametrize("state", ["queued", "running", "stopping"])
def test_active_runs_are_unchecked(state):
    quality = run_quality({"state": state}, CONTRACT)
    assert quality["label"] == "unchecked"
    assert _status(quality, "run_state") == "not_evaluated"


def test_finished_record_without_residual_field_is_unchecked():
    record = _record()
    del record["residual_converged"]
    assert run_quality(record, CONTRACT)["label"] == "unchecked"


def test_refused_mesh_and_unmeasured_runs_fail_with_their_reasons():
    quality = run_quality(_record(mesh_status="refused", mesh_reason="skewness too high",
                                  measurement={"status": "unmeasured", "reason": "no probes"}), CONTRACT)
    assert quality["label"] == "not_usable"
    assert quality["reasons"][:2] == ["mesh refused: skewness too high", "not measured: no probes"]


def test_unreadable_contract_still_gets_a_label_and_says_so():
    quality = run_quality(_record(residual_converged=False), None)
    assert quality["label"] == "not_usable"
    assert "contract is unreadable" in quality["reasons"][0]
    # Converged residuals never make an unreadable contract usable: physical coverage is unknown (spec 470).
    converged = run_quality(_record(), None)
    assert converged["label"] == "unchecked"
    assert converged["coverage"]["state"] == "unknown"
    assert _status(converged, "residual_convergence") == "pass" and _status(converged, "coverage") == "not_evaluated"


def test_malformed_record_never_raises_and_reasons_are_short():
    quality = run_quality({"state": 7, "mesh_status": [], "residual_converged": "yes", "measurement": "x",
                           "iterations": "many"}, None)
    assert quality["label"] == "not_usable"
    assert all(len(reason) <= 200 for reason in quality["reasons"])
    assert run_quality({"state": "finished", "mesh_reason": "x" * 500, "mesh_status": "refused"}, CONTRACT)["reasons"][0] \
        .__len__() <= 200


def test_reads_attach_quality_without_touching_run_json():
    run_id = write_run("ws-394", "comp-1", CONTRACT, converged=False)
    unreadable = write_run("ws-394", "comp-1", CONTRACT)
    (run_dir("ws-394", "comp-1", unreadable) / "contract.json").write_text("{", encoding="utf-8")
    files = {rid: run_dir("ws-394", "comp-1", rid) / "run.json" for rid in (run_id, unreadable)}
    before = {rid: path.read_bytes() for rid, path in files.items()}

    single = case_runs.read_run("ws-394", "comp-1", run_id)
    listed = {row["run_id"]: row for row in case_runs.list_runs("ws-394", "comp-1")}

    assert single["quality"]["label"] == "not_usable" and "residual target" in single["quality"]["reasons"][0]
    assert listed[run_id]["quality"] == single["quality"]
    assert listed[unreadable]["quality"]["checks"][-1] == {
        "id": "coverage", "status": "not_evaluated",
        "detail": "physical coverage unknown: the saved contract is not valid JSON"}
    assert listed[unreadable]["quality"]["label"] == "unchecked"
    assert {rid: path.read_bytes() for rid, path in files.items()} == before
    assert "quality" not in json.loads(files[run_id].read_text(encoding="utf-8"))
