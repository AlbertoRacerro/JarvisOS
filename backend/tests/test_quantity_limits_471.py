from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.database import initialize_database
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.bio_models import service as bio_service
from app.modules.process_stack import draft as draft_service
from app.modules.process_stack import dynamic_jobs, results_view
from app.modules.process_stack.draft_models import AddStream, AddUnit, SetQuantityLimits, SetUnitModel, UnitModelPin
from app.modules.process_stack.quantity_limits import (
    EXPECTED_ORGANISM_LIMITS,
    ORGANISM_LIMIT_MISSING_MESSAGE,
    QuantityLimitValidationError,
    evaluate_quantity_limit,
    validate_quantity_limit,
)
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, SetQuantityLimitsAction, SurfaceRef
from app.modules.workspace_actions.service import apply as apply_workspace_action
from app.modules.workspace_actions.service import submit as submit_workspace_action
from app.modules.workspace_actions.service import surface_brief
from app.modules.workspace_actions.service import undo as undo_workspace_action
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "jarvis"))
    get_settings.cache_clear()
    initialize_database()
    ws = create_workspace(WorkspaceCreate(name="Limits 471", slug="limits-471", status="active"))
    return ws


def _populate_min_set(ws_id: str, pset: dict[str, Any]) -> dict[str, Any]:
    values = {
        "K_I": (100.0, "umol/(m**2*s)"),
        "k_X": (100.0, "m**2/kg"),
        "K_j_0": (0.01, "kg/m**3"),
        "k_d": (0.005, "1/hour"),
        "T_min": (283.15, "K"),
        "T_opt": (298.15, "K"),
        "T_max": (308.15, "K"),
        "a": (1.0, "1"),
        "b": (1.8, "1"),
        "c": (0.5, "1"),
        "d": (0.15, "1"),
        "w_ash": (0.05, "1"),
    }
    cur = pset
    for sym, (val, unit) in values.items():
        cur = bio_service.edit_set_value(
            ws_id,
            cur["id"],
            sym,
            {"value": val, "unit": unit, "expected_unit": unit},
            cur["revision"],
            cur["digest"],
        )
    return cur


# ------------------------------------------------------------------ 1. QuantityLimit validation & evaluator


def test_quantity_limit_validation_and_units() -> None:
    temp = validate_quantity_limit("temperature", {"min": 20.0, "max": 35.0, "unit": "degC"})
    assert temp.canonical_unit == "K"
    assert temp.canonical_min == pytest.approx(293.15)
    assert temp.canonical_max == pytest.approx(308.15)

    ph = validate_quantity_limit("ph", {"min": 6.5, "max": 8.5, "unit": "pH"})
    assert ph.canonical_unit == "pH"
    assert ph.canonical_min == 6.5
    assert ph.canonical_max == 8.5

    ph_dim = validate_quantity_limit("ph", {"min": 7.0, "unit": "dimensionless"})
    assert ph_dim.canonical_unit == "pH"

    sal_pct = validate_quantity_limit("salinity", {"min": 2.0, "max": 3.5, "unit": "%"})
    assert sal_pct.canonical_unit == "g/kg"
    assert sal_pct.canonical_min == pytest.approx(20.0)
    assert sal_pct.canonical_max == pytest.approx(35.0)

    sal_mg = validate_quantity_limit("salinity", {"max": 500.0, "unit": "mg/L"})
    assert sal_mg.canonical_max == pytest.approx(0.5)

    custom = validate_quantity_limit("custom_viscosity", {"max": 100.0, "unit": "mPa*s"})
    assert custom.canonical_max == pytest.approx(0.1)

    for bad_sal_unit in ("1", "ppt", "kg"):
        with pytest.raises(QuantityLimitValidationError):
            validate_quantity_limit("salinity", {"min": 10.0, "unit": bad_sal_unit})

    with pytest.raises(QuantityLimitValidationError):
        validate_quantity_limit("temperature", {"min": 10.0, "unit": "Pa"})

    with pytest.raises(QuantityLimitValidationError):
        validate_quantity_limit("pressure", {"unit": "Pa"})

    with pytest.raises(QuantityLimitValidationError):
        validate_quantity_limit("pressure", {"min": 200.0, "max": 100.0, "unit": "Pa"})

    with pytest.raises(QuantityLimitValidationError):
        validate_quantity_limit("pressure", {"min": 100.0, "max": 100.0, "inclusive_min": False, "unit": "Pa"})

    for non_finite in (math.nan, math.inf, -math.inf):
        with pytest.raises(QuantityLimitValidationError):
            validate_quantity_limit("pressure", {"min": 1.0, "max": non_finite, "unit": "Pa"})


