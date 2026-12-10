"""Spec 470: the physical coverage manifest inside each CFD run's ``quality`` result."""

from __future__ import annotations

import json
import math

import pytest

from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.contract import contract_digest
from app.modules.bluecad.cfd_pipe.domain import FluidDomainError, derive_fluid_domain
from app.modules.bluecad.cfd_pipe.run_coverage import CATEGORIES, coverage_manifest
from app.modules.bluecad.cfd_pipe.run_quality import run_quality
from tests.cfd_run_fixtures import run_dir, write_run
from tests.test_216_reduced_model import NU, laminar, point, tube, turbulent

WS, COMP = "ws-470", "comp-1"


def _record(contract, **fields):
    base = {"state": "finished", "mesh_status": "accepted", "residual_converged": True, "iterations": 400,
            "measurement": {"status": "measured", "reason": None}, "contract_digest": contract_digest(contract),
            "geometry_digest": contract.domain.geometry_digest}
    return {**base, **fields}


def _entry(coverage, entry_id):
    return next(e for e in coverage["entries"] if e["id"] == entry_id)


def _check(quality, check_id):
    return next(c for c in quality["checks"] if c["id"] == check_id)


def test_verified_smooth_tube_run_declares_its_narrow_scope_and_every_category():
    contract = turbulent(1e4)
    quality = run_quality(_record(contract), contract)
    coverage = quality["coverage"]
    assert coverage["state"] == "known" and coverage["basis"] == "verified" and coverage["reason"] is None
    assert coverage["scope"]["domain"]["kind"] == "straight_smooth_tube_bore"
    assert coverage["scope"]["physics"] == {"phase": "single_phase", "time": "steady",
                                            "compressibility": "incompressible", "regime": "turbulent_rans",
                                            "turbulence_model": "kOmegaSST", "wall_treatment": "low_re_resolved"}
    assert {e["category"] for e in coverage["entries"]} == set(CATEGORIES)
    assert _check(quality, "coverage")["status"] == "pass"
    assert quality["label"] == "usable_with_warnings"


def test_unmodelled_effects_name_their_affected_outputs():
    coverage = coverage_manifest(_record(laminar(100)), laminar(100))
    skipped = [e for e in coverage["entries"] if e["category"] == "unmodelled_physics"]
    assert {e["id"] for e in skipped} >= {"unmodelled.heat_transfer", "unmodelled.internal_bodies",
                                          "unmodelled.multiphase_gas", "unmodelled.free_surface"}
    assert all(e["status"] == "skipped" and e["state"] == "known" and e["affected_outputs"] for e in skipped)
    assert "pressure_gradient" in _entry(coverage, "unmodelled.heat_transfer")["affected_outputs"]


def test_wider_component_is_unknown_not_none_even_when_the_run_is_verified():
    wider = _entry(coverage_manifest(_record(laminar(100)), laminar(100)), "wider_component")
    assert wider["state"] == "unknown" and wider["status"] == "missing"
    assert "not shown to be covered" in wider["detail"]


def test_extra_bodies_are_refused_at_admission_not_silently_dropped():
    spec = tube()
    spec["parts"] = spec["parts"] + [{**spec["parts"][0], "id": "insert"}]
    with pytest.raises(FluidDomainError) as refused:
        derive_fluid_domain(spec)
    assert refused.value.code in {"geometry_unsupported", "geometry_invalid"}


@pytest.mark.parametrize("fields, basis", [
    ({"contract_digest": "0" * 64}, "digest_mismatch"),
    ({"contract_digest": None}, "digest_missing"),
    ({"geometry_digest": "geometry_spec:" + "f" * 64}, "digest_mismatch"),
])
def test_unverifiable_contract_makes_coverage_unknown_despite_converged_residuals(fields, basis):
    contract = laminar(100)
    quality = run_quality(_record(contract, **fields), contract)
    assert quality["coverage"]["state"] == "unknown" and quality["coverage"]["basis"] == basis
    assert quality["coverage"]["scope"] is None
    assert _check(quality, "residual_convergence")["status"] == "pass"
    assert _check(quality, "coverage")["status"] == "not_evaluated"
    assert quality["label"] == "unchecked"


