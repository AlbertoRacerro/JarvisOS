"""Conformance and unit tests for Spec 469 (SHEAR-EXPOSURE-1)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.database import initialize_database
from app.core.paths import build_paths
from app.main import app
from app.modules.bio_models import service as bio_service
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.contract import Fluid, Inlet, PipeStudyContract, contract_digest
from app.modules.bluecad.cfd_pipe.domain import FluidDomain
from app.modules.photobioreactor import centrifugal_pump_shear as cps
from app.modules.process_stack import draft as draft_service
from app.modules.process_stack import dynamic_engine, mixed, mixed_runtime, results_view, shear_exposure
from app.modules.process_stack.draft_models import (
    AddStream,
    AddUnit,
    Connect,
    SetStreamCulture,
    SetStreamSpec,
    SetThermo,
    SetUnitModel,
    SetUnitParams,
    UnitModelPin,
)
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionRequest,
    ProcessSelection,
    Quantity,
    SurfaceRef,
)
from app.modules.workspace_actions.models import (
    SetUnitModel as SetUnitModelAction,
)
from app.modules.workspace_actions.models import (
    SetUnitOptions as SetUnitOptionsAction,
)
from app.modules.workspace_actions.models import (
    SetValue as SetValueAction,
)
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
    return create_workspace(WorkspaceCreate(name="Shear 469", slug="shear-469", status="active"))


def _populate_set_with_phi(ws_id: str, pset: dict[str, Any], phi: float | None = 0.02) -> dict[str, Any]:
    values: dict[str, tuple[float, str]] = {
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
    if phi is not None:
        values["shear_damage_fraction_per_passage"] = (phi, "1")
    cur = pset
    for sym, (val, unit) in values.items():
        cur = bio_service.edit_set_value(
            ws_id,
            cur["id"],
            sym,
            {"value": val, "unit": unit, "expected_unit": unit},
            cur["revision"],
            cur["digest"],
            actor="test",
        )
    return cur


def _unit_obj(proj: dict[str, Any], unit_id: str) -> dict[str, Any]:
    return next(item for item in proj["objects"] if item["id"] == unit_id)


def _create_bio_card(
    ws_id: str,
    *,
    phi: float | None = 0.02,
    wss_max: float | None = 5.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    pset = bio_service.create_set(ws_id, "Nannochloropsis Set", "Nannochloropsis sp.", "Michels 2016", actor="test")
    pset = _populate_set_with_phi(ws_id, pset, phi=phi)
    if wss_max is not None:
        pset = bio_service.set_quantity_limit(
            ws_id,
            pset["id"],
            "wall_shear_stress",
            {"max": wss_max, "unit": "Pa", "inclusive_max": True},
            pset["revision"],
            pset["digest"],
            actor="test",
        )
    card = bio_service.create_card(
        ws_id,
        "Nanno card",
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
        actor="test",
    )
    return card, pset


def _make_pipe_cfd_run(
    ws_id: str,
    component_id: str = "comp_pipe",
    run_id: str = "11111111111111111111111111111111",
    *,
    state: str = "finished",
    wall_shear_pa: float | None = 0.57,
    measurement_status: str = "measured",
    flow_rate_m3_s: float = 2.0 / 3600.0,
    density_kg_m3: float = 1024.0,
    viscosity_pa_s: float = 1.8e-3,
    diameter_m: float = 0.0436,
    length_m: float = 4.0,
    residual_converged: bool = True,
    with_contract: bool = True,
) -> Path:
    run_dir = build_paths().workspaces_dir / ws_id / "design_cfd_runs" / component_id / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    contract = PipeStudyContract(
        domain=FluidDomain(
            inner_diameter_m=diameter_m,
            length_m=length_m,
            geometry_digest="sha256:" + "0" * 64,
            source_part_id="part_pipe",
        ),
        fluid=Fluid(name="seawater", density_kg_m3=density_kg_m3, dynamic_viscosity_pa_s=viscosity_pa_s),
        inlet=Inlet(flow_rate_m3_s=flow_rate_m3_s),
        regime="turbulent_rans",
        turbulence_model="kOmegaSST",
        wall_treatment="low_re_resolved",
        mesh_level=2,
    )
    cdigest = contract_digest(contract)
    if with_contract:
        (run_dir / "contract.json").write_text(contract.model_dump_json(), encoding="utf-8")
    measurement: dict[str, Any] = {
        "status": measurement_status,
        "wall_shear_pa": wall_shear_pa if measurement_status == "measured" else None,
        "wall_shear_method": "pipe_pressure_drop_balance" if measurement_status == "measured" else None,
        "reynolds": 9200.0,
    }
    record = {
        "run_id": run_id,
        "component_id": component_id,
        "workspace_id": ws_id,
        "kind": "pipe",
        "state": state,
        "regime": "turbulent_rans",
        "source": "user",
        "queued_at": "2026-12-13T01:00:00Z",
        "started_at": "2026-12-13T01:00:01Z",
        "finished_at": "2026-12-13T01:01:00Z" if state == "finished" else None,
        "contract_digest": cdigest,
        "geometry_digest": contract.domain.geometry_digest,
        "case_status": "finished" if state == "finished" else state,
        "mesh_status": "accepted",
        "solver_status": "converged" if residual_converged else "diverged",
        "residual_converged": residual_converged,
        "iterations": 250,
        "measurement": measurement,
    }
    (run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return run_dir


def _build_pbr_shear_draft(
    ws_id: str,
    card: dict[str, Any],
    *,
    phi_mode: str = "screening_smooth_pipe",
    has_inserts: bool = False,
    returns_to_culture: bool = True,
    add_harvest: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    stored = draft_service.create_draft(ws_id, "Shear flowsheet")
    did = stored["draft_id"]
    pin = UnitModelPin(
        card_id=card["id"],
        card_revision=card["revision"],
        card_digest=card["digest"],
    )
    ops: list[Any] = [
        SetThermo(op="set_thermo", compounds=["Water"], property_package="NRTL"),
        AddUnit(op="add_unit", id="pbr", type="PhotobioreactorT1", tag="PBR_1", x=100, y=100),
        SetUnitParams(
            op="set_unit_params",
            unit="pbr",
            values={
                "tube_inner_diameter": {"value": 0.0436, "unit": "m"},
                "tube_length": {"value": 33.489, "unit": "m"},
                "tube_count": {"value": 1.0, "unit": "dimensionless"},
            },
        ),
        SetUnitModel(op="set_unit_model", unit="pbr", model=pin),
        AddUnit(op="add_unit", id="se_loop", type="ShearExposure", tag="SE_1", x=300, y=100),
        SetUnitParams(
            op="set_unit_params",
            unit="se_loop",
            values={
                "pipe_diameter": {"value": 0.0436, "unit": "m"},
                "fluid_density": {"value": 1024.0, "unit": "kg/m3"},
                "fluid_viscosity": {"value": 1.8e-3, "unit": "Pa*s"},
                "exposure_hours": {"value": 1.0, "unit": "h"},
            },
            options={
                "source_kind": phi_mode,
                "geometry_family": "smooth_circular_pipe",
                "has_inserts": has_inserts,
                "returns_to_culture": returns_to_culture,
            },
        ),
        AddStream(op="add_stream", id="s_feed", tag="FEED", x=0, y=100),
        AddStream(op="add_stream", id="s_pbr_se", tag="PBR_OUT", x=200, y=100),
        AddStream(op="add_stream", id="s_out", tag="PROD", x=400, y=100),
        Connect(op="connect", stream="s_feed", end="target", unit="pbr", port=0),
        Connect(op="connect", stream="s_pbr_se", end="source", unit="pbr", port=0),
        Connect(op="connect", stream="s_pbr_se", end="target", unit="se_loop", port=0),
        Connect(op="connect", stream="s_out", end="source", unit="se_loop", port=0),
        SetStreamSpec(
            op="set_stream_spec",
            stream="s_feed",
            temperature={"value": 25.0, "unit": "degC"},
            pressure={"value": 1.0, "unit": "bar"},
            mass_flow={"value": 2048.0 / 3600.0, "unit": "kg/s"},
            composition={"Water": 1.0},
            composition_basis="mass",
        ),
        SetStreamCulture(
            op="set_stream_culture",
            stream="s_feed",
            culture={"biomass": {"value": 0.1, "unit": "kg/m3"}, "nitrogen": {"value": 0.05, "unit": "kg/m3"}},
        ),
    ]
    if add_harvest:
        ops.extend([
            AddUnit(op="add_unit", id="se_harv", type="ShearExposure", tag="SE_HARV", x=300, y=250),
            SetUnitParams(
                op="set_unit_params",
                unit="se_harv",
                values={
                    "pipe_diameter": {"value": 0.032, "unit": "m"},
                    "fluid_density": {"value": 1024.0, "unit": "kg/m3"},
                    "fluid_viscosity": {"value": 1.8e-3, "unit": "Pa*s"},
                    "culture_volume": {"value": 0.05, "unit": "m3"},
                    "exposure_hours": {"value": 1.0, "unit": "h"},
                },
                options={
                    "source_kind": "screening_smooth_pipe",
                    "geometry_family": "smooth_circular_pipe",
                    "has_inserts": False,
                    "returns_to_culture": False,
                },
            ),
            AddStream(op="add_stream", id="s_harv_out", tag="HARV_OUT", x=450, y=250),
            Connect(op="connect", stream="s_out", end="target", unit="se_harv", port=0),
            Connect(op="connect", stream="s_harv_out", end="source", unit="se_harv", port=0),
        ])
    stored = draft_service.patch(ws_id, did, stored["revision"], ops, actor="user")
    doc = draft_service.load_revision(draft_service.draft_dir(ws_id, did), stored["revision"])["document"]
    return stored, doc


# ------------------------------------------------------------------ 1. bio_models phi & separate wall_shear_stress threshold


def test_bio_models_phi_crud_range_verification_and_separate_limit(env) -> None:
    pset = bio_service.create_set(env.id, "Pico Set", "Picochlorum", "Michels", actor="user")
    with pytest.raises(bio_service.BioModelError) as neg:
        bio_service.edit_set_value(
            env.id,
            pset["id"],
            "shear_damage_fraction_per_passage",
            {"value": -0.01, "unit": "1", "expected_unit": "1"},
            pset["revision"],
            pset["digest"],
            actor="user",
        )
    assert neg.value.code == "value_out_of_range"
    with pytest.raises(bio_service.BioModelError) as over:
        bio_service.edit_set_value(
            env.id,
            pset["id"],
            "shear_damage_fraction_per_passage",
            {"value": 1.05, "unit": "1", "expected_unit": "1"},
            pset["revision"],
            pset["digest"],
            actor="user",
        )
    assert over.value.code == "value_out_of_range"

    card, pset1 = _create_bio_card(env.id, phi=0.035, wss_max=10.0)
    resolved = bio_service.resolve_shear_parameters(env.id, card["id"], card["revision"], card["digest"])
    assert resolved["phi"]["value"] == pytest.approx(0.035)
    assert resolved["wall_shear_stress_limit"]["canonical_max"] == pytest.approx(10.0)

    # Raising wall_shear_stress limit on set + repinning card must never change phi
    pset2 = bio_service.set_quantity_limit(
        env.id,
        pset1["id"],
        "wall_shear_stress",
        {"max": 500.0, "unit": "Pa", "inclusive_max": True},
        pset1["revision"],
        pset1["digest"],
        actor="user",
    )
    assert pset2["revision"] != pset1["revision"]
    updated_card = bio_service.repin_card(env.id, card["id"], card["revision"], card["digest"], actor="user")
    resolved2 = bio_service.resolve_shear_parameters(env.id, updated_card["id"], updated_card["revision"], updated_card["digest"])
    assert resolved2["phi"]["value"] == pytest.approx(0.035)
    assert resolved2["wall_shear_stress_limit"]["canonical_max"] == pytest.approx(500.0)

    # Removing phi leaves phi=None (never inferred from wall_shear_stress threshold!)
    no_phi_card, _ = _create_bio_card(env.id, phi=None, wss_max=10.0)
    resolved_no_phi = bio_service.resolve_shear_parameters(env.id, no_phi_card["id"], no_phi_card["revision"], no_phi_card["digest"])
    assert resolved_no_phi["phi"] is None
    assert resolved_no_phi["wall_shear_stress_limit"]["canonical_max"] == pytest.approx(10.0)


# ------------------------------------------------------------------ 2. draft ShearExposure params, options, SetUnitModel, setting_sources, unset


def test_draft_shear_exposure_unit_options_sources_and_model_pin(env) -> None:
    card, _ = _create_bio_card(env.id, phi=0.02, wss_max=2.0)
    stored = draft_service.create_draft(env.id, "Shear unit draft")
    stored = draft_service.patch(
        env.id,
        stored["draft_id"],
        stored["revision"],
        [
            AddUnit(op="add_unit", id="se", type="ShearExposure", tag="SE_1", x=10, y=20),
            SetUnitParams(
                op="set_unit_params",
                unit="se",
                values={
                    "fluid_density": {"value": 1024.0, "unit": "kg/m3"},
                    "fluid_viscosity": {"value": 1.8, "unit": "mPa*s"},
                    "impeller_rpm": {"value": 600.0, "unit": "rpm"},
                },
                options={
                    "source_kind": "screening_bare_impeller",
                    "geometry_family": "bare_centrifugal_impeller",
                    "has_inserts": False,
                    "returns_to_culture": False,
                    "pump_catalog_rpm": "1450",
                },
            ),
            SetUnitModel(
                op="set_unit_model",
                unit="se",
                model=UnitModelPin(card_id=card["id"], card_revision=card["revision"], card_digest=card["digest"]),
            ),
        ],
        actor="agent:local",
    )
    unit = _unit_obj(stored, "se")
    assert unit["params"]["fluid_viscosity"]["si"] == pytest.approx(1.8e-3)
    assert unit["params"]["impeller_rpm"]["si"] == pytest.approx(10.0)
    assert unit["options"]["returns_to_culture"] is False
    assert unit["options"]["pump_catalog_rpm"] == "1450"
    assert unit["setting_sources"]["fluid_viscosity"] == "chat"
    assert unit["setting_sources"]["returns_to_culture"] == "chat"
    assert unit["setting_sources"]["model"] == "chat"
    assert unit["setting_sources"]["pipe_length"] == "default"

    # Unset removes param and source cleanly
    stored = draft_service.patch(
        env.id,
        stored["draft_id"],
        stored["revision"],
        [SetUnitParams(op="set_unit_params", unit="se", unset=["impeller_rpm"])],
        actor="user",
    )
    unit2 = _unit_obj(stored, "se")
    assert "impeller_rpm" not in unit2["params"]
    assert "impeller_rpm" not in unit2["setting_sources"]

    # Non-numeric validation: invalid bool or unknown option raises DraftError
    with pytest.raises(draft_service.DraftError):
        draft_service.patch(
            env.id,
            stored["draft_id"],
            stored["revision"],
            [SetUnitParams(op="set_unit_params", unit="se", options={"has_inserts": "yes"})],
            actor="user",
        )


# ------------------------------------------------------------------ 3 & 4. S04 parity, insert refusal, validation warnings


def test_screening_s04_parity_and_validity_refusals(env) -> None:
    card, _ = _create_bio_card(env.id, phi=0.02, wss_max=2.0)

    # Smooth pipe S04 Table 4 (Q=2.0 m3/h, D=0.0436 m -> tau_s04 ≈ 0.57 Pa, Re ≈ 9.2e3)
    inlet_stream = {"volumetric_flow_m3_s": 2.0 / 3600.0, "mass_flow_kg_s": 2048.0 / 3600.0, "density_kg_m3": 1024.0}
    pipe_doc = {
        "objects": {
            "se": {
                "id": "se",
                "kind": "unit",
                "type": "ShearExposure",
                "tag": "SE_PIPE",
                "mode": "evaluate",
                "params": {
                    "pipe_diameter": {"si": 0.0436},
                    "pipe_length": {"si": 20.0},
                    "fluid_density": {"si": 1024.0},
                    "fluid_viscosity": {"si": 1.8e-3},
                    "culture_volume": {"si": 0.05},
                    "exposure_hours": {"si": 3600.0},
                },
                "options": {
                    "source_kind": "screening_smooth_pipe",
                    "geometry_family": "smooth_circular_pipe",
                    "has_inserts": False,
                    "returns_to_culture": True,
                },
                "model": {
                    "kind": "bio_model",
                    "card_id": card["id"],
                    "card_revision": card["revision"],
                    "card_digest": card["digest"],
                },
                "setting_sources": {},
            }
        }
    }
    res = shear_exposure.evaluate_steady(pipe_doc["objects"]["se"], inlet_stream, document=pipe_doc, workspace_id=env.id)
    assert res["status"] == "evaluated"
    assert res["shear_stress_pa"] == pytest.approx(cps.pipe_wall_shear(q_m3_h=2.0, diameter_m=0.0436, length_m=1.0, rho_kg_m3=1024.0, eta_pa_s=1.8e-3).wall_shear_s04_pa, rel=1e-9)
    assert round(res["shear_stress_pa"], 2) == pytest.approx(0.57)
    n_pass = (2.0 * 1.0) / 0.05  # 40 passages
    assert res["passages"] == pytest.approx(n_pass)
    assert res["surviving_fraction"] == pytest.approx((1.0 - 0.02) ** n_pass, rel=1e-9)
    assert res["limit_check"]["verdict"] == "within"
    assert res["shear_stress_max_pa"] is None
    assert res["dissipation_p95_m2_s3"] is None

    # Bare impeller Wichterle-Chisti S04 (600 rpm explicit -> 25.6952 Pa) + ARBO 1450 catalog curve
    imp_doc = {
        "objects": {
            "se": {
                "id": "se",
                "kind": "unit",
                "type": "ShearExposure",
                "tag": "SE_IMP",
                "mode": "evaluate",
                "params": {
                    "impeller_diameter": {"si": 0.095},
                    "impeller_rpm": {"si": 10.0},
                    "pipe_diameter": {"si": 0.0436},
                    "pipe_length": {"si": 20.0},
                    "fluid_density": {"si": 1024.0},
                    "fluid_viscosity": {"si": 1.8e-3},
                    "culture_volume": {"si": 0.05},
                    "exposure_hours": {"si": 3600.0},
                },
                "options": {
                    "source_kind": "screening_bare_impeller",
                    "geometry_family": "bare_centrifugal_impeller",
                    "has_inserts": False,
                    "returns_to_culture": True,
                    "pump_catalog_rpm": "none",
                },
                "model": pipe_doc["objects"]["se"]["model"],
                "setting_sources": {},
            }
        }
    }
    imp_res = shear_exposure.evaluate_steady(imp_doc["objects"]["se"], inlet_stream, document=imp_doc, workspace_id=env.id)
    assert imp_res["status"] == "evaluated"
    assert imp_res["shear_stress_pa"] == pytest.approx(25.6952, abs=1e-2)
    assert imp_res["provenance"]["shear_quantity_kind"] == "impeller_tip_shear"
    assert imp_res["limit_check"]["verdict"] == "not_evaluated"
    assert "impeller tip shear" in (imp_res["limit_check"]["reason"] or "").lower()

    imp_cat_doc = json.loads(json.dumps(imp_doc))
    imp_cat_doc["objects"]["se"]["options"]["pump_catalog_rpm"] = "1450"
    imp_cat_res = shear_exposure.evaluate_steady(imp_cat_doc["objects"]["se"], inlet_stream, document=imp_cat_doc, workspace_id=env.id)
    assert imp_cat_res["status"] == "evaluated"
    assert imp_cat_res["limit_check"]["verdict"] == "not_evaluated"
    expected_op = cps.solve_operating_point(
        cps.CATALOG_BY_RPM[1450],
        q_m3_h=2.0,
        tube_diameter_m=0.0436,
        tube_length_m=20.0,
        impeller_diameter_m=0.095,
        rho_kg_m3=1024.0,
        eta_pa_s=1.8e-3,
    )
    assert imp_cat_res["shear_stress_pa"] == pytest.approx(expected_op.impeller_tip_shear_pa, rel=1e-9)

    # Inserts refusal points to CFD + emits non-blocking document validation warning
    insert_doc = json.loads(json.dumps(pipe_doc))
    insert_doc["objects"]["se"]["options"]["has_inserts"] = True
    ins_res = shear_exposure.evaluate_steady(insert_doc["objects"]["se"], inlet_stream, document=insert_doc, workspace_id=env.id)
    assert ins_res["status"] == "refused"
    assert ins_res["refusal_code"] == "SHEAR_CORRELATION_OUTSIDE_VALIDITY"
    assert "CFD" in ins_res["message"]
    assert ins_res["surviving_fraction"] is None

    findings = shear_exposure.document_validation_findings(insert_doc, workspace_id=env.id)
    assert any(f["severity"] == "warning" and "CFD" in f["message"] for f in findings)

    # Geometry mismatch refusal
    mismatch_doc = json.loads(json.dumps(pipe_doc))
    mismatch_doc["objects"]["se"]["options"]["geometry_family"] = "tank_with_baffles"
    mis_res = shear_exposure.evaluate_steady(mismatch_doc["objects"]["se"], inlet_stream, document=mismatch_doc, workspace_id=env.id)
    assert mis_res["status"] == "refused"
    assert mis_res["refusal_code"] == "SHEAR_CORRELATION_OUTSIDE_VALIDITY"

    # Laminar Re (< 3000) out-of-validity refusal
    lam_inlet = {"volumetric_flow_m3_s": 0.05 / 3600.0, "density_kg_m3": 1024.0}
    lam_res = shear_exposure.evaluate_steady(pipe_doc["objects"]["se"], lam_inlet, document=pipe_doc, workspace_id=env.id)
    assert lam_res["status"] == "refused"
    assert lam_res["refusal_code"] == "SHEAR_CORRELATION_OUTSIDE_VALIDITY"


# ------------------------------------------------------------------ 5. Stage A (cfd_pipe_run) & /cfd-runs route


def test_stage_a_cfd_pipe_run_lookup_quality_gating_and_mismatch_caveat(env) -> None:
    run_id = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    bad_run_id = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    _make_pipe_cfd_run(env.id, "comp_a", run_id, wall_shear_pa=0.61, flow_rate_m3_s=2.0 / 3600.0)
    _make_pipe_cfd_run(env.id, "comp_a", bad_run_id, wall_shear_pa=0.61, residual_converged=False, measurement_status="unmeasured")

    runs = case_runs.list_workspace_pipe_runs(env.id)
    assert len(runs) == 2
    client = TestClient(app)
    resp = client.get(f"/workspaces/{env.id}/process/drafts/cfd-runs")
    assert resp.status_code == 200
    assert {r["run_id"] for r in resp.json()} == {run_id, bad_run_id}

    card, _ = _create_bio_card(env.id, phi=0.01, wss_max=2.0)
    # Valid CFD run, with >10% flow mismatch -> succeeds with caveat, absent 3D fields stay None
    doc = {
        "objects": {
            "se": {
                "id": "se",
                "kind": "unit",
                "type": "ShearExposure",
                "tag": "SE_CFD",
                "mode": "cfd_pipe_run",
                "params": {
                    "fluid_density": {"si": 1024.0},
                    "fluid_viscosity": {"si": 1.8e-3},
                    "flow_rate": {"si": 3.0 / 3600.0},  # 50% above contract's 2.0 m3/h
                    "culture_volume": {"si": 0.05},
                    "exposure_hours": {"si": 3600.0},
                },
                "options": {
                    "source_kind": "cfd_pipe_run",
                    "geometry_family": "smooth_circular_pipe",
                    "has_inserts": False,
                    "returns_to_culture": True,
                    "cfd_component_id": "comp_a",
                    "cfd_run_id": run_id,
                },
                "model": {
                    "kind": "bio_model",
                    "card_id": card["id"],
                    "card_revision": card["revision"],
                    "card_digest": card["digest"],
                },
                "setting_sources": {},
            }
        }
    }
    res = shear_exposure.evaluate_steady(
        doc["objects"]["se"],
        {"volumetric_flow_m3_s": 3.0 / 3600.0, "density_kg_m3": 1024.0},
        document=doc,
        workspace_id=env.id,
    )
    assert res["status"] == "evaluated"
    assert res["shear_stress_pa"] == pytest.approx(0.61)
    assert res["shear_stress_max_pa"] is None
    assert res["dissipation_p95_m2_s3"] is None
    assert any("operating point differs" in c.lower() or "differs" in c.lower() for c in res["caveats"])

    # Diverged / unmeasured CFD run is refused cleanly
    bad_doc = json.loads(json.dumps(doc))
    bad_doc["objects"]["se"]["options"]["cfd_run_id"] = bad_run_id
    bad_res = shear_exposure.evaluate_steady(
        bad_doc["objects"]["se"],
        {"volumetric_flow_m3_s": 2.0 / 3600.0, "density_kg_m3": 1024.0},
        document=bad_doc,
        workspace_id=env.id,
    )
    assert bad_res["status"] == "refused"
    assert bad_res["refusal_code"] == "SHEAR_CFD_RUN_INVALID"

    # cfd_pipe_run refuses incompatible geometry (has_inserts=True or non-smooth pipe) with SHEAR_CFD_GEOMETRY_MISMATCH
    for bad_opts in ({"has_inserts": True}, {"geometry_family": "bend_or_valve"}):
        mismatch_cfd_doc = json.loads(json.dumps(doc))
        mismatch_cfd_doc["objects"]["se"]["options"].update(bad_opts)
        mismatch_res = shear_exposure.evaluate_steady(
            mismatch_cfd_doc["objects"]["se"],
            {"volumetric_flow_m3_s": 2.0 / 3600.0, "density_kg_m3": 1024.0},
            document=mismatch_cfd_doc,
            workspace_id=env.id,
        )
        assert mismatch_res["status"] == "refused"
        assert mismatch_res["refusal_code"] == "SHEAR_CFD_GEOMETRY_MISMATCH"
        assert "cfd_summary" in mismatch_res["message"]
        pre_findings = shear_exposure.document_validation_findings(mismatch_cfd_doc, workspace_id=env.id)
        assert any(f["code"] == "SHEAR_CFD_GEOMETRY_MISMATCH" and f["severity"] == "warning" for f in pre_findings)


# ------------------------------------------------------------------ 6 & 7. Stage B (cfd_summary) & missing-data honesty


def test_stage_b_cfd_summary_and_missing_data_honesty(env) -> None:
    card_ok, _ = _create_bio_card(env.id, phi=0.02, wss_max=15.0)
    card_no_phi, _ = _create_bio_card(env.id, phi=None, wss_max=15.0)
    card_no_limit, _ = _create_bio_card(env.id, phi=0.02, wss_max=None)

    base_doc = {
        "objects": {
            "se": {
                "id": "se",
                "kind": "unit",
                "type": "ShearExposure",
                "tag": "SE_SUM",
                "mode": "cfd_summary",
                "params": {
                    "flow_rate": {"si": 2.0 / 3600.0},
                    "culture_volume": {"si": 0.05},
                    "exposure_hours": {"si": 3600.0},
                },
                "options": {
                    "source_kind": "cfd_summary",
                    "geometry_family": "pipe_with_inserts",
                    "has_inserts": True,
                    "returns_to_culture": True,
                    "cfd_component_id": "comp_x",
                    "cfd_summary_id": "sum_01",
                },
                "model": {
                    "kind": "bio_model",
                    "card_id": card_ok["id"],
                    "card_revision": card_ok["revision"],
                    "card_digest": card_ok["digest"],
                },
                "setting_sources": {},
            }
        }
    }

    # Absent summary artifact -> honest missing_data
    inlet_sum = {"volumetric_flow_m3_s": 2.0 / 3600.0, "density_kg_m3": 1024.0}
    res_absent = shear_exposure.evaluate_steady(base_doc["objects"]["se"], inlet_sum, document=base_doc, workspace_id=env.id)
    assert res_absent["status"] == "missing_data"
    assert res_absent["refusal_code"] == "SHEAR_CFD_SUMMARY_MISSING"
    assert res_absent["surviving_fraction"] is None

    # Valid CfdShearSummaryV1 artifact
    sdir = build_paths().workspaces_dir / env.id / "design_cfd_runs" / "comp_x" / "shear_summaries"
    sdir.mkdir(parents=True, exist_ok=True)
    summary_body: dict[str, Any] = {
        "schema_version": "cfd_shear_summary_v1",
        "summary_kind": "field_summary",
        "component_id": "comp_x",
        "run_id": "run_mrf_1",
        "geometry_digest": "sha256:geom1",
        "solver_id": "openfoam_field",
        "tool_versions": {"openfoam": "v2312"},
        "wall_shear_mean_pa": 4.2,
        "wall_shear_max_pa": 11.8,
        "representative_shear_pa": 8.5,
        "dissipation_p95_m2_s3": 14.3,
        "trajectory_pass_shear_p95_pa": None,
        "coverage_verdict": "usable",
        "unmodeled_effects": [],
    }
    summary_body["summary_digest"] = shear_exposure.compute_cfd_summary_digest(summary_body)
    summary_path = sdir / "sum_01.json"
    summary_path.write_text(json.dumps(summary_body), encoding="utf-8")

    res_valid = shear_exposure.evaluate_steady(base_doc["objects"]["se"], inlet_sum, document=base_doc, workspace_id=env.id)
    assert res_valid["status"] == "evaluated"
    assert res_valid["shear_stress_pa"] == pytest.approx(8.5)
    assert res_valid["shear_stress_max_pa"] == pytest.approx(11.8)
    assert res_valid["dissipation_p95_m2_s3"] == pytest.approx(14.3)
    assert res_valid["provenance"]["shear_quantity_kind"] == "wall_shear_stress"
    assert res_valid["limit_check"]["verdict"] == "within"

    # mrf_impeller summary refuses geometry mismatch (e.g. pipe_with_inserts / smooth_circular_pipe)
    mrf_body: dict[str, Any] = {
        "schema_version": "cfd_shear_summary_v1",
        "summary_kind": "mrf_impeller",
        "component_id": "comp_x",
        "run_id": "run_mrf_2",
        "geometry_digest": "sha256:geom_imp",
        "solver_id": "openfoam_mrf",
        "tool_versions": {"openfoam": "v2312"},
        "wall_shear_mean_pa": None,
        "wall_shear_max_pa": None,
        "representative_shear_pa": 12.0,
        "dissipation_p95_m2_s3": 20.0,
        "trajectory_pass_shear_p95_pa": None,
        "coverage_verdict": "usable",
        "unmodeled_effects": [],
    }
    mrf_body["summary_digest"] = shear_exposure.compute_cfd_summary_digest(mrf_body)
    (sdir / "sum_mrf.json").write_text(json.dumps(mrf_body), encoding="utf-8")
    mrf_mismatch_doc = json.loads(json.dumps(base_doc))
    mrf_mismatch_doc["objects"]["se"]["options"]["cfd_summary_id"] = "sum_mrf"
    mrf_mismatch_res = shear_exposure.evaluate_steady(
        mrf_mismatch_doc["objects"]["se"], inlet_sum, document=mrf_mismatch_doc, workspace_id=env.id,
    )
    assert mrf_mismatch_res["status"] == "refused"
    assert mrf_mismatch_res["refusal_code"] == "SHEAR_CFD_GEOMETRY_MISMATCH"

    # mrf_impeller on matching bare_centrifugal_impeller without wall shear -> not_evaluated limit_check
    mrf_ok_doc = json.loads(json.dumps(mrf_mismatch_doc))
    mrf_ok_doc["objects"]["se"]["options"]["geometry_family"] = "bare_centrifugal_impeller"
    mrf_ok_doc["objects"]["se"]["options"]["has_inserts"] = False
    mrf_ok_res = shear_exposure.evaluate_steady(
        mrf_ok_doc["objects"]["se"], inlet_sum, document=mrf_ok_doc, workspace_id=env.id,
    )
    assert mrf_ok_res["status"] == "evaluated"
    assert mrf_ok_res["provenance"]["shear_quantity_kind"] == "impeller_tip_shear"
    assert mrf_ok_res["limit_check"]["verdict"] == "not_evaluated"

    # trajectory_exposure without wall shear -> not_evaluated limit_check (never within/exceeded)
    traj_body: dict[str, Any] = {
        "schema_version": "cfd_shear_summary_v1",
        "summary_kind": "trajectory_exposure",
        "component_id": "comp_x",
        "run_id": "run_traj_1",
        "geometry_digest": "sha256:geom_traj",
        "solver_id": "openfoam_lagrangian",
        "tool_versions": {"openfoam": "v2312"},
        "wall_shear_mean_pa": None,
        "wall_shear_max_pa": None,
        "representative_shear_pa": 3.5,
        "dissipation_p95_m2_s3": None,
        "trajectory_pass_shear_p95_pa": 4.1,
        "coverage_verdict": "usable",
        "unmodeled_effects": [],
    }
    traj_body["summary_digest"] = shear_exposure.compute_cfd_summary_digest(traj_body)
    (sdir / "sum_traj.json").write_text(json.dumps(traj_body), encoding="utf-8")
    traj_doc = json.loads(json.dumps(base_doc))
    traj_doc["objects"]["se"]["options"]["cfd_summary_id"] = "sum_traj"
    traj_res = shear_exposure.evaluate_steady(traj_doc["objects"]["se"], inlet_sum, document=traj_doc, workspace_id=env.id)
    assert traj_res["status"] == "evaluated"
    assert traj_res["provenance"]["shear_quantity_kind"] == "trajectory_passage_shear"
    assert traj_res["limit_check"]["verdict"] == "not_evaluated"

    # Tampered digest refused
    tampered = dict(summary_body, representative_shear_pa=0.1)
    summary_path.write_text(json.dumps(tampered), encoding="utf-8")
    res_tampered = shear_exposure.evaluate_steady(base_doc["objects"]["se"], inlet_sum, document=base_doc, workspace_id=env.id)
    assert res_tampered["status"] == "refused"
    assert res_tampered["refusal_code"] == "SHEAR_CFD_SUMMARY_INVALID"

    # Missing phi or missing wall_shear_stress limit on smooth pipe screening -> missing_data ("this data is missing, I cannot calculate it")
    for missing_card in (card_no_phi, card_no_limit):
        miss_doc = {
            "objects": {
                "se": {
                    "id": "se",
                    "kind": "unit",
                    "type": "ShearExposure",
                    "tag": "SE_M",
                    "mode": "evaluate",
                    "params": {
                        "pipe_diameter": {"si": 0.0436},
                        "fluid_density": {"si": 1024.0},
                        "fluid_viscosity": {"si": 1.8e-3},
                        "culture_volume": {"si": 0.05},
                        "exposure_hours": {"si": 3600.0},
                    },
                    "options": {
                        "source_kind": "screening_smooth_pipe",
                        "geometry_family": "smooth_circular_pipe",
                        "has_inserts": False,
                        "returns_to_culture": True,
                    },
                    "model": {
                        "kind": "bio_model",
                        "card_id": missing_card["id"],
                        "card_revision": missing_card["revision"],
                        "card_digest": missing_card["digest"],
                    },
                    "setting_sources": {},
                }
            }
        }
        miss_res = shear_exposure.evaluate_steady(miss_doc["objects"]["se"], inlet_sum, document=miss_doc, workspace_id=env.id)
        assert miss_res["status"] == "missing_data"
        assert miss_res["refusal_code"] == "SHEAR_DATA_MISSING"
        assert miss_res["surviving_fraction"] is None
        assert miss_res["limit_check"]["verdict"] != "within"
        assert shear_exposure.MISSING_DATA_MESSAGE in miss_res["message"]

    # When phi is missing AND wall_shear_stress limit is actually exceeded, preserve exceeded verdict
    card_no_phi_low_limit, _ = _create_bio_card(env.id, phi=None, wss_max=0.1)
    exceeded_miss_doc = {
        "objects": {
            "se": {
                "id": "se",
                "kind": "unit",
                "type": "ShearExposure",
                "tag": "SE_EX",
                "mode": "evaluate",
                "params": {
                    "pipe_diameter": {"si": 0.0436},
                    "fluid_density": {"si": 1024.0},
                    "fluid_viscosity": {"si": 1.8e-3},
                    "culture_volume": {"si": 0.05},
                    "exposure_hours": {"si": 3600.0},
                },
                "options": {
                    "source_kind": "screening_smooth_pipe",
                    "geometry_family": "smooth_circular_pipe",
                    "has_inserts": False,
                    "returns_to_culture": True,
                },
                "model": {
                    "kind": "bio_model",
                    "card_id": card_no_phi_low_limit["id"],
                    "card_revision": card_no_phi_low_limit["revision"],
                    "card_digest": card_no_phi_low_limit["digest"],
                },
                "setting_sources": {},
            }
        }
    }
    ex_res = shear_exposure.evaluate_steady(exceeded_miss_doc["objects"]["se"], inlet_sum, document=exceeded_miss_doc, workspace_id=env.id)
    assert ex_res["status"] == "missing_data"
    assert ex_res["limit_check"]["verdict"] == "exceeded"


# ------------------------------------------------------------------ 8. Steady mixed_runtime pass-through, fingerprint, results_view


def test_steady_mixed_runtime_passthrough_fingerprint_and_results_view(env) -> None:
    card, _ = _create_bio_card(env.id, phi=0.02, wss_max=2.0)
    stored, doc = _build_pbr_shear_draft(env.id, card, has_inserts=True, add_harvest=True)

    fp1 = mixed.fingerprint(doc, mixed.partition(doc), env.id)
    doc_changed = json.loads(json.dumps(doc))
    doc_changed["objects"]["se_loop"]["options"]["has_inserts"] = False
    fp2 = mixed.fingerprint(doc_changed, mixed.partition(doc_changed), env.id)
    assert fp1 != fp2

    # Mock DWSIM stream pass-through evaluation directly via _evaluate_shear_exposure
    inlet_stream = {
        "temperature_K": 298.15,
        "pressure_Pa": 101325.0,
        "mass_flow_kg_s": 2048.0 / 3600.0,
        "volumetric_flow_m3_s": 2.0 / 3600.0,
        "density_kg_m3": 1024.0,
        "compounds": {"Water": 1.0},
    }
    ctx = mixed_runtime.JarvisUnitContext(
        inlet_density_kg_m3=1024.0,
        deadline=1e12,
        cache={},
        workspace_id=env.id,
        document=doc_changed,
        validation=False,
    )
    out = mixed_runtime.JARVIS_EVALUATORS["ShearExposure"](doc_changed["objects"]["se_loop"], inlet_stream, ctx)
    assert out.outlets["outlet"]["volumetric_flow_m3_s"] == pytest.approx(inlet_stream["volumetric_flow_m3_s"])
    assert out.outlets["outlet"]["temperature_K"] == pytest.approx(inlet_stream["temperature_K"])

    # results_view integrates both SE_1 (returns_to_culture=True, refused because inserts=True) and SE_HARV (returns_to_culture=False)
    fake_run = {
        "status": "completed",
        "mixed_solve": {"status": "converged"},
        "streams": {
            "FEED": inlet_stream,
            "PBR_OUT": inlet_stream,
            "PROD": inlet_stream,
            "HARV_OUT": inlet_stream,
        },
        "units": {
            "PBR_1": {"biomass_concentration_kg_m3": 1.2, "volumetric_flow_m3_s": 2.0 / 3600.0},
            "SE_1": {"volumetric_flow_m3_s": 2.0 / 3600.0},
            "SE_HARV": {"volumetric_flow_m3_s": 2.0 / 3600.0},
        },
    }
    view = results_view.build(fake_run, doc, workspace_id=env.id)  # uses doc where SE_1 has has_inserts=True
    assert "SE_1" in view["shear_exposure"]
    assert "SE_HARV" in view["shear_exposure"]
    assert view["shear_exposure"]["SE_1"]["status"] == "refused"
    assert view["shear_exposure"]["SE_1"]["refusal_code"] == "SHEAR_CORRELATION_OUTSIDE_VALIDITY"
    assert view["shear_exposure"]["SE_HARV"]["status"] == "evaluated"
    assert view["shear_exposure"]["SE_HARV"]["culture_viability_penalty_applied"] is False
    # Non-blocking warning prepended in findings
    assert any(f.get("object") == "SE_1" and f.get("severity") == "warning" for f in view["findings"])


# ------------------------------------------------------------------ 9. Dynamic topology pass-through, manifest pin immutability, /shear-exposure, /limit-checks


def test_dynamic_topology_manifest_pin_immutability_and_routes(env) -> None:
    card, pset_live = _create_bio_card(env.id, phi=0.02, wss_max=2.0)
    stored, doc = _build_pbr_shear_draft(env.id, card, has_inserts=False, add_harvest=True)
    # Make SE_1 valid smooth pipe, flow from PBR_1 -> SE_1 -> SE_HARV
    stored = draft_service.patch(
        env.id,
        stored["draft_id"],
        stored["revision"],
        [SetUnitParams(op="set_unit_params", unit="se_loop", values={"culture_volume": {"value": 0.05, "unit": "m3"}})],
        actor="user",
    )
    doc = draft_service.load_revision(draft_service.draft_dir(env.id, stored["draft_id"]), stored["revision"])["document"]

    # Dynamic topology passes right through PBR -> SE_1 -> SE_HARV algebraically
    units_list = [{"unit": doc["objects"]["pbr"], "params": {"temperature_mean": 298.15}, "tag": "PBR_1", "kind": "pbr"}]
    topo = dynamic_engine._topology(doc, units_list, {"water_density_kg_m3": 1024.0})
    topo_unit_ids = {u["id"] for u in topo["units"]}
    assert "se_loop" in topo_unit_ids and "se_harv" in topo_unit_ids
    assert topo["flows"]["s_pbr_se"] > 0
    assert topo["flows"]["s_out"] > 0

    pin = {
        doc["objects"][uid]["tag"]: shear_exposure.build_dynamic_pin(
            doc["objects"][uid],
            doc,
            workspace_id=env.id,
            topology=topo,
            scenario={"water_density_kg_m3": 1024.0},
            units=units_list,
            resolved_profiles=[],
            start_epoch=0.0,
            end_epoch=3600.0,
        )
        for uid in ("se_loop", "se_harv")
    }
    assert "SE_1" in pin and "SE_HARV" in pin

    # Persist pinned manifest + flow_log under synthetic run
    run_dir = build_paths().data_root / "process_dynamic" / env.id / "job_dyn_469"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "job_id": "job_dyn_469",
        "fidelity": "T1",
        "draft_revision": stored["revision"],
        "channels": {"t_s": "s", "PBR_1_X": "kg/m3"},
        "units": [{"tag": "PBR_1", "card_id": card["id"]}],
        "card_limits_pin": {
            "PBR_1": {
                "unit_id": "pbr",
                "card_id": card["id"],
                "quantity_limits": {
                    "wall_shear_stress": {"max": 2.0, "unit": "Pa", "inclusive_max": True},
                },
            }
        },
        "object_limits_pin": {},
        "hydraulics": [{"time_s": 0.0, "flows": {"s_pbr_se": 2.0 / 3600.0, "s_out": 2.0 / 3600.0}}],
        "shear_exposure_duration_s": 3600.0,
        "shear_exposures": pin,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run_dir / "input.json").write_text(
        json.dumps({"start_epoch": 0.0, "end_epoch": 3600.0, "topology": {"flows": topo["flows"]}, "scenario": {"horizon_s": 3600.0}}),
        encoding="utf-8",
    )
    np.savez(run_dir / "series.npz", t_s=np.array([0.0, 3600.0]), PBR_1_X=np.array([0.5, 0.7]))
    (run_dir / "job.json").write_text(
        json.dumps({
            "job_id": "job_dyn_469",
            "workspace_id": env.id,
            "draft_id": stored["draft_id"],
            "status": "succeeded",
            "artifacts": {
                "series_sha256": hashlib.sha256((run_dir / "series.npz").read_bytes()).hexdigest(),
                "manifest_sha256": hashlib.sha256((run_dir / "manifest.json").read_bytes()).hexdigest(),
            },
        }),
        encoding="utf-8",
    )

    client = TestClient(app)
    r1 = client.get(f"/workspaces/{env.id}/process/drafts/{stored['draft_id']}/dynamic/runs/job_dyn_469/shear-exposure")
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "ok"
    assert body1["units"]["SE_1"]["status"] == "evaluated"
    assert body1["units"]["SE_1"]["returns_to_culture"] is True
    assert body1["units"]["SE_1"]["culture_viability_penalty_applied"] is True
    assert body1["units"]["SE_HARV"]["status"] == "evaluated"
    assert body1["units"]["SE_HARV"]["returns_to_culture"] is False
    assert body1["units"]["SE_HARV"]["culture_viability_penalty_applied"] is False
    # Combined survival equals SE_1 ONLY (harvest SE_HARV excluded!)
    assert body1["summary"]["combined_culture_surviving_fraction"] == pytest.approx(body1["units"]["SE_1"]["surviving_fraction"])

    # Limit checks upgrade: SE_HARV (D=0.032, Q=2.0 -> tau ≈ 1.82 Pa <= 2.0 Pa -> within)
    lc = client.get(f"/workspaces/{env.id}/process/drafts/{stored['draft_id']}/dynamic/runs/job_dyn_469/limit-checks")
    assert lc.status_code == 200
    wss_checks = [c for c in lc.json()["checks"] if c["quantity"] == "wall_shear_stress"]
    assert any(c["verdict"] == "within" for c in wss_checks)

    # Mutate live bio set/card AND live draft afterwards -> /shear-exposure MUST still read immutable manifest!
    bio_service.edit_set_value(
        env.id,
        pset_live["id"],
        "shear_damage_fraction_per_passage",
        {"value": 0.99, "unit": "1", "expected_unit": "1"},
        pset_live["revision"],
        pset_live["digest"],
        actor="user",
    )
    draft_service.patch(
        env.id,
        stored["draft_id"],
        stored["revision"],
        [SetUnitParams(op="set_unit_params", unit="se_loop", options={"has_inserts": True})],
        actor="user",
    )
    r2 = client.get(f"/workspaces/{env.id}/process/drafts/{stored['draft_id']}/dynamic/runs/job_dyn_469/shear-exposure")
    assert r2.status_code == 200
    assert r2.json() == body1

    # Mutate unverified input.json afterwards -> /shear-exposure MUST still return manifest-pinned duration and flow!
    (run_dir / "input.json").write_text(
        json.dumps({"start_epoch": 0.0, "end_epoch": 72000.0, "topology": {"flows": {"s_pbr_se": 99.0, "s_out": 99.0}}}),
        encoding="utf-8",
    )
    r_input_mut = client.get(f"/workspaces/{env.id}/process/drafts/{stored['draft_id']}/dynamic/runs/job_dyn_469/shear-exposure")
    assert r_input_mut.status_code == 200
    assert r_input_mut.json() == body1

    # If a returns_to_culture=True unit is refused/missing, combined_culture_surviving_fraction MUST be None
    manifest_refused = json.loads(json.dumps(manifest))
    manifest_refused["shear_exposures"]["SE_1"]["unit"]["options"]["has_inserts"] = True
    (run_dir / "manifest.json").write_text(json.dumps(manifest_refused), encoding="utf-8")
    job_rec = json.loads((run_dir / "job.json").read_text(encoding="utf-8"))
    job_rec["artifacts"]["manifest_sha256"] = hashlib.sha256((run_dir / "manifest.json").read_bytes()).hexdigest()
    (run_dir / "job.json").write_text(json.dumps(job_rec), encoding="utf-8")
    r3 = client.get(f"/workspaces/{env.id}/process/drafts/{stored['draft_id']}/dynamic/runs/job_dyn_469/shear-exposure")
    assert r3.status_code == 200
    assert r3.json()["summary"]["combined_culture_surviving_fraction"] is None


# ------------------------------------------------------------------ 10. AI tools (workspace_actions + surface_brief + undo)


def test_workspace_actions_shear_options_model_brief_and_undo(env) -> None:
    card, _ = _create_bio_card(env.id, phi=0.02, wss_max=2.0)
    stored = draft_service.create_draft(env.id, "AI shear draft")
    stored = draft_service.patch(
        env.id,
        stored["draft_id"],
        stored["revision"],
        [AddUnit(op="add_unit", id="se", type="ShearExposure", tag="SE_1", x=0, y=0)],
        actor="user",
    )
    origin = ActionOrigin(kind="local", thread_id="thread-469", interaction_id="int-1")
    did = stored["draft_id"]

    out_bundle = submit_workspace_action(
        env.id,
        ActionRequest(
            surface="process",
            base_revision=stored["revision"],
            draft_id=did,
            actions=[
                SetUnitOptionsAction(
                    op="set_unit_options",
                    unit="SE_1",
                    options={"has_inserts": True, "returns_to_culture": False},
                ),
                SetValueAction(
                    op="set_value",
                    target="SE_1",
                    property="pipe_diameter",
                    value=Quantity(value=43.6, unit="mm"),
                ),
                SetUnitModelAction(
                    op="set_unit_model",
                    unit="SE_1",
                    card=card["id"],
                ),
            ],
        ),
        origin,
    )
    act_bundle = apply_workspace_action(env.id, out_bundle.action_id) if out_bundle.state == "proposed" else out_bundle
    assert act_bundle.state == "applied"
    after_proj = draft_service.projection(env.id, did)
    after_opts = _unit_obj(after_proj, "se")
    assert after_opts["options"]["has_inserts"] is True
    assert after_opts["options"]["returns_to_culture"] is False
    assert after_opts["setting_sources"]["has_inserts"] == "chat"
    assert after_opts["setting_sources"]["pipe_diameter"] == "chat"
    assert after_opts["setting_sources"]["model"] == "chat"

    brief = surface_brief(
        env.id,
        SurfaceRef(route_id="design-process", draft_id=did, process_selection=[ProcessSelection(kind="unit", id="se", tag="SE_1")]),
    )
    assert brief.selected and brief.selected[0]["model"]["card_id"] == card["id"]
    assert brief.selected[0]["options"]["has_inserts"] is True
    assert brief.selected[0]["setting_sources"]["pipe_diameter"] == "chat"
    assert "has_inserts=True" in brief.text

    # Undo restores original options, params, model, and setting_sources
    undo_workspace_action(env.id, act_bundle.action_id)
    restored = _unit_obj(draft_service.projection(env.id, did), "se")
    assert restored["options"]["has_inserts"] is False
    assert restored["setting_sources"]["has_inserts"] == "default"
    assert restored.get("model") is None