def test_evaluate_quantity_limit_boundaries_and_timeseries() -> None:
    inc = validate_quantity_limit("ph", {"min": 6.0, "max": 8.0, "inclusive_min": True, "inclusive_max": True, "unit": "pH"})
    exc = validate_quantity_limit("ph", {"min": 6.0, "max": 8.0, "inclusive_min": False, "inclusive_max": False, "unit": "pH"})

    assert evaluate_quantity_limit("ph", inc, 6.0, scope="unit", object_id="u1", object_tag="PBR_1")["verdict"] == "within"
    assert evaluate_quantity_limit("ph", exc, 6.0, scope="unit", object_id="u1", object_tag="PBR_1")["verdict"] == "exceeded"

    # Time series with duplicate timestamp dt == 0 contributing 0 duration
    # t = [0, 10, 10, 20], values = [7.0, 7.0, 9.0, 9.0]
    # Interval [0,10]: both within -> 0 outside
    # Interval [10,10]: dt=0 -> 0 outside
    # Interval [10,20]: both outside -> 10 outside
    # Total dt = 20, outside dt = 10 -> fraction_outside = 0.5, peak_time_s = 10.0
    res = evaluate_quantity_limit(
        "ph",
        inc,
        [7.0, 7.0, 9.0, 9.0],
        times_s=[0.0, 10.0, 10.0, 20.0],
        scope="organism_card",
        object_id="u1",
        object_tag="PBR_1",
    )
    assert res["verdict"] == "exceeded"
    assert res["observed_min"] == 7.0
    assert res["observed_max"] == 9.0
    assert res["peak_time_s"] == 10.0
    assert res["fraction_outside"] == pytest.approx(0.5)

    missing = evaluate_quantity_limit("dissolved_oxygen", None, None, scope="organism_card", object_id="u1", object_tag="PBR_1")
    assert missing["verdict"] == "missing"
    assert missing["ui_tone"] == "danger"
    assert missing["message"] == ORGANISM_LIMIT_MISSING_MESSAGE


def test_time_fraction_uses_linear_crossings_and_valid_times() -> None:
    upper = validate_quantity_limit("temperature", {"max": 20, "unit": "K"})
    lower = validate_quantity_limit("temperature", {"min": 20, "unit": "K"})
    both = validate_quantity_limit("temperature", {"min": 20, "max": 80, "unit": "K"})

    def fraction(limit, values, times=(0, 10)):
        return evaluate_quantity_limit("temperature", limit, values, times_s=times,
                                       scope="unit", object_id="u1", object_tag="U1")["fraction_outside"]

    assert fraction(upper, [0, 100]) == pytest.approx(0.8)
    assert fraction(lower, [0, 100]) == pytest.approx(0.2)
    assert fraction(both, [0, 100]) == pytest.approx(0.4)
    assert fraction(upper, [0, 100, 100], (0, 0, 10)) == pytest.approx(1.0)
    exclusive = validate_quantity_limit("temperature", {"max": 20, "unit": "K", "inclusive_max": False})
    assert fraction(exclusive, [20, 20]) == pytest.approx(1.0)
    assert fraction(upper, [20, 20]) == pytest.approx(0.0)
    for times in ((0, -1), (0, math.nan), (0, math.inf), (0,)):
        with pytest.raises(ValueError):
            fraction(upper, [0, 100], times)


# ------------------------------------------------------------------ 2. bio_models CRUD, routes, repin, isolation