def _write_contract(run_id: str, payload) -> None:
    (run_dir(WS, COMP, run_id) / "contract.json").write_text(json.dumps(payload), encoding="utf-8")


def test_missing_required_input_is_named_and_never_a_zero_effect():
    contract = laminar(100)
    run_id = write_run(WS, COMP, contract)
    payload = contract.model_dump(mode="json")
    del payload["inlet"]
    _write_contract(run_id, payload)
    quality = case_runs.read_run(WS, COMP, run_id)["quality"]
    coverage = quality["coverage"]
    assert coverage["state"] == "unknown" and coverage["basis"] == "inputs_missing"
    required = _entry(coverage, "required_inputs")
    assert required["status"] == "missing" and "inlet" in required["detail"]
    assert all(e["status"] != "none" for e in coverage["entries"])
    assert quality["label"] == "unchecked"


def test_validity_range_violation_fails_the_quality():
    contract = laminar(100)
    run_id = write_run(WS, COMP, contract)
    payload = contract.model_dump(mode="json")
    payload["inlet"] = {"mean_velocity_m_s": 5000 * NU / 0.01}  # laminar requested at Re 5000
    _write_contract(run_id, payload)
    quality = case_runs.read_run(WS, COMP, run_id)["quality"]
    assert quality["coverage"]["basis"] == "range_violation"
    assert _entry(quality["coverage"], "validity_range")["status"] == "out_of_range"
    assert "Re=5000" in _entry(quality["coverage"], "validity_range")["detail"]
    assert _check(quality, "coverage")["status"] == "fail" and quality["label"] == "not_usable"


def test_absent_contract_and_legacy_run_without_digest_keep_their_values_labelled_unknown():
    contract = laminar(100)
    absent = write_run(WS, COMP, contract)
    (run_dir(WS, COMP, absent) / "contract.json").unlink()
    legacy = write_run(WS, COMP, contract, contract_digest_recorded=False)
    rows = {row["run_id"]: row for row in case_runs.list_runs(WS, COMP)}
    assert rows[absent]["quality"]["coverage"]["basis"] == "contract_absent"
    assert rows[legacy]["quality"]["coverage"]["basis"] == "digest_missing"
    for run_id in (absent, legacy):
        assert rows[run_id]["measurement"]["status"] == "measured"  # historical values stay visible
        assert rows[run_id]["quality"]["label"] == "unchecked"


def test_current_design_changes_cannot_rewrite_an_older_run_scope():
    contract = laminar(100)
    run_id = write_run(WS, COMP, contract)
    before = case_runs.read_run(WS, COMP, run_id)["quality"]["coverage"]
    other = laminar(150)
    after = coverage_manifest(json.loads((run_dir(WS, COMP, run_id) / "run.json").read_text("utf-8")), contract)
    assert before == after and before["state"] == "known"
    assert coverage_manifest(_record(contract), other)["state"] == "unknown"


def test_hagen_poiseuille_reference_matches_the_known_laminar_scope():
    """Independent analytic check of the narrow scope (OpenFOAM Wiki Hagen-Poiseuille tutorial, Joel Guerrero).

    The tutorial publishes a steady, incompressible, single-phase laminar flow in a straight smooth circular pipe
    compared against dp/L = 128 mu Q / (pi D^4). This test uses that unchanged relation at its own compatible
    operating point (D = 10 mm, Re = 100 in water, not the tutorial's inputs). It is solver-reference verification,
    not experimental validation, and says nothing about the unmodelled effects.
    """
    contract = laminar(100)
    coverage = coverage_manifest(_record(contract), contract)
    assert coverage["scope"]["physics"]["regime"] == "laminar" and coverage["state"] == "known"
    mu = contract.fluid.density_kg_m3 * contract.fluid.kinematic_viscosity_m2_s
    analytic = 128.0 * mu * contract.flow_rate_m3_s / (math.pi * contract.diameter_m**4)
    assert point(contract).pressure_gradient_pa_m == pytest.approx(analytic, rel=1e-9)