def test_bio_models_limits_crud_repin_duplicate_and_isolation(env) -> None:
    client = TestClient(app)
    pset = bio_service.create_set(env.id, "Org Set", "Microalga", "S1")
    assert pset["quantity_limits"] == {}
    pset = _populate_min_set(env.id, pset)

    card = bio_service.create_card(
        env.id,
        "Card 1",
        pset["id"],
        {
            "light": "light.monod",
            "optics": "optics.slab_response_average",
            "temperature": "temperature.ctmi",
            "nutrients": ["nutrient.monod"],
            "combination": "combine.liebig",
            "loss": "loss.first_order",
            "stoichiometry": "stoich.photoautotrophic",
        },
        {"value": 0.08, "unit": "1/hour"},
    )
    old_card_rev, old_card_dig = card["revision"], card["digest"]

    # PUT limit via HTTP route
    put_resp = client.put(
        f"/workspaces/{env.id}/bio-models/sets/{pset['id']}/limits/dissolved_oxygen",
        json={
            "expected_revision": pset["revision"],
            "expected_digest": pset["digest"],
            "min": 0.002,
            "max": 0.02,
            "unit": "kg/m^3",
            "source": "Synthetic spec",
            "conditions": "25 degC",
        },
    )
    assert put_resp.status_code == 200
    updated_set = put_resp.json()
    assert "dissolved_oxygen" in updated_set["quantity_limits"]
    assert updated_set["quantity_limits"]["dissolved_oxygen"]["canonical_max"] == pytest.approx(0.02)

    # Invalid salinity unit via HTTP route -> 422
    bad_resp = client.put(
        f"/workspaces/{env.id}/bio-models/sets/{pset['id']}/limits/salinity",
        json={
            "expected_revision": updated_set["revision"],
            "expected_digest": updated_set["digest"],
            "min": 10.0,
            "unit": "ppt",
        },
    )
    assert bad_resp.status_code == 422

    # Old card revision still resolves to old parameter set (with no limits) and does not mix into parameters
    old_resolved = bio_service.resolve_growth_model(env.id, card["id"], old_card_rev, old_card_dig)
    assert old_resolved["quantity_limits"] == {}
    assert "dissolved_oxygen" not in old_resolved["parameters"]

    # Repin card to latest set
    repin_resp = client.post(
        f"/workspaces/{env.id}/bio-models/cards/{card['id']}/repin",
        json={"expected_revision": old_card_rev, "expected_digest": old_card_dig},
    )
    assert repin_resp.status_code == 200
    repinned = repin_resp.json()
    assert repinned["parameter_set_digest"] == updated_set["digest"]
    new_resolved = bio_service.resolve_growth_model(env.id, card["id"], repinned["revision"], repinned["digest"])
    assert "dissolved_oxygen" in new_resolved["quantity_limits"]
    assert "dissolved_oxygen" not in new_resolved["parameters"]

    # Duplicate set copies quantity_limits
    dup = bio_service.duplicate_set(env.id, updated_set["id"], updated_set["revision"], updated_set["digest"])
    assert dup["quantity_limits"] == updated_set["quantity_limits"]

    # DELETE limit via HTTP route
    del_resp = client.request(
        "DELETE",
        f"/workspaces/{env.id}/bio-models/sets/{pset['id']}/limits/dissolved_oxygen",
        json={"expected_revision": updated_set["revision"], "expected_digest": updated_set["digest"]},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["quantity_limits"] == {}


# ------------------------------------------------------------------ 3. Steady Process limits


def test_steady_process_limits_and_findings(env) -> None:
    created = draft_service.create_draft(env.id, "Steady limits")
    draft_id = created["draft_id"]
    added = draft_service.patch(
        env.id,
        draft_id,
        created["revision"],
        [AddStream(op="add_stream", stream_type="material", tag="FEED_1", x=0, y=0)],
    )
    rev = added["revision"]
    doc = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), rev)["document"]
    feed = next(obj for obj in doc["objects"].values() if obj["kind"] == "stream")

    # Empty by default -> no limit_checks and no QUANTITY_LIMIT_EXCEEDED
    fake_run = {
        "run_id": "run-1",
        "draft_revision": rev,
        "status": "completed",
        "streams": {feed["tag"]: {"temperature_k": 320.0, "pressure_pa": 101325.0, "mass_flow_kg_s": 1.0, "vapor_fraction": 0.0}},
        "units": {},
        "culture": {},
    }
    res_empty = results_view.build(fake_run, doc)
    assert res_empty["limit_checks"] == []
    assert not any(f.get("code") == "QUANTITY_LIMIT_EXCEEDED" for f in res_empty["findings"])

    # Set max temperature 30 degC (303.15 K) on feed stream -> exceeded (320 K > 303.15 K)
    patched = draft_service.patch(
        env.id,
        draft_id,
        rev,
        [SetQuantityLimits.model_validate({"op": "set_quantity_limits", "object_id": feed["id"], "limits": {"temperature": {"max": 30.0, "unit": "degC"}}})],
    )
    doc2 = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), patched["revision"])["document"]
    res_exceeded = results_view.build(fake_run, doc2)
    assert len(res_exceeded["limit_checks"]) == 1
    assert res_exceeded["limit_checks"][0]["verdict"] == "exceeded"
    assert any(f.get("code") == "QUANTITY_LIMIT_EXCEEDED" for f in res_exceeded["findings"])

    # Within bounds (298.15 K <= 303.15 K)
    fake_run_ok = {**fake_run, "streams": {feed["tag"]: {"temperature_k": 298.15}}}
    res_ok = results_view.build(fake_run_ok, doc2)
    assert res_ok["limit_checks"][0]["verdict"] == "within"
    assert not any(f.get("code") == "QUANTITY_LIMIT_EXCEEDED" for f in res_ok["findings"])

    # Remove limit
    patched2 = draft_service.patch(
        env.id,
        draft_id,
        patched["revision"],
        [SetQuantityLimits(op="set_quantity_limits", object_id=feed["id"], limits={"temperature": None})],
    )
    doc3 = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), patched2["revision"])["document"]
    assert "limits" not in doc3["objects"][feed["id"]]


def test_steady_culture_si_values_are_evaluated() -> None:
    stream = {"id": "s1", "kind": "stream", "tag": "S1", "limits": {
        "dissolved_oxygen": {"max": 0.01, "unit": "kg/m^3"},
        "ph": {"min": 6.0, "unit": "pH"},
        "salinity": {"max": 30.0, "unit": "g/kg"},
    }}
    run = {"status": "completed", "streams": {"S1": {}}, "units": {}, "culture": {"S1": {
        "oxygen": {"si": 0.02, "value": 0.02, "unit": "kg/m^3"},
        "ph": {"si": 7.0, "value": 7.0, "unit": "pH"},
        "salinity": {"si": 35.0, "value": 35.0, "unit": "g/kg"},
    }}}
    checks = results_view._evaluate_steady_limit_checks(
        run, {"objects": {"s1": stream}}, show=True, workspace_id=None)
    assert {check["quantity"]: check["verdict"] for check in checks} == {
        "dissolved_oxygen": "exceeded", "ph": "within", "salinity": "exceeded"}


def test_steady_run_projection_uses_pinned_card_and_revision(env, monkeypatch) -> None:
    pset = _populate_min_set(env.id, bio_service.create_set(env.id, "Pinned set", "Alga", "A1"))
    card = bio_service.create_card(env.id, "Pinned card", pset["id"], {
        "light": "light.monod", "optics": "optics.slab_response_average", "temperature": "temperature.ctmi",
        "nutrients": ["nutrient.monod"], "combination": "combine.liebig", "loss": "loss.first_order",
        "stoichiometry": "stoich.photoautotrophic",
    }, {"value": 0.08, "unit": "1/hour"})
    pset = bio_service.set_quantity_limit(env.id, pset["id"], "dissolved_oxygen",
                                          {"max": 0.01, "unit": "kg/m^3"}, pset["revision"], pset["digest"])
    card = bio_service.repin_card(env.id, card["id"], card["revision"], card["digest"])
    created = draft_service.create_draft(env.id, "Pinned steady")
    draft_id = created["draft_id"]
    added = draft_service.patch(env.id, draft_id, created["revision"], [
        AddUnit(op="add_unit", type="PhotobioreactorT1", tag="PBR_1", x=0, y=0),
        AddStream(op="add_stream", stream_type="material", tag="OUT_1", x=100, y=0),
    ])
    directory = draft_service.draft_dir(env.id, draft_id)
    doc = draft_service.load_revision(directory, added["revision"])["document"]
    unit = next(obj for obj in doc["objects"].values() if obj["kind"] == "unit")
    stream = next(obj for obj in doc["objects"].values() if obj["kind"] == "stream")
    pinned = draft_service.patch(env.id, draft_id, added["revision"], [SetUnitModel(
        op="set_unit_model", unit=unit["id"], model=UnitModelPin(
            card_id=card["id"], card_revision=card["revision"], card_digest=card["digest"]),
    )])
    run_id = "a" * 32
    run = {"run_id": run_id, "action": "run", "started_at": "2026-01-01T00:00:00Z",
           "draft_revision": pinned["revision"], "status": "completed", "streams": {}, "culture": {},
           "mixed_solve": {"status": "converged"},
           "units": {"PBR_1": {"owner": "jarvis_bio", "reported": {"oxygen_max": {"value": 0.02}},
                               "model_pin": {"card_id": card["id"], "card_revision": card["revision"],
                                             "card_digest": card["digest"], "set_id": pset["id"],
                                             "set_revision": pset["revision"], "set_digest": pset["digest"]}}}}
    draft_service.record_run(directory, run)
    projected = draft_service.run_results(env.id, draft_id, run_id)
    checks = {(c["scope"], c["quantity"]): c for c in projected["limit_checks"]}
    assert checks[("organism_card", "dissolved_oxygen")]["verdict"] == "exceeded"
    assert checks[("organism_card", "ph")]["verdict"] == "missing"
    assert checks[("organism_card", "ph")]["ui_tone"] == "danger"
    assert any(f.get("code") == "ORGANISM_LIMIT_MISSING" and f.get("field") == "ph"
               for f in projected["findings"])

    current_brief = surface_brief(env.id, SurfaceRef(route_id="design-process", draft_id=draft_id))
    assert current_brief.limit_checks == projected["limit_checks"]
    assert "Quantity limits:" in current_brief.text

    draft_service.patch(env.id, draft_id, pinned["revision"], [SetQuantityLimits(
        op="set_quantity_limits", object_id=stream["id"],
        limits={"temperature": {"max": 10.0, "unit": "K"}},
    )])
    bio_service.set_quantity_limit(env.id, pset["id"], "dissolved_oxygen",
                                   {"max": 0.05, "unit": "kg/m^3"}, pset["revision"], pset["digest"])
    assert draft_service.run_results(env.id, draft_id, run_id)["limit_checks"] == projected["limit_checks"]
    actual_run_results = draft_service.run_results
    calls = []

    def capture(*args):
        result = actual_run_results(*args)
        calls.append(result["limit_checks"])
        return result

    monkeypatch.setattr(draft_service, "run_results", capture)
    stale_brief = surface_brief(env.id, SurfaceRef(route_id="design-process", draft_id=draft_id))
    assert stale_brief.limit_checks == []
    assert calls == []

    old_pin = {**run, "units": {"PBR_1": {"model_pin": {"card_id": card["id"]}}}}
    old_checks = results_view.build(old_pin, draft_service.load_revision(directory, pinned["revision"])["document"],
                                    workspace_id=env.id)["limit_checks"]
    assert all(c["verdict"] == "not_evaluated" for c in old_checks)
    no_card_doc = draft_service.load_revision(directory, pinned["revision"])["document"]
    no_card_doc["objects"][unit["id"]]["model"] = None
    no_card_checks = results_view.build({**run, "units": {}}, no_card_doc, workspace_id=env.id)["limit_checks"]
    assert all(c["verdict"] == "not_evaluated" for c in no_card_checks)


# ------------------------------------------------------------------ 4. Dynamic Process limit checks


def _write_synthetic_dynamic_run(
    ws_id: str,
    draft_id: str,
    job_id: str,
    *,
    manifest: dict[str, Any],
    input_payload: dict[str, Any],
    series: dict[str, np.ndarray],
) -> None:
    run_dir = build_paths().data_root / "process_dynamic" / ws_id / job_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run_dir / "input.json").write_text(json.dumps(input_payload), encoding="utf-8")
    np.savez(run_dir / "series.npz", **series)
    job_record = {
        "job_id": job_id,
        "workspace_id": ws_id,
        "draft_id": draft_id,
        "status": "succeeded",
        "artifacts": {
            "series_sha256": hashlib.sha256((run_dir / "series.npz").read_bytes()).hexdigest(),
            "manifest_sha256": hashlib.sha256((run_dir / "manifest.json").read_bytes()).hexdigest(),
        },
    }
    (run_dir / "job.json").write_text(json.dumps(job_record), encoding="utf-8")


def test_dynamic_limit_checks_route_channels_pin_and_legacy(env) -> None:
    client = TestClient(app)
    draft_id = "d1"
    job_id = "j1"
    o2_lim = validate_quantity_limit("dissolved_oxygen", {"min": 0.004, "max": 0.015, "unit": "kg/m^3"}).model_dump()
    wss_lim = validate_quantity_limit("wall_shear_stress", {"max": 5.0, "unit": "Pa"}).model_dump()
    ph_lim = validate_quantity_limit("ph", {"min": 6.5, "max": 8.5, "unit": "pH"}).model_dump()
    sal_lim = validate_quantity_limit("salinity", {"min": 20.0, "max": 40.0, "unit": "g/kg"}).model_dump()
    temp_lim = validate_quantity_limit("temperature", {"max": 30.0, "unit": "degC"}).model_dump()
    x_lim = validate_quantity_limit("X", {"max": 0.5, "unit": "kg/m^3"}).model_dump()

    _write_synthetic_dynamic_run(
        env.id,
        draft_id,
        job_id,
        manifest={
            "fidelity": "T1",
            "channels": {"t_s": "s", "PBR_1_O2": "kg/m3", "PBR_1_temperature": "K", "PBR_1_X": "kg/m3"},
            "units": [{"tag": "PBR_1", "card_id": "c1"}],
            "card_limits_pin": {
                "PBR_1": {
                    "unit_id": "u1",
                    "card_id": "c1",
                    "quantity_limits": {
                        "dissolved_oxygen": o2_lim,
                        "wall_shear_stress": wss_lim,
                        "ph": ph_lim,
                        "salinity": sal_lim,
                        "X": x_lim,
                    },
                }
            },
            "object_limits_pin": {
                "PBR_1": {"object_id": "u1", "kind": "unit", "limits": {"temperature": temp_lim}}
            },
        },
        input_payload={"scenario": {"thermal_mode": "prescribed", "carbon_mode": "off", "salinity_g_kg": 35.0}},
        series={
            "t_s": np.array([0.0, 10.0, 10.0, 20.0]),
            "PBR_1_O2": np.array([0.010, 0.010, 0.020, 0.020]),
            "PBR_1_temperature": np.array([295.15, 298.15, 298.15, 300.15]),
            "PBR_1_X": np.array([0.6, 0.6, 0.6, 0.6]),
        },
    )

    resp = client.get(f"/workspaces/{env.id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/limit-checks")
    assert resp.status_code == 200
    body = resp.json()
    by_qty = {(c["scope"], c["quantity"]): c for c in body["checks"]}
    assert by_qty[("organism_card", "dissolved_oxygen")]["verdict"] == "exceeded"
    assert by_qty[("organism_card", "dissolved_oxygen")]["fraction_outside"] == pytest.approx(0.5)
    assert by_qty[("organism_card", "X")]["verdict"] == "exceeded"
    assert by_qty[("organism_card", "salinity")]["verdict"] == "within"
    assert by_qty[("organism_card", "ph")]["verdict"] == "not_evaluated"
    assert "carbon_mode != state" in by_qty[("organism_card", "ph")]["reason"]
    assert by_qty[("organism_card", "wall_shear_stress")]["verdict"] == "not_evaluated"
    assert "Spec 469" in by_qty[("organism_card", "wall_shear_stress")]["reason"]
    assert by_qty[("unit", "temperature")]["verdict"] == "within"

    # Missing expected organism limits emit red danger warning
    _write_synthetic_dynamic_run(
        env.id,
        draft_id,
        "j_missing",
        manifest={
            "fidelity": "T1",
            "channels": {"t_s": "s", "PBR_1_O2": "kg/m3"},
            "units": [{"tag": "PBR_1", "card_id": "c1"}],
            "card_limits_pin": {"PBR_1": {"unit_id": "u1", "card_id": "c1", "quantity_limits": {}}},
            "object_limits_pin": {},
        },
        input_payload={"scenario": {"thermal_mode": "prescribed", "carbon_mode": "off"}},
        series={"t_s": np.array([0.0, 10.0]), "PBR_1_O2": np.array([0.01, 0.01])},
    )
    missing_body = client.get(f"/workspaces/{env.id}/process/drafts/{draft_id}/dynamic/runs/j_missing/limit-checks").json()
    assert missing_body["summary"]["missing"] == len(EXPECTED_ORGANISM_LIMITS)
    assert all(c["ui_tone"] == "danger" and c["message"] == ORGANISM_LIMIT_MISSING_MESSAGE for c in missing_body["checks"])

    # Legacy run lacking card_limits_pin
    _write_synthetic_dynamic_run(
        env.id,
        draft_id,
        "j_legacy",
        manifest={"fidelity": "T1", "channels": {"t_s": "s"}, "units": [{"tag": "PBR_1", "card_id": "c1"}]},
        input_payload={"scenario": {}},
        series={"t_s": np.array([0.0, 10.0])},
    )
    legacy_body = client.get(f"/workspaces/{env.id}/process/drafts/{draft_id}/dynamic/runs/j_legacy/limit-checks").json()
    assert legacy_body["checks"][0]["verdict"] == "not_evaluated"
    assert "card_limits_pin" in legacy_body["checks"][0]["reason"]


def test_dynamic_card_custom_limit_loads_its_channel(monkeypatch) -> None:
    limit = validate_quantity_limit("X", {"max": 0.5, "unit": "kg/m^3"}).model_dump()
    manifest = {"channels": {"t_s": "s", "PBR_1_X": "kg/m^3"},
                "card_limits_pin": {"PBR_1": {"unit_id": "u1", "quantity_limits": {"X": limit}}},
                "object_limits_pin": {}}
    requested = []
    monkeypatch.setattr(dynamic_jobs, "read_manifest", lambda *_: manifest)
    monkeypatch.setattr(dynamic_jobs, "read_input", lambda *_: {"scenario": {}})

    def read_channels(_ws, _draft, _job, names):
        requested.extend(names)
        return {"t_s": np.array([0.0, 10.0]), "PBR_1_X": np.array([0.6, 0.6])}

    monkeypatch.setattr(dynamic_jobs, "read_full_channels", read_channels)
    result = dynamic_jobs.evaluate_dynamic_limit_checks("ws", "draft", "job")
    assert "PBR_1_X" in requested
    assert next(c for c in result["checks"] if c["quantity"] == "X")["verdict"] == "exceeded"


# ------------------------------------------------------------------ 5. AI tools (workspace_actions + jarvis_knowledge_read)


def test_ai_tools_set_quantity_limits_undo_and_bio_models_view(env) -> None:
    created = draft_service.create_draft(env.id, "AI limits")
    draft_id = created["draft_id"]
    added = draft_service.patch(
        env.id,
        draft_id,
        created["revision"],
        [AddStream(op="add_stream", stream_type="material", tag="FEED_1", x=0, y=0)],
    )
    rev = added["revision"]
    doc = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), rev)["document"]
    feed = next(obj for obj in doc["objects"].values() if obj["kind"] == "stream")

    outcome = submit_workspace_action(
        env.id,
        ActionRequest(
            surface="process",
            draft_id=draft_id,
            base_revision=rev,
            actions=[
                SetQuantityLimitsAction(
                    op="set_quantity_limits",
                    target=feed["tag"],
                    limits={"temperature": {"max": 35.0, "unit": "degC", "source": "Operator"}},
                )
            ],
            rationale="Set upper temperature limit",
        ),
        ActionOrigin(kind="local", thread_id="t1", interaction_id="i1"),
    )
    assert outcome.state == "proposed", f"{outcome.reason_code}: {outcome.reason}"
    applied = apply_workspace_action(env.id, outcome.action_id)
    assert applied.state == "applied"
    doc_after = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), applied.result_revision)["document"]
    assert "temperature" in doc_after["objects"][feed["id"]]["limits"]

    # Undo restores empty limits
    undone = undo_workspace_action(env.id, outcome.action_id)
    assert undone.state == "undone"
    head_rev = draft_service.projection(env.id, draft_id)["revision"]
    doc_undone = draft_service.load_revision(draft_service.draft_dir(env.id, draft_id), head_rev)["document"]
    assert "limits" not in doc_undone["objects"][feed["id"]]

    # jarvis_process_read brief includes set_quantity_limits action
    brief = surface_brief(env.id, SurfaceRef(route_id="design-process", draft_id=draft_id))
    assert "set_quantity_limits" in brief.actions

    # jarvis_knowledge_read bio_models view
    pset = bio_service.create_set(env.id, "Knowledge Set", "Alga", "A1")
    pset = bio_service.set_quantity_limit(
        env.id, pset["id"], "ph", {"min": 6.5, "max": 8.0, "unit": "pH"}, pset["revision"], pset["digest"]
    )
    result, err = dispatch_knowledge_read_tool(
        SimpleNamespace(capability_id="jarvis.knowledge_read", arguments={"view": "bio_models"}),
        workspace_id=env.id,
        default_error="",
    )
    assert err == ""
    assert result is not None
    assert result["view"] == "bio_models"
    assert result["parameter_sets"][0]["quantity_limits"]["ph"]["canonical_min"] == 6.5

    # Missing workspace returns clean error tuple rather than raising BioModelError
    missing_res, missing_err = dispatch_knowledge_read_tool(
        SimpleNamespace(capability_id="jarvis.knowledge_read", arguments={"view": "bio_models", "workspace_id": "missing-ws"}),
        workspace_id="missing-ws",
        default_error="unexpected_error",
    )
    assert missing_res is None
    assert missing_err == "not_found"


def test_steady_stream_temperature_K_pressure_Pa_and_do_max_with_min(env) -> None:
    pset = _populate_min_set(env.id, bio_service.create_set(env.id, "DO Both Bounds", "Alga", "A1"))
    pset = bio_service.set_quantity_limit(
        env.id, pset["id"], "dissolved_oxygen",
        {"min": 0.002, "max": 0.01, "unit": "kg/m^3"}, pset["revision"], pset["digest"],
    )
    card = bio_service.create_card(env.id, "DO Card", pset["id"], {
        "light": "light.monod", "optics": "optics.slab_response_average", "temperature": "temperature.ctmi",
        "nutrients": ["nutrient.monod"], "combination": "combine.liebig", "loss": "loss.first_order",
        "stoichiometry": "stoich.photoautotrophic",
    }, {"value": 0.08, "unit": "1/hour"})

    created = draft_service.create_draft(env.id, "Steady keys")
    draft_id = created["draft_id"]
    added = draft_service.patch(env.id, draft_id, created["revision"], [
        AddUnit(op="add_unit", type="PhotobioreactorT1", tag="PBR_1", x=0, y=0),
        AddStream(op="add_stream", stream_type="material", tag="OUT_1", x=100, y=0),
    ])
    directory = draft_service.draft_dir(env.id, draft_id)
    doc = draft_service.load_revision(directory, added["revision"])["document"]
    unit = next(obj for obj in doc["objects"].values() if obj["kind"] == "unit")
    stream = next(obj for obj in doc["objects"].values() if obj["kind"] == "stream")
    patched = draft_service.patch(env.id, draft_id, added["revision"], [
        SetUnitModel(op="set_unit_model", unit=unit["id"], model=UnitModelPin(
            card_id=card["id"], card_revision=card["revision"], card_digest=card["digest"],
        )),
        SetQuantityLimits(
            op="set_quantity_limits",
            object_id=stream["id"],
            limits={
                "temperature": {"max": 300.0, "unit": "K"},
                "pressure": {"max": 100000.0, "unit": "Pa"},
            },
        ),
    ])
    run_id = "b" * 32
    run = {
        "run_id": run_id,
        "action": "run",
        "started_at": "2026-01-01T00:00:00Z",
        "draft_revision": patched["revision"],
        "status": "completed",
        "streams": {"OUT_1": {"temperature_K": 295.0, "pressure_Pa": 150000.0}},
        "culture": {},
        "mixed_solve": {"status": "converged"},
        "units": {"PBR_1": {
            "owner": "jarvis_bio",
            "reported": {"oxygen_max": {"value": 0.02}},
            "model_pin": {
                "card_id": card["id"], "card_revision": card["revision"], "card_digest": card["digest"],
                "set_id": pset["id"], "set_revision": pset["revision"], "set_digest": pset["digest"],
            },
        }},
    }
    draft_service.record_run(directory, run)
    projected = draft_service.run_results(env.id, draft_id, run_id)
    checks = {(c["scope"], c["quantity"]): c for c in projected["limit_checks"]}
    assert checks[("stream", "temperature")]["verdict"] == "within"
    assert checks[("stream", "pressure")]["verdict"] == "exceeded"
    assert checks[("organism_card", "dissolved_oxygen")]["verdict"] == "exceeded"

    # When oxygen_max does not exceed max and min is set, steady cannot prove loop min -> not_evaluated
    run_ok_max = {**run, "run_id": "c" * 32, "units": {"PBR_1": {**run["units"]["PBR_1"], "reported": {"oxygen_max": {"value": 0.008}}}}}
    doc_loaded = draft_service.load_revision(directory, patched["revision"])["document"]
    ok_max_checks = {(c["scope"], c["quantity"]): c for c in results_view.build(run_ok_max, doc_loaded, workspace_id=env.id)["limit_checks"]}
    assert ok_max_checks[("organism_card", "dissolved_oxygen")]["verdict"] == "not_evaluated"

    # Validate / failed runs never populate surface_brief.limit_checks
    validate_run = {**run, "run_id": "d" * 32, "action": "validate", "started_at": "2026-01-01T00:00:01Z"}
    draft_service.record_run(directory, validate_run)
    brief_after_validate = surface_brief(env.id, SurfaceRef(route_id="design-process", draft_id=draft_id))
    assert brief_after_validate.limit_checks == []


def test_dynamic_custom_channel_converts_non_base_units(monkeypatch) -> None:
    limit = validate_quantity_limit("X", {"max": 0.5, "unit": "kg/m^3"}).model_dump()
    manifest = {
        "channels": {"t_s": "s", "PBR_1_X": "g/m^3"},
        "card_limits_pin": {"PBR_1": {"unit_id": "u1", "quantity_limits": {"X": limit}}},
        "object_limits_pin": {},
    }
    monkeypatch.setattr(dynamic_jobs, "read_manifest", lambda *_: manifest)
    monkeypatch.setattr(dynamic_jobs, "read_input", lambda *_: {"scenario": {}})
    monkeypatch.setattr(
        dynamic_jobs,
        "read_full_channels",
        lambda *_args: {"t_s": np.array([0.0, 10.0]), "PBR_1_X": np.array([400.0, 450.0])},
    )
    result = dynamic_jobs.evaluate_dynamic_limit_checks("ws", "draft", "job")
    assert next(c for c in result["checks"] if c["quantity"] == "X")["verdict"] == "within"
